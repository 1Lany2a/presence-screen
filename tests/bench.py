"""Attribute CPU cost: camera grab, YOLO person model, YuNet face model.

    .venv\\Scripts\\python.exe tests\\bench.py [camera|person|face|all] [seconds]
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen.detector import PersonDetector  # noqa: E402


def cpu_delta(c0: float, t0: float) -> float:
    """Percent of one core used since the markers."""
    return (time.process_time() - c0) / max(1e-9, time.time() - t0) * 100


def bench_camera(seconds: float) -> None:
    cap = cv2.VideoCapture(0, cv2.CAP_MSMF)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_FPS, 5)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    for _ in range(10):
        ok, _ = cap.read()
        if ok:
            break
        time.sleep(0.1)
    frames = 0
    c0, t0 = time.process_time(), time.time()
    while time.time() - t0 < seconds:
        cap.read()
        frames += 1
        time.sleep(0.2)
    used = cpu_delta(c0, t0)
    cap.release()
    print(f"camera  : {used:6.1f}% of one core   ({frames / seconds:.1f} fps)")


def load_frame() -> np.ndarray:
    """Grab a frame from the camera, or reuse tests/sample_frame.jpg if present."""
    sample = ROOT / "tests" / "sample_frame.jpg"
    if sample.exists():
        frame = cv2.imread(str(sample))
        if frame is not None:
            return frame
    cap = cv2.VideoCapture(0, cv2.CAP_MSMF)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    for _ in range(30):
        ok, frame = cap.read()
        if ok:
            cap.release()
            return frame
        time.sleep(0.1)
    cap.release()
    raise SystemExit("取不到画面")


def bench_person(seconds: float) -> None:
    detector = PersonDetector(ROOT / "models" / "yolo26n.onnx")
    frame = load_frame()
    detector.detect(frame)  # warmup
    runs = 0
    c0, t0 = time.process_time(), time.time()
    while time.time() - t0 < seconds:
        detector.detect(frame)
        runs += 1
    used = cpu_delta(c0, t0)
    print(
        f"person  : {used:6.1f}% of one core while looping, "
        f"{runs / (time.time() - t0):.1f} inf/s"
    )


def bench_face(seconds: float) -> None:
    path = str(ROOT / "models" / "face_detection_yunet_2023mar.onnx")
    frame = load_frame()
    h, w = frame.shape[:2]
    det = cv2.FaceDetectorYN_create(path, "", (w, h), 0.6, 0.3, 500)
    det.detect(frame)
    runs = 0
    c0, t0 = time.process_time(), time.time()
    while time.time() - t0 < seconds:
        det.detect(frame)
        runs += 1
    used = cpu_delta(c0, t0)
    print(
        f"face    : {used:6.1f}% of one core while looping, "
        f"{runs / (time.time() - t0):.1f} inf/s"
    )


def main() -> int:
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0
    if what in ("camera", "all"):
        bench_camera(seconds)
    if what in ("person", "all"):
        bench_person(seconds)
    if what in ("face", "all"):
        bench_face(seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
