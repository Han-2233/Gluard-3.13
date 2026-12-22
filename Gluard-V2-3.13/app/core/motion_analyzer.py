import logging
import math
from collections import deque
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# COCO 关键点索引
NOSE = 0
L_SHOULDER, R_SHOULDER = 5, 6
L_ELBOW, R_ELBOW = 7, 8
L_WRIST, R_WRIST = 9, 10
L_HIP, R_HIP = 11, 12
L_KNEE, R_KNEE = 13, 14
L_ANKLE, R_ANKLE = 15, 16


def _pt(kps, i):
    k = kps[i]
    return k["pixel_x"], k["pixel_y"], k["vis"]


def _angle(a, b, c):
    """顶点 b 处夹角（度）。"""
    ax, ay = a[0] - b[0], a[1] - b[1]
    cx, cy = c[0] - b[0], c[1] - b[1]
    dot = ax * cx + ay * cy
    na = math.hypot(ax, ay) + 1e-9
    nc = math.hypot(cx, cy) + 1e-9
    cosv = max(-1.0, min(1.0, dot / (na * nc)))
    return math.degrees(math.acos(cosv))


def _amplitude(vals: List[float]) -> float:
    if len(vals) < 2:
        return 0.0
    return max(vals) - min(vals)


def _count_cycles(vals: List[float], min_amp: float) -> int:
    """在一段角度时序里数完整往复次数（峰谷迟滞法）。"""
    if len(vals) < 3:
        return 0
    mn, mx = min(vals), max(vals)
    if mx - mn < min_amp:
        return 0
    lo = mn + 0.35 * (mx - mn)
    hi = mn + 0.65 * (mx - mn)
    state, reps = None, 0
    for v in vals:
        if v >= hi:
            state = "H"
        elif v <= lo:
            if state == "H":
                reps += 1
            state = "L"
    return reps


class MotionAnalyzer:
    """单个人的运动分析（按 track 分桶，pipeline 每人持一个实例）。

    关节角度随时间变化 -> 周期性检测识别常见动作；分类置信度不足则降级为
    "other"（四级兜底第 1 级），但仍照常输出时长/强度/原始角度时序（供第 3 级样本沉淀）。
    """

    def __init__(self, window_size: int = 30, conf_threshold: float = 0.5):
        self.window = window_size
        self.conf_threshold = conf_threshold
        self._knee = deque(maxlen=window_size)
        self._elbow = deque(maxlen=window_size)
        self._hip = deque(maxlen=window_size)
        self._tilt = deque(maxlen=window_size)
        self._wrist_high = deque(maxlen=window_size)   # 手腕相对肩的高度（越大越高）
        self._ankle_spread = deque(maxlen=window_size)
        self._intensity = 0.0
        self._prev_kps: Optional[List] = None
        self._prev_ts: Optional[float] = None
        self._rep_anchor = {"type": None, "count": 0, "phase": None}

    def reset(self):
        for d in (self._knee, self._elbow, self._hip, self._tilt,
                  self._wrist_high, self._ankle_spread):
            d.clear()
        self._intensity = 0.0
        self._prev_kps = None
        self._prev_ts = None
        self._rep_anchor = {"type": None, "count": 0, "phase": None}

    def analyze(self, kps: List[Dict], ts: float, *, features_only=False) -> Dict:
        """输入该人 17 关键点 + 时间戳，返回运动分析结果。"""
        if not kps or len(kps) < 17:
            return self._result("other", 0, self._intensity, 0.0)

        # 关键点可见度不足（大部分点没检到）-> 视为不可分析，降级 other
        vis_cnt = sum(1 for k in kps if k["vis"] > 0.5)
        if vis_cnt < 6:
            return self._result("other", self._rep_anchor["count"], self._intensity, 0.0)

        knee = (_angle(_pt(kps, L_HIP), _pt(kps, L_KNEE), _pt(kps, L_ANKLE)) +
                _angle(_pt(kps, R_HIP), _pt(kps, R_KNEE), _pt(kps, R_ANKLE))) / 2.0
        elbow = (_angle(_pt(kps, L_SHOULDER), _pt(kps, L_ELBOW), _pt(kps, L_WRIST)) +
                 _angle(_pt(kps, R_SHOULDER), _pt(kps, R_ELBOW), _pt(kps, R_WRIST))) / 2.0
        hip = (_angle(_pt(kps, L_SHOULDER), _pt(kps, L_HIP), _pt(kps, L_KNEE)) +
               _angle(_pt(kps, R_SHOULDER), _pt(kps, R_HIP), _pt(kps, R_KNEE))) / 2.0
        shx = (_pt(kps, L_SHOULDER)[0] + _pt(kps, R_SHOULDER)[0]) / 2
        shy = (_pt(kps, L_SHOULDER)[1] + _pt(kps, R_SHOULDER)[1]) / 2
        hpx = (_pt(kps, L_HIP)[0] + _pt(kps, R_HIP)[0]) / 2
        hpy = (_pt(kps, L_HIP)[1] + _pt(kps, R_HIP)[1]) / 2
        tilt = abs(math.degrees(math.atan2(hpx - shx, hpy - shy)))  # 躯干偏离竖直角度
        # 手腕高于肩的像素差（肩y - 腕y，越大表示手举得越高）
        wrist_high = (shy - (_pt(kps, L_WRIST)[1] + _pt(kps, R_WRIST)[1]) / 2)
        ankle_spread = abs(_pt(kps, L_ANKLE)[0] - _pt(kps, R_ANKLE)[0])

        self._knee.append(knee)
        self._elbow.append(elbow)
        self._hip.append(hip)
        self._tilt.append(tilt)
        self._wrist_high.append(wrist_high)
        self._ankle_spread.append(ankle_spread)

        self._update_intensity(kps, ts, torso_len=math.hypot(hpx - shx, hpy - shy) + 1e-9)

        if features_only:
            return self._result("other", 0, self._intensity, 0.0)
        ex_type, conf = self._classify()
        reps = self._update_reps(ex_type)
        return self._result(ex_type, reps, self._intensity, conf)

    # ---------- 强度：手腕/脚踝归一化运动速度的 EMA ----------
    def _update_intensity(self, kps, ts, torso_len):
        if self._prev_kps is not None and self._prev_ts is not None:
            dt = ts - self._prev_ts
            if 0 < dt < 1.0:
                pts = [L_WRIST, R_WRIST, L_ANKLE, R_ANKLE]
                speed = 0.0
                for i in pts:
                    x0, y0, _ = _pt(self._prev_kps, i)
                    x1, y1, _ = _pt(kps, i)
                    speed += math.hypot(x1 - x0, y1 - y0)
                norm_speed = (speed / len(pts)) / torso_len  # 相对身位的位移/秒
                inst = max(0.0, min(1.0, norm_speed * 1.5))
                self._intensity = 0.8 * self._intensity + 0.2 * inst
        self._prev_kps = kps
        self._prev_ts = ts

    # ---------- 分类规则 ----------
    def _classify(self):
        knee_amp = _amplitude(list(self._knee))
        elbow_amp = _amplitude(list(self._elbow))
        hip_amp = _amplitude(list(self._hip))
        tilt = sum(list(self._tilt)[-5:]) / max(1, len(list(self._tilt)[-5:]))
        wrist_amp = _amplitude(list(self._wrist_high))
        ankle_amp = _amplitude(list(self._ankle_spread))
        upright = tilt < 30
        horizontal = tilt > 55

        candidates = []  # (type, score)

        if horizontal and elbow_amp > 25:
            candidates.append(("pushup", min(1.0, 0.5 + elbow_amp / 90)))
        if 40 < tilt < 85 and hip_amp > 20 and 60 < (sum(list(self._knee)[-5:]) / 5) < 130:
            candidates.append(("situp", min(1.0, 0.5 + hip_amp / 80)))
        if upright and knee_amp > 35 and elbow_amp < 40:
            candidates.append(("squat", min(1.0, 0.45 + knee_amp / 90)))
        if upright and wrist_amp > 60 and ankle_amp > 25:
            candidates.append(("jumping_jack", min(1.0, 0.5 + (wrist_amp + ankle_amp) / 260)))
        if upright and elbow_amp > 30 and knee_amp < 15:
            candidates.append(("bicep_curl", min(1.0, 0.45 + elbow_amp / 90)))
        if upright and knee_amp > 25 and self._knee_asym() > 15:
            candidates.append(("lunge", min(1.0, 0.4 + knee_amp / 100)))

        if not candidates:
            return "other", 0.0
        candidates.sort(key=lambda x: x[1], reverse=True)
        best_type, best_score = candidates[0]
        if best_score < self.conf_threshold:
            return "other", best_score
        return best_type, best_score

    def _knee_asym(self):
        l = list(self._knee)
        return 0.0  # 简化：左右膝已合并均值，弓步靠 knee_amp + 强度区分

    # ---------- 次数：逐帧增量边沿检测，每完成一次往复 +1（单调累加） ----------
    def _rep_signal(self, ex_type):
        if ex_type in ("squat", "lunge"):
            return list(self._knee), 30
        if ex_type in ("pushup", "bicep_curl"):
            return list(self._elbow), 20
        if ex_type == "situp":
            return list(self._hip), 15
        if ex_type == "jumping_jack":
            return list(self._wrist_high), 40
        return [], 1e9

    def _update_reps(self, ex_type):
        if ex_type == "other":
            return self._rep_anchor["count"]
        if self._rep_anchor["type"] != ex_type:
            self._rep_anchor = {"type": ex_type, "count": 0, "phase": None}
        vals, min_amp = self._rep_signal(ex_type)
        if len(vals) < 3:
            return self._rep_anchor["count"]
        mn, mx = min(vals), max(vals)
        if mx - mn < min_amp:
            return self._rep_anchor["count"]
        lo = mn + 0.35 * (mx - mn)
        hi = mn + 0.65 * (mx - mn)
        v = vals[-1]
        if v >= hi:
            self._rep_anchor["phase"] = "H"
        elif v <= lo:
            if self._rep_anchor["phase"] == "H":
                self._rep_anchor["count"] += 1
            self._rep_anchor["phase"] = "L"
        return self._rep_anchor["count"]

    def _result(self, ex_type, reps, intensity, conf):
        return {
            "exercise_type": ex_type,
            "rep_count": int(reps),
            "intensity_score": round(float(intensity), 3),
            "confidence": round(float(conf), 3),
        }

    def get_angle_series(self) -> Dict[str, List[float]]:
        """供四级兜底第 3 级：导出当前关节角度时序（沉淀 unknown_activity_samples）。"""
        return {
            "knee": list(self._knee),
            "elbow": list(self._elbow),
            "hip": list(self._hip),
            "tilt": list(self._tilt),
        }
