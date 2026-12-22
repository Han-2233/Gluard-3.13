"""WebRTC 视频推流：服务端作为应答方（浏览器发起 offer）。

每个浏览器 peer 持有一个 CameraTrack，其 recv() 从 pipeline 的共享帧池取最新带框帧，
交给 aiortc 编码器逐 peer 编码；底层 SRTP 即 UDP，浏览器 <video> 走系统/显卡硬件解码，
彻底消灭客户端软解。

编码格式由 api/routes_webrtc.py 在 SDP 协商阶段强制为 H.264（见该模块的
_h264_only_capabilities 补丁），而非 aiortc 默认的 VP8——浏览器对 H.264 为强制支持，
且便于后续自研客户端/组播复用同一码流。

说明（v1 取舍）：
- 服务端编码是「逐 peer」而非「全局一次」（aiortc 标准模式）。规模为局域网少量观看端，
  软编开销可忽略；后续可优化为编码一次共享，见 dev_plan 第七节。
- aiortc 的 H.264 为软件 libx264（CPU 编码）。若要走显卡 NVENC 需另装 nvenc 编码器。
"""
import time
import asyncio
import fractions

import numpy as np
from av import VideoFrame
from aiortc import MediaStreamTrack

# 无最新帧时返回的占位黑帧（保持连接、避免空流）
_BLACK = np.zeros((480, 640, 3), dtype=np.uint8)


class CameraTrack(MediaStreamTrack):
    """从 pipeline 共享帧池取最新带框帧，作为 WebRTC 视频轨输出。"""
    kind = "video"

    def __init__(self, pipeline, fps: int = 15):
        super().__init__()
        self.pipeline = pipeline
        self._start = time.time()
        self._fps = fps

    async def recv(self):
        frame = self.pipeline.get_latest_annotated()
        if frame is None:
            frame = _BLACK
            await asyncio.sleep(1.0 / max(1, self._fps))
        # BGR -> VideoFrame（av 会复制数据，pipeline 侧引用安全）
        vf = VideoFrame.from_ndarray(frame, format="bgr24")
        now = time.time()
        vf.pts = int((now - self._start) * 90000)  # 90kHz 时钟
        vf.time_base = fractions.Fraction(1, 90000)
        return vf
