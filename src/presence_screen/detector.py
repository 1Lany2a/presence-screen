"""Person detection on top of an exported YOLO ONNX model."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

PERSON_CLASS_ID = 0


@dataclass
class Box:
    x1: float
    y1: float
    x2: float
    y2: float
    score: float
    frontal: bool = True  # face mode: is the head turned towards the camera
    yaw_dev: float = 0.0
    angle_deg: float = 0.0  # face mode: degrees off the optical axis

    def as_ints(self) -> tuple[int, int, int, int]:
        return int(self.x1), int(self.y1), int(self.x2), int(self.y2)


@dataclass
class Detection:
    present: bool
    boxes: list[Box] = field(default_factory=list)
    best_score: float = 0.0


def _letterbox(
    image: np.ndarray, size: int, color: tuple[int, int, int] = (114, 114, 114)
) -> tuple[np.ndarray, float, int, int]:
    h, w = image.shape[:2]
    scale = min(size / h, size / w)
    new_w, new_h = int(round(w * scale)), int(round(h * scale))
    resized = image
    if (w, h) != (new_w, new_h):
        resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    pad_w = (size - new_w) / 2
    pad_h = (size - new_h) / 2
    top, bottom = int(round(pad_h - 0.1)), int(round(pad_h + 0.1))
    left, right = int(round(pad_w - 0.1)), int(round(pad_w + 0.1))
    padded = cv2.copyMakeBorder(
        resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=color
    )
    return padded, scale, left, top


class PersonDetector:
    """Runs the ONNX graph and answers "is a person in this frame?"."""

    def __init__(
        self,
        model_path: Path,
        confidence: float = 0.35,
        imgsz: int = 640,
        person_class: int = PERSON_CLASS_ID,
        roi: list[float] | None = None,
        min_area_ratio: float = 0.0,
    ) -> None:
        if not model_path.exists():
            raise SystemExit(f"模型文件不存在: {model_path}")
        import onnxruntime as ort

        options = ort.SessionOptions()
        # One thread + no spin-wait: a nano model at 1 Hz does not benefit from
        # parallel kernels, and the default thread pool spins *between* runs,
        # which burned ~130% of a core while idle (measured on this machine).
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        options.add_session_config_entry("session.inter_op.allow_spinning", "0")
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(
            str(model_path), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self.input_name = self.session.get_inputs()[0].name
        self.confidence = float(confidence)
        self.imgsz = int(imgsz)
        self.person_class = int(person_class)
        self.roi = roi
        self.min_area_ratio = float(min_area_ratio)
        out_shape = self.session.get_outputs()[0].shape
        self._end2end = len(out_shape) == 3 and out_shape[-1] == 6
        log.info(
            "模型已加载: %s (输出 %s%s)",
            model_path.name,
            out_shape,
            ", end2end" if self._end2end else "",
        )

    # -- public ------------------------------------------------------------
    def detect(self, frame: np.ndarray) -> Detection:
        if frame is None or frame.size == 0:
            return Detection(False)
        h, w = frame.shape[:2]
        blob, scale, pad_x, pad_y = _letterbox(frame, self.imgsz)
        tensor = blob[:, :, ::-1].astype(np.float32) / 255.0  # BGR -> RGB
        tensor = np.ascontiguousarray(tensor.transpose(2, 0, 1)[None])

        raw = self.session.run(None, {self.input_name: tensor})[0]
        boxes = self._postprocess(raw, scale, pad_x, pad_y, w, h)
        present = bool(boxes)
        return Detection(present, boxes, max((b.score for b in boxes), default=0.0))

    # -- internals ---------------------------------------------------------
    def _postprocess(
        self,
        raw: np.ndarray,
        scale: float,
        pad_x: int,
        pad_y: int,
        frame_w: int,
        frame_h: int,
    ) -> list[Box]:
        arr = np.asarray(raw)
        if arr.ndim == 3:
            arr = arr[0]

        if self._end2end or (arr.ndim == 2 and arr.shape[1] == 6):
            return self._parse_end2end(arr, scale, pad_x, pad_y, frame_w, frame_h)

        # Classic YOLO head: (4 + classes, anchors) -> (anchors, 4 + classes)
        if arr.shape[0] < arr.shape[1]:
            arr = arr.T
        cls_scores = arr[:, 4 + self.person_class]
        keep = cls_scores > self.confidence
        if not np.any(keep):
            return []
        pred = arr[keep]
        scores = pred[:, 4 + self.person_class]
        cx, cy, bw, bh = pred[:, 0], pred[:, 1], pred[:, 2], pred[:, 3]
        x1 = (cx - bw / 2 - pad_x) / scale
        y1 = (cy - bh / 2 - pad_y) / scale
        x2 = (cx + bw / 2 - pad_x) / scale
        y2 = (cy + bh / 2 - pad_y) / scale
        return self._finish(x1, y1, x2, y2, scores, frame_w, frame_h)

    def _parse_end2end(
        self,
        arr: np.ndarray,
        scale: float,
        pad_x: int,
        pad_y: int,
        frame_w: int,
        frame_h: int,
    ) -> list[Box]:
        # rows: x1, y1, x2, y2, score, class
        keep = (arr[:, 5].astype(int) == self.person_class) & (arr[:, 4] > self.confidence)
        if not np.any(keep):
            return []
        rows = arr[keep]
        x1 = (rows[:, 0] - pad_x) / scale
        y1 = (rows[:, 1] - pad_y) / scale
        x2 = (rows[:, 2] - pad_x) / scale
        y2 = (rows[:, 3] - pad_y) / scale
        return self._finish(x1, y1, x2, y2, rows[:, 4], frame_w, frame_h)

    def _finish(
        self,
        x1: np.ndarray,
        y1: np.ndarray,
        x2: np.ndarray,
        y2: np.ndarray,
        scores: np.ndarray,
        frame_w: int,
        frame_h: int,
    ) -> list[Box]:
        x1 = np.clip(x1, 0, frame_w)
        y1 = np.clip(y1, 0, frame_h)
        x2 = np.clip(x2, 0, frame_w)
        y2 = np.clip(y2, 0, frame_h)
        widths = np.clip(x2 - x1, 0, None)
        heights = np.clip(y2 - y1, 0, None)
        areas = widths * heights
        ratio = areas / float(frame_w * frame_h)

        keep = ratio >= self.min_area_ratio
        if self.roi:
            rx1, ry1, rx2, ry2 = self.roi
            cx = (x1 + x2) / 2 / frame_w
            cy = (y1 + y2) / 2 / frame_h
            keep &= (cx >= rx1) & (cx <= rx2) & (cy >= ry1) & (cy <= ry2)
        if not np.any(keep):
            return []

        boxes = np.stack([x1[keep], y1[keep], widths[keep], heights[keep]], axis=1)
        scores = scores[keep]
        idx = cv2.dnn.NMSBoxes(
            boxes.tolist(), scores.tolist(), self.confidence, 0.45
        )
        if idx is None or len(idx) == 0:
            return []
        result: list[Box] = []
        for i in np.asarray(idx).flatten():
            bx, by, bw, bh = boxes[i]
            result.append(Box(bx, by, bx + bw, by + bh, float(scores[i])))
        return result
