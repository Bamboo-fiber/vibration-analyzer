# -*- coding: utf-8 -*-
"""筛选页：az 尾段扫描与上升宽度特征。

拆分自原单文件主程序，逻辑未改动。
"""

import time
import numpy as np
import tkinter as tk
from tkinter import ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import BAR_BG, IMU_CHANNELS, UI_FONT
from analyzer.dsp.probe import scan_az_tails, tail_features
from analyzer.ui.kit import ToolTip

__all__ = ["FilterPanel"]


class FilterPanel(tk.Frame):
    """筛选：只留「前面平、最后一下弹起来」的块。

    判据三条（都可调）：
        1. 前段 ≤ A（前 L-k 点最大值 ÷ 峰值，默认 0.10）—— 主判据：撞之前不能有鼓包
        2. 上升沿 ≤ B 点（从末点往回连续高于起跳线的采样数，默认 3）—— 主判据：
           必须是「一下」弹起来，不是斜着爬上去
        3. 激增 ≥ N 倍（末点 ÷ 前段最大值，默认 3）—— 保底，防止前段平但没有激增
    另有「末位 ≥」「角度 ≥」两条可选的加严手段，默认都不参与。
    表格按「只看坏 / 只看通过 / 全部」列出，↑↓ 逐条预览，双击/按钮→跳波形页。
    """

    MODES = ["自动 · P1", "自动 · P2", "自动 · P5",
             "自动 · P10", "自动 · P20", "手动"]
    PCT = {"自动 · P1": 1, "自动 · P2": 2, "自动 · P5": 5,
           "自动 · P10": 10, "自动 · P20": 20}
    VIEWS = ["只看坏", "只看通过", "全部"]
    ANG_MAX = 40.0       # 滑块上限：实测两台机器落在 5~21°，40° 足够
    _VIEW_MAX = 20000    # 表格最多塞这么多行（1.3 万行 Tk 也能扛，只是慢一点）

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._path = None          # 已扫描的文件
        self._sig = None           # 已扫描的参数指纹（通道/基线窗/尾段）
        self.Y = np.empty((0, 64))
        self.ok = np.zeros(0, dtype=bool)
        self.slope = self.peak = self.prer = self.endr = np.zeros(0)
        self.ang = np.zeros(0)
        self.boost = np.zeros(0)
        self.sh = np.ones(0)       # 肩高：最后一跳的起跳高度 ÷ 峰值
        self.width = np.zeros(0, dtype=int)   # 上升沿宽度（采样点数）
        self.th = 0.0              # 角度阈值（度）
        self.passed = np.zeros(0, dtype=bool)
        self._sel_idx = None
        self._pass_list = []
        self._view_list = []
        self._view_set = set()
        self._sync = False         # 回填控件时屏蔽回调
        self._last_sync = -1.0     # 上次程序回填的角度值
        self._in_draw = False
        self._job = None
        self._build()

    # ---------------- 界面 ----------------

    def _build(self):
        F = (UI_FONT, 9)
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---- 第一行：处理参数 ----
        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        tk.Label(r1, text="通道", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.chan_var = tk.StringVar(value="az")
        self.chan_cb = ttk.Combobox(r1, textvariable=self.chan_var, width=5,
                                    state="readonly",
                                    values=list(IMU_CHANNELS))
        self.chan_cb.pack(side=tk.LEFT, padx=(3, 10))
        self.chan_cb.bind("<<ComboboxSelected>>", self._on_param)

        self.base_var = tk.StringVar(value="32")
        self.tail_var = tk.StringVar(value="64")
        self.k_var = tk.StringVar(value="4")
        for lbl, var, w, tip in (
                ("基线窗", self.base_var, 5,
                 "baseline(x, N) 的窗口点数，默认 32。\n"
                 "改这个要整份重扫（13000 块约 1 秒）。"),
                ("尾段点数", self.tail_var, 5,
                 "只保留最后多少个点。默认 64，即用户口径的最后 64 点。"),
                ("斜率点数", self.k_var, 4,
                 "用最后几个点拟合斜率。\n"
                 "上升沿通常只有 1~3 点，4 点既包含整条上升沿、又留 1 点基线，"
                 "再少容易被单点噪声带偏，再多会被基线稀释。")):
            tk.Label(r1, text=lbl, background=BAR_BG, font=F).pack(side=tk.LEFT)
            sp = ttk.Spinbox(r1, textvariable=var, width=w, from_=2, to=999,
                             increment=1, command=self._on_param)
            sp.pack(side=tk.LEFT, padx=(3, 10))
            sp.bind("<Return>", self._on_param)
            sp.bind("<FocusOut>", self._on_param)
            ToolTip(sp, tip)

        tk.Label(r1, text="角度阈值", background=BAR_BG, font=F).pack(side=tk.LEFT)
        # 默认「手动 0°」= 角度这条不参与筛选：它会把「激增 27 倍但上升沿跨
        # 3~4 个点」的好块判死（实测块 8 就是这样）。要用再拖滑杆或选自动分位。
        self.mode_var = tk.StringVar(value="手动")
        self.mode_cb = ttk.Combobox(r1, textvariable=self.mode_var, width=9,
                                    state="readonly", values=self.MODES)
        self.mode_cb.pack(side=tk.LEFT, padx=(3, 4))
        self.mode_cb.bind("<<ComboboxSelected>>", self._on_threshold_mode)
        ToolTip(self.mode_cb,
                "辅助判据，默认「手动 0」= 不参与筛选。\n"
                "上升角 = atan(末 k 点斜率 ÷ 本块峰值)；自动按本文件分位取值。\n"
                "注意它会随「斜率点数」漂：同一个好块 k=2 是 44°、k=5 只剩 11.5°，\n"
                "而且分布只有 15~17°，拖 0.5° 就砍掉一大片 —— 主要在「激增 ×」不够用时加严。")

        self.th_var = tk.StringVar(value="0.0")
        self.th_sp = ttk.Spinbox(r1, textvariable=self.th_var, width=6,
                                 from_=0.0, to=self.ANG_MAX, increment=0.1,
                                 command=self._on_th_entry)
        self.th_sp.pack(side=tk.LEFT, padx=(0, 3))
        self.th_sp.bind("<Return>", self._on_th_entry)
        self.th_sp.bind("<FocusOut>", self._on_th_entry)
        ToolTip(self.th_sp,
                "角度阈值（度）。直接改这里会切到「手动」。\n"
                "改完按回车或点别处生效。")

        self.th_scale = tk.Scale(r1, from_=0.0, to=self.ANG_MAX,
                                 resolution=0.1, orient=tk.HORIZONTAL,
                                 length=150, width=11, showvalue=0,
                                 sliderlength=16, bd=0, highlightthickness=0,
                                 background=BAR_BG, troughcolor="#cfcfcf",
                                 sliderrelief="raised",
                                 activebackground="#4a90d9",
                                 command=self._on_scale)
        self.th_scale.pack(side=tk.LEFT, padx=(0, 2))
        tk.Label(r1, text="°", background=BAR_BG, font=F).pack(side=tk.LEFT)
        ToolTip(self.th_scale,
                "辅助判据：默认 0°（不参与）。拖动即切「手动」，松手 0.15 秒重筛。\n"
                "角度分布很窄（两台机都在 15~17°），拖 0.5° 就会砍掉一大片；\n"
                "它还会随「斜率点数」漂（同一个好块 k=2 是 44°、k=5 只剩 11.5°）。\n"
                "平时看「激增 ×」就够了，这里只在需要再加严时用。")

        # ---- 第二行：另两条判据 + 状态 ----
        r2 = tk.Frame(bar, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))

        tk.Label(r2, text="前段 ≤", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.pre_var = tk.StringVar(value="0.10")
        sp = ttk.Spinbox(r2, textvariable=self.pre_var, width=5, from_=0.0,
                         to=1.0, increment=0.01, command=self._refilter)
        sp.pack(side=tk.LEFT, padx=(3, 10))
        sp.bind("<Return>", self._refilter)
        sp.bind("<FocusOut>", self._refilter)
        ToolTip(sp,
                "前段最大 ÷ 峰值。默认 0.10，即「撞之前那段不能高过峰值的 10%」。\n"
                "要的块（#4532 峰值 50667）：前段最大 1860 → 0.037；\n"
                "不要的块（#61）：前段有两个 3717 的鼓包 → 0.315；\n"
                "#4546 → 0.157、#77 → 0.185，都会被这条挡掉。\n"
                "注意两台机的基线噪声差 3 倍（中位 0.026 vs 0.086），所以这个数\n"
                "没有「通用值」：切文件后看通过率，30% 以下就放宽到 0.15 左右。\n"
                "填 1.0 = 不判这一条。")

        tk.Label(r2, text="上升沿 ≤", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.w_var = tk.StringVar(value="3")
        sp = ttk.Spinbox(r2, textvariable=self.w_var, width=4, from_=1, to=64,
                         increment=1, command=self._refilter)
        sp.pack(side=tk.LEFT, padx=(3, 1))
        sp.bind("<Return>", self._refilter)
        sp.bind("<FocusOut>", self._refilter)
        tk.Label(r2, text="点", background=BAR_BG, font=F).pack(side=tk.LEFT,
                                                              padx=(0, 10))
        ToolTip(sp,
                "从末点往回数，连续高于「起跳线」的采样点数。起跳线 =\n"
                "max(峰值×5%, 前段噪声×3)。默认 3 点。\n"
                "要的块 #4532 是 `1→6104→50667`，跨 2 点；\n"
                "不要的块 #70 是 `967→1868→2678→8783→34075`，跨 4 点；\n"
                "#77 跨 5 点 —— 这类「斜着爬上去」的只有这条抓得住，\n"
                "它们的激增倍数（12.6× / 5.4×）和前段（0.079 / 0.185）看着都不差。\n"
                "填 64 = 不判这一条。")

        tk.Label(r2, text="激增 ≥", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.boost_var = tk.StringVar(value="3.0")
        sp = ttk.Spinbox(r2, textvariable=self.boost_var, width=5, from_=0.0,
                         to=10000.0, increment=0.5, command=self._refilter)
        sp.pack(side=tk.LEFT, padx=(3, 1))
        sp.bind("<Return>", self._refilter)
        sp.bind("<FocusOut>", self._refilter)
        tk.Label(r2, text="×", background=BAR_BG, font=F).pack(side=tk.LEFT,
                                                              padx=(0, 8))
        ToolTip(sp,
                "保底判据：末点 ÷ 前段最大值，默认 3 倍。\n"
                "「前段 ≤」和「上升沿 ≤」已经能挑出形状，这条只用来挡\n"
                "「前面全零、最后一点也没起来」的块。填 0 = 不判。")

        tk.Label(r2, text="视图", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.view_var = tk.StringVar(value="只看坏")
        self.view_cb = ttk.Combobox(r2, textvariable=self.view_var, width=8,
                                    state="readonly", values=self.VIEWS)
        self.view_cb.pack(side=tk.LEFT, padx=(3, 8))
        self.view_cb.bind("<<ComboboxSelected>>",
                          lambda e: self._fill_tree())
        ToolTip(self.view_cb,
                "只看坏：只列被剔掉的块 —— 点一行后按 ↑↓ 就能一条条看波形。\n"
                "只看通过 / 全部：同样可以 ↑↓ 逐条走。")

        self.jump_var = tk.BooleanVar(value=False)
        cb = ttk.Checkbutton(r2, text="选中即跳转", variable=self.jump_var)
        cb.pack(side=tk.LEFT, padx=(0, 8))
        ToolTip(cb, "勾上：表格里选一行就跳到「波形」页看这一块的原始波形。\n"
                    "默认关闭 —— 开着的话 ↑↓ 逐条预览会被立刻跳走。\n"
                    "要看波形页时点右下「在波形页查看」或双击行。")

        b = ttk.Button(r2, text="重新扫描", style="GV.TButton",
                       command=lambda: self.scan(force=True))
        b.pack(side=tk.RIGHT)
        ToolTip(b, "重新读一遍文件。换了文件或改了基线窗 / 尾段点数会自动重扫，\n"
                   "这里用于手动强制刷新。")

        # 状态只在表格标题行显示（第二行在 1000px 窗口里已经排满，放不下）
        self.status_var = tk.StringVar(value="")

        # ---- 主体：左图 / 右表 ----
        body = tk.Frame(self, bg="#ffffff")
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._body = body

        right = tk.Frame(body, width=452, bg="#fafafa")
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)
        self._right = right
        self._right_w = 452
        self._build_table(right)

        left = tk.Frame(body, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._left = left
        self._mode = "side"
        self.fig = _mpl.Figure(figsize=(8.2, 4.6), dpi=100)
        self.ax_curve = self.fig.add_axes([0.090, 0.345, 0.895, 0.575])
        self.ax_hist = self.fig.add_axes([0.090, 0.085, 0.895, 0.175])
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._cv_w = None
        self._cv_h = None
        self.canvas.get_tk_widget().bind("<Configure>", self._on_canvas_resize,
                                         add="+")
        tbf = tk.Frame(left)
        tbf.pack(side=tk.BOTTOM, fill=tk.X)
        _mpl.NavigationToolbar2Tk(self.canvas, tbf)
        self.bind("<Configure>", self._on_panel_resize, add="+")
        self._draw()

    def _on_panel_resize(self, event):
        """窄窗口改成「上图下表」上下排：并排时表格要 450px 才放得下 8 列，
        1000px 窗口里留给图的就不到 300px，图会挤成一条。"""
        if event.width < 120:
            return
        mode = "stack" if event.width < 900 else "side"
        if mode == self._mode:
            return
        self._mode = mode
        self._right.pack_forget()
        self._left.pack_forget()
        if mode == "stack":
            self._right.configure(width=1, height=252)
            self._right.pack(side=tk.BOTTOM, fill=tk.X)
            self._left.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        else:
            self._right.configure(width=452, height=1)
            self._right.pack(side=tk.RIGHT, fill=tk.Y)
            self._left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._right_w = 452

    def _on_canvas_resize(self, event):
        """窄画布加大左边距，否则 -2000 这种刻度会被切掉。

        画布矮的时候（上下排布局）两张图不再叠着放，改成左右并排：
        叠着放时下图的 100px 会被压成 30px，刻度全糊在一起。
        """
        w, h = event.width, event.height
        if w < 120 or h < 60:
            return
        if self._cv_w is not None and abs(w - self._cv_w) < 24 \
                and abs(h - (self._cv_h or 0)) < 24:
            return
        self._cv_w, self._cv_h = w, h
        if h < 330 and w > 420:
            self.ax_curve.set_position([0.070, 0.155, 0.560, 0.745])
            self.ax_hist.set_position([0.742, 0.155, 0.240, 0.745])
        else:
            left = 0.135 if w < 560 else 0.090
            self.ax_curve.set_position([left, 0.345, 0.985 - left, 0.575])
            self.ax_hist.set_position([left, 0.085, 0.985 - left, 0.175])
        self._draw()

    def _build_table(self, parent):
        head = tk.Frame(parent, bg="#fafafa")
        head.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(6, 3))
        tk.Label(head, text="逐块结果", bg="#fafafa", fg="#333333",
                 font=(UI_FONT, 9, "bold")).pack(side=tk.LEFT)
        # 状态挂在这行：第二行在 1000px 窗口里已经排满，放不下
        self._status_lbl = tk.Label(head, textvariable=self.status_var,
                                    bg="#fafafa", fg="#666666",
                                    font=(UI_FONT, 8))
        self._status_lbl.pack(side=tk.LEFT, padx=(10, 4))
        self._cnt_lbl = tk.Label(head, text="", bg="#fafafa", fg="#777777",
                                 font=(UI_FONT, 8))
        self._cnt_lbl.pack(side=tk.RIGHT)
        ToolTip(self._cnt_lbl,
                "通过率 · 当前列表行数 / 有效块数。\n"
                "鼠标点在表格里按 ↑↓ 就能逐条看波形。\n"
                "通过率会略低于下方分布的「角度达标」——另外两条判据还会再剔一点。")

        # 导航栏先 pack 到底部：后 pack 的话父框架高度不够时会被表格挤没
        nav = tk.Frame(parent, bg="#fafafa")
        nav.pack(side=tk.BOTTOM, fill=tk.X, padx=6, pady=6)
        ttk.Button(nav, text="‹ 上一条", width=8, style="GV.TButton",
                   command=lambda: self._step(-1)).pack(side=tk.LEFT)
        ttk.Button(nav, text="下一条 ›", width=8, style="GV.TButton",
                   command=lambda: self._step(1)).pack(side=tk.LEFT, padx=(4, 0))
        b = ttk.Button(nav, text="在波形页查看", style="Accent.TButton",
                       command=self._jump_cur)
        b.pack(side=tk.RIGHT)
        ToolTip(b, "跳到「波形」页看这一块的原始波形（双击表格行也可以）。")

        box = tk.Frame(parent, bg="#fafafa")
        box.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=6)
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        cols = ("n", "pt", "sm", "run", "pre", "wid", "bo", "res")
        heads = ("#", "测点", "第几次", "调平", "前段", "沿点", "激增×", "结论")
        widths = (46, 42, 50, 42, 52, 44, 54, 50)
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=6)
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            # 「结论」列吃掉多余宽度：上下排布局时表格会拉到 850px，
            # 全固定宽的话右边留一大片空表头
            self.tree.column(c, width=w, minwidth=40, anchor="center",
                             stretch=(c == "res"))
        self.tree.tag_configure("odd", background="#fbfbfb")
        self.tree.tag_configure("bad", background="#fdecec")
        self.tree.tag_configure("sel", background="#ffe9a8")
        sbv = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sbh = ttk.Scrollbar(box, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sbv.set, xscrollcommand=sbh.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._on_row_pick)
        self.tree.bind("<Double-1>", lambda ev: self._jump_cur())
        # ↑↓ 在左侧列表里逐条走，右边曲线跟着换（接管默认绑定，顺便滚动到可见）
        self.tree.bind("<Up>", lambda e: self._key_step(-1))
        self.tree.bind("<Down>", lambda e: self._key_step(1))
        self.tree.bind("<Prior>", lambda e: self._key_step(-10))
        self.tree.bind("<Next>", lambda e: self._key_step(10))

    # ---------------- 扫描 / 计算 ----------------

    def on_show(self):
        """切到本页 / 换文件时调用。"""
        log = getattr(self.viewer, "log", None)
        # 默认 az 不一定有（只有 ay 的逐帧加速度 CSV 等）→ 换成本文件第一路
        chans = list(getattr(log, "imu_channels", None) or [])
        if chans and self.chan_var.get() not in chans:
            try:
                self.chan_var.set(chans[0])
            except tk.TclError:
                pass
        path = getattr(log, "path", "") or ""
        if path != self._path:
            self.scan(force=True)
        elif not self.ok.any():
            self.scan(force=True)
        try:
            self.tree.focus_set()      # 进页面就能直接按 ↑↓ 逐条看
        except tk.TclError:
            pass

    def _log(self):
        log = getattr(self.viewer, "log", None)
        if log is None:
            return None
        if not getattr(log, "blocks", None):
            return None
        if getattr(log, "fmt", "") not in ("probe", "imu_csv", "yraw_csv"):
            return None
        chans = getattr(log, "imu_channels", None) or []
        if self.chan_var.get() not in chans:
            return None
        return log

    def _params(self):
        def _i(var, dflt):
            try:
                return max(2, int(float(var.get())))
            except (TypeError, ValueError, tk.TclError):
                return dflt
        return (self.chan_var.get(), _i(self.base_var, 32),
                _i(self.tail_var, 64), _i(self.k_var, 4))

    def _on_param(self, _ev=None):
        """参数变了：基线窗 / 尾段要重扫，斜率点数只重算判据。"""
        log = self._log()
        if log is None:
            self.scan(force=True)
            return
        ch, base, tail, _k = self._params()
        if self._sig is not None and self._sig[:3] == (ch, base, tail):
            self._refilter()
        else:
            self.scan(force=True)

    def scan(self, force=False):
        log = self._log()
        self._path = getattr(getattr(self.viewer, "log", None), "path", "")
        if log is None:
            self._sig = None
            self.Y = np.empty((0, 64))
            self.ok = np.zeros(0, dtype=bool)
            self.slope = self.peak = self.prer = self.endr = np.zeros(0)
            self.ang = np.zeros(0)
            self.boost = np.zeros(0)
            self.sh = np.ones(0)
            self.width = np.zeros(0, dtype=int)
            self.passed = np.zeros(0, dtype=bool)
            self._pass_list = []
            self._view_list = []
            self._view_set = set()
            self._sel_idx = None
            try:
                self.tree.delete(*self.tree.get_children())
                self._cnt_lbl.configure(text="")
            except tk.TclError:
                pass
            self.status_var.set("需 probe / IMU CSV 日志且有 az")
            self._draw()
            return
        ch, base, tail, _k = self._params()
        self.status_var.set("扫描中 %d 块…" % log.n_blocks)
        self.update_idletasks()
        t0 = time.time()
        self.Y, self.ok = scan_az_tails(log, ch, base, tail)
        self._sig = (ch, base, tail, tail)
        self._scan_ms = int((time.time() - t0) * 1000)
        self._sel_idx = None
        self._refilter()

    def _limits(self):
        """读三条判据的限值，解析失败按「不判」处理。"""
        def _f(var, dflt):
            try:
                return float(var.get())
            except (TypeError, ValueError, tk.TclError):
                return dflt
        # 前段是上限（1.0 = 不判），上升沿是上限（>=64 = 不判），激增是下限（0 = 不判）
        return _f(self.pre_var, 1.0), _f(self.w_var, 64.0), _f(self.boost_var, 0.0)

    def _refilter(self, _ev=None):
        self._job = None
        if not self.ok.any():
            return
        _ch, _base, _tail, k = self._params()
        (self.slope, self.peak, self.prer, self.endr,
         self.ang, self.boost, self.sh, self.width) = tail_features(self.Y, k)
        mode = self.mode_var.get()
        if mode in self.PCT:
            v = self.ang[self.ok]
            v = v[np.isfinite(v)]
            self.th = float(np.percentile(v, self.PCT[mode])) if v.size else 0.0
            self.th_sp.state(["disabled"])
            self._sync_th(self.th)
        else:
            self.th_sp.state(["!disabled"])
            try:
                self.th = float(self.th_var.get())
            except (TypeError, ValueError):
                self.th = 0.0
            self._sync_th(self.th)
        pre_lim, w_lim, boost_lim = self._limits()

        ones = np.ones(self.ok.shape, dtype=bool)
        cond_pre = (self.prer <= pre_lim) if pre_lim < 1.0 else ones
        cond_w = (self.width <= w_lim) if w_lim < 64 else ones
        cond_boost = (self.boost >= boost_lim) if boost_lim > 0 else ones
        self.passed = (cond_pre & cond_w & cond_boost
                       & (self.ang >= self.th) & self.ok)
        self._pass_list = np.flatnonzero(self.passed).tolist()
        self._fill_tree()
        self._draw()

    # ---------------- 阈值控件联动 ----------------

    def _sync_th(self, deg):
        """把角度值同时写进数字框和滑块，且不触发回调。

        tk.Scale.set() 也会走 command，所以记下这次同步的值：_on_scale 里
        发现「新值就是刚才写进去的值」就当程序回填，不切手动。
        """
        self._sync = True
        self._last_sync = round(deg, 3)
        try:
            self.th_var.set("%.1f" % deg)
            self.th_scale.set(deg)
        finally:
            self._sync = False

    def _to_manual(self):
        if self.mode_var.get() in self.PCT:
            self.mode_var.set("手动")
            self.th_sp.state(["!disabled"])

    def _on_scale(self, val):
        """拖滑块：立刻切手动，0.15 秒后再重筛（拖动中重建表格会卡）。"""
        if self._sync:
            return
        try:
            deg = float(val)
        except (TypeError, ValueError):
            return
        if abs(deg - self._last_sync) < 0.05 and self.mode_var.get() in self.PCT:
            return                     # 自动模式的回填，不是人拖的
        self._last_sync = deg
        self._to_manual()
        self._sync = True
        try:
            self.th_var.set("%.1f" % deg)
        finally:
            self._sync = False
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except Exception:
                pass
        self._job = self.after(150, self._refilter)

    def _on_th_entry(self, _ev=None):
        """直接在数字框里填角度。值没变（只是失焦）就不动模式。"""
        if self._sync:
            return
        try:
            deg = float(self.th_var.get())
        except (TypeError, ValueError):
            return
        if abs(deg - self.th) < 0.05:
            return
        self._to_manual()
        self._last_sync = deg
        self._sync = True
        try:
            self.th_scale.set(deg)
        finally:
            self._sync = False
        self._refilter()

    def _on_threshold_mode(self, _ev=None):
        self._refilter()

    # ---------------- 表格 ----------------

    def _reason(self, i):
        pre_lim, w_lim, boost_lim = self._limits()
        if boost_lim > 0 and self.boost[i] < boost_lim:
            return "无激增"
        if pre_lim < 1.0 and self.prer[i] > pre_lim:
            return "前段脏"
        if w_lim < 64 and self.width[i] > w_lim:
            return "上升沿长"
        if self.ang[i] < self.th:
            return "角度低"
        return "通过"

    def _fill_tree(self):
        if self._sig is None:
            return
        pre_lim, w_lim, _bl = self._limits()
        log = getattr(self.viewer, "log", None)
        if log is None or not getattr(log, "blocks", None):
            self.tree.delete(*self.tree.get_children())
            return
        if self.slope.size != self.ok.size or not self.ok.any():
            self.tree.delete(*self.tree.get_children())
            self._cnt_lbl.configure(text="")
            return
        view = self.view_var.get()
        if view == "只看坏":
            rows = np.flatnonzero(self.ok & ~self.passed)
        elif view == "只看通过":
            rows = np.flatnonzero(self.passed)
        else:
            rows = np.flatnonzero(self.ok)
        clipped = rows.size > self._VIEW_MAX
        if clipped:
            rows = rows[:self._VIEW_MAX]
        self._view_list = rows.tolist()
        self._view_set = set(self._view_list)
        items = []
        for n, i in enumerate(rows):
            b = log.block_meta(int(i))
            res = self._reason(int(i))
            items.append((str(i), (
                "%d" % (i + 1), "%d" % b.get("point", 0),
                "%d" % b.get("sample", 0),
                ("%d" % b["run"]) if b.get("run") else "—",
                "%.3f" % self.prer[i],
                "%d" % self.width[i],
                ("%.0f" if self.boost[i] >= 10 else "%.1f") % self.boost[i],
                res),
                ("odd",) if n % 2 else (), res != "通过"))
        self.tree.delete(*self.tree.get_children())
        for iid, vals, tags, bad in items:
            self.tree.insert("", "end", iid=iid, values=vals,
                             tags=(tags + ("bad",) if bad else tags))
        npass = int(self.passed.sum())
        nok = int(self.ok.sum())
        pct = 100.0 * npass / max(nok, 1)
        self._cnt_lbl.configure(
            text="%d 条 / 共 %d%s"
            % (len(self._view_list), nok, "（截断）" if clipped else ""))
        if pre_lim < 1.0 or w_lim < 64:
            self.status_var.set("通过 %.1f%% · 前段≤%.2f 沿≤%d点"
                                % (pct, pre_lim, int(w_lim)))
        else:
            self.status_var.set("通过 %.1f%%" % pct)

    def _on_row_pick(self, _ev=None):
        if self._in_draw:
            return
        sel = self.tree.selection()
        if not sel:
            return
        try:
            self._sel_idx = int(sel[0])
        except ValueError:
            return
        try:
            self.tree.focus_set()      # 点完一行就能直接用 ↑↓
        except tk.TclError:
            pass
        self._draw()
        if self.jump_var.get():
            self._jump_cur()

    # ---------------- 图 ----------------

    def _draw(self):
        self.ax_curve.clear()
        self.ax_hist.clear()
        if self.slope.size == 0 or not self.ok.any():
            for ax in (self.ax_curve, self.ax_hist):
                ax.set_xticks([])
                ax.set_yticks([])
            self.ax_curve.set_title("这份日志里没有可用的 az 数据\n"
                                    "（筛选页需要 probe 或 IMU CSV 日志）", fontsize=9)
            self.canvas.draw_idle()
            return

        # 上：选中块的 64 点曲线 + 末端拟合线
        i = self._sel_idx
        if i is None or not self.ok[i] or i not in self._view_set:
            if self._view_list:
                i = self._view_list[0]
            elif self._pass_list:
                i = self._pass_list[0]
            else:
                i = int(np.flatnonzero(self.ok)[0])
            self._sel_idx = i
            # 列表和选中项脱节时同步一下，否则 ↑↓ 起点不对
            try:
                if self.tree.exists(str(i)):
                    self._in_draw = True
                    self.tree.selection_set(str(i))
                    self.tree.see(str(i))
            except tk.TclError:
                pass
            finally:
                self._in_draw = False
        y = self.Y[i]
        n = y.size
        pre_lim, w_lim, _bl = self._limits()
        x = np.arange(1, n + 1)
        k = self._params()[3]
        k = max(2, min(k, n))
        self.ax_curve.plot(x, y, "-o", color="#1f77b4", lw=1.3, ms=2.8,
                           label="square(baseline(%s, %d))"
                                 % (self.chan_var.get(), self._params()[1]))
        xs = x[-k:]
        t = np.arange(k, dtype=float)
        A = np.polyfit(t, y[-k:], 1)
        self.ax_curve.plot(xs, np.polyval(A, t), "--", color="#d62728", lw=1.6,
                           label="末 %d 点 %.1f°（斜率 %.0f/点）"
                                 % (k, self.ang[i], A[0]))
        # 前段最大值的横线：这是「前段 ≤」判据的分子，离紫线越近越脏
        pre_max = float(y[:max(1, n - k)].max())
        self.ax_curve.axhline(pre_max, color="#ff7f0e", ls=":", lw=1.3,
                              label="前段最大 %.0f　占峰 %.3f（上限 %.2f）"
                                    % (pre_max, self.prer[i], pre_lim))
        # 紫线 = 允许的最高前段（峰值 × 上限）；曲线鼓包只要顶到它就是「前段脏」
        if pre_lim < 1.0:
            self.ax_curve.axhline(float(y.max()) * pre_lim, color="#8c564b",
                                  ls="--", lw=1.1)
        # 绿带 = 上升沿：从末点往回连续高于起跳线的那几个点，越窄越像「一下弹起来」
        w = int(self.width[i])
        if 0 < w < n:
            self.ax_curve.axvspan(n - w + 0.5, n + 0.5, color="#2ca02c",
                                  alpha=0.11, lw=0)
        self.ax_curve.plot([], [], color="#2ca02c", lw=5, alpha=0.45,
                           label="上升沿 %d 点（上限 %d）" % (w, int(w_lim)))
        b = self.viewer.log.block_meta(i)
        res = self._reason(i)
        if self._cv_w is not None and self._cv_w < 640:
            # 窄画布放不下长标题，只留最要紧的几项
            title = ("第 %d 块 · 测点 %d · 第 %d 次 · %s"
                     % (i + 1, b.get("point", 0), b.get("sample", 0), res))
        else:
            title = ("第 %d 块　测点 %d（X=%.0f, Y=%.0f）第 %d 次"
                     "　调平 %s　→ %s"
                     % (i + 1, b.get("point", 0), b.get("x") or 0,
                        b.get("y") or 0, b.get("sample", 0),
                        ("第 %s 次" % b["run"]) if b.get("run") else "—", res))
        self.ax_curve.set_title(title, fontsize=9.5, fontweight="bold")
        self.ax_curve.grid(True, alpha=0.3)
        self.ax_curve.tick_params(labelsize=8)
        self.ax_curve.legend(loc="upper left", fontsize=7.5, framealpha=0.85)

        # 下：正在生效的那条判据的分布（角度开了画角度，否则画「激增 × 前段」）
        if self.th > 0:
            self._plot_angle_cdf(k)
        else:
            self._plot_quadrant(i, pre_lim, w_lim)
        self.canvas.draw_idle()

    def _plot_angle_cdf(self, k):
        """角度累计分布 —— 回答「阈值取多少能筛掉百分之几」。"""
        v = self.ang[self.ok]
        v = v[np.isfinite(v)]
        pos = np.sort(v)
        if not pos.size:
            return
        cum = np.arange(1, pos.size + 1) / float(v.size) * 100.0
        self.ax_hist.plot(pos, cum, color="#2c7fb8", lw=1.6)
        lo = float(np.percentile(pos, 1.0))
        hi = float(np.percentile(pos, 99.5))
        pad = max(0.4, (hi - lo) * 0.10)
        self.ax_hist.set_xlim(min(lo - pad, self.th - 0.8),
                              max(hi + pad, self.th + 0.8))
        self.ax_hist.axvline(self.th, color="#d62728", ls="--", lw=1.2)
        pct = 100.0 * float((v >= self.th).mean())
        self.ax_hist.axhline(100.0 - pct, color="#999999", ls=":", lw=1.0)
        self.ax_hist.set_ylim(0, 100)
        # 这里只算「角度这一条」的达标率；另外几条判据还会再剔一点，
        # 所以最终通过率（标题行那个）会略低于这个数
        self.ax_hist.text(0.985, 0.70,
                          "阈值 %.1f° · 角度达标 %.1f%%" % (self.th, pct),
                          transform=self.ax_hist.transAxes, ha="right",
                          va="top", fontsize=8, color="#d62728",
                          bbox=dict(fc="white", ec="none", alpha=0.8))
        self.ax_hist.set_xlabel("末 %d 点上升角（° · 越陡越靠右）" % k, fontsize=8,
                                labelpad=1)
        self.ax_hist.set_ylabel("累计 %", fontsize=8, labelpad=1)
        self.ax_hist.grid(True, alpha=0.3)
        self.ax_hist.tick_params(labelsize=7.5)

    def _plot_quadrant(self, cur, pre_lim, w_lim):
        """「激增 × 前段」散点：把每块画成一个点，按被哪条判据剔掉上色。

        横轴往左 = 撞之前越平（前段最大 ÷ 峰值，对数轴），纵轴往上 = 末点比前段
        高得越多。要的块（前段 0.03、激增几十倍）挤在左上角；「前段有鼓包」的被
        推到右边成一片橙云；「无激增」的压在底部那条线上。两条阈值线一切，能直接
        看出当前阈值卡在哪、有没有明显的分界。当前选中的块画个红圈。
        """
        v = self.ok
        pre = np.clip(self.prer[v], 1e-4, 1.0)
        bo = np.clip(self.boost[v], 1e-2, 1e3)
        w = self.width[v]
        bl = self._lim_boost()
        ones_n = np.ones(pre.size, dtype=bool)
        c_pre = (self.prer[v] <= pre_lim) if pre_lim < 1.0 else ones_n
        c_w = (w <= w_lim) if w_lim < 64 else ones_n
        c_bo = (self.boost[v] >= bl) if bl > 0 else ones_n
        c_ang = (self.ang[v] >= self.th)
        c_all = c_pre & c_w & c_bo & c_ang
        step = max(1, int(pre.size // 9000))     # 一万多点抽一部分，画得更快
        groups = (
            (c_all, "#7fb3d5", "通过"),
            (~c_all & ~c_pre, "#e07a5f", "前段脏"),
            (~c_all & c_pre & ~c_w, "#d1495b", "上升沿长"),
            (~c_all & c_pre & c_w, "#b0a08c", "无激增/角度低"),
        )
        for m, col, lab in groups:
            if not m.any():
                continue
            self.ax_hist.plot(pre[m][::step], bo[m][::step], ".", ms=1.6,
                              color=col, alpha=0.55, label=lab)
        if bl > 0:
            self.ax_hist.axhline(bl, color="#d62728", ls=":", lw=1.0)
        if pre_lim < 1.0:
            self.ax_hist.axvline(pre_lim, color="#8c564b", ls="--", lw=1.2)
        if cur is not None:
            self.ax_hist.plot([min(max(self.prer[cur], 1e-4), 1.0)],
                              [min(max(self.boost[cur], 1e-2), 1e3)],
                              "o", ms=9, mfc="none", mec="#d62728", mew=1.6)
        pct = 100.0 * float(c_all.mean()) if c_all.size else 0.0
        self.ax_hist.set_xscale("log")
        self.ax_hist.set_yscale("log")
        self.ax_hist.set_xlim(2e-3, 1.0)
        self.ax_hist.set_ylim(1, 1000)
        self.ax_hist.set_xlabel("前段（前段最大 ÷ 峰值 · 越左越平，对数轴）",
                                fontsize=8, labelpad=1)
        self.ax_hist.set_ylabel("激增 ×", fontsize=8, labelpad=1)
        self.ax_hist.grid(True, alpha=0.3)
        self.ax_hist.tick_params(labelsize=7.5)
        self.ax_hist.legend(loc="upper right", fontsize=6.5, markerscale=3,
                            framealpha=0.8, ncol=2, handletextpad=0.3)
        self.ax_hist.text(0.015, 0.94, "通过 %.1f%%" % pct,
                          transform=self.ax_hist.transAxes, ha="left", va="top",
                          fontsize=8, color="#1f5c8b",
                          bbox=dict(fc="white", ec="none", alpha=0.75))

    def _lim_boost(self):
        try:
            return float(self.boost_var.get())
        except (TypeError, ValueError, tk.TclError):
            return 0.0

    # ---------------- 跳转 ----------------

    def _jump_cur(self):
        if self._sel_idx is None:
            return
        self.viewer._goto_block(int(self._sel_idx))
        try:
            self.viewer.nb.select(self.viewer.page_wave)
        except tk.TclError:
            pass

    def _step(self, d):
        """在当前列表（只看坏 / 只看通过 / 全部）里前后走，d 可以是 ±1 或 ±10。"""
        lst = self._view_list
        if not lst:
            return
        cur = self._sel_idx
        if cur in self._view_set:
            k = lst.index(cur) + d
        else:
            k = 0 if d > 0 else len(lst) - 1
        k = max(0, min(len(lst) - 1, k))
        idx = lst[k]
        self._sel_idx = idx
        if not self.tree.exists(str(idx)):
            self._draw()
            return
        if self.tree.selection() == (str(idx),):
            self._draw()
            if self.jump_var.get():
                self._jump_cur()
        else:
            # 换行会触发 <<TreeviewSelect>>，那边负责画图 / 跳转
            self.tree.selection_set(str(idx))
            self.tree.see(str(idx))
            self.tree.focus_set()

    def _key_step(self, d):
        """↑↓ / PgUp PgDn：接管 Treeview 默认绑定，走完不让它再动一次。"""
        self._step(d)
        return "break"
