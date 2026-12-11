"""Regression: camera loss must not uncover the screen, keys must uncover it.

The old build skipped every recovery path while the camera was gone (``frame is
None -> return``), so on a laptop -- where the camera is powered down together
with the panel -- the screen stayed black until the lid was closed and opened.

Run: .venv\\Scripts\\python.exe tests\\e2e_cover_hold.py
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

# -- fake input plumbing ----------------------------------------------------
tick = [1000]
wakes = []
screen_mod.last_input_tick = lambda: tick[0]
screen_mod.last_input_idle_seconds = lambda: 999.0
screen_mod.wake_display = lambda: wakes.append(1)
screen_mod.monitor_off = lambda *a, **k: True
screen_mod.set_execution_state = lambda *a, **k: True


class Camera:
    open_error = None
    frame = np.full((480, 640, 3), 110, dtype=np.uint8)

    def latest(self, max_age: float = 3.0):
        return self.frame, time.monotonic()

    def close(self) -> None:
        pass


class Nobody:
    confidence = 0.6

    def detect(self, frame) -> Detection:  # noqa: ANN001
        return Detection(False)


class Overlay:
    def __init__(self) -> None:
        self.visible = False

    def show(self) -> bool:
        self.visible = True
        return True

    def hide(self) -> None:
        self.visible = False

    def is_visible(self) -> bool:
        return self.visible


class Watcher:
    def __init__(self, state: int) -> None:
        self.state = state


def wait_for(pred, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def test_blur_camera_loss() -> bool:
    tick[0] = 5000
    wakes.clear()
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action="blur",
        absence_seconds=1.0,
        startup_grace_seconds=0.1,
        camera_error_grace_seconds=1.0,
        min_off_interval_seconds=0.0,
        input_guard_seconds=0.0,
        dark_threshold=0.0,
        wake_hold_seconds=30.0,
    )
    cfg["detector"]["interval_sec"] = 0.1
    cam, overlay = Camera(), Overlay()
    c = PresenceController(cfg, cam, Nobody(), overlay=overlay)
    c.start()

    ok1 = wait_for(lambda: overlay.visible and c.state is State.HIDDEN, 6.0)
    print(f"[blur] concealed: {c.state.name} visible={overlay.visible} ok={ok1}")

    cam.frame = None  # the camera dies, exactly like a powered-down panel
    ok2 = wait_for(lambda: not c.camera_ok, 6.0)
    time.sleep(0.4)
    print(f"[blur] camera lost: state={c.state.name} visible={overlay.visible} "
          f"camera_ok={c.camera_ok} status={c.status_text()!r}")
    ok2 = ok2 and overlay.visible and c.state is State.HIDDEN

    tick[0] += 1  # the user presses a key
    ok3 = wait_for(lambda: not overlay.visible and c.state is State.DISARMED, 4.0)
    print(f"[blur] after key press: state={c.state.name} visible={overlay.visible} ok={ok3}")

    cam.frame = Camera.frame
    c.stop()
    c.join(2.0)
    return ok1 and ok2 and ok3


def test_off_camera_loss() -> bool:
    tick[0] = 9000
    wakes.clear()
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action="off",
        absence_seconds=1.0,
        startup_grace_seconds=0.1,
        camera_error_grace_seconds=1.0,
        min_off_interval_seconds=0.0,
        input_guard_seconds=0.0,
        dark_threshold=0.0,
        wake_hold_seconds=30.0,
    )
    cfg["detector"]["interval_sec"] = 0.1
    cam = Camera()
    c = PresenceController(cfg, cam, Nobody(), watcher=Watcher(0), overlay=None)
    c.start()

    ok1 = wait_for(lambda: c.state is State.HIDDEN, 6.0)
    print(f"[off] concealed: {c.state.name} ok={ok1}")

    cam.frame = None
    ok2 = wait_for(lambda: not c.camera_ok, 6.0)
    time.sleep(0.4)
    print(f"[off] camera lost: state={c.state.name} camera_ok={c.camera_ok} "
          f"status={c.status_text()!r}")
    ok2 = ok2 and c.state is State.HIDDEN

    tick[0] += 1
    ok3 = wait_for(lambda: c.state is State.DISARMED and wakes, 4.0)
    print(f"[off] after key press: state={c.state.name} wake_calls={len(wakes)} ok={ok3}")

    cam.frame = Camera.frame  # the camera comes back with the panel
    # ... and the 30 s hold must stop it from blacking out again immediately
    time.sleep(3.0)
    ok4 = c.state is State.PRESENT and c.camera_ok
    print(f"[off] 3 s later (hold active): state={c.state.name} ok={ok4}")

    c.stop()
    c.join(2.0)
    return ok1 and ok2 and ok3 and ok4


def main() -> int:
    print("== blur mode ==")
    a = test_blur_camera_loss()
    print("== off mode ==")
    b = test_off_camera_loss()
    ok = a and b
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
