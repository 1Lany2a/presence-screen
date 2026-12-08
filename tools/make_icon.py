"""Generate the application icon (settings window / desktop shortcut)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "app.ico"
SIZE = 256


def draw() -> Image.Image:
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((16, 16, 240, 240), radius=48, fill=(28, 30, 34, 255))
    # monitor body
    d.rounded_rectangle((44, 58, 212, 166), radius=12, outline=(226, 232, 240, 255), width=10)
    # stand
    d.rectangle((116, 166, 140, 190), fill=(226, 232, 240, 255))
    d.rounded_rectangle((88, 192, 168, 204), radius=6, fill=(226, 232, 240, 255))
    # "nobody here" green dot turning things off
    d.ellipse((176, 44, 228, 96), fill=(46, 204, 113, 255))
    d.ellipse((190, 58, 214, 82), fill=(28, 30, 34, 255))
    return img


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image = draw()
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    image.save(OUT, format="ICO", sizes=sizes)
    print("saved", OUT, OUT.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
