"""Where the program lives and where its data lives.

The installed build keeps code and data apart, because the program folder is
not a place a user should write into:

* ``APP_DIR``  -- the code (frozen: the folder that holds the .exe)
* ``DATA_DIR`` -- ``config.json``, ``models/``, ``logs/``, ``runtime/``
                  (frozen: ``%APPDATA%\\presence-screen``)

Running from a source checkout keeps everything in the project root, so the
development workflow stays exactly as before.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "presence-screen"

# PyInstaller sets ``sys.frozen`` in the packaged build.
FROZEN = bool(getattr(sys, "frozen", False))


def _app_dir() -> Path:
    if FROZEN:
        return Path(sys.executable).resolve().parent
    # src/presence_screen/paths.py -> <repo root>
    return Path(__file__).resolve().parents[2]


def _data_dir() -> Path:
    app = _app_dir()
    # Explicit override first: handy for tests and for running several copies.
    override = os.environ.get("PRESENCE_SCREEN_DATA")
    if override:
        return Path(override)
    # Portable build: a ``portable.txt`` next to the exe keeps everything
    # (config, models, logs, face template) inside the unzipped folder.
    if (app / "portable.txt").exists():
        return app / "data"
    if not FROZEN:
        return app
    roaming = os.environ.get("APPDATA")
    base = Path(roaming) if roaming else Path.home() / "AppData" / "Roaming"
    return base / APP_NAME


APP_DIR = _app_dir()
DATA_DIR = _data_dir()

CONFIG_PATH = DATA_DIR / "config.json"
MODELS_DIR = DATA_DIR / "models"
RUNTIME_DIR = DATA_DIR / "runtime"
LOG_DIR = DATA_DIR / "logs"


def ensure_data_dir() -> Path:
    """Create the data root (and the sub folders the app writes into)."""
    for path in (DATA_DIR, MODELS_DIR, RUNTIME_DIR, LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)
    return DATA_DIR
