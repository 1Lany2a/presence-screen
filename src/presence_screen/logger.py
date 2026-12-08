"""Logging setup: rotating file log plus console when one is attached."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(root: Path, cfg: dict) -> Path:
    app = cfg["app"]
    log_path = (root / app["log_file"]).resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    level = getattr(logging, str(app.get("log_level", "INFO")).upper(), logging.INFO)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)

    file_handler = RotatingFileHandler(
        log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root_logger.addHandler(file_handler)

    # pythonw.exe has no console: only add the stream handler when it exists.
    if sys.stderr is not None and sys.stderr.isatty():
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        root_logger.addHandler(stream)

    logging.getLogger("onnxruntime").setLevel(logging.WARNING)
    return log_path
