"""Full-screen blurred privacy overlay ("模糊屏幕" mode).

When nobody is in front of the camera the app can either power the monitors off
or draw a blurred snapshot of the desktop on top of everything. The overlay is a
layered, topmost, click-capturing window covering the whole virtual desktop:

- it grabs the desktop **once** per cover and keeps a downscaled copy, so a
  changing blur strength (distance mode) re-renders from that copy instead of
  capturing the screen again;
- it renders a *static* blurred snapshot, so it costs 0% CPU while shown;
- it fills the desktop physically (the process is made DPI aware at startup);
- moving the mouse or clicking over it dismisses it immediately;
- it disappears with the process, and there is a hard safety timer.
"""

from __future__ import annotations

from .i18n import tr

import ctypes
import logging
import threading
import time
from ctypes import wintypes

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageGrab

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
ULW_ALPHA = 0x02
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
SW_HIDE = 0
SW_SHOW = 5
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_SHOWWINDOW = 0x0040
WM_APP = 0x8000
WM_DESTROY = 0x0002
WM_SETCURSOR = 0x0020
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_LBUTTONDBLCLK = 0x0203
WM_TIMER = 0x0113
TIMER_ANIM = 1
TIMER_CURSOR = 2
TIMER_LEVEL = 3
IDC_ARROW = 32512

FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhl.ttc",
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

_user32.DefWindowProcW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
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
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostQuitMessage.argtypes = [ctypes.c_int]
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
_user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    ctypes.POINTER(wintypes.SIZE), wintypes.HDC,
    ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
    ctypes.POINTER(_BLENDFUNCTION), wintypes.DWORD,
]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
_user32.LoadCursorW.restype = wintypes.HANDLE
_user32.SetCursor.argtypes = [wintypes.HANDLE]
_user32.SetCursor.restype = wintypes.HANDLE
_user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
_user32.SetTimer.restype = ctypes.c_size_t
_user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
_user32.KillTimer.restype = wintypes.BOOL


def enable_dpi_awareness() -> None:
    """Make screen metrics physical pixels; the overlay must fill the screen exactly."""
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)  # per-monitor
        return
    except Exception:  # noqa: BLE001 - older Windows
        pass
    try:
        _user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        log.debug("could not enable DPI awareness", exc_info=True)


def virtual_screen() -> tuple[int, int, int, int]:
    return (
        _user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


class BlurOverlay:
    """Shows a blurred snapshot of the desktop on top of everything."""

    CLASS_NAME = "PresenceScreenBlurOverlay"
    WM_SHOW = WM_APP + 1
    WM_HIDE = WM_APP + 2
    WM_LEVEL = WM_APP + 3

    def __init__(
        self,
        radius: int = 40,
        downscale: int = 8,
        dim: float = 0.86,
        hint: str = "已离开 · 动一下鼠标或按键恢复",
        fade_in_ms: int = 300,
        fade_out_ms: int = 180,
    ) -> None:
        self.radius = max(4, int(radius))
        self.downscale = max(2, int(downscale))
        self.dim = float(dim)
        self.hint = tr(hint)
        self.fade_in_ms = max(0, int(fade_in_ms))
        self.fade_out_ms = max(0, int(fade_out_ms))
        # what is on screen right now (radius / brightness of the snapshot)
        self._cur_radius = float(self.radius)
        self._cur_dim = float(self.dim)
        self._hint = hint
        # the snapshot: downscaled copy + its size, captured once per cover
        self._small: Image.Image | None = None
        self._size: tuple[int, int] = (0, 0)
        # level animation state
        self._level_from = (0.0, 1.0)
        self._level_to = (0.0, 1.0)
        self._level_ms = 0
        self._level_t0 = 0.0
        self._pending_level: tuple[float, float | None, int, str] | None = None

        self._hwnd: int | None = None
        self._visible = False
        self._payload: bytes | None = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="blur-overlay", daemon=True)
        self._wndproc = _WNDPROC(self._on_message)
        self._dib = None
        self._bits = None
        self._mem_dc = None
        self._screen_dc = None
        self._old_obj = None
        self._cursor_handle = None
        self._x = self._y = self._w = self._h = 0
        self._shown_at = 0.0
        self._dismiss_armed_at = 0.0
        self._fading: str | None = None
        self._fade_start = 0.0
        self._fade_duration_ms = 0
        self._requested_fade_in_ms = self.fade_in_ms

    # -- public ------------------------------------------------------------
    def start(self) -> bool:
        self._thread.start()
        self._ready.wait(3.0)
        return self._ready.is_set()

    def set_level(
        self,
        radius: float,
        dim: float | None = None,
        animate_ms: int = 320,
        hint: str = "",
    ) -> None:
        """Blur harder / dim further *without* grabbing the screen again.

        Used by distance mode: the user is still sitting there, so the picture
        must not change under the blur; only its strength does. ``animate_ms``
        slides radius and brightness from the current values to the new ones, so
        two neighbouring steps are never a hard cut.
        """
        with self._lock:
            hwnd = self._hwnd
            if hwnd is None or not self._visible:
                return
            self._pending_level = (radius, dim, animate_ms, hint)
        _user32.PostMessageW(hwnd, self.WM_LEVEL, 0, 0)

    def is_visible(self) -> bool:
        return self._visible

    def show(
        self,
        black: bool = False,
        radius: float | None = None,
        dim: float | None = None,
        hint: str | None = None,
        *,
        fade_in_ms: int | None = None,
    ) -> bool:
        """Capture + blur the desktop, then display the overlay.

        ``black=True`` draws a plain black curtain instead: off mode fades that
        in before switching the panel off, so the screen never cuts abruptly.
        """
        with self._lock:
            hwnd = self._hwnd
        if hwnd is None:
            return False
        radius = self.radius if radius is None else max(0.0, float(radius))
        dim = self.dim if dim is None else max(0.0, min(1.0, float(dim)))
        hint = self.hint if hint is None else hint
        try:
            if black:
                payload = self._black_frame()
            else:
                self._capture()
                payload = self._frame(radius, dim, hint)
        except Exception:  # noqa: BLE001 - capture can fail on a locked session
            log.warning("截图失败，无法生成模糊遮罩", exc_info=True)
            return False
        self._cur_radius, self._cur_dim, self._hint = radius, dim, hint
        with self._lock:
            self._payload = payload
            self._pending_level = None
            self._requested_fade_in_ms = (
                self.fade_in_ms if fade_in_ms is None else max(0, int(fade_in_ms))
            )
        if _user32.PostMessageW(hwnd, self.WM_SHOW, 0, 0):
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not self._visible:
                time.sleep(0.01)
            if self._visible:
                return True
        with self._lock:
            if self._payload is payload:
                self._payload = None
        return False

    def hide(self) -> None:
        with self._lock:
            hwnd = self._hwnd
        if hwnd:
            _user32.PostMessageW(hwnd, self.WM_HIDE, 0, 0)

    def stop(self) -> None:
        self.hide()
        self._stop.set()
        with self._lock:
            hwnd = self._hwnd
        if hwnd:
            _user32.PostMessageW(hwnd, WM_DESTROY, 0, 0)
        if self._thread.is_alive():
            self._thread.join(2.0)

    # -- rendering ---------------------------------------------------------
    def _capture(self) -> None:
        """Grab the desktop once and keep a downscaled copy.

        Every later re-blur works from this copy. Distance mode changes the blur
        strength while the user is still in front of the screen, and re-grabbing
        would make the picture underneath change for no reason -- plus it costs
        ~40 ms a frame.
        """
        image = ImageGrab.grab(all_screens=True).convert("RGB")
        width, height = image.size
        ds = self.downscale
        small = image.resize((max(1, width // ds), max(1, height // ds)), Image.BILINEAR)
        rgb = np.asarray(small)
        # store the pixels already in BGRA order, so a frame is just
        # blur -> upscale -> memmove (no per-pixel channel pass)
        bgra = np.empty((rgb.shape[0], rgb.shape[1], 4), dtype=np.uint8)
        bgra[..., 0] = rgb[..., 2]
        bgra[..., 1] = rgb[..., 1]
        bgra[..., 2] = rgb[..., 0]
        bgra[..., 3] = 255
        self._small = Image.fromarray(bgra, "RGBA")
        self._size = (width, height)

    def _frame(self, radius: float, dim: float, hint: str) -> bytes:
        """Blur the cached snapshot at ``radius`` and return BGRA bytes."""
        small = self._small
        if small is None:
            raise RuntimeError("没有截图快照")
        if dim < 0.999:
            small = self._scale(small, dim)
        if radius >= 0.5:
            small = small.filter(ImageFilter.GaussianBlur(radius / self.downscale))
        pixels = cv2.resize(np.asarray(small), self._size, interpolation=cv2.INTER_LINEAR)
        if hint:
            image = Image.fromarray(pixels)
            self._draw_hint(image, hint)
            return image.tobytes()
        return pixels.tobytes()

    @staticmethod
    def _scale(image: Image.Image, factor: float) -> Image.Image:
        """Multiply the colour bands only -- blending would eat the alpha."""
        lut = [int(v * factor) for v in range(256)]
        red, green, blue, alpha = image.split()
        return Image.merge(
            "RGBA", (red.point(lut), green.point(lut), blue.point(lut), alpha)
        )

    def _black_frame(self) -> bytes:
        _, _, width, height = virtual_screen()
        bgra = np.zeros((height, width, 4), dtype=np.uint8)
        bgra[..., 3] = 255
        self._size = (width, height)
        return bgra.tobytes()

    def _draw_hint(self, image: Image.Image, text: str) -> None:
        font = None
        for path in FONT_CANDIDATES:
            try:
                font = ImageFont.truetype(path, max(18, image.width // 64))
                break
            except OSError:
                continue
        if font is None:
            return
        draw = ImageDraw.Draw(image)
        box = draw.textbbox((0, 0), text, font=font)
        tw, th = box[2] - box[0], box[3] - box[1]
        x = (image.width - tw) // 2
        y = image.height - th - max(40, image.height // 14)
        # The backing buffer uses BGRA, including for the tooltip palette.
        pad = max(8, th // 2)
        draw.rounded_rectangle(
            (x-2*pad, y-pad, x+tw+2*pad, y+th+pad), radius=pad,
            fill=(29, 26, 26, 255), outline=(66, 61, 61, 255),
        )
        draw.text((x-box[0], y-box[1]), text, font=font, fill=(246, 245, 245, 255))

    # -- window thread -----------------------------------------------------
    def _run(self) -> None:
        hinst = _kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = self.CLASS_NAME
        # Without a class cursor Windows keeps the previous one, which shows up as
        # the blue "busy" circle while the overlay is up.
        self._cursor_handle = _user32.LoadCursorW(None, IDC_ARROW)
        wc.hCursor = self._cursor_handle
        _user32.RegisterClassW(ctypes.byref(wc))  # 1410 = already registered, fine

        x, y, width, height = virtual_screen()
        hwnd = _user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            self.CLASS_NAME, "presence-screen cover", WS_POPUP,
            x, y, width, height, None, None, hinst, None,
        )
        if not hwnd:
            log.warning("无法创建模糊遮罩窗口 (err=%s)", ctypes.get_last_error())
            self._ready.set()
            return
        with self._lock:
            self._hwnd = hwnd
        _user32.ShowWindow(hwnd, SW_HIDE)
        self._ready.set()
        log.debug("模糊遮罩窗口已创建 hwnd=%s", hwnd)

        msg = _MSG()
        while not self._stop.is_set() and _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))

        self._release_resources()

    def _release_resources(self) -> None:
        if self._mem_dc is not None:
            if self._dib is not None and self._old_obj:
                _gdi32.SelectObject(self._mem_dc, self._old_obj)
                self._old_obj = None
            if self._dib is not None:
                _gdi32.DeleteObject(self._dib)
                self._dib = None
            self._bits = None
            _gdi32.DeleteDC(self._mem_dc)
            self._mem_dc = None
        if self._screen_dc is not None:
            _user32.ReleaseDC(None, self._screen_dc)
            self._screen_dc = None

    def _on_message(self, hwnd, message, wparam, lparam):  # noqa: ANN001
        if message == self.WM_SHOW:
            self._present(hwnd)
            return 0
        if message == self.WM_HIDE:
            self._start_fade_out(hwnd)
            return 0
        if message == self.WM_LEVEL:
            self._start_level(hwnd)
            return 0
        if message == WM_TIMER and wparam == TIMER_ANIM:
            self._on_timer(hwnd)
            return 0
        if message == WM_TIMER and wparam == TIMER_LEVEL:
            self._on_level_timer(hwnd)
            return 0
        if message == WM_TIMER and wparam == TIMER_CURSOR:
            # Windows may leave the "app starting" (blue circle) cursor behind
            # after a busy moment; keep the pointer a plain arrow over the cover.
            if self._visible and self._cursor_handle:
                _user32.SetCursor(self._cursor_handle)
            return 0
        if message in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_LBUTTONDBLCLK):
            self._maybe_dismiss()
            return 0
        if message == WM_SETCURSOR:
            _user32.SetCursor(self._cursor_handle)
            return 1
        if message == WM_DESTROY:
            _user32.PostQuitMessage(0)
            return 0
        return _user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _maybe_dismiss(self) -> None:
        if not self._visible:
            return
        now = time.monotonic()
        if now - self._dismiss_armed_at < 0.8:
            return  # ignore the spurious events right after showing
        cur = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(cur))
        dx = cur.x - self._cursor[0]
        dy = cur.y - self._cursor[1]
        if dx * dx + dy * dy < 100:  # < 10 px: not a deliberate move
            return
        self._visible = False
        self._start_fade_out(self._hwnd)

    def _update_layered(self, hwnd, alpha: int) -> None:  # noqa: ANN001
        dest = wintypes.POINT(self._x, self._y)
        size = wintypes.SIZE(self._w, self._h)
        src = wintypes.POINT(0, 0)
        blend = _BLENDFUNCTION(AC_SRC_OVER, 0, max(0, min(255, alpha)), AC_SRC_ALPHA)
        _user32.UpdateLayeredWindow(
            hwnd, self._screen_dc, ctypes.byref(dest), ctypes.byref(size),
            self._mem_dc, ctypes.byref(src), 0, ctypes.byref(blend), ULW_ALPHA,
        )

    def _start_fade_out(self, hwnd) -> None:  # noqa: ANN001
        """Fade out on a timer instead of sleeping: a blocked UI thread makes
        Windows show the blue "app starting" cursor."""
        if not hwnd:
            return
        self._visible = False
        _user32.KillTimer(hwnd, TIMER_CURSOR)
        _user32.KillTimer(hwnd, TIMER_LEVEL)
        if self._dib is None:
            _user32.ShowWindow(hwnd, SW_HIDE)
            return
        if self.fade_out_ms <= 0:
            _user32.ShowWindow(hwnd, SW_HIDE)
            self._release_resources()
            return
        self._fading = "out"
        self._fade_start = time.monotonic()
        self._fade_duration_ms = self.fade_out_ms
        _user32.SetTimer(hwnd, TIMER_ANIM, 16, None)

    def _on_timer(self, hwnd) -> None:  # noqa: ANN001
        t = (time.monotonic() - self._fade_start) * 1000.0 / max(1, self._fade_duration_ms)
        if self._fading == "in":
            self._update_layered(hwnd, int(255 * min(1.0, t)))
            if t >= 1.0:
                _user32.KillTimer(hwnd, TIMER_ANIM)
                self._fading = None
                self._finish_show()
        elif self._fading == "out":
            self._update_layered(hwnd, int(255 * max(0.0, 1.0 - t)))
            if t >= 1.0:
                _user32.KillTimer(hwnd, TIMER_ANIM)
                self._fading = None
                _user32.ShowWindow(hwnd, SW_HIDE)
                self._release_resources()
        else:
            _user32.KillTimer(hwnd, TIMER_ANIM)

    def _finish_show(self) -> None:
        cur = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(cur))
        self._cursor = (cur.x, cur.y)
        self._shown_at = time.monotonic()
        self._dismiss_armed_at = self._shown_at
        self._visible = True
        if self._cursor_handle:
            _user32.SetCursor(self._cursor_handle)
        if self._hwnd:
            _user32.SetTimer(self._hwnd, TIMER_CURSOR, 250, None)

    def _start_level(self, hwnd) -> None:  # noqa: ANN001
        with self._lock:
            pending = self._pending_level
            self._pending_level = None
        if pending is None or self._bits is None or not self._visible:
            return
        radius, dim, animate_ms, self._hint = pending
        self._level_from = (self._cur_radius, self._cur_dim)
        self._level_to = (max(0.0, float(radius)), self._cur_dim if dim is None else float(dim))
        self._level_ms = max(0, int(animate_ms))
        if self._level_ms <= 0:
            _user32.KillTimer(hwnd, TIMER_LEVEL)
            self._apply_level(hwnd, *self._level_to)
            self._cur_radius, self._cur_dim = self._level_to
            return
        self._level_t0 = time.monotonic()
        _user32.SetTimer(hwnd, TIMER_LEVEL, 16, None)

    def _on_level_timer(self, hwnd) -> None:  # noqa: ANN001
        """Slide radius + brightness to the new step (one render per tick)."""
        t = (time.monotonic() - self._level_t0) * 1000.0 / max(1, self._level_ms)
        t = min(1.0, t)
        eased = t * t * (3.0 - 2.0 * t)  # ease in-out: linear reads as a snap
        r0, d0 = self._level_from
        r1, d1 = self._level_to
        radius = r0 + (r1 - r0) * eased
        dim = d0 + (d1 - d0) * eased
        self._apply_level(hwnd, radius, dim)
        # A later target starts from the values last drawn on this window thread.
        self._cur_radius, self._cur_dim = radius, dim
        if t >= 1.0:
            _user32.KillTimer(hwnd, TIMER_LEVEL)
            self._cur_radius, self._cur_dim = r1, d1

    def _apply_level(self, hwnd, radius: float, dim: float) -> None:  # noqa: ANN001
        if self._bits is None:
            return
        try:
            payload = self._frame(radius, dim, self._hint)
        except Exception:  # noqa: BLE001 - one bad frame must not kill the cover
            log.debug("重绘模糊帧失败", exc_info=True)
            return
        if len(payload) != self._w * self._h * 4:
            return
        ctypes.memmove(self._bits, payload, len(payload))
        self._update_layered(hwnd, 255)

    def _present(self, hwnd) -> None:  # noqa: ANN001
        with self._lock:
            payload = self._payload
            self._payload = None
            fade_in_ms = self._requested_fade_in_ms
        if not payload:
            return
        width, height = self._size
        if width <= 0 or height <= 0 or len(payload) != width * height * 4:
            log.warning("模糊遮罩载荷尺寸不符，放弃显示")
            return
        self._release_resources()
        self._w, self._h = width, height
        self._x, self._y, _, _ = virtual_screen()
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
        ctypes.memmove(bits, payload, len(payload))
        self._old_obj = _gdi32.SelectObject(self._mem_dc, self._dib)
        self._bits = bits

        # place it fully transparent, show it, then raise the alpha on a timer
        self._update_layered(hwnd, 0)
        _user32.SetWindowPos(
            hwnd, HWND_TOPMOST, self._x, self._y, width, height, SWP_SHOWWINDOW
        )
        _user32.SetForegroundWindow(hwnd)

        if fade_in_ms <= 0:
            _user32.KillTimer(hwnd, TIMER_ANIM)
            self._fading = None
            self._update_layered(hwnd, 255)
            self._finish_show()
        else:
            self._fading = "in"
            self._fade_start = time.monotonic()
            self._fade_duration_ms = fade_in_ms
            _user32.SetTimer(hwnd, TIMER_ANIM, 16, None)
        log.info("已显示模糊遮罩 (%dx%d, 淡入 %dms)", width, height, fade_in_ms)
