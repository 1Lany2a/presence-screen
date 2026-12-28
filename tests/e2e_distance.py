"""Run distance protection and recovery with a fake camera, clock and display."""

from __future__ import annotations

import copy
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from presence_screen import screen as screen_mod  # noqa: E402
from presence_screen.config import DEFAULTS  # noqa: E402
from presence_screen.controller import PresenceController  # noqa: E402
from presence_screen.detector import Box, Detection  # noqa: E402
from presence_screen.distance import DistanceTracker  # noqa: E402
from presence_screen.face import FaceInfo  # noqa: E402

FRAME = np.random.default_rng(9).normal(110, 22, (480, 640, 3)).clip(0, 255).astype(np.uint8)


class Camera:
    open_error = None

    def __init__(self) -> None:
        self.frame = FRAME

    def latest(self, max_age: float = 3.0):
        return self.frame, time.monotonic()


class Faces:
    confidence = 0.6

    def __init__(self) -> None:
        self.widths = [(120.0, True)]
        self.last_faces: list[FaceInfo] = []

    def detect(self, frame) -> Detection:  # noqa: ANN001
        self.last_faces = []
        for width, is_owner in self.widths:
            box = Box(320 - width / 2, 120, 320 + width / 2, 120 + width, 0.95)
            raw = np.zeros(15, np.float32)
            raw[0] = float(is_owner)
            self.last_faces.append(
                FaceInfo(box, 0.95, 0.0, True, np.zeros((5, 2), np.float32), raw=raw)
            )
        return Detection(bool(self.last_faces), [face.box for face in self.last_faces])


class Recognizer:
    def feature(self, frame, raw):  # noqa: ANN001
        return raw

    def matches(self, feature, owner) -> bool:  # noqa: ANN001
        return bool(feature[0] == owner)


class Dimmer:
    available = True

    def __init__(self) -> None:
        self.factor = 1.0
        self.last_fade_ms = 0

    def set(self, f: float) -> None:
        self.factor = float(f)

    def fade_to(self, target: float, ms: int) -> None:
        self.factor = float(target)
        self.last_fade_ms = ms


class Overlay:
    def __init__(self) -> None:
        self.visible = False
        self.radius = 0.0
        self.fail = False
        self.shows: list[tuple[float | None, int | None]] = []
        self.levels: list[tuple[float, int]] = []

    def show(self, *, radius=None, dim=None, hint=None, fade_in_ms=None) -> bool:  # noqa: ANN001
        self.shows.append((radius, fade_in_ms))
        if self.fail:
            return False
        self.visible = True
        self.radius = 40.0 if radius is None else float(radius)
        return True

    def set_level(self, radius: float, dim=None, animate_ms: int = 320, hint: str = "") -> None:
        self.radius = float(radius)
        self.levels.append((self.radius, int(animate_ms)))

    def hide(self) -> None:
        self.visible = False

    def is_visible(self) -> bool:
        return self.visible


class Scenario:
    def __init__(self, *, enrolled=False, recognizer=None) -> None:
        cfg = copy.deepcopy(DEFAULTS)
        cfg["behavior"].update(action="distance", wake_hold_seconds=1.0)
        cfg["detector"]["interval_sec"] = 0.2
        self.camera, self.faces = Camera(), Faces()
        self.overlay, self.dimmer = Overlay(), Dimmer()
        tracker = DistanceTracker(baseline_m=0.7)
        tracker.calibrate(120.0)
        self.input_tick = 55
        self.controller = PresenceController(
            cfg, self.camera, self.faces, overlay=self.overlay,
            distance=tracker, brightness=self.dimmer, recognizer=recognizer,
            owner_store=SimpleNamespace(enrolled=enrolled, feature=1.0),
        )
        self.now = self.controller._grace_until

    def tick(self, count=1) -> None:
        for _ in range(count):
            self.now += 0.3
            with (
                patch.object(time, "monotonic", return_value=self.now),
                patch.object(screen_mod, "last_input_tick", return_value=self.input_tick),
                patch.object(screen_mod, "set_execution_state", return_value=True),
                patch.object(screen_mod, "monitor_off", side_effect=AssertionError("unexpected off")),
                patch.object(screen_mod, "wake_display", side_effect=AssertionError("unexpected wake")),
            ):
                self.controller._tick()

    def shows_level(self, level: int) -> bool:
        return self.controller._distance_level == level and self.overlay.visible == (level > 0)


def test_distance_steps() -> None:
    s = Scenario()
    s.tick()
    assert s.shows_level(0)
    s.faces.widths = [(80.0, True)]
    s.tick()
    assert s.shows_level(1) and s.overlay.shows == [(6.0, None)]
    s.faces.widths = [(52.0, True)]
    s.tick()
    assert s.shows_level(3) and s.overlay.levels[-1] == (22.0, 340)

    s.faces.widths = []
    s.tick()
    assert s.shows_level(4) and s.overlay.levels[-1] == (34.0, 450)
    assert s.dimmer.factor == 0.58 and s.dimmer.last_fade_ms == 450
    assert s.controller.distance_now is None
    s.tick(3)
    assert s.shows_level(4) and len(s.overlay.shows) == 1 and len(s.overlay.levels) == 2

    s.faces.widths = [(65.0, True)]
    s.tick()
    assert s.shows_level(2) and s.overlay.levels[-1] == (13.0, 340)
    assert len(s.overlay.shows) == 1
    s.faces.widths = [(120.0, True)]
    s.tick()
    assert s.shows_level(0) and s.dimmer.factor == 1.0

    s.faces.widths = []
    s.tick()
    assert s.shows_level(4) and s.overlay.shows[-1] == (34.0, 450)


def test_distance_steps_are_direction_independent() -> None:
    samples = [(1.0, 0), (1.29, 0), (1.31, 1), (1.59, 1), (1.61, 2),
               (1.99, 2), (2.01, 3), (2.59, 3), (2.61, 4)]
    s = Scenario()
    s.controller.distance.calibrate(156.0)

    for path in (samples, list(reversed(samples))):
        for ratio, expected in path:
            s.faces.widths = [(156.0 / ratio, True)]
            s.tick()
            assert s.shows_level(expected), (ratio, expected, s.controller._distance_level)


def test_owner_and_manual_recovery() -> None:
    s = Scenario(enrolled=True, recognizer=Recognizer())
    s.faces.widths = []
    s.tick()
    s.faces.widths = [(120.0, False)]
    s.tick(2)
    assert s.shows_level(4)

    s.faces.widths = [(65.0, True), (140.0, False)]
    s.tick()
    assert s.shows_level(2), "Use the matching face's width for the recovery step"
    s.faces.widths = []
    s.tick()
    s.faces.widths = [(120.0, False)]
    s.tick()
    assert s.shows_level(4), "An earlier owner match cannot release a later cover"

    s.camera.frame = None
    s.input_tick += 1
    s.tick()
    assert not s.overlay.visible and s.dimmer.factor == 1.0
    s.camera.frame = FRAME
    s.faces.widths = []
    s.tick(3)
    assert not s.overlay.visible
    s.tick(52)
    assert s.shows_level(4)

    no_model = Scenario(enrolled=True)
    no_model.faces.widths = []
    no_model.tick()
    no_model.faces.widths = [(120.0, True)]
    no_model.tick()
    assert no_model.shows_level(4)
    no_model.faces.widths = []
    no_model.input_tick += 1
    no_model.tick(4)
    assert not no_model.overlay.visible
    no_model.tick()
    assert no_model.shows_level(4)


def test_overlay_retry_and_inactive_camera() -> None:
    s = Scenario()
    s.faces.widths = []
    s.now -= 1
    s.tick()
    assert not s.overlay.visible, "Respect startup grace"
    s.camera.frame = None
    with patch.object(screen_mod, "last_input_idle_seconds", return_value=0.1):
        s.tick(50)
    assert not s.overlay.visible and s.controller.camera_warning
    with patch.object(screen_mod, "last_input_idle_seconds", return_value=999):
        s.tick()
    assert s.overlay.visible
    s.camera.frame = FRAME
    s.tick(60)
    assert not s.controller.camera_warning
    assert s.shows_level(4)

    s = Scenario()
    s.faces.widths = []
    s.controller.pause(None)
    s.tick()
    assert not s.overlay.visible

    s = Scenario()
    s.faces.widths = []
    s.overlay.fail = True
    s.tick()
    assert not s.overlay.visible and s.dimmer.factor == 1.0
    s.overlay.fail = False
    s.tick()
    assert len(s.overlay.shows) == 1
    s.tick(4)
    assert s.shows_level(4) and len(s.overlay.shows) == 2

    s.controller.set_auto_restore(False)
    s.faces.widths = [(120.0, True)]
    s.tick()
    assert s.shows_level(4)
    s.controller.set_auto_restore(True)
    s.tick()
    assert s.shows_level(0)


def test_level_preview() -> None:
    s = Scenario()
    c = s.controller
    s.faces.widths = []
    s.tick()
    assert s.shows_level(4)
    with patch.object(time, "monotonic", return_value=s.now):
        c.set_level_preview(True)
    c.request_cover_test()
    c.set_auto_restore(False)
    for widths, level in [([], 5), ([(65, True)], 3), ([(120, True)], 1), ([], 5)]:
        s.faces.widths = widths
        s.tick()
        assert c.distance_level == level and not s.overlay.visible
        assert s.dimmer.factor == 1 and len(s.overlay.shows) == 1
    s.now += 60
    s.tick()
    assert s.shows_level(4) and len(s.overlay.shows) == 2
    c.set_level_preview(True)
    c.set_action("blur")
    assert not c.preview_seconds


def main() -> int:
    test_level_preview()
    test_distance_steps()
    test_distance_steps_are_direction_independent()
    test_owner_and_manual_recovery()
    test_overlay_retry_and_inactive_camera()
    print("RESULT: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
