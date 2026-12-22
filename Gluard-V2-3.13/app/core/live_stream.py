"""① HTTP-FLV（主）/ ② HLS（兜底）双出口：一次编码、一份流、多端共享。

设计要点（照搬 /video/stream 的「每帧只压一次，所有客户端共用」模式）：
  * 全局唯一一路 H.264 编码循环，从 pipeline.get_latest_annotated() 取带框帧；
  * 编码产物是 Annex-B AU，旁路生成 FLV tag 与 MPEG-TS 分片，零重编码；
  * 每个 FLV 客户端只订阅一个内存队列，服务端仅做字节拷贝（无切片、无 playlist 轮询）；
  * HLS 分片全局只生成一次、存内存，所有客户端共享同一个 m3u8；
  * 新连接只发「FLV 头 + 序列头」，同时请求一个即时 IDR（不回放旧 GOP，避免旧画面延迟）。

③ WebRTC 完全不触碰：aiortc / stream_encoder / routes_webrtc 原样保留，
   只在后台把 stream_backend 切回 webrtc 时才会启用（默认不启用）。

为什么不需要外部流媒体服务器：PyAV 已验证可直接产出 Annex-B H.264
（h264_nvenc / libx264），且能把同一批 packet mux 成合法 MPEG-TS（含 PAT/PMT）。
因此全部在现有 FastAPI 进程内完成：零新增服务、零新端口、零 sudo。
"""
import asyncio
import collections
import fractions
import hashlib
import io
import logging
import math
import re
import threading
import time

import av
import numpy as np

from core.registry import get_pipeline

logger = logging.getLogger(__name__)

_START_RE = re.compile(rb"\x00\x00\x00\x01|\x00\x00\x01")
_FPS = 30
_TS_TICKS_PER_MS = 90          # MPEG-TS 90kHz 时钟
_GOP_MAX_FRAMES = 90           # GOP 缓存上限（防异常时内存膨胀）
_SEG_KEEP = 4                  # HLS 播放列表保留分片数
_QUEUE_MAX = 90                # 单客户端约 3s 缓冲，拥塞时丢最旧帧

# FLV 文件头：'FLV' + version + flags(仅视频=0x04) + dataoffset(9) + PrevTagSize0
_FLV_HEADER = b"FLV" + bytes([1, 4]) + (9).to_bytes(4, "big") + (0).to_bytes(4, "big")


def _split_nalus(data: bytes):
    """Annex-B -> NALU 列表（去掉 3/4 字节起始码）。"""
    return [p for p in _START_RE.split(data) if p]


def _nal_type(n: bytes) -> int:
    return n[0] & 0x1F if n else -1


def _avc_config(sps: bytes, pps: bytes) -> bytes:
    """构造 AVCDecoderConfigurationRecord（baseline/main，无高 profile 扩展字段）。"""
    return (b"\x01" + sps[1:4] + b"\xff" + b"\xe1"
            + len(sps).to_bytes(2, "big") + sps
            + b"\x01" + len(pps).to_bytes(2, "big") + pps)


def _flv_video_tag(ts_ms: int, is_key: bool, avc_type: int, payload: bytes) -> bytes:
    """一个完整 FLV Video Tag = TagHeader(11) + Data + PreviousTagSize(4)。"""
    data = bytes([0x17 if is_key else 0x27, avc_type]) + (0).to_bytes(3, "big") + payload
    t = int(ts_ms) & 0xFFFFFFFF
    header = (bytes([9]) + len(data).to_bytes(3, "big")
              + (t & 0xFFFFFF).to_bytes(3, "big") + bytes([(t >> 24) & 0xFF])
              + b"\x00\x00\x00")
    tag = header + data
    return tag + len(tag).to_bytes(4, "big")


def _avcc_payload(nalus) -> bytes:
    """Annex-B NALU -> AVCC（4 字节长度前缀）。序列头里已有 SPS/PPS，这里过滤掉。"""
    out = []
    for n in nalus:
        if _nal_type(n) in (7, 8, 9):     # SPS / PPS / AUD 不放进帧数据
            continue
        out.append(len(n).to_bytes(4, "big") + n)
    return b"".join(out)


def _frame_sig(arr) -> bytes:
    """帧去重签名：只采样少量像素，避免每帧扫 900KB。"""
    try:
        return hashlib.blake2b(np.ascontiguousarray(arr[::32, ::32]).tobytes(),
                               digest_size=8).digest()
    except Exception:
        return b""


class H264LiveStream:
    """单例：编码线程 + GOP 缓存 + FLV 订阅 + HLS 分片。"""

    def __init__(self):
        self._codec = None
        self._codec_mode = None
        self._codec_wh = (0, 0)
        self._loop = None
        self._subs = set()
        self._sub_lock = threading.Lock()
        self._state_lock = threading.Lock()

        self._seq_payload = b""                 # AVCDecoderConfigurationRecord
        self._gop = collections.deque()        # [(ts_ms, flv_tag_bytes)]
        self._segments = collections.deque(maxlen=_SEG_KEEP)  # [(seq, duration_s, ts_bytes)]
        self._seg_items = []                   # [(av.Packet, ts_ms)] 当前分片
        self._seg_start_ms = 0
        self._seg_seq = 0
        self._sps = b""
        self._pps = b""

        self._frames = 0
        self._last_sig = b""
        self._last_encode_at = 0.0
        self._backend_ts = 0.0
        self._backend_ok = True
        self._force_idr = False        # 新客户端接入时请求一个即时 IDR
        self._started = False
        self._stop = threading.Event()
        self._thread = None
        self._last_error = ""

    # ---------------- 生命周期 ----------------
    def start(self):
        with self._sub_lock:
            if self._started:
                return
            self._started = True
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True,
                                            name="gluard-h264-live")
            self._thread.start()
            logger.info("[live] H.264 单路编码线程已启动（①FLV / ②HLS 共用）")

    def stop(self):
        self._stop.set()

    def attach_loop(self, loop):
        """由 FLV 端点在事件循环里调用，供编码线程跨线程投递字节。"""
        self._loop = loop

    # ---------------- 编码器 ----------------
    def _make_codec(self, width, height):
        from core import stream_encoder as se
        mode = se.get_encoder_mode()
        if mode == "nvenc" and not se.nvenc_supported():
            mode = "libx264"
        c = av.CodecContext.create("h264_nvenc" if mode == "nvenc" else "libx264", "w")
        c.width, c.height = width, height
        c.bit_rate = 900000
        c.pix_fmt = "yuv420p"
        c.framerate = fractions.Fraction(_FPS, 1)
        c.time_base = fractions.Fraction(1, _FPS)
        c.gop_size = 30
        c.profile = "baseline"       # 兼容老 Android / iOS 硬解
        # forced-idr 关键：h264_nvenc 默认只把 pict_type=I 编成「非 IDR 的 I 帧」(NAL type 1)，
        # 新 FLV 客户端拿不到随机访问点，实测要等约 2s 到自然 GOP 边界才出画面。
        # 开启后强制 I 帧会带 SPS/PPS 变成真 IDR (NAL type 5)，约 2 帧内即可起播。
        # libx264 的 pict_type=I 本身就是 IDR，无需该选项。
        c.options = ({"preset": "p1", "tune": "ull", "rc": "cbr", "forced-idr": "1"}
                     if mode == "nvenc" else
                     {"level": "31", "tune": "zerolatency", "preset": "ultrafast"})
        c.open()
        self._codec_mode = mode
        self._codec_wh = (width, height)
        logger.info("[live] 编码器就绪 mode=%s %dx%d", mode, width, height)
        return c

    def _backend_active(self) -> bool:
        """仅 flv / hls 两种后端需要这路编码；切回 webrtc/mjpeg 时让线程空转。

        带 2s 缓存：避免 30fps 的编码循环每帧都查一次 SQLite。
        """
        now = time.monotonic()
        if now - self._backend_ts < 2.0:
            return self._backend_ok
        self._backend_ts = now
        try:
            from models import get_stream_backend
            self._backend_ok = get_stream_backend() in ("flv", "hls")
        except Exception:
            self._backend_ok = True
        return self._backend_ok

    def _run(self):
        t0 = time.monotonic()
        while not self._stop.is_set():
            try:
                if not self._backend_active():
                    time.sleep(0.5)
                    continue
                pipe = get_pipeline()
                if pipe is None:
                    time.sleep(0.2)
                    continue
                frame = pipe.get_latest_annotated()
                if frame is None:
                    time.sleep(0.03)
                    continue

                sig = _frame_sig(frame)
                now = time.monotonic()
                if sig == self._last_sig or (now - self._last_encode_at) < (1.0 / (_FPS + 2)):
                    time.sleep(0.008)
                    continue
                self._last_sig = sig
                self._last_encode_at = now

                h, w = frame.shape[:2]
                if self._codec is None or (w, h) != self._codec_wh:
                    self._codec = self._make_codec(w, h)
                    self._reset_gop()

                force_idr = self._force_idr
                self._force_idr = False
                vf = av.VideoFrame.from_ndarray(np.ascontiguousarray(frame), format="bgr24")
                if vf.format.name != "yuv420p":
                    vf = vf.reformat(format="yuv420p")
                # 新客户端接入 → 立刻出 IDR，避免它从 2~3s 前的旧 GOP 起播
                vf.pict_type = (av.video.frame.PictureType.I if force_idr
                                else av.video.frame.PictureType.NONE)
                packets = list(self._codec.encode(vf))
                if not packets:
                    continue

                ts_ms = int((now - t0) * 1000)
                data = b"".join(bytes(p) for p in packets)
                nalus = _split_nalus(data)
                is_key = any(_nal_type(n) == 5 for n in nalus)
                self._on_frame(ts_ms, packets, data, nalus, is_key)
                self._frames += 1
            except Exception as e:  # 单帧异常不能让编码线程死掉
                self._last_error = "%s: %s" % (type(e).__name__, e)
                logger.warning("[live] 编码循环异常: %s", self._last_error)
                self._codec = None
                time.sleep(0.3)

    def _reset_gop(self):
        self._gop.clear()
        self._seq_payload = b""
        self._sps = self._pps = b""
        self._seg_items = []
        self._seg_start_ms = 0

    # ---------------- 每帧旁路：FLV + HLS ----------------
    def _on_frame(self, ts_ms, packets, data, nalus, is_key):
        # 1) 序列头：首次出现 SPS/PPS 时构造；编码器因分辨率变化重建时再构造一次
        seq_renewed = False
        if not self._seq_payload:
            sps = next((n for n in nalus if _nal_type(n) == 7), b"")
            pps = next((n for n in nalus if _nal_type(n) == 8), b"")
            if sps and pps:
                self._sps, self._pps = sps, pps
                self._seq_payload = _avc_config(sps, pps)
                seq_renewed = self._frames > 0
        if seq_renewed:
            # 老的长连接也要拿到新 SPS/PPS，否则分辨率变化后一直解不出画面
            self._broadcast(_flv_video_tag(ts_ms, True, 0, self._seq_payload))

        # 2) HLS：遇到新 IDR 时把上一个 GOP 封成一个 TS 分片
        if is_key and self._seg_items:
            self._seal_segment(ts_ms)
        if not self._seg_items:
            self._seg_start_ms = ts_ms
        for p in packets:
            self._seg_items.append((p, ts_ms))

        # 3) FLV tag
        payload = _avcc_payload(nalus)
        tag = _flv_video_tag(ts_ms, is_key, 1, payload) if payload else b""
        if tag:
            if is_key:
                self._gop.clear()          # 只保留最近一个 GOP，首帧延迟≈0
            self._gop.append((ts_ms, tag))
            while len(self._gop) > _GOP_MAX_FRAMES:
                self._gop.popleft()
            self._broadcast(tag)

    def _seal_segment(self, end_ms):
        items, self._seg_items = self._seg_items, []
        if not items or not self._seq_payload:
            return
        duration = max(0.2, (end_ms - self._seg_start_ms) / 1000.0)
        try:
            buf = io.BytesIO()
            out = av.open(buf, mode="w", format="mpegts")
            st = out.add_stream("h264", rate=_FPS)
            st.time_base = fractions.Fraction(1, 90000)
            for pkt, t in items:
                try:
                    pkt.stream = st
                    pkt.time_base = fractions.Fraction(1, 90000)
                    pkt.pts = pkt.dts = int(t * _TS_TICKS_PER_MS)
                    out.mux(pkt)
                except Exception as me:
                    logger.warning("[live] TS mux 跳过一个包: %s", me)
            out.close()
            ts = buf.getvalue()
            if ts:
                self._seg_seq += 1
                self._segments.append((self._seg_seq, duration, ts))
        except Exception as e:
            logger.warning("[live] TS 分片生成失败: %s", e)

    # ---------------- FLV 订阅 ----------------
    def _broadcast(self, tag: bytes):
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with self._sub_lock:
            subs = list(self._subs)
        for q in subs:
            try:
                loop.call_soon_threadsafe(self._safe_put, q, tag)
            except Exception:
                pass

    @staticmethod
    def _safe_put(q, tag):
        try:
            if q.full():
                q.get_nowait()      # 拥塞时丢最旧帧，绝不堆积延迟
            q.put_nowait(tag)
        except Exception:
            pass

    def request_keyframe(self):
        """新客户端接入：请求下一帧编成 IDR（等效 WebRTC 的 PLI，但全局只需一次）。"""
        self._force_idr = True

    def subscribe(self):
        q = asyncio.Queue(maxsize=_QUEUE_MAX)
        with self._sub_lock:
            self._subs.add(q)
        self.request_keyframe()
        return q

    def unsubscribe(self, q):
        with self._sub_lock:
            self._subs.discard(q)

    def initial_bytes(self) -> bytes:
        """新连接起点：FLV header + 序列头，随后立刻等一个新 IDR。

        不发历史 GOP：那一整段是 2~3s 前的旧画面，会直接变成首屏延迟。
        subscribe() 已请求强制 IDR，通常 1 帧内（<100ms）即可起播。
        """
        with self._state_lock:
            seq = self._seq_payload
            last_ts = self._gop[-1][0] if self._gop else 0
        if not seq:
            return _FLV_HEADER
        return _FLV_HEADER + _flv_video_tag(last_ts, True, 0, seq)

    # ---------------- HLS ----------------
    def playlist(self) -> str:
        with self._state_lock:
            segs = [(n, d) for n, d, _ in self._segments]
        lines = ["#EXTM3U", "#EXT-X-VERSION:3",
                 "#EXT-X-TARGETDURATION:%d" % max(2, int(math.ceil(max((d for _, d in segs), default=1.0)))),
                 "#EXT-X-MEDIA-SEQUENCE:%d" % (segs[0][0] if segs else 0)]
        for n, d in segs:
            lines += ["#EXTINF:%.3f," % d, "seg-%d.ts" % n]
        return "\n".join(lines) + "\n"

    def segment(self, seq: int):
        with self._state_lock:
            for n, _, ts in self._segments:
                if n == seq:
                    return ts
        return None

    def stats(self):
        with self._state_lock:
            segs = len(self._segments)
        with self._sub_lock:
            subs = len(self._subs)
        return {
            "ok": True, "running": self._started,
            "encoder": self._codec_mode, "size": list(self._codec_wh),
            "frames": self._frames, "flv_clients": subs,
            "hls_segments": segs, "hls_seq": self._seg_seq,
            "seq_header": bool(self._seq_payload), "gop_frames": len(self._gop),
            "last_error": self._last_error,
        }


_instance = None
_instance_lock = threading.Lock()


def get_live() -> H264LiveStream:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = H264LiveStream()
        return _instance
