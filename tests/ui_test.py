"""Automated UI test: really click the settings window and check the results.

    .venv\\Scripts\\python.exe tests\\ui_test.py
"""

from __future__ import annotations

import ctypes
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen.config import load_config  # noqa: E402
from presence_screen.settings import SettingsWindow  # noqa: E402

u = ctypes.windll.user32
OUT = ROOT / "runtime" / "ui_test_config.json"


class FakeDetector:
    max_angle_deg = 25.0


class FakeController:
    action = "off"
    absence_seconds = 30.0
    input_guard = 5.0
    interval = 0.2
    paused = False
    camera_ok = True
    auto_restore = True
    detector = FakeDetector()

    def set_auto_restore(self, enabled: bool) -> None:
        self.auto_restore = bool(enabled)

    def set_action(self, action: str) -> None:
        self.action = action

    def set_absence_seconds(self, seconds: float) -> None:
        self.absence_seconds = float(seconds)

    def set_face_angle(self, deg: float) -> None:
        self.detector.max_angle_deg = float(deg)

    def set_input_guard(self, seconds: float) -> None:
        self.input_guard = float(seconds)

    def set_interval(self, seconds: float) -> None:
        self.interval = float(seconds)

    def status_text(self) -> str:
        return "界面测试中"


def click(x: int, y: int) -> None:
    u.SetCursorPos(x, y)
    time.sleep(0.15)
    u.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.06)
    u.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.6)


def read_cfg() -> dict:
    with open(OUT, encoding="utf-8") as fh:
        return json.load(fh)


def main() -> int:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    cfg = load_config(ROOT / "config.json")
    ctrl = FakeController()
    win = SettingsWindow(ctrl, cfg, OUT, log_dir=str(ROOT / "logs"), quit_callback=lambda: None)
    if not win.start():
        print("FAIL: settings window did not start")
        return 1
    win.open()
    time.sleep(1.6)

    win._queue.put("points")
    time.sleep(0.5)
    points = getattr(win, "_points", {})
    print("controls:", {k: v for k, v in points.items() if k.startswith(("mode", "gear"))})

    results = []

    click(*points["mode:blur"])
    results.append(("mode", ctrl.action, read_cfg()["behavior"]["action"], "blur"))

    click(*points["gear:60"])
    results.append(("gear", ctrl.absence_seconds, read_cfg()["behavior"]["absence_seconds"], 60.0))

    x0, y, width = points["angle"]
    # drag the knob to the right end, like a real user would
    knob = int(x0 + (ctrl.detector.max_angle_deg - 5) / 55.0 * width)
    u.SetCursorPos(knob, y)
    time.sleep(0.15)
    u.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.1)
    for step in range(1, 11):
        u.SetCursorPos(knob + (x0 + width - 12 - knob) * step // 10, y)
        time.sleep(0.03)
    u.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.6)
    saved_angle = read_cfg()["detector"]["face"]["max_angle_deg"]
    results.append(("angle", ctrl.detector.max_angle_deg, saved_angle, ">40"))

    click(*points["mode:off"])
    click(*points["gear:30"])
    results.append(("back", ctrl.action, read_cfg()["behavior"]["action"], "off"))
    results.append(("back2", ctrl.absence_seconds, read_cfg()["behavior"]["absence_seconds"], 30.0))

    ok = True
    for name, live, saved, want in results:
        if want == ">40":
            good = saved > 40 and live == saved
        else:
            good = live == want and saved == want
        ok = ok and good
        print(f"{'OK  ' if good else 'FAIL'} {name}: live={live} saved={saved} want={want}")

    # restore the angle the config had before the test
    click(x0 + 8, y)
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
