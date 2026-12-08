"""Desktop launcher: open the control panel, never run a second monitor.

- app already running -> drop a flag file, the tray app pops its settings window
- app not running     -> start the tray app detached, which opens the settings
                         window once it is up

The installed build has no launcher process: its shortcut calls the exe with
``--settings`` and the same hand-shake happens through the same flag file.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen.paths import APP_DIR, RUNTIME_DIR, ensure_data_dir  # noqa: E402

PID_FILE = RUNTIME_DIR / "app.pid"
FLAG = RUNTIME_DIR / "open_settings.flag"

STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def running_pid() -> int | None:
    """Return the pid of the running tray app, if any."""
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    code = ctypes.c_ulong()
    ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel32.CloseHandle(handle)
    return pid if ok and code.value == STILL_ACTIVE else None


def command() -> list[str]:
    """How to start the app in this kind of installation."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--settings"]
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pythonw = Path(sys.executable)
    return [str(pythonw), str(APP_DIR / "src" / "main.py"), "--settings"]


def main() -> int:
    ensure_data_dir()

    if running_pid() is not None:
        FLAG.write_text("1", encoding="utf-8")
        return 0

    FLAG.unlink(missing_ok=True)  # stale request from a previous session

    startupinfo = subprocess.STARTUPINFO()
    # Without this the child inherits the "show minimised" hint from a hidden
    # parent, and the Tk settings window comes up iconified.
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 1  # SW_SHOWNORMAL

    subprocess.Popen(
        command(),
        cwd=str(APP_DIR),
        startupinfo=startupinfo,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
