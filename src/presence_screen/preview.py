"""Live preview window: camera picture + detected faces + the allowed range.

The preview never runs its own detection; it draws whatever the controller just
computed, so it costs almost nothing (one extra copy + drawing per frame).
"""

from __future__ import annotations

import logging
import threading
import time

import cv2
import numpy as np

from . import screen
from .controller import State

log = logging.getLogger(__name__)

WINDOW_NAME = "presence-screen preview  [q]=quit"

# cv2 cannot render CJK, so the controller's Chinese reasons are mapped here.
DETAIL_ASCII = {
    "检测到人": "face",
    "键鼠活动": "input",
    "开始计时": "timer started",
    "检测到人，自动恢复": "face -> restored",
    "检测到本人，自动恢复": "owner -> restored",
    "屏幕被按键唤醒，重新计时": "screen woken",
    "遮罩已解除，重新计时": "dismissed",
    "键鼠活动，解除遮罩": "input -> dismissed",
    "键鼠操作，点亮屏幕": "key -> screen on",
    "键鼠操作，解除模糊": "key -> unblurred",
    "键鼠操作，取消遮盖": "key cancelled",
    "屏幕已亮，重新计时": "panel already on",
    "刚恢复，暂不遮盖": "wake hold",
    "有别人的脸，不自动恢复": "stranger face",
    "认不出这张脸，不自动恢复": "unknown face",
    "屏幕已模糊": "blurred",
    "屏幕已关闭": "off",
    "画面太暗 / 摄像头被遮挡，已暂停判定": "camera blind",
    "摄像头不可用，暂不关屏": "camera error",
    "启动宽限": "startup grace",
    "关屏指令已发送，等待确认": "waiting for off",
    "遮罩失败，稍后重试": "blur failed",
    "冷却中，稍后重试": "cooldown",
}


def detail_ascii(text: str) -> str:
    """Map a status detail to ASCII; dynamic messages are matched by prefix."""
    if not text:
        return ""
    if text in DETAIL_ASCII:
        return DETAIL_ASCII[text]
    for prefix, label in (
        ("摄像头不可用", "camera unavailable"),
        ("摄像头没有画面", "no camera signal"),
        ("画面太暗", "camera blind"),
        ("有别人的脸", "stranger face"),
        ("认不出这张脸", "unknown face"),
        ("保持遮盖", "cover held"),
        ("正在采集", "enrolling"),
    ):
        if text.startswith(prefix):
            return label
    return ""


class PreviewWindow:
    def __init__(self, camera, controller) -> None:
        self.camera = camera
        self.controller = controller
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._open = False
        self.detector = getattr(controller, "detector", None)

    # -- public ------------------------------------------------------------
    def is_open(self) -> bool:
        return self._open

    def open(self) -> bool:
        if self._open:
            return True
        self._stop.clear()
        self._open = True
        self._thread = threading.Thread(target=self._loop, name="preview", daemon=True)
        self._thread.start()
        log.info("预览窗口已打开")
        return True

    def close(self) -> None:
        self._stop.set()
        self._open = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(1.5)
        self._thread = None

    def toggle(self) -> None:
        self.close() if self._open else self.open()

    def show_blocking(self) -> None:
        """Used by ``main.py --preview``: same loop, current thread."""
        self._open = True
        try:
            self._loop()
        finally:
            self._open = False

    # -- drawing -----------------------------------------------------------
    def _draw(self, image: np.ndarray) -> np.ndarray:
        h, w = image.shape[:2]
        detector = self.detector or self.controller.detector
        limit = float(getattr(detector, "max_angle_deg", 0) or 0)

        if limit > 0 and hasattr(detector, "range_ellipse"):
            cx, cy, ax, ay = detector.range_ellipse(w, h)
            mask = np.zeros((h, w), dtype=np.uint8)
            cv2.ellipse(mask, (cx, cy), (ax, ay), 0, 0, 360, 255, -1)
            dark = cv2.convertScaleAbs(image, alpha=0.45, beta=0)
            cv2.copyTo(dark, cv2.bitwise_not(mask), image)
            cv2.ellipse(image, (cx, cy), (ax, ay), 0, 0, 360, (0, 215, 255), 2)
            label = f"allowed cone +-{limit:.0f}deg  (hfov {getattr(detector, 'hfov_deg', 65):.0f})"
            cv2.putText(
                image, label, (max(8, cx - 170), 22),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 215, 255), 2,
            )

        for box in list(self.controller.boxes):
            x1, y1, x2, y2 = box.as_ints()
            color = (0, 210, 0) if box.frontal else (0, 120, 255)
            cv2.rectangle(image, (x1, y1), (x2, y2), color, 2)
            # the range test uses the box CENTRE, not the whole box: mark it so
            # "the box sticks out of the circle" is not mistaken for a bug
            cv2.drawMarker(
                image, ((x1 + x2) // 2, (y1 + y2) // 2), color,
                cv2.MARKER_CROSS, 12, 1,
            )
            text = f"{box.score:.2f} ang{box.angle_deg:.0f} yaw{box.yaw_dev:+.2f}"
            if not box.frontal:
                text = "OUT " + text
            cv2.putText(
                image, text, (x1, max(14, y1 - 6)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1,
            )

        # Draw faces that were rejected too, so tuning is not guesswork.
        counted = {(b.x1, b.y1, b.x2, b.y2) for b in self.controller.boxes}
        for face in list(getattr(detector, "last_faces", []) or []):
            x1, y1, x2, y2 = face.box.as_ints()
            if (face.box.x1, face.box.y1, face.box.x2, face.box.y2) in counted:
                continue
            reason = "turned" if abs(face.yaw_dev) > getattr(detector, "max_yaw_dev", 1) else "out"
            cv2.rectangle(image, (x1, y1), (x2, y2), (0, 120, 255), 1)
            cv2.drawMarker(
                image, ((x1 + x2) // 2, (y1 + y2) // 2), (0, 120, 255),
                cv2.MARKER_CROSS, 12, 1,
            )
            cv2.putText(
                image,
                f"{reason} {face.score:.2f} ang{face.angle_deg:.0f} yaw{face.yaw_dev:+.2f}",
                (x1, max(14, y1 - 6)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 120, 255), 1,
            )

        status = self.controller.status_ascii()
        detail = detail_ascii(str(getattr(self.controller, "detail", "") or ""))
        if detail:
            status = f"{status} | {detail}"
        parts = [f"faces {self.controller.frontal_count}"]
        owner = getattr(self.controller, "owner", None)
        if (
            owner is not None
            and owner.enrolled
            and self.controller.state is State.HIDDEN
        ):
            # identity is only evaluated while concealed
            parts.append("me " + ("yes" if self.controller.owner_seen else "no"))
        try:
            parts.append(f"idle {screen.last_input_idle_seconds():.1f}s")
        except Exception:  # noqa: BLE001 - preview must never die
            pass
        status = f"{status} | " + "  ".join(parts)
        cv2.putText(
            image, status, (8, h - 10),
            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 2,
        )
        return image

    # -- loop --------------------------------------------------------------
    def _loop(self) -> None:
        cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(WINDOW_NAME, 800, 600)
        topmost_until = time.monotonic() + 1.5
        try:
            cv2.setWindowProperty(WINDOW_NAME, cv2.WND_PROP_TOPMOST, 1)
        except cv2.error:  # older builds without WND_PROP_TOPMOST
            topmost_until = 0.0
        last_frame_ts = None
        try:
            while not self._stop.is_set():
                frame, frame_ts = self.camera.latest(max_age=2.0)
                if frame is not None and frame_ts != last_frame_ts:
                    cv2.imshow(WINDOW_NAME, self._draw(frame.copy()))
                    last_frame_ts = frame_ts
                if topmost_until and time.monotonic() > topmost_until:
                    topmost_until = 0.0
                    try:
                        cv2.setWindowProperty(WINDOW_NAME, cv2.WND_PROP_TOPMOST, 0)
                    except cv2.error:
                        pass
                key = cv2.waitKey(50 if frame is None else 33) & 0xFF
                if key in (ord("q"), 27):
                    break
                if cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1:
                    break
        finally:
            try:
                cv2.destroyWindow(WINDOW_NAME)
                cv2.waitKey(1)
            except cv2.error:
                pass
            log.info("预览窗口已关闭")
