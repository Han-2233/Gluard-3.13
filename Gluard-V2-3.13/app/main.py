import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, StreamingResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

_APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _build_id():
    """部署版本号：取自 app/BUILD.txt（部署脚本每次发布都会更新）。
    大屏前端定期轮询 /api/version，发现不一致就自动刷新，避免长期驻留旧页面。"""
    p = os.path.join(_APP_DIR, "BUILD.txt")
    try:
        with open(p, "r", encoding="utf-8") as f:
            return f.read().strip() or "dev"
    except Exception:
        return "dev"

from config import settings
from database import init_db
from core.pipeline import Pipeline
from core.registry import set_pipeline
from api.ws_stream import router as ws_router, ws_manager
from api.routes_webrtc import router as webrtc_router
from api.routes_live import router as live_router      # ① FLV / ② HLS 双出口
from api.routes_users import router as users_router
from api.routes_external import router as external_router
from api.routes_exercise import router as exercise_router
from api.routes_stats import router as stats_router
from api.routes_trajectory import router as trajectory_router
from admin.routes import router as admin_router
from api.routes_carousel import router as carousel_router
from api.routes_client_log import router as client_log_router
from core.metrics import metrics_collector

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)

pipeline: Pipeline = None
broadcast_task: asyncio.Task = None


async def broadcast_worker(queue: asyncio.Queue):
    """从 pipeline 队列取多人结果，降频广播给所有 WS 客户端。"""
    last_push = 0.0
    while True:
        try:
            data = await asyncio.wait_for(queue.get(), timeout=2.0)
            now = asyncio.get_event_loop().time()
            if now - last_push < 0.1:   # ~10Hz 上限，避免小报文风暴
                continue
            last_push = now
            await ws_manager.broadcast(data)
        except asyncio.TimeoutError:
            continue
        except Exception as e:
            logger.error(f"Broadcast worker error: {e}")
            await asyncio.sleep(0.2)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pipeline, broadcast_task

    init_db()
    logger.info("DB initialized")

    # 写入/补齐后台 KV 默认值（如推流后端 stream_backend）
    try:
        from models import ensure_default_stream
        ensure_default_stream()
    except Exception as e:
        logger.warning(f"ensure_default_stream 失败: {e}")

    # GPU-only 启动预检：NVDEC/依赖不可用直接启动失败，绝不在运行期降级 CPU。
    from core.gpu_decoder import preflight_gpu_capture
    preflight_gpu_capture()

    pipeline = Pipeline()
    set_pipeline(pipeline)   # 注册单例，供 WebRTC 路由读取（避免循环导入）

    # 启动时从 DB 载入已注册人脸到身份层
    try:
        from database import SessionLocal
        from models import UserProfile
        db = SessionLocal()
        try:
            users = [
                {"id": u.id, "name": u.name, "weight_kg": u.weight_kg,
                 "embedding": u.face_embedding}
                for u in db.query(UserProfile).all()
            ]
        finally:
            db.close()
        pipeline.load_faces_from_db(users)
    except Exception as e:
        logger.warning(f"载入注册人脸失败（身份层将无已有会员）: {e}")

    # 载入未归户 guest 人脸，避免重启后同一陌生人重复建 pending
    try:
        from database import SessionLocal
        from models import PendingIdentity
        from core.face_recognizer import bytes_to_emb
        db = SessionLocal()
        try:
            guests = [
                {"id": g.id, "embedding": bytes_to_emb(g.best_face_embedding)}
                for g in db.query(PendingIdentity).filter(
                    PendingIdentity.bound_user_id.is_(None)).all()
            ]
        finally:
            db.close()
        pipeline.load_guests_from_db(guests)
    except Exception as e:
        logger.warning(f"载入未归户 guest 失败: {e}")

    queue: asyncio.Queue = asyncio.Queue(maxsize=10)
    loop = asyncio.get_event_loop()
    pipeline.set_broadcast(queue, loop)

    pipeline.start()
    # ①/② 共用的一路 H.264 编码：后台非 flv/hls 时线程自动空转，不影响 webrtc/mjpeg
    try:
        from core.live_stream import get_live
        get_live().start()
    except Exception as e:
        logger.warning(f"live stream 启动失败（不影响主流程）: {e}")
    broadcast_task = asyncio.create_task(broadcast_worker(queue))
    metrics_collector.start()
    logger.info(f"AI Motion System (v2) started | Camera: {settings.RTSP_URL}")

    yield

    pipeline.stop()
    metrics_collector.stop()
    broadcast_task.cancel()
    logger.info("AI Motion System shutdown")


class NoTransformMiddleware:
    """纯 ASGI 中间件：给本站静态资源与页面 HTML 追加 `Cache-Control: no-transform`。

    目的：明确禁止 CDN / 云加速 / 运营商等中间代理对响应体做重新压缩、转码或
    内容注入（RFC 7234 §5.2.2.16），避免大体积第三方 JS（如
    html2canvas.min.js, 198K）被「过度压缩」后语法损坏、功能失效，也防止
    代理往 index.html 注入脚本导致白屏。

    实现上只在 `http.response.start` 事件里改 headers，**不接触响应 body**：
    对 FileResponse / StreamingResponse / multipart 视频流 / WebSocket 零影响，
    也不会引入 BaseHTTPMiddleware 的流式中转开销。
    """
    _PROTECT_PREFIXES = ("/static/", "/admin", "/live/")
    _PROTECT_EXACT = ("/", "/dashboard", "/dashboard/")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        # 非 HTTP（如 websocket）直接透传
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if not (path.startswith(self._PROTECT_PREFIXES) or path in self._PROTECT_EXACT):
            return await self.app(scope, receive, send)

        async def _send(message):
            if message.get("type") == "http.response.start":
                patched = []
                found = False
                for k, v in (message.get("headers") or []):
                    if k.lower() == b"cache-control":
                        found = True
                        if b"no-transform" not in v.lower():
                            v = v.rstrip() + b", no-transform"
                    patched.append((k, v))
                if not found:
                    patched.append((b"cache-control", b"no-transform"))
                message["headers"] = patched
            await send(message)

        return await self.app(scope, receive, _send)


app = FastAPI(title="AI Motion Monitor v2 (multi-person YOLO)", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册为纯 ASGI 中间件；在 http.response.start 阶段追加响应头，
# 与 CORS 互不冲突（CORS 不设置 Cache-Control）。
app.add_middleware(NoTransformMiddleware)

app.include_router(ws_router)
app.include_router(users_router)
app.include_router(external_router)
app.include_router(exercise_router)
app.include_router(stats_router)
app.include_router(trajectory_router)
app.include_router(admin_router)
app.include_router(carousel_router)
app.include_router(webrtc_router)          # ③ 保留但不默认启用
app.include_router(live_router)            # ① HTTP-FLV 主 / ② HLS 兜底
app.include_router(client_log_router)


@app.get("/api/status")
async def api_status():
    return {
        "camera_connected": pipeline.video_ingest.is_connected() if pipeline else False,
        "pipeline_running": pipeline._running if pipeline else False,
        "rtsp_url": settings.RTSP_URL,
        "ws_clients": len(ws_manager.active),
        "face_available": bool(pipeline.face_recognizer and pipeline.face_recognizer.available) if pipeline else False,
        "capture_mode": pipeline.video_ingest.get_capture_mode() if pipeline else None,
        "milestone": "M5",
    }


@app.get("/api/video/stream-info")
async def video_stream_info():
    """公开端点（无 admin 鉴权）：下发播放方案链，大屏按「开关 + 顺序」逐级尝试。

    chain 是唯一真源（后台视频设置）；backend 为链中第一个启用项的派生值，
    保留给旧的渲染判断与服务端编码线程开关使用。
    """
    from models import (get_setting, STREAM_KEY_BACKEND,
                        DEFAULT_STREAM_BACKEND, VALID_STREAM_BACKENDS,
                        STREAM_KEY_ENCODER, DEFAULT_STREAM_ENCODER, VALID_STREAM_ENCODERS,
                        STREAM_KEY_CHAIN, read_stream_chain_db, chain_first_backend,
                        read_chain_retry_db)
    from database import SessionLocal
    db = SessionLocal()
    try:
        chain = read_stream_chain_db(db)
        retry = read_chain_retry_db(db)
        raw_chain = get_setting(db, STREAM_KEY_CHAIN, "")
        backend = (chain_first_backend(chain) if raw_chain else
                   get_setting(db, STREAM_KEY_BACKEND, DEFAULT_STREAM_BACKEND))
        encoder = get_setting(db, STREAM_KEY_ENCODER, DEFAULT_STREAM_ENCODER)
    finally:
        db.close()
    if backend not in VALID_STREAM_BACKENDS:
        backend = DEFAULT_STREAM_BACKEND
    if encoder not in VALID_STREAM_ENCODERS:
        encoder = DEFAULT_STREAM_ENCODER
    fw, fh = (640, 480)
    if pipeline and pipeline.video_ingest is not None:
        try:
            fw, fh = pipeline.video_ingest.get_frame_size() or (640, 480)
        except Exception:
            pass
    enabled = [x["id"] for x in chain if x["on"]]
    return {"ok": True, "backend": backend, "encoder": encoder,
            "width": fw, "height": fh,
            "flv_url": "/live/flv",                    # ① 主：一条长连接持续推 FLV tag
            "hls_url": "/live/hls/live.m3u8",         # ② 兜底：iOS / MSE 不可用 / FLV 失败
            "webrtc_retained": True,                  # ③ 代码完整保留，打开开关即加入链
            "chain": chain,                           # [{id,on}] 有序 4 项，含 ④ MJPEG；链之外无隐式兜底
            "chain_enabled": enabled,
            "chain_mode": True,
            "chain_retry_on": retry["on"],           # 链用尽后是否定时从链首重试（默认关）
            "chain_retry_sec": retry["sec"],         # 重试周期秒数（默认 60）
            }


@app.get("/api/live/session")
async def live_session():
    if not pipeline:
        return JSONResponse({"error": "pipeline not ready"}, status_code=503)
    result = pipeline.get_latest_result()
    if result is None:
        return {"detail": "waiting for data"}
    return result


@app.get("/video/stream")
async def video_stream():
    if not pipeline:
        return JSONResponse({"error": "pipeline not ready"}, status_code=503)

    async def generate():
        while True:
            frame = pipeline.get_frame_as_jpeg()
            if frame:
                yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n")
            await asyncio.sleep(1.0 / settings.FPS_TARGET)

    return StreamingResponse(generate(),
                             media_type="multipart/x-mixed-replace; boundary=frame")


app.mount("/static", StaticFiles(directory=os.path.join(_APP_DIR, "static")), name="static")
app.mount("/admin/static", StaticFiles(directory=os.path.join(_APP_DIR, "admin", "static")), name="admin_static")


@app.get("/", response_class=HTMLResponse)
async def index():
    # 大屏常驻不刷新：禁用缓存，保证每次访问都能拿到最新的 index.html
    # （否则浏览器可能一直使用旧版本，出现"功能已部署但页面没变化"的假象）
    with open(os.path.join(_APP_DIR, "static", "index.html"), "r", encoding="utf-8") as f:
        html = f.read()
    # 服务端注入当前部署版本号，前端据此判断是否需要自动刷新
    bid = _build_id()
    html = re.sub(r'window\.__BUILD\s*=\s*"__BUILD__"', 'window.__BUILD="%s"' % bid, html)
    # 外置静态脚本的缓存随机数：每次部署 BUILD 变化 → URL 变化 → 强制重新拉取，
    # 避免浏览器/代理缓存旧版 .js（小米云加速等代理尤其爱缓存 .js）。
    html = html.replace("[[BUILD]]", bid)
    return HTMLResponse(content=html,
                        headers={"Cache-Control": "no-cache, must-revalidate"})


@app.get("/api/version")
async def api_version():
    # 供大屏前端轮询：若部署版本变化则自动刷新页面，避免长期驻留旧版
    return {"ok": True, "build": _build_id()}


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard():
    return FileResponse(os.path.join(_APP_DIR, "static", "dashboard.html"))
