"""Real backlight control through the ACPI brightness interface (WMI).

Gamma dimming is free but saves no power: the backlight still burns at full
brightness. This module talks to ``WmiMonitorBrightnessMethods`` to actually
lower the panel's backlight, which is where a laptop screen's power goes.

DDC/CI (dxva2) is not usable here -- this panel rejects ``SetMonitorBrightness``
-- but the ACPI route works. Each call starts a hidden PowerShell process
(~0.4 s), so only one call happens per cover change and it always runs on its own
thread; the detection loop never waits for it.
"""

from __future__ import annotations

import logging
import subprocess
import threading

log = logging.getLogger(__name__)

CREATE_NO_WINDOW = 0x08000000
_PS = (
    "powershell", "-NoProfile", "-NonInteractive",
    "-ExecutionPolicy", "Bypass", "-Command",
)

# ``WmiMonitorBrightness`` sometimes reports 0 although the panel is clearly on
# (observed on this laptop after the display had been asleep). Restoring that
# number later would turn the backlight off, so anything below this is treated
# as "no trustworthy reading" and the backlight path stays off.
MIN_SANE_BRIGHTNESS = 8


def _run(script: str, timeout: float = 15.0) -> str | None:
    try:
        done = subprocess.run(
            [*_PS, script],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        log.debug("WMI 亮度调用失败", exc_info=True)
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip()


def read_brightness() -> int | None:
    raw = _run(
        "(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness)"
        ".CurrentBrightness"
    )
    if not raw:
        return None
    try:
        return int(raw.splitlines()[0].strip())
    except (ValueError, IndexError):
        return None


def set_brightness(value: int) -> bool:
    value = max(0, min(100, int(value)))
    script = (
        "$m = Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods;"
        "Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness "
        f"-Arguments @{{Timeout=[UInt32]1; Brightness=[Byte]{value}}} | Out-Null; 'ok'"
    )
    return _run(script) == "ok"


class Backlight:
    """Lowers the panel backlight while the screen is concealed."""

    def __init__(self, level: float = 0.45) -> None:
        self.level = max(0.1, min(1.0, float(level)))
        self.available = False
        self._orig: int | None = None
        self._lock = threading.Lock()
        self._last: int | None = None

    def start(self) -> bool:
        original = read_brightness()
        if original is None or original < MIN_SANE_BRIGHTNESS:
            log.info(
                "读不到可信的背光亮度（%s），省电调暗不可用", original
            )
            return False
        self._orig = original
        self.available = True
        log.info("背光控制可用（当前 %d%%）", original)
        return True

    def dim(self) -> None:
        if not self.available:
            return
        threading.Thread(target=self._dim_worker, name="backlight-dim", daemon=True).start()

    def _dim_worker(self) -> None:
        # Read again right before dimming: the user may have changed the
        # brightness with the Fn keys since the program started, and restoring
        # a stale startup value later would overwrite their choice.
        current = read_brightness()
        if current is None or current < MIN_SANE_BRIGHTNESS:
            return
        with self._lock:
            self._orig = current
        self._apply(max(1, int(round(current * self.level))))

    def restore(self) -> None:
        if not self.available or self._orig is None:
            return
        with self._lock:
            if self._last is None or self._last == self._orig:
                return  # never dimmed, nothing to undo
        self._apply(self._orig)

    def stop(self) -> None:
        self.restore()

    def _apply(self, value: int) -> None:
        with self._lock:
            if self._last == value:
                return
            self._last = value
        threading.Thread(
            target=self._worker, args=(value,), name="backlight", daemon=True
        ).start()

    def _worker(self, value: int) -> None:
        if set_brightness(value):
            log.info("背光 -> %d%%", value)
        else:
            log.debug("设置背光 %d%% 失败", value)
            with self._lock:
                self._last = None
