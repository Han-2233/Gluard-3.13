"""Extra single-camera exercises. All coordinates are in the image plane."""

from math import dist
from daily import joint, result
from engine import point, midpoint

TRAINING = {
    "situp": ("仰卧起坐", "02022", 3.8, 8, "侧拍，屈膝仰卧，坐起靠近膝部后躺回"),
    "crunch": ("卷腹", "02024", 2.8, 7, "屈膝仰卧，髋稳定，抬肩卷起一小段再放下"),
    "bridge": ("臀桥", "02056", 3.0, 8, "屈膝仰卧，双脚和肩稳定，抬髋再放回"),
    "leg_raise": ("仰卧举腿", "02056", 3.0, 8, "侧拍，仰卧双腿伸直，同时抬高再放下"),
    "climber": ("登山跑", "02022", 3.8, 4, "高位支撑，单膝向胸前提再后伸，一侧一次"),
    "tap": ("平板交替摸肩", "02022", 3.8, 5, "斜侧拍，单手摸对侧肩，再落回支撑位"),
    "plank_jack": (
        "平板开合跳",
        "02022",
        3.8,
        4,
        "斜侧拍，手支撑不动，两脚向两侧打开再并拢",
    ),
    "knee_push": (
        "跪姿俯卧撑",
        "02056",
        3.0,
        6,
        "侧拍，膝部支撑，脚跟抬起，屈肘下压再撑起",
    ),
    "hinge": (
        "站姿体前屈",
        "02101",
        2.3,
        7,
        "侧拍，站直后从髋部向前折叠，双腿近直，再站直",
    ),
    "side_lunge": (
        "侧弓步",
        "02056",
        3.0,
        7,
        "正面宽站距，髋侧移，一腿屈膝蹲下，另一腿伸直，再回中",
    ),
    "cross": (
        "站姿对侧提膝触肘",
        "02022",
        3.8,
        3,
        "正面，提膝靠近对侧手肘，再落脚，每侧一次",
    ),
    "punch": ("站姿侧出拳", "02024", 2.8, 4, "双手在肩前，一臂向侧面伸直，再收回肩前"),
}


def pair(p, i):
    a, b = p[i : i + 2]
    return midpoint(a, b) if a and b else a or b


class Form:
    def __init__(self, t, p):
        self.t = t
        self.p = p
        self.s = pair(p, 5)
        self.h = pair(p, 11)
        self.k = pair(p, 13)
        self.f = pair(p, 15)
        self.w = pair(p, 9)
        self.valid = all((self.s, self.h, self.k, self.f))
        if not self.valid:
            return
        L = self.L = dist(self.s, self.h)
        if L < 20:
            self.valid = False
            return
        s, h, k, f, w = self.s, self.h, self.k, self.f, self.w
        self.vertical = (h[1] - s[1]) / L
        self.relfoot = (f[1] - h[1]) / L
        self.relkn = (k[1] - h[1]) / L
        self.tilt = (s[0] - h[0]) / L
        self.angles = [joint(p[i], p[i + 2], p[i + 4]) for i in (11, 12)]
        angles = [a for a in self.angles if a is not None]
        if not angles:
            self.valid = False
            return
        self.leg = min(angles)
        self.both = all(self.angles)
        self.width = abs(p[15][0] - p[16][0]) / L if self.both else 0.0
        self.load = bool(w and w[1] - s[1] > 0.44 * L and abs(w[0] - s[0]) < 0.94 * L)
        self.floor = (
            abs(self.vertical) < 0.62
            and abs(s[0] - f[0]) > 1.05 * L
            and self.load
            and self.relfoot > 0.12
        )
        self.rest = (
            abs(self.vertical) < 0.34
            and abs(self.relfoot) < 0.51
            and abs(f[0] - s[0]) > 1.45 * L
            and not self.load
        )
        self.ready = self.vertical > 0.87 and self.leg > 143 and self.relfoot > 0.92
        self.folded = self.leg < 134 and self.relkn < -0.12
        self.guard = False
        self.hit = False
        if all(p[5:11]):
            guards = [
                dist(p[i], p[i + 4]) < 0.55 * L
                and abs(p[i + 4][1] - p[i][1]) < 0.39 * L
                for i in (5, 6)
            ]
            self.guard = all(guards)
            self.hit = any(
                guards[1 - j]
                and abs(p[i + 4][0] - p[i][0]) > 0.78 * L
                and abs(p[i + 4][1] - p[i][1]) < 0.31 * L
                and (joint(p[i], p[i + 2], p[i + 4]) or 0) > 143
                for j, i in enumerate((5, 6))
            )


def kneeling(v):
    if not v or not v.valid or not v.w or not v.floor:
        return False
    return (
        v.leg < 142
        and v.f[1] < v.k[1] - 0.13 * v.L
        and abs(v.k[1] - v.w[1]) < 0.34 * v.L
        and v.k[1] - v.h[1] > 0.22 * v.L
    )


def view(rows, t):
    if len(rows) != 1 or rows[0].get("fresh", True) is not True:
        return
    k = rows[0].get("keypoints")
    if not isinstance(k, (list, tuple)) or len(k) != 17:
        return
    v = Form(t, [point(j) for j in k])
    return v if v.valid else None


class Training:
    def __init__(self):
        self.b = None
        self.zone = None
        self.kind = None
        self.test = None
        self.hits = 0
        self.reached = 0
        self.cross_time = None
        self.knee_time = None

    def choose(self, v):
        if v.rest:
            if v.folded:
                return "bent"
            if v.leg > 143 and abs(v.relkn) < 0.33:
                return "flat"
        if v.floor and v.leg > 137 and v.w[1] - v.s[1] > 0.69 * v.L:
            return "support"
        if v.ready:
            return "stand"

    def arm(self, v, z):
        self.b = v
        self.zone = z
        self.kind = None
        self.test = None
        self.hits = 0

    def phase(self, v):
        b, z = self.b, self.zone
        L = b.L
        p = v.p
        if z in ("bent", "flat"):
            if abs(v.h[0] - b.h[0]) > 0.46 * L or v.load:
                return None
            lift = (b.s[1] - v.s[1]) / L
            hips = (b.h[1] - v.h[1]) / L
            feet = dist(v.f, b.f) / L
            if z == "bent" and feet < (0.54 if b.relfoot < -0.25 else 0.40):
                if (
                    hips > 0.19
                    and abs(lift) < 0.19
                    and v.relfoot - b.relfoot > 0.18
                    and abs(v.vertical) < 0.49
                ):
                    return "bridge"
                if abs(hips) < 0.21:
                    if (
                        v.vertical > 0.63
                        and lift > 0.38
                        and abs(v.s[0] - v.h[0]) < 0.80 * L
                        and v.leg < 142
                    ):
                        return "situp"
                    if (
                        lift > 0.10
                        and v.vertical - b.vertical > 0.14
                        and v.vertical < 0.63
                    ):
                        return "crunch"
            if (
                z == "flat"
                and v.both
                and abs(hips) < 0.20
                and abs(lift) < 0.25
                and v.leg > 125
                and all(p[i][1] < b.h[1] - 0.56 * L for i in (15, 16))
                and v.relkn < -0.24
            ):
                return "leg_raise"
        if z == "stand":
            dy = (v.h[1] - b.h[1]) / L
            feet = all(
                v.p[i] and b.p[i] and dist(v.p[i], b.p[i]) < 0.24 * L for i in (15, 16)
            )
            if not feet:
                return
            if (
                dy > 0.20
                and abs(v.h[0] - b.h[0]) > 0.26 * L
                and b.width > 1.14
                and v.both
                and v.leg < 129
                and max(v.angles) > 150
            ):
                return "side_lunge"
            if (
                v.leg > 139
                and -0.15 < dy < 0.26
                and -0.20 < v.vertical < 0.59
                and abs(v.tilt) > 0.77
                and v.relfoot > 0.84
                and abs(v.s[1] - b.s[1]) > 0.40 * L
                and not v.floor
            ):
                return "hinge"
            if (
                b.guard
                and v.hit
                and abs(v.h[0] - b.h[0]) < 0.28 * L
                and abs(dy) < 0.15
                and v.ready
            ):
                return "punch"
        if (
            z == "support"
            and abs(v.vertical) < 0.65
            and dist(v.s, b.s) < 0.27 * L
            and dist(v.h, b.h) < 0.36 * L
        ):
            if (
                all(p[5:11])
                and v.leg > 145
                and dist(v.f, b.f) < 0.26 * L
                and abs(v.vertical - b.vertical) < 0.22
                and any(
                    dist(p[i + 4], p[11 - i]) < 0.34 * L
                    and p[15 - i][1] - v.s[1] > 0.56 * L
                    and dist(p[i + 4], p[11 - i]) < dist(p[i + 4], p[i]) + 0.025 * L
                    for i in (5, 6)
                )
            ):
                return "tap"
            if v.floor and v.both:
                if (
                    v.leg < 110
                    and max(v.angles) > 132
                    and any(
                        v.angles[i] < 110
                        and dist(p[13 + i], v.s) < 1.02 * L
                        and dist(p[13 + i], v.s) < dist(b.p[13 + i], b.s) - 0.37 * L
                        for i in (0, 1)
                        if b.p[13 + i]
                    )
                ):
                    return "climber"
                if (
                    v.leg > 132
                    and b.both
                    and v.width > b.width + 0.37
                    and min(q[0] for q in p[15:17])
                    < min(q[0] for q in b.p[15:17]) - 0.08 * L
                    and max(q[0] for q in p[15:17])
                    > max(q[0] for q in b.p[15:17]) + 0.08 * L
                ):
                    return "plank_jack"

    def returned(self, v):
        b = self.b
        L = b.L
        if self.zone in ("bent", "flat"):
            return (
                abs(v.vertical - b.vertical) < 0.086
                and dist(v.h, b.h) < 0.22 * L
                and abs(v.s[1] - b.s[1]) < 0.14 * L
                and dist(v.f, b.f) < 0.32 * L
                and not v.load
            )
        if self.zone == "stand":
            return (
                v.ready
                and abs(v.h[0] - b.h[0]) < 0.20 * L
                and abs(v.h[1] - b.h[1]) < 0.16 * L
                and (self.kind != "punch" or v.guard)
            )
        if self.zone == "support":
            return (
                v.floor
                and v.leg > 133
                and abs(v.width - b.width) < 0.28
                and v.w[1] - v.s[1] > 0.61 * L
                and (
                    self.kind != "tap"
                    or all(v.p[i] and v.p[i][1] - v.s[1] > 0.53 * L for i in (9, 10))
                )
            )
        return False

    def feed(self, t, rows, r):
        v = view(rows, t)
        if v is None or r["action"] in (
            "paused",
            "handoff",
            "gap",
            "stale",
            "burpee",
            "floor_transition",
        ):
            self.__init__()
            return
        if r["action"] in ("support", "pushup") and kneeling(v) and not r["event"]:
            self.knee_time = t
        if r["action"] == "pushup":
            self.b = None
            self.kind = None
            if (
                self.knee_time is not None
                and t - self.knee_time < 4.0
                and self.knee_time >= (r.get("cycle_start") or 0) - 0.46
                and v.leg < 150
            ):
                r["action"] = "knee_push"
                if r["event"]:
                    r["event"] = "knee_push"
                    self.knee_time = None
            return
        if not v.floor and v.vertical > 0.75:
            self.knee_time = None
        if r["action"] in ("march", "knee"):
            if any(
                v.p[i]
                and v.p[21 - i]
                and v.p[21 - i][1] - v.h[1] < 0.31 * v.L
                and dist(v.p[i], v.p[21 - i]) < 0.34 * v.L
                and (v.p[i][0] - v.s[0]) * (v.p[i - 2][0] - v.s[0]) <= 0.01 * v.L * v.L
                for i in (7, 8)
                if v.p[i - 2]
            ):
                self.cross_time = t
            if (
                self.cross_time is not None
                and t - self.cross_time < 1.05
                and self.cross_time >= (r.get("cycle_start") or 0) - 0.08
            ):
                r["action"] = "cross"
                if r["event"]:
                    r["event"] = "cross"
            if r["event"]:
                self.cross_time = None
            self.b = self.kind = None
            return
        if r["event"] and r["action"] != "lunge":
            self.b = self.kind = None
            self.cross_time = None
            return
        if v.ready:
            self.cross_time = None
        z = self.choose(v)
        b = self.b
        if b and (
            t - b.t > 8 or not 0.56 < v.L / b.L < 1.52 or dist(v.h, b.h) > 1.28 * b.L
        ):
            self.arm(None, None)
            b = None
        if not b:
            if z:
                self.arm(v, z)
            return
        mark = self.phase(v)
        if self.kind:
            name = self.kind
            if t - b.t > TRAINING[name][3]:
                self.arm(None, None)
                return
            if self.kind == "tap" and (
                v.leg < 134
                or dist(v.f, b.f) > 0.32 * b.L
                or abs(v.vertical - b.vertical) > 0.26
            ):
                self.arm(None, None)
                return
            if self.returned(v):
                start = b.t
                done = t - b.t >= 0.35 and t - self.reached > 0.07
                if self.zone in ("bent", "flat"):
                    b.t = t
                    self.arm(b, self.zone)
                else:
                    self.arm(v, z) if z else self.arm(None, None)
                if done:
                    return result(name, start)
                return
            if (
                (self.zone in ("bent", "flat") and (v.ready or v.load))
                or (self.zone == "support" and v.vertical > 0.78)
                or (self.zone == "stand" and v.relfoot < 0.50)
            ):
                self.arm(None, None)
                return
        if mark:
            self.hits = self.hits + 1 if self.test == mark else 1
            self.test = mark
            if self.hits >= 2 and (
                not self.kind or (self.kind == "crunch" and mark == "situp")
            ):
                if not self.kind:
                    self.reached = t
                self.kind = mark
        else:
            self.test = None
            self.hits = 0
        if self.kind:
            return result(self.kind, phase="到位，回到起始姿势")
        if z and not mark:
            if z != self.zone or (
                abs(v.vertical - b.vertical) < 0.085
                and abs(v.h[1] - b.h[1]) < 0.08 * b.L
                and abs(v.h[0] - b.h[0]) < 0.13 * b.L
                and abs(v.width - b.width) < 0.17
                and abs(v.relfoot - b.relfoot) < 0.12
                and abs(v.relkn - b.relkn) < 0.14
                and (self.zone != "stand" or not b.guard or v.guard)
            ):
                if z != self.zone or (v.guard and not b.guard) or t - b.t > 1.8:
                    self.arm(v, z)
                else:
                    b.t = t
        if (
            self.b
            and self.zone in ("bent", "flat")
            and not v.load
            and not v.ready
            and v.relfoot < 0.60
        ):
            return dict(
                action="supine",
                quality="full",
                event=None,
                phase="保持侧面入画，完成起落动作",
                detail="",
            )
