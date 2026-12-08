"""Manual smoke test: open the camera, grab one frame, run the detector.

Usage:
    .venv\\Scripts\\python.exe tests\\smoke.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen.camera import CameraCapture  # noqa: E402
from presence_screen.detector import PersonDetector  # noqa: E402


def main() -> int:
    model = ROOT / "models" / "yolo26n.onnx"
    detector = PersonDetector(model, confidence=0.35)
    camera = CameraCapture(index=0, backend="msmf", fps=5)
    camera.start()

    print("warming up camera…")
    frame = None
    deadline = time.time() + 10
    while time.time() < deadline:
        frame, _ = camera.latest()
        if frame is not None:
            break
        time.sleep(0.2)
    if frame is None:
        print("FAIL: no camera frame", camera.open_error)
        return 1
    print(f"frame ok: {frame.shape[1]}x{frame.shape[0]}")

    for i in range(3):
        t0 = time.perf_counter()
        result = detector.detect(frame)
        ms = (time.perf_counter() - t0) * 1000
        print(
            f"run {i}: present={result.present} boxes={len(result.boxes)} "
            f"best={result.best_score:.2f} inference={ms:.0f}ms"
        )
        time.sleep(0.2)
    camera.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
