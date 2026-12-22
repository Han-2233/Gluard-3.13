"""V2 track in, 3.9 motion and active energy out. No detector or tracker here."""

from dataclasses import dataclass
from math import isfinite
from core.motion_analyzer import MotionAnalyzer
from .phone_pose import PhonePose
from .workout import Workout
from .motion39 import Flow
from .engine import MAX_GAP


def profile(binding):
    uid = binding.get("user_id")
    gid = None if uid is not None else binding.get("guest_id")
    kg = binding.get("weight_kg")
    if (
        uid is None
        or type(kg) not in (float, int)
        or not isfinite(kg)
        or not 0 < kg <= 500
    ):
        kg = None
    return uid, gid, kg


@dataclass
class Entry:
    start: float
    end: float
    seconds: float = 0.0
    kcal: float = 0.0
    reps: int = 0
    intensity: float = 0.0


class TrackMotion:
    def __init__(self, binding, window, threshold):
        self.owner = profile(binding)
        self.features = MotionAnalyzer(window, threshold)
        self.pose = PhonePose()
        self.workout = Workout(self.owner[2])
        self.workout.flow = Flow()
        self.last = None

    def snapshot(self):
        w = self.workout
        e = self.reading["energy"]
        return (dict(w.counts), dict(w.meter.seconds), e["elapsed_s"],
                e.get("extra_per_kg",0.), e.get("extra_s",0.))

    def restore(self, saved):
        counts, seconds, elapsed, extra, extra_s = saved
        w = self.workout
        w.counts.update(counts)
        w.meter.seconds.update(seconds)
        w.flow.extra, w.flow.extra_s = extra, extra_s
        self.previous_elapsed = elapsed

    def get_angle_series(self):
        return self.features.get_angle_series()

    def step(self, p, ts, fresh, entries):
        # V2 uses xywh and can output predictions with previous keypoints.
        # A hole must reach the same empty-frame branch as the camera build.
        uid, gid, kg = self.owner
        tid = p["track_id"]
        if self.last is not None and ts <= self.last:
            return None, 0.0
        if self.last is not None and ts - self.last > MAX_GAP:
            self.features.reset()
        self.last = ts
        keys = p.get("keypoints", [])
        valid = fresh and len(keys) == 17
        if valid:
            x, y, w, h = p["bbox"]
            rows = [
                dict(
                    track_id=tid,
                    keypoints=keys,
                    bbox=(x, y, x + w, y + h),
                    confidence=p["conf"],
                    fresh=True,
                    identity_safe=p.get("identity_safe", False),
                )
            ]
            stats = self.features.analyze(keys, ts, features_only=True)
            intensity = stats["intensity_score"]
        else:
            rows = []
            intensity = 0.0
            self.features.reset()

        # A close crossing is a hard boundary for unfinished repetitions.
        # Keep already confirmed counts, meter and identity on this track.
        if p.get("ambiguous"):
            self.pose = PhonePose()
            self.workout.flow.reset()
            result = self.workout.push(ts, [], paused=True)
        else:
            # Apply a verified fixed-camera angle at a track boundary.
            # Do not change the ruler in the middle of a repetition.
            roll = p.get("camera_roll")
            if self.pose.last is None and isinstance(roll,(int,float)) and abs(roll) <= .37:
                self.pose.roll = roll
            result = self.workout.push(ts, self.pose.feed(ts, rows))
        result["energy"]["elapsed_s"] += getattr(self, "previous_elapsed", 0.)
        result["energy"]["uncredited_s"] = max(0., result["energy"]["elapsed_s"] - result["energy"]["covered_s"])
        self.reading = result  # latest numeric result for the local test panel
        e = result["energy"]
        act = e["credited_action"] or result.get("event")
        delta = 0.0
        if act:
            seconds = e["delta_s"]
            end = result.get("cycle_end", ts)
            start = result.get("cycle_start") if result["event"] else None
            if start is None:
                start = end - seconds
            k = (tid, uid, gid, act)
            item = entries.setdefault(k, Entry(start, end))
            item.start = min(item.start, start)
            item.end = max(item.end, end)
            item.seconds += seconds
            item.reps += int(result["event"] == act)
            item.intensity = max(item.intensity, intensity)
            delta = seconds * ((e["credited_met"] or 1) - 1) * (kg or 0) / 3600
            item.kcal += delta

        if not valid:
            return None, delta
        shown = result["shown"]
        name = shown if shown in self.workout.meter.refs else "other"
        # Score is pose evidence, not a calibrated action probability.
        evidence = sum(q.get("vis", 0) >= 0.5 for q in keys[5:]) / 12
        motion = dict(
            exercise_type=name,
            rep_count=result["counts"].get(name, 0),
            intensity_score=intensity,
            confidence=round(evidence, 3) if name != "other" else 0.0,
            confidence_basis="visible_body_joints",
            label=result["label"],
            phase=result["phase"],
            state=shown,
            event=result["event"],
            counts=result["counts"],
            total_reps=sum(result["counts"].values()),
            upper=result.get("upper"),
            met=result["met"],
            covered_s=round(e["covered_s"], 4),
            active_kcal_per_kg=round(e["active_kcal_per_kg"], 8),
            extra_kcal_per_kg=round(e.get("extra_per_kg",0.),8),
            extra_kcal=round(e.get("extra_per_kg",0.)*kg,6) if kg else None,
            extra_seconds=round(e.get("extra_s",0.),4),
            swinging=bool(result.get("swinging")),
            pending_kcal=round(e["pending_kcal_per_kg"] * kg, 6) if kg else None,
            weight_basis="member_profile" if kg else "missing",
            algorithm="Gluard-V2 3.13",
        )
        return dict(
            track_id=tid,
            bbox=p["bbox"],
            conf=round(p["conf"], 3),
            keypoints=keys,
            motion=motion,
            calories=round(e["active_kcal"] or 0.0, 6),
            recognized=uid is not None,
            user_id=uid,
            guest_id=gid,
            name=None,
        ), delta
