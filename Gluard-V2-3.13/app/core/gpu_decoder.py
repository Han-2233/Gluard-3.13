"""GPU (NVDEC) 后端：RTSP H.264 硬解采集。

零第三方编译依赖，仅 pip 包：
- av (PyAV)：只做 RTSP/TCP 拉流与 H.264 打包解包（demux，不解码）；
- PyNvVideoCodec：NVIDIA 官方包，把 H.264 包喂给 GPU 的 NVDEC 硬解；
  并配置 outputColorType=RGB，使 NV12->RGB 颜色转换在 NVDEC 内（GPU）完成；
- cv2：仅用于 NV12 回退路径（RGB 正常路径已无需 CPU 通道转换）。

输出 RGB numpy 帧（原生 4K 分辨率）。
2026-11-18 性能重构：旧版在采集层对整张 4K 帧做 cvtColor(RGB2BGR)（~4ms/帧），
但通道交换与 resize/crop 可交换，故把 RGB->BGR 推迟到下游消费小块时再做
（实时层 640 帧、身份层 crop），逐字节等价，精度零影响。见 core/frame_color.py。
接口对齐 cv2.VideoCapture 的 isOpened()/read()/release() 子集，
供 core/video_ingest.py 按 config.CAPTURE_DECODE_BACKEND 开关切换。

实测（2026-11-11，RTX 4060 Ti，4K 主码流）：端到端 ~15fps（与摄像头帧率一致），
H.264 解码与 NV12->RGB 颜色转换全部在 GPU（NVDEC），CPU 每帧仅做帧拷贝。
"""

import ctypes
import logging
import os
import time

import numpy as np

logger = logging.getLogger(__name__)

try:
    import cv2
except Exception as _cv2_err:  # pragma: no cover
    cv2 = None

try:
    import av as _av
except Exception as _av_err:  # pragma: no cover
    _av = None
    _AV_IMPORT_ERROR = _av_err

try:
    import PyNvVideoCodec as _nvc
except Exception as _nvc_err:  # pragma: no cover
    _nvc = None
    _NVC_IMPORT_ERROR = _nvc_err

# 首帧等待上限：RTSP 会话建立 + 等 session-start IDR（摄像头连接即发 IDR）
_FIRST_FRAME_TIMEOUT = 20.0


def preflight_gpu_capture():
    """服务启动期 GPU 采集能力预检：失败直接抛错，绝不降级 CPU。

    只检查本机 NVDEC H.264 能力，不连接 RTSP；摄像头离线不应阻止进程启动。
    """
    if _av is None:
        raise RuntimeError(f"PyAV 未安装，GPU 采集不可用: {_AV_IMPORT_ERROR}")
    if _nvc is None:
        raise RuntimeError(f"PyNvVideoCodec 未安装，GPU 采集不可用: {_NVC_IMPORT_ERROR}")
    if cv2 is None:
        raise RuntimeError("cv2 不可用，GPU 采集帧转换无法工作")
    try:
        caps = _nvc.GetDecoderCaps(gpuid=0, codec=_nvc.cudaVideoCodec.H264)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"NVDEC H.264 能力探测失败: {type(e).__name__}: {e}") from e
    if not caps or int(caps.get("supported", 0)) != 1:
        raise RuntimeError(f"当前 GPU 不支持 H.264 NVDEC: {caps}")
    logger.info(
        "[capture] stage=preflight gpu=h264 supported=1 width_max=%s height_max=%s engines=%s",
        caps.get("width_max"), caps.get("height_max"), caps.get("num_decoder_engines"))
    return caps


class GpuDecoder:
    """cv2.VideoCapture 接口子集的 GPU 实现。

    用法与 cv2.VideoCapture 完全一致（video_ingest 无感切换）：
        cap = GpuDecoder(rtsp_url)
        if cap.isOpened():
            ret, frame = cap.read()   # frame: BGR numpy (H, W, 3)，原生分辨率
        cap.release()

    健壮性：
    - __init__ 阶段即做「连接自校验」：拉流 + NVDEC 解出第一帧才算成功，
      否则抛错由调用方重连；系统已改为 GPU-only，不再降级 CPU。
    - read() 对解码异常返回 (False, None)，交给 video_ingest 的
      连续失败计数 / stale 看门狗 / 重连逻辑统一处理（语义与 cv2 一致）。
    """

    def __init__(self, rtsp_url: str, open_timeout: float = 15.0):
        if _av is None:
            raise RuntimeError(f"PyAV 未安装，GPU 解码不可用: {_AV_IMPORT_ERROR}")
        if _nvc is None:
            raise RuntimeError(f"PyNvVideoCodec 未安装，GPU 解码不可用: {_NVC_IMPORT_ERROR}")
        if cv2 is None:
            raise RuntimeError("cv2 不可用")

        self.rtsp_url = rtsp_url
        self._container = None
        self._stream = None
        self._dec = None
        self._ok = False
        self._pending_frame = None      # 连接自校验时解出的首帧，首个 read() 返回它
        # 阶段诊断计数：只做低频日志，不按帧刷屏（排查断流/静默卡死用）
        self._packets_seen = 0
        self._decodes_started = 0
        self._frames_decoded = 0
        self._stage_log_ts = {
            "demux": 0.0, "decode_enter": 0.0, "decode_exit": 0.0, "frame_copy": 0.0,
        }
        logger.info("[capture] stage=decoder-init url=%s", self.rtsp_url)
        self._open(open_timeout)

    # ---------- 连接 ----------
    def _open(self, open_timeout: float):
        self._container = _av.open(
            self.rtsp_url,
            options={"rtsp_transport": "tcp"},
            timeout=int(open_timeout * 1e6),
        )
        self._stream = self._container.streams.video[0]
        self._dec = _nvc.CreateDecoder(
            gpuid=0,
            codec=_nvc.cudaVideoCodec.H264,
            # NV12->RGB 颜色转换直接在 NVDEC 内（GPU）完成，省去每帧 ~10-20ms 的 CPU 颜色转换
            outputColorType=_nvc.OutputColorType.RGB,
        )

        # 连接自校验：必须在超时前解出第一帧，否则视为 GPU 通道不可用
        deadline = time.time() + _FIRST_FRAME_TIMEOUT
        first = None
        while time.time() < deadline:
            ret, frame = self._read_once()
            if ret and frame is not None:
                first = frame
                break
            time.sleep(0.001)
        if first is None:
            self._close_handles()
            raise ConnectionError(
                "GpuDecoder: 连接后超时未解出首帧（NVDEC/摄像头会话异常），拒绝上线")
        self._pending_frame = first
        self._ok = True
        w = self._stream.codec_context.width
        h = self._stream.codec_context.height
        logger.info("GpuDecoder: NVDEC H.264 就绪 (%sx%s)，首帧自校验通过", w, h)

    def isOpened(self) -> bool:
        return self._ok

    # ---------- 读取 ----------
    def read(self):
        """返回 (ret, rgb_frame)。阻塞至下一帧（与 cv2.VideoCapture.read 同语义）。"""
        if not self._ok:
            return False, None
        if self._pending_frame is not None:
            frame = self._pending_frame
            self._pending_frame = None
            return True, frame
        return self._read_once()

    def _should_log(self, key, interval=5.0):
        now = time.monotonic()
        if now - self._stage_log_ts.get(key, 0.0) < interval:
            return False
        self._stage_log_ts[key] = now
        return True

    def _read_once(self):
        """拉一个包 → NVDEC 解码 → 取第一帧 → 原生 RGB。失败返回 (False, None)。"""
        try:
            for packet in self._container.demux(self._stream):
                data = bytes(packet)
                if not data:
                    continue
                self._packets_seen += 1
                pts = packet.pts if packet.pts is not None else -1
                dts = packet.dts if packet.dts is not None else -1
                key = 1 if (hasattr(packet, "is_keyframe") and packet.is_keyframe) else 0
                if self._should_log("demux"):
                    logger.info(
                        "[capture] stage=demux packets=%d pts=%s dts=%s key=%d bytes=%d",
                        self._packets_seen, pts, dts, key, len(data))

                buf = ctypes.create_string_buffer(data, len(data))
                p = _nvc.PacketData()
                p.bsl = len(data)
                p.bsl_data = ctypes.addressof(buf)
                p.pts = pts
                p.dts = dts
                p.key = key
                p.is_video = 1
                if self._should_log("decode_enter"):
                    logger.info(
                        "[capture] stage=decode-enter packets=%d decodes=%d pts=%s key=%d",
                        self._packets_seen, self._decodes_started, pts, key)
                self._decodes_started += 1
                t_decode = time.monotonic()
                try:
                    frames = self._dec.Decode(p)
                except Exception as e:  # NVDEC 解码异常：按读失败处理，交由上层重连
                    logger.warning("[capture] stage=decode-error err=%s", e)
                    return False, None
                finally:
                    del buf
                decode_ms = (time.monotonic() - t_decode) * 1000.0
                if decode_ms > 1000.0:
                    logger.warning(
                        "[capture] stage=decode-slow duration_ms=%.1f decodes=%d",
                        decode_ms, self._decodes_started)
                if self._should_log("decode_exit"):
                    logger.info(
                        "[capture] stage=decode-exit duration_ms=%.1f decodes=%d frames=%d",
                        decode_ms, self._decodes_started, len(frames or []))

                for fr in frames or []:
                    frame = self._frame_to_rgb(fr)
                    if frame is not None:
                        self._frames_decoded += 1
                        if self._should_log("frame_copy"):
                            logger.info(
                                "[capture] stage=frame-copy decoded=%d shape=%s",
                                self._frames_decoded, tuple(frame.shape))
                        return True, frame
            # demux 迭代耗尽 = 流结束/断流
            logger.warning("[capture] stage=demux-exhausted packets=%d decodes=%d",
                           self._packets_seen, self._decodes_started)
            return False, None
        except Exception as e:  # noqa: BLE001  拉流/网络异常：按读失败处理
            logger.warning("[capture] stage=demux-error err=%s packets=%d decodes=%d",
                           e, self._packets_seen, self._decodes_started)
            return False, None

    # ---------- 帧格式转换 ----------
    @staticmethod
    def _frame_to_rgb(fr):
        """DecodedFrame -> RGB numpy（原生分辨率，不做通道交换）。

        默认：解码器已配置 outputColorType=RGB，NV12->RGB 已在 NVDEC 内（GPU）完成，
        此处仅把单平面 RGB 拷出即返回 **RGB**（不再做 RGB->BGR，推迟到下游消费小块时做）。
        回退：若某帧不是 RGB（异常/降级），走 NV12 双平面 CPU 转 RGB，保底不黑屏
        （注意回退也输出 RGB，与正常路径格式一致）。
        """
        try:
            shp = fr.shape
            if len(shp) == 3 and shp[2] == 3:  # RGB 单平面（GPU 已转好）
                h, w, c = shp
                ptr = fr.GetPtrToPlane(0)
                # string_at 拷贝精确 h*w*c 字节（与 GPU pitch 无关），reshape 始终安全
                return np.frombuffer(
                    ctypes.string_at(ptr, h * w * c), dtype=np.uint8).reshape(h, w, c)
        except Exception as e:  # noqa: BLE001
            logger.warning("GpuDecoder: RGB 读取失败，回退 NV12: %s", e)
        # ---- 回退：NV12 双平面（旧路径，CPU 转换）----
        try:
            hh, ww = fr.shape            # (H*3/2, W)，如 (3240, 3840)
            h2, w = hh * 2 // 3, ww      # 实际画面高，如 2160
            y_ptr = fr.GetPtrToPlane(0)  # Y 平面 (h2, w)
            uv_ptr = fr.GetPtrToPlane(1) # UV 交错平面 (h2/2, w/2, 2)
            y = np.frombuffer(
                ctypes.string_at(y_ptr, h2 * w), dtype=np.uint8).reshape(h2, w)
            uv = np.frombuffer(
                ctypes.string_at(uv_ptr, (h2 // 2) * (w // 2) * 2),
                dtype=np.uint8).reshape(h2 // 2, w // 2, 2)
            return cv2.cvtColorTwoPlane(y, uv, cv2.COLOR_YUV2RGB_NV12)
        except Exception as e:  # noqa: BLE001
            logger.warning("GpuDecoder: 帧转换异常: %s", e)
            return None

    # ---------- 释放 ----------
    def release(self):
        self._ok = False
        self._pending_frame = None
        self._close_handles()

    def _close_handles(self):
        try:
            self._dec = None
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._container is not None:
                self._container.close()
        except Exception:  # noqa: BLE001
            pass
        self._container = None
        self._stream = None
