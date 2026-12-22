"""Additional single-person movements, normalized by the shoulder-to-hip distance."""

from math import dist
from engine import point
from daily import View, joint, result

EXTRA = {
    "single_side": (
        "单臂侧平举",
        "02024",
        2.8,
        6,
        "正面站立，一臂向侧面平举至肩高，另一臂保持下垂，再放下",
    ),
    "free_curl": (
        "双臂徒手弯举",
        "02024",
        2.8,
        6,
        "上臂贴近体侧，两前臂同时弯向肩膀，再放下。负重请选抗阻专项",
    ),
    "high_pull": (
        "徒手直立提肘",
        "02024",
        2.8,
        6,
        "双手从大腿前上提至胸前，双肘向外抬至肩高，再放回",
    ),
    "rotate": (
        "站姿转体",
        "02101",
        2.3,
        6,
        "正面站稳，双臂平展或屈肘举在胸前。肩膀向一侧旋转，再回正，每侧一次",
    ),
    "rotator": (
        "屈肘肩外旋",
        "02101",
        2.3,
        6,
        "双肘在肩高向两侧打开，屈肘令前臂从向下转至向上，再回到下方",
    ),
    "step_jack": (
        "侧步开合",
        "02024",
        2.8,
        5,
        "并脚站立，一脚向侧面跨出，同时双臂举过头顶，手脚还原，每侧一次",
    ),
    "side_knee": (
        "站姿同侧提膝触肘",
        "02022",
        3.8,
        2.6,
        "屈肘抬手，提起一侧膝盖靠近同侧肘部，再落脚，每侧一次",
    ),
    "sumo": (
        "宽距深蹲",
        "02056",
        3.0,
        6,
        "正面宽站距，双脚固定，双膝向外弯曲，髋部下沉再站起",
    ),
}


class More:
    def __init__(self):
        self.bases = {}
        self.key = self.candidate = None
        self.hits = 0
        self.last = self.knee = None
        self.jack_until = -1
        self.start = None
        self.above = False

    def feed(self, t, rows, r):
        a = r["action"]
        if (
            len(rows) != 1
            or rows[0].get("fresh", True) is not True
            or a
            in (
                "multiple",
                "handoff",
                "paused",
                "stale",
                "gap",
                "walk",
                "floor_transition",
                "burpee",
                "pushup",
                "plank",
            )
        ):
            self.__init__()
            return
        keys = rows[0].get("keypoints")
        if not isinstance(keys, (tuple, list)) or len(keys) != 17:
            self.__init__()
            return
        p = [point(j) for j in keys]
        v = View(t, p) if all(p[i] for i in (5, 6, 11, 12)) else None
        if not v or not v.valid or v.hy - v.sy < 0.76 * v.L:
            self.__init__()
            return
        L = v.L
        if self.last and (
            t - self.last.t > 0.4
            or abs(v.hx - self.last.hx) > 0.47 * L
            or not 0.68 < L / self.last.L < 1.46
        ):
            self.__init__()
        self.last = v
        if a == "jumping_jack" or (
            v.legs and v.arms and v.width > 0.76 and max(v.ey) < -0.05 and all(v.up)
        ):
            if a == "jumping_jack":
                self.__init__()
                self.jack_until = t + 0.26
                return
            self.jack_until = t + 0.26
        if a in ("march", "knee") and t < self.jack_until:
            return dict(
                action="move", event=None, quality="full", phase="等待落稳", detail=""
            )
        if a in ("march", "knee"):
            if v.legs:
                for i in (0, 1):
                    elbow, k = p[i + 7], p[i + 13]
                    if (
                        elbow
                        and p[9 + i]
                        and p[9 + i][1] < elbow[1]
                        and v.ky[i] < 0.32
                        and dist(elbow, k) < 0.40 * L
                        and abs(k[0] - v.hx) > 0.19 * L
                        and (k[0] - v.hx) * (elbow[0] - v.sx) > 0
                        and (
                            not p[8 - i]
                            or dist(p[8 - i], k) > dist(elbow, k) + 0.13 * L
                        )
                    ):
                        self.knee = t
            if self.knee is not None and t - self.knee < 1.55:
                if r["event"]:
                    self.knee = None
                return dict(
                    action="side_knee", event="side_knee" if r["event"] else None
                )
        else:
            self.knee = None
        if r["event"] and not (
            self.key == "step_jack" and a in ("overhead", "lateral", "leg_side")
        ):
            self.__init__()
            return
        if (
            not all(p[7:11])
            or not 0.09 * L < v.sw < 1.25 * L
            or (v.legs and min(v.ang) < 122)
        ):
            self.__init__()
            return
        ey = [(p[i + 2][1] - p[i][1]) / L for i in (5, 6)]
        wy = [(p[i + 4][1] - p[i][1]) / L for i in (5, 6)]
        angles = [joint(p[i], p[i + 2], p[i + 4]) or 0 for i in (5, 6)]
        ew = abs(p[7][0] - p[8][0]) / L
        ww = abs(p[9][0] - p[10][0]) / L
        low = min(ey) > 0.27 and min(wy) > 0.63 and min(angles) > 125
        if low:
            self.above = False
        if min(wy) < -0.39:
            self.above = True
        level = max(map(abs, ey)) < 0.24 and ew > v.sw / L + 0.49
        ready = {
            "low": low,
            "twist": v.sw / L > 0.47
            and max(ey) < 0.38
            and min(ey) > -0.26
            and max(wy) < 0.4
            and min(wy) > -0.38
            and ew > 0.73,
            "turn": level and min(wy) > 0.31 and max(angles) < 128 and ww > 0.95,
        }
        for name, b in list(self.bases.items()):
            if (
                t - b.t > 6
                or abs(b.hy - v.hy) > 0.23 * b.L
                or abs(b.hx - v.hx) > 0.5 * b.L
                or not 0.76 < L / b.L < 1.28
                or b.legs != v.legs
            ):
                self.bases.pop(name)
        if self.key and self.key != "step_jack" and v.legs:
            b0 = self.bases.get(self.zone)
            if b0 and max(abs(x - y) for x, y in zip(b0.fx, v.fx)) > 0.32 * b0.L:
                self.__init__()
                return
        if self.key:
            b = self.bases.get(self.zone)
            if (
                not b
                or t - b.t > EXTRA[self.key][3]
                or (self.key == "single_side" and min(wy) < -0.4)
                or (
                    self.key == "step_jack"
                    and (
                        not v.legs
                        or min(abs(x - y) for x, y in zip(b.fx, v.fx)) > 0.25 * b.L
                    )
                )
            ):
                self.__init__()
                return
            home = ready[self.zone]
            if self.zone == "twist":
                home = (
                    home
                    and v.sw > 0.85 * b.sw
                    and abs((p[9][0] + p[10][0] - b.p[9][0] - b.p[10][0]) / 2)
                    < 0.25 * b.L
                )
            if self.key == "step_jack":
                home = home and v.width < 0.67
            if home and t - self.when >= 0.09 and t - b.t >= 0.42:
                key = self.key
                self.__init__()
                self.bases = {z: v for z in ready if ready[z]}
                return result(key, b.t)
            prompt = {
                "rotate": "转回正面，双脚保持不动",
                "step_jack": "收回侧脚，双手放下",
                "single_side": "手臂放回体侧",
                "free_curl": "放下前臂，回到起点",
                "high_pull": "双肘下放，回到起点",
                "rotator": "保持肘高，前臂向下转回",
            }
            return result(self.key, phase=prompt[self.key])
        found = None
        for zone, b in self.bases.items():
            if t - b.t < 0.115:
                continue
            feet = [abs(x - y) / b.L for x, y in zip(b.fx, v.fx)] if v.legs else []
            steady = not feet or max(feet) < 0.23
            if zone == "low":
                if (
                    v.legs
                    and b.width < 0.66
                    and min(feet) < 0.16
                    and max(feet) > 0.47
                    and v.width > b.width + 0.46
                    and max(wy) < -0.42
                    and max(ey) < 0.02
                    and v.df < 0.26
                ):
                    found = "step_jack"
                elif (
                    steady
                    and min(ey) > 0.29
                    and max(wy) < 0.19
                    and max(angles) < 80
                    and ew < 1.16
                    and ww > 0.31
                    and max(dist(p[j], p[j + 4]) for j in (5, 6)) < 0.37 * L
                ):
                    found = "free_curl"
                elif (
                    steady
                    and level
                    and ww < 0.61
                    and min(wy) > 0.01
                    and max(wy) < 0.47
                    and max(angles) < 104
                ):
                    found = "high_pull"
                elif (
                    steady
                    and not self.above
                    and any(
                        abs(ey[i]) < 0.23
                        and abs(wy[i]) < 0.24
                        and angles[i] > 137
                        and abs(p[i + 9][0] - p[i + 5][0]) > 0.68 * L
                        and wy[1 - i] > 0.59
                        for i in (0, 1)
                    )
                ):
                    found = "single_side"
            elif (
                zone == "turn"
                and steady
                and level
                and max(wy) < -0.31
                and max(angles) < 128
                and ww > 0.94
            ):
                found = "rotator"
            elif (
                zone == "twist"
                and steady
                and v.sw < 0.74 * b.sw
                and abs(v.hx - b.hx) < 0.27 * b.L
                and max(ey) < 0.4
                and max(wy) < 0.43
                and min(wy) > -0.44
            ):
                shift = abs(p[9][0] + p[10][0] - b.p[9][0] - b.p[10][0]) / (2 * b.L)
                if shift > 0.23 or (
                    ew < 0.69 * abs(b.p[7][0] - b.p[8][0]) / b.L
                    and ww < 0.72 * abs(b.p[9][0] - b.p[10][0]) / b.L
                ):
                    found = "rotate"
            if found:
                break
        self.hits = (
            self.hits + 1 if found and found == self.candidate else int(bool(found))
        )
        self.candidate = found
        if self.hits >= 2:
            self.key, self.zone, self.start, self.when = found, zone, b.t, t
            return result(found, phase="回到起始姿势")
        for z, ok in ready.items():
            if ok:
                if z == "twist" and z in self.bases and v.sw < 0.94 * self.bases[z].sw:
                    continue
                self.bases[z] = v
