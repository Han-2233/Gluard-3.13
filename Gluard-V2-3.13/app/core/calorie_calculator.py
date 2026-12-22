import logging
from typing import Dict

logger = logging.getLogger(__name__)

# 常见动作 MET（代谢当量）。other 走实测强度映射的保守 MET。
MET_TABLE: Dict[str, float] = {
    "squat": 5.0,
    "pushup": 6.0,
    "jumping_jack": 8.0,
    "lunge": 4.5,
    "bicep_curl": 3.5,
    "situp": 4.0,
}


def effective_met(exercise_type: str, intensity_score: float) -> float:
    """返回该动作的有效 MET。

    - 已知动作：查表，再按实测强度做 ±20% 微调（强度倍率）。
    - other / 未知：用实测强度线性映射到保守区间 2~6（四级兜底第 2 级），
      保证"叫不出名字"也照常消耗，绝不因识别不出就不记。
    """
    intensity_score = max(0.0, min(1.0, intensity_score))
    base = MET_TABLE.get(exercise_type)
    if base is None:
        # other：低强度静息~2，高强度~6
        return 2.0 + intensity_score * 4.0
    multiplier = 0.8 + 0.4 * intensity_score  # 0.8 ~ 1.2
    return base * multiplier


class CalorieCalculator:
    """单个人的卡路里累加器（按 track 分桶，pipeline 每人持有一个实例）。

    calories = MET × weight_kg × duration_hours
    无人 / 静止时调用 pause()（不推进消耗），有人运动时 update()。
    """

    def __init__(self, weight_kg: float = 70.0):
        self.weight_kg = weight_kg
        self._total = 0.0

    def set_weight(self, weight_kg: float):
        if weight_kg and weight_kg > 0:
            self.weight_kg = float(weight_kg)

    def update(self, exercise_type: str, intensity_score: float, dt_sec: float) -> float:
        """按本帧时长 dt_sec 累加消耗，返回累计卡路里。dt<=0 视为暂停。"""
        if dt_sec is None or dt_sec <= 0 or dt_sec > 5.0:
            # 异常间隔（如首帧、丢帧恢复）不累加，避免跳变
            return self._total
        met = effective_met(exercise_type, intensity_score)
        self._total += met * self.weight_kg * (dt_sec / 3600.0)
        return self._total

    def pause(self) -> float:
        return self._total

    def get_total(self) -> float:
        return self._total
