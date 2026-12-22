import logging
from typing import Optional
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from database import get_db
from models import ExerciseRecord, UnknownActivitySample, UserProfile, PendingIdentity

logger = logging.getLogger(__name__)
router = APIRouter(tags=["exercise"])


class SampleLabel(BaseModel):
    label: str


def _name_map(db: Session):
    users = {u.id: u.name for u in db.query(UserProfile).all()}
    guests = {g.id: f"陌生人#{g.id}" for g in db.query(PendingIdentity).all()}
    return users, guests


@router.get("/api/exercises")
def list_exercises(
    user_id: Optional[int] = Query(None),
    guest_id: Optional[int] = Query(None),
    start: Optional[str] = Query(None, description="ISO 日期，如 2026-10-01"),
    end: Optional[str] = Query(None),
    limit: int = Query(100, le=500),
    db: Session = Depends(get_db),
):
    """运动记录查询，可按用户/陌生人/时间区间筛选，倒序返回。"""
    q = db.query(ExerciseRecord)
    if user_id is not None:
        q = q.filter(ExerciseRecord.user_id == user_id)
    if guest_id is not None:
        q = q.filter(ExerciseRecord.guest_id == guest_id)
    if start:
        try:
            q = q.filter(ExerciseRecord.start_time >= datetime.fromisoformat(start))
        except ValueError:
            raise HTTPException(400, "start 日期格式应为 ISO，如 2026-10-01")
    if end:
        try:
            q = q.filter(ExerciseRecord.start_time <= datetime.fromisoformat(end))
        except ValueError:
            raise HTTPException(400, "end 日期格式应为 ISO，如 2026-10-31")
    rows = q.order_by(ExerciseRecord.start_time.desc()).limit(limit).all()
    users, guests = _name_map(db)
    return [
        {
            "id": r.id, "user_id": r.user_id, "guest_id": r.guest_id,
            "name": users.get(r.user_id) if r.user_id else (guests.get(r.guest_id) if r.guest_id else None),
            "track_id": r.track_id, "session_id": r.session_id,
            "exercise_type": r.exercise_type, "rep_count": r.rep_count,
            "duration_sec": r.duration_sec, "calories_burned": r.calories_burned,
            "intensity_level": r.intensity_level,
            "start_time": r.start_time.isoformat() if r.start_time else None,
            "end_time": r.end_time.isoformat() if r.end_time else None,
        }
        for r in rows
    ]


# ---------------- 未识别动作样本池（四级兜底第 3/4 级） ----------------

@router.get("/api/samples")
def list_samples(
    labeled: Optional[bool] = Query(None, description="true=已标注, false=待标注, 空=全部"),
    limit: int = Query(100, le=500),
    db: Session = Depends(get_db),
):
    q = db.query(UnknownActivitySample)
    if labeled is True:
        q = q.filter(UnknownActivitySample.label.isnot(None))
    elif labeled is False:
        q = q.filter(UnknownActivitySample.label.is_(None))
    rows = q.order_by(UnknownActivitySample.start_time.desc()).limit(limit).all()
    users, guests = _name_map(db)
    return [
        {
            "id": s.id, "user_id": s.user_id, "guest_id": s.guest_id,
            "name": users.get(s.user_id) if s.user_id else (guests.get(s.guest_id) if s.guest_id else None),
            "intensity_score": s.intensity_score, "label": s.label,
            "start_time": s.start_time.isoformat() if s.start_time else None,
            "end_time": s.end_time.isoformat() if s.end_time else None,
        }
        for s in rows
    ]


@router.post("/api/samples/{sample_id}/label")
def label_sample(sample_id: int, data: SampleLabel, db: Session = Depends(get_db)):
    """人工回填动作标签（第 4 级兜底），为后续训练模型沉淀带标注样本。"""
    s = db.query(UnknownActivitySample).filter(UnknownActivitySample.id == sample_id).first()
    if not s:
        raise HTTPException(404, "sample not found")
    s.label = data.label.strip() or None
    db.commit()
    return {"id": s.id, "label": s.label}


@router.post("/api/session/reset")
def reset_session():
    """重置本场会话：清空实时层按人的卡路里/次数累计与会话计时。"""
    try:
        import main
        p = main.pipeline
        if not p:
            raise HTTPException(503, "pipeline not ready")
        p.reset_session()
        return {"detail": "session reset"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"session reset 失败: {e}")
        raise HTTPException(500, str(e))
