import time
import json
import threading
import asyncio
import logging
from datetime import datetime
from typing import Dict, List, Optional

import cv2
import numpy as np

from config import settings
from core.video_ingest import VideoIngest, read_capture_low_latency, read_capture_frame_size
from core.pose_estimator import PoseEstimator, SKELETON
from core.camera_level import Level
from core.native_pose import for_preview
from core.crossing_tracker import CrossingTracker
from core.gluard36.adapter import TrackMotion, profile
from core.face_recognizer import FaceRecognizer
from core.identity_binder import IdentityBinder

logger = logging.getLogger(__name__)

# 不同 track 用不同 BGR 颜色，方便主页区分多人
_TRACK_COLORS = [
    (0, 200, 255), (0, 255, 128), (255, 128, 0), (200, 0, 255),
    (0, 255, 255), (255, 80, 80), (80, 255, 80), (255, 200, 0),
]


def _track_color(track_id: int):
    return _TRACK_COLORS[(track_id - 1) % len(_TRACK_COLORS)]


class Pipeline:
    """处理管线。

    M1 地基阶段：仅串联 RTSP 采集，提供原始帧（供 /video/stream 与 /api/status）。
    后续里程碑在此叠加：
      M2 YOLO-pose 多人骨骼 + 多目标跟踪
      M3 按人运动分析 + 每人卡路里
      M4 异步身份层（InsightFace + 身份绑定 + 待认领数据池）
    """

    def __init__(self):
        self.camera_level = Level()
        self.video_ingest = VideoIngest(
            rtsp_url=settings.RTSP_URL,
            frame_width=settings.FRAME_WIDTH,
            frame_height=settings.FRAME_HEIGHT,
            fps_target=settings.FPS_TARGET,
            # 后台「视频设置 → 低延迟采集」开关：采集线程每秒热读取，默认关闭=原逻辑
            mode_getter=read_capture_low_latency,
            # 后台「视频设置 → 输出分辨率」开关：采集线程每秒热读取，默认 1920×1080（config）
            frame_size_getter=read_capture_frame_size,
        )
        # YOLO-pose 多人感知（M2）。模型缺失时不阻断服务，仅记录并降级为原始帧流。
        self.pose_estimator: Optional[PoseEstimator] = None
        try:
            self.pose_estimator = PoseEstimator(
                model_path=settings.YOLO_POSE_MODEL,
                img_size=settings.YOLO_IMG_SIZE,
                conf_threshold=settings.YOLO_CONF_THRESHOLD,
                iou_threshold=settings.YOLO_IOU_THRESHOLD,
                max_persons=settings.YOLO_MAX_PERSONS,
                providers=settings.ORT_PROVIDERS,
            )
        except Exception as e:
            logger.warning(f"YOLO-pose 未就绪，M2 骨骼叠加暂不可用: {e}")
        self.tracker = CrossingTracker(
            iou_threshold=settings.TRACK_IOU_THRESHOLD,
            max_age=settings.TRACK_MAX_AGE,
            centroid_threshold=settings.TRACK_CENTROID_THRESHOLD,
        )
        # 按 track 分桶的运动分析与卡路里状态（M3）
        self._motion_lock = threading.RLock()
        self._analyzers: Dict[int, TrackMotion] = {}
        self._entries = {}
        self._members = {}  # per-session verified member totals, not pose history
        self._session_kcal = 0.
        self._session_start = time.time()

        # 异步身份层（M4）：InsightFace 低频识别 + 人脸↔人体绑定，模型缺失时降级关闭
        self.face_recognizer = None
        self.binder = None
        try:
            self.face_recognizer = FaceRecognizer(
                model_name=settings.FACE_MODEL_NAME,
                model_root=settings.FACE_MODEL_ROOT,
                providers=settings.ORT_PROVIDERS,
                det_threshold=settings.FACE_DET_THRESHOLD,
                match_threshold=settings.FACE_MATCH_THRESHOLD,
                max_num=settings.FACE_MAX_NUM,
                det_size=settings.FACE_DET_SIZE,
                min_bbox=settings.FACE_MIN_BBOX,
                crop_head_ratio=settings.FACE_CROP_HEAD_RATIO,
                crop_pad=settings.FACE_CROP_PAD,
            )
            self.binder = IdentityBinder(
                self.face_recognizer,
                guest_match_threshold=settings.GUEST_CLUSTER_THRESHOLD,
            )
        except Exception as e:
            logger.warning(f"身份层初始化失败，已降级关闭: {e}")
        self._flush_ts = time.time()
        self._other_sample_ts: Dict[int, float] = {}   # tid -> 上次沉淀 other 样本时间（限频）
        self._pos_last_ts: Dict[int, float] = {}       # tid -> 上次位置采样时间（限频）
        self._pos_buffer: List[Dict] = []              # 待落库的位置点

        self._broadcast_queue: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._identity_thread: Optional[threading.Thread] = None
        self._identity_stop = threading.Event()
        self._latest_result: Optional[Dict] = None
        self._snapshot = None
        self._latest_jpeg: Optional[bytes] = None  # 共享编码缓存：每帧只压一次，所有 /video/stream 客户端共用
        self._jpeg_lock = threading.Lock()  # 保护 _latest_jpeg 读写（管线线程写、推流协程读）
        # WebRTC 共享帧池：每帧把带框帧存入此处，CameraTrack 逐 peer 取最新帧交给 aiortc 编码
        self._latest_annotated: Optional[np.ndarray] = None
        self._ann_lock = threading.Lock()
        self._last_frame = None   # 上次已处理的帧对象（身份去重，避免同一帧反复推理刷 GPU）
        self._lock = threading.Lock()
        self._jpeg_backend_cache: Optional[str] = None  # 推流后端缓存（带 TTL，避免每帧查库）
        self._jpeg_backend_ts: float = 0.0

    def load_faces_from_db(self, users: List[Dict]):
        """users: [{id, name, weight_kg, embedding(bytes)}] 启动时载入已注册人脸。"""
        if self.face_recognizer:
            self.face_recognizer.load_registered_faces(users)
        if self.binder:
            self.binder.load_user_cache(users)

    def load_guests_from_db(self, guests: List[Dict]):
        """guests: [{id, embedding(np)}] 启动时载入未归户 guest，避免重启后重复建。"""
        if self.binder:
            self.binder.load_existing_guests(guests)

    def set_broadcast(self, queue: asyncio.Queue, loop: asyncio.AbstractEventLoop):
        self._broadcast_queue = queue
        self._loop = loop

    def start(self):
        self.video_ingest.start()
        self._running = True
        self._thread = threading.Thread(target=self._process_loop, daemon=True)
        self._thread.start()
        if self.binder and self.face_recognizer and self.face_recognizer.available:
            self._identity_stop.clear()
            self._identity_thread = threading.Thread(target=self._identity_loop, daemon=True)
            self._identity_thread.start()
        logger.info("Pipeline started (M4: + async identity layer)")

    def stop(self):
        self._running = False
        self._identity_stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        if self._identity_thread:
            self._identity_thread.join(timeout=5)
        self.video_ingest.stop()
        if not self._flush_to_db({"timestamp": time.time()}):
            logger.error("Uncommitted exercise data at shutdown")
        if self.pose_estimator:
            self.pose_estimator.release()
        if self.face_recognizer:
            self.face_recognizer.release()
        logger.info("Pipeline stopped")

    def get_latest_result(self) -> Optional[Dict]:
        with self._lock:
            return self._latest_result

    def get_frame_as_jpeg(self) -> Optional[bytes]:
        # 返回共享编码缓存（已由 _process_loop 每帧编码一次）；无缓存时回退实时编码，避免空流
        with self._jpeg_lock:
            cached = self._latest_jpeg
        if cached is not None:
            return cached
        # 兜底：管线尚未产出首帧时实时编码一帧（极少触发，仅防空流）
        with self._lock:
            snap, result = self._snapshot, self._latest_result
        frame = snap[0] if snap else self.video_ingest.get_latest_frame()
        if frame is None:
            return None
        if result and result.get("persons"):
            frame = self._draw_persons(frame.copy(), result["persons"])
        _, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
        return buf.tobytes()

    def get_latest_annotated(self) -> Optional[np.ndarray]:
        """WebRTC 用：返回最近一帧带框（骨骼/ID）的 BGR 帧，无则 None。

        由 _process_loop 每帧更新（管线线程写），CameraTrack.recv 读取（事件循环线程）。
        仅替换引用，约定：读取方立即复制到 av.VideoFrame，不长期持有该 numpy 引用。
        """
        with self._ann_lock:
            return self._latest_annotated

    def _is_mjpeg_backend(self) -> bool:
        """当前推流后端是否为 MJPEG。仅 MJPEG 模式才需要每帧压 JPEG 供 /video/stream 使用。

        带 3s TTL 缓存，避免每帧都查库。WebRTC 模式由 NVENC 直出 H.264，JPEG 无人消费。
        """
        now = time.time()
        if self._jpeg_backend_cache is not None and (now - self._jpeg_backend_ts) < 3.0:
            return self._jpeg_backend_cache == "mjpeg"
        try:
            from models import get_stream_backend
            val = get_stream_backend()
        except Exception:
            val = None
        self._jpeg_backend_cache = val
        self._jpeg_backend_ts = now
        return val == "mjpeg"

    def _process_loop(self):
        while self._running:
            try:
                pair = self.video_ingest.get_latest_pair()
                if pair is None:
                    time.sleep(0.01)
                    continue
                frame, native, rgb = pair
                # 新帧守卫：采集未产出新帧时不重复推理（降 GPU 占用 + 保证角度时序按真实帧节淘）
                if frame is self._last_frame:
                    time.sleep(0.004)
                    continue

                ts = time.time()
                # 实时层：YOLO-pose -> 多目标跟踪 -> 每人运动分析 + 卡路里
                roll = self.camera_level.observe(native, rgb=rgb)
                detections = self.pose_estimator.estimate(native, rgb=rgb, refine=True) if self.pose_estimator is not None else []
                with self._motion_lock:
                    tracks = self.tracker.update(detections, ts=ts, frame=native)
                    if roll is not None:
                        for tr in tracks:
                            tr["camera_roll"] = roll
                    raw = self.analyze_tracked(tracks, ts, image_size=(native.shape[1],native.shape[0]))
                    result = for_preview(raw, native.shape, frame.shape)
                    persons = result["persons"]
                    with self._lock:
                        self._snapshot = (frame, native, rgb, raw)
                        self._latest_result = result

                self._push_broadcast(result)

                # 标记本帧已处理（身份引用），下一轮若还是同一对象则跳过
                self._last_frame = frame

                # 共享帧池：每帧把带框帧存入此处，CameraTrack 取最新帧交给 aiortc/NVENC 编 H.264
                try:
                    annotated = self._draw_persons(frame.copy(), persons) if persons else frame
                    with self._ann_lock:
                        self._latest_annotated = annotated
                    # 仅 MJPEG 推流模式需要每帧 JPEG（/video/stream 端点用）；
                    # WebRTC 模式由 NVENC 直出 H.264，此 JPEG 无人消费，跳过以省 CPU
                    if self._is_mjpeg_backend():
                        _, buf = cv2.imencode('.jpg', annotated, [cv2.IMWRITE_JPEG_QUALITY, 70])
                        with self._jpeg_lock:
                            self._latest_jpeg = buf.tobytes()
                except Exception as _je:
                    logger.warning(f"共享编码失败: {_je}")

                # 周期性落库（每 ~30s 一份快照，按 track 存增量）
                if ts - self._flush_ts >= 30.0:
                    with self._motion_lock:
                        if ts >= self._flush_ts + 30:
                            self._flush_to_db(result)
                            self._flush_ts = ts

            except Exception as e:
                logger.error(f"Pipeline error: {e}", exc_info=True)
                time.sleep(0.1)

    def _identity_loop(self):
        """异步身份线程：低频抓帧做人脸识别，只更新未绑定 track，不阻塞实时层。"""
        interval = settings.FACE_INTERVAL_SEC
        while not self._identity_stop.is_set():
            self._identity_stop.wait(interval)
            if self._identity_stop.is_set():
                break
            try:
                with self._lock:
                    snap = self._snapshot
                if snap is None:
                    continue
                _, frame, frame_is_rgb, res = snap
                if time.time() - res["timestamp"] > .5:
                    continue
                persons = [p for p in res["persons"] if p.get("identity_safe", True)]
                if persons:
                    self.binder.process(frame, persons, frame_is_rgb=frame_is_rgb)
            except Exception as e:
                logger.debug(f"Identity loop error: {e}")

    def analyze_tracked(self, tracked, ts, image_size=None):
        """Keep V2 identity and tracking. Run exactly one camera workout per owner."""
        with self._motion_lock:
            people = []
            released = set()
            active_ids = {p["track_id"] for p in tracked}
            bindings = {i: self.binder.get_binding(i) if self.binder else {} for i in active_ids}
            # A verified member may only own a single active track. Prefer the
            # existing visible owner, else wait for conflicting bindings to clear.
            claims = {}
            for q in tracked:
                uid = bindings[q["track_id"]].get("user_id")
                if uid is not None and q.get("confirmed", True) and not q.get("age"):
                    claims.setdefault(uid, set()).add(q["track_id"])
            for p in tracked:
                tid = p["track_id"]
                state = self._analyzers.get(tid)
                if not p.get("confirmed", True):
                    continue
                fresh = p.get("age", 0) == 0 and not p.get("ambiguous")
                if not fresh and (state is None or state.workout.meter.locked):
                    continue
                binding = bindings[tid]
                uid = binding.get("user_id")
                if uid is not None and len(claims.get(uid, ()))>1:
                    prior = self._members.get(uid)
                    if not prior or prior[0] != tid:
                        released.add(tid)
                        if state is not None:
                            state.step(dict(p, ambiguous=True), ts, False, self._entries)
                        continue
                if state is None or (fresh and (state.workout.meter.locked or state.owner != profile(binding))):
                    if state is not None:
                        self._other_sample_ts.pop(tid,None)
                        self._pos_last_ts.pop(tid,None)
                    state = TrackMotion(binding,settings.MOTION_WINDOW_SIZE,
                                        settings.MOTION_CONF_THRESHOLD)
                    old = self._members.get(uid)
                    if old and old[0] != tid and old[1] == state.owner:
                        state.restore(old[2])
                    self._analyzers[tid] = state
                person, delta = state.step(p,ts,fresh,self._entries)
                self._session_kcal += delta
                if fresh and uid is not None and not state.workout.meter.locked:
                    self._members[uid] = (tid,state.owner,state.snapshot())
                if state.workout.meter.locked:
                    # A verified displacement closes only this segment. Drop
                    # its binding using V2's normal leave/reacquire path.
                    released.add(tid)
                    continue
                if person is not None:
                    self._maybe_sample_position(tid,p["bbox"],binding,ts,image_size)
                    person["identity_safe"] = p.get("identity_safe", True)
                    person["name"] = binding.get("name")
                    people.append(person)
            self._prune(active_ids)
            if self.binder:
                self.binder.prune(active_ids - released)
            return dict(timestamp=ts,persons=people,room=dict(
                person_count=len(people),total_calories=round(self._session_kcal,6),
                session_duration_sec=max(0,int(ts-self._session_start))))

    def _flush_to_db(self, result):
        # Keep the original schema. The batch includes finished tracks, even
        # when the room is empty. Only a committed batch can be discarded.
        with self._motion_lock:
            if not self._entries and not self._pos_buffer and not result.get("persons"):
                return True
            db = None
            sample_times = self._other_sample_ts.copy()
            try:
                from database import SessionLocal
                from models import (SessionLog, ExerciseRecord, UnknownActivitySample, PositionSample)
                db = SessionLocal()
                stamp = datetime.fromtimestamp
                end = result["timestamp"]
                entries = self._entries
                ids = {k[0] for k in entries} | {p["track_id"] for p in result.get("persons",[])}
                start = min([self._flush_ts]+[a.start for a in entries.values()])
                sess = SessionLog(start_time=stamp(start),end_time=stamp(end),
                                  person_count=len(ids),
                                  total_calories=sum(a.kcal for a in entries.values()))
                db.add(sess)
                db.flush()
                for (tid,uid,gid,action), a in entries.items():
                    db.add(ExerciseRecord(
                        user_id=uid,guest_id=gid,track_id=tid,session_id=sess.id,
                        exercise_type=action,start_time=stamp(a.start),end_time=stamp(a.end),
                        duration_sec=a.seconds,calories_burned=a.kcal,rep_count=a.reps,
                        intensity_level="high" if a.intensity>.6 else "medium" if a.intensity>.3 else "low",
                    ))
                for p in result.get("persons",[]):
                    m = p["motion"]
                    if m["exercise_type"]=="other" and m["state"] in ("unknown","move"):
                        self._maybe_sediment_other(db,p,UnknownActivitySample,datetime.utcnow())
                for d in self._pos_buffer:
                    db.add(PositionSample(
                        user_id=d["user_id"],guest_id=d["guest_id"],track_id=d["track_id"],
                        ts=d["ts"],x_norm=d["x"],y_norm=d["y"],w_norm=d["w"],h_norm=d["h"],
                    ))
                db.commit()
                entries.clear()
                self._pos_buffer.clear()
                return True
            except Exception:
                if db:
                    db.rollback()
                self._other_sample_ts = sample_times
                logger.exception("Motion batch retained for retry")
                return False
            finally:
                if db:
                    db.close()

    def _maybe_sediment_other(self, db, p: Dict, SampleModel, now):
        """四级兜底第③级：将 other 片段的关节角度时序写入 unknown_activity_samples（存特征）。"""
        from datetime import timedelta
        tid = p["track_id"]
        analyzer = self._analyzers.get(tid)
        if analyzer is None:
            return
        series = analyzer.get_angle_series()
        n = max((len(v) for v in series.values()), default=0)
        # 需足够时序点且确有活动才沉淀，避免静态噪声污染训练集
        if n < 15 or p["motion"]["intensity_score"] <= 0.05:
            return
        if time.time() - self._other_sample_ts.get(tid, 0.0) < 60.0:
            return  # 限频：同一 track 每 60s 至多一条
        self._other_sample_ts[tid] = time.time()
        db.add(SampleModel(
            user_id=p.get("user_id"), guest_id=p.get("guest_id"),
            start_time=now - timedelta(seconds=30), end_time=now,
            joint_angle_series=json.dumps(series),
            intensity_score=p["motion"]["intensity_score"],
        ))

    def reset_session(self):
        with self._motion_lock:
            if not self._flush_to_db({"timestamp": time.time()}):
                raise RuntimeError("运动记录未能保存，已保留当前会话")
            self._reset_session()

    def _reset_session(self):
        """重置本场会话：清空按 track 的实时累计与跟踪/绑定，会话计时归零。"""
        ts = time.time()
        self._analyzers.clear()
        self._members.clear()
        if getattr(self.pose_estimator,"recovery",None):
            self.pose_estimator.recovery.reset()
        self._session_kcal = 0.
        self._other_sample_ts.clear()
        self._pos_last_ts.clear()
        self._pos_buffer.clear()
        self._last_frame = None
        self._session_start = ts
        self._flush_ts = ts
        if self.tracker:
            try:
                self.tracker.reset()
            except Exception:
                pass
        if self.binder:
            self.binder.prune(set())
        with self._lock:
            self._latest_result = self._snapshot = None
        logger.info("Session reset")

    def _maybe_sample_position(self, tid: int, bbox, binding: Dict, ts: float, image_size=None):
        """已绑定身份(user/guest)的人，每 N 秒采一个画面位置点入缓冲（随快照落库）。"""
        if not (binding.get("user_id") or binding.get("guest_id")):
            return
        if ts - self._pos_last_ts.get(tid, 0.0) < settings.TRAJECTORY_SAMPLE_SEC:
            return
        self._pos_last_ts[tid] = ts
        x, y, w, h = bbox
        fw, fh = image_size or self.video_ingest.get_frame_size()
        fw = float(fw or 1); fh = float(fh or 1)
        self._pos_buffer.append({
            "user_id": binding.get("user_id"),
            "guest_id": binding.get("guest_id"),
            "track_id": tid,
            "ts": datetime.fromtimestamp(ts),
            "x": (x + w / 2.0) / fw, "y": (y + h / 2.0) / fh,
            "w": w / fw, "h": h / fh,
        })

    def _prune(self, active_ids: set):
        for tid in list(self._analyzers.keys()):
            if tid not in active_ids:
                self._analyzers.pop(tid, None)
                self._other_sample_ts.pop(tid, None)
                self._pos_last_ts.pop(tid, None)

    def _push_broadcast(self, result: Dict):
        if self._broadcast_queue and self._loop:
            try:
                asyncio.run_coroutine_threadsafe(
                    self._broadcast_queue.put(result), self._loop
                )
            except Exception as e:
                logger.debug(f"Broadcast put error: {e}")

    def _draw_persons(self, frame, persons: List[Dict]):
        """在帧上叠加每人骨骼 + person 框 + track_id 标签（不同 track 不同色）。"""
        for p in persons:
            color = _track_color(p["track_id"])
            x, y, w, h = p["bbox"]
            cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
            kps = p.get("keypoints", [])
            for s_idx, e_idx in SKELETON:
                if s_idx < len(kps) and e_idx < len(kps):
                    s, e = kps[s_idx], kps[e_idx]
                    if s["vis"] > 0.5 and e["vis"] > 0.5:
                        cv2.line(frame, (s["pixel_x"], s["pixel_y"]),
                                 (e["pixel_x"], e["pixel_y"]), color, 2)
            for kp in kps:
                if kp["vis"] > 0.5:
                    cv2.circle(frame, (kp["pixel_x"], kp["pixel_y"]), 3, color, -1)
            motion = p.get("motion", {})
            label = f"#{p['track_id']} {motion.get('exercise_type','?')} x{motion.get('rep_count',0)} {p.get('calories',0):.1f}k"
            cv2.putText(frame, label, (x, max(12, y - 6)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)
        return frame
