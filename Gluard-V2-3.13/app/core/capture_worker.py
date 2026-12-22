"""采集子进程（spawn）：RTSP 拉流 + NVDEC 解码 + resize + RGB->BGR，帧写入共享内存。

为什么要独立进程（2026-11-19）：
  GpuDecoder.read() 内部是 PyAV demux → PyNvVideoCodec.Decode() 的 native 调用。
  实测摄像头重启后 socket 处于半开 ESTAB，demux 卡在 recv 永不返回，
  Python 层的 stale 看门狗（写在 read 之前）根本跑不到，只能重启整个服务。
  native 阻塞线程无法在进程内安全杀死；放进独立子进程后，父进程 supervisor
  可直接 kill 整进程并重建，故障隔离且恢复只需 1~2 秒，不影响主服务/推流/识别。

共享内存布局（父进程 start() 创建，子进程按名字 attach）：
  - ctrl : ControlBlock 结构体（帧序号、尺寸、时间戳、状态、配置回写等）
  - native: 原生分辨率 RGB 帧（身份层高清裁剪用）
  - scaled: resize + RGB->BGR 后的小帧（实时层/推流用）
  写入用 seqlock：seq 先 ++ 变奇数→写缓冲→再 ++ 变偶数；读者只在 seq 为偶数且前后一致时取用。

decoder_kind：
  "gpu"  -> 真实 GpuDecoder（生产）
  "fake" -> 纯 numpy 假帧（本地/回归测试，不依赖 CUDA）；fake_block_after>0 时
            在第 N 帧后永久阻塞，用于验证父进程卡死强杀重建。
"""
import ctypes
import logging
import os
import time
from multiprocessing import shared_memory

import numpy as np

logger = logging.getLogger(__name__)

# 帧缓冲上限（按最大预期分辨率预分配；实际尺寸写在 ctrl 里）
NATIVE_BUF_BYTES = 4096 * 2160 * 3   # ~26.5MB，覆盖 4K RGB
SCALED_BUF_BYTES = 1920 * 1080 * 3   # ~6.2MB，覆盖 1080p 输出
CTRL_BYTES = 4096


class ControlBlock(ctypes.Structure):
    _fields_ = [
        ("seq", ctypes.c_uint64),           # 帧序号：写完一帧 ++2（偶数为稳定态）
        ("native_h", ctypes.c_int32),
        ("native_w", ctypes.c_int32),
        ("scaled_h", ctypes.c_int32),
        ("scaled_w", ctypes.c_int32),
        ("native_rgb", ctypes.c_int32),     # 原生帧是否 RGB（GPU 恒 1）
        ("frames_read", ctypes.c_uint64),   # 子进程累计读帧数
        ("worker_ts", ctypes.c_double),     # 最近一帧完成的 time.time()
        ("worker_gen", ctypes.c_uint64),    # 子进程代际（父进程重启时 +1）
        ("state", ctypes.c_int32),          # 0=init 1=connected 2=error
        ("err_len", ctypes.c_int32),
        ("err_msg", ctypes.c_char * 512),
        ("stage", ctypes.c_char * 128),     # 当前阶段（诊断）
        ("scale_x", ctypes.c_double),
        ("scale_y", ctypes.c_double),
        ("want_low_latency", ctypes.c_int32),  # 父 -> 子：低延迟采集开关
        ("want_w", ctypes.c_int32),            # 父 -> 子：输出宽
        ("want_h", ctypes.c_int32),            # 父 -> 子：输出高
    ]


def _set_stage(ctrl, text):
    try:
        ctrl.stage = str(text).encode("utf-8")[:127]
    except Exception:
        pass


class _FakeDecoder:
    """测试用假解码器：生成递增的小尺寸 RGB 帧；可选在第 N 帧后永久阻塞。"""
    def __init__(self, block_after=0):
        self.n = 0
        self.block_after = int(block_after or 0)

    def isOpened(self):
        return True

    def read(self):
        self.n += 1
        if self.block_after and self.n > self.block_after:
            # 模拟 native read() 卡死：父进程应靠 worker_ts 超时强杀本进程
            while True:
                time.sleep(3600)
        h, w = 48, 64
        v = self.n % 251
        frame = np.empty((h, w, 3), dtype=np.uint8)
        frame[..., 0] = v
        frame[..., 1] = (v * 3) % 251
        frame[..., 2] = (v * 7) % 251
        return True, frame

    def release(self):
        pass


def _build_decoder(decoder_kind, rtsp_url, fake_block_after):
    if decoder_kind == "fake":
        return _FakeDecoder(fake_block_after)
    from core.gpu_decoder import GpuDecoder, preflight_gpu_capture
    preflight_gpu_capture()
    return GpuDecoder(rtsp_url)


def worker_main(ctrl_name, native_name, scaled_name,
                rtsp_url, frame_width, frame_height, fps_target,
                worker_gen, decoder_kind="gpu", fake_block_after=0,
                stale_timeout=10.0, reconnect_delay=1.0, max_reconnect_delay=30.0):
    """spawn 入口：所有参数必须可 pickle（仅字符串/数字）。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] capture-worker: %(message)s",
    )
    ctrl_shm = native_shm = scaled_shm = None
    ctrl = None
    try:
        ctrl_shm = shared_memory.SharedMemory(name=ctrl_name)
        native_shm = shared_memory.SharedMemory(name=native_name)
        scaled_shm = shared_memory.SharedMemory(name=scaled_name)
        ctrl = ControlBlock.from_buffer(ctrl_shm.buf)
        ctrl.worker_gen = int(worker_gen)
        ctrl.state = 0
        _set_stage(ctrl, "init")

        cap = None
        consecutive_failures = 0
        last_time = 0.0
        frame_interval = 1.0 / max(1, int(fps_target))
        reconnect_delay = float(reconnect_delay)
        reconnect_delay_default = float(reconnect_delay)
        running = True

        logger.info("[worker] stage=start gen=%d kind=%s pid=%d",
                    worker_gen, decoder_kind, os.getpid())

        while running:
            # 父进程置 stop_flag 时优雅退出（强杀路径不依赖此）
            if getattr(ctrl, "stop_flag", 0):
                break

            if cap is None:
                _set_stage(ctrl, "connect")
                try:
                    cap = _build_decoder(decoder_kind, rtsp_url, fake_block_after)
                    if not cap.isOpened():
                        raise RuntimeError("decoder not opened")
                    consecutive_failures = 0
                    reconnect_delay = float(reconnect_delay_default)
                    ctrl.state = 1
                    _set_stage(ctrl, "connected")
                    logger.info("[worker] stage=connected gen=%d", worker_gen)
                except Exception as e:  # noqa: BLE001
                    ctrl.state = 2
                    ctrl.err_msg = str(e).encode("utf-8", "replace")[:511]
                    _set_stage(ctrl, "connect-failed")
                    logger.error("[worker] stage=connect-failed gen=%d err=%s", worker_gen, e)
                    cap = None
                    time.sleep(reconnect_delay)
                    reconnect_delay = min(reconnect_delay * 2, max_reconnect_delay)
                    continue

            now = time.time()
            # 卡死判定兜底（子进程内）：正常断流 demux 会返回 False，
            # 这里只处理"长时间没成功帧"的情况，主动重建 decoder。
            if ctrl.worker_ts and (now - ctrl.worker_ts) > stale_timeout:
                logger.error("[worker] stage=stale gen=%d age=%.1fs -> rebuild decoder",
                             worker_gen, now - ctrl.worker_ts)
                try:
                    cap.release()
                except Exception:
                    pass
                cap = None
                ctrl.state = 2
                _set_stage(ctrl, "stale-rebuild")
                continue

            # 低延迟开关：关闭时按 fps_target 节流（与原采集层语义一致）
            low_latency = bool(getattr(ctrl, "want_low_latency", 0))
            if not low_latency and (now - last_time) < frame_interval:
                time.sleep(0.001)
                continue

            _set_stage(ctrl, "read-enter")
            ret, frame = cap.read()
            if not ret or frame is None:
                consecutive_failures += 1
                _set_stage(ctrl, "read-fail")
                logger.warning("[worker] stage=read-fail gen=%d consecutive=%d",
                               worker_gen, consecutive_failures)
                if consecutive_failures >= 5:
                    try:
                        cap.release()
                    except Exception:
                        pass
                    cap = None
                    ctrl.state = 2
                    _set_stage(ctrl, "rebuild-after-fails")
                    time.sleep(reconnect_delay)
                    reconnect_delay = min(reconnect_delay * 2, max_reconnect_delay)
                continue

            consecutive_failures = 0
            reconnect_delay = float(reconnect_delay)  # 成功重置退避由连接成功分支处理
            last_time = now
            try:
                nh, nw = frame.shape[:2]
                native_bytes = int(frame.nbytes)
                if nw <= 0 or nh <= 0 or native_bytes > NATIVE_BUF_BYTES:
                    raise ValueError("native frame too large: %dx%d %dB" %
                                     (nw, nh, native_bytes))

                out_w = int(getattr(ctrl, "want_w", frame_width) or frame_width)
                out_h = int(getattr(ctrl, "want_h", frame_height) or frame_height)
                if out_w <= 0 or out_h <= 0:
                    out_w, out_h = int(frame_width), int(frame_height)
                scaled = cv2_resize_rgb_to_bgr(frame, out_w, out_h)
                scaled_bytes = int(scaled.nbytes)
                if scaled_bytes > SCALED_BUF_BYTES:
                    raise ValueError("scaled frame too large: %dx%d %dB" %
                                     (out_w, out_h, scaled_bytes))

                # ---- seqlock 写开始（seq 变奇数）----
                ctrl.seq += 1
                _set_stage(ctrl, "frame-write")

                native_view = np.ndarray((nh, nw, 3), dtype=np.uint8, buffer=native_shm.buf)
                native_view[:] = frame
                scaled_view = np.ndarray((out_h, out_w, 3), dtype=np.uint8, buffer=scaled_shm.buf)
                scaled_view[:] = scaled

                ctrl.native_h = nh
                ctrl.native_w = nw
                ctrl.scaled_h = out_h
                ctrl.scaled_w = out_w
                ctrl.native_rgb = 1
                ctrl.scale_x = float(nw) / float(out_w)
                ctrl.scale_y = float(nh) / float(out_h)
                ctrl.frames_read += 1
                ctrl.worker_ts = time.time()
                ctrl.state = 1
                _set_stage(ctrl, "frame-queued")

                # ---- seqlock 写结束（seq 变偶数，读者此刻可安全取用）----
                ctrl.seq += 1

                if ctrl.frames_read % 150 == 1:
                    logger.info("[worker] stage=frame-queued gen=%d frames=%d native=%dx%d out=%dx%d",
                                worker_gen, ctrl.frames_read, nw, nh, out_w, out_h)
            except Exception as e:  # noqa: BLE001
                # 写缓冲异常：丢弃本帧，保证 seq 始终为偶数稳定态
                if ctrl.seq % 2 == 1:
                    ctrl.seq += 1
                ctrl.err_msg = str(e).encode("utf-8", "replace")[:511]
                _set_stage(ctrl, "frame-error")
                logger.warning("[worker] stage=frame-error gen=%d err=%s", worker_gen, e)
    except Exception as e:  # noqa: BLE001
        logger.error("[worker] stage=fatal gen=%d err=%s", worker_gen, e, exc_info=True)
        if ctrl is not None:
            ctrl.state = 2
            ctrl.err_msg = str(e).encode("utf-8", "replace")[:511]
    finally:
        for shm in (ctrl_shm, native_shm, scaled_shm):
            if shm is not None:
                try:
                    shm.close()
                except Exception:
                    pass
        logger.info("[worker] stage=exit gen=%d pid=%d", worker_gen, os.getpid())


def cv2_resize_rgb_to_bgr(frame, out_w, out_h):
    """resize 后在小帧上做 RGB->BGR（通道交换与 resize 可交换，精度零影响）。"""
    import cv2
    from core.frame_color import rgb_to_bgr
    resized = cv2.resize(frame, (out_w, out_h))
    return rgb_to_bgr(resized)
