'use client'

// Client-side camera view for SAMPARK.
// Exclusively uses the mobile phone front camera (getUserMedia), renders it locally with zero latency,
// and streams lightweight JPEG frames to the Mac backend for MediaPipe face tracking, gestures, and lip hints.
// NEVER falls back to the Mac laptop webcam.

import { AnimatePresence, motion } from 'motion/react'
import { Camera, CameraOff, Hand, Loader2, Waves } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'

import { BACKEND_URL, getToken } from '@/lib/api'
import { useBackend } from '@/lib/backend'
import { cn } from '@/lib/utils'

import { Badge, Button, Dot } from './ui/kit'

const ACTIVE_LEVEL = 0.035
const GESTURE_TTL_MS = 2600

export function CameraView({ size = 'md', className }: { size?: 'md' | 'lg'; className?: string }) {
  const { consent, mouth, gesture, lip, setConsent, busy, link } = useBackend()
  const [now, setNow] = useState(() => Date.now())
  const videoRef = useRef<HTMLVideoElement>(null)
  const [hasLocalCamera, setHasLocalCamera] = useState<boolean>(false)
  const [starting, setStarting] = useState<boolean>(false)
  const [cameraError, setCameraError] = useState<string | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const wsRef = useRef<WebSocket | null>(null)
  const timerRef = useRef<number | null>(null)
  const on = consent.camera

  useEffect(() => {
    if (!gesture) return
    const id = window.setInterval(() => setNow(Date.now()), 400)
    return () => window.clearInterval(id)
  }, [gesture])

  const startLocalCamera = useCallback(async () => {
    if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      setCameraError('Camera API is not supported in this environment.')
      setHasLocalCamera(false)
      return
    }

    setStarting(true)
    setCameraError(null)

    // Sequential constraints fallback for Android front camera
    const constraintList: MediaStreamConstraints[] = [
      { video: { facingMode: 'user', width: { ideal: 640 }, height: { ideal: 480 } }, audio: false },
      { video: { facingMode: 'user' }, audio: false },
      { video: true, audio: false },
    ]

    let stream: MediaStream | null = null
    let lastErr: unknown = null

    for (const c of constraintList) {
      try {
        stream = await navigator.mediaDevices.getUserMedia(c)
        if (stream) break
      } catch (err) {
        lastErr = err
      }
    }

    if (!stream) {
      console.warn('Camera acquisition failed:', lastErr)
      setStarting(false)
      setHasLocalCamera(false)
      setCameraError('Please allow camera permission in phone settings or tap to allow.')
      return
    }

    // Clean up previous stream if any
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop())
    }
    streamRef.current = stream

    if (videoRef.current) {
      videoRef.current.srcObject = stream
      videoRef.current.play().catch(() => undefined)
    }

    setHasLocalCamera(true)
    setStarting(false)
    setCameraError(null)

    // Connect WebSocket for streaming JPEG frames to backend
    if (wsRef.current) {
      try { wsRef.current.close() } catch { /* ignore */ }
    }

    const wsProtocol = BACKEND_URL.startsWith('https') ? 'wss:' : 'ws:'
    const wsHost = BACKEND_URL.replace(/^https?:\/\//, '')
    const token = getToken()
    const wsUrl = `${wsProtocol}//${wsHost}/ws/camera${token ? `?token=${encodeURIComponent(token)}` : ''}`

    try {
      const ws = new WebSocket(wsUrl)
      ws.binaryType = 'arraybuffer'
      wsRef.current = ws
    } catch {
      wsRef.current = null
    }

    const canvas = document.createElement('canvas')
    canvas.width = 320
    canvas.height = 240
    const ctx = canvas.getContext('2d')
    let inFlight = false

    if (timerRef.current) window.clearInterval(timerRef.current)

    // Extract frames at ~12 FPS
    timerRef.current = window.setInterval(() => {
      const vid = videoRef.current
      if (!vid || vid.readyState < 2 || inFlight || !ctx) return

      try {
        ctx.drawImage(vid, 0, 0, canvas.width, canvas.height)
        canvas.toBlob(
          async (blob) => {
            if (!blob) return
            const ws = wsRef.current
            if (ws && ws.readyState === WebSocket.OPEN && ws.bufferedAmount === 0) {
              const buf = await blob.arrayBuffer()
              if (ws.readyState === WebSocket.OPEN) {
                ws.send(buf)
              }
            } else {
              inFlight = true
              try {
                await fetch(`${BACKEND_URL}/backend/camera/frame`, {
                  method: 'POST',
                  body: blob,
                  headers: token ? { 'x-ps16-token': token } : {},
                })
              } catch {
                // ignore network drops
              } finally {
                inFlight = false
              }
            }
          },
          'image/jpeg',
          0.6,
        )
      } catch {
        // ignore canvas extraction errors
      }
    }, 80)
  }, [])

  // Auto-start camera when consent is enabled
  useEffect(() => {
    if (on) {
      startLocalCamera()
    } else {
      setHasLocalCamera(false)
      setStarting(false)
      if (timerRef.current) window.clearInterval(timerRef.current)
      if (wsRef.current) {
        try { wsRef.current.close() } catch { /* ignore */ }
      }
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop())
        streamRef.current = null
      }
      if (videoRef.current) {
        videoRef.current.srcObject = null
      }
    }

    return () => {
      if (timerRef.current) window.clearInterval(timerRef.current)
      if (wsRef.current) {
        try { wsRef.current.close() } catch { /* ignore */ }
      }
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop())
        streamRef.current = null
      }
    }
  }, [on, startLocalCamera])

  const freshGesture = gesture && now - gesture.at < GESTURE_TTL_MS ? gesture : null
  const face = mouth?.face_present
  const level = Math.min(1, (mouth?.level ?? 0) / (ACTIVE_LEVEL * 2.5))

  return (
    <div className={cn('relative overflow-hidden rounded-2xl border border-line bg-[#0e1215]', size === 'lg' ? 'aspect-video' : 'aspect-[4/3]', className)}>
      {/* Video element is permanently attached to avoid DOM re-creation flickering */}
      <video
        ref={videoRef}
        autoPlay
        playsInline
        muted
        className={cn('size-full -scale-x-100 object-cover', !hasLocalCamera && 'hidden')}
      />

      {!on ? (
        <Overlay icon={<CameraOff className="size-6" />} title="Camera is off" body="Turn on camera to enable gesture and mouth tracking on your phone.">
          <Button variant="primary" size="sm" loading={busy === 'consent:camera'} onClick={() => setConsent('camera', true)} disabled={link === 'offline'}>
            <Camera className="size-4" /> Turn on camera
          </Button>
        </Overlay>
      ) : starting ? (
        <Overlay icon={<Loader2 className="size-6 animate-spin" />} title="Starting Phone Camera" body="Connecting to your device front camera…">
          <span className="text-xs text-white/50">Allow camera permission if prompted</span>
        </Overlay>
      ) : !hasLocalCamera ? (
        <Overlay
          icon={<Camera className="size-6 text-butter-ink" />}
          title={cameraError ? 'Phone Camera Permission Needed' : 'Phone Camera Ready'}
          body={cameraError ?? 'Tap below to activate your phone’s front camera.'}
        >
          <Button variant="primary" size="sm" onClick={startLocalCamera}>
            <Camera className="size-4" /> Allow Phone Camera
          </Button>
        </Overlay>
      ) : null}

      {on && hasLocalCamera && (
        <>
          <div className="pointer-events-none absolute inset-x-3 top-3 flex flex-wrap items-center gap-2">
            <Badge tone={face ? 'sage' : 'butter'} className="backdrop-blur-sm">
              <Dot tone={face ? 'sage' : 'butter'} pulse={!face} />
              {mouth ? (face ? 'Face found' : 'Looking for your face') : 'Starting tracking'}
            </Badge>
            {face && mouth?.yaw_deg !== null && mouth?.yaw_deg !== undefined && Math.abs(mouth.yaw_deg) > 25 && (
              <Badge tone="butter">Turn toward the camera</Badge>
            )}
            {lip && (
              <Badge tone={lip.status === 'ok' ? 'butter' : 'neutral'} className="max-w-full truncate">
                Lips: {lip.status === 'ok' ? `“${lip.text}” (weak hint)` : lip.status === 'unavailable' ? 'not installed' : 'unclear'}
              </Badge>
            )}
          </div>

          <AnimatePresence>
            {freshGesture && (
              <motion.div
                key={freshGesture.at}
                initial={{ opacity: 0, y: 8, filter: 'blur(4px)' }}
                animate={{ opacity: 1, y: 0, filter: 'blur(0px)' }}
                exit={{ opacity: 0, transition: { duration: 0.15 } }}
                transition={{ duration: 0.25, ease: [0.16, 1, 0.3, 1] }}
                className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2"
                role="status"
              >
                <div className="flex items-center gap-2 rounded-2xl bg-lavender px-4 py-3 text-lavender-ink shadow-lift">
                  <Hand className="size-5" aria-hidden />
                  <span className="text-lg font-bold">{freshGesture.word ?? prettyToken(freshGesture.token)}</span>
                  {!freshGesture.word && <span className="text-xs font-bold opacity-80">not in your lexicon</span>}
                </div>
              </motion.div>
            )}
          </AnimatePresence>

          <div className="absolute inset-x-3 bottom-3 flex items-center gap-3 rounded-xl bg-black/55 px-3 py-2 text-white backdrop-blur-sm">
            <Waves className="size-4 shrink-0" aria-hidden />
            <span className="text-xs font-bold">{mouth?.active ? 'Mouth moving' : 'Mouth still'}</span>
            <div className="relative h-1.5 flex-1 overflow-hidden rounded-full bg-white/20" aria-hidden>
              <div className="absolute inset-y-0 left-0 rounded-full bg-[#a8d5b6] transition-[width] duration-200" style={{ width: `${level * 100}%` }} />
              <div className="absolute inset-y-0 w-px bg-white/70" style={{ left: `${(1 / 2.5) * 100}%` }} />
            </div>
            <span className="sr-only" aria-live="polite">{mouth?.active ? 'Mouth movement detected' : ''}</span>
          </div>
        </>
      )}
    </div>
  )
}

function Overlay({ icon, title, body, children }: { icon: React.ReactNode; title: string; body: string; children?: React.ReactNode }) {
  return (
    <div className="absolute inset-0 grid grid-cols-1 place-items-center bg-[radial-gradient(120%_90%_at_50%_0%,#26313a_0%,#0e1215_70%)] p-6 text-center text-white">
      <div className="flex max-w-xs flex-col items-center gap-3">
        <span className="grid grid-cols-1 size-12 place-items-center rounded-2xl bg-white/10">{icon}</span>
        <p className="text-base font-bold">{title}</p>
        <p className="text-sm text-white/75">{body}</p>
        {children}
      </div>
    </div>
  )
}

export function prettyToken(token: string): string {
  const [label, hand] = token.split('|')
  return `${label.replace(/_/g, ' ')}${hand && hand !== '*' ? ` · ${hand.toLowerCase()} hand` : ''}`
}
