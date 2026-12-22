"""Tk presentation and independent local numeric records for anonymous tracks."""

from tkinter import ttk, BooleanVar
from datetime import datetime
from pathlib import Path
import csv
from activity_log import Recorder
from core.gluard36.workout import LABELS
from workout import Workout


class GroupRecorder:
    def __init__(self, folder, kind, panel):
        self.folder, self.kind, self.panel = folder, kind, panel
        self.logs = {}
        self.summary=Path(folder)/(datetime.now().strftime("%Y%m%d_%H%M%S_%f")+"_全场汇总.csv")
        self.final=None
        self.failure=""
        self.absorbed=set()
        self.diagnostics={}

    @property
    def error(self):
        return self.failure or next((x.error for x in self.logs.values() if x.error), "")

    def add(self, packet, weight, final=False):
        self.diagnostics.update(packet.get("diagnostics",{}))
        for src,dest in packet.get("joined",{}).items():
            if src not in self.absorbed and src in self.logs and dest in self.logs:
                old, current = self.logs[dest], self.logs[src]
                if old.rows:
                    # Combine the temporary segment into a single cumulative
                    # timeline in per-kg units before rendering the chosen mass.
                    offset = old.rows[-1]
                    for row in current.rows:
                        item=list(row)
                        for j in (0,3,4,5):
                            item[j]+=offset[j]
                        old.rows.append(tuple(item))
                    old.weight=None
                    old.flush(self.panel.mass(dest))
                    if not old.error and current.path.exists():
                        try:
                            current.path.rename(current.path.with_suffix(".merged"))
                        except OSError:
                            self.failure="临时轨迹已接续，汇总请以全场记录为准"
                self.logs.pop(src,None)
                self.absorbed.add(src)
        for pid, result in packet["people" if final else "updates"].items():
            if pid not in self.logs:
                self.logs[pid] = Recorder(self.folder, self.kind + "_" + pid)
            self.logs[pid].add(result, self.panel.mass(pid), final)

        if final:
            self.final=packet
            self.export()

    def export(self):
        if not self.final:
            return
        try:
            if self.diagnostics:
                self.summary.parent.mkdir(exist_ok=True, parents=True)
                path = self.summary.with_name(self.summary.name.replace("全场汇总", "跟踪诊断"))
                with path.open("w",encoding="utf-8-sig",newline="") as f:
                    diagnostic = csv.writer(f)
                    diagnostic.writerow(["内部轨迹","本场编号","开始秒","最后更新秒","有效观察帧",
                                         "连续可见累计秒","未检测帧","重叠或暂停帧","短断帧恢复次数",
                                         "未编号暂估千卡/公斤（不计入个人）"])
                    diagnostic.writerows(self.diagnostics.values())
            if not self.final["people"]:
                return
            with self.summary.open("w",encoding="utf-8-sig",newline="") as f:
                writer=csv.writer(f)
                writer.writerow(["本场编号","已接续的临时编号","次数","有效秒","体重kg","已确认千卡/公斤","额外估算千卡/公斤","已确认千卡","额外估算千卡","动作明细","含暂估合计千卡/公斤","含暂估合计千卡","骑行有效秒"])
                for pid,r in self.final["people"].items():
                    e=r["energy"]
                    kg=self.panel.mass(pid)[0]
                    a,b=e["active_kcal_per_kg"],e.get("extra_per_kg",0.)
                    links=" ".join(k for k,v in self.final.get("joined",{}).items() if v==pid)
                    writer.writerow([pid,links,sum(r["counts"].values()),round(e["covered_s"],3),kg or "",
                                     round(a,7),round(b,7),round(a*kg,5) if kg else "",round(b*kg,5) if kg else "",
                                     " ".join(f"{LABELS.get(k,k)}×{n}" for k,n in r["counts"].items()),
                                     round(a+b,7),round((a+b)*kg,5) if kg else "",
                                     round(e["by_action"].get("bike",{}).get("seconds",0.),3)])
            self.failure=""
        except OSError:
            self.failure="汇总保存失败，请关闭占用的文件"

    def flush(self, weight):
        self.export()
        for pid, log in self.logs.items():
            if pid == self.panel.selected or log.error:
                log.flush(self.panel.mass(pid))


class GroupPanel:
    def __init__(self, app, top):
        self.app = app
        self.data = self.selected = None
        self.weights = {}
        self.last_visible = None
        self.pin=BooleanVar(value=False)
        self.lock=ttk.Checkbutton(top,text="锁定编号",variable=self.pin)
        self.picker = ttk.Combobox(top, width=7, state="readonly")
        self.picker.bind(
            "<<ComboboxSelected>>", lambda e: self.choose()
        )
        self.empty = Workout().push(0, [])

    def make_return_controls(self, parent):
        self.return_bar = ttk.Frame(parent)
        self.target = ttk.Combobox(self.return_bar, width=7, state="readonly")
        self.target.pack(side="left", padx=2)
        self.resume = ttk.Button(self.return_bar, command=self.request_return)
        self.resume.pack(side="left", fill="x", expand=True)
        self.target.bind("<<ComboboxSelected>>", lambda _: self.refresh_return())
        self.origin = None

    def refresh_return(self):
        opts = self.data.get("options",{}).get(self.selected,{})
        if not opts or self.app.view != "stream" or not self.app.active:
            self.return_bar.pack_forget()
            self.origin = None
            return
        if self.origin != self.selected or tuple(self.target["values"]) != tuple(opts):
            self.target["values"] = tuple(opts)
            self.target.set("原编号")
            self.origin = self.selected
        chosen = self.target.get()
        self.resume.configure(text=(f"确认 {self.selected} 是 {chosen}" if chosen in opts
                                    else "选原编号，手动接回"),
                              state="normal" if chosen in opts else "disabled")
        if not self.return_bar.winfo_manager():
            self.return_bar.pack(before=self.app.help,fill="x",pady=(0,5))

    def request_return(self):
        active = self.app.active
        if active is None or self.origin != self.selected:
            return
        command = self.data.get("options",{}).get(self.selected,{}).get(self.target.get())
        if command and hasattr(active.group, "requests"):
            active.group.requests.put(command)
            self.target.set("原编号")
            self.refresh_return()

    def begin(self, enabled):
        self.return_bar.pack_forget()
        self.origin = None
        self.data = self.selected = None
        self.weights.clear()
        self.last_visible = None
        self.pin.set(False)
        self.picker.set("")
        self.picker["values"] = ()
        self.app.entry.configure(state="normal")
        if enabled:
            self.picker.pack(side="left", padx=6)
            self.lock.pack(side="left")
            self.app.kg.set("")
            self.app.entry.configure(state="disabled")
            self.app.mass_label.configure(text="请选择编号")
        else:
            self.picker.pack_forget()
            self.lock.pack_forget()

    def mass(self, pid):
        return self.weights.get(pid, (None, False))

    def choose(self):
        self.pin.set(True)
        self.select(self.picker.get())

    def select(self, pid):
        if not self.data or pid not in self.data["people"]:
            return
        self.selected = pid
        self.last_visible = self.data["group_time"] if pid in self.data["boxes"] else None
        self.picker.set(pid)
        self.refresh_return()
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
        visible=tuple(packet["boxes"])
        joined=packet.get("joined",{})
        for src, target in joined.items():
            if src in self.weights and self.weights[src][0] and not self.mass(target)[0]:
                self.weights[target]=self.weights.pop(src)
        # Brief loss of a measurement must not move the focus to a bystander.
        now = packet["group_time"]
        if self.selected in visible:
            self.last_visible = now
        if self.selected in joined:
            self.select(joined[self.selected])
        elif ids and self.selected not in ids:
            self.select(visible[0] if visible else ids[0])
        elif (visible and self.selected not in visible and not self.pin.get()
              and (self.last_visible is None or now - self.last_visible > 1.25)
              and not packet["uncertain"] and self.app.root.focus_get() is not self.app.entry):
            self.select(visible[0])
        self.refresh_return()
        return packet["people"].get(self.selected, self.empty)

    def decorate(self):
        a = self.app
        pid = self.selected
        boxes = self.data["boxes"]
        a.flag.configure(text=f"{len(boxes)} 人可见")
        if pid and pid in boxes and not a.active.paused.is_set():
            a.hint.configure(text=("已锁定编号" if self.pin.get() else "自动跟随")+
                             (" · 已接回原编号" if pid in self.data.get("reconnected",{}) else "")+
                             (" · 填体重后显示个人千卡" if not self.mass(pid)[0] else ""))
        seconds = int(self.data["group_time"])
        a.values[3].configure(text=f"{seconds // 60:02}:{seconds % 60:02}")
        if not pid:
            if self.data.get("pending_tracks"):
                a.action.configure(text="正在确认入画")
            a.hint.configure(text="正在确认入画，请保持肩臂可见" if self.data.get("pending_tracks")
                             else "请进入画面，保持适当间距")
        elif pid not in boxes:
            a.action.configure(text=pid + " · 暂未跟踪")
            a.hint.configure(text="短暂丢失，等待恢复" if pid in self.data.get("updates", {})
                             else "切换顶部编号查看其他人")
        else:
            a.action.configure(
                text=pid + "  " + a.outcome["label"],
                font=("Microsoft YaHei UI", -21, "bold"),
            )
        if self.data.get("checking"):
            a.hint.configure(text="正在核对原编号，请短暂正对镜头")
        elif self.data.get("notice"):
            a.hint.configure(text=self.data["notice"])
        elif pid in boxes and self.data.get("options",{}).get(pid):
            a.hint.configure(text="如为离屏后返回，请正对镜头或在下方选原编号接回")
        if self.data.get("profile") and a.on_lan():
            native_w,native_h = a.active.native
            a.zoom_label.configure(text=f"{native_w}×{native_h}  ·  {a.active.view.zoom:.2f}×   |   {self.data['profile']}")
        if not (a.log and a.log.error) and (self.data["uncertain"] or not getattr(a,"slow_live",False)):
            a.info.configure(
                text="轨迹重叠，暂停不确定的计次，请分开站位"
                if self.data["uncertain"]
                else "人脸复核暂不可用，可选原编号手动接回" if (
                    not self.data.get("faces") or self.data.get("face_error"))
                else "已采集本场复核样本 · 仅在内存中使用" if pid in self.data.get("face_ready",set())
                else "请短暂正对镜头，以便离屏后找回原编号"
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
            energy = result["energy"]
            val = (energy["active_kcal_per_kg"] + energy.get("pending_kcal_per_kg",0.)
                   + energy.get("extra_per_kg",0.))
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
                f"{sum(result['counts'].values())} 次  ·  约 " + kcal,
                12,
                "#ffffff",
                False,
                "w",
            )
