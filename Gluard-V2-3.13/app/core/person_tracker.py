import logging
import math
from typing import Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger(__name__)


def _iou(a, b):
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = iw * ih
    union = aw * ah + bw * bh - inter + 1e-9
    return inter / union


def _centroid_radius(kps: List[Dict], bbox) -> Tuple[float, float, float]:
    """由可见关键点求 (cx, cy, radius)。质心对'竖→横'的姿态切换是连续稳定的，
    而 person 框长宽会翻转导致 IoU 失效——用质心邻近度做兜底关联。"""
    xs = [k["pixel_x"] for k in kps if k.get("vis", 0) > 0.5] if kps else []
    ys = [k["pixel_y"] for k in kps if k.get("vis", 0) > 0.5] if kps else []
    if len(xs) >= 3:
        cx, cy = float(np.mean(xs)), float(np.mean(ys))
        r = float(np.mean([math.hypot(x - cx, y - cy) for x, y in zip(xs, ys)]))
        return cx, cy, max(r, 1.0)
    # 关键点太少则退回框中心与半对角
    return bbox[0] + bbox[2] / 2.0, bbox[1] + bbox[3] / 2.0, \
        max(1.0, math.hypot(bbox[2], bbox[3]) / 2.0)


class _Track:
    _next_id = 1

    def __init__(self, bbox, keypoints, conf):
        self.id = _Track._next_id
        _Track._next_id += 1
        self.bbox = list(bbox)           # x, y, w, h
        self.vel = [0.0, 0.0, 0.0, 0.0]  # 平滑速度 (dx,dy,dw,dh)
        self.keypoints = keypoints
        self.conf = conf
        self.hits = 1
        self.age = 0                      # 连续未匹配帧数
        self.cx, self.cy, self.r = _centroid_radius(keypoints, bbox)

    def predict(self):
        # 恒速模型外推（轻量，够用）；质心随平移速度外推
        self.bbox[0] += self.vel[0]
        self.bbox[1] += self.vel[1]
        self.bbox[2] += self.vel[2]
        self.bbox[3] += self.vel[3]
        self.cx += self.vel[0]
        self.cy += self.vel[1]

    def update(self, bbox, keypoints, conf):
        new_bbox = list(bbox)
        # 指数平滑速度，降低抖动
        for i in range(4):
            dv = new_bbox[i] - self.bbox[i]
            self.vel[i] = 0.4 * dv + 0.6 * self.vel[i]
            self.bbox[i] = new_bbox[i]
        self.keypoints = keypoints
        self.conf = conf
        self.cx, self.cy, self.r = _centroid_radius(keypoints, bbox)
        self.hits += 1
        self.age = 0


class PersonTracker:
    """多目标跟踪：帧间用 'IoU + 关键点质心邻近度' 组合做贪心最近邻关联，维持稳定 track_id。

    仅靠 IoU 时，俯身/卧推等姿态会让 person 框从竖长变横宽，帧间 IoU 骤降而跟丢、
    误判为新 track（进而丢失身份、并重置动作分析窗口）。质心在姿态切换中连续稳定，
    用 '质心距离相对体型' 作兜底可让同一人保持同一 track_id。
    """

    def __init__(self, iou_threshold=0.20, max_age=15, min_hits=1,
                 centroid_threshold=0.45):
        self.iou_threshold = iou_threshold
        self.max_age = max_age
        self.min_hits = min_hits
        self.centroid_threshold = centroid_threshold
        self.tracks: List[_Track] = []

    def _proximity(self, t: _Track, cx, cy, r) -> float:
        """质心邻近度 [0,1]：两质心距离相对体型越小越接近 1。"""
        dist = math.hypot(t.cx - cx, t.cy - cy)
        scale = max(t.r, r, 1.0)
        return 1.0 - min(1.0, dist / (2.0 * scale))

    def update(self, detections: List[Dict]) -> List[Dict]:
        """detections: pose_estimator 输出的 persons（含 bbox/keypoints/conf）。
        返回带 track_id 的 persons。"""
        for t in self.tracks:
            t.predict()

        det_list = detections or []
        det_c = [_centroid_radius(d.get("keypoints", []), d["bbox"]) for d in det_list]
        matched_t, matched_d = set(), set()

        # 组合候选：接受条件 = IoU 达标 或 质心邻近度达标；按组合得分降序贪心配对
        cand = []
        for ti, t in enumerate(self.tracks):
            for di, d in enumerate(det_list):
                cx, cy, r = det_c[di]
                iou = _iou(t.bbox, d["bbox"])
                prox = self._proximity(t, cx, cy, r)
                if iou >= self.iou_threshold or prox >= self.centroid_threshold:
                    cand.append((iou + prox, iou, prox, ti, di))
        cand.sort(reverse=True)
        for _, iou, prox, ti, di in cand:
            if ti in matched_t or di in matched_d:
                continue
            self.tracks[ti].update(det_list[di]["bbox"], det_list[di]["keypoints"], det_list[di]["conf"])
            matched_t.add(ti)
            matched_d.add(di)

        # 未匹配的检测 -> 新轨迹
        for di, d in enumerate(det_list):
            if di not in matched_d:
                self.tracks.append(_Track(d["bbox"], d["keypoints"], d["conf"]))

        # 未匹配的轨迹 -> 老化，超时删除
        for ti, t in enumerate(self.tracks):
            if ti not in matched_t:
                t.age += 1
        self.tracks = [t for t in self.tracks if t.age <= self.max_age]

        return self.output()

    def output(self) -> List[Dict]:
        out = []
        for t in self.tracks:
            if t.hits < self.min_hits:
                continue
            bbox = [int(t.bbox[0]), int(t.bbox[1]), int(t.bbox[2]), int(t.bbox[3])]
            out.append({
                "track_id": t.id,
                "bbox": bbox,
                "conf": t.conf,
                "keypoints": t.keypoints,
                "age": t.age,
                "user_id": getattr(t, "user_id", None),
                "guest_id": getattr(t, "guest_id", None),
            })
        return out

    def reset(self):
        self.tracks = []
