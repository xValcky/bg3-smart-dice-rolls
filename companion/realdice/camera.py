"""Camera capture in a background thread; the UI polls the latest frame."""

from __future__ import annotations

import logging
import threading
import time

import cv2
import numpy as np

log = logging.getLogger(__name__)


def _open_capture(source: str, width: int, height: int) -> cv2.VideoCapture:
    if source.strip().isdigit():
        cap = cv2.VideoCapture(int(source), cv2.CAP_DSHOW)
    else:
        cap = cv2.VideoCapture(source)
    if cap.isOpened():
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


class Camera:
    def __init__(self) -> None:
        self._cap: cv2.VideoCapture | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._frame_id = 0
        self._ts = 0.0
        self.source = ""
        self.error = "камера не подключена"
        self.fps = 0.0
        self._pace = 0.0

    def open(self, source: str, width: int = 1280, height: int = 720) -> bool:
        self.close()
        self.source = source
        cap = _open_capture(source, width, height)
        if not cap.isOpened():
            self.error = f"не удалось открыть камеру «{source}»"
            log.warning(self.error)
            return False
        self._cap = cap
        self.error = ""
        # a video file is read as fast as possible: pace it like a live camera
        is_file = not source.strip().isdigit() and "://" not in source
        self._pace = 1.0 / (cap.get(cv2.CAP_PROP_FPS) or 30.0) if is_file else 0.0
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="camera")
        self._thread.start()
        log.info(
            "Camera %s opened: %dx%d", source,
            int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
        )
        return True

    def _loop(self) -> None:
        fails = 0
        t_last = time.monotonic()
        frames = 0
        while self._running and self._cap is not None:
            ok, frame = self._cap.read()
            if not ok or frame is None:
                fails += 1
                if fails == 30:
                    self.error = "камера не отдаёт кадры"
                    log.warning("Camera %s returns no frames", self.source)
                time.sleep(0.03)
                continue
            fails = 0
            self.error = ""
            if self._pace:
                time.sleep(self._pace)
            now = time.monotonic()
            with self._lock:
                self._frame = frame
                self._frame_id += 1
                self._ts = now
            frames += 1
            if now - t_last >= 1.0:
                self.fps = frames / (now - t_last)
                frames, t_last = 0, now

    def latest(self) -> tuple[int, np.ndarray | None, float]:
        with self._lock:
            return self._frame_id, self._frame, self._ts

    def close(self) -> None:
        self._running = False
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        if self._cap is not None:
            self._cap.release()
        self._cap = None
        self._thread = None
        with self._lock:
            self._frame = None


def probe_cameras(max_index: int = 6) -> list[tuple[int, int, int]]:
    """Return (index, width, height) of webcams that open and deliver a frame."""
    found = []
    for i in range(max_index):
        cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
        if cap.isOpened():
            ok, frame = cap.read()
            if ok and frame is not None:
                found.append((i, frame.shape[1], frame.shape[0]))
        cap.release()
    return found
