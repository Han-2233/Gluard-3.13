"""① HTTP-FLV（主）/ ② HLS（兜底）公开端点。

所有端点只读 core.live_stream 的共享内存产物，不重复编码、不落盘。
③ WebRTC 仍由 api/routes_webrtc.py 提供，代码保留，但默认后端不启用。
"""
import asyncio
import re
import time

from fastapi import APIRouter, Request
from fastapi.responses import Response, PlainTextResponse, StreamingResponse, JSONResponse

from core.live_stream import get_live

router = APIRouter()

_NO_TRANSFORM = {
    "Cache-Control": "no-transform, no-cache, no-store, must-revalidate",
    "X-Accel-Buffering": "no",          # 禁止 nginx / 云加速代理缓冲 chunked 流
    "Pragma": "no-cache",
}


@router.get("/live/flv")
async def live_flv(request: Request):
    """① 主路径：一条 HTTP 长连接持续推 FLV tag，帧不与任何请求挂钩。"""
    live = get_live()
    live.start()
    live.attach_loop(asyncio.get_running_loop())
    q = live.subscribe()

    async def gen():
        try:
            yield live.initial_bytes()
            while True:
                try:
                    tag = await asyncio.wait_for(q.get(), timeout=10.0)
                    yield tag
                except asyncio.TimeoutError:
                    continue
        finally:
            # 客户端断开时 Starlette 会取消 generator，finally 保证订阅被释放；
            # 不在 generator 内调用 request.is_disconnected()（会与流响应争抢 receive）。
            live.unsubscribe(q)

    return StreamingResponse(gen(), media_type="video/x-flv", headers=_NO_TRANSFORM)


@router.get("/live/hls/{name}")
async def live_hls(name: str):
    """② 兜底：m3u8 播放列表与内存 TS 分片（全局只切一次，所有客户端共享）。"""
    live = get_live()
    live.start()
    if name in ("live.m3u8", "index.m3u8"):
        return PlainTextResponse(live.playlist(),
                                 media_type="application/vnd.apple.mpegurl",
                                 headers=_NO_TRANSFORM)
    m = re.fullmatch(r"seg-(\d+)\.ts", name)
    if not m:
        return JSONResponse({"ok": False, "msg": "not found"}, status_code=404)
    ts = live.segment(int(m.group(1)))
    if ts is None:
        return JSONResponse({"ok": False, "msg": "segment expired"}, status_code=404)
    return Response(ts, media_type="video/mp2t", headers=_NO_TRANSFORM)


@router.get("/api/live/status")
async def live_status():
    """诊断用：确认唯一一路编码是否在跑、FLV/HLS 产物是否就绪。"""
    live = get_live()
    live.start()
    d = live.stats()
    d["ts"] = int(time.time())
    return d
