"""Adaptive squat detector. Use the standing leg as a fixed ruler throughout a rep."""

from dataclasses import dataclass
from math import dist
from statistics import mean
from .daily import joint
from .engine import point, midpoint, MAX_GAP


@dataclass
class Posture:
    t: float
    hips: tuple
    shoulders: tuple
    ankles: dict
    knees: dict
    thigh: dict
    leg: float
    shoulder_span: float


def measure(t, row):
    raw = row.get("keypoints")
    if not isinstance(raw, (list, tuple)) or len(raw) != 17:
        return
    p = [point(k) for k in raw]
    if not all(p[i] for i in (5, 6, 11, 12)):
        return
    h = midpoint(p[11], p[12])
    s = midpoint(p[5], p[6])
    if h[1] - s[1] < 12:
        return
    feet = {}
    knees = {}
    thigh = {}
    for j in (11, 12):
        a = joint(p[j], p[j + 2], p[j + 4])
        if a is not None:
            feet[j] = p[j + 4]
            knees[j] = a
            thigh[j] = p[j + 2][1] - p[j][1]
    if feet:
        return Posture(
            t,
            h,
            s,
            feet,
            knees,
            thigh,
            mean(pt[1] for pt in feet.values()) - h[1],
            dist(p[5], p[6]),
        )


class Squats:
    def __init__(self, dedicated=False):
        self.dedicated = dedicated
        self.clear()

    def clear(self):
        self.base = self.last = self.bottom = self.start = None
        self.deep_hits = 0
        self.recovered = False
        self.peak = 0.0
        self.home_hits = 0
        self.kind = "squat"
        self.notice = "先站直，让肩、髋、膝、脚踝都入镜"
        self.pct = 0
        self.wide = False
        self.unstable = None
        self.hidden_since = None
        self.hidden_hits = 0

    def output(self, phase, done=False):
        return dict(
            action=self.kind,
            event=self.kind if done else None,
            cycle_start=self.start,
            phase=phase,
            quality="full",
            detail="",
            squat_depth=self.pct,
        )

    def calibrate(self, v):
        length = dist(v.hips, v.shoulders)
        if (
            v.leg >= 38
            and 0.78 * length < v.leg < 2.35 * length
            and min(v.knees.values()) >= 141
            and mean(v.knees.values()) >= 148
            and min(v.thigh.values()) > 0.29 * v.leg
            and v.hips[1] - v.shoulders[1] > 0.76 * length
            and (self.dedicated or len(v.ankles) == 2 or v.shoulder_span < 0.38 * v.leg)
        ):
            self.base = v
            self.last = v.t
            self.notice = "站姿已就绪，双脚保持原位"
            if len(v.ankles) == 2:
                width = abs(v.ankles[11][0] - v.ankles[12][0])
                if (
                    width > max(0.74 * v.leg, 1.43 * v.shoulder_span)
                    and v.shoulder_span > 0.29 * v.leg
                ):
                    self.wide = True
                    if not self.dedicated:
                        self.kind = "sumo"

    def keep_low(self, t):
        # Never infer completion from missing joints. Keep only the low latch,
        # and wait for actual, stable standing samples at the original foot position.
        if self.bottom is None or t - self.start > 10:
            return
        if self.unstable is None:
            self.unstable = t
        self.home_hits = 0
        if t - self.unstable <= 0.85:
            return self.output("等待重新看清站姿")
        self.clear()

    def hidden_descent(self, t, row):
        # If a foreground object cuts off both ankles during descent, use
        # visible knees and torso only for low-position evidence. Completion
        # always requires real ankles back at their original positions.
        b = self.base
        if not b or self.start is None or len(b.ankles) != 2 or self.wide:
            return
        raw = row.get("keypoints")
        if not isinstance(raw, (list, tuple)) or len(raw) != 17:
            return
        p = [point(k) for k in raw]
        if not all(p[i] for i in (5, 6, 11, 12, 13, 14)) or p[15] or p[16]:
            return
        if self.hidden_since is None:
            if self.bottom is not None or t - self.last > 0.23:
                return
            self.hidden_since = t
        if t - self.hidden_since > 0.68 or t - self.start > 5.9:
            self.clear()
            return
        H = b.leg
        h = midpoint(p[11], p[12])
        s = midpoint(p[5], p[6])
        drop = (h[1] - b.hips[1]) / H
        compression = [(b.thigh[j] - p[j + 2][1] + p[j][1]) / H for j in (11, 12)]
        if (
            abs(h[0] - b.hips[0]) > 0.16 * H
            or not 0.06 < drop < 0.70
            or abs(compression[0] - compression[1]) > 0.145
        ):
            self.clear()
            return
        self.last = t
        self.home_hits = 0
        if (
            drop > 0.235
            and min(compression) > 0.145
            and (s[1] - b.shoulders[1]) > 0.165 * H
            and h[1] - s[1] > 0.26 * H
        ):
            self.hidden_hits += 1
            self.peak = max(drop, self.peak)
            if self.hidden_hits >= 3 and self.bottom is None:
                self.bottom = t
        else:
            self.hidden_hits = 0
        self.pct = round(100 * drop)
        return self.output("等待脚踝重新入画")

    def feed(self, t, rows):
        if len(rows) != 1 or rows[0].get("fresh", True) is not True:
            self.clear()
            return
        v = measure(t, rows[0])
        if not v:
            partial = self.hidden_descent(t, rows[0])
            if partial:
                return partial
            if self.unstable is not None and self.bottom is not None:
                return self.keep_low(t)
            if self.last is None or t - self.last > 0.27:
                self.clear()
            self.notice = "看不清腿部，请让髋、膝和脚踝入镜"
            return
        if self.hidden_since is not None:
            if t - self.hidden_since > 0.75 or len(v.ankles) < 2:
                self.clear()
            self.hidden_since = None
            self.hidden_hits = 0
        if self.last is not None and (
            (t - self.last > MAX_GAP and self.unstable is None)
            or self.start is not None
            and t - self.start > 10
        ):
            self.clear()
        self.last = t
        b = self.base
        if b is None:
            self.calibrate(v)
            return
        sides = b.ankles.keys() & v.ankles.keys()
        if not sides:
            if self.bottom is not None:
                return self.keep_low(t)
            self.clear()
            return
        H = b.leg
        # A foreshortened torso or almost straight frontal knee angle must not
        # change the standing reference as the hips descend.
        ay = [(v.ankles[j][1] - b.ankles[j][1]) / H for j in sides]
        ax = [abs(v.ankles[j][0] - b.ankles[j][0]) / H for j in sides]
        shift = abs(v.hips[0] - b.hips[0]) / H
        hip = (v.hips[1] - b.hips[1]) / H
        drop = hip - mean(ay)
        shoulder = (v.shoulders[1] - b.shoulders[1]) / H
        bent = [b.knees[j] - v.knees[j] for j in sides]
        compression = [(b.thigh[j] - v.thigh[j]) / H for j in sides]
        boundary = 0.39 if self.dedicated or b.shoulder_span < 0.32 * H else 0.285
        if (
            max(map(abs, ay)) > 0.16
            or max(ax) > 0.24
            or shift > boundary
            or drop < -0.18
            or abs(hip) > 0.83
            or v.hips[1] - v.shoulders[1] < 0.16 * H
        ):
            if self.bottom is not None and shift < 0.56 and abs(hip) < 1.04:
                return self.keep_low(t)
            self.clear()
            self.notice = "脚位或取景变化，请重新站稳"
            return
        if self.unstable is not None and t - self.unstable > 0.85:
            self.clear()
            self.calibrate(v)
            return
        self.unstable = None
        if self.start is None and drop < 0.06:
            if drop < -0.035 or hip < -0.035 or (drop <= 0 and abs(hip) < 0.04):
                self.clear()
                self.calibrate(v)
            elif t - b.t > 1.25 and drop < 0.018 and min(v.knees.values()) > 145:
                self.calibrate(v)
            return
        if self.start is None:
            self.start = max(b.t, t - 0.20)
        self.pct = max(0, round(100 * drop))
        self.peak = max(drop, self.peak)
        self.notice = f"髋部下降 {self.pct}% · 等待确认低位"
        # Require the hips and shoulders to move down together. A fixed foot
        # and a shortened projected thigh also work for a frontal camera.
        paired = len(sides) == 2
        symmetric = not paired or abs(v.knees[11] - v.knees[12]) < 46
        front = (
            paired
            and b.shoulder_span > 0.30 * H
            and min(compression) > 0.105
            and mean(compression) > 0.147
            and shift < 0.20
        )
        flex = (
            mean(bent) > 22
            and min(bent) > 6
            and min(v.knees.values()) < 143
            and mean(compression) > 0.065
            and symmetric
        )
        if (
            self.wide
            and self.bottom is None
            and shift > 0.085
            and (abs(v.knees[11] - v.knees[12]) > 13 if paired else True)
        ):
            self.clear()
            return
        vertical = shoulder > 0.09 or (min(bent) > 37 and min(compression) > 0.15)
        deep = (
            drop >= (0.165 if self.dedicated else 0.19)
            and hip > 0.125
            and vertical
            and (flex or front)
            and (paired or self.dedicated or (drop > 0.235 and shift < 0.18))
        )
        if deep:
            self.deep_hits += 1
        elif drop < 0.12:
            self.deep_hits = 0
        if self.bottom is None and self.deep_hits >= 2 and t - self.start >= 0.15:
            self.bottom = t
        if self.bottom is not None:
            returned = (
                drop <= 0.115
                and abs(hip) < 0.145
                and self.peak - drop >= 0.103
                and mean(v.knees[j] for j in sides) >= 137
                and (mean(bent) < 24 or max(compression) < 0.09)
                and shoulder < 0.22
            )
            self.home_hits = self.home_hits + 1 if returned else 0
            if (
                self.home_hits >= 2
                and t - self.bottom >= 0.11
                and t - self.start >= 0.4
            ):
                result = self.output("站起完成，已计 1 次", True)
                if self.recovered:
                    result["camera_cycle"] = True
                self.clear()
                self.calibrate(v)
                if self.base is None and drop < 0.08:
                    self.base = b
                return result
            self.notice = (
                "正在起身，回到站立高度"
                if self.peak - drop > 0.038
                else "低位已确认，站起后计数"
            )
            return self.output(self.notice)
        if drop < 0.047:
            self.clear()
            self.calibrate(v)
            return
        if (
            self.kind != "sumo"
            and drop > 0.09
            and hip > 0.065
            and (self.dedicated or min(bent) > 6 or mean(compression) > 0.075)
            and shoulder > 0.05
            and (mean(bent) > 10 or min(compression) > 0.065)
        ):
            return self.output(self.notice)
