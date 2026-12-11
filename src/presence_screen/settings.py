"""Small control panel: choose what happens when nobody is around, and how fast.

The window lives inside the tray process (one tkinter thread), so changes apply
immediately and are persisted to config.json.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable

from .config import save_config

log = logging.getLogger(__name__)

# label, seconds
GEARS: tuple[tuple[str, float], ...] = (
    ("10 秒", 10.0),
    ("30 秒", 30.0),
    ("1 分钟", 60.0),
    ("5 分钟", 300.0),
)
GUARDS: tuple[tuple[str, float], ...] = (
    ("关", 0.0),
    ("2 秒", 2.0),
    ("5 秒", 5.0),
    ("10 秒", 10.0),
    ("30 秒", 30.0),
)
# label, interval in seconds
RATES: tuple[tuple[str, float], ...] = (
    ("10", 0.1),
    ("5", 0.2),
    ("4", 0.25),
    ("2", 0.5),
    ("1", 1.0),
)
ACTIONS = (
    ("off", "关闭屏幕（省电）"),
    ("blur", "模糊屏幕（画面还在，但看不清）"),
    ("distance", "按距离模糊（越远越糊，分档渐变，需标定）"),
)


class SettingsWindow:
    def __init__(
        self,
        controller,
        cfg: dict,
        config_path: Path,
        log_dir: str,
        quit_callback: Callable[[], None],
        preview=None,
    ) -> None:
        self.controller = controller
        self.cfg = cfg
        self.config_path = config_path
        self.log_dir = log_dir
        self.quit_callback = quit_callback
        self.preview = preview

        self._queue: queue.Queue[str] = queue.Queue()
        self._root: tk.Tk | None = None
        self._geometry = "520x760"
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="settings-ui", daemon=True)

    # -- public API (any thread) ------------------------------------------
    def start(self) -> bool:
        self._thread.start()
        self._ready.wait(4.0)
        return self._ready.is_set()

    def open(self) -> None:
        self._queue.put("open")

    def close(self) -> None:
        self._queue.put("close")

    # -- tk thread ---------------------------------------------------------
    def _run(self) -> None:
        try:
            root = tk.Tk()
        except Exception:  # pragma: no cover - broken tcl install
            log.warning("无法创建设置窗口（tkinter 不可用）", exc_info=True)
            self._ready.set()
            return
        self._root = root
        root.title("人走屏灭 · 设置")
        root.resizable(False, False)
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:  # noqa: BLE001
            dpi = 96
        root.tk.call("tk", "scaling", dpi / 72.0)

        try:
            self._build(root)
            self._fit(root, 640)
        except Exception:  # noqa: BLE001
            log.exception("设置窗口构建失败")
            self._ready.set()
            return
        root.protocol("WM_DELETE_WINDOW", self._hide)
        root.withdraw()
        self._ready.set()
        root.after(100, self._pump)
        root.after(700, self._poll_status)
        root.mainloop()

    def _build(self, root: tk.Tk) -> None:
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=11)
        bold = tkfont.Font(family="Microsoft YaHei UI", size=12, weight="bold")
        small = tkfont.Font(family="Microsoft YaHei UI", size=10)

        frame = ttk.Frame(root, padding=(30, 22, 30, 18))
        frame.pack(fill="both", expand=True)
        self.frame = frame

        def title(text: str) -> None:
            ttk.Label(frame, text=text, font=bold).pack(anchor="w", pady=(18, 0))

        def sep() -> None:
            ttk.Separator(frame, orient="horizontal").pack(fill="x", pady=16)

        def hint(text: str) -> None:
            ttk.Label(
                frame, text=text, font=small, foreground="#888", wraplength=560, justify="left"
            ).pack(anchor="w", pady=(6, 0))

        # --- 遮盖方式 -----------------------------------------------------
        title("无人时，屏幕怎么处理？")
        self._action_var = tk.StringVar(value=self.controller.action)
        self._mode_widgets: dict[str, ttk.Radiobutton] = {}
        for value, label in ACTIONS:
            rb = ttk.Radiobutton(
                frame, text=label, value=value, variable=self._action_var,
                command=self._apply,
            )
            rb.pack(anchor="w", pady=(10, 0), padx=(10, 0))
            self._mode_widgets[value] = rb

        dist_row = ttk.Frame(frame)
        dist_row.pack(fill="x", pady=(10, 0))
        self._distance_label = tk.StringVar(value="")
        ttk.Label(dist_row, textvariable=self._distance_label, font=self._font).pack(side="left")
        ttk.Button(
            dist_row, text="记住当前距离", command=self._calibrate_distance
        ).pack(side="right")

        sep()

        # --- 多久算没人 ---------------------------------------------------
        title("多久算「没人」？")
        self._gear_var = tk.StringVar(value=self._nearest_gear(self.controller.absence_seconds))
        self._gear_widgets: dict[str, ttk.Radiobutton] = {}
        row = ttk.Frame(frame)
        row.pack(anchor="w", pady=(10, 0), padx=(4, 0))
        for label, seconds in GEARS:
            rb = ttk.Radiobutton(
                row, text=label, value=str(int(seconds)), variable=self._gear_var,
                command=self._apply_gear,
            )
            rb.pack(side="left", padx=(0, 16))
            self._gear_widgets[str(int(seconds))] = rb
        self._absence_var = tk.StringVar(value=f"{self.controller.absence_seconds:.0f}")
        self._absence_spin = ttk.Spinbox(
            row, from_=1, to=3600, width=5, textvariable=self._absence_var,
            command=self._apply, increment=1,
        )
        self._absence_spin.pack(side="left", padx=(2, 3))
        self._absence_spin.bind("<Return>", lambda _e: self._apply())
        self._absence_spin.bind("<FocusOut>", lambda _e: self._apply())
        ttk.Label(row, text="秒").pack(side="left")

        # --- 检测刷新频率 --------------------------------------------------
        title("检测刷新频率")
        self._rate_var = tk.StringVar(value=self._nearest_rate(self.controller.interval))
        self._rate_widgets: dict[str, ttk.Radiobutton] = {}
        row = ttk.Frame(frame)
        row.pack(anchor="w", pady=(10, 0), padx=(4, 0))
        for label, seconds in RATES:
            rb = ttk.Radiobutton(
                row, text=label, value=str(seconds), variable=self._rate_var,
                command=self._apply_rate,
            )
            rb.pack(side="left", padx=(0, 16))
            self._rate_widgets[str(seconds)] = rb
        ttk.Label(row, text="次/秒", font=small, foreground="#666").pack(side="left")

        # --- 操作保护时间 ----------------------------------------------------
        title("操作保护时间")
        self._guard_var = tk.StringVar(value=self._nearest_guard(self.controller.input_guard))
        self._guard_widgets: dict[str, ttk.Radiobutton] = {}
        row = ttk.Frame(frame)
        row.pack(anchor="w", pady=(10, 0), padx=(4, 0))
        for label, seconds in GUARDS:
            rb = ttk.Radiobutton(
                row, text=label, value=str(int(seconds)), variable=self._guard_var,
                command=self._apply_guard_gear,
            )
            rb.pack(side="left", padx=(0, 14))
            self._guard_widgets[str(int(seconds))] = rb
        self._guard_input = tk.StringVar(value=f"{self.controller.input_guard:.0f}")
        self._guard_spin = ttk.Spinbox(
            row, from_=0, to=600, width=5, textvariable=self._guard_input,
            command=self._apply_guard, increment=1,
        )
        self._guard_spin.pack(side="left", padx=(2, 3))
        self._guard_spin.bind("<Return>", lambda _e: self._apply_guard())
        self._guard_spin.bind("<FocusOut>", lambda _e: self._apply_guard())
        ttk.Label(row, text="秒").pack(side="left")
        hint("最近这么多秒内动过键鼠，就一直算「有人在」，不会因为我们看不见你就遮盖")

        # --- 唤醒后保护时间 --------------------------------------------------
        title("唤醒后保护时间")
        row = ttk.Frame(frame)
        row.pack(anchor="w", pady=(10, 0), padx=(4, 0))
        self._hold_var = tk.StringVar(value=f"{self.controller.wake_hold:.0f}")
        self._hold_spin = ttk.Spinbox(
            row, from_=0, to=600, width=5, textvariable=self._hold_var,
            command=self._apply_hold, increment=1,
        )
        self._hold_spin.pack(side="left", padx=(2, 3))
        self._hold_spin.bind("<Return>", lambda _e: self._apply_hold())
        self._hold_spin.bind("<FocusOut>", lambda _e: self._apply_hold())
        ttk.Label(row, text="秒").pack(side="left")
        hint("刚被唤醒后的这段时间内不会再次遮盖，避免「刚亮又糊上」（0 = 不保护）")

        sep()

        # --- 角度 ----------------------------------------------------------
        head = ttk.Frame(frame)
        head.pack(fill="x")
        ttk.Label(head, text="只认镜头正前方的人脸", font=bold).pack(side="left")
        self._angle_label = tk.StringVar(value="")
        ttk.Label(head, textvariable=self._angle_label, font=bold, foreground="#0066cc").pack(
            side="right"
        )
        current_angle = float(getattr(self.controller.detector, "max_angle_deg", 25.0) or 25.0)
        self._angle_var = tk.DoubleVar(value=max(5.0, min(60.0, current_angle)))
        slider = ttk.Scale(
            frame, from_=5, to=60, orient="horizontal", variable=self._angle_var,
            command=self._on_angle_move,
        )
        slider.pack(fill="x", pady=(6, 0))
        slider.bind("<ButtonRelease-1>", lambda _e: self._apply_angle())
        self._angle_scale = slider
        hint("偏离镜头中心线超过这个角度的脸不算（0 = 不限制）")
        self._on_angle_move(self._angle_var.get())

        self._auto_restore_var = tk.BooleanVar(
            value=bool(getattr(self.controller, "auto_restore", True))
        )
        ttk.Checkbutton(
            frame,
            text="看到我的脸就自动点亮 / 恢复屏幕",
            variable=self._auto_restore_var,
            command=self._apply_auto_restore,
        ).pack(anchor="w", pady=(16, 0))

        self._multi_var = tk.BooleanVar(
            value=bool(self.cfg.get("people", {}).get("multi_notice", True))
        )
        ttk.Checkbutton(
            frame,
            text="有别人凑到屏幕前时，在屏幕上用文字提醒我",
            variable=self._multi_var,
            command=self._apply_people,
        ).pack(anchor="w", pady=(10, 0))

        sep()

        # --- 本人识别 ------------------------------------------------------
        title("只让「我本人」唤醒屏幕")
        owner_row = ttk.Frame(frame)
        owner_row.pack(fill="x", pady=(10, 0))
        self._owner_var = tk.StringVar(value="")
        ttk.Label(owner_row, textvariable=self._owner_var, font=self._font).pack(side="left")
        self._forget_btn = ttk.Button(
            owner_row, text="删除", width=6, command=self._forget_owner
        )
        self._forget_btn.pack(side="right")
        self._enroll_btn = ttk.Button(
            owner_row, text="录入我的脸", width=12, command=self._toggle_enroll
        )
        self._enroll_btn.pack(side="right", padx=(0, 8))
        self._require_owner_var = tk.BooleanVar(
            value=bool(getattr(self.controller, "require_owner", True))
        )
        self._require_owner_cb = ttk.Checkbutton(
            frame,
            text="只有我本人能让屏幕恢复（关掉 = 任何人的脸都能唤醒）",
            variable=self._require_owner_var,
            command=self._apply_require_owner,
        )
        self._require_owner_cb.pack(anchor="w", pady=(12, 0))
        hint(
            "开着时必须认出你的脸才自动恢复：认不出、或不是你，都不会恢复。"
            "按键和鼠标任何时候都能恢复，所以不会被锁死在黑屏上。"
        )

        sep()

        self._status_var = tk.StringVar(value="")
        self._status_label = ttk.Label(
            frame, textvariable=self._status_var, font=self._font, foreground="#555"
        )
        self._status_label.pack(anchor="w", pady=(6, 0))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(20, 0))
        self._preview_btn = ttk.Button(
            buttons, text="预览窗口", command=self._toggle_preview
        )
        self._preview_btn.pack(side="left")
        if self.preview is None:
            self._preview_btn.state(["disabled"])
        ttk.Button(buttons, text="日志", command=self._open_logs).pack(side="left", padx=(10, 0))
        ttk.Button(buttons, text="退出", command=self._quit).pack(side="left", padx=(10, 0))
        ttk.Button(buttons, text="关闭", command=self._hide).pack(side="right")

        ttk.Label(
            frame, text="改动立即生效，并写入 config.json", font=small, foreground="#888",
        ).pack(anchor="w", pady=(12, 0))
        self._refresh_status()

    def _fit(self, root: tk.Tk, width: int) -> None:
        """Size the window to its content so nothing gets cut off."""
        root.update_idletasks()
        height = root.winfo_reqheight() + 8
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        # Leave room for the taskbar: clamping to 90% of the screen used to cut
        # the last button row off on a 1600px-tall panel.
        max_height = max(400, sh - 80)
        clipped = height > max_height
        if clipped:
            log.warning("设置窗口内容高 %d 超过可用高度 %d，将压缩间距", height, max_height)
        height = min(height, max_height)
        self._geometry = (
            f"{width}x{height}+{(sw - width) // 2}+{max(10, (sh - height) // 3)}"
        )
        root.geometry(self._geometry)
        log.info(
            "设置窗口尺寸: %s（内容高 %d%s）",
            self._geometry,
            height,
            "，已压缩" if clipped else "",
        )

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _nearest_gear(seconds: float) -> str:
        best = min(GEARS, key=lambda g: abs(g[1] - seconds))
        return str(int(best[1]))

    @staticmethod
    def _nearest_guard(seconds: float) -> str:
        best = min(GUARDS, key=lambda g: abs(g[1] - seconds))
        return str(int(best[1]))

    @staticmethod
    def _nearest_rate(interval: float) -> str:
        best = min(RATES, key=lambda r: abs(r[1] - interval))
        return str(best[1])

    # -- commands ----------------------------------------------------------
    def _apply(self) -> None:
        action = self._action_var.get() if self._action_var else "off"
        try:
            seconds = max(1.0, float(self._absence_var.get()))
        except ValueError:
            seconds = self.controller.absence_seconds
        self._absence_var.set(f"{seconds:.0f}")
        self._gear_var.set(self._nearest_gear(seconds))
        self.controller.set_action(action)
        self.controller.set_absence_seconds(seconds)
        self.cfg["behavior"]["action"] = action
        self.cfg["behavior"]["absence_seconds"] = seconds
        self._save()
        self._refresh_status()

    def _apply_gear(self) -> None:
        seconds = float(self._gear_var.get())
        self._absence_var.set(f"{seconds:.0f}")
        self._apply()

    def _apply_guard_gear(self) -> None:
        seconds = float(self._guard_var.get())
        self._guard_input.set(f"{seconds:.0f}")
        self._apply_guard()

    def _apply_rate(self) -> None:
        seconds = float(self._rate_var.get())
        self.controller.set_interval(seconds)
        self.cfg.setdefault("detector", {})["interval_sec"] = seconds
        self._save()
        self._refresh_status()

    def _apply_guard(self) -> None:
        try:
            seconds = max(0.0, float(self._guard_input.get()))
        except ValueError:
            seconds = self.controller.input_guard
        self._guard_input.set(f"{seconds:.0f}")
        self.controller.set_input_guard(seconds)
        self.cfg["behavior"]["input_guard_seconds"] = seconds
        self._save()
        self._refresh_status()

    def _calibrate_distance(self) -> None:
        try:
            self.controller.calibrate_distance()
        except Exception:  # noqa: BLE001 - never break the panel
            log.warning("距离标定失败", exc_info=True)
        self._refresh_status()

    def _apply_hold(self) -> None:
        try:
            seconds = max(0.0, float(self._hold_var.get()))
        except ValueError:
            seconds = self.controller.wake_hold
        self._hold_var.set(f"{seconds:.0f}")
        self.controller.set_wake_hold(seconds)
        self.cfg["behavior"]["wake_hold_seconds"] = seconds
        self._save()
        self._refresh_status()

    def _apply_require_owner(self) -> None:
        enabled = bool(self._require_owner_var.get())
        self.controller.set_require_owner(enabled)
        self.cfg.setdefault("recognition", {})["require_owner"] = enabled
        self._save()
        self._refresh_status()

    def _apply_angle(self) -> None:
        deg = float(round(float(self._angle_var.get())))
        self.controller.set_face_angle(deg)
        face_cfg = self.cfg.setdefault("detector", {}).setdefault("face", {})
        face_cfg["max_angle_deg"] = deg
        self._save()
        self._refresh_status()

    def _apply_auto_restore(self) -> None:
        enabled = bool(self._auto_restore_var.get())
        self.controller.set_auto_restore(enabled)
        self.cfg["behavior"]["auto_restore"] = enabled
        self._save()
        self._refresh_status()

    def _apply_people(self) -> None:
        enabled = bool(self._multi_var.get())
        self.cfg.setdefault("people", {})["multi_notice"] = enabled
        try:
            self.controller.multi_notice = enabled
        except AttributeError:
            pass
        self._save()
        self._refresh_status()

    def _toggle_enroll(self) -> None:
        try:
            if getattr(self.controller, "enrolling", False):
                self.controller.cancel_enroll()
            else:
                self.controller.start_enroll(12.0)
        except Exception:  # noqa: BLE001 - never break the panel
            log.warning("人脸录入操作失败", exc_info=True)
        self._refresh_status()

    def _forget_owner(self) -> None:
        try:
            self.controller.forget_owner()
        except Exception:  # noqa: BLE001
            log.warning("删除本人人脸失败", exc_info=True)
        self._refresh_status()

    def _distance_text(self) -> str:
        note = str(getattr(self.controller, "distance_note", "") or "")
        tracker = getattr(self.controller, "distance", None)
        if tracker is None:
            return "距离感应不可用"
        if not tracker.calibrated:
            return note or "还没标定：站在平时坐的位置，点右边按钮"
        now = getattr(self.controller, "distance_now", None)
        base = f"基准 {tracker.baseline_m:.1f} 米"
        if now:
            return f"{base} · 当前约 {now:.2f} 米"
        return base

    def _owner_text(self) -> str:
        controller = self.controller
        if getattr(controller, "enrolling", False):
            return str(getattr(controller, "enroll_result", "") or "录入中…")
        owner = getattr(controller, "owner", None)
        if owner is None:
            return "未启用（缺少人脸识别模型）"
        if getattr(controller, "recognizer", None) is None:
            if owner.enrolled and controller.require_owner:
                return "已录入 · 识别不可用，请用键鼠恢复"
            return "人脸识别不可用（缺少模型）"
        if owner.enrolled:
            return f"已录入 · {owner.created or '—'}"
        return str(getattr(controller, "enroll_result", "") or "还没录入（现在任何人的脸都能唤醒）")

    def _save(self) -> None:
        try:
            save_config(self.config_path, self.cfg)
        except OSError:
            log.warning("写入配置失败", exc_info=True)

    def _refresh_status(self) -> None:
        if self._status_var is not None:
            mode = {"off": "关屏", "distance": "按距离模糊"}.get(self.controller.action, "模糊")
            text = (
                f"当前状态：{self.controller.status_text()}"
                f"　·　无人时{mode}　·　{self.controller.absence_seconds:.0f} 秒"
            )
            camera_ok = self.controller.camera_ok
            if not camera_ok:
                text = "⚠ " + text
            self._status_var.set(text)
            if getattr(self, "_status_label", None) is not None:
                self._status_label.configure(foreground="#555" if camera_ok else "#c0392b")
            btn = getattr(self, "_preview_btn", None)
            if btn is not None and self.preview is not None:
                btn.configure(text="关闭预览" if self.preview.is_open() else "预览窗口")
            owner_var = getattr(self, "_owner_var", None)
            if owner_var is not None:
                owner_var.set(self._owner_text())
                enrolling = bool(getattr(self.controller, "enrolling", False))
                self._enroll_btn.configure(text="取消录入" if enrolling else "录入我的脸")
                owner = getattr(self.controller, "owner", None)
                enrolled = owner is not None and owner.enrolled
                self._forget_btn.state(["!disabled"] if enrolled else ["disabled"])
                cb = getattr(self, "_require_owner_cb", None)
                if cb is not None:
                    cb.state(["!disabled"] if enrolled else ["disabled"])
            dist_label = getattr(self, "_distance_label", None)
            if dist_label is not None:
                dist_label.set(self._distance_text())
            self._sync_widgets()

    def _poll_status(self) -> None:
        if self._root is not None:
            if self._root.state() != "withdrawn":
                self._refresh_status()
            self._root.after(700, self._poll_status)

    def _sync_widgets(self) -> None:
        """Pull controller values into the widgets (unless the user is editing)."""
        root = self._root
        focused = root.focus_get() if root is not None else None

        def busy(widget) -> bool:  # noqa: ANN001
            return widget is not None and str(widget) == str(focused)

        var = getattr(self, "_auto_restore_var", None)
        if var is not None and bool(var.get()) != bool(self.controller.auto_restore):
            var.set(bool(self.controller.auto_restore))

        require_var = getattr(self, "_require_owner_var", None)
        if require_var is not None and bool(require_var.get()) != bool(
            getattr(self.controller, "require_owner", True)
        ):
            require_var.set(bool(getattr(self.controller, "require_owner", True)))

        rate_var = getattr(self, "_rate_var", None)
        if rate_var is not None:
            want = self._nearest_rate(self.controller.interval)
            if rate_var.get() != want:
                rate_var.set(want)

        guard = getattr(self, "_guard_input", None)
        if guard is not None and not busy(getattr(self, "_guard_spin", None)):
            try:
                if abs(float(guard.get()) - self.controller.input_guard) > 0.5:
                    guard.set(f"{self.controller.input_guard:.0f}")
            except ValueError:
                guard.set(f"{self.controller.input_guard:.0f}")

        absence = getattr(self, "_absence_var", None)
        if absence is not None and not busy(getattr(self, "_absence_spin", None)):
            try:
                if abs(float(absence.get()) - self.controller.absence_seconds) > 0.5:
                    absence.set(f"{self.controller.absence_seconds:.0f}")
            except ValueError:
                absence.set(f"{self.controller.absence_seconds:.0f}")

        hold = getattr(self, "_hold_var", None)
        if hold is not None and not busy(getattr(self, "_hold_spin", None)):
            try:
                if abs(float(hold.get()) - self.controller.wake_hold) > 0.5:
                    hold.set(f"{self.controller.wake_hold:.0f}")
            except ValueError:
                hold.set(f"{self.controller.wake_hold:.0f}")

    def _on_angle_move(self, value: str) -> None:
        if getattr(self, "_angle_label", None) is not None:
            self._angle_label.set(f"± {float(value):.0f}°")

    def _open_logs(self) -> None:
        import os

        try:
            os.startfile(self.log_dir)
        except OSError:
            log.warning("无法打开日志目录")

    def _toggle_preview(self) -> None:
        if self.preview is None:
            return
        try:
            if self.preview.is_open():
                self.preview.close()
            else:
                self.preview.open()
        except Exception:  # noqa: BLE001 - never break the panel
            log.warning("预览窗口操作失败", exc_info=True)
        self._refresh_status()

    def _quit(self) -> None:
        self._hide()
        self.quit_callback()

    def _untop(self) -> None:
        if self._root is not None:
            try:
                self._root.attributes("-topmost", False)
            except tk.TclError:
                pass

    def _hide(self) -> None:
        if self._root is not None:
            self._root.attributes("-topmost", False)
            self._root.withdraw()

    def _collect_points(self) -> None:
        """Screen coordinates of the controls, for automated click tests."""
        def mid(widget) -> tuple[int, int]:  # noqa: ANN001
            return (
                widget.winfo_rootx() + widget.winfo_width() // 2,
                widget.winfo_rooty() + widget.winfo_height() // 2,
            )

        points: dict[str, tuple] = {}
        for key, widget in getattr(self, "_mode_widgets", {}).items():
            points[f"mode:{key}"] = mid(widget)
        for key, widget in getattr(self, "_gear_widgets", {}).items():
            points[f"gear:{key}"] = mid(widget)
        for key, widget in getattr(self, "_rate_widgets", {}).items():
            points[f"rate:{key}"] = mid(widget)
        for key, widget in getattr(self, "_guard_widgets", {}).items():
            points[f"guard:{key}"] = mid(widget)
        scale = getattr(self, "_angle_scale", None)
        if scale is not None:
            points["angle"] = (
                scale.winfo_rootx(),
                scale.winfo_rooty() + scale.winfo_height() // 2,
                scale.winfo_width(),
            )
        self._points = points

    def _pump(self) -> None:
        if self._root is None:
            return
        try:
            while True:
                cmd = self._queue.get_nowait()
                if cmd == "open":
                    self._root.state("normal")
                    self._root.deiconify()
                    self._root.geometry(self._geometry)
                    self._root.lift()
                    self._root.focus_force()
                    self._root.attributes("-topmost", True)
                    self._root.after(1200, self._untop)
                    self._refresh_status()
                elif cmd == "close":
                    self._hide()
                elif cmd == "points":
                    self._collect_points()
        except queue.Empty:
            pass
        self._root.after(120, self._pump)
