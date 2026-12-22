"""Supplementary camera evidence for low bounces and a seated-start sit-up."""

from math import dist
from .motion36 import SideSupport
from .training import view
from .engine import point, MAX_GAP
from .daily import joint


def completion(action, start):
    return dict(
        action=action,
        event=action,
        cycle_start=start,
        camera_cycle=True,
        phase="完成",
        quality="full",
        detail="",
    )


class SeatedReturn:
    """Seated to supine to seated. Do not mix with the normal supine-start cycle."""

    def __init__(self):
        self.home = None
        self.last = None
        self.low = None
        self.wide = 0
        self.expanded_at = float("-inf")
        self.flat_candidate = None
        self.recent_home = None
        self.streak = 0
        self.up = 0

    def observe(self, t, v, width):
        if self.home and (t - self.last > MAX_GAP or t - self.home[0] > 8):
            self.__init__()
        if v is None:
            return
        self.last = t
        seated = (
            v.vertical > 0.73
            and v.leg < 125
            and v.relkn < -0.22
            and abs(v.relfoot) < 0.56
            and not v.load
            and abs(v.f[0] - v.h[0]) > 0.65 * v.L
        )
        if not self.home:
            # Oblique cameras can see a bent-knee sitter below the normal
            # upright cutoff. Only arm the detector, never count this as a return.
            inclined = (
                v.vertical > 0.65
                and v.leg < 100
                and v.relkn < -0.4
                and abs(v.relfoot) < 0.35
                and abs(v.f[0] - v.h[0]) > 0.9 * v.L
                and not v.load
            )
            if seated or inclined:
                self.home = (t, v, width)
            return
        start, b, w = self.home
        L = b.L
        if v.ready or v.floor or abs(v.h[0] - b.h[0]) > 1.5 * L or v.relfoot > 0.85:
            self.__init__()
            return
        if self.low is None:
            if seated:
                # The first part of a descent can still pass the seated test.
                # Keep a compact, upright reference briefly, without extending
                # the measured interval into the preceding rest.
                if (
                    self.recent_home is None
                    or t - self.recent_home[0] > 0.48
                    or width <= self.recent_home[2]
                ):
                    self.recent_home = (t, v, width)
                self.home = (t, v, width)
                self.flat_candidate = None
                self.expanded_at = float("-inf")
                self.streak = self.wide = 0
                return
            # A sustained expansion of the same box corroborates a brief
            # supine sample when ankles swap sides at the bottom.
            compact_width = self.recent_home[2] if self.recent_home else w
            self.wide = self.wide + 1 if width > 1.32 * compact_width else 0
            if self.wide >= 2:
                self.expanded_at = t
            displaced = (
                not v.load
                and v.relkn < 0.02
                and abs(v.relfoot) < 0.75
                and width > 1.12 * w
                and (v.s[1] - b.s[1]) > 0.40 * L
                and abs(v.s[0] - b.s[0]) > 0.65 * L
                and (v.s[0] - v.h[0]) * (b.f[0] - b.h[0]) < 0
                and dist(v.f, b.f) < 1.14 * max(L, v.L)
            )
            flat = displaced and abs(v.vertical) < 0.36
            if flat:
                self.flat_candidate = v
            self.streak = self.streak + 1 if flat else 0
            strong = (
                t - self.expanded_at < 0.52
                and abs(v.vertical) < 0.32
                and abs(v.s[0] - b.s[0]) > 0.78 * L
                and v.s[1] - b.s[1] > 0.48 * L
            )
            # Confirm a brief bottom either before or after the box expands.
            # Ignore left/right pose flips; never infer a rep from a box alone.
            backed = (
                self.flat_candidate is not None
                and self.wide >= 2
                and t - self.flat_candidate.t <= 0.32
            )
            # A foreshortened low pose can still have a substantial tilt.
            # Require a sustained expansion and a large shoulder excursion
            # from the last compact pose, with the feet on the original side.
            ref = self.recent_home[1] if self.recent_home else b
            edge = (
                self.wide >= 3
                and not v.load
                and abs(v.vertical) < 0.44
                and v.relkn < -0.25
                and abs(v.relfoot) < 0.6
                and abs(v.s[0] - ref.s[0]) > ref.L
                and v.s[1] - ref.s[1] > 0.25 * ref.L
                and (v.s[0] - v.h[0]) * (b.f[0] - b.h[0]) < 0
                and dist(v.f, b.f) < 0.8 * max(L, v.L)
            )
            if (
                self.streak >= 2 or (flat and strong) or backed or edge
            ) and t - start > 0.22:
                self.flat = self.flat_candidate if backed else v
                self.low = self.flat.t
            return
        self.up = (
            self.up + 1
            if seated
            and dist(v.h, b.h) < 1.00 * max(L, self.flat.L)
            and dist(v.f, b.f) < 1.10 * max(L, self.flat.L)
            and (v.f[0] - v.h[0]) * (b.f[0] - b.h[0]) > 0
            and self.flat.s[1] - v.s[1] > 0.24 * L
            and width < 1.42 * w
            else 0
        )
        if self.up >= 2 and t - self.low >= 0.20:
            self.__init__()
            self.home = t, v, width
            self.last = t
            return completion("situp", start)
        return dict(
            action="situp",
            event=None,
            quality="full",
            phase="腹部发力，回到坐姿",
            detail="",
            cycle_start=start,
        )


class Rhythm:
    """Require repeated, regular whole-torso lifts with wide swinging wrists.
    Do not call a single small rise a jump or infer the presence of a rope.
    """

    def __init__(self):
        self.base = self.high = self.last = self.period = None

    def observe(self, t, v):
        if (
            not v
            or not v.both
            or not v.w
            or not v.p[9]
            or not v.p[10]
            or v.width > 0.58
            or v.leg < 151
            or v.vertical < 0.84
            or v.relfoot < 0.85
            or abs(v.p[9][0] - v.p[10][0]) < 1.02 * v.L
            or min(v.p[9][1], v.p[10][1]) < v.s[1] + 0.20 * v.L
        ):
            self.__init__()
            return
        if self.base and (
            t - self.base.t > 0.82 or abs(v.h[0] - self.base.h[0]) > 0.28 * v.L
        ):
            self.__init__()
        if not self.base:
            self.base = v
            return
        b = self.base
        if not self.high:
            if b.s[1] - v.s[1] > 0.082 * b.L and b.h[1] - v.h[1] > 0.045 * b.L:
                self.high = v
            elif v.s[1] >= b.s[1]:
                self.base = v
            return
        if self.high.s[1] > v.s[1]:
            self.high = v
        if (
            v.s[1] - self.high.s[1] < 0.071 * b.L
            or v.h[1] - self.high.h[1] < 0.033 * b.L
        ):
            return
        last = self.last
        self.last = t
        self.base = v
        self.high = None
        if last is None or not 0.23 <= t - last <= 0.68:
            self.period = None
            return
        dt = t - last
        old = self.period
        self.period = dt
        if old and 0.65 <= dt / old <= 1.52:
            return completion("air", last)


class FrontSupport:
    """End-on view: use arm extension and shoulder descent relative to the box.
    Never infer a low phase from a missing detection or a scale change alone.
    """

    def __init__(self):
        self.start = self.bottom = self.last = self.anchor = None
        self.hits = 0

    def observe(self, t, row):
        if self.last is not None and t - self.last > MAX_GAP:
            self.__init__()
        if row is None:
            self.hits = 0
            return
        x, y, u, v = row["bbox"]
        width = u - x
        raw = row.get("camera_points", row.get("keypoints", ()))
        if width < 40 or not 0.64 < (v - y) / width < 1.38 or len(raw) != 17:
            self.__init__()
            return
        center = (x + u) / 2
        if self.anchor:
            cx, by, w = self.anchor
            if (
                abs(center - cx) > 0.27 * w
                or abs(by - v) > 0.19 * w
                or not 0.69 < width / w < 1.45
                or t - self.start > 5
            ):
                self.__init__()
        p = [point(q) for q in raw]
        if not all(p[5:11]):
            # Only corroborate an already observed two-arm return. A missing
            # joint cannot start a cycle or establish the bottom or first high.
            if (
                self.hits
                and self.bottom is not None
                and t - self.last <= 0.20
                and p[5]
                and p[6]
                and (v - (p[5][1] + p[6][1]) / 2) > 0.72 * width
                and any(
                    (joint(p[i], p[i + 2], p[i + 4]) or 0) >= 138
                    and p[i + 4][1] - p[i][1] > 0.45 * width
                    for i in (5, 6)
                )
                and t - self.bottom >= 0.17
                and t - self.start >= 0.48
            ):
                start = self.start
                self.__init__()
                return completion("pushup", start)
            self.hits = 0
            return
        angles = [joint(p[i], p[i + 2], p[i + 4]) for i in (5, 6)]
        if not all(angles):
            return
        self.last = t
        shoulder = (p[5][1] + p[6][1]) / 2
        rise = (v - shoulder) / width
        reach = max(q[1] - shoulder for q in p[9:11]) / width
        high = (
            rise > 0.69
            and reach > 0.35
            and min(angles) > 124
            and max(angles) > 143
            and abs(p[9][0] - p[10][0]) > 0.26 * width
        )
        if self.bottom is None:
            if high:
                self.start = t
                self.anchor = center, v, width
            elif (
                self.start is not None
                and t - self.start >= 0.18
                and rise < 0.47
                and -0.12 < reach < 0.28
                and min(angles) < 107
                and (v - y) / width < 1.05
                and width > 1.04 * self.anchor[2]
            ):
                self.bottom = t
                self.hits = 0
            return
        self.hits = self.hits + 1 if high else 0
        if self.hits >= 2 and t - self.bottom >= 0.17 and t - self.start >= 0.48:
            start = self.start
            self.__init__()
            self.start = self.last = t
            self.anchor = center, v, width
            return completion("pushup", start)
        return dict(
            action="pushup",
            event=None,
            quality="upper",
            phase="屈肘已到位，推起并伸直手臂",
            detail="",
            cycle_start=self.start,
        )


class CameraCycles:
    def __init__(self):
        self.support = FrontSupport()
        self.seat = SeatedReturn()
        self.rhythm = Rhythm()
        self.side = SideSupport()

    def feed(self, t, rows, r):
        if (
            len(rows) != 1
            or not rows[0].get("bbox")
            or rows[0].get("fresh", True) is not True
        ):
            self.rhythm = Rhythm()
            if rows:
                self.side = SideSupport()
            if not rows:
                self.seat.observe(t, None, 0)
                self.support.observe(t, None)
            else:
                self.seat = SeatedReturn()
                self.support = FrontSupport()
            return
        if r["event"] or r["action"] in (
            "handoff",
            "gap",
            "reacquire",
            "floor_transition",
            "air",
            "jumping_jack",
            "plank",
            "burpee",
        ):
            self.__init__()
            return
        v = view(rows, t)
        x, _, u, _ = rows[0]["bbox"]
        side = self.side.feed(t, v)
        if side:
            self.seat = SeatedReturn()
            self.support = FrontSupport()
            return side
        if r["action"] == "pushup" and self.support.bottom is None:
            return
        seated = self.seat.observe(t, v, u - x)
        if seated:
            self.support = FrontSupport()
            return seated
        return self.support.observe(t, rows[0]) or self.rhythm.observe(t, v)
