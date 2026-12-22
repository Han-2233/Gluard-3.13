"""V2 multi-person association. All positions are in detector image coordinates."""
from dataclasses import dataclass
from math import dist, hypot, log
from itertools import combinations

import numpy as np

from .person_tracker import PersonTracker, _Track, _centroid_radius, _iou


def _torso(row):
    keys = row.get("keypoints", ())
    if len(keys) == 17:
        pts = [keys[i] for i in (5, 6, 11, 12)]
        if all(p.get("vis", 0) >= .55 for p in pts):
            return [(float(p["pixel_x"]), float(p["pixel_y"])) for p in pts]


def sample_torsos(rows, frame):
    """Only a median of a small shirt patch. No image is retained or returned."""
    if frame is None:
        return rows
    h, w = frame.shape[:2]
    out = []
    for row in rows:
        pts = _torso(row)
        color = None
        if pts:
            a, b, c, d = pts
            x, y = [round(.32*(a[i]+b[i]) + .18*(c[i]+d[i])) for i in (0, 1)]
            radius = min(14, int(.16 * min(dist(a, b), dist(a, c))))
            if radius >= 2 and radius <= x < w-radius and radius <= y < h-radius:
                patch = frame[y-radius:y+radius+1:2, x-radius:x+radius+1:2, :3]
                color = tuple(np.median(patch, axis=(0, 1)))
        out.append(dict(row, _shirt=color))
    return out


@dataclass
class Observation:
    row: dict

    def __post_init__(self):
        self.box = self.row["bbox"]
        self.keys = self.row["keypoints"]
        self.centroid = _centroid_radius(self.keys, self.box)
        torso = _torso(self.row)
        self.pos = (tuple(sum(v)/4 for v in zip(*torso)) if torso
                    else self.centroid[:2])
        self.size = max(1., *self.box[2:])
        self.color = self.row.get("_shirt")


class Track(_Track):
    def __init__(self, obs, now):
        super().__init__(obs.box, obs.keys, obs.row["conf"])
        self.pos, self.size, self.at = obs.pos, obs.size, now
        self.velocity = (0., 0.)
        self.color = None
        self.partners = set()
        self.merged_with = set()
        self.blocked = self.recheck = self.crowded = False

    def forecast(self, now):
        dt = min(.5, now - self.at)
        return tuple(x + v*dt for x, v in zip(self.pos, self.velocity))

    def observe(self, obs, now, crowded):
        # Derive speed from two measurements, never prediction residuals.
        dt = max(.02, now - self.at)
        v = [(x-y)/dt for x, y in zip(obs.pos, self.pos)]
        damp = max(1., hypot(*v)/(2.5*self.size))
        self.velocity = tuple(.45*u + .55*w/damp for u, w in zip(self.velocity, v))
        super().update(obs.box, obs.keys, obs.row["conf"])
        self.at, self.pos, self.size = now, obs.pos, obs.size
        self.partners.clear()
        self.merged_with.clear()
        self.recheck, self.blocked = self.blocked, False
        self.crowded = crowded
        if not crowded and not self.recheck and obs.color is not None:
            self.color = (obs.color if self.color is None else
                          tuple(.85*a + .15*b for a, b in zip(self.color, obs.color)))


def assign(cost):
    """Rectangular Hungarian minimization with one no-match slot per track."""
    n = len(cost)
    if not n:
        return {}
    cols = len(cost[0])
    m = cols + n
    u, v = [0.]*(n+1), [0.]*(m+1)
    owner, prev = [0]*(m+1), [0]*(m+1)
    for i in range(1, n+1):
        owner[0] = i
        j = 0
        low = [float("inf")]*(m+1)
        used = set()
        while owner[j]:
            used.add(j)
            r = owner[j]
            delta = float("inf")
            for k in range(1, m+1):
                if k in used:
                    continue
                val = (cost[r-1][k-1] if k <= cols else 1.) - u[r] - v[k]
                if val < low[k]:
                    low[k], prev[k] = val, j
                if low[k] < delta:
                    delta, best = low[k], k
            for k in range(m+1):
                if k in used:
                    u[owner[k]] += delta
                    v[k] -= delta
                else:
                    low[k] -= delta
            j = best
        while j:
            owner[j] = owner[prev[j]]
            j = prev[j]
    return {owner[k]-1: k-1 for k in range(1, cols+1)
            if owner[k] and cost[owner[k]-1][k-1] < 1.}


def split_floor_duplicate(small, full):
    """A second box around a planted arm may interpret it as a leg."""
    x,y,w,h=small.box
    a,b,u,v=full.box
    if (u<1.27*v or w>.58*u or h>v*1.08 or min(w,h)<10 or
            x<a-.03*u or x+w>a+1.03*u or y<b-.05*v or y+h>b+1.05*v
            or not _torso(full.row) or len(small.keys)!=17):
        return False
    def near(i,j,ratio,other=None):
        k,l=small.keys[i],(other or full).keys[j]
        return (min(k["vis"],l["vis"])>.50 and
                dist((k["pixel_x"],k["pixel_y"]),(l["pixel_x"],l["pixel_y"]))<ratio*h)
    if not (any(near(j,j,.055) for j in range(5)) and
            all(near(i,i,.11) for i in (5,6))):
        return False
    return any(near(i,i,.12) and near(i+2,i+2,.15) and
               near(j,i,.13,small) and near(j+2,i+2,.13,small)
               for i in (7,8) for j in (13,14))


class CrossingTracker(PersonTracker):
    """Extend V2 xywh/COCO tracks with conservative crossing recovery."""

    def reset(self):
        super().reset()
        self.now = None

    def _cost(self, tr, obs, near):
        px, py = tr.forecast(self.now)
        dx, dy = px-tr.pos[0], py-tr.pos[1]
        x, y, w, h = tr.bbox
        overlap = _iou((x+dx, y+dy, w, h), obs.box)
        cx, cy, rad = obs.centroid
        prox = self._proximity(tr, cx-dx, cy-dy, rad)
        motion = dist((px, py), obs.pos) / max(tr.size, obs.size)
        if tr.age and len(self.tracks) == 1 and not tr.blocked:
            # A solitary person doing floor exercises often stays in the
            # same box despite a jump in measured hip/shoulder coordinates.
            stationary = _iou(tr.bbox, obs.box)
            if stationary > .55 and stationary > overlap:
                overlap = stationary
                motion = min(motion, dist(tr.pos, obs.pos) / max(tr.size, obs.size))
        # Keep the original fallback for vertical-to-horizontal pose changes.
        if (overlap < self.iou_threshold and prox < self.centroid_threshold
                and motion > (.42 if tr.blocked else .24)):
            return 3.
        cost = 1.14*motion + .22*(1-overlap) + .08*(1-prox)
        cost += .08*abs(log(obs.size/tr.size)) + .012*tr.age
        if tr.color is not None and obs.color is not None and not near:
            diff = dist(tr.color, obs.color)
            if (tr.blocked or tr.age > 2) and diff > 95:
                return 3.
            cost += min(.58, max(0., diff-24)/190)
        return cost

    def update(self, detections, *, ts=None, frame=None):
        before = getattr(self, "now", None)
        self.now = float(ts) if ts is not None else (before or 0.) + 1/12
        if before is not None and self.now < before:
            self.tracks.clear()
        # A camera stall must not silently transfer a previous member's weight.
        self.tracks = [tr for tr in self.tracks if self.now - tr.at <= 1.]
        tracks = self.tracks
        obs = [Observation(r) for r in sample_torsos(detections or [], frame)]
        if len(obs)==2 and len(tracks)==1 and not tracks[0].blocked:
            for i in (0,1):
                if split_floor_duplicate(obs[i],obs[1-i]):
                    obs.pop(i)
                    break
        near, merged, crowded = set(), set(), set()
        for j, k in combinations(range(len(obs)), 2):
            a, b = obs[j], obs[k]
            delta = dist(a.pos, b.pos) / max(a.size, b.size)
            if delta < .34 or _iou(a.box, b.box) > .27:
                crowded.update((j, k))
            if delta < .17:
                near.update((j, k))
            if delta < .10:
                merged.update((j, k))
        matrix = [[self._cost(t, o, j in near) for j, o in enumerate(obs)]
                  for t in tracks]
        pairs = assign(matrix)
        held = set()
        ignored = set(merged)
        retire = set()
        # A single merged box (or a dropped frame) must not steer either track.
        for a, b in combinations(range(len(tracks)), 2):
            ta, tb = tracks[a], tracks[b]
            size = max(ta.size, tb.size)
            pa, pb = ta.forecast(self.now), tb.forecast(self.now)
            ja, jb = pairs.get(a), pairs.get(b)
            linked = tb.id in ta.partners and ta.id in tb.partners
            if dist(pa, pb) > .53*size and not linked:
                continue
            cols = {j for j in (ja, jb) if j is not None}
            if len(cols) == 2:
                margin = matrix[a][jb]+matrix[b][ja]-matrix[a][ja]-matrix[b][jb]
                # A shirt patch can span both people until the torsos separate.
                ambiguous = (margin < .095 or bool(merged & cols)
                             or (linked and bool(near & cols)))
            else:
                mid = tuple((x+y)/2 for x,y in zip(pa,pb))
                lingering = (ta.blocked and tb.blocked and any(
                    dist(obs[j].pos, mid) < .16*size for j in cols))
                ambiguous = lingering or dist(pa, pb) < .32*size or any(
                    max(dist(pa, obs[j].pos), dist(pb, obs[j].pos)) < .29*size
                    for j in cols)
            if ambiguous:
                if len(cols) < 2:
                    ta.merged_with.add(tb.id)
                    tb.merged_with.add(ta.id)
                ta.partners.add(tb.id)
                tb.partners.add(ta.id)
                held.update((a, b))
                ignored.update(cols)
            elif (linked and tb.id in ta.merged_with and ta.color is not None
                  and tb.color is not None and dist(ta.color, tb.color) < 40):
                # Similar clothing plus a genuine detection loss: reversal and
                # passage are indistinguishable. Never carry a member across it.
                retire.update((a, b))
            elif linked and self.now - max(ta.at, tb.at) > .48:
                # Long overlap: require distinct, matching shirt evidence, else
                # re-enrol as new anonymous tracks instead of guessing an owner.
                if not (len(cols) == 2 and ta.color is not None and tb.color is not None
                        and dist(ta.color, tb.color) > 65
                        and all(obs[j].color is not None and
                                dist(tracks[i].color, obs[j].color) < 50
                                for i, j in ((a, ja), (b, jb)))):
                    retire.update((a, b))
        for i, j in pairs.items():
            if j in ignored:
                held.add(i)
        kept = []
        for i, tr in enumerate(tracks):
            if i in retire:
                continue
            if i in held:
                tr.blocked = True
            if i in pairs and i not in held:
                j = pairs[i]
                tr.observe(obs[j], self.now, j in crowded)
                ignored.add(j)
            else:
                tr.age += 1
                # No credit or extrapolated skeleton during missing frames.
                if tr.hits < 2 or tr.age > self.max_age:
                    continue
            kept.append(tr)
        for j, o in enumerate(obs):
            if j in ignored:
                continue
            # Suppress duplicate detections in a temporarily merged cluster.
            if any(dist(t.forecast(self.now), o.pos) < .14*t.size for t in kept):
                continue
            # A cropped torso within the missing full box can steal its next
            # observation. Ignore this fragment, never match by overlap alone.
            if len(kept)==1 and len(obs)==1:
                old=kept[0]
                if (old.age and not old.blocked and not old.crowded and old.hits>=5
                        and self.now-old.at<=.55 and o.row["conf"]<.63
                        and o.box[3]<.70*old.bbox[3] and _iou(old.bbox,o.box)>.40
                        and len(o.keys)==17 and max(q["vis"] for q in o.keys[13:])<.45):
                    continue
            tr = Track(o, self.now)
            tr.crowded = j in crowded
            if not tr.crowded:
                tr.color = o.color
            kept.append(tr)
        self.tracks = kept
        return self.output()

    def output(self):
        by_id = {tr.id: tr for tr in self.tracks}
        rows = super().output()
        for row in rows:
            tr = by_id[row["track_id"]]
            row.update(confirmed=tr.hits >= 2, ambiguous=tr.blocked or tr.recheck,
                       identity_safe=not (tr.crowded or tr.blocked or tr.recheck or tr.age))
        return rows
