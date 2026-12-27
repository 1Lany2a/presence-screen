"""Entry point for the presence-screen tray application."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import cv2

# Allow "python src\main.py" without installing the package.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from presence_screen import screen  # noqa: E402
from presence_screen.blur import BlurOverlay, enable_dpi_awareness  # noqa: E402
from presence_screen.camera import CameraCapture  # noqa: E402
from presence_screen.config import load_config, save_config, write_default_config  # noqa: E402
from presence_screen.controller import PresenceController  # noqa: E402
from presence_screen.detector import PersonDetector  # noqa: E402
from presence_screen.logger import setup_logging  # noqa: E402
from presence_screen.paths import DATA_DIR, RUNTIME_DIR, ensure_data_dir  # noqa: E402

log = logging.getLogger("presence_screen")



def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="人走屏灭：无人时自动关闭显示器")
    parser.add_argument(
        "--config", default=None, help="配置文件路径（默认 <项目根>/config.json）"
    )
    parser.add_argument(
        "--preview", action="store_true", help="显示摄像头画面与检测框（不显示托盘，不关屏）"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只记录判断结果，不真的关屏"
    )
    parser.add_argument("--no-tray", action="store_true", help="无托盘，控制台运行")
    parser.add_argument("--settings", action="store_true", help="启动后直接打开设置窗口")
    parser.add_argument("--verbose", action="store_true", help="输出 DEBUG 日志")
    parser.add_argument(
        "--skip-download",
        action="store_true",
        help="不自动下载模型（离线或已手动放好模型时用）",
    )
    return parser.parse_args(argv)


_mutex_handle: int | None = None


def acquire_single_instance() -> bool:
    """Take the per-session mutex; keep the handle alive for the whole run.

    If the handle is dropped, Windows destroys the mutex and a second instance
    happily starts -- which means two controllers fighting over the same screen.
    """
    global _mutex_handle
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    _mutex_handle = kernel32.CreateMutexW(
        None, False, "Local\\presence_screen_single_instance"
    )
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def watch_open_settings(settings) -> None:  # noqa: ANN001
    """Launcher drops a flag file when the app is already running."""
    flag = RUNTIME_DIR / "open_settings.flag"
    while True:
        try:
            if flag.exists():
                flag.unlink()
                settings.open()
        except OSError:
            pass
        time.sleep(1.0)


def build(cfg: dict, args: argparse.Namespace):
    cam_cfg = cfg["camera"]
    camera = CameraCapture(
        index=int(cam_cfg["index"]),
        backend=str(cam_cfg["backend"]),
        width=int(cam_cfg["width"]),
        height=int(cam_cfg["height"]),
        fps=15 if args.preview else int(cam_cfg["fps"]),
        reopen_delay=float(cam_cfg["reopen_delay_sec"]),
    )
    det_cfg = cfg["detector"]
    mode = str(det_cfg.get("mode", "face")).lower()
    roi = cfg["behavior"].get("roi")
    if mode == "face":
        from presence_screen.face import FaceDetector

        face_cfg = det_cfg.get("face", {})
        detector = FaceDetector(
            model_path=(DATA_DIR / face_cfg.get("model", "models/face_detection_yunet_2023mar.onnx")).resolve(),
            score_threshold=float(face_cfg.get("score", 0.6)),
            max_yaw_dev=float(face_cfg.get("max_yaw_dev", 0.35)),
            min_width_px=int(face_cfg.get("min_width_px", 48)),
            roi=roi,
            max_angle_deg=float(face_cfg.get("max_angle_deg", 0.0)),
            hfov_deg=float(cfg["camera"].get("hfov_deg", 65.0)),
        )
    else:
        detector = PersonDetector(
            model_path=(DATA_DIR / det_cfg["model"]).resolve(),
            confidence=float(det_cfg["confidence"]),
            imgsz=int(det_cfg["imgsz"]),
            roi=roi,
            min_area_ratio=float(det_cfg["min_box_area_ratio"]),
        )
    watcher = None
    if not args.preview and cfg["app"].get("verify_display_state", True):
        watcher = screen.DisplayWatcher()
        if not watcher.start():
            log.warning("无法获取显示状态通知，将无法确认关屏是否真的生效")
            watcher = None

    recognizer = None
    owner = None
    if mode == "face" and not args.preview:
        from presence_screen import models
        from presence_screen.recognizer import FaceRecognizer, OwnerStore

        owner = OwnerStore(RUNTIME_DIR / "owner.json")
        rec_cfg = cfg.get("recognition", {}) or {}
        rel = str(rec_cfg.get("model", "") or "")
        if rel:
            model = (DATA_DIR / rel).resolve()
            standard = models.FACE_RECOGNISER
            if model == (models.MODELS_DIR / standard.name).resolve() and models.missing(
                models.MODELS_DIR, [standard]
            ):
                log.warning("本人识别模型缺失或校验失败，本次不加载")
            elif model.is_file():
                try:
                    recognizer = FaceRecognizer(model, float(rec_cfg.get("threshold", 0.363)))
                except Exception:  # noqa: BLE001 - manual recovery remains available
                    log.warning("人脸识别初始化失败", exc_info=True)
            else:
                log.info("缺少人脸识别模型 (%s)", model.name)
        if recognizer is None and owner.enrolled and rec_cfg.get("require_owner", True):
            log.warning("已录入本人，但人脸识别不可用，请用键鼠恢复屏幕")
    return camera, detector, watcher, recognizer, owner


def run_preview(controller: PresenceController, camera: CameraCapture) -> int:
    from presence_screen.preview import PreviewWindow

    PreviewWindow(camera, controller).show_blocking()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not acquire_single_instance():
        # A second launch should simply raise the existing window, not fight it
        # for control of the screen.
        try:
            (RUNTIME_DIR / "open_settings.flag").write_text("1", encoding="utf-8")
        except OSError:
            log.debug("无法写入打开设置标记", exc_info=True)
        log.info("已有实例在运行，本次启动退出")
        return 0
    ensure_data_dir()
    runtime_dir = RUNTIME_DIR
    try:
        (runtime_dir / "app.pid").write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        log.debug("无法写入 pid 文件", exc_info=True)

    config_path = Path(args.config).resolve() if args.config else DATA_DIR / "config.json"
    write_default_config(config_path)
    cfg = load_config(config_path)
    if args.verbose:
        cfg["app"]["log_level"] = "DEBUG"

    enable_dpi_awareness()  # the blur overlay must line up with physical pixels
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PresenceScreen.Desktop")

    # A 640x480 inference is far too small to gain anything from OpenCV's
    # default thread pool -- it only multiplies CPU time (measured ~4x here).
    cv_threads = int(cfg["app"].get("cv_threads", 1) or 1)
    cv2.setNumThreads(max(1, cv_threads))

    log_path = setup_logging(DATA_DIR, cfg)
    log.info("=" * 60)
    log.info("人走屏灭启动 (pid=%s, 配置=%s)", os.getpid(), config_path)
    dry_run = args.dry_run or args.preview
    if dry_run:
        log.info("干跑模式：只记录判断，不会真的关屏")

    screen.lower_process_priority()
    if not dry_run and cfg["behavior"].get("prevent_system_sleep"):
        screen.keep_awake(True)
        log.info("已阻止系统休眠")

    # The ONNX models are downloaded on first use, not shipped (39 MB, and they
    # belong to their own projects). A missing face model is fatal, a missing
    # recognition model only disables "only my face wakes the screen".
    from presence_screen.first_run import ensure_models

    if not ensure_models(cfg, allow_download=not args.skip_download):
        log.error("缺少必需的人脸模型，退出")
        return 1

    camera, detector, watcher, recognizer, owner = build(cfg, args)

    overlay = None
    if not dry_run:
        blur_cfg = cfg["behavior"].get("blur", {})
        overlay = BlurOverlay(
            radius=int(blur_cfg.get("radius", 40)),
            downscale=int(blur_cfg.get("downscale", 8)),
            dim=float(blur_cfg.get("dim", 0.86)),
            hint=str(blur_cfg.get("hint", "已离开 · 动一下鼠标或按键恢复")),
            fade_in_ms=int(blur_cfg.get("fade_in_ms", 300)),
            fade_out_ms=int(blur_cfg.get("fade_out_ms", 180)),
        )
        if not overlay.start():
            log.warning("模糊遮罩初始化失败，暂不支持 blur 模式")
            overlay = None

    hud = None
    if not dry_run:
        from presence_screen.hud import WatchHud

        hud = WatchHud()
        if not hud.start():
            log.warning("提醒窗口初始化失败，多人提醒不可用")
            hud = None

    brightness = None
    if not dry_run:
        from presence_screen.brightness import Brightness

        brightness = Brightness(RUNTIME_DIR / "gamma_backup.json")
        if not brightness.start():
            brightness = None

    backlight = None
    if not dry_run and cfg["behavior"].get("blur", {}).get("dim_screen"):
        from presence_screen.backlight import Backlight

        backlight = Backlight(level=float(cfg["behavior"].get("backlight_dim_level", 0.45)))
        if not backlight.start():
            backlight = None

    distance = None
    if not args.preview:
        from presence_screen.distance import DistanceTracker

        distance = DistanceTracker(
            RUNTIME_DIR / "distance.json",
            baseline_m=float(cfg["behavior"].get("blur", {}).get("distance_baseline_m", 0.7)),
        )

    controller = PresenceController(
        cfg, camera, detector, watcher, overlay=overlay, dry_run=dry_run,
        recognizer=recognizer, owner_store=owner, hud=hud,
        brightness=brightness, backlight=backlight, distance=distance,
    )
    preview = None
    if not args.preview:
        from presence_screen.preview import PreviewWindow

        preview = PreviewWindow(camera, controller)

    tray = None
    settings = None

    def shutdown() -> None:
        controller.stop()
        if controller.is_alive():
            controller.join()
        camera.close()
        if watcher is not None:
            watcher.stop()
        if overlay is not None:
            overlay.stop()
        if hud is not None:
            hud.stop()
        if brightness is not None:
            brightness.stop()
        if backlight is not None:
            backlight.stop()
        if preview is not None:
            preview.close()
        pid_file = RUNTIME_DIR / "app.pid"
        try:
            pid_file.unlink()
        except OSError:
            pass

    quit_holder: dict = {"fn": None}
    if not args.preview and not args.no_tray:
        from presence_screen.settings import SettingsWindow
        from presence_screen.tray import Tray

        settings = SettingsWindow(
            controller,
            cfg,
            config_path,
            log_dir=str(log_path.parent),
            quit_callback=lambda: quit_holder["fn"] and quit_holder["fn"](),
            preview=preview,
        )
        if not settings.start():
            settings = None

        def persist(**changes) -> None:
            beh = cfg["behavior"]
            if "action" in changes:
                beh["action"] = str(changes["action"])
            if "absence_seconds" in changes:
                beh["absence_seconds"] = float(changes["absence_seconds"])
            if "auto_restore" in changes:
                beh["auto_restore"] = bool(changes["auto_restore"])
            if "input_guard_seconds" in changes:
                beh["input_guard_seconds"] = float(changes["input_guard_seconds"])
            if "interval_sec" in changes:
                cfg["detector"]["interval_sec"] = float(changes["interval_sec"])
            save_config(config_path, cfg)

        tray = Tray(
            controller,
            log_dir=str(log_path.parent),
            on_quit=lambda: None,
            dry_run=dry_run,
            settings=settings,
            persist=persist,
            preview=preview,
        )
        quit_holder["fn"] = tray.icon.stop
        controller.on_state = tray.update
        if settings is not None:
            threading.Thread(
                target=watch_open_settings, args=(settings,), daemon=True, name="settings-flag"
            ).start()
            if args.settings:
                settings.open()

    try:
        camera.start()
        controller.start()
        if args.preview:
            return run_preview(controller, camera)
        if tray is None:
            signal.signal(signal.SIGINT, lambda *_: controller.stop())
            while controller.is_alive():
                controller.join(0.5)
            return 0

        tray.update(controller.state, controller.detail)
        tray.run()  # blocks until the tray menu quits
        return 0
    finally:
        shutdown()
        log.info("已退出")


if __name__ == "__main__":
    sys.exit(main())
