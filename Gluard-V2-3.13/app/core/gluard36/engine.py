"""Single-person motion rules derived from Gluard A. No I/O, network or ML in this module."""

from collections import deque
from dataclasses import dataclass
from math import acos, degrees, hypot, isfinite, log
from statistics import median

from .arm_cycles import ArmCycles

NAMES = {
    "stand": "站立",
    "still": "基本静止",
    "move": "身体移动",
    "walk": "走动",
    "arm_raise": "抬手",
    "both_arms": "双手抬起",
    "squat": "深蹲样动作",
    "jumping_jack": "开合跳样动作",
    "bounce": "双脚弹跳",
    "pushup": "俯卧撑样动作",
    "support": "水平支撑",
    "curl": "弯举样动作",
    "curl_ready": "弯举准备",
    "unknown": "其他动作",
    "warmup": "采集中",
    "gap": "画面中断",
    "empty": "未检测到人",
    "multiple": "多人入画",
    "occluded": "身体被遮挡",
    "bad_view": "姿态不适用",
    "stale": "关节点未更新",
    "handoff": "轨迹切换",
    "reacquire": "重新定位中",
    "low_rate": "采样不足",
}
MAX_GAP = 0.55
MIN_VIS = 0.5


def angle(a, b, c):
    x, y = a[0] - b[0], a[1] - b[1]
    u, v = c[0] - b[0], c[1] - b[1]
    den = hypot(x, y) * hypot(u, v)
    if den < 1e-6:
        raise ValueError("degenerate limb")
    return degrees(acos(max(-1, min(1, (x * u + y * v) / den))))


def point(k):
    try:
        x, y, v = (float(k[n]) for n in ("pixel_x", "pixel_y", "vis"))
        if all(map(isfinite, (x, y, v))) and MIN_VIS <= v <= 1:
            return x, y
    except (KeyError, ValueError, TypeError, OverflowError):
        pass
    return None


def midpoint(a, b):
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


@dataclass
class Frame:
    t: float
    x: float
    y: float
    L: float
    wrists: tuple
    legs: bool = False
    knees: tuple = ()
    height: float = 0
    feet: float = 0
    separation: float = 0
    foot_y: tuple = ()
    foot_x: tuple = ()

    @property
    def hands(self):
        return None not in self.wrists

    @property
    def straight(self):
        return self.legs and min(self.knees) >= 150


def observe(t, person):
    k = person.get("keypoints")
    if not isinstance(k, (list, tuple)) or len(k) != 17:
        return None, "occluded"
    p = [point(j) for j in k]
    if any(p[i] is None for i in (5, 6, 11, 12)):
        return None, "occluded"
    sx, sy = midpoint(p[5], p[6])
    x, y = midpoint(p[11], p[12])
    L = hypot(x - sx, y - sy)
    if L < 20 or y - sy < 0.60 * L:
        return None, "bad_view"
    wrists = tuple((p[i - 4][1] - p[i][1]) / L if p[i] else None for i in (9, 10))
    f = Frame(t, x, y, L, wrists)
    if all(p[i] for i in range(13, 17)):
        try:
            f.knees = tuple(angle(p[i], p[i + 2], p[i + 4]) for i in (11, 12))
            f.foot_y = (p[15][1], p[16][1])
            f.foot_x = tuple(sorted([p[15][0], p[16][0]]))
            f.height = (sum(f.foot_y) / 2 - y) / L
            f.feet = abs(p[15][0] - p[16][0]) / L
            f.separation = ((p[15][0] - p[11][0]) - (p[16][0] - p[12][0])) / L
            f.legs = f.height > 0.15
        except ValueError:
            pass
    return f, None


def span(seq):
    v = list(seq)
    return max(v) - min(v) if v else 0.0


def flips(values, minimum=0.16):
    signs = []
    for v in values:
        if abs(v) >= minimum:
            sign = 1 if v > 0 else -1
            if not signs or signs[-1] != sign:
                signs.append(sign)
    return max(len(signs) - 1, 0)


class Session:
    """One person, one run. Start a new instance if the participant changes."""

    def __init__(self, mode="auto"):
        if mode not in ("auto", "rope", "curl"):
            raise ValueError("mode")
        self.mode = mode
        self.max_bounce_gap = 0.14
        self.t = self.track = None
        self.counts = dict(squat=0, jumping_jack=0, bounce=0, pushup=0, curl=0)
        self.arms = ArmCycles()
        self._reset()

    def _reset(self):
        self.q = deque()
        self.stamps = deque()
        self.arms.reset()
        self.jack = self.squat = self.jump = self.raised_at = self.finished = None

    def _result(self, action, f=None, phase="", event=None, detail=""):
        if event:
            self.counts[event] += 1
            self.finished = (self.t, action, phase)
        quality = "paused"
        values = {}
        if f:
            quality = "full" if f.legs and f.hands else ("legs" if f.legs else "upper")
            values = dict(
                knee_deg=round(sum(f.knees) / 2, 1) if f.legs else None,
                wrist_height=[round(x, 2) if x is not None else None for x in f.wrists],
                ankle_width=round(f.feet, 2) if f.legs else None,
            )
        return dict(
            action=action,
            label=NAMES[action],
            phase=phase,
            detail=detail,
            event=event,
            counts=self.counts.copy(),
            quality=quality,
            features=values,
        )

    def _pause(self, reason):
        self._reset()
        return self._result(reason)

    def _timed(self, r):
        """A cycle spans the last ready sample to the first returned sample.
        Estimate state changes at the midpoints between bracketing samples.
        Short bounces lack a reliable return window, so retain raw times.
        """
        start = r.get("cycle_start")
        if start is not None and r["event"] != "bounce":
            times = [x for x in self.stamps if x >= start]
            if len(times) >= 3 and times[0] == start:
                r["cycle_start"] = (times[0] + times[1]) / 2
                r["cycle_end"] = (times[-2] + times[-1]) / 2
        return r

    def push(self, t, persons):
        self_result = self._step(t, persons)
        return self._timed(self_result)

    def _step(self, t, persons):
        if not isfinite(t) or self.t is not None and t <= self.t:
            raise ValueError("timestamps must strictly increase")
        dt = 0 if self.t is None else t - self.t
        self.t = t
        if len(persons) != 1:
            return self._pause("empty" if not persons else "multiple")
        person = persons[0]
        if person.get("fresh", True) is not True:
            return self._pause("stale")
        tid = person.get("track_id")
        if tid is not None and tid != self.track:
            old = self.track
            self.track = tid
            if old is not None:
                return self._pause("handoff")
        if dt > MAX_GAP:
            return self._pause("gap")
        self.stamps.append(t)
        while self.stamps and t - self.stamps[0] > 6.1:
            self.stamps.popleft()
        f, reason = observe(t, person)
        if self.mode == "curl" or (self.mode == "auto" and reason == "bad_view"):
            keys = person.get("keypoints", [])
            if not isinstance(keys, (tuple, list)) or len(keys) != 17:
                return self._pause("occluded")
            new = self.arms.push(
                t,
                [point(k) for k in keys],
                "curl" if self.mode == "curl" else "pushup",
                angle,
            )
            self.jack = self.squat = self.jump = self.finished = self.raised_at = None
            self.q.clear()
            if new:
                action, phase, start, deg = new
                result = self._result(
                    action, phase=phase, event=action if start is not None else None
                )
                result.update(quality="upper", features={"elbow_deg": deg})
                if start is not None:
                    result["cycle_start"] = start
                return result
            return self._pause(reason or "occluded")
        self.arms.reset()
        if reason:
            return self._pause(reason)
        if not f.legs and not f.hands:
            return self._pause("occluded")
        if self.q:
            p = self.q[-1]
            # Torso foreshortening is common when bending to the floor.
            # Discard an incomplete cycle, never infer identity from scale.
            moved = hypot(f.x - p.x, f.y - p.y) > 1.25 * max(f.L, p.L)
            if moved or abs(log(f.L / p.L)) > 0.66:
                if moved and person.get("bbox") is None and abs(log(f.L / p.L)) <= 0.66:
                    return self._pause("handoff")
                return self._pause("reacquire")
        self.q.append(f)
        while self.q and t - self.q[0].t > 2.4:
            self.q.popleft()
        if self.mode == "rope":
            return self._bounce(f, dt)
        jack = self._jack(f)
        if jack:
            self.squat = self.raised_at = None
            return jack
        squat = self._squat(f)
        if squat:
            self.raised_at = None
            return squat
        # Display a brief return phase. Only the completion frame emits an event.
        if self.finished and t - self.finished[0] < 0.36 and f.legs and f.straight:
            _, action, phase = self.finished
            if action != "jumping_jack" or f.hands:
                return self._result(action, f, phase)
        return self._daily(f)

    def _jack(self, f):
        # Both hands and feet must reach the open pose on the same sample.
        if not f.legs or not f.hands:
            self.jack = None
            return None
        closed = max(f.wrists) < -0.30 and f.feet < 0.64 and f.straight
        if self.jack:
            base, opened = self.jack
            dt = f.t - base.t
            if (
                dt > 5.0
                or abs(f.x - base.x) > 0.55 * base.L
                or (
                    abs(log(f.L / base.L)) > 0.32
                    and not (
                        abs(log(f.L / base.L)) < 0.42
                        and f.straight
                        and min(f.wrists) > 0.08
                        and f.feet > base.feet + 0.25
                        and abs(f.y - base.y) < 0.28 * base.L
                    )
                )
                or min(f.knees) < 120
            ):
                self.jack = None
            elif opened is not None:
                if not closed:
                    return self._result("jumping_jack", f, "等待合拢")
                # Keep the open phase briefly if the ankles are still converging.
                if (
                    abs(f.y - base.y) > 0.27 * base.L
                    or max(abs(x - y) for x, y in zip(f.foot_x, base.foot_x))
                    > 0.31 * base.L
                ) and f.t - opened < 0.50:
                    return self._result("jumping_jack", f, "等待落稳")
                self.jack = (f, None)
                # A landing in a different position can be a lateral step or
                # a change of subject. Do not stitch it onto the earlier jump.
                if (
                    max(abs(x - y) for x, y in zip(f.foot_x, base.foot_x))
                    > 0.31 * base.L
                    or abs(f.y - base.y) > 0.27 * base.L
                ):
                    return None
                if dt >= 0.32 and f.t - opened >= 0.08:
                    return dict(
                        self._result("jumping_jack", f, "合拢完成", "jumping_jack"),
                        cycle_start=base.t,
                    )
            elif dt >= 0.12:
                # A peak plus its neighbour, in either order, withstands one bad
                # frame and allows for sampling on either side of the peak.
                prev = self.q[-2]

                def open_level(a):
                    if not (a.legs and a.hands) or min(a.knees) < 120:
                        return 0
                    # A single side step must not count as an open jack.
                    left = (base.foot_x[0] - a.foot_x[0]) / base.L
                    right = (a.foot_x[1] - base.foot_x[1]) / base.L
                    if (
                        min(a.wrists) > 0.18
                        # Use the same ruler for both foot spans. A brief
                        # change in torso projection must not shrink the jump.
                        and a.feet * a.L / base.L >= max(0.72, base.feet + 0.34)
                        and min(left, right) > 0.10
                    ):
                        return 2
                    return int(min(a.wrists) > -0.50 and a.feet > base.feet + 0.13)

                if open_level(prev) + open_level(f) >= 3:
                    self.jack = (base, f.t)
                    return self._result("jumping_jack", f, "双手上举、双脚分开")
        if closed:
            self.jack = (f, None)
        return None

    def _squat(self, f):
        # Compare hip-to-ankle height with a recent standing reference.
        if not f.legs:
            self.squat = None
            return None
        if self.squat:
            base, bottom = self.squat
            dt = f.t - base.t
            drop = (base.height * base.L - f.height * f.L) / base.L
            if (
                dt > 6
                or abs(f.x - base.x) > 0.53 * base.L
                or abs(f.feet - base.feet) > 0.40
                or abs(log(f.L / base.L)) > 0.43
                or abs(f.knees[0] - f.knees[1]) > 42
            ):
                self.squat = None
            elif bottom is not None:
                if f.straight and drop < 0.17:
                    self.squat = (f, None)
                    if dt >= 0.42 and f.t - bottom >= 0.12:
                        return dict(
                            self._result("squat", f, "起身完成", "squat"),
                            cycle_start=base.t,
                        )
                elif not f.straight:
                    return self._result(
                        "squat", f, "低位" if max(f.knees) < 125 else "起身中"
                    )
            elif dt >= 0.18:

                def depth(a):
                    if not a.legs or abs(a.knees[0] - a.knees[1]) > 42:
                        return 0
                    d = (base.height * base.L - a.height * a.L) / base.L
                    if (
                        max(a.knees) <= 123
                        and d >= 0.23
                        and a.y - base.y > 0.15 * base.L
                        and abs(sum(a.foot_y) - sum(base.foot_y)) < 0.32 * base.L
                    ):
                        return 2
                    return int(max(a.knees) < 155 and d > 0.08)

                if depth(self.q[-2]) + depth(f) >= 3:
                    self.squat = (base, f.t)
                    return self._result("squat", f, "下蹲到位")
        if f.straight:
            self.squat = (f, None)
        return None

    def _daily(self, f):
        # Use recent displacement and alternating leg positions, not a single stride.
        raised = f.hands and max(f.wrists) > 0.15
        if raised and self.raised_at is None:
            self.raised_at = f.t
        if not raised:
            self.raised_at = None
        if len(self.q) < 3 or f.t - self.q[0].t < 0.40:
            return self._result("warmup", f)
        short = [p for p in self.q if f.t - p.t <= 0.75]
        recent = [p for p in self.q if f.t - p.t <= 1.55]
        L = median(p.L for p in short)
        moving = (
            span(p.x for p in short) / L > 0.16 or span(log(p.L) for p in short) > 0.13
        )
        raised_long = raised and f.t - self.raised_at >= 0.14
        if moving and f.legs:
            walk = list(self.q)
            for i in range(len(walk) - 1, -1, -1):
                if not walk[i].legs:
                    walk = walk[i + 1 :]
                    break
            if (
                len(walk) >= 5
                and all(p.legs for p in walk)
                and f.t - walk[0].t >= 0.85
                and abs(f.x - walk[0].x) > 0.48 * L
                and flips(p.separation for p in walk) >= 2
                and span(p.separation for p in recent if p.legs) > 0.36
            ):
                return self._result("walk", f, detail="横向移动，双腿交替")
        if raised_long:
            if min(f.wrists) > 0.15:
                return self._result("both_arms", f, detail="双腕高于肩部")
            return self._result("arm_raise", f, detail="单腕高于肩部")
        if moving:
            return self._result("move", f, detail="位移或远近变化，步态未确认")
        hands = all(p.hands for p in short)
        legs = all(p.legs for p in short)
        upper = hands and max(span(p.wrists[i] for p in short) for i in (0, 1)) > 0.25
        lower = legs and (
            span(p.feet for p in short) > 0.22
            or max(span(p.knees[i] for p in short) for i in (0, 1)) > 16
        )
        if upper or lower or span(p.y for p in short) / L > 0.105:
            area = (
                "上下肢"
                if upper and lower
                else ("上肢" if upper else ("下肢" if lower else "躯干"))
            )
            return self._result("unknown", f, detail=area + "活动，动作未确认")
        if legs and all(p.straight for p in short):
            return self._result("stand", f)
        return self._result("still", f, detail="可见部位变化较小")

    def _bounce(self, f, dt):
        # Optional original rope mode: only detects repeated two-foot bounces.
        if not f.legs:
            return self._pause("occluded")
        if dt > self.max_bounce_gap:
            return self._pause("low_rate")
        if self.jump:
            base, up = self.jump
            lifted = [(a - b) / base.L for a, b in zip(base.foot_y, f.foot_y)]
            hip = (base.y - f.y) / base.L
            if (
                f.t - base.t > 1.1
                or abs(f.x - base.x) > 0.26 * base.L
                or abs(log(f.L / base.L)) > 0.21
                or min(f.knees) < 125
            ):
                self.jump = None
            elif up is not None:
                if max(lifted) < 0.05 and hip < 0.06:
                    self.jump = (f, None)
                    if f.t - base.t >= 0.18 and f.t - up >= 0.05:
                        return dict(
                            self._result("bounce", f, "落地完成", "bounce"),
                            cycle_start=base.t,
                        )
                else:
                    return self._result("bounce", f, "腾起")
            elif min(lifted) > 0.105 and hip > 0.09:
                self.jump = (base, f.t)
                return self._result("bounce", f, "腾起")
            elif hip < 0.015:
                self.jump = (f, None)
        if self.jump is None and f.straight:
            self.jump = (f, None)
        return self._result("stand" if len(self.q) > 3 else "warmup", f)
