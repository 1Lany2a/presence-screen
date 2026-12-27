"""Single source for desktop, taskbar and tray artwork."""
from functools import lru_cache

from PIL import Image, ImageDraw

SIZE = 256


@lru_cache(maxsize=24)
def draw(dark=False, size=SIZE, accent=(46, 204, 113), paused=False) -> Image.Image:
    base, ink = "#1c1e22", "#e2e8f0"
    if dark:
        base, ink = ink, base
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((16, 16, 240, 240), radius=48, fill=base)
    # monitor body
    d.rounded_rectangle((44, 58, 212, 166), radius=12, outline=ink, width=10)
    # stand
    d.rectangle((116, 166, 140, 190), fill=ink)
    d.rounded_rectangle((88, 192, 168, 204), radius=6, fill=ink)
    # "nobody here" green dot turning things off
    d.ellipse((176, 44, 228, 96), fill=accent)
    d.ellipse((190, 58, 214, 82), fill=base)
    if paused:
        for x in (104, 134):
            d.rectangle((x, 84, x+16, 140), fill=ink)
    return img if size == SIZE else img.resize((size, size), Image.Resampling.LANCZOS)
