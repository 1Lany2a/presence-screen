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
        self._want_dim = False
        self._request_id = 0
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        original = read_brightness()
        if original is None or original < MIN_SANE_BRIGHTNESS:
            log.info(
                "读不到可信的背光亮度（%s），省电调暗不可用", original
            )
            return False
        self.available = True
        log.info("背光控制可用（当前 %d%%）", original)
        return True

    def dim(self) -> None:
        self._request(dim=True)

    def restore(self) -> None:
        self._request(dim=False)

    def stop(self) -> None:
        self.restore()
        with self._lock:
            self.available = False
            worker = self._thread
        if worker is not None:
            worker.join()

    def _request(self, dim: bool) -> None:
        with self._lock:
            if not self.available:
                return
            if dim == self._want_dim and (self._thread is not None or dim or self._orig is None):
                return
            self._want_dim = dim
            self._request_id += 1
            if self._thread is None:
                self._thread = threading.Thread(target=self._worker, name="backlight", daemon=True)
                self._thread.start()

    def _worker(self) -> None:
        """Serialize writes and process any newer request after an in-flight WMI call."""
        while True:
            with self._lock:
                request_id = self._request_id
                dim = self._want_dim
                original = self._orig
            if dim:
                self._dim(request_id, original)
            elif original is not None and self._write(original):
                with self._lock:
                    self._orig = None

            with self._lock:
                if request_id == self._request_id:
                    self._thread = None
                    return

    def _dim(self, request_id: int, original: int | None) -> None:
        # Use the current brightness in case the user changed it with the Fn keys.
        current = read_brightness() if original is None else original
        if current is None or current < MIN_SANE_BRIGHTNESS:
            return
        target = max(1, int(round(current * self.level)))
        if target == current:
            return
        with self._lock:
            if request_id != self._request_id:
                return
            self._orig = current
        self._write(target)

    @staticmethod
    def _write(value: int) -> bool:
        if set_brightness(value):
            log.info("背光 -> %d%%", value)
            return True
        log.warning("设置背光 %d%% 失败", value)
        return False
