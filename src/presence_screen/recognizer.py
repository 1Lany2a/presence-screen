"""Who is standing in front of the camera (SFace embeddings).

YuNet only *finds* faces; this module turns a face into a 128-number signature
and compares signatures. The enrolled owner is stored as a plain vector in
``runtime/owner.json`` -- no photo of anyone is ever written to disk.

Only the owner's face may wake the screen. Any other face simply counts as
"somebody else is looking at your screen".
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import cv2
import numpy as np

from .storage import write_json

log = logging.getLogger(__name__)

# Official SFace cosine threshold for "same person".
SAME_PERSON = 0.363


class OwnerStore:
    """The enrolled owner's face signature (128 floats, ~1 KB of JSON)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.feature: np.ndarray | None = None
        self.created: str = ""
        self.load()

    @property
    def enrolled(self) -> bool:
        return self.feature is not None

    @staticmethod
    def _validated(values) -> np.ndarray:
        feature = np.asarray(values)
        if feature.shape != (128,) or feature.dtype.kind not in "fiu":
            raise ValueError("invalid face vector")
        feature = feature.astype(np.float32)
        if not np.isfinite(feature).all() or not feature.any():
            raise ValueError("invalid face vector")
        return feature

    def load(self) -> None:
        self.load_error = False
        self.created = ""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.feature = self._validated(raw["feature"])
            self.created = str(raw.get("created", ""))
            log.info("已加载本人人脸特征（%d 维）", self.feature.size)
        except FileNotFoundError:
            self.feature = None
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
            log.warning("无法读取本人人脸特征，请重新录入")
            self.load_error = True
            self.feature = None

    def save(self, feature: np.ndarray) -> bool:
        try:
            vector = self._validated(feature)
            created = time.strftime("%Y-%m-%d %H:%M:%S")
            write_json(self.path, {"version": 1, "created": created, "feature": vector.tolist()})
        except (OSError, ValueError, TypeError, OverflowError):
            log.warning("人脸特征无效或保存失败")
            return False
        self.feature = vector
        self.load_error = False
        self.created = created
        return True

    def clear(self) -> bool:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            log.warning("无法删除人脸特征文件，保留原有录入状态")
            return False
        self.feature = None
        self.created = ""
        self.load_error = False
        return True


class FaceRecognizer:
    """Extracts and compares SFace features (OpenCV built-in, 38 MB model)."""

    def __init__(self, model_path: Path, threshold: float = SAME_PERSON) -> None:
        if not model_path.exists():
            raise SystemExit(f"人脸识别模型不存在: {model_path}")
        self.model_path = model_path
        self.threshold = float(threshold)
        self._sf: cv2.FaceRecognizerSF | None = None

    def _ensure(self) -> cv2.FaceRecognizerSF:
        if self._sf is None:
            self._sf = cv2.FaceRecognizerSF.create(str(self.model_path), "")
            log.info("人脸识别模型已加载: %s", self.model_path.name)
        return self._sf

    def feature(self, frame: np.ndarray, raw_row: np.ndarray) -> np.ndarray | None:
        """128-d signature of one YuNet detection row, or None on failure."""
        try:
            aligned = self._ensure().alignCrop(frame, raw_row)
            if aligned is None or aligned.size == 0:
                return None
            feat = np.asarray(self._ensure().feature(aligned), dtype=np.float32)
            return feat.reshape(-1)
        except Exception:  # noqa: BLE001 - a bad crop must never kill the loop
            log.debug("人脸特征提取失败", exc_info=True)
            return None

    def similarity(self, a: np.ndarray, b: np.ndarray) -> float:
        """Cosine similarity; >= ``threshold`` means the same person."""
        try:
            sf = self._ensure()
            return float(
                sf.match(
                    np.asarray(a, dtype=np.float32).reshape(1, -1),
                    np.asarray(b, dtype=np.float32).reshape(1, -1),
                    cv2.FaceRecognizerSF_FR_COSINE,
                )
            )
        except Exception:  # noqa: BLE001
            log.debug("人脸比对失败", exc_info=True)
            return 0.0

    def matches(self, feature: np.ndarray | None, owner: np.ndarray | None) -> bool:
        if feature is None or owner is None:
            return False
        return self.similarity(feature, owner) >= self.threshold
