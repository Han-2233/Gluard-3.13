# -*- coding: utf-8 -*-
"""
后台管理路由（独立模块，集中在 app/admin/ 目录）
================================================
仅保护 /admin 自身，不影响任何其他业务接口 / WebSocket / 外部接口。

路由清单：
  GET  /admin/login              登录页
  POST /admin/api/login          登录校验（账号 admin / 初始密码 123456，存于 DB）
  GET  /admin/logout             退出（清 session + cookie）
  GET  /admin                    后台主页（需登录，未登录跳 /admin/login）

  GET  /admin/api/members        本地会员列表（分页，page/page_size，默认每页 10）
  GET  /admin/api/cloud-users    代理云端 gluard /external/users（分页，每页 10），并标注已绑定本地会员
  POST /admin/api/bind           将某云端用户(userid)与某本地会员(local_user_id)建立绑定
  POST /admin/api/unbind         解绑（按本地会员 id 或云端 userid）

登录态用 HttpOnly Cookie（admin_session）保存 session token，
token 存于 admin_sessions 表（含过期时间），无任何第三方依赖。

会员与云端用户的绑定关系存入独立关系表 member_user_id_bind（纯英文表名，
定义在 models.py），不在 user_profiles.external_ref。1:1 唯一：一个会员只绑一个
云端用户，一个云端用户也只绑一个会员。
"""
import os
import json
import time
import logging
import asyncio
import secrets
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, Response

from database import SessionLocal
from models import (
    AdminUser, AdminSession, UserProfile, MemberUserIdBind, verify_password,
    AdminSetting, CarouselSlide, get_setting, set_setting,
    CAROUSEL_KEY_ENABLED, CAROUSEL_KEY_INTERVAL,
    CAROUSEL_KEY_BLOOD_USER_ID, DEFAULT_BLOOD_USER_ID,
    CAROUSEL_KEY_LIST_LIMIT, DEFAULT_CAROUSEL_LIST_LIMIT,
    MIN_CAROUSEL_LIST_LIMIT, MAX_CAROUSEL_LIST_LIMIT,
    CAROUSEL_KEY_POLL_MS, DEFAULT_CAROUSEL_POLL_MS,
    MIN_CAROUSEL_POLL_MS, MAX_CAROUSEL_POLL_MS, parse_carousel_poll_ms,
    DEFAULT_CAROUSEL_INTERVAL_MS, MIN_CAROUSEL_INTERVAL_MS, MAX_CAROUSEL_INTERVAL_MS,
    CAPTURE_KEY_LOW_LATENCY, DEFAULT_CAPTURE_LOW_LATENCY,
    CAPTURE_KEY_DECODE_BACKEND,
    CAPTURE_KEY_FRAME_WIDTH, CAPTURE_KEY_FRAME_HEIGHT,
    DEFAULT_CAPTURE_FRAME_WIDTH, DEFAULT_CAPTURE_FRAME_HEIGHT,
    STREAM_KEY_BACKEND, DEFAULT_STREAM_BACKEND, VALID_STREAM_BACKENDS,
    STREAM_KEY_ENCODER, DEFAULT_STREAM_ENCODER, VALID_STREAM_ENCODERS,
    STREAM_KEY_CHAIN, VALID_STREAM_CHAIN_IDS, STREAM_CHAIN_LABELS,
    parse_stream_chain, read_stream_chain_db, chain_first_backend,
    STREAM_KEY_CHAIN_RETRY_ON, STREAM_KEY_CHAIN_RETRY_SEC,
    MIN_STREAM_CHAIN_RETRY_SEC, MAX_STREAM_CHAIN_RETRY_SEC,
    parse_chain_retry_on, parse_chain_retry_sec, read_chain_retry_db,
    StunServer, get_enabled_stun_urls, STUN_URL_PREFIXES,
)
from config import settings
from core.metrics import metrics_collector
from core import client_log_store as client_log_store
from api.routes_client_log import read_client_log_config
from models import (
    CLIENT_LOG_KEY_ENABLED, CLIENT_LOG_KEY_CLIENT_MAX, CLIENT_LOG_KEY_SERVER_MAX,
    CLIENT_LOG_KEY_RETENTION_DAYS,
    MIN_CLIENT_LOG_CLIENT_MAX, MAX_CLIENT_LOG_CLIENT_MAX,
    MIN_CLIENT_LOG_SERVER_MAX, MAX_CLIENT_LOG_SERVER_MAX,
    MIN_CLIENT_LOG_RETENTION_DAYS, MAX_CLIENT_LOG_RETENTION_DAYS,
    CLIENT_SHOT_KEY_ENABLED, CLIENT_SHOT_KEY_MAX, CLIENT_SHOT_KEY_MAX_KB,
    MIN_CLIENT_SHOT_MAX, MAX_CLIENT_SHOT_MAX,
    MIN_CLIENT_SHOT_MAX_KB, MAX_CLIENT_SHOT_MAX_KB,
    CLIENT_SHOT_BURST_COUNT, CLIENT_SHOT_BURST_INTERVAL_SEC,
)

router = APIRouter()
logger = logging.getLogger(__name__)

_ADMIN_COOKIE = "admin_session"
_SESSION_HOURS = 24
_BASE = os.path.dirname(os.path.abspath(__file__))            # app/admin
_TEMPLATE_DIR = os.path.join(_BASE, "templates")              # app/admin/templates

_PAGE_SIZE = 10


def _read_html(name: str) -> str:
    with open(os.path.join(_TEMPLATE_DIR, name), encoding="utf-8") as f:
        return f.read()


def _current_admin(request: Request):
    """校验 admin_session cookie，返回当前登录用户名或 None。"""
    token = request.cookies.get(_ADMIN_COOKIE)
    if not token:
        return None
    db = SessionLocal()
    try:
        s = (
            db.query(AdminSession)
            .filter(AdminSession.token == token,
                    AdminSession.expires_at > datetime.utcnow())
            .first()
        )
        return s.username if s else None
    finally:
        db.close()


def _admin_json(request: Request):
    """API 鉴权：已登录返回 (username, None)，未登录返回 (None, JSONResponse 401)。"""
    u = _current_admin(request)
    if not u:
        return None, JSONResponse({"ok": False, "msg": "未登录"}, status_code=401)
    return u, None


def _page_params(page: int, page_size: int):
    """统一分页参数：page>=1，page_size 限制上限，返回 (page, page_size)。"""
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 10000))
    return page, page_size


def _bind_maps(db):
    """读取全部绑定关系，返回 (member_id->user_id, user_id->(member_id, member_name))。"""
    members = {m.id: m.name for m in db.query(UserProfile).all()}
    m2u = {}
    u2m = {}
    for b in db.query(MemberUserIdBind).all():
        m2u[b.member_id] = b.user_id
        u2m[b.user_id] = (b.member_id, members.get(b.member_id))
    return m2u, u2m


# ============================================================
# 页面 / 登录
# ============================================================
@router.get("/admin/login", response_class=HTMLResponse)
async def admin_login_page():
    return HTMLResponse(_read_html("login.html"))


@router.post("/admin/api/login")
async def admin_login(request: Request):
    form = await request.form()
    username = (form.get("username") or "").strip()
    password = form.get("password") or ""
    db = SessionLocal()
    try:
        user = db.query(AdminUser).filter(AdminUser.username == username).first()
        if not user or not verify_password(password, user.password_hash):
            return JSONResponse({"ok": False, "msg": "用户名或密码错误"}, status_code=401)
        token = secrets.token_urlsafe(32)
        expires = datetime.utcnow() + timedelta(hours=_SESSION_HOURS)
        db.add(AdminSession(token=token, username=user.username, expires_at=expires))
        db.commit()
    finally:
        db.close()
    resp = JSONResponse({"ok": True})
    resp.set_cookie(_ADMIN_COOKIE, token, httponly=True, samesite="lax", path="/admin")
    return resp


@router.get("/admin/logout")
async def admin_logout(request: Request):
    token = request.cookies.get(_ADMIN_COOKIE)
    if token:
        db = SessionLocal()
        try:
            db.query(AdminSession).filter(AdminSession.token == token).delete()
            db.commit()
        finally:
            db.close()
    resp = RedirectResponse("/admin/login", status_code=302)
    resp.delete_cookie(_ADMIN_COOKIE, path="/admin")
    return resp


@router.get("/admin", response_class=HTMLResponse)
async def admin_page(request: Request):
    if not _current_admin(request):
        return RedirectResponse("/admin/login", status_code=302)
    return HTMLResponse(_read_html("dashboard.html"))


# ============================================================
# 本地会员列表（分页）
# ============================================================
@router.get("/admin/api/members")
async def api_members(request: Request, page: int = 1, page_size: int = _PAGE_SIZE):
    u, err = _admin_json(request)
    if err:
        return err
    page, page_size = _page_params(page, page_size)
    db = SessionLocal()
    try:
        total = db.query(UserProfile).count()
        total_pages = max(1, (total + page_size - 1) // page_size)
        if page > total_pages:
            page = total_pages
        rows = (
            db.query(UserProfile)
            .order_by(UserProfile.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        m2u, _ = _bind_maps(db)
        data = [{
            "id": m.id,
            "name": m.name,
            "weight_kg": m.weight_kg,
            "height_cm": m.height_cm,
            "bound_user_id": m2u.get(m.id) or "",
        } for m in rows]
    finally:
        db.close()
    return JSONResponse({
        "ok": True,
        "list": data,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    })


# ============================================================
# 云端用户清单（代理 gluard /external/users，分页）
# ============================================================
@router.get("/admin/api/cloud-users")
async def api_cloud_users(request: Request, page: int = 1, page_size: int = _PAGE_SIZE):
    u, err = _admin_json(request)
    if err:
        return err
    page, page_size = _page_params(page, page_size)
    base = (settings.GLUARD_API_BASE or "https://wxmp.gluard.wawaji.com").rstrip("/")
    key = settings.EXTERNAL_API_KEY or ""
    url = f"{base}/external/users?key={urllib.parse.quote(key, safe='')}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "videoServer-admin/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
        payload = json.loads(raw)
    except urllib.error.HTTPError as e:
        return JSONResponse({"ok": False, "msg": f"云端返回 HTTP {e.code}", "errcode": e.code}, status_code=502)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": f"请求云端失败：{e}"}, status_code=502)

    if payload.get("errcode", 0) != 0:
        return JSONResponse({"ok": False, "msg": payload.get("errmsg", "云端错误"),
                              "errcode": payload.get("errcode")}, status_code=502)

    cloud_list = (payload.get("data") or {}).get("list", [])

    db = SessionLocal()
    try:
        _, u2m = _bind_maps(db)
    finally:
        db.close()

    out_all = []
    for c in cloud_list:
        cid = str(c.get("userid"))
        bound = u2m.get(cid)
        out_all.append({
            "userid": cid,
            "name": c.get("name") or "",
            "nickname": c.get("nickname") or "",
            "phone": c.get("phone") or "",
            "bound_local_id": bound[0] if bound else None,
            "bound_local_name": bound[1] if bound else None,
        })

    total = len(out_all)
    total_pages = max(1, (total + page_size - 1) // page_size)
    if page > total_pages:
        page = total_pages
    start = (page - 1) * page_size
    page_list = out_all[start:start + page_size]

    return JSONResponse({
        "ok": True,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "list": page_list,
    })


# ============================================================
# 绑定 / 解绑（对称：会员<->云端用户，存 member_user_id_bind）
# ============================================================
@router.post("/admin/api/bind")
async def api_bind(request: Request):
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    cloud_user_id = body.get("cloud_user_id")
    local_user_id = body.get("local_user_id")
    if cloud_user_id is None or local_user_id is None:
        return JSONResponse({"ok": False, "msg": "缺少参数"}, status_code=400)

    cid = str(cloud_user_id)
    db = SessionLocal()
    try:
        m = db.query(UserProfile).filter(UserProfile.id == int(local_user_id)).first()
        if not m:
            return JSONResponse({"ok": False, "msg": "本地会员不存在"}, status_code=404)
        # 1:1 唯一：清掉该会员的旧绑定，并清掉其它会员对同一云端用户的旧绑定
        db.query(MemberUserIdBind).filter(
            MemberUserIdBind.member_id == m.id
        ).delete(synchronize_session=False)
        db.query(MemberUserIdBind).filter(
            MemberUserIdBind.user_id == cid
        ).delete(synchronize_session=False)
        db.add(MemberUserIdBind(member_id=m.id, user_id=cid))
        db.commit()
        name = m.name
    finally:
        db.close()
    return JSONResponse({
        "ok": True,
        "cloud_user_id": cloud_user_id,
        "bound_local_id": int(local_user_id),
        "bound_local_name": name,
    })


@router.post("/admin/api/unbind")
async def api_unbind(request: Request):
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    local_user_id = body.get("local_user_id")
    cloud_user_id = body.get("cloud_user_id")
    db = SessionLocal()
    try:
        if local_user_id is not None:
            db.query(MemberUserIdBind).filter(
                MemberUserIdBind.member_id == int(local_user_id)
            ).delete(synchronize_session=False)
        elif cloud_user_id is not None:
            db.query(MemberUserIdBind).filter(
                MemberUserIdBind.user_id == str(cloud_user_id)
            ).delete(synchronize_session=False)
        else:
            return JSONResponse({"ok": False, "msg": "缺少参数"}, status_code=400)
        db.commit()
    finally:
        db.close()
    return JSONResponse({"ok": True})


# ============================================================
# 轮播设置（实时主页 info-col）
# ============================================================
@router.get("/admin/api/carousel/config")
async def api_carousel_config(request: Request):
    """读取轮播开关、间隔（毫秒）与幻灯片清单。"""
    u, err = _admin_json(request)
    if err:
        return err
    db = SessionLocal()
    try:
        enabled = get_setting(db, CAROUSEL_KEY_ENABLED, "1") != "0"
        raw = get_setting(db, CAROUSEL_KEY_INTERVAL, str(DEFAULT_CAROUSEL_INTERVAL_MS))
        try:
            interval_ms = int(raw)
        except (TypeError, ValueError):
            interval_ms = DEFAULT_CAROUSEL_INTERVAL_MS
        rows = (
            db.query(CarouselSlide)
            .order_by(CarouselSlide.sort_order, CarouselSlide.id)
            .all()
        )
        slides = [{
            "id": s.id,
            "type": s.slide_type,
            "title": s.title,
            "enabled": s.enabled,
            "sort_order": s.sort_order,
        } for s in rows]
        # 注意：必须在会话关闭前读取，避免 close() 后再查库
        blood_raw = get_setting(db, CAROUSEL_KEY_BLOOD_USER_ID, str(DEFAULT_BLOOD_USER_ID))
        list_limit_raw = get_setting(db, CAROUSEL_KEY_LIST_LIMIT,
                                     str(DEFAULT_CAROUSEL_LIST_LIMIT))
        poll_ms_raw = get_setting(db, CAROUSEL_KEY_POLL_MS,
                                  str(DEFAULT_CAROUSEL_POLL_MS))
    finally:
        db.close()
    try:
        blood_user_id = int(str(blood_raw).strip())
    except (TypeError, ValueError):
        blood_user_id = DEFAULT_BLOOD_USER_ID
    try:
        list_limit = int(str(list_limit_raw).strip())
    except (TypeError, ValueError):
        list_limit = DEFAULT_CAROUSEL_LIST_LIMIT
    list_limit = max(MIN_CAROUSEL_LIST_LIMIT, min(list_limit, MAX_CAROUSEL_LIST_LIMIT))

    return JSONResponse({
        "ok": True,
        "enabled": enabled,
        "interval_ms": interval_ms,
        "blood_user_id": blood_user_id,
        "list_limit": list_limit,
        "poll_ms": parse_carousel_poll_ms(poll_ms_raw),
        "slides": slides,
    })


@router.post("/admin/api/carousel/slide/toggle")
async def api_carousel_slide_toggle(request: Request):
    """启用 / 停用单张幻灯片（点击开关即生效，实时主页 60 秒内自动跟随）。

    入参：{ "slide_id": int, "enabled": bool|0/1 }
    返回：该页最新状态 + 当前启用总数（前端据此提示"全部停用"的兜底行为）。
    """
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    try:
        slide_id = int(body.get("slide_id"))
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "msg": "slide_id 必须是整数"}, status_code=400)

    raw_enabled = body.get("enabled", True)
    if isinstance(raw_enabled, str):
        enabled = 0 if raw_enabled.strip().lower() in ("0", "false", "no", "off", "") else 1
    else:
        enabled = 1 if raw_enabled else 0

    db = SessionLocal()
    try:
        row = db.query(CarouselSlide).filter(CarouselSlide.id == slide_id).first()
        if row is None:
            return JSONResponse({"ok": False, "msg": "幻灯片不存在"}, status_code=404)
        row.enabled = enabled
        db.commit()
        enabled_count = db.query(CarouselSlide).filter(CarouselSlide.enabled == 1).count()
    finally:
        db.close()

    return JSONResponse({
        "ok": True,
        "slide_id": slide_id,
        "enabled": enabled,
        "enabled_count": enabled_count,
    })


@router.post("/admin/api/carousel/interval")
async def api_carousel_interval(request: Request):
    """保存轮播开关与间隔（毫秒），带范围校验。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    if "enabled" not in body and "interval_ms" not in body:
        return JSONResponse({"ok": False, "msg": "缺少参数"}, status_code=400)

    interval_ms = None
    if "interval_ms" in body:
        try:
            interval_ms = int(body.get("interval_ms"))
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "msg": "间隔必须是整数毫秒"}, status_code=400)
        if interval_ms < MIN_CAROUSEL_INTERVAL_MS or interval_ms > MAX_CAROUSEL_INTERVAL_MS:
            return JSONResponse({
                "ok": False,
                "msg": f"间隔需在 {MIN_CAROUSEL_INTERVAL_MS // 1000}~{MAX_CAROUSEL_INTERVAL_MS // 1000} 秒之间",
            }, status_code=400)

    db = SessionLocal()
    try:
        if "enabled" in body:
            set_setting(db, CAROUSEL_KEY_ENABLED, "1" if body.get("enabled") else "0")
        if interval_ms is not None:
            set_setting(db, CAROUSEL_KEY_INTERVAL, str(interval_ms))
        enabled = get_setting(db, CAROUSEL_KEY_ENABLED, "1") != "0"
        final_raw = get_setting(db, CAROUSEL_KEY_INTERVAL, str(DEFAULT_CAROUSEL_INTERVAL_MS))
        try:
            final_ms = int(final_raw)
        except (TypeError, ValueError):
            final_ms = DEFAULT_CAROUSEL_INTERVAL_MS
    finally:
        db.close()
    return JSONResponse({"ok": True, "enabled": enabled, "interval_ms": final_ms})


@router.post("/admin/api/carousel/blood-user")
async def api_carousel_blood_user(request: Request):
    """保存「实时血糖」轮播页要拉取的云端用户 ID（默认 3）。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    raw = body.get("blood_user_id")
    try:
        user_id = int(str(raw).strip())
    except (TypeError, ValueError, AttributeError):
        return JSONResponse({"ok": False, "msg": "用户 ID 必须是整数"}, status_code=400)
    if user_id <= 0:
        return JSONResponse({"ok": False, "msg": "用户 ID 必须大于 0"}, status_code=400)

    db = SessionLocal()
    try:
        set_setting(db, CAROUSEL_KEY_BLOOD_USER_ID, str(user_id))
    finally:
        db.close()
    return JSONResponse({"ok": True, "blood_user_id": user_id})


@router.post("/admin/api/carousel/list-limit")
async def api_carousel_list_limit(request: Request):
    """保存「今日饮食 / 今日运动」列表固定显示的最近数据条数（默认 10）。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    raw = body.get("list_limit")
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError, AttributeError):
        return JSONResponse({"ok": False, "msg": "条数必须是整数"}, status_code=400)
    if n < MIN_CAROUSEL_LIST_LIMIT or n > MAX_CAROUSEL_LIST_LIMIT:
        return JSONResponse({
            "ok": False,
            "msg": f"条数需在 {MIN_CAROUSEL_LIST_LIMIT} ~ {MAX_CAROUSEL_LIST_LIMIT} 之间",
        }, status_code=400)

    db = SessionLocal()
    try:
        set_setting(db, CAROUSEL_KEY_LIST_LIMIT, str(n))
    finally:
        db.close()
    return JSONResponse({"ok": True, "list_limit": n})


@router.post("/admin/api/carousel/poll")
async def api_carousel_poll(request: Request):
    """保存云端三接口（血糖/饮食/运动）数据拉取间隔（毫秒，默认 60s）。

    这是「间隔」：前端首次加载仍会立即拉取一次，之后每隔 poll_ms 拉取一次。
    """
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    poll_ms = parse_carousel_poll_ms(body.get("poll_ms"))
    raw = body.get("poll_ms")
    # 非法值（非数字）明确拒绝，避免用户误输入被静默改成 60s
    try:
        int(float(str(raw).strip()))
    except (TypeError, ValueError, AttributeError):
        return JSONResponse({"ok": False, "msg": "间隔必须是数字"}, status_code=400)

    db = SessionLocal()
    try:
        set_setting(db, CAROUSEL_KEY_POLL_MS, str(poll_ms))
    finally:
        db.close()
    return JSONResponse({
        "ok": True,
        "poll_ms": poll_ms,
        "min_ms": MIN_CAROUSEL_POLL_MS,
        "max_ms": MAX_CAROUSEL_POLL_MS,
    })


# ============================================================
# 视频设置：采集端「低延迟采集」开关（可选功能，默认关闭）
# ============================================================
def _capture_flag_enabled(db) -> bool:
    raw = get_setting(db, CAPTURE_KEY_LOW_LATENCY, str(DEFAULT_CAPTURE_LOW_LATENCY))
    return str(raw).strip().lower() in ("1", "true", "on", "yes")


@router.get("/admin/api/capture/config")
async def api_capture_config(request: Request):
    """读取低延迟采集开关；actual_* 为采集线程当前实际生效值（来自同一进程）。"""
    u, err = _admin_json(request)
    if err:
        return err
    db = SessionLocal()
    try:
        enabled = _capture_flag_enabled(db)
        fw_cfg = get_setting(db, CAPTURE_KEY_FRAME_WIDTH, None)
        fh_cfg = get_setting(db, CAPTURE_KEY_FRAME_HEIGHT, None)
    finally:
        db.close()

    actual = None
    active_frame = _get_active_frame_size()
    try:
        import sys
        mod = sys.modules.get("main")       # 只取已加载模块，避免任何循环导入
        if mod is not None and getattr(mod, "pipeline", None):
            vi = getattr(mod.pipeline, "video_ingest", None)
            if vi is not None:
                actual = vi.get_capture_mode()
    except Exception:  # noqa: BLE001  状态观测失败不影响配置读取
        actual = None
    configured = None
    if fw_cfg is not None and fh_cfg is not None:
        try:
            configured = (int(str(fw_cfg).strip()), int(str(fh_cfg).strip()))
        except (TypeError, ValueError):
            configured = None
    default = (int(getattr(settings, "FRAME_WIDTH", DEFAULT_CAPTURE_FRAME_WIDTH)),
               int(getattr(settings, "FRAME_HEIGHT", DEFAULT_CAPTURE_FRAME_HEIGHT)))
    return JSONResponse({
        "ok": True,
        "low_latency": enabled,
        "actual": actual,
        "frame_size": {"configured": configured, "active": active_frame, "default": default},
    })


@router.post("/admin/api/capture/low-latency")
async def api_capture_low_latency(request: Request):
    """保存低延迟采集开关。采集线程每秒热读取一次，保存后约 1 秒生效，无需重启服务。

    关闭 = 原逻辑（采集端按 FPS_TARGET 节流读取）；
    开启 = 采集端全速抽干 RTSP 解码队列，deque(maxlen=2) 只保留最新帧。
    """
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    if "low_latency" not in body:
        return JSONResponse({"ok": False, "msg": "缺少参数 low_latency"}, status_code=400)
    raw = body.get("low_latency")
    if isinstance(raw, str):
        enabled = raw.strip().lower() in ("1", "true", "on", "yes")
    else:
        enabled = bool(raw)

    db = SessionLocal()
    try:
        set_setting(db, CAPTURE_KEY_LOW_LATENCY, "1" if enabled else "0")
        final = _capture_flag_enabled(db)
    finally:
        db.close()
    return JSONResponse({"ok": True, "low_latency": final})


# ---- 采集解码后端（GPU/CPU）实时查看与切换 ----
def _get_active_backend():
    """从本进程 pipeline 读取采集线程当前实际生效的解码后端。"""
    try:
        import sys
        mod = sys.modules.get("main")       # 只取已加载模块，避免任何循环导入
        if mod is not None and getattr(mod, "pipeline", None):
            vi = getattr(mod.pipeline, "video_ingest", None)
            if vi is not None:
                return (vi.get_backend_info() or {}).get("active")
    except Exception:  # noqa: BLE001
        pass
    return None


def _get_active_frame_size():
    """从本进程 pipeline 读取采集线程当前实际生效的输出分辨率。"""
    try:
        import sys
        mod = sys.modules.get("main")       # 只取已加载模块，避免任何循环导入
        if mod is not None and getattr(mod, "pipeline", None):
            vi = getattr(mod.pipeline, "video_ingest", None)
            if vi is not None:
                return vi.get_frame_size()
    except Exception:  # noqa: BLE001
        pass
    return None


@router.get("/admin/api/capture/backend")
async def api_capture_backend_get(request: Request):
    """GPU-only 采集：active 固定 gpu，configured 也归一为 gpu。"""
    u, err = _admin_json(request)
    if err:
        return err
    return JSONResponse({
        "ok": True,
        "configured": "gpu",
        "active": "gpu",
        "gpu_only": True,
    })


@router.post("/admin/api/capture/backend")
async def api_capture_backend_set(request: Request):
    """仅允许重新连接 GPU 解码器；CPU 采集后端已移除。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    backend = str(body.get("backend", "")).strip().lower()
    if backend == "cpu":
        return JSONResponse({"ok": False, "msg": "CPU 采集后端已移除，仅支持 GPU"}, status_code=400)
    if backend != "gpu":
        return JSONResponse({"ok": False, "msg": "backend 仅支持 gpu"}, status_code=400)

    db = SessionLocal()
    try:
        set_setting(db, CAPTURE_KEY_DECODE_BACKEND, "gpu")
    finally:
        db.close()

    switched = False
    try:
        import sys
        mod = sys.modules.get("main")
        if mod is not None and getattr(mod, "pipeline", None):
            vi = getattr(mod.pipeline, "video_ingest", None)
            if vi is not None:
                vi.request_backend_switch()
                switched = True
    except Exception:  # noqa: BLE001
        switched = False

    return JSONResponse({
        "ok": True, "backend": "gpu", "reconnect_triggered": switched,
        "msg": ("已触发 GPU 解码器重连（约 2~6 秒生效）"
                if switched else "已保存，将在下次采集重连时生效"),
    })


def _bump_build():
    """自增 app/BUILD.txt，触发大屏前端自动刷新（versionWatch 轮询）。"""
    try:
        import time as _t
        build_path = os.path.join(os.path.dirname(_BASE), "BUILD.txt")
        ts = _t.strftime("%Y%m%dT%H%M%S")
        with open(build_path, "w", encoding="utf-8") as f:
            f.write(ts)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] BUILD 自增失败（不影响功能）: {e}")


# ---- 播放方案链（① FLV / ② HLS / ③ WebRTC / ④ MJPEG：四项各自开关 + 顺序） ----
@router.get("/admin/api/stream/chain")
async def api_stream_chain_get(request: Request):
    """读取播放方案链（4 项有序 [{id,on}]）与「链用尽后定时重试」配置。"""
    u, err = _admin_json(request)
    if err:
        return err
    db = SessionLocal()
    try:
        chain = read_stream_chain_db(db)
        retry = read_chain_retry_db(db)
        backend = get_setting(db, STREAM_KEY_BACKEND, DEFAULT_STREAM_BACKEND)
    finally:
        db.close()
    return JSONResponse({
        "ok": True, "chain": chain,
        "backend": backend,
        "active": [x["id"] for x in chain if x["on"]],
        "retry_on": retry["on"], "retry_sec": retry["sec"],
        "retry_sec_min": MIN_STREAM_CHAIN_RETRY_SEC,
        "retry_sec_max": MAX_STREAM_CHAIN_RETRY_SEC,
    })


@router.post("/admin/api/stream/chain")
async def api_stream_chain_set(request: Request):
    """保存链（4 项开关 + 顺序）与定时重试配置，自增 BUILD 让大屏按新链从头启动。

    body: {"chain":[{"id":"flv","on":true},...,{"id":"mjpeg","on":false}],
           "retry_on":false, "retry_sec":60}
    数组顺序即优先级；链之外不再有任何隐式兜底（④ MJPEG 只有在链中开启才会被启动）。
    retry_on / retry_sec 为可选字段：不传则保持原值，便于旧调用只提交 chain。
    """
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    if not isinstance(body, dict) or "chain" not in body:
        return JSONResponse({"ok": False, "msg": "缺少 chain 数组"}, status_code=400)

    chain = parse_stream_chain(body.get("chain"))
    backend = chain_first_backend(chain)
    db = SessionLocal()
    try:
        set_setting(db, STREAM_KEY_CHAIN,
                    json.dumps(chain, ensure_ascii=False, separators=(",", ":")))
        set_setting(db, STREAM_KEY_BACKEND, backend)
        # 两个重试字段：只在本次请求显式携带时才写，避免旧调用把它们重置
        if "retry_on" in body:
            set_setting(db, STREAM_KEY_CHAIN_RETRY_ON,
                        "1" if parse_chain_retry_on(body.get("retry_on")) else "0")
        if "retry_sec" in body:
            # parse 内部已处理非数字 / 越界：回落默认 60 并 clamp 到 5~3600
            set_setting(db, STREAM_KEY_CHAIN_RETRY_SEC,
                        str(parse_chain_retry_sec(body.get("retry_sec"))))
        retry = read_chain_retry_db(db)
    finally:
        db.close()

    _bump_build()   # 大屏 versionWatch 自动重载，立即按新链启动
    active = [x["id"] for x in chain if x["on"]]
    human = (" → ".join(STREAM_CHAIN_LABELS.get(x, x) for x in active)
             if active else "（全部关闭）不启动任何播放方案")
    retry_txt = ("开启（每 %ds 从链首重试）" % retry["sec"] if retry["on"]
                 else "关闭（链走完即停住）")
    return JSONResponse({
        "ok": True, "chain": chain, "backend": backend, "active": active,
        "retry_on": retry["on"], "retry_sec": retry["sec"],
        "msg": "已保存，生效链：" + human + "；定时重试：" + retry_txt +
               "；大屏数秒内自动刷新并从头按新链尝试。",
    })


# ---- 旧「推流方式」单选接口：保留兼容，写入时把链收敛成「只启用该项」 ----
@router.get("/admin/api/stream/backend")
async def api_stream_backend_get(request: Request):
    """查看当前推流后端（= 链中第一个启用项）。"""
    u, err = _admin_json(request)
    if err:
        return err
    db = SessionLocal()
    try:
        configured = get_setting(db, STREAM_KEY_BACKEND, DEFAULT_STREAM_BACKEND)
    finally:
        db.close()
    if configured not in VALID_STREAM_BACKENDS:
        configured = DEFAULT_STREAM_BACKEND
    return JSONResponse({"ok": True, "backend": configured})


@router.post("/admin/api/stream/backend")
async def api_stream_backend_set(request: Request):
    """兼容旧单选接口：等价于把链设为「只启用该项」，避免与链配置撕裂。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    backend = str(body.get("backend", "")).strip().lower()
    if backend not in VALID_STREAM_BACKENDS:
        return JSONResponse(
            {"ok": False, "msg": "backend 仅支持 flv / hls / mjpeg / webrtc"}, status_code=400)

    chain = [{"id": cid, "on": (cid == backend)} for cid in VALID_STREAM_CHAIN_IDS]
    db = SessionLocal()
    try:
        set_setting(db, STREAM_KEY_BACKEND, backend)
        set_setting(db, STREAM_KEY_CHAIN, json.dumps(chain, separators=(",", ":")))
    finally:
        db.close()

    _bump_build()
    return JSONResponse({
        "ok": True, "backend": backend, "chain": chain,
        "msg": ("已保存并触发大屏刷新；该接口等价于「只启用 " + backend +
                "」的链，如需多方案协同请改用上面的链设置。"),
    })


# ---- 推流编码方式（NVENC 硬件 / libx264 软件）实时切换 ----
@router.get("/admin/api/stream/encoder")
async def api_stream_encoder_get(request: Request):
    """查看当前 WebRTC 编码方式（nvenc=GPU / libx264=CPU）。"""
    u, err = _admin_json(request)
    if err:
        return err
    db = SessionLocal()
    try:
        configured = get_setting(db, STREAM_KEY_ENCODER, DEFAULT_STREAM_ENCODER)
    finally:
        db.close()
    if configured not in VALID_STREAM_ENCODERS:
        configured = DEFAULT_STREAM_ENCODER
    try:
        from core import stream_encoder as _se
        nvenc_ok = _se.nvenc_supported()
    except Exception:  # noqa: BLE001
        nvenc_ok = False
    return JSONResponse({
        "ok": True, "encoder": configured,
        "nvenc_supported": nvenc_ok,
    })


@router.post("/admin/api/stream/encoder")
async def api_stream_encoder_set(request: Request):
    """切换 WebRTC 编码方式（NVENC 硬件编码 / libx264 软件编码），无需重启。

    写入 DB 后立即生效：正在进行的连接会在下一帧按新模式重建编码器；
    同时自增 BUILD 触发大屏刷新。nvenc 不可用时后端会自动回退 libx264。
    """
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    encoder = str(body.get("encoder", "")).strip().lower()
    if encoder not in VALID_STREAM_ENCODERS:
        return JSONResponse(
            {"ok": False, "msg": "encoder 仅支持 nvenc / libx264"}, status_code=400)

    db = SessionLocal()
    try:
        set_setting(db, STREAM_KEY_ENCODER, encoder)
    finally:
        db.close()

    # 立即切换运行中的编码器模式（已有连接下一帧重建）
    try:
        from core import stream_encoder as _se
        _se.set_encoder_mode(encoder)
    except Exception as _e:  # noqa: BLE001
        logger.warning("运行期切换编码器失败: %s", _e)

    _bump_build()
    return JSONResponse({
        "ok": True, "encoder": encoder,
        "msg": "已保存并即时切换编码方式（nvenc=GPU 硬件编码 / libx264=CPU 软编码）。",
    })


# ---- 输出分辨率（推流画面尺寸）实时查看与切换 ----
@router.get("/admin/api/capture/frame-size")
async def api_capture_frame_size_get(request: Request):
    """查看输出分辨率：configured=后台设置的期望值（null=未设置，跟随默认 640×480），
    active=采集线程当前实际生效值。"""
    u, err = _admin_json(request)
    if err:
        return err
    db = SessionLocal()
    try:
        w = get_setting(db, CAPTURE_KEY_FRAME_WIDTH, None)
        h = get_setting(db, CAPTURE_KEY_FRAME_HEIGHT, None)
    finally:
        db.close()
    configured = None
    if w is not None and h is not None:
        try:
            configured = (int(str(w).strip()), int(str(h).strip()))
        except (TypeError, ValueError):
            configured = None
    return JSONResponse({
        "ok": True,
        "configured": configured,
        "active": _get_active_frame_size(),
        "default": (int(getattr(settings, "FRAME_WIDTH", DEFAULT_CAPTURE_FRAME_WIDTH)),
                    int(getattr(settings, "FRAME_HEIGHT", DEFAULT_CAPTURE_FRAME_HEIGHT))),
    })


@router.post("/admin/api/capture/frame-size")
async def api_capture_frame_size_set(request: Request):
    """保存输出分辨率（如 1280×720 / 960×540 / 640×480），采集线程每秒热读取，约 1 秒生效，无需重启。

    降低分辨率可显著减小 MJPEG 推流体积、降低广告牌浏览器解码开销；人脸仍用原生高清帧，不受影响。
    """
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    try:
        w = int(str(body.get("width", "")).strip())
        h = int(str(body.get("height", "")).strip())
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "msg": "宽高必须为整数"}, status_code=400)
    if w < 160 or w > 1920 or h < 120 or h > 1080:
        return JSONResponse(
            {"ok": False, "msg": "分辨率需在 160×120 ~ 1920×1080 之间"}, status_code=400)

    db = SessionLocal()
    try:
        set_setting(db, CAPTURE_KEY_FRAME_WIDTH, str(w))
        set_setting(db, CAPTURE_KEY_FRAME_HEIGHT, str(h))
    finally:
        db.close()
    return JSONResponse({
        "ok": True, "width": w, "height": h,
        "msg": "已保存，采集线程约 1 秒后生效，无需重启",
    })


# ============================================================
# 性能监控看板（定位「服务器不定期 ~10s 卡死」）
# ============================================================
# ============================================================
# WebRTC STUN 服务器配置（后台可动态增删，实时生效，无需重启）
# ============================================================
@router.get("/admin/api/stun/list")
async def api_stun_list(request: Request):
    """列出全部 STUN 服务器（含停用项），供后台管理页渲染。"""
    u, err = _admin_json(request)
    if err:
        return err
    db = SessionLocal()
    try:
        rows = (
            db.query(StunServer)
            .order_by(StunServer.sort_order, StunServer.id)
            .all()
        )
        data = [{
            "id": r.id, "url": r.url, "note": r.note,
            "enabled": r.enabled, "sort_order": r.sort_order,
        } for r in rows]
    finally:
        db.close()
    return JSONResponse({"ok": True, "list": data})


@router.post("/admin/api/stun/add")
async def api_stun_add(request: Request):
    """添加一个 STUN 服务器（stun:/turn: 前缀白名单校验）。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    url = (body.get("url") or "").strip()
    note = (body.get("note") or "").strip()
    if not url:
        return JSONResponse({"ok": False, "msg": "url 不能为空"}, status_code=400)
    if not url.startswith(STUN_URL_PREFIXES):
        return JSONResponse(
            {"ok": False, "msg": "仅支持 stun:/turn: 前缀（形如 stun:host:port）"},
            status_code=400,
        )
    db = SessionLocal()
    try:
        if db.query(StunServer).filter(StunServer.url == url).first():
            return JSONResponse({"ok": False, "msg": "该 STUN 已存在"}, status_code=409)
        max_order = 0
        for r in db.query(StunServer).all():
            if r.sort_order and r.sort_order > max_order:
                max_order = r.sort_order
        db.add(StunServer(url=url, note=note, sort_order=max_order + 1, enabled=1))
        db.commit()
    finally:
        db.close()
    return JSONResponse({"ok": True, "msg": "已添加"})


@router.post("/admin/api/stun/delete")
async def api_stun_delete(request: Request):
    """删除指定 STUN 服务器。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    sid = body.get("id")
    if sid is None:
        return JSONResponse({"ok": False, "msg": "缺少 id"}, status_code=400)
    db = SessionLocal()
    try:
        row = db.query(StunServer).filter(StunServer.id == int(sid)).first()
        if not row:
            return JSONResponse({"ok": False, "msg": "不存在"}, status_code=404)
        db.delete(row)
        db.commit()
    finally:
        db.close()
    return JSONResponse({"ok": True, "msg": "已删除"})


@router.post("/admin/api/stun/toggle")
async def api_stun_toggle(request: Request):
    """启用 / 停用指定 STUN 服务器（实时生效，无需重启）。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    sid = body.get("id")
    raw = body.get("enabled", True)
    enabled = 1 if (raw is True or str(raw) in ("1", "true", "on", "yes")) else 0
    db = SessionLocal()
    try:
        row = db.query(StunServer).filter(StunServer.id == int(sid)).first()
        if not row:
            return JSONResponse({"ok": False, "msg": "不存在"}, status_code=404)
        row.enabled = enabled
        db.commit()
    finally:
        db.close()
    return JSONResponse({"ok": True, "enabled": enabled})


@router.post("/admin/api/stun/test")
async def api_stun_test(request: Request):
    """测试某个 STUN/TURN 地址的连通性（服务端真实发 STUN Binding 请求 / TCP 探测）。

    可传 id（查库取 url）或 url（直接测，适合添加前先验证）。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    sid = body.get("id")
    url = (body.get("url") or "").strip()
    db = SessionLocal()
    try:
        if not url and sid is not None:
            row = db.query(StunServer).filter(StunServer.id == int(sid)).first()
            if row:
                url = row.url
    finally:
        db.close()
    if not url:
        return JSONResponse({"ok": False, "msg": "缺少 url 或 id"}, status_code=400)
    try:
        from core.stun_probe import probe_stun
        result = probe_stun(url, timeout=4.0)
    except Exception as e:  # noqa: BLE001
        result = {"ok": False, "error": str(e)}
    return JSONResponse({"ok": True, "url": url, "result": result})


@router.post("/admin/api/stun/test_all")
async def api_stun_test_all(request: Request):
    """一次性并行探测所有 STUN/TURN，返回各自的响应时间与可达性。

    供后台「测试全部」按钮使用：服务端用线程池并行发送 STUN Binding 请求，
    不会阻塞事件循环，5 条大约 4 秒内全部返回（取最慢那条超时）。"""
    u, err = _admin_json(request)
    if err:
        return err
    db = SessionLocal()
    try:
        rows = (
            db.query(StunServer)
            .order_by(StunServer.sort_order, StunServer.id)
            .all()
        )
        items = [{"id": r.id, "url": r.url, "enabled": r.enabled} for r in rows]
    finally:
        db.close()

    async def _probe(it):
        try:
            from core.stun_probe import probe_stun
            res = await asyncio.to_thread(probe_stun, it["url"], 4.0)
            return {
                "id": it["id"],
                "url": it["url"],
                "enabled": it["enabled"],
                "ok": bool(res.get("ok")),
                "latency_ms": res.get("latency_ms"),
                "note": res.get("note"),
                "error": res.get("error"),
            }
        except Exception as e:  # noqa: BLE001
            return {
                "id": it["id"], "url": it["url"], "enabled": it["enabled"],
                "ok": False, "error": str(e),
            }

    results = await asyncio.gather(*[_probe(it) for it in items])
    return JSONResponse({"ok": True, "results": results})


@router.post("/admin/api/stun/reorder")
async def api_stun_reorder(request: Request):
    """按给定 id 顺序设置优先级（升序：排在前面的优先用于 NAT 穿透）。

    body: {"order": [id1, id2, id3, ...]} —— 列表即最终优先级顺序。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    order = body.get("order")
    if not isinstance(order, list) or not order:
        return JSONResponse({"ok": False, "msg": "order 需为 id 列表"}, status_code=400)
    db = SessionLocal()
    try:
        for idx, sid in enumerate(order):
            row = db.query(StunServer).filter(StunServer.id == int(sid)).first()
            if row:
                row.sort_order = idx + 1
        db.commit()
    finally:
        db.close()
    return JSONResponse({"ok": True, "msg": "优先级已保存（实时生效，无需重启）"})


@router.get("/admin/api/metrics")
async def api_metrics(request: Request):
    """返回系统/进程指标快照、时序（供迷你折线）、进程 Top、卡顿事件。"""
    u, err = _admin_json(request)
    if err:
        return err
    mc = metrics_collector
    with mc._lock:
        snap = mc._last_snapshot
        hist = list(mc.history)
        freezes = list(mc.freeze_events)

    series = {
        "ts": [], "cpu": [], "mem": [], "load1": [], "cam_stale": [], "cam_conn": [],
        "gpu_util": [], "gpu_temp": [], "gpu_dec": [], "gpu_enc": [],
    }
    for h in hist:
        series["ts"].append(round(h["ts"], 1))
        series["cpu"].append((h.get("cpu") or {}).get("percent"))
        series["mem"].append((h.get("mem") or {}).get("percent"))
        series["load1"].append((h.get("load") or [None, None, None])[0])
        cam = h.get("cam") or {}
        series["cam_stale"].append(cam.get("stale_sec"))
        series["cam_conn"].append(1 if cam.get("connected") else 0)
        gpu = h.get("gpu") or {}
        series["gpu_util"].append(gpu.get("gpu_percent"))
        series["gpu_temp"].append(gpu.get("temp_c"))
        series["gpu_dec"].append(gpu.get("dec_percent"))
        series["gpu_enc"].append(gpu.get("enc_percent"))

    return JSONResponse({
        "ok": True,
        "now": time.time(),
        "available": mc.available,
        "snapshot": snap,
        "series": series,
        "top_procs": (snap.get("top_procs") if snap else []) or [],
        "freeze_events": freezes,
        "history_len": len(hist),
    })


# ============================================================
# 客户端情况 / 诊断日志（后台只读 + 配置 + 清空）
# ------------------------------------------------------------
# 日志是「客户端浏览器本地生成 → 主动上报 → 服务端独立 SQLite 存储」，
# 与 /ws/live 实时数据通道、WebRTC 视频链路完全独立，清空日志不影响任何业务。
# ============================================================
def _clog_int(body, key, lo, hi):
    """配置整数校验：不在范围内抛 ValueError，由调用方转成 400。"""
    raw = body.get(key)
    if raw is None or raw == "":
        raise ValueError(key + " 不能为空")
    n = int(str(raw).strip())
    if n < lo or n > hi:
        raise ValueError("%s 需在 %d ~ %d 之间" % (key, lo, hi))
    return n


@router.get("/admin/api/client-log/config")
async def api_client_log_config(request: Request):
    """读取日志开关与各项上限（含当前存储用量）。"""
    u, err = _admin_json(request)
    if err:
        return err
    cfg = read_client_log_config()
    try:
        overview = client_log_store.store_stats()
        overview.update(client_log_store.shots_stats())
    except Exception as e:  # noqa: BLE001
        overview = {"total_logs": 0, "total_clients": 0, "db_size": 0, "error": str(e)}
    return JSONResponse({"ok": True, **cfg, "overview": overview})


@router.post("/admin/api/client-log/config")
async def api_client_log_config_set(request: Request):
    """保存日志配置。客户端 30 秒内自动跟随（无需重启、无需刷新大屏）。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    def optional_int(key, lo, hi, current):
        if key not in body:
            return current
        return _clog_int(body, key, lo, hi)

    current = read_client_log_config()
    try:
        client_max = optional_int(
            "client_max", MIN_CLIENT_LOG_CLIENT_MAX, MAX_CLIENT_LOG_CLIENT_MAX,
            current["client_max"])
        server_max = optional_int(
            "server_max", MIN_CLIENT_LOG_SERVER_MAX, MAX_CLIENT_LOG_SERVER_MAX,
            current["server_max"])
        retention_days = optional_int(
            "retention_days", MIN_CLIENT_LOG_RETENTION_DAYS, MAX_CLIENT_LOG_RETENTION_DAYS,
            current["retention_days"])
        shot_max = optional_int("shot_max", MIN_CLIENT_SHOT_MAX, MAX_CLIENT_SHOT_MAX,
                                current["shot_max"])
        shot_max_kb = optional_int("shot_max_kb", MIN_CLIENT_SHOT_MAX_KB,
                                   MAX_CLIENT_SHOT_MAX_KB, current["shot_max_kb"])
    except (ValueError, TypeError) as e:
        return JSONResponse({"ok": False, "msg": str(e)}, status_code=400)

    def bool_field(key, default):
        if key not in body:
            return default
        raw = body.get(key)
        if isinstance(raw, str):
            return raw.strip().lower() not in ("0", "false", "off", "no", "")
        return bool(raw)

    enabled = bool_field("enabled", current["enabled"])
    shot_enabled = bool_field("shot_enabled", current["shot_enabled"])

    db = SessionLocal()
    try:
        set_setting(db, CLIENT_LOG_KEY_ENABLED, "1" if enabled else "0")
        set_setting(db, CLIENT_LOG_KEY_CLIENT_MAX, str(client_max))
        set_setting(db, CLIENT_LOG_KEY_SERVER_MAX, str(server_max))
        set_setting(db, CLIENT_LOG_KEY_RETENTION_DAYS, str(retention_days))
        set_setting(db, CLIENT_SHOT_KEY_ENABLED, "1" if shot_enabled else "0")
        set_setting(db, CLIENT_SHOT_KEY_MAX, str(shot_max))
        set_setting(db, CLIENT_SHOT_KEY_MAX_KB, str(shot_max_kb))
    finally:
        db.close()
    return JSONResponse({"ok": True, **read_client_log_config()})


@router.get("/admin/api/client-log/clients")
async def api_client_log_clients(request: Request):
    """当前连接 + 历史连接客户端卡片列表（在线优先）。"""
    u, err = _admin_json(request)
    if err:
        return err
    cfg = read_client_log_config()
    try:
        clients = await asyncio.to_thread(
            client_log_store.list_clients, cfg["online_ttl_sec"])
        overview = client_log_store.store_stats()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "读取日志库失败：" + str(e)}, status_code=500)
    online = sum(1 for c in clients if c["online"])
    return JSONResponse({
        "ok": True, "clients": clients, "total": len(clients),
        "online": online, "history": len(clients) - online,
        "overview": overview, "build": cfg["build"],
        "online_ttl_sec": cfg["online_ttl_sec"],
    })


@router.get("/admin/api/client-log/logs")
async def api_client_log_logs(request: Request, client_id: str = "",
                              limit: int = 200, before_id: int = 0):
    """读取某客户端已上传服务端的日志（最新在前，支持向前翻页）。"""
    u, err = _admin_json(request)
    if err:
        return err
    if not client_id:
        return JSONResponse({"ok": False, "msg": "缺少 client_id"}, status_code=400)
    try:
        data = await asyncio.to_thread(
            client_log_store.get_logs, client_id, limit, before_id)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "读取日志失败：" + str(e)}, status_code=500)
    return JSONResponse({"ok": True, "client_id": client_id, **data})


@router.post("/admin/api/client-log/clear")
async def api_client_log_clear(request: Request):
    """清空服务端日志：带 client_id 清空单个客户端，不带则清空全部。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    cid = (body.get("client_id") or "").strip() if isinstance(body, dict) else ""
    try:
        data = await asyncio.to_thread(client_log_store.clear_logs, cid or None)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "清空失败：" + str(e)}, status_code=500)
    return JSONResponse({"ok": True, "scope": cid or "all", **data})


# ============================================================
# 远程截图：后台下发指令 -> 指定客户端截屏回传 -> 查看 / 删除
# ------------------------------------------------------------
# 截图是「后台主动要，客户端才拍」，不做后台常驻轮询；图片存独立日志库，
# 查看/删除只影响截图数据，不碰客户端本地日志与任何业务数据。
# ============================================================
@router.post("/admin/api/client-log/shot/request")
async def api_client_shot_request(request: Request):
    """给指定客户端下发截图指令：mode=one 单张 / burst 连拍。"""
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    cid = str(body.get("client_id") or "").strip()
    if not client_log_store.CLIENT_ID_RE.match(cid):
        return JSONResponse({"ok": False, "msg": "client_id 非法"}, status_code=400)
    if not await asyncio.to_thread(client_log_store.client_exists, cid):
        return JSONResponse({"ok": False, "msg": "该客户端尚未登记（需先打开过大屏页面）"},
                            status_code=404)
    mode = str(body.get("mode") or "one").strip()
    if mode == "one":
        kind, payload = "capture_one", {"count": 1, "interval_sec": 0}
    else:
        try:
            count = max(1, min(int(body.get("count") or CLIENT_SHOT_BURST_COUNT), 20))
            interval = max(2, min(int(body.get("interval_sec") or
                                     CLIENT_SHOT_BURST_INTERVAL_SEC), 300))
        except (TypeError, ValueError):
            return JSONResponse({"ok": False, "msg": "连拍参数错误"}, status_code=400)
        kind, payload = "capture_burst", {"count": count, "interval_sec": interval}
    res = await asyncio.to_thread(client_log_store.enqueue_command, cid, kind, payload)
    if res.get("error"):
        return JSONResponse({"ok": False, "msg": res["error"]}, status_code=400)
    return JSONResponse({"ok": True, "client_id": cid, **res,
                         "payload": payload,
                         "msg": "指令已排队，客户端 5 秒内自动领取"
                                + ("（连拍 %d 张，每 %ds）" % (payload["count"],
                                   payload["interval_sec"]) if kind == "capture_burst" else "")})


@router.get("/admin/api/client-log/commands")
async def api_client_shot_commands(request: Request, client_id: str = "", limit: int = 20):
    u, err = _admin_json(request)
    if err:
        return err
    rows = await asyncio.to_thread(
        client_log_store.list_commands, client_id or None, limit)
    return JSONResponse({"ok": True, "list": rows, "total": len(rows)})


@router.get("/admin/api/client-log/shots")
async def api_client_shot_list(request: Request, client_id: str = "", limit: int = 60):
    u, err = _admin_json(request)
    if err:
        return err
    rows = await asyncio.to_thread(
        client_log_store.list_shots, client_id or None, limit)
    return JSONResponse({"ok": True, "list": rows, "total": len(rows)})


@router.get("/admin/api/client-log/shot/{shot_id}")
async def api_client_shot_image(request: Request, shot_id: int):
    """直接返回图片二进制，供后台 <img src> 使用（需 admin 登录）。"""
    u, err = _admin_json(request)
    if err:
        return err
    item = await asyncio.to_thread(client_log_store.get_shot, shot_id)
    if item is None:
        return JSONResponse({"ok": False, "msg": "截图不存在或已删除"}, status_code=404)
    mime, blob = item
    return Response(content=blob, media_type=mime,
                    headers={"Cache-Control": "no-store",
                             "X-Content-Type-Options": "nosniff"})


@router.delete("/admin/api/client-log/shot/{shot_id}")
async def api_client_shot_delete(request: Request, shot_id: int):
    u, err = _admin_json(request)
    if err:
        return err
    data = await asyncio.to_thread(client_log_store.delete_shot, shot_id)
    return JSONResponse({"ok": True, **data})


@router.post("/admin/api/client-log/shots/clear")
async def api_client_shots_clear(request: Request):
    u, err = _admin_json(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    cid = (body.get("client_id") or "").strip() if isinstance(body, dict) else ""
    data = await asyncio.to_thread(client_log_store.clear_shots, cid or None)
    return JSONResponse({"ok": True, "scope": cid or "all", **data})

