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
from pathlib import Path

log = logging.getLogger(__name__)


class DistanceTracker:
    """Face-width based distance estimate with one-shot calibration."""

    def __init__(self, path: Path | None = None, baseline_m: float = 0.7) -> None:
        self.path = path
        self.baseline_m = float(baseline_m)
        self.baseline_px: float | None = None
        self._load()

    # -- calibration -------------------------------------------------------
    @property
    def calibrated(self) -> bool:
        return self.baseline_px is not None

    def calibrate(self, face_px: float, meters: float | None = None) -> bool:
        """Remember that a face of ``face_px`` pixels sits at ``meters``."""
        if face_px is None or float(face_px) <= 1:
            return False
        if meters is not None:
            self.baseline_m = max(0.2, min(3.0, float(meters)))
        self.baseline_px = float(face_px)
        self._save()
        log.info("距离标定完成: 脸宽 %.0f px = %.2f 米", self.baseline_px, self.baseline_m)
        return True

    def clear(self) -> None:
        self.baseline_px = None
        try:
            if self.path is not None:
                self.path.unlink()
        except OSError:
            pass

    # -- estimation --------------------------------------------------------
    def estimate(self, face_px: float | None) -> float | None:
        if self.baseline_px is None or face_px is None or face_px <= 1:
            return None
        return self.baseline_m * self.baseline_px / face_px

    # -- persistence -------------------------------------------------------
    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            px = data.get("baseline_px")
            if px:
                self.baseline_px = float(px)
                self.baseline_m = float(data.get("baseline_m", self.baseline_m))
                log.info(
                    "已加载距离标定: 脸宽 %.0f px @ %.2f 米",
                    self.baseline_px,
                    self.baseline_m,
                )
        except (OSError, ValueError, TypeError):
            log.debug("距离标定文件损坏", exc_info=True)

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {"baseline_px": self.baseline_px, "baseline_m": self.baseline_m},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError:
            log.debug("无法保存距离标定", exc_info=True)
