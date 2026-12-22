"""Condition measured coordinates only. Original image and raw skeleton stay aligned."""

from math import atan2, sin, cos, dist, degrees
from statistics import median
from collections import deque
from .engine import point, midpoint
from .daily import joint


class PhonePose:
    def __init__(self):
        self.prev = self.last = self.roll = None
        self.cal = deque()
        self.track = None
        self.origin = (0.0, 0.0)
        self.status = "请站直约一秒"

    def feed(self, t, rows):
        if len(rows) != 1 or rows[0].get("fresh", True) is not True:
            self.prev = None
            self.cal.clear()
            return rows
        row = rows[0]
        keys = row.get("keypoints", [])
        if not isinstance(keys, (list, tuple)) or len(keys) != 17:
            self.prev = None
            return rows
        pts = [point(k) for k in keys]
        if not all(pts[i] for i in (5, 6, 11, 12)):
            self.prev = None
            self.cal.clear()
        dt = 0 if self.last is None else t - self.last
        self.last = t
        if not 0 < dt <= 0.19 or self.track != row.get("track_id"):
            self.prev = None
            self.cal.clear()
        self.track = row.get("track_id")
        if all(pts[i] for i in (5, 6, 11, 12)):
            s = midpoint(pts[5], pts[6])
            h = midpoint(pts[11], pts[12])
            L = max(20, dist(s, h))
            if self.roll is None:
                if (
                    all(pts[13:])
                    and min(
                        joint(pts[i], pts[i + 2], pts[i + 4]) or 0 for i in (11, 12)
                    )
                    > 149
                ):
                    f = midpoint(pts[15], pts[16])
                    a = atan2(s[0] - f[0], f[1] - s[1])
                    if (
                        abs(a) < 0.49
                        and f[1] - s[1] > 1.85 * L
                        and abs(atan2(s[0] - h[0], h[1] - s[1]) - a) < 0.13
                        and dist(pts[5], pts[6]) > 0.4 * L
                        and dist(pts[15], pts[16]) < 1.03 * L
                    ):
                        self.cal.append((t, a, h, dist(pts[15], pts[16]) / L))
                    else:
                        self.cal.clear()
                else:
                    self.cal.clear()
                while self.cal and t - self.cal[0][0] > 0.96:
                    self.cal.popleft()
                if len(self.cal) >= 6 and t - self.cal[0][0] > 0.66:
                    angles = [c[1] for c in self.cal]
                    if (
                        max(angles) - min(angles) < 0.081
                        and max(q[3] for q in self.cal) - min(q[3] for q in self.cal)
                        < 0.23
                        and max(dist(h, c[2]) for c in self.cal) < 0.115 * L
                    ):
                        self.origin = h
                        self.roll = median(angles)
                        if abs(self.roll) < 0.035:
                            self.roll = 0.0
                        self.status = f"倾斜校正 {abs(degrees(self.roll)):.0f}°"
            if (
                self.prev
                and all(self.prev[i] for i in (11, 12))
                and dist(h, midpoint(self.prev[11], self.prev[12])) < 0.43 * L
            ):
                for i, q in enumerate(pts):
                    old = self.prev[i]
                    if q and old:
                        # Smooth small jitter, keep rapid movements responsive.
                        speed = dist(q, old) / L
                        alpha = min(1.0, dt / (dt + 0.048) + min(0.6, speed * 3.5))
                        pts[i] = tuple(a + alpha * (b - a) for a, b in zip(old, q))
            self.prev = pts
        a = -(self.roll or 0.0)
        c, z = cos(a), sin(a)
        out = []
        for k, q in zip(keys, pts):
            if q:
                ox, oy = self.origin
                x, y = q[0] - ox, q[1] - oy
                out.append(
                    dict(k, pixel_x=ox + c * x - z * y, pixel_y=oy + z * x + c * y)
                )
            else:
                out.append(k)
        # Box-relative measurements must use the original pixel axes.
        return [dict(row, keypoints=out, camera_points=keys)]
