"""Brightness fade behaviour for blur and off modes (stub dimmer, no real screen).

    .venv\\Scripts\\python.exe tests\\e2e_fade.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from presence_screen import screen as screen_mod  # noqa: E402
from presence_screen.config import load_config  # noqa: E402
from presence_screen.controller import PresenceController, State  # noqa: E402
from presence_screen.detector import Detection  # noqa: E402

tick = [400]
screen_mod.last_input_tick = lambda: tick[0]
screen_mod.last_input_idle_seconds = lambda: 0.0
screen_mod.wake_display = lambda: events.append(("wake",))
screen_mod.set_execution_state = lambda *a, **k: True
screen_mod.monitor_off = lambda *a, **k: (events.append(("monitor_off",)), True)[1]
events: list[tuple] = []

FRAME = np.random.default_rng(5).normal(110, 22, (480, 640, 3)).clip(0, 255).astype(np.uint8)


class Camera:
    open_error = None

    def latest(self, max_age: float = 3.0):
        return FRAME, time.monotonic()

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


class Dimmer:
    available = True

    def __init__(self) -> None:
        self.factor = 1.0

    def set(self, f: float) -> None:
        self.factor = f
        events.append(("set", round(float(f), 2)))

    def fade_to(self, target: float, ms: int) -> None:
        self.factor = target
        events.append(("fade", round(float(target), 2), ms))


class Watcher:
    state = 0


class BlackOverlay:
    """Records the black curtain used by off mode."""

    fade_in_ms = 300

    def __init__(self) -> None:
        self.visible = False

    def show(self, black: bool = False, *, fade_in_ms: int | None = None) -> bool:
        events.append(("show", "black" if black else "blur"))
        self.visible = True
        return True

    def hide(self) -> None:
        events.append(("hide_curtain",))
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


def base_cfg(**over):
    cfg = load_config(ROOT / "config.json")
    cfg["behavior"].update(
        absence_seconds=1.0,
        startup_grace_seconds=0.1,
        input_guard_seconds=0.0,
        dark_threshold=0.0,
        wake_hold_seconds=0.0,
        min_off_interval_seconds=0.0,
    )
    cfg["behavior"].update(over.pop("behavior", {}))
    cfg["behavior"].setdefault("blur", {}).update(over.pop("blur", {}))
    cfg["detector"]["interval_sec"] = 0.2
    return cfg


def case_blur_dims() -> bool:
    events.clear()
    tick[0] = 500
    cfg = base_cfg(
        behavior={"action": "blur"},
        blur={"dim_screen": True, "dim_level": 0.55, "dim_fade_ms": 600},
    )
    overlay, dimmer = Overlay(), Dimmer()
    c = PresenceController(cfg, Camera(), Nobody(), overlay=overlay, brightness=dimmer)
    c.start()
    hidden = wait_for(lambda: c.state is State.HIDDEN and overlay.visible, 6.0)
    dimmed = any(e[0] == "fade" and e[1] == 0.55 for e in events)
    print(f"[blur] dim on cover : hidden={hidden} events={events} -> "
          f"{'ok' if hidden and dimmed else 'FAIL'}")

    events.clear()
    tick[0] += 1  # user presses a key
    back = wait_for(lambda: c.state is State.PRESENT and not overlay.visible, 4.0)
    restored = any(e[0] == "fade" and e[1] == 1.0 for e in events)
    print(f"[blur] restore     : back={back} events={events} -> "
          f"{'ok' if back and restored else 'FAIL'}")
    c.stop()
    c.join(2.0)
    return hidden and dimmed and back and restored


def case_off_fades() -> bool:
    events.clear()
    tick[0] = 900
    Watcher.state = 0
    screen_mod.wake_display = lambda: (
        events.append(("wake",)), setattr(Watcher, "state", 1)
    )[1]
    cfg = base_cfg(
        behavior={"action": "off", "off_fade_ms": 300},
        blur={"dim_screen": False},
    )
    dimmer, overlay = Dimmer(), BlackOverlay()
    c = PresenceController(
        cfg, Camera(), Nobody(), watcher=Watcher(), brightness=dimmer, overlay=overlay
    )
    c.start()
    hidden = wait_for(lambda: c.state is State.HIDDEN, 8.0)
    curtain_first = (
        ("show", "black") in events
        and ("monitor_off",) in events
        and events.index(("show", "black")) < events.index(("monitor_off",))
    )
    print(f"[off] curtain then off: hidden={hidden} events={events} -> "
          f"{'ok' if hidden and curtain_first else 'FAIL'}")

    events.clear()
    tick[0] += 1
    back = wait_for(lambda: c.state is State.PRESENT, 4.0)
    woke = ("wake",) in events
    lifted = wait_for(lambda: ("hide_curtain",) in events, 4.0)
    print(f"[off] wake then lift  : back={back} events={events} -> "
          f"{'ok' if back and woke and lifted else 'FAIL'}")
    c.stop()
    c.join(2.0)
    return hidden and curtain_first and back and woke and lifted


def check_off_transitions() -> None:
    def controller():
        watcher = Watcher()
        watcher.state = 1
        cover = BlackOverlay()
        ctrl = PresenceController(
            base_cfg(behavior={"action": "off"}), Camera(), Nobody(),
            watcher=watcher, overlay=cover, brightness=Dimmer(),
        )
        events.clear()
        return ctrl, watcher, cover

    with patch.object(screen_mod, "wake_display", side_effect=lambda: events.append(("wake",))):
        c, _, cover = controller()
        c._activate_cover()
        c.set_action("distance")
        c._tick()
        assert not cover.visible and ("monitor_off",) not in events

        c, watcher, cover = controller()
        c._activate_cover()
        c._send_off()
        assert c.state is State.CONCEALING and cover.visible
        watcher.state = 2
        c._tick()
        assert c.state is State.CONCEALING and ("wake",) not in events
        watcher.state = 0
        c._tick()
        assert c.state is State.HIDDEN
        watcher.state = 1
        c._tick()
        assert c.state is State.HIDDEN and ("wake",) not in events
        tick[0] += 1
        with patch.object(c.camera, "latest", return_value=(None, 0)):
            c._tick()
        assert c.state is State.PRESENT and ("wake",) in events
        c._service_cover(c._panel_reveal_at + 0.01, 1)
        assert not cover.visible

        c, _, cover = controller()
        c._activate_cover()
        c._send_off()
        c.present = True
        c._apply_presence(time.monotonic(), 1)
        assert c.state is State.PRESENT and ("wake",) in events and c._pending_off is None
        c._service_cover(c._panel_reveal_at + 0.01, 1)
        assert not cover.visible

        c, _, cover = controller()
        c.request_cover_test()
        c._tick()
        assert c.state is State.CONCEALING and cover.visible
        c._service_cover(c._off_send_at + 0.01, 1)
        c._service_cover(c._test_cover_until + 0.01, 1)
        c._service_cover(c._panel_reveal_at + 0.01, 1)
        assert c.state is State.PRESENT and not cover.visible


def main() -> int:
    ok = case_blur_dims() and case_off_fades()
    check_off_transitions()
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
