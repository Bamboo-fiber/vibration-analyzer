# -*- coding: utf-8 -*-
"""时间页：采集时序、块间隔与多文件合并。

拆分自原单文件主程序，逻辑未改动。
"""

import os
import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import BAR_BG, UI_FONT
from analyzer.data.loader import merge_probe_timing, parse_probe_timing
from analyzer.data.models import ProbeLog, TimeLog
from analyzer.ui.kit import ToolTip

__all__ = ["TimePanel"]


class TimePanel(tk.Frame):
    """时间查日志：左边热床图，右边每次触发的明细 + 按测点统计。

    只关心固件算好的两个差值（都以 Z 轴指令时刻 t_z 为起点）：

        imu_after_z_s      = t_imu  - t_z   指令 → IMU 收到（约 0.10 s）
        z_cmd_to_trigger_s = t_trig - t_z   指令 → 传感器触发（约 0.65 s）

    原始三个时间戳不显示，只在点某一行时放到提示里。
    每个测点按它的全部采集次数统计 **中位数 / 最大值 / 最小值**：
    热床图用中位数上色，格子里三个数一起写出来；右下表逐点列全。
    """

    METRICS = [("both", "两个差值"), ("imu", "imu_after_z_s"),
               ("trig", "z_cmd_to_trigger_s")]
    # 统计量：名字 → 在 (n, 中位, 最大, 最小) 里的下标
    STATS = [("中位数", 1), ("最大值", 2), ("最小值", 3)]
    NAMES = {"d_imu": "imu_after_z_s", "d_trig": "z_cmd_to_trigger_s"}
    TITLES = {"d_imu": "imu_after_z_s = t_imu − t_z",
              "d_trig": "z_cmd_to_trigger_s = t_trig − t_z"}

    # 两种日志的列名 / 标题 / 单位。时间查日志有 t_z/t_imu/t_trig 三个时间戳，
    # probe 日志只有块级 ref_tick，能算的是「采集间隔」和「IMU 窗口」。
    LABELS = {
        "time": dict(
            unit="s",
            metric=METRICS,
            titles=TITLES,
            heads={"d_imu": "imu_after_z (s)", "d_trig": "z_cmd→trig (s)"},
            shorts={"d_imu": "imu", "d_trig": "trig"}),
        "probe_time": dict(
            unit="s",
            metric=[("both", "两个差值"), ("imu", "IMU 相对电机"),
                    ("trig", "撞击段时长")],
            titles={"d_imu": "IMU 开始 − Z 电机开始（正 = IMU 比电机晚开）",
                    "d_trig": "撞击段时长 = 撞击停止 − Z 电机开始"},
            heads={"d_imu": "IMU−电机 (s)", "d_trig": "撞击段 (s)"},
            shorts={"d_imu": "IMU−电机", "d_trig": "撞击段"}),
    }

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self.log = None             # TimeLog
        self._dir = ""
        self._files = []
        self._metric = "both"
        self._color = 1             # 上色用的统计量（1=中位 2=最大 3=最小）
        self._sub = 3               # 格子下方小字用的统计量；0 = 不显示
        self._sel = None            # 明细里选中的 (x, y)，图上画蓝框
        self._stat = {}             # {key: {(x,y): (n, 中位, 最大, 最小)}}
        self._xs = []
        self._ys = []
        self._empty = "正在扫描同目录下文件名带「时间」的日志…"
        self._job = None            # 重绘防抖句柄
        self._lab = self.LABELS["time"]   # 当前日志用哪套列名 / 标题
        self._build()
        self.after(80, self._auto_load)

    # ---------------- 界面 ----------------

    def _build(self):
        F = (UI_FONT, 9)

        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---------- 第 0 行：测点范围 ----------
        # 和统计页「测点前 [N] 个」一个口径：只保留文件里前 N 个测点，
        # 0 = 全部。日志里常带补测点（±0.25 mm 偏移）或跑到 36 个点，
        # 只关心标称 25 个点时填 25，热床图和两张表都只算这些点。
        r0 = tk.Frame(bar, background=BAR_BG)
        r0.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 0))
        tk.Label(r0, text="测点前", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.npt_var = tk.StringVar(value="0")
        e_npt = ttk.Entry(r0, textvariable=self.npt_var, width=4)
        e_npt.pack(side=tk.LEFT, padx=(3, 0))
        tk.Label(r0, text="个", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(3, 0))
        tk.Label(r0, text="（0 = 全部）", background=BAR_BG,
                 foreground="#777777", font=(UI_FONT, 8)).pack(
            side=tk.LEFT, padx=(6, 0))
        e_npt.bind("<Return>", lambda ev: self._on_npt())
        e_npt.bind("<FocusOut>", lambda ev: self._on_npt())
        ToolTip(e_npt,
                "只算前 N 个测点，默认 0 = 全部算。\n"
                "填 25 就只保留测点 1~25 的行（热床图、明细表、按测点统计\n"
                "都只含这些点），后面的测点直接不画。\n"
                "测点顺序按文件里的记录顺序。改完按回车生效。")

        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(4, 5))

        tk.Label(r1, text="文件：", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.file_var = tk.StringVar(value="")
        self.file_combo = ttk.Combobox(r1, textvariable=self.file_var, width=36,
                                       state="readonly")
        self.file_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.file_combo.bind("<<ComboboxSelected>>", self._on_file_pick)
        ToolTip(self.file_combo,
                "列出同目录下所有文件名带「时间」的日志（时间查 / 时间差）。\n"
                "换一个文件，热床图和两张表立刻重算。")

        ttk.Button(r1, text="浏览…", width=7, style="Quick.TButton",
                   command=self._browse).pack(side=tk.LEFT, padx=2)
        b_ref = ttk.Button(r1, text="刷新", width=6, style="Quick.TButton",
                           command=self._rescan)
        b_ref.pack(side=tk.LEFT, padx=2)
        ToolTip(b_ref, "重新扫描同目录，找新导出的时间查日志。")

        ttk.Separator(r1, orient="vertical").pack(side=tk.LEFT, fill=tk.Y,
                                                  padx=8, pady=2)

        tk.Label(r1, text="指标：", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.metric_var = tk.StringVar(value=self.METRICS[0][1])
        cb = ttk.Combobox(r1, textvariable=self.metric_var, width=18,
                          state="readonly", values=[v for _, v in self.METRICS])
        cb.pack(side=tk.LEFT)
        cb.bind("<<ComboboxSelected>>", self._on_metric)
        self.metric_cb = cb          # 换日志类型时改 values（见 _apply_labels）
        ToolTip(cb,
                "两个差值：上下两张热床图，一张一个指标。\n"
                "单看一个：只画一张，格子更大、字更清楚。")

        ttk.Separator(r1, orient="vertical").pack(side=tk.LEFT, fill=tk.Y,
                                                  padx=8, pady=2)

        tk.Label(r1, text="上色：", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.color_var = tk.StringVar(value=self.STATS[0][0])
        cb_c = ttk.Combobox(r1, textvariable=self.color_var, width=7,
                            state="readonly",
                            values=[n for n, _ in self.STATS])
        cb_c.pack(side=tk.LEFT)
        cb_c.bind("<<ComboboxSelected>>", self._on_stat_pick)
        ToolTip(cb_c,
                "热床图按哪个统计量上色，格子里的大字也是它。\n"
                "默认中位数；换成最小值可以看「最乐观」的那一次，\n"
                "换成最大值看最坏的一次。")

        tk.Label(r1, text="副值：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(8, 0))
        self.sub_var = tk.StringVar(value="最小值")
        cb_s = ttk.Combobox(r1, textvariable=self.sub_var, width=7,
                            state="readonly",
                            values=[n for n, _ in self.STATS] + ["不显示"])
        cb_s.pack(side=tk.LEFT)
        cb_s.bind("<<ComboboxSelected>>", self._on_stat_pick)
        ToolTip(cb_s,
                "格子下方那行小字显示哪个统计量。\n"
                "默认最小值；选「不显示」就只留上面的大字。")

        self.info_var = tk.StringVar(value="")
        tk.Label(r1, textvariable=self.info_var, background=BAR_BG,
                 foreground="#555555", font=F).pack(side=tk.RIGHT, padx=(6, 2))

        # ---------- 主体：左图 / 右表 ----------
        body = tk.PanedWindow(self, orient="horizontal", sashwidth=6,
                              bg="#dcdcdc", bd=0)
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))

        left = tk.Frame(body, bg="#ffffff")
        right = tk.Frame(body, bg="#f5f5f5")
        body.add(left, stretch="always", minsize=420)
        body.add(right, stretch="never", minsize=380, width=520)

        self.fig = _mpl.Figure(figsize=(8.4, 6.4), dpi=100)
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        # 拖动窗口时 <Configure> 会连发几十次，每次重画整张热图会卡，
        # 攒 180 ms 再画一次。
        self.canvas.get_tk_widget().bind("<Configure>", self._on_resize,
                                         add="+")

        # 右侧上下两块：明细 / 按测点统计
        rp = tk.PanedWindow(right, orient="vertical", sashwidth=6,
                            bg="#dcdcdc", bd=0)
        rp.pack(fill=tk.BOTH, expand=True)
        top = tk.Frame(rp, bg="#f5f5f5")
        bot = tk.Frame(rp, bg="#f5f5f5")
        rp.add(top, stretch="always", minsize=190)
        rp.add(bot, stretch="always", minsize=150)

        tk.Label(top, text="每次触发明细", bg="#f5f5f5",
                 font=(UI_FONT, 9, "bold"), anchor="w").pack(
            fill=tk.X, padx=2, pady=(2, 2))

        box = tk.Frame(top, bg="#f5f5f5")
        box.pack(fill=tk.BOTH, expand=True)
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        cols = ("n", "run", "sample", "x", "y", "d_imu", "d_trig")
        heads = ("#", "run", "sample", "X", "Y",
                 "imu_after_z (s)", "z_cmd→trig (s)")
        widths = (42, 46, 56, 52, 52, 118, 118)
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=10)
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=40, anchor="center",
                             stretch=False)
        self.tree.tag_configure("odd", background="#fafafa")
        self.tree.tag_configure("hi", background="#ffe9a8")
        sbv = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sbh = ttk.Scrollbar(box, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sbv.set, xscrollcommand=sbh.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._on_row_pick)

        tk.Label(bot, text="按测点统计（中位 / 最大 / 最小，单位 s）",
                 bg="#f5f5f5", font=(UI_FONT, 9, "bold"),
                 anchor="w").pack(fill=tk.X, padx=2, pady=(2, 2))

        box2 = tk.Frame(bot, bg="#f5f5f5")
        box2.pack(fill=tk.BOTH, expand=True)
        box2.rowconfigure(0, weight=1)
        box2.columnconfigure(0, weight=1)
        scols = ("x", "y", "n", "i_med", "i_max", "i_min",
                 "t_med", "t_max", "t_min")
        sheads = ("X", "Y", "n", "imu 中位", "imu 最大", "imu 最小",
                  "trig 中位", "trig 最大", "trig 最小")
        self.stree = ttk.Treeview(box2, columns=scols, show="headings", height=8)
        for c, h in zip(scols, sheads):
            self.stree.heading(c, text=h)
            # 100 起步：「IMU−电机 中位」这种长表头 80 会被截成「IMU−电机 中」
            self.stree.column(c, width=100 if c not in ("x", "y", "n") else 42,
                              minwidth=40, anchor="center", stretch=False)
        self.stree.tag_configure("odd", background="#fafafa")
        sbv2 = ttk.Scrollbar(box2, orient="vertical", command=self.stree.yview)
        sbh2 = ttk.Scrollbar(box2, orient="horizontal", command=self.stree.xview)
        self.stree.configure(yscrollcommand=sbv2.set, xscrollcommand=sbh2.set)
        self.stree.grid(row=0, column=0, sticky="nsew")
        sbv2.grid(row=0, column=1, sticky="ns")
        sbh2.grid(row=1, column=0, sticky="ew")

    # ---------------- 文件 ----------------

    def _base_dir(self):
        if self._dir:
            return self._dir
        log = getattr(self.viewer, "log", None)
        p = getattr(log, "path", "") if log is not None else ""
        return os.path.dirname(p) if p else os.getcwd()

    def _scan(self):
        d = self._base_dir()
        try:
            # 文件名按「时间」认（时间查 / 时间差 都有人叫），
            # 真正是不是这种格式由 load_log 解析结果说了算。
            names = sorted(n for n in os.listdir(d)
                           if n.lower().endswith(".log") and "时间" in n)
        except OSError:
            names = []
        self._files = [os.path.join(d, n) for n in names]
        self.file_combo["values"] = names
        return names

    def _rescan(self):
        keep = self.file_var.get()
        names = self._scan()
        if keep in names:
            self.file_var.set(keep)
        elif names:
            self.file_var.set(names[0])
            self.load_path(self._files[0])

    def _auto_load(self):
        if self.log is not None and self.log.rows:
            return                  # 打开文件时已经直接传进来了，别重复解析
        log = getattr(self.viewer, "log", None)
        if isinstance(log, TimeLog):
            self.load_log(log)
            return
        if getattr(log, "fmt", "") in ("imu_csv", "yraw_csv"):
            self.log = None
            self._empty = ("当前文件是连续采样 / 逐帧加速度 CSV，\n"
                           "没有 probe 块头里的触发 / 调平时间戳，\n"
                           "时间页的时序差无法计算。\n"
                           "可到「波形 / 统计 / 频谱」查看这份数据。")
            self._plot()
            return
        # probe 日志：用块级 ref_tick / IMU 窗口当场算一份时序，不用另找文件
        if ((isinstance(log, ProbeLog)
             and getattr(log, "fmt", "") == "probe")
                or (getattr(log, "fmt", "") == "merge"
                    and "probe" in (getattr(log, "formats", None) or ()))):
            self.load_viewer_log(log)
            if self.log is not None and self.log.rows:
                return
        p = getattr(log, "path", "") if log is not None else ""
        if p:
            self._dir = os.path.dirname(p)
        names = self._scan()
        if names:
            self.file_var.set(names[0])
            self.load_path(self._files[0])
        else:
            self._empty = ("同目录下没有找到文件名带「时间」的日志。\n"
                           "点上面的「浏览…」直接选一个文件。")
            self._plot()

    def load_viewer_log(self, log):
        """主窗口换了文件：probe 日志就把它的块级时序接到时间页。

        单文件走 ProbeTimingLog；文件夹模式（FolderLog）逐个文件抽完再接起来。
        网格 / 采集记录没有块级时间戳，这里不动（保持原来的内容）。
        """
        if getattr(log, "fmt", "") in ("imu_csv", "yraw_csv"):
            self.log = None
            self._empty = ("当前文件是连续采样 / 逐帧加速度 CSV，\n"
                           "没有 probe 块头里的触发 / 调平时间戳，\n"
                           "时间页的时序差无法计算。\n"
                           "可到「波形 / 统计 / 频谱」查看这份数据。")
            self._reload()
            return
        tl = None
        if isinstance(log, ProbeLog) and getattr(log, "fmt", "") == "probe":
            tl = parse_probe_timing(log)
        elif getattr(log, "fmt", "") == "merge":
            # 文件夹里得真有 probe 文件才去逐个解析（网格文件夹没有块级时间戳）
            if "probe" not in (getattr(log, "formats", None) or ()):
                return
            tl = merge_probe_timing(getattr(log, "paths", None))
        else:
            # 换成了网格 / 采集记录：要是当前显示的正是上一个 probe 文件的时序，
            # 就清掉，免得看着旧文件的时间以为新文件也这样。
            if getattr(self.log, "fmt", "") == "probe_time":
                self.log = None
                self._empty = ("当前文件没有块级时间戳。\n"
                               "打开 probe 日志或时间查日志再看这一页。")
                self._reload()
            return
        if tl is not None and tl.rows:
            self.load_log(tl)
        else:
            self.log = None
            self._empty = "这个日志里没有 ref_tick / ref_time，取不到采集时刻。"
            self._reload()

    def _on_file_pick(self, _evt=None):
        name = self.file_var.get()
        for p in self._files:
            if os.path.basename(p) == name:
                self.load_path(p)
                return

    def _browse(self):
        p = filedialog.askopenfilename(
            title="选择时间查 / 时间差日志",
            initialdir=self._base_dir(),
            filetypes=[("时间日志", "*时间*.log"), ("日志文件", "*.log"),
                       ("所有文件", "*.*")])
        if p:
            self.load_path(p)

    def load_path(self, path):
        try:
            log = load_log(path)
        except Exception as e:      # noqa: BLE001
            messagebox.showerror("错误", f"解析时间查日志失败：\n{e}",
                                 parent=self)
            return
        # probe 日志也能看：没有 t_z/t_imu/t_trig，改用「采集间隔 / IMU 窗口」
        if getattr(log, "fmt", "") == "probe":
            tl = parse_probe_timing(path)
            if not tl.rows:
                messagebox.showerror(
                    "取不到时间",
                    "这个 probe 日志里没有 ref_tick / ref_time，\n"
                    "拿不到每次采集的时刻。",
                    parent=self)
                return
            log = tl
        if getattr(log, "fmt", "") not in ("time", "probe_time"):
            messagebox.showerror(
                "不是时间日志",
                "这个文件里既没有「run=… sample=… t_z=…」这样的行，\n"
                "也不是带 ref_tick 的 probe 日志。\n"
                "时间页只认这两种：\n"
                "  · 时间查日志（每次触发一行的纯时间戳文件）\n"
                "  · probe 日志（每块开头有 ref_time / ref_tick）",
                parent=self)
            return
        self.load_log(log)

    def load_log(self, log):
        if self.log is not None and self.log is not log:
            try:
                self.log.close()
            except Exception:       # noqa: BLE001
                pass
        self.log = log
        self._apply_labels(getattr(log, "time_labels", "time"))
        self._dir = os.path.dirname(log.path) or self._dir
        names = self._scan()
        self.file_var.set(os.path.basename(log.path))
        if not names:
            self.file_combo["values"] = [os.path.basename(log.path)]
            self.file_var.set(os.path.basename(log.path))
        self._sel = None
        self._reload()

    def _apply_labels(self, key):
        """换一套列名 / 标题（时间查日志 vs probe 日志的指标含义不同）。"""
        lab = self.LABELS.get(key, self.LABELS["time"])
        self._lab = lab
        try:
            self.metric_cb.configure(values=[v for _, v in lab["metric"]])
            self.metric_var.set(lab["metric"][0][1])
            self._metric = lab["metric"][0][0]
            self.tree.heading("d_imu", text=lab["heads"]["d_imu"])
            self.tree.heading("d_trig", text=lab["heads"]["d_trig"])
            si = lab["shorts"]["d_imu"]
            st = lab["shorts"]["d_trig"]
            for c, s in zip(("i_med", "i_max", "i_min"), ("中位", "最大", "最小")):
                self.stree.heading(c, text="%s %s" % (si, s))
            for c, s in zip(("t_med", "t_max", "t_min"), ("中位", "最大", "最小")):
                self.stree.heading(c, text="%s %s" % (st, s))
        except tk.TclError:
            pass

    # ---------------- 测点范围 ----------------

    def _npt(self):
        """「测点前 N 个」的当前值（0 = 全部）。"""
        try:
            v = int(round(float(str(self.npt_var.get()).strip() or 0)))
        except (TypeError, ValueError):
            v = 0
        return max(0, v)

    def _on_npt(self):
        v = self._npt()
        self.npt_var.set(str(v))        # 非数字 / 负数当场规整回去
        self._sel = None
        self._reload()

    def _excluded_xy(self):
        """主窗口「测点」里取消勾选的测点 → {(x, y)}。

        时间页读的是同目录下另一份「时间」日志，行里只有 (x, y) 没有测点号，
        所以用主日志的 points 把测点号翻译成坐标，再按坐标过滤。
        坐标统一保留 3 位小数，避免 40 和 40.0 这种浮点差异漏掉一行。
        """
        ex = set(getattr(self.viewer, "_calc_excluded", ()) or ())
        if not ex:
            return set()
        # 优先用时间日志自己的测点表，没有就退回主日志的
        pts = (list(getattr(self.log, "points", None) or [])
               or list(getattr(getattr(self.viewer, "log", None),
                               "points", None) or []))
        out = set()
        for p in pts:
            if p.get("point") in ex:
                try:
                    out.add((round(float(p.get("x")), 3),
                             round(float(p.get("y")), 3)))
                except (TypeError, ValueError):
                    continue
        return out

    def _rows(self):
        """当前该显示的行：按「测点前 N 个」+ 主窗口的全局排除过滤。

        测点顺序取 `log.points`（就是文件里的记录顺序）。N=0 时原样返回，
        免得每次都复制一遍大列表。
        """
        rows = self.log.rows if self.log is not None else []
        n = self._npt()
        if (n > 0 or self._excluded_xy()) and rows:
            keep = None
            if n > 0:
                pts = list(getattr(self.log, "points", None) or [])[:n]
                keep = {(round(float(p["x"]), 3), round(float(p["y"]), 3))
                        for p in pts}
                rows = [r for r in rows
                        if (round(float(r["x"]), 3), round(float(r["y"]), 3)) in keep]
            ex = self._excluded_xy()
            if ex:
                rows = [r for r in rows
                        if (round(float(r["x"]), 3), round(float(r["y"]), 3)) not in ex]
        return rows

    # ---------------- 计算 ----------------

    def _metric_keys(self):
        return {"both": ["d_imu", "d_trig"], "imu": ["d_imu"],
                "trig": ["d_trig"]}.get(self._metric, ["d_imu"])

    def _on_metric(self, _evt=None):
        for k, v in self._lab["metric"]:
            if v == self.metric_var.get():
                self._metric = k
                break
        self._plot()

    def _on_stat_pick(self, _evt=None):
        for n, i in self.STATS:
            if n == self.color_var.get():
                self._color = i
            if n == self.sub_var.get():
                self._sub = i
        if self.sub_var.get() == "不显示":
            self._sub = 0
        self._plot()

    def _compute(self):
        self._stat = {}
        rows = self._rows()
        self._xs = sorted({r["x"] for r in rows})
        self._ys = sorted({r["y"] for r in rows})
        for key in ("d_imu", "d_trig"):
            buckets = {}
            for r in rows:
                buckets.setdefault((r["x"], r["y"]), []).append(r[key])
            out = {}
            for xy, vals in buckets.items():
                a = np.asarray([v for v in vals if np.isfinite(v)], dtype=float)
                if a.size == 0:
                    continue
                out[xy] = (int(a.size), float(np.median(a)),
                           float(a.max()), float(a.min()))
            self._stat[key] = out

    # ---------------- 填充 ----------------

    def _reload(self):
        self._compute()
        self._fill_detail()
        self._fill_stat()
        self._update_info()
        self._plot()

    def _fill_detail(self):
        self.tree.delete(*self.tree.get_children())
        rows = self._rows()
        for i, r in enumerate(rows):
            tags = ("odd",) if i % 2 else ()
            self.tree.insert("", "end", iid=str(i), tags=tags, values=(
                i + 1, r["run"], r["sample"], "%.0f" % r["x"], "%.0f" % r["y"],
                self._fmt(r["d_imu"]), self._fmt(r["d_trig"])))

    def _fill_stat(self):
        self.stree.delete(*self.stree.get_children())
        for i, y in enumerate(self._ys):
            for x in self._xs:
                im = self._stat.get("d_imu", {}).get((x, y))
                tg = self._stat.get("d_trig", {}).get((x, y))
                n = (im or tg or (0,))[0]
                tags = ("odd",) if i % 2 else ()
                self.stree.insert("", "end", tags=tags, values=(
                    "%.0f" % x, "%.0f" % y, n,
                    self._fmt(im[1]) if im else "—",
                    self._fmt(im[2]) if im else "—",
                    self._fmt(im[3]) if im else "—",
                    self._fmt(tg[1]) if tg else "—",
                    self._fmt(tg[2]) if tg else "—",
                    self._fmt(tg[3]) if tg else "—"))

    @staticmethod
    def _fmt(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return "—"
        if not np.isfinite(v):
            return "—"
        return "%.4f" % v

    def _update_info(self):
        if self.log is None:
            self.info_var.set("")
            return
        rows = self._rows()
        n = len(rows)
        pts = len(self._xs) * len(self._ys)
        per = {}
        for r in rows:
            per[(r["x"], r["y"])] = per.get((r["x"], r["y"]), 0) + 1
        cnts = sorted(set(per.values()))
        ctext = "/".join(str(c) for c in cnts)
        txt = "%d 测点 · %d 次触发 · 每点 %s 次" % (len(per) or pts, n, ctext)
        npt = self._npt()
        if npt > 0:
            total = len(list(getattr(self.log, "points", None) or []))
            txt += "　·　只算前 %d/%d 个测点" % (min(npt, total), total)
        # 缺哪个块头字段不写在这里（标签会被挤掉），图中间已经说全了
        self.info_var.set(txt)

    # ---------------- 画图 ----------------

    def _plot(self):
        if _mpl.Figure is None:          # matplotlib 还没就绪
            return
        self.fig.clear()
        rows = self._rows()
        if self.log is None or not rows:
            ax = self.fig.add_subplot(111)
            ax.axis("off")
            msg = self._empty
            if self.log is not None and self.log.rows:
                # 有数据但被「测点前 N 个」筛空了（N 比实际测点数还小）
                msg = ("「测点前 %d 个」把这些行都筛掉了。\n"
                       "填 0 看全部，或填大一点的数。" % self._npt())
            ax.text(0.5, 0.5, msg, ha="center", va="center",
                    fontsize=11.5, color="#888888", linespacing=1.8)
            self.canvas.draw_idle()
            return

        import matplotlib
        from matplotlib.patches import Rectangle
        # 有行、但两个指标全是 NaN：多半是固件块头里没写这几组时刻。
        # 直接说清楚缺什么，别让人对着空图猜。
        if not any(self._stat.get(k) for k in ("d_imu", "d_trig")):
            miss = list(getattr(self.log, "missing", None) or [])
            if miss:
                msg = ("这两个差值算不出来：块头里没有 %s。\n"
                       "等固件把「Z 电机开始 / IMU 开始 / 撞击停止」的时刻"
                       "写进块头，这一页就自动有数。\n\n"
                       "（现在能看的是「波形 / 数据表 / 统计」三页）"
                       % " / ".join(miss))
            else:
                msg = "所有块里这几个时间字段都是空的。"
            ax = self.fig.add_subplot(111)
            ax.axis("off")
            ax.text(0.5, 0.45, msg, ha="center", va="center",
                    fontsize=11.0, color="#888888", linespacing=1.9)
            # 占位图也留标题：不然一进这一页只剩一段灰字，看不出是哪两个指标
            ax.set_title("\n".join(self._lab["titles"].get(k, k)
                                   for k in self._metric_keys()),
                         fontsize=10.2, pad=10)
            self.canvas.draw_idle()
            return
        try:
            cmap = matplotlib.colormaps["RdYlGn_r"].copy()
        except Exception:           # noqa: BLE001  老版本 matplotlib
            cmap = matplotlib.cm.get_cmap("RdYlGn_r").copy()
        cmap.set_bad("#eceff1")

        keys = self._metric_keys()
        nx, ny = len(self._xs), len(self._ys)
        big = len(keys) == 1
        for k, key in enumerate(keys):
            st = self._stat.get(key, {})
            # 两个指标上下叠：左栏宽约 600 px，并排时每张只剩 300 px、
            # 格子 40 px 放不下两行字；上下叠每格 60 px，反而更宽裕。
            ax = self.fig.add_subplot(len(keys), 1, k + 1)
            ci = self._color          # 上色 + 大字用这个统计量
            si = self._sub            # 下方小字用这个（0 = 不显示）
            K = np.full((ny, nx), np.nan, dtype=float)
            for (x, y), cell in st.items():
                if x in self._xs and y in self._ys:
                    K[self._ys.index(y), self._xs.index(x)] = cell[ci]
            vals = [v[ci] for v in st.values() if np.isfinite(v[ci])]
            if vals:
                vmin, vmax = min(vals), max(vals)
                if vmax - vmin < 1e-9:
                    vmin -= 0.005
                    vmax += 0.005
                pad = (vmax - vmin) * 0.10
                vmin, vmax = vmin - pad, vmax + pad
            else:
                vmin, vmax = 0.0, 1.0
            # aspect="auto"：格子填满子图框。用 equal 时 5×5 被锁成正方形，
            # 上下叠两张就只能各占画布高度的一半，左右再各空出三分之一，
            # 整页看着像被挤在中间一条竖带里。
            im = ax.imshow(K, origin="lower", cmap=cmap, vmin=vmin, vmax=vmax,
                           aspect="auto", interpolation="nearest")

            for j, y in enumerate(self._ys):
                for i, x in enumerate(self._xs):
                    cell = st.get((x, y))
                    if cell is None:
                        continue
                    cv = cell[ci]
                    frac = (cv - vmin) / (vmax - vmin) if vmax > vmin else .5
                    # 字色跟着格子底色走：RdYlGn_r 两端（深绿/深红）都偏暗，
                    # 按感知亮度判断，别只看 frac —— 深绿格配黑字根本看不清。
                    rgb = cmap(frac)[:3]
                    lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
                    fg = "#ffffff" if lum < 0.55 else "#1b1b1b"
                    # 主值（中位数）在上，最大/最小一行小字在下。
                    # 副值只保留 3 位小数：格子宽约 70 px，4 位会顶到相邻格子。
                    ax.text(i, j + (0.15 if big else 0.18), "%.4f" % cv,
                            ha="center", va="center",
                            fontsize=11.6 if big else 9.8,
                            fontweight="bold", color=fg)
                    if si:
                        ax.text(i, j - (0.19 if big else 0.22),
                                "%.4f" % cell[si],
                                ha="center", va="center",
                                fontsize=8.0 if big else 6.6, color=fg)

            ax.set_xticks(range(nx))
            ax.set_xticklabels(["%.0f" % v for v in self._xs], fontsize=8.5)
            ax.set_yticks(range(ny))
            ax.set_yticklabels(["%.0f" % v for v in self._ys], fontsize=8.5)
            ax.set_xticks(np.arange(-.5, nx, 1), minor=True)
            ax.set_yticks(np.arange(-.5, ny, 1), minor=True)
            ax.grid(which="minor", color="white", lw=2.0)
            ax.tick_params(which="both", length=0)
            ax.set_xlabel("X (mm)", fontsize=9)
            ax.set_ylabel("Y (mm)", fontsize=9)
            cname = self.color_var.get()
            label = cname + ((" / " + self.sub_var.get()) if si else "")
            ax.set_title("%s\n格内：%s（%s）"
                         % (self._lab["titles"].get(key, key), label,
                            self._lab["unit"]),
                         fontsize=10.2 if big else 9.4, pad=6)

            if self._sel is not None and self._sel in st:
                x, y = self._sel
                if x in self._xs and y in self._ys:
                    i, j = self._xs.index(x), self._ys.index(y)
                    ax.add_patch(Rectangle((i - .5, j - .5), 1, 1, fill=False,
                                           ec="#1565c0", lw=2.6, zorder=5))

            cb = self.fig.colorbar(im, ax=ax, fraction=0.032, pad=0.015)
            cb.set_label("%s (s)" % self.color_var.get(), fontsize=8.5)
            cb.ax.tick_params(labelsize=8)

        if len(keys) == 1:
            self.fig.subplots_adjust(left=0.10, right=0.855, top=0.925,
                                     bottom=0.075)
        else:
            # right 要留够色标 + 竖排标签（「中位数 (s)」比「中位 (s)」宽）
            self.fig.subplots_adjust(left=0.075, right=0.825, top=0.945,
                                     bottom=0.065, hspace=0.40)
        self.canvas.draw_idle()

    def _on_resize(self, _evt=None):
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except Exception:       # noqa: BLE001
                pass
        self._job = self.after(180, self._plot)

    def _on_row_pick(self, _evt=None):
        sel = self.tree.selection()
        if not sel:
            return
        try:
            r = self._rows()[int(sel[0])]   # iid 是**过滤后**的下标
        except (ValueError, IndexError):
            return
        self._sel = (r["x"], r["y"])
        self._plot()
