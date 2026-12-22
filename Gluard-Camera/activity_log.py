"""Local numeric activity trace. Writes are independent of the video stream."""

from pathlib import Path
import csv
from datetime import datetime
import os

from energy import valid_weight

REFERENCE_KG = 70.0


def parse_weight(value):
    value = (
        value.strip()
        .lower()
        .replace("公斤", "")
        .replace("千克", "")
        .replace("kg", "")
        .strip()
    )
    if not value:
        return REFERENCE_KG, True
    factor = 0.5 if value.endswith("斤") else 1.0
    if factor == 0.5:
        value = value[:-1]
    return valid_weight(float(value) * factor), False


def snapshot(r, kg, final=False):
    e = r["energy"]
    confirmed = e["active_kcal_per_kg"] * kg
    pending = 0 if final else e.get("pending_kcal_per_kg", 0) * kg
    met = None if final else r.get("met")
    return confirmed, pending, (met - 1) * kg / 60 if met else 0.0


class Recorder:
    header = (
        "时间秒",
        "状态",
        "动作",
        "完成次数",
        "有效秒数",
        "实时活动千卡",
        "未计入暂估千卡",
        "确认活动千卡",
        "参考千卡每分钟",
        "深蹲阶段",
        "髋部下降百分比",
        "每分钟完整周期数",
        "完成动作",
        "热量记账",
        "识别状态",
        "体重依据",
    )

    def __init__(self, folder, kind):
        self.path = Path(folder) / (
            datetime.now().strftime("%Y%m%d_%H%M%S_%f") + "_" + kind + ".csv"
        )
        self.rows = []
        self.written = 0
        self.last_s = -1
        self.weight = None
        self.last_event = None
        self.last_phase = None
        self.error = ""
        self.finished = False

    def add(self, r, weight, final=False):
        if self.finished:
            return
        e = r["energy"]
        t = e["elapsed_s"]
        phase = r.get("squat_phase", "")
        stage = phase.split(" ")[0]
        if (
            final
            or stage != self.last_phase
            or int(t) > self.last_s
            or r.get("event")
            or r.get("action") == "reacquire"
            or self.last_event != r["quality"]
        ):
            self.last_phase = stage
            self.last_s = int(t)
            self.last_event = r["quality"]
            self.rows.append(
                (
                    t,
                    "结束" if final else "暂停" if r["quality"] == "paused" else "采样",
                    r["label"],
                    sum(r["counts"].values()),
                    e["covered_s"],
                    *snapshot(r, 1.0, final),
                    phase,
                    r.get("squat_depth", ""),
                    r.get("cadence") or "",
                    r["label"] if r.get("event") and not final else "",
                    e.get("credit_note", "") if not final else "",
                    r.get("phase", "") if r.get("phase") else "",
                )
            )
            self.finished = final
            self.flush(weight)

    @staticmethod
    def render(row, weight):
        kg, sample = weight
        (
            t,
            status,
            label,
            n,
            secs,
            done,
            pending,
            rate,
            phase,
            depth,
            cadence,
            event,
            credit,
            status_note,
        ) = row
        unit = 1.0 if kg is None else kg
        return [
            f"{t:.3f}",
            status,
            label,
            n,
            f"{secs:.3f}",
            f"{unit * done:.5f}",
            f"{unit * pending:.5f}",
            f"{unit * done:.5f}",
            f"{unit * rate:.3f}",
            phase,
            depth,
            cadence,
            event,
            credit,
            status_note,
            "未填 · 每公斤" if kg is None else "70 kg 示例" if sample else "已填体重",
        ]

    def flush(self, weight):
        if not self.rows:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.weight != weight or not self.path.exists() or self.error:
                # Complete a new copy before replacing the current trace.
                tmp = self.path.with_suffix(".tmp")
                with tmp.open("w", encoding="utf-8-sig", newline="") as f:
                    wr = csv.writer(f)
                    wr.writerow(
                        [
                            x.replace("千卡", "千卡/公斤") if weight[0] is None else x
                            for x in self.header
                        ]
                    )
                    wr.writerows(self.render(row, weight) for row in self.rows)
                os.replace(tmp, self.path)
            elif len(self.rows) > self.written:
                with self.path.open("a", encoding="utf-8", newline="") as f:
                    csv.writer(f).writerows(
                        self.render(row, weight) for row in self.rows[self.written :]
                    )
            self.written = len(self.rows)
            self.weight = weight
            self.error = ""
        except OSError:
            self.error = "本机记录写入失败，请关闭正在占用的表格并检查文件权限。"
