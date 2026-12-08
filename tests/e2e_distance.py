"""Distance-driven blur: the further the face, the stronger the blur + dim.

    .venv\\Scripts\\python.exe tests\\e2e_distance.py

Two things are checked here, both regressions we actually hit:

* the overlay is captured **once** per cover -- changing step only re-blurs the
  cached snapshot (no second screenshot while the user is in front of it);
* a face that disappears and comes back is re-evaluated, so the screen does not
  stay stuck at the darkest step ("一降到底").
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
from presence_screen.distance import DistanceTracker  # noqa: E402
from presence_screen.face import FaceInfo  # noqa: E402

screen_mod.last_input_idle_seconds = lambda: 999.0
screen_mod.last_input_tick = lambda: 55
screen_mod.monitor_off = lambda *a, **k: True
screen_mod.wake_display = lambda: None
screen_mod.set_execution_state = lambda *a, **k: True

FRAME = np.random.default_rng(9).normal(110, 22, (480, 640, 3)).clip(0, 255).astype(np.uint8)


class Camera:
    open_error = None

    def latest(self, max_age: float = 3.0):
        return FRAME, time.monotonic()

    def close(self) -> None:
        pass


class FaceOfWidth:
    """Shows one frontal face whose box width we control (0 = nobody)."""

    confidence = 0.6
    last_faces: list = []

    def __init__(self, width: float) -> None:
        self.width = width
        self.last_faces = []

    def detect(self, frame) -> Detection:  # noqa: ANN001
        w = self.width
        if w <= 0:
            self.last_faces = []
            return Detection(False, [])
        box = Box(320 - w / 2, 120, 320 + w / 2, 120 + w * 1.2, 0.95)
        face = FaceInfo(box=box, score=0.95, yaw_dev=0.0, frontal=True,
                        landmarks=np.zeros((5, 2), np.float32), raw=np.zeros(15, np.float32))
        self.last_faces = [face]
        return Detection(True, [box])


class Dimmer:
    available = True

    def __init__(self) -> None:
        self.factor = 1.0
        self.history: list[float] = []

    def set(self, f: float) -> None:
        self.factor = float(f)
        self.history.append(round(float(f), 2))

    def fade_to(self, target: float, ms: int) -> None:
        self.factor = float(target)
        self.history.append(round(float(target), 2))


class Overlay:
    fade_in_ms = 300

    def __init__(self) -> None:
        self.visible = False
        self.radius = 0.0
        self.dim = 1.0
        self.shows: list[tuple[float, float]] = []
        self.levels: list[tuple[float, float, int]] = []

    def show(self, black=False, radius=None, dim=None, hint=None) -> bool:  # noqa: ANN001
        self.visible = True
        self.radius = 40.0 if radius is None else float(radius)
        self.dim = 1.0 if dim is None else float(dim)
        self.shows.append((self.radius, self.dim))
        return True

    def set_level(self, radius: float, dim=None, animate_ms: int = 320, hint: str = "") -> None:
        self.radius = float(radius)
        self.dim = self.dim if dim is None else float(dim)
        self.levels.append((self.radius, self.dim, int(animate_ms)))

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


def main() -> int:
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        action="distance",
        absence_seconds=1.0,
        startup_grace_seconds=0.1,
        input_guard_seconds=0.0,
        dark_threshold=0.0,
        wake_hold_seconds=0.0,
        min_off_interval_seconds=0.0,
    )
    cfg["behavior"]["blur"].update(radius=40)
    cfg["detector"]["interval_sec"] = 0.2

    det, overlay = FaceOfWidth(120.0), Overlay()
    dimmer = Dimmer()
    tracker = DistanceTracker(None, baseline_m=0.7)
    c = PresenceController(
        cfg, Camera(), det, overlay=overlay, distance=tracker, brightness=dimmer
    )
    c.start()

    ok0 = wait_for(lambda: c.state is State.PRESENT, 4.0)
    ok1 = wait_for(lambda: c.calibrate_distance(), 3.0)
    print(f"calibrated: {ok1} (face 120px = 0.70m) note={c.distance_note!r}")

    time.sleep(1.5)
    near_clear = not overlay.visible
    print(f"at base distance : visible={overlay.visible} level={c._distance_level} "
          f"-> {'ok' if near_clear else 'FAIL'}")

    # step back to ~2.1 m: the strongest step
    det.width = 40.0
    ok2 = wait_for(lambda: overlay.visible and overlay.radius >= 30, 8.0)
    far_dim = dimmer.factor
    print(f"stepped back     : visible={overlay.visible} radius={overlay.radius:.0f} "
          f"level={c._distance_level} dim={far_dim:.2f} shows={len(overlay.shows)} "
          f"-> {'ok' if ok2 and far_dim < 0.62 else 'FAIL'}")

    # one step closer: must re-blur the SAME snapshot, with a slide
    det.width = 60.0
    ok3 = wait_for(lambda: c._distance_level == 3, 6.0)
    slid = bool(overlay.levels) and overlay.levels[-1][2] > 0
    print(f"one step closer  : level={c._distance_level} radius={overlay.radius:.0f} "
          f"set_level={overlay.levels[-1:] and overlay.levels[-1]} shows={len(overlay.shows)} "
          f"-> {'ok' if ok3 and slid and abs(overlay.radius - 22) < 1 else 'FAIL'}")
    ok3 = ok3 and abs(overlay.radius - 22) < 1
    no_regrab = len(overlay.shows) == 1
    print(f"no re-capture    : shows={len(overlay.shows)} -> {'ok' if no_regrab else 'FAIL'}")

    # nobody in sight: the distance is unknown, so the step is held
    det.width = 0.0
    time.sleep(4.0)
    held = c._distance_level == 3 and abs(overlay.radius - 22) < 1
    print(f"nobody           : level={c._distance_level} radius={overlay.radius:.0f} "
          f"-> {'ok' if held else 'FAIL'}")

    # ... and coming back must clear the screen again (the old stuck bug)
    det.width = 120.0
    ok5 = wait_for(lambda: not overlay.visible, 8.0)
    back_bright = dimmer.factor > 0.95
    print(f"came back        : visible={overlay.visible} level={c._distance_level} "
          f"dim={dimmer.factor:.2f} -> {'ok' if ok5 and back_bright else 'FAIL'}")

    c.stop()
    c.join(2.0)
    ok = (
        ok0 and ok1 and near_clear and ok2 and far_dim < 0.62 and ok3 and slid
        and no_regrab and held and ok5 and back_bright
    )
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
