"""WebRTC 信令端点（non-trickle：SDP 内含 candidate，一次 HTTP 交换完成）。

部署在局域网：服务端/浏览器在同一网段，仅用 host candidate，无需 STUN/TURN。
"""
import asyncio
import ipaddress
import logging
import re
import socket
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration, RTCIceServer
import aiortc.codecs as _aiortc_codecs
import aioice.ice as _aioice_ice

from core.registry import get_pipeline
from core.stream_backend_webrtc import CameraTrack
from core import stream_encoder
from models import get_setting, STREAM_KEY_ENCODER, DEFAULT_STREAM_ENCODER, get_enabled_stun_urls
from database import SessionLocal

logger = logging.getLogger(__name__)
router = APIRouter()

# 公网穿透：WebRTC 需要 STUN 才能收集 srflx 候选（否则仅 host 候选 → 外网客户端 ICE 卡在
# connecting/failed → 视频黑屏；关 STUN 时桌面浏览器报 state failed，开 STUN 后 connected）。
#
# STUN 列表由「后台动态配置」驱动（/admin 可增删，实时生效，无需重启），默认种子见
# models.DEFAULT_STUN_SEED：腾讯 / 阿里云 / 小米 / B站 + Google 兜底。不内置自建项；
# 用户自建 STUN（如云服务器 stun:IP:3478）后，直接在后台添加即可。
# WebRTC 允许放多个 STUN：浏览器并行探测，谁通用谁，互为兜底。
_DEFAULT_STUN_URLS = [
    "stun:stun.qq.com:3478",
    "stun:stun.aliyun.com:3478",
    "stun:stun.miwifi.com:3478",
    "stun:stun.chat.bilibili.com:3478",
    "stun:stun.l.google.com:19302",
]

# --- 内网直连判定：配置层唯一的选择分支 -------------------------------------
# 只判断「访问来源是否与服务器内网口同 /24」；拿不准一律按非内网处理（保留原 STUN），
# 避免误伤公网用户。除此之外不改任何连接流程。
_lan_net_cache = None
_lan_net_ready = False


def _lan_network():
    """取本机默认路由出口 IPv4 的 /24 网段，缓存一次；取不到返回 None。"""
    global _lan_net_cache, _lan_net_ready
    if _lan_net_ready:
        return _lan_net_cache
    _lan_net_ready = True
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("223.5.5.5", 80))  # UDP connect 不发包，仅让内核选出出口 IP
            ip = s.getsockname()[0]
        finally:
            s.close()
        addr = ipaddress.ip_address(ip)
        if addr.version == 4 and addr.is_private and not addr.is_loopback:
            _lan_net_cache = ipaddress.ip_network(ip + "/24", strict=False)
    except Exception as e:  # noqa: BLE001
        logger.warning("内网网段探测失败，按非内网处理: %s", e)
    return _lan_net_cache


def _is_lan_client(client_ip):
    """内网 / 同机 → 直连（空 iceServers）；公网 / 拿不准 → 保留原 STUN。

    loopback 也算内网：浏览器与服务端在同一台机器上，host candidate 必然可达，
    再去连外网 STUN 只会引入 srflx 与 NAT 环回问题（实测服务器本机曾因此失败）。
    _client_ip 只在真实来源为 loopback 时才信任 XFF，所以反代场景下拿到的
    已是真实公网 IP，不会被误判为内网。其它非 IPv4 / 非私网一律保守保留 STUN。
    """
    if not client_ip:
        return False
    try:
        addr = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    if addr.version != 4 or not addr.is_private:
        return False
    if addr.is_loopback:
        return True
    net = _lan_network()
    return net is not None and addr in net


def _client_ip(request):
    """取真实来源 IP；仅当来源是 loopback 时才信任反代头（便于本机自测 / 将来加 nginx）。"""
    try:
        ip = request.client.host if (request is not None and request.client) else None
    except Exception:  # noqa: BLE001
        ip = None
    if ip and (ip.startswith("127.") or ip == "::1"):
        for h in ("x-forwarded-for", "x-real-ip"):
            v = request.headers.get(h) if request is not None else None
            if v:
                ip = v.split(",")[0].strip()
                break
    return ip


# --- Chrome mDNS 候选还原 ---------------------------------------------------
# Chrome 默认用 mDNS 混淆本机 IP，offer 里 host 候选的地址变成
# `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx.local`。aioice 在 Linux 上不做 mDNS
# 解析，日志会报 `Remote candidate "xxx.local" could not be resolved`，进而
# `Components {1} have no candidate pairs` → ICE failed。
# 内网直连时 iceServers=[]，浏览器只给 host（含 mDNS），没有 srflx 兜底，
# 因此服务器本机 / 部分内网浏览器必现失败，而给真实 IP 的浏览器正常。
# 浏览器访问 HTTP 接口的来源 IP 就是它实际可达的地址，用它还原即可让
# aiortc 正常组成候选对。仅在来源为私网/loopback 且确有 .local 候选时改写；
# 公网来源不动（NAT 公网 IP 不是浏览器实际监听地址，填进去反而错）。
_MDNS_CAND_RE = re.compile(
    r"(?m)^(a=candidate:\S+ +\d+ +\S+ +\d+ +)([0-9a-fA-F-]{8,}\.local)( +\d+ +typ +)"
)


def _patch_mdns_candidates(sdp, client_ip):
    """把 mDNS 混淆的 host 候选还原成客户端来源 IP，返回 (sdp, 改写条数)。"""
    if not client_ip or ".local" not in sdp:
        return sdp, 0
    try:
        addr = ipaddress.ip_address(client_ip)
    except ValueError:
        return sdp, 0
    if addr.version != 4 or not addr.is_private:
        return sdp, 0
    patched, n = _MDNS_CAND_RE.subn(
        lambda m: m.group(1) + client_ip + m.group(3), sdp
    )
    return patched, n


# --- 内网直连候选收敛（函数化，单一职责）-----------------------------------
# 实测证据（2026-11-13，广告牌 192.168.1.15）：
#   服务器 eno1 除 192.168.1.105/24 外，还有公网 IPv6（2409:8728:... temporary
#   dynamic，会轮换）和 docker 网桥（172.17/172.18）。浏览器同样有 IPv6 SLAAC
#   地址，ICE 检查时 IPv6 候选对先 SUCCEEDED，Chrome 优先 nominate IPv6 路径；
#   该路径 UDP 会话不稳定，约 30s 后 aioice 收不到 consent 响应，日志打出
#   "Consent to send expired" → 服务端关 PC → 浏览器 disconnected/failed →
#   前端重连、画面黑一次并重新走完四阶段（每约 60s 一轮，10/10 复现）。
#   服务器本机走纯 IPv4/loopback 的连接则 30+ 分钟稳定无一次过期。
# 修复：内网直连时把 SDP 候选收敛到「与服务器出口同 /24 的 IPv4 host」，
#   ICE 只能组出 192.168.1.105 <-> 192.168.1.x，consent 必然稳定。
# 位置：信令/配置层过滤，不改连接流程、不动前端；公网来源完全不启用。
def _filter_lan_candidates(sdp, client_ip):
    """仅内网直连：剔除非 LAN /24 的 candidate 行，返回 (sdp, removed)。

    保守兜底：过滤后若一条候选都不剩，原样返回，绝不因过滤导致连不上。
    """
    if not sdp or not _is_lan_client(client_ip):
        return sdp, 0
    net = _lan_network()
    if net is None:
        return sdp, 0
    lines = sdp.splitlines(True)          # 保留 \r\n，避免破坏 SDP 行尾
    kept, removed, kept_n = [], 0, 0

    def verdict(line):
        """None=非候选行(保留) / True=LAN IPv4 候选 / False=应剔除。"""
        if not line.startswith("a=candidate:"):
            return None
        parts = line.strip().split()
        if len(parts) < 8:
            return True                   # 格式异常：保守保留
        try:
            addr = ipaddress.ip_address(parts[4])
        except ValueError:
            return False                  # mDNS .local / 非法地址：aioice 也解析不了
        return addr.version == 4 and addr in net

    for line in lines:
        v = verdict(line)
        if v is False:
            removed += 1
            continue
        if v is True:
            kept_n += 1
        kept.append(line)
    if kept_n == 0:
        return sdp, 0
    return "".join(kept), removed


def load_stun_urls(client_ip=None):
    """STUN 配置生成（唯一的选择分支）：
      第一步判断访问来源 —— 内网同 /24 → 返回空列表，浏览器/aiortc 仅用 host candidate 直连；
      其余（公网 / loopback / 反代 / 拿不准）→ 采用原来的后台 STUN 配置，流程完全不变。

    从 DB 读取启用中的 STUN url；DB 无启用项 / 读取失败时回退默认兜底，确保不至于黑屏。"""
    if _is_lan_client(client_ip):
        return []
    # ---- 以下为原逻辑，未改动 ----
    try:
        db = SessionLocal()
        try:
            urls = get_enabled_stun_urls(db)
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("读取 STUN 配置失败，使用默认兜底: %s", e)
        urls = None
    if not urls:
        urls = list(_DEFAULT_STUN_URLS)
    return urls


def load_stun_ice_servers(client_ip=None):
    """构造 aiortc 用的 RTCIceServer 列表（基于 load_stun_urls）。"""
    return [RTCIceServer(urls=u) for u in load_stun_urls(client_ip)]

# ---------------------------------------------------------------------------
# 强制 WebRTC 视频轨仅协商 H.264（而非 aiortc 默认的 VP8）。
#
# 原因：
#   1. 浏览器对 H.264 在 WebRTC 中为强制支持；且后续自研广告客户端/组播可直接复用同一码流。
#   2. aiortc 1.15 的 RTCPeerConnection 没有公开的 codecs 参数；且它在 rtcpeerconnection
#      中通过 `from .codecs import CODECS` 直接持有该 dict 引用（替换 get_capabilities 无效），
#      因此必须原地修改 CODECS['video']（只保留 H264 及其 rtx 重传条目），
#      才能让 createAnswer 阶段只暴露 H.264，浏览器只能选择 H.264。
#
# 注意：aiortc 的 H.264 编码器是软件 libx264（CPU 编码），与之前 VP8(libvpx) 同为软编；
#       强制 H.264 不会降低服务端编码 CPU。若要走显卡 NVENC，需另装 nvenc 编码器（见 dev_plan）。
# ---------------------------------------------------------------------------
_orig_video_codecs = list(_aiortc_codecs.CODECS.get("video", []))


def _keep_h264(params) -> bool:
    mt = getattr(params, "mimeType", "") or ""
    return "H264" in mt.upper() or _aiortc_codecs.is_rtx(params)


# 原地修改共享的 CODECS['video'] 列表（rtcpeerconnection 持有同一 dict 引用，必然生效）
_aiortc_codecs.CODECS["video"][:] = [c for c in _orig_video_codecs if _keep_h264(c)]

# ---------------------------------------------------------------------------
# 关闭 aioice 激进的 consent 保活（RFC 7675 连通性心跳）。
#
# 原因（2026-11-14 实测）：aioice 0.10.2 的 query_consent 在 ICE 完成后，
#   每隔 ~5s 从服务端向客户端发一次 UDP STUN 保活（retransmissions=0，不重传），
#   连续 6 次（≈30s）收不到回应即 self.close() 掐断整条 WebRTC 连接。
#   广告机（Android 10 / Chrome 119）不回应这层保活，导致连接每 ~36s 必死、
#   前端反复回到「连接视频」。而 ICE 连通性检查（同样的服务端→客户端 UDP STUN）
#   能成功、WS（TCP）也从不掉 —— 说明是 consent 这层特定的互操作缺口，并非设备问题。
#   可信局域网内无中间人风险，consent 保活无实际安全收益，反而误杀连接，故直接置为 no-op。
#   连接存活性改由业务层（视频帧 / WS 心跳）判断即可，未来若需再考虑加回。
# 作用范围：仅替换类方法，所有基于此类的连接（含 aiortc 内部创建）生效；
#   aiortc 未覆盖 query_consent，故 patch 对 aiortc 创建的 Connection 同样有效。
# ---------------------------------------------------------------------------
async def _noop_consent(self):
    """关闭 consent 自杀式保活：不再发送/检测，永不 close。"""
    return


_aioice_ice.Connection.query_consent = _noop_consent

# ---------------------------------------------------------------------------
# 注入可切换的 H.264 编码器（nvenc=GPU / libx264=CPU），默认读 DB 配置。
# RTP 分包逻辑沿用 aiortc 原实现，仅替换底层编码实现（见 core/stream_encoder.py）。
# ---------------------------------------------------------------------------
try:
    _db = SessionLocal()
    _enc = get_setting(_db, STREAM_KEY_ENCODER, DEFAULT_STREAM_ENCODER)
    _db.close()
    stream_encoder.install(initial_mode=_enc if _enc in ("nvenc", "libx264") else DEFAULT_STREAM_ENCODER)
except Exception as _e:  # noqa: BLE001
    logger.warning("读取编码设置失败，使用默认 nvenc: %s", _e)
    stream_encoder.install(initial_mode=DEFAULT_STREAM_ENCODER)


# --- 内网直连：ICE 本地候选只绑定 LAN 出口 IP（按请求上下文隔离）--------------
# aioice.get_host_addresses() 默认枚举全部网卡：192.168.1.105、公网 IPv6 x2、
# docker 网桥 172.17.0.1 / 172.18.0.1。Android Chrome 119 会对网桥源地址也回
# STUN 响应，使 aioice 认为 3 条候选对全部 SUCCEEDED；之后 RTP / consent 可能
# 从网桥 socket 发出，源 IP 与 answer 里唯一的 LAN 候选不符，浏览器一律丢弃，
# 表现为 track muted / videoWidth=0x0 / 无首帧 / 30s 后 Consent to send expired。
# 桌面 Firefox / Chrome 会拒绝源地址不匹配的响应，故只有广告牌复现。
#
# 用 ContextVar 在「单次 offer 请求」的 ICE gather 调用链上过滤候选地址；
# 公网请求不设置（默认 None）→ 完整保留原来的全网卡收集与 STUN 流程。
import contextvars
from aioice import ice as _aioice_ice

_lan_ice_ip = contextvars.ContextVar("gluard_lan_ice_ip", default=None)
_host_addresses_orig = _aioice_ice.get_host_addresses


def _host_addresses_lan_aware(use_ipv4, use_ipv6):
    """内网直连只返回 LAN 出口 IP；其余场景原样返回（不改公网行为）。"""
    addresses = _host_addresses_orig(use_ipv4=use_ipv4, use_ipv6=use_ipv6)
    want = _lan_ice_ip.get()
    return [a for a in addresses if a == want] if want else addresses


# 防止模块被重复导入/热重载时形成链式包装
if not getattr(_aioice_ice.get_host_addresses, "_gluard_lan_aware", False):
    _host_addresses_lan_aware._gluard_lan_aware = True
    _aioice_ice.get_host_addresses = _host_addresses_lan_aware

_lan_outbound_cache = None
_lan_outbound_ready = False


def _lan_ice_bind_ip(client_ip):
    """内网直连→服务端 LAN 出口 IPv4；公网/取不到→None（保持默认全网卡收集）。"""
    global _lan_outbound_cache, _lan_outbound_ready
    if not _is_lan_client(client_ip):
        return None
    if not _lan_outbound_ready:
        _lan_outbound_ready = True
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("223.5.5.5", 80))  # 不发包，仅让内核选出出口 IP
                _lan_outbound_cache = s.getsockname()[0]
            finally:
                s.close()
        except OSError:
            _lan_outbound_cache = None
    return _lan_outbound_cache
# ---------------------------------------------------------------------------

# peer_id -> RTCPeerConnection
_pcs: dict = {}


def _close_pc(peer_id: str):
    pc = _pcs.pop(peer_id, None)
    if pc is not None:
        try:
            asyncio.ensure_future(pc.close())
        except Exception:
            pass


@router.post("/api/webrtc/offer")
async def webrtc_offer(request: Request):
    pipeline = get_pipeline()
    if pipeline is None:
        return JSONResponse({"ok": False, "msg": "pipeline not ready"}, status_code=503)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "msg": "参数错误"}, status_code=400)

    sdp = body.get("sdp")
    if not sdp or not isinstance(sdp, str):
        return JSONResponse({"ok": False, "msg": "缺少 sdp"}, status_code=400)

    client_ip = _client_ip(request)
    sdp, mdns_fixed = _patch_mdns_candidates(sdp, client_ip)
    if mdns_fixed:
        logger.info("WebRTC offer: 已还原 %d 条 mDNS 候选(.local) 为客户端来源 IP %s",
                    mdns_fixed, client_ip)

    sdp, lan_dropped = _filter_lan_candidates(sdp, client_ip)
    if lan_dropped:
        logger.info("WebRTC offer(内网直连): 已剔除 %d 条非 LAN IPv4 候选 "
                    "(公网 IPv6 / docker 网桥)，避免 ICE 选中不稳定路径", lan_dropped)

    peer_id = str(body.get("peer_id") or uuid.uuid4().hex)
    # 同一 peer 重复连接：先关旧连接
    if peer_id in _pcs:
        _close_pc(peer_id)

    pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=load_stun_ice_servers(client_ip)))
    _pcs[peer_id] = pc

    gather_done = asyncio.Event()

    @pc.on("icegatheringstatechange")
    def _on_gather():
        if pc.iceGatheringState == "complete":
            gather_done.set()

    @pc.on("connectionstatechange")
    async def _on_state():
        st = pc.connectionState
        if st in ("failed", "closed", "disconnected"):
            logger.info("WebRTC peer %s state=%s, cleanup", peer_id, st)
            _close_pc(peer_id)

    # 服务端作为发送方：浏览器 offer 为 recvonly，aiortc 协商为 sendonly
    track = CameraTrack(pipeline)
    pc.addTrack(track)

    # aioice 的 ICE gather 只发生在 setLocalDescription 内；仅在这段调用链上
    # 把本地候选限定为 LAN 出口 IP，gather 完成立即 reset，不污染其它请求。
    _ice_token = _lan_ice_ip.set(_lan_ice_bind_ip(client_ip))
    try:
        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
    except Exception as e:  # noqa: BLE001
        logger.error("WebRTC offer 处理失败: %s", e)
        _close_pc(peer_id)
        return JSONResponse({"ok": False, "msg": f"offer 处理失败: {e}"}, status_code=500)
    finally:
        _lan_ice_ip.reset(_ice_token)

    # 等待 ICE 收集完成（non-trickle：answer SDP 内含 candidate）
    try:
        await asyncio.wait_for(gather_done.wait(), timeout=5.0)
    except asyncio.TimeoutError:
        logger.warning("WebRTC peer %s ICE 收集超时，仍返回当前 answer", peer_id)

    ans_sdp = pc.localDescription.sdp or ""
    ans_sdp, ans_dropped = _filter_lan_candidates(ans_sdp, client_ip)
    if ans_dropped:
        logger.info("WebRTC answer(内网直连): 已剔除 %d 条非 LAN IPv4 候选", ans_dropped)

    return JSONResponse({
        "ok": True,
        "peer_id": peer_id,
        "type": "answer",
        "sdp": ans_sdp,
    })


@router.post("/api/webrtc/hangup")
async def webrtc_hangup(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    peer_id = str(body.get("peer_id") or "")
    if peer_id and peer_id in _pcs:
        _close_pc(peer_id)
        return JSONResponse({"ok": True, "peer_id": peer_id})
    return JSONResponse({"ok": True, "msg": "no-op"})


@router.get("/api/webrtc/stun")
async def webrtc_stun_list(request: Request):
    """公开端点（无鉴权）：返回当前启用中的 STUN 列表，供大屏前端构造 iceServers。
    内网访问时 load_stun_urls 返回空列表 → 直连，无需 STUN。"""
    return JSONResponse({"ok": True, "servers": [{"urls": u} for u in load_stun_urls(_client_ip(request))]})


def close_all():
    """进程退出时清理所有 peer。"""
    for pid in list(_pcs.keys()):
        _close_pc(pid)
