"""对外接口层：供服务器B拉取待认领人脸并回传手动匹配结果。

鉴权：所有 /api/external/* 请求需携带请求头  X-API-Key: <settings.EXTERNAL_API_KEY>
未配置密钥时整个对外层禁用（503，fail-closed）。
"""
import logging
import os
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from models import PendingIdentity
from core.registration import (claim_guest, GuestNotFoundError,
                               AlreadyBoundError)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/external", tags=["external"])


def verify_api_key(x_api_key: Optional[str] = Header(None, alias="X-API-Key")):
    """对外接口鉴权：密钥未配置一律 503；密钥不符 401。"""
    if not settings.EXTERNAL_API_KEY:
        raise HTTPException(503, "external API disabled (EXTERNAL_API_KEY not configured)")
    if x_api_key != settings.EXTERNAL_API_KEY:
        raise HTTPException(401, "invalid API key")


class ClaimRequest(BaseModel):
    guest_id: int
    name: str
    weight_kg: float = 70.0
    height_cm: float = 170.0
    external_ref: Optional[str] = None   # B系统侧记录ID，供两侧对账
    operator: Optional[str] = None       # B方操作员（仅记录日志）


@router.get("/pending", dependencies=[Depends(verify_api_key)])
def external_list_pending(updated_since: Optional[str] = Query(None),
                          db: Session = Depends(get_db)):
    """待认领 guest 列表（B方拉取用）。updated_since=ISO时间 可增量拉取。"""
    since = None
    if updated_since:
        try:
            since = datetime.fromisoformat(updated_since.replace("Z", "+00:00"))
            if since.tzinfo is not None:
                since = since.astimezone(tz=None).replace(tzinfo=None)  # DB 存 naive UTC
        except ValueError:
            raise HTTPException(422, "updated_since must be ISO-8601 datetime")

    q = db.query(PendingIdentity).filter(PendingIdentity.bound_user_id.is_(None))
    if since:
        q = q.filter(PendingIdentity.last_seen >= since)
    rows = q.order_by(PendingIdentity.last_seen.desc()).all()
    return [
        {
            "guest_id": p.id,
            "face_url": f"/api/external/guests/{p.id}/face",
            "first_seen": p.first_seen.isoformat() if p.first_seen else None,
            "last_seen": p.last_seen.isoformat() if p.last_seen else None,
            "sample_count": p.sample_count,
            "has_face_image": bool(p.face_crop_path) and os.path.exists(p.face_crop_path or ""),
        }
        for p in rows
    ]


@router.get("/guests/{guest_id}/face", dependencies=[Depends(verify_api_key)])
def external_guest_face(guest_id: int, db: Session = Depends(get_db)):
    """拉取某待认领 guest 的最佳人脸裁剪图（jpeg）。"""
    p = db.query(PendingIdentity).filter(PendingIdentity.id == guest_id).first()
    if not p or not p.face_crop_path or not os.path.exists(p.face_crop_path):
        raise HTTPException(404, "no face crop")
    return FileResponse(p.face_crop_path, media_type="image/jpeg")


@router.post("/claim", dependencies=[Depends(verify_api_key)])
def external_claim(data: ClaimRequest, db: Session = Depends(get_db)):
    """B方手动匹配完成后回传结果：guest 注册为会员并回溯归户其历史运动数据。

    幂等：guest 已归户时不重复建会员，返回 409 + 现有绑定信息。
    """
    try:
        result = claim_guest(db, data.guest_id, name=data.name,
                             weight_kg=data.weight_kg, height_cm=data.height_cm,
                             reg_source="server_b", external_ref=data.external_ref)
    except GuestNotFoundError:
        raise HTTPException(404, "pending identity not found")
    except AlreadyBoundError as e:
        logger.info(f"external claim 重复: guest#{e.guest_id} 已归户 user#{e.user_id}"
                    f" (operator={data.operator}, ref={data.external_ref})")
        raise HTTPException(409, detail={
            "status": "already_bound", "guest_id": e.guest_id,
            "user_id": e.user_id, "name": e.name,
        })
    logger.info(f"external claim 成功: guest#{data.guest_id} -> user#{result['user_id']}"
                f" ({data.name}, operator={data.operator}, ref={data.external_ref})")
    return {"status": "ok", "guest_id": data.guest_id, **result}
