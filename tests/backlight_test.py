"""Backlight safety: a bogus WMI reading must never turn the panel off.

    .venv\\Scripts\\python.exe tests\\backlight_test.py

WmiMonitorBrightness has been seen reporting 0 while the screen was clearly on.
Restoring that value later would set the backlight to 0%, i.e. a black screen --
exactly the kind of "the app blacked out my display" bug that is hard to explain.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from threading import Event
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen import backlight as bl  # noqa: E402


def check_delayed_dim() -> None:
    for block_read in (True, False):
        entered, release = Event(), Event()
        applied = []

        def read() -> int:
            if block_read:
                entered.set()
                assert release.wait(3.0)
            return 60

        def write(value: int) -> bool:
            if not block_read and value == 27:
                entered.set()
                assert release.wait(3.0)
            applied.append(value)
            return True

        unit = bl.Backlight()
        with patch.object(bl, "read_brightness", return_value=60):
            assert unit.start()
        with patch.multiple(bl, read_brightness=read, set_brightness=write):
            unit.dim()
            try:
                assert entered.wait(3.0)
                unit.restore()
            finally:
                release.set()
                unit.stop()
        assert applied == ([] if block_read else [27, 60])


def main() -> int:
    ok = True
    applied: list[int] = []

    real_read, real_set = bl.read_brightness, bl.set_brightness

    def fake_setup(reading: int | None) -> None:
        bl.read_brightness = lambda: reading
        bl.set_brightness = lambda value: applied.append(value) or True

    try:
        # 1. a 0 reading means "not trustworthy" -> the whole path is off
        fake_setup(0)
        unit = bl.Backlight(level=0.45)
        started = unit.start()
        unit.dim()
        time.sleep(0.15)
        print(f"reading 0      : available={started} applied={applied} -> "
              f"{'ok' if not started and not applied else 'FAIL'}")
        ok &= not started and not applied

        # 2. a sane reading works and restores what it saw
        applied.clear()
        fake_setup(60)
        unit = bl.Backlight(level=0.45)
        started = unit.start()
        unit.dim()
        time.sleep(0.15)
        unit.restore()
        time.sleep(0.15)
        print(f"reading 60     : available={started} applied={applied} -> "
              f"{'ok' if started and applied[:1] == [27] and applied[-1] == 60 else 'FAIL'}")
        ok &= started and applied[:1] == [27] and applied[-1] == 60

        # 3. dimming when the fresh reading goes bogus must be skipped
        applied.clear()
        bl.read_brightness = lambda: 0
        unit.dim()
        time.sleep(0.15)
        print(f"dim, reading 0 : applied={applied} -> "
              f"{'ok' if not applied else 'FAIL'}")
        ok &= not applied
    finally:
        bl.read_brightness, bl.set_brightness = real_read, real_set

    check_delayed_dim()
    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
