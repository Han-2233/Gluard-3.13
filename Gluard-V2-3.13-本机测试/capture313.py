"""USB, LAN and local video input. Frames stay in memory."""

import queue
import threading
import time
from pathlib import Path

import pose
from phone_usb import Phone, CAMERAS as USB_CAMERAS
from rtsp_camera import LAN, LanCamera, View
from workout import Workout
from gym import MACHINES
from phone_pose import PhonePose

cv = pose.cv2
PC = "电脑内置摄像头"
CAMERAS = (PC, *USB_CAMERAS, LAN)


def open_pc():
    for api in (cv.CAP_DSHOW, cv.CAP_MSMF):
        camera = cv.VideoCapture(0, api)
        if camera.isOpened():
            camera.set(cv.CAP_PROP_FRAME_WIDTH,1280)
            camera.set(cv.CAP_PROP_FRAME_HEIGHT,720)
            ok,frame = camera.read()
            if ok and frame is not None:
                return camera
        camera.release()
    raise RuntimeError("电脑摄像头无法打开，请检查镜头开关和相机权限。")


def open_capture(source):
    if isinstance(source, int):
        raise RuntimeError("USB 手机版不使用电脑摄像头")
    if not Path(source).is_file() or str(source).startswith(("//", chr(92) * 2)):
        raise RuntimeError("请选择本地视频文件")
    cap = cv.VideoCapture(str(source))
    if not cap.isOpened():
        cap.release()
        raise RuntimeError("无法打开该视频")
    return cap


def load():
    return pose.load(Path(__file__).with_name("yolo11n-pose.onnx"))


class Stream:
    def __init__(
        self, source, kg, mode, vigorous, daily=False, password=None, multi=False
    ):
        from group import Group

        self.group = Group(mode, vigorous) if multi else None
        self.daily = daily
        self.final = None
        self.source = source
        self._password = password
        self.view = View()
        self.target = (1280, 720)
        self.native = (0, 0)
        self.source_fps = 0
        self._shown_view = self.view
        self._settle = -1
        self.session = Workout(kg, mode, vigorous)
        self.stop = threading.Event()
        self.paused = threading.Event()
        self.overlay = threading.Event()
        self.recheck = threading.Event()
        self.confirm = threading.Event()
        self.filter = PhonePose()
        self.latest = queue.Queue(1)
        # A skipped display frame must not drop a count or its accounting reason.
        self.records = None
        self.done = threading.Event()
        self.error = ""
        self.n = 0
        self.worker = threading.Thread(target=self.run, daemon=True)

    def process(self, t, rows, view=None, frame=None):
        live = self.source in CAMERAS
        if view is not None and view != self._shown_view:
            self._shown_view = view
            self._settle = t + 0.4
            self.filter = PhonePose()
        if self.group is not None:
            settling = t < self._settle
            return self.group.process(
                t,
                [] if settling else rows,
                self.paused.is_set() or settling,
                live,
                settling,
                **({"frame": frame} if self.source is not None else {}),
            )
        if live and self.recheck.is_set():
            if self.confirm.is_set():
                self.confirm.clear()
                self.recheck.clear()
                self.session.reset()
                self.session.anchor = self.session.displaced = None
                self.session.track_id = None
                self.session.meter.locked = False
                self.session.meter.prev = None
                self.filter = PhonePose()
            r = self.session.push(t, [], True)
        elif t < self._settle:
            # A camera pan must never complete an exercise or earn energy.
            r = self.session.push(t, [], True)
            r.update(label="调整画面", phase="取景稳定后再开始动作")
        else:
            measured = self.filter.feed(t, rows) if live else rows
            r = self.session.push(t, measured, self.paused.is_set())
        if r["action"] == "reacquire":
            self.filter.prev = None
            self.filter.cal.clear()
        if live and r["energy"]["locked"]:
            self.recheck.set()
            r.update(
                label="等待本人确认",
                phase="同一人请点继续。换人请结束本轮。",
                shown="handoff",
            )
        return r

    def post(self, item):
        try:
            self.latest.get_nowait()
        except queue.Empty:
            pass
        self.latest.put_nowait(item)

    def run(self):
        cap = None
        from collections import deque

        ts = deque(maxlen=20)
        try:
            demo = self.source is None
            live = self.source in CAMERAS
            if demo:
                from gym_samples import gym_scene
                from fitness_samples import replay, EXTRA
                from samples import scene
                from daily import EXERCISES
                from daily_samples import daily_scene
                from training_samples import training_scene, ORDER

                fps = 20.0
            else:
                net = load()
                if self.stop.is_set():
                    return
                if self.source == LAN:
                    cap = LanCamera(self._password, self.stop)
                    self._password = None
                    fps = 0  # Live samples use the monotonic clock.
                else:
                    cap = (
                        open_pc() if self.source == PC else
                        Phone(self.source, self.stop)
                        if live
                        else open_capture(self.source)
                    )
                    fps = cap.get(cv.CAP_PROP_FPS)
                if not live and not 0 < fps < 1000:
                    raise RuntimeError("文件帧率无效")
            origin = None
            local = pose.LocalPose()
            last_view = None
            while not self.stop.is_set():
                if demo:
                    t = self.n / fps
                    if t >= (
                        8
                        if self.session.mode in MACHINES
                        else 3 * len(EXTRA)
                        if self.daily == "extra"
                        else 4 * len(ORDER)
                        if self.daily == "training"
                        else 3 * len(EXERCISES)
                        if self.daily
                        else 28
                    ):
                        break
                    m = self.session.mode
                    rows = (
                        gym_scene(m, t)
                        if m in MACHINES
                        else replay(t)
                        if self.daily == "extra"
                        else training_scene(t)
                        if self.daily == "training"
                        else daily_scene(t)
                        if self.daily
                        else scene(t, "rope" if m == "air" else m)
                    )
                    frame = pose.np.full(
                        (480, 640, 3), (43, 32, 21), dtype=pose.np.uint8
                    )
                    for i in range(0, 640, 40):
                        cv.line(frame, (i, 0), (i, 480), (53, 42, 30), 1)
                        cv.line(frame, (0, i), (640, i), (53, 42, 30), 1)
                else:
                    ok, frame = cap.read()
                    if not ok:
                        if self.stop.is_set():
                            break
                        if live or not self.n:
                            raise RuntimeError("没有读取到新画面。请检查相机或视频。")
                        break
                if origin is None:
                    origin = time.monotonic()
                t = time.monotonic() - origin if live else self.n / fps
                if not live and self.stop.wait(max(0.0, origin + t - time.monotonic())):
                    break
                tick = time.monotonic()
                view = None
                if self.source == PC:
                    self.native = (frame.shape[1],frame.shape[0])
                    self.source_fps = fps
                if self.source == LAN:
                    self.native = (frame.shape[1], frame.shape[0])
                    self.source_fps = cap.fps
                    view = self.view
                    frame = view.crop(frame)
                if not demo:
                    if live:
                        if view != last_view:
                            last_view = view
                            local = pose.LocalPose()
                        rows = local.read(net, frame, t)
                    else:
                        rows = pose.infer(net, frame)
                latency = (time.monotonic() - tick) * 1000
                if self.stop.is_set():
                    break
                r = self.process(t, rows, view, frame)
                if self.group is not None:
                    r["frame_size"] = frame.shape[1], frame.shape[0]
                    r["mirror"] = self.source == "手机前置"
                self.final = r
                if self.records is not None:
                    self.records.put(r)
                if (self.group is not None or len(rows) == 1) and (
                    demo or self.overlay.is_set()
                ):
                    for row in rows:
                        skeleton(frame, row["keypoints"])
                if self.source == "手机前置":
                    frame = cv.flip(frame, 1)
                h, w = frame.shape[:2]
                if self.source == LAN:
                    tw, th = self.target
                    ratio = min(tw / w, th / h)
                else:
                    ratio = min(960 / w, 600 / h, 1)
                if ratio != 1:
                    frame = cv.resize(
                        frame,
                        (round(w * ratio), round(h * ratio)),
                        interpolation=cv.INTER_AREA if ratio < 1 else cv.INTER_LINEAR,
                    )
                ts.append(time.monotonic())
                speed = (len(ts) - 1) / (ts[-1] - ts[0]) if ts[-1] > ts[0] else 0
                self.n += 1
                self.post((cv.cvtColor(frame, cv.COLOR_BGR2RGB), r, speed, latency))
                if not live and self.group is None and r["energy"]["locked"]:
                    self.error = "目标位置突变，本轮已停止。请确认参与者后重新开始。"
                    break
        except Exception as e:
            self.error = (
                str(e)
                if isinstance(e, RuntimeError)
                else "视频或模型加载失败（" + type(e).__name__ + "）"
            )
        finally:
            self._password = None
            if cap is not None:
                cap.release()
            self.done.set()


def skeleton(img, keys):
    from engine import point

    xy = [point(k) for k in keys]
    width = max(2, int(min(img.shape[:2]) / 180))
    for i, j in (
        (5, 6),
        (5, 7),
        (7, 9),
        (6, 8),
        (8, 10),
        (5, 11),
        (6, 12),
        (11, 12),
        (11, 13),
        (13, 15),
        (12, 14),
        (14, 16),
    ):
        if not xy[i] or not xy[j]:
            continue
        p = tuple(map(round, xy[i]))
        q = tuple(map(round, xy[j]))
        cv.line(img, p, q, (35, 40, 25), width + 2, cv.LINE_AA)
        cv.line(img, p, q, (180, 244, 35), width, cv.LINE_AA)
    for k in xy[5:]:
        if k:
            cv.circle(
                img, tuple(map(round, k)), width + 2, (235, 244, 251), -1, cv.LINE_AA
            )
