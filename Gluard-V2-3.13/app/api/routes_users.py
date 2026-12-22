import logging
import os
import time
import threading
from typing import Optional, List

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db, SessionLocal
from models import UserProfile, PendingIdentity, ExerciseRecord, SessionLog, PositionSample
from core.face_recognizer import emb_to_bytes, cosine_sim
from core.registration import (claim_guest, rebind_guest_to_user,
                               live_register_face, AlreadyBoundError,
                               GuestNotFoundError)
from config import settings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["users"])


class UserCreate(BaseModel):
    name: str
    weight_kg: float = 70.0
    height_cm: float = 170.0
    face_embedding: Optional[List[float]] = None


class GuestRegister(BaseModel):
    name: str
    weight_kg: float = 70.0
    height_cm: float = 170.0


@router.get("/api/users")
def list_users(db: Session = Depends(get_db)):
    users = db.query(UserProfile).all()
    return [
        {
            "id": u.id, "name": u.name, "weight_kg": u.weight_kg,
            "height_cm": u.height_cm, "has_face": u.face_embedding is not None,
            "created_at": u.created_at.isoformat() if u.created_at else None,
        }
        for u in users
    ]


@router.post("/api/users")
def create_user(data: UserCreate, db: Session = Depends(get_db)):
    emb_bytes = None
    emb_arr = None
    if data.face_embedding:
        emb_arr = np.asarray(data.face_embedding, dtype=np.float32)
        emb_bytes = emb_to_bytes(emb_arr)
    user = UserProfile(name=data.name, weight_kg=data.weight_kg,
                       height_cm=data.height_cm, face_embedding=emb_bytes)
    db.add(user)
    db.commit()
    db.refresh(user)
    if emb_arr is not None:
        live_register_face(user.id, emb_arr, user.name, user.weight_kg)
    return {"id": user.id, "name": user.name}


@router.delete("/api/users/{user_id}")
def delete_user(user_id: int, db: Session = Depends(get_db)):
    user = db.query(UserProfile).filter(UserProfile.id == user_id).first()
    if not user:
        raise HTTPException(404, "User not found")
    db.delete(user)
    db.commit()
    return {"detail": "deleted"}


# ---------------- 待认领数据池 ----------------

# 待认领列表：后台定时计算一次，结果存入 _pending_cache；
# list_pending 只返回缓存，所有请求不再现场查库/算余弦。
_pending_cache: list = []
_timer_started = False


def _process_pending(db: Session) -> list:
    """待认领列表的实际计算逻辑（原 list_pending 函数体，原封不动搬来）。"""
    rows = db.query(PendingIdentity).filter(
        PendingIdentity.bound_user_id.is_(None)
    ).order_by(PendingIdentity.last_seen.desc()).all()
    users = db.query(UserProfile).all()
    thr = settings.GUEST_CLUSTER_THRESHOLD
    out = []
    for p in rows:
        # 与已注册会员做宽阈值匹配，给出"疑似同人"建议（供前端一键并入）
        suggest = None
        best = -1.0
        for u in users:
            s = cosine_sim(p.best_face_embedding, u.face_embedding)
            if s >= thr and s > best:
                best, suggest = s, {"user_id": u.id, "name": u.name, "sim": round(s, 3)}
        out.append({
            "id": p.id, "sample_count": p.sample_count,
            "total_calories": round(p.total_calories or 0.0, 2),
            "first_seen": p.first_seen.isoformat() if p.first_seen else None,
            "last_seen": p.last_seen.isoformat() if p.last_seen else None,
            "has_crop": bool(p.face_crop_path) and os.path.exists(p.face_crop_path or ""),
            "suggest_user": suggest,
        })
    return out


def _refresh_pending_loop():
    """每 8 秒重算一次待认领列表，整体替换缓存（失败保留旧值）。"""
    global _pending_cache
    while True:
        db = SessionLocal()
        try:
            _pending_cache = _process_pending(db)
        except Exception as e:
            logging.getLogger(__name__).error(f"待认领列表缓存刷新失败: {e}")
        finally:
            db.close()
        time.sleep(8)


if not _timer_started:
    _timer_started = True
    # 启动前先同步算一次，避免缓存初始为空
    try:
        db = SessionLocal()
        try:
            _pending_cache = _process_pending(db)
        finally:
            db.close()
    except Exception as e:
        logging.getLogger(__name__).error(f"待认领列表初始缓存失败: {e}")
    threading.Thread(target=_refresh_pending_loop, daemon=True).start()


@router.get("/api/pending")
def list_pending(page: Optional[int] = Query(None, ge=1),
                 page_size: int = Query(20, ge=1, le=100),
                 db: Session = Depends(get_db)):
    """待认领列表。

    不传 page 时返回原始全量列表（旧契约兼容，其它内部调用方零影响）；
    传 page 时返回分页信封，切片对象始终是后台每 8 秒重算好的内存快照
    _pending_cache，不额外查库、不碰向量/裁剪图/外部同步接口。
    """
    items = _pending_cache
    if page is None:
        return items
    page = max(1, page)
    page_size = min(max(1, page_size), 100)
    total = len(items)
    start = (page - 1) * page_size
    return {"total": total, "page": page, "page_size": page_size,
            "items": items[start:start + page_size]}


@router.get("/api/pending/count")
def pending_count():
    """角标专用：只读内存快照长度，不查库、不碰人脸图，响应体极小。"""
    return {"total": len(_pending_cache)}


@router.delete("/api/pending/{guest_id}")
def delete_pending(guest_id: int, keep_records: bool = Query(False),
                   db: Session = Depends(get_db)):
    """移除一个待认领陌生人（误入镜的不相关人脸）。

    默认一并删除其未归户的运动记录/会话（噪声）；`keep_records=true` 则只删身份。
    同时删人脸裁剪文件并从运行中身份层内存移除该 guest。
    """
    p = db.query(PendingIdentity).filter(PendingIdentity.id == guest_id).first()
    if not p:
        raise HTTPException(404, "pending identity not found")
    if p.face_crop_path and os.path.exists(p.face_crop_path):
        try:
            os.remove(p.face_crop_path)
        except OSError:
            pass
    n_rec = n_sess = 0
    if not keep_records:
        n_rec = db.query(ExerciseRecord).filter(
            ExerciseRecord.guest_id == guest_id,
            ExerciseRecord.user_id.is_(None)).delete(synchronize_session=False)
        n_sess = db.query(SessionLog).filter(
            SessionLog.guest_id == guest_id,
            SessionLog.user_id.is_(None)).delete(synchronize_session=False)
        db.query(PositionSample).filter(
            PositionSample.guest_id == guest_id,
            PositionSample.user_id.is_(None)).delete(synchronize_session=False)
    db.delete(p)
    db.commit()
    try:
        import main
        if main.pipeline and main.pipeline.binder:
            main.pipeline.binder.remove_guest(guest_id)
    except Exception:
        pass
    logger.info(f"删除 guest#{guest_id}，附带记录={n_rec}, 会话={n_sess} (keep_records={keep_records})")
    return {"detail": "deleted", "guest_id": guest_id,
            "deleted_records": n_rec, "deleted_sessions": n_sess}


@router.get("/api/pending/{guest_id}/face")
def pending_face(guest_id: int, request: Request, db: Session = Depends(get_db)):
    p = db.query(PendingIdentity).filter(PendingIdentity.id == guest_id).first()
    if not p or not p.face_crop_path or not os.path.exists(p.face_crop_path):
        raise HTTPException(404, "no face crop")
    # 裁剪图按 gid 覆盖写：mtime + size 组成 ETag，重裁/换图后自动失效，浏览器才会取新图。
    try:
        st = os.stat(p.face_crop_path)
    except OSError:
        raise HTTPException(404, "no face crop")
    etag = '"%d-%d"' % (int(st.st_mtime), st.st_size)
    cache_headers = {"ETag": etag, "Cache-Control": "max-age=300"}
    if request.headers.get("If-None-Match") == etag:
        return Response(status_code=304, headers=cache_headers)
    return FileResponse(p.face_crop_path, media_type="image/jpeg", headers=cache_headers)


@router.post("/api/pending/{guest_id}/register")
def register_guest(guest_id: int, data: GuestRegister, db: Session = Depends(get_db)):
    """把陌生 guest 注册为会员：复用共享认领逻辑（建 user + 回溯归户 + 扫齐同源 + 热加载）。"""
    try:
        result = claim_guest(db, guest_id, name=data.name,
                             weight_kg=data.weight_kg, height_cm=data.height_cm,
                             reg_source="manual")
    except GuestNotFoundError:
        raise HTTPException(404, "pending identity not found")
    except AlreadyBoundError:
        raise HTTPException(409, "already registered")
    return {"id": result["user_id"], "name": result["name"],
            "backfilled_records": result["backfilled_records"],
            "backfilled_sessions": result["backfilled_sessions"],
            "backfilled_positions": result["backfilled_positions"],
            "merged_guests": result["merged_guests"]}


@router.post("/api/pending/{guest_id}/merge_into/{user_id}")
def merge_guest_into_user(guest_id: int, user_id: int, db: Session = Depends(get_db)):
    """把一个待认领 guest 并入已存在的会员（人工纠正“这其实也是他”），并回填其历史数据。"""
    g = db.query(PendingIdentity).filter(PendingIdentity.id == guest_id).first()
    if not g:
        raise HTTPException(404, "pending identity not found")
    if g.bound_user_id is not None:
        raise HTTPException(409, "already registered")
    u = db.query(UserProfile).filter(UserProfile.id == user_id).first()
    if not u:
        raise HTTPException(404, "user not found")
    n_rec, n_sess, n_pos = rebind_guest_to_user(db, guest_id, u.id)
    g.bound_user_id = u.id
    db.commit()
    logger.info(f"guest#{guest_id} 并入 user#{u.id}({u.name})，回填 records={n_rec}, sessions={n_sess}, positions={n_pos}")
    return {"guest_id": guest_id, "user_id": u.id, "name": u.name,
            "backfilled_records": n_rec, "backfilled_sessions": n_sess, "backfilled_positions": n_pos}
