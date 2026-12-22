"""CLI, data sources and V2 adapter for the single-person action viewer."""

import argparse
import json
import statistics
import sys
import threading
import time
from collections import Counter
from math import isfinite
from pathlib import Path

from energy import MotionSession
from samples import scene

BASE = Path(__file__).resolve().parent
MODEL = BASE / "yolo11n-pose.onnx"
HOST = "192.168.1.105"
URL = f"ws://{HOST}:8000/ws/live"


class V2Input:
    """Use only timestamp, temporary track number and pose. Ignore server predictions.
    On this server, extrapolated tracks can carry old joints. Filter exact repeats;
    this is conservative, since the old WS format does not provide a freshness bit.
    """

    def __init__(self):
        self.last = None
        self.previous = None

    def decode(self, packet):
        t = float(packet["timestamp"])
        if not isfinite(t) or self.last is not None and t <= self.last:
            return None
        self.last = t
        rows = packet["persons"]
        if len(rows) != 1:
            self.previous = None
            return t, ([] if not rows else [{}, {}])
        row = rows[0]
        tid = row.get("track_id")
        keys = [
            {key: p.get(key) for key in ("pixel_x", "pixel_y", "vis")}
            for p in row.get("keypoints", [])
        ]
        signature = (tid, keys)
        fresh = row.get("fresh") is True if "fresh" in row else self.previous != signature
        self.previous = signature
        return t, [dict(keypoints=keys, track_id=tid, fresh=fresh)]


def live_frames(stop):
    sys.path.insert(0, str(BASE / "vendor"))
    try:
        import websocket
    finally:
        sys.path.pop(0)
    # Explicit local socket prevents system proxies or redirects from relaying LAN traffic.
    import socket

    sock = socket.create_connection((HOST, 8000), timeout=4)
    client = None
    try:
        client = websocket.create_connection(URL, timeout=4, socket=sock, redirect_limit=0)
        if client.getstatus() != 101:
            raise ConnectionError("未能连接骨架接口")
        decoder = V2Input()
        while not stop.is_set():
            data = client.recv()
            if not data:
                raise ConnectionError("局域网骨架流已中断")
            frame = decoder.decode(json.loads(data))
            if frame is not None:
                yield (*frame, (640, 480))
    finally:
        if client:
            client.close(timeout=0.3)
        sock.close()


def video_frames(source, model, stop, pace):
    import pose

    cv = pose.cv2
    net = pose.load(model)
    camera = source.isdecimal()
    if not camera and not Path(source).is_file():
        raise FileNotFoundError("请选择已有的本地文件")
    cap = cv.VideoCapture(int(source) if camera else str(source))
    try:
        if not cap.isOpened():
            raise RuntimeError("无法打开视频或摄像头")
        fps = cap.get(cv.CAP_PROP_FPS)
        if not camera and not (0 < fps < 1000):
            raise ValueError("需要有效的视频帧率")
        start = time.monotonic()
        n = 0
        while not stop.is_set():
            ok, img = cap.read()
            if not ok:
                if n == 0 or camera:
                    raise RuntimeError("没有读到新画面")
                break
            # Fixed-rate files use source time; webcam timestamps follow capture.
            t = time.monotonic() - start if camera else n / fps
            if pace and not camera and stop.wait(max(0, start + t - time.monotonic())):
                break
            h, w = img.shape[:2]
            people = pose.infer(net, img)
            yield t, people, (w, h)
            n += 1
    finally:
        cap.release()


def frames(source, mode, model, stop, pace=False):
    if source == "lan":
        yield from live_frames(stop)
    elif source == "example":
        start = time.monotonic()
        n = 0
        while not stop.is_set() and (pace or n <= 28 * 20):
            t = n / 20
            if pace and stop.wait(max(0, start + t - time.monotonic())):
                break
            yield t, scene(t, mode), (640, 480)
            n += 1
    else:
        yield from video_frames(source, model, stop, pace)


def main():
    p = argparse.ArgumentParser(description="Gluard A · 单人动作检测")
    p.add_argument("model", nargs="?", default=str(MODEL))
    p.add_argument("--source", default="example", help="example / lan / 0 / 本地固定帧率视频")
    p.add_argument("--mode", choices=("auto", "rope", "curl"), default="auto")
    p.add_argument("--kg", type=float, help="已确认的当前体重（公斤）。省略则仅按每公斤计算")
    p.add_argument("--vigorous-jacks", action="store_true", help="按高强度健身操估算开合跳")
    p.add_argument(
        "--confirmed-rope", action="store_true", help="仅在已确认真实跳绳且为 rope 模式时使用"
    )
    p.add_argument("--seconds", type=float, default=0, help="0 表示不限制源时长")
    p.add_argument("--log", help="新建 JSONL 结果文件，含动作、特征及热量。请妥善保管")
    p.add_argument("--smoke", action="store_true")
    p.add_argument("--headless", action="store_true", help="保留原版参数。图形界面请运行 viewer.py")
    a = p.parse_args()
    if a.smoke:
        import pose

        net = pose.load(a.model)
        result = pose.infer(net, pose.np.zeros((480, 640, 3), pose.np.uint8))
        assert not result
        print("CPU ONNX blank-frame inference OK, detections=0")
        return
    try:
        sess = MotionSession(
            a.mode, a.kg, vigorous_jacks=a.vigorous_jacks, confirmed_rope=a.confirmed_rope
        )
    except ValueError as exc:
        p.error(str(exc))
    source = frames(a.source, a.mode, a.model, threading.Event())
    log = open(a.log, "x", encoding="utf8") if a.log else None
    start = last = None
    statuses = Counter()
    intervals = []
    previous = None
    try:
        for t, rows, shape in source:
            if start is None:
                start = t
            if last is not None:
                intervals.append(t - last)
            last = t
            r = sess.push(t, rows)
            statuses[r["action"]] += 1
            if log:
                print(json.dumps(dict(t=round(t - start, 4), **r), ensure_ascii=False), file=log)
            if previous != r["action"] or r["event"]:
                print(
                    round(t - start, 2),
                    r["label"],
                    r["phase"],
                    r["detail"],
                    r["counts"] if r["event"] else "",
                    flush=True,
                )
            if r["energy"]["locked"]:
                print("轨迹变化，本场结束。请核实参与者后重启。", file=sys.stderr)
                break
            previous = r["action"]
            if a.seconds > 0 and t - start >= a.seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        source.close()
        if log:
            log.close()
    if start is None:
        raise SystemExit("没有收到数据")
    print(
        json.dumps(
            dict(
                samples=sum(statuses.values()),
                seconds=round(last - start, 3),
                median_interval=round(statistics.median(intervals), 3) if intervals else None,
                frames_by_state=dict(statuses),
                counts=sess.counts,
                energy=sess.meter.summary(),
            )
        )
    )


if __name__ == "__main__":
    main()
