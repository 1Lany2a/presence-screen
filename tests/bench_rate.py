"""Measure the CPU cost of different detection refresh rates (no GUI windows).

    .venv\\Scripts\\python.exe tests\\bench_rate.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from presence_screen.camera import CameraCapture  # noqa: E402
from presence_screen.config import load_config  # noqa: E402
from presence_screen.controller import PresenceController  # noqa: E402
from presence_screen.face import FaceDetector  # noqa: E402


class Idle:
    """No-op detector so the measurement covers camera + loop overhead."""

    confidence = 0.6

    def detect(self, frame):  # noqa: ANN001
        from presence_screen.detector import Detection

        return Detection(False)


def main() -> int:
    cfg = load_config(ROOT / "config.json")
    face_cfg = cfg["detector"]["face"]
    camera = CameraCapture(0, "msmf", 640, 480, 5, 3.0)
    detector = FaceDetector(
        model_path=(ROOT / face_cfg["model"]).resolve(),
        score_threshold=float(face_cfg["score"]),
        max_yaw_dev=float(face_cfg["max_yaw_dev"]),
        min_width_px=int(face_cfg["min_width_px"]),
        max_angle_deg=float(face_cfg["max_angle_deg"]),
        hfov_deg=float(cfg["camera"]["hfov_deg"]),
    )
    cfg["behavior"].update(absence_seconds=999.0, startup_grace_seconds=0.1)
    controller = PresenceController(cfg, camera, detector)
    camera.start()
    controller.start()
    time.sleep(3.0)  # warm up

    for interval in (1.0, 0.5, 0.25, 0.2, 0.1):
        controller.set_interval(interval)
        time.sleep(1.0)
        c0, t0 = time.process_time(), time.time()
        time.sleep(12.0)
        cpu = (time.process_time() - c0) / (time.time() - t0) * 100
        print(f"{1/interval:4.1f} 次/秒 (每 {interval:.2f}s): {cpu:5.1f}% of one core", flush=True)

    controller.stop()
    camera.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
