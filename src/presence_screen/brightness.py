"""Smooth screen dimming through the display gamma ramp.

The Windows gamma ramp is a per-channel lookup table applied by the GPU after
compositing. Scaling it uniformly dims the whole picture without touching the
backlight -- it works on every monitor (unlike DDC/CI brightness, which this
laptop's panel does not expose) and costs ~2 ms per update, so a fade can be
animated smoothly.

Safety: a crash while the screen is dimmed would leave the user staring at a
dark desktop, so the ramp captured at startup is written to
``runtime/gamma_backup.json``. On the next start that file is restored before
anything else, and a clean exit deletes it.
"""

from __future__ import annotations

import ctypes
import json
import logging
import threading
import time
from ctypes import wintypes
from pathlib import Path

from .storage import write_json

log = logging.getLogger(__name__)

_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)


class _RAMP(ctypes.Structure):
    _fields_ = [
        ("red", wintypes.WORD * 256),
        ("green", wintypes.WORD * 256),
        ("blue", wintypes.WORD * 256),
    ]


_gdi32.GetDeviceGammaRamp.argtypes = [wintypes.HDC, ctypes.POINTER(_RAMP)]
_gdi32.GetDeviceGammaRamp.restype = wintypes.BOOL
_gdi32.SetDeviceGammaRamp.argtypes = [wintypes.HDC, ctypes.POINTER(_RAMP)]
_gdi32.SetDeviceGammaRamp.restype = wintypes.BOOL
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]

MIN_FACTOR = 0.25  # never go near black: the desktop must stay readable


def read_ramp() -> list[int] | None:
    """Current gamma ramp as 768 ints (r 256, g 256, b 256), or None."""
    ramp = _RAMP()
    hdc = _user32.GetDC(None)
    if not hdc:
        return None
    try:
        if not _gdi32.GetDeviceGammaRamp(hdc, ctypes.byref(ramp)):
            return None
        return list(ramp.red) + list(ramp.green) + list(ramp.blue)
    finally:
        _user32.ReleaseDC(None, hdc)


def write_ramp(values: list[int]) -> bool:
    if len(values) != 768:
        return False
    ramp = _RAMP()
    for i in range(256):
        ramp.red[i] = max(0, min(65535, int(values[i])))
        ramp.green[i] = max(0, min(65535, int(values[256 + i])))
        ramp.blue[i] = max(0, min(65535, int(values[512 + i])))
    hdc = _user32.GetDC(None)
    if not hdc:
        return False
    try:
        return bool(_gdi32.SetDeviceGammaRamp(hdc, ctypes.byref(ramp)))
    finally:
        _user32.ReleaseDC(None, hdc)


class Brightness:
    """Software dimmer with animated fades and crash-safe restore."""

    def __init__(self, state_path: Path | None = None) -> None:
        self.state_path = state_path
        self.available = False
        self._orig: list[int] | None = None
        self._factor = 1.0
        self._lock = threading.Lock()
        self._anim = 0

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> bool:
        """Restore a previous crashed state, then capture the current ramp."""
        self.available = False
        if self.state_path is not None:
            try:
                saved = json.loads(self.state_path.read_text(encoding="utf-8"))
                ramp = saved["ramp"]
                if (not isinstance(ramp, list) or len(ramp) != 768 or
                        not all(type(v) is int and 0 <= v <= 65535 for v in ramp)):
                    raise ValueError("invalid gamma ramp")
                if not write_ramp(ramp):
                    log.error("恢复屏幕亮度失败，保留原始备份，本次禁用亮度调节")
                    return False
                log.info("已恢复上次异常退出前的屏幕亮度")
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                log.warning("无法读取原始亮度备份，保留文件并禁用亮度调节")
                return False
        self._orig = read_ramp()
        if self._orig is None:
            log.info("显示器不支持 gamma 调节，亮度渐变不可用")
            return False
        if self.state_path is not None:
            try:
                write_json(self.state_path, {"ramp": self._orig})
            except OSError:
                log.error("无法备份原始亮度，本次禁用亮度调节")
                return False
        self._factor = 1.0
        self.available = True
        return True

    def stop(self) -> bool:
        """Keep the original ramp until the driver accepts the restore."""
        if not self.set(1.0):
            log.error("退出时亮度恢复失败，保留备份供下次启动重试")
            return False
        self.available = False
        if self.state_path is not None:
            try:
                self.state_path.unlink(missing_ok=True)
            except OSError:
                log.warning("原始亮度已恢复，但无法清理备份")
        return True

    # -- public ------------------------------------------------------------
    @property
    def factor(self) -> float:
        return self._factor

    def set(self, factor: float) -> bool:
        """Apply a brightness factor immediately (1.0 = untouched)."""
        with self._lock:
            self._anim += 1
            return self._apply_factor(factor)

    def _apply_factor(self, factor: float) -> bool:
        if not self.available or self._orig is None:
            return False
        factor = max(MIN_FACTOR, min(1.0, float(factor)))
        if not write_ramp([int(v * factor) for v in self._orig]):
            if factor == 1.0:
                log.error("显示驱动拒绝恢复原始亮度")
            return False
        self._factor = factor
        return True

    def fade_to(self, target: float, milliseconds: int) -> None:
        """Animate towards ``target``; a newer fade cancels the running one."""
        target = max(MIN_FACTOR, min(1.0, float(target)))
        if milliseconds <= 0 or not self.available:
            self.set(target)
            return
        with self._lock:
            self._anim += 1
            token = self._anim
            start_factor = self._factor
        threading.Thread(
            target=self._animate,
            args=(token, start_factor, target, max(16, int(milliseconds))),
            name="brightness-fade",
            daemon=True,
        ).start()

    # -- internals ---------------------------------------------------------
    def _animate(self, token: int, start: float, target: float, ms: int) -> None:
        began = time.monotonic()
        while True:
            t = min(1.0, (time.monotonic() - began) * 1000.0 / ms)
            with self._lock:
                if token != self._anim:
                    return  # superseded by a newer fade
                self._apply_factor(start + (target - start) * t)
            if t >= 1.0:
                return
            time.sleep(0.018)
