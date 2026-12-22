"""对外对接功能的 API 层测试（不启动 pipeline/摄像头）。

用临时复制的 DB + 进程内 uvicorn（只挂 users/external 路由），标准库 urllib 发请求，
覆盖测试计划 1-5：鉴权(401/503)、拉取列表/人脸图、claim 归户、幂等、内部注册回归。
"""
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

APP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app")
sys.path.insert(0, APP_DIR)

# 复制真实 DB 到临时文件，测试不影响生产数据
REAL_DB = os.path.join(APP_DIR, "data", "exercise_v2.db")
import tempfile
TMP = tempfile.mkdtemp(prefix="ext_test_")
os.environ["DB_PATH"] = os.path.join(TMP, "test.db")
shutil.copy(REAL_DB, os.environ["DB_PATH"])

import numpy as np
import uvicorn
from fastapi import FastAPI

from config import settings
from database import init_db, SessionLocal
from models import UserProfile, PendingIdentity, ExerciseRecord
from core.face_recognizer import emb_to_bytes

init_db()
KEY = settings.EXTERNAL_API_KEY
assert KEY, ".env 应已配置 EXTERNAL_API_KEY"

from api.routes_users import router as users_router
from api.routes_external import router as external_router

app = FastAPI()
app.include_router(users_router)
app.include_router(external_router)

PORT = 8123
cfg = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error")
server = uvicorn.Server(cfg)
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.05)
BASE = f"http://127.0.0.1:{PORT}"


def req(method, path, headers=None, body=None):
    hd = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        hd["Content-Type"] = "application/json"
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=hd)
    try:
        with urllib.request.urlopen(r) as resp:
            raw, status, hdrs = resp.read(), resp.status, dict(resp.headers)
    except urllib.error.HTTPError as e:
        raw, status, hdrs = e.read(), e.code, dict(e.headers)
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = raw
    return status, parsed, hdrs


fails = []
def check(name, cond, extra=""):
    print(("PASS" if cond else "FAIL"), name, extra if not cond else "")
    if not cond:
        fails.append(name)


# ---- 准备：新建一个待认领 guest + 一条未归户运动记录 ----
db = SessionLocal()
emb = np.random.RandomState(42).rand(512).astype("float32")
crop = os.path.join(APP_DIR, "data", "faces", "guest_1.jpg")
g = PendingIdentity(first_seen=datetime.utcnow(), last_seen=datetime.utcnow(),
                    best_face_embedding=emb_to_bytes(emb), sample_count=3,
                    face_crop_path=crop)
db.add(g); db.commit(); db.refresh(g)
gid = g.id
rec = ExerciseRecord(user_id=None, guest_id=gid, exercise_type="other",
                     start_time=datetime.utcnow(), calories_burned=1.0)
db.add(rec); db.commit(); db.refresh(rec)
rid = rec.id
db.close()
print(f"测试 guest#{gid}, record#{rid}")

# ---- 1. 鉴权 ----
check("无 key -> 401", req("GET", "/api/external/pending")[0] == 401)
check("错 key -> 401", req("GET", "/api/external/pending", {"X-API-Key": "bad"})[0] == 401)
check("内部接口 /api/pending 仍免鉴权", req("GET", "/api/pending")[0] == 200)
st, items, _ = req("GET", "/api/external/pending", {"X-API-Key": KEY})
check("正确 key -> 200", st == 200, str(items))
row = next((i for i in items if i["guest_id"] == gid), None) if isinstance(items, list) else None
check("列表含测试 guest 且字段齐全",
      row is not None and row["has_face_image"] and row["face_url"] == f"/api/external/guests/{gid}/face",
      str(row))

# 增量拉取 + 非法时间
st, items, _ = req("GET", "/api/external/pending?updated_since=2099-01-01T00:00:00", {"X-API-Key": KEY})
check("updated_since 增量过滤", st == 200 and all(i["guest_id"] != gid for i in items))
check("非法 updated_since -> 422", req("GET", "/api/external/pending?updated_since=not-a-date", {"X-API-Key": KEY})[0] == 422)

# 未配置密钥 -> 503（fail-closed）
settings.EXTERNAL_API_KEY = ""
check("EXTERNAL_API_KEY 未配置 -> 503", req("GET", "/api/external/pending", {"X-API-Key": KEY})[0] == 503)
settings.EXTERNAL_API_KEY = KEY

# ---- 2. 人脸图 ----
st, _, hd = req("GET", f"/api/external/guests/{gid}/face", {"X-API-Key": KEY})
check("拉人脸图 -> 200 jpeg", st == 200 and hd.get("content-type", "").startswith("image/jpeg"), str(hd.get("content-type")))
db = SessionLocal(); p = db.query(PendingIdentity).filter(PendingIdentity.id == gid).first()
p.face_crop_path = None; db.commit(); db.close()
check("无图 -> 404", req("GET", f"/api/external/guests/{gid}/face", {"X-API-Key": KEY})[0] == 404)
db = SessionLocal(); p = db.query(PendingIdentity).filter(PendingIdentity.id == gid).first()
p.face_crop_path = crop; db.commit(); db.close()

# ---- 3. claim 回传 ----
st, body, _ = req("POST", "/api/external/claim", {"X-API-Key": KEY}, {
    "guest_id": gid, "name": "测试张三", "weight_kg": 75.0, "height_cm": 178.0,
    "external_ref": "B-001", "operator": "op1"})
check("claim -> 200 ok", st == 200 and isinstance(body, dict) and body.get("status") == "ok", str(body))
uid = body["user_id"] if isinstance(body, dict) and "user_id" in body else -1
db = SessionLocal()
u = db.query(UserProfile).filter(UserProfile.id == uid).first()
check("会员落库且 reg_source=server_b", u is not None and u.reg_source == "server_b"
      and u.external_ref == "B-001" and abs(u.weight_kg - 75.0) < 1e-6, str(vars(u) if u else None))
r0 = db.query(ExerciseRecord).filter(ExerciseRecord.id == rid).first()
check("运动记录已归户", r0.user_id == uid)
p = db.query(PendingIdentity).filter(PendingIdentity.id == gid).first()
check("guest 已绑定", p.bound_user_id == uid)
db.close()

# ---- 4. 重复 claim 幂等 ----
st, body, _ = req("POST", "/api/external/claim", {"X-API-Key": KEY}, {
    "guest_id": gid, "name": "李四", "weight_kg": 60.0, "height_cm": 165.0})
d = body.get("detail", {}) if isinstance(body, dict) else {}
check("重复 claim -> 409 already_bound", st == 409 and d.get("status") == "already_bound"
      and d.get("user_id") == uid, str(body))
db = SessionLocal()
check("未产生重复会员", db.query(UserProfile).filter(UserProfile.name == "李四").count() == 0)
db.close()
check("claim 不存在 guest -> 404", req("POST", "/api/external/claim", {"X-API-Key": KEY}, {"guest_id": 999999, "name": "x"})[0] == 404)

# ---- 5. 内部注册回归 ----
db = SessionLocal()
emb2 = np.random.RandomState(7).rand(512).astype("float32")
g2 = PendingIdentity(first_seen=datetime.utcnow(), last_seen=datetime.utcnow(),
                     best_face_embedding=emb_to_bytes(emb2), sample_count=1)
db.add(g2); db.commit(); db.refresh(g2)
gid2 = g2.id
db.close()
st, body, _ = req("POST", f"/api/pending/{gid2}/register", body={"name": "内部王五", "weight_kg": 70.0, "height_cm": 170.0})
check("内部 register 回归 -> 200", st == 200 and isinstance(body, dict) and "id" in body, str(body))
uid2 = body.get("id", -1) if isinstance(body, dict) else -1
db = SessionLocal()
u2 = db.query(UserProfile).filter(UserProfile.id == uid2).first()
check("内部注册 reg_source=manual", u2 is not None and u2.reg_source == "manual")
db.close()
st, _, _ = req("POST", f"/api/pending/{gid2}/register", body={"name": "内部王五"})
check("内部 register 重复 -> 409", st == 409)

# ---- 清理测试数据 ----
db = SessionLocal()
db.query(ExerciseRecord).filter(ExerciseRecord.id == rid).delete()
db.query(PendingIdentity).filter(PendingIdentity.id.in_([gid, gid2])).delete()
db.query(UserProfile).filter(UserProfile.id.in_([uid, uid2])).delete()
db.commit(); db.close()
shutil.rmtree(TMP, ignore_errors=True)

print("\n==>", "ALL PASS" if not fails else f"FAILED: {fails}")
sys.exit(1 if fails else 0)
