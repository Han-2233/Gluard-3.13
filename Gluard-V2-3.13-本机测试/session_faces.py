"""Ephemeral face checks for the local preview. No network, gallery or image files."""
import cv2
import numpy as np
from pathlib import Path
import onnxruntime as ort
from math import dist

REF = np.float32([[38.2946,51.6963],[73.5318,51.5014],[56.0252,71.7366],
                  [41.5493,92.3655],[70.7299,92.2041]])


class LocalFaces:
    def __init__(self):
        opts=ort.SessionOptions()
        opts.log_severity_level=3  # SCRFD uses dynamic input resolution
        opts.intra_op_num_threads=2
        opts.add_session_config_entry("session.intra_op.allow_spinning","0")
        root=Path("models_data/insightface/models/buffalo_l")
        def load(name):
            return ort.InferenceSession(str(root/name), sess_options=opts,
                                        providers=["CPUExecutionProvider"])
        self.det=load("det_10g.onnx")
        self.rec=load("w600k_r50.onnx")
        self.clock={}
        self.failures=0

    def extract(self, frame, row):
        crop=self.prepare(frame,row)
        if crop is not None:
            return self.encode(crop)

    def prepare(self,frame,row):
        keys=row["keypoints"]
        if min(keys[i]["vis"] for i in (0,1,2)) < .65:
            return
        nose, a, b = [(k["pixel_x"],k["pixel_y"]) for k in keys[:3]]
        eyes=dist(a,b)
        if eyes<12 or abs(nose[0]-(a[0]+b[0])/2) > .65*eyes:
            return
        h,w=frame.shape[:2]
        r=round(eyes*3.4)
        x,y=nose
        if x-r*.55<0 or y-r*.55<0 or x+r*.55>=w or y+r*.55>=h:
            return
        return cv2.getRectSubPix(frame,(2*r,2*r),(float(x),float(y)))

    def encode(self,crop):
        r=crop.shape[0]//2
        inp=cv2.dnn.blobFromImage(crop,1/128.,(320,320),(127.5,)*3,swapRB=True)
        preds=self.det.run(None,{self.det.get_inputs()[0].name:inp})
        best=.62
        pts=None
        for level,stride in enumerate((8,16,32)):
            score=preds[level].reshape(-1)
            for idx in np.flatnonzero(score>best):
                iy,ix=divmod(int(idx)//2,320//stride)
                kp=(preds[6+level].reshape(-1,5,2)[idx]+(ix,iy))*stride
                if (score[idx]>best and dist(kp[2],(160,160))<54
                        and dist(kp[0],kp[1])>25):
                    pts=np.float32(kp*(r/160))
                    best=score[idx]
        if pts is None:
            return
        M,_=cv2.estimateAffinePartial2D(pts,REF,method=cv2.LMEDS)
        if M is None or np.linalg.norm(pts@M[:,:2].T+M[:,2]-REF,axis=1).mean()>5:
            return
        face=cv2.warpAffine(crop,M,(112,112))
        inp=cv2.dnn.blobFromImage(face,1/127.5,(112,112),(127.5,)*3,swapRB=True)
        vec=self.rec.run(None,{self.rec.get_inputs()[0].name:inp})[0].ravel()
        return vec/max(1e-9,np.linalg.norm(vec))

    def sample(self, frame, tracks, check, t):
        """Sample after association. Detection order can change on every frame."""
        live = {tr["track_id"] for tr in tracks}
        for tid in self.clock.keys() - live:
            self.clock.pop(tid)
        due = []
        for tr in tracks:
            tid = tr["track_id"]
            if (not tr["confirmed"] or not tr["identity_safe"] or tr["age"]
                    or tr["ambiguous"] or tid in check.links):
                continue
            # First two samples must come from separate instants. Later keep
            # the small in-memory gallery fresh at a lower duty cycle.
            when = self.clock.get(tid, -1.)
            if t >= when:
                due.append((when,tid,tr))
        if not due:
            return {}
        _,tid,tr = min(due, key=lambda row: row[:2])
        self.clock[tid] = t + .18
        try:
            vec = self.extract(frame,tr)
            self.failures = 0
        except Exception:
            # A bad crop must not switch off recognition for the entire session.
            self.failures += 1
            self.clock[tid] = t + min(3., .4*self.failures)
            return {}
        if vec is None or not np.isfinite(vec).all():
            return {}
        self.clock[tid] = t + (.33 if len(check.samples.get(tid,())) < 2
                                 or tid in check.votes else 1.1)
        return {tid:vec}


class AsyncFaces(LocalFaces):
    """One in-flight crop. Never queue frames or let a delayed result cross owners."""
    def __init__(self):
        super().__init__()
        from concurrent.futures import ThreadPoolExecutor
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix="local-face")
        self.job=None
        self.stale=False
        self.captured={}

    def close(self):
        self.invalidate()
        self.job=None
        self.pool.shutdown(wait=False,cancel_futures=True)

    def invalidate(self):
        self.stale=True
        self.captured.clear()

    def sample(self,frame,tracks,check,t):
        self.captured.clear()
        safe={q["track_id"]:q for q in tracks if q["confirmed"] and q["identity_safe"]
              and not q["age"] and not q["ambiguous"] and q["track_id"] not in check.links}
        valid={q["track_id"] for q in tracks}
        for i in self.clock.keys()-valid:
            self.clock.pop(i)
        if self.job is not None:
            tid,at,future=self.job
            if tid not in safe or not 0<=t-at<=2.5:
                self.stale=True
            if not future.done():return {}
            self.job=None
            try:
                vec=future.result()
                self.failures=0
            except Exception:
                self.failures+=1
                return {}
            if not self.stale and vec is not None and np.isfinite(vec).all():
                self.captured[tid]=at
                if len(check.samples.get(tid,()))>=1 and tid not in check.votes:
                    self.clock[tid]=t+1.1
                return {tid:vec}
        for tid in sorted(safe,key=lambda i:self.clock.get(i,-1)):
            if self.clock.get(tid,-1)>t:break
            self.clock[tid]=t+.20
            try:
                crop=self.prepare(frame,safe[tid])
                if crop is None:continue
                self.clock[tid]=t+.33
                self.stale=False
                self.job=(tid,t,self.pool.submit(self.encode,crop))
                break
            except Exception:
                self.failures+=1
        return {}


class ReturnCheck:
    """Only join disjoint appearances with a unique, repeated match."""
    def __init__(self):
        self.samples = {}
        self.votes = {}
        self.links = {}
        self.first = {}
        self.last = {}

    def observe(self, tracks, t, paused):
        for tr in tracks:
            tid = tr["track_id"]
            if tr["ambiguous"] or paused or not tr["identity_safe"]:
                self.votes.pop(tid, None)
            if not tr["age"]:
                self.first.setdefault(tid,t)
                self.last[self.links.get(tid,tid)] = t

    def eligible(self, tid, target, active):
        if (tid == target or tid in self.links or target in self.links
                or tid in self.links.values() or tid not in self.first):
            return False
        if target in {self.links.get(i,i) for i in active}:
            return False
        # Never combine tracks that have coexisted, even after one exits.
        return self.last.get(target,float("inf")) < self.first[tid]

    def offer(self, tid, vec, active, t, archived):
        if vec is None or tid in self.links:
            return
        scores = sorted(((max(float(q@vec) for q in bank), k)
                         for k, bank in self.samples.items()
                         if k != tid and len(bank) >= 2 and k in archived), reverse=True)
        self.samples.setdefault(tid,[]).append(vec)
        self.samples[tid] = self.samples[tid][-8:]
        if (not scores or scores[0][0] < .47
                or len(scores)>1 and scores[0][0]-scores[1][0] < .11
                or not self.eligible(tid,scores[0][1],active)):
            self.votes.pop(tid,None)
            return
        target = scores[0][1]
        vote = self.votes.get(tid)
        if not vote or vote[0] != target or t-vote[1] > 4:
            self.votes[tid] = (target,t)
        elif t-vote[1] >= .30:
            return target

    def commit(self, tid, target, t):
        self.links[tid] = target
        self.last[target] = t
        self.votes.pop(tid,None)
        self.samples.pop(tid,None)
