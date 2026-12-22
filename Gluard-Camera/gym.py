"""User-selected equipment. All measurements use visible COCO joints only."""

from collections import deque
from math import dist
from statistics import median
from daily import joint
from engine import midpoint, point

MACHINES = {
    "bike": (
        "动感单车",
        "01200",
        6.8,
        3.0,
        "坐姿斜侧拍，双膝和双脚入镜。同一脚踏回原位算一圈",
    ),
    "elliptical": (
        "椭圆机",
        "02048",
        5.0,
        4.0,
        "斜侧拍全身，双脚交替升降，左右各踩一次算一组",
    ),
    "erg": (
        "划船机",
        "02071",
        5.0,
        7.0,
        "侧拍，屈膝伸臂，蹬腿拉到身前，再伸臂屈膝回位",
    ),
    "leg_ext": (
        "坐姿腿屈伸",
        "02054",
        3.5,
        7.0,
        "侧拍髋膝脚踝，膝盖位置保持稳定，伸腿再放下",
    ),
    "pulldown": (
        "高位下拉",
        "02054",
        3.5,
        7.0,
        "正面拍双臂，从头顶拉至肩前，再举回头顶",
    ),
    "pec": (
        "蝴蝶机夹胸",
        "02054",
        3.5,
        7.0,
        "正面拍，两臂在肩高展开，双手向胸前合拢后还原",
    ),
    "machine_press": (
        "坐姿推胸",
        "02054",
        3.5,
        7.0,
        "侧拍上身和髋部，双手从胸前向前推，再屈肘回位",
    ),
    "cable_row": (
        "坐姿划船",
        "02054",
        3.5,
        7.0,
        "侧拍，坐稳不滑动，前伸双手拉向腰部，再伸直",
    ),
}
PEDALS = {"bike", "elliptical"}
UNITS = {"bike": "圈", "elliptical": "组", "erg": "次"}
CUES = {
    "erg": ("蹬腿并拉向身前", "伸臂屈膝回位"),
    "leg_ext": ("向前伸腿", "屈膝放下"),
    "pulldown": ("向下拉到肩前", "向上还原"),
    "pec": ("双手在胸前合拢", "向两侧展开"),
    "machine_press": ("向前推", "屈肘回到胸前"),
    "cable_row": ("拉向腰部", "向前伸臂回位"),
}


def result(action, phase="", quality="paused", **extra):
    return (
        dict(
            action=action,
            phase=phase,
            quality=quality,
            detail="",
            event=None,
            features={},
        )
        | extra
    )


def positions(kind, p, L):
    """Return home, work, and geometry for a stability check. Use one continuous side in profile."""
    if kind in ("pulldown", "pec"):
        if not all(p[5:11]):
            return
        angles = [joint(p[j], p[j + 2], p[j + 4]) for j in (5, 6)]
        if None in angles:
            return
        wrists = [(p[j + 4][1] - p[j][1]) / L for j in (5, 6)]
        elbows = [(p[j + 2][1] - p[j][1]) / L for j in (5, 6)]
        width = abs(p[10][0] - p[9][0]) / L
        spread = abs(p[8][0] - p[7][0]) / L
        sw = dist(p[5], p[6]) / L
        if not 0.35 < sw < 1.25:
            return
        if kind == "pec":
            if max(map(abs, wrists + elbows)) > 0.42:
                return
            return (
                width > sw + 0.82 and spread > sw + 0.47,
                width < min(0.72, sw + 0.03) and spread < sw + 0.42,
                {0},
            )
        return (
            max(wrists) < -0.65 and max(elbows) < -0.19 and min(angles) > 128,
            min(wrists) > -0.25
            and max(wrists) < 0.4
            and min(elbows) > 0.14
            and max(angles) < 125
            and width > 0.45,
            {0},
        )
    home, work, visible = set(), set(), set()
    for j in (5, 6):
        s, e, w, h, k, a = p[j::2]
        knee = joint(h, k, a)
        if kind == "leg_ext":
            if (
                knee is None
                or abs(k[1] - h[1]) > 0.37 * L
                or abs(k[0] - h[0]) < 0.29 * L
            ):
                continue
            ready = knee < 119 and a[1] - k[1] > 0.36 * L
            far = knee > 148 and a[1] - k[1] < 0.32 * L
        else:
            elbow = joint(s, e, w)
            if elbow is None:
                continue
            reach = abs(w[0] - s[0]) / L
            height = (w[1] - s[1]) / L
            straight = elbow > 137 and reach > 0.66
            bent = elbow < 115 and reach < 0.49
            if kind == "erg":
                if knee is None:
                    continue
                ready = knee < 110 and straight
                far = knee > 141 and bent and 0.09 < height < 0.83
            elif kind == "machine_press":
                if not -0.26 < height < 0.46:
                    continue
                ready, far = bent, straight
            else:
                if not 0.18 < height < 0.94:
                    continue
                ready, far = straight, elbow < 134 and reach < 0.61 and height > 0.33
        visible.add(j)
        if ready:
            home.add(j)
        if far:
            work.add(j)
    if visible:
        return home == visible, work == visible, visible


class Gym:
    def __init__(self, kind):
        self.kind = kind
        self.track = self.prev = None
        self.durations = deque(maxlen=4)
        self.reset()

    def reset(self):
        self.start = self.base = self.turn = self.missing = self.last_motion = None
        self.samples = self.hits = self.home = 0
        self.sides = set()
        self.durations.clear()
        self.finish = None
        self.recent_phase = None
        self.neighbour = False

    def stop(self, reason, hint=""):
        self.reset()
        return result(reason, hint)

    def hidden(self, t):
        if self.missing is None:
            self.missing = t
        self.hits = self.home = 0
        if t - self.missing > 0.16:
            self.reset()
        return result("occluded", MACHINES[self.kind][-1])

    def feed(self, t, rows):
        if len(rows) != 1:
            return self.stop("multiple" if rows else "empty")
        row = rows[0]
        if row.get("fresh", True) is not True:
            return self.stop("stale")
        track = row.get("track_id")
        if track is not None:
            changed = self.track is not None and track != self.track
            self.track = track
            if changed:
                return self.stop("handoff")
        raw = row.get("keypoints")
        if not isinstance(raw, (tuple, list)) or len(raw) != 17:
            return self.hidden(t)
        p = [point(k) for k in raw]
        if not all(p[i] for i in (5, 6, 11, 12)):
            return self.hidden(t)
        s, h = midpoint(*p[5:7]), midpoint(*p[11:13])
        L = dist(s, h)
        if L < 22 or h[1] - s[1] < 0.36 * L:
            return self.stop("bad_view", MACHINES[self.kind][-1])
        if self.prev:
            last, hip, size = self.prev
            if dist(h, hip) > 1.25 * max(L, size) or not 0.52 < L / size < 1.93:
                self.prev = None
                if row.get("bbox") is not None or not 0.52 < L / size < 1.93:
                    return self.stop("reacquire")
                return self.stop("handoff")
            if t - last > (0.28 if self.kind in PEDALS else 0.40):
                self.reset()
        self.prev = t, h, L
        if self.start is not None and t - self.start > MACHINES[self.kind][3]:
            self.reset()
        if self.kind in PEDALS:
            if not all(p[13:]):
                return self.hidden(t)
            self.missing = None
            return self.pedal(t, p, h, L)
        state = positions(self.kind, p, L)
        if not state:
            return self.hidden(t)
        self.missing = None
        return self.lift(t, p, h, L, *state)

    def moving(self, t, text, done=False):
        key = self.kind
        if done:
            # Use like-for-like landmarks of successive cycles for cadence.
            if self.finish is not None and t - self.finish <= MACHINES[key][3]:
                self.durations.append(t - self.finish)
            else:
                self.durations.clear()
                self.durations.append(t - self.start)
            self.finish = t
        cadence = None
        if key in UNITS and self.durations:
            cadence = round(60 / median(self.durations))
            text = f"{cadence} {UNITS[key]}/分钟　" + text
        return result(
            key,
            text,
            "full",
            event=key if done else None,
            cycle_start=self.start,
            cadence=cadence,
        )

    def pedal(self, t, p, h, L):
        bike = self.kind == "bike"
        # Phase is signed. A rise of the same foot on both sides of the
        # opposite peak counts one crank revolution, never two half strokes.
        a, b = ((p[i][1] - h[1]) / L for i in (15, 16))
        u, v = ((p[i][1] - h[1]) / L for i in (13, 14))
        posture = (
            (0.42 < (a + b) / 2 < 1.38 and min(u, v) < 0.54)
            if bike
            else ((a + b) / 2 > 1.10 and min(u, v) > 0.21)
        )
        if not posture:
            return self.stop("warmup", MACHINES[self.kind][-1])
        gap = 0.24 if bike else 0.12
        knee = 0.09 if bike else 0.035
        sign = (
            1
            if a - b > gap and u - v > knee
            else -1
            if b - a > gap and v - u > knee
            else 0
        )
        previous = self.recent_phase
        self.recent_phase = a - b
        if self.last_motion is not None:
            then, x, y = self.last_motion
            if abs(a - x) + abs(b - y) > (0.105 if bike else 0.07):
                self.last_motion = t, a, b
            elif t - then > 0.6:
                self.reset()
        if self.last_motion is None:
            self.last_motion = t, a, b
        if self.base:
            hip, size, side, aa, bb = self.base
            if (
                dist(h, hip) > (0.23 if bike else 0.34) * size
                or not 0.71 < L / size < 1.35
            ):
                return self.stop("warmup", "保持取景稳定，让双膝和脚踝入画")
            self.samples += 1
            if sign == -side and self.turn is None:
                # Both ankles must travel, in opposite directions.
                if (
                    min(side * (aa - a), side * (b - bb)) > gap * 0.50
                    and t - self.start >= 0.14
                    and self.samples >= 2
                ):
                    self.turn = t
                    self.opposite = a, b
                    self.neighbour = (
                        previous is not None and side * previous < gap * 0.45
                    )
                    self.hits = self.samples
                elif t - self.start > 0.95 and self.samples > 3:
                    self.reset()
            elif self.turn is not None and side * (a - b) < gap * 0.45:
                self.neighbour = True
            elif sign == side and self.turn is not None and self.neighbour:
                oa, ob = self.opposite
                if (
                    min(side * (a - oa), side * (ob - b)) > gap * 0.5
                    and t - self.turn >= 0.14
                    and self.samples - self.hits >= 2
                    and t - self.start >= (0.36 if bike else 0.52)
                ):
                    r = self.moving(t, "完成一" + UNITS[self.kind], True)
                    self.start = t
                    self.turn = None
                    self.samples = 0
                    self.base = h, L, sign, a, b
                    return r
            if self.base:
                if self.turn is not None:
                    return self.moving(t, "继续交替踩踏")
                elif self.durations:
                    return self.moving(t, "保持节奏")
        if sign and self.base is None:
            self.start = t
            self.base = h, L, sign, a, b
        return result("warmup", "左右交替踩踏，完成整周期后计数", "full")

    def lift(self, t, p, h, L, ready, far, visible):
        key = self.kind
        if self.base is None:
            if ready:
                self.home += 1
                if self.home >= 2:
                    self.base = h, L, p
                    self.sides = visible
                    self.start = t
            else:
                self.home = 0
            return result("warmup", MACHINES[key][-1])
        hip, size, ref = self.base
        self.sides &= visible
        if not self.sides or not 0.71 < L / size < 1.36:
            return self.stop("warmup", "保持同侧关节入画，再回到起始位置")
        shift = dist(hip, h) / size
        if key == "erg":
            if any(dist(p[j + 10], ref[j + 10]) > 0.23 * size for j in self.sides):
                return self.stop("warmup", "保持脚部稳定，拍全滑座行程")
            far = far and abs(h[0] - hip[0]) > 0.29 * size
            ready = ready and shift < 0.23
        elif (
            shift > 0.23
            or key == "leg_ext"
            and any(dist(p[j + 8], ref[j + 8]) > 0.22 * size for j in self.sides)
        ):
            return self.stop("warmup", "坐稳后重新开始")
        if self.turn is None:
            if ready:
                self.start = t
                self.home = 0
                self.hits = 0
                self.base = h, L, p
                self.sides = visible
                return result("warmup", CUES[key][0])
            self.home = 0
            self.hits = self.hits + 1 if far else 0
            if self.hits >= 2 and t - self.start >= 0.19:
                self.turn = t
            elif t - self.start < 0.12:
                return result("warmup", CUES[key][0], "full")
        else:
            self.home = self.home + 1 if ready else 0
            if self.home >= 2 and t - self.turn >= 0.18 and t - self.start >= 0.52:
                r = self.moving(t, "已完成", True)
                self.turn = None
                self.start = t
                self.base = h, L, p
                self.sides = visible
                self.hits = self.home = 0
                return r
        return self.moving(t, CUES[key][int(self.turn is not None)])


class AutoBike:
    """Require an actual two-dimensional pedal loop and a stable grip in auto mode."""

    def __init__(self):
        self.bike = Gym("bike")
        self.path = deque()
        self.confirmed = False

    def clear(self):
        self.bike.reset()
        self.path.clear()
        self.confirmed = False

    def feed(self, t, rows, other):
        if (
            other["event"]
            or other["action"]
            in (
                "handoff",
                "gap",
                "multiple",
                "stale",
                "paused",
                "walk",
                "plank",
                "floor_transition",
                "reacquire",
                "burpee",
                "air",
                "bounce",
                "pushup",
                "support",
                "knee_push",
                "situp",
                "squat",
                "sumo",
                "jumping_jack",
            )
            or len(rows) != 1
            or rows[0].get("fresh", True) is not True
        ):
            self.clear()
            return
        raw = rows[0].get("keypoints")
        if not isinstance(raw, (tuple, list)) or len(raw) != 17:
            self.clear()
            return
        p = [point(q) for q in raw]
        if not all(p[i] for i in (5, 6, 9, 10, 11, 12, 13, 14, 15, 16)):
            self.clear()
            return
        h = midpoint(p[11], p[12])
        s = midpoint(p[5], p[6])
        L = dist(s, h)
        if (
            L < 22
            or abs(s[0] - h[0]) < 0.145 * L
            or max(p[9][1], p[10][1]) > h[1] + 0.13 * L
            or min(p[9][1], p[10][1]) < s[1] - 0.15 * L
        ):
            self.clear()
            return
        candidate = self.bike.feed(t, rows)
        start = self.bike.start
        if start is None:
            self.clear()
            return
        x, y = [(p[15][i] - p[16][i]) / L for i in (0, 1)]
        self.path.append((t, x, y, p[9], p[10]))
        cut = candidate.get("cycle_start", start)
        while self.path and self.path[0][0] < cut:
            self.path.popleft()
        if not candidate.get("event"):
            if candidate.get("cadence") is None:
                self.confirmed = False
            if self.confirmed and candidate["action"] == "bike":
                return candidate
            return
        loop = list(self.path)
        self.path = deque([loop[-1]])
        # Signed polygon area rejects straight up/down stepping, swaying and
        # simultaneous lifts even when feet have large vertical excursions.
        area = (
            abs(
                sum(
                    a[1] * b[2] - a[2] * b[1] for a, b in zip(loop, loop[1:] + loop[:1])
                )
            )
            / 2
        )
        grip = max(dist(v[i], loop[0][i]) for v in loop for i in (3, 4))
        self.confirmed = (
            len(loop) >= 6
            and area > 0.15
            and grip < 0.27 * L
            and max(v[1] for v in loop) - min(v[1] for v in loop) > 0.32
            and max(v[0] - u[0] for u, v in zip(loop, loop[1:])) < 0.24
        )
        if self.confirmed:
            return candidate
        self.bike.durations.clear()
        self.bike.finish = None
