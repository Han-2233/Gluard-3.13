# -*- coding: utf-8 -*-
"""
实时主页轮播 · 公开只读接口
==========================
供大屏 / 广告机的实时首页（static/index.html）拉取轮播配置与幻灯片。

设计为**只读且无需登录**：首页是展示屏，无法走登录态；接口只暴露后台已配置好的
展示内容，不含任何敏感字段。全部为新增路由，不改动任何既有接口。
"""
import json as _json
import threading
import time
import urllib.parse
import urllib.request
import urllib.error

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from config import settings
from database import SessionLocal
from models import (
    AdminSetting,
    CarouselSlide,
    get_setting,
    CAROUSEL_KEY_ENABLED,
    CAROUSEL_KEY_INTERVAL,
    CAROUSEL_KEY_BLOOD_USER_ID,
    CAROUSEL_KEY_LIST_LIMIT,
    CAROUSEL_KEY_POLL_MS,
    DEFAULT_CAROUSEL_INTERVAL_MS,
    DEFAULT_BLOOD_USER_ID,
    DEFAULT_CAROUSEL_LIST_LIMIT,
    DEFAULT_CAROUSEL_POLL_MS,
    MIN_CAROUSEL_INTERVAL_MS,
    MAX_CAROUSEL_INTERVAL_MS,
    MIN_CAROUSEL_LIST_LIMIT,
    MAX_CAROUSEL_LIST_LIMIT,
    parse_carousel_poll_ms,
)

router = APIRouter()


# ---- 轮播数据短缓存（TTL）----
# 背景：云端 /external/diet 用真实密钥响应约 10s（全量查询），bloodGlucose 1~4s。
# 大屏 15s 一轮询、浏览器同时打开、后台预览，每个周期都触发一次云端全量查询，
# 既让接口变慢，也白白增加云端压力。
# 饮食/运动记录是分钟级数据，缓存 30s 不影响观感；血糖偏实时，缓存 10s。
# 拉取失败也短缓存（5s），避免云端故障时被轮询风暴放大。
_CAROUSEL_TTL = {"diet": 30.0, "exercise": 30.0, "blood": 10.0}
_CAROUSEL_ERR_TTL = 5.0
_cache_lock = threading.Lock()
_cache_store = {}  # key -> (expire_at_monotonic, (data, err))


def _cache_get(key):
    with _cache_lock:
        item = _cache_store.get(key)
        if item and item[0] > time.monotonic():
            return item[1]
    return None


def _cache_set(key, value, ttl):
    with _cache_lock:
        # 简单防膨胀：缓存条目本身很少（按 user_id+limit 维度），无需淘汰
        _cache_store[key] = (time.monotonic() + ttl, value)


async def _carousel_cached(kind, key, producer):
    """带 TTL 的线程池调用。

    producer 为阻塞函数（云端拉取），经 run_in_threadpool 执行，避免堵死事件循环；
    同一 key 在 TTL 内直接返回缓存，多个客户端（大屏/浏览器/预览）共享一次上游结果。
    返回 (data, err)，与 producer 的返回结构一致。
    """
    hit = _cache_get(key)
    if hit is not None:
        return hit
    result = await run_in_threadpool(producer)
    ok = bool(result) and result[0] is not None
    _cache_set(key, result, _CAROUSEL_TTL.get(kind, 15.0) if ok else _CAROUSEL_ERR_TTL)
    return result


@router.get("/api/carousel")
async def api_carousel():
    """返回轮播开关、间隔与启用中的幻灯片列表（按 sort_order 排序）。"""
    db = SessionLocal()
    try:
        enabled_raw = get_setting(db, CAROUSEL_KEY_ENABLED, "1")
        interval_raw = get_setting(db, CAROUSEL_KEY_INTERVAL,
                                   str(DEFAULT_CAROUSEL_INTERVAL_MS))
        try:
            interval_ms = int(interval_raw)
        except (TypeError, ValueError):
            interval_ms = DEFAULT_CAROUSEL_INTERVAL_MS
        # 夹紧到合法区间，避免异常值导致页面卡死或疯狂切换
        interval_ms = max(MIN_CAROUSEL_INTERVAL_MS,
                          min(interval_ms, MAX_CAROUSEL_INTERVAL_MS))
        # 饮食/运动列表条数（后台可改，默认 10）
        list_limit_raw = get_setting(db, CAROUSEL_KEY_LIST_LIMIT,
                                     str(DEFAULT_CAROUSEL_LIST_LIMIT))
        # 云端三接口数据拉取间隔（后台可改，默认 60s）；首次仍立即拉取，之后按此间隔
        poll_ms_raw = get_setting(db, CAROUSEL_KEY_POLL_MS,
                                  str(DEFAULT_CAROUSEL_POLL_MS))

        rows = (
            db.query(CarouselSlide)
            .filter(CarouselSlide.enabled == 1)
            .order_by(CarouselSlide.sort_order, CarouselSlide.id)
            .all()
        )
        slides = [{
            "id": s.id,
            "type": s.slide_type,
            "title": s.title,
            "body": s.body,
            "image_url": s.image_url,
            "duration_ms": s.duration_ms,
        } for s in rows]
    finally:
        db.close()

    try:
        list_limit = int(str(list_limit_raw).strip())
    except (TypeError, ValueError):
        list_limit = DEFAULT_CAROUSEL_LIST_LIMIT
    list_limit = max(MIN_CAROUSEL_LIST_LIMIT,
                     min(list_limit, MAX_CAROUSEL_LIST_LIMIT))

    return JSONResponse({
        "ok": True,
        "enabled": str(enabled_raw) != "0",
        "interval_ms": interval_ms,
        "list_limit": list_limit,
        "poll_ms": parse_carousel_poll_ms(poll_ms_raw),
        "slides": slides,
    })


def _get_cloud_json(path: str, params: dict):
    """GET 云端 {base}{path}?params，校验收尾，返回 (data, err)。

    约定：云端返回 {errcode:0, errmsg:'success', data:{...}}；
    errcode 非 0 视为失败并返回 errmsg。

    注意：这是**阻塞**函数（urllib，超时 15s）。绝不能在 async 端点里直接调用，
    必须 `await run_in_threadpool(_get_cloud_json, ...)`，否则会堵死整个事件循环，
    导致 /api/pending、face 等所有接口一起超时（frp 侧表现为 502）。
    """
    base = (settings.GLUARD_API_BASE or "https://wxmp.gluard.wawaji.com").rstrip("/")
    url = f"{base}{path}?" + urllib.parse.urlencode(
        params, quote_via=urllib.parse.quote)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "videoServer-carousel/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = _json.loads(resp.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        return None, f"云端返回 HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return None, f"拉取失败：{e}"

    if not isinstance(payload, dict) or payload.get("errcode") != 0:
        msg = payload.get("errmsg") if isinstance(payload, dict) else "云端数据异常"
        return None, str(msg or "云端数据异常")
    return payload.get("data") or {}, ""


def _carousel_user_id():
    """轮播页统一使用的云端用户 ID（后台「轮播设置」可改）。"""
    db = SessionLocal()
    try:
        raw = get_setting(db, CAROUSEL_KEY_BLOOD_USER_ID, str(DEFAULT_BLOOD_USER_ID))
    finally:
        db.close()

    try:
        user_id = int(str(raw).strip())
    except (TypeError, ValueError):
        user_id = DEFAULT_BLOOD_USER_ID
    return user_id if user_id > 0 else DEFAULT_BLOOD_USER_ID


def _carousel_list_limit():
    """读取后台配置的「最近数据条数」（饮食/运动列表固定显示几条）。

    后台「轮播设置」可改，默认 10；非法值回退默认，并夹紧到合法区间。
    """
    db = SessionLocal()
    try:
        raw = get_setting(db, CAROUSEL_KEY_LIST_LIMIT,
                          str(DEFAULT_CAROUSEL_LIST_LIMIT))
    finally:
        db.close()
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_CAROUSEL_LIST_LIMIT
    return max(MIN_CAROUSEL_LIST_LIMIT, min(n, MAX_CAROUSEL_LIST_LIMIT))


def _fetch_blood_from_cloud(user_id: int, date: str = None, hours: int = 24):
    """向云端 gluard 的对外接口 /external/bloodGlucose 取指定用户某天的血糖数据。

    参数 hours（4/8/12/24）对应云端的 range，默认 24（整天）。
    不传 date 时，云端会自动定位到「最新有数据的那天」。

    返回 (payload_dict | None, err_msg)。
    该接口与 /external/users 共用同一把密钥 EXTERNAL_API_KEY。

    注意：这是**阻塞**函数（urllib，超时 15s），必须经 run_in_threadpool 调用，
    不能直接在 async 端点里跑（会堵死事件循环 → 全站 502）。
    """
    base = (settings.GLUARD_API_BASE or "https://wxmp.gluard.wawaji.com").rstrip("/")
    key = settings.EXTERNAL_API_KEY or ""
    params = {
        "key": key,
        "user_id": str(user_id),
        "range": str(hours if hours in (4, 8, 12, 24) else 24),
    }
    if date:
        params["date"] = date
    url = f"{base}/external/bloodGlucose?" + urllib.parse.urlencode(
        params, quote_via=urllib.parse.quote)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "videoServer-carousel/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = _json.loads(resp.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        return None, f"云端返回 HTTP {e.code}"
    except Exception as e:  # noqa: BLE001
        return None, f"拉取失败：{e}"

    if not isinstance(payload, dict) or payload.get("errcode") != 0:
        return None, str(payload.get("errmsg") if isinstance(payload, dict) else "云端数据异常")
    return payload.get("data") or {}, ""


def _load_blood(user_id: int):
    """血糖数据完整加载逻辑：主查询 + 「今日无记录但有最新值」的按日期兜底重查。

    阻塞函数（含最多两次云端 HTTP），必须经 run_in_threadpool / 缓存包装调用。
    返回 (data_dict | None, err_msg)。
    """
    data, err = _fetch_blood_from_cloud(user_id)
    if data is None:
        return None, err

    # 兜底：今日无记录但有最新值 → 按最新值所在日期重取一次
    if not data.get("day_records") and data.get("latest_blood_sugar"):
        latest_date = str(data["latest_blood_sugar"].get("record_time") or "")[:10]
        if latest_date:
            retry, err2 = _fetch_blood_from_cloud(user_id, latest_date)
            if retry is not None and retry.get("day_records"):
                data = retry
                data["_fallback_date"] = latest_date
    return data, ""


@router.get("/api/carousel/blood")
async def api_carousel_blood():
    """实时主页「实时血糖」轮播页数据源：代理云端 gluard 的血糖对外接口。

    user_id 取自 admin_settings 的 blood_glucose_user_id（后台可改，默认 3）。
    兜底：若今天没有记录，但存在最新血糖值，则自动改用最新值所在日期的数据，
    避免大屏出现"有数值却没曲线"的尴尬。
    """
    # user_id 读取与云端拉取都是阻塞 IO，统一放线程池，避免堵死事件循环；
    # 再加 TTL 缓存：大屏/浏览器/预览共享一次上游结果（bloodGlucose 云端要 1~4s）
    user_id = await run_in_threadpool(_carousel_user_id)

    data, err = await _carousel_cached(
        "blood", "blood:%s" % user_id,
        lambda: _load_blood(user_id))
    if data is None:
        return JSONResponse({"ok": False, "msg": err or "无法获取血糖数据",
                             "user_id": user_id})

    return JSONResponse({
        "ok": True,
        "user_id": data.get("user_id", user_id),
        "user_name": data.get("user_name", ""),
        "date": data.get("date", ""),
        "prev_date": data.get("prev_date", ""),
        "range": data.get("range", 24),
        "has_active_device": bool(data.get("has_active_device")),
        "latest": data.get("latest_blood_sugar"),
        "records": data.get("day_records") or [],
        "prev_records": data.get("prev_records") or [],
        "stats": data.get("day_stats"),
        "thresholds": data.get("thresholds") or {"low": 3.9, "high": 7.8},
    })


@router.get("/api/carousel/diet")
async def api_carousel_diet(limit: int = None):
    """实时主页「今日饮食」轮播页数据源：代理云端 gluard 的饮食对外接口 /external/diet。

    与血糖页共用同一个「监测对象」（admin_settings.blood_glucose_user_id），
    后台改一次即可让血糖页与饮食页同时跟随。

    默认使用**最近有数据的 N 条**（mode=recent，可跨天）：某天没数据时也能显示
    上一次的饮食记录，避免大屏留白。前端每行会显示具体日期。
    N 取后台「轮播设置 → 饮食/运动列表条数」（默认 10）。

    查询参数：
      - limit 返回条数上限 1~50；不传则用后台配置值（默认 10）
    """
    # DB 读取与云端拉取都是阻塞 IO，放线程池执行，避免堵死事件循环；
    # TTL 缓存让大屏/浏览器/预览共享一次上游结果（diet 云端要 ~10s）
    user_id = await run_in_threadpool(_carousel_user_id)

    if limit is None:
        limit = await run_in_threadpool(_carousel_list_limit)
    else:
        limit = DEFAULT_CAROUSEL_LIST_LIMIT if not (1 <= limit <= 50) else limit

    data, err = await _carousel_cached(
        "diet", "diet:%s:%s" % (user_id, limit),
        lambda: _get_cloud_json("/external/diet", {
            "key": settings.EXTERNAL_API_KEY or "",
            "user_id": str(user_id),
            "mode": "recent",
            "limit": str(limit),
        }))
    if data is None:
        return JSONResponse({"ok": False, "msg": err or "无法获取饮食数据",
                             "user_id": user_id})

    stats = data.get("day_stats") or {}

    return JSONResponse({
        "ok": True,
        "user_id": data.get("user_id", user_id),
        "user_name": data.get("user_name", ""),
        "date": data.get("date", ""),
        "start_date": data.get("start_date", ""),
        "mode": data.get("mode", "recent"),
        "limit": data.get("limit", limit),
        "records": data.get("records") or [],
        "stats": {
            "meal_count": stats.get("meal_count", 0),
            "total_energy": stats.get("total_energy", 0),
            "by_meal_type": stats.get("by_meal_type") or {},
        },
    })


@router.get("/api/carousel/exercise")
async def api_carousel_exercise(limit: int = None):
    """实时主页「今日运动」轮播页数据源：代理云端 gluard 的运动对外接口 /external/exercise。

    与血糖页、饮食页共用同一个「监测对象」（admin_settings.blood_glucose_user_id），
    后台改一次即可让三页同时跟随。

    默认使用**最近有数据的 N 条**（mode=recent，可跨天）：某天没数据时也能显示
    上一次的运动记录，避免大屏留白。前端每行会显示具体日期。
    N 取后台「轮播设置 → 饮食/运动列表条数」（默认 10）。

    查询参数：
      - limit 返回条数上限 1~50；不传则用后台配置值（默认 10）
    """
    # 同饮食页：DB 读取与云端拉取都放线程池，避免堵死事件循环；同样加 TTL 缓存
    user_id = await run_in_threadpool(_carousel_user_id)

    if limit is None:
        limit = await run_in_threadpool(_carousel_list_limit)
    else:
        limit = DEFAULT_CAROUSEL_LIST_LIMIT if not (1 <= limit <= 50) else limit

    data, err = await _carousel_cached(
        "exercise", "exercise:%s:%s" % (user_id, limit),
        lambda: _get_cloud_json("/external/exercise", {
            "key": settings.EXTERNAL_API_KEY or "",
            "user_id": str(user_id),
            "mode": "recent",
            "limit": str(limit),
        }))
    if data is None:
        return JSONResponse({"ok": False, "msg": err or "无法获取运动数据",
                             "user_id": user_id})

    stats = data.get("day_stats") or {}

    return JSONResponse({
        "ok": True,
        "user_id": data.get("user_id", user_id),
        "user_name": data.get("user_name", ""),
        "date": data.get("date", ""),
        "start_date": data.get("start_date", ""),
        "mode": data.get("mode", "recent"),
        "limit": data.get("limit", limit),
        "records": data.get("records") or [],
        "stats": {
            "record_count": stats.get("record_count", 0),
            "total_duration": stats.get("total_duration", 0),
            "total_calories": stats.get("total_calories", 0),
            "by_project": stats.get("by_project") or {},
        },
    })


# ---- 图片同源代理（供前端 fetch → createImageBitmap → canvas，绕开老浏览器 <img> 绿屏）----
# 背景：云端饮食图是 https://wxmp.gluard.wawaji.com/health/sinocare-image?... 的外链，
# 服务端取图没 CORS 问题，但浏览器端 <img> 在老 Android 内核长跑后解码位图会坏（变绿），
# 前端只能用 fetch→createImageBitmap→canvas 绕开 <img>；而该外链无 CORS 头，
# 浏览器 fetch 会被拦。故由本接口在服务端取字节、原样回传，前端 fetch 同源地址即可。
# 只读、无需登录（大屏无登录态）；只允许本白名单 host + path，杜绝被当开放代理/SSRF。
_IMG_PROXY_ALLOW_HOST = "wxmp.gluard.wawaji.com"
_IMG_PROXY_ALLOW_PATH = "/health/sinocare-image"


@router.get("/api/carousel/image")
async def api_carousel_image(u: str = ""):
    """把 gluard 云端图片字节同源转发给大屏，供 canvas 呈现；非白名单 URL 一律 400。"""
    if not u:
        return Response(status_code=400)
    try:
        p = urllib.parse.urlsplit(u)
        port = p.port
    except Exception:  # noqa: BLE001（含非数字端口的 ValueError）
        return Response(status_code=400)
    # 强制 https + 精确 host/path；用户名/端口/fragment 一律拒绝，防止 URL 混淆绕过白名单
    if (p.scheme.lower() != "https" or (p.hostname or "").lower() != _IMG_PROXY_ALLOW_HOST
            or p.path != _IMG_PROXY_ALLOW_PATH or p.username or p.password
            or port not in (None, 443) or p.fragment):
        return Response(status_code=400)
    # 用白名单常量重建 URL，绝不把客户端传入的原始串直接交给 urllib（杜绝走私参数）
    safe_url = "https://" + _IMG_PROXY_ALLOW_HOST + _IMG_PROXY_ALLOW_PATH + "?" + p.query
    # 图片缓存：云端图约 5s/张，TTL 内命中直接回字节（大屏/预览/重建共享一次拉取）
    cache_key = "img:" + safe_url
    hit = _cache_get(cache_key)
    if hit is not None:
        body, ctype = hit
    else:
        try:
            req = urllib.request.Request(
                safe_url, headers={"User-Agent": "videoServer-carousel-img/1.0"})
            body, ctype = await run_in_threadpool(_fetch_image_bytes, req)
        except Exception:  # noqa: BLE001
            return Response(status_code=502)
        if body and (ctype or "").startswith("image/"):
            _cache_set(cache_key, (body, ctype), 3600.0)
    if not body or not (ctype or "").startswith("image/"):
        return Response(status_code=502)
    # 同源、可被浏览器正常缓存；no-transform 防止代理压缩改写字节
    return Response(content=body, media_type=ctype,
                    headers={"Cache-Control": "public, max-age=3600, no-transform"})


def _fetch_image_bytes(req):
    """阻塞取图（放线程池）：返回 (bytes, content-type)，上限 3MB 防超大图打爆内存。"""
    with urllib.request.urlopen(req, timeout=15) as resp:
        ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip()
        body = resp.read(3 * 1024 * 1024 + 1)
    if len(body) > 3 * 1024 * 1024:
        return b"", ctype
    return body, ctype
