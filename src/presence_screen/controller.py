"""Decision loop: presence detection -> conceal the screen, with hysteresis and safety.

"Conceal" is either turning the monitors off (``action: off``) or drawing the
blurred privacy overlay (``action: blur``).
"""

from __future__ import annotations

import enum
import logging
import threading
import time
from typing import Callable

import cv2
import numpy as np

from . import screen
from .camera import CameraCapture
from .detector import Box

log = logging.getLogger(__name__)

# Distance steps change blur and brightness together; both slide over this long.
LEVEL_FADE_MS = 340
# Distance mode dims through the gamma ramp only, so the overlay itself stays
# untouched -- one dimming mechanism cannot fight another one.
COVER_IMAGE_DIM = 1.0


class State(enum.Enum):
    STARTING = "启动中"
    PRESENT = "有人在"
    ABSENT = "无人计时"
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
        self.blur_radius_base = float(blur_cfg.get("radius", 40))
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
        self.last_detection: float = 0.0
        # people watching the screen
        self.frontal_count = 0
        self.owner_seen = False
        self.stranger_count = 0
        # face enrolment
        self._enroll_until = 0.0
        self._enroll_feats: list[np.ndarray] = []
        self.enroll_result = ""

        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._paused_until = 0.0
        self._paused_forever = False

        self._absent_since: float | None = None
        self._pending_off: float | None = None
        self._last_off_mono = 0.0
        self._cover_since = 0.0
        self._grace_until = time.monotonic() + self.grace_seconds
        self._cam_err_since: float | None = None
        self._cam_warned = False
        self._dark_since: float | None = None
        self._hold_until = 0.0  # no concealing before this instant
        self._synth_until = 0.0  # ignore the input we injected ourselves
        self._cover_input_tick = -1  # input counter at the moment we concealed
        self._cover_token = 0  # invalidates a pending "fade then switch off"
        self._fading_off_until = 0.0  # while > now, the off fade is in flight
        self._backlight_timer: threading.Timer | None = None
        self._distance_covering = False
        self.distance_now: float | None = None
        self.distance_note = ""
        self._camera_ok = True
        self._identify_at = 0.0
        self._multi_since = 0.0
        self._single_since = 0.0
        self._hud_shown = False
        self._last_detect_mono = 0.0
        self._last_wall = time.time()
        self._last_mono = time.monotonic()

    # -- controls ----------------------------------------------------------
    def stop(self) -> None:
        self._stop.set()
        self._cancel_backlight_dim()

    def pause(self, seconds: float | None) -> None:
        with self._lock:
            if seconds is None:
                self._paused_forever = True
            else:
                self._paused_until = time.monotonic() + seconds
                self._paused_forever = False
        self._set_state(self.state, "已暂停")

    def resume(self) -> None:
        with self._lock:
            self._paused_forever = False
            self._paused_until = 0.0
        self._absent_since = None
        self._grace_until = time.monotonic() + self.grace_seconds
        self._hold_until = max(self._hold_until, time.monotonic() + self.wake_hold)
        self._set_state(State.PRESENT, "已恢复")

    def set_action(self, action: str) -> None:
        """Switch between ``off``, ``blur`` and ``distance`` at runtime."""
        action = action.lower()
        if action not in ("off", "blur", "distance"):
            return
        old = self.action
        self.action = action
        log.info("遮盖方式切换: %s -> %s", old, action)
        if old == "distance" and action != "distance":
            # Distance mode owns the dimming; leaving it must not leave the
            # screen dimmed for the next mode (that looked like "always black").
            if self.brightness is not None:
                self.brightness.fade_to(1.0, 300)
            if self.backlight is not None:
                self.backlight.restore()
            self._distance_covering = False
            self._distance_level = -1
            if self.overlay is not None and self.overlay.is_visible():
                self.overlay.hide()
        if action == "distance":
            # distance mode owns the overlay itself; make sure nothing from the
            # previous mode is left on screen
            if self.overlay is not None and self.overlay.is_visible():
                self.overlay.hide()
            self._distance_covering = False
            self._distance_level = -1
            if self.state is State.HIDDEN:
                # the panel may still be off from "关屏" mode: distance mode has
                # no way back on its own, so wake it now
                display = self.watcher.state if self.watcher else None
                if display not in (1, 2):
                    self._wake_panel()
                self._finish_recovery(time.monotonic(), "切换为按距离模糊")
        elif self.state is State.HIDDEN:
            # leave whatever is currently shown; next round uses the new action
            if action == "off" and self.overlay is not None and self.overlay.is_visible():
                self._hide_cover()
                self._finish_recovery(time.monotonic(), "切换为关屏，重新计时")
        if self.on_state:
            try:
                self.on_state(self.state, self.detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")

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

    def set_dim_screen(self, enabled: bool) -> None:
        """Dim the panel while blurred (needs the gamma dimmer)."""
        self.dim_screen = bool(enabled)
        log.info("模糊时调暗屏幕: %s", "开" if self.dim_screen else "关")
        if (
            not self.dim_screen
            and self.brightness is not None
            and self.state is not State.HIDDEN
        ):
            self.brightness.fade_to(1.0, 300)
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
        if self.action == "distance":
            if self.distance is not None and not self.distance.calibrated:
                return "按距离模糊（还没标定）"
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

    def status_ascii(self) -> str:
        """ASCII status for cv2 overlays (OpenCV cannot render CJK)."""
        if self.paused:
            return "paused"
        if self.action == "distance":
            if self.distance_now:
                return f"distance {self.distance_now:.2f}m"
            return "distance mode"
        if self.state is State.ABSENT and self._absent_since is not None:
            left = max(0.0, self.absence_seconds - (time.monotonic() - self._absent_since))
            return f"absent, {'off' if self.action == 'off' else 'blur'} in {left:.0f}s"
        if self.state is State.HIDDEN:
            base = "screen off" if self.action == "off" else "blurred"
            return base if self._camera_ok else f"{base} (camera lost)"
        return {
            State.STARTING: "starting",
            State.PRESENT: "present",
            State.DISARMED: "camera unavailable",
        }.get(self.state, self.state.name.lower())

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
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:  # keep the loop alive no matter what
                log.exception("检测循环异常")
            # Sleep less than the detection interval, otherwise 10 Hz silently
            # becomes 5 Hz and the smallest interval is unreachable.
            self._stop.wait(max(0.02, min(0.2, self.interval / 2.0)))

    # -- one iteration -----------------------------------------------------
    def _tick(self) -> None:
        now_m = time.monotonic()
        now_w = time.time()

        if (now_w - self._last_wall) - (now_m - self._last_mono) > 10:
            log.info("检测到系统从休眠恢复，重置状态")
            self._grace_until = now_m + self.grace_seconds
            self._absent_since = None
            self._pending_off = None
            self._last_off_mono = 0.0
            self._cam_err_since = None
            self._cam_warned = False
            if self.overlay is not None and self.overlay.is_visible():
                self.overlay.hide()
            self._set_state(State.STARTING, "系统已恢复")
        self._last_wall = now_w
        self._last_mono = now_m
        display = self.watcher.state if self.watcher else None

        frame, _ = self.camera.latest(max_age=3.0)
        if frame is None:
            if self._cam_err_since is None:
                self._cam_err_since = now_m
            waited = now_m - self._cam_err_since
            if waited >= 2.0 and not self._cam_warned:
                log.warning("摄像头无画面: %s", self.camera.open_error or "读取超时")
                self._cam_warned = True
            if waited >= self.cam_error_grace:
                reason = self.camera.open_error or "读取超时"
                self._degrade(now_m, display, f"摄像头不可用（{reason}）")
            elif self.state is State.HIDDEN:
                # Short gap: the screen is still concealed, so a key press
                # must be able to bring it back without waiting for the grace.
                self._wake_watch(now_m, display)
            return

        if self._cam_err_since is not None:
            log.info("摄像头恢复")
            self._cam_err_since = None
            self._cam_warned = False
            self._camera_ok = True
            self._grace_until = max(self._grace_until, now_m + self.grace_seconds)
            if self.state is State.DISARMED:
                self._set_state(State.STARTING, "摄像头已恢复")
            elif self.state is State.HIDDEN:
                self._set_state(State.HIDDEN, "屏幕已关" if self.action == "off" else "屏幕已模糊")

        if now_m - self._last_detect_mono >= self.interval:
            if self._too_dark(frame, now_m, display):
                return
            result = self.detector.detect(frame)
            self.present = result.present
            self.boxes = result.boxes
            self.frontal_count = len(result.boxes)
            self._last_detect_mono = now_m
            self.last_detection = time.time()
            if self._enroll_until > 0:
                self._collect_enroll(frame, now_m)
            self._identify(frame, now_m)
            self._apply_distance_blur(now_m)
            if self.action != "distance":
                if now_m >= self._grace_until:
                    self._apply_presence(now_m, frame)
                elif self.state is State.STARTING:
                    self._set_state(State.PRESENT, "启动宽限")
            elif now_m >= self._grace_until and self.state is State.STARTING:
                self._set_state(State.PRESENT, "按距离模糊")
            self._watch_people(now_m)

    def _too_dark(self, frame, now_m: float, display: int | None) -> bool:  # noqa: ANN001
        """True when the picture carries no usable signal.

        A 64x48 thumbnail costs ~0.2 ms, so this can run on every tick.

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
                        State.HIDDEN, "屏幕已关" if self.action == "off" else "屏幕已模糊"
                    )
            return False

        if blank:
            # Unambiguous: a constant frame is not a dark room, it is no camera.
            if self._dark_since is None:
                self._dark_since = now_m
                log.warning("摄像头画面恒定（无信号 / 已关闭），暂停判定")
            self._degrade(now_m, display, "摄像头没有画面（可能已关闭）")
            return True

        if self._dark_since is None:
            self._dark_since = now_m
            log.info("画面偏暗（平均亮度 %.0f），先观察 %.0f 秒", level, self.dark_grace)
        if now_m - self._dark_since >= self.dark_grace:
            self._degrade(now_m, display, "画面太暗 / 摄像头被遮挡")
        return True

    # -- degraded / recovery -----------------------------------------------
    def _degrade(self, now_m: float, display: int | None, reason: str) -> None:
        """The picture is unusable: never uncover, never conceal further.

        While the screen is already concealed the picture may be missing for
        the very reason we concealed it (a laptop powers the camera down once
        the panel goes off), so hold the cover and let real input release it.
        """
        self._camera_ok = False
        if self.state is State.HIDDEN:
            if self._wake_watch(now_m, display):
                self._watch_people(now_m)
                return
            detail = f"{reason}，保持遮盖，按任意键或动鼠标恢复"
            if detail != self.detail:
                log.warning("%s（屏幕保持%s）", reason, "关闭" if self.action == "off" else "模糊")
                self._set_state(State.HIDDEN, detail)
            self._watch_people(now_m)
            return
        if self.state is not State.DISARMED:
            log.warning("%s，暂停判定（不会遮盖）", reason)
            self._set_state(State.DISARMED, f"{reason}，暂不遮盖")
        self._watch_people(now_m)

    def _wake_watch(self, now_m: float, display: int | None) -> bool:
        """While concealed, a real key/mouse press brings the screen back."""
        if self.paused:
            return False
        if self.action == "blur":
            if self.overlay is None or not self.overlay.is_visible():
                self._finish_recovery(now_m, "遮罩已解除，重新计时")
                return True
            if now_m < self._synth_until:
                return False
            if screen.last_input_tick() == self._cover_input_tick:
                return False
            self._hide_cover()
            self._finish_recovery(now_m, "键鼠操作，解除模糊")
            return True

        # action == off: a real key press must bring the panel back even when
        # the display-status notification lies (it reports "on" while the panel
        # is still dark), so verify by actually waking it.
        tick_changed = screen.last_input_tick() != self._cover_input_tick
        if display in (1, 2) or tick_changed:
            if now_m < self._synth_until:
                return False
            panel_dark = display not in (1, 2)
            self._synth_until = now_m + 2.0
            log.info("键鼠操作，点亮屏幕（显示器状态=%s）", display)
            self._wake_panel(dim_first=panel_dark)
            self._finish_recovery(now_m, "键鼠操作，点亮屏幕", screen_fade=False)
            return True
        return False

    def _finish_recovery(
        self, now_m: float, detail: str, screen_fade: bool = True
    ) -> None:
        self._cancel_backlight_dim()
        if screen_fade:
            if self.brightness is not None:
                self.brightness.fade_to(1.0, 400)
            if self.backlight is not None:
                self.backlight.restore()
            if self.overlay is not None and self.overlay.is_visible():
                self.overlay.hide()
        self._fading_off_until = 0.0
        self._pending_off = None
        self._absent_since = None
        self._last_off_mono = 0.0
        self._hold_until = now_m + self.wake_hold
        log.info("恢复屏幕：%s", detail)
        self._set_state(State.PRESENT, detail)

    def _apply_presence(self, now_m: float, frame=None) -> None:  # noqa: ANN001
        if self.paused:
            return
        display = self.watcher.state if self.watcher else None

        if self.state is State.HIDDEN:
            if self._wake_watch(now_m, display):
                return
            if self.auto_restore and self.present:
                if self._owner_ok():
                    self._restore_screen(now_m, display)
                else:
                    detail = (
                        "有别人的脸，不自动恢复"
                        if self.stranger_count > 0
                        else "认不出这张脸，不自动恢复"
                    )
                    if detail != self.detail:
                        log.info("%s", detail)
                        self._set_state(State.HIDDEN, detail)
                return
            self._release_cover_if_awake(now_m, display)
            return

        if self.present:
            self._absent_since = None
            self._pending_off = None
            if self.state is not State.PRESENT:
                self._set_state(State.PRESENT, "检测到人")
            return

        if now_m < self._hold_until:
            # Just recovered (face or key press): give the user room to work
            # instead of blacking out again one second later.
            self._absent_since = None
            if self.state is not State.PRESENT:
                self._set_state(State.PRESENT, "刚恢复，暂不遮盖")
            return

        if now_m < self._fading_off_until:
            # A key press during the fade cancels the whole thing.
            if screen.last_input_tick() != self._cover_input_tick:
                self._cover_token += 1
                self._fading_off_until = 0.0
                self._finish_recovery(now_m, "键鼠操作，取消遮盖")
            return

        if self._pending_off is not None:
            self._resolve_pending_off(now_m, display)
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
        self._activate_cover(now_m, display)

    # -- distance-driven blur ----------------------------------------------
    def _apply_distance_blur(self, now_m: float) -> None:
        """Distance mode: every distance maps to its own blur strength.

        Unlike ``blur`` this never conceals because "nobody is here" -- the user
        keeps working at a normal distance and the picture gets progressively
        blurred as they step back, so somebody behind them cannot read it.

        The blur and the brightness are driven by *distance alone*: no second
        snapshot is taken while they move, only its strength changes, with a
        short slide between two neighbouring steps.
        """
        if self.action != "distance":
            return
        if (
            self.overlay is None
            or self.distance is None
            or not self.distance.calibrated
            or self.dry_run
        ):
            return
        faces = [f for f in getattr(self.detector, "last_faces", []) if f.frontal]
        if not faces:
            faces = list(getattr(self.detector, "last_faces", []) or [])
        if not faces:
            # Nobody in sight: the distance is simply unknown. Holding the
            # current step keeps a turned head (or a cold start) from slamming
            # the screen; walking away already crosses the stronger steps while
            # the face is still detected -- and at ~2.5 m it gets too small to
            # detect only *after* the strongest step.
            log.debug("距离模式：画面里没有脸，保持第 %d 档", self._distance_level)
            return
        face = max(faces, key=lambda f: f.box.x2 - f.box.x1)
        dist = self.distance.estimate(face.box.x2 - face.box.x1)
        if dist is None:
            return
        self.distance_now = dist
        level = self._level_for(dist / max(0.1, self.distance.baseline_m))
        log.debug(
            "距离模式：%d 张脸，脸宽 %.0fpx，约 %.2f 米，档位 %d",
            len(faces),
            face.box.x2 - face.box.x1,
            dist,
            level,
        )
        if level == self._distance_level:
            return
        self._distance_level = level
        step = self.distance_steps[level]
        self._apply_distance_step(
            level, float(step.get("radius", 0)), float(step.get("dim", 1.0)), dist
        )

    def _level_for(self, ratio: float) -> int:
        """Distance ratio -> step index, with hysteresis at the boundaries.

        Without it a face hovering on a threshold would flip between two steps
        (and slide the screen twice a second).
        """
        steps = self.distance_steps
        level = 0
        for i, step in enumerate(steps):
            if ratio >= float(step.get("ratio", 99.0)):
                level = i
        current = self._distance_level
        if current < 0 or level == current:
            return level
        if level > current:
            if ratio < float(steps[level].get("ratio", 99.0)) * 1.05:
                return current
        elif ratio > float(steps[current].get("ratio", 99.0)) * 0.95:
            return current
        return level

    def _apply_distance_step(
        self, level: int, radius: float, dim: float, dist: float | None = None
    ) -> None:
        """Move to one distance step: blur and brightness slide together."""
        if self.overlay is None:
            return
        metres = dist or self.distance_now or 0.0
        if radius <= 0:
            if self._distance_covering:
                self.overlay.hide()
                self._distance_covering = False
            if self.brightness is not None:
                self.brightness.fade_to(1.0, LEVEL_FADE_MS)
            log.info("距离 %.2f 米：清晰（第 1 档）", metres)
            return
        if self.brightness is not None:
            self.brightness.fade_to(dim, LEVEL_FADE_MS)
        if self._distance_covering and self.overlay.is_visible():
            self.overlay.set_level(radius, COVER_IMAGE_DIM, animate_ms=LEVEL_FADE_MS)
            log.info(
                "距离 %.2f 米：第 %d/%d 档，半径 %.0f，亮度 %.0f%%",
                metres,
                level + 1,
                len(self.distance_steps),
                radius,
                dim * 100,
            )
            return
        self._distance_covering = True
        if self.overlay.show(radius=radius, dim=COVER_IMAGE_DIM, hint=""):
            log.info(
                "距离 %.2f 米：第 %d/%d 档，半径 %.0f，亮度 %.0f%%",
                metres,
                level + 1,
                len(self.distance_steps),
                radius,
                dim * 100,
            )
        else:
            self._distance_covering = False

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
            self.distance_note = "标定失败"
        return ok

    def set_distance_mode(self, enabled: bool) -> None:
        """Kept for the settings window: ``action`` is what really drives it."""
        if enabled == (self.action == "distance"):
            return
        self.set_action("distance" if enabled else "blur")

    # -- people / identity -------------------------------------------------
    def _owner_ok(self) -> bool:
        """May this face wake the screen?

        Strict by design: with an owner enrolled and the switch on, a face that
        cannot be matched to the owner does *not* wake the screen -- otherwise
        "privacy" would mean nothing. The keyboard/mouse path still works, so a
        bad recognition result can never leave the user locked out.
        """
        if not self.require_owner:
            return True
        if self.recognizer is None or self.owner is None or not self.owner.enrolled:
            return True
        return self.owner_seen

    def _identify(self, frame, now_m: float) -> None:  # noqa: ANN001
        """Match detected faces against the enrolled owner.

        Only runs while the screen is concealed (that is the only moment the
        answer matters), and it is reset to False the instant no frontal face is
        in sight -- a stale "this is me" would let a stranger wake the screen.
        """
        if self.recognizer is None or self.owner is None or not self.owner.enrolled:
            self.owner_seen = False
            self.stranger_count = 0
            return
        if not self.require_owner:
            # recognition switched off: nobody is compared, any face may wake it
            self.owner_seen = False
            self.stranger_count = 0
            return
        if self.state is not State.HIDDEN:
            self.owner_seen = False
            self.stranger_count = 0
            return
        faces = [f for f in getattr(self.detector, "last_faces", []) if f.frontal]
        if not faces:
            self.owner_seen = False
            self.stranger_count = 0
            return
        if now_m - self._identify_at < self.identify_interval:
            return
        self._identify_at = now_m
        owner_hit = False
        strangers = 0
        for face in faces:
            if face.raw is None:
                continue
            feat = self.recognizer.feature(frame, face.raw)
            if feat is None:
                continue
            if self.recognizer.matches(feat, self.owner.feature):
                owner_hit = True
            else:
                strangers += 1
        self.owner_seen = owner_hit
        self.stranger_count = strangers

    def _watch_people(self, now_m: float) -> None:
        """Show a small on-screen notice while more than one face looks here."""
        if self.hud is None or not self.multi_notice:
            return
        if self.paused or self.state in (State.HIDDEN, State.DISARMED):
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
        if self.state is State.HIDDEN:
            # never ask the user to face a black or blurred screen
            display = self.watcher.state if self.watcher else None
            self._restore_screen(now, display)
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

    def forget_owner(self) -> None:
        if self.owner is not None:
            self.owner.clear()
        self.owner_seen = False
        self.enroll_result = "已删除本人人脸"
        log.info("已删除本人人脸特征")

    def _collect_enroll(self, frame, now_m: float) -> None:  # noqa: ANN001
        if now_m > self._enroll_until:
            self._finish_enroll()
            return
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

    def _restore_screen(self, now_m: float, display: int | None) -> None:
        """A face showed up: undo whatever we did to the screen."""
        if self.action == "blur":
            self._hide_cover()
            log.info("检测到人，自动解除模糊")
        elif display != 1:
            self._wake_panel()
            self._synth_until = now_m + 2.0
            log.info("检测到人，自动点亮屏幕")
        self._pending_off = None
        self._absent_since = None
        self._last_off_mono = 0.0
        self._hold_until = max(self._hold_until, now_m + self.wake_hold)
        self._grace_until = max(self._grace_until, now_m + 3.0)
        who = (
            "检测到本人"
            if self.require_owner
            and self.recognizer is not None
            and self.owner is not None
            and self.owner.enrolled
            else "检测到人"
        )
        self._set_state(State.PRESENT, f"{who}，自动恢复")

    def _release_cover_if_awake(self, now_m: float, display: int | None) -> None:
        """Remaining cover-release paths that do not come from user input."""
        if self.action == "off":
            # off mode is handled by _wake_watch (key press / panel already on)
            return

        # blur mode: the overlay is dismissed by mouse movement over it, or by
        # any input (checked through the system idle timer as a fallback).
        overlay_visible = self.overlay is not None and self.overlay.is_visible()
        if not overlay_visible:
            self._absent_since = now_m
            self._set_state(State.ABSENT, "遮罩已解除，重新计时")
            return
        if self.blur_auto_hide > 0 and now_m - self._cover_since >= self.blur_auto_hide:
            self._hide_cover()
            self._absent_since = now_m
            self._set_state(State.ABSENT, "遮罩超时自动解除")

    def _activate_cover(self, now_m: float, display: int | None) -> None:
        if self.dry_run:
            what = "关闭屏幕" if self.action == "off" else "模糊屏幕"
            log.info("[dry-run] 画面无人 %.0f 秒，本应%s", self.absence_seconds, what)
            self._set_state(State.HIDDEN, f"dry-run {self.action}")
            return

        if self.action == "blur":
            # Dim first: show() blocks until its fade-in finished, so dimming
            # afterwards would visibly blur first and darken second.
            if self.dim_screen and self.brightness is not None:
                self.brightness.fade_to(self.dim_level, self.dim_fade_ms)
            if self.dim_screen and self.backlight is not None:
                self._schedule_backlight_dim()
            if self.overlay is None or not self.overlay.show():
                if self.brightness is not None:
                    self.brightness.fade_to(1.0, 300)
                if self.backlight is not None:
                    self.backlight.restore()
                self._last_off_mono = now_m
                log.warning("模糊遮罩显示失败")
                self._set_state(State.ABSENT, "遮罩失败，稍后重试")
                return
            self._cover_since = now_m
            self._cover_input_tick = screen.last_input_tick()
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
            self.brightness.set(0.08)
        if self.overlay is not None:
            old_fade = getattr(self.overlay, "fade_in_ms", 300)
            if self.off_fade_ms > 0:
                self.overlay.fade_in_ms = self.off_fade_ms
            try:
                shown = self.overlay.show(black=True)
            finally:
                self.overlay.fade_in_ms = old_fade
            if shown:
                self._cover_token += 1
                token = self._cover_token
                self._cover_input_tick = screen.last_input_tick()
                self._fading_off_until = now_m + max(0.35, self.off_fade_ms / 1000.0) + 0.2
                self._set_state(State.ABSENT, "渐暗，准备关屏")
                threading.Timer(0.12, self._send_off, args=(token,)).start()
                return

        self._send_off(None)

    def _send_off(self, token: int | None) -> None:
        """Broadcast the monitor-off request (possibly from a fade timer)."""
        if token is not None and token != self._cover_token:
            return  # superseded while the screen was fading out
        if self._stop.is_set():
            return
        self._fading_off_until = 0.0
        now_m = time.monotonic()
        ok = screen.monitor_off()
        if not ok:
            self._last_off_mono = now_m
            log.warning("关屏广播失败")
            self._hide_cover()  # drop the black curtain: it must not be left up
            self._set_state(State.ABSENT, "关屏失败，稍后重试")
            return
        self._cover_input_tick = screen.last_input_tick()
        display = self.watcher.state if self.watcher else None
        if display is None:
            log.info("已发送关屏指令（无法校验显示状态）")
            self._set_state(State.HIDDEN, "已发送关屏指令")
            return
        self._pending_off = now_m
        self._set_state(State.ABSENT, "关屏指令已发送，等待确认")

    def _wake_panel(self, dim_first: bool = True) -> None:
        """Bring the panel back at low brightness, then fade up.

        Order matters: setting the gamma *before* waking means the panel emits
        its first light already dimmed, so there is no bright flash.
        """
        if self.backlight is not None:
            self.backlight.restore()
        if dim_first and self.brightness is not None:
            self.brightness.set(0.08)
        screen.wake_display()
        threading.Thread(
            target=self._fade_in_panel, args=(dim_first,), name="panel-fade-in", daemon=True
        ).start()

    def _fade_in_panel(self, dim_first: bool = True) -> None:
        time.sleep(0.20)  # let the panel start emitting before we show anything
        if self._stop.is_set():
            return
        if self.overlay is not None:
            # always hide, even if we think it is not visible: a stuck curtain
            # would leave the user staring at a black screen
            self.overlay.hide()
        if self.brightness is not None:
            self.brightness.fade_to(1.0, 700)

    def _resolve_pending_off(self, now_m: float, display: int | None) -> None:
        if display in (0, 2):
            self._pending_off = None
            self._cover_input_tick = screen.last_input_tick()
            log.info("屏幕已关闭（显示器状态=%s）", display)
            self._set_state(State.HIDDEN, "屏幕已关闭")
            return
        if display in (1,) and screen.last_input_tick() != self._cover_input_tick:
            # the user pressed something before the panel even went dark
            log.info("关屏前收到键鼠操作，取消本次遮盖")
            self._finish_recovery(now_m, "键鼠操作，取消遮盖")
            return
        if now_m - (self._pending_off or 0) > 3.0:
            self._pending_off = None
            self._last_off_mono = now_m
            self._hide_cover()  # the panel never went dark, so lift the curtain
            log.warning("关屏指令 3 秒内未生效（显示器状态=%s）", display)
            self._set_state(State.ABSENT, "关屏未生效，进入冷却")

    def _hide_cover(self) -> None:
        self._cancel_backlight_dim()
        self._distance_covering = False
        if self.brightness is not None:
            self.brightness.set(1.0)  # hard-restore: no lingering dark screen
        if self.backlight is not None:
            self.backlight.restore()
        if self.overlay is not None:
            self.overlay.hide()
        self._apply_energy_state(covered=False)

    def _schedule_backlight_dim(self) -> None:
        """Lower the backlight later, when the user is gone for sure."""
        if self.backlight is None or self.backlight_delay <= 0:
            if self.backlight is not None:
                self.backlight.dim()
            return
        self._cancel_backlight_dim()
        timer = threading.Timer(self.backlight_delay, self._do_backlight_dim)
        timer.daemon = True
        self._backlight_timer = timer
        timer.start()

    def _do_backlight_dim(self) -> None:
        self._backlight_timer = None
        if self.state is State.HIDDEN and self.backlight is not None:
            self.backlight.dim()

    def _cancel_backlight_dim(self) -> None:
        timer = self._backlight_timer
        self._backlight_timer = None
        if timer is not None:
            timer.cancel()

    def _apply_energy_state(self, covered: bool) -> None:
        if covered and self.action in ("blur", "distance") and self.blur_keep_display_awake:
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
        if self.on_state:
            try:
                self.on_state(state, detail)
            except Exception:  # pragma: no cover
                log.exception("on_state 回调异常")
