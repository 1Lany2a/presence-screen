"""Drive the state machine in blur mode with a fake camera (no real camera needed).

    .venv\\Scripts\\python.exe tests\\e2e_blur.py

The overlay shows for a few seconds, then a simulated key press must dismiss it.
"""

from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from presence_screen.blur import BlurOverlay, enable_dpi_awareness  # noqa: E402
from presence_screen.config import load_config  # noqa: E402
from presence_screen.controller import PresenceController, State  # noqa: E402
from presence_screen.detector import Detection  # noqa: E402
from presence_screen import screen as screen_mod  # noqa: E402

KEYEVENTF_KEYUP = 0x0002

# The person running the test is typing, so replace the system idle timer with a
# controllable one: 999 = "nobody touched the computer", 0 = "just pressed a key".
_fake_idle = {"value": 999.0}
screen_mod.last_input_idle_seconds = lambda: _fake_idle["value"]


class FakeCamera:
    open_error = None

    def __init__(self) -> None:
        # mid-grey, not black: a black picture now means "camera cannot see"
        # a real picture always has sensor noise: a flat fill now means "dead camera"
        self.frame = np.random.default_rng(2).normal(120, 20, (480, 640, 3)).clip(0, 255).astype(np.uint8)

    def latest(self, max_age: float = 3.0):
        return self.frame, time.monotonic()

    def close(self) -> None:
        pass


class NobodyDetector:
    confidence = 0.6

    def detect(self, frame) -> Detection:  # noqa: ANN001
        return Detection(False)


def main() -> int:
    enable_dpi_awareness()
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action="blur",
        absence_seconds=3.0,
        startup_grace_seconds=1.0,
        min_off_interval_seconds=1.0,
        input_guard_seconds=0.05,
    )
    cfg["detector"]["interval_sec"] = 0.2

    overlay = BlurOverlay(radius=40, downscale=8, dim=0.86)
    if not overlay.start():
        print("FAIL: overlay start")
        return 1

    states: list[str] = []
    controller = PresenceController(
        cfg, FakeCamera(), NobodyDetector(), watcher=None, overlay=overlay
    )
    controller.on_state = lambda st, detail: states.append(f"{st.name}:{detail}")
    controller.start()

    # wait for the blur to appear
    deadline = time.time() + 12
    while time.time() < deadline and not overlay.is_visible():
        time.sleep(0.1)
    print("overlay visible:", overlay.is_visible(), "| state:", controller.state.name)

    time.sleep(2.0)
    u = ctypes.windll.user32
    print("still visible after 2s:", overlay.is_visible())
    print("press a key to wake up ...")
    _fake_idle["value"] = 0.0
    u.keybd_event(0x10, 0, 0, 0)
    u.keybd_event(0x10, 0, KEYEVENTF_KEYUP, 0)

    deadline = time.time() + 5
    while time.time() < deadline and overlay.is_visible():
        time.sleep(0.1)
    print("overlay dismissed:", not overlay.is_visible(), "| state:", controller.state.name)

    time.sleep(1.0)
    controller.stop()
    controller.join(2.0)
    overlay.hide()
    overlay.stop()
    print("states:", " -> ".join(states))
    ok = not overlay.is_visible() and controller.state in (State.ABSENT, State.PRESENT)
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
