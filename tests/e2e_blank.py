"""A switched-off camera sends a constant frame -- use input idle time.

Measured on the target laptop: with the camera disabled every pixel is exactly
12 with std 0.0, which used to slip past `mean >= dark_threshold` and made the
app blur the screen because "nobody" was detected.

    .venv\\Scripts\\python.exe tests\\e2e_blank.py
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

screen_mod.last_input_idle_seconds = lambda: 999.0
screen_mod.last_input_tick = lambda: 123
screen_mod.monitor_off = lambda *a, **k: (off_calls.append(1), True)[1]
screen_mod.wake_display = lambda: None
screen_mod.set_execution_state = lambda *a, **k: True
off_calls: list[int] = []

BLANK = np.full((480, 640, 3), 12, dtype=np.uint8)  # what a closed camera sends
# a real picture always carries sensor noise; a flat fill would look like a
# dead camera to the zero-variance test (and that is exactly the point)
NORMAL = np.random.default_rng(1).normal(110, 22, (480, 640, 3)).clip(0, 255).astype(np.uint8)
DARK_NOISY = np.random.default_rng(0).normal(9, 4, (480, 640, 3)).clip(0, 255).astype(np.uint8)


class Camera:
    open_error = None

    def __init__(self) -> None:
        self.frame = NORMAL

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


def wait_for(pred, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def base_cfg(action: str):
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action=action,
        absence_seconds=1.0,
        startup_grace_seconds=0.1,
        camera_error_grace_seconds=8.0,
        min_off_interval_seconds=0.0,
        input_guard_seconds=0.0,
        dark_threshold=12.0,
        dark_grace_seconds=1.0,
        wake_hold_seconds=0.0,
    )
    cfg["detector"]["interval_sec"] = 0.2
    return cfg


def case_blank_uses_idle_guard() -> bool:
    off_calls.clear()
    screen_mod.last_input_idle_seconds = lambda: 0.1
    cam = Camera()
    cam.frame = BLANK
    c = PresenceController(base_cfg("off"), cam, Nobody())
    c.start()
    ok = wait_for(lambda: c.state is State.DISARMED, 5.0)
    time.sleep(2.0)
    ok = ok and c.state is State.DISARMED and not off_calls and not c.camera_ok
    screen_mod.last_input_idle_seconds = lambda: 999.0
    ok = ok and wait_for(lambda: bool(off_calls), 4.0)
    print(f"[off] blank frame      : state={c.state.name} off_calls={len(off_calls)} "
          f"camera_ok={c.camera_ok} detail={c.detail!r} -> {'ok' if ok else 'FAIL'}")
    c.stop()
    c.join(2.0)
    return ok


def case_blank_keeps_existing_cover() -> bool:
    screen_mod.last_input_idle_seconds = lambda: 999.0
    cam, overlay = Camera(), Overlay()
    c = PresenceController(base_cfg("blur"), cam, Nobody(), overlay=overlay)
    c.start()
    concealed = wait_for(lambda: overlay.visible and c.state is State.HIDDEN, 6.0)
    cam.frame = BLANK  # camera switched off while already blurred
    time.sleep(2.5)
    ok = concealed and overlay.visible and c.state is State.HIDDEN and not c.camera_ok
    print(f"[blur] keep cover      : concealed={concealed} visible={overlay.visible} "
          f"state={c.state.name} camera_ok={c.camera_ok} detail={c.detail!r} "
          f"-> {'ok' if ok else 'FAIL'}")
    c.stop()
    c.join(2.0)
    return ok


def case_dark_room_uses_idle_guard() -> bool:
    off_calls.clear()
    screen_mod.last_input_idle_seconds = lambda: 0.1
    cam = Camera()
    cam.frame = DARK_NOISY
    c = PresenceController(base_cfg("off"), cam, Nobody())
    c.start()
    ok = wait_for(lambda: c.state is State.DISARMED, 6.0)
    time.sleep(1.5)
    ok = ok and not off_calls
    screen_mod.last_input_idle_seconds = lambda: 999.0
    ok = ok and wait_for(lambda: bool(off_calls), 4.0)
    print(f"[off] dark noisy room  : state={c.state.name} off_calls={len(off_calls)} "
          f"detail={c.detail!r} -> {'ok' if ok else 'FAIL'}")
    c.stop()
    c.join(2.0)
    return ok


def main() -> int:
    results = [
        case_blank_uses_idle_guard(),
        case_blank_keeps_existing_cover(),
        case_dark_room_uses_idle_guard(),
    ]
    ok = all(results)
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
