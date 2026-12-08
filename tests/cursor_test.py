"""Check the cursor shown over the blur overlay (should be the normal arrow)."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen.blur import BlurOverlay, enable_dpi_awareness  # noqa: E402

u = ctypes.windll.user32


class CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", wintypes.POINT),
    ]


def cursor_handle() -> int:
    info = CURSORINFO()
    info.cbSize = ctypes.sizeof(CURSORINFO)
    u.GetCursorInfo(ctypes.byref(info))
    return info.hCursor or 0


def jiggle() -> None:
    u.mouse_event(0x0001, 1, 0, 0, 0)
    time.sleep(0.05)
    u.mouse_event(0x0001, -1, 0, 0, 0)


def main() -> int:
    enable_dpi_awareness()
    arrow = u.LoadCursorW(None, 32512)
    overlay = BlurOverlay()
    if not overlay.start():
        print("overlay start failed")
        return 1

    jiggle()
    time.sleep(0.2)
    before = cursor_handle()
    print(f"arrow={arrow}  before blur={before}")

    overlay.show()
    time.sleep(0.7)
    jiggle()
    time.sleep(0.3)
    during = cursor_handle()
    print(f"while blurred={during}  (arrow? {during == arrow})")

    overlay.hide()
    time.sleep(0.5)
    jiggle()
    time.sleep(0.2)
    after = cursor_handle()
    print(f"after hide={after}")

    overlay.stop()
    ok = during == arrow
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
