# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build: one folder, no console window, tray icon from assets/.

    .venv\\Scripts\\python.exe -m PyInstaller --noconfirm --clean packaging\\presence-screen.spec

The result is ``dist/PresenceScreen/PresenceScreen.exe``. Models are *not*
bundled -- the app downloads them into ``%APPDATA%\\presence-screen\\models`` on
first run (see ``src/presence_screen/models.py``).
"""

from pathlib import Path
import sys
import zipfile

HERE = Path(SPECPATH).resolve()  # packaging/
PROJECT = HERE.parent


def tcl_tk_datas():
    """Unpack the Tcl/Tk 9 script libraries so ``_tkinter`` can load them.

    On Windows, Tcl/Tk 9 ships ``tcl_library``/``tk_library`` inside
    ``libtcl*.zip`` / ``libtk*.zip`` and relies on zipfs, which only the stock
    interpreter knows how to mount. PyInstaller collects *nothing* for that
    layout, so the frozen app would fail on the first window. Extracting the two
    folders into ``_tcl_data`` / ``_tk_data`` is exactly what the bundled
    ``pyi_rth__tkinter`` runtime hook looks for.
    """
    tcl_root = Path(sys.base_prefix) / "tcl"
    cache = Path(workpath) / "tcltk"
    cache.mkdir(parents=True, exist_ok=True)
    out = []
    for pattern, member, dest in (
        ("libtcl*.zip", "tcl_library", "_tcl_data"),
        ("libtk*.zip", "tk_library", "_tk_data"),
    ):
        archive_path = next(iter(sorted(tcl_root.glob(pattern))), None)
        if archive_path is None:
            continue
        target = cache / dest
        if not target.exists():
            with zipfile.ZipFile(archive_path) as archive:
                archive.extractall(cache, [n for n in archive.namelist()
                                           if n.startswith(member + "/")])
            (cache / member).rename(target)
        out.append((str(target), dest))
    return out


datas = tcl_tk_datas()
datas.append((str(PROJECT / "src" / "presence_screen" / "tokens.json"), "presence_screen"))
print("tcl/tk data:", datas)

a = Analysis(
    [str(PROJECT / "src" / "main.py")],
    pathex=[str(PROJECT / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "pystray._win32",  # pystray picks its backend at runtime
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # nothing in this app touches these; dropping them saves ~100 MB
        "matplotlib",
        "scipy",
        "pandas",
        "pytest",
        "IPython",
        "notebook",
    ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PresenceScreen",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(PROJECT / "assets" / "app.ico"),
    version=str(HERE / "version_info.txt"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PresenceScreen",
)
