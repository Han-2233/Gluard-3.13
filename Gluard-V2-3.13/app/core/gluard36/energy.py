"""Local MET accounting for Gluard A. Energy applies to covered intervals only."""

from math import isfinite
from collections import deque

from .engine import MAX_GAP, Session

# 2024 Adult Compendium. Activity codes and assumptions are described in README.
REFERENCES = {
    "stand": ("07040", 1.3),
    "walk": ("17150", 2.3),
    "squat": ("02056", 3.0),
    "pushup": ("02056", 3.0),
    "jumping_jack": ("02022", 3.8),
}
LIMITS = {"pushup": 6.0, "curl": 6.0, "squat": 6.0, "jumping_jack": 3.5, "bounce": 1.1}


def valid_weight(kg):
    if kg is not None and not (
        type(kg) in (int, float) and isfinite(kg) and 0 < kg <= 500
    ):
        raise ValueError("请用公斤输入大于 0 且不超过 500 的体重，也可以留空")
    return kg


def estimate(met, seconds, kg=None):
    valid_weight(kg)
    if not isfinite(seconds) or seconds < 0 or not isfinite(met) or met < 1:
        raise ValueError("invalid MET or duration")
    gross = met * seconds / 3600
    active = (met - 1) * seconds / 3600
    return dict(
        gross_kcal_per_kg=gross,
        active_kcal_per_kg=active,
        gross_kcal=None if kg is None else gross * kg,
        active_kcal=None if kg is None else active * kg,
    )


class Meter:
    """Only count adjacent matching continuous states or a completed cycle.
    'through' is the end of the last accounted interval or the most recent barrier.
    """

    def __init__(
        self,
        kg=None,
        *,
        vigorous_jacks=False,
        confirmed_rope=False,
        curl_training=False,
    ):
        self.kg = valid_weight(kg)
        self.refs = REFERENCES.copy()
        self.continuous = set(("stand", "walk"))
        self.limits = LIMITS.copy()
        if curl_training:
            self.refs["curl"] = ("02054", 3.5)
        if vigorous_jacks:
            self.refs["jumping_jack"] = ("02020", 7.5)
        if confirmed_rope:
            self.refs["bounce"] = ("02068", 11.0)
        self.seconds = {k: 0.0 for k in self.refs}
        self.first = self.last = self.through = self.prev = None
        self.locked = False
        self.visible = deque()
        self.measured = False

    def summary(self):
        by_action = {}
        for name, secs in self.seconds.items():
            code, met = self.refs[name]
            by_action[name] = dict(
                seconds=secs, code=code, met=met, **estimate(met, secs, self.kg)
            )
        covered = sum(self.seconds.values())
        elapsed = 0 if self.first is None else self.last - self.first
        totals = {
            key: None
            if self.kg is None and key.endswith("_kcal")
            else sum(row[key] for row in by_action.values())
            for key in (
                "active_kcal",
                "gross_kcal",
                "active_kcal_per_kg",
                "gross_kcal_per_kg",
            )
        }
        return dict(
            **totals,
            elapsed_s=elapsed,
            covered_s=covered,
            uncredited_s=max(0.0, elapsed - covered),
            by_action=by_action,
            basis="kg" if self.kg is None else "person",
            locked=self.locked,
        )

    def push(self, t, r):
        if not isfinite(t) or self.last is not None and t <= self.last:
            raise ValueError("timestamps must strictly increase")
        if self.first is None:
            self.first = self.through = t
        dt = 0.0 if self.last is None else t - self.last
        self.last = t
        action, event = r["action"], r["event"]
        if action == "handoff":
            # One run is for one person. Never reuse the previous person's kg.
            self.locked = True
        paused = self.locked or r["quality"] == "paused" or dt > MAX_GAP
        name = None
        secs = 0.0
        note = ""
        # For camera cycles that survive a short loss of pose, retain only
        # actually observed adjacent samples. Never bridge a pause or a gap.
        if (
            self.locked
            or dt > MAX_GAP
            or action in ("paused", "stale", "multiple", "gap", "handoff")
        ):
            self.visible.clear()
        elif not paused and self.measured and dt > 0:
            self.visible.append((t - dt, t))
        self.measured = not paused
        while self.visible and self.visible[0][1] < t - 10:
            self.visible.popleft()
        if paused:
            self.through = t
        elif event is not None:
            start = r.get("cycle_start")
            end = r.get("cycle_end", t)
            if (
                event in self.refs
                and event in self.limits
                and action == event
                and start is not None
                and isfinite(start)
                and 0 < t - start <= self.limits[event] + 1e-6
                and start >= self.first
                and isfinite(end)
                and start < end <= t
            ):
                name = event
                secs = max(0.0, end - max(self.through, start))
                if r.get("camera_cycle"):
                    # A visible torso is insufficient for a missing arm.
                    # Exclude both adjacent edges of each interrupted interval.
                    gaps = r.get("arm_gaps", ())
                    secs = sum(
                        max(0.0, min(end, b) - max(start, a)) for a, b in self.visible
                        if not any(a < hi-1e-8 and b > lo+1e-8 for lo,hi in gaps)
                    )
            if name is None:
                if event not in self.refs or event not in self.limits:
                    note = "缺少热量参考值"
                elif start is not None and t - start > self.limits[event] + 1e-6:
                    note = "动作周期过长，未估算热量"
                else:
                    note = "周期时间无效，未估算热量"
            elif not secs:
                note = "时段已覆盖，未重复累计"
        elif (action == 'bike' and r.get('timed_bike') and self.prev == 'bike' and self.measured):
            name = action
            secs = dt
        elif action in self.continuous and self.prev == action:
            name = action
            secs = dt
        # A simultaneous raise owns only the remaining uncovered interval.
        # Keep continuity for the following walking sample.
        self.prev = None if paused else ("walk" if r.get("walking") else action)
        if name is not None and secs > 0:
            self.visible.clear()
            self.seconds[name] += secs
            self.through = t
        met = self.refs[name][1] if name else None
        return dict(
            **self.summary(),
            credited_action=name if secs else None,
            delta_s=secs,
            credited_met=met if secs else None,
            credit_note="已计入" if secs else note,
        )


class MotionSession:
    """Single participant. A fresh session is required after a handoff."""

    def __init__(
        self, mode="auto", kg=None, *, vigorous_jacks=False, confirmed_rope=False
    ):
        if confirmed_rope and mode != "rope":
            raise ValueError("跳绳估算要求选择 rope 模式")
        self.motion = Session(mode)
        self.meter = Meter(
            kg,
            vigorous_jacks=vigorous_jacks,
            confirmed_rope=confirmed_rope,
            curl_training=(mode == "curl"),
        )

    @property
    def counts(self):
        return self.motion.counts

    def push(self, t, persons):
        r = self.motion.push(t, persons)
        return {**r, "energy": self.meter.push(t, r)}


class MemberSession:
    """Optional in-process V2 bridge. Never called automatically by the LAN client.
    Pass the single fresh detection and independently verified binding each frame.
    A changed or lost binding retires the session until explicitly restarted.
    """

    def __init__(self, track_id, binding, *, weight_confirmed=False, **settings):
        if track_id is None or binding.get("user_id") is None:
            raise ValueError("需要已确认的会员和轨迹")
        self.track_id = track_id
        self.member = binding["user_id"]
        self.retired = False
        kg = binding.get("weight_kg") if weight_confirmed is True else None
        self.session = MotionSession(kg=kg, **settings)

    def push(self, t, persons, binding):
        if self.retired:
            raise RuntimeError("本场已结束，请重新核实参与者")
        if binding.get("user_id") != self.member or (
            len(persons) == 1 and persons[0].get("track_id") != self.track_id
        ):
            self.retired = True
            raise RuntimeError("会员或轨迹发生变化，请重新开始")
        if len(persons) == 1 and persons[0].get("fresh") is not True:
            persons = [dict(persons[0], fresh=False)]
        return self.session.push(t, persons)
