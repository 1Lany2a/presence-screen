"""Only the enrolled owner's face may wake the screen -- and the switch can turn
that off entirely.

Uses a stub recogniser (the real SFace model needs a photo of the user), so this
runs anywhere.

    .venv\\Scripts\\python.exe tests\\e2e_owner.py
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
from presence_screen.face import FaceInfo  # noqa: E402

screen_mod.last_input_idle_seconds = lambda: 0.0
screen_mod.last_input_tick = lambda: 7
screen_mod.monitor_off = lambda *a, **k: True
screen_mod.wake_display = lambda: wakes.append(1)
screen_mod.set_execution_state = lambda *a, **k: True
wakes: list[int] = []


class Camera:
    open_error = None
    frame = np.full((480, 640, 3), 110, dtype=np.uint8)

    def latest(self, max_age: float = 3.0):
        return self.frame, time.monotonic()

    def close(self) -> None:
        pass


class WhoIsThere:
    """``who`` = None (nobody) or 0.0 (stranger) / 1.0 (owner) as the feature."""

    confidence = 0.6
    last_faces: list = []

    def __init__(self) -> None:
        self.who: float | None = None

    def detect(self, frame) -> Detection:  # noqa: ANN001
        if self.who is None:
            self.last_faces = []
            return Detection(False)
        raw = np.zeros(15, dtype=np.float32)
        raw[0] = self.who
        box = Box(200, 120, 320, 260, 0.95)
        face = FaceInfo(box=box, score=0.95, yaw_dev=0.0, frontal=True,
                        landmarks=np.zeros((5, 2), np.float32), raw=raw)
        self.last_faces = [face]
        return Detection(True, [box])


class FakeRecognizer:
    threshold = 0.363

    def __init__(self) -> None:
        self.fail = False

    def feature(self, frame, raw):  # noqa: ANN001
        if self.fail:
            return None  # e.g. motion blur: cannot extract anything
        return np.asarray(raw, dtype=np.float32).copy()

    def matches(self, feature, owner) -> bool:  # noqa: ANN001
        return float(feature[0]) > 0.5


class Store:
    enrolled = True
    created = "test"
    feature = np.zeros(15, dtype=np.float32)
    feature[0] = 1.0


def wait_for(pred, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def run_case(require_owner: bool, who: float, fail: bool = False):
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action="off",
        absence_seconds=1.0,
        startup_grace_seconds=0.1,
        input_guard_seconds=0.0,
        dark_threshold=0.0,
        auto_restore=True,
        wake_hold_seconds=0.0,
    )
    cfg["recognition"] = {
        "identify_interval": 0.2,
        "require_owner": require_owner,
    }
    cfg["detector"]["interval_sec"] = 0.2

    det, rec = WhoIsThere(), FakeRecognizer()
    rec.fail = fail
    wakes.clear()
    c = PresenceController(
        cfg, Camera(), det, overlay=None,
        recognizer=rec, owner_store=Store(), hud=None,
    )
    c.start()
    concealed = wait_for(lambda: c.state is State.HIDDEN, 6.0)
    det.who = who
    time.sleep(2.0)
    state, detail, wake_count = c.state, c.detail, len(wakes)
    c.stop()
    c.join(2.0)
    return concealed, state, detail, wake_count


def main() -> int:
    ok = True

    concealed, state, detail, wakes_n = run_case(True, 0.0)
    good = concealed and state is State.HIDDEN and wakes_n == 0
    ok &= good
    print(f"strict + stranger : concealed={concealed} state={state.name} wakes={wakes_n} "
          f"detail={detail!r} -> {'ok' if good else 'FAIL'}")

    concealed, state, detail, wakes_n = run_case(True, 1.0)
    good = concealed and state is State.PRESENT and wakes_n == 1
    ok &= good
    print(f"strict + owner    : concealed={concealed} state={state.name} wakes={wakes_n} "
          f"detail={detail!r} -> {'ok' if good else 'FAIL'}")

    concealed, state, detail, wakes_n = run_case(True, 0.0, fail=True)
    good = concealed and state is State.HIDDEN and wakes_n == 0 and "认不出" in detail
    ok &= good
    print(f"strict + blurry   : concealed={concealed} state={state.name} wakes={wakes_n} "
          f"detail={detail!r} -> {'ok' if good else 'FAIL'}")

    concealed, state, detail, wakes_n = run_case(False, 0.0)
    good = concealed and state is State.PRESENT and wakes_n == 1
    ok &= good
    print(f"switch off+stranger: concealed={concealed} state={state.name} wakes={wakes_n} "
          f"detail={detail!r} -> {'ok' if good else 'FAIL'}")

    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
