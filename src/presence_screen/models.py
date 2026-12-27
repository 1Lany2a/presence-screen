"""The ONNX models the app needs, and how to get them on first run.

The models are **not** shipped with the repository or the installer: together
they are 39 MB, they belong to their own projects, and a clone should stay
small. Instead the first start downloads them into ``<data>/models``.

Both the size and the SHA-256 come from the upstream Git-LFS pointer, so a
truncated, redirected or tampered download is rejected instead of loaded into
OpenCV. No certificate in the chain is trusted blindly for the model itself.

* YuNet -- ``opencv_zoo/models/face_detection_yunet``      (MIT)
* SFace -- ``opencv_zoo/models/face_recognition_sface``   (Apache-2.0)

Person detection (YOLO) is deliberately *not* downloaded automatically: those
weights are AGPL-3.0, so the project ships the code path but leaves the file to
the user. See ``README.md``.
"""

from __future__ import annotations

import hashlib
import logging
from functools import lru_cache
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .paths import MODELS_DIR

log = logging.getLogger(__name__)

_RAW = (
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
)


@dataclass(frozen=True)
class Model:
    name: str
    url: str
    size: int
    sha256: str

    @property
    def megabytes(self) -> float:
        return self.size / (1024 * 1024)


FACE_DETECTOR = Model(
    name="face_detection_yunet_2023mar.onnx",
    url=_RAW + "face_detection_yunet/face_detection_yunet_2023mar.onnx",
    size=232589,
    sha256="8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
)

FACE_RECOGNISER = Model(
    name="face_recognition_sface_2021dec.onnx",
    url=_RAW + "face_recognition_sface/face_recognition_sface_2021dec.onnx",
    size=38696353,
    sha256="0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
)

#: YouTube-free, always needed for the default face mode.
DEFAULT_MODELS = (FACE_DETECTOR, FACE_RECOGNISER)


class DownloadError(RuntimeError):
    """The model could not be fetched or did not match its checksum."""


def missing(models_dir: Path, wanted=DEFAULT_MODELS) -> list[Model]:
    """Return missing or corrupt models, including same-size corruption."""
    out: list[Model] = []
    for model in wanted:
        path = models_dir / model.name
        try:
            stat = path.stat()
            if stat.st_size == model.size and _verified(path, model, stat.st_mtime_ns, stat.st_ino):
                continue
        except OSError:
            pass
        out.append(model)
    return out


@lru_cache(maxsize=4)
def _verified(path: Path, model: Model, mtime_ns: int, inode: int) -> bool:
    """Reuse the startup check when constructing the recognizer in this process."""
    return sha256_of(path) == model.sha256


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(
    model: Model,
    models_dir: Path,
    progress: Callable[[int, int], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> Path:
    """Fetch one model into ``models_dir`` and verify it.

    The file is written as ``.part`` and only renamed once the hash matches, so
    an interrupted download never looks like a usable model.
    """
    models_dir.mkdir(parents=True, exist_ok=True)
    target = models_dir / model.name
    part = target.with_suffix(target.suffix + ".part")

    log.info("下载模型 %s（%.1f MB）", model.name, model.megabytes)
    request = urllib.request.Request(
        model.url, headers={"User-Agent": "presence-screen/model-fetch"}
    )
    done = 0
    try:
        if cancelled and cancelled():
            raise DownloadError("已取消")
        with urllib.request.urlopen(request, timeout=30) as response, part.open("wb") as out:
            total = int(response.headers.get("Content-Length") or model.size)
            while True:
                if cancelled is not None and cancelled():
                    raise DownloadError("已取消")
                block = response.read(1 << 16)
                if not block:
                    break
                if done + len(block) > model.size:
                    raise DownloadError(f"{model.name}: 超出模型大小")
                out.write(block)
                done += len(block)
                if progress is not None:
                    progress(done, total)
        if done != model.size:
            raise DownloadError(f"{model.name}: 大小不符（拿到 {done} 字节，应为 {model.size}）")
        if sha256_of(part) != model.sha256:
            raise DownloadError(f"{model.name}: 校验和不符")
        if cancelled and cancelled():
            raise DownloadError("已取消")
        part.replace(target)
    except (OSError, ValueError) as exc:
        raise DownloadError(f"{model.name}: {exc}") from exc
    finally:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            log.warning("无法清理模型临时文件 %s", part.name)
    log.info("模型已就绪: %s", target)
    return target


def manual_hint(models_dir: Path, model: Model) -> str:
    return (
        f"请手动下载后放到：\n{models_dir / model.name}\n\n"
        f"下载地址：\n{model.url}"
    )
