# -*- coding: utf-8 -*-
"""客户端诊断日志 / 远程截图：公开配置下发 + 日志接收 + 截图指令与回传。

* GET  /api/client-log/config        —— 客户端读取日志/截图开关与各项上限
* POST /api/client-log/push          —— 每 5 秒批量上报本地日志 + 状态心跳
* GET  /api/client-log/poll          —— 领取后台下发的截图指令（独立于日志开关）
* POST /api/client-log/shot          —— 回传一张浏览器画面截图
* POST /api/client-log/command/ack   —— 回报指令执行进度

这些接口是**独立的 HTTP 通道**，不修改 WebSocket、WebRTC、识别与人脸业务；
数据写入独立 SQLite（core/client_log_store.py），不污染主业务库。
"""
import asyncio
import os
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from database import SessionLocal
from models import (
    get_setting,
    CLIENT_LOG_KEY_ENABLED, DEFAULT_CLIENT_LOG_ENABLED,
    CLIENT_LOG_KEY_CLIENT_MAX, DEFAULT_CLIENT_LOG_CLIENT_MAX,
    MIN_CLIENT_LOG_CLIENT_MAX, MAX_CLIENT_LOG_CLIENT_MAX,
    CLIENT_LOG_KEY_SERVER_MAX, DEFAULT_CLIENT_LOG_SERVER_MAX,
    MIN_CLIENT_LOG_SERVER_MAX, MAX_CLIENT_LOG_SERVER_MAX,
    CLIENT_LOG_KEY_RETENTION_DAYS, DEFAULT_CLIENT_LOG_RETENTION_DAYS,
    MIN_CLIENT_LOG_RETENTION_DAYS, MAX_CLIENT_LOG_RETENTION_DAYS,
    CLIENT_LOG_PUSH_INTERVAL_MS, CLIENT_LOG_ONLINE_TTL_SEC,
    CLIENT_SHOT_KEY_ENABLED, DEFAULT_CLIENT_SHOT_ENABLED,
    CLIENT_SHOT_KEY_MAX, DEFAULT_CLIENT_SHOT_MAX,
    MIN_CLIENT_SHOT_MAX, MAX_CLIENT_SHOT_MAX,
    CLIENT_SHOT_KEY_MAX_KB, DEFAULT_CLIENT_SHOT_MAX_KB,
    MIN_CLIENT_SHOT_MAX_KB, MAX_CLIENT_SHOT_MAX_KB,
    CLIENT_SHOT_BURST_COUNT, CLIENT_SHOT_BURST_INTERVAL_SEC,
)
from core import client_log_store as store

router = APIRouter()
_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _build_id():
    try:
        with open(os.path.join(_APP_DIR, "BUILD.txt"), encoding="utf-8") as f:
            return f.read().strip() or "dev"
    except OSError:
        return "dev"


def _int_setting(raw, default, lo, hi):
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError, AttributeError):
        return default
    return max(lo, min(n, hi))


def read_client_log_config():
    """读取后台配置（供公开接口与 /admin 后台共用，避免两处默认值漂移）。"""
    db = SessionLocal()
    try:
        enabled = str(get_setting(
            db, CLIENT_LOG_KEY_ENABLED, str(DEFAULT_CLIENT_LOG_ENABLED))).strip() != "0"
        client_max = _int_setting(
            get_setting(db, CLIENT_LOG_KEY_CLIENT_MAX, str(DEFAULT_CLIENT_LOG_CLIENT_MAX)),
            DEFAULT_CLIENT_LOG_CLIENT_MAX,
            MIN_CLIENT_LOG_CLIENT_MAX, MAX_CLIENT_LOG_CLIENT_MAX)
        server_max = _int_setting(
            get_setting(db, CLIENT_LOG_KEY_SERVER_MAX, str(DEFAULT_CLIENT_LOG_SERVER_MAX)),
            DEFAULT_CLIENT_LOG_SERVER_MAX,
            MIN_CLIENT_LOG_SERVER_MAX, MAX_CLIENT_LOG_SERVER_MAX)
        retention_days = _int_setting(
            get_setting(db, CLIENT_LOG_KEY_RETENTION_DAYS,
                        str(DEFAULT_CLIENT_LOG_RETENTION_DAYS)),
            DEFAULT_CLIENT_LOG_RETENTION_DAYS,
            MIN_CLIENT_LOG_RETENTION_DAYS, MAX_CLIENT_LOG_RETENTION_DAYS)
        shot_enabled = str(get_setting(
            db, CLIENT_SHOT_KEY_ENABLED, str(DEFAULT_CLIENT_SHOT_ENABLED))).strip() != "0"
        shot_max = _int_setting(
            get_setting(db, CLIENT_SHOT_KEY_MAX, str(DEFAULT_CLIENT_SHOT_MAX)),
            DEFAULT_CLIENT_SHOT_MAX, MIN_CLIENT_SHOT_MAX, MAX_CLIENT_SHOT_MAX)
        shot_max_kb = _int_setting(
            get_setting(db, CLIENT_SHOT_KEY_MAX_KB, str(DEFAULT_CLIENT_SHOT_MAX_KB)),
            DEFAULT_CLIENT_SHOT_MAX_KB, MIN_CLIENT_SHOT_MAX_KB, MAX_CLIENT_SHOT_MAX_KB)
    finally:
        db.close()
    return {
        "enabled": enabled,
        "client_max": client_max,
        "server_max": server_max,
        "retention_days": retention_days,
        "push_interval_ms": CLIENT_LOG_PUSH_INTERVAL_MS,
        "online_ttl_sec": CLIENT_LOG_ONLINE_TTL_SEC,
        "shot_enabled": shot_enabled,
        "shot_max": shot_max,
        "shot_max_kb": shot_max_kb,
        "burst_count": CLIENT_SHOT_BURST_COUNT,
        "burst_interval_sec": CLIENT_SHOT_BURST_INTERVAL_SEC,
        "build": _build_id(),
    }


def _client_ip(request: Request) -> str:
    """真实来源 IP；仅在来源为 loopback 时才信任 XFF / X-Real-IP。"""
    try:
        ip = request.client.host if request.client else ""
    except Exception:  # noqa: BLE001
        ip = ""
    if ip in ("127.0.0.1", "::1"):
        for h in ("x-forwarded-for", "x-real-ip"):
            v = (request.headers.get(h) or "").strip()
            if v:
                ip = v.split(",")[0].strip()
                break
    return ip


@router.get("/api/client-log/config")
async def client_log_config():
    """客户端拉取日志配置：开关 / 本地保留条数 / 上报间隔。"""
    cfg = read_client_log_config()
    return JSONResponse({
        "ok": True,
        "server_time": time.time(),
        **cfg,
    })


@router.post("/api/client-log/push")
async def client_log_push(request: Request):
    """批量接收客户端日志。即使 logs 为空也要上报（作为在线心跳）。

    body: {client_id, build?, ua?, logs:[{t,level,source,msg}], stats:{...}}
    """
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    cfg = read_client_log_config()
    if not cfg["enabled"]:
        # 后台关闭日志：不写库，也不让客户端报错（仅停止采集/上报）
        return JSONResponse({"ok": True, "accepted": 0, "disabled": True})

    cid = str(body.get("client_id") or "").strip()
    if not store.CLIENT_ID_RE.match(cid):
        return JSONResponse({"ok": False, "msg": "client_id 非法"}, status_code=400)

    logs = body.get("logs") or []
    if not isinstance(logs, list):
        logs = []
    if len(logs) > store.MAX_LOGS_PER_PUSH:
        logs = logs[:store.MAX_LOGS_PER_PUSH]

    ua = str(body.get("ua") or (request.headers.get("user-agent") or ""))
    result = await asyncio.to_thread(
        store.ingest,
        cid, _client_ip(request), ua,
        str(body.get("build") or ""),
        logs, body.get("stats"),
        cfg["server_max"], cfg["retention_days"],
    )
    # 顺路领取截图指令（与 /poll 双通道；take_commands 锁内原子，不会重复执行）
    commands = []
    if cfg["shot_enabled"]:
        commands = await asyncio.to_thread(store.take_commands, cid)
    return JSONResponse({
        "ok": True,
        "accepted": result.get("accepted", 0),
        "client_total": result.get("client_total", 0),
        "disabled": False,
        "client_max": cfg["client_max"],
        "push_interval_ms": cfg["push_interval_ms"],
        "commands": commands,
    })


@router.get("/api/client-log/poll")
async def client_log_poll(client_id: str = ""):
    """客户端领取截图指令。与日志开关无关，日志关闭时截图仍可工作。"""
    cid = str(client_id or "").strip()
    if not store.CLIENT_ID_RE.match(cid):
        return JSONResponse({"ok": False, "msg": "client_id 非法"}, status_code=400)
    cfg = read_client_log_config()
    commands = []
    if cfg["shot_enabled"]:
        commands = await asyncio.to_thread(store.take_commands, cid)
    return JSONResponse({
        "ok": True,
        "shot_enabled": cfg["shot_enabled"],
        "shot_max_kb": cfg["shot_max_kb"],
        "burst_count": cfg["burst_count"],
        "burst_interval_sec": cfg["burst_interval_sec"],
        "server_time": time.time(),
        "commands": commands,
    })


@router.post("/api/client-log/shot")
async def client_log_shot(request: Request):
    """接收客户端回传的一张浏览器画面截图（base64 data URL）。

    body: {client_id, cmd_id?, mime, width, height, note, data}
    """
    cfg = read_client_log_config()
    if not cfg["shot_enabled"]:
        return JSONResponse({"ok": True, "skipped": True, "msg": "远程截图已关闭"})
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    cid = str(body.get("client_id") or "").strip()
    if not store.CLIENT_ID_RE.match(cid):
        return JSONResponse({"ok": False, "msg": "client_id 非法"}, status_code=400)
    raw = str(body.get("data") or "")
    if len(raw) > 3 * 1024 * 1024:
        return JSONResponse({"ok": False, "msg": "图片过大"}, status_code=413)
    # 客户端必须至少上报过一次心跳，避免任意来源往库里灌图
    if not await asyncio.to_thread(store.client_exists, cid):
        return JSONResponse({"ok": False, "msg": "客户端未登记"}, status_code=403)
    result = await asyncio.to_thread(
        store.save_shot,
        cid, body.get("cmd_id") or 0,
        str(body.get("mime") or "image/jpeg"), raw,
        body.get("width") or 0, body.get("height") or 0,
        str(body.get("note") or "")[:500],
        cfg["shot_max"], cfg["shot_max_kb"] * 1024,
    )
    if result.get("error"):
        return JSONResponse({"ok": False, "msg": result["error"]}, status_code=400)
    return JSONResponse({"ok": True, **result})


@router.post("/api/client-log/command/ack")
async def client_log_command_ack(request: Request):
    """客户端回报截图指令进度：running x/N、done、failed。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)
    result = await asyncio.to_thread(
        store.ack_command,
        body.get("cmd_id"), str(body.get("status") or ""),
        str(body.get("result") or "")[:300],
    )
    return JSONResponse({"ok": True, **result})
