"""WebRTC 视频编码器后端（函数化、可切换）。

aiortc 1.15 内置的 H.264 编码器是软件 libx264（CPU 编码）。本模块通过「重写
aiortc.codecs.h264.H264Encoder._encode_frame」注入两种编码实现：
  - nvenc  : 走 NVIDIA NVENC 硬件编码（GPU），需 PyAV 的 h264_nvenc（本机已编译支持）
  - libx264: 软件编码（CPU，aiortc 原逻辑，作为 nvenc 不可用时的回退）

RTP 分包（_packetize / _split_bitstream）与时间戳换算沿用 aiortc 原实现，零侵入。
后端可在 /admin 后台「视频设置 → 编码方式」一键切换 nvenc / libx264，默认 nvenc（GPU）。

说明：GPU 解码发生在客户端（浏览器 WebRTC 硬件解码），服务端此处负责 GPU 编码（NVENC）。
      即「用 GPU 编码 + GPU 解码」的完整硬编硬解链路，彻底摆脱服务端与客户端 CPU 软编软解。
"""

import logging
import threading
import weakref
import fractions

import av
import aiortc.codecs.h264 as _h264

logger = logging.getLogger(__name__)

# 编码模式：'nvenc'（GPU）或 'libx264'（CPU）。默认 nvenc。
_ENCODER_MODE = {"mode": "nvenc"}
_lock = threading.Lock()

# 每个 H264Encoder 实例上次初始化时使用的模式；模式切换后下一次 encode 自动按新模式重建 codec
_instance_mode = weakref.WeakKeyDictionary()

# NVENC 可用性（启动时探测一次）
_NVENC_OK = None


def nvenc_supported() -> bool:
    """探测本机 PyAV 是否支持 h264_nvenc 硬件编码。"""
    global _NVENC_OK
    if _NVENC_OK is None:
        try:
            ctx = av.CodecContext.create("h264_nvenc", "w")
            _NVENC_OK = True
        except Exception as e:  # noqa: BLE001
            _NVENC_OK = False
            logger.warning("NVENC(h264_nvenc) 不可用，将回退 libx264: %s", e)
    return _NVENC_OK


def get_encoder_mode() -> str:
    return _ENCODER_MODE["mode"]


def set_encoder_mode(mode: str) -> None:
    """运行时切换编码模式；已有编码器实例会在下次 encode 时按需重建。"""
    if mode not in ("nvenc", "libx264"):
        raise ValueError(f"unsupported encoder mode: {mode}")
    with _lock:
        _ENCODER_MODE["mode"] = mode
    logger.info("WebRTC 编码模式切换为: %s", mode)


def _create_codec(frame, mode: str, bit_rate: int):
    """创建视频编码器上下文。nvenc 失败则自动回退 libx264。"""
    if mode == "nvenc" and nvenc_supported():
        try:
            c = av.CodecContext.create("h264_nvenc", "w")
            c.width = frame.width
            c.height = frame.height
            c.bit_rate = bit_rate
            c.pix_fmt = "yuv420p"
            c.framerate = fractions.Fraction(30, 1)
            c.time_base = fractions.Fraction(1, 30)
            c.gop_size = 30  # 约每 1s 一个 IDR，便于中途加入的观看端
            c.profile = "baseline"
            c.options = {
                "preset": "p1",  # nvenc 最快预设（p1..p7）
                "tune": "ull",    # 超低延迟
                "rc": "cbr",      # 恒定码率，利于实时流
            }
            c.open()
            return c
        except Exception as e:  # noqa: BLE001
            logger.warning("NVENC 初始化失败，回退 libx264: %s", e)
    # 软件编码（aiortc 原逻辑）
    c = av.CodecContext.create("libx264", "w")
    c.width = frame.width
    c.height = frame.height
    c.bit_rate = bit_rate
    c.pix_fmt = "yuv420p"
    c.framerate = fractions.Fraction(30, 1)
    c.time_base = fractions.Fraction(1, 30)
    c.gop_size = 30
    c.profile = "baseline"
    c.options = {"level": "31", "tune": "zerolatency"}
    return c


def _encode_frame(self, frame, force_keyframe: bool):
    """替换 aiortc H264Encoder._encode_frame：按当前模式选择编码器。

    继承 aiortc 的 _packetize / encode / pack，仅替换编码实现（GPU/CPU 可切换）。
    """
    mode = get_encoder_mode()
    # 重建判定：模式切换 / 尺寸变化 / 码率变化 >10%
    need_rebuild = False
    if getattr(self, "_enc_mode", None) != mode:
        need_rebuild = True
    if self.codec is not None:
        if (frame.width != self.codec.width or frame.height != self.codec.height
                or abs(self.target_bitrate - self.codec.bit_rate) / self.codec.bit_rate > 0.1):
            need_rebuild = True
    if need_rebuild:
        self.codec = None
        self._enc_mode = mode

    # 关键帧：首帧或强制
    if force_keyframe:
        frame.pict_type = av.video.frame.PictureType.I
    else:
        frame.pict_type = av.video.frame.PictureType.NONE

    if self.codec is None:
        self.codec = _create_codec(frame, mode, self.target_bitrate)

    # nvenc 不接受 bgr24，需先转到 yuv420p（CPU 颜色空间转换，开销远小于编码本身）
    if frame.format.name != "yuv420p":
        frame = frame.reformat(format="yuv420p")

    data = b""
    for package in self.codec.encode(frame):
        data += bytes(package)
    if data:
        yield from self._split_bitstream(data)


def install(initial_mode: str = None) -> None:
    """在 WebRTC 路由模块加载时调用：应用 monkeypatch 并设置初始模式。"""
    if initial_mode in ("nvenc", "libx264"):
        set_encoder_mode(initial_mode)
    # 替换 aiortc 内部编码器实现（仅 _encode_frame，RTP 分包逻辑原样复用）
    _h264.H264Encoder._encode_frame = _encode_frame
    logger.info(
        "WebRTC 编码器已注入：mode=%s, nvenc_supported=%s",
        get_encoder_mode(), nvenc_supported(),
    )
