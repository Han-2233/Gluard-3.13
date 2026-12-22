import logging
from typing import Optional
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func
from sqlalchemy.orm import Session

from database import get_db
from models import ExerciseRecord, SessionLog, UserProfile, PendingIdentity, UnknownActivitySample

logger = logging.getLogger(__name__)
router = APIRouter(tags=["stats"])


def _since(days: Optional[int]):
    if days and days > 0:
        return datetime.utcnow() - timedelta(days=days)
    return None


@router.get("/api/stats/daily")
def stats_daily(
    user_id: Optional[int] = Query(None),
    days: int = Query(7, le=180),
    db: Session = Depends(get_db),
):
    """按自然日聚合：卡路里、时长、次数、记录数（可按用户筛选）。"""
    since = _since(days)
    day = func.date(ExerciseRecord.start_time)
    q = db.query(
        day.label("day"),
        func.sum(ExerciseRecord.calories_burned).label("calories"),
        func.sum(ExerciseRecord.duration_sec).label("duration_sec"),
        func.sum(ExerciseRecord.rep_count).label("reps"),
        func.count(ExerciseRecord.id).label("records"),
    ).filter(ExerciseRecord.start_time.isnot(None))
    if since:
        q = q.filter(ExerciseRecord.start_time >= since)
    if user_id is not None:
        q = q.filter(ExerciseRecord.user_id == user_id)
    rows = q.group_by(day).order_by(day.asc()).all()
    return [
        {
            "day": r.day,
            "calories": round(float(r.calories or 0.0), 2),
            "duration_sec": int(r.duration_sec or 0),
            "reps": int(r.reps or 0),
            "records": int(r.records or 0),
        }
        for r in rows
    ]


@router.get("/api/stats/weekly")
def stats_weekly(
    user_id: Optional[int] = Query(None),
    weeks: int = Query(8, le=104),
    db: Session = Depends(get_db),
):
    """按 ISO 周聚合卡路里/时长/次数。"""
    since = _since(weeks * 7)
    wk = func.strftime("%Y-W%W", ExerciseRecord.start_time)
    q = db.query(
        wk.label("week"),
        func.sum(ExerciseRecord.calories_burned).label("calories"),
        func.sum(ExerciseRecord.duration_sec).label("duration_sec"),
        func.sum(ExerciseRecord.rep_count).label("reps"),
        func.count(ExerciseRecord.id).label("records"),
    ).filter(ExerciseRecord.start_time.isnot(None))
    if since:
        q = q.filter(ExerciseRecord.start_time >= since)
    if user_id is not None:
        q = q.filter(ExerciseRecord.user_id == user_id)
    rows = q.group_by(wk).order_by(wk.asc()).all()
    return [
        {
            "week": r.week,
            "calories": round(float(r.calories or 0.0), 2),
            "duration_sec": int(r.duration_sec or 0),
            "reps": int(r.reps or 0),
            "records": int(r.records or 0),
        }
        for r in rows
    ]


@router.get("/api/stats/types")
def stats_types(
    days: Optional[int] = Query(None, description="可选时间窗，如 30 天"),
    user_id: Optional[int] = Query(None),
    db: Session = Depends(get_db),
):
    """动作类型分布：各类型的记录数、总卡路里、总次数。"""
    q = db.query(
        ExerciseRecord.exercise_type,
        func.count(ExerciseRecord.id).label("records"),
        func.sum(ExerciseRecord.calories_burned).label("calories"),
        func.sum(ExerciseRecord.rep_count).label("reps"),
    )
    if days:
        since = _since(days)
        if since:
            q = q.filter(ExerciseRecord.start_time >= since)
    if user_id is not None:
        q = q.filter(ExerciseRecord.user_id == user_id)
    rows = q.group_by(ExerciseRecord.exercise_type).order_by(func.count(ExerciseRecord.id).desc()).all()
    return [
        {
            "exercise_type": r.exercise_type,
            "records": int(r.records or 0),
            "calories": round(float(r.calories or 0.0), 2),
            "reps": int(r.reps or 0),
        }
        for r in rows
    ]


@router.get("/api/stats/summary")
def stats_summary(db: Session = Depends(get_db)):
    """总览：会员数、待认领数、记录数、总会话、总卡路里、样本池标注情况。"""
    total_users = db.query(UserProfile).count()
    pending = db.query(PendingIdentity).filter(PendingIdentity.bound_user_id.is_(None)).count()
    total_records = db.query(ExerciseRecord).count()
    total_sessions = db.query(SessionLog).count()
    total_cal = db.query(func.sum(ExerciseRecord.calories_burned)).scalar() or 0.0
    total_dur = db.query(func.sum(ExerciseRecord.duration_sec)).scalar() or 0.0
    samples_total = db.query(UnknownActivitySample).count()
    samples_labeled = db.query(UnknownActivitySample).filter(
        UnknownActivitySample.label.isnot(None)).count()
    return {
        "total_users": total_users,
        "pending_identities": pending,
        "total_records": total_records,
        "total_sessions": total_sessions,
        "total_calories": round(float(total_cal), 2),
        "total_duration_sec": int(total_dur),
        "samples_total": samples_total,
        "samples_labeled": samples_labeled,
        "samples_unlabeled": samples_total - samples_labeled,
    }
