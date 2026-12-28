"""On-demand camera preview. No inference or second camera capture."""

from __future__ import annotations

from .i18n import tr

import logging
import threading
import tkinter as tk

import cv2
import numpy as np
from PIL import Image, ImageTk

from . import screen
from .controller import State
from .visual import Button, Surface, Theme

log = logging.getLogger(__name__)
WINDOW_NAME = tr("人走屏灭 · 摄像头预览")
ACCEPTED = (115, 222, 89)
REJECTED = (45, 154, 255)
RANGE = (75, 219, 255)


class PreviewWindow:
    """Use the settings event loop in tray mode, and a local loop for --preview."""

    def __init__(self, camera, controller):
        self.camera, self.controller = camera, controller
        self._requested = threading.Event()
        self._thread = None
        self._view = None
        self.dispatch = None

    def is_open(self):
        return self._requested.is_set()

    def open(self):
        if self.is_open():
            return True
        self._requested.set()
        if self.dispatch:
            self.dispatch("preview")
        elif not self._thread or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._standalone, name="preview", daemon=True)
            self._thread.start()
        return True

    def close(self):
        self._requested.clear()
        if self.dispatch:
            self.dispatch("preview")

    def toggle(self):
        self.close() if self.is_open() else self.open()

    def sync(self, parent):
        if self._view:
            self._view.close()
            self._view = None
        if self.is_open():
            try:
                self._view = _View(tk.Toplevel(parent), self)
            except Exception:
                self._requested.clear()
                log.exception("无法打开预览")

    def show_angle(self, angle):
        if self._view:
            self._view.show_angle(angle)

    def recolor(self, theme):
        if self._view:
            self._view.recolor(theme)

    def show_blocking(self):
        self._requested.set()
        self._standalone()

    def _standalone(self):
        try:
            root = tk.Tk()
            view = _View(root, self)
            root.mainloop()
            del view
        finally:
            self._requested.clear()


class _View:
    def __init__(self, window, preview):
        self.window = window
        self.preview = preview
        self.ctrl = preview.controller
        self.detector = self.ctrl.detector
        self.last_frame = self.photo = self.mask_key = None
        self.timer = None
        window.withdraw()
        window.title(WINDOW_NAME)
        ui = self.ui = Theme(window, 792, 416, self.ctrl.cfg["app"].get("theme"))
        self.view = Surface(window, ui, 16, 16, 512, 384, "#141416")
        self.empty = self.view.label(256, 192, "等待摄像头画面…", color="#f5f5f6", anchor="center")
        self.feed = self.view.create_image(ui.px(256), ui.px(192))
        self.pending_angle = self.redraw = self.rendered_angle = None
        self._panel()
        window.protocol("WM_DELETE_WINDOW", preview.close)
        window.bind("<Escape>", lambda _: preview.close())
        window.bind("<q>", lambda _: preview.close())
        ui.chrome(window, drag_all=True)
        window.deiconify()
        window.lift()
        self._tick()

    def _panel(self):
        panel = self.panel = Surface(self.window, self.ui, 544, 16, 232, 384, "page")
        panel.panel()
        panel.label(16, 24, "实时检测", "heading", bold=True)
        self.count = panel.label(216, 24, "", anchor="e")
        self.status = panel.label(16, 86, "", 13, width=199)
        self.extra = panel.label(16, 131, "", "caption", "muted", width=198)
        panel.rule(16, 162, 200)
        self.range = panel.label(16, 186, "", bold=True)
        self.fov = panel.label(16, 212, "", "caption", "muted")
        for i, (tone, text) in enumerate(((RANGE, "判定范围"), (ACCEPTED, "计入检测"),
                                          (REJECTED, "转头或超出范围"))):
            y = 246 + i * 27
            panel.box(17, y-5, 10, 10, "#%02x%02x%02x" % tone[::-1], 3)
            panel.label(38, y, text, 13)
        Button(panel, 16, 330, 200, "关闭预览", self.preview.close)

    def recolor(self, theme):
        old = self.panel
        self.ui.recolor(self.window, theme)
        self._panel()
        self.refresh()
        self.window.update_idletasks()
        old.destroy()

    def show_angle(self, angle):
        self.pending_angle = angle
        if self.redraw is None:
            self.redraw = self.window.after(16, self._paint_angle)

    def _paint_angle(self):
        self.redraw = None
        self.refresh()

    def close(self):
        if self.redraw is not None:
            self.window.after_cancel(self.redraw)
        if self.timer is not None:
            self.window.after_cancel(self.timer)
        self.photo = None
        self.window.destroy()

    def _tick(self):
        if not self.preview.is_open():
            if not self.preview.dispatch:
                self.close()
            return
        try:
            if self.window.state() != "iconic":
                self.refresh()
        except Exception:
            log.exception("预览显示失败")
            self.preview.close()
        fps = max(1, min(15, self.preview.camera.fps))
        self.timer = self.window.after(max(33, min(120, round(500/fps))), self._tick)

    def refresh(self):
        frame, timestamp = self.preview.camera.latest(max_age=2.0)
        c, panel = self.ctrl, self.panel
        valid = frame is not None and c.camera_ok
        angle = self.pending_angle
        if angle is None:
            angle = getattr(self.detector, "max_angle_deg", 0)
        if frame is None:
            self.last_frame = self.photo = None
            self.view.itemconfigure(self.feed, image="")
        elif timestamp != self.last_frame or self.rendered_angle != angle:
            image = self._draw(frame.copy(), angle) if valid else frame
            self.rendered_angle = angle
            h, w = image.shape[:2]
            scale = min(self.ui.px(512)/w, self.ui.px(384)/h)
            resized = cv2.resize(image, (round(w*scale), round(h*scale)))
            rgb = Image.fromarray(cv2.cvtColor(resized, cv2.COLOR_BGR2RGB))
            self.photo = ImageTk.PhotoImage(rgb, master=self.window)
            self.view.itemconfigure(self.feed, image=self.photo)
            self.last_frame = timestamp
        count = f"{c.frontal_count} 人" if valid else "—"
        panel.update_text(self.count, count)
        status = c.status_text() if valid else (c.status_text() if not c.camera_ok else "等待摄像头画面")
        panel.update_text(self.status, status, "ink" if valid else "pending")
        note = f"键鼠空闲 {screen.last_input_idle_seconds():.0f} 秒"
        if c.owner and c.owner.enrolled and c.state is State.HIDDEN:
            note += " · " + ("识别到本人" if c.owner_seen else "未识别到本人")
        panel.update_text(self.extra, note, "muted")
        panel.update_text(self.range, f"中心范围   ± {angle:g}°" if angle else "不限制角度")
        fov = getattr(self.detector, "hfov_deg", 0)
        panel.update_text(self.fov, f"镜头水平视角 {fov:g}°" if fov else "人体检测", "muted")

    def _draw(self, image, limit):
        h, w = image.shape[:2]
        det = self.detector
        if limit and hasattr(det, "range_ellipse"):
            cx, cy, ax, ay = det.range_ellipse(w, h, limit)
            key = (w, h, cx, cy, ax, ay)
            if self.mask_key != key:
                self.mask = np.full((h, w), 255, np.uint8)
                cv2.ellipse(self.mask, (cx, cy), (ax, ay), 0, 0, 360, 0, -1)
                self.mask_key = key
            cv2.copyTo(cv2.convertScaleAbs(image, alpha=0.45), self.mask, image)
            cv2.ellipse(image, (cx, cy), (ax, ay), 0, 0, 360, RANGE, 2, cv2.LINE_AA)

        faces = getattr(det, "last_faces", None)
        boxes = [f.box for f in faces] if faces is not None else self.ctrl.boxes
        for box in boxes:
            x1, y1, x2, y2 = box.as_ints()
            tone = ACCEPTED if box.frontal else REJECTED
            cv2.rectangle(image, (x1, y1), (x2, y2), tone, 2, cv2.LINE_AA)
            cv2.drawMarker(image, ((x1+x2)//2, (y1+y2)//2), tone, cv2.MARKER_CROSS, 12, 1)
            reason = ""
            if not box.frontal:
                reason = "turned " if abs(box.yaw_dev) > det.max_yaw_dev else "out "
            label = f"{reason}{box.score:.2f}  {box.angle_deg:.0f}deg  yaw {box.yaw_dev:+.2f}"
            origin = max(0, min(x1, w-226)), max(18, y1-6)
            cv2.putText(image, label, origin, cv2.FONT_HERSHEY_SIMPLEX, .46, (0, 0, 0), 3, cv2.LINE_AA)
            cv2.putText(image, label, origin, cv2.FONT_HERSHEY_SIMPLEX, .46, tone, 1, cv2.LINE_AA)
        return image
