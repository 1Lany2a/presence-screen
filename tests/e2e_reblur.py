"""Distance mode must re-blur a *cached* snapshot, not re-grab the screen.

    .venv\\Scripts\\python.exe tests\\e2e_reblur.py

Runs entirely off-screen: no overlay window is ever created, only the rendering
path (capture once -> blur at a new radius -> slide between steps) is exercised.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

from presence_screen import blur as blur_mod  # noqa: E402


def check_frames(overlay, grabs: dict) -> bool:
    overlay._capture()
    first = grabs["n"]
    width, height = overlay._size
    print(f"captured {width}x{height} with {first} grab(s)")

    radii = (0.0, 6.0, 13.0, 34.0)
    frames = {r: overlay._frame(r, 1.0, "") for r in radii}
    print(f"rendered {len(frames)} frames, grabs still {grabs['n']}")

    same_len = all(len(f) == width * height * 4 for f in frames.values())
    no_regrab = grabs["n"] == first
    arr = {r: np.frombuffer(f, np.uint8).reshape(height, width, 4) for r, f in frames.items()}
    alpha_ok = all(int(a[..., 3].min()) == 255 for a in arr.values())

    def spread(img):
        return float(img[::8, ::8, 1].std())

    weak, strong, clear = spread(arr[6.0]), spread(arr[34.0]), spread(arr[0.0])
    monotonic = clear > weak > strong
    print(f"- payload size ok       : {same_len}")
    print(f"- no re-grab per frame  : {no_regrab}")
    print(f"- alpha stays opaque    : {alpha_ok}")
    print(f"- blur gets stronger    : {monotonic} (spread {clear:.1f} > {weak:.1f} > {strong:.1f})")

    dimmed = np.frombuffer(overlay._frame(13.0, 0.5, ""), np.uint8).reshape(height, width, 4)
    dim_ok = (
        int(dimmed[..., 3].min()) == 255
        and dimmed[..., 1].mean() < arr[13.0][..., 1].mean() * 0.75
    )
    print(f"- dim keeps alpha solid : {dim_ok}")
    return same_len and no_regrab and alpha_ok and monotonic and dim_ok


def check_slide(overlay) -> bool:
    """A transition can reverse from its latest rendered radius."""
    overlay._hwnd = 1
    overlay._visible = True
    overlay._bits = object()  # _apply_level is stubbed, only its guard needs this
    overlay._cur_radius = 6.0
    with patch.object(blur_mod, "_user32"), patch.object(overlay, "_apply_level"):
        overlay.set_level(34.0, animate_ms=450)
        with patch.object(time, "monotonic", return_value=1.0):
            overlay._start_level(1)
        with patch.object(time, "monotonic", return_value=1.15):
            overlay._on_level_timer(1)
        first_radius = overlay._cur_radius

        overlay.set_level(13.0, animate_ms=340)
        with patch.object(time, "monotonic", return_value=1.25):
            overlay._on_level_timer(1)  # draw another frame before the new request is handled
            reversal_radius = overlay._cur_radius
            overlay._start_level(1)
            overlay._on_level_timer(1)
        assert overlay._cur_radius == reversal_radius

        with patch.object(time, "monotonic", return_value=1.42):
            overlay._on_level_timer(1)
        return_radius = overlay._cur_radius
        with patch.object(time, "monotonic", return_value=1.60):
            overlay._on_level_timer(1)
    return (
        6.0 < first_radius < reversal_radius < 34.0
        and 13.0 < return_radius < reversal_radius
        and overlay._cur_radius == 13.0
    )


def main() -> int:
    grabs = {"n": 0}
    pixels = np.random.default_rng(5).integers(0, 256, size=(360, 640, 3), dtype=np.uint8)

    def counting_grab(*a, **k):
        grabs["n"] += 1
        return Image.fromarray(pixels)

    with patch.object(blur_mod.ImageGrab, "grab", side_effect=counting_grab):
        overlay = blur_mod.BlurOverlay(radius=40, downscale=8, dim=0.86, hint="hint")
        frames_ok = check_frames(overlay, grabs)
        slide_ok = check_slide(overlay)
        ok = frames_ok and slide_ok
        print(f"- smooth retargeting    : {slide_ok}")
        print("RESULT:", "ok" if ok else "FAIL")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
