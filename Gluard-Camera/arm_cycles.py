"""Single-person arm cycles. Only COCO points and timestamps, no new weights."""

from math import hypot, log


class ArmCycles:
    def __init__(self):
        self.reset()

    def reset(self):
        self.kind = None
        self.base = None
        self.flex = None
        self.bottom = None
        self.seen_arm = None

    def push(self, t, p, kind, angle):
        # Keep floor work independent of standing gestures. Use the supported
        # arm with the larger angle change when the far arm is foreshortened.
        floor = kind == "pushup"
        if kind != self.kind:
            self.reset()
            self.kind = kind
        if not all(p[i] for i in (5, 6, 11, 12)):
            self.reset()
            return None

        def mid(i):
            return tuple((a + b) * 0.5 for a, b in zip(p[i], p[i + 1]))

        sx, sy = mid(5)
        hx, hy = mid(11)
        L = hypot(hx - sx, hy - sy)
        if (
            L < 20
            or (floor and abs(hy - sy) > 0.59 * L)
            or (not floor and hy - sy < 0.75 * L)
        ):
            self.reset()
            return None
        angles = {}
        for i in (5, 6):
            if not (p[i + 2] and p[i + 4]):
                continue
            if not floor and p[i + 2][1] - p[i][1] < 0.21 * L:
                continue
            try:
                angles[i] = angle(p[i], p[i + 2], p[i + 4])
            except ValueError:
                pass
        if not angles:
            self.reset()
            return None
        if floor:
            if not any(p[i] for i in (13, 14, 15, 16)):
                self.reset()
                return None
            if len(angles) == 1:
                i = next(iter(angles))
                # Occluded far arm: require one complete same-side chain to a
                # visible leg and the near wrist underneath the shoulder.
                if (
                    not p[i + 8]
                    or not p[i + 10]
                    or abs(p[i + 10][0] - sx) < 1.24 * L
                    or abs(p[i + 4][0] - p[i][0]) > 0.70 * L
                ):
                    self.reset()
                    return None
                wx, wy = p[i + 4]
            else:
                wx, wy = mid(9)
            height = (wy - sy) / L
            if height < 0.05 or abs(wx - sx) > 1.1 * L:
                self.reset()
                return None
            extended = (
                height > 0.75
                and max(angles.values()) >= 149
                and min(angles.values()) >= 118
            )
            low = {i for i, a in angles.items() if a <= 109 and height < 0.72}
        else:
            extended = any(
                a >= 148 and p[i + 4][1] - p[i][1] > 0.60 * L for i, a in angles.items()
            )
            low = {
                i
                for i, a in angles.items()
                if a < 63 and -0.16 < (p[i + 4][1] - p[i][1]) / L < 0.56
            }
        phase = "支撑准备" if floor else "弯举准备"
        duration = None
        if self.base:
            t0, x, y, scale, arms, wrists = self.base
            dt = t - t0
            if (
                dt > 6
                or abs(log(L / scale)) > 0.52
                or abs(sx - x) > 0.61 * scale
                or (not floor and abs(y - sy) > 0.34 * scale)
            ):
                self.base = self.flex = self.bottom = None
            else:
                if floor:
                    low = {
                        i
                        for i in low
                        if i in arms
                        and arms[i] - angles[i] > 34
                        and sy - y > 0.22 * scale
                        and abs(wrists[i][1] - p[i + 4][1]) < 0.40 * scale
                    }
                else:
                    low = {
                        i
                        for i in low
                        if i in arms
                        and arms[i] >= 145
                        and wrists[i][1] - p[i + 4][1] > 0.26 * scale
                    }
                if self.bottom:
                    reached, side = self.bottom
                    phase = "低位，等待撑起" if floor else "屈肘，等待伸直"
                    if side not in angles:
                        if (
                            floor
                            and self.seen_arm is not None
                            and t - self.seen_arm <= 0.22
                        ):
                            return (kind, phase, None, round(min(angles.values()), 1))
                        self.reset()
                        return None
                    self.seen_arm = t
                    if (
                        extended
                        and angles[side] >= (128 if floor else 142)
                        and (
                            (floor and sy - y < 0.24 * scale)
                            or (not floor and p[side + 4][1] - p[side][1] > 0.58 * L)
                        )
                    ):
                        if 0.48 <= dt <= 6 and t - reached >= 0.12:
                            duration = t0
                            phase = "撑起完成" if floor else "伸臂完成"
                        self.bottom = self.flex = None
                elif low and dt >= 0.16:
                    if self.flex and self.flex.intersection(low):
                        self.seen_arm = t
                        self.bottom = (
                            t,
                            min(self.flex.intersection(low), key=angles.get),
                        )
                        phase = "下降到位" if floor else "屈肘到位"
                    self.flex = low
                elif not self.bottom:
                    self.flex = None
        if extended and not self.bottom and not self.flex:
            self.base = (t, sx, sy, L, angles, {i: p[i + 4] for i in angles})
        if self.bottom or duration is not None:
            return (kind, phase, duration, round(min(angles.values()), 1))
        return (
            "support" if floor else "curl_ready",
            phase,
            None,
            round(min(angles.values()), 1),
        )
