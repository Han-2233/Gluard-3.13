from datetime import datetime
from sqlalchemy import Column, Integer, String, Float, DateTime, Text, ForeignKey, LargeBinary
from sqlalchemy.orm import relationship
from database import Base


class UserProfile(Base):
    __tablename__ = "user_profiles"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    face_embedding = Column(LargeBinary, nullable=True)   # 512d float32 (InsightFace ArcFace)
    weight_kg = Column(Float, default=70.0)
    height_cm = Column(Float, default=170.0)
    reg_source = Column(String(20), default="manual")     # 注册来源：manual（内部）/ server_b（外部回传）
    external_ref = Column(String(100), nullable=True)     # 服务器B侧记录ID，供两侧对账
    created_at = Column(DateTime, default=datetime.utcnow)

    exercise_records = relationship("ExerciseRecord", back_populates="user")
    session_logs = relationship("SessionLog", back_populates="user")


class PendingIdentity(Base):
    """待认领数据池：陌生人（未注册）出现时先建一条，注册为会员后回填 bound_user_id 归户。"""
    __tablename__ = "pending_identities"

    id = Column(Integer, primary_key=True, index=True)
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    best_face_embedding = Column(LargeBinary, nullable=True)  # 抓到最清晰一张脸的 512d
    face_crop_path = Column(String(255), nullable=True)
    sample_count = Column(Integer, default=0)
    total_calories = Column(Float, default=0.0)
    bound_user_id = Column(Integer, ForeignKey("user_profiles.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class SessionLog(Base):
    __tablename__ = "session_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("user_profiles.id"), nullable=True)
    guest_id = Column(Integer, ForeignKey("pending_identities.id"), nullable=True)
    start_time = Column(DateTime, default=datetime.utcnow)
    end_time = Column(DateTime, nullable=True)
    person_count = Column(Integer, default=0)
    total_calories = Column(Float, default=0.0)
    avg_intensity_score = Column(Float, default=0.0)
    pose_data_summary = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = relationship("UserProfile", back_populates="session_logs")
    exercise_records = relationship("ExerciseRecord", back_populates="session")


class ExerciseRecord(Base):
    __tablename__ = "exercise_records"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("user_profiles.id"), nullable=True)
    guest_id = Column(Integer, ForeignKey("pending_identities.id"), nullable=True)
    track_id = Column(Integer, nullable=True)             # 同一场内区分不同人
    session_id = Column(Integer, ForeignKey("session_logs.id"), nullable=True)
    exercise_type = Column(String(50), nullable=False)    # 含 "other"
    start_time = Column(DateTime, nullable=False)
    end_time = Column(DateTime, nullable=True)
    duration_sec = Column(Float, default=0.0)
    calories_burned = Column(Float, default=0.0)
    intensity_level = Column(String(20), default="moderate")
    rep_count = Column(Integer, default=0)

    user = relationship("UserProfile", back_populates="exercise_records")
    session = relationship("SessionLog", back_populates="exercise_records")


class UnknownActivitySample(Base):
    """未识别动作样本池：存关节角度时序（特征，非视频），供后续训练动作分类器。"""
    __tablename__ = "unknown_activity_samples"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("user_profiles.id"), nullable=True)
    guest_id = Column(Integer, ForeignKey("pending_identities.id"), nullable=True)
    start_time = Column(DateTime, nullable=False)
    end_time = Column(DateTime, nullable=True)
    joint_angle_series = Column(Text, nullable=True)      # JSON
    intensity_score = Column(Float, default=0.0)
    label = Column(String(50), nullable=True)             # 人工回填
    created_at = Column(DateTime, default=datetime.utcnow)


class PositionSample(Base):
    """位置轨迹采样：每人每 ~2s 一个画面位置点（归一化坐标），供事后回放路线/热力图。

    固定机位，坐标为画面归一化 x,y∈[0,1]（与分辨率无关）；w_norm 为人体框宽/帧宽作体型·远近代理。
    先存后绑：未识别时记 guest_id，注册归户后回填 user_id（与运动记录一致）。
    """
    __tablename__ = "position_samples"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("user_profiles.id"), nullable=True, index=True)
    guest_id = Column(Integer, ForeignKey("pending_identities.id"), nullable=True, index=True)
    track_id = Column(Integer, nullable=True)
    ts = Column(DateTime, nullable=False, index=True)
    x_norm = Column(Float, nullable=False)     # 人体框中心 x / 帧宽
    y_norm = Column(Float, nullable=False)     # 人体框中心 y / 帧高
    w_norm = Column(Float, default=0.0)        # 人体框宽 / 帧宽
    h_norm = Column(Float, default=0.0)        # 人体框高 / 帧高
    created_at = Column(DateTime, default=datetime.utcnow)



# ============ 后台管理 admin（独立模块，不影响其他业务表） ============
import hashlib
import secrets
from datetime import timedelta


def _hash_password(password: str) -> str:
    """PBKDF2-SHA256 + 随机盐，零第三方依赖。"""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 100000)
    return f"pbkdf2${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, expected = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 100000)
        return secrets.compare_digest(dk.hex(), expected)
    except Exception:
        return False


class AdminUser(Base):
    __tablename__ = "admin_users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class AdminSession(Base):
    __tablename__ = "admin_sessions"

    id = Column(Integer, primary_key=True, index=True)
    token = Column(String(255), unique=True, nullable=False, index=True)
    username = Column(String(64), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


def ensure_default_admin():
    """init_db 时调用：admin 表为空则插入初始账号 admin / 123456。"""
    from database import SessionLocal
    db = SessionLocal()
    try:
        if db.query(AdminUser).first() is None:
            db.add(AdminUser(username="admin", password_hash=_hash_password("123456")))
            db.commit()
            print("[init] default admin user created (admin / 123456)")
    finally:
        db.close()

class MemberUserIdBind(Base):
    """会员(user_profiles)与云端 gluard user_id 的绑定关系表。"""
    __tablename__ = "member_user_id_bind"

    id = Column(Integer, primary_key=True, index=True)
    member_id = Column(Integer, ForeignKey("user_profiles.id"), nullable=False, index=True)
    user_id = Column(String(100), nullable=False, index=True)   # 云端 gluard userid
    created_at = Column(DateTime, default=datetime.utcnow)


# ============ 实时主页轮播 carousel（独立模块，不影响其他业务表） ============
class AdminSetting(Base):
    """后台通用 KV 配置（如轮播开关 / 轮播间隔）。"""
    __tablename__ = "admin_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, default="")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class CarouselSlide(Base):
    """实时主页 info-col 轮播幻灯片。"""
    __tablename__ = "carousel_slides"

    id = Column(Integer, primary_key=True, index=True)
    slide_type = Column(String(32), default="custom")      # persons|notice|rank|tip|ad|custom
    title = Column(String(200), default="")
    body = Column(Text, default="")                        # 文本 / 简单 HTML 片段
    image_url = Column(String(500), default="")            # 图片地址（/static/... 或外链）
    sort_order = Column(Integer, default=0, index=True)
    enabled = Column(Integer, default=1, nullable=False)   # SQLite 兼容：1 启用 / 0 停用
    duration_ms = Column(Integer, nullable=True)           # 单页时长；为空则用全局间隔
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# 轮播配置项 key（存于 admin_settings）
CAROUSEL_KEY_ENABLED = "carousel_enabled"
CAROUSEL_KEY_INTERVAL = "carousel_interval_ms"
DEFAULT_CAROUSEL_INTERVAL_MS = 10000      # 默认 10 秒
MIN_CAROUSEL_INTERVAL_MS = 3000           # 下限 3 秒
MAX_CAROUSEL_INTERVAL_MS = 300000         # 上限 300 秒

# 血糖轮播页：从云端 gluard 拉取血糖时使用的用户 ID（/admin 后台「轮播设置」可改）
CAROUSEL_KEY_BLOOD_USER_ID = "blood_glucose_user_id"
DEFAULT_BLOOD_USER_ID = 3

# 饮食/运动轮播页：列表固定显示的「最近数据条数」（/admin 后台「轮播设置」可改）
CAROUSEL_KEY_LIST_LIMIT = "carousel_list_limit"
DEFAULT_CAROUSEL_LIST_LIMIT = 10         # 默认 10 条
MIN_CAROUSEL_LIST_LIMIT = 1              # 下限 1 条
MAX_CAROUSEL_LIST_LIMIT = 50             # 上限 50 条

# 云端三接口（血糖/饮食/运动）数据拉取间隔（/admin 后台「轮播设置」可改）。
# 语义是「间隔」：页面首次会先拉取一次，之后每隔 N 毫秒再拉一次。
# 三页共用同一个值，改一次同时下发到三个前端轮询。默认 60s（15s→60s 降前端/云端负担）。
CAROUSEL_KEY_POLL_MS = "carousel_poll_ms"
DEFAULT_CAROUSEL_POLL_MS = 60000         # 默认 60 秒
MIN_CAROUSEL_POLL_MS = 5000              # 下限 5 秒
MAX_CAROUSEL_POLL_MS = 3600000           # 上限 3600 秒（1 小时）

def parse_carousel_poll_ms(raw) -> int:
    """把 DB / 前端值规整成合法毫秒间隔（默认 60s，范围 5s~1h）。"""
    try:
        v = int(float(raw))
    except (TypeError, ValueError):
        return DEFAULT_CAROUSEL_POLL_MS
    return max(MIN_CAROUSEL_POLL_MS, min(MAX_CAROUSEL_POLL_MS, v))

# 视频采集低延迟开关（/admin 后台「视频设置」可切换，采集线程热读取，无需重启）
# 0 = 原逻辑：采集端按 FPS_TARGET 节流 read()；
# 1 = 低延迟：采集端全速抽干 RTSP 解码队列，deque(maxlen=2) 只保留最新帧。
# 默认 1（已按用户要求开启）：消除长期运行后十几秒的画面延迟；发现异常在后台关掉即可即时回退。
CAPTURE_KEY_LOW_LATENCY = "capture_low_latency"
DEFAULT_CAPTURE_LOW_LATENCY = 1

# 视频采集解码后端（/admin 后台「性能监控」可实时切换 GPU/CPU）。
# 不在此处写默认行：无 DB 记录时回落 config.CAPTURE_DECODE_BACKEND（启动默认），
# 后台切换后写 DB，采集线程重连时读取新值（连接自校验失败仍会自动降级 CPU）。
CAPTURE_KEY_DECODE_BACKEND = "capture_decode_backend"

# 视频输出分辨率（/admin 后台「视频设置」可改，采集线程每秒热读取，无需重启）。
# 无 DB 记录时回落 config.FRAME_WIDTH/FRAME_HEIGHT（启动默认，当前 640×480），
# 后台改后写 DB，采集线程每帧热读取（约 1 秒生效），随时可切回，不影响人脸识别（用原生高清帧）。
CAPTURE_KEY_FRAME_WIDTH = "capture_frame_width"
CAPTURE_KEY_FRAME_HEIGHT = "capture_frame_height"
DEFAULT_CAPTURE_FRAME_WIDTH = 640
DEFAULT_CAPTURE_FRAME_HEIGHT = 480

# 视频推流后端（/admin 后台「视频设置」可切换）。
# 【注意】自 2026-11-14 起此值不再是独立真源，而是「播放方案链中第一个启用项」的派生值：
#   * 链由 STREAM_KEY_CHAIN 保存（后台开关 + 顺序），chain_first_backend() 负责派生；
#   * 全关仍派生 mjpeg，仅为让服务端编码线程 / pipeline 判定保持兼容（前端此时不启动任何播放）；
#   * 这样 core/live_stream.py 的编码线程开关、pipeline 的 MJPEG 判定都无需改动。
# 旧接口 POST /admin/api/stream/backend 仍保留，写入时会同步把链收敛为「只启用该项」。
STREAM_KEY_BACKEND = "stream_backend"
DEFAULT_STREAM_BACKEND = "flv"
VALID_STREAM_BACKENDS = ("flv", "hls", "mjpeg", "webrtc")

# ---- 播放方案链（后台「视频设置」：四个方案各自开关 + 顺序，2026-11-15） ----
# 语义：数组顺序即优先级，排在前面的先试；该方案起播失败 / 本设备不支持时，
# 前端自动尝试下一条启用的方案，直到成功。
# 【重要】链之外不再有任何隐式兜底：MJPEG 现在是第 ④ 个开关项（默认关闭），
# 链走完 = 停在「全部方案失败」，不会再偷偷启动 MJPEG；全部关闭 = 不启动任何播放。
# 用途：开发测试时只打开要测的那一条即可隔离其它方案；要测协同降级就同时开 ①②。
# ③ WebRTC 代码全部保留，默认关闭；打开后即加入链，可与 ①② 协同。
STREAM_KEY_CHAIN = "stream_chain"
VALID_STREAM_CHAIN_IDS = ("flv", "hls", "webrtc", "mjpeg")
DEFAULT_STREAM_CHAIN = (
    {"id": "flv", "on": True},
    {"id": "hls", "on": True},
    {"id": "webrtc", "on": False},
    {"id": "mjpeg", "on": False},      # ④ 兼容兜底，默认关闭；只有打开开关才会被启动
)
STREAM_CHAIN_LABELS = {
    "flv": "① HTTP-FLV",
    "hls": "② HLS",
    "webrtc": "③ WebRTC",
    "mjpeg": "④ MJPEG",
}

# ---- 链用尽后的「定时从链首重试」（后台两个可配项，2026-11-15） ----
# 默认关闭：链走完就停住，不自动重试；打开后按 retry_sec 秒周期从链首重来。
# 重试开关与时间只是「链用尽之后」的行为，不改变播放方案本身的开关 / 顺序。
STREAM_KEY_CHAIN_RETRY_ON = "stream_chain_retry_on"
STREAM_KEY_CHAIN_RETRY_SEC = "stream_chain_retry_sec"
DEFAULT_STREAM_CHAIN_RETRY_ON = False
DEFAULT_STREAM_CHAIN_RETRY_SEC = 60
MIN_STREAM_CHAIN_RETRY_SEC = 5
MAX_STREAM_CHAIN_RETRY_SEC = 3600


def parse_chain_retry_on(raw) -> bool:
    """把 DB / 前端值规整成 bool（默认关闭）。"""
    if raw is None or raw == "":
        return DEFAULT_STREAM_CHAIN_RETRY_ON
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    return str(raw).strip().lower() in ("1", "true", "on", "yes")


def parse_chain_retry_sec(raw) -> int:
    """把 DB / 前端值规整成合法秒数（默认 60，范围 5~3600）。"""
    try:
        v = int(float(raw))
    except (TypeError, ValueError):
        return DEFAULT_STREAM_CHAIN_RETRY_SEC
    return max(MIN_STREAM_CHAIN_RETRY_SEC, min(MAX_STREAM_CHAIN_RETRY_SEC, v))


def read_chain_retry_db(db) -> dict:
    """用调用方的 Session 读重试配置，返回 {on: bool, sec: int}。"""
    return {
        "on": parse_chain_retry_on(get_setting(db, STREAM_KEY_CHAIN_RETRY_ON, "")),
        "sec": parse_chain_retry_sec(get_setting(db, STREAM_KEY_CHAIN_RETRY_SEC, "")),
    }


def parse_stream_chain(raw) -> list:
    """把 DB 里的 JSON 字符串（或前端传来的 list）规整成合法链。

    保证：长度恒为 4、每个 id 恰好一次、顺序完全由输入决定、缺失项以 on=False 补在
    末尾、on 强制为 bool。无法解析时回落默认链（①开 ②开 ③关 ④关）。
    旧库里只有 3 项的链会自动补上 {id:mjpeg,on:False}，平滑升级且不会凭空启用 ④。
    """
    import json
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw) if raw.strip() else None
        except (ValueError, TypeError):
            data = None
    if not isinstance(data, list):
        data = [dict(x) for x in DEFAULT_STREAM_CHAIN]
    out, seen = [], set()
    for item in data:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id", "")).strip().lower()
        if cid not in VALID_STREAM_CHAIN_IDS or cid in seen:
            continue
        seen.add(cid)
        on = item.get("on", item.get("enabled", False))
        if isinstance(on, str):
            on = on.strip().lower() in ("1", "true", "on", "yes")
        out.append({"id": cid, "on": bool(on)})
    for cid in VALID_STREAM_CHAIN_IDS:
        if cid not in seen:
            out.append({"id": cid, "on": False})
    return out


def chain_first_backend(chain) -> str:
    """派生 stream_backend：链中第一个启用的方案。

    全部关闭时返回 mjpeg，仅用于让服务端编码线程 / pipeline 判定保持兼容，
    不代表「前端会自动启用 MJPEG」—— 前端此时不启动任何播放方案。
    """
    for item in chain or []:
        if item.get("on"):
            return item["id"]
    return "mjpeg"


def read_stream_chain_db(db) -> list:
    """用调用方的 Session 读链（无记录 → 默认链）。"""
    return parse_stream_chain(get_setting(db, STREAM_KEY_CHAIN, ""))


def read_stream_chain() -> list:
    """自开 Session 读链，供没有 db 参数的公开端点 / 编码线程使用。"""
    try:
        from database import SessionLocal
        db = SessionLocal()
        try:
            return read_stream_chain_db(db)
        finally:
            db.close()
    except Exception:
        return [dict(x) for x in DEFAULT_STREAM_CHAIN]

# 视频推流编码方式（WebRTC 编码后端）：nvenc（GPU/NVENC 硬件编码）或 libx264（CPU 软编码）。
# 默认 nvenc（走 RTX 4060 Ti 的 NVENC，服务端编码零 CPU 占用）；libx264 作为 nvenc 不可用时的回退。
STREAM_KEY_ENCODER = "stream_encoder"
DEFAULT_STREAM_ENCODER = "nvenc"
VALID_STREAM_ENCODERS = ("nvenc", "libx264")


# ============================================================
# WebRTC STUN 服务器配置（后台可动态增删，无需重启服务）
# ------------------------------------------------------------
# 默认种子：多家国内公开 STUN + Google 兜底。不内置「自建」项，
# 用户后续自建 STUN（如云服务器 stun:IP:3478）后，直接在后台添加即可。
# ============================================================
class StunServer(Base):
    __tablename__ = "stun_servers"

    id = Column(Integer, primary_key=True, index=True)
    url = Column(String(255), unique=True, nullable=False, index=True)  # 形如 stun:host:port
    note = Column(String(255), default="")                            # 备注（厂商/用途）
    enabled = Column(Integer, default=1, nullable=False)               # 1 启用 / 0 停用
    sort_order = Column(Integer, default=0, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)


# STUN/TURN 地址前缀白名单（防止误填或注入非 ICE 服务器地址）
STUN_URL_PREFIXES = ("stun:", "turn:", "stuns:", "turns:")

# 默认种子（首次启动且表为空时写入；之后后台可任意增删）
DEFAULT_STUN_SEED = [
    ("stun:stun.qq.com:3478", "腾讯", 1),
    ("stun:stun.aliyun.com:3478", "阿里云", 2),
    ("stun:stun.miwifi.com:3478", "小米", 3),
    ("stun:stun.chat.bilibili.com:3478", "B站（阿里云部署）", 4),
    ("stun:stun.l.google.com:19302", "Google 兜底", 5),
]


def get_enabled_stun_urls(db):
    """返回所有启用中的 STUN url 列表（按 sort_order 升序），供 aiortc / 前端构造 iceServers。"""
    rows = (
        db.query(StunServer)
        .filter(StunServer.enabled == 1)
        .order_by(StunServer.sort_order, StunServer.id)
        .all()
    )
    return [r.url for r in rows]


def ensure_default_stun():
    """init_db 时调用：仅当 stun_servers 表为空时写入默认种子（幂等，重启不重复插入）。"""
    from database import SessionLocal
    db = SessionLocal()
    try:
        if db.query(StunServer).count() == 0:
            for url, note, order in DEFAULT_STUN_SEED:
                db.add(StunServer(url=url, note=note, sort_order=order, enabled=1))
            db.commit()
            print("[init] default STUN servers seeded")
    finally:
        db.close()


def get_setting(db, key, default=""):
    """读取 KV 配置，不存在则返回 default。"""
    row = db.query(AdminSetting).filter(AdminSetting.key == key).first()
    return row.value if (row is not None and row.value is not None) else default


def set_setting(db, key, value):
    """写入 KV 配置（不存在则插入）。"""
    row = db.query(AdminSetting).filter(AdminSetting.key == key).first()
    if row is None:
        db.add(AdminSetting(key=key, value=str(value)))
    else:
        row.value = str(value)
    db.commit()


def get_stream_backend() -> str:
    """当前推流后端 = 播放方案链中第一个启用项；全关 → mjpeg。

    修复（2026-11-14）：原实现用了模块内未导入的 SessionLocal，NameError 被 except
    吞掉后永远返回默认 flv —— 后台切到 webrtc/mjpeg 时 ①② 的 H.264 编码线程不会停。
    现补上 import 并以链为真源派生，保证「只开 ③ 隔离测试」时编码线程真正空转。
    旧库（尚无 stream_chain 记录）仍尊重原 stream_backend 值，平滑迁移。
    """
    try:
        from database import SessionLocal
        db = SessionLocal()
        try:
            raw_chain = get_setting(db, STREAM_KEY_CHAIN, "")
            if not raw_chain:
                legacy = get_setting(db, STREAM_KEY_BACKEND, DEFAULT_STREAM_BACKEND)
                return legacy if legacy in VALID_STREAM_BACKENDS else DEFAULT_STREAM_BACKEND
            backend = chain_first_backend(parse_stream_chain(raw_chain))
            return backend if backend in VALID_STREAM_BACKENDS else DEFAULT_STREAM_BACKEND
        finally:
            db.close()
    except Exception:
        return DEFAULT_STREAM_BACKEND


def ensure_default_carousel():
    """init_db 时调用：仅在配置/幻灯片为空时写入默认值与样例（幂等，重启不重复插入）。

    同时负责后台通用 KV 默认值（如视频采集低延迟开关），沿用同一张 admin_settings 表。
    """
    from database import SessionLocal
    db = SessionLocal()
    try:
        if db.query(AdminSetting).filter(AdminSetting.key == CAPTURE_KEY_LOW_LATENCY).first() is None:
            db.add(AdminSetting(key=CAPTURE_KEY_LOW_LATENCY,
                                value=str(DEFAULT_CAPTURE_LOW_LATENCY)))
        if db.query(AdminSetting).filter(AdminSetting.key == CAROUSEL_KEY_ENABLED).first() is None:
            db.add(AdminSetting(key=CAROUSEL_KEY_ENABLED, value="1"))
        if db.query(AdminSetting).filter(AdminSetting.key == CAROUSEL_KEY_INTERVAL).first() is None:
            db.add(AdminSetting(key=CAROUSEL_KEY_INTERVAL,
                                value=str(DEFAULT_CAROUSEL_INTERVAL_MS)))
        if db.query(AdminSetting).filter(
                AdminSetting.key == CAROUSEL_KEY_BLOOD_USER_ID).first() is None:
            db.add(AdminSetting(key=CAROUSEL_KEY_BLOOD_USER_ID,
                                value=str(DEFAULT_BLOOD_USER_ID)))
        if db.query(AdminSetting).filter(
                AdminSetting.key == CAROUSEL_KEY_LIST_LIMIT).first() is None:
            db.add(AdminSetting(key=CAROUSEL_KEY_LIST_LIMIT,
                                value=str(DEFAULT_CAROUSEL_LIST_LIMIT)))
        if db.query(AdminSetting).filter(
                AdminSetting.key == CAROUSEL_KEY_POLL_MS).first() is None:
            db.add(AdminSetting(key=CAROUSEL_KEY_POLL_MS,
                                value=str(DEFAULT_CAROUSEL_POLL_MS)))
        db.commit()

        # 血糖页迁移（幂等）：把第 2 页样例改成「实时血糖」。
        # 已有 glucose 类型幻灯片则跳过；否则复用原 sort_order=2 的那条。
        if db.query(CarouselSlide).filter(
                CarouselSlide.slide_type == "glucose").first() is None:
            target = db.query(CarouselSlide).filter(
                CarouselSlide.sort_order == 2).first()
            if target is not None:
                target.slide_type = "glucose"
                target.title = "实时血糖"
                target.body = ""
            else:
                db.add(CarouselSlide(slide_type="glucose", title="实时血糖",
                                     body="", sort_order=2))
            db.commit()
            print("[init] carousel slide #2 -> glucose")

        # 饮食页迁移（幂等）：把第 3 页样例改成「今日饮食」。
        # 已有 diet 类型幻灯片则跳过；否则复用原 sort_order=3 的那条（原「运动小贴士」）。
        if db.query(CarouselSlide).filter(
                CarouselSlide.slide_type == "diet").first() is None:
            target = db.query(CarouselSlide).filter(
                CarouselSlide.sort_order == 3).first()
            if target is not None:
                target.slide_type = "diet"
                target.title = "今日饮食"
                target.body = ""
            else:
                db.add(CarouselSlide(slide_type="diet", title="今日饮食",
                                     body="", sort_order=3))
            db.commit()
            print("[init] carousel slide #3 -> diet")

        # 运动页迁移（幂等）：把第 4 页样例改成「今日运动」。
        # 已有 exercise 类型幻灯片则跳过；否则复用原 sort_order=4 的那条（原「今日排行榜」）。
        if db.query(CarouselSlide).filter(
                CarouselSlide.slide_type == "exercise").first() is None:
            target = db.query(CarouselSlide).filter(
                CarouselSlide.sort_order == 4).first()
            if target is not None:
                target.slide_type = "exercise"
                target.title = "今日运动"
                target.body = ""
            else:
                db.add(CarouselSlide(slide_type="exercise", title="今日运动",
                                     body="", sort_order=4))
            db.commit()
            print("[init] carousel slide #4 -> exercise")

        if db.query(CarouselSlide).count() == 0:
            samples = [
                dict(slide_type="persons", title="在场人员", body="", sort_order=1),
                dict(slide_type="notice", title="欢迎使用 AI 运动监测 v2",
                     body="实时姿态识别 · 动作计数 · 卡路里统计，让每一次训练都有数据可依。",
                     sort_order=2),
                dict(slide_type="exercise", title="今日运动", body="", sort_order=4),
                dict(slide_type="rank", title="今日排行榜",
                     body="（样例数据，待接入真实统计）\n1. 张三 320 kcal\n2. 李四 275 kcal\n3. 王五 198 kcal",
                     sort_order=4),
                dict(slide_type="ad", title="广告位招租",
                     body="此处可投放场馆活动 / 课程推广 / 合作品牌（占位）。",
                     sort_order=5),
            ]
            for s in samples:
                db.add(CarouselSlide(**s))
            db.commit()
            print("[init] carousel sample slides created")
    finally:
        db.close()


def ensure_default_stream():
    """init_db 时调用：幂等播种 stream_backend / stream_encoder / stream_chain / 重试配置。

    旧库升级到「链」时按原 backend 语义生成等价链：flv 原本就隐含 ② HLS 兜底，
    所以映射到默认链（①开 ②开 ③关 ④关），不会把线上正在用 ② 的移动端切没。
    2026-11-15：④ MJPEG 正式成为链中一项，旧库 backend=mjpeg 映射到「只开 ④」；
    两个重试配置项一律按默认值补齐（关 / 60s），不覆盖用户已设置的值。
    """
    import json
    from database import SessionLocal
    db = SessionLocal()
    try:
        if db.query(AdminSetting).filter(AdminSetting.key == STREAM_KEY_BACKEND).first() is None:
            db.add(AdminSetting(key=STREAM_KEY_BACKEND, value=DEFAULT_STREAM_BACKEND))
        if db.query(AdminSetting).filter(AdminSetting.key == STREAM_KEY_ENCODER).first() is None:
            db.add(AdminSetting(key=STREAM_KEY_ENCODER, value=DEFAULT_STREAM_ENCODER))
        if db.query(AdminSetting).filter(AdminSetting.key == STREAM_KEY_CHAIN).first() is None:
            legacy = get_setting(db, STREAM_KEY_BACKEND, DEFAULT_STREAM_BACKEND)
            if legacy == "flv":
                chain = [dict(x) for x in DEFAULT_STREAM_CHAIN]
            elif legacy in VALID_STREAM_CHAIN_IDS:
                chain = [{"id": cid, "on": (cid == legacy)}
                         for cid in VALID_STREAM_CHAIN_IDS]
            else:
                chain = [dict(x) for x in DEFAULT_STREAM_CHAIN]
            db.add(AdminSetting(key=STREAM_KEY_CHAIN,
                                value=json.dumps(chain, separators=(",", ":"))))
            print("[init] stream chain seeded:", chain)
        if db.query(AdminSetting).filter(
                AdminSetting.key == STREAM_KEY_CHAIN_RETRY_ON).first() is None:
            db.add(AdminSetting(key=STREAM_KEY_CHAIN_RETRY_ON,
                                value="1" if DEFAULT_STREAM_CHAIN_RETRY_ON else "0"))
        if db.query(AdminSetting).filter(
                AdminSetting.key == STREAM_KEY_CHAIN_RETRY_SEC).first() is None:
            db.add(AdminSetting(key=STREAM_KEY_CHAIN_RETRY_SEC,
                                value=str(DEFAULT_STREAM_CHAIN_RETRY_SEC)))
        db.commit()
    finally:
        db.close()


# ============================================================
# 客户端诊断日志（/admin 后台「客户端情况」页可配置）
# ------------------------------------------------------------
# 日志由**每个客户端浏览器本地生成**，按 push_interval_ms 批量上报，
# 服务端存到独立 SQLite（app/data/client_logs.db），不写入本主库。
# 无 DB 记录时全部走下面的默认值，无需迁移、无需在 init_db 里播种。
# ============================================================
CLIENT_LOG_KEY_ENABLED = "client_log_enabled"                 # 1 开启 / 0 关闭（默认开启）
DEFAULT_CLIENT_LOG_ENABLED = 1

CLIENT_LOG_KEY_CLIENT_MAX = "client_log_client_max"           # 客户端本地只保留最近 N 条
DEFAULT_CLIENT_LOG_CLIENT_MAX = 100
MIN_CLIENT_LOG_CLIENT_MAX = 20
MAX_CLIENT_LOG_CLIENT_MAX = 1000

CLIENT_LOG_KEY_SERVER_MAX = "client_log_server_max"           # 服务端每个客户端保留 N 条
DEFAULT_CLIENT_LOG_SERVER_MAX = 5000
MIN_CLIENT_LOG_SERVER_MAX = 100
MAX_CLIENT_LOG_SERVER_MAX = 50000

CLIENT_LOG_KEY_RETENTION_DAYS = "client_log_retention_days"   # 服务端日志保留天数
DEFAULT_CLIENT_LOG_RETENTION_DAYS = 7
MIN_CLIENT_LOG_RETENTION_DAYS = 1
MAX_CLIENT_LOG_RETENTION_DAYS = 90

CLIENT_LOG_PUSH_INTERVAL_MS = 5000        # 客户端批量上报 / 在线心跳间隔
CLIENT_LOG_ONLINE_TTL_SEC = 20            # 超过该秒数无心跳，后台判为「历史连接」

# 远程截图（后台下发指令 -> 指定客户端浏览器截屏回传 -> 后台查看/删除）
# 与日志采集开关相互独立：日志关闭时仍可截图；关闭截图开关则不下发也不接收。
CLIENT_SHOT_KEY_ENABLED = "client_shot_enabled"            # 1 开启 / 0 关闭（默认开启）
DEFAULT_CLIENT_SHOT_ENABLED = 1

CLIENT_SHOT_KEY_MAX = "client_shot_max"                    # 服务端每客户端保留张数
DEFAULT_CLIENT_SHOT_MAX = 60
MIN_CLIENT_SHOT_MAX = 6
MAX_CLIENT_SHOT_MAX = 500

CLIENT_SHOT_KEY_MAX_KB = "client_shot_max_kb"              # 单张上传体积上限(KB)
DEFAULT_CLIENT_SHOT_MAX_KB = 800
MIN_CLIENT_SHOT_MAX_KB = 100
MAX_CLIENT_SHOT_MAX_KB = 2048

CLIENT_SHOT_BURST_COUNT = 6              # 默认连拍张数
CLIENT_SHOT_BURST_INTERVAL_SEC = 10      # 默认连拍间隔（秒）
