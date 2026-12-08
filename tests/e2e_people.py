"""Multi-person notice: >1 frontal face must raise an on-screen note (no popup).

A stub HUD records show()/hide() so no window appears during the test.

    .venv\\Scripts\\python.exe tests\\e2e_people.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from presence_screen import screen as screen_mod  # noqa: E402
from presence_screen.config import load_config  # noqa: E402
from presence_screen.controller import PresenceController, State  # noqa: E402
from presence_screen.detector import Box, Detection  # noqa: E402

screen_mod.last_input_idle_seconds = lambda: 0.0
screen_mod.last_input_tick = lambda: 1
screen_mod.monitor_off = lambda *a, **k: True
screen_mod.wake_display = lambda: None
screen_mod.set_execution_state = lambda *a, **k: True


class Camera:
    open_error = None
    frame = np.full((480, 640, 3), 110, dtype=np.uint8)

    def latest(self, max_age: float = 3.0):
        return self.frame, time.monotonic()

    def close(self) -> None:
        pass


class ManyFaces:
    """Reports ``self.count`` frontal faces."""

    confidence = 0.6
    last_faces: list = []

    def __init__(self) -> None:
        self.count = 1

    def detect(self, frame) -> Detection:  # noqa: ANN001
        boxes = [Box(100 + i * 90, 100, 170 + i * 90, 190, 0.9) for i in range(self.count)]
        self.last_faces = []
        return Detection(bool(boxes), boxes)


class Hud:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.hidden = 0
        self.visible = False

    def show(self, text: str) -> None:
        self.texts.append(text)
        self.visible = True

    def hide(self) -> None:
        self.hidden += 1
        self.visible = False


def wait_for(pred, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def main() -> int:
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action="blur",
        absence_seconds=60.0,
        startup_grace_seconds=0.1,
        input_guard_seconds=0.0,
        dark_threshold=0.0,
    )
    cfg["people"].update(multi_notice=True, notice_seconds=0.5, hold_seconds=0.6)
    cfg["detector"]["interval_sec"] = 0.1

    det, hud = ManyFaces(), Hud()
    c = PresenceController(cfg, Camera(), det, overlay=None, hud=hud)
    c.start()

    ok0 = wait_for(lambda: c.state is State.PRESENT, 4.0)
    print(f"start: state={c.state.name} faces={c.frontal_count} ok={ok0}")
    time.sleep(1.0)
    ok1 = not hud.texts
    print(f"one face: notices={hud.texts} ok={ok1}")

    det.count = 3
    ok2 = wait_for(lambda: bool(hud.texts), 4.0)
    print(f"three faces: notices={hud.texts} ok={ok2}")

    det.count = 1
    ok3 = wait_for(lambda: hud.hidden > 0, 5.0)
    print(f"back to one: hidden={hud.hidden} ok={ok3}")

    c.stop()
    c.join(2.0)
    ok = ok0 and ok1 and ok2 and ok3
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
