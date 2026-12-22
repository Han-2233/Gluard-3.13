"""Gluard local workout. The camera opens only after an explicit Start."""

import queue
import os

os.environ.setdefault("OPENCV_LOG_LEVEL", "SILENT")
from pathlib import Path
from activity_log import parse_weight, snapshot, Recorder
from daily import EXERCISES
from training import TRAINING
from fitness import EXTRA
from gym import MACHINES, UNITS
import time
import tkinter as tk
from tkinter import filedialog

from PIL import Image, ImageTk

from capture313 import Stream, CAMERAS, PC
from rtsp_camera import LAN, HOST
from workout import LABELS, MODES
from group313 import GroupPanel, GroupRecorder

BG = "#0b111b"
CARD = "#152131"
SOFT = "#203144"
INK = "#f1f5fa"
MUTED = "#abbdce"
SEA = "#59e3bb"
ORANGE = "#ffc584"
FONT = "Microsoft YaHei UI"
SCALE = 1.0


def native_display():
    if os.name == "nt":
        import ctypes

        ctypes.windll.user32.SetProcessDPIAware()


def px(n):
    return round(n * SCALE)


def label(parent, text, size=14, fg=INK, bold=False, bg=None, **kwargs):
    return tk.Label(
        parent,
        text=text,
        font=(FONT, -px(size), "bold" if bold else "normal"),
        bg=bg or parent.cget("bg"),
        fg=fg,
        anchor="w",
        bd=0,
        **kwargs,
    )


def btn(p, title, call, bg=SOFT, fg=INK):
    return tk.Button(
        p,
        text=title,
        font=(FONT, -px(15), "bold"),
        command=call,
        bg=bg,
        fg=fg,
        activebackground="#97f5dc",
        activeforeground=BG,
        bd=0,
        highlightthickness=0,
        cursor="hand2",
        pady=10,
        padx=9,
        disabledforeground="#7d92a5",
    )


def mmss(t):
    return f"{int(t) // 60:02d}:{int(t) % 60:02d}"


class App:
    def __init__(self, root, password=None):
        global SCALE
        SCALE = min(
            1.35,
            max(
                1,
                min(root.winfo_screenwidth() / 1770, root.winfo_screenheight() / 1100),
            ),
        )
        self.root = root
        self._password = password
        self.full = False
        self.drag = None
        root.title("Gluard  |  实时运动测试  3.13")
        root.configure(bg=BG)
        root.geometry(
            f"{min(px(1110), root.winfo_screenwidth() - 42)}x{min(px(760), root.winfo_screenheight() - 95)}"
        )
        root.minsize(px(955), px(650))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", lambda e: self.fullscreen() if self.full else self.end())
        root.bind("<F11>", lambda e: self.fullscreen())
        self.active = None
        self.frame = None
        self.photo = None
        self.kg = tk.StringVar()
        self.weight = parse_weight("")
        self.folder = Path(__file__).resolve().parent / "运动记录"
        self.log = None
        self.mode = tk.StringVar(value="自动识别")
        self.index = tk.StringVar(value="手机超广角")
        self.pose = tk.BooleanVar(value=True)
        self.vig = tk.BooleanVar()
        self.outcome = None
        self.note = ""
        self.last = 0
        self.view = "idle"
        self.ids = []
        top = tk.Frame(root, bg=BG)
        top.pack(fill="x", padx=24, pady=(15, 11))
        label(top, "GLUARD", 20, SEA, True).pack(side="left")
        label(top, "  /  实时运动测试  3.13", 20, INK, True).pack(side="left")
        self.source = label(top, "○  手机 USB 待连接", 14, MUTED)
        self.source.pack(side="right")
        for caption, fn in [
            ("运动记录", self.open_logs),
            ("动作清单与示范", self.guide),
        ]:
            b = btn(top, caption, fn)
            b.configure(font=(FONT, -px(13), "bold"), pady=3)
            b.pack(side="right", padx=(0, 12))
        bottom = tk.Frame(root, bg=BG)
        bottom.pack(side="bottom", fill="x", padx=23, pady=(10, 15))
        self.info = label(
            bottom, "请确保全身入画。开始后自然站立两秒，再开始动作。", 13, MUTED
        )
        self.info.pack(side="left")
        self.perf = label(bottom, "Esc  停止测试", 13, MUTED)
        self.perf.pack(side="right")
        strip = tk.Frame(root, bg=BG)
        strip.pack(side="bottom", fill="x", padx=22, pady=(12, 0))
        self.values = []
        self.units = []
        for j, (title, init) in enumerate(
            [
                ("已确认活动热量", "0.000"),
                ("额外估算 · 含待确认", "0.000"),
                ("当前速率", "0.00"),
                ("测试时长", "00:00"),
            ]
        ):
            strip.columnconfigure(j, weight=1, uniform="stat")
            cell = tk.Frame(strip, bg=CARD)
            cell.grid(
                row=0,
                column=j,
                padx=(0 if not j else 5, 0 if j == 3 else 5),
                sticky="ew",
            )
            box = tk.Frame(cell, bg=CARD)
            box.pack(fill="x", padx=14, pady=(10, 1))
            label(box, title, 14, MUTED).pack(side="left")
            u = label(box, ["示例 kcal", "示例 kcal", "kcal / 分钟", ""][j], 12, MUTED)
            u.pack(side="right")
            self.units.append(u)
            val = label(cell, init, 30, SEA if j == 0 else INK, True)
            val.pack(fill="x", padx=14, pady=(0, 8))
            self.values.append(val)
        main = tk.Frame(root, bg=BG)
        main.pack(fill="both", expand=True, padx=22)
        side = tk.Frame(main, bg=CARD, width=px(312))
        side.pack(side="right", fill="y", padx=(13, 0))
        side.pack_propagate(False)
        stage = tk.Frame(main, bg="#07101a")
        stage.pack(side="left", fill="both", expand=True)
        self.main, self.stage = main, stage
        self.panels = (top, bottom, strip, side)
        self.toolbar = tk.Frame(stage, bg=CARD)
        self.zoom_label = label(self.toolbar, "主码流", 13, SEA, True)
        self.zoom_label.pack(side="left", padx=(12, 8))
        self.expand = btn(self.toolbar, "全屏 F11", self.fullscreen)
        for b in (
            self.expand,
            btn(self.toolbar, "复位", lambda: self.focus(1)),
            btn(self.toolbar, "4×", lambda: self.focus(4)),
            btn(self.toolbar, "2×", lambda: self.focus(2)),
        ):
            b.configure(pady=4, font=(FONT, -px(13), "bold"))
            b.pack(side="right", padx=3, pady=4)
        label(self.toolbar, "滚轮缩放 · 拖动取景", 12, MUTED).pack(side="right", padx=8)
        self.video = tk.Canvas(
            stage, bg="#091420", highlightthickness=0, width=600, height=380
        )
        self.video.pack(fill="both", expand=True)
        self.video.bind("<Configure>", lambda e: self.draw())
        self.startline = 0
        self.video.bind("<MouseWheel>", self.scroll_results)
        self.video.bind("<ButtonPress-1>", self.grab)
        self.video.bind("<B1-Motion>", self.pan)
        self.video.bind("<ButtonRelease-1>", lambda e: setattr(self, "drag", None))
        self.video.bind("<Double-Button-1>", lambda e: self.fullscreen())
        self.cfg = []

        def row(top=0):
            bar = tk.Frame(side, bg=CARD)
            bar.pack(fill="x", padx=16, pady=(top, 0))
            return bar

        def menu(p, var, choices):
            v = tk.OptionMenu(p, var, *choices)
            v.configure(
                bg=SOFT,
                fg=INK,
                activebackground="#33506d",
                activeforeground=INK,
                bd=0,
                highlightthickness=0,
                font=(FONT, -px(14)),
            )
            v["menu"].configure(font=(FONT, -px(14)))
            self.cfg.append(v)
            return v

        def tick(p, text, v, cmd=None):
            return tk.Checkbutton(
                p,
                text=text,
                variable=v,
                command=cmd,
                bg=CARD,
                fg=MUTED,
                font=(FONT, -px(13)),
                activebackground=CARD,
                activeforeground=SEA,
                selectcolor=SOFT,
                highlightthickness=0,
                bd=0,
            )

        self.multi = tk.BooleanVar()
        group_toggle = tick(top, "多人检测", self.multi, self.mode_changed)
        group_toggle.configure(bg=BG, activebackground=BG)
        group_toggle.pack(side="left", padx=(12, 0))
        self.cfg.append(group_toggle)
        self.group = GroupPanel(self, top)
        self.go = btn(side, "开启手机镜头", lambda: self.start("camera"), SEA, BG)
        self.go.pack(side="bottom", fill="x", padx=15, pady=(8, 14))
        actions = tk.Frame(side, bg=CARD)
        actions.pack(side="bottom", fill="x", padx=15)
        self.file = btn(actions, "本地视频", lambda: self.start("file"))
        self.demo = btn(actions, "合成演示", lambda: self.start("demo"))
        self.file.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.demo.pack(side="right", fill="x", expand=True, padx=(4, 0))
        self.pause = btn(actions, "暂停计入", self.toggle)
        now = row(9)
        label(now, "当前动作", 14, MUTED).pack(side="left")
        self.flag = label(now, "待开始", 13, SEA, True)
        self.flag.pack(side="right")
        self.action = label(row(4), "等待画面", 27, INK, True)
        self.action.pack(fill="x")
        self.hint = label(
            row(3),
            "连接安卓手机，选择手机镜头",
            13,
            SEA,
            wraplength=px(274),
            justify="left",
            height=2,
        )
        self.hint.pack(fill="x")
        record = row(4)
        self.reps = label(record, "完整次数   0", 15, INK, True)
        self.reps.pack(side="left")
        self.valid = label(record, "计入 0.0 秒", 13, MUTED)
        self.valid.pack(side="right")
        self.lastrep = label(row(4), "尚无完整动作", 13, MUTED)
        self.lastrep.pack(fill="x")
        tk.Frame(row(6), height=1, bg="#334456").pack(fill="x")
        ctrl = row(7)
        label(ctrl, "体重 kg", 14, MUTED).pack(side="left")
        ent = tk.Entry(
            ctrl,
            textvariable=self.kg,
            fg=INK,
            bg=SOFT,
            insertbackground=SEA,
            font=(FONT, -px(16), "bold"),
            width=7,
            justify="center",
            bd=0,
        )
        ent.pack(side="left", ipady=4, padx=(8, 7))
        self.entry = ent
        self.mass_label = label(ctrl, "示例 70 kg", 13, ORANGE, True)
        self.mass_label.pack(side="right")
        settings = row(7)
        menu(settings, self.mode, list(MODES)).pack(
            side="left", fill="x", expand=True, padx=(0, 4)
        )
        menu(settings, self.index, list(CAMERAS)).pack(
            side="right", fill="x", expand=True, padx=(4, 0)
        )
        choices = row(6)
        tick(choices, "骨架叠加", self.pose, self.overlay).pack(side="left")
        high = tick(choices, "高强度开合跳", self.vig)
        high.pack(side="right")
        self.cfg.append(high)
        self.help = label(
            row(6),
            "留空显示 70 kg 示例，可随时填体重。\n仅保存本机数值记录，不录视频。",
            13,
            MUTED,
            justify="left",
        )
        self.help.pack(fill="x")
        self.group.make_return_controls(self.help.master)
        self.kg.trace_add("write", self.weight_changed)
        self.mode.trace_add("write", self.mode_changed)
        self.index.trace_add("write", self.source_changed)
        root.after(25, self.poll)

    def source_changed(self, *args):
        if self.active:
            return
        lan = self.index.get() == LAN
        self.go.configure(text="连接高清摄像头" if lan else "开启电脑镜头" if self.index.get()==PC else "开启手机镜头")
        self.source.configure(
            text=f"○  局域网 · {HOST}" if lan else "○  电脑内置摄像头" if self.index.get()==PC else "○  手机 USB 待连接", fg=MUTED
        )
        self.mode_changed()

    def mode_changed(self, *args):
        kind = MODES[self.mode.get()]
        if self.view == "idle":
            self.draw()
        if self.multi.get() and not self.active:
            self.hint.configure(text="多人分开站位，开始后选择顶部编号")
            self.help.configure(text="多人按编号分别填写体重。\n空体重显示每公斤热量。")
            self.info.configure(
                text="进入画面后分配临时编号。合成演示仅供单人预览。", fg=MUTED
            )
            return
        if kind in MACHINES:
            self.hint.configure(text=MACHINES[kind][-1])
            self.info.configure(
                text="选择合成演示可先看动作。实测请固定镜头，保持画面水平。", fg=MUTED
            )
            self.help.configure(
                text="按完整周期计数，阻力由器械设定。\n热量按参考强度估算。", fg=MUTED
            )
        else:
            self.hint.configure(
                text="连接主码流后，滚轮放大到全身入画"
                if self.index.get() == LAN
                else "让肩、手腕和双脚进入画面" if self.index.get()==PC else "连接安卓手机，选择手机镜头"
            )
            self.info.configure(
                text="请确保全身入画。开始后自然站立两秒，再开始动作。", fg=MUTED
            )
            self.help.configure(
                text="留空显示 70 kg 示例，可随时填体重。\n仅保存本机数值记录，不录视频。",
                fg=MUTED,
            )

    def weight_changed(self, *args):
        try:
            weight = parse_weight(self.kg.get())
        except (ValueError, OverflowError):
            self.mass_label.configure(text="体重无效", fg=ORANGE)
            self.info.configure(
                text="体重无效。仍按上次有效值计算，请填公斤数或留空。", fg=ORANGE
            )
            return
        if self.group.data and self.group.selected:
            self.group.weights[self.group.selected] = (
                (None, False) if weight[1] else weight
            )
            if weight[1]:
                weight = (1.0, False)
        self.weight = weight
        kg, sample = weight
        self.mass_label.configure(
            text="示例 70 kg" if sample else f"按 {kg:g} kg",
            fg=ORANGE if sample else SEA,
        )
        if self.group.data and self.group.selected:
            self.mass_label.configure(
                text=self.group.selected
                + (" 每公斤" if self.per_kg() else f" {kg:g} kg")
            )
        if self.outcome:
            if self.log is not None:
                self.log.flush(weight)
            self.update_numbers(self.outcome, self.view == "end")
            self.draw()
        if self.group.data:
            if self.view == "end":
                self.info.configure(
                    text="切换编号可查看每个人的明细。未填体重时热量单位为千卡/公斤。"
                )
            return
        if self.view != "stream":
            self.info.configure(
                text=self.log.error
                if self.log and self.log.error
                else "示例体重仅供演示，填本人公斤数可重算。"
                if sample
                else f"当前按 {kg:g} kg 计算。已完成的本轮数据也会同步更新，换人请修改体重。",
                fg=ORANGE if sample or self.log and self.log.error else MUTED,
            )

    def per_kg(self):
        return (
            self.group.data is not None
            and self.group.mass(self.group.selected)[0] is None
        )

    def update_numbers(self, r, final=False):
        kg, sample = self.weight
        done, pending, rate = snapshot(r, kg, final)
        e = r["energy"]
        if self.group.data:
            pending += kg * e.get("extra_per_kg",0.)
            if e.get("extra_rate") and not rate:
                rate = kg*(e["extra_rate"]-1)/60
        precision = 5 if self.per_kg() else 3
        self.values[0].configure(text=f"{done:.{precision}f}")
        self.values[1].configure(text=f"{pending:.{precision}f}")
        self.values[2].configure(
            text="—" if final else f"{rate:.4f}" if self.per_kg() else f"{rate:.2f}"
        )
        self.values[3].configure(text=mmss(self.group.data["group_time"] if self.group.data else e["elapsed_s"]))
        self.units[0].configure(
            text="示例 kcal" if sample else "kcal", fg=ORANGE if sample else SEA
        )
        self.units[1].configure(text="示例 kcal" if sample else "kcal")
        self.units[2].configure(text="kcal / 分钟")
        if self.per_kg():
            for u in self.units[:2]:
                u.configure(text="kcal/kg")
            self.units[2].configure(text="kcal/kg/分钟")
        self.valid.configure(text=f"计入 {e['covered_s']:.1f} 秒")
        unit = (
            UNITS.get(next(iter(r["counts"]), MODES[self.mode.get()]), "次")
            if len(r["counts"]) <= 1
            else "次"
        )
        self.reps.configure(text=f"完整{unit}数   " + str(sum(r["counts"].values())))
        self.lastrep.configure(
            text=("最近   " + r["recent"]) if r["recent"] else "尚无完整动作"
        )
        if self.group.data:
            basis = ("填体重可换算本场千卡" if self.per_kg()
                     else f"按 {kg:g} kg 估算 · 暂估会修正")
            units="千卡/公斤" if self.per_kg() else "千卡"
            self.help.configure(text=f"含暂估合计 {done+pending:.{precision}f} {units}\n{basis}",fg=SEA)
            if r.get("timed_bike") and not final:
                self.valid.configure(text=f"骑行 {e['by_action']['bike']['seconds']:.1f} 秒")
            return
        if final:
            self.help.configure(
                text="补填或修改体重，本轮千卡同步重算。\n换人测试请先修改体重。",
                fg=MUTED,
            )
        elif pending:
            self.help.configure(
                text=f"本次暂估 {pending:.3f} 千卡  /  MET {r['met']:.1f}\n完成后确认，中断会撤回暂估。",
                fg=ORANGE,
            )
        elif MODES[self.mode.get()] in MACHINES:
            self.help.configure(
                text="只确认完整周期，休息时不计入。\n热量按参考强度估算。", fg=MUTED
            )
        elif e["covered_s"] == 0:
            self.help.configure(
                text="暂未确认完整动作。可试双臂侧平举，\n再放回体侧，手肘和手腕需入镜。",
                fg=MUTED,
            )
        else:
            met = f"当前 MET {r['met']:.1f}" if r["met"] else "静止或未确认时停计"
            self.help.configure(
                text=met
                + (
                    "\n按有效时长估算，每秒记录到本机。"
                    if self.log
                    else "\n合成骨架演示，不保存记录。"
                ),
                fg=MUTED,
            )

    def open_logs(self):
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if self.log and self.log.error:
                self.log.flush(self.weight)
            if os.name == "nt":
                os.startfile(self.folder)
            else:
                self.info.configure(text=str(self.folder))
        except OSError:
            self.info.configure(text="无法打开本机记录目录", fg=ORANGE)

    def guide(self):
        if getattr(self, "guidebox", None) and self.guidebox.winfo_exists():
            self.guidebox.lift()
            return
        win = self.guidebox = tk.Toplevel(self.root)
        win.title("动作清单与取景提示")
        win.configure(bg=BG)
        win.geometry(f"690x{min(710, self.root.winfo_screenheight() - 100)}")
        label(win, "动作清单与取景提示", 19, SEA, True).pack(
            fill="x", padx=20, pady=(14, 6)
        )
        label(
            win,
            "建议每次用 2 秒，先回到起始姿势。上肢动作可只拍肩、肘和手腕。",
            14,
            MUTED,
        ).pack(fill="x", padx=20)
        footer = tk.Frame(win, bg=BG)
        footer.pack(side="bottom", fill="x", padx=20, pady=12)

        def play(kind):
            win.destroy()
            self.mode.set("自动识别")
            self.start(kind)

        if not self.active:
            btn(footer, "新增动作 · 8 项", lambda: play("extra"), SEA, BG).pack(
                side="left", padx=(0, 8)
            )
            btn(footer, "训练示范 · 14 项", lambda: play("training"), SEA, BG).pack(
                side="left"
            )
            btn(footer, "日常示范 · 11 项", lambda: play("daily")).pack(
                side="left", padx=8
            )
        btn(footer, "返回", win.destroy).pack(side="right")
        box = tk.Frame(win, bg=CARD)
        box.pack(fill="both", expand=True, padx=20, pady=(10, 0))
        scrollbar = tk.Scrollbar(box)
        scrollbar.pack(side="right", fill="y")
        txt = tk.Text(
            box,
            bg=CARD,
            fg=INK,
            font=(FONT, -14),
            padx=12,
            pady=10,
            bd=0,
            wrap="char",
            highlightthickness=0,
            yscrollcommand=scrollbar.set,
            spacing3=6,
        )
        txt.pack(fill="both", expand=True)
        scrollbar.configure(command=txt.yview)
        txt.tag_configure("name", foreground=SEA, font=(FONT, -14, "bold"))
        txt.insert("end", "器械训练 · 开始前在“自动识别”下拉框中选器械\n", "name")
        txt.insert(
            "end",
            "选好器械后点“合成演示”预览。自动模式也可识别侧面坐姿骑行，需看清握把的手和双脚的圆周运动。无法读取实际阻力或功率。\n",
        )
        for name, _, _, _, tip in MACHINES.values():
            txt.insert("end", name + "　", "name")
            txt.insert("end", tip + "。\n")
        txt.insert("end", "自动识别与其他专项\n", "name")
        for key, (name, _, _, _, tip) in {**EXTRA, **EXERCISES, **TRAINING}.items():
            txt.insert("end", name + "　", "name")
            txt.insert("end", tip + "。\n")
        for name, tip in [
            (
                "深蹲",
                "先自然站稳一秒，肩、髋、膝、脚踝入画。下蹲后站起计一次。",
            ),
            ("开合跳", "双脚向两侧分开且双手上举，最后手脚合拢。"),
            ("走动", "全身入画，横向连续走动，按时间统计。"),
            (
                "行走抬臂",
                "让肩、肘、腕、髋入画，抬起后再放下。完整动作单独计次，与行走重合的时间只计一次热量。",
            ),
            ("双臂前举", "侧对镜头，双手向前伸至肩高后放下，避免手腕重叠。"),
            (
                "多人检测",
                "开始前勾选，选择顶部编号分别填写体重。交叉遮挡、长时间离画或缩放后请核对编号。",
            ),
            ("俯卧撑", "侧面拍摄，双手支撑，屈肘下压后撑起。"),
            ("平板支撑", "侧面拍摄，身体平直稳定 1.5 秒后计时。"),
            ("波比跳", "站立、蹲撑、水平支撑、收腿、上举起跳、落地。"),
            ("无绳跳绳", "双手放低、双脚连续弹跳，也可手动选择专项。"),
            ("专项模式", "有绳跳绳与抗阻弯举请在开始前从下拉菜单选择。"),
            (
                "热量说明",
                "累计与暂估分开显示，完成后计入。单人空体重按 70 kg 示例，多人留空显示每公斤数值。",
            ),
        ]:
            txt.insert("end", name + "　", "name")
            txt.insert("end", tip + "\n")
        txt.configure(state="disabled")

    def on_lan(self):
        return self.active is not None and self.active.source == LAN

    def fullscreen(self):
        if not self.full and not self.on_lan():
            return
        if self.full:
            self.root.attributes("-fullscreen", False)
            self.root.state(self.previous_window)
            self.main.pack_configure(padx=22)
            for panel, options in zip(self.panels, self.packing):
                panel.pack(
                    before=self.stage if panel.master == self.main else self.main,
                    **options,
                )
            self.expand.configure(text="全屏 F11")
        else:
            self.previous_window = self.root.state()
            self.packing = [p.pack_info() for p in self.panels]
            for p in self.panels:
                p.pack_forget()
            self.main.pack_configure(padx=0)
            self.root.attributes("-fullscreen", True)
            self.expand.configure(text="退出全屏")
        self.full = not self.full

    def focus(self, factor, u=0.5, v=0.5):
        if self.on_lan():
            self.drag = None
            self.active.view = self.active.view.focus(factor, u, v)

    def grab(self, event):
        if self.on_lan() and self.photo:
            self.drag = (event.x, event.y, self.active.view)

    def pan(self, event):
        if self.on_lan() and self.photo and self.drag:
            x, y, start = self.drag
            self.active.view = start.move(
                (x - event.x) / (self.photo.width() * start.zoom),
                (y - event.y) / (self.photo.height() * start.zoom),
            )

    def scroll_results(self, event):
        if self.on_lan() and self.photo:
            u = 0.5 + (event.x - self.video.winfo_width() / 2) / self.photo.width()
            v = 0.5 + (event.y - self.video.winfo_height() / 2) / self.photo.height()
            if 0 <= u <= 1 and 0 <= v <= 1:
                self.focus(
                    self.active.view.zoom * (1.25 if event.delta > 0 else 0.8), u, v
                )
            return
        if self.view == "end":
            self.startline = max(0, self.startline + (-2 if event.delta > 0 else 2))
            self.draw()

    def draw(self):
        c = self.video
        w, h = c.winfo_width(), c.winfo_height()
        if min(w, h) < 50:
            return
        if self.on_lan():
            self.active.target = (w, h)
        c.delete("all")

        def text(x, y, msg, size=14, color=INK, bold=False, anchor="center"):
            c.create_text(
                x,
                y,
                text=msg,
                font=(FONT, -size, "bold" if bold else "normal"),
                fill=color,
                anchor=anchor,
            )

        if self.frame is not None:
            im = self.frame
            r = min(w / im.width, h / im.height)
            dest = (max(1, round(im.width * r)), max(1, round(im.height * r)))
            if im.size != dest:
                im = im.resize(dest, Image.Resampling.BILINEAR)
            self.photo = ImageTk.PhotoImage(im)
            c.create_image(w / 2, h / 2, image=self.photo)
            if self.group.data:
                self.group.draw(c, text, w, h, dest)
                return
            if self.outcome:
                kg, sample = self.weight
                done, pending, _ = snapshot(self.outcome, kg)
                lead = "示例 70 kg" if sample else f"{kg:g} kg"
                tag = f"  暂估 +{pending:.3f}" if pending else "  已确认"
                c.create_rectangle(14, 13, 352, 60, fill="#0a1723", outline="")
                text(26, 36, f"{done:.3f} 千卡", 21, SEA, True, "w")
                text(
                    338,
                    36,
                    lead + tag,
                    13,
                    ORANGE if sample or pending else MUTED,
                    False,
                    "e",
                )
            title = self.action.cget("text")
            if self.outcome and self.outcome["counts"]:
                key = self.outcome["shown"]
                n = self.outcome["counts"].get(key)
                if n:
                    title += f"  × {n}"
            rect = 18 + max(148, 28 + len(title) * 20)
            c.create_rectangle(16, h - 63, rect, h - 16, fill="#0e1b29", outline="")
            c.create_rectangle(16, h - 63, 20, h - 16, fill=SEA, outline="")
            text(32, h - 40, title, 18, INK, True, "w")
            return
        self.photo = None
        if self.view == "end" and self.outcome:
            r = self.outcome
            e = r["energy"]
            kg, sample = self.weight
            text(
                25,
                35,
                (self.group.selected or "本轮消耗")
                + (
                    f"   {e['active_kcal_per_kg']:.5f} 千卡/公斤"
                    if self.per_kg()
                    else f"   {kg * e['active_kcal_per_kg']:.3f} 千卡"
                ),
                22,
                SEA,
                True,
                "w",
            )
            text(
                w - 25,
                36,
                (
                    "未填体重"
                    if self.per_kg()
                    else "示例体重 70 kg"
                    if sample
                    else f"按 {kg:g} kg 估算"
                ),
                14,
                SEA,
                False,
                "e",
            )
            lines = [
                (
                    LABELS[k],
                    (str(r["counts"][k])+UNITS.get(k,"") if k in r["counts"] else "—"),
                    f"{v['seconds']:.1f}",
                    str(v["met"]),
                    f"{v['active_kcal_per_kg']:.5f}"
                    if self.per_kg()
                    else f"{kg * v['active_kcal_per_kg']:.3f}",
                )
                for k, v in e["by_action"].items()
                if v["seconds"] > 0 or r["counts"].get(k)
            ]

            if self.group.data:
                overview = [("全场编号", "次数", "有效秒", "已确认", "额外估算")]
                for pid, item in self.group.data["people"].items():
                    energy=item["energy"]
                    mass=self.group.mass(pid)[0]
                    fmt=lambda val: f"{val*mass:.3f} kcal" if mass else f"{val:.5f} /kg"
                    overview.append((pid + ("  当前" if self.group.selected==pid else ""),
                                     str(sum(item["counts"].values())), f"{energy['covered_s']:.1f}",
                                     fmt(energy["active_kcal_per_kg"]),fmt(energy.get("extra_per_kg",0.))))
                lines=overview+[("所选动作","次数","秒数","MET","活动热量")]+lines
            capacity = max(6, (h - 144) // 21)
            self.startline = min(self.startline, max(0, len(lines) - capacity))
            more = "    滚轮查看更多" if len(lines) > capacity else ""
            lines = lines[self.startline : self.startline + capacity]

            def line(y, items, col):
                for j, v in enumerate(items):
                    text(
                        [25, w * 0.36, w * 0.54, w * 0.72, w - 25][j],
                        y,
                        v,
                        min(15, max(10, int((h - 145) / max(1, len(lines)) * 0.78))),
                        col,
                        False,
                        "e" if j else "w",
                    )

            if lines:
                if not self.group.data:
                    line(75, ("动作", "次数", "秒数", "MET", "活动热量"), MUTED)
                for i, values in enumerate(lines):
                    line((80 if self.group.data else 104)+i*min(38,(h-146)/max(1,len(lines))), values,
                         SEA if values[0] in ("全场编号","所选动作") else INK)
            else:
                text(w / 2, h / 2 - 24, "没有确认完整动作或连续走动", 18, MUTED, True)
                text(
                    w / 2,
                    h / 2 + 12,
                    "请确认所需关节在画面内，完成动作后回到起始姿势",
                    14,
                    MUTED,
                )
            text(
                25,
                h - 29,
                f"计入 {e['covered_s']:.1f} 秒     /     未计入 {e['uncredited_s']:.1f} 秒"
                + more,
                14,
                SEA,
                False,
                "w",
            )
            return
        for i in range(0, w, 48):
            c.create_line(i, 0, i, h, fill="#10202e")
        for j in range(0, h, 48):
            c.create_line(0, j, w, j, fill="#10202e")
        x, y = w / 2, h / 2 - 36
        for i in (-1, 1):
            for j in (-1, 1):
                c.create_line(
                    x + i * 42,
                    y + j * 36,
                    x + i * 60,
                    y + j * 36,
                    x + i * 60,
                    y + j * 19,
                    fill=SEA,
                    width=3,
                )
        c.create_oval(x - 11, y - 22, x + 11, y, outline=INK, width=3)
        c.create_arc(
            x - 24,
            y + 7,
            x + 24,
            y + 42,
            start=0,
            extent=180,
            outline=INK,
            width=3,
            style=tk.ARC,
        )
        text(
            x,
            y + 82,
            "正在准备画面…"
            if self.active
            else "多人运动测试"
            if self.multi.get()
            else "单人运动测试",
            22,
            INK,
            True,
        )
        text(
            x,
            y + 119,
            MACHINES[MODES[self.mode.get()]][-1]
            if MODES[self.mode.get()] in MACHINES
            else "请正对镜头，后退至全身入画"
            if self.active
            else "上肢训练拍到肩、肘、腕即可。下肢训练请让双脚入画。",
            14,
            MUTED,
        )

    def overlay(self):
        if self.active:
            (
                self.active.overlay.set
                if self.pose.get()
                else self.active.overlay.clear
            )()

    def start(self, kind):
        if self.active:
            return
        try:
            kg, _ = parse_weight(self.kg.get())
        except ValueError:
            self.info.configure(
                text="体重请填正数，单位为公斤，最大 500。也可以留空。", fg=ORANGE
            )
            return
        if kind == "file":
            source = filedialog.askopenfilename(title="选择本地运动视频")
            if not source:
                return
        elif kind in ("demo", "daily", "training", "extra"):
            source = None
        else:
            source = self.index.get()
        if source == LAN:
            if not self._password:
                from camera_vault import load_password
                self._password = load_password()
                if not self._password:
                    self.info.configure(
                        text="没有可用的摄像头凭据，请检查本机 Windows 凭据管理器。", fg=ORANGE
                    )
                    return
            self.toolbar.pack(before=self.video, fill="x")
            self.zoom_label.configure(text="连接主码流…")
            self.root.state("zoomed")
            self.root.title("Gluard  |  高清运动测试  3.13  ·  局域网主码流")
        multi = self.multi.get() and kind in ("camera", "file")
        old_group = self.group.data is not None
        self.outcome = self.log = None
        self.group.begin(multi)
        if old_group and not multi:
            self.kg.set("")
            kg = self.weight[0]
        self.action.configure(font=(FONT, -px(27), "bold"))
        self.active = Stream(
            source,
            kg,
            MODES[self.mode.get()],
            self.vig.get(),
            multi=multi,
            daily=kind if kind in ("extra", "training") else kind == "daily",
            password=self._password if source == LAN else None,
        )
        self.log = (
            Recorder(
                self.folder,
                LAN
                if source == LAN
                else "USB" + self.index.get()
                if kind == "camera"
                else "视频",
            )
            if kind in ("camera", "file")
            else None
        )
        if multi:
            self.log = GroupRecorder(self.folder, "多人", self.group)
        self.startline = 0
        self.kind = kind
        self.overlay()
        self.outcome = None
        self.view = "stream"
        self.last = 0
        self.source.configure(
            text={
                "camera": "●  局域网 · " + HOST
                if source == LAN
                else "●  电脑镜头 · YOLO11m" if source==PC and "--gpu" in __import__("sys").argv else "●  " + self.index.get(),
                "file": "●  本地视频",
                "demo": "●  合成演示",
                "daily": "●  日常演示",
                "training": "●  训练演示",
                "extra": "●  新增动作演示",
            }[kind],
            fg=SEA,
        )
        self.units[0].configure(text="示例 kcal" if self.weight[1] else "kcal")
        for z in self.cfg:
            z.configure(state="disabled")
        for z in self.values:
            z.configure(text="—")
        self.file.pack_forget()
        self.demo.pack_forget()
        self.pause.configure(text="暂停计入", state="normal", bg=SOFT, fg=INK)
        self.pause.pack(fill="x")
        self.go.configure(text="停止并看结果", bg="#ffbda4", command=self.end)
        self.flag.configure(text="正在启动", fg=ORANGE)
        self.info.configure(text="正在加载画面与识别模型，请稍候。", fg=MUTED)
        self.action.configure(text="准备中")
        self.hint.configure(
            text=MACHINES[self.active.session.mode][-1]
            if self.active.session.mode in MACHINES
            else "站定后再开始动作"
        )
        self.valid.configure(text="计入 0.0 秒")
        self.reps.configure(text="完整次数   0")
        self.lastrep.configure(text="尚无完整动作")
        if self.log:
            self.active.records = queue.SimpleQueue()
        self.active.worker.start()
        self.draw()

    def toggle(self):
        a = self.active
        if not a:
            return
        if a.recheck.is_set():
            a.confirm.set()
            self.pause.configure(text="暂停计入", bg=SOFT, fg=INK)
            return
        if a.paused.is_set():
            a.paused.clear()
            self.pause.configure(text="暂停计入")
        else:
            a.paused.set()
            self.pause.configure(text="继续计入")

    def end(self):
        if not self.active:
            return
        if self.full:
            self.fullscreen()
        self.active.stop.set()
        self.frame = None
        self.go.configure(text="正在关闭…", state="disabled")
        self.pause.configure(state="disabled")
        self.video.delete("all")
        self.photo = None

    def close(self):
        self._password = None
        if self.active:
            self.closing = True
            self.end()
        else:
            self.root.destroy()

    def show(self, packet):
        rgb, r, fps, ms = packet
        if "people" in r:
            r = self.group.receive(r)
        self.last = time.monotonic()
        self.outcome = r
        e = r["energy"]
        a = r["shown"]
        self.frame = Image.fromarray(rgb)
        if self.on_lan():
            w, h = self.active.native
            self.zoom_label.configure(
                text=f"{w} × {h}   ·   {self.active.view.zoom:.2f}×"
            )
        self.action.configure(text=r["label"])
        hints = {
            "upper_ready": "请让手腕和双肘同时入画",
            "stand": "静止不计入，开始运动后自动判断",
            "still": "静止不计入",
            "occluded": "请让双肩、双肘入画，腿部动作需拍全身",
            "multiple": "请保持只有一人入画",
            "empty": "请进入相机画面",
            "warmup": "请稳定站好，准备开始",
            "bad_view": "地面动作请侧对镜头，尽量让肩、髋、手脚都入画",
            "support": "侧向支撑并保持稳定",
            "low_rate": "采样不足，放慢动作或换用视频",
            "gap": "采样中断，等待下一段",
            "plank": "保持身体稳定",
            "paused": "实时预览中，本段不计入",
            "curl_ready": "手臂自然下垂，再弯曲并还原",
            "handoff": "轨迹突变，请重新开始",
        }
        self.hint.configure(
            text=r["phase"] or hints.get(a) or r["detail"] or "请完成整个动作"
        )
        flag = (
            "已暂停"
            if a == "paused"
            else (
                "本次已计入"
                if r["event"]
                else (
                    "正在计入"
                    if e["delta_s"] > 0
                    else ("暂估中" if e["pending_s"] else "待确认")
                )
            )
        )
        if r["action"] == "reacquire":
            flag = "自动恢复中"
        elif r["event"] and not e["delta_s"]:
            flag = "仅计次"
        self.flag.configure(text=flag, fg=SEA if e["delta_s"] else ORANGE)
        self.update_numbers(r)
        self.perf.configure(
            text=(
                f"{fps:.1f} 帧/秒    ·    推理 {ms:.0f} ms"
                if self.kind not in ("demo", "daily", "training", "extra")
                else "合成骨架    ·    仅供演示"
            )
        )
        self.slow_live = self.kind == "camera" and 0 < fps < 9
        if self.log and self.log.error:
            self.info.configure(text=self.log.error, fg=ORANGE)
        elif self.slow_live:
            self.info.configure(
                text="实测低于 9 帧/秒，快速动作可能漏计。请检查推理设备和局域网。",
                fg=ORANGE,
            )
        else:
            self.info.configure(
                text="合成演示不保存记录。运动中显示暂估，完成后计入确认值。"
                if not self.log
                else "累计与暂估分开显示。仅本机保存数值，不录视频。",
                fg=MUTED,
            )
        if self.kind == "camera" and self.active:
            if self.active.recheck.is_set():
                self.flag.configure(text="已暂停", fg=ORANGE)
                self.pause.configure(text="确认是本人，继续计入", bg=ORANGE, fg=BG)
                self.info.configure(
                    text="轨迹发生变化，暂停期间不计热量。换人请结束本轮。", fg=ORANGE
                )
            elif not self.active.paused.is_set():
                self.pause.configure(text="暂停计入", bg=SOFT, fg=INK)
                if not (self.log and self.log.error or 0 < fps < 9):
                    self.info.configure(
                        text=(
                            self.mode.get() + " · 固定镜头并保持水平"
                            if self.active.session.mode in MACHINES
                            else self.active.filter.status
                        )
                        + "    ·    仅保存运动数据，不录视频",
                        fg=MUTED,
                    )
        if self.group.data:
            self.group.decorate()
        elif (
            self.active
            and self.active.filter.roll is None
            and a in ("support", "pushup", "situp", "supine", "plank")
        ):
            if (
                self.kind == "camera"
                and not (self.log and self.log.error)
                and not self.active.recheck.is_set()
            ):
                self.info.configure(text="保持机位固定，侧向拍全肩、髋、手腕与脚踝。")
        self.draw()

    def poll(self):
        a = self.active
        if a is not None:
            try:
                data = a.latest.get_nowait()
                if not a.stop.is_set():
                    self.show(data)
            except queue.Empty:
                pass
            finished = a.done.is_set() and a.latest.empty()
            if self.log and a.records is not None:
                while not a.records.empty():
                    self.log.add(a.records.get_nowait(), self.weight)
            if finished:
                if self.full:
                    self.fullscreen()
                self.toolbar.pack_forget()
                self.drag = None
                self.root.title("Gluard  |  实时运动测试  3.13")
                if a.source == LAN and a.error:
                    self._password = None
                self.active = None
                self.frame = None
                self.photo = None
                if a.final is not None:
                    self.outcome = self.group.receive(a.final) if a.group else a.final
                self.view = "end" if self.outcome else "idle"
                if self.outcome:
                    self.update_numbers(self.outcome, True)
                    if self.log:
                        self.log.add(
                            a.final if a.group else self.outcome, self.weight, True
                        )
                self.group.return_bar.pack_forget()
                self.pause.pack_forget()
                self.file.pack(side="left", fill="x", expand=True, padx=(0, 4))
                self.demo.pack(side="right", fill="x", expand=True, padx=(4, 0))
                self.go.configure(
                    text="连接高清摄像头"
                    if self.index.get() == LAN
                    else "开启电脑镜头" if self.index.get()==PC else "开启手机镜头",
                    bg=SEA,
                    command=lambda: self.start("camera"),
                    state="normal",
                )
                for z in self.cfg:
                    z.configure(state="normal")

                self.flag.configure(text="已停止", fg=MUTED)
                self.action.configure(text="测试结束" if self.outcome else "未能开始")
                self.hint.configure(text="核对体重，修改后本轮结果自动重算")
                self.source.configure(
                    text=f"○  局域网 · {HOST}"
                    if self.index.get() == LAN
                    else "○  电脑内置摄像头" if self.index.get()==PC else "○  手机 USB 待连接",
                    fg=MUTED,
                )
                if a.group:
                    self.action.configure(
                        text=(self.group.selected or "多人") + " · 测试结束"
                    )
                    self.hint.configure(text="切换顶部编号查看每人结果")
                    self.entry.configure(state="normal")
                self.perf.configure(text="本轮未保存视频")
                self.info.configure(
                    text=a.error
                    or (self.log.error if self.log else "")
                    or (
                        "明细已保存。点上方“运动记录”查看每秒千卡。"
                        if self.log
                        else "合成演示结束。示例不会写入运动记录。"
                    ),
                    fg=ORANGE if a.error or (self.log and self.log.error) else MUTED,
                )
                self.values[2].configure(text="—")
                if getattr(self, "closing", False):
                    self.root.destroy()
                    return
                self.draw()
            elif self.last and time.monotonic() - self.last > 1.6:
                self.flag.configure(text="等待新画面", fg=ORANGE)
                self.values[2].configure(text="—")
        self.root.after(20, self.poll)


if __name__ == "__main__":
    import sys

    native_display()
    root = tk.Tk()
    gui = App(root, os.environ.pop("GLUARD_CAM_SESSION", None))
    if "--check" in sys.argv:
        root.withdraw()
        root.update_idletasks()
        from capture import load

        load()
        print("GUI + ONNX ready")
        root.destroy()
    else:
        if "--multi" in sys.argv:
            gui.multi.set(True)
            gui.mode_changed()
        if "--bike" in sys.argv:
            gui.mode.set("动感单车")
        if "--lan-ready" in sys.argv:
            gui.index.set(LAN)
            root.state("zoomed")
        elif "--rtsp" in sys.argv:
            gui.index.set(LAN)
            root.after(250, lambda: gui.start("camera"))
        elif "--usb" in sys.argv:
            root.after(250, lambda: gui.start("camera"))
        root.mainloop()
