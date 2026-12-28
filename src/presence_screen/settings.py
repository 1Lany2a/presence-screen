"""Landscape settings panel. Only the UI thread owns Tk objects."""

from __future__ import annotations

from .i18n import tr, ENGLISH

import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from typing import Callable

from .config import save_config
from .icon import draw as app_icon
from .visual import Button, Segments, Surface, Theme, monitor_art

log = logging.getLogger(__name__)

GEARS = (("10 秒", 10), ("30 秒", 30), ("1 分钟", 60), ("5 分钟", 300))
GUARDS = (("关", 0), ("2 秒", 2), ("5 秒", 5), ("10 秒", 10), ("30 秒", 30))
RATES = (("1", 1.0), ("2", 0.5), ("4", 0.25), ("5", 0.2), ("10", 0.1))
ACTIONS = (
    ("off", "关闭屏幕", "离开后关闭显示器"),
    ("blur", "模糊屏幕", "离开后模糊并调暗"),
    ("distance", "距离模糊", "离得越远，画面越模糊"),
)
WIDTH, HEIGHT = 912, 520


class Seconds:
    """Custom seconds entry paired with exact-match presets."""

    def __init__(self, parent, y, minimum, maximum, read, commit):
        ui = parent.ui
        self.read, self.commit = read, commit
        self.minimum, self.maximum = minimum, maximum
        self.frame = Surface(parent, ui, 447, y-17, 86, 34)
        self.frame.box(0, 0, 86, 34, "card", ui.radius("well"), "card-line")
        self.frame.label(66, 17, "秒", "caption", "muted", anchor="center")
        self.entry = tk.Entry(
            self.frame, font=ui.font(14), justify="center", relief="flat", bd=0,
            bg=ui["card"], fg=ui["ink"], insertbackground=ui["ink"], highlightthickness=1,
            highlightbackground=ui["card"], highlightcolor=ui["focus"],
            selectbackground=ui["signal"], selectforeground=ui["panel"],
        )
        p = ui.px
        self.entry.place(x=p(5), y=p(4), width=p(47), height=p(26))
        self.entry.bind("<FocusIn>", self._start)
        self.entry.bind("<Return>", lambda _: parent.focus_set())
        self.entry.bind("<FocusOut>", self._finish)
        self.entry.bind("<Escape>", self._cancel)
        self.editing = False
        self.sync()

    def _start(self, _event):
        self.before = self.entry.get()
        self.editing = True

    def _finish(self, _event):
        if not self.editing:
            return
        self.editing = False
        text = self.entry.get().strip()
        if text != self.before and text.isdecimal() and len(text) <= 5:
            self.commit(max(self.minimum, min(self.maximum, int(text))))
        self.sync()

    def _cancel(self, _event):
        self.editing = False
        self.sync()
        self.frame.focus_set()
        return "break"

    def sync(self):
        value = f"{self.read():g}"
        if not self.editing and value != self.entry.get():
            self.entry.delete(0, "end")
            self.entry.insert(0, value)


class Angle(Surface):
    def __init__(self, parent, y, commit, preview):
        self.preview = preview
        super().__init__(parent, parent.ui, 192, y-18, 341, 36, focus=True)
        self.commit = commit
        self.value = None
        self.dragging = False
        self.configure(cursor="hand2")
        self.bind("<Button-1>", self._move)
        self.bind("<B1-Motion>", self._move)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Left>", lambda _: self._step(-1))
        self.bind("<Right>", lambda _: self._step(1))
        for key in ("<FocusIn>", "<FocusOut>"):
            self.bind(key, lambda _: self._draw())

    def _move(self, event):
        self.focus_set()
        self.dragging = True
        self.value = min(60, max(5, round(5 + 55 * (event.x/self.ui.scale - 10) / 254)))
        self._draw()
        if self.preview:
            self.preview.show_angle(self.value)

    def _release(self, _event):
        self.dragging = False
        self.commit(self.value)
        if self.preview:
            self.preview.show_angle(None)

    def destroy(self):
        if self.dragging and self.preview:
            self.preview.show_angle(None)
        super().destroy()

    def _step(self, delta):
        self.commit(max(5, min(60, self.value + delta)))

    def sync(self, value):
        if not self.dragging and self.value != value:
            self.value = value
            self._draw()

    def _draw(self):
        self.delete("all")
        self.images.clear()
        x = 10 + 254 * max(0, min(1, (self.value - 5) / 55))
        self.box(10, 16, 254, 4, "line", 2)
        self.box(10, 16, max(4, x-10), 4, "signal", 2)
        if self.focus_get() is self:
            self.box(x-10, 8, 20, 20, "well", 10, "focus")
        self.box(x-8, 10, 16, 16, "panel", 8, "signal", 3)
        self.label(340, 18, f"± {self.value:g}°" if self.value else "不限", anchor="e")


class SettingsWindow:
    def __init__(
        self, controller, cfg: dict, config_path: Path, log_dir: str,
        quit_callback: Callable[[], None], preview=None,
    ) -> None:
        self.controller, self.cfg = controller, cfg
        self.config_path, self.log_dir = config_path, log_dir
        self.quit_callback, self.preview = quit_callback, preview
        self._queue: queue.Queue[str] = queue.Queue()
        self.on_theme = None
        self._root = None
        self.frame = None
        self._position = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="settings-ui", daemon=True)
        self._page = "detection"
        self._distance_page = False
        self._body = None
        self._save_error = False
        self._calibration_result = ""

    def start(self) -> bool:
        self._thread.start()
        return self._ready.wait(4.0) and self._root is not None

    def open(self) -> None:
        self._queue.put("open")

    def close(self) -> None:
        self._queue.put("close")

    def _run(self) -> None:
        try:
            root = tk.Tk()
            root.withdraw()
            root.title(tr("人走屏灭 · 设置"))
            self._root = root
            if self.preview:
                self.preview.dispatch = self._queue.put
            root.protocol("WM_DELETE_WINDOW", self._hide)
            root.bind("<Escape>", lambda _: self._hide())
        except Exception:
            log.exception("设置窗口构建失败")
            if self._root is not None:
                self._root.destroy()
                self._root = None
            self._ready.set()
            return
        self._ready.set()
        root.after(100, self._pump)
        root.after(700, self._poll_status)
        root.mainloop()

    def _build(self, root, scale=None):
        ui = self.ui = Theme(root, WIDTH, HEIGHT, self.cfg.get("app", {}).get("theme"), scale)
        if self._position:
            root.geometry(self._position)
        self._paint(root)
        ui.chrome(root)

    def _paint(self, root):
        ui = self.ui
        frame = self.frame = Surface(root, ui, 0, 0, WIDTH, HEIGHT, "page")
        frame.photo(17, 15, app_icon(ui.name == "dark", ui.px(44)))
        frame.label(70, 36, "人走屏灭", 16 if ENGLISH else 21, bold=True)
        shift = 62 if ENGLISH else 0
        frame.rule(173 + shift, 27, 1, height=20)
        self._dot = frame.create_oval(*map(ui.px, (193 + shift, 33, 201 + shift, 41)), outline="")
        self._status = frame.label(211 + shift, 36, "", 13, width=388 - shift)
        self._preview_btn = Button(frame, 722, 20, 120, "摄像头预览", self._toggle_preview,
                                   icon="camera", bg="page", h=34)
        Button(frame, 614, 20, 100, "打开日志", self._open_logs, icon="folder", bg="page", h=34)
        self._theme_btn = Button(frame, 850, 20, 42, "", self._theme,
                                 icon="sun" if ui.name == "dark" else "moon", bg="page", h=34)

        modes = Surface(frame, ui, 20, 74, 300, 374, "page")
        modes.panel()
        modes.label(18, 24, "保护模式", "heading", bold=True)
        modes.box(12, 60, 276, 300, "well", ui.radius("card")+10, "line")
        self._modes = {}
        for i, (key, title, hint) in enumerate(ACTIONS):
            art = monitor_art(key, (ui.px(60), ui.px(48)))
            self._modes[key] = Button(
                modes, 22, 66+i*96, 256, title, lambda k=key: self._set_mode(k),
                style="mode", art=art, caption=hint, bg="well", h=96,
            )
            self._modes[key].offset = ui.px(66+i*96) - ui.px(66)

        panel = self._panel = Surface(frame, ui, 336, 74, 556, 374, "page")
        panel.panel()
        self._tabs = {}
        for i, (key, label) in enumerate((("detection", "检测与触发"), ("privacy", "恢复与隐私"))):
            self._tabs[key] = Button(panel, 8+i*120, 2, 116, label, lambda k=key: self._show(k),
                                     style="tab", h=47)

        self._underline = tk.Frame(panel, bg=ui["signal"])
        self._feedback_icon = frame.icon(29, 483, "check", "muted", 16)
        self._feedback = frame.label(45, 483, "", 13, "muted")
        actions = dict(h=36, style="primary", bg="page")
        self._pause_btn = Button(frame, 524, 464, 112, "暂停保护", self._pause, icon="pause", **actions)
        Button(frame, 644, 464, 112, "退出程序", self._quit, icon="exit", **actions)
        Button(frame, 764, 464, 128, "收起到托盘", self._hide, icon="tray", **actions)
        self._show(self._page)

    def _show(self, page):
        if page != "detection":
            self.controller.set_level_preview(False)
        self._page = page
        self._distance_page = self.controller.action == "distance"
        if self._body:
            self._body.destroy()
        for key, tab in self._tabs.items():
            tab.change(active=page == key)
        p = self.ui.px
        self._panel.glide(20 if page == "detection" else 140,
                          lambda x: self._underline.place(x=p(x), y=p(46), width=p(92), height=p(3)))
        self._body = Surface(self._panel, self.ui, 2, 50, 552, 314)
        self._entries = []
        self._groups = []
        if page == "detection":
            self._detection()
        else:
            self._privacy()
        self._refresh_status()

    def _row(self, y, title, hint):
        body = self._body
        if y > 44:
            body.rule(18, y-39, 516)
        body.label(18, y-11, title, bold=True)
        return body.label(18, y+12, hint, "caption", "muted")

    def _options(self, y, options, read, command, seconds=None):
        width = 245 if seconds else 341
        body = self._body
        group = Segments(body, y, width, options, command)
        self._groups.append((read, group))
        if seconds:
            self._entries.append(Seconds(body, y, *seconds, read, command))

    def _detection(self):
        c = self.controller
        if self._distance_page:
            self._calibration_hint = self._row(42, "基准距离", "")
            self._calibrate = Button(self._body, 393, 25, 140, "记住当前距离",
                                     self._calibrate_distance, h=34)
            self._row(120, "模糊程度", "人脸离开范围后渐变至最深档")
            n = len(c.distance_steps)
            self._bars = [self._body.rule(201+i*154/n, 117, 154/n-4, height=6) for i in range(n)]
            self._level = self._body.label(411, 120, "", 13, anchor="e")
            self._preview_level = Button(self._body, 423, 103, 110, "预览档位",
                                         self._toggle_level_preview, h=34)
        else:
            self._row(42, "离开倒计时", "持续未检测到人后触发")
            self._options(42, GEARS, lambda: c.absence_seconds,
                          lambda n: self._apply("absence_seconds", n), (1, 3600))
            self._row(120, "键鼠保护", "操作后暂不开始倒计时")
            self._options(120, GUARDS, lambda: c.input_guard,
                          lambda n: self._apply("input_guard", n), (0, 600))
        self._row(198, "检测频率", "每秒检测次数，越低越省电")
        self._options(198, RATES, lambda: c.interval, lambda n: self._apply("interval", n))
        self._row(276, "人脸判定范围", "相对镜头中心的最大偏角")
        self._angle = Angle(self._body, 276, lambda n: self._apply("face_angle", n), self.preview)
        if not hasattr(c.detector, "max_angle_deg"):
            self._angle.place_forget()
            self._body.label(533, 276, "仅适用于人脸检测", color="muted", anchor="e")

    def _privacy(self):
        c = self.controller
        body = self._body
        self._row(36, "人脸自动恢复", "按键或移动鼠标始终可以恢复屏幕")
        self._restore = Button(body, 490, 20, 46, "", lambda: self._apply("auto_restore", not c.auto_restore),
                               style="switch")
        self._row(108, "唤醒后保护", "恢复后暂不遮盖，设为 0 秒可关闭")
        self._entries.append(Seconds(body, 108, 0, 600, lambda: c.wake_hold,
                                     lambda n: self._apply("wake_hold", n)))
        self._row(180, "窥屏提醒", "检测到多人正对屏幕时，在屏幕顶部提醒")
        self._multi = Button(body, 490, 164, 46, "", self._toggle_notice, style="switch")
        body.box(14, 218, 524, 92, "well", self.ui.radius("card")+2, "line")
        body.label(27, 243, "仅本人可自动恢复", bold=True)
        self._owner_note = body.label(168, 243, "", "caption", "muted")
        self._owner_switch = Button(body, 490, 227, 46, "", lambda: self._apply("require_owner", not c.require_owner),
                                    style="switch", bg="well")
        self._owner_info = body.label(27, 282, "", "caption", "muted")
        self._forget = Button(body, 348, 266, 64, "删除", self._forget_owner, bg="well")
        self._enroll = Button(body, 420, 266, 104, "录入我的脸", self._toggle_enroll, bg="well")

    def _apply(self, key, value):
        section, name = {
            "input_guard": ("behavior", "input_guard_seconds"),
            "wake_hold": ("behavior", "wake_hold_seconds"),
            "interval": ("detector", "interval_sec"),
            "require_owner": ("recognition", "require_owner"),
            "face_angle": ("detector", "max_angle_deg"),
        }.get(key, ("behavior", key))
        getattr(self.controller, "set_" + key)(value)
        group = self.cfg.setdefault(section, {})
        if key == "face_angle":
            group = group.setdefault("face", {})
        group[name] = value
        self._save()
        self._refresh_status()

    def _set_mode(self, mode):
        self._calibration_result = ""
        self._apply("action", mode)
        if self._page != "detection":
            self._show("detection")

    def _toggle_notice(self):
        enabled = not self.controller.multi_notice
        self.controller.multi_notice = enabled
        self.cfg.setdefault("people", {})["multi_notice"] = enabled
        self._save()
        self._refresh_status()

    def _save(self):
        try:
            save_config(self.config_path, self.cfg)
            self._save_error = False
        except OSError:
            self._save_error = True
            log.warning("写入配置失败", exc_info=True)

    def _theme(self):
        theme = "dark" if self.ui.name == "light" else "light"
        self.cfg.setdefault("app", {})["theme"] = theme
        self._save()
        old = self.frame
        self._body = None
        self.ui.recolor(self._root, theme)
        self._paint(self._root)
        self._root.update_idletasks()
        old.destroy()
        if self.preview:
            self.preview.recolor(theme)
        if self.on_theme:
            self.on_theme(theme)

    def _pause(self):
        if self.controller.paused:
            self.controller.resume()
        else:
            self.controller.pause(None)
        self._refresh_status()

    def _calibrate_distance(self):
        try:
            ok = self.controller.calibrate_distance()
            self._calibration_result = "" if ok else self.controller.distance_note
        except Exception:
            self._calibration_result = "标定失败，请稍后重试"
            log.warning("距离标定失败", exc_info=True)
        self._refresh_status()

    def _toggle_enroll(self):
        if self.controller.enrolling:
            self.controller.cancel_enroll()
        else:
            self.controller.start_enroll(12.0)
        self._refresh_status()

    def _forget_owner(self):
        if messagebox.askyesno(tr("删除人脸数据"), tr("删除本机保存的人脸特征？\n"
                               "删除后，任何符合检测条件的人脸都可以触发自动恢复。"),
                               parent=self._root, default="no"):
            if not self.controller.forget_owner():
                messagebox.showerror(tr("删除失败"), tr(self.controller.enroll_result), parent=self._root)
            self._refresh_status()

    def _toggle_level_preview(self):
        self.controller.set_level_preview(not self.controller.preview_seconds)
        self._refresh_status()

    def _sync_distance(self):
        c = self.controller
        d = c.distance
        ready = d is not None and d.calibrated
        available = d is not None and hasattr(c.detector, "max_angle_deg")
        seconds = c.preview_seconds
        self._preview_level.change(text=f"结束 · {seconds} 秒" if seconds else "预览档位",
                                   enabled=bool(seconds or (ready and available and c.camera_ok and not c.paused)))
        hint = f"已标定 · 基准 {d.baseline_m:g} 米" if ready else "坐在常用位置，正对摄像头进行标定"
        if d and d.error:
            hint = d.error
        if not available:
            hint = "请先启用人脸检测"
        self._body.update_text(self._calibration_hint, self._calibration_result or hint,
                               "muted" if ready and not self._calibration_result else "pending")
        self._calibrate.change(enabled=available and c.camera_ok,
                               text="重新标定" if ready else "记住当前距离")
        level = c.distance_level if ready and c.camera_ok and not c.paused else None
        for i, item in enumerate(self._bars):
            self._body.itemconfigure(item, fill=self.ui["signal" if i < (level or 0) else "line"])
        text = f"第 {level} 档" if level else "等待标定" if not ready else "等待检测"
        self._body.update_text(self._level, text, "ink" if level else "muted")

    def _sync_privacy(self):
        c = self.controller
        owner = c.owner
        enrolled = bool(owner and owner.enrolled)
        unreadable = getattr(owner, "load_error", False)
        available = owner is not None and c.recognizer is not None
        self._multi.change(active=c.multi_notice)
        self._restore.change(active=c.auto_restore)
        self._owner_switch.change(enabled=enrolled and c.auto_restore,
                                  active=enrolled and c.require_owner and c.auto_restore)
        self._forget.change(enabled=(enrolled or unreadable) and not c.enrolling)
        self._enroll.change(enabled=c.enrolling or (available and c.camera_ok),
                            text="取消录入" if c.enrolling else "重新录入" if enrolled else "录入我的脸")
        note = "只在本机保存人脸特征，不保存照片"
        if not c.auto_restore:
            note = "人脸自动恢复已关闭"
        elif unreadable:
            note = "特征不可读，请重新录入或删除"
        elif not enrolled:
            note = "未录入，任何合格人脸均可自动恢复"
        elif not available and c.require_owner:
            note = "识别不可用，请用键鼠恢复"
        elif not c.require_owner:
            note = "任何合格人脸均可自动恢复"
        self._body.update_text(self._owner_note, note, "muted")
        info = c.enroll_result
        if not available:
            info = "识别模型不可用" + (" · 已录入" if enrolled else "")
        elif enrolled and (not info or info.startswith("已录入")):
            info = "已录入  " + owner.created
        self._body.update_text(self._owner_info, info or "仅保存特征，不保存照片", "muted")

    def _refresh_status(self):
        c = self.controller
        if self._page == "detection" and self._distance_page != (c.action == "distance"):
            self._show("detection")
            return
        paused, camera_ok = c.paused, c.camera_ok
        status = c.status_text()
        if not camera_ok and not paused:
            status = c.camera_warning or c.detail or "摄像头不可用"
        attention = paused or not camera_ok or c.preview_seconds or (c.action == "distance" and
                                                (not c.distance or not c.distance.calibrated))
        color = "pending" if attention else "ink"
        self.frame.update_text(self._status, status, color)
        self.frame.itemconfigure(self._dot, fill=self.ui[color])
        self._pause_btn.change(text="恢复保护" if paused else "暂停保护", icon_name="play" if paused else "pause")
        self._preview_btn.change(enabled=self.preview is not None,
                                 text="关闭预览" if self.preview and self.preview.is_open() else "摄像头预览")
        self.frame.update_text(self._feedback,
                               "保存失败，当前改动仅本次有效" if self._save_error else "设置自动保存",
                               "pending" if self._save_error else "muted")
        self.frame.itemconfigure(self._feedback_icon, state="hidden" if self._save_error else "normal")
        for i, (key, button) in enumerate(self._modes.items()):
            if key == "distance":
                hint = "过暗，暂不可用" if "暗" in status else "相机异常，暂不可用"
                button.change(enabled=camera_ok, caption=ACTIONS[i][2] if camera_ok else hint)
            button.change(active=key == c.action)
            if button.active:
                button.master.glide(4 + i*96, self._move_outline, 220)
        for read, group in self._groups:
            group.select(read())
        for entry in self._entries:
            entry.sync()
        if self._page == "privacy":
            self._sync_privacy()
        else:
            self._angle.sync(getattr(c.detector, "max_angle_deg", 0))
            if self._distance_page:
                self._sync_distance()

    def _move_outline(self, y):
        for card in self._modes.values():
            card.move_outline(y)

    def _open_logs(self):
        import os
        try:
            os.startfile(self.log_dir)
        except OSError:
            messagebox.showerror(tr("无法打开日志"), tr("请检查日志目录是否存在。"), parent=self._root)

    def _toggle_preview(self):
        if self.preview:
            self.preview.toggle()
            self._refresh_status()

    def _quit(self):
        if messagebox.askyesno(tr("退出人走屏灭"), tr("退出后将停止屏幕保护。确定退出？"),
                               parent=self._root, default="no"):
            self._hide()
            self.quit_callback()

    def _hide(self):
        self.controller.set_level_preview(False)
        self._root.focus_set()
        self._root.withdraw()
        self._release_panel()

    def _release_panel(self):
        # Avoid retaining the panel's scaled bitmap layers in tray-only use.
        if self.frame is not None:
            self._position = "+" + self._root.geometry().split("+", 1)[-1]
            self.frame.destroy()
            self.frame = self._body = None

    def _poll_status(self):
        try:
            if self.frame is not None and self._root.state() == "normal":
                self._refresh_status()
        finally:
            self._root.after(150 if self.controller.preview_seconds else 700, self._poll_status)

    def _pump(self):
        root = self._root
        try:
            while True:
                cmd = self._queue.get_nowait()
                if cmd == "open":
                    if self.frame is None:
                        self._build(root)
                    else:
                        self._refresh_status()
                    root.deiconify()
                    root.lift()
                    root.focus_force()
                elif cmd == "close":
                    self._hide()
                elif cmd == "preview":
                    self.preview.sync(root)
                    if self.frame is not None:
                        self._refresh_status()
        except queue.Empty:
            pass
        except Exception:
            log.exception("设置窗口操作失败")
            self._hide()
        finally:
            root.after(150, self._pump)
