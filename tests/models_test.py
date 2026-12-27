"""Model fetching: detection of missing files and rejection of bad downloads.

    .venv\\Scripts\\python.exe tests\\models_test.py

Runs a throwaway local HTTP server, so it needs no internet and never writes
into the project folder.
"""

from __future__ import annotations

import hashlib
import http.server
import socketserver
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from presence_screen import models  # noqa: E402

PAYLOAD = bytes(range(256)) * 40  # 10240 bytes of deterministic "model"


def serve(payload: bytes) -> tuple[str, socketserver.TCPServer]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            body = payload
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:  # silence the request log
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return f"http://127.0.0.1:{server.server_address[1]}/model.onnx", server


def main() -> int:
    ok = True
    digest = hashlib.sha256(PAYLOAD).hexdigest()

    good = models.Model("good.onnx", "", len(PAYLOAD), digest)
    bad = models.Model("bad.onnx", "", len(PAYLOAD), "0" * 64)

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)

        # 1. nothing on disk -> everything is missing
        todo = models.missing(tmpdir, [good, bad])
        print(f"empty dir      : missing={[m.name for m in todo]} -> "
              f"{'ok' if len(todo) == 2 else 'FAIL'}")
        ok &= len(todo) == 2

        # 2. a file with the correct size and digest counts as present
        (tmpdir / good.name).write_bytes(PAYLOAD)
        todo = models.missing(tmpdir, [good, bad])
        print(f"right size     : missing={[m.name for m in todo]} -> "
              f"{'ok' if [m.name for m in todo] == ['bad.onnx'] else 'FAIL'}")
        ok &= [m.name for m in todo] == ["bad.onnx"]

        # 3. wrong size -> missing again
        (tmpdir / good.name).write_bytes(b"short")
        todo = models.missing(tmpdir, [good])
        print(f"wrong size     : missing={len(todo)} -> {'ok' if len(todo) == 1 else 'FAIL'}")
        ok &= len(todo) == 1

    # 4. a good download lands with the right bytes and no .part left behind
    url, server = serve(PAYLOAD)
    try:
        fetched = models.Model("good.onnx", url, len(PAYLOAD), digest)
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            seen: list[tuple[int, int]] = []
            path = models.download(
                fetched, tmpdir, progress=lambda done, total: seen.append((done, total))
            )
            got = path.read_bytes()
            parts = list(tmpdir.glob("*.part"))
            print(f"good download  : bytes={len(got)} progress={len(seen)} "
                  f"leftover={len(parts)} -> "
                  f"{'ok' if got == PAYLOAD and seen and not parts else 'FAIL'}")
            ok &= got == PAYLOAD and bool(seen) and not parts

            # 5. a checksum mismatch must be refused and must leave no file
            forged = models.Model("bad.onnx", url, len(PAYLOAD), "0" * 64)
            try:
                models.download(forged, tmpdir)
                print("bad checksum   : accepted (FAIL)")
                ok = False
            except models.DownloadError as exc:
                leftover = (tmpdir / "bad.onnx").exists() or list(tmpdir.glob("*.part"))
                print(f"bad checksum   : refused ({str(exc)[:40]}…) leftover={bool(leftover)} -> "
                      f"{'ok' if not leftover else 'FAIL'}")
                ok &= not leftover

            # 6. cancelling stops it and leaves nothing behind
            cancel = models.Model("cancel.onnx", url, len(PAYLOAD), digest)
            try:
                models.download(cancel, tmpdir, cancelled=lambda: True)
                print("cancel         : completed anyway (FAIL)")
                ok = False
            except models.DownloadError:
                print(f"cancel         : stopped -> "
                      f"{'ok' if not (tmpdir / 'cancel.onnx').exists() else 'FAIL'}")
                ok &= not (tmpdir / "cancel.onnx").exists() and not list(tmpdir.glob("*.part"))
    finally:
        server.shutdown()
        server.server_close()

    print("RESULT:", "ok" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
