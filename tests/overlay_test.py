"""Verify the blur overlay: renders, covers the screen, dismisses on mouse move.

    .venv\\Scripts\\python.exe tests\\overlay_test.py [out.png]
"""

from __future__ import annotations

import ctypes
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen.blur import (  # noqa: E402
    BlurOverlay,
    enable_dpi_awareness,
    virtual_screen,
)

from PIL import ImageGrab  # noqa: E402


def sharpness(image) -> float:
    gray = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    center = gray[h // 3 : 2 * h // 3, w // 3 : 2 * w // 3]
    return float(cv2.Laplacian(center, cv2.CV_64F).var())


def main() -> int:
    # never write a screenshot of the desktop into the repo
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "blur_preview.png"
    enable_dpi_awareness()
    print("virtual screen:", virtual_screen())

    overlay = BlurOverlay(radius=40, downscale=8, dim=0.86)
    if not overlay.start():
        print("FAIL: overlay window could not be created")
        return 1

    before = sharpness(ImageGrab.grab(all_screens=True))
    print(f"sharpness before: {before:.1f}")

    started = time.perf_counter()
    if not overlay.show():
        print("FAIL: overlay did not become visible")
        overlay.stop()
        return 1
    print(f"shown in {time.perf_counter() - started:.2f}s")

    time.sleep(0.8)
    u = ctypes.windll.user32
    rect = wintypes.RECT()
    u.GetWindowRect(overlay._hwnd, ctypes.byref(rect))
    print(
        "window rect:", rect.left, rect.top, rect.right, rect.bottom,
        "| topmost:", bool(u.GetWindowLongW(overlay._hwnd, -20) & 0x8),
    )

    covered = ImageGrab.grab(all_screens=True)
    after = sharpness(covered)
    print(f"sharpness while covered: {after:.1f}  (ratio {after / max(before, 1e-6):.3f})")
    covered.save(out)
    print("saved blurred snapshot:", out)

    overlay.hide()
    time.sleep(0.6)
    print("visible after hide:", overlay.is_visible())
    print(f"sharpness after hide: {sharpness(ImageGrab.grab(all_screens=True)):.1f}")

    # dismissal: a real mouse move over the overlay
    overlay.show()
    time.sleep(1.2)
    cur = wintypes.POINT()
    u.GetCursorPos(ctypes.byref(cur))
    u.mouse_event(0x0001, 60, 0, 0, 0)
    time.sleep(0.4)
    dismissed = not overlay.is_visible()
    u.mouse_event(0x0001, -60, 0, 0, 0)
    print("dismissed by mouse move:", dismissed)

    overlay.hide()
    overlay.stop()
    print("RESULT:", "ok" if dismissed and after < before * 0.5 else "check numbers above")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
