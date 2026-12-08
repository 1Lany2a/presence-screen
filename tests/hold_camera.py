"""Hold the camera open (simulates Teams/Zoom) to test the fail-safe path.

    .venv\\Scripts\\python.exe tests\\hold_camera.py [seconds]
"""

from __future__ import annotations

import sys
import time

import cv2


def main() -> int:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 20
    cap = cv2.VideoCapture(0, cv2.CAP_MSMF)
    print("camera opened:", cap.isOpened(), flush=True)
    if not cap.isOpened():
        return 1
    end = time.time() + seconds
    while time.time() < end:
        cap.read()
        time.sleep(0.2)
    cap.release()
    print("released", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
