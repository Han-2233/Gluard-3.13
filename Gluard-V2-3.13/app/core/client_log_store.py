# -*- coding: utf-8 -*-
"""客户端诊断日志 / 远程截图存储层（独立 SQLite 文件，与主业务库完全隔离）。

设计要点
--------
* 数据库文件 ``app/data/client_logs.db``，不在 ``exercise_v2.db`` 里建表，
  改动/清空日志都不会碰到会员、人脸向量、轮播等任何业务数据。
* 表：``clients``（每个浏览器客户端一行）``logs``（事件日志）、
  ``commands``（后台下发给客户端的截图指令队列）、``shots``（客户端回传的
  浏览器画面截图，JPEG 以 BLOB 存放，便于单条查看/删除/裁剪）。
* 每次操作使用短连接 + WAL + busy_timeout，写操作加线程锁，
  避免 uvicorn 多线程下出现 ``database is locked``。
* 所有写方法都是同步的，路由层用 ``asyncio.to_thread`` 调用，不阻塞事件循环。
* 截图指令的领取是「锁内查 + 锁内改状态」，push 与 poll 双通道也不会重复执行。

对外函数：init / ingest / list_clients / get_logs / clear_logs / store_stats
         enqueue_command / take_commands / ack_command / list_commands
         client_exists / save_shot / list_shots / get_shot / delete_shot
         clear_shots / shots_stats
"""
import base64
import json
import os
import re
import sqlite3
import threading
import time

_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA_DIR = os.path.join(_APP_DIR, "data")
DB_FILE = os.path.join(_DATA_DIR, "client_logs.db")

CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
MAX_MSG_LEN = 500
MAX_LOGS_PER_PUSH = 100
ONLINE_TTL_SEC = 20          # 客户端心跳 5s，超过 20s 无心跳即视为离线

SHOT_MIMES = ("image/jpeg", "image/png", "image/webp")
SHOT_HARD_MAX_BYTES = 2 * 1024 * 1024   # 单张图片解码后绝对上限（安全兜底）
COMMAND_TTL_SEC = 600                   # 指令 10 分钟未领取自动过期

_lock = threading.Lock()
_ready = False
_last_purge = 0.0


def _connect():
    conn = sqlite3.connect(DB_FILE, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init():
    """建库建表（幂等，进程内只做一次）。"""
    global _ready
    if _ready:
        return
    with _lock:
        if _ready:
            return
        os.makedirs(_DATA_DIR, exist_ok=True)
        c = _connect()
        try:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript("""
                CREATE TABLE IF NOT EXISTS clients (
                    client_id   TEXT PRIMARY KEY,
                    first_seen  REAL NOT NULL,
                    last_seen   REAL NOT NULL,
                    ip          TEXT DEFAULT '',
                    ua          TEXT DEFAULT '',
                    build       TEXT DEFAULT '',
                    last_stats  TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS logs (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_id   TEXT NOT NULL,
                    recv_ts     REAL NOT NULL,
                    t           TEXT DEFAULT '',
                    level       TEXT DEFAULT 'info',
                    source      TEXT DEFAULT '',
                    msg         TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_logs_client_id ON logs(client_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_logs_recv_ts   ON logs(recv_ts);

                CREATE TABLE IF NOT EXISTS commands (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_id   TEXT NOT NULL,
                    kind        TEXT NOT NULL,
                    payload     TEXT DEFAULT '',
                    created_at  REAL NOT NULL,
                    status      TEXT DEFAULT 'pending',
                    taken_at    REAL,
                    done_at     REAL,
                    result      TEXT DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_cmd_client ON commands(client_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_cmd_status ON commands(status, created_at);

                CREATE TABLE IF NOT EXISTS shots (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_id   TEXT NOT NULL,
                    cmd_id      INTEGER DEFAULT 0,
                    ts          REAL NOT NULL,
                    mime        TEXT DEFAULT 'image/jpeg',
                    width       INTEGER DEFAULT 0,
                    height      INTEGER DEFAULT 0,
                    size        INTEGER DEFAULT 0,
                    note        TEXT DEFAULT '',
                    data        BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_shot_client ON shots(client_id, id DESC);
            """)
            c.commit()
        finally:
            c.close()
        _ready = True


def _clean(s, limit):
    return str(s if s is not None else "")[:limit]


def ingest(client_id, ip="", ua="", build="", logs=None, stats=None,
           server_max=5000, retention_days=7):
    """接收一次上报：更新客户端心跳/状态快照 + 批量落库日志 + 按上限裁剪。

    返回 {"accepted": n, "client_total": m}
    """
    init()
    if not client_id or not CLIENT_ID_RE.match(str(client_id)):
        return {"accepted": 0, "client_total": 0, "error": "invalid client_id"}
    cid = str(client_id)
    now = time.time()
    items = []
    if isinstance(logs, list):
        for it in logs[:MAX_LOGS_PER_PUSH]:
            if not isinstance(it, dict):
                continue
            items.append((
                cid, now,
                _clean(it.get("t", ""), 32),
                _clean(it.get("level", "info"), 20),
                _clean(it.get("source", ""), 20),
                _clean(it.get("msg", ""), MAX_MSG_LEN),
            ))
    stats_json = ""
    if isinstance(stats, dict):
        try:
            stats_json = json.dumps(stats, ensure_ascii=False)[:2000]
        except (TypeError, ValueError):
            stats_json = ""

    with _lock:
        c = _connect()
        try:
            row = c.execute("SELECT first_seen FROM clients WHERE client_id=?", (cid,)).fetchone()
            if row is None:
                c.execute(
                    "INSERT INTO clients(client_id,first_seen,last_seen,ip,ua,build,last_stats) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (cid, now, now, _clean(ip, 64), _clean(ua, 300),
                     _clean(build, 64), stats_json))
            else:
                c.execute(
                    "UPDATE clients SET last_seen=?, ip=?, ua=?, build=?, last_stats=? "
                    "WHERE client_id=?",
                    (now, _clean(ip, 64), _clean(ua, 300), _clean(build, 64),
                     stats_json, cid))
            if items:
                c.executemany(
                    "INSERT INTO logs(client_id,recv_ts,t,level,source,msg) VALUES(?,?,?,?,?,?)",
                    items)
            # 每个客户端只保留最近 server_max 条，避免日志无限膨胀
            # （严格按后台配置执行，不再额外抬高下限；admin 侧已有 100~50000 的范围校验）
            try:
                smax = max(1, int(server_max))
            except (TypeError, ValueError):
                smax = 5000
            c.execute(
                "DELETE FROM logs WHERE client_id=? AND id < ("
                "  SELECT COALESCE(MIN(id), 0) FROM ("
                "    SELECT id FROM logs WHERE client_id=? ORDER BY id DESC LIMIT ?"
                "  ))", (cid, cid, smax))
            # 过期日志全局清理（每分钟最多做一次）
            global _last_purge
            if now - _last_purge > 60:
                _last_purge = now
                try:
                    days = max(1, int(retention_days))
                except (TypeError, ValueError):
                    days = 7
                c.execute("DELETE FROM logs WHERE recv_ts < ?", (now - days * 86400,))
            c.commit()
            total = c.execute(
                "SELECT COUNT(*) FROM logs WHERE client_id=?", (cid,)).fetchone()[0]
        finally:
            c.close()
    return {"accepted": len(items), "client_total": total}


def list_clients(online_ttl=ONLINE_TTL_SEC):
    """客户端卡片列表：在线优先、最后活跃倒序。日志条数动态统计。"""
    init()
    now = time.time()
    with _lock:
        c = _connect()
        try:
            rows = c.execute(
                "SELECT c.*, "
                " (SELECT COUNT(*) FROM logs l WHERE l.client_id=c.client_id) AS log_count, "
                " (SELECT l.msg FROM logs l WHERE l.client_id=c.client_id "
                "   ORDER BY l.id DESC LIMIT 1) AS last_msg "
                "FROM clients c ORDER BY c.last_seen DESC").fetchall()
        finally:
            c.close()
    out = []
    for r in rows:
        try:
            stats = json.loads(r["last_stats"] or "{}")
        except (ValueError, TypeError):
            stats = {}
        out.append({
            "client_id": r["client_id"],
            "first_seen": r["first_seen"],
            "last_seen": r["last_seen"],
            "online": (now - r["last_seen"]) <= online_ttl,
            "idle_sec": max(0, int(now - r["last_seen"])),
            "ip": r["ip"] or "",
            "ua": r["ua"] or "",
            "build": r["build"] or "",
            "log_count": r["log_count"],
            "last_msg": r["last_msg"] or "",
            "stats": stats,
        })
    out.sort(key=lambda x: (not x["online"], -x["last_seen"]))
    return out


def get_logs(client_id, limit=200, before_id=0):
    """读取某客户端日志（最新在前），支持 before_id 向前翻页。"""
    init()
    try:
        lim = max(1, min(int(limit), 1000))
    except (TypeError, ValueError):
        lim = 200
    try:
        bid = int(before_id)
    except (TypeError, ValueError):
        bid = 0
    with _lock:
        c = _connect()
        try:
            if bid > 0:
                rows = c.execute(
                    "SELECT * FROM logs WHERE client_id=? AND id<? "
                    "ORDER BY id DESC LIMIT ?", (client_id, bid, lim + 1)).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM logs WHERE client_id=? "
                    "ORDER BY id DESC LIMIT ?", (client_id, lim + 1)).fetchall()
        finally:
            c.close()
    has_more = len(rows) > lim
    out = [{
        "id": r["id"], "t": r["t"], "recv_ts": r["recv_ts"],
        "level": r["level"], "source": r["source"], "msg": r["msg"],
    } for r in rows[:lim]]
    return {"list": out, "has_more": has_more}


def clear_logs(client_id=None):
    """清空日志：client_id 为空表示清空全部客户端的日志（保留客户端档案）。"""
    init()
    with _lock:
        c = _connect()
        try:
            if client_id:
                cur = c.execute("DELETE FROM logs WHERE client_id=?", (client_id,))
            else:
                cur = c.execute("DELETE FROM logs")
            n = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            c.commit()
        finally:
            c.close()
    return {"deleted": n}


def store_stats():
    """存储层概览：日志总数 / 客户端数（供后台页头显示）。"""
    init()
    with _lock:
        c = _connect()
        try:
            total = c.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
            clients = c.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
            size = os.path.getsize(DB_FILE) if os.path.exists(DB_FILE) else 0
        finally:
            c.close()
    return {"total_logs": total, "total_clients": clients, "db_size": size}


# ==========================================================================
# 远程截图：指令队列（后台 -> 客户端）+ 图片存储（客户端 -> 后台）
# ==========================================================================
def client_exists(client_id):
    """客户端必须至少上报过一次心跳才允许上传截图，防止任意来源灌图。"""
    init()
    with _lock:
        c = _connect()
        try:
            return c.execute(
                "SELECT 1 FROM clients WHERE client_id=?", (client_id,)).fetchone() is not None
        finally:
            c.close()


def enqueue_command(client_id, kind, payload=None):
    """后台下发一条截图指令，等待客户端通过 poll / push 领取。"""
    init()
    if not client_id or not CLIENT_ID_RE.match(str(client_id)):
        return {"error": "invalid client_id"}
    if kind not in ("capture_one", "capture_burst"):
        return {"error": "invalid kind"}
    try:
        payload_json = json.dumps(payload or {}, ensure_ascii=False)[:500]
    except (TypeError, ValueError):
        payload_json = "{}"
    now = time.time()
    with _lock:
        c = _connect()
        try:
            cur = c.execute(
                "INSERT INTO commands(client_id,kind,payload,created_at,status) "
                "VALUES(?,?,?,?,'pending')",
                (str(client_id), kind, payload_json, now))
            c.commit()
            cmd_id = cur.lastrowid
        finally:
            c.close()
    return {"id": cmd_id, "created_at": now, "kind": kind}


def take_commands(client_id, limit=4):
    """原子领取该客户端待执行指令；顺手把过期未领取的标为 expired。

    push 与 poll 两条通道可能同时调用，锁内先查后改保证一条指令只会被执行一次。
    """
    init()
    if not client_id or not CLIENT_ID_RE.match(str(client_id)):
        return []
    now = time.time()
    with _lock:
        c = _connect()
        try:
            c.execute(
                "UPDATE commands SET status='expired', result='超过 10 分钟未被客户端领取' "
                "WHERE status='pending' AND created_at < ?", (now - COMMAND_TTL_SEC,))
            rows = c.execute(
                "SELECT * FROM commands WHERE client_id=? AND status='pending' "
                "ORDER BY id ASC LIMIT ?", (str(client_id), max(1, min(int(limit), 10)))
            ).fetchall()
            if rows:
                c.executemany(
                    "UPDATE commands SET status='taken', taken_at=? WHERE id=?",
                    [(now, r["id"]) for r in rows])
            c.commit()
        finally:
            c.close()
    out = []
    for r in rows:
        try:
            payload = json.loads(r["payload"] or "{}")
        except (ValueError, TypeError):
            payload = {}
        out.append({"id": r["id"], "kind": r["kind"], "payload": payload,
                    "created_at": r["created_at"]})
    return out


def ack_command(cmd_id, status, result=""):
    """客户端回报进度：running / done / failed。"""
    init()
    try:
        iid = int(cmd_id)
    except (TypeError, ValueError):
        return {"error": "invalid id"}
    if status not in ("running", "done", "failed"):
        return {"error": "invalid status"}
    now = time.time()
    with _lock:
        c = _connect()
        try:
            cur = c.execute(
                "UPDATE commands SET status=?, result=?, done_at=? "
                "WHERE id=? AND status IN ('taken','running')",
                (status, _clean(result, 300), now if status != "running" else None, iid))
            c.commit()
            changed = cur.rowcount
        finally:
            c.close()
    return {"updated": changed}


def list_commands(client_id=None, limit=20):
    """后台查看指令执行状态（最新在前）。"""
    init()
    try:
        lim = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        lim = 20
    with _lock:
        c = _connect()
        try:
            if client_id:
                rows = c.execute(
                    "SELECT id,client_id,kind,payload,created_at,status,taken_at,done_at,result "
                    "FROM commands WHERE client_id=? ORDER BY id DESC LIMIT ?",
                    (client_id, lim)).fetchall()
            else:
                rows = c.execute(
                    "SELECT id,client_id,kind,payload,created_at,status,taken_at,done_at,result "
                    "FROM commands ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        finally:
            c.close()
    return [{
        "id": r["id"], "client_id": r["client_id"], "kind": r["kind"],
        "payload": r["payload"], "created_at": r["created_at"],
        "status": r["status"], "taken_at": r["taken_at"],
        "done_at": r["done_at"], "result": r["result"],
    } for r in rows]


def save_shot(client_id, cmd_id=0, mime="image/jpeg", data_url="", width=0, height=0,
              note="", max_per_client=60, max_bytes=800 * 1024):
    """保存一张客户端回传的画面截图，并按每客户端上限裁剪（连 BLOB 一起删）。"""
    init()
    if not client_id or not CLIENT_ID_RE.match(str(client_id)):
        return {"error": "invalid client_id"}
    if mime not in SHOT_MIMES:
        return {"error": "unsupported mime"}
    raw = str(data_url or "")
    if "," in raw[:64] and raw.strip().startswith("data:"):
        raw = raw.split(",", 1)[1]
    try:
        blob = base64.b64decode(raw, validate=False)
    except Exception:  # noqa: BLE001
        return {"error": "invalid base64"}
    if not blob:
        return {"error": "empty image"}
    try:
        limit = max(20 * 1024, min(int(max_bytes), SHOT_HARD_MAX_BYTES))
    except (TypeError, ValueError):
        limit = 800 * 1024
    if len(blob) > limit:
        return {"error": "image too large (%d > %d)" % (len(blob), limit)}
    try:
        w = max(0, min(int(width), 10000))
        h = max(0, min(int(height), 10000))
        cid = int(cmd_id) if cmd_id else 0
    except (TypeError, ValueError):
        w, h, cid = 0, 0, 0
    try:
        keep = max(1, min(int(max_per_client), 1000))
    except (TypeError, ValueError):
        keep = 60
    now = time.time()
    with _lock:
        c = _connect()
        try:
            cur = c.execute(
                "INSERT INTO shots(client_id,cmd_id,ts,mime,width,height,size,note,data) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (str(client_id), cid, now, mime, w, h, len(blob),
                 _clean(note, 500), sqlite3.Binary(blob)))
            c.execute(
                "DELETE FROM shots WHERE client_id=? AND id < ("
                "  SELECT COALESCE(MIN(id), 0) FROM ("
                "    SELECT id FROM shots WHERE client_id=? ORDER BY id DESC LIMIT ?"
                "  ))", (str(client_id), str(client_id), keep))
            c.commit()
            shot_id = cur.lastrowid
        finally:
            c.close()
    return {"id": shot_id, "ts": now, "size": len(blob), "width": w, "height": h}


def list_shots(client_id=None, limit=60):
    """截图元数据列表（不含 BLOB），最新在前。"""
    init()
    try:
        lim = max(1, min(int(limit), 300))
    except (TypeError, ValueError):
        lim = 60
    with _lock:
        c = _connect()
        try:
            if client_id:
                rows = c.execute(
                    "SELECT id,client_id,cmd_id,ts,mime,width,height,size,note "
                    "FROM shots WHERE client_id=? ORDER BY id DESC LIMIT ?",
                    (client_id, lim)).fetchall()
            else:
                rows = c.execute(
                    "SELECT id,client_id,cmd_id,ts,mime,width,height,size,note "
                    "FROM shots ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        finally:
            c.close()
    return [{
        "id": r["id"], "client_id": r["client_id"], "cmd_id": r["cmd_id"],
        "ts": r["ts"], "mime": r["mime"], "width": r["width"],
        "height": r["height"], "size": r["size"], "note": r["note"],
    } for r in rows]


def get_shot(shot_id):
    """返回 (mime, bytes) 供后台直接以图片响应；不存在返回 None。"""
    init()
    try:
        iid = int(shot_id)
    except (TypeError, ValueError):
        return None
    with _lock:
        c = _connect()
        try:
            row = c.execute("SELECT mime,data FROM shots WHERE id=?", (iid,)).fetchone()
        finally:
            c.close()
    if row is None:
        return None
    return row["mime"], bytes(row["data"])


def delete_shot(shot_id):
    init()
    try:
        iid = int(shot_id)
    except (TypeError, ValueError):
        return {"deleted": 0}
    with _lock:
        c = _connect()
        try:
            cur = c.execute("DELETE FROM shots WHERE id=?", (iid,))
            c.commit()
            n = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        finally:
            c.close()
    return {"deleted": n}


def clear_shots(client_id=None):
    """清空截图：带 client_id 清单个客户端，不带则清全部。"""
    init()
    with _lock:
        c = _connect()
        try:
            if client_id:
                cur = c.execute("DELETE FROM shots WHERE client_id=?", (client_id,))
            else:
                cur = c.execute("DELETE FROM shots")
            n = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            c.commit()
        finally:
            c.close()
    return {"deleted": n}


def shots_stats():
    init()
    with _lock:
        c = _connect()
        try:
            n = c.execute("SELECT COUNT(*) FROM shots").fetchone()[0]
            b = c.execute("SELECT COALESCE(SUM(size),0) FROM shots").fetchone()[0]
        finally:
            c.close()
    return {"total_shots": n, "total_bytes": b}
