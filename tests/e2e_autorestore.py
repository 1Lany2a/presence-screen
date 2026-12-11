"""Auto-restore: a face that appears again must bring the screen back.

    .venv\\Scripts\\python.exe tests\\e2e_autorestore.py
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

off_calls: list[float] = []
wake_calls: list[float] = []
screen_mod.monitor_off = lambda timeout_ms=2000: (off_calls.append(time.time()), True)[1]
screen_mod.wake_display = lambda: wake_calls.append(time.time())
screen_mod.last_input_idle_seconds = lambda: 999.0
screen_mod.last_input_tick = lambda: 4321  # no real user input during this test


class FakeCamera:
    open_error = None

    def __init__(self) -> None:
        self.frame = np.full((480, 640, 3), 110, dtype=np.uint8)

    def latest(self, max_age: float = 3.0):
        return self.frame, time.monotonic()

    def close(self) -> None:
        pass


class SwitchDetector:
    confidence = 0.6

    def __init__(self) -> None:
        self.present = False

    def detect(self, frame) -> Detection:  # noqa: ANN001
        return Detection(self.present)


def run_case(auto_restore: bool) -> tuple[int, int, State]:
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action="off",
        auto_restore=auto_restore,
        absence_seconds=1.0,
        startup_grace_seconds=0.2,
        min_off_interval_seconds=0.5,
        input_guard_seconds=0.0,
        dark_threshold=0.0,
    )
    cfg["detector"]["interval_sec"] = 0.2

    off_calls.clear()
    wake_calls.clear()
    detector = SwitchDetector()
    controller = PresenceController(cfg, FakeCamera(), detector)
    controller.start()
    time.sleep(2.2)  # absent -> conceal
    concealed = len(off_calls)
    detector.present = True
    time.sleep(1.2)
    state, wakes = controller.state, len(wake_calls)
    controller.stop()
    controller.join(2.0)
    if state is State.HIDDEN:
        assert len(wake_calls) == wakes + 1, "Stopping the controller wakes the display"
    return concealed, wakes, state


def main() -> int:
    concealed, wakes, state = run_case(True)
    print(f"auto_restore=on : concealed={concealed} wake_calls={wakes} state={state.name}")
    ok1 = concealed >= 1 and wakes == 1 and state is State.PRESENT

    concealed2, wakes2, state2 = run_case(False)
    print(f"auto_restore=off: concealed={concealed2} wake_calls={wakes2} state={state2.name}")
    ok2 = concealed2 >= 1 and wakes2 == 0 and state2 is State.HIDDEN

    ok = ok1 and ok2
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
