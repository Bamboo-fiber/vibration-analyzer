# -*- coding: utf-8 -*-
"""筛选页：波形评价（按 Cs1237ImuDataShow_V3.py 的评价界面重做）。

每条采集块按「判据曲线」做形态评价：

    判据曲线  = 默认「计算页公式 (同步)」：计算页当前公式整块求值后取末尾 N 点
                （和统计页同一条公式；自动频点陷波按块 / 按测点换公式）
                也可选参考脚本口径的预设公式 / 逐点回退链 / 自定义表达式
    拐点/拐角 = 起点到峰值的弦下方最大垂距点、拐点前后两段拟合直线夹角
    单调比    = 拐点到峰值之间上升步数的占比（允许 2% 抖动）

按 拐角 + 单调比 + 阈值计数 分成四类：良好 / 一般 / 误触发 / 不好：
    良好   : 拐角 >= 良好阈值 且 单调比 >= 单调比阈值
    误触发 : 拐角 <  差阈值  且 区间内 >阈值一 的个数 > 设定值（默认全波形、20000、5 个）
    不好   : 拐角 <  差阈值  且 区间内 >阈值二 的个数 < 设定值（默认拐点到末尾、30000、2 个）
    一般   : 其余（误触发优先于不好）

界面由三部分组成：
  · 顶部参数栏：判据曲线下拉 / 表达式 / 尾段点数 / 四类判据参数 / 回退开关
  · 左侧图：上为选中块的判据曲线（拐点、峰值、拟合段、拐角标注、统计框），
            下为拐角分布直方图 + 各块拐角散点（按类别着色）
  · 右侧：逐块结果表（按类别着色）、分类统计、不良波形快查、跳转按钮、导出 CSV
导出报告时 `report_data()` 把同一份公式与结果交给外壳的 `_export_report`
（筛选页报告与界面 / 计算页同步）。
"""

import csv
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np

from analyzer.ui import mpl as _mpl

from analyzer.config import BAR_BG, IMU_CHANNELS, UI_FONT
from analyzer.dsp.judge import (
    CALC_CHANNEL_NAME,
    CALC_SYNC_LABEL,
    CANON_TO_SHORT,
    CLASS_BAD,
    CLASS_COLORS,
    CLASS_GOOD,
    CLASS_MID,
    CLASS_MISFIRE,
    CLASS_ORDER,
    CLASS_TEXT_COLORS,
    CUSTOM_CHAIN_LABEL,
    CUSTOM_LABEL,
    ENVELOPE_EXPR,
    FALLBACK_PRESETS,
    PRESET_FORMULAS,
    REGION_ALL,
    REGION_KNEE,
    REGION_LABELS,
    REGION_TAIL,
    CalcFormula,
    JudgeConfig,
    classify_blocks,
    evaluate_blocks,
    evaluate_blocks_calc,
    expr_axes,
)
from analyzer.ui.kit import ToolTip, flowify

__all__ = ["FilterPanel"]

# 判据曲线 / 统计图的配色（与参考脚本一致）
_PLOT_COLORS = {
    CLASS_GOOD: "#2e9e4f",
    CLASS_MID: "#7a7a7a",
    CLASS_MISFIRE: "#e08a1e",
    CLASS_BAD: "#d0453f",
}
_HIST_COLORS = {
    CLASS_GOOD: "#4caf50",
    CLASS_MID: "#9e9e9e",
    CLASS_MISFIRE: "#ffb74d",
    CLASS_BAD: "#ef5350",
}
_DOT_COLORS = dict(_PLOT_COLORS)

_EXPR_TIP = (
    "判据曲线公式。\n"
    "· 模式为「计算页公式 (同步)」时，这里显示「计算」页当前公式（只读看着用，\n"
    "  改公式请到「计算」页；按「应用」= 重新读一遍计算页并扫描）；\n"
    "· 在这里直接改字会切到「自定义表达式」：在每块末尾 N 点上求值，^ 表示乘方。\n"
    "变量: accel_x / accel_y / accel_z / gyro_x / gyro_y / gyro_z\n"
    "      （简写 ax / ay / az / gx / gy / gz）、idx、n、pi、e\n"
    "函数: sqrt log log10 exp abs sin cos tan sign square floor round\n"
    "      mean halfmean sum median std min max ptp cumsum cummax diff\n"
    "      sma smooth clip norm maxof minof pow shift where step\n"
    "      j_raw(轴1[,轴2])  j_norm(轴1[,轴2])  envelope(轴1[,轴2,轴3])\n"
    "回退链用 ; 分隔多路公式，按顺序尝试。"
)


def _short_name(label):
    """下拉里的长公式名 -> 表格「通道」列的短名。"""
    s = (label or "").strip()
    if not s:
        return "—"
    s = s.replace("accel_", "a").replace("gyro_", "g")
    s = s.replace(" (默认)", "").replace("(默认)", "")
    s = s.replace(" (推荐·最准)", "").replace(" (查全高)", "")
    s = s.replace(" (碰撞检测)", "")
    s = s.replace("（默认）", "").replace("（推荐·最准）", "").replace("（查全高）", "")
    s = s.replace("差分平方", "差分").replace("能量和", "").replace(" ", "")
    if len(s) > 15:
        s = s[:14] + "…"
    return s


def _calc_formula_spec(viewer) -> CalcFormula:
    """把「计算」页当前生效的公式读成 CalcFormula（与统计页同一口径）。

    主公式用 `viewer._parse_calc_expr()`（统计页挑那一行的同一套逻辑）：
    多行表达式时同样是统计页用的那行；自动频点陷波生效时带出 by_block /
    by_point 表，起始点 / 截断点 / 指标也只算这段一并带过来。
    计算面板是惰性建的 —— 没点过「计算」页就先建出来（用它的默认表达式）。
    """
    spec = CalcFormula()
    cp = getattr(viewer, "calc_panel", None)
    if cp is None:
        ensure = getattr(viewer, "_ensure_calc", None)
        if callable(ensure):
            try:
                ensure()
            except Exception:          # noqa: BLE001
                pass
        cp = getattr(viewer, "calc_panel", None)
    if cp is None:
        spec.error = "「计算」页还没打开过，取不到公式"
        return spec

    got = None
    parse = getattr(viewer, "_parse_calc_expr", None)
    if callable(parse):
        try:
            got = parse()
        except Exception:              # noqa: BLE001
            got = None
    if got:
        spec.expr = (got.get("expr") or "").strip()
        spec.ch = (got.get("ch") or "").strip()
    else:
        # 兜底：表达式框里第一条非空行（公式本身认不出来时也尽量显示出来）
        try:
            lines = [ln.strip() for ln in
                     cp.expr_text.get("1.0", "end").splitlines() if ln.strip()]
        except (AttributeError, tk.TclError):
            lines = []
        spec.expr = lines[0] if lines else ""

    # 自动频点陷波（按块用文件记录的频点 / 旧日志按测点扫谱）
    auto = None
    if hasattr(cp, "get_auto_notch"):
        try:
            auto = cp.get_auto_notch()
        except Exception:              # noqa: BLE001
            auto = None
    if auto and auto.get("exprs"):
        if auto.get("src") == "file":
            spec.by_block = {int(k): str(v) for k, v in auto["exprs"].items()}
        else:
            spec.by_point = {k: str(v) for k, v in auto["exprs"].items()}

    # 起始点 / 截断点 / 指标也只算这段（与统计页一致）
    for key, var in (("trim", "trim_var"), ("cut", "cut_var")):
        try:
            setattr(spec, key, int(getattr(cp, var).get()))
        except (AttributeError, TypeError, ValueError, tk.TclError):
            pass
    try:
        spec.metric_win = bool(cp.metric_win_var.get())
    except (AttributeError, tk.TclError):
        spec.metric_win = False

    if not spec.expr and not spec.by_block and not spec.by_point:
        spec.error = "计算页表达式为空"
    return spec


class FilterPanel(tk.Frame):
    """筛选：波形评价（判据曲线 -> 拐角 / 单调比 / 计数 -> 四类）。"""

    _VIEW_MAX = 20000     # 表格最多塞这么多行；超过的块仍参与统计 / 不良快查

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._log_obj = None
        self._path = None
        self._sig = None
        self._routes = []            # evaluate_blocks 的结果（每块一条回退链的曲线）
        self.results = []            # classify_blocks 的结果（BlockResult 列表）
        self._used = {}
        self._sel_idx = None
        self._rows = []              # 表格里实际列出的块下标
        self._bad_rows = [None]
        self._bad_vals = []
        self._preset_expr = {}
        self._chain_map = {}
        self._calc_spec = None       # 当前「计算页公式」快照（CalcFormula）
        self._choices_avail = set()
        self._choice_ready = False
        self._region_map = {txt: key for txt, key in REGION_LABELS}
        self._in_tree_ops = False
        self._in_bad = False
        self._job_scan = None
        self._job_re = None
        self._scan_ms = 0
        self._empty_msg = "未打开日志"
        self._cv_w = None
        self._cv_h = None
        self._scatter_on = True
        self._build()

    # ======================================================================
    # 界面
    # ======================================================================

    def _spin(self, parent, var, width, lo, hi, inc, cb, tip=None):
        sp = ttk.Spinbox(parent, textvariable=var, width=width, from_=lo,
                         to=hi, increment=inc, command=cb)
        sp.bind("<Return>", cb)
        sp.bind("<FocusOut>", cb)
        if tip:
            ToolTip(sp, tip)
        return sp

    def _build(self):
        F = (UI_FONT, 9)
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---- 第一行：判据曲线 / 表达式 / 尾段 ----
        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        tk.Label(r1, text="判据曲线", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.curve_var = tk.StringVar(value=CALC_SYNC_LABEL)
        self.curve_cb = ttk.Combobox(r1, textvariable=self.curve_var, width=34,
                                     state="readonly", values=[CALC_SYNC_LABEL])
        self.curve_cb.pack(side=tk.LEFT, padx=(3, 8))
        self.curve_cb.bind("<<ComboboxSelected>>", self._on_curve_selected)
        ToolTip(self.curve_cb,
                "评价波形用的判据曲线：\n"
                "· 计算页公式 (同步)（默认）—— 直接用「计算」页当前生效的公式，\n"
                "  整块求值后取末尾 N 点作为判据曲线（和统计页同一口径）；\n"
                "  在计算页改完公式回到本页会自动重扫；\n"
                "· 其余预设公式 / 逐点回退链 / 自定义表达式沿用参考脚本\n"
                "  Cs1237ImuDataShow_V3.py 的口径。预设只列出本文件有的通道。")

        tk.Label(r1, text="表达式", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.expr_var = tk.StringVar(value="")
        self.expr_ent = ttk.Entry(r1, textvariable=self.expr_var)
        self.expr_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(3, 4))
        self.expr_ent.bind("<Return>", lambda e: self._apply_expr())
        self.expr_ent.bind("<KeyRelease>", self._on_expr_edited)
        ToolTip(self.expr_ent, _EXPR_TIP)

        self.apply_btn = ttk.Button(r1, text="应用", width=6,
                                    style="Accent.TButton", command=self._apply_expr)
        self.apply_btn.pack(side=tk.LEFT, padx=(0, 8))
        ToolTip(self.apply_btn,
                "重新读当前模式对应的公式并扫描全部块：\n"
                "· 计算页公式 (同步)：重新读一遍计算页公式（改了计算页公式后点它也行）；\n"
                "· 其他：按表达式框里的内容算（回退链用 ; 分隔）；\n"
                "  在表达式框里改过字再点它，会切到「自定义表达式」。")

        tk.Label(r1, text="尾段", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.tail_var = tk.StringVar(value="64")
        self.tail_sp = self._spin(
            r1, self.tail_var, 5, 8, 9999, 1, self._on_scan_param,
            "每个块只取末尾 N 个点作为判据曲线窗口（默认 64，与参考脚本一致）。")
        self.tail_sp.pack(side=tk.LEFT, padx=(3, 1))
        tk.Label(r1, text="点", background=BAR_BG, font=F).pack(side=tk.LEFT)
        flowify(r1)

        # ---- 第二行：良好 / 差 / 单调比 / 阈值一 ----
        r2 = tk.Frame(bar, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 2))

        tk.Label(r2, text="良好拐角 ≥", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.good_var = tk.StringVar(value="75")
        self.good_sp = self._spin(
            r2, self.good_var, 4, 0, 180, 1, self._on_judge_param,
            "拐角 ≥ 该值且单调比达标 → 良好（默认 75°）。")
        self.good_sp.pack(side=tk.LEFT, padx=(3, 1))
        tk.Label(r2, text="°", background=BAR_BG, font=F).pack(side=tk.LEFT, padx=(0, 8))

        tk.Label(r2, text="差拐角 <", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.badang_var = tk.StringVar(value="60")
        self.badang_sp = self._spin(
            r2, self.badang_var, 4, 0, 180, 1, self._on_judge_param,
            "拐角 < 该值时才可能判为「误触发」或「不好」（默认 60°）；\n"
            "拐角落在 [差拐角, 良好拐角) 之间的一律算「一般」。")
        self.badang_sp.pack(side=tk.LEFT, padx=(3, 1))
        tk.Label(r2, text="°", background=BAR_BG, font=F).pack(side=tk.LEFT, padx=(0, 8))

        tk.Label(r2, text="单调比 ≥", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.mono_var = tk.StringVar(value="0.90")
        self.mono_sp = self._spin(
            r2, self.mono_var, 5, 0, 1, 0.05, self._on_judge_param,
            "拐点到峰值的上升段里「不下降的步数」占比 ≥ 该值才算良好（默认 0.90，\n"
            "允许 2% 峰值幅度的抖动）。")
        self.mono_sp.pack(side=tk.LEFT, padx=(3, 8))

        tk.Label(r2, text="阈值一", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.thr20_var = tk.StringVar(value="20000")
        self.thr20_sp = self._spin(
            r2, self.thr20_var, 7, 0, 1e9, 1000, self._on_judge_param,
            "「误触发」判据的幅值阈值（默认 20000）。\n"
            "注意：它是按参考脚本的曲线幅值标定的，换公式（如差分平方）后需同步改。")
        self.thr20_sp.pack(side=tk.LEFT, padx=(3, 8))

        tk.Label(r2, text="误触发: 超过个数 >", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.cnt20_var = tk.StringVar(value="5")
        self.cnt20_sp = self._spin(r2, self.cnt20_var, 3, 0, 100000, 1,
                                   self._on_judge_param,
                                   "设定区间内，超过「阈值一」的个数 > 该值 → 误触发（默认 5）。")
        self.cnt20_sp.pack(side=tk.LEFT, padx=(3, 5))

        self.region_mis_var = tk.StringVar(value=REGION_LABELS[1][0])
        self.region_mis_cb = ttk.Combobox(r2, textvariable=self.region_mis_var,
                                          width=13, state="readonly",
                                          values=[t for t, _k in REGION_LABELS])
        self.region_mis_cb.pack(side=tk.LEFT)
        self.region_mis_cb.bind("<<ComboboxSelected>>", self._on_judge_param)
        ToolTip(self.region_mis_cb,
                "「误触发」统计超过阈值一的区间（默认「全波形」：存在超过 5 个超过阈值的值）。\n"
                "可选：拐点到末尾整段 / 全波形 / 末尾固定 N 点。")

        flowify(r2)

        # ---- 第三行：阈值二 / 末尾 N 点 / 回退开关 / 重新扫描 ----
        r3 = tk.Frame(bar, background=BAR_BG)
        r3.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))

        tk.Label(r3, text="阈值二", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.thr30_var = tk.StringVar(value="30000")
        self.thr30_sp = self._spin(
            r3, self.thr30_var, 7, 0, 1e9, 1000, self._on_judge_param,
            "「不好」判据的幅值阈值（默认 30000）。")
        self.thr30_sp.pack(side=tk.LEFT, padx=(3, 8))

        tk.Label(r3, text="不好: 超过个数 <", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.cnt30_var = tk.StringVar(value="2")
        self.cnt30_sp = self._spin(r3, self.cnt30_var, 3, 0, 100000, 1,
                                   self._on_judge_param,
                                   "设定区间内，超过「阈值二」的个数 < 该值 → 不好（默认 2）。\n"
                                   "误触发优先判定（两者同时成立时算误触发）。")
        self.cnt30_sp.pack(side=tk.LEFT, padx=(3, 5))

        self.region_bad_var = tk.StringVar(value=REGION_LABELS[0][0])
        self.region_bad_cb = ttk.Combobox(r3, textvariable=self.region_bad_var,
                                          width=13, state="readonly",
                                          values=[t for t, _k in REGION_LABELS])
        self.region_bad_cb.pack(side=tk.LEFT, padx=(0, 8))
        self.region_bad_cb.bind("<<ComboboxSelected>>", self._on_judge_param)
        ToolTip(self.region_bad_cb,
                "「不好」统计超过阈值二的区间（默认「拐点到末尾整段」：结束前少于 2 个超过阈值二的值）。")

        tk.Label(r3, text="末尾N点", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.tailwin_var = tk.StringVar(value="8")
        self.tailwin_sp = self._spin(r3, self.tailwin_var, 4, 1, 100000, 1,
                                     self._on_judge_param,
                                     "「末尾固定 N 点」计数区间用的 N（默认 8）。")
        self.tailwin_sp.pack(side=tk.LEFT, padx=(3, 10))

        self.lock_var = tk.BooleanVar(value=True)
        self.lock_cb = ttk.Checkbutton(r3, text="回退时不救误触发", variable=self.lock_var,
                                       command=self._on_lock_toggle)
        self.lock_cb.pack(side=tk.LEFT)
        ToolTip(self.lock_cb,
                "勾选（默认）：某路判为「误触发」的块不再继续回退，避免真实的提前触发\n"
                "被后面的通道翻成良好；取消勾选则误触发也允许被挽救。\n"
                "只在回退链（多路公式）时起作用。")

        self.jump_var = tk.BooleanVar(value=False)
        cbj = ttk.Checkbutton(r3, text="选中即跳转", variable=self.jump_var)
        cbj.pack(side=tk.LEFT, padx=(10, 0))
        ToolTip(cbj, "勾上：表格里选一行就跳到「波形」页看这一块的原始波形。\n"
                     "默认关闭 —— 开着时 ↑↓ 逐条预览会被立刻跳走。")

        self.rescan_btn = ttk.Button(r3, text="重新扫描", style="GV.TButton",
                                     command=lambda: self.scan(force=True))
        self.rescan_btn.pack(side=tk.RIGHT)
        ToolTip(self.rescan_btn, "重新读一遍文件并按当前公式 / 参数重算。")
        flowify(r3)

        # ---- 主体：左图 / 右表 ----
        body = tk.Frame(self, bg="#ffffff")
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._body = body

        right = tk.Frame(body, width=480, bg="#fafafa")
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)
        self._right = right
        self._right_w = 480
        self._build_table(right)

        left = tk.Frame(body, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._left = left
        self._mode = "side"

        self.fig = _mpl.Figure(figsize=(8.2, 4.6), dpi=100)
        self.ax_curve = self.fig.add_axes([0.085, 0.40, 0.90, 0.55])
        self.ax_hist = self.fig.add_axes([0.085, 0.085, 0.50, 0.19])
        self.ax_scatter = self.fig.add_axes([0.625, 0.085, 0.355, 0.19])
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.canvas.get_tk_widget().bind("<Configure>", self._on_canvas_resize, add="+")
        tbf = tk.Frame(left)
        tbf.pack(side=tk.BOTTOM, fill=tk.X)
        _mpl.NavigationToolbar2Tk(self.canvas, tbf)
        self.bind("<Configure>", self._on_panel_resize, add="+")
        self._draw()

    def _on_panel_resize(self, event):
        """窄窗口改成「上图下表」上下排。"""
        if event.width < 120:
            return
        mode = "stack" if event.width < 980 else "side"
        if mode == self._mode:
            return
        self._mode = mode
        self._right.pack_forget()
        self._left.pack_forget()
        if mode == "stack":
            self._right.configure(width=1, height=318)
            self._right.pack(side=tk.BOTTOM, fill=tk.X)
            self._left.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        else:
            self._right.configure(width=self._right_w, height=1)
            self._right.pack(side=tk.RIGHT, fill=tk.Y)
            self._left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    def _on_canvas_resize(self, event):
        w, h = event.width, event.height
        if w < 120 or h < 60:
            return
        if (self._cv_w is not None and abs(w - self._cv_w) < 24
                and abs(h - (self._cv_h or 0)) < 24):
            return
        self._cv_w, self._cv_h = w, h
        self._draw()

    def _layout(self):
        """按画布宽高摆三张图：上曲线；下左拐角分布、下右各块拐角。"""
        w = self._cv_w or 0
        h = self._cv_h or 0
        if w <= 0 or h <= 0:
            return
        if h < 340:
            self.ax_curve.set_position([0.065, 0.155, 0.555, 0.77])
            self.ax_hist.set_position([0.675, 0.565, 0.315, 0.36])
            self.ax_scatter.set_position([0.675, 0.155, 0.315, 0.36])
            self._scatter_on = True
        elif w < 560:
            left = 0.145
            self.ax_curve.set_position([left, 0.40, 0.985 - left, 0.55])
            self.ax_hist.set_position([left, 0.085, 0.985 - left, 0.19])
            self._scatter_on = False
        else:
            left = 0.085
            self.ax_curve.set_position([left, 0.40, 0.985 - left, 0.55])
            self.ax_hist.set_position([left, 0.085, 0.50, 0.19])
            self.ax_scatter.set_position([0.625, 0.085, 0.355, 0.19])
            self._scatter_on = True

    def _build_table(self, parent):
        head = tk.Frame(parent, bg="#fafafa")
        head.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(6, 1))
        tk.Label(head, text="逐块结果", bg="#fafafa", fg="#333333",
                 font=(UI_FONT, 9, "bold")).pack(side=tk.LEFT)
        self.status_var = tk.StringVar(value="")
        self._status_lbl = tk.Label(head, textvariable=self.status_var,
                                    bg="#fafafa", fg="#666666", font=(UI_FONT, 8))
        self._status_lbl.pack(side=tk.LEFT, padx=(8, 4))
        self._cnt_lbl = tk.Label(head, text="", bg="#fafafa", fg="#777777",
                                 font=(UI_FONT, 8))
        self._cnt_lbl.pack(side=tk.RIGHT)
        ToolTip(self._cnt_lbl, "当前列表行数 / 本文件总块数。")

        # 分类统计（对应参考脚本「统计」页的类别表：个数 / 占比 / 拐角中位 / 峰值中位）
        self.sum_var = tk.StringVar(value="")
        self._sum_lbl = tk.Label(parent, textvariable=self.sum_var, bg="#fafafa",
                                 fg="#333333", font=(UI_FONT, 8), justify="left",
                                 anchor="w")
        self._sum_lbl.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(0, 3))

        # 不良波形快查
        bad = tk.Frame(parent, bg="#fafafa")
        bad.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(0, 3))
        tk.Label(bad, text="不良快查", bg="#fafafa", fg="#333333",
                 font=(UI_FONT, 8)).pack(side=tk.LEFT)
        self.inc_mid_var = tk.BooleanVar(value=False)
        chk_mid = ttk.Checkbutton(bad, text="含一般", variable=self.inc_mid_var,
                                  command=self._rebuild_bad)
        chk_mid.pack(side=tk.LEFT, padx=(4, 4))
        ToolTip(chk_mid, "勾上：把「一般」也列入不良波形快查下拉。")
        # 先 pack 的靠最右：› 在右、‹ 在它左边
        self._bad_next = ttk.Button(bad, text="›", width=2, style="GV.TButton",
                                    command=lambda: self._step_bad(1))
        self._bad_next.pack(side=tk.RIGHT)
        self._bad_prev = ttk.Button(bad, text="‹", width=2, style="GV.TButton",
                                    command=lambda: self._step_bad(-1))
        self._bad_prev.pack(side=tk.RIGHT, padx=(0, 2))
        self.bad_list_var = tk.StringVar(value="")
        self.bad_list_cb = ttk.Combobox(bad, textvariable=self.bad_list_var,
                                        state="readonly", values=())
        self.bad_list_cb.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        self.bad_list_cb.bind("<<ComboboxSelected>>", self._on_bad_selected)
        ToolTip(self.bad_list_cb,
                "误触发 + 不良好的块汇总在这里，选一条直接跳到对应块看曲线；\n"
                "‹ › 逐条走，「含一般」勾上后「一般」也列进来。")

        # 导航栏先 pack 到底部：后 pack 的话父框架高度不够时会被表格挤没
        nav = tk.Frame(parent, bg="#fafafa")
        nav.pack(side=tk.BOTTOM, fill=tk.X, padx=6, pady=5)
        ttk.Button(nav, text="‹ 上一条", width=8, style="GV.TButton",
                   command=lambda: self._step(-1)).pack(side=tk.LEFT)
        ttk.Button(nav, text="下一条 ›", width=8, style="GV.TButton",
                   command=lambda: self._step(1)).pack(side=tk.LEFT, padx=(4, 0))
        b = ttk.Button(nav, text="在波形页查看", style="Accent.TButton",
                       command=self._jump_cur)
        b.pack(side=tk.RIGHT)
        ToolTip(b, "跳到「波形」页看这一块的原始波形（双击表格行也可以）。")
        bx = ttk.Button(nav, text="导出 CSV", width=8, style="GV.TButton",
                        command=self._export_csv)
        bx.pack(side=tk.RIGHT, padx=(0, 4))
        ToolTip(bx, "导出逐块指标：类别、通道、拐角、单调比、峰值、各区间阈值计数。")

        box = tk.Frame(parent, bg="#fafafa")
        box.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=6)
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        cols = ("n", "pt", "sm", "cls", "chan", "ang", "peak")
        heads = ("#", "测点", "次", "类别", "通道", "拐角°", "峰值")
        widths = (38, 40, 26, 54, 96, 46, 54)
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=6)
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=26, anchor="center",
                             stretch=(c == "chan"))
        # 类别底色（与参考脚本的 QBrush 一致），选中的行用金色标出来
        self.tree.tag_configure("c_good", background=CLASS_COLORS[CLASS_GOOD])
        self.tree.tag_configure("c_mid", background=CLASS_COLORS[CLASS_MID])
        self.tree.tag_configure("c_mis", background=CLASS_COLORS[CLASS_MISFIRE])
        self.tree.tag_configure("c_bad", background=CLASS_COLORS[CLASS_BAD])
        self.tree.tag_configure("sel", background="#ffe9a8")
        sbv = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sbh = ttk.Scrollbar(box, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sbv.set, xscrollcommand=sbh.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._on_row_pick)
        self.tree.bind("<Double-1>", lambda ev: self._jump_cur())
        # ↑↓ 逐条走，右边曲线跟着换（接管默认绑定，顺便滚动到可见）
        self.tree.bind("<Up>", lambda e: self._key_step(-1))
        self.tree.bind("<Down>", lambda e: self._key_step(1))
        self.tree.bind("<Prior>", lambda e: self._key_step(-10))
        self.tree.bind("<Next>", lambda e: self._key_step(10))

    # ======================================================================
    # 判据曲线下拉 / 表达式
    # ======================================================================

    def _rebuild_choices(self, log):
        """按本文件实际有的通道过滤预设公式，重建下拉列表。"""
        avail = [c for c in (getattr(log, "imu_channels", None) or [])
                 if c in IMU_CHANNELS] if log is not None else []
        availset = set(avail)
        prev_avail_empty = not self._choices_avail

        def ok_expr(expr):
            need = {CANON_TO_SHORT[a] for a in expr_axes(expr)}
            return bool(need) and need <= availset

        items = []
        for label, expr in PRESET_FORMULAS:
            if expr == ENVELOPE_EXPR:
                if {"accel_x", "accel_y", "accel_z"} <= availset:
                    items.append((label, expr))
            elif ok_expr(expr):
                items.append((label, expr))
        covered = set()
        for _lbl, expr in items:
            ax = expr_axes(expr)
            if len(ax) == 1:
                covered |= {CANON_TO_SHORT[a] for a in ax}
        synth = []
        for short in [c for c in ("az", "ay", "ax", "gz", "gy", "gx")
                      if c in availset and c not in covered]:
            tag = " (默认)" if (not items and not synth) else ""
            synth.append(("%s 平方%s" % (short, tag),
                          "(%s - halfmean(%s))^2" % (short, short)))
            synth.append(("%s 差分平方 sma2" % short,
                          "sma(diff(%s)^2, 2)" % short))
            synth.append(("%s 差分平方 sma3" % short,
                          "sma(diff(%s)^2, 3)" % short))
        # 参考脚本的预设优先（az 在时默认就是 accel_z 平方）；缺失通道的补充公式排后面；
        # 一个参考预设都用不上时才让补充公式排第一（如只有 ay 的逐帧加速度 CSV）。
        items = (synth + items) if not items else (items + synth)
        chains = []
        for label, chain in FALLBACK_PRESETS.items():
            if all(ok_expr(expr) for _n, expr in chain):
                chains.append((label, chain))

        self._preset_expr = {lbl: expr for lbl, expr in items}
        self._chain_map = {lbl: chain for lbl, chain in chains}
        if availset:
            labels = ([CALC_SYNC_LABEL]
                      + [lbl for lbl, _e in items]
                      + [lbl for lbl, _c in chains]
                      + [CUSTOM_CHAIN_LABEL, CUSTOM_LABEL])
        else:
            labels = [CUSTOM_LABEL]
        self.curve_cb.configure(values=labels)

        prev = self.curve_var.get()
        need_default = (not labels or prev not in labels
                        or prev_avail_empty or not self._choice_ready)
        if need_default:
            pick = labels[0]
            self.curve_var.set(pick)
            self._set_expr_for_label(pick)
        self._choices_avail = availset
        self._choice_ready = True

    def _label_text(self, label):
        """该下拉项对应的表达式文本；「自定义 / 自定义链」返回 None（以框里为准）。"""
        if label == CALC_SYNC_LABEL:
            if self._calc_spec is None:
                self._calc_spec = _calc_formula_spec(self.viewer)
            return self._calc_spec.expr or ""
        if label in self._preset_expr:
            return self._preset_expr[label]
        if label in self._chain_map:
            return "; ".join(e for _n, e in self._chain_map[label])
        return None

    def _set_expr_for_label(self, label):
        """下拉换项时把表达式框刷成该项的公式（计算页模式就显示计算页当前公式）。"""
        if label == CALC_SYNC_LABEL:
            self._calc_spec = _calc_formula_spec(self.viewer)
            self.expr_var.set(self._calc_spec.expr or "")
            return
        txt = self._label_text(label)
        if txt is not None:
            self.expr_var.set(txt)

    def _on_curve_selected(self, _ev=None):
        label = self.curve_var.get()
        self._set_expr_for_label(label)
        self.scan(force=True)

    def _on_expr_edited(self, _ev=None):
        """手改表达式：与当前下拉项的公式不同了才切到「自定义」。

        只是点进框里按方向键 / 没改动文字时不切走；回退链模式保留标签，
        点「应用」才生效。
        """
        label = self.curve_var.get()
        exp = self._label_text(label)
        if exp is None:
            return
        if self.expr_var.get().strip() == (exp or "").strip():
            return
        try:
            self.curve_var.set(CUSTOM_LABEL)
        except tk.TclError:
            pass

    def _apply_expr(self):
        label = self.curve_var.get()
        if label == CALC_SYNC_LABEL:
            spec = _calc_formula_spec(self.viewer)
            cur = self.expr_var.get().strip()
            if not spec.error and cur == (spec.expr or "").strip():
                self._calc_spec = spec
                self.scan(force=True)      # 只是重新读一遍计算页公式
                return
            self.curve_var.set(CUSTOM_LABEL)   # 框里被改成别的了 → 按自定义算
            self.scan(force=True)
            return
        if label in self._chain_map:
            self.curve_var.set(CUSTOM_CHAIN_LABEL)
        elif label not in (CUSTOM_LABEL, CUSTOM_CHAIN_LABEL):
            self.curve_var.set(CUSTOM_LABEL)
        self.scan(force=True)

    def _active_chain(self):
        """当前判据曲线 / 回退链：[(通道名, 表达式), …]。"""
        label = self.curve_var.get()
        if label == CALC_SYNC_LABEL:
            spec = self._calc_spec or _calc_formula_spec(self.viewer)
            return [(CALC_CHANNEL_NAME, spec.expr or spec.error or "")]
        if label in self._chain_map:
            return [tuple(x) for x in self._chain_map[label]]
        if label == CUSTOM_CHAIN_LABEL:
            parts = [p.strip() for p in self.expr_var.get().split(";") if p.strip()]
            if not parts:
                return [("自定义", self.expr_var.get().strip())]
            return [("第%d路" % (i + 1), p) for i, p in enumerate(parts)]
        if label in self._preset_expr:
            return [(_short_name(label), self._preset_expr[label])]
        return [("自定义", self.expr_var.get().strip())]

    # ======================================================================
    # 参数
    # ======================================================================

    def _tail(self):
        try:
            t = int(float(self.tail_var.get()))
        except (TypeError, ValueError, tk.TclError):
            t = 64
        return max(8, min(t, 100000))

    def _judge_cfg(self):
        def _f(var, dflt, lo=None, hi=None):
            try:
                v = float(var.get())
            except (TypeError, ValueError, tk.TclError):
                v = dflt
            if not np.isfinite(v):
                v = dflt
            if lo is not None:
                v = max(lo, v)
            if hi is not None:
                v = min(hi, v)
            return v
        return JudgeConfig(
            good_angle=_f(self.good_var, 75.0, 0.0, 180.0),
            bad_angle=_f(self.badang_var, 60.0, 0.0, 180.0),
            mono_min=_f(self.mono_var, 0.90, 0.0, 1.0),
            threshold20=_f(self.thr20_var, 20000.0, 0.0),
            threshold30=_f(self.thr30_var, 30000.0, 0.0),
            count20_min=int(_f(self.cnt20_var, 5, 0)),
            count30_min=int(_f(self.cnt30_var, 2, 0)),
            region_mis=self._region_map.get(self.region_mis_var.get(), REGION_ALL),
            region_bad=self._region_map.get(self.region_bad_var.get(), REGION_KNEE),
            tail_window=int(_f(self.tailwin_var, 8, 1)),
        )

    def _on_scan_param(self, _ev=None):
        """尾段点数变了：要重读曲线（合并短时间内的连点）。"""
        self._schedule_scan()

    def _on_judge_param(self, _ev=None):
        """判据参数变了：不用重读数据，只对缓存的曲线重新分类。"""
        self._schedule_reanalyze()

    def _on_lock_toggle(self):
        self._schedule_reanalyze()

    def _schedule_scan(self):
        if self._job_scan is not None:
            try:
                self.after_cancel(self._job_scan)
            except Exception:          # noqa: BLE001
                pass
        self._job_scan = self.after(180, self._scan_now)

    def _scan_now(self):
        self._job_scan = None
        self.scan(force=False)

    def _schedule_reanalyze(self):
        if self._job_re is not None:
            try:
                self.after_cancel(self._job_re)
            except Exception:          # noqa: BLE001
                pass
        self._job_re = self.after(120, self._reanalyze_now)

    def _reanalyze_now(self):
        self._job_re = None
        if self._routes:
            self._reanalyze()

    # ======================================================================
    # 扫描 / 计算
    # ======================================================================

    def _log(self):
        log = getattr(self.viewer, "log", None)
        if log is None or not getattr(log, "blocks", None):
            return None
        if not (getattr(log, "imu_channels", None) or []):
            return None
        fmt = getattr(log, "fmt", "") or ""
        if fmt and fmt not in ("probe", "presbuf", "imu_csv", "yraw_csv", "merge", "grid"):
            return None
        return log

    def _calc_mode(self):
        return self.curve_var.get() == CALC_SYNC_LABEL

    def on_show(self):
        """切到本页 / 换文件时调用。"""
        log = self._log()
        path = getattr(getattr(self.viewer, "log", None), "path", "") or ""
        calc_changed = False
        if self._calc_mode() and log is not None:
            # 「计算页公式 (同步)」：计算页刚改过公式 / 自动频点陷波，回来就重扫
            spec = _calc_formula_spec(self.viewer)
            calc_changed = (self._calc_spec is None
                            or spec.key() != self._calc_spec.key())
        if (log is not self._log_obj or path != self._path
                or not self._routes or calc_changed):
            self.scan(force=True)
        else:
            self._refresh_calc_text()
        try:
            self.tree.focus_set()       # 进页面就能直接按 ↑↓ 逐条看
        except tk.TclError:
            pass

    def _refresh_calc_text(self):
        """「计算页公式」模式下把表达式框刷成计算页当前公式（只显示，不重扫）。"""
        if not self._calc_mode():
            return
        spec = _calc_formula_spec(self.viewer)
        self._calc_spec = spec
        txt = spec.expr or ""
        if self.expr_var.get() != txt:
            self.expr_var.set(txt)

    def scan(self, force=False):
        if self._job_scan is not None:
            try:
                self.after_cancel(self._job_scan)
            except Exception:          # noqa: BLE001
                pass
            self._job_scan = None
        log = self._log()
        path = getattr(getattr(self.viewer, "log", None), "path", "") or ""
        if log is not self._log_obj:
            # 换文件（或从无到有）：按新文件的通道重建下拉，清掉上一份的选择
            self._rebuild_choices(log)
            self._sel_idx = None
            self._sig = None
            self._routes = []
            self.results = []
        self._log_obj = log
        self._path = path
        if log is None:
            self._calc_spec = None
            self._clear_no_log()
            return
        calc_mode = self._calc_mode()
        tail = self._tail()
        if calc_mode:
            # 默认口径：直接拿「计算」页的当前公式算判据曲线（与统计页同一公式）
            spec = _calc_formula_spec(self.viewer)
            self._calc_spec = spec
            if self.expr_var.get().strip() != (spec.expr or "").strip():
                self.expr_var.set(spec.expr or "")
            chain = [(CALC_CHANNEL_NAME, spec.expr or "")]
            sig = (path, CALC_SYNC_LABEL, spec.key(), tail)
        else:
            self._calc_spec = None
            chain = self._active_chain()
            sig = (path, tuple(chain), tail)
        if not force and sig == self._sig and self._routes:
            return
        self._sig = sig
        self.status_var.set("扫描中 %d 块…" % log.n_blocks)
        try:
            self.update_idletasks()
        except tk.TclError:
            pass
        t0 = time.time()
        try:
            if calc_mode:
                self._routes = evaluate_blocks_calc(log, spec, tail)
            else:
                self._routes = evaluate_blocks(log, chain, tail)
        except Exception as exc:        # noqa: BLE001 - 不让一次扫描把页面炸掉
            self._routes = []
            self.results = []
            self._sig = None
            self._clear_no_log(msg="扫描失败：%s" % exc)
            return
        self._scan_ms = int((time.time() - t0) * 1000)
        if self._sel_idx is not None and self._sel_idx >= log.n_blocks:
            self._sel_idx = None
        self.status_var.set("%d 块 · %.2fs" % (log.n_blocks, time.time() - t0))
        self._reanalyze()

    def _clear_no_log(self, msg=None):
        if msg is None:
            root = getattr(self.viewer, "log", None)
            if root is None:
                msg = "未打开日志"
            elif not getattr(root, "blocks", None):
                msg = "这份日志没有采集块"
            elif not (getattr(root, "imu_channels", None) or []):
                msg = "这份日志里没有 IMU 通道数据，无法做波形评价"
            else:
                msg = ("筛选页（波形评价）需要 probe / presbuf / IMU 实时采集 CSV /\n"
                       "逐帧加速度 CSV 日志")
        self._empty_msg = msg
        self._routes = []
        self.results = []
        self._used = {}
        self._rows = []
        self._bad_rows = [None]
        self._bad_vals = []
        self._in_tree_ops = True
        try:
            self.tree.delete(*self.tree.get_children())
            self.bad_list_cb.configure(values=())
            self.bad_list_var.set("")
            self._cnt_lbl.configure(text="")
        except tk.TclError:
            pass
        finally:
            self._in_tree_ops = False
        try:
            self.sum_var.set("")
            self.status_var.set("")
        except tk.TclError:
            pass
        self._draw()

    def _reanalyze(self):
        """按当前判据参数对缓存的曲线重新分类（很快，不用重读数据）。"""
        if not self._routes:
            return
        cfg = self._judge_cfg()
        results, used = classify_blocks(self._routes, cfg, bool(self.lock_var.get()))
        self.results = results
        self._used = used
        n = len(results)
        if n and (self._sel_idx is None or not (0 <= self._sel_idx < n)):
            self._sel_idx = 0
        elif not n:
            self._sel_idx = None
        self._update_summary()
        self._fill_tree()
        self._rebuild_bad()
        self._draw()

    def _meta(self, i):
        log = getattr(self.viewer, "log", None)
        try:
            return log.block_meta(i)
        except Exception:               # noqa: BLE001
            return {}

    # ======================================================================
    # 表格
    # ======================================================================

    @staticmethod
    def _tag_of(label):
        return {CLASS_GOOD: "c_good", CLASS_MID: "c_mid",
                CLASS_MISFIRE: "c_mis", CLASS_BAD: "c_bad"}.get(label, "c_mid")

    def _fill_tree(self):
        res = self.results
        self._rows = []
        self._in_tree_ops = True
        try:
            self.tree.delete(*self.tree.get_children())
            if not res:
                self._cnt_lbl.configure(text="")
                return
            rows = list(range(len(res)))
            clipped = len(rows) > self._VIEW_MAX
            if clipped:
                rows = rows[:self._VIEW_MAX]
            self._rows = rows
            for i in rows:
                r = res[i]
                b = self._meta(i)
                m = r.metrics
                ang = ("%.1f" % m.angle) if (m is not None and m.ok) else "—"
                pk = ("%.0f" % m.peak) if (m is not None and m.ok) else "—"
                tags = [self._tag_of(r.label)]
                if i == self._sel_idx:
                    tags.append("sel")
                self.tree.insert("", "end", iid=str(i), tags=tuple(tags), values=(
                    str(i + 1), str(b.get("point", "")), str(b.get("sample", "")),
                    r.label, _short_name(r.channel), ang, pk))
            self._cnt_lbl.configure(
                text="%d 条 / 共 %d%s" % (len(rows), len(res), "（截断）" if clipped else ""))
            if self._sel_idx is not None and self.tree.exists(str(self._sel_idx)):
                self.tree.selection_set(str(self._sel_idx))
                self.tree.see(str(self._sel_idx))
        finally:
            self._in_tree_ops = False

    def _set_sel(self, idx, see=True, draw=True):
        if idx is None or not (0 <= idx < len(self.results)):
            return
        old = self._sel_idx
        if old == idx:
            self._sync_bad_var(idx)
            if draw:
                self._draw()
            return
        self._sel_idx = idx
        self._in_tree_ops = True
        try:
            for j, on in ((old, False), (idx, True)):
                if j is None or not (0 <= j < len(self.results)):
                    continue
                iid = str(j)
                if not self.tree.exists(iid):
                    continue
                tags = [self._tag_of(self.results[j].label)]
                if on:
                    tags.append("sel")
                self.tree.item(iid, tags=tuple(tags))
            if self.tree.exists(str(idx)):
                self.tree.selection_set(str(idx))
                if see:
                    self.tree.see(str(idx))
        finally:
            self._in_tree_ops = False
        self._sync_bad_var(idx)
        if draw:
            self._draw()

    def _on_row_pick(self, _ev=None):
        if self._in_tree_ops:
            return
        sel = self.tree.selection()
        if not sel:
            return
        try:
            idx = int(sel[0])
        except ValueError:
            return
        try:
            self.tree.focus_set()       # 点完一行就能直接用 ↑↓
        except tk.TclError:
            pass
        self._set_sel(idx, see=False)
        if self.jump_var.get():
            self._jump_cur()

    def _step(self, d):
        """在当前表格里前后走，d 可以是 ±1 或 ±10。"""
        lst = self._rows
        if not lst:
            return
        cur = self._sel_idx
        if cur in lst:
            k = lst.index(cur) + d
        else:
            k = 0 if d > 0 else len(lst) - 1
        k = max(0, min(len(lst) - 1, k))
        self._set_sel(lst[k], see=True)
        if self.jump_var.get():
            self._jump_cur()

    def _key_step(self, d):
        """↑↓ / PgUp PgDn：接管 Treeview 默认绑定，走完不让它再动一次。"""
        self._step(d)
        return "break"

    def _jump_cur(self):
        if self._sel_idx is None or not (0 <= self._sel_idx < len(self.results)):
            return
        self.viewer._goto_block(int(self._sel_idx))
        try:
            self.viewer.nb.select(self.viewer.page_wave)
        except tk.TclError:
            pass

    # ======================================================================
    # 统计摘要 / 不良快查
    # ======================================================================

    def _update_summary(self):
        res = self.results
        n = len(res)
        if not n:
            self.sum_var.set("")
            return
        lines = []
        for label in CLASS_ORDER:
            sub = [r for r in res if r.label == label]
            vals = [r.metrics for r in sub if r.metrics is not None and r.metrics.ok]
            pct = 100.0 * len(sub) / n
            if vals:
                ma = float(np.median([m.angle for m in vals]))
                mp = float(np.median([m.peak for m in vals]))
                lines.append("%s %4d (%4.1f%%)  拐角中位 %5.1f°  峰值中位 %s"
                             % (label, len(sub), pct, ma, format(mp, ",.0f")))
            else:
                lines.append("%s %4d (%4.1f%%)  —" % (label, len(sub), pct))
        # 判据曲线来源：默认是「计算页公式（同步）」，与统计页同一条公式
        head = []
        if self._calc_mode():
            spec = self._calc_spec
            src = "判据来源: 计算页公式 (同步)"
            if spec is not None and spec.by_block:
                src += " · 自动频点按块"
            elif spec is not None and spec.by_point:
                src += " · 自动频点按测点"
            head.append(src)
        errs = [r.error for r in res if r.error]
        if errs:
            head.insert(0, "⚠ %d 块算不出判据曲线: %s" % (len(errs), errs[0][:44]))
        chain = self._active_chain()
        if len(chain) > 1 and self._used:
            used_txt = "，".join("%s ×%d (%.0f%%)" % (k, v, 100.0 * v / n)
                                 for k, v in sorted(self._used.items(),
                                                    key=lambda kv: -kv[1]))
            lines.append("回退选用: " + used_txt)
        self.sum_var.set("\n".join(head + lines))

    def _rebuild_bad(self):
        want = {CLASS_MISFIRE, CLASS_BAD}
        if self.inc_mid_var.get():
            want.add(CLASS_MID)
        vals = []
        idxs = []
        for i, r in enumerate(self.results):
            if r.label not in want:
                continue
            b = self._meta(i)
            m = r.metrics
            ang = ("%.1f°" % m.angle) if (m is not None and m.ok) else "无"
            vals.append("%s #%d 测点%s 次%s 拐角 %s [%s]" % (
                r.label, i + 1, b.get("point", ""), b.get("sample", ""),
                ang, _short_name(r.channel)))
            idxs.append(i)
        if not vals:
            vals = ["（没有符合条件的块）"]
            idxs = [None]
        self._bad_vals = vals
        self._bad_rows = idxs
        self._in_bad = True
        try:
            self.bad_list_cb.configure(values=vals)
            if self.bad_list_var.get() not in vals:
                self.bad_list_var.set(vals[0])
        except tk.TclError:
            pass
        finally:
            self._in_bad = False
        self._sync_bad_var(self._sel_idx)

    def _sync_bad_var(self, idx):
        rows = self._bad_rows
        if not rows or idx is None or idx not in rows:
            return
        k = rows.index(idx)
        if 0 <= k < len(self._bad_vals):
            self._in_bad = True
            try:
                self.bad_list_var.set(self._bad_vals[k])
            except tk.TclError:
                pass
            finally:
                self._in_bad = False

    def _on_bad_selected(self, _ev=None):
        if self._in_bad:
            return
        txt = self.bad_list_var.get()
        if txt not in self._bad_vals:
            return
        k = self._bad_vals.index(txt)
        tgt = self._bad_rows[k]
        if tgt is not None:
            self._set_sel(tgt, see=True)
            try:
                self.tree.focus_set()
            except tk.TclError:
                pass

    def _step_bad(self, d):
        rows = [x for x in self._bad_rows if x is not None]
        if not rows:
            return
        cur = self._sel_idx
        if cur in rows:
            k = (rows.index(cur) + d) % len(rows)
        else:
            k = 0 if d > 0 else len(rows) - 1
        self._set_sel(rows[k], see=True)
        if self.jump_var.get():
            self._jump_cur()

    # ======================================================================
    # 画图
    # ======================================================================

    def _plot_fit(self, ax, m, n):
        """把拐点前后两条拟合直线画回数据坐标，拐角能目视复核。"""
        if n < 2 or m.span <= 0:
            return

        def to_data(index, slope, icept):
            xn = index / float(n - 1)
            return m.baseline + (slope * xn + icept) * m.span

        ks, ke = m.seg_in
        ax.plot([ks, ke], [to_data(ks, *m.fit_in), to_data(ke, *m.fit_in)],
                color="#8e44ad", lw=1.6, alpha=0.9, label="拐点前拟合")
        ks2, ke2 = m.seg_out
        if ke2 - ks2 >= 2:
            ax.plot([ks2, ke2], [to_data(ks2, *m.fit_out), to_data(ke2, *m.fit_out)],
                    color="#c0392b", lw=1.6, alpha=0.9, label="拐点后拟合")

    def _draw(self):
        self._layout()
        for ax in (self.ax_curve, self.ax_hist, self.ax_scatter):
            ax.clear()
            ax.set_visible(True)
        self.ax_scatter.set_visible(self._scatter_on)
        res = self.results
        if not res:
            for ax in (self.ax_curve, self.ax_hist, self.ax_scatter):
                ax.set_xticks([])
                ax.set_yticks([])
            self.ax_hist.set_visible(False)
            self.ax_scatter.set_visible(False)
            self.ax_curve.text(0.5, 0.5, self._empty_msg, ha="center", va="center",
                               transform=self.ax_curve.transAxes, fontsize=9,
                               color="#666666", linespacing=1.6)
            self.canvas.draw_idle()
            return
        i = self._sel_idx
        if i is None or not (0 <= i < len(res)):
            i = 0
            self._sel_idx = 0
        r = res[i]
        cfg = self._judge_cfg()
        ax = self.ax_curve
        if r.error or r.curve.size == 0:
            ax.text(0.5, 0.5, "判据曲线计算失败：\n" + (r.error or "没有曲线"),
                    ha="center", va="center", transform=ax.transAxes,
                    fontsize=8.5, color="#b03030")
            ax.set_xticks([])
            ax.set_yticks([])
        else:
            curve = r.curve
            m = r.metrics
            n = curve.size
            color = _PLOT_COLORS.get(r.label, "#333333")
            xs = np.arange(n)
            if n <= 256:
                ax.plot(xs, curve, color=color, lw=1.3, marker="o", ms=2.4,
                        mew=0.4, label="判据曲线")
            else:
                ax.plot(xs, curve, color=color, lw=1.2, label="判据曲线")
            if m is not None and m.ok:
                self._plot_fit(ax, m, n)
                ax.plot([m.knee], [curve[m.knee]], marker="s", ms=7, mfc="none",
                        mec="#555555", mew=1.2)
                ax.plot([m.peak_idx], [curve[m.peak_idx]], marker="v", ms=8,
                        color="#c0392b")
                ax.annotate("拐角 %.1f°" % m.angle,
                            xy=(m.knee, curve[m.knee]), xytext=(-14, 22),
                            textcoords="offset points", fontsize=9,
                            color="#c0392b",
                            arrowprops=dict(arrowstyle="->", color="#c0392b",
                                            lw=1.0))
                ax.text(0.015, 0.76,
                        "拐角=%.1f°  单调比=%.2f  峰值=%.0f\n"
                        "拐点到末尾 >%g:%d  >%g:%d\n"
                        "全波形 >%g:%d  >%g:%d"
                        % (m.angle, m.mono, m.peak,
                           cfg.threshold20, m.count(REGION_KNEE, 1),
                           cfg.threshold30, m.count(REGION_KNEE, 2),
                           cfg.threshold20, m.count(REGION_ALL, 1),
                           cfg.threshold30, m.count(REGION_ALL, 2)),
                        transform=ax.transAxes, ha="left", va="top",
                        fontsize=7.5,
                        bbox=dict(boxstyle="round", fc="white", ec="#cccccc",
                                  alpha=0.9))
            elif m is not None and m.note:
                ax.text(0.015, 0.76, m.note, transform=ax.transAxes, ha="left",
                        va="top", fontsize=8, color="#b03030",
                        bbox=dict(boxstyle="round", fc="white", ec="#cccccc",
                                  alpha=0.9))
            b = self._meta(i)
            title = "判据曲线 · 第 %d 块 · 测点 %s 第 %s 次 · 类别 = %s" % (
                i + 1, b.get("point", ""), b.get("sample", ""), r.label)
            if self._cv_w is not None and self._cv_w < 560:
                title = "第 %d 块 · 测点 %s · %s" % (i + 1, b.get("point", ""), r.label)
            ax.set_title(title, fontsize=9, fontweight="bold",
                         color=CLASS_TEXT_COLORS.get(r.label, "#333333"))
            ax.set_xlabel("采样点", fontsize=8, labelpad=1)
            ax.set_ylabel("判据曲线", fontsize=8, labelpad=1)
            ax.grid(True, alpha=0.3)
            ax.tick_params(labelsize=7.5)
            h, _l = ax.get_legend_handles_labels()
            if h:
                ax.legend(loc="upper left", fontsize=7, framealpha=0.85)
        self._draw_stats(cfg)
        self.canvas.draw_idle()

    def _draw_stats(self, cfg):
        """拐角分布直方图 + 各块拐角散点（类别着色，阈值线）。"""
        ok = [r for r in self.results
              if r.metrics is not None and r.metrics.ok]
        total = len(self.results)
        axh = self.ax_hist
        axs = self.ax_scatter
        show_scatter = bool(ok) and self._scatter_on
        axs.set_visible(show_scatter)
        if not ok:
            axh.set_visible(True)
            axh.text(0.5, 0.5, "没有可评价的曲线", ha="center", va="center",
                     transform=axh.transAxes, fontsize=8, color="#777777")
            axh.set_xticks([])
            axh.set_yticks([])
            return
        bins = np.arange(0, 185, 5)
        for label in CLASS_ORDER:
            sub = [r for r in ok if r.label == label]
            if not sub:
                continue
            angs = [r.metrics.angle for r in sub]
            pct = 100.0 * len(angs) / max(total, 1)
            axh.hist(angs, bins=bins, color=_HIST_COLORS[label], alpha=0.75,
                     label="%s %d (%.1f%%)" % (label, len(angs), pct))
            if show_scatter:
                axs.scatter([r.index + 1 for r in sub], angs, s=10,
                            color=_DOT_COLORS[label], edgecolors="none",
                            label=label)
        axh.axvline(cfg.bad_angle, color="#d0453f", ls="--", lw=1.0)
        axh.axvline(cfg.good_angle, color="#2e9e4f", ls="--", lw=1.0)
        axh.set_xlim(0, 180)
        axh.set_xlabel("拐角 (°)", fontsize=7.5, labelpad=1)
        axh.set_ylabel("个数", fontsize=7.5, labelpad=1)
        axh.grid(True, alpha=0.3)
        axh.tick_params(labelsize=7)
        h, _l = axh.get_legend_handles_labels()
        if h:
            axh.legend(loc="upper left", fontsize=6.5, framealpha=0.85)
        if show_scatter:
            axs.axhline(cfg.bad_angle, color="#d0453f", ls="--", lw=1.0)
            axs.axhline(cfg.good_angle, color="#2e9e4f", ls="--", lw=1.0)
            axs.set_xlim(0, max(2, total + 1))
            axs.set_ylim(-5, 185)
            axs.set_xlabel("采集点序号（块）", fontsize=7.5, labelpad=1)
            axs.set_ylabel("拐角 (°)", fontsize=7.5, labelpad=1)
            axs.grid(True, alpha=0.3)
            axs.tick_params(labelsize=7)

    # ======================================================================
    # 导出
    # ======================================================================

    def report_data(self):
        """导出 HTML 报告用：判据来源 / 参数 / 分类统计 / 逐块结果 / 图。

        数据就是筛选页当前这份结果（和界面逐块表完全一致，不另算一套）。
        还没扫过（例如刚打开文件直接导出）就先强制扫一遍；「计算页公式」
        模式下如果计算页刚改过公式，也先按最新公式重扫再导出。
        """
        log = self._log()
        if log is None:
            return None
        if self._calc_mode():
            spec_now = _calc_formula_spec(self.viewer)
            if (not self._routes or self._calc_spec is None
                    or spec_now.key() != self._calc_spec.key()):
                try:
                    self.scan(force=True)
                except Exception:          # noqa: BLE001
                    pass
        elif not self._routes:
            try:
                self.scan(force=True)
            except Exception:              # noqa: BLE001
                pass
        n = len(self.results)
        if not n:
            return dict(n=0, note=self._empty_msg or "没有评价结果")

        cfg = self._judge_cfg()
        label = self.curve_var.get()
        calc_mode = label == CALC_SYNC_LABEL
        spec = self._calc_spec if calc_mode else None
        auto_note = ""
        if calc_mode:
            src = "计算页公式（自动同步；和统计页同一条公式）"
            formula = (spec.expr if spec is not None else "") or self.expr_var.get()
            if spec is not None and (spec.by_block or spec.by_point):
                auto_note = spec.describe()
        elif label in self._chain_map:
            src = "逐点回退链（预设）"
            formula = " ; ".join(e for _n, e in self._chain_map[label])
        elif label == CUSTOM_CHAIN_LABEL:
            src = "逐点回退链（自定义）"
            formula = self.expr_var.get()
        elif label in self._preset_expr:
            src = "参考脚本预设公式（Cs1237ImuDataShow_V3.py）"
            formula = self._preset_expr[label]
        else:
            src = "自定义表达式"
            formula = self.expr_var.get()

        classes = []
        for cl in CLASS_ORDER:
            sub = [r for r in self.results if r.label == cl]
            vals = [r.metrics for r in sub
                    if r.metrics is not None and r.metrics.ok and not r.error]
            item = dict(label=cl, n=len(sub), pct=100.0 * len(sub) / n)
            if vals:
                item["angle"] = float(np.median([m.angle for m in vals]))
                item["peak"] = float(np.median([m.peak for m in vals]))
            classes.append(item)

        rows = []
        bad = []
        for i, r in enumerate(self.results):
            b = self._meta(i)
            m = r.metrics
            ok = m is not None and m.ok and not r.error
            note = ""
            if not ok:
                note = r.error or (m.note if m is not None else "") or "—"
            rows.append([
                i + 1, b.get("point", ""), b.get("sample", ""), r.label,
                _short_name(r.channel), r.expr,
                ("%.1f" % m.angle) if ok else "—",
                ("%.3f" % m.mono) if ok else "—",
                ("%.0f" % m.peak) if ok else "—",
                note,
            ])
            if r.label in (CLASS_MISFIRE, CLASS_BAD):
                bad.append([
                    r.label, i + 1, b.get("point", ""), b.get("sample", ""),
                    ("%.1f°" % m.angle) if ok else "—",
                    _short_name(r.channel),
                ])
        used = [[k, v, "%.1f%%" % (100.0 * v / n)]
                for k, v in sorted(self._used.items(), key=lambda kv: -kv[1])]
        params = [
            ["尾段点数（每块取末尾 N 点当判据曲线）", str(self._tail())],
            ["良好拐角 ≥", "%g°" % cfg.good_angle],
            ["差拐角 <", "%g°" % cfg.bad_angle],
            ["单调比 ≥", "%g" % cfg.mono_min],
            ["阈值一", "%g（超过个数 > %d，区间：%s）" % (
                cfg.threshold20, cfg.count20_min, self.region_mis_var.get())],
            ["阈值二", "%g（超过个数 < %d，区间：%s）" % (
                cfg.threshold30, cfg.count30_min, self.region_bad_var.get())],
            ["末尾 N 点（区间用）", str(cfg.tail_window)],
            ["回退时不救误触发", "是" if self.lock_var.get() else "否"],
        ]
        if calc_mode and spec is not None:
            rng = []
            if spec.trim:
                rng.append("起始点 %d" % spec.trim)
            if spec.cut:
                rng.append("截断点 %d" % spec.cut)
            if spec.metric_win:
                rng.append("指标也只算这段")
            if rng:
                params.append(["计算页数据范围", " / ".join(rng)])
        sel = self._sel_idx
        if sel is None or not (0 <= sel < n):
            sel = 0
        n_err = sum(1 for r in self.results if r.error)
        return dict(n=n, log_blocks=int(getattr(log, "n_blocks", 0) or 0),
                    src=src, formula=formula, auto_note=auto_note,
                    calc_mode=calc_mode, classes=classes, rows=rows,
                    bad=bad, used=used, params=params, n_err=n_err,
                    selected=sel + 1, fig=self.fig)

    def _export_csv(self):
        if not self.results:
            messagebox.showinfo("导出 CSV", "当前没有可导出的评价结果。")
            return
        path = filedialog.asksaveasfilename(
            title="导出逐块判据指标 CSV", defaultextension=".csv",
            initialfile="wave_judge_metrics.csv",
            filetypes=[("CSV", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        cfg = self._judge_cfg()
        hdr = [
            "#", "测点", "第几次", "X", "Y", "类别", "通道", "表达式",
            "拐角°", "单调比", "峰值",
            "全波形>%g" % cfg.threshold20, "全波形>%g" % cfg.threshold30,
            "拐点到末尾>%g" % cfg.threshold20, "拐点到末尾>%g" % cfg.threshold30,
            "末尾%d点>%g" % (cfg.tail_window, cfg.threshold20),
            "末尾%d点>%g" % (cfg.tail_window, cfg.threshold30),
            "说明",
        ]
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(hdr)
                for i, r in enumerate(self.results):
                    b = self._meta(i)
                    m = r.metrics
                    base_row = [i + 1, b.get("point", ""), b.get("sample", ""),
                                b.get("x", ""), b.get("y", ""), r.label,
                                _short_name(r.channel), r.expr]
                    if r.error or m is None or not m.ok:
                        w.writerow(base_row + ["", "", ""] + [""] * 6
                                   + [r.error or (m.note if m is not None else "")])
                    else:
                        w.writerow(base_row + [
                            "%.3f" % m.angle, "%.4f" % m.mono, "%.1f" % m.peak,
                            m.count(REGION_ALL, 1), m.count(REGION_ALL, 2),
                            m.count(REGION_KNEE, 1), m.count(REGION_KNEE, 2),
                            m.count(REGION_TAIL, 1), m.count(REGION_TAIL, 2), ""])
        except OSError as exc:
            messagebox.showerror("导出 CSV", "导出失败：%s" % exc)
            return
        messagebox.showinfo("导出 CSV", "已导出 %d 行：\n%s" % (len(self.results), path))
