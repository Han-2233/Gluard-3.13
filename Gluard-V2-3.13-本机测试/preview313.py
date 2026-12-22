"""Local 3.13 test using the existing Gluard desktop controls. No database writes."""
from pathlib import Path
import logging
from queue import SimpleQueue, Empty
import os
import sys
import tkinter as tk

HERE = Path(__file__).resolve().parent
OUT = HERE.parent
APP = OUT / "Gluard-V2-3.13" / "app"
sys.path[:0] = [str(APP), str(OUT / "Gluard-Camera")]
os.chdir(APP)
os.environ["DB_PATH"] = str(HERE / "unused.db")
os.environ["OPENCV_LOG_LEVEL"] = "SILENT"
os.environ["OPENCV_FFMPEG_LOGLEVEL"] = "-8"
if __name__ == "__main__":
    logging.disable(logging.CRITICAL)

import cv2
from core.pipeline import Pipeline
from core.camera_level import Level
from math import degrees, radians
from core.crossing_tracker import sample_torsos
from core.gluard36.workout import LABELS
import capture313 as capture
import monitor313 as monitor
from session_faces import AsyncFaces, LocalFaces, ReturnCheck
from admission import Evidence
import pose
from rtsp_camera import LAN


class Detector:
    def read(self, model, frame, t):
        if not hasattr(self,"ready"):
            model.recovery.reset()
            self.ready = True
        if hasattr(model, "level"):
            model.level.observe(frame)
            if model.level.angle is None and model.level.trials < 10:
                return []  # establish a fixed reference before the first track
        rows = sample_torsos(model.estimate(frame, refine=True), frame)
        return rows


class TestTracks:
    def __init__(self, pipeline):
        self.p = pipeline
        self.p.binder = None
        self.p._session_start = 0
        self.results = {}
        self.check = ReturnCheck()
        self.archived = {}
        self.joined = {}
        self.reunions = 0
        self.names = {}
        self.evidence = {}
        self.manual_roll = None
        self.applied_roll = None
        self.requests = SimpleQueue()
        self.reconnected = {}
        self.notice = (0., "")

    def key(self,tid):
        return self.names.get(self.check.links.get(tid,tid))

    def reconnect(self, tid, old, active, t, method):
        # Commit only on the worker, just before the new frame is analyzed.
        state = self.p._analyzers.get(tid)
        if (state is None or old not in self.archived or state.workout.meter.locked
                or not self.check.eligible(tid,old,active)):
            return False
        source, target = self.names.get(tid), self.key(old)
        counts,seconds,elapsed,extra,extra_s = self.archived[old]
        w = state.workout
        w.counts.update(counts)
        for key, secs in seconds.items():
            w.meter.seconds[key] += secs
        w.flow.extra += extra
        w.flow.extra_s += extra_s
        if not w.last_event:
            w.last_event = self.results[target].get("recent")
        state.previous_elapsed = elapsed
        self.check.commit(tid,old,t)
        if source:
            self.results.pop(source,None)
            self.archived.pop(tid,None)
            self.joined[source] = target
        self.reconnected[target] = method
        self.reunions += 1
        self.notice = (t+3, f"{method}接回 {target}，已保留次数和热量")
        return True

    def process(self, t, rows, paused, live, reset_view=False, frame=None):
        # A confirmed handoff seals the previous ledger. The tracker must
        # not reuse its ID for a new analyzer or an old weight in the panel.
        if reset_view:
            self.p.tracker.reset()
        else:
            sealed = {tid for tid, s in self.p._analyzers.items() if s.workout.meter.locked}
            if sealed:
                self.p.tracker.tracks = [tr for tr in self.p.tracker.tracks if tr.id not in sealed]
        tracks = self.p.tracker.update(rows, ts=t)
        by_id = {tr["track_id"]: tr for tr in tracks}
        conflict = any(tr["ambiguous"] for tr in tracks)
        if paused:
            for tr in tracks:
                tr["ambiguous"] = True
        active = {tr["track_id"] for tr in tracks}
        # Local face checks must not use a discarded fragment as a target.
        for tid in self.evidence.keys() - active:
            self.evidence.pop(tid)
            self.check.votes.pop(tid, None)
            if tid not in self.names:
                self.check.samples.pop(tid, None)
        self.check.observe(tracks,t,paused)
        safe = {q["track_id"] for q in tracks if not paused and q["confirmed"]
                and q["identity_safe"] and not q["age"] and not q["ambiguous"]}
        try:
            tid,old,when = self.requests.get_nowait()
        except Empty:
            pass
        else:
            if not (tid in safe and 0 <= t-when <= 2. and
                    self.reconnect(tid,old,active,t,"手动")):
                self.notice = (t+3, "画面或编号已变化，请重新核对")
        faces = getattr(self.p.pose_estimator,"faces",None)
        if paused and isinstance(faces,AsyncFaces):
            faces.invalidate()
        vectors = faces.sample(frame,tracks,self.check,t) if (
            frame is not None and faces and not paused) else {}
        for tid in sorted(safe):
            vec = vectors.get(tid)
            if vec is None:
                vec = next((r.get("_local_vector") for r in rows
                            if r["keypoints"] is by_id[tid]["keypoints"]), None)
            sampled_at=faces.captured.get(tid,t) if isinstance(faces,AsyncFaces) else t
            old = self.check.offer(tid,vec,active,sampled_at,self.archived)
            if old is not None:
                self.reconnect(tid,old,active,t,"人脸复核")
        level = getattr(self.p.pose_estimator, "level", None)
        manual = self.manual_roll
        roll = manual if manual is not None else (level.angle if level is not None else None)
        if roll is not None:
            update = roll != self.applied_roll
            if update and self.p._analyzers:
                self.notice=(t+1.6, "校正角度已更新，保留已完成的动作")
            for tr in tracks:
                tr["camera_roll"] = roll
                if update and tr["track_id"] in self.p._analyzers:
                    tr["ambiguous"] = True
            self.applied_roll = roll
        packet = self.p.analyze_tracked(tracks, t)
        boxes, changed, diagnostics = {}, {}, {}
        pending = 0
        checking = 0
        for tid, state in self.p._analyzers.items():
            if state.last == t and tid in by_id:
                ev = self.evidence.setdefault(tid, Evidence(t))
                ready = ev.observe(by_id[tid], state.reading, t)
                key = self.key(tid)
                # Normally the match completes before the admission gate.
                # While waiting, never hide a committed repetition or energy.
                vote = self.check.votes.get(tid)
                if (not key and vote and t-vote[1] < 1.1 and not by_id[tid]["age"]
                        and not any(state.reading["counts"].values())
                        and not state.reading["energy"]["covered_s"]):
                    checking += 1
                    ready = False
                if not key and ready:
                    key = self.names[tid] = f"P{len(self.names)+1:02}"
                diagnostics[tid] = ev.diagnostic(tid, key, t, state.reading)
                if not key:
                    pending += int(not by_id[tid]["age"] and not by_id[tid]["ambiguous"])
                    continue
                r = dict(state.reading, pid=key)
                if r.get("swinging") and not r.get("event"):
                    r["label"]="连续摆臂"
                self.archived[self.check.links.get(tid,tid)] = state.snapshot()
                self.results[key] = changed[key] = r
        for person in packet["persons"]:
            key = self.key(person["track_id"])
            if key in changed:
                x, y, w, h = person["bbox"]
                boxes[key] = (x, y, x+w, y+h)
        options = {}
        for tid in safe:
            pid = self.key(tid)
            if pid in boxes and tid not in self.check.links:
                choices = {self.key(old): (tid,old,t) for old in self.archived
                           if self.check.eligible(tid,old,active)}
                if choices:
                    options[pid] = choices
        return dict(people=self.results.copy(), boxes=boxes, updates=changed,
                    options=options, checking=checking, reconnected=self.reconnected.copy(),
                    notice=self.notice[1] if self.notice[0]>t else "",
                    face_ready={self.key(i) for i,bank in self.check.samples.items()
                                if len(bank)>=2 and self.key(i)},
                    face_error=bool(faces and getattr(faces,"failures",0)>=3),
                    pending_tracks=pending, diagnostics=diagnostics,
                    uncertain=conflict, group_time=t, joined=self.joined.copy(),
                    profile=getattr(self.p.pose_estimator,"profile","") +
                    (f" · {'手动' if manual is not None else '自动'}校正 {degrees(roll):.1f}°" if roll is not None else
                     (" · 校准中" if level else "")),
                    faces=bool(getattr(self.p.pose_estimator,"faces",None)))


class Live(capture.Stream):
    def run(self):
        if self.source is None:
            return super().run()
        load, local, infer = capture.load, pose.LocalPose, pose.infer
        try:
            from config import settings
            gpu = "--gpu" in sys.argv
            settings.ORT_PROVIDERS = (["DmlExecutionProvider","CPUExecutionProvider"]
                                      if gpu else ["CPUExecutionProvider"])
            name = "yolo11m-pose-960x544.onnx" if gpu else "yolo11n-pose.onnx"
            settings.YOLO_POSE_MODEL = str(APP / "models_data" / name)
            settings.YOLO_IMG_SIZE = 960 if gpu else 640
            pipeline = Pipeline()
            if pipeline.pose_estimator is None:
                raise RuntimeError("model")
            if gpu and pipeline.pose_estimator.backend != "DmlExecutionProvider":
                self.error = "未成功启用本机显卡，请检查 DirectML 运行环境"
                self.done.set()
                return
            try:
                pipeline.pose_estimator.faces=AsyncFaces() if self.source in capture.CAMERAS else LocalFaces()
            except Exception:
                pipeline.pose_estimator.faces=None
            if self.source == LAN:
                pipeline.pose_estimator.level = Level()
            self.group = TestTracks(pipeline)
            capture.load = lambda: pipeline.pose_estimator
            pose.LocalPose = Detector
            offline = Detector()
            pose.infer = lambda model, frame: offline.read(model, frame, self.n/15)
            super().run()
        except Exception as e:
            self.error = "3.13 启动失败 · " + type(e).__name__
            self.done.set()
        finally:
            capture.load, pose.LocalPose, pose.infer = load, local, infer
            if isinstance(self.group,TestTracks):
                faces=getattr(self.group.p.pose_estimator,"faces",None)
                if isinstance(faces,AsyncFaces): faces.close()
                self.group.check = ReturnCheck()
            self._password = None


class Panel(monitor.App):
    def start(self, kind):
        if self.active:
            return
        if kind in ("camera", "file"):
            self.multi.set(True)
            self.mode.set("自动识别")
            self.mode_changed()
        super().start(kind)
        self._password = None
        self.caption()

    def adjust_roll(self, delta):
        group = getattr(self.active, "group", None)
        if not isinstance(group,TestTracks):
            return
        if delta is None:
            group.manual_roll=None
        else:
            current=group.manual_roll if group.manual_roll is not None else group.applied_roll or 0.
            group.manual_roll=radians(max(-21,min(21,round(degrees(current))+delta)))

    def caption(self):
        self.root.title("Gluard V2 3.13  |  " + ("YOLO11m  ·  本机 GPU  ·  " if "--gpu" in sys.argv else "") + "多人运动测试")

    def poll(self):
        super().poll()
        if not getattr(self,"closing",False) and self.root.title().startswith("Gluard  |"):
            self.caption()


def build():
    cv2.setNumThreads(2)
    monitor.Stream = Live
    monitor.LABELS.update(LABELS)
    monitor.native_display()
    root = tk.Tk()
    gui = Panel(root)
    for caption,change in (("自动校正",None),("倾角 +1°",1),("−1°",-1)):
        button=monitor.btn(gui.toolbar,caption,lambda d=change:gui.adjust_roll(d))
        button.configure(pady=4,padx=4,font=(monitor.FONT,-monitor.px(12),"bold"))
        button.pack(side="right",padx=2)
    gui.multi.set(True)
    gui.index.set(capture.PC if "--pc" in sys.argv else LAN)
    gui.mode_changed()
    gui.folder = OUT / "Gluard-V2-3.13-现场测试记录"

    gui.caption()
    root.state("zoomed")
    return gui


if __name__ == "__main__":
    panel = build()
    if "--rtsp" in sys.argv or "--pc" in sys.argv:
        panel.root.after(150,lambda:panel.start("camera"))
    panel.root.mainloop()
