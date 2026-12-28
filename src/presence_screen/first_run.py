"""First-run helper: fetch the missing models behind a small progress window.

This runs before the camera is opened, so it must work in a ``pythonw.exe``
process where there is no console: everything the user needs to see is a Tk
window. It never blocks the app forever -- cancel and a failed download both end
up in a message box that says where to put the file by hand.

Tk is not thread safe, so the worker thread never touches widgets: it pushes
progress into a queue and the Tk loop applies it.
"""

from __future__ import annotations

from .i18n import tr, ENGLISH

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
            # Keep starting if recognition is unavailable: manual wake still works.
            optional.append(models_mod.FACE_RECOGNISER)
    return required, optional


class _ProgressWindow:
    """First-use model download, shown before the tray process starts."""

    def __init__(self, title: str, theme=None) -> None:
        import tkinter as tk
        from .visual import Button, Surface, Theme

        self.cancelled = threading.Event()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(tr(title))
        self.ui = Theme(self.root, 504, 224, theme)
        panel = self.panel = Surface(self.root, self.ui, 16, 16, 472, 192, "page")
        panel.panel()
        panel.label(18, 24, "准备本地人脸模型", "heading", bold=True)
        self.amount = panel.label(454, 24, "", anchor="e")
        self.label = panel.label(18, 76, "准备下载…", 13, width=436)
        panel.box(18, 101, 436, 6, "well", 3)
        self.bar = panel.rule(18, 101, 0, "signal", 6)
        panel.label(18, 150, "下载完成后，所有检测均在本机进行", "caption", "muted")
        self.cancel = Button(panel, 366, 134, 88, "取消", self._cancel)
        self.root.protocol("WM_DELETE_WINDOW", self._cancel)
        self.root.deiconify()
        self.ui.chrome(self.root)
        self.root.lift()

    def _cancel(self) -> None:
        self.cancelled.set()
        self.cancel.change(enabled=False)
        self.panel.update_text(self.label, "正在取消…")

    def set(self, text: str, done: int = 0, total: int = 0) -> None:
        if self.cancelled.is_set():
            return
        self.panel.update_text(self.label, text)
        ratio = min(1, done / total) if total > 0 else 0
        self.panel.update_text(self.amount, f"{ratio:.0%}")
        self.panel.coords(self.bar, *map(self.ui.px, (18, 101, 18 + 436 * ratio, 107)))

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
                    name = "人脸检测模型" if m == models_mod.FACE_DETECTOR else "本人识别模型"
                    text = (
                        f"正在下载{name}（{done / 1048576:.1f} / "
                        f"{m.size / 1048576:.1f} MB）"
                        + (f"  第 {a} 次尝试" if a > 1 else "")
                    )
                    if ENGLISH:
                        kind = "detector" if m == models_mod.FACE_DETECTOR else "recognizer"
                        text = f"Downloading {kind} ({done / 1048576:.1f} / {m.size / 1048576:.1f} MB) · Try {a}"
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

    window = _ProgressWindow("人走屏灭 · 首次运行", cfg.get("app", {}).get("theme"))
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
        if not finished:
            window.root.after(80, poll)
        else:
            window.close()

    window.root.after(80, poll)
    window.root.mainloop()

    if not failures:
        return True

    detail = "\n\n".join(
        (f"Save to {models_dir / model.name}\n{model.url}" if ENGLISH else
         f"{model.name}\n{models_mod.manual_hint(models_dir, model)}")
        for model, _fatal, _msg in failures
    )
    if any(fatal for _model, fatal, _msg in failures):
        messagebox.showerror(
            tr("模型下载失败"),
            "Cannot start without the detector. Retry online or download it manually:\n\n" + detail if ENGLISH else
            "没能自动下载人脸检测模型，程序无法启动。\n"
            "联网后重试，或按下面的地址手动下载：\n\n" + detail,
        )
        return False
    messagebox.showwarning(
        tr("人脸识别模型没下载成功"),
        "Use keyboard or mouse to restore. Restart online to retry or download manually:\n\n" + detail if ENGLISH else
        "人脸识别暂时不可用。已启用「只认我本人」的用户可用键鼠恢复屏幕。\n"
        "联网后重启程序会自动重试，也可以手动放置文件：\n\n" + detail,
    )
    return True
