"""Tk presentation and independent local numeric records for anonymous tracks."""

from tkinter import ttk
from activity_log import Recorder
from workout import Workout


class GroupRecorder:
    def __init__(self, folder, kind, panel):
        self.folder, self.kind, self.panel = folder, kind, panel
        self.logs = {}

    @property
    def error(self):
        return next((x.error for x in self.logs.values() if x.error), "")

    def add(self, packet, weight, final=False):
        for pid, result in packet["people" if final else "updates"].items():
            if pid not in self.logs:
                self.logs[pid] = Recorder(self.folder, self.kind + "_" + pid)
            self.logs[pid].add(result, self.panel.mass(pid), final)

    def flush(self, weight):
        for pid, log in self.logs.items():
            if pid == self.panel.selected or log.error:
                log.flush(self.panel.mass(pid))


class GroupPanel:
    def __init__(self, app, top):
        self.app = app
        self.data = self.selected = None
        self.weights = {}
        self.picker = ttk.Combobox(top, width=7, state="readonly")
        self.picker.bind(
            "<<ComboboxSelected>>", lambda e: self.select(self.picker.get())
        )
        self.empty = Workout().push(0, [])

    def begin(self, enabled):
        self.data = self.selected = None
        self.weights.clear()
        self.picker.set("")
        self.picker["values"] = ()
        self.app.entry.configure(state="normal")
        if enabled:
            self.picker.pack(side="left", padx=6)
            self.app.kg.set("")
            self.app.entry.configure(state="disabled")
            self.app.mass_label.configure(text="请选择编号")
        else:
            self.picker.pack_forget()

    def mass(self, pid):
        return self.weights.get(pid, (None, False))

    def select(self, pid):
        if not self.data or pid not in self.data["people"]:
            return
        self.selected = pid
        self.picker.set(pid)
        a = self.app
        a.outcome = self.data["people"][pid]
        a.entry.configure(state="normal")
        kg, _ = self.mass(pid)
        a.kg.set("" if kg is None else f"{kg:g}")
        a.startline = 0
        if a.view == "end":
            a.action.configure(text=pid + " · 测试结束")
            a.hint.configure(text="切换顶部编号查看每人的结果")
        a.draw()

    def receive(self, packet):
        self.data = packet
        ids = tuple(packet["people"])
        if tuple(self.picker["values"]) != ids:
            self.picker["values"] = ids
        if self.selected is None and ids:
            self.select(ids[0])
        return packet["people"].get(self.selected, self.empty)

    def decorate(self):
        a = self.app
        pid = self.selected
        boxes = self.data["boxes"]
        a.flag.configure(text=f"{len(boxes)} 人可见")
        seconds = int(self.data["group_time"])
        a.values[3].configure(text=f"{seconds // 60:02}:{seconds % 60:02}")
        if not pid:
            a.hint.configure(text="请进入画面，保持适当间距")
        elif pid not in boxes:
            a.action.configure(text=pid + " · 暂未跟踪")
            a.hint.configure(text="切换顶部编号查看其他人")
        else:
            a.action.configure(
                text=pid + "  " + a.outcome["label"],
                font=("Microsoft YaHei UI", -21, "bold"),
            )
        if not (a.log and a.log.error):
            a.info.configure(
                text="轨迹重叠，暂停不确定的计次，请分开站位"
                if self.data["uncertain"]
                else "顶部选择编号，再分别填体重。离开后新编号需重新填写。缩放会重建编号。"
            )

    def draw(self, c, text, w, h, dest):
        fw, fh = self.data["frame_size"]
        dw, dh = dest
        for pid, (x, y, u, v) in self.data["boxes"].items():
            if self.data["mirror"]:
                x, u = fw - u, fw - x
            x, u = [(w - dw) / 2 + i * dw / fw for i in (x, u)]
            y, v = [(h - dh) / 2 + i * dh / fh for i in (y, v)]
            result = self.data["people"][pid]
            kg, _ = self.mass(pid)
            val = result["energy"]["active_kcal_per_kg"]
            kcal = f"{val * kg:.3f} kcal" if kg else f"{val:.5f} kcal/kg"
            color = "#59e3bb" if pid == self.selected else "#a9ccff"
            c.create_rectangle(x, y, u, v, outline=color, width=2)
            left = max(0, min(w - 182, (x + u) / 2 - 90))
            top = max(1, min(h - 48, y - 48))
            c.create_rectangle(
                left, top, left + 182, top + 46, fill="#0b1829", outline=color
            )
            text(left + 7, top + 12, pid + "  " + result["label"], 13, color, True, "w")
            text(
                left + 7,
                top + 33,
                f"{sum(result['counts'].values())} 次  ·  " + kcal,
                12,
                "#ffffff",
                False,
                "w",
            )
