"""Camera-only, timestamped movement evidence. No inference from stale joints."""

from math import dist
from collections import deque

from .daily import joint
from .engine import point
from .training import pair


class MovingArms:
    """Follow the upper body even when the feet are outside the crop or moving."""

    def __init__(self):
        self.history = deque()
        self.clear()

    def clear(self):
        self.base = self.peak = self.last = self.test = None
        self.hits = self.down = 0
        self.moving = False

    def feed(self, t, rows, r):
        a = r["action"]
        if (
            len(rows) != 1
            or not rows[0].get("bbox")
            or rows[0].get("fresh", True) is not True
            or a
            in {
                "paused",
                "gap",
                "handoff",
                "reacquire",
                "stale",
                "floor_transition",
                "air",
                "burpee",
                "jumping_jack",
                "squat",
                "sumo",
                "pushup",
                "support",
                "plank",
                "situp",
            }
        ):
            self.__init__()
            return
        p = [point(k) for k in rows[0].get("keypoints", [])]
        if len(p) != 17 or not all(p[i] for i in (5, 6, 11, 12)):
            return
        s, h = pair(p, 5), pair(p, 11)
        L = dist(s, h)
        if L < 20 or h[1] - s[1] < 0.76 * L:
            self.__init__()
            return
        # A tuck/roll can project a vertical torso. Negative thigh height
        # and both feet at hip level distinguish it from walking past the lens.
        knees, feet = pair(p, 13), pair(p, 15)
        if knees and feet and knees[1] < h[1] and feet[1] - h[1] < 0.5 * L:
            self.__init__()
            return
        self.history.append((t, h, L, a == "walk"))
        while t - self.history[0][0] > 0.85:
            self.history.popleft()
        travel = max(dist(h, q) / max(L, scale) for _, q, scale, _ in self.history)
        mobile = travel > 0.60 or any(x[-1] for x in self.history)
        if a in {"knee", "march"} and travel > 0.32:
            # Traversing the field is incompatible with in-place marching.
            r.update(action="walk", event=None, quality="full", phase="行走中")
            r.pop("cycle_start", None)
        if r["event"]:
            self.clear()
            return
        if self.last is not None and t - self.last > 0.32:
            self.clear()
        arms = []
        for i in (5, 6):
            if p[i + 2] and p[i + 4]:
                arms.append(
                    (
                        (p[i + 4][0] - s[0]) / L,
                        (p[i + 4][1] - p[i][1]) / L,
                        (p[i + 2][1] - p[i][1]) / L,
                        i,
                    )
                )
        if not arms:
            return
        self.last = t
        if self.base is not None and t - self.base > 5:
            self.clear()
        self.moving |= mobile or not (p[15] and p[16])
        low = all(y > 0.29 and e > 0.17 for x, y, e, i in arms)
        if self.peak and self.peak[0] == "overhead" and len(arms) == 2:
            low = all(y > 0.22 and e > 0.17 for x, y, e, i in arms)
        if self.peak and self.peak[0] == "front_lift" and self.down and len(arms) == 2:
            # Side view: after a visible lowering sample the wrists can
            # retract to the chest before the next forward extension.
            low |= all(abs(x) < 0.58 and y > 0.08 and e > 0.28 for x, y, e, i in arms)
        if low:
            if self.peak:
                kind, when, side = self.peak
                # For unilateral motion require the raised arm to return.
                if side and not any(i == side for x, y, e, i in arms):
                    return
                self.down += 1
                if self.down < 2 or t - when < 0.12:
                    return
                start, moving = self.base, self.moving
                self.clear()
                self.base = t
                self.moving = mobile
                if (moving or kind == "front_lift") and t - start >= 0.38:
                    return kind, start
            else:
                self.base = t
                self.moving = mobile or not (p[15] and p[16])
                self.test = None
                self.hits = 0
            return
        self.down = 0
        if self.base is None:
            return
        high = [i for x, y, e, i in arms if y < -0.40 and e < 0.03]
        level = [
            i for x, y, e, i in arms if abs(x) > 0.73 and -0.36 < y < 0.30 and e < 0.25
        ]
        candidate = None
        if len(high) == 2:
            candidate = "overhead", None
        elif high:
            candidate = (
                (
                    "reach"
                    if len(arms) == 2 and any(y > 0.36 for x, y, e, i in arms)
                    else "arm_lift"
                ),
                high[0],
            )
        elif len(level) == 2:
            candidate = (
                ("lateral" if arms[0][0] * arms[1][0] < 0 else "front_lift"),
                None,
            )
        elif level:
            candidate = "arm_lift", level[0]
        self.hits = (
            self.hits + 1
            if candidate and candidate == self.test
            else int(bool(candidate))
        )
        self.test = candidate
        priority = {
            "arm_lift": 1,
            "front_lift": 2,
            "lateral": 2,
            "reach": 3,
            "overhead": 4,
        }
        if (
            candidate
            and self.hits >= 2
            and (not self.peak or priority[candidate[0]] > priority[self.peak[0]])
        ):
            self.peak = candidate[0], t, candidate[1]


class SideSupport:
    """Oblique side view. Corroborate arm flexion by torso drop and fixed feet."""

    def __init__(self):
        self.base = self.low = self.last = None
        self.down = self.up = 0

    def feed(self, t, v):
        if self.last is not None and t - self.last > 0.41:
            self.__init__()
        if not v:
            return
        L = v.L
        if (
            abs(v.vertical) > 0.70
            or v.leg < 125
            or v.relkn < -0.08
            or abs(v.s[0] - v.f[0]) < 1.55 * L
        ):
            self.__init__()
            return
        p = v.p
        arms = [
            (joint(p[i], p[i + 2], p[i + 4]), (p[i + 4][1] - v.s[1]) / L)
            for i in (5, 6)
            if p[i] and p[i + 2] and p[i + 4] and abs(p[i + 4][0] - v.s[0]) < 0.94 * L
        ]
        arms = [(a, y) for a, y in arms if a and y > 0.04]
        if not arms:
            return
        self.last = t
        if self.base and (
            t - self.base.t > 5
            or dist(v.f, self.base.f) > 0.53 * self.base.L
            or abs(v.s[0] - self.base.s[0]) > 0.64 * self.base.L
            or not 0.61 < L / self.base.L < 1.50
        ):
            self.__init__()
            self.last = t
        high = any(a >= 143 and y > 0.63 for a, y in arms)
        if not self.base:
            if high:
                self.base = v
            return
        b = self.base
        drop = (v.s[1] - b.s[1]) / b.L
        if self.low is None:
            bent = any(a < 119 and y < 0.74 for a, y in arms)
            if drop > 0.20 and bent and t - b.t > 0.16:
                self.down += 1
                if self.down >= 2:
                    self.low = t
                    self.bottom_y = v.s[1]
            elif drop < 0.13:
                self.down = 0
                if high and (v.s[1] <= b.s[1] or t - b.t > 0.8):
                    self.base = v
            return
        self.bottom_y = max(self.bottom_y, v.s[1])
        restored = (
            self.bottom_y - v.s[1] > 0.28 * b.L
            and drop < 0.31
            and any(a > 145 and y > 0.53 for a, y in arms)
        )
        self.up = (
            self.up + 1 if (restored or high and drop < 0.17) and v.leg > 134 else 0
        )
        if self.up >= 2 and t - self.low > 0.14 and t - b.t >= 0.48:
            self.__init__()
            self.base, self.last = v, t
            return {
                "action": "pushup",
                "event": "pushup",
                "cycle_start": b.t,
                "quality": "upper",
                "camera_cycle": True,
                "phase": "侧向撑起完成",
                "detail": "",
            }
        return {
            "action": "pushup",
            "event": None,
            "cycle_start": b.t,
            "quality": "upper",
            "phase": "已下压，等待撑起",
            "detail": "",
        }
