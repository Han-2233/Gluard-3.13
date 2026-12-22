import logging
import threading
from datetime import datetime
from typing import Dict, List, Optional

import numpy as np

logger = logging.getLogger(__name__)


def _face_in_person(face_bbox, person_bbox):
    """人脸中心是否落在人体框内，返回是否命中 + 人体框面积（越小越精确）。"""
    fx, fy, fw, fh = face_bbox
    px, py, pw, ph = person_bbox
    cx, cy = fx + fw / 2.0, fy + fh / 2.0
    inside = px <= cx <= px + pw and py <= cy <= py + ph
    return inside, pw * ph


class IdentityBinder:
    """身份绑定与生命周期（异步低频层）。

    对每张人脸找包含它的人体框 -> 关联到对应 track：
      - 命中已注册用户 -> track 绑 user_id（运动数据直接记到会员名下）
      - 未命中 -> 复用/新建 pending_identities（待认领数据池），track 绑 guest_id
    背身/遮挡只有人体无脸时该 track 记为未识别，但不阻塞运动统计。
    """

    def __init__(self, recognizer, guest_match_threshold: float = 0.40):
        self.recognizer = recognizer
        self.guest_thr = guest_match_threshold
        self._bindings: Dict[int, Dict] = {}      # track_id -> {user_id, guest_id, name, weight_kg}
        self._lock = threading.Lock()
        self._guest_embs: Dict[int, np.ndarray] = {}  # pending_id -> best embedding
        self._user_cache: Dict[int, Dict] = {}        # user_id -> {name, weight_kg}

    # ---------- 只读接口（供实时主循环） ----------
    def get_binding(self, track_id: int) -> Dict:
        with self._lock:
            b = self._bindings.get(track_id)
            if not b:
                return {"user_id": None, "guest_id": None, "name": None, "weight_kg": None}
            return dict(b)

    def prune(self, active_ids: set):
        with self._lock:
            for tid in list(self._bindings.keys()):
                if tid not in active_ids:
                    self._bindings.pop(tid, None)

    def load_user_cache(self, users: List[Dict]):
        with self._lock:
            self._user_cache = {u["id"]: u for u in users}

    def load_existing_guests(self, guests: List[Dict]):
        """启动时从 DB 载入未归户 guest 的 embedding，避免重启后同一人重建新 guest。"""
        loaded = 0
        with self._lock:
            for g in guests:
                emb = g.get("embedding")
                if emb is None or getattr(emb, "size", 0) == 0:
                    continue
                self._guest_embs[g["id"]] = emb
                loaded += 1
        logger.info(f"已载入 {loaded} 个未归户 guest 人脸供复用")

    def upsert_user(self, user: Dict):
        with self._lock:
            self._user_cache[user["id"]] = user

    def remove_guest(self, gid: int):
        """从内存中移除某 guest（删除待认领时调用），不再被复用为同一陌生人。"""
        with self._lock:
            self._guest_embs.pop(gid, None)
            for tid, b in list(self._bindings.items()):
                if b.get("guest_id") == gid:
                    self._bindings.pop(tid, None)

    # ---------- 异步线程调用 ----------
    def process(self, frame, persons: List[Dict], frame_is_rgb: bool = False):
        """persons: 已跟踪的人（含 track_id, bbox）。只处理未绑定 user 的 track。

        frame_is_rgb: 传入 frame 的通道序。GPU 原生帧=RGB（crop 后需转 BGR 再送模型/存图），
                      CPU 原生帧与 frame_queue 均为 BGR（False）。默认 False 保持旧调用兼容。
        """
        if not self.recognizer.available:
            return
        # 只挑还没绑定身份的 track（已命中 user 的按 track 缓存，不重复算）
        pending_tracks = [p for p in persons if self.get_binding(p["track_id"])["user_id"] is None]
        if not pending_tracks:
            return
        faces = self.recognizer.detect(frame, boxes=[t["bbox"] for t in pending_tracks],
                                       frame_is_rgb=frame_is_rgb)
        if not faces:
            return

        for face in faces:
            tid = self._associate(face["bbox"], pending_tracks)
            if tid is None:
                continue
            user_id = self.recognizer.match(face["embedding"])
            if user_id is not None:
                self._bind_user(tid, user_id)
            else:
                guest_id = self._bind_guest(face, tid, frame, frame_is_rgb=frame_is_rgb)
                if guest_id is not None:
                    self._accumulate_guest(guest_id, face["embedding"])

    def _associate(self, face_bbox, tracks) -> Optional[int]:
        best_tid, best_area = None, float("inf")
        for t in tracks:
            inside, area = _face_in_person(face_bbox, t["bbox"])
            if inside and area < best_area:
                best_area, best_tid = area, t["track_id"]
        return best_tid

    def _bind_user(self, track_id: int, user_id: int):
        with self._lock:
            u = self._user_cache.get(user_id)
        name = u["name"] if u else None
        weight = u.get("weight_kg") if u else None
        if u is None:
            name, weight = self._fetch_user(user_id)
        with self._lock:
            self._bindings[track_id] = {
                "user_id": user_id, "guest_id": None, "name": name, "weight_kg": weight,
            }
        logger.info(f"track#{track_id} 命中会员 user#{user_id} ({name})")

    def _fetch_user(self, user_id: int):
        try:
            from database import SessionLocal
            from models import UserProfile
            db = SessionLocal()
            try:
                u = db.query(UserProfile).filter(UserProfile.id == user_id).first()
                if u:
                    with self._lock:
                        self._user_cache[user_id] = {"id": u.id, "name": u.name, "weight_kg": u.weight_kg}
                    return u.name, u.weight_kg
            finally:
                db.close()
        except Exception as e:
            logger.debug(f"查询用户失败: {e}")
        return None, None

    def _bind_guest(self, face, track_id: int, frame=None, frame_is_rgb: bool = False) -> Optional[int]:
        emb = face["embedding"]
        # 先尝试复用已有 pending（同一陌生人多次出现归为同一 guest）
        reuse = self._match_existing_guest(emb)
        if reuse is not None:
            gid = reuse
        else:
            gid = self._create_pending(emb, face["bbox"], frame, frame_is_rgb=frame_is_rgb)
        if gid is None:
            return None
        with self._lock:
            cur = self._bindings.get(track_id)
            if cur is None or cur.get("user_id") is None:
                self._bindings[track_id] = {
                    "user_id": None, "guest_id": gid, "name": None, "weight_kg": None,
                }
        return gid

    def _match_existing_guest(self, emb: np.ndarray) -> Optional[int]:
        with self._lock:
            items = list(self._guest_embs.items())
        emb_n = emb / (np.linalg.norm(emb) + 1e-9)
        best_id, best_sim = None, -1.0
        for gid, reg in items:
            sim = float(np.dot(emb_n, reg / (np.linalg.norm(reg) + 1e-9)))
            if sim > best_sim:
                best_sim, best_id = sim, gid
        return best_id if best_sim >= self.guest_thr else None

    def _create_pending(self, emb: np.ndarray, face_bbox, frame=None,
                        frame_is_rgb: bool = False) -> Optional[int]:
        try:
            from database import SessionLocal
            from models import PendingIdentity
            from core.face_recognizer import emb_to_bytes
            db = SessionLocal()
            try:
                p = PendingIdentity(
                    first_seen=datetime.utcnow(), last_seen=datetime.utcnow(),
                    best_face_embedding=emb_to_bytes(emb), sample_count=1,
                )
                db.add(p)
                db.commit()
                db.refresh(p)
                gid = p.id
                crop = self._save_crop(frame, face_bbox, gid, frame_is_rgb=frame_is_rgb)
                if crop:
                    p.face_crop_path = crop
                    db.commit()
            finally:
                db.close()
            with self._lock:
                self._guest_embs[gid] = np.asarray(emb, dtype=np.float32)
            logger.info(f"新建待认领身份 guest#{gid}")
            return gid
        except Exception as e:
            logger.error(f"创建 pending 失败: {e}")
            return None

    def _save_crop(self, frame, face_bbox, gid: int, frame_is_rgb: bool = False) -> Optional[str]:
        """保存最佳人脸裁剪图供前端注册时展示。

        cv2.imwrite 期望 BGR；GPU 原生帧为 RGB，crop 后需转 BGR 再存（逐字节等价，
        因为通道交换与 crop 可交换）。CPU 帧本就是 BGR，直接存。
        """
        if frame is None:
            return None
        try:
            import os
            import cv2
            from core.frame_color import rgb_to_bgr
            crop_dir = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "faces")
            os.makedirs(crop_dir, exist_ok=True)
            x, y, w, h = face_bbox
            H, W = frame.shape[:2]
            x0, y0 = max(0, x), max(0, y)
            x1, y1 = min(W, x + w), min(H, y + h)
            if x1 - x0 < 8 or y1 - y0 < 8:
                return None
            path = os.path.join(crop_dir, f"guest_{gid}.jpg")
            crop = frame[y0:y1, x0:x1]
            if frame_is_rgb:
                crop = rgb_to_bgr(crop)
            cv2.imwrite(path, crop)
            return path
        except Exception as e:
            logger.debug(f"保存人脸裁剪失败: {e}")
            return None

    def _accumulate_guest(self, gid: int, emb: np.ndarray):
        # 更新更清晰的人脸 embedding（脸更大者更优）
        with self._lock:
            old = self._guest_embs.get(gid)
            if old is None or np.linalg.norm(emb) > np.linalg.norm(old):
                self._guest_embs[gid] = np.asarray(emb, dtype=np.float32)
        try:
            from database import SessionLocal
            from models import PendingIdentity
            from core.face_recognizer import emb_to_bytes
            db = SessionLocal()
            try:
                p = db.query(PendingIdentity).filter(PendingIdentity.id == gid).first()
                if p:
                    p.last_seen = datetime.utcnow()
                    p.sample_count = (p.sample_count or 0) + 1
                    p.best_face_embedding = emb_to_bytes(emb)
                    db.commit()
            finally:
                db.close()
        except Exception as e:
            logger.debug(f"更新 pending 失败: {e}")
