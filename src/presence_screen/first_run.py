"""First-run helper: fetch the missing models behind a small progress window.

This runs before the camera is opened, so it must work in a ``pythonw.exe``
process where there is no console: everything the user needs to see is a Tk
window. It never blocks the app forever -- cancel and a failed download both end
up in a message box that says where to put the file by hand.

Tk is not thread safe, so the worker thread never touches widgets: it pushes
progress into a queue and the Tk loop applies it.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path

from . import models as models_mod
from .paths import MODELS_DIR

log = logging.getLogger(__name__)


def _needed(cfg: dict) -> tuple[list[models_mod.Model], list[models_mod.Model]]:
    """(required, optional) models for this configuration."""
    det_cfg = cfg.get("detector", {}) or {}
    mode = str(det_cfg.get("mode", "face")).lower()
    rec_cfg = cfg.get("recognition", {}) or {}
    required: list[models_mod.Model] = []
    optional: list[models_mod.Model] = []
    if mode == "face":
        required.append(models_mod.FACE_DETECTOR)
        if rec_cfg.get("model"):
            # recognition is optional: without it "only my face wakes the
            # screen" silently degrades, so a failed download must not stop
            # the app from starting
            optional.append(models_mod.FACE_RECOGNISER)
    return required, optional


class _ProgressWindow:
    """Minimal Tk window with a bar and a cancel button."""

    def __init__(self, title: str) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.cancelled = threading.Event()
        self.root = tk.Tk()
        self.root.title(title)
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.label = tk.StringVar(value="准备下载…")
        ttk.Label(
            self.root, textvariable=self.label, font=("Microsoft YaHei UI", 10)
        ).pack(padx=18, pady=(16, 8), anchor="w")
        self.bar = ttk.Progressbar(self.root, length=380, mode="determinate")
        self.bar.pack(padx=18, pady=(0, 10))
        ttk.Button(self.root, text="取消", command=self._cancel).pack(
            padx=18, pady=(0, 14), anchor="e"
        )
        self.root.protocol("WM_DELETE_WINDOW", self._cancel)
        self.root.update_idletasks()
        width, height = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        x = (self.root.winfo_screenwidth() - width) // 2
        y = (self.root.winfo_screenheight() - height) // 3
        self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _cancel(self) -> None:
        self.cancelled.set()
        self.label.set("正在取消…")

    def set(self, text: str, done: int = 0, total: int = 0) -> None:
        self.label.set(text)
        if total > 0:
            self.bar.configure(maximum=total, value=min(done, total))

    def close(self) -> None:
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001 - already gone
            pass


def _run_downloads(
    todo: list[tuple[models_mod.Model, bool]],
    models_dir: Path,
    window: _ProgressWindow,
    messages: queue.Queue,
) -> None:
    """Worker thread: download in order, report through the queue."""
    try:
        for model, fatal in todo:
            last_update = 0.0
            for attempt in range(1, 4):
                def progress(done: int, total: int, m=model, a=attempt) -> None:
                    nonlocal last_update
                    now = time.monotonic()
                    if now - last_update < 0.08:
                        return
                    last_update = now
                    text = (
                        f"正在下载 {m.name}（{done / 1048576:.1f} / "
                        f"{m.size / 1048576:.1f} MB）"
                        + (f"  第 {a} 次尝试" if a > 1 else "")
                    )
                    messages.put(("status", (text, done, total)))

                try:
                    models_mod.download(
                        model,
                        models_dir,
                        progress=progress,
                        cancelled=window.cancelled.is_set,
                    )
                    messages.put(("ok", model.name))
                    break
                except models_mod.DownloadError as exc:
                    log.warning("下载失败（第 %d 次）: %s", attempt, exc)
                    if window.cancelled.is_set() or attempt == 3:
                        messages.put(("fail", (model, fatal, str(exc))))
                        break
    except Exception as exc:  # noqa: BLE001 - never leave the window hanging
        log.exception("模型下载异常")
        for model, fatal in todo:
            messages.put(("fail", (model, fatal, str(exc))))
    finally:
        messages.put(("done", None))


def ensure_models(
    cfg: dict,
    models_dir: Path | None = None,
    allow_download: bool = True,
) -> bool:
    """Make sure the models this configuration needs exist.

    Returns False only when a *required* model is missing and could not be
    fetched -- the caller should then exit instead of starting a camera it
    cannot use.
    """
    from tkinter import messagebox

    models_dir = models_dir or MODELS_DIR
    required, optional = _needed(cfg)
    todo = [
        (model, model in required)
        for model in models_mod.missing(models_dir, required + optional)
    ]
    if not todo:
        return True

    log.info("缺少模型: %s", "、".join(model.name for model, _ in todo))
    if not allow_download:
        for model, fatal in todo:
            log.warning("缺少 %s（已禁用自动下载）", model.name)
        return all(not fatal for _, fatal in todo)

    window = _ProgressWindow("人走屏灭 · 首次运行")
    messages: queue.Queue = queue.Queue()
    worker = threading.Thread(
        target=_run_downloads, args=(todo, models_dir, window, messages), daemon=True
    )
    worker.start()

    failures: list[tuple[models_mod.Model, bool, str]] = []

    def poll() -> None:
        finished = False
        while True:
            try:
                kind, payload = messages.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                window.set(*payload)
            elif kind == "fail":
                failures.append(payload)
            elif kind == "done":
                finished = True
        if worker.is_alive() or not finished:
            window.root.after(80, poll)
        else:
            window.close()

    window.root.after(80, poll)
    window.root.mainloop()

    if not failures:
        return True

    detail = "\n\n".join(
        f"{model.name}\n{models_mod.manual_hint(models_dir, model)}"
        for model, _fatal, _msg in failures
    )
    if any(fatal for _model, fatal, _msg in failures):
        messagebox.showerror(
            "模型下载失败",
            "没能自动下载人脸检测模型，程序无法启动。\n"
            "联网后重试，或按下面的地址手动下载：\n\n" + detail,
        )
        return False
    messagebox.showwarning(
        "人脸识别模型没下载成功",
        "「只认我本人」暂时不可用，其余功能正常。\n"
        "联网后重启程序会自动重试，也可以手动放置文件：\n\n" + detail,
    )
    return True
