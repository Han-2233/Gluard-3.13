import logging
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from database import get_db
from models import PositionSample, UserProfile, PendingIdentity

logger = logging.getLogger(__name__)
router = APIRouter(tags=["trajectory"])


def _parse_dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, f"时间格式应为 ISO8601（如 2026-10-12T00:00）：{s}")


@router.get("/api/trajectory")
def get_trajectory(user_id: Optional[int] = None, guest_id: Optional[int] = None,
                   hours: float = Query(24, gt=0, le=24 * 366),
                   start: Optional[str] = None, end: Optional[str] = None,
                   limit: int = Query(20000, gt=0, le=100000),
                   db: Session = Depends(get_db)):
    """取某会员/某待认领人的位置轨迹点（按时间升序），供前端回放路径 + 热力图。

    时间窗优先用 start/end（ISO8601，UTC），否则取最近 hours 小时。
    会员用 user_id；未归户陌生人用 guest_id（注册后轨迹已回填到 user_id）。
    """
    if user_id is None and guest_id is None:
        raise HTTPException(400, "需提供 user_id 或 guest_id")

    q = db.query(PositionSample)
    if user_id is not None:
        q = q.filter(PositionSample.user_id == user_id)
    else:
        q = q.filter(PositionSample.guest_id == guest_id)

    st = _parse_dt(start) or (datetime.utcnow() - timedelta(hours=hours))
    en = _parse_dt(end) or datetime.utcnow()
    q = q.filter(PositionSample.ts >= st, PositionSample.ts <= en)
    rows = q.order_by(PositionSample.ts.asc()).limit(limit).all()

    name = None
    if user_id is not None:
        u = db.query(UserProfile).filter(UserProfile.id == user_id).first()
        name = u.name if u else None
    else:
        p = db.query(PendingIdentity).filter(PendingIdentity.id == guest_id).first()
        name = f"guest#{guest_id}" if p else None

    return {
        "user_id": user_id, "guest_id": guest_id, "name": name,
        "start": st.isoformat(), "end": en.isoformat(),
        "count": len(rows),
        "points": [
            {"ts": r.ts.isoformat(), "x": round(r.x_norm, 4), "y": round(r.y_norm, 4),
             "w": round(r.w_norm or 0.0, 4), "h": round(r.h_norm or 0.0, 4),
             "track_id": r.track_id}
            for r in rows
        ],
    }


@router.get("/api/trajectory/subjects")
def list_subjects(db: Session = Depends(get_db)):
    """列出有轨迹数据的人（会员 + 未归户 guest）及其点数/时间跨度，便于前端选择。"""
    from sqlalchemy import func
    out = []
    rows = db.query(
        PositionSample.user_id,
        func.count(PositionSample.id),
        func.min(PositionSample.ts),
        func.max(PositionSample.ts),
    ).filter(PositionSample.user_id.isnot(None)).group_by(PositionSample.user_id).all()
    uname = {u.id: u.name for u in db.query(UserProfile).all()}
    for uid, cnt, mn, mx in rows:
        out.append({"kind": "user", "id": uid, "name": uname.get(uid, f"user#{uid}"),
                    "points": cnt, "first": mn.isoformat() if mn else None,
                    "last": mx.isoformat() if mx else None})
    grows = db.query(
        PositionSample.guest_id,
        func.count(PositionSample.id),
        func.min(PositionSample.ts),
        func.max(PositionSample.ts),
    ).filter(PositionSample.user_id.is_(None),
             PositionSample.guest_id.isnot(None)).group_by(PositionSample.guest_id).all()
    for gid, cnt, mn, mx in grows:
        out.append({"kind": "guest", "id": gid, "name": f"guest#{gid}",
                    "points": cnt, "first": mn.isoformat() if mn else None,
                    "last": mx.isoformat() if mx else None})
    out.sort(key=lambda x: x["points"], reverse=True)
    return out
