"""Estimate the viewer's distance from the width of their face.

A human face is roughly 14-16 cm wide, so the pixel width of the detected box is
inversely proportional to the distance to the camera. One calibration shot at a
known distance is enough:

    distance = baseline_m * baseline_px / face_width_px

Everything is stored in ``runtime/distance.json`` (two numbers, no photo).
"""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path

from .storage import write_json

log = logging.getLogger(__name__)


class DistanceTracker:
    """Face-width based distance estimate with one-shot calibration."""

    def __init__(self, path: Path | None = None, baseline_m: float = 0.7) -> None:
        self.path = path
        self.baseline_m = float(baseline_m) if self._valid_meters(baseline_m) else 0.7
        self.error = ""
        self.baseline_px: float | None = None
        self._load()

    # -- calibration -------------------------------------------------------
    @property
    def calibrated(self) -> bool:
        return self.baseline_px is not None

    def calibrate(self, face_px: float, meters: float | None = None) -> bool:
        """Remember that a face of ``face_px`` pixels sits at ``meters``."""
        meters = self.baseline_m if meters is None else meters
        if not self._valid_width(face_px) or not self._valid_meters(meters):
            self.error = "标定值无效，请重新标定"
            return False
        if self.path is not None:
            try:
                write_json(self.path, {"baseline_px": face_px, "baseline_m": meters})
            except OSError:
                self.error = "标定未保存，请检查文件权限后重试"
                log.warning(self.error)
                return False
        self.baseline_px, self.baseline_m = float(face_px), float(meters)
        self.error = ""
        log.info("距离标定完成: 脸宽 %.0f px = %.2f 米", self.baseline_px, self.baseline_m)
        return True

    def clear(self) -> None:
        if self.path is not None:
            self.path.unlink(missing_ok=True)
        self.baseline_px = None
        self.error = ""

    # -- estimation --------------------------------------------------------
    def estimate(self, face_px: float | None) -> float | None:
        if self.baseline_px is None or not self._valid_width(face_px):
            return None
        return self.baseline_m * self.baseline_px / face_px

    # -- persistence -------------------------------------------------------
    @staticmethod
    def _valid_width(px) -> bool:
        return type(px) in (int, float) and 1 < px <= 65535 and math.isfinite(px)

    @staticmethod
    def _valid_meters(meters) -> bool:
        return type(meters) in (int, float) and 0.2 <= meters <= 3.0

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict) or not self._valid_width(data.get("baseline_px"))
                    or not self._valid_meters(data.get("baseline_m"))):
                raise ValueError("invalid calibration")
            self.baseline_px, self.baseline_m = float(data["baseline_px"]), float(data["baseline_m"])
        except FileNotFoundError:
            return
        except (OSError, ValueError, RecursionError):
            self.error = "无法读取标定数据，请重新标定"
            log.warning(self.error)
