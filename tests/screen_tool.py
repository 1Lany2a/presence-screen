"""Manual display-control probe.

    off    turn the monitors off right now
    nudge  move the mouse 1px and back, which wakes the monitors
    state  print the display power state for a few seconds
    idle   print seconds since the last keyboard/mouse input
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen import screen  # noqa: E402


def cmd_off() -> int:
    print("sending SC_MONITORPOWER=2 …")
    ok = screen.monitor_off()
    print("sent" if ok else "FAILED")
    return 0 if ok else 1


def cmd_nudge() -> int:
    user32 = __import__("ctypes").windll.user32
    for dx in (1, -1):
        user32.mouse_event(0x0001, dx, 0, 0, 0)  # MOUSEEVENTF_MOVE
        time.sleep(0.05)
    print("nudged the mouse (the display should wake up)")
    return 0


def cmd_state() -> int:
    watcher = screen.DisplayWatcher(on_change=lambda s: print("  state ->", s))
    if not watcher.start():
        print("FAIL: display state notifications unavailable")
        return 1
    for _ in range(10):
        print("state:", watcher.state)
        time.sleep(1)
    watcher.stop()
    return 0


def cmd_idle() -> int:
    for _ in range(5):
        print(f"idle: {screen.last_input_idle_seconds():.1f}s")
        time.sleep(1)
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "state"
    handlers = {"off": cmd_off, "nudge": cmd_nudge, "state": cmd_state, "idle": cmd_idle}
    if cmd not in handlers:
        print(__doc__)
        sys.exit(2)
    sys.exit(handlers[cmd]())
