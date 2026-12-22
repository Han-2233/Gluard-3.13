"""采集代理（主进程）：不再直接持有解码线程，改为消费子进程写入的共享内存帧。

架构（2026-11-19 子进程化）：
  - 真正的 RTSP 拉流 + NVDEC 解码在独立 spawn 子进程（core.capture_worker）里跑，
    通过共享内存把 scaled(BGR小帧) 和 native(RGB原生帧) 写给本代理。
  - 本类保留原 VideoIngest 的全部对外接口与语义（pipeline / admin / main 零改动）：
    get_latest_frame / get_latest_native / get_scale_to_native / get_native_is_rgb /
    get_frame_size / get_backend_info / is_connected / get_capture_mode / start / stop /
    request_backend_switch。
  - supervisor 线程监控子进程：进程退出 / worker_ts 超时（卡在 native read）/ 状态 error
    任一条命中就强杀并重建子进程（代际 +1），1~2s 自愈，不再需要重启整个服务。
  - 低延迟开关 / 输出分辨率的热更新仍在父进程读 DB，写回控制块 want_* 供子进程应用。
"""
import ctypes
import logging
import os
import threading
import time
import uuid
from multiprocessing import get_context, shared_memory
from typing import Callable, Optional

import numpy as np

from core.capture_worker import (
    ControlBlock, NATIVE_BUF_BYTES, SCALED_BUF_BYTES, CTRL_BYTES,
)

logger = logging.getLogger(__name__)

_db_read_warned = False


def read_capture_low_latency():
    """后台开关读取器：从 admin_settings 读「低延迟采集」开关（主进程读，写回子进程）。"""
    global _db_read_warned
    try:
        from database import SessionLocal
        from models import (get_setting, CAPTURE_KEY_LOW_LATENCY,
                            DEFAULT_CAPTURE_LOW_LATENCY)
        db = SessionLocal()
        try:
            raw = get_setting(db, CAPTURE_KEY_LOW_LATENCY,
                              str(DEFAULT_CAPTURE_LOW_LATENCY))
        finally:
            db.close()
        return 1 if str(raw).strip().lower() in ("1", "true", "on", "yes") else 0
    except Exception as e:  # noqa: BLE001
        if not _db_read_warned:
            _db_read_warned = True
            logger.warning(f"读取采集模式开关失败，保持当前模式: {e}")
        return None


def read_capture_backend():
    """兼容保留：采集固定 GPU。返回 "gpu"，供历史调用方读取不再报错。"""
    return "gpu"


def read_capture_frame_size():
    """输出分辨率读取器：DB KV 优先，无记录返回 None（保持 config 默认 1920×1080）。"""
    try:
        from database import SessionLocal
        from models import get_setting, CAPTURE_KEY_FRAME_WIDTH, CAPTURE_KEY_FRAME_HEIGHT
        db = SessionLocal()
        try:
            w = get_setting(db, CAPTURE_KEY_FRAME_WIDTH, None)
            h = get_setting(db, CAPTURE_KEY_FRAME_HEIGHT, None)
        finally:
            db.close()
        if w is not None and h is not None:
            w = int(str(w).strip())
            h = int(str(h).strip())
            if w > 0 and h > 0:
                return (w, h)
        return None
    except Exception:  # noqa: BLE001
        return None


class VideoIngest:
    """采集代理：消费子进程共享内存帧；supervisor 负责子进程故障自愈。"""

    def __init__(self, rtsp_url: str, frame_width: int = 1920, frame_height: int = 1080,
                 fps_target: int = 15,
                 mode_getter: Optional[Callable[[], Optional[int]]] = None,
                 frame_size_getter: Optional[Callable[[], Optional[tuple]]] = None,
                 decoder_kind: str = "gpu", fake_block_after: int = 0,
                 stale_timeout: float = 10.0):
        self.rtsp_url = rtsp_url
        self._frame_width = int(frame_width)
        self._frame_height = int(frame_height)
        self.fps_target = fps_target
        self._mode_getter = mode_getter
        self._frame_size_getter = frame_size_getter
        self._mode_poll_interval = 1.0
        self._mode_checked_at = 0.0
        self._mode_switched_at = 0.0
        self._low_latency = False
        self._decoder_kind = decoder_kind
        self._fake_block_after = int(fake_block_after)

        self._stale_timeout = float(stale_timeout)  # 子进程无新帧超过该秒数 = 卡死
        self._supervisor_interval = 0.25
        self._heartbeat_interval = 5.0

        self._running = False
        self._ctx = get_context("spawn")
        self._proc = None
        self._worker_gen = 0
        self._local_seq = 0

        self._ctrl_shm = None
        self._native_shm = None
        self._scaled_shm = None
        self._ctrl: Optional[ControlBlock] = None
        self._shm_names: dict = {}

        self._frame_queue = []   # 只需最近一帧，list 足够；保留 deque 语义由读取端保证
        self._native_queue = []
        self._lock = threading.Lock()
        self._supervisor_thread: Optional[threading.Thread] = None
        self._backend_switch_requested = False
        self._scale_x = 1.0
        self._scale_y = 1.0
        self._last_heartbeat_ts = 0.0
        self._last_restart_reason = ""

    # ---------- 生命周期 ----------
    def start(self):
        self._running = True
        self._alloc_shm()
        self._spawn_worker()
        self._supervisor_thread = threading.Thread(
            target=self._supervisor_loop, daemon=True, name="gluard-capture-supervisor")
        self._supervisor_thread.start()
        logger.info("[capture] stage=start kind=%s url=%s", self._decoder_kind, self.rtsp_url)

    def stop(self):
        self._running = False
        if self._ctrl is not None:
            try:
                self._ctrl.state = 2
            except Exception:
                pass
        proc = self._proc
        if proc is not None and proc.is_alive():
            proc.terminate()
            try:
                proc.join(timeout=2)
            except Exception:
                pass
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=1)
        if self._supervisor_thread:
            self._supervisor_thread.join(timeout=2)
        self._free_shm()
        logger.info("[capture] stage=stop gen=%d", self._worker_gen)

    def _alloc_shm(self):
        tag = uuid.uuid4().hex[:12]
        self._shm_names = {
            "ctrl": "gluard_ctrl_" + tag,
            "native": "gluard_native_" + tag,
            "scaled": "gluard_scaled_" + tag,
        }
        self._ctrl_shm = shared_memory.SharedMemory(name=self._shm_names["ctrl"],
                                                    create=True, size=CTRL_BYTES)
        self._native_shm = shared_memory.SharedMemory(name=self._shm_names["native"],
                                                      create=True, size=NATIVE_BUF_BYTES)
        self._scaled_shm = shared_memory.SharedMemory(name=self._shm_names["scaled"],
                                                      create=True, size=SCALED_BUF_BYTES)
        self._ctrl = ControlBlock.from_buffer(self._ctrl_shm.buf)
        self._ctrl.seq = 0
        self._ctrl.state = 0
        self._ctrl.worker_ts = 0.0
        self._ctrl.worker_gen = 0
        self._ctrl.want_w = self._frame_width
        self._ctrl.want_h = self._frame_height
        self._ctrl.want_low_latency = 0
        self._local_seq = 0
        with self._lock:
            self._frame_queue = []
            self._native_queue = []

    def _free_shm(self):
        self._ctrl = None
        for shm in (self._ctrl_shm, self._native_shm, self._scaled_shm):
            if shm is not None:
                try:
                    shm.close()
                    shm.unlink()
                except Exception:
                    pass
        self._ctrl_shm = self._native_shm = self._scaled_shm = None

    def _spawn_worker(self):
        from core.capture_worker import worker_main
        self._worker_gen += 1
        self._ctrl.worker_gen = self._worker_gen
        self._proc = self._ctx.Process(
            target=worker_main,
            args=(self._shm_names["ctrl"], self._shm_names["native"],
                  self._shm_names["scaled"], self.rtsp_url,
                  self._frame_width, self._frame_height, self.fps_target,
                  self._worker_gen, self._decoder_kind, self._fake_block_after,
                  self._stale_timeout, 1.0, 30.0),
            daemon=True,
            name="gluard-capture-worker-%d" % self._worker_gen,
        )
        self._proc.start()
        logger.info("[capture] stage=worker-spawn gen=%d pid=%s",
                    self._worker_gen, self._proc.pid)

    def _restart_worker(self, reason):
        logger.error("[capture] stage=worker-restart reason=%s gen=%d -> %d",
                     reason, self._worker_gen, self._worker_gen + 1)
        self._last_restart_reason = reason
        proc = self._proc
        if proc is not None and proc.is_alive():
            proc.kill()
            try:
                proc.join(timeout=1)
            except Exception:
                pass
        if self._ctrl is not None:
            self._ctrl.state = 0
            self._ctrl.worker_ts = 0.0
            # 关键：seq 必须归零，否则父进程 local_seq=0 会把上一进程的残留帧
            # 当新帧读出（表现为重启后短暂/持续显示旧画面）。
            self._ctrl.seq = 0
        self._local_seq = 0
        with self._lock:
            self._frame_queue = []
            self._native_queue = []
        time.sleep(0.2)
        if self._running:
            self._spawn_worker()

    # ---------- supervisor ----------
    def _supervisor_loop(self):
        while self._running:
            try:
                now = time.time()
                self._poll_config(now)
                self._sync_frames()
                self._check_worker(now)
                if now - self._last_heartbeat_ts >= self._heartbeat_interval:
                    self._last_heartbeat_ts = now
                    self._log_heartbeat(now)
            except Exception as e:  # noqa: BLE001  监控绝不影响主流程
                logger.debug("[capture] supervisor error: %s", e)
            time.sleep(self._supervisor_interval)

    def _poll_config(self, now):
        if now - self._mode_checked_at < self._mode_poll_interval:
            return
        self._mode_checked_at = now
        if self._mode_getter is not None:
            try:
                wanted_raw = self._mode_getter()
            except Exception:
                wanted_raw = None
            if wanted_raw is not None:
                wanted = bool(wanted_raw)
                if wanted != self._low_latency:
                    self._low_latency = wanted
                    self._mode_switched_at = now
                    logger.info("Capture mode switched -> low_latency=%s", wanted)
                if self._ctrl is not None:
                    self._ctrl.want_low_latency = 1 if wanted else 0
        if self._frame_size_getter is not None:
            try:
                sz = self._frame_size_getter()
            except Exception:
                sz = None
            if isinstance(sz, (tuple, list)) and len(sz) == 2 and self._ctrl is not None:
                try:
                    nw_, nh_ = int(sz[0]), int(sz[1])
                    if nw_ > 0 and nh_ > 0 and (nw_, nh_) != (self._frame_width, self._frame_height):
                        logger.info("Capture output size switched -> %dx%d", nw_, nh_)
                        self._frame_width, self._frame_height = nw_, nh_
                    self._ctrl.want_w = self._frame_width
                    self._ctrl.want_h = self._frame_height
                except (TypeError, ValueError):
                    pass

    def _sync_frames(self):
        """seqlock 读共享内存：只在 seq 变化且稳定时拷贝一帧，保持对象身份语义。"""
        if self._ctrl is None or self._scaled_shm is None or self._native_shm is None:
            return
        s1 = self._ctrl.seq
        if s1 == self._local_seq or s1 % 2 == 1 or s1 == 0:
            return
        sh, sw = self._ctrl.scaled_h, self._ctrl.scaled_w
        nh, nw = self._ctrl.native_h, self._ctrl.native_w
        if sh <= 0 or sw <= 0 or nh <= 0 or nw <= 0:
            return
        try:
            scaled = np.ndarray((sh, sw, 3), dtype=np.uint8,
                                buffer=self._scaled_shm.buf).copy()
            native = np.ndarray((nh, nw, 3), dtype=np.uint8,
                                buffer=self._native_shm.buf).copy()
        except Exception:
            return
        s2 = self._ctrl.seq
        if s2 != s1:  # 读到撕裂，下一轮重试
            return
        with self._lock:
            self._local_seq = s1
            self._scale_x = self._ctrl.scale_x
            self._scale_y = self._ctrl.scale_y
            self._frame_queue = [scaled]
            self._native_queue = [native]

    def _check_worker(self, now):
        if self._ctrl is None:
            return
        if self._backend_switch_requested:
            self._backend_switch_requested = False
            self._restart_worker("backend-switch-request")
            return
        proc = self._proc
        if proc is None or not proc.is_alive():
            self._restart_worker("worker-exited")
            return
        state = self._ctrl.state
        wt = self._ctrl.worker_ts
        if state == 2:
            msg = bytes(self._ctrl.err_msg).split(b"\x00", 1)[0].decode("utf-8", "replace")
            self._restart_worker("worker-error:%s" % msg[:80])
            return
        if wt and (now - wt) > self._stale_timeout:
            self._restart_worker("worker-stale(%.1fs)" % (now - wt))

    def _log_heartbeat(self, now):
        c = self._ctrl
        if c is None:
            return
        age = round(now - c.worker_ts, 1) if c.worker_ts else None
        alive = self._proc.is_alive() if self._proc else False
        stage = bytes(c.stage).split(b"\x00", 1)[0].decode("utf-8", "replace")
        logger.info(
            "[capture] stage=heartbeat gen=%d alive=%s pid=%s state=%d "
            "worker_ts_age=%s frames=%d local_seq=%d stage=%s q=%d/%d last_restart=%s",
            self._worker_gen, alive, self._proc.pid if self._proc else None,
            c.state, age, c.frames_read, self._local_seq, stage,
            len(self._frame_queue), len(self._native_queue), self._last_restart_reason or "-")

    # ---------- 对外接口（语义不变，pipeline/admin/main 零改动） ----------
    def get_latest_pair(self):
        # _sync_frames publishes the two shared-memory copies in one critical
        # section. Never combine the latest preview with a later native frame.
        with self._lock:
            if not self._frame_queue or not self._native_queue:
                return None
            return self._frame_queue[-1], self._native_queue[-1], self.get_native_is_rgb()

    def get_latest_frame(self) -> Optional[np.ndarray]:
        with self._lock:
            return self._frame_queue[-1] if self._frame_queue else None

    def get_frame_size(self) -> tuple:
        return (self._frame_width, self._frame_height)

    def get_latest_native(self) -> Optional[np.ndarray]:
        with self._lock:
            return self._native_queue[-1] if self._native_queue else None

    def get_scale_to_native(self) -> tuple:
        with self._lock:
            return self._scale_x, self._scale_y

    def get_native_is_rgb(self) -> bool:
        return True  # GPU 后端恒输出 RGB

    def get_backend_info(self) -> dict:
        return {"active": "gpu"}

    def request_backend_switch(self):
        """GPU-only：不再切换解码后端；置位让 supervisor 重建一次 worker（重新连接）。"""
        self._backend_switch_requested = True

    def is_connected(self) -> bool:
        if self._ctrl is None:
            return False
        wt = self._ctrl.worker_ts
        return bool(wt and (time.time() - wt) < self._stale_timeout)

    def get_capture_mode(self) -> dict:
        frames = int(self._ctrl.frames_read) if self._ctrl is not None else 0
        return {
            "low_latency": bool(self._low_latency),
            "mode_checked_at": self._mode_checked_at,
            "mode_switched_at": self._mode_switched_at,
            "frames_read": frames,
        }
