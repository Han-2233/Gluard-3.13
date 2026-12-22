"""LAN main stream. The password is supplied at runtime, never used as a source label."""

import os
import queue
import threading
from dataclasses import dataclass
from urllib.parse import quote

import cv2 as cv

LAN = "局域网主码流"
HOST = "192.168.1.201"
PATH = "/h264/ch1/main/av_stream"


@dataclass(frozen=True)
class View:
    """Fractional source coordinates, independent of monitor size and Windows DPI."""

    zoom: float = 1.0
    x: float = 0.0
    y: float = 0.0

    def move(self, dx, dy):
        edge = 1 - 1 / self.zoom
        return View(
            self.zoom, min(edge, max(0, self.x + dx)), min(edge, max(0, self.y + dy))
        )

    def focus(self, factor, u=0.5, v=0.5):
        z = min(4.0, max(1.0, factor))
        shift = 1 / self.zoom - 1 / z
        return View(z, self.x, self.y).move(u * shift, v * shift)

    def crop(self, frame):
        h, w = frame.shape[:2]
        a, b = max(1, round(w / self.zoom)), max(1, round(h / self.zoom))
        x, y = min(w - a, round(w * self.x)), min(h - b, round(h * self.y))
        return frame[y : y + b, x : x + a]


class LanCamera:
    """One thread owns FFmpeg. Discard superseded frames if the model is busy."""

    def __init__(self, password, stop):
        if not password:
            raise RuntimeError("请输入局域网摄像头密码。")
        self.stop = stop
        self.frames = queue.Queue(1)
        self.finished = threading.Event()
        self.fps = 0
        self.issue = "未连接摄像头。请检查局域网、摄像头和密码。"
        self.thread = threading.Thread(
            target=self._reader, args=(password,), daemon=True
        )
        self.thread.start()

    def _reader(self, password):
        cap = None
        try:
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"
            os.environ["OPENCV_FFMPEG_LOGLEVEL"] = "-8"
            url = f"rtsp://admin:{quote(password, safe='')}@{HOST}:554{PATH}"
            cap = cv.VideoCapture(
                url,
                cv.CAP_FFMPEG,
                [
                    cv.CAP_PROP_OPEN_TIMEOUT_MSEC,
                    8500,
                    cv.CAP_PROP_READ_TIMEOUT_MSEC,
                    5000,
                ],
            )
            del url, password
            if not cap.isOpened():
                return
            self.fps = cap.get(cv.CAP_PROP_FPS)
            self.issue = "主码流已中断。请检查局域网，重新连接摄像头。"
            while not self.stop.is_set():
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                try:
                    self.frames.get_nowait()
                except queue.Empty:
                    pass
                self.frames.put_nowait(frame)
        except Exception:
            # Backend errors can include the full connection string.
            pass
        finally:
            self.finished.set()
            if cap is not None:
                cap.release()

    def read(self):
        while not self.stop.is_set():
            try:
                return True, self.frames.get(timeout=0.12)
            except queue.Empty:
                if self.finished.is_set():
                    raise RuntimeError(self.issue)
        return False, None

    def release(self):
        self.stop.set()
        self.thread.join(0.3)
