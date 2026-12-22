"""STUN/TURN 连通性探测：供后台「测试连通性」按钮使用。

实现说明：
- 对 `stun:` / `turn:`（UDP）发送一个真实的 STUN Binding Request，并等待
  STUN Binding Success Response（校验事务 ID 一致）。能收到响应即说明该地址
  确实是可工作的 STUN 服务器、且 UDP 出入可达（这正是 WebRTC NAT 穿透所需）。
- 对 `stuns:` / `turns:`（TLS/TCP）仅做 TCP 端口连通性探测（建立 TCP 连接即可），
  不做完整 TLS 握手 —— 足以判断地址/端口是否可达。
- 纯标准库实现，无需第三方依赖。
"""
import os
import socket
import struct
import time

_STUN_MAGIC = 0x2112A442
_DEFAULT_PORTS = {"stun": 3478, "turn": 3478, "stuns": 5349, "turns": 5349}


def _parse_ice_url(url: str):
    """解析 stun:host:port / turn:host:port / stuns://host:port 等，返回 (scheme, host, port)。"""
    s = (url or "").strip()
    scheme, rest = "stun", s
    if "://" in s:
        scheme, rest = s.split("://", 1)
    elif ":" in s and s.split(":", 1)[0] in ("stun", "turn", "stuns", "turns"):
        scheme, rest = s.split(":", 1)
    scheme = scheme.lower()

    host, port = rest, None
    if rest.startswith("["):  # IPv6 [host]:port
        end = rest.find("]")
        host = rest[1:end]
        port_part = rest[end + 2:] if end + 1 < len(rest) and rest[end + 1] == ":" else ""
        port = int(port_part) if port_part else None
    elif ":" in rest:  # host:port
        h, p = rest.rsplit(":", 1)
        host, port = h, int(p)
    if port is None:
        port = _DEFAULT_PORTS.get(scheme, 3478)
    return scheme, host, port


def probe_stun(url: str, timeout: float = 4.0) -> dict:
    """探测一个 STUN/TURN 地址是否可达，返回结构化结果。

    返回示例（可达）：
        {"ok": True, "scheme": "stun", "host": "x", "port": 3478,
         "latency_ms": 12.3, "note": "STUN 响应正常（可获取反射地址）"}
    失败：
        {"ok": False, ..., "error": "超时：未收到 STUN 响应 ..."}
    """
    scheme, host, port = _parse_ice_url(url)
    t0 = time.time()
    if scheme in ("stuns", "turns"):
        # TLS/TCP：仅做 TCP 连通性
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect((host, port))
            sock.close()
            return {
                "ok": True, "scheme": scheme, "host": host, "port": port,
                "latency_ms": round((time.time() - t0) * 1000, 1),
                "note": "TCP 端口可达（TLS 仅做连通性，未做完整握手）",
            }
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "scheme": scheme, "host": host, "port": port, "error": str(e)}

    # UDP STUN Binding
    sock = None
    try:
        tid = os.urandom(12)
        req = struct.pack(">HHI", 0x0001, 0, _STUN_MAGIC) + tid
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        sock.sendto(req, (host, port))
        while True:
            data, _ = sock.recvfrom(1024)
            if (len(data) >= 20
                    and struct.unpack(">H", data[0:2])[0] == 0x0101
                    and data[4:8] == struct.pack(">I", _STUN_MAGIC)
                    and data[8:20] == tid):
                return {
                    "ok": True, "scheme": scheme, "host": host, "port": port,
                    "latency_ms": round((time.time() - t0) * 1000, 1),
                    "note": "STUN 响应正常（可获取反射地址）",
                }
    except socket.timeout:
        return {"ok": False, "scheme": scheme, "host": host, "port": port,
                "error": "超时：未收到 STUN 响应（地址不可达 / 被防火墙丢弃 / 非 STUN 服务）"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "scheme": scheme, "host": host, "port": port, "error": str(e)}
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    # 收到响应但事务 ID 不匹配（极少）：视为失败
    return {"ok": False, "scheme": scheme, "host": host, "port": port,
            "error": "收到非预期响应"}
