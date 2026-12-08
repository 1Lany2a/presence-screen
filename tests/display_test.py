"""Verify SC_MONITORPOWER really turns the monitors off, and that input wakes them.

The screen goes black for a few seconds; the script then nudges the mouse and a
modifier key (no characters typed) to wake it again.

    .venv\\Scripts\\python.exe tests\\display_test.py
"""

from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen import screen  # noqa: E402

user32 = ctypes.windll.user32
VK_SHIFT = 0x10
KEYEVENTF_KEYUP = 0x0002


def nudge() -> None:
    """Minimal input that the OS accepts as user activity (wakes the display)."""
    for dx in (1, -1):
        user32.mouse_event(0x0001, dx, 0, 0, 0)
        time.sleep(0.05)
    user32.keybd_event(VK_SHIFT, 0, 0, 0)
    time.sleep(0.05)
    user32.keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0)


def wait_for(watcher, want: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if watcher.state == want:
            return True
        time.sleep(0.1)
    return watcher.state == want


def main() -> int:
    changes: list[int] = []
    watcher = screen.DisplayWatcher(on_change=lambda s: (changes.append(s), print("  event:", s)))
    if not watcher.start():
        print("display state notification unavailable")
        return 2

    # Registration usually delivers the current value immediately.
    for _ in range(20):
        if watcher.state is not None:
            break
        time.sleep(0.1)
    print("initial state:", watcher.state, "(1=on, 0=off, 2=dim)")

    print("turning the monitors off …")
    ok = screen.monitor_off()
    print("monitor_off sent:", ok)

    off_seen = wait_for(watcher, 0, 5.0) or wait_for(watcher, 2, 0.1)
    print("display reported OFF:", off_seen)

    time.sleep(1.0)
    print("nudging input to wake it …")
    nudge()
    on_seen = wait_for(watcher, 1, 8.0)
    print("display reported ON again:", on_seen)

    watcher.stop()
    print("events:", changes)
    if not off_seen:
        print("RESULT: monitor-off did not take effect")
        return 1
    print("RESULT: monitor-off works")
    return 0


if __name__ == "__main__":
    sys.exit(main())
