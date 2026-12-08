"""Open the in-app preview window and capture it (camera + face range cone).

    .venv\\Scripts\\python.exe tests\\preview_test.py [out.png]
"""

from __future__ import annotations

import ctypes
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen.camera import CameraCapture  # noqa: E402
from presence_screen.config import load_config  # noqa: E402
from presence_screen.controller import PresenceController  # noqa: E402
from presence_screen.face import FaceDetector  # noqa: E402
from presence_screen.preview import WINDOW_NAME, PreviewWindow  # noqa: E402


def main() -> int:
    # never write a screenshot of the desktop into the repo
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "preview_test.png"
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    from PIL import ImageGrab

    cfg = load_config(ROOT / "config.json")
    face_cfg = cfg["detector"]["face"]
    camera = CameraCapture(0, "msmf", 640, 480, 15, 3.0)
    detector = FaceDetector(
        model_path=(ROOT / face_cfg["model"]).resolve(),
        score_threshold=float(face_cfg["score"]),
        max_yaw_dev=float(face_cfg["max_yaw_dev"]),
        min_width_px=int(face_cfg["min_width_px"]),
        max_angle_deg=float(face_cfg["max_angle_deg"]),
        hfov_deg=float(cfg["camera"]["hfov_deg"]),
    )
    controller = PresenceController(cfg, camera, detector, dry_run=True)
    camera.start()
    controller.start()

    preview = PreviewWindow(camera, controller)
    preview.open()
    time.sleep(3.5)

    u = ctypes.windll.user32
    hwnd = u.FindWindowW(None, WINDOW_NAME)
    print("window:", hwnd, "visible:", bool(hwnd and u.IsWindowVisible(hwnd)))
    if hwnd:
        rect = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(rect))
        print("rect:", rect.left, rect.top, rect.right, rect.bottom)
        ImageGrab.grab(
            bbox=(rect.left - 8, rect.top - 34, rect.right + 8, rect.bottom + 8)
        ).save(out)
        print("saved", out)

    preview.close()
    time.sleep(0.5)
    print("after close, visible:", bool(u.FindWindowW(None, WINDOW_NAME)))
    controller.stop()
    camera.close()
    return 0 if hwnd else 1


if __name__ == "__main__":
    raise SystemExit(main())
