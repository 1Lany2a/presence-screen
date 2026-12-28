"""Black picture (covered lens / lights off) must respect recent input.

    .venv\\Scripts\\python.exe tests\\e2e_dark.py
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
from presence_screen.detector import Detection  # noqa: E402

calls: list[float] = []
screen_mod.monitor_off = lambda timeout_ms=2000: (calls.append(time.time()), True)[1]
screen_mod.last_input_idle_seconds = lambda: 0.1
screen_mod.last_input_tick = lambda: 100
screen_mod.wake_display = lambda: None


class FakeCamera:
    open_error = None

    def __init__(self) -> None:
        self.frame = np.zeros((480, 640, 3), dtype=np.uint8)

    def latest(self, max_age: float = 3.0):
        return self.frame, time.monotonic()

    def close(self) -> None:
        pass


class NobodyDetector:
    confidence = 0.6

    def detect(self, frame) -> Detection:  # noqa: ANN001
        return Detection(False)


def main() -> int:
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action="off",
        absence_seconds=1.0,
        startup_grace_seconds=0.2,
        min_off_interval_seconds=0.5,
        input_guard_seconds=0.0,
        dark_threshold=12.0,
        dark_grace_seconds=1.2,
    )
    cfg["detector"]["interval_sec"] = 0.2

    cam = FakeCamera()
    controller = PresenceController(cfg, cam, NobodyDetector())
    controller.start()

    time.sleep(2.6)
    print(f"black frame -> state={controller.state.name}, 关屏调用={len(calls)}")
    dark_ok = controller.state is State.DISARMED and not calls

    screen_mod.last_input_idle_seconds = lambda: 999.0
    cam.frame = np.random.default_rng(3).normal(120, 20, (480, 640, 3)).clip(0, 255).astype(np.uint8)  # 开灯（真实画面有噪点）
    deadline = time.monotonic() + 8.0  # recovery grace, absence countdown and off request
    while not calls and time.monotonic() < deadline:
        time.sleep(0.05)
    print(f"then absent-> state={controller.state.name}, 关屏调用={len(calls)}")
    light_ok = len(calls) >= 1

    controller.stop()
    controller.join(2.0)
    ok = dark_ok and light_ok
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
