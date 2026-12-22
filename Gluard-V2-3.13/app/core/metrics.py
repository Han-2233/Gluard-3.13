# -*- coding: utf-8 -*-
"""进程级性能监控（零第三方依赖，基于 Linux /proc；非 Linux 自动降级）。

提供两类能力：
1) 实时系统 / 进程指标快照：CPU%、内存、交换、负载、磁盘、进程 CPU/RSS TopN，
   以及本服务自身的健康（摄像头连接、采集模式、WS 客户端数、累计帧数等）。
2) 卡顿（freeze）侦探：在独立线程用「心跳间隙」检测本进程被卡住多久，
   并记录卡顿前后快照，自动推断「谁在卡顿期间吃掉了 CPU / 是不是流中断」。
   这正好用于定位用户反馈的「服务器不定期 ~10 秒卡死一次」。

所有读取都加异常保护，绝不因监控异常影响业务线程 / 事件循环。
"""
import os
import shutil
import subprocess
import time
import threading
import logging
from collections import deque

logger = logging.getLogger(__name__)

_IS_LINUX = os.path.isdir("/proc")
try:
    _CLK_TCK = os.sysconf("SC_CLK_TCK") or 100
except Exception:  # noqa: BLE001
    _CLK_TCK = 100


def _read_file(path, default=""):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except Exception:  # noqa: BLE001
        return default


class MetricsCollector:
    def __init__(self, history_max=600, freeze_threshold=2.0):
        self.history_max = history_max
        self.freeze_threshold = freeze_threshold
        self._lock = threading.RLock()
        self._running = False
        self._started = False
        self._collect_thread = None
        self._watchdog_thread = None
        self._heartbeat_thread = None
        self.history = deque(maxlen=history_max)
        self.freeze_events = deque(maxlen=200)
        self._tick = time.time()
        self._prev_cpu = None            # (idle, total, t)
        self._prev_procs = {}            # pid -> (ticks, t)
        self._last_snapshot = None
        self._freeze_active = False
        self._freeze_start = 0.0
        self._freeze_cooldown = 0.0
        self._freeze_before = None
        self.server_pid = os.getpid()
        self.available = _IS_LINUX
        # GPU 采样通道："pynvml"（快，含编解码占用）/ "nvidia_smi"（子进程降级）/ None（无 GPU 监控）
        self._gpu_mode = None
        self._nvml = None
        self._nvml_handle = None

    # ---------- 生命周期 ----------
    def start(self):
        if self._started:
            return
        self._started = True
        self._running = True
        self._collect_thread = threading.Thread(
            target=self._collect_loop, daemon=True, name="metrics-collect")
        self._collect_thread.start()
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, daemon=True, name="metrics-heartbeat")
        self._heartbeat_thread.start()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop, daemon=True, name="metrics-watchdog")
        self._watchdog_thread.start()
        logger.info("MetricsCollector started (linux=%s)", self.available)

    def stop(self):
        self._running = False

    # ---------- 心跳 / 看门狗（卡顿侦探）----------
    def _heartbeat_loop(self):
        while self._running:
            self._tick = time.time()
            time.sleep(0.1)

    def _watchdog_loop(self):
        while self._running:
            time.sleep(0.2)
            try:
                now = time.time()
                gap = now - self._tick
                if gap > self.freeze_threshold and now > self._freeze_cooldown:
                    if not self._freeze_active:
                        with self._lock:
                            self._freeze_before = self._last_snapshot
                        self._freeze_active = True
                        # 心跳本应 0.1s 一次，缺口扣除估算误差得到真实起点
                        self._freeze_start = now - max(0.0, gap - 0.3)
                elif gap <= self.freeze_threshold * 0.6 and self._freeze_active:
                    duration = now - self._freeze_start
                    with self._lock:
                        before = self._freeze_before
                        after = self._last_snapshot
                    self._record_freeze(self._freeze_start, duration, before, after)
                    self._freeze_active = False
                    self._freeze_cooldown = now + max(duration, 5.0)
            except Exception:  # noqa: BLE001
                pass

    def _record_freeze(self, start, duration, before, after):
        try:
            suspect = None
            if before and after:
                bp = {p["pid"]: p for p in (before.get("top_procs") or [])}
                ap = {p["pid"]: p for p in (after.get("top_procs") or [])}
                best = None
                for pid, p in ap.items():
                    b = bp.get(pid)
                    if not b:
                        continue
                    dsec = (p["ticks"] - b["ticks"]) / _CLK_TCK
                    if best is None or dsec > best[1]:
                        best = (p, dsec)
                if best and best[1] > 0.3 * duration:
                    suspect = {
                        "pid": best[0]["pid"],
                        "name": best[0]["name"],
                        "cmd": best[0].get("cmd", ""),
                        "cpu_sec": round(best[1], 2),
                    }
            cpu_before = (before or {}).get("cpu", {}).get("percent") if before else None
            cpu_after = (after or {}).get("cpu", {}).get("percent") if after else None
            cam = (before or {}).get("cam") if before else None
            cam_connected = cam.get("connected") if isinstance(cam, dict) else None
            if suspect:
                note = "CPU 密集型卡顿：卡顿期间有进程持续占用 CPU"
            elif cam_connected is False:
                note = "疑似流/网络中断（摄像头掉线，无 CPU 占用尖峰）"
            else:
                note = "未知原因（可能是 I/O 阻塞 / 锁等待 / 外部依赖超时）"
            ev = {
                "start": round(start, 3),
                "duration": round(duration, 2),
                "suspect": suspect,
                "system_cpu_before": cpu_before,
                "system_cpu_after": cpu_after,
                "cam_connected": cam_connected,
                "note": note,
            }
            with self._lock:
                self.freeze_events.append(ev)
            logger.warning("Freeze detected: %.1fs, suspect=%s, note=%s",
                           duration, (suspect or {}).get("name"), note)
        except Exception as e:  # noqa: BLE001
            logger.debug("freeze record error: %s", e)

    # ---------- 采集循环 ----------
    def _collect_loop(self):
        while self._running:
            try:
                snap = self._sample()
                with self._lock:
                    self.history.append(snap)
                    self._last_snapshot = snap
            except Exception as e:  # noqa: BLE001
                logger.debug("metrics sample error: %s", e)
            time.sleep(1.0)

    def _sample(self):
        now = time.time()
        cpu = self._read_cpu()
        mem = self._read_mem()
        load = self._read_load()
        disks = self._read_disks()
        procs, self._prev_procs = self._read_procs(now, self._prev_procs)
        cam = self._read_cam_health()
        gpu = self._read_gpu()
        return {
            "ts": now,
            "cpu": cpu,
            "mem": mem,
            "load": load,
            "disks": disks,
            "proc_count": len(procs),
            "top_procs": procs[:14],
            "self": self._self_info(procs),
            "cam": cam,
            "gpu": gpu,
        }

    # ---------- 各指标读取（均带降级）----------
    def _read_cpu(self):
        if not self.available:
            return {"percent": None, "available": False}
        txt = _read_file("/proc/stat")
        total_line = ""
        for ln in txt.splitlines():
            if ln.startswith("cpu ") and len(ln) > 3 and ln[3] == " ":
                total_line = ln
                break
        if not total_line:
            return {"percent": None, "available": True}
        parts = total_line.split()[1:]
        vals = [int(x) for x in parts]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        with self._lock:
            prev = self._prev_cpu
            self._prev_cpu = (idle, total, time.time())
        percent = None
        if prev:
            d_idle = idle - prev[0]
            d_total = total - prev[1]
            if d_total > 0:
                percent = max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0))
        return {"percent": round(percent, 1) if percent is not None else None,
                "available": True}

    def _read_mem(self):
        if not self.available:
            return {"available": False}
        txt = _read_file("/proc/meminfo")
        d = {}
        for ln in txt.splitlines():
            if ":" in ln:
                k, v = ln.split(":", 1)
                v = v.strip().split()
                if v:
                    try:
                        d[k] = int(v[0])          # 单位 kB
                    except ValueError:
                        pass
        total = d.get("MemTotal", 0)
        avail = d.get("MemAvailable", d.get("MemFree", 0))
        used = total - avail
        swap_total = d.get("SwapTotal", 0)
        swap_free = d.get("SwapFree", 0)
        return {
            "available": True,
            "total_mb": round(total / 1024, 1),
            "used_mb": round(used / 1024, 1),
            "avail_mb": round(avail / 1024, 1),
            "free_mb": round(d.get("MemFree", 0) / 1024, 1),
            "percent": round(used / total * 100, 1) if total else None,
            "swap_total_mb": round(swap_total / 1024, 1),
            "swap_used_mb": round((swap_total - swap_free) / 1024, 1),
        }

    def _read_load(self):
        if not self.available:
            return None
        parts = _read_file("/proc/loadavg").split()
        if len(parts) >= 3:
            try:
                return [float(parts[0]), float(parts[1]), float(parts[2])]
            except ValueError:
                return None
        return None

    def _read_disks(self):
        out = []
        for m in ["/", os.getcwd()]:
            try:
                st = os.statvfs(m)
                total = st.f_blocks * st.f_frsize
                free = st.f_bfree * st.f_frsize
                used = total - free
                pct = round(used / total * 100, 1) if total else 0
                out.append({
                    "mount": m,
                    "total_gb": round(total / 1024 ** 3, 1),
                    "used_gb": round(used / 1024 ** 3, 1),
                    "percent": pct,
                })
            except Exception:  # noqa: BLE001
                pass
        return out

    def _read_procs(self, now, prev_procs):
        if not self.available:
            return [], prev_procs
        procs = []
        ncpu = os.cpu_count() or 1
        try:
            names = os.listdir("/proc")
        except Exception:  # noqa: BLE001
            return [], prev_procs
        for name in names:
            if not name.isdigit():
                continue
            pid = int(name)
            try:
                stat = _read_file("/proc/%d/stat" % pid)
                if not stat:
                    continue
                ri = stat.rfind(")")
                if ri < 0:
                    continue
                after = stat[ri + 1:].split()
                if len(after) < 18:
                    continue
                utime = int(after[11])
                stime = int(after[12])
                num_threads = int(after[17])
                comm = stat[stat.index("(") + 1:ri][:40]
                rss_kb = 0
                sf = _read_file("/proc/%d/status" % pid)
                for ln in sf.splitlines():
                    if ln.startswith("VmRSS:"):
                        try:
                            rss_kb = int(ln.split()[1])
                        except (ValueError, IndexError):
                            pass
                        break
                ticks = utime + stime
                prev = prev_procs.get(pid)
                cpu_pct = None
                if prev:
                    dt = now - prev[1]
                    if dt > 0:
                        cpu_pct = (ticks - prev[0]) / dt / ncpu * 100.0
                        cpu_pct = max(0.0, min(100.0 * ncpu, cpu_pct))
                procs.append({
                    "pid": pid, "name": comm, "state": after[0],
                    "cpu_pct": None if cpu_pct is None else round(cpu_pct, 1),
                    "rss_mb": round(rss_kb / 1024, 1),
                    "threads": num_threads, "ticks": ticks,
                    "is_self": pid == self.server_pid,
                })
                prev_procs[pid] = (ticks, now)
            except Exception:  # noqa: BLE001
                continue
        # 清理长时间未出现的进程，避免字典无限增长
        if len(prev_procs) > 2000:
            prev_procs = {k: v for k, v in prev_procs.items() if (now - v[1]) < 120}
        procs.sort(key=lambda p: (p["cpu_pct"] is None, -(p["cpu_pct"] or 0)))
        # 仅为 Top 进程读取命令行（减少 /proc 读取量）
        for p in procs[:14]:
            try:
                c = _read_file("/proc/%d/cmdline" % p["pid"]).replace("\x00", " ").strip()
                p["cmd"] = c[:140]
            except Exception:  # noqa: BLE001
                p["cmd"] = ""
        return procs, prev_procs

    def _self_info(self, procs):
        for p in procs:
            if p["is_self"]:
                return {"pid": p["pid"], "cpu_pct": p["cpu_pct"],
                        "rss_mb": p["rss_mb"], "threads": p["threads"]}
        return {"pid": self.server_pid}

    # ---------- GPU 读取（pynvml 优先 / nvidia-smi 子进程降级，均带异常保护）----------
    def _detect_gpu_mode(self):
        try:
            import pynvml  # noqa: F401
            return "pynvml"
        except Exception:  # noqa: BLE001
            pass
        try:
            if shutil.which("nvidia-smi"):
                return "nvidia_smi"
        except Exception:  # noqa: BLE001
            pass
        return None

    def _read_gpu(self):
        if not self._gpu_mode:
            self._gpu_mode = self._detect_gpu_mode()
        if self._gpu_mode == "pynvml":
            return self._read_gpu_pynvml()
        if self._gpu_mode == "nvidia_smi":
            return self._read_gpu_smi()
        return {"available": False}

    def _read_gpu_pynvml(self):
        try:
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")   # pynvml FutureWarning 不进业务日志
                import pynvml
            if self._nvml is None:
                pynvml.nvmlInit()
                self._nvml = pynvml
                self._nvml_handle = pynvml.nvmlDeviceGetHandleByIndex(0)
            h = self._nvml_handle
            util = self._nvml.nvmlDeviceGetUtilizationRates(h)
            mi = self._nvml.nvmlDeviceGetMemoryInfo(h)
            temp = self._nvml.nvmlDeviceGetTemperature(h, self._nvml.NVML_TEMPERATURE_GPU)
            try:
                fan = self._nvml.nvmlDeviceGetFanSpeed(h)
            except Exception:  # noqa: BLE001
                fan = None

            def _clamp(v):
                # 本驱动返回 (利用率%, 采样周期µs)：取[0]；再做 0~100 保护
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    return None
                return v if 0 <= v <= 100 else None

            enc = dec = None
            try:
                enc = _clamp(self._nvml.nvmlDeviceGetEncoderUtilization(h)[0])
            except Exception:  # noqa: BLE001
                pass
            try:
                dec = _clamp(self._nvml.nvmlDeviceGetDecoderUtilization(h)[0])
            except Exception:  # noqa: BLE001
                pass
            try:
                name = self._nvml.nvmlDeviceGetName(h)
                name = name.decode() if isinstance(name, bytes) else str(name)
            except Exception:  # noqa: BLE001
                name = ""
            return {
                "available": True, "source": "pynvml", "name": name,
                "gpu_percent": util.gpu,
                "mem_used_mb": round(mi.used / 1024 ** 2, 0),
                "mem_total_mb": round(mi.total / 1024 ** 2, 0),
                "temp_c": temp,
                "fan_pct": fan,
                "enc_percent": enc, "dec_percent": dec,
            }
        except Exception as e:  # noqa: BLE001  NVML 会话损坏时重建一次
            logger.debug("pynvml read error: %s", e)
            self._nvml = None
            self._nvml_handle = None
            self._gpu_mode = None
            return {"available": False}

    def _read_gpu_smi(self):
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,"
                                "temperature.gpu,fan.speed",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3)
            fields = (out.stdout or "").strip().splitlines()
            if not fields or not fields[0]:
                return {"available": False}
            p = [x.strip() for x in fields[0].split(",")]
            def _f(i):
                try:
                    v = float(p[i])
                    return int(v) if v == int(v) else v
                except (ValueError, IndexError):
                    return None
            return {
                "available": True, "source": "nvidia-smi", "name": "",
                "gpu_percent": _f(0),
                "mem_used_mb": _f(1),
                "mem_total_mb": _f(2),
                "temp_c": _f(3),
                "fan_pct": _f(4),
                "enc_percent": None, "dec_percent": None,
            }
        except Exception:  # noqa: BLE001
            return {"available": False}

    def _read_cam_health(self):
        try:
            import sys
            mod = sys.modules.get("main")
            pipeline = getattr(mod, "pipeline", None) if mod else None
            if pipeline is None or getattr(pipeline, "video_ingest", None) is None:
                return {"available": False}
            vi = pipeline.video_ingest
            connected = vi.is_connected()
            last_ok = getattr(vi, "_last_ok", 0.0)
            stale = max(0.0, time.time() - last_ok) if last_ok else None
            mode = vi.get_capture_mode()
            ws = 0
            try:
                from api.ws_stream import ws_manager
                ws = len(getattr(ws_manager, "active", []))
            except Exception:  # noqa: BLE001
                pass
            running = bool(getattr(pipeline, "_running", False))
            backend = None
            try:
                backend = vi.get_backend_info().get("active")
            except Exception:  # noqa: BLE001
                backend = None
            return {
                "available": True,
                "connected": connected,
                "stale_sec": round(stale, 1) if stale is not None else None,
                "low_latency": bool(mode.get("low_latency")),
                "frames_read": mode.get("frames_read"),
                "ws_clients": ws,
                "running": running,
                "decode_backend": backend,
            }
        except Exception:  # noqa: BLE001
            return {"available": False}


# 全局单例：lifespan 里 start()，路由里读取。
metrics_collector = MetricsCollector()
