"""Configuration loading with sane defaults."""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

DEFAULTS: dict[str, Any] = {
    "camera": {
        "index": 0,
        "backend": "msmf",  # msmf | dshow | auto
        "width": 640,
        "height": 480,
        "fps": 5,
        "reopen_delay_sec": 3.0,
        "hfov_deg": 65.0,  # horizontal field of view, used for the angle limit
    },
    "detector": {
        "mode": "face",  # face = only a frontal face counts; person = any person
        "model": "models/yolo26n.onnx",
        "confidence": 0.35,
        "imgsz": 640,
        "interval_sec": 1.0,
        "min_box_area_ratio": 0.0,
        "face": {
            "model": "models/face_detection_yunet_2023mar.onnx",
            "score": 0.6,
            "max_yaw_dev": 0.35,
            "min_width_px": 48,
            "max_angle_deg": 25.0,  # 0 = no angle limit
        },
    },
    "behavior": {
        "action": "off",  # off = 关显示器 | blur = 屏幕模糊遮罩
        "absence_seconds": 30.0,
        "startup_grace_seconds": 15.0,
        "camera_error_grace_seconds": 8.0,
        "min_off_interval_seconds": 45.0,
        "input_guard_seconds": 5.0,
        "wake_hold_seconds": 8.0,  # after a wake-up, do not conceal for N seconds
        "roi": None,  # normalized [x1, y1, x2, y2] inside 0..1, None = whole frame
        "prevent_system_sleep": False,
        "auto_restore": True,  # a detected face turns the screen back on by itself
        "dark_threshold": 12.0,  # mean brightness below this = camera cannot see
        "dark_grace_seconds": 5.0,
        "blur": {
            "radius": 40,
            "downscale": 8,
            "dim": 0.86,
            "hint": "已离开 · 动一下鼠标或按键恢复",
            "keep_display_awake": True,
            "auto_hide_seconds": 0,
            "fade_in_ms": 300,
            "fade_out_ms": 180,
            "dim_screen": False,  # also lower the panel brightness while blurred
            "dim_level": 0.55,  # 0.15 .. 1.0 of the original brightness
            "dim_fade_ms": 600,
            "backlight_delay_seconds": 6.0,  # lower the backlight only after this delay
            "distance_baseline_m": 0.7,  # assumed distance when calibrating
            # Discrete steps: ratio of distance to the baseline -> blur + dim.
            # 0 radius = no overlay at all (clear screen). Neighbouring steps are
            # connected by a short slide, so the screen never cuts.
            "distance_steps": [
                {"ratio": 1.10, "radius": 0, "dim": 1.00},  # at the desk
                {"ratio": 1.30, "radius": 6, "dim": 0.93},  # leaning back
                {"ratio": 1.60, "radius": 13, "dim": 0.82},
                {"ratio": 2.00, "radius": 22, "dim": 0.70},
                {"ratio": 2.60, "radius": 34, "dim": 0.58},  # walking away
            ],
        },
        "off_fade_ms": 450,  # fade to dark before switching the panel off
        "backlight_dim_level": 0.45,  # backlight % while dimmed (needs WMI)
    },
    "people": {
        "multi_notice": True,  # tiny on-screen note while >1 face looks at the screen
        "notice_seconds": 1.0,  # keep noticing this long before showing it
        "hold_seconds": 2.5,  # keep it up this long after the crowd drops to 1
    },
    "recognition": {
        "model": "models/face_recognition_sface_2021dec.onnx",
        "threshold": 0.363,  # SFace cosine threshold for "same person"
        "identify_interval": 0.25,  # seconds between identity checks while concealed
        "require_owner": True,  # only the enrolled face may wake the screen
    },
    "app": {
        "log_level": "INFO",
        "log_file": "logs/app.log",
        "verify_display_state": True,
        "cv_threads": 1,  # OpenCV pool size; more threads = more CPU for the same work
    },
}


def _merge(base: dict, override: dict) -> dict:
    """Recursively merge ``override`` into a copy of ``base``."""
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path) -> dict[str, Any]:
    """Load ``path`` merged over :data:`DEFAULTS` (missing file = defaults)."""
    if not path.exists():
        log.warning("config not found at %s, using defaults", path)
        return copy.deepcopy(DEFAULTS)
    try:
        # utf-8-sig: an editor or PowerShell may add a BOM, and a BOM used to
        # turn into a silent "app does not start" (the JSON parser rejects it)
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"配置文件读取失败: {path} ({exc})") from exc
    if not isinstance(raw, dict):
        raise SystemExit(f"配置文件格式错误（顶层必须是对象）: {path}")
    return _merge(DEFAULTS, raw)


def write_default_config(path: Path) -> None:
    """Create ``path`` with the defaults if it does not exist yet."""
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    log.info("已生成默认配置: %s", path)


def save_config(path: Path, cfg: dict) -> None:
    """Write ``cfg`` to ``path`` atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    log.info("配置已保存: %s (action=%s, absence=%ss)",
             path.name, cfg["behavior"]["action"], cfg["behavior"]["absence_seconds"])
