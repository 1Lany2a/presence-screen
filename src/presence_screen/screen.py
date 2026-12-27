"""Win32 helpers: display power, display state notifications, idle detection.

Pure ``ctypes`` so the app needs no compiled extensions beyond OpenCV /
onnxruntime. Display power state is tracked through a hidden message-only
window (``RegisterPowerSettingNotification``); the direct callback variant
(``PowerSettingRegisterNotification``) crashes CPython 3.14 when invoked from
the system thread, so it is deliberately not used.
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from ctypes import wintypes
from typing import Callable

log = logging.getLogger(__name__)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

HWND_BROADCAST = 0xFFFF
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
MONITOR_OFF = 2
SMTO_ABORTIFHUNG = 0x0002

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

WM_POWERBROADCAST = 0x0218
PBT_POWERSETTINGCHANGE = 0x8013
WM_CLOSE = 0x0010
HWND_MESSAGE = wintypes.HWND(-3)
DEVICE_NOTIFY_WINDOW_HANDLE = 0
GUID_SESSION_DISPLAY_STATUS = "{2B84C20E-AD23-4DDF-93DB-05FFBD7EFCA5}"

_user32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    ctypes.c_size_t,
    ctypes.c_ssize_t,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]
_user32.SendMessageTimeoutW.restype = ctypes.c_size_t

_kernel32.SetThreadExecutionState.argtypes = [wintypes.ULONG]
_kernel32.SetThreadExecutionState.restype = wintypes.ULONG

_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.SetPriorityClass.restype = wintypes.BOOL


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


_user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
_user32.GetLastInputInfo.restype = wintypes.BOOL
_kernel32.GetTickCount.restype = wintypes.DWORD


def monitor_off(timeout_ms: int = 2000) -> bool:
    """Broadcast ``SC_MONITORPOWER`` so the monitors enter low-power (off).

    Does not lock, sleep or shut down the machine. Returns False when the
    broadcast could not be delivered at all.
    """
    result = ctypes.c_size_t()
    ok = _user32.SendMessageTimeoutW(
        HWND_BROADCAST,
        WM_SYSCOMMAND,
        SC_MONITORPOWER,
        MONITOR_OFF,
        SMTO_ABORTIFHUNG,
        timeout_ms,
        ctypes.byref(result),
    )
    if not ok:
        log.warning("SendMessageTimeoutW failed (WinError=%s)", ctypes.get_last_error())
        return False
    return True


def keep_awake(enable: bool) -> bool:
    """Prevent (or allow) system sleep while the session runs.

    Only ``ES_SYSTEM_REQUIRED`` is set: the display is still allowed to turn
    off, which is exactly what this app does itself.
    """
    return set_execution_state(enable, False)


def set_execution_state(system_awake: bool, display_awake: bool) -> bool:
    """Tell Windows whether the system / display must stay awake.

    ``display_awake`` is used while the blur overlay is visible: the screen has
    to stay on for the blurred image to be of any use.
    """
    flags = ES_CONTINUOUS
    if system_awake:
        flags |= ES_SYSTEM_REQUIRED
    if display_awake:
        flags |= ES_DISPLAY_REQUIRED
    return bool(_kernel32.SetThreadExecutionState(flags))


def last_input_idle_seconds() -> float:
    """Seconds since the last user keyboard/mouse input in this session."""
    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(info)):
        return 1e9
    tick = _kernel32.GetTickCount()
    return ((tick - info.dwTime) & 0xFFFFFFFF) / 1000.0


def last_input_tick() -> int:
    """Raw tick of the last user input; any new key/mouse press changes it.

    Comparing the value before and after concealing tells us whether the user
    really pressed something, without being fooled by stale idle time.
    """
    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(info)):
        return -1
    return int(info.dwTime)


def lower_process_priority() -> None:
    """Run below normal priority so the background loop stays cheap."""
    try:
        _kernel32.SetPriorityClass(_kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)
    except OSError:  # pragma: no cover - best effort
        log.debug("SetPriorityClass failed", exc_info=True)


def wake_display() -> None:
    """Send minimal input so Windows powers the monitors back on.

    Used by the tray's self-test only: the app never wakes the screen on its
    own, waking up is up to the real keyboard/mouse.
    """
    _user32.mouse_event(0x0001, 1, 0, 0, 0)  # MOUSEEVENTF_MOVE
    _user32.mouse_event(0x0001, -1, 0, 0, 0)
    _user32.keybd_event(0x10, 0, 0, 0)  # VK_SHIFT down
    _user32.keybd_event(0x10, 0, 0x0002, 0)  # VK_SHIFT up


# --------------------------------------------------------------------------
# Display state notifications (GUID_SESSION_DISPLAY_STATUS)
# --------------------------------------------------------------------------

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_user32.DefWindowProcW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.RegisterPowerSettingNotification.argtypes = [
    wintypes.HWND,
    ctypes.c_void_p,
    wintypes.DWORD,
]
_user32.RegisterPowerSettingNotification.restype = ctypes.c_void_p
_user32.UnregisterPowerSettingNotification.argtypes = [ctypes.c_void_p]
_user32.UnregisterPowerSettingNotification.restype = wintypes.BOOL


class DisplayWatcher(threading.Thread):
    """Track whether the monitors are on (1), off (0) or dimmed (2).

    ``state`` is ``None`` until the first notification arrives (usually
    immediately after registration); callers must treat that as unknown.
    """

    CLASS_NAME = "PresenceScreenDisplayStatus"

    def __init__(self, on_change: Callable[[int | None], None] | None = None):
        super().__init__(name="display-watcher", daemon=True)
        self.state: int | None = None
        self._on_change = on_change
        self._hwnd: int | None = None
        self._notify_handle: int | None = None
        self._wndproc = _WNDPROC(self._handle_message)
        self._ready = threading.Event()
        self._stop_event = threading.Event()

    # -- public ------------------------------------------------------------
    @property
    def available(self) -> bool:
        return self._ready.is_set()

    def start(self) -> bool:  # type: ignore[override]
        super().start()
        self._ready.wait(3.0)
        return self.available

    def stop(self) -> None:
        self._stop_event.set()
        if self._hwnd:
            _user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        if self.is_alive():
            self.join(2.0)

    # -- message loop ------------------------------------------------------
    def _handle_message(self, hwnd, message, wparam, lparam):  # noqa: ANN001
        if message == WM_POWERBROADCAST and wparam == PBT_POWERSETTINGCHANGE:
            value = self._read_value(lparam)
            if value is not None:
                changed = value != self.state
                self.state = value
                if changed:
                    log.debug("显示器状态 -> %s", value)
                    if self._on_change:
                        try:
                            self._on_change(value)
                        except Exception:  # pragma: no cover
                            log.debug("display on_change failed", exc_info=True)
            return 0
        if message == WM_CLOSE:
            _user32.PostQuitMessage(0)
            return 0
        return _user32.DefWindowProcW(hwnd, message, wparam, lparam)

    @staticmethod
    def _read_value(lparam: int) -> int | None:
        # POWERBROADCAST_SETTING: GUID(16) + DWORD DataLength + UCHAR Data[]
        try:
            header = ctypes.string_at(lparam, 20)
            length = int.from_bytes(header[16:20], "little")
            payload = ctypes.string_at(lparam + 20, length)
            return int.from_bytes(payload[:4], "little")
        except Exception:  # pragma: no cover
            return None

    def run(self) -> None:
        hinst = _kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = self.CLASS_NAME
        if not _user32.RegisterClassW(ctypes.byref(wc)):
            pass  # 1410 = class already exists, which is fine
        hwnd = _user32.CreateWindowExW(
            0, self.CLASS_NAME, "presence-screen", 0,
            0, 0, 0, 0, HWND_MESSAGE, None, hinst, None,
        )
        if not hwnd:
            log.warning("无法创建消息窗口 (err=%s)", ctypes.get_last_error())
            return
        self._hwnd = hwnd

        guid = _GUID()
        ole32 = ctypes.WinDLL("ole32")
        ole32.CLSIDFromString.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
        ole32.CLSIDFromString.restype = ctypes.c_long
        if ole32.CLSIDFromString(GUID_SESSION_DISPLAY_STATUS, ctypes.byref(guid)) != 0:
            log.warning("CLSIDFromString failed")
            return

        handle = _user32.RegisterPowerSettingNotification(
            hwnd, ctypes.byref(guid), DEVICE_NOTIFY_WINDOW_HANDLE
        )
        if not handle:
            log.warning("RegisterPowerSettingNotification failed (err=%s)", ctypes.get_last_error())
            return
        self._notify_handle = handle
        self._ready.set()

        msg = _MSG()
        while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))

        if self._notify_handle:
            _user32.UnregisterPowerSettingNotification(self._notify_handle)
            self._notify_handle = None
        _user32.DestroyWindow(hwnd)
        self._hwnd = None
