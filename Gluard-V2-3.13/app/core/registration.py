"""guest 认领/注册的共享逻辑：内部 dashboard 与对外(服务器B)接口共用一套归户流程。

流程：建会员 -> 回填该 guest 期间的运动记录/会话/轨迹 -> 扫齐同源未归户 guest -> 热加载进运行中的 pipeline。
"""
import logging
from typing import Dict, List, Optional

import numpy as np
from sqlalchemy.orm import Session

from config import settings
from models import (ExerciseRecord, PendingIdentity, PositionSample,
                    SessionLog, UserProfile)
from core.face_recognizer import bytes_to_emb, cosine_sim

logger = logging.getLogger(__name__)


class GuestNotFoundError(Exception):
    """待认领身份不存在。"""


class AlreadyBoundError(Exception):
    """guest 已归户（幂等拦截），携带现有绑定信息供调用方对齐。"""

    def __init__(self, guest_id: int, user_id: int, name: str):
        self.guest_id = guest_id
        self.user_id = user_id
        self.name = name
        super().__init__(f"guest#{guest_id} already bound to user#{user_id} ({name})")


def rebind_guest_to_user(db: Session, gid: int, user_id: int):
    """把某 guest 期间的运动记录/会话/轨迹回填到会员名下（保留 guest_id 作历史指针）。"""
    n_rec = db.query(ExerciseRecord).filter(ExerciseRecord.guest_id == gid).update(
        {ExerciseRecord.user_id: user_id}, synchronize_session=False)
    n_sess = db.query(SessionLog).filter(SessionLog.guest_id == gid).update(
        {SessionLog.user_id: user_id}, synchronize_session=False)
    n_pos = db.query(PositionSample).filter(PositionSample.guest_id == gid).update(
        {PositionSample.user_id: user_id}, synchronize_session=False)
    return n_rec, n_sess, n_pos


def live_register_face(user_id: int, emb: np.ndarray, name: str, weight: float):
    """把新注册人脸热加载进正在运行的 pipeline，无需重启即可命中。"""
    try:
        import main
        p = main.pipeline
        if p and p.face_recognizer:
            p.face_recognizer.register_face(user_id, emb)
        if p and p.binder:
            p.binder.upsert_user({"id": user_id, "name": name, "weight_kg": weight})
    except Exception as e:
        logger.debug(f"热加载人脸失败: {e}")


def claim_guest(db: Session, guest_id: int, name: str, weight_kg: float,
                height_cm: float, reg_source: str = "manual",
                external_ref: Optional[str] = None,
                face_embedding: Optional[bytes] = None) -> Dict:
    """把待认领 guest 注册为会员并回溯归户其历史数据。

    face_embedding 为显式指定的人脸特征（内部注册默认复用 guest 已抓到的脸，传 None 即可；
    创建全新会员时可显式传入）。返回注册结果摘要 dict。
    """
    p = db.query(PendingIdentity).filter(PendingIdentity.id == guest_id).first()
    if not p:
        raise GuestNotFoundError(f"pending identity {guest_id} not found")
    if p.bound_user_id is not None:
        u = db.query(UserProfile).filter(UserProfile.id == p.bound_user_id).first()
        raise AlreadyBoundError(guest_id, p.bound_user_id, u.name if u else "")

    emb_bytes = face_embedding if face_embedding is not None else p.best_face_embedding
    user = UserProfile(name=name, weight_kg=weight_kg, height_cm=height_cm,
                       face_embedding=emb_bytes, reg_source=reg_source,
                       external_ref=external_ref)
    db.add(user)
    db.flush()  # 取 user.id

    # 回溯回填：该 guest 期间产生的记录/会话/轨迹归到新用户名下
    n_rec, n_sess, n_pos = rebind_guest_to_user(db, guest_id, user.id)
    p.bound_user_id = user.id

    # 扫齐同源：其余未归户 guest 若与新会员宽阈值相似，一并归户（解决“一人多张脸”）
    merged: List[int] = []
    thr = settings.GUEST_CLUSTER_THRESHOLD
    ref_emb = user.face_embedding
    others = db.query(PendingIdentity).filter(
        PendingIdentity.bound_user_id.is_(None),
        PendingIdentity.id != guest_id).all()
    for o in others:
        if cosine_sim(ref_emb, o.best_face_embedding) >= thr:
            r, s, pp = rebind_guest_to_user(db, o.id, user.id)
            n_rec += r; n_sess += s; n_pos += pp
            o.bound_user_id = user.id
            merged.append(o.id)
    db.commit()

    if ref_emb:
        live_register_face(user.id, bytes_to_emb(ref_emb), user.name, user.weight_kg)
    logger.info(f"guest#{guest_id} 注册为 user#{user.id}({name}, 来源={reg_source})，"
                f"回填 records={n_rec}, sessions={n_sess}, positions={n_pos}, 扫齐同源 guest={merged}")
    return {
        "user_id": user.id, "name": user.name,
        "backfilled_records": n_rec, "backfilled_sessions": n_sess,
        "backfilled_positions": n_pos, "merged_guests": merged,
    }
