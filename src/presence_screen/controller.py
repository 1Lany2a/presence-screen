"""Decision loop: presence detection -> conceal the screen, with hysteresis and safety.

"Conceal" is either turning the monitors off (``action: off``) or drawing the
blurred privacy overlay (``action: blur``).
"""

from __future__ import annotations

import enum
import logging
import threading
import time
from typing import TYPE_CHECKING, Callable

import cv2
import numpy as np

from . import screen
from .brightness import MIN_FACTOR
from .camera import CameraCapture
from .detector import Box

if TYPE_CHECKING:
    from .face import FaceInfo

log = logging.getLogger(__name__)

# Distance steps change blur and brightness together; both slide over this long.
LEVEL_FADE_MS = 340
DISTANCE_LOSS_FADE_MS = 450
DISTANCE_RETRY_SECONDS = 1.0
# Distance mode dims through the gamma ramp only, so the overlay itself stays
# untouched -- one dimming mechanism cannot fight another one.
COVER_IMAGE_DIM = 1.0


class State(enum.Enum):
    STARTING = "启动中"
    PRESENT = "有人在"
    ABSENT = "无人计时"
    CONCEALING = "正在关屏"
    HIDDEN = "已隐藏"
    DISARMED = "摄像头异常"


class PresenceController(threading.Thread):
    def __init__(
        self,
        cfg: dict,
        camera: CameraCapture,
        detector,
        watcher: screen.DisplayWatcher | None = None,
        overlay=None,
        dry_run: bool = False,
        on_state: Callable[[State, str], None] | None = None,
        recognizer=None,
        owner_store=None,
        hud=None,
        brightness=None,
        backlight=None,
        distance=None,
    ) -> None:
        super().__init__(name="controller", daemon=True)
        self.cfg = cfg
        beh = cfg["behavior"]
        self.camera = camera
        self.detector = detector
        self.watcher = watcher
        self.overlay = overlay
        self.dry_run = dry_run
        self.on_state = on_state

        self.action = str(beh.get("action", "off")).lower()
        self._active_action = self.action
        self.absence_seconds = float(beh["absence_seconds"])
        self.grace_seconds = float(beh["startup_grace_seconds"])
        self.cam_error_grace = float(beh["camera_error_grace_seconds"])
        self.min_off_interval = float(beh["min_off_interval_seconds"])
        self.input_guard = float(beh["input_guard_seconds"])
        self.interval = float(cfg["detector"]["interval_sec"])
        self.dark_threshold = float(beh.get("dark_threshold", 12.0))
        self.dark_grace = float(beh.get("dark_grace_seconds", 5.0))
        blur_cfg = beh.get("blur", {})
        self.blur_keep_display_awake = bool(blur_cfg.get("keep_display_awake", True))
        self.blur_auto_hide = float(blur_cfg.get("auto_hide_seconds", 0) or 0)
        self.keep_system_awake = bool(beh.get("prevent_system_sleep", False))
        self.auto_restore = bool(beh.get("auto_restore", True))
        # A real key/mouse press brings the screen back; after that the user is
        # clearly working, so do not conceal again right away.
        self.wake_hold = float(beh.get("wake_hold_seconds", 8.0))

        self.recognizer = recognizer
        self.owner = owner_store
        self.hud = hud
        self.brightness = brightness
        self.backlight = backlight
        # screen dimming
        self.dim_screen = bool(blur_cfg.get("dim_screen", False))
        self.dim_level = max(0.15, min(1.0, float(blur_cfg.get("dim_level", 0.55))))
        self.dim_fade_ms = max(0, int(blur_cfg.get("dim_fade_ms", 600)))
        self.off_fade_ms = max(0, int(beh.get("off_fade_ms", 450)))
        # The backlight path needs ~2 s (PowerShell), so lowering it together with
        # the fade would read as a second, later darkening. Leave it until the
        # user has actually walked away.
        self.backlight_delay = max(0.0, float(blur_cfg.get("backlight_delay_seconds", 6.0)))
        self.distance = distance
        self.distance_steps = list(
            blur_cfg.get("distance_steps")
            or [
                {"ratio": 1.10, "radius": 0, "dim": 1.00},
                {"ratio": 1.30, "radius": 6, "dim": 0.93},
                {"ratio": 1.60, "radius": 13, "dim": 0.82},
                {"ratio": 2.00, "radius": 22, "dim": 0.70},
                {"ratio": 2.60, "radius": 34, "dim": 0.58},
            ]
        )
        self._distance_level = -1
        self._preview_until = 0.0
        self._preview_active = False
        people_cfg = cfg.get("people", {}) or {}
        rec_cfg = cfg.get("recognition", {}) or {}
        self.multi_notice = bool(people_cfg.get("multi_notice", True))
        self.notice_delay = float(people_cfg.get("notice_seconds", 1.0))
        self.notice_hold = float(people_cfg.get("hold_seconds", 2.5))
        self.identify_interval = max(0.2, float(rec_cfg.get("identify_interval", 0.25)))
        # When on, only the enrolled owner's face may wake the screen.
        self.require_owner = bool(rec_cfg.get("require_owner", True))

        self.state = State.STARTING
        self.detail = ""
        self.present = False
        self.boxes: list[Box] = []
        # people watching the screen
        self.frontal_count = 0
        self.owner_seen = False
        self.stranger_count = 0
        # face enrolment
        self._enroll_until = 0.0
        self._enroll_feats: list[np.ndarray] = []
        self.enroll_result = ""

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._paused_until = 0.0
        self._paused_forever = False

        self._absent_since: float | None = None
        self._off_send_at: float | None = None
        self._pending_off: float | None = None
        self._panel_reveal_at: float | None = None
        self._test_cover_requested = threading.Event()
        self._test_cover_until: float | None = None
        self._last_off_mono = 0.0
        self._cover_since = 0.0
        self._grace_until = time.monotonic() + self.grace_seconds
        self._cam_err_since: float | None = None
        self._cam_warned = False
        self._dark_since: float | None = None
        self._hold_until = 0.0  # no concealing before this instant
        self._synth_until = 0.0  # ignore the input we injected ourselves
        self._cover_input_tick = -1  # input counter at the moment we concealed
        self._backlight_dim_at: float | None = None
        self._distance_covering = False
        self._distance_recovery_pending = False
        self._distance_retry_at = 0.0
        self.distance_now: float | None = None
        self.distance_note = ""
        self._camera_ok = True
        self.camera_warning = ""
        self._identify_at = 0.0
        self._multi_since = 0.0
        self._single_since = 0.0
        self._hud_shown = False
        self._last_detect_mono = 0.0
        self._last_frame_ts: float | None = None
        self._last_wall = time.time()
        self._last_mono = time.monotonic()

    # -- controls ----------------------------------------------------------
    def stop(self) -> None:
        self._stop_event.set()

    def pause(self, seconds: float | None) -> None:
        self.set_level_preview(False)
        with self._lock:
            if seconds is None:
                self._paused_forever = True
            else:
                self._paused_until = time.monotonic() + seconds
                self._paused_forever = False
        self._notify_state()

    def resume(self) -> None:
        with self._lock:
            self._paused_forever = False
            self._paused_until = 0.0
        self._absent_since = None
        self._grace_until = time.monotonic() + self.grace_seconds
        self._hold_until = max(self._hold_until, time.monotonic() + self.wake_hold)
        self._notify_state()

    def set_action(self, action: str) -> None:
        """Request a mode change to be applied by the controller thread."""
        action = action.lower()
        if action in ("off", "blur", "distance"):
            if action != "distance":
                self.set_level_preview(False)
            self.action = action

    @property
    def preview_seconds(self) -> int:
        remaining = self._preview_until - time.monotonic()
        return max(1, int(remaining + .999)) if remaining > 0 else 0

    def set_level_preview(self, enabled: bool) -> None:
        allowed = enabled and self.camera_ok and self.action == "distance" and not self.paused
        self._preview_until = time.monotonic() + 60 if allowed else 0.0

    def _sync_level_preview(self) -> None:
        # Only the controller thread changes overlay and gamma state.
        active = self._active_action == "distance" and bool(self.preview_seconds)
        if active == self._preview_active:
            return
        self._preview_active = active
        if active and (self._distance_covering or self._test_cover_until is not None):
            self._reset_cover()
            self._set_state(State.PRESENT, "档位预览")
        self._distance_level = -1
        self._distance_recovery_pending = False
        self._distance_retry_at = 0.0
        self.distance_now = None
        self._notify_state()

    def request_cover_test(self) -> None:
        if not self.dry_run:
            self._test_cover_requested.set()

    def _apply_action_change(self) -> None:
        action = self.action
        if action == self._active_action:
            return
        log.info("遮盖方式切换: %s -> %s", self._active_action, action)
        self._reset_cover()
        self._active_action = action
        self._distance_level = -1
        self._distance_recovery_pending = False
        self._distance_retry_at = 0.0
        self.distance_now = None
        self._absent_since = None
        self._last_off_mono = 0.0
        self._set_state(State.PRESENT if self._camera_ok else State.DISARMED, "已切换遮盖方式")

    def set_absence_seconds(self, seconds: float) -> None:
        """Change the "nobody here for N seconds" threshold at runtime."""
        seconds = max(1.0, float(seconds))
        if abs(seconds - self.absence_seconds) < 0.01:
            return
        log.info("判定时间: %.0f 秒 -> %.0f 秒", self.absence_seconds, seconds)
        self.absence_seconds = seconds
        self._absent_since = None
        if self.on_state:
            try:
                self.on_state(self.state, self.detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")

    def set_interval(self, seconds: float) -> None:
        """Detection refresh rate (seconds between detections)."""
        seconds = max(0.1, float(seconds))
        if abs(seconds - self.interval) < 0.01:
            return
        log.info("检测频率: 每 %.2f 秒 -> 每 %.2f 秒", self.interval, seconds)
        self.interval = seconds
        # a 5 fps camera caps detection at 5 Hz, so keep capture ahead of it
        target_fps = max(5, min(15, int(round(1.0 / seconds)) + 2))
        if hasattr(self.camera, "set_fps"):
            self.camera.set_fps(target_fps)
        if self.on_state:
            try:
                self.on_state(self.state, self.detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")

    def set_input_guard(self, seconds: float) -> None:
        """How long after the last key/mouse input we still count as present."""
        seconds = max(0.0, float(seconds))
        if abs(seconds - self.input_guard) < 0.01:
            return
        log.info("操作保护时间: %.0f 秒 -> %.0f 秒", self.input_guard, seconds)
        self.input_guard = seconds
        if self.on_state:
            try:
                self.on_state(self.state, self.detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")

    def set_require_owner(self, enabled: bool) -> None:
        """Turn "only my face may wake the screen" on or off."""
        self.require_owner = bool(enabled)
        log.info("只认本人: %s", "开" if self.require_owner else "关")
        if not self.require_owner:
            self.owner_seen = False
            self.stranger_count = 0
        if self.on_state:
            try:
                self.on_state(self.state, self.detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")

    def set_wake_hold(self, seconds: float) -> None:
        """How long after a wake-up the screen is left alone."""
        seconds = max(0.0, float(seconds))
        if abs(seconds - self.wake_hold) < 0.01:
            return
        log.info("唤醒后保护时间: %.0f 秒 -> %.0f 秒", self.wake_hold, seconds)
        self.wake_hold = seconds
        if self.on_state:
            try:
                self.on_state(self.state, self.detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")

    def set_auto_restore(self, enabled: bool) -> None:
        """Whether a detected face brings the screen back on its own."""
        self.auto_restore = bool(enabled)
        log.info("有人时自动恢复: %s", "开" if self.auto_restore else "关")
        if self.on_state:
            try:
                self.on_state(self.state, self.detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")

    def set_face_angle(self, deg: float) -> None:
        """How far off the optical axis a face may be before it is ignored."""
        if hasattr(self.detector, "max_angle_deg"):
            self.detector.max_angle_deg = float(deg)
            log.info("识别范围: ±%.0f°", deg)
            if self.on_state:
                try:
                    self.on_state(self.state, self.detail)
                except Exception:  # pragma: no cover
                    log.exception("on_state 回调异常")

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused_forever or self._paused_until > time.monotonic()

    def status_text(self) -> str:
        if self.paused:
            return "已暂停"
        if self.camera_warning:
            return self.camera_warning
        if self.action == "distance":
            if self.preview_seconds:
                return "档位预览中 · 屏幕保持清晰"
            if self.distance is not None and not self.distance.calibrated:
                return "按距离模糊（还没标定）"
            if self._distance_recovery_pending:
                if not self._distance_covering:
                    return "距离保护 · 正在等待重度模糊"
                return "距离保护 · 重度模糊 · 可用键鼠恢复"
            if self.distance_now:
                level = self._distance_level
                if level <= 0:
                    return f"按距离模糊 · 约 {self.distance_now:.2f} 米 · 清晰"
                return (
                    f"按距离模糊 · 约 {self.distance_now:.2f} 米 · "
                    f"第 {level + 1}/{len(self.distance_steps)} 档"
                )
            return "按距离模糊"
        if self.state is State.ABSENT and self._absent_since is not None:
            left = max(0.0, self.absence_seconds - (time.monotonic() - self._absent_since))
            return f"无人，{left:.0f} 秒后{'关屏' if self.action == 'off' else '模糊'}"
        if self.state is State.HIDDEN:
            base = "屏幕已关" if self.action == "off" else "屏幕已模糊"
            if not self._camera_ok:
                return f"{base}（摄像头不可用，按任意键恢复）"
            if self.detail.endswith("不自动恢复"):
                return f"{base}（{self.detail}，按键可唤醒）"
            return base
        if self.state is State.CONCEALING:
            return self.detail
        if self.state is State.DISARMED:
            return self.detail or "摄像头不可用"
        if self.state is State.PRESENT and self.frontal_count > 1:
            return f"有人在（屏幕前 {self.frontal_count} 人）"
        if self.state is State.PRESENT and self.detail and self.detail != "检测到人":
            return f"有人在 · {self.detail}"
        return self.state.value

    @property
    def camera_ok(self) -> bool:
        return self._camera_ok

    @property
    def distance_level(self) -> int | None:
        """One-based applied or previewed step, or None before measurement."""
        return self._distance_level + 1 if self._distance_level >= 0 else None

    # -- thread body -------------------------------------------------------
    def run(self) -> None:
        log.info(
            "检测线程启动: 无人 %.0f 秒后%s，置信度 %.2f，检测间隔 %.1f 秒%s",
            self.absence_seconds,
            {"off": "关屏", "distance": "按距离模糊"}.get(self.action, "模糊屏幕"),
            self.detector.confidence,
            self.interval,
            "（干跑模式）" if self.dry_run else "",
        )
        try:
            while not self._stop_event.is_set():
                try:
                    self._tick()
                except Exception:  # keep the loop alive no matter what
                    log.exception("检测循环异常")
                self._stop_event.wait(max(0.02, min(0.2, self.interval / 2.0)))
        finally:
            self._reset_cover()

    # -- one iteration -----------------------------------------------------
    def _tick(self) -> None:
        now_m = time.monotonic()
        now_w = time.time()
        self._apply_action_change()
        self._sync_level_preview()
        if self.enrolling and now_m >= self._enroll_until:
            self._finish_enroll()

        if (now_w - self._last_wall) - (now_m - self._last_mono) > 10:
            log.info("检测到系统从休眠恢复，重置状态")
            self._reset_cover()
            self._grace_until = now_m + self.grace_seconds
            self._absent_since = None
            self._last_off_mono = 0.0
            self._cam_err_since = None
            self._cam_warned = False
            self._set_state(State.STARTING, "系统已恢复")
        self._last_wall = now_w
        self._last_mono = now_m
        display = self.watcher.state if self.watcher else None

        self._service_cover(now_m, display)
        if self._active_action == "distance" and self._distance_covering:
            self._restore_distance_on_input(now_m)
        if (self._hud_shown or self._multi_since) and (
            not self.multi_notice or self.paused or self.state in (State.CONCEALING, State.HIDDEN)
        ):
            self._watch_people(now_m)

        frame, frame_ts = self.camera.latest(max_age=3.0)
        if frame is None:
            if self._cam_err_since is None:
                self._cam_err_since = now_m
            waited = now_m - self._cam_err_since
            if waited >= 2.0 and not self._cam_warned:
                log.warning("摄像头无画面: %s", self.camera.open_error or "读取超时")
                self._cam_warned = True
            if waited >= self.cam_error_grace:
                self._degrade("摄像头不可用")
            return

        if self._cam_err_since is not None:
            log.info("摄像头恢复")
            self._cam_err_since = None
            self._cam_warned = False
            self._grace_until = max(self._grace_until, now_m + self.grace_seconds)
            if self.state is State.DISARMED:
                self._set_state(State.STARTING, "摄像头已恢复")
            elif self.state is State.HIDDEN:
                self._set_state(
                    State.HIDDEN, "屏幕已关" if self._active_action == "off" else "屏幕已模糊"
                )

        if frame_ts != self._last_frame_ts and now_m - self._last_detect_mono >= self.interval:
            self._last_frame_ts = frame_ts
            self._last_detect_mono = now_m
            if self._too_dark(frame, now_m):
                return
            if self.camera_warning:
                self.camera_warning = ""
                self._camera_ok = True
                if self.hud:
                    self.hud.hide()
                self._notify_state()
            result = self.detector.detect(frame)
            self.present = result.present
            self.boxes = result.boxes
            self.frontal_count = len(result.boxes)
            if self._enroll_until > 0:
                self._collect_enroll(frame, now_m)
            if self._active_action == "distance":
                if self._test_cover_until is None:
                    if self.state is State.HIDDEN:
                        self._distance_covering = True
                        self._distance_recovery_pending = True
                        self._distance_level = -1
                        self._backlight_dim_at = None
                        if self.backlight:
                            self.backlight.restore()
                        self._set_state(State.PRESENT, "按距离模糊")
                    self._apply_distance_blur(frame, now_m)
                if now_m >= self._grace_until and self.state is State.STARTING:
                    self._set_state(State.PRESENT, "按距离模糊")
            else:
                self._identify(frame, now_m)
                if now_m >= self._grace_until or self.state in (State.HIDDEN, State.CONCEALING):
                    self._apply_presence(now_m, display)
                elif self.state is State.STARTING:
                    self._set_state(State.PRESENT, "启动宽限")
            self._watch_people(now_m)

    def _too_dark(self, frame: np.ndarray, now_m: float) -> bool:
        """True when the picture carries no usable signal.

        Two different failures are handled here:

        * **no signal** -- a switched-off or disabled camera keeps sending the
          very same frame (measured on this laptop: every pixel is exactly 12,
          std 0.0). No real scene is ever perfectly flat, so a zero-spread frame
          means "the camera sees nothing" and is acted on immediately.
        * **too dark** -- a normal but very dark picture (lights off) still has
          sensor noise, so it gets ``dark_grace_seconds`` before the app gives
          up; one dark frame must not stop it.
        """
        if self.dark_threshold <= 0:
            return False
        small = cv2.resize(frame, (64, 48), interpolation=cv2.INTER_AREA)
        level = float(small.mean())
        # Variance must be measured on real pixels, not on a downscaled thumbnail:
        # area-averaging smooths away the sensor noise of a merely dark room and
        # would make it indistinguishable from a dead camera.
        h, w = frame.shape[:2]
        patch = frame[h // 4 : h * 3 // 4, w // 4 : w * 3 // 4]
        spread = float(patch.std())
        blank = spread < 1.0

        if not blank and level >= self.dark_threshold:
            if self._dark_since is not None:
                self._dark_since = None
                log.info("画面恢复（亮度 %.0f），继续判定", level)
                self._camera_ok = True
                self._absent_since = None
                self._grace_until = max(self._grace_until, now_m + 3.0)
                if self.state is State.DISARMED:
                    self._set_state(State.STARTING, "画面已恢复")
                elif self.state is State.HIDDEN:
                    self._set_state(
                        State.HIDDEN, "屏幕已关" if self._active_action == "off" else "屏幕已模糊"
                    )
            return False

        if blank:
            # Unambiguous: a constant frame is not a dark room, it is no camera.
            if self._dark_since is None:
                self._dark_since = now_m
                log.warning("摄像头画面恒定（无信号 / 已关闭）")
            self._degrade("摄像头没有画面（可能已关闭）")
            return True

        if self._dark_since is None:
            self._dark_since = now_m
            log.info("画面偏暗（平均亮度 %.0f），先观察 %.0f 秒", level, self.dark_grace)
        if now_m - self._dark_since >= self.dark_grace:
            self._degrade("画面太暗 / 摄像头被遮挡")
        return True

    # -- degraded / recovery -----------------------------------------------
    def _degrade(self, reason: str) -> None:
        now = time.monotonic()
        self._camera_ok = False
        self.present = self.owner_seen = False
        self.frontal_count = 0
        self.boxes = []
        self._absent_since = None
        self._preview_until = 0.0
        self._sync_level_preview()
        delay = self.input_guard or self.absence_seconds
        action = "关屏" if self._active_action == "off" else "模糊"
        warning = f"{reason} · 键鼠空闲 {delay:g} 秒后{action}"
        if self.paused:
            warning = f"{reason} · 已暂停"
        if warning != self.camera_warning:
            self.camera_warning = warning
            log.warning("%s", warning)
            self._notify_state()
        covered = self.state in (State.CONCEALING, State.HIDDEN)
        if not covered and self.state is not State.DISARMED:
            self._set_state(State.DISARMED, reason)
        self._watch_people(now)
        if (covered or self.paused or self.enrolling or self._panel_reveal_at is not None
                or now < max(self._hold_until, self._grace_until)
                or now - self._last_off_mono < self.min_off_interval
                or self._stop_event.is_set() or self.action != self._active_action):
            return
        if screen.last_input_idle_seconds() >= delay:
            if self._distance_covering:
                # Keep the existing snapshot and avoid capturing a blurred desktop.
                step = self.distance_steps[-1]
                if not self._apply_distance_step(float(step["radius"]), float(step["dim"]), face_lost=True):
                    return
                self._distance_level = -1
                self._distance_covering = False
                self._cover_since = now
                self._set_state(State.HIDDEN, "屏幕已模糊")
            else:
                self._activate_cover()

    def _apply_presence(self, now_m: float, display: int | None) -> None:
        if self.paused or self._test_cover_until is not None:
            return

        if self.state in (State.CONCEALING, State.HIDDEN):
            if self.auto_restore and self.present:
                if self._owner_ok():
                    who = "检测到本人" if self._owner_required() else "检测到人"
                    self._restore_cover(now_m, display, f"{who}，自动恢复")
                else:
                    detail = (
                        "有别人的脸，不自动恢复"
                        if self.stranger_count > 0
                        else "认不出这张脸，不自动恢复"
                    )
                    if detail != self.detail:
                        log.info("%s", detail)
                        self._set_state(self.state, detail)
            return

        if self.present:
            self._absent_since = None
            if self.state is not State.PRESENT:
                self._set_state(State.PRESENT, "检测到人")
            return

        if now_m < self._hold_until or self._panel_reveal_at is not None:
            # Just recovered (face or key press): give the user room to work
            # instead of blacking out again one second later.
            self._absent_since = None
            if self.state is not State.PRESENT:
                self._set_state(State.PRESENT, "刚恢复，暂不遮盖")
            return

        idle = screen.last_input_idle_seconds()
        if idle < self.input_guard:
            self._absent_since = None
            if self.state is not State.PRESENT:
                self._set_state(State.PRESENT, "键鼠活动")
            return

        if self._absent_since is None:
            self._absent_since = now_m
            self._set_state(State.ABSENT, "开始计时")
            return

        elapsed = now_m - self._absent_since
        if elapsed < self.absence_seconds:
            if self.state is not State.ABSENT:
                self._set_state(State.ABSENT, "")
            return

        if now_m - self._last_off_mono < self.min_off_interval:
            if self.state is State.ABSENT and self.detail != "冷却中，稍后重试":
                self._set_state(State.ABSENT, "冷却中，稍后重试")
            return
        if self.action == self._active_action and not self._stop_event.is_set():
            self._activate_cover()

    # -- distance-driven blur ----------------------------------------------
    def _apply_distance_blur(self, frame: np.ndarray, now_m: float) -> None:
        """Map a usable camera frame to a distance step or full protection."""
        if self.distance is None or not self.distance.calibrated or self.paused:
            return
        if not self._preview_active and (
            self.overlay is None
            or self.dry_run
            or now_m < self._hold_until
            or (now_m < self._grace_until and not self._distance_covering)
        ):
            return
        detected_faces = getattr(self.detector, "last_faces", None)
        if detected_faces is None:
            return  # Person detection cannot estimate distance from a face.
        faces = [face for face in detected_faces if face.frontal]
        self.owner_seen = False
        if not faces and not self._preview_active:
            self._distance_recovery_pending = True
            self._identify_at = 0.0
        elif self._distance_recovery_pending:
            if not self.auto_restore:
                faces = []
            elif self._owner_required():
                faces = self._match_owner_faces(frame, faces, now_m)
                self.owner_seen = bool(faces)

        dist = None
        if faces:
            width = max(face.box.x2 - face.box.x1 for face in faces)
            dist = self.distance.estimate(width)
            if dist is None:
                return
        level = (
            len(self.distance_steps) - 1
            if dist is None
            else self._level_for(dist / max(0.1, self.distance.baseline_m))
        )
        self.distance_now = dist
        if self._preview_active:
            self._distance_level = level
            return
        step = self.distance_steps[level]
        radius = float(step.get("radius", 0))
        if level != self._distance_level or (radius > 0 and not self.overlay.is_visible()):
            if radius > 0 and now_m < self._distance_retry_at:
                return
            if not self._apply_distance_step(
                radius, float(step.get("dim", 1.0)), face_lost=dist is None,
            ):
                self._distance_retry_at = time.monotonic() + DISTANCE_RETRY_SECONDS
                return
            self._distance_level = level
            self._distance_retry_at = 0.0
            log.info("距离模糊：第 %d/%d 档", level + 1, len(self.distance_steps))
        if dist is not None:
            self._distance_recovery_pending = False

    def _level_for(self, ratio: float) -> int:
        """Use the same distance thresholds in both directions."""
        level = 0
        for i, step in enumerate(self.distance_steps):
            if ratio >= float(step.get("ratio", 99.0)):
                level = i
        return level

    def _apply_distance_step(self, radius: float, dim: float, *, face_lost: bool) -> bool:
        """Apply a step, reusing the snapshot while the overlay is visible."""
        if self.overlay is None:
            return False
        fade_ms = DISTANCE_LOSS_FADE_MS if face_lost else LEVEL_FADE_MS
        if radius <= 0:
            if self._distance_covering:
                self.overlay.hide()
                self._distance_covering = False
            dim = 1.0
        elif self._distance_covering and self.overlay.is_visible():
            self.overlay.set_level(radius, COVER_IMAGE_DIM, animate_ms=fade_ms)
        else:
            input_tick = screen.last_input_tick()
            if not self.overlay.show(
                radius=radius, dim=COVER_IMAGE_DIM, hint="",
                fade_in_ms=fade_ms if face_lost else None,
            ):
                self.overlay.hide()
                return False
            if self.action != "distance":
                self.overlay.hide()
                return False
            self._cover_input_tick = input_tick
            self._distance_covering = True
        if self.brightness is not None:
            self.brightness.fade_to(dim, fade_ms)
        return True

    def _restore_distance_on_input(self, now_m: float) -> None:
        input_tick = screen.last_input_tick()
        if input_tick < 0 or input_tick == self._cover_input_tick:
            return
        self._hide_cover()
        self._distance_level = -1
        self._distance_recovery_pending = False
        self._distance_retry_at = 0.0
        self.distance_now = None
        self._hold_until = now_m + self.wake_hold
        if self._camera_ok:
            self._set_state(State.PRESENT, "键鼠操作，解除距离模糊")

    def calibrate_distance(self, meters: float | None = None) -> bool:
        """Remember the current face width as the reference distance."""
        if self.distance is None:
            self.distance_note = "距离感应不可用"
            return False
        faces = [f for f in getattr(self.detector, "last_faces", []) if f.frontal]
        if not faces:
            self.distance_note = "没看到正脸，请正对摄像头再点一次"
            return False
        face = max(faces, key=lambda f: f.box.x2 - f.box.x1)
        px = face.box.x2 - face.box.x1
        ok = self.distance.calibrate(px, meters)
        if ok:
            self.distance_note = (
                f"已记住：脸宽 {px:.0f}px = {self.distance.baseline_m:.1f} 米"
            )
        else:
            self.distance_note = self.distance.error or "标定失败"
        return ok

    # -- people / identity -------------------------------------------------
    def _owner_required(self) -> bool:
        return self.require_owner and self.owner is not None and (
            self.owner.enrolled or getattr(self.owner, "load_error", False)
        )

    def _owner_ok(self) -> bool:
        """May this face wake the screen?

        Strict by design: with an owner enrolled and the switch on, a face that
        cannot be matched to the owner does *not* wake the screen -- otherwise
        "privacy" would mean nothing. The keyboard/mouse path still works, so a
        bad recognition result can never leave the user locked out.
        """
        return not self._owner_required() or self.owner_seen

    def _identify(self, frame, now_m: float) -> None:  # noqa: ANN001
        """Allow an automatic wake only with a match from this detection."""
        self.owner_seen = False
        if (
            self.state not in (State.CONCEALING, State.HIDDEN)
            or not self.auto_restore
            or not self._owner_required()
            or self.paused
            or self._test_cover_until is not None
        ):
            self._identify_at = 0.0
            self.stranger_count = 0
            return
        faces = [f for f in getattr(self.detector, "last_faces", []) if f.frontal]
        self.owner_seen = bool(self._match_owner_faces(frame, faces, now_m))

    def _match_owner_faces(
        self, frame: np.ndarray, faces: list[FaceInfo], now_m: float
    ) -> list[FaceInfo]:
        if self.recognizer is None or not faces or getattr(self.owner, "load_error", False):
            self._identify_at = 0.0
            self.stranger_count = 0
            return []
        if now_m - self._identify_at < self.identify_interval:
            return []
        self._identify_at = now_m
        matches = []
        strangers = 0
        for face in faces:
            if face.raw is None:
                continue
            feat = self.recognizer.feature(frame, face.raw)
            if feat is None:
                continue
            if self.recognizer.matches(feat, self.owner.feature):
                matches.append(face)
            else:
                strangers += 1
        self.stranger_count = strangers
        return matches

    def _watch_people(self, now_m: float) -> None:
        """Show a small on-screen notice while more than one face looks here."""
        if self.hud is None:
            return
        if self.camera_warning:
            self._multi_since = self._single_since = 0.0
            self._hud_shown = False
            self.hud.show(self.camera_warning)
            return
        if not self.multi_notice or self.paused or self.state in (
            State.CONCEALING, State.HIDDEN, State.DISARMED
        ):
            if self._hud_shown:
                self.hud.hide()
                self._hud_shown = False
            self._multi_since = 0.0
            self._single_since = 0.0
            return
        count = self.frontal_count
        if count > 1:
            self._single_since = 0.0
            if self._multi_since <= 0:
                self._multi_since = now_m
            if now_m - self._multi_since >= self.notice_delay:
                self.hud.show(f"有 {count} 个人正对着你的屏幕")
                self._hud_shown = True
        else:
            self._multi_since = 0.0
            if self._hud_shown:
                if self._single_since <= 0:
                    self._single_since = now_m
                if now_m - self._single_since >= self.notice_hold:
                    self.hud.hide()
                    self._hud_shown = False

    # -- face enrolment ----------------------------------------------------
    @property
    def enrolling(self) -> bool:
        return self._enroll_until > 0

    def start_enroll(self, seconds: float = 12.0) -> bool:
        """Collect ~10 signatures of the owner's face over ``seconds``."""
        if self.recognizer is None or self.owner is None:
            self.enroll_result = "人脸识别未启用"
            return False
        now = time.monotonic()
        self._enroll_until = now + float(seconds)
        self._enroll_feats = []
        self._absent_since = None
        self._hold_until = max(self._hold_until, now + float(seconds) + 3.0)
        self.enroll_result = "正在采集，请正对摄像头…"
        log.info("开始录入本人人脸（%.0f 秒内采集 10 帧）", seconds)
        return True

    def cancel_enroll(self, note: str = "已取消") -> None:
        self._enroll_until = 0.0
        self._enroll_feats = []
        self.enroll_result = note

    def forget_owner(self) -> bool:
        if self.owner is None or not self.owner.clear():
            self.enroll_result = "删除失败，请检查文件占用或权限后重试"
            return False
        self.owner_seen = False
        self.enroll_result = "已删除本人人脸"
        log.info("已删除本人人脸特征")
        return True

    def _collect_enroll(self, frame, now_m: float) -> None:  # noqa: ANN001
        faces = [f for f in getattr(self.detector, "last_faces", []) if f.frontal]
        if not faces:
            return
        face = max(faces, key=lambda f: f.box.x2 - f.box.x1)
        if face.raw is None:
            return
        feat = self.recognizer.feature(frame, face.raw)
        if feat is None:
            return
        self._enroll_feats.append(feat)
        self.enroll_result = f"正在采集… {len(self._enroll_feats)}/10"
        if len(self._enroll_feats) >= 10:
            self._finish_enroll()

    def _finish_enroll(self) -> None:
        feats, self._enroll_feats = self._enroll_feats, []
        self._enroll_until = 0.0
        if len(feats) < 4:
            self.enroll_result = "没采到足够的正脸，请正对摄像头再试"
            log.warning("录入失败：只采到 %d 帧", len(feats))
            return
        avg = np.stack(feats).mean(axis=0)
        norm = float(np.linalg.norm(avg))
        if norm > 0:
            avg = avg / norm
        if self.owner is not None and self.owner.save(avg.astype(np.float32)):
            self.enroll_result = f"已录入（{len(feats)} 帧）"
            log.info("本人人脸已录入（%d 帧）", len(feats))
        else:
            self.enroll_result = "保存失败"

    def _restore_cover(self, now_m: float, display: int | None, detail: str) -> None:
        """Cancel the pending cover or wake a panel that received monitor-off."""
        wake_panel = self._active_action == "off" and (
            self._pending_off is not None or self.state is State.HIDDEN
        )
        if not self.dry_run:
            if wake_panel:
                if display != 1 and self.brightness is not None:
                    self.brightness.set(MIN_FACTOR)
                screen.wake_display()
                self._synth_until = now_m + 2.0
                self._panel_reveal_at = time.monotonic() + 0.20
            else:
                self._hide_cover(fade_ms=400)
        self._off_send_at = None
        self._pending_off = None
        self._test_cover_until = None
        self._absent_since = None
        self._last_off_mono = 0.0
        self._hold_until = max(self._hold_until, now_m + self.wake_hold)
        log.info("恢复屏幕：%s", detail)
        self._set_state(State.PRESENT, detail)

    def _service_cover(self, now_m: float, display: int | None) -> None:
        """Service display deadlines and manual recovery even without a camera frame."""
        if self._panel_reveal_at is not None and now_m >= self._panel_reveal_at:
            self._panel_reveal_at = None
            self._hide_cover(fade_ms=700)
        if self._test_cover_requested.is_set():
            self._test_cover_requested.clear()
            if self._preview_active:
                return
            if (
                self.state not in (State.CONCEALING, State.HIDDEN)
                and not self._distance_covering
                and self._panel_reveal_at is None
                and not self._stop_event.is_set()
            ):
                self._activate_cover()
                if self.state in (State.CONCEALING, State.HIDDEN):
                    self._test_cover_until = time.monotonic() + 3.0
                return
        if self.state not in (State.CONCEALING, State.HIDDEN):
            return

        input_tick = screen.last_input_tick()
        if input_tick >= 0 and input_tick != self._cover_input_tick and now_m >= self._synth_until:
            self._restore_cover(now_m, display, "键鼠操作，恢复屏幕")
            return
        if self.enrolling:
            self._restore_cover(now_m, display, "开始录入人脸，恢复屏幕")
            return
        if self.dry_run:
            return
        if self._test_cover_until is not None and now_m >= self._test_cover_until:
            self._restore_cover(now_m, display, "遮盖测试结束，恢复屏幕")
            return
        if self._active_action != "off":
            if self.overlay is None or not self.overlay.is_visible():
                self._restore_cover(now_m, display, "遮罩已解除，重新计时")
            elif (
                self._test_cover_until is None
                and self.blur_auto_hide > 0
                and now_m - self._cover_since >= self.blur_auto_hide
            ):
                self._hide_cover()
                self._absent_since = now_m
                self._set_state(State.ABSENT, "遮罩超时自动解除")
            elif self._backlight_dim_at is not None and now_m >= self._backlight_dim_at:
                self._backlight_dim_at = None
                self.backlight.dim()
        elif self._off_send_at is not None:
            if self.paused:
                self._restore_cover(now_m, display, "已暂停，取消关屏")
            elif now_m >= self._off_send_at and self.action == self._active_action:
                self._send_off()
        elif self._pending_off is not None:
            self._resolve_pending_off(now_m, display)

    def _activate_cover(self) -> None:
        self._cover_input_tick = screen.last_input_tick()
        if self.dry_run:
            what = "关闭屏幕" if self._active_action == "off" else "模糊屏幕"
            log.info("[dry-run] 画面无人 %.0f 秒，本应%s", self.absence_seconds, what)
            self._set_state(State.HIDDEN, f"dry-run {self._active_action}")
            return

        if self._active_action != "off":
            # Dim first: show() blocks until its fade-in finished, so dimming
            # afterwards would visibly blur first and darken second.
            if self.dim_screen and self.brightness is not None:
                self.brightness.fade_to(self.dim_level, self.dim_fade_ms)
            if self.overlay is None or not self.overlay.show():
                self._hide_cover(fade_ms=300)
                self._last_off_mono = time.monotonic()
                log.warning("模糊遮罩显示失败")
                self._set_state(State.ABSENT, "遮罩失败，稍后重试")
                return
            self._cover_since = time.monotonic()
            if self.dim_screen and self.backlight is not None:
                self._backlight_dim_at = self._cover_since + self.backlight_delay
            self._apply_energy_state(covered=True)
            self._set_state(State.HIDDEN, "屏幕已模糊")
            return

        # off: fade a black curtain in, then switch the panel off. Once the
        # curtain is fully black the backlight can go away without any visible
        # jump -- that is the whole point of doing it in this order.
        if self.brightness is not None:
            # Pre-dim BEFORE the panel goes dark. Windows often lights the panel
            # itself when the user presses a key, so dimming at wake time comes
            # too late and the user gets a full-brightness flash.
            self.brightness.set(MIN_FACTOR)
        shown = False
        if self.overlay is not None:
            shown = self.overlay.show(black=True, fade_in_ms=self.off_fade_ms)
            if not shown:
                self.overlay.hide()
        self._off_send_at = time.monotonic() + (0.12 if shown else 0.0)
        self._set_state(State.CONCEALING, "准备关屏")

    def _send_off(self) -> None:
        if self._stop_event.is_set():
            return
        self._off_send_at = None
        if not screen.monitor_off():
            self._last_off_mono = time.monotonic()
            self._test_cover_until = None
            log.warning("关屏广播失败")
            self._hide_cover()  # drop the black curtain: it must not be left up
            self._set_state(State.ABSENT, "关屏失败，稍后重试")
            return
        display = self.watcher.state if self.watcher else None
        if display is None:
            log.info("已发送关屏指令（无法校验显示状态）")
            self._set_state(State.HIDDEN, "已发送关屏指令")
            return
        self._pending_off = time.monotonic()
        self._set_state(State.CONCEALING, "关屏指令已发送，等待确认")

    def _resolve_pending_off(self, now_m: float, display: int | None) -> None:
        if display == 0:
            self._pending_off = None
            log.info("屏幕已关闭（显示器状态=%s）", display)
            self._set_state(State.HIDDEN, "屏幕已关闭")
            return
        if now_m - (self._pending_off or 0) > 3.0:
            self._pending_off = None
            self._test_cover_until = None
            self._last_off_mono = now_m
            self._hide_cover()  # the panel never went dark, so lift the curtain
            log.warning("关屏指令 3 秒内未生效（显示器状态=%s）", display)
            self._set_state(State.ABSENT, "关屏未生效，进入冷却")

    def _reset_cover(self) -> None:
        if self.dry_run:
            return
        if self._active_action == "off" and (
            self._pending_off is not None or self.state is State.HIDDEN
        ):
            screen.wake_display()
        self._off_send_at = None
        self._pending_off = None
        self._panel_reveal_at = None
        self._test_cover_until = None
        self._hide_cover()

    def _hide_cover(self, fade_ms: int = 0) -> None:
        self._backlight_dim_at = None
        self._distance_covering = False
        if self.brightness is not None:
            if fade_ms > 0:
                self.brightness.fade_to(1.0, fade_ms)
            else:
                self.brightness.set(1.0)
        if self.backlight is not None:
            self.backlight.restore()
        if self.overlay is not None:
            self.overlay.hide()
        self._apply_energy_state(covered=False)

    def _apply_energy_state(self, covered: bool) -> None:
        if covered and self._active_action in ("blur", "distance") and self.blur_keep_display_awake:
            screen.set_execution_state(system_awake=True, display_awake=True)
        else:
            screen.set_execution_state(
                system_awake=self.keep_system_awake, display_awake=False
            )

    # -- state plumbing ----------------------------------------------------
    def _set_state(self, state: State, detail: str) -> None:
        changed = state is not self.state or detail != self.detail
        self.state = state
        self.detail = detail
        if not changed:
            return
        text = f"{state.value}｜{detail}" if detail else state.value
        log.debug("状态 -> %s", text)
        self._notify_state()

    def _notify_state(self) -> None:
        if self.on_state:
            try:
                self.on_state(self.state, self.detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")
