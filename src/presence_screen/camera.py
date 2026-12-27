"""Background camera grabber that always keeps the newest frame."""

from __future__ import annotations

import logging
import threading
import time

import cv2

log = logging.getLogger(__name__)

_BACKENDS = {
    "msmf": cv2.CAP_MSMF,
    "dshow": cv2.CAP_DSHOW,
    "auto": cv2.CAP_ANY,
}


class CameraCapture(threading.Thread):
    """Read frames in a thread so a slow read never blocks the decision loop."""

    def __init__(
        self,
        index: int = 0,
        backend: str = "msmf",
        width: int = 640,
        height: int = 480,
        fps: int = 5,
        reopen_delay: float = 3.0,
    ) -> None:
        super().__init__(name="camera", daemon=True)
        self.index = index
        self.backend = backend
        self.width = width
        self.height = height
        self.fps = fps
        self.reopen_delay = reopen_delay

        self._cap: cv2.VideoCapture | None = None
        self._lock = threading.Lock()
        self._frame = None
        self._frame_ts = 0.0
        self._stop_event = threading.Event()
        self.open_error: str | None = None
        self.fail_streak = 0
        self._opened_once = False

    # -- lifecycle ---------------------------------------------------------
    def stop(self) -> None:
        self._stop_event.set()

    def close(self) -> None:
        self.stop()
        with self._lock:
            if self._cap is not None:
                try:
                    self._cap.release()
                except Exception:  # pragma: no cover
                    pass
                self._cap = None

    # -- reading -----------------------------------------------------------
    def set_fps(self, fps: int) -> None:
        """Best effort: raise the capture rate so fast detection has frames."""
        self.fps = max(1, min(30, int(fps)))
        with self._lock:
            cap = self._cap
        if cap is not None:
            try:
                cap.set(cv2.CAP_PROP_FPS, self.fps)
            except Exception:  # pragma: no cover - driver dependent
                log.debug("设置摄像头帧率失败", exc_info=True)

    def latest(self, max_age: float = 2.0) -> tuple[object | None, float]:
        """Return ``(frame, monotonic_timestamp)`` if a fresh frame exists."""
        with self._lock:
            frame, ts = self._frame, self._frame_ts
        if frame is None or time.monotonic() - ts > max_age:
            return None, ts
        return frame, ts

    # -- thread body -------------------------------------------------------
    def _open(self) -> bool:
        api = _BACKENDS.get(self.backend.lower(), cv2.CAP_ANY)
        try:
            cap = cv2.VideoCapture(self.index, api)
        except Exception as exc:  # pragma: no cover - driver level
            self.open_error = str(exc)
            return False
        if not cap.isOpened():
            cap.release()
            if api != cv2.CAP_ANY:
                cap = cv2.VideoCapture(self.index, cv2.CAP_ANY)
            if not cap.isOpened():
                cap.release()
                self.open_error = (
                    f"无法打开摄像头 {self.index}"
                    "（可能被其他程序占用，或该设备不存在）"
                )
                return False
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        if self.fps:
            cap.set(cv2.CAP_PROP_FPS, self.fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        with self._lock:
            self._cap = cap
        self.open_error = None
        actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if self._opened_once:
            log.debug("摄像头已重新打开: index=%s backend=%s %dx%d", self.index, api, actual_w, actual_h)
        else:
            log.info("摄像头已打开: index=%s backend=%s %dx%d", self.index, api, actual_w, actual_h)
            self._opened_once = True
        return True

    def run(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                cap = self._cap
            if cap is None:
                if not self._open():
                    log.warning("%s；%.0f 秒后重试", self.open_error, self.reopen_delay)
                    self._stop_event.wait(self.reopen_delay)
                    continue
                with self._lock:
                    cap = self._cap

            ok, frame = cap.read()
            if not ok or frame is None:
                self.fail_streak += 1
                if self.fail_streak >= 5:
                    log.warning("摄像头连续读取失败，重新打开")
                    with self._lock:
                        if self._cap is not None:
                            self._cap.release()
                        self._cap = None
                    self.fail_streak = 0
                    self._stop_event.wait(self.reopen_delay)
                else:
                    self._stop_event.wait(0.2)
                continue

            self.fail_streak = 0
            with self._lock:
                self._frame = frame
                self._frame_ts = time.monotonic()

            # Keep ~5 fps regardless of what the driver delivers, to stay cheap.
            self._stop_event.wait(1.0 / max(self.fps, 1))

        self.close()
