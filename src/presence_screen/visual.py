"""Native Tk controls using the PersonalVisual token set."""

from __future__ import annotations

from .i18n import tr

import ctypes
import json
import time
import tkinter as tk
import winreg
from ctypes import wintypes
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageTk

from .icon import draw as app_icon

TOKENS = json.loads(Path(__file__).with_name("tokens.json").read_text(encoding="utf-8"))
ICONS = {
    "camera": "\ue714", "pause": "\ue769", "play": "\ue768", "moon": "\ue708",
    "sun": "\ue706", "check": "\ue73e", "folder": "\ue8b7", "exit": "\ue7e8",
    "tray": "\ue74b",
}


def system_theme() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            if not winreg.QueryValueEx(key, "AppsUseLightTheme")[0]:
                return "dark"
    except OSError:
        pass
    return "light"


class Theme:
    def __init__(self, window, width, height, name=None, scale=None):
        self.name = name if name in ("dark", "light") else system_theme()
        self.colors = TOKENS[self.name]
        user = ctypes.windll.user32
        work = wintypes.RECT()
        if not user.SystemParametersInfoW(48, 0, ctypes.byref(work), 0):  # SPI_GETWORKAREA
            work.right, work.bottom = window.winfo_screenwidth(), window.winfo_screenheight()
        sw, sh = work.right - work.left, work.bottom - work.top
        dpi = getattr(user, "GetDpiForSystem", lambda: 96)() / 96
        self.scale = min(scale or dpi, (sw - 24) / width, (sh - 56 * dpi) / height)
        w, h = self.px(width), self.px(height)
        x, y = work.left + (sw - w) // 2, work.top + max(0, (sh - h - 40) // 2)
        window.overrideredirect(True)
        motion = wintypes.BOOL()
        self.animate = not user.SystemParametersInfoW(0x1042, 0, ctypes.byref(motion), 0) or motion.value
        window.geometry(f"{w}x{h}+{x}+{y}")
        window.resizable(False, False)
        window.configure(bg=self["page"])
        self.sizes = {k[5:]: float(v[:-3]) * 16 for k, v in TOKENS["common"].items()
                      if k.startswith("text-")}
        self.control = int(TOKENS["common"]["control-size"][:-2])

    def __getitem__(self, key):
        return self.colors.get(key, key)

    def radius(self, key):
        return int(self["radius-" + key][:-2])

    def px(self, n):
        return round(n * self.scale)

    def font(self, size="body", bold=False):
        return ("Microsoft YaHei UI", -self.px(self.sizes.get(size, size)),
                "bold" if bold else "normal")

    def recolor(self, window, name):
        self.name, self.colors = name, TOKENS[name]
        window.configure(bg=self["page"])
        icons = [ImageTk.PhotoImage(app_icon(name == "dark", size), master=window)
                 for size in (64, 32, 16)]
        window.iconphoto(False, *icons)

    def chrome(self, window, *, drag_all=False):
        """Keep a draggable, borderless window with an Alt+Tab entry."""
        self.recolor(window, self.name)
        window.update_idletasks()
        user = ctypes.windll.user32
        hwnd = user.GetParent(window.winfo_id())
        style = user.GetWindowLongW(hwnd, -20)
        user.SetWindowLongW(hwnd, -20, (style & ~0x80) | 0x40000)
        corner = wintypes.DWORD(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), 4)

        def start(event):
            window._drag = None
            if event.widget is window or (isinstance(event.widget, Surface) and not isinstance(event.widget, Button)):
                top = event.y_root - window.winfo_rooty()
                if drag_all or top < self.px(70):
                    window._drag = (event.x_root - window.winfo_rootx(), top)

        def drag(event):
            if getattr(window, "_drag", None):
                dx, dy = window._drag
                window.geometry(f"+{event.x_root-dx}+{event.y_root-dy}")

        window.bind("<ButtonPress-1>", start)
        window.bind("<B1-Motion>", drag)


def monitor_art(mode, size):
    """Small monitor illustrations distinguishing the three protection effects."""
    art = Image.new("RGBA", (240, 192))
    draw = ImageDraw.Draw(art)
    draw.rounded_rectangle((109, 143, 131, 174), 3, fill="#83838b")
    draw.rounded_rectangle((74, 171, 166, 180), 4, fill="#62626a")
    draw.rounded_rectangle((4, 9, 236, 154), 19, fill="#232328", outline="#74747c", width=3)
    scene = Image.new("RGB", (210, 123), "#18181b")
    panel = ImageDraw.Draw(scene)
    if mode == "off":
        panel.ellipse((80, 35, 132, 87), fill="#fafafa")
        panel.ellipse((96, 24, 143, 72), fill="#18181b")
        for x, y in ((125, 40), (137, 59)):
            panel.polygon([(x-6, y), (x-1, y-2), (x, y-8), (x+2, y-2),
                           (x+6, y), (x+1, y+2), (x, y+7), (x-2, y+2)], fill="white")
    else:
        panel.rectangle((0, 0, 210, 123), fill="#dedde0")
        panel.ellipse((132, 14, 172, 54), fill="white")
        panel.polygon([(0, 86), (66, 22), (175, 123), (0, 123)], fill="#73737c")
        panel.polygon([(0, 123), (155, 56), (210, 86), (210, 123)], fill="#42424c")
        soft = scene.filter(ImageFilter.GaussianBlur(14))
        if mode == "distance":
            for x, blur in ((70, 6), (140, 18)):
                strip = scene.filter(ImageFilter.GaussianBlur(blur)).crop((x, 0, x+70, 123))
                scene.paste(strip, (x, 0))
                panel.line((x, 0, x, 123), fill="white", width=4)
        else:
            scene = soft
    art.paste(scene, (15, 20))
    return art.resize(size, Image.Resampling.LANCZOS)


class Surface(tk.Canvas):
    """Logical pixels throughout. Text stays native and only shapes are rasterised."""

    def __init__(self, parent, ui, x, y, w, h, bg="panel", *, focus=False):
        self.ui, self.w, self.h = ui, w, h
        self.images = []
        self._motion = None
        self.position = None
        self.target = None
        super().__init__(parent, bg=ui[bg], bd=0, highlightthickness=0, takefocus=focus)
        self.place(x=ui.px(x), y=ui.px(y), width=ui.px(w), height=ui.px(h))
        if not focus:
            self.bind("<Button-1>", lambda _: self.winfo_toplevel().focus_set())

    def glide(self, target, paint, duration=190):
        """Retarget from the displayed position, even during rapid successive clicks."""
        if self.target == target:
            return
        self.target = target
        if self._motion is not None:
            self.after_cancel(self._motion)
            self._motion = None
        if target is None or self.position is None or not self.ui.animate:
            self.position = target
            paint(target)
            return
        origin, start = self.position, time.perf_counter()

        def step():
            t = min(1, (time.perf_counter()-start)*1000/duration)
            self.position = target + (origin-target)*(1-t)**3
            paint(self.position)
            self._motion = self.after(15, step) if t < 1 else None

        step()

    def destroy(self):
        if self._motion is not None:
            self.after_cancel(self._motion)
            self._motion = None
        self.images.clear()
        super().destroy()

    def photo(self, x, y, image):
        photo = ImageTk.PhotoImage(image, master=self)
        self.images.append(photo)
        return self.create_image(self.ui.px(x), self.ui.px(y), image=photo, anchor="nw")

    def box(self, x, y, w, h, fill, radius=6, edge=None, weight=1):
        p = self.ui.px
        size = p(w), p(h)
        # Only supersample small regions to keep memory bounded at high DPI.
        factor = 3 if min(size) < 180 else 1
        a, b = (n * factor for n in size)
        image = Image.new("RGBA", (a, b))
        ImageDraw.Draw(image).rounded_rectangle(
            (0, 0, a-1, b-1), radius=p(radius)*factor, fill=self.ui[fill],
            outline=self.ui[edge] if edge else None, width=max(1, p(weight)*factor),
        )
        if factor > 1:
            image = image.resize(size, Image.Resampling.LANCZOS)
        return self.photo(x, y, image)

    def panel(self, heading=48):
        r = self.ui.radius("panel")
        self.box(0, 2, self.w, self.h-2, "line", r)
        self.box(0, 0, self.w, self.h-2, "panel", r, "line")
        if heading:
            self.rule(1, heading, self.w-2)

    def rule(self, x, y, w, color="line", height=1):
        p = self.ui.px
        return self.create_rectangle(p(x), p(y), p(x+w), p(y+height),
                                     fill=self.ui[color], outline="")

    def label(self, x, y, text, size="body", color="ink", bold=False, anchor="w", width=0):
        return self.create_text(
            self.ui.px(x), self.ui.px(y), text=tr(text), font=self.ui.font(size, bold),
            anchor=anchor, fill=self.ui[color], width=self.ui.px(width),
        )

    def icon(self, x, y, name, color="ink", size=16):
        p = self.ui.px
        return self.create_text(p(x), p(y), text=ICONS[name], anchor="center",
                                font=("Segoe MDL2 Assets", -p(size)), fill=self.ui[color])

    def update_text(self, item, text, color="ink"):
        text = tr(text)
        if self.itemcget(item, "text") != text or self.itemcget(item, "fill") != self.ui[color]:
            self.itemconfigure(item, text=text, fill=self.ui[color])


class Segments(Surface):
    """Move one selection across the clipped canvases of adjacent buttons."""

    def __init__(self, parent, y, width, options, command):
        ui = parent.ui
        # Round once in physical pixels so the last option cannot lose a border.
        inset = ui.px(4)
        step = round((ui.px(width) - 2*inset) / len(options))
        width = (step*len(options) + 2*inset) / ui.scale
        height = (ui.px(38) - 2*inset) / ui.scale
        super().__init__(parent, ui, 192, y-19, width, 38)
        radius = (ui.px(ui.radius("well")) + inset) / ui.scale
        self.box(0, 0, width, 38, "well", radius, "line")
        self.buttons = {}
        for i, (label, value) in enumerate(options):
            x = i*step
            button = Button(self, (inset+x)/ui.scale, 4, step/ui.scale, label,
                            lambda v=value: command(v), style="segment", bg="well", h=height)
            button.offset = x
            self.buttons[value] = button

    def select(self, value):
        target = None
        for key, button in self.buttons.items():
            active = abs(key-value) < .0001
            button.change(active=active)
            if active:
                target = button.offset
        self.glide(target, self._move)

    def _move(self, x):
        for button in self.buttons.values():
            button.slide_to(x)


class Button(Surface):
    """Keyboard-focusable button, tab, segmented option or switch."""

    def __init__(self, parent, x, y, w, text, command, *, h=None, icon=None,
                 style="button", bg="panel", art=None, caption=None):
        super().__init__(parent, parent.ui, x, y, w, h or parent.ui.control, bg, focus=True)
        self.text, self.icon_name, self.command = text, icon, command
        self.style, self.caption, self.art = style, caption, art
        self.slide = None
        self.active = self.focused = False
        self.enabled = True
        self.configure(cursor="hand2")
        self.bind("<FocusIn>", lambda _: self.change(focused=True))
        self.bind("<FocusOut>", lambda _: self.change(focused=False))
        self.bind("<Button-1>", lambda _: self.winfo_toplevel().focus_set())
        self.bind("<ButtonRelease-1>", self._release)
        for key in ("<Return>", "<space>"):
            self.bind(key, lambda _: self.invoke())
        self._draw()

    def _release(self, event):
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.invoke()

    def invoke(self):
        if self.enabled:
            self.command()

    def change(self, **kwargs):
        if any(getattr(self, k) != v for k, v in kwargs.items()):
            for k, v in kwargs.items():
                setattr(self, k, v)
            self.configure(cursor="hand2" if self.enabled else "", takefocus=self.enabled)
            self._draw()

    def move_outline(self, y):
        self.slide = y
        self.coords(self.marker, 0, self.ui.px(y) - self.offset)

    def slide_to(self, x):
        self.slide = x
        self.coords(self.marker, -10000 if x is None else round(x)-self.offset, 0)

    def _draw(self):
        self.delete("all")
        self.images.clear()
        w, h, style = self.w, self.h, self.style
        fg = "ink" if self.enabled else "muted"
        edge = "focus" if self.focused else "card-line"
        if style == "mode":
            r = self.ui.radius("card")
            self.box(0, 5, w, h-9, "line", r)
            self.box(0, 4, w, h-10, "card", r, edge)
            self.photo(15, h/2-24, self.art)
            self.label(90, h/2-13, self.text, 15, fg, True)
            self.label(90, h/2+12, self.caption, "caption", "muted")
            self.box(w-35, h/2-9, 17, 17, "signal" if self.active else "card", 9,
                     "signal" if self.active else "card-line")
            if self.active:
                self.icon(w-26.5, h/2, "check", "panel", 11)
            self.marker = self.box(0, -self.h, w, h-10, None, r, "signal", 2)
            if self.slide is not None:
                self.move_outline(self.slide)
            return
        if style == "switch":
            fill = "signal" if self.active and self.enabled else "card-line"
            self.box(3, 5, 40, 22, fill, 11, "focus" if self.focused else fill)
            self.knob = self.box(6, 8, 16, 16, "panel", 8)
            def move(x):
                self.coords(self.knob, self.ui.px(x), self.ui.px(8))
            if not self.winfo_ismapped():
                self.position = None
                self.target = None
            self.glide(24 if self.active else 6, move, 150)
            move(self.position)
            return
        if style == "tab":
            self.rule(0, h-1, w, "line")
            if self.focused:
                self.box(2, 4, w-4, h-10, "hover", 6, "focus")
            self.label(w/2, h/2, self.text, "heading", "ink" if self.active else "muted",
                       self.active, "center")
            return
        if style == "segment":
            r = self.ui.radius("well")
            if self.focused:
                self.box(0, 0, w, h, "hover", r, edge if self.focused else None)
            self.marker = self.box(0, 0, w, h, "card", r, edge)
            self.slide_to(self.slide)
            self.label(w/2, h/2, self.text, 13, fg, self.active, "center")
            return
        if style == "primary":
            self.box(0, 0, w, h, "focus" if self.focused else "signal", self.ui.radius("well"))
            fg = "panel"
        elif style != "quiet" or self.focused:
            self.box(0, 0, w, h, "control", self.ui.radius("well"), edge)
        if self.icon_name:
            self.icon(18 if self.text else w/2, h/2, self.icon_name, fg, 15)
        if self.text:
            self.label(w/2 + (10 if self.icon_name else 0), h/2, self.text, 13, fg, anchor="center")
