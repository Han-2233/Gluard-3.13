"""Local single-person exercise cycles. No frames or biometric data stored."""

from collections import deque
from math import hypot, dist

from .engine import point, angle, midpoint, MAX_GAP

# 2024 Adult Compendium categories, not inferred training loads.
# name, reference code, MET, max seconds, coaching cue
EXERCISES = {
    "reach": ("单臂上举", "02101", 2.3, 6, "一侧手臂举过头顶，再自然放下"),
    "overhead": ("双臂上举", "02101", 2.3, 6, "双手从体侧举过头顶，再放下"),
    "lateral": ("双臂侧平举", "02024", 2.8, 6, "双臂从体侧向两旁平举至肩高，再放下"),
    "chest": ("扩胸", "02024", 2.8, 6, "双手在胸前靠拢，向两侧展开，再合回胸前"),
    "press": ("徒手肩推", "02024", 2.8, 6, "屈肘，双手在肩旁，向上推直再回到肩旁"),
    "bend": ("站姿体侧屈", "02101", 2.3, 7, "站直，髋保持稳定，上身向一侧弯再回正"),
    "march": ("原地踏步", "02024", 2.8, 2.6, "站在原地交替抬膝落脚，每侧落脚算一次"),
    "knee": ("高抬腿", "02022", 3.8, 2.6, "交替抬膝接近髋部，再放下，每侧一次"),
    "leg_side": ("站姿侧抬腿", "02024", 2.8, 5, "双腿站直，单腿伸直向侧面抬起，再收回"),
    "heel": ("站姿后踢腿", "02024", 2.8, 4, "斜侧对镜头，膝盖朝下，脚跟向后抬再放下"),
    "lunge": ("弓步蹲", "02056", 3.0, 7, "斜侧对镜头，两脚前后分开，下蹲后站直"),
}


def joint(a, b, c):
    if not a or not b or not c:
        return None
    try:
        return angle(a, b, c)
    except ValueError:
        return None


class View:
    def __init__(self, t, p):
        self.t = t
        self.p = p
        self.sx, self.sy = midpoint(p[5], p[6])
        self.sw = dist(p[5], p[6])
        self.torso = bool(p[11] and p[12])
        if self.torso:
            self.hx, self.hy = midpoint(p[11], p[12])
            self.L = hypot(self.hx - self.sx, self.hy - self.sy)
        else:
            # Shoulder-width reference for a front-facing webcam crop.
            self.L = self.sw / 0.70
        L = self.L
        self.valid = L >= 20 and (not self.torso or self.hy - self.sy > 0.68 * L)
        if not self.valid:
            return
        self.arms = bool(p[7] and p[8] and 0.28 * L < self.sw < 1.3 * L)
        if self.arms:
            self.ey = [(p[i + 2][1] - p[i][1]) / L for i in (5, 6)]
            self.wy = [(p[i + 4][1] - p[i][1]) / L if p[i + 4] else None for i in (5, 6)]
            self.down = [e > 0.23 and (w is None or w > 0.36) for e, w in zip(self.ey, self.wy)]
            self.up = [e < -0.105 and w is not None and w < -0.43 for e, w in zip(self.ey, self.wy)]
            self.ready = all(self.down)
            self.spread = self.close = self.rack = False
            if p[9] and p[10]:
                a = [joint(p[i], p[i + 2], p[i + 4]) or 0 for i in (5, 6)]
                width = abs(p[9][0] - p[10][0]) / L
                ewidth = abs(p[7][0] - p[8][0]) / L
                self.spread = (
                    width > self.sw / L + 0.95
                    and ewidth > self.sw / L + 0.41
                    and min(a) > 122
                    and max(map(abs, self.wy)) < 0.32
                    and max(map(abs, self.ey)) < 0.32
                )
                self.close = (
                    width < 0.46
                    and min(self.wy) > -0.20
                    and max(self.wy) < 0.52
                    and max(self.ey) < 0.44
                    and ewidth > 0.32
                )
                self.rack = (
                    width > 0.62
                    and ewidth > 0.68
                    and max(self.wy) < 0.10
                    and min(self.wy) > -0.53
                    and all(e - w > 0.20 for e, w in zip(self.ey, self.wy))
                    and min(self.ey) > -0.09
                    and max(a) < 139
                )
        self.legs = bool(self.torso and all(p[13:17]))
        if self.legs:
            self.ang = [joint(p[i], p[i + 2], p[i + 4]) for i in (11, 12)]
            if None in self.ang:
                self.legs = False
                return
            self.ky = [(p[i][1] - self.hy) / L for i in (13, 14)]
            self.fy = [(p[i][1] - self.hy) / L for i in (15, 16)]
            self.fx = sorted([p[15][0], p[16][0]])
            self.width = (self.fx[1] - self.fx[0]) / L
            self.df = abs(self.fy[0] - self.fy[1])
            self.k = min(self.ky)
            self.bend = (self.sx - self.hx) / L
            self.slope = (
                (p[5][1] - p[6][1]) / (p[5][0] - p[6][0])
                if abs(p[5][0] - p[6][0]) > 0.16 * L
                else 0
            )
            self.offset = abs((p[13][0] + p[14][0]) / 2 - self.hx) / L
            self.tall = min(self.ang) > 144 and self.k > 0.40 and self.df < 0.24
            if min(self.fy) < 0.23 or max(self.fy) > 2.75:
                self.legs = False


def same(a, b):
    return (
        a.torso == b.torso
        and 0.70 < a.L / b.L < 1.39
        and abs(a.sx - b.sx) < 0.67 * b.L
        and abs(a.sy - b.sy) < 0.8 * b.L
    )


def result(name, start=None, phase=""):
    return dict(
        action=name,
        event=name if start is not None else None,
        cycle_start=start,
        quality="full",
        phase=phase or "已完成",
        detail="",
    )


class ArmMotion:
    def __init__(self):
        self.base = None
        self.source = None
        self.last = None
        self.peak = None
        self.reached = None

    def step(self, v):
        if not v.arms:
            self.__init__()
            return
        prev = self.last
        self.last = v
        b = self.base
        if b and (
            not same(v, b)
            or v.t - b.t > 6
            or v.legs != b.legs
            or (
                v.legs
                and (
                    abs(v.width - b.width) > 0.28
                    or abs(v.hy - b.hy) > 0.23 * b.L
                    or v.df > 0.28
                    or min(v.ang) < 125
                )
            )
        ):
            self.__init__()
            return
        rest = "low" if v.ready else "chest" if v.close else "press" if v.rack else None
        if b and prev:
            if self.peak and rest == self.source:
                name = self.peak
                ok = v.t - b.t >= 0.38 and v.t - self.reached >= 0.075
                self.__init__()
                self.base = self.last = v
                self.source = rest
                return result(name, b.t) if ok else None
            if self.source == "low":
                if all(v.up) and max(prev.ey) < 0.24:
                    new = "overhead"
                elif (
                    any(v.up) and v.down[1 - v.up.index(True)] and prev.ey[v.up.index(True)] < 0.24
                ):
                    new = "reach"
                elif v.spread and max(prev.ey) < 0.33:
                    new = "lateral"
                else:
                    new = None
                # The arms can pass through a T on the way up or down.
                if (
                    new
                    and new != self.peak
                    and (
                        not self.peak
                        or new == "overhead"
                        or (self.peak == "lateral" and new == "reach")
                    )
                ):
                    self.peak = new
                    self.reached = v.t
            elif self.peak is None and self.source == "chest" and v.spread and max(prev.ey) < 0.33:
                self.peak = "chest"
                self.reached = v.t
            elif self.peak is None and self.source == "press" and all(v.up) and max(prev.ey) < 0.08:
                self.peak = "press"
                self.reached = v.t
            if self.peak:
                return result(
                    self.peak,
                    phase={"chest": "收回胸前", "press": "回到肩旁"}.get(
                        self.peak, "控制手臂，放回体侧"
                    ),
                )
            # Passing a rack position briefly is common on straight raises.
            if self.source == "low" and rest in ("chest", "press") and v.t - b.t < 0.65:
                return
        if rest and (not v.legs or v.df < 0.24):
            self.base = v
            self.source = rest


class Standing:
    def __init__(self):
        self.base = None
        self.peak = None
        self.prev = None
        self.when = None
        self.anchor = None

    def step(self, v):
        if not v.legs:
            self.__init__()
            return
        b = self.base
        prev = self.prev
        self.prev = v
        if b and (v.t - b.t > 7 or abs(v.hx - b.hx) > 0.62 * b.L or not 0.65 < v.L / b.L < 1.45):
            self.__init__()
            return
        if b and prev:
            if self.peak:
                kind = self.peak
                if v.t - b.t > EXERCISES[kind][3]:
                    self.__init__()
                    return
                if (
                    v.tall
                    and abs(v.hy - b.hy) < 0.18 * b.L
                    and abs(v.bend - b.bend) < 0.18
                    and (kind != "bend" or abs(v.bend) < 0.13)
                    and (kind == "lunge" or abs(v.width - b.width) < 0.28)
                ):
                    ok = v.t - self.when > 0.07 and v.t - b.t >= (0.53 if kind == "lunge" else 0.34)
                    self.__init__()
                    self.base = self.prev = v
                    self.anchor = b if kind in ("lunge", "leg_side", "bend") else v
                    return result(kind, b.t) if ok else None
                return result(kind, phase="回到站立姿势")
            if v.t - b.t >= 0.13:
                drop = (v.hy - b.hy) / b.L
                # Unilateral motion requires a supporting leg and a lifted foot.
                u = 0 if v.fy[0] < v.fy[1] else 1
                side = 1 - u
                up = (b.p[15 + u][1] - v.p[15 + u][1]) / b.L
                supported = (
                    v.ang[side] > 136 and abs(v.p[15 + side][1] - b.p[15 + side][1]) < 0.19 * b.L
                )
                if (
                    abs(v.bend - b.bend) > 0.29
                    and abs(v.slope) > 0.16
                    and v.slope * v.bend > 0
                    and abs(prev.bend - b.bend) > 0.13
                    and abs(v.width - b.width) < 0.19
                    and abs(v.hx - b.hx) < 0.26 * b.L
                    and min(v.ang) > 137
                    and v.df < 0.21
                ):
                    self.peak = "bend"
                elif (
                    supported
                    and v.ang[u] > 143
                    and v.width > b.width + 0.52
                    and v.df > 0.14
                    and up > 0.13
                    and prev.width > b.width + 0.23
                    and abs(drop) < 0.18
                ):
                    self.peak = "leg_side"
                elif (
                    supported
                    and up > 0.37
                    and v.df > 0.35
                    and v.ang[u] < 107
                    and v.ky[u] > 0.45
                    and prev.df > 0.16
                    and abs(drop) < 0.18
                ):
                    self.peak = "heel"
                elif (
                    v.width > 1.00
                    and min(v.ang) < 124
                    and max(v.ang) > 131
                    and abs(v.ang[0] - v.ang[1]) > 26
                    and drop > 0.22
                    and prev.hy - b.hy > 0.11 * b.L
                    and v.df < 0.32
                    and abs(v.bend) < 0.54
                ):
                    self.peak = "lunge"
                if self.peak:
                    self.when = v.t
                    return result(self.peak, phase="回到站立姿势")
        a = self.anchor or b
        if (
            v.tall
            and abs(v.bend) < 0.115
            and abs(v.slope) < 0.17
            and (
                not b
                or (
                    abs(v.width - a.width) < 0.14
                    and -0.24 * a.L < v.hy - a.hy < 0.09 * a.L
                    and abs(v.bend - a.bend) < 0.065
                    and v.df < 0.10
                    and min(v.ang) > 151
                )
                or (
                    v.t - b.t > 2.4
                    and abs(prev.width - v.width) < 0.04
                    and v.df < 0.12
                    and min(v.ang) > 152
                )
            )
        ):
            if (
                self.anchor is None
                or (b and v.t - b.t > 2.4)
                or (v.hy < a.hy - 0.03 * a.L and v.width > 1.0)
                or (v.width < a.width - 0.07 and v.df < 0.05)
                or (abs(v.bend) + 0.04 < abs(a.bend))
            ):
                self.anchor = v
            self.base = v


class Steps:
    """Detect lift and recovery, without relying on left/right IDs during occlusion."""

    def __init__(self):
        self.recent = deque()
        self.base = None
        self.peak = None
        self.hits = 0
        self.last = -10
        self.start = 0
        self.ceiling = 0
        self.high = False
        self.support = False

    def step(self, v):
        if not v.legs or v.width > 1.18 or abs(v.bend) > 0.41 or v.k < -0.55:
            self.__init__()
            return
        # A wide bilateral arm swing with feet spreading is not a marching step.
        if (
            v.arms
            and v.width > 0.70
            and max(v.ey) < 0.16
            and all(w is not None and w < 0.04 for w in v.wy)
        ):
            self.__init__()
            return
        q = self.recent
        q.append(v)
        while q and v.t - q[0].t > 1.25:
            q.popleft()
        if not self.base:
            b = max(q, key=lambda x: x.k)
            if b.k < 0.49 or b.k - v.k < 0.115:
                return
            self.base = b
            self.start = next((x.t for x in reversed(q) if x.k >= b.k - 0.09), b.t)
            self.peak = v
            self.ceiling = b.k
        b = self.base
        hip_limit = 0.54 if self.high and self.support and v.offset > 0.40 else 0.43
        if (
            v.t - self.start > 2.6
            or abs(v.hx - b.hx) > 0.47 * b.L
            or (v.hy - b.hy) > hip_limit * b.L
            or not 0.69 < v.L / b.L < 1.39
        ):
            self.__init__()
            return
        if v.k < self.peak.k:
            self.peak = v
        d = self.ceiling - v.k
        # With a near-profile camera the model can project both knees on one
        # location. In that case demand thigh projection and ankle motion.
        projected = v.offset > 0.38 and v.sw / v.L < 0.52 and (v.df > 0.05 or v.k < 0.36)
        uneven = v.df > 0.105 and (max(v.ky) - min(v.ky) > 0.075 or v.offset > 0.20)
        if d > 0.105 and v.k < 0.60:
            self.hits += 1
            self.support |= uneven or projected
            self.high |= v.k < 0.265 or (projected and v.offset > 0.46 and v.k < 0.395)
        peak = self.peak
        reached = (
            self.hits >= 2 and self.support and self.ceiling - peak.k > 0.165 and peak.k < 0.555
        )
        if v.k > peak.k + 0.13 and v.k >= max(0.45, min(0.585, self.ceiling - 0.14)):
            t0 = self.start
            high = self.high
            elapsed = v.t - t0
            last = self.last
            self.__init__()
            self.last = last
            self.recent.append(v)
            if reached and 0.225 <= elapsed <= 2.6 and v.t - last > 0.31:
                self.last = v.t
                return result("knee" if high else "march", t0)
        elif reached:
            return result("knee" if self.high else "march", phase="抬膝后落脚")
        elif v.k > self.ceiling - 0.045 and not reached:
            last = self.last
            self.__init__()
            self.last = last
            self.recent.append(v)


class Daily:
    def __init__(self):
        self.arms = ArmMotion()
        self.stand = Standing()
        self.steps = Steps()
        self.last = None
        self.safe_id = self.interrupted = None
        self.hole = False
        self.blind = []

    def hold_arm(self, t, *, partial=False):
        # Keep only an ongoing low-start arm cycle. Never extrapolate joints.
        if (self.safe_id is not None and self.last and 0 < t - self.last.t < .16
                and self.arms.base and self.arms.source == "low"
                and (not partial or self.arms.peak or not self.last.ready)):
            self.hole = True
            self.stand, self.steps = Standing(), Steps()
            return True
        return False

    def feed(self, t, rows, core):
        if not rows and core["action"] == "empty" and self.hold_arm(t):
            return
        if (
            len(rows) != 1
            or rows[0].get("fresh", True) is not True
            or core["action"]
            in {
                "handoff",
                "paused",
                "gap",
                "stale",
                "floor_transition",
                "support",
                "pushup",
                "burpee",
                "plank",
                "air",
                "jumping_jack",
                "walk",
                "bad_view",
            }
            or (core["event"] and core["event"] != "squat")
        ):
            self.__init__()
            return
        k = rows[0].get("keypoints")
        if not isinstance(k, (list, tuple)) or len(k) != 17:
            self.__init__()
            return
        p = [point(j) for j in k]
        v = View(t, p) if p[5] and p[6] else None
        safe_id = rows[0].get("track_id") if rows[0].get("identity_safe") else None
        if (safe_id == self.safe_id and not all(p[5:11]) and not core["event"]
                and core["action"] not in ("reacquire", "squat") and self.hold_arm(t, partial=True)):
            return
        if v is None or not v.valid:
            self.__init__()
            return
        if self.hole:
            old = self.last
            if (not self.arms.base or safe_id != self.safe_id or t - old.t > .16
                    or not v.arms or not all(p[5:11])
                    or not same(v, old) or not .82 < v.sw / old.sw < 1.22
                    or hypot(v.sx-old.sx, v.sy-old.sy) > .22 * old.L):
                self.__init__()
            else:
                if self.interrupted != self.arms.base.t:
                    self.blind.clear()
                self.interrupted = self.arms.base.t
                self.blind.append((old.t, t))
            self.hole = False
        self.safe_id = safe_id
        if self.last and (t - self.last.t > MAX_GAP or not same(v, self.last)):
            self.__init__()
        self.last = v
        leg = self.stand.step(v)
        step = self.steps.step(v) if not leg else None
        if leg or step:
            self.arms = ArmMotion()
            if leg:
                self.steps = Steps()
            if step and step["event"]:
                self.stand = Standing()
            return leg or step
        if core["action"] == "squat":
            self.arms = ArmMotion()
            return
        arms = self.arms.step(v)
        if arms:
            if arms["event"]:
                if arms["cycle_start"] == self.interrupted:
                    # Meter sums adjacent visible intervals, excluding both
                    # sides of every detection hole within this repetition.
                    arms.update(camera_cycle=True, brief_recovery=True,
                                arm_gaps=tuple(self.blind))
                self.interrupted = None
                self.steps = Steps()
                self.stand = Standing()
            return arms
        if v.arms and not v.torso:
            return dict(
                action="upper_ready",
                quality="upper",
                event=None,
                phase="已看到上肢，双臂下垂后再上举",
                detail="",
            )
