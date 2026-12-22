"""Single participant, local camera / exercise-only accounting."""

from collections import Counter
from .sequences313 import Sequences
from .gym import Gym, MACHINES, UNITS, AutoBike
from .squat_cycle import Squats
from math import hypot

from .daily import Daily, EXERCISES
from .fitness import More, EXTRA
from .training import Training, TRAINING
from .camera_cycles import CameraCycles
from .motion36 import MovingArms
from .energy import Meter
from .engine import MAX_GAP, NAMES, Session, angle, point

LABELS = {
    "arm_circle": "双臂绕环",
    **{k: v[0] for k, v in MACHINES.items()},
    **{k: v[0] for k, v in EXTRA.items()},
    **NAMES,
    **{k: v[0] for k, v in TRAINING.items()},
    "supine": "仰卧准备",
    **{k: v[0] for k, v in EXERCISES.items()},
    "arm_lift": "抬臂",
    "front_lift": "双臂前举",
    "upper_ready": "上肢就绪",
    "squat": "深蹲",
    "pushup": "俯卧撑",
    "jumping_jack": "开合跳",
    "walk": "走动",
    "curl": "抗阻弯举",
    "bounce": "跳绳",
    "air": "无绳跳绳样",
    "burpee": "波比跳",
    "plank": "平板支撑",
    "stand": "站立静止",
    "still": "静止",
    "floor_transition": "下蹲撑地",
    "paused": "已暂停",
}
MODES = {
    "自动识别": "auto",
    "无绳跳绳": "air",
    "有绳跳绳": "rope",
    "抗阻弯举": "curl",
    **{v[0]: k for k, v in MACHINES.items()},
}


def geometry(rows):
    if len(rows) != 1 or rows[0].get("fresh", True) is not True:
        return None
    p = [point(j) for j in rows[0].get("keypoints", [])]
    if (
        len(p) != 17
        or any(p[i] is None for i in (5, 6, 11, 12, 13, 14, 15, 16))
        or not (p[9] or p[10])
    ):
        return None

    def mid(i):
        return tuple((a + b) / 2 for a, b in zip(p[i], p[i + 1]))

    x, y = mid(11)
    sx, sy = mid(5)
    fx, fy = mid(15)
    wx, wy = mid(9) if p[9] and p[10] else p[9] or p[10]
    L = hypot(x - sx, y - sy)
    if L < 20:
        return None
    try:
        knees = min(angle(p[i], p[i + 2], p[i + 4]) for i in (11, 12))
        line = angle((sx, sy), (x, y), (fx, fy))
    except ValueError:
        return None
    high = (y - sy) > 0.70 * L and knees > 145 and fy - y > 0.70 * L
    tuck = (
        abs(wy - fy) < 0.54 * L
        and fy - y < 1.1 * L
        and knees < 134
        and y - sy > 0.05 * L
    )
    floor = (
        abs(y - sy) < 0.57 * L
        and abs(sx - fx) > 1.5 * L
        and wy > sy + 0.18 * L
        and abs(wx - sx) < 1.1 * L
    )
    straight = (
        floor
        and line > 150
        and knees > 135
        and p[9] is not None
        and p[10] is not None
        and min(p[9][1], p[10][1]) - sy > 0.35 * L
    )
    return dict(
        high=high,
        tuck=tuck,
        floor=floor,
        straight=straight,
        span=abs(p[15][0] - p[16][0]),
        hips=y,
        fx=fx,
        fy=fy,
        L=L,
        sx=sx,
        sy=sy,
        arms=bool(p[9] and p[10]) and max(p[9][1], p[10][1]) < sy - 0.08 * L,
        hands_low=bool(p[9] and p[10]) and min(p[9][1], p[10][1]) > sy + 0.26 * L,
        narrow=abs(p[15][0] - p[16][0]) < 0.71 * L,
    )


class Combination:
    """Standing -> tuck -> plank -> tuck -> arms up in air -> landing."""

    def __init__(self):
        self.base = None
        self.phase = 0
        self.start = None
        self.since = None

    def feed(self, t, g):
        if g is None:
            self.__init__()
            return None
        if self.phase and (
            t - self.start > 9 or t - self.since > (4.8 if self.phase == 2 else 3.2)
        ):
            self.__init__()

        def advance(phase):
            self.phase = phase
            self.since = t

        if not self.phase:
            if g["high"] and g["fy"] - g["hips"] > 1.06 * g["L"]:
                if (
                    not self.base
                    or t - self.base[0] > 0.8
                    or abs(g["hips"] - self.base[1]["hips"]) < 0.09 * self.base[1]["L"]
                ):
                    self.base = (t, g)
            if self.base and t - self.base[0] < 2 and g["tuck"]:
                self.start = self.base[0]
                advance(1)
            return None
        if self.phase == 1:
            if g["high"]:
                self.__init__()
                return None
            if g["floor"]:
                advance(2)
        elif self.phase == 2:
            if g["tuck"]:
                advance(3)
            elif g["high"]:
                self.__init__()
                return None
        elif self.phase == 3:
            b = self.base[1]
            if (
                g["high"]
                and g["arms"]
                and b["fy"] - g["fy"] > 0.045 * b["L"]
                and b["hips"] - g["hips"] > 0.055 * b["L"]
            ):
                self.apex = g["fy"]
                advance(4)
        elif self.phase == 4:
            b = self.base[1]
            self.apex = min(self.apex, g["fy"])
            if (
                g["high"]
                and g["fy"] - self.apex > 0.035 * b["L"]
                and abs(b["fy"] - g["fy"]) < 0.11 * b["L"]
                and abs(b["hips"] - g["hips"]) < 0.22 * b["L"]
                and t - self.since > 0.05
            ):
                start = self.start
                self.__init__()
                return ("burpee", start) if t - start >= 0.9 else None
        return ("floor_transition", None) if self.phase >= 2 else None


# A more specific completion may refine an existing event, but an unrelated
# recognizer cannot erase it, or replace it with a preparation/idle label.
REFINES = {
    "pushup": {"knee_push"},
    "march": {"cross", "side_knee"},
    "knee": {"cross", "side_knee"},
    "lunge": {"side_lunge"},
    "lateral": {"step_jack"},
    "leg_side": {"step_jack"},
    "overhead": {"step_jack"},
}


def accept(current, candidate):
    if not candidate:
        return False
    old, new = current.get("event"), candidate.get("event")
    if old and new != old and new not in REFINES.get(old, ()):
        return False
    if "cycle_start" in candidate:
        current.pop("cycle_end", None)
    current.update(candidate)
    return True


class Workout:
    def __init__(self, kg=None, mode="auto", vigorous=False):
        if mode not in MODES.values() and mode != "squat":
            raise ValueError("mode")
        self.mode = mode
        self.meter = Meter(
            kg,
            vigorous_jacks=vigorous,
            confirmed_rope=mode == "rope",
            curl_training=mode == "curl",
        )
        self.meter.refs.pop("stand")
        self.meter.seconds.pop("stand")
        self.meter.refs.update(
            air=("02022", 3.8), burpee=("02020", 7.5), plank=("02024", 2.8)
        )
        self.meter.seconds.update(air=0.0, burpee=0.0, plank=0.0)
        self.meter.continuous = {"walk", "plank"}
        self.meter.limits = dict(self.meter.limits, air=1.1, burpee=9.0)
        if mode == "auto":
            for key in ("arm_lift", "front_lift", "arm_circle"):
                self.meter.refs[key] = ("02101", 2.3)
                self.meter.seconds[key] = 0.0
                self.meter.limits[key] = 6.0

            _, code, met, limit, _ = MACHINES["bike"]
            self.meter.refs["bike"] = (code, met)
            self.meter.seconds["bike"] = 0.0
            self.meter.limits["bike"] = limit
            for key, (_, code, met, limit, _) in {
                **EXERCISES,
                **TRAINING,
                **EXTRA,
            }.items():
                self.meter.refs[key] = (code, met)
                self.meter.seconds[key] = 0.0
                self.meter.limits[key] = limit
        if mode in MACHINES:
            _, code, met, limit, _ = MACHINES[mode]
            self.meter.refs = {mode: (code, met)}
            self.meter.seconds = {mode: 0.0}
            self.meter.limits = {mode: limit}
            self.meter.continuous = set()
        self.counts = Counter()
        self.last = None
        self.last_event = None
        self.anchor = self.displaced = None
        self.track_id = None
        self.last_rep = {}
        self.reset()

    def reset(self):
        self.sequences = Sequences() if self.mode == 'auto' else None
        self.auto_bike = AutoBike() if self.mode == "auto" else None
        self.gym = Gym(self.mode) if self.mode in MACHINES else None
        self.core = Session(self.mode if self.mode in ("rope", "curl") else "auto")
        self.jumps = Session("rope")
        self.jumps.max_bounce_gap = 0.205
        self.core.max_bounce_gap = 0.205
        self.squats = Squats(self.mode == "squat")
        self.daily = Daily()
        self.training = Training()
        self.more = More()
        self.combo = Combination()
        self.camera_cycles = CameraCycles()
        self.moving_arms = MovingArms()
        self.hold = None
        self.prev_air = None
        self.display = None

    def pending_seconds(self, t, r):
        # A preview is reversible. Never put an unconfirmed interval into Meter.
        a = r["action"]
        if r.get("event") or r["quality"] == "paused" or self.meter.locked:
            return 0.0
        start = None
        if a in ("situp", "pushup") and r.get("cycle_start") is not None:
            start = r["cycle_start"]
        elif a in MACHINES:
            start = r.get("cycle_start")
        elif a in ("squat", "sumo") and self.squats.start is not None:
            start = self.squats.start
        elif a in EXTRA:
            if a == "side_knee":
                start = self.daily.steps.start
            elif a == "sumo" and self.core.squat:
                start = self.core.squat[0].t
            else:
                start = self.more.start
        elif a in TRAINING:
            if a == "cross":
                start = self.daily.steps.start
            elif a == "knee_push":
                if self.core.arms.base and self.core.arms.bottom:
                    start = self.core.arms.base[0]
            elif self.training.b:
                start = self.training.b.t
        elif a in EXERCISES:
            if a in ("march", "knee"):
                start = self.daily.steps.start
            else:
                b = (
                    self.daily.stand.base
                    if a in ("leg_side", "bend", "lunge", "heel")
                    else self.daily.arms.base
                )
                if b is not None:
                    start = b.t
        elif a == "squat" and self.core.squat and self.core.squat[1] is not None:
            start = self.core.squat[0].t
        elif a == "jumping_jack" and self.core.jack and self.core.jack[1] is not None:
            start = self.core.jack[0].t
        elif a in ("pushup", "curl") and self.core.arms.base and self.core.arms.bottom:
            start = self.core.arms.base[0]
        elif a == "bounce" and self.core.jump and self.core.jump[1] is not None:
            start = self.core.jump[0].t
        elif a == "floor_transition":
            start = self.combo.start
        if start is None or t - start > self.meter.limits.get(
            "burpee" if a == "floor_transition" else a, 0
        ):
            return 0.0
        return max(0.0, t - max(start, self.meter.through))

    def continuity(self, t, rows, paused):
        """Check the detector box, independent of which pose is currently active."""
        if paused:
            self.anchor = self.displaced = None
            return
        if len(rows) != 1 or rows[0].get("fresh", True) is not True:
            self.displaced = None
            return
        row = rows[0]
        tid = row.get("track_id")
        if tid is not None:
            old, self.track_id = self.track_id, tid
            if old is not None and tid != old:
                return "handoff"
        box = row.get("bbox")
        if not box:
            return
        if self.anchor and t - self.anchor[0] < 1.25:
            a, b, c, d = self.anchor[1]
            x, y, u, v = box
            if min(c, u) < max(a, x) or min(d, v) < max(b, y):
                since, hits = self.displaced or (t, 0)
                self.displaced = (since, hits + 1)
                # Never assign a single outlying detection to another person.
                if t - since >= 0.42 and hits >= 3:
                    return "handoff"
                return "reacquire"
        self.anchor = (t, box)
        self.displaced = None

    def push(self, t, rows, paused=False):
        if self.last is not None and t - self.last > MAX_GAP:
            self.reset()
        self.last = t
        issue = self.continuity(t, rows, paused)
        if issue:
            self.reset()
            return self.finish(
                t,
                rows,
                dict(
                    action=issue,
                    quality="paused",
                    event=None,
                    phase="",
                    detail="",
                    features={},
                ),
            )
        if paused:
            self.reset()
            r = dict(
                action="paused",
                quality="paused",
                event=None,
                phase="",
                detail="继续后重新判断",
                features={},
            )
        elif self.gym:
            r = self.gym.feed(t, rows)
        else:
            r = self.core.push(t, rows)
            if r["action"] in ("reacquire", "handoff"):
                prior = self.camera_cycles
                prior_squat = self.squats
                self.reset()
                # Box continuity passed. Preserve only anchored posture evidence.
                if r["action"] == "reacquire" and rows[0].get("bbox"):
                    self.camera_cycles.seat = prior.seat
                    self.camera_cycles.support = prior.support
                    if (
                        prior_squat.bottom is not None
                        and prior_squat.last is not None
                        and t - prior_squat.last <= 0.25
                        and prior_squat.unstable is None
                    ):
                        # Same box, abrupt change in shoulder-to-hip length.
                        # Never use this frame as a return to standing.
                        prior_squat.home_hits = 0
                        prior_squat.recovered = True
                        self.squats = prior_squat
                return self.finish(t, rows, r)
            if self.mode in ("auto", "air") and r["action"] != "handoff":
                g = geometry(rows)
                if self.mode == "auto":
                    combo = self.combo.feed(t, g)
                    if combo:
                        self.core.arms.reset()
                        r.pop("cycle_end", None)
                        a, start = combo
                        r.update(
                            action=a,
                            event="burpee" if start is not None else None,
                            cycle_start=start,
                            quality="full",
                            phase="完成"
                            if start is not None
                            else {
                                2: "水平支撑已确认，等待收腿",
                                3: "已收腿，等待举手起跳",
                                4: "起跳已确认，等待落地",
                            }.get(self.combo.phase, "等待支撑"),
                        )
                        if start is not None:
                            self.core = Session()
                    if not combo and g and g["straight"] and r["action"] == "support":
                        if (
                            not self.hold
                            or abs(g["span"] - self.hold[3]) > 0.115 * g["L"]
                            or abs(g["sy"] - self.hold[1]) > 0.10 * g["L"]
                            or abs(g["hips"] - self.hold[2]) > 0.11 * g["L"]
                        ):
                            self.hold = (t, g["sy"], g["hips"], g["span"])
                        if t - self.hold[0] >= 1.5:
                            r.update(action="plank", phase="稳定支撑", quality="full")
                    else:
                        self.hold = None
                if self.mode == "air":
                    r.update(
                        action="warmup" if g else "occluded",
                        phase="等待连续弹跳",
                        event=None,
                        detail="",
                    )
                if (
                    g
                    and g["narrow"]
                    and g["hands_low"]
                    and not g["floor"]
                    and self.combo.phase < 2
                ):
                    jump = self.jumps.push(t, rows)
                    if jump["event"] == "bounce":
                        if self.mode == "air" or (
                            self.prev_air is not None
                            and 0.18 <= t - self.prev_air <= 1.0
                        ):
                            r.update(
                                action="air",
                                event="air",
                                cycle_start=jump["cycle_start"],
                                quality="full",
                                phase="双脚落地",
                            )
                        self.prev_air = t
                    if self.mode == "air" and jump["action"] == "low_rate":
                        r.update(action="low_rate", quality="paused")
                else:
                    self.jumps = Session("rope")
                    self.jumps.max_bounce_gap = 0.205
                    self.prev_air = None
        squat = None
        if self.mode in ("auto", "squat") and not paused:
            if (
                (r["event"] and r["event"] != "squat" and self.mode == "auto")
                or r["action"]
                in (
                    "handoff",
                    "gap",
                    "stale",
                    "multiple",
                    "empty",
                    "floor_transition",
                    "burpee",
                    "air",
                    "jumping_jack",
                )
                and (self.mode == "auto" or r["action"] != "jumping_jack")
            ):
                self.squats.clear()
            else:
                squat = self.squats.feed(t, rows)
            if squat:
                r.pop("cycle_end", None)
                r.update(squat)
                self.daily = Daily()
                self.training = Training()
                self.more = More()
                if squat.get("event") or self.squats.bottom is not None:
                    self.core.jack = None
                self.core.squat = self.core.finished = None
                self.core.arms.reset()
            elif self.mode == "squat" and r["action"] not in (
                "empty",
                "multiple",
                "paused",
                "stale",
                "handoff",
                "gap",
            ):
                r.update(
                    action="stand" if self.squats.base else "warmup",
                    quality="full" if self.squats.base else "paused",
                    event=None,
                    phase=self.squats.notice,
                )
            elif r["action"] == "squat":
                r.update(action="move", event=None, phase="")
        if self.mode == "auto" and not paused and not squat:
            extra = self.daily.feed(t, rows, r)
            if accept(r, extra):
                if extra["action"] in {"knee", "march", "lunge", "leg_side", "heel"}:
                    self.core.squat = None
                    self.core.jack = None
                    self.core.finished = None
                if extra["event"]:
                    self.core.squat = None
                    self.core.jack = None
            proposal = r.copy()
            more = self.training.feed(t, rows, proposal)
            if proposal != r:
                accept(r, proposal)
            if accept(r, more):
                if more["action"] != "supine":
                    self.daily = Daily()
                    self.hold = None
                    self.core.squat = self.core.jack = self.core.finished = None
                    self.core.arms.reset()
                    if more["event"]:
                        self.core.q.clear()
            match = self.more.feed(t, rows, r)
            if accept(r, match):
                if match["event"] and match["action"] not in (
                    "side_knee",
                    "sumo",
                    "move",
                ):
                    self.daily = Daily()
                    self.training = Training()
                    self.core.squat = self.core.jack = self.core.finished = None
                    self.core.arms.reset()
        if self.auto_bike and not paused:
            cycling = self.auto_bike.feed(t, rows, r)
            if accept(r, cycling):
                if r["event"]:
                    self.daily = Daily()
                    self.training = Training()
                    self.more = More()
                    self.core.squat = self.core.jack = self.core.finished = None
                    self.core.arms.reset()
        if self.mode == "auto" and not paused:
            candidate = self.camera_cycles.feed(t, rows, r)
            if accept(r, candidate):
                self.training = Training()
                self.daily = Daily()
                self.more = More()
                self.squats.clear()
                self.hold = None
                self.core.squat = self.core.jack = None
                if candidate["action"] in ("situp", "pushup"):
                    self.core.arms.reset()
        if self.mode == "auto" and not paused:
            upper = self.moving_arms.feed(t, rows, r)
            peak = self.moving_arms.peak
            if upper:
                kind, start = upper
                r["walking"] = r["action"] == "walk"
                r.pop("cycle_end", None)
                r.update(
                    action=kind,
                    event=kind,
                    quality="upper",
                    cycle_start=start,
                    phase="抬臂完成",
                    camera_cycle=True,
                    detail="",
                )
                self.daily = Daily()
            elif peak and self.moving_arms.moving and not r["event"]:
                r["upper"] = LABELS[peak[0]]
        if r["event"] and r["event"] not in ("squat", "sumo"):
            self.squats.clear()
        if squat or self.mode == "squat" and not paused:
            r["squat_phase"] = r.get("phase", "") or r["action"]
            if squat and not r["event"]:
                r["phase"] = "正在起身" if "起身" in r["phase"] else "下蹲中"
            if self.squats.base and not r["event"]:
                r["squat_depth"] = self.squats.pct
        return self.finish(t, rows, r)

    def finish(self, t, rows, r):
        if r["action"] == "reacquire":
            r.update(phase="姿势变化，自动重新定位，无需点击", event=None)
        if getattr(self, "flow", None):
            self.flow.measure(t, rows, r)
        if self.sequences:
            self.sequences.feed(t,rows,r)
        # Only a confirmed, fresh, non-duplicate completion is a repetition.
        # Billing duration is checked separately by Meter.
        ev = r.get("event")
        start = r.get("cycle_start")
        if ev and (
            r["quality"] == "paused"
            or ev != r["action"]
            or self.meter.locked
            or (start is not None and start <= self.last_rep.get(ev, float("-inf")))
        ):
            ev = r["event"] = None
        e = self.meter.push(t, r)
        if ev and start is not None:
            self.last_rep[ev] = start
        if ev and not e["delta_s"]:
            r["phase"] = "已计次 · " + e["credit_note"]
        if ev:
            if self.auto_bike and ev != "bike":
                self.auto_bike.clear()
            if ev not in ("cross", "knee", "march"):
                self.training.cross_time = None
            if ev not in ("pushup", "knee_push"):
                self.training.knee_time = None
            self.counts[ev] += 1
            self.last_event = f"{LABELS[ev]}  ×  {self.counts[ev]}" + UNITS.get(ev, "")
            self.display = (t, ev)
        a = r["action"]
        if r["quality"] == "paused" or a in ("still", "stand", "empty", "multiple"):
            self.display = None
        if (
            self.display
            and t - self.display[0] < 0.48
            and not ev
            and a in ("unknown", "warmup", "move", "support", "curl_ready")
        ):
            a = self.display[1]
        pending = self.pending_seconds(t, r)
        ref = "burpee" if a == "floor_transition" and pending else a
        met = self.meter.refs[ref][1] if ref in self.meter.refs else None
        if not (pending or e["delta_s"]):
            met = None
        e["pending_s"] = pending
        e["pending_kcal_per_kg"] = pending * ((met or 1) - 1) / 3600
        e["live_kcal_per_kg"] = e["active_kcal_per_kg"] + e["pending_kcal_per_kg"]
        e["live_kcal"] = (
            e["live_kcal_per_kg"] * self.meter.kg if self.meter.kg else None
        )
        if getattr(self, "flow", None):
            self.flow.record(t, r, e)
        # Repetitions are provisional during the down phase. No extra credit until completion.
        rate = (met - 1) * (self.meter.kg or 1) / 60 if met else 0.0
        return {
            **r,
            "label": LABELS[ev] if ev else (LABELS[a] + " · " if a == "walk" else "") + r["upper"]
            if r.get("upper")
            else LABELS[a],
            "energy": e,
            "met": met,
            "rate": rate,
            "counts": dict(self.counts),
            "recent": self.last_event,
            "num": len(rows),
            "shown": a,
        }
