from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "f_new" / "android" / "app" / "src" / "main" / "res"
MASTER_ICON = ROOT / "scripts" / "master-icon.png"
MASTER_FG = ROOT / "scripts" / "master-fg.png"

MIPMAP_SIZES = {
    "mipmap-mdpi": (48, 108),
    "mipmap-hdpi": (72, 162),
    "mipmap-xhdpi": (96, 216),
    "mipmap-xxhdpi": (144, 324),
    "mipmap-xxxhdpi": (192, 432),
}

def make_round(img: Image.Image) -> Image.Image:
    w, h = img.size
    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, w, h), fill=255)
    rounded = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rounded.paste(img, (0, 0), mask=mask)
    return rounded

def main():
    icon_src = Image.open(MASTER_ICON).convert("RGBA")
    fg_src = Image.open(MASTER_FG).convert("RGBA")

    # Save to public for web/pwa
    pub = ROOT / "f_new" / "public"
    icon_src.resize((512, 512), Image.Resampling.LANCZOS).save(pub / "icon-512.png")
    icon_src.resize((192, 192), Image.Resampling.LANCZOS).save(pub / "icon-192.png")

    for folder, (icon_sz, fg_sz) in MIPMAP_SIZES.items():
        dir_path = RES / folder
        dir_path.mkdir(parents=True, exist_ok=True)

        # Standard launcher icon
        resized_icon = icon_src.resize((icon_sz, icon_sz), Image.Resampling.LANCZOS)
        resized_icon.save(dir_path / "ic_launcher.png", "PNG")

        # Round launcher icon
        round_icon = make_round(resized_icon)
        round_icon.save(dir_path / "ic_launcher_round.png", "PNG")

        # Adaptive foreground
        resized_fg = fg_src.resize((fg_sz, fg_sz), Image.Resampling.LANCZOS)
        resized_fg.save(dir_path / "ic_launcher_foreground.png", "PNG")

        print(f"Generated {folder}: {icon_sz}px icon, {fg_sz}px foreground")

    # Update background color for adaptive icons
    colors_xml = RES / "values" / "ic_launcher_background.xml"
    colors_xml.parent.mkdir(parents=True, exist_ok=True)
    colors_xml.write_text('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n    <color name="ic_launcher_background">#0b0f14</color>\n</resources>\n', encoding="utf-8")
    print("Updated ic_launcher_background to #0b0f14")

if __name__ == "__main__":
    main()

