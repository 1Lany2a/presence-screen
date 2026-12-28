"""A small always-on-top文字提醒, e.g. "有 2 个人正对着你的屏幕".

Deliberately not a tkinter window: tk steals focus, flashes a taskbar button and
fights with fullscreen apps. This is a layered, click-through, non-activating
window that only appears while somebody else is looking at the screen.

Cost: zero while hidden; a single ``UpdateLayeredWindow`` when the text changes.
"""

from __future__ import annotations

from .i18n import tr

import ctypes
import logging
import threading
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32")

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
ULW_ALPHA = 0x02
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
WM_APP = 0x8000
WM_DESTROY = 0x0002

FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\segoeui.ttf",
)


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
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


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


_WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)

_user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostQuitMessage.argtypes = [ctypes.c_int]
_user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
    ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
    ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
]


class WatchHud:
    """Top-centre notice that costs nothing while hidden."""

    CLASS_NAME = "PresenceScreenWatchHud"
    WM_SET_TEXT = WM_APP + 11
    WM_HIDE = WM_APP + 12

    def __init__(self, font_px: int = 26, top_offset: int = 84) -> None:
        self.font_px = max(14, int(font_px))
        self.top_offset = int(top_offset)
        self._hwnd: int | None = None
        self._visible = False
        self._payload: np.ndarray | None = None
        self._text = ""
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="watch-hud", daemon=True)
        self._wndproc = _WNDPROC(self._on_message)
        self._dib = None
        self._mem_dc = None
        self._screen_dc = None
        self._old_obj = None
        self._x = self._y = self._w = self._h = 0

    # -- public ------------------------------------------------------------
    def start(self) -> bool:
        self._thread.start()
        self._ready.wait(3.0)
        return self._ready.is_set()

    @property
    def visible(self) -> bool:
        return self._visible

    def show(self, text: str) -> None:
        text = tr(text)
        """Display ``text``; a no-op when it is already showing the same text."""
        text = (text or "").strip()
        if not text:
            self.hide()
            return
        with self._lock:
            if self._hwnd is None:
                return
            if self._visible and text == self._text:
                return
            try:
                self._payload = self._render(text)
            except Exception:  # noqa: BLE001 - never break the caller
                log.warning("提醒窗口渲染失败", exc_info=True)
                return
            self._text = text
        _user32.PostMessageW(self._hwnd, self.WM_SET_TEXT, 0, 0)

    def hide(self) -> None:
        with self._lock:
            hwnd = self._hwnd
            visible = self._visible
            self._text = ""
        if hwnd and visible:
            _user32.PostMessageW(hwnd, self.WM_HIDE, 0, 0)

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            hwnd = self._hwnd
        if hwnd:
            _user32.PostMessageW(hwnd, WM_DESTROY, 0, 0)
        if self._thread.is_alive():
            self._thread.join(2.0)

    # -- rendering ---------------------------------------------------------
    def _font(self) -> ImageFont.FreeTypeFont | None:
        for path in FONT_CANDIDATES:
            try:
                return ImageFont.truetype(path, self.font_px)
            except OSError:
                continue
        return None

    def _render(self, text: str) -> np.ndarray:
        font = self._font()
        pad_x, pad_y = 20, 14
        marker = self.font_px
        if font is None:  # pragma: no cover - Windows always has a font
            width = pad_x * 2 + len(text) * self.font_px // 2
            height = pad_y * 2 + self.font_px + 8
        else:
            probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
            box = probe.textbbox((0, 0), text, font=font)
            tw, th = box[2] - box[0], box[3] - box[1]
            width = tw + pad_x * 2
            height = th + pad_y * 2

        width += marker + 12
        image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle(
            [(0, 0), (width - 1, height - 1)], radius=10, fill="#1a1a1d", outline="#3d3d42"
        )
        x, y = pad_x + marker // 2, height // 2
        draw.ellipse((pad_x, y-marker//2, pad_x+marker, y+marker//2), outline="#f2bb53", width=2)
        draw.line((x, y-marker//4, x, y+1), fill="#f2bb53", width=3)
        draw.ellipse((x-1, y+4, x+1, y+6), fill="#f2bb53")
        if font is not None:
            draw.text((pad_x+marker+12, pad_y-box[1]), text, font=font, fill="#f5f5f6")

        rgba = np.asarray(image)
        bgra = np.empty_like(rgba)
        bgra[..., 0] = rgba[..., 2]
        bgra[..., 1] = rgba[..., 1]
        bgra[..., 2] = rgba[..., 0]
        bgra[..., 3] = rgba[..., 3]
        return np.ascontiguousarray(bgra)

    # -- window thread -----------------------------------------------------
    def _run(self) -> None:
        hinst = _kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = self.CLASS_NAME
        _user32.RegisterClassW(ctypes.byref(wc))  # 1410 = already registered, fine

        hwnd = _user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
            | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE,
            self.CLASS_NAME, "presence-screen notice", WS_POPUP,
            0, 0, 10, 10, None, None, hinst, None,
        )
        if not hwnd:
            log.warning("无法创建提醒窗口 (err=%s)", ctypes.get_last_error())
            self._ready.set()
            return
        with self._lock:
            self._hwnd = hwnd
        _user32.ShowWindow(hwnd, SW_HIDE)
        self._ready.set()

        msg = _MSG()
        while not self._stop.is_set() and _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))
        self._release()

    def _release(self) -> None:
        if self._mem_dc is not None:
            if self._dib is not None and self._old_obj:
                _gdi32.SelectObject(self._mem_dc, self._old_obj)
                self._old_obj = None
            if self._dib is not None:
                _gdi32.DeleteObject(self._dib)
                self._dib = None
            _gdi32.DeleteDC(self._mem_dc)
            self._mem_dc = None
        if self._screen_dc is not None:
            _user32.ReleaseDC(None, self._screen_dc)
            self._screen_dc = None

    def _on_message(self, hwnd, message, wparam, lparam):  # noqa: ANN001
        if message == self.WM_SET_TEXT:
            self._present(hwnd)
            return 0
        if message == self.WM_HIDE:
            self._visible = False
            _user32.ShowWindow(hwnd, SW_HIDE)
            return 0
        if message == WM_DESTROY:
            _user32.PostQuitMessage(0)
            return 0
        return _user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _present(self, hwnd) -> None:  # noqa: ANN001
        with self._lock:
            payload = self._payload
        if payload is None:
            return
        height, width = payload.shape[:2]
        self._release()
        self._w, self._h = width, height
        vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        self._x = vx + max(0, (vw - width) // 2)
        self._y = vy + self.top_offset

        self._screen_dc = _user32.GetDC(None)
        self._mem_dc = _gdi32.CreateCompatibleDC(self._screen_dc)
        info = _BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height  # top-down rows
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0  # BI_RGB
        bits = ctypes.c_void_p()
        self._dib = _gdi32.CreateDIBSection(
            self._mem_dc, ctypes.byref(info), 0, ctypes.byref(bits), None, 0
        )
        ctypes.memmove(bits, payload.ctypes.data, payload.nbytes)
        self._old_obj = _gdi32.SelectObject(self._mem_dc, self._dib)

        dest = wintypes.POINT(self._x, self._y)
        size = wintypes.SIZE(width, height)
        src = wintypes.POINT(0, 0)
        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        _user32.UpdateLayeredWindow(
            hwnd, self._screen_dc, ctypes.byref(dest), ctypes.byref(size),
            self._mem_dc, ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA,
        )
        _user32.SetWindowPos(
            hwnd, HWND_TOPMOST, self._x, self._y, width, height,
            SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
        _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        self._visible = True
