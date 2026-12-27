"""Generate the application icon (settings window / desktop shortcut)."""

from __future__ import annotations

from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "assets" / "app.ico"
sys.path.insert(0, str(ROOT / "src"))
from presence_screen.icon import draw  # noqa: E402


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    image = draw()
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    image.save(OUT, format="ICO", sizes=sizes)
    print("saved", OUT, OUT.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
