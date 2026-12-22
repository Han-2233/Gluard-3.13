"""Ephemeral motion tracks. No face matching or reuse of a lost person's weight."""

from math import hypot, log
from phone_pose import PhonePose
from workout import Workout
from engine import point
from training import pair


def anchor(row):
    x, y, u, v = row["bbox"]
    span = max(u - x, v - y, 1)
    p = [point(k) for k in row.get("keypoints", ())]
    if len(p) == 17:
        s, h = pair(p, 5), pair(p, 11)
        if s and h:
            return (s[0] + h[0]) / 2, (s[1] + h[1]) / 2, span
    return (x + u) / 2, (y + v) / 2, span


class Track:
    def __init__(self, pid, t, row, mode, vigorous):
        self.pid = pid
        self.session = Workout(None, mode, vigorous)
        self.filter = PhonePose()
        self.last = t
        self.loc = anchor(row)
        self.vx = self.vy = 0.0
        self.source_id = row.get("track_id")
        self.hits = 0
        self.result = None

    def cost(self, t, row):
        other = row.get("track_id")
        if self.source_id is not None and other is not None and other != self.source_id:
            return 99.0
        x, y, size = self.loc
        u, v, s = anchor(row)
        dt = min(0.36, t - self.last)
        change = abs(log(size / s))
        distance = hypot(x + self.vx * dt - u, y + self.vy * dt - v) / max(size, s)
        if distance > 0.31 + 0.82 * dt or change > 0.77:
            return 99.0
        return distance + 0.14 * change

    def update(self, t, row, paused, live):
        if row is not None:
            x, y, _ = self.loc
            self.loc = u, v, size = anchor(row)
            dt = t - self.last
            if dt > 0:

                def speed(d, old):
                    return 0.45 * old + 0.55 * max(-2 * size, min(2 * size, d / dt))

                self.vx, self.vy = speed(u - x, self.vx), speed(v - y, self.vy)
            self.last = t
            self.hits += 1
            rows = [dict(row, track_id=self.pid)]
        else:
            rows = []
        if live:
            rows = self.filter.feed(t, rows)
        result = self.session.push(t, rows, paused)
        self.result = dict(result, pid=self.pid)
        return self.result


class Group:
    def __init__(self, mode, vigorous):
        self.mode, self.vigorous = mode, vigorous
        self.serial = 0
        self.tracks = {}
        self.results = {}

    def process(self, t, rows, paused, live, reset_view=False):
        if reset_view:
            self.tracks.clear()
        for k, track in list(self.tracks.items()):
            if t - track.last > 0.75 or track.session.meter.locked:
                del self.tracks[k]
        rows = [row for row in rows if row.get("bbox") and row.get("fresh", True)]
        candidates = {}
        for i, row in enumerate(rows):
            candidates[i] = sorted(
                (track.cost(t, row), k) for k, track in self.tracks.items()
            )
        # A close tie can be a crossing. Keep both histories separate and
        # decline to credit uncertain measurements, even if that loses a rep.
        blocked, choices = set(), []
        for i, options in candidates.items():
            if options and options[0][0] < 1:
                if len(options) > 1 and options[1][0] - options[0][0] < 0.065:
                    blocked.update(
                        k for score, k in options if score - options[0][0] < 0.065
                    )
                else:
                    choices.append((*options[0], i))
        assigned = {}
        for score, k, i in sorted(choices):
            if k in blocked:
                continue
            if k in assigned:
                if score - assigned[k][0] < 0.065:
                    del assigned[k]
                    blocked.add(k)
            else:
                assigned[k] = (score, i)
        for i in sorted(candidates, key=lambda n: rows[n]["bbox"][0]):
            if candidates[i] and candidates[i][0][0] < 1:
                continue
            self.serial += 1
            k = f"P{self.serial:02}"
            self.tracks[k] = Track(k, t, rows[i], self.mode, self.vigorous)
            assigned[k] = (0.0, i)
        boxes, changed = {}, {}
        for k, track in self.tracks.items():
            row = rows[assigned[k][1]] if k in assigned else None
            result = track.update(t, row, paused or k in blocked, live)
            if track.hits < 2 and k not in self.results:
                continue
            if row is not None:
                boxes[k] = row["bbox"]
            self.results[k] = changed[k] = result
        return dict(
            people=self.results.copy(),
            boxes=boxes,
            updates=changed,
            uncertain=bool(blocked),
            group_time=t,
        )
