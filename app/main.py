"""FastAPI app factory. Run with `python -m app.main` (binds 127.0.0.1 only, R8)."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.adapters.interfaces import FrameSource
from app.api import routes_avatar, routes_gesture, routes_misc, routes_turn, ws
from app.config import BIND_HOST, ROOT, Settings, load_settings
from app.core.confirmation import ConfirmationRegistry
from app.core.consent import ConsentRegistry
from app.core.conversation import Conversation
from app.core.errors import AppError
from app.core.events import EventBus
from app.core.health import HealthRegistry
from app.core.phrasebook import Phrasebook, ProfileTerms
from app.core.timing import Metrics
from app.core.turn_machine import TurnMachine
from app.core.voice import VoiceSelector
from app.schemas import ErrorBody
from app.services.avatar import AvatarService
from app.services.camera import CameraHub
from app.services.face import DetectorFactory, FaceService
from app.services.fusion import FusionService
from app.services.gesture import GestureService, RecognizerFactory
from app.services.lip import LipService
from app.services.scribe import ScribeService
from app.services.tts import SpeechOutput

log = logging.getLogger("ps16")


def _error(status: int, code: str, message: str, recoverable: bool) -> JSONResponse:
    body = ErrorBody(error_code=code, message=message, recoverable=recoverable)
    return JSONResponse(status_code=status, content=body.model_dump())


@dataclass
class Overrides:
    """Swap real devices for fakes (tests, SIMULATE). None means the real implementation."""

    frame_source_factory: Callable[[], FrameSource] | None = None
    face_detector_factory: DetectorFactory | None = None
    gesture_recognizer_factory: RecognizerFactory | None = None
    lexicon_path: Path | None = None
    lip_reader_factory: Callable[[], object] | None = None
    stt: object | None = None  # SpeechToText
    mic_factory: Callable[[], object] | None = None
    llm: object | None = None  # LLMClient
    tts: object | None = None  # TextToSpeech
    data_dir: Path | None = None  # phrasebook + profile terms (default: ./data)
    tavus_api: object | None = None  # TavusREST
    avatar_transport_factory: Callable[[], object] | None = None


def _wire_turns(app: FastAPI, overrides: Overrides) -> None:
    s, bus, health, consent = (
        app.state.settings,
        app.state.bus,
        app.state.health,
        app.state.consent,
    )
    data = overrides.data_dir or ROOT / "data"
    app.state.conversation = Conversation(s.context_turns)
    app.state.phrasebook = Phrasebook(data / "phrasebook.json", consent)
    app.state.profile = ProfileTerms(data / "profile_terms.json", consent)
    app.state.confirmations = ConfirmationRegistry(s.confirm_ttl_s)
    app.state.metrics = Metrics()
    app.state.scribe = ScribeService(s, bus, health, consent, overrides.stt, overrides.mic_factory)
    app.state.fusion = FusionService(s, health, overrides.llm)
    app.state.avatar = AvatarService(
        s,
        bus,
        health,
        consent,
        overrides.tavus_api,
        overrides.avatar_transport_factory,
        start_timeout_s=s.avatar_start_timeout_s,
        audio_echo=s.avatar_audio_echo,
        chunk_bytes=s.avatar_chunk_bytes,
    )
    app.state.speech = SpeechOutput(
        s, bus, health, app.state.confirmations, app.state.voice, overrides.tts, app.state.avatar
    )
    consent.on_revoke(lambda p: app.state.avatar.end_session() if p == "avatar" else None)
    app.state.turns = TurnMachine(
        s,
        bus,
        consent,
        app.state.conversation,
        app.state.phrasebook,
        app.state.profile,
        app.state.fusion,
        app.state.scribe,
        app.state.speech,
        app.state.confirmations,
        app.state.metrics,
        lip=app.state.lip,
        gesture=app.state.gesture,
        face=app.state.face,
    )


def _wire_camera(app: FastAPI, overrides: Overrides) -> None:
    s, bus, health, consent = (
        app.state.settings,
        app.state.bus,
        app.state.health,
        app.state.consent,
    )
    hub = CameraHub(s, bus, health, consent, source_factory=overrides.frame_source_factory)
    face = FaceService(s, hub, bus, health, consent, overrides.face_detector_factory)
    gesture = GestureService(
        s, hub, bus, health, consent, overrides.gesture_recognizer_factory, overrides.lexicon_path
    )
    lip = LipService(s, hub, face, bus, health, consent, overrides.lip_reader_factory)
    app.state.camera, app.state.face, app.state.gesture, app.state.lip = hub, face, gesture, lip
    # Loading Auto-AVSR (~1 GB) takes seconds, so do it off the request path.
    threading.Thread(target=lip.load, name="lip-load", daemon=True).start()

    # Camera processing runs exactly while `camera` consent is held (R3, D-013).
    def on_grant(purpose: str) -> None:
        if purpose == "camera":
            hub.start()
            face.start()
            gesture.start()

    def on_revoke(purpose: str) -> None:
        if purpose == "camera":
            gesture.stop()
            face.stop()
            hub.stop()

    consent.on_grant(on_grant)
    consent.on_revoke(on_revoke)


def create_app(settings: Settings | None = None, overrides: Overrides | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        app.state.avatar.end_session()
        app.state.turns.shutdown()
        app.state.scribe.shutdown()
        app.state.lip.shutdown()
        app.state.gesture.stop()
        app.state.face.stop()
        app.state.camera.stop()

    app = FastAPI(title="PS-16 communication assistant backend", version="0.0.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.bus = EventBus()
    app.state.consent = ConsentRegistry()
    app.state.health = HealthRegistry(settings)
    app.state.voice = VoiceSelector(settings)
    overrides = overrides or Overrides()
    _wire_camera(app, overrides)
    _wire_turns(app, overrides)

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return _error(exc.status_code, exc.error_code, exc.message, exc.recoverable)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        msg = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        return _error(422, "invalid_request", msg, True)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error(exc.status_code, f"http_{exc.status_code}", str(exc.detail), True)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return _error(500, "internal_error", type(exc).__name__, False)

    # Cross-Origin support for mobile and LAN apps
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Allowed hosts: loopback locally, hf.space in Hugging Face containers
    allowed_hosts = ["127.0.0.1", "localhost", "0.0.0.0", "*.hf.space", "hf.space", "*"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)
    if settings.access_token:
        app.add_middleware(TokenMiddleware, token=settings.access_token)
    app.include_router(routes_misc.router)
    app.include_router(routes_gesture.router)
    app.include_router(routes_turn.router)
    app.include_router(routes_avatar.router)
    app.include_router(ws.router)

    # Also support /backend prefix for frontend routing
    app.include_router(routes_misc.router, prefix="/backend")
    app.include_router(routes_gesture.router, prefix="/backend")
    app.include_router(routes_turn.router, prefix="/backend")
    app.include_router(routes_avatar.router, prefix="/backend")

    # Serve compiled frontend from f_new/dist if available
    dist_dir = ROOT / "f_new" / "dist"
    if dist_dir.is_dir():
        from fastapi.staticfiles import StaticFiles

        for subdir in ["assets", "fonts", "media", "images"]:
            subpath = dist_dir / subdir
            if subpath.is_dir():
                app.mount(f"/{subdir}", StaticFiles(directory=str(subpath)), name=subdir)
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="frontend")

    return app


class TokenMiddleware:
    """Optional shared-secret check (D-049): header `X-PS16-Token` for HTTP, `?token=` for
    /ws. /health stays open so a frontend can see the service before it has the token."""

    def __init__(self, app, token: str) -> None:
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or scope.get("path") == "/health":
            return await self.app(scope, receive, send)
        import hmac
        from urllib.parse import parse_qs

        headers = dict(scope.get("headers") or [])
        got = headers.get(b"x-ps16-token", b"").decode()
        if not got:
            got = (parse_qs(scope.get("query_string", b"").decode()).get("token") or [""])[0]
        if hmac.compare_digest(got, self.token):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = (
            ErrorBody(
                error_code="unauthorized", message="missing or wrong access token", recoverable=True
            )
            .model_dump_json()
            .encode()
        )
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = load_settings()
    overrides = None
    if settings.simulate:
        from app.adapters.fakes import simulation_overrides

        overrides = simulation_overrides()
        log.warning("SIMULATE=1: mic, Scribe, LLM, TTS and Tavus are fakes; nothing is sent out")
    host = os.environ.get("BIND_HOST", BIND_HOST)
    port = int(os.environ.get("PORT", str(settings.port)))
    uvicorn.run(create_app(settings, overrides), host=host, port=port)


if __name__ == "__main__":
    main()
