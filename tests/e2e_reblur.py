"""Distance mode must re-blur a *cached* snapshot, not re-grab the screen.

    .venv\\Scripts\\python.exe tests\\e2e_reblur.py

Runs entirely off-screen: no overlay window is ever created, only the rendering
path (capture once -> blur at a new radius -> slide between steps) is exercised.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from presence_screen import blur as blur_mod  # noqa: E402


def check_frames(overlay, grabs: dict, real_grab) -> bool:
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
    """Between two steps the radius must walk, not jump."""
    overlay._bits = object()  # _apply_level is stubbed, only its guard needs this
    seen: list[tuple[float, float]] = []
    real_apply = overlay._apply_level
    overlay._apply_level = lambda hwnd, r, d: seen.append((float(r), float(d)))
    try:
        overlay._level_from = (6.0, 1.0)
        overlay._level_to = (34.0, 1.0)
        overlay._level_ms = 340
        overlay._level_t0 = time.monotonic()
        mid = None
        for _ in range(60):
            overlay._on_level_timer(None)
            if mid is None and overlay._cur_radius > 12.0:
                mid = overlay._cur_radius
            if seen[-1][0] >= 33.999:
                break
            time.sleep(0.02)
        radii = [r for r, _ in seen]
        climbing = all(b >= a - 1e-6 for a, b in zip(radii, radii[1:]))
        reached = bool(radii) and abs(radii[-1] - 34.0) < 0.01
        stepped = len(radii) >= 4
        tracked = mid is not None and 6.0 < mid < 34.0
        print(f"slide 6 -> 34    : {len(radii)} frames, climbing={climbing}, "
              f"reached={reached}, live value tracked={tracked}")
        return climbing and reached and stepped and tracked
    finally:
        overlay._apply_level = real_apply


def main() -> int:
    grabs = {"n": 0}
    real_grab = blur_mod.ImageGrab.grab

    def counting_grab(*a, **k):
        grabs["n"] += 1
        return real_grab(*a, **k)

    blur_mod.ImageGrab.grab = counting_grab
    try:
        overlay = blur_mod.BlurOverlay(radius=40, downscale=8, dim=0.86, hint="hint")
        frames_ok = check_frames(overlay, grabs, real_grab)
        slide_ok = check_slide(overlay)
        ok = frames_ok and slide_ok
        print("RESULT:", "ok" if ok else "FAIL")
        return 0 if ok else 1
    finally:
        blur_mod.ImageGrab.grab = real_grab


if __name__ == "__main__":
    raise SystemExit(main())
