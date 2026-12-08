"""Frontal-face presence detection (YuNet, ~227 KB, OpenCV built-in).

The app can run in ``face`` mode instead of ``person`` mode: only a face that
is actually looking at the camera counts as "someone is here". That keeps a
person sitting behind you (back to the camera, or facing elsewhere) from
keeping the screen awake.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .detector import Box, Detection

log = logging.getLogger(__name__)

_EYE_RIGHT = slice(4, 6)
_EYE_LEFT = slice(6, 8)
_NOSE = slice(8, 10)
_MOUTH_RIGHT = slice(10, 12)
_MOUTH_LEFT = slice(12, 14)
_SCORE = 14


@dataclass
class FaceInfo:
    box: Box
    score: float
    yaw_dev: float
    frontal: bool
    landmarks: np.ndarray
    angle_deg: float = 0.0
    raw: np.ndarray | None = None  # YuNet row, needed by the recogniser


class FaceDetector:
    """``detect(frame)`` returns ``Detection.present`` only for frontal faces."""

    def __init__(
        self,
        model_path: Path,
        score_threshold: float = 0.6,
        max_yaw_dev: float = 0.35,
        min_width_px: int = 48,
        roi: list[float] | None = None,
        max_angle_deg: float = 25.0,
        hfov_deg: float = 65.0,
    ) -> None:
        if not model_path.exists():
            raise SystemExit(f"人脸模型不存在: {model_path}")
        self.model_path = model_path
        self.score_threshold = float(score_threshold)
        self.max_yaw_dev = float(max_yaw_dev)
        self.min_width_px = int(min_width_px)
        self.roi = roi
        self.max_angle_deg = float(max_angle_deg)
        self.hfov_deg = float(hfov_deg) if hfov_deg else 65.0
        self.confidence = self.score_threshold
        self._det: cv2.FaceDetectorYN | None = None
        self._size: tuple[int, int] | None = None
        self.last_faces: list[FaceInfo] = []

    # -- public ------------------------------------------------------------
    def detect(self, frame: np.ndarray) -> Detection:
        faces = self.detect_faces(frame)
        self.last_faces = faces
        frontal = [f for f in faces if f.frontal]
        boxes = [f.box for f in frontal]
        return Detection(
            bool(frontal), boxes, max((f.score for f in frontal), default=0.0)
        )

    def detect_faces(self, frame: np.ndarray) -> list[FaceInfo]:
        if frame is None or frame.size == 0:
            return []
        h, w = frame.shape[:2]
        detector = self._ensure_detector(w, h)
        _, raw = detector.detect(frame)
        if raw is None or len(raw) == 0:
            return []

        out: list[FaceInfo] = []
        for row in np.asarray(raw):
            score = float(row[_SCORE])
            if score < self.score_threshold:
                continue
            x, y, bw, bh = (float(v) for v in row[:4])
            x1, y1 = max(0.0, x), max(0.0, y)
            x2, y2 = min(float(w), x + bw), min(float(h), y + bh)
            if (x2 - x1) < self.min_width_px:
                continue
            if self.roi and not self._in_roi((x1 + x2) / 2 / w, (y1 + y2) / 2 / h):
                continue
            yaw = self._yaw_deviation(row)
            angle = self._angle_of((x1 + x2) / 2, (y1 + y2) / 2, w, h)
            in_range = self.max_angle_deg <= 0 or angle <= self.max_angle_deg
            out.append(
                FaceInfo(
                    box=Box(
                        x1, y1, x2, y2, score,
                        frontal=(abs(yaw) <= self.max_yaw_dev) and in_range,
                        yaw_dev=yaw,
                        angle_deg=angle,
                    ),
                    score=score,
                    yaw_dev=yaw,
                    frontal=(abs(yaw) <= self.max_yaw_dev) and in_range,
                    landmarks=np.array(
                        [
                            [row[_EYE_RIGHT.start], row[_EYE_RIGHT.start + 1]],
                            [row[_EYE_LEFT.start], row[_EYE_LEFT.start + 1]],
                            [row[_NOSE.start], row[_NOSE.start + 1]],
                            [row[_MOUTH_RIGHT.start], row[_MOUTH_RIGHT.start + 1]],
                            [row[_MOUTH_LEFT.start], row[_MOUTH_LEFT.start + 1]],
                        ],
                        dtype=np.float32,
                    ),
                    angle_deg=angle,
                    raw=np.asarray(row, dtype=np.float32).copy(),
                )
            )
        return out

    # -- internals ---------------------------------------------------------
    def _tan_h(self) -> float:
        return math.tan(math.radians(self.hfov_deg) / 2)

    def _angle_of(self, cx: float, cy: float, width: int, height: int) -> float:
        """Degrees between the face centre and the optical axis of the camera."""
        half = self._tan_h()
        nx = (cx / width) * 2.0 - 1.0
        ny = (cy / height) * 2.0 - 1.0
        ax = math.degrees(math.atan(nx * half))
        ay = math.degrees(math.atan(ny * half * height / width))
        return math.hypot(ax, ay)

    def x_for_angle(self, angle_deg: float, width: int) -> int:
        """Inverse of :meth:`_angle_of` on the horizontal axis (for the preview)."""
        nx = math.tan(math.radians(angle_deg)) / self._tan_h()
        return int(round((nx + 1.0) / 2.0 * width))

    def range_ellipse(
        self, width: int, height: int, angle_deg: float | None = None
    ) -> tuple[int, int, int, int]:
        """Ellipse (cx, cy, ax, ay) inside which a face counts.

        The limit is a cone: ``angle_x^2 + angle_y^2 <= limit^2``. Mapped back to
        pixels that is an ellipse, because the vertical field of view is smaller
        than the horizontal one.
        """
        limit = self.max_angle_deg if angle_deg is None else angle_deg
        half = self._tan_h()
        t = math.tan(math.radians(limit))
        nx = t / half
        ny = t / (half * height / width)
        cx, cy = width // 2, height // 2
        return cx, cy, max(1, int(nx * width / 2)), max(1, int(ny * height / 2))

    def _ensure_detector(self, width: int, height: int) -> cv2.FaceDetectorYN:
        if self._det is None:
            self._det = cv2.FaceDetectorYN_create(
                str(self.model_path), "", (width, height),
                self.score_threshold, 0.3, 500,
            )
            self._size = (width, height)
            log.info("人脸模型已加载: %s", self.model_path.name)
        elif self._size != (width, height):
            self._det.setInputSize((width, height))
            self._size = (width, height)
        return self._det

    @staticmethod
    def _yaw_deviation(row: np.ndarray) -> float:
        """0 = nose centred between the eyes (looking straight at the lens).

        Positive/negative = head turned to one side. Normalised by eye distance
        so it does not depend on how close the face is.
        """
        rx, ry = float(row[_EYE_RIGHT.start]), float(row[_EYE_RIGHT.start + 1])
        lx, ly = float(row[_EYE_LEFT.start]), float(row[_EYE_LEFT.start + 1])
        nx, ny = float(row[_NOSE.start]), float(row[_NOSE.start + 1])
        eye_dist = abs(lx - rx)
        if eye_dist < 2.0:
            return 9.0
        mid_x = (rx + lx) / 2
        mid_y = (ry + ly) / 2
        yaw = (nx - mid_x) / eye_dist
        if ny < mid_y:  # nose above the eyes is not a plausible face
            return 9.0
        return yaw

    def _in_roi(self, cx: float, cy: float) -> bool:
        rx1, ry1, rx2, ry2 = self.roi  # type: ignore[misc]
        return rx1 <= cx <= rx2 and ry1 <= cy <= ry2
