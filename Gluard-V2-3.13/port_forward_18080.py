#!/usr/bin/env python3
"""简易 TCP 转发：<BIND_ADDR>:<LISTEN_PORT> -> <TARGET_HOST>:<TARGET_PORT>（供 IDE 预览浏览器或远程访问级联网段页面）
用法：port_forward_18080.py [target_host] [target_port] [listen_port] [bind_addr] [rewrite_mode]
默认 192.168.0.1 80 18080 127.0.0.1 local
  bind_addr:   127.0.0.1（仅本机）或 0.0.0.0（对外提供访问）
  rewrite_mode: local=重写为 http://127.0.0.1:port（IDE预览用）；relative=重写为相对路径（公网IP:端口访问用）"""
import socket
import sys
import threading

TARGET_HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.0.1"
TARGET_PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 80
LISTEN_PORT = int(sys.argv[3]) if len(sys.argv) > 3 else 18080
BIND_ADDR = sys.argv[4] if len(sys.argv) > 4 else "127.0.0.1"
REWRITE_MODE = sys.argv[5] if len(sys.argv) > 5 else "local"
# 响应头绝对地址的重写目标：local 指向本机回环；relative 去掉主机部分只留路径，任意入口地址都适用
REWRITE_TO = (f"http://127.0.0.1:{LISTEN_PORT}".encode()
              if REWRITE_MODE == "local" else b"")


def pipe(src, dst):
    try:
        while True:
            data = src.recv(4096)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def pipe_http(remote, client):
    """远端->客户端：重写响应头里的绝对地址，防止浏览器跳转回原 IP 绕开代理。"""
    buf = b""
    try:
        while b"\r\n\r\n" not in buf:
            data = remote.recv(4096)
            if not data:
                return
            buf += data
        head, rest = buf.split(b"\r\n\r\n", 1)
        head = head.replace(f"http://{TARGET_HOST}".encode(), REWRITE_TO)
        client.sendall(head + b"\r\n\r\n" + rest)
        pipe(remote, client)
    except OSError:
        pass


def handle(client):
    try:
        remote = socket.create_connection((TARGET_HOST, TARGET_PORT), timeout=10)
    except OSError as e:
        client.close()
        print(f"connect fail: {e}", flush=True)
        return
    t1 = threading.Thread(target=pipe, args=(client, remote), daemon=True)
    t2 = threading.Thread(target=pipe_http, args=(remote, client), daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    client.close()
    remote.close()


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((BIND_ADDR, LISTEN_PORT))
    srv.listen(16)
    print(f"forwarding {BIND_ADDR}:{LISTEN_PORT} -> {TARGET_HOST}:{TARGET_PORT} (rewrite={REWRITE_MODE})", flush=True)
    while True:
        c, _ = srv.accept()
        threading.Thread(target=handle, args=(c,), daemon=True).start()


if __name__ == "__main__":
    sys.exit(main())
