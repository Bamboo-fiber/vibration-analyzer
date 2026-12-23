# -*- coding: utf-8 -*-
"""统计页：SNR 热点图、成功率、SG 复核、频率聚类、报告导出。

由主窗口 AnalyzerWindow 按页拆出的 Mixin，
方法体未改动；主窗口多继承这几个 Mixin 拼回原来的类。
"""

import csv
import os
import queue
import re
import threading
import time
import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import BAR_BG, IMU_CHANNELS, IMU_COL0, IMU_TITLES, UI_FONT
from analyzer.dsp.basic import _ac_rms
from analyzer.dsp.bst import _bst_xy
from analyzer.dsp.filters import _make_filters, filter_chain
from analyzer.dsp.linecancel import SCAN_MERGE_HZ, _fit_window, auto_lines
from analyzer.dsp.metrics import (
    METRIC_DEFAULTS, RATIO_HEAD, RATIO_K_MAX, RATIO_K_MIN, RATIO_WIN,
    formula_metrics, ratio_metrics,
)
from analyzer.dsp.spectrum import _estimate_fs, _find_peaks, _peak_share
from analyzer.dsp.strain import (
    SG_FLAT, SG_JR_MIN, SG_JUMP_MIN, sg_clip, sg_recheck, strain_gate,
)
from analyzer.ui.format import (
    REPORT_CSS, _agg, _esc, _fig_png, _fmt, _fmt_sig, _fnum, _html_table,
)
from analyzer.ui.kit import ToolTip
from analyzer.ui.labels import POINT_PARAMS, STAT_VIEWS


class StatPageMixin:
    """统计页"""


    # ============================================================
    # 统计页：全数据点热点图 / 单点逐次统计
    # ============================================================

    def _make_stats(self, page):
        """统计页。

        两种模式：
          全数据点 —— 每个测点一格，出「SNR 热点图」「成功率热点图」，
                      下面画「噪声 vs 撞击峰」柱状图（每测点两根柱，
                      两柱之比就是 SNR，能分清噪声变大还是撞击变弱）；
          当前测点 —— 只看当前测点的每一次采集，逐次 SNR 柱状图 + 明细表
                      （右下角文本区仍是以前那块单块统计，一字未改）。

        指标口径（2.6.10 起）——只认「计算」页当前的公式 + 文件记录的噪声：

            y     = 计算页表达式作用在每块数据上的结果
            噪声  = 日志里该块记录的 notch_noise（没有该字段才退回
                    max(|y| 的前 100-tail%)）
            撞击峰 = max(|y| 后 tail%)
            SNR   = 撞击峰 / 噪声             通过 = SNR >= 阈值

        不再内置 ``movmean(square(diff(notch(x, f0, Q))), smooth)`` 那套
        差分 + 平方 + 滑动平均；计算页公式写成什么就按什么算，统计页只负责
        前后分段、阈值和抽样。
        计算页按「绘图」后 `_calc_to_stat()` 会把公式原文和参数同步过来
        （存在 `_calc_prm`），底部灰色那行显示的就是计算页的公式。
        统计页只留三个自己的开关：尾段 %（撞击段怎么切）、每点最多块（抽样）、
        记录范围（要不要把应变片失效的那几条算进去）。

        SNR 阈值只改判据、不重算指标 —— 拖滑块热点图立刻跟着变。
        「记录范围」也一样：应变片判据在后台算指标时就一并算好存在
        `r["sg"]` 里了，切开关只是重新挑行，不重算。
        """
        self._stat_rows = []   # 每块一行 {idx, point, x, y, sample, m:{通道: 指标}, sg}
        self._stat_key = None         # 参数指纹，变了才重算
        self._stat_token = 0          # 后台任务令牌，新任务作废旧任务
        self._stat_busy = False
        self._stat_job = None         # 重绘防抖的 after id
        self._stat_q = queue.Queue()
        self._stat_chans = []
        # 统计页的通道自己作主：用户在下拉框里选过轴（_stat_ch_user=True）以后，
        # 计算页再怎么换轴都不会把统计页拽回去。没选过就跟着计算页走。
        self._stat_ch_user = False
        # 点击热点图选中的格子 (x, y)；右侧表格这时从「按测点汇总」切成
        # 「该测点所有块的数值分布」。_stat_pick_desc = 按指标降序（大 → 小）。
        self._stat_pick = None
        self._stat_pick_log = None       # 选中时是哪个文件：换文件就作废
        self._stat_pick_desc = True
        self._stat_tbl_mode = "grid"     # grid / point / pick / sg / freq / freqpick
        # 本次重画里「哪块轴对应哪组坐标」，点击时用它反查 i/j
        self._stat_heat_axes = []
        # 「对消频段」点阵图上点中的 (测点, 频段中心 Hz)：右侧表切成
        # 「这个测点每个频段命中几块」，再点同一个位置就退回全局汇总。
        self._stat_freq_pick = None
        self._stat_freq_log = None       # 选中时是哪个文件：换文件就作废
        self._stat_freq_ax = None        # 点阵图轴（判断点的是不是这张图）
        self._stat_freq_cid = None       # 事件连接 id：重画前断开，别越积越多
        # 计算页同步过来的口径：dict(ch, f0, q, smooth, expr)；None = 还没设公式
        self._calc_prm = None
        # 计算页的起始点 / 截断点（和公式无关，公式认不出来也照样生效）
        self._calc_range = None
        # 应变片判据（「判据…」里可调）。只影响挑哪些块，不重算指标；
        # 唯独「基线尾点」改了必须重算 —— jump/jr 本身就是按它算出来的。
        self._sg_jump = SG_JUMP_MIN
        self._sg_jr = SG_JR_MIN
        self._sg_flat = SG_FLAT
        self._sg_dlg = None

        F = (UI_FONT, 9)

        bar = tk.Frame(page, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---------- 第 1 行：模式 / 通道 / 统计量 / 对齐 / 按钮 ----------
        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        tk.Label(r1, text="模式：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        self.stat_mode_var = tk.StringVar(value="全数据点")
        cb_mode = ttk.Combobox(r1, textvariable=self.stat_mode_var, width=9,
                               state="readonly",
                               values=["全数据点", "当前测点"])
        cb_mode.pack(side=tk.LEFT)
        cb_mode.bind("<<ComboboxSelected>>", lambda e: self._stat_render())
        ToolTip(cb_mode,
                "全数据点：每个测点一格，出 SNR / 成功率热点图。\n"
                "当前测点：只看当前测点的每一次采集（和以前的统计一样）。")

        ttk.Separator(r1, orient="vertical").pack(side=tk.LEFT, fill=tk.Y,
                                                  padx=8, pady=2)

        tk.Label(r1, text="通道：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        self.stat_ch_var = tk.StringVar(value="")
        self.stat_ch_combo = ttk.Combobox(r1, textvariable=self.stat_ch_var,
                                          width=7, state="readonly", values=[])
        self.stat_ch_combo.pack(side=tk.LEFT)
        self.stat_ch_combo.bind("<<ComboboxSelected>>", self._stat_on_ch)
        ToolTip(self.stat_ch_combo,
                "统计用哪个轴。\n"
                "\n"
                "公式不变：用的就是计算页那一条表达式，\n"
                "这里只把公式里的轴代进去（比如计算页写 notch(ay, 250, 6)，\n"
                "这里选 AZ 就按 notch(az, 250, 6) 算）。\n"
                "\n"
                "换轴不用重算：一次重算会把文件里所有轴一起算好，\n"
                "切换只是换一列数字来看，立刻出图。\n"
                "\n"
                "选过之后统计页就自己作主了，计算页再换轴也不会把它改回来；\n"
                "注意：不同轴的噪声底不一样，跨轴比噪声没有意义。")

        tk.Label(r1, text="统计量：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(10, 0))
        self.stat_agg_var = tk.StringVar(value="中位")
        cb_agg = ttk.Combobox(r1, textvariable=self.stat_agg_var, width=6,
                              state="readonly",
                              values=["中位", "均值", "最小", "最大"])
        cb_agg.pack(side=tk.LEFT)
        cb_agg.bind("<<ComboboxSelected>>", lambda e: self._stat_render())
        ToolTip(cb_agg,
                "一个测点采了很多次，这一格显示哪一次的数：\n"
                "    中位 / 均值 / 最小 / 最大\n"
                "\n"
                "「视图 = SNR / 成功率」时作用在 SNR 上；\n"
                "「视图 = 数值」时同时作用在撞击峰和噪声上；\n"
                "「视图 = SG」时作用在台阶信噪比上（有效率按全部块算，\n"
                "    不受这里影响）。\n"
                "看稳定性用中位，看最坏情况用最大。")

        tk.Label(r1, text="视图：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(10, 0))
        self.stat_view_var = tk.StringVar(value=STAT_VIEWS[0])
        cb_view = ttk.Combobox(r1, textvariable=self.stat_view_var, width=15,
                               state="readonly", values=STAT_VIEWS)
        cb_view.pack(side=tk.LEFT)
        cb_view.bind("<<ComboboxSelected>>", self._stat_on_view)
        self.stat_view_cb = cb_view      # 「当前测点」模式下要置灰（那里没有热点图）
        ToolTip(cb_view,
                "SNR / 成功率：判定结果。左边 SNR 高低、右边过阈值比例，\n"
                "    一眼看出整张网格哪几格不合格。\n"
                "\n"
                "数值：撞击峰 / 噪声：幅值的原始量。\n"
                "    左图 = 撞击峰（有效信号有多大），右图 = 噪声（底噪有多大），\n"
                "    两张图共用一个单位（标题和色标上写着 ×1e3 这种），\n"
                "    格子里的数字就是该测点的撞击峰 / 噪声（按上面「统计量」聚合），\n"
                "    左右两边的数字可以直接比大小。\n"
                "    分不清「是信号弱还是噪声大」的时候切过来看：\n"
                "    信号弱 → 查结构 / 装法；噪声大 → 查接地 / 屏蔽 / 干扰。\n"
                "\n"
                "SG：有效率 / 信噪比：应变片自己的体检。\n"
                "    左图 = 每个测点有多少比例的采集「探头抬起来了」\n"
                "    （跳变和比值都过判据才算有效，绿 = 每次都对，红 = 基本没抬起）；\n"
                "    右图 = SNR（和第一组一样，放在一起看「SG 失效的点 SNR 是不是也低」）；\n"
                "    下面柱状图 = 每个点的台阶信噪比（跳变 ÷ 噪声）。\n"
                "    这一组按**全部记录**算，不受「记录范围」影响——\n"
                "    否则「剔除失效」会把失败的块先删掉，有效率永远是 100%。\n"
                "\n"
                "噪声频点：热床平面 / 分布：每个坐标的主导噪声频率，点格子看分布。\n"
                "    每块真的跑一遍「自动找线」（峰/谱底 ≥ 10 才算一根），不是读公式。\n"
                "    左上 = 测点 × 频率散点（颜色 = 峰/谱底，越红越像真干扰）；\n"
                "    右上 = 按频率汇总的命中块数；下面 = 每个测点的命中率。\n"
                "    图里的蓝色虚线 = 计算页公式里**写死**的陷波 / 对消频率，\n"
                "    和散点对得上说明写对了；对不上就说明该用「自动对消」。\n"
                "    右边表格按命中块数排序列出每个频段（含漂移范围）。\n"
                "    第一次切到这个视图要重算一遍（每块多一次 FFT）。\n"
                "\n"
                "动态阈值：倍率 / 比例：给「每个位置该乘多少」这张表。\n"
                "    倍率口径（V49，不做任何归一化）：\n"
                "        底噪 = max((前 N 点 − 这段中位数)²)      前 N 默认 200\n"
                "        峰值 = max((32 点基线后的波形)² 的最后 5%)\n"
                "        倍率 = 峰值 / 底噪\n"
                "    同一轮同一点的多个块先取中位（「聚合」下拉可换均值），\n"
                "    得到的就是这一次调平、这个点的倍率，**不再除以本轮最大**。\n"
                "    上面「单次」= 下拉「本轮」选中的那一次调平：同一个速度、\n"
                "    同一个阈值，看各点倍率和位置有没有关系；\n"
                "    下面「综合」= 全部轮次的块合并后取中位，看整体规律。\n"
                "    两张图各自按自己的范围上色，跨图比颜色没意义，比数字。\n"
                "    点任意一格 → 右边表格换成该点逐轮的倍率（按大小排序）。\n"
                "    汇总表的中位/最大倍率把全部轮次合起来算；\n"
                "    最后一列「建议阈值」= 当前阈值 × (该点中位 ÷ 全点中位)，\n"
                "    比例夹在 0.5~2 之间，免得弱耦合点把阈值压进噪声里。\n"
                "    这一组不套 SNR 判据、也不套应变片剔除 —— 倍率跟这两件事无关。\n"
                "    第一次切过来要重算一遍（每块多一次 base_sub，很快）。\n"
                "\n"
                "任意视图下都可以【点热点图里的一格】：\n"
                "    右边表格立刻换成该测点所有块的数值，按大小排序\n"
                "    （SNR 视图按 SNR、数值视图按撞击峰、SG 视图按台阶信噪比），\n"
                "    再点同一格翻转升序 / 降序，点「← 汇总」回到按测点汇总。\n"
                "    分布表里双击一行会跳到那一块：切到「波形」页看这一条，\n"
                "    计算页也跟到同一条。")

        tk.Label(r1, text="对齐：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(10, 0))
        self.stat_align_var = tk.StringVar(value="尾部对齐")
        cb_align = ttk.Combobox(r1, textvariable=self.stat_align_var, width=10,
                                state="readonly",
                                values=["尾部对齐", "峰值对齐", "窗口归一化"])
        cb_align.pack(side=tk.LEFT)
        cb_align.bind("<<ComboboxSelected>>", self._stat_on_align)
        self.stat_align_cb = cb_align      # 全数据点模式下要置灰（那里没有叠加图）
        ToolTip(cb_align,
                "「当前测点」模式左侧那张波形叠加图，各次采集怎么摆到一起：\n"
                "\n"
                "尾部对齐：每次采集都把【最后一个采样点】摆到 x=0，\n"
                "    往左是「撞击前多少 ms」。因为撞击都发生在窗口末端\n"
                "    （峰位 98–99%），这样对齐后各次的撞击事件就落在同一处，\n"
                "    可以直接比「撞击前的底噪」和「撞击那一刻的能量」。\n"
                "\n"
                "峰值对齐：每次把【自己撞击最高那一点】摆到 x=0。\n"
                "    适合撞击时刻不固定的数据；这里撞击本来就在末端，\n"
                "    和尾部对齐几乎重合。\n"
                "\n"
                "窗口归一化：按块内位置 0–100% 摆，消掉窗口长短差异。\n"
                "    块长不一样时用它；缺点是 1% 不再是固定的毫秒数。")

        # 对齐方式的一句话解释，跟着下拉实时变（很多人看不出三种的区别）
        self.stat_align_hint = tk.Label(r1, text="", background=BAR_BG,
                                        foreground="#666666",
                                        font=(UI_FONT, 8))
        self.stat_align_hint.pack(side=tk.LEFT, padx=(6, 0))

        ttk.Button(r1, text="重算", width=6, style="GV.TButton",
                   command=lambda: self._stat_go(force=True)).pack(
            side=tk.LEFT, padx=(12, 2))

        # ---------- 第 2 行：SNR 阈值 + 指标参数 ----------
        r2 = tk.Frame(bar, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 2))

        tk.Label(r2, text="SNR 阈值：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        # 滑块走「对数位置」0–1，实际阈值 0.5–1000：
        # 线性拖到 1000 的话 0–10 这一段只有 1% 的行程，根本拖不动；
        # 对数下 5 / 10 / 100 / 1000 分别落在 29% / 43% / 72% / 100%，都能精确停住。
        self.stat_snr_pos = tk.DoubleVar(
            value=self._snr_to_pos(float(METRIC_DEFAULTS["snr"])))
        sc = ttk.Scale(r2, from_=0.0, to=1.0, orient="horizontal",
                       length=150, variable=self.stat_snr_pos,
                       command=self._stat_on_slider)
        sc.pack(side=tk.LEFT)
        self.stat_snr_txt = tk.StringVar(value=f"{METRIC_DEFAULTS['snr']:g}")
        e_th = ttk.Entry(r2, textvariable=self.stat_snr_txt, width=7)
        e_th.pack(side=tk.LEFT, padx=(4, 0))
        e_th.bind("<Return>", self._stat_on_snr_entry)
        e_th.bind("<FocusOut>", self._stat_on_snr_entry)
        ToolTip(e_th,
                "SNR 通过线，可以填到 1000。只改判据、不重算指标：\n"
                "拖滑块或改这里，成功率热点图立刻跟着变。\n"
                "滑块是对数刻度：0.5 → 5 → 10 → 100 → 1000。\n"
                "常用：5（达标）/ 10（严格）/ 20（很干净）。\n"
                "日志带 notch_k（固件阈值 = notch_k × notch_noise）时，\n"
                "打开文件会自动把这里设成文件的 notch_k（例如 4.5）。")

        ttk.Separator(r2, orient="vertical").pack(side=tk.LEFT, fill=tk.Y,
                                                  padx=8, pady=2)

        def _entry(label, var, width, tip):
            tk.Label(r2, text=label, background=BAR_BG,
                     font=F).pack(side=tk.LEFT)
            ent = ttk.Entry(r2, textvariable=var, width=width)
            ent.pack(side=tk.LEFT, padx=(0, 6))
            ent.bind("<Return>", lambda ev: self._stat_go(force=True))
            ToolTip(ent, tip + "\n改完按回车重算。")
            return ent

        # 公式不在统计页调：用哪条表达式由「计算」页决定，
        # 计算页一绘图就自动同步过来（见 _calc_to_stat）。这里只留
        # 「撞击段怎么切」和「大文件抽多少块」两个统计侧参数。
        self.stat_tail_var = tk.StringVar(value=f"{METRIC_DEFAULTS['tail']:g}")
        _entry("尾段 %：", self.stat_tail_var, 5,
               "窗口最后百分之几算「撞击段」；信号 = 后 5% 的最大值。\n"
               "噪声直接用日志每块记录的 notch_noise（没有该字段才退回\n"
               "前 95% 的最大值）。\n"
               "「动态阈值」视图里的峰值也按这个比例取最后这么多点。")

        # ---- 「动态阈值」视图的两个参数 ----
        # 单独一行，只在选中那个视图时才 pack 出来：上面两行已经排满了
        # （第二行要 1300 px、实际只有 1120），硬塞会把最右边的「判据…」
        # 和它的提示文字挤出窗口。
        self.stat_ratio_bar = tk.Frame(bar, background=BAR_BG)
        r3 = self.stat_ratio_bar
        tk.Label(r3, text="噪声底前", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(8, 0))
        self.stat_rhead_var = tk.StringVar(value=str(RATIO_HEAD))
        e_rh = ttk.Entry(r3, textvariable=self.stat_rhead_var, width=4)
        e_rh.pack(side=tk.LEFT, padx=(2, 0))
        tk.Label(r3, text="点　峰值：基线", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(2, 0))
        self.stat_rwin_var = tk.StringVar(value=str(RATIO_WIN))
        e_rw = ttk.Entry(r3, textvariable=self.stat_rwin_var, width=3)
        e_rw.pack(side=tk.LEFT, padx=(2, 0))
        tk.Label(r3, text="点（取最后「尾段 %」）　｜　本轮",
                 background=BAR_BG, font=F).pack(side=tk.LEFT, padx=(2, 6))
        # 「本轮」下拉：左边那张「单次」图看的是哪一次调平
        self.stat_run_var = tk.StringVar(value=self.RUN_AUTO)
        self.stat_run_cb = ttk.Combobox(r3, textvariable=self.stat_run_var,
                                        width=14, state="readonly",
                                        values=[self.RUN_AUTO])
        self.stat_run_cb.pack(side=tk.LEFT)
        self.stat_run_cb.bind("<<ComboboxSelected>>",
                              lambda _e: self._stat_render())
        ToolTip(self.stat_run_cb,
                "上图「单次」看的是第几次调平。\n"
                "\n"
                "同一次调平里，速度、阈值都没变，所以这一轮的 23 个点可以直接\n"
                "横向比：倍率就是原始值（峰值 ÷ 底噪），不再除以本轮最大值。\n"
                "看的就是「同一个点阵里倍率跟位置有没有关系」。\n"
                "\n"
                "自动（最后一轮）= 文件里最后一次调平。\n"
                "换轮次只重画，不重算。")
        tk.Label(r3, text="（上单次 / 下综合）",
                 background=BAR_BG, foreground="#777777",
                 font=(UI_FONT, 8)).pack(side=tk.LEFT, padx=(4, 0))
        for _e, _tip in (
            (e_rh,
             "「动态阈值」视图的噪声底：取每块开头这么多个点，\n"
             "减掉这一段自己的中位数（直流基线）后平方，取里面的最大值。\n"
             "默认 200 点 —— 本机 3333 Hz，正好 60 ms，是撞击前的静置段。\n"
             "换台机器 fs 不一样时，同样 200 点的物理时长会变，按需要调。\n"
             "块比这个点数还短（应变片只有 64 点）时自动退回「前 1/4 段」。\n"
             "改完按回车重算。"),
            (e_rw,
             "峰值段的均值基线窗口（点数）。\n"
             "从第「噪声底点数」个点往后，逐点减掉「以它结尾的这么多个点的\n"
             "均值」，平方后取最后「尾段 %」里的最大值当峰值。\n"
             "默认 32 点（约 10 ms）。窗口越大基线越平滑、越跟得上慢漂移；\n"
             "太小会把撞击本身的低频成分也当成基线减掉。\n"
             "改完按回车重算。"),
        ):
            _e.bind("<Return>", lambda ev: self._stat_go(force=True))
            ToolTip(_e, _tip)

        self.stat_capb_var = tk.StringVar(value=str(METRIC_DEFAULTS["capb"]))
        _entry("每点最多块：", self.stat_capb_var, 4,
               "一个测点最多算多少块（0 = 全部算完）。\n"
               "有的日志一个测点采了上千次，全算要几分钟；\n"
               "按这个上限在每个测点里等间隔抽几块，热力图照样准。\n"
               "要精确统计某个测点时，把它调大或填 0。\n"
               "\n"
               "「动态阈值」视图按「测点 × 轮次」抽，不是按测点抽 ——\n"
               "否则一个点 192 块抽 20 块，50 轮会只剩 20 轮，看不出每轮的趋势。")

        # ---------- 记录范围：全算 / 剔除应变片失败 ----------
        # 应变片末端没有离散台阶 = 调零失败，那条数据整条作废（IMU 是同一次
        # 采集出来的，探头都没抬起，IMU 那条也不算数）。默认剔除；
        # 切到「全部记录」可以看两种口径差多少。
        tk.Label(r2, text="记录范围：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(8, 0))
        self.stat_scope_var = tk.StringVar(value="剔除应变片失败")
        rb_scope = []
        for _txt in ("全部记录", "剔除应变片失败"):
            rb = ttk.Radiobutton(r2, text=_txt, value=_txt,
                                 variable=self.stat_scope_var,
                                 command=self._stat_render)
            rb.pack(side=tk.LEFT, padx=(0, 4))
            rb_scope.append(rb)
        ToolTip(rb_scope[0],
                "应变片末端没有离散台阶 = 调零失败，那条数据整条作废。\n"
                "\n"
                "剔除应变片失败（默认）：分母只数应变片有效的记录；\n"
                "全部记录：把失效的也算进去，分母变大、成功率被拉低。\n"
                "\n"
                "判据是两条同时满足才算有效，具体阈值点右边「判据…」调：\n"
                "    末端单点跳变 ≥ 阈值 ADC\n"
                "    跳变 ÷ 基线噪声 ≥ 阈值\n"
                "只影响挑哪些块，不重算指标，切过去热力图立刻变。")

        # 测点范围：只算前 N 个测点（0 = 全部算）。
        # 有的日志把补测点（±0.25 mm 偏移）也算进来，或者只想先看头 25 个标称
        # 测点，填个 25 就只算这 25 个点的块 —— 少算的块不读盘、不进热力图。
        tk.Label(r2, text="｜", background=BAR_BG, font=F,
                 foreground="#9a9a9a").pack(side=tk.LEFT, padx=(6, 0))
        tk.Label(r2, text="测点前", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(2, 0))
        self.stat_npt_var = tk.StringVar(value="0")
        e_npt = ttk.Entry(r2, textvariable=self.stat_npt_var, width=3)
        e_npt.pack(side=tk.LEFT, padx=(2, 0))
        tk.Label(r2, text="个", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(2, 0))
        e_npt.bind("<Return>", lambda ev: self._stat_on_npt())
        e_npt.bind("<FocusOut>", lambda ev: self._stat_on_npt())
        ToolTip(e_npt,
                "只算前 N 个测点，默认 0 = 全部算。\n"
                "填 25 就只算测点 1~25 的块（热力图、柱状图、汇总表、CSV、\n"
                "报告都只含这些点），后面的测点既不读盘也不算。\n"
                "测点顺序按文件里的记录顺序（就是「测点」下拉的顺序）。\n"
                "改完按回车重算；只影响「全数据点」模式的统计，\n"
                "「当前测点」模式下选中的点不在范围内时会没有数据。")

        # 判据阈值可调：改完只重判（jump / jr 早就存下来了），不重算指标。
        # 阈值直接写在按钮右边，不开对话框就知道当前判的是多少。
        self.stat_sg_btn = ttk.Button(r2, text="判据…", width=6,
                                      style="GV.TButton",
                                      command=self._stat_sg_dialog)
        self.stat_sg_btn.pack(side=tk.LEFT, padx=(4, 2))
        self.stat_sg_hint = tk.Label(r2, text="", background=BAR_BG,
                                     foreground="#666666",
                                     font=(UI_FONT, 8))
        self.stat_sg_hint.pack(side=tk.LEFT, padx=(2, 0))
        self._stat_sg_hint_text()
        ToolTip(self.stat_sg_btn,
                "按钮上的「1000/3」就是当前判据：\n"
                "    末端跳变 ≥ 1000 ADC ／ 跳变 ÷ 基线噪声 ≥ 3。\n"
                "点开可以改，改完这两项立刻生效（只重新判定，不重算指标）。\n"
                "\n"
                "对话框里能改三个数：\n"
                "    末端单点跳变下限（ADC）——默认 1000\n"
                "    跳变 ÷ 基线噪声 下限  ——默认 3\n"
                "    基线尾点             ——默认 6\n"
                "对话框里会实时报「按这组判据有多少条有效 / 失效」。\n"
                "\n"
                "「基线尾点」改完要按「重算」，因为跳变值本身是按它算的。\n"
                "\n"
                "什么时候要调：换了一种探头 / 换了放大倍数，跳变绝对值\n"
                "整体变大或变小；或者某批数据被误判成失效。先看「数值」视图\n"
                "里那批点的跳变，再把下限放到中间。")

        # （原来这里还有一行「陷波 X Hz / Q / 平滑 ← 计算页」的小字。
        #  第三行的「公式（计算页）」已经把整条表达式原样印出来了，
        #  这几个参数就写在里面；删掉它，把宽度留给「判据」。）

        # ---------- 第 3 行：公式（左） + 导出 / 进度（右） ----------
        r3 = tk.Frame(bar, background=BAR_BG)
        r3.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 4))
        self.stat_prog = tk.Label(r3, text="", background=BAR_BG,
                                  foreground="#1b5e20", font=F, anchor="e")
        self.stat_prog.pack(side=tk.RIGHT)

        b_csv = ttk.Button(r3, text="导出 CSV", width=9, style="GV.TButton",
                           command=self._stat_export)
        b_csv.pack(side=tk.RIGHT, padx=(2, 8))

        self.stat_formula = tk.Label(r3, text="", background=BAR_BG,
                                     foreground="#555555",
                                     font=("Consolas", 9), anchor="w",
                                     justify="left")
        self.stat_formula.pack(side=tk.LEFT)
        # 公式那一行最容易超宽（一条表达式 + 三段口径说明）。窗口窄的时候
        # 宁可折成两行，也不要把右边的字切掉——以前是靠「够宽就行」，
        # 1440 的窗口其实已经差 40 px 了。
        r3.bind("<Configure>", self._stat_formula_wrap, add="+")
        # 统计页第一次切进来时 <Configure> 可能早于文本填充；页面映射后补排一次
        r3.bind("<Map>", lambda e: self.after(
            80, lambda: self._stat_formula_wrap(None)), add="+")

        # ---------- 主体：左图 / 右表 ----------
        body = tk.PanedWindow(page, orient="horizontal", sashwidth=6,
                              bg="#dcdcdc", bd=0)
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
        self.stat_body = body
        self._stat_sash_done = False
        body.bind("<Configure>", self._stat_sash_init, add="+")

        left = tk.Frame(body, bg="#ffffff")
        right = tk.Frame(body, bg="#f5f5f5")
        body.add(left, stretch="always", minsize=400)
        body.add(right, stretch="never", minsize=330, width=560)

        self.stat_fig = _mpl.Figure(figsize=(8.4, 6.2), dpi=100)
        self.stat_canvas = _mpl.FigureCanvasTkAgg(self.stat_fig, master=left)
        self.stat_canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        # 画布尺寸变了要重排（否则最大化后右侧子图、色标会被切掉）
        self.stat_canvas.get_tk_widget().bind(
            "<Configure>", lambda e: self._stat_render_later(220), add="+")

        # 标题行：左边是标题，右边是「← 汇总」（只在点了格子、右侧切成分布时出现）。
        # 这里用 grid 而不是 pack：pack 一旦让左边那个 expand 的标签吃掉整行，
        # 后 pack 的按钮就再也要不到宽度了；grid_remove/grid 可以原地隐藏再显示。
        tbar = tk.Frame(right, bg="#f5f5f5")
        tbar.pack(side=tk.TOP, fill=tk.X, padx=2, pady=(2, 2))
        tbar.columnconfigure(0, weight=1)
        self.stat_tbl_title = tk.Label(tbar, text="明细", bg="#f5f5f5",
                                       font=(UI_FONT, 9, "bold"),
                                       anchor="w")
        self.stat_tbl_title.grid(row=0, column=0, sticky="ew")
        self.stat_pick_back = ttk.Button(
            tbar, text="← 汇总", width=8, style="GV.TButton",
            command=self._stat_pick_clear)
        self.stat_pick_back.grid(row=0, column=1, padx=(4, 0))
        self.stat_pick_back.grid_remove()

        tb = tk.Frame(right, bg="#f5f5f5")
        tb.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        tb.rowconfigure(0, weight=1)
        tb.columnconfigure(0, weight=1)
        self.stat_tree = ttk.Treeview(tb, columns=("c0",), show="headings",
                                      height=9)
        for tag, col in (("g", "#1b5e20"), ("y", "#e65100"),
                         ("r", "#b71c1c"), ("dim", "#888888")):
            self.stat_tree.tag_configure(tag, foreground=col)
        # 对消频段：点中的那一行标黄，和点阵图上的十字对上
        self.stat_tree.tag_configure("sel", background="#ffe9a8",
                                     foreground="#111111")
        sbv = ttk.Scrollbar(tb, orient="vertical",
                            command=self.stat_tree.yview)
        sbh = ttk.Scrollbar(tb, orient="horizontal",
                            command=self.stat_tree.xview)
        self.stat_tree.configure(yscrollcommand=sbv.set,
                                 xscrollcommand=sbh.set)
        self.stat_tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.stat_tree.bind("<Double-1>", self._stat_tree_activate)

        box = tk.LabelFrame(right, text=" 当前块统计（与以前一致） ",
                            bg="#f5f5f5", fg="#444", bd=1, relief="groove",
                            font=(UI_FONT, 9))
        box.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 0))
        self.stat_text = tk.Text(box, height=9, font=("Consolas", 10),
                                 relief="flat", bg="#fafafa",
                                 highlightthickness=1,
                                 highlightbackground="#cccccc",
                                 state="disabled", wrap="none",
                                 # 像素/点制表位：统计表的列起点不随中文宽度漂移
                                 tabs=("80p", "190p", "290p", "380p"))
        sb3 = ttk.Scrollbar(box, orient="vertical",
                            command=self.stat_text.yview)
        self.stat_text.configure(yscrollcommand=sb3.set)
        self.stat_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb3.pack(side=tk.RIGHT, fill=tk.Y)

        self._stat_fill_channels()
        self._stat_on_align()
        self._stat_draw_msg("打开文件后自动开始统计\n（也可以点「重算」手动触发）")


    # ---------------- 统计页：参数 ----------------

    def _stat_params(self):
        """统计口径 = 计算页的公式（整条表达式原文）+ 统计页自己的尾段和抽样。

        表达式是什么，统计页就按它算（`formula_metrics` 用 eval 求值）：
        结果 y 的绝对值前 (100-tail)% 取最大当噪声、后 tail% 取最大当信号。
        计算页一绘图就会同步过来（`_calc_to_stat` 把结果存在 `_calc_prm`）。
        计算页还没设公式时退回 METRIC_DEFAULTS（250 Hz / Q=6 的陷波）。
        """
        def _f(var, dflt):
            try:
                v = float(str(var.get()).strip())
            except (AttributeError, TypeError, ValueError, tk.TclError):
                return dflt
            return v if np.isfinite(v) else dflt

        prm = dict(f0=METRIC_DEFAULTS["f0"], q=METRIC_DEFAULTS["q"],
                   smooth=METRIC_DEFAULTS["smooth"], chain=None,
                   expr=None, calc_ch=None,
                   notches=[(METRIC_DEFAULTS["f0"], METRIC_DEFAULTS["q"])])
        calc = getattr(self, "_calc_prm", None)
        if calc:
            pairs = calc.get("notches") or [(calc["f0"], calc["q"])]
            prm.update(f0=float(pairs[0][0]), q=float(pairs[0][1]),
                       smooth=int(calc["smooth"]),
                       expr=calc.get("expr"), calc_ch=calc.get("ch"),
                       notches=[(float(a), float(b)) for a, b in pairs])
            # chain 是旧口径的逐级处理链（提取纯陷波 / 对消时用）；
            # 有 expr 时不再按 chain 自己加差分平方，而是直接 eval 表达式。
            chain = calc.get("chain")
            if chain:
                prm["chain"] = [(str(k), float(f),
                                 None if p is None else float(p))
                                for k, f, p in chain]
            # 自动频点陷波：
            #   by_block —— 文件记录的 notch_freq_hz 逐块不同（按块下标挑公式）
            #   by_point —— 旧日志没有该字段时按测点扫谱（按测点挑公式）
            if calc.get("by_block"):
                prm["by_block"] = dict(calc["by_block"])
            if calc.get("by_point"):
                prm["by_point"] = dict(calc["by_point"])
        # 兜底：计算页那份状态丢了（同一个文件重新打开等）时这里再问一次 ——
        # 表达式框里还留着自动公式就能按文件频点重建，继续按块算，
        # 而不是悄悄退回「所有块共用这一条公式」。
        if not (prm.get("by_block") or prm.get("by_point")):
            cp = getattr(self, "calc_panel", None)
            if cp is not None and hasattr(cp, "get_auto_notch"):
                try:
                    auto = cp.get_auto_notch()
                except Exception:           # noqa: BLE001
                    auto = None
                if auto and auto.get("exprs"):
                    if auto.get("src") == "file":
                        prm["by_block"] = dict(auto["exprs"])
                    else:
                        prm["by_point"] = dict(auto["exprs"])
        # 起始点 / 截断点：计算页另存了一份 `_calc_range`，
        # 公式认不出来时（_calc_prm 没更新）也照样生效
        rng = getattr(self, "_calc_range", None)
        if rng:
            prm["trim"] = int(rng.get("trim") or 0)
            prm["cut"] = int(rng.get("cut") or 0)
            prm["metric_win"] = int(rng.get("metric_win") or 0)
        elif calc:
            prm["trim"] = int(calc.get("trim") or 0)
            prm["cut"] = int(calc.get("cut") or 0)
            prm["metric_win"] = int(calc.get("metric_win") or 0)
        prm["tail"] = _f(self.stat_tail_var, METRIC_DEFAULTS["tail"])
        prm["capb"] = int(max(0, _f(self.stat_capb_var,
                                    METRIC_DEFAULTS["capb"])))
        # 测点范围：只算前 N 个测点（0 = 全部）。它决定**算哪些块**，
        # 所以改了必须重算，也进参数指纹（见 _stat_key_for）。
        prm["npt"] = int(max(0, _f(getattr(self, "stat_npt_var", None), 0)))
        # 「对消频段」视图要每块额外跑一遍自动找线（auto_lines）。
        # 别的视图不需要，就别白花那 1 ms/块。
        prm["lines"] = self._stat_view_mode() == "freq"
        if prm["lines"]:
            prm["lines_ch"] = self._stat_lines_ch()
        # 「动态阈值」视图要每块额外算一遍 ratio_metrics（只多一次 base_sub，
        # 很便宜）。head / win 改了必须重算，所以它们进参数指纹。
        prm["ratio"] = self._stat_view_mode() == "ratio"
        prm["rhead"] = int(max(8, _f(getattr(self, "stat_rhead_var", None),
                                     RATIO_HEAD)))
        prm["rwin"] = int(max(2, _f(getattr(self, "stat_rwin_var", None),
                                    RATIO_WIN)))
        return prm


    def _stat_lines_ch(self):
        """「对消频段」在哪一列上找线：跟计算页整理出的那段数据走。

        优先用统计页手动选的轴（`_stat_ch_user`）；没手动选过就跟计算页
        公式的底轴（`_calc_prm["ch"]`）—— 用户口径是「我在计算页整理出的
        那段数据，看它会被减掉哪些频率」，所以默认要跟着计算页，而不是
        统计页下拉里那个默认值。
        """
        if getattr(self, "_stat_ch_user", False):
            try:
                v = str(self.stat_ch_var.get())
                if v:
                    return v
            except (AttributeError, tk.TclError):
                pass
        calc = getattr(self, "_calc_prm", None) or {}
        ch = calc.get("ch")
        if ch:
            return str(ch)
        try:
            return str(self.stat_ch_var.get())
        except (AttributeError, tk.TclError):
            return ""


    def _stat_on_npt(self):
        """「测点前 N 个」改完：数字规整一下，变了才重算。

        空 / 乱填当 0（= 全部）；超过文件里的测点数就按实际点数封顶，
        免得填 999 以后标签写着「前 999 个」让人以为漏算了。
        走 `_stat_go()` 而不是 force：npt 在参数指纹里，没变就只重画。
        """
        total = len(getattr(self.log, "points", []) or []) if self.log else 0
        try:
            v = int(round(float(str(self.stat_npt_var.get()).strip() or 0)))
        except (TypeError, ValueError, tk.TclError):
            v = 0
        v = max(0, v)
        if total and v > total:
            v = total
        try:
            self.stat_npt_var.set(str(v))
        except tk.TclError:
            return
        self._stat_go()


    # ---- 应变片判据：阈值可调（只重判，不重算指标） ----
    def _stat_sg_hint_text(self):
        """把当前判据写在按钮右边，不开对话框也知道阈值是多少。"""
        try:
            self.stat_sg_hint.configure(
                text=f"跳变≥{self._sg_jump:g} ADC｜比值≥{self._sg_jr:g}")
        except (AttributeError, tk.TclError):
            pass


    def _stat_sg_dialog(self):
        """调应变片判据的小窗：三个数 + 实时预览。

        前两个数改完只重新判定（jump / jr 算指标时就存下来了），立刻能重画；
        「基线尾点」改完必须重算 —— 跳变和基线噪声本身就是按它算的。
        """
        old = getattr(self, "_sg_dlg", None)
        if old is not None and old.winfo_exists():
            old.deiconify()
            old.lift()
            old.focus_set()
            return

        dlg = tk.Toplevel(self)
        self._sg_dlg = dlg
        dlg.title("应变片有效性判据")
        dlg.transient(self)
        dlg.resizable(False, False)
        dlg.configure(bg="#f5f5f5")

        F = (UI_FONT, 9)
        box = tk.Frame(dlg, bg="#f5f5f5")
        box.pack(fill=tk.BOTH, expand=True, padx=12, pady=10)

        tk.Label(box, text="两条同时满足才算「应变片有效」，否则整条作废：",
                 bg="#f5f5f5", font=F, anchor="w").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

        v_jump = tk.StringVar(value=f"{self._sg_jump:g}")
        v_jr = tk.StringVar(value=f"{self._sg_jr:g}")
        v_flat = tk.StringVar(value=str(self._sg_flat))

        def _row(r, label, var, tip):
            tk.Label(box, text=label, bg="#f5f5f5", font=F,
                     anchor="e").grid(row=r, column=0, sticky="e", pady=2)
            ent = ttk.Entry(box, textvariable=var, width=10)
            ent.grid(row=r, column=1, sticky="w", padx=(6, 6))
            tk.Label(box, text=tip, bg="#f5f5f5", foreground="#666666",
                     font=(UI_FONT, 8), anchor="w").grid(
                row=r, column=2, sticky="w")
            return ent

        e1 = _row(1, "末端跳变 ≥", v_jump,
                  "ADC；有效实测 3537–8399，失效 19–202")
        e2 = _row(2, "跳变/噪声 ≥", v_jr, "有效实测 ≥ 11.4，失效 ≤ 0.8")
        e3 = _row(3, "基线尾点", v_flat, "末尾几个点不算基线（可能正踩着台阶）")

        prev = tk.Label(box, text="", bg="#f5f5f5", foreground="#1b5e20",
                        font=F, anchor="w")
        prev.grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 2))

        tk.Label(box, text="前两项改完立刻生效（只重新判定，不重算指标）；"
                           "改「基线尾点」要重算，因为跳变值是按它算出来的。",
                 bg="#f5f5f5", foreground="#777777",
                 font=(UI_FONT, 8), anchor="w", justify="left",
                 wraplength=400).grid(row=5, column=0, columnspan=3,
                                      sticky="w")

        btns = tk.Frame(box, bg="#f5f5f5")
        btns.grid(row=6, column=0, columnspan=3, sticky="e", pady=(10, 0))

        def _preview(*_a):
            jm, jlo, _fl = sg_clip(v_jump.get(), v_jr.get(), v_flat.get())
            sgs = [r.get("sg") for r in (self._stat_rows or []) if r.get("sg")]
            if not sgs:
                prev.configure(text="还没有判据结果：先回统计页点「重算」",
                               foreground="#888888")
                return
            ok = sum(1 for s in sgs
                     if np.isfinite(s.get("jump", np.nan))
                     and np.isfinite(s.get("jr", np.nan))
                     and s["jump"] >= jm and s["jr"] >= jlo)
            bad = len(sgs) - ok
            prev.configure(
                text=f"按这组判据：{len(sgs)} 条记录里 {ok} 条有效 / "
                     f"{bad} 条失效（有效 {ok * 100.0 / len(sgs):.0f}%）",
                foreground=("#1b5e20" if not bad
                            else ("#e65100" if ok else "#b71c1c")))

        def _defaults():
            v_jump.set(f"{SG_JUMP_MIN:g}")
            v_jr.set(f"{SG_JR_MIN:g}")
            v_flat.set(str(SG_FLAT))
            _preview()

        def _apply():
            jm, jlo, fl = sg_clip(v_jump.get(), v_jr.get(), v_flat.get())
            v_jump.set(f"{jm:g}")
            v_jr.set(f"{jlo:g}")
            v_flat.set(str(fl))
            old_flat = self._sg_flat
            self._sg_jump, self._sg_jr, self._sg_flat = jm, jlo, fl
            self._stat_sg_hint_text()
            dlg.destroy()
            self._sg_dlg = None
            if fl != old_flat:
                # 基线尾点变了：jump / noise 都得按新的重算
                self._stat_go(force=True)
                return
            for r in (self._stat_rows or []):
                sg_recheck(r.get("sg"), jm, jlo)
            if self._stat_rows:
                self._stat_render()

        ttk.Button(btns, text="恢复默认", width=9,
                   command=_defaults).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="取消", width=7,
                   command=dlg.destroy).pack(side=tk.RIGHT)
        ttk.Button(btns, text="应用", width=7, style="GV.TButton",
                   command=_apply).pack(side=tk.RIGHT, padx=(0, 6))
        for _e in (e1, e2, e3):
            _e.bind("<KeyRelease>", _preview)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _preview()
        dlg.update_idletasks()
        try:
            # 显式给宽高：只写 +x+y 时 Windows 会沿用默认的 200x200 左右，
            # 底下的按钮就被切掉一截
            w = max(int(dlg.winfo_reqwidth()), 430)
            h = int(dlg.winfo_reqheight())
            x = (self.winfo_rootx()
                 + (self.winfo_width() - w) // 2)
            y = self.winfo_rooty() + 120
            dlg.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")
        except tk.TclError:
            pass
        e1.focus_set()


    # ---- SNR 阈值：滑块是 0–1 的对数位置，阈值是 0.5–1000 的实数 ----

    SNR_MIN = 0.5

    SNR_MAX = 1000.0


    def _snr_to_pos(self, v):
        """阈值 → 滑块位置（0–1）。对数映射，低端才拖得准。"""
        try:
            v = min(max(float(v), self.SNR_MIN), self.SNR_MAX)
        except (TypeError, ValueError):
            v = float(METRIC_DEFAULTS["snr"])
        return float(np.log(v / self.SNR_MIN) /
                     np.log(self.SNR_MAX / self.SNR_MIN))


    def _pos_to_snr(self, p):
        """滑块位置（0–1）→ 阈值。"""
        try:
            p = min(max(float(p), 0.0), 1.0)
        except (TypeError, ValueError):
            p = 0.0
        v = self.SNR_MIN * (self.SNR_MAX / self.SNR_MIN) ** p
        return round(v, 2) if v < 100 else round(v)


    def _log_notch_k(self):
        """日志每块记录的固件阈值倍数 notch_k（notch_threshold = k × notch_noise）。
        取第一块有值的；老日志没有该字段返回 None。"""
        log = getattr(self, "log", None)
        if log is None:
            return None
        try:
            n = int(getattr(log, "n_blocks", 0) or 0)
        except (TypeError, ValueError):
            return None
        for i in range(n):
            try:
                k = (log.block_meta(i) or {}).get("notch_k")
            except Exception:                   # noqa: BLE001
                continue
            if k is None:
                continue
            try:
                v = float(k)
            except (TypeError, ValueError):
                continue
            if np.isfinite(v) and v > 0:
                return v
        return None


    def _stat_sync_file_threshold(self):
        """换到带 notch_k 的文件时，把 SNR 阈值自动设成文件的 notch_k。

        固件按「信号 ≥ notch_k × notch_noise」触发；统计页要复现同一判据，
        默认不再用 5。同一文件只自动设一次，之后用户仍可手动改滑块。"""
        log = getattr(self, "log", None)
        if log is None or getattr(self, "_stat_thr_log", None) is log:
            return
        self._stat_thr_log = log
        k = self._log_notch_k()
        if not k:
            return
        try:
            self.stat_snr_txt.set(f"{k:g}")
            self.stat_snr_pos.set(self._snr_to_pos(k))
        except (AttributeError, tk.TclError):
            pass


    def _stat_threshold(self):
        """SNR 通过线（滑块 / 输入框同一份）。"""
        try:
            v = float(str(self.stat_snr_txt.get()).strip())
            if np.isfinite(v) and v > 0:
                return min(max(v, self.SNR_MIN), self.SNR_MAX)
        except (AttributeError, TypeError, ValueError, tk.TclError):
            pass
        return float(METRIC_DEFAULTS["snr"])


    def _stat_pick_rows(self, ch):
        """挑出参与统计的块：通道有数据、SNR 有限，再按「记录范围」决定
        要不要把应变片失效的那几条算进去。

        应变片末端没有离散台阶 = 调零失败，那条数据整条作废——IMU 数据是
        同一次采集里出来的，探头都没抬起，IMU 那条也不算数。但也要能随时
        看到「全算」和「剔除后」差多少，所以做成两个开关，默认剔除。

        返回 (rows, n_bad)。n_bad = 被判失效的条数；范围选「全部记录」时
        它们仍然在 rows 里，n_bad 只用来在标题上提示。
        """
        scope = getattr(self, "stat_scope_var", None)
        drop = scope is None or scope.get() != "全部记录"
        rows, nbad = [], 0
        for r in (self._stat_rows or []):
            m = r.get("m") or {}
            if ch not in m or not np.isfinite(m[ch]["snr"]):
                continue
            sg = r.get("sg")
            if sg is not None and not sg.get("ok", True):
                nbad += 1
                if drop:
                    continue
            rows.append(r)
        return rows, nbad


    def _stat_view_mode(self):
        """当前「视图」：snr / num / sg / freq / ratio。"""
        v = getattr(self, "stat_view_var", None)
        s = str(v.get()) if v is not None else ""
        if s.startswith("噪声频点"):
            return "freq"
        if s.startswith("动态阈值"):
            return "ratio"
        if s.startswith("SG"):
            return "sg"
        if s.startswith("数值"):
            return "num"
        return "snr"


    def _stat_sg_rows(self):
        """SG 视图用的行：**全部**算过的块（含失效），不受「记录范围」影响。

        为什么不能跟着「剔除应变片失败」走：那个开关会把失效的块先删掉，
        剩下的全是 ok=True，有效率永远 100%，这张图就没意义了。
        顺手按当前判据重判一次 ok（只改 ok，jump / jr 早存好了，不用重算）。
        """
        out = []
        for r in (self._stat_rows or []):
            sg = r.get("sg")
            if not sg:
                continue
            sg_recheck(sg, self._sg_jump, self._sg_jr)
            out.append(r)
        return out


    def _stat_on_slider(self, val=None):
        """拖滑块：只改阈值，不重算指标。"""
        try:
            v = self._pos_to_snr(val)
        except (TypeError, ValueError):
            return
        self.stat_snr_txt.set(f"{v:g}")
        if self._stat_rows and not self._stat_busy:
            self._stat_render_later(60)


    def _stat_on_snr_entry(self, _event=None):
        """手填阈值后回车 / 失焦：同步滑块并重画。"""
        v = self._stat_threshold()
        try:
            self.stat_snr_pos.set(self._snr_to_pos(v))
        except tk.TclError:
            pass
        self.stat_snr_txt.set(f"{v:g}")
        if self._stat_rows and not self._stat_busy:
            self._stat_render_later(40)


    def _stat_channels(self):
        """统计可用的通道：有 IMU 就用 IMU 各轴，否则用单通道（应变片 / IMU az）。"""
        if self._avail_imu:
            return [(c, IMU_TITLES[c]) for c in self._avail_imu]
        return [("raw", self._strain_name())]


    def _stat_default_channel(self):
        """默认通道：按本项目的惯例，AY 优先，其次 AZ（贴散热片看 AY，底部看 AZ）。"""
        chans = [c for c, _ in self._stat_channels()]
        for prefer in ("ay", "az", "ax", "gy", "gz", "gx", "raw"):
            if prefer in chans:
                return prefer
        return chans[0] if chans else "raw"


    def _stat_fill_channels(self):
        """按本文件实际有的通道重建下拉框。"""
        chans = [c for c, _ in self._stat_channels()]
        self._stat_chans = chans
        try:
            self.stat_ch_combo.configure(values=chans)
            cur = self.stat_ch_var.get()
            self.stat_ch_var.set(cur if cur in chans
                                 else self._stat_default_channel())
        except tk.TclError:
            pass


    def _stat_on_ch(self, _event=None):
        """换轴：只重画，不重算。

        指标在重算时已经把文件里**所有**轴一次算完了（`_stat_worker` 里
        `for ch in chans`），所以换轴只是换一列数字来看，立刻出图；
        公式（计算页的表达式）仍然用计算页那一份，只把轴代进去。

        顺手把 `_stat_ch_user` 立起来：从这一刻起统计页的轴由用户说了算，
        `_calc_to_stat` 不再跟着计算页的轴把它改回去。
        """
        self._stat_ch_user = True
        if not self._stat_rows or self._stat_busy:
            return
        if self._stat_view_mode() == "freq":
            # 「对消频段」的找线结果是按通道算的，换通道必须重算（别的视图不用）
            self._stat_go()
            return
        self._stat_render()


    # ---------------- 统计页：后台计算 ----------------

    def _stat_key_for(self, prm=None):
        """参数指纹：只有这些变了才需要重算（阈值 / 统计量 / 对齐都不用）。"""
        prm = prm or self._stat_params()
        bb = prm.get("by_block")
        if bb:
            # 文件记录频点：口径就是「块下标 → 公式」这张表本身；
            # 表达式框跟着当前块变只是显示，不该让统计反复重算。
            return (id(self.log), "by_block",
                    tuple(sorted((int(k), str(v)) for k, v in bb.items())),
                    prm["tail"], prm["capb"], prm.get("npt", 0),
                    prm.get("trim", 0), prm.get("cut", 0),
                    prm.get("metric_win", 0),
                    bool(prm.get("lines")), prm.get("lines_ch", ""),
                    prm.get("rhead", RATIO_HEAD),
                    prm.get("rwin", RATIO_WIN))
        bp = prm.get("by_point")
        if bp:
            # 按坐标自适应时口径就是「测点 → 公式」这张表本身；
            # 表达式框跟着当前测点变只是显示，不该让统计反复重算。
            return (id(self.log), "by_point",
                    tuple(sorted((str(k), str(v)) for k, v in bp.items())),
                    prm["tail"], prm["capb"], prm.get("npt", 0),
                    prm.get("trim", 0), prm.get("cut", 0),
                    prm.get("metric_win", 0),
                    bool(prm.get("lines")), prm.get("lines_ch", ""),
                    prm.get("rhead", RATIO_HEAD),
                    prm.get("rwin", RATIO_WIN))
        chain = prm.get("chain")
        if chain:
            ops = tuple((str(k), round(float(f), 6),
                         None if p is None else round(float(p), 6))
                        for k, f, p in chain)
        else:
            pairs = prm.get("notches") or [(prm["f0"], prm["q"])]
            ops = tuple(("notch", round(float(a), 6), round(float(b), 6))
                        for a, b in pairs)
        return (id(self.log), ops, prm["tail"], prm["smooth"],
                prm.get("expr") or "",
                prm["capb"], prm.get("npt", 0), prm.get("trim", 0),
                prm.get("cut", 0), prm.get("metric_win", 0),
                # 「对消频段」视图的找线结果是按通道算的，换通道要重算
                bool(prm.get("lines")), prm.get("lines_ch", ""),
                # 「动态阈值」的 head / 基线窗改了也要重算
                prm.get("rhead", RATIO_HEAD), prm.get("rwin", RATIO_WIN))


    def _stat_go(self, force=False):
        """开始统计。参数没变就直接重画，变了才起后台线程重算。"""
        if self.log is None:
            self._stat_draw_msg("请先打开文件（Ctrl+O）")
            return
        self._stat_sync_file_threshold()
        prm = self._stat_params()
        key = self._stat_key_for(prm)
        if (not force) and key == self._stat_key and self._stat_rows:
            self._stat_render()
            return
        self._stat_fill_channels()
        self._stat_token += 1
        self._stat_busy = True
        self._stat_rows = []
        self._stat_key = None
        self._stat_set_prog(f"计算中… 0/{self.log.n_blocks}")
        self._stat_draw_msg("计算中…\n每块按计算页的公式算一遍，信号取后 5% 最大值，噪声用文件记录的 notch_noise，块多时要几秒")
        threading.Thread(target=self._stat_worker,
                         args=(self._stat_token, prm, list(self._stat_chans),
                               key),
                         daemon=True, name="stat-metrics").start()
        self.after(120, self._stat_poll)


    def _stat_worker(self, token, prm, chans, key):
        """后台线程：逐块算指标。只往队列里塞消息，绝不碰 Tk 控件。"""
        q = self._stat_q
        try:
            log = self.log
            n = log.n_blocks
            rows = []
            # 应变片判据只对「真的有应变片」的格式开；采集记录格式（point）
            # 那一列装的是 IMU az，没有探头抬起的台阶，套这个判据会误杀
            sg_on = (bool(getattr(log, "has_strain", False))
                     and str(getattr(log, "strain_name", "")) == "应变片")
            # 「对消频段」视图：每块多跑一遍自动找线（只看一个通道，省时间）
            want_lines = bool(prm.get("lines"))
            lch = prm.get("lines_ch") or ""
            # 自动频点陷波：文件记录的按块挑公式（notch_freq_hz 逐块），
            # 老日志扫谱的按测点挑；两者都没有就用统一 expr。
            expr_block = prm.get("by_block") or {}
            expr_map = prm.get("by_point") or {}

            # 抽样：一个测点动辄上千块时全算要几分钟，这里按上限等间隔抽。
            # 先丢掉「计算」里取消勾选的测点，上限只作用在剩下的块上。
            excluded = set(getattr(self, "_calc_excluded", ()) or ())
            todo = [i for i in range(n)
                    if log.block_meta(i).get("point") not in excluded]
            # 测点范围：只算前 npt 个测点（0 = 全部）。按 `log.points` 的顺序
            # （就是「测点」下拉的顺序），后面的测点连盘都不读。
            npt = int(prm.get("npt") or 0)
            if npt > 0:
                keep = {p.get("point") for p in list(log.points)[:npt]}
                todo = [i for i in todo
                        if log.block_meta(i).get("point") in keep]
            capb = int(prm.get("capb") or 0)
            if capb > 0:
                # 抽样单元：普通视图按「测点」，动态阈值按「测点 × 轮次」。
                # 后者必须这样抽 —— 一个测点 192 块按测点抽 20 块，会把 50 轮
                # 抽成 20 轮（linspace 均匀跨过），「每一轮的趋势」就没了。
                # 按 (point, run) 分组后，每一轮都保证有块进来。
                if prm.get("ratio"):
                    def _unit(b):
                        return (b.get("point"), b.get("run"))
                else:
                    def _unit(b):
                        return b.get("point")
                by_unit = {}
                for i in todo:
                    by_unit.setdefault(_unit(log.block_meta(i)), []).append(i)
                if any(len(v) > capb for v in by_unit.values()):
                    todo = []
                    for lst in by_unit.values():
                        if len(lst) <= capb:
                            todo.extend(lst)
                        else:
                            pick = np.linspace(0, len(lst) - 1,
                                               capb).round().astype(int)
                            todo.extend(lst[k] for k in sorted(set(pick)))
                    todo.sort()
            total = len(todo)

            for pos, i in enumerate(todo):
                if token != self._stat_token:
                    return                      # 有更新的任务了，直接退出
                blk = log.block_meta(i)
                bexpr = (expr_block.get(i)
                         or expr_map.get(blk.get("point"))
                         or prm.get("expr"))
                strain, imu = log.load_block(i)

                # 应变片有效性：末端没有离散台阶的整条作废（见 strain_gate）
                # 判据阈值取统计页「判据…」里那一份（默认 1000 / 3 / 6）
                sg = None
                if sg_on and len(strain):
                    sg = strain_gate(np.asarray(strain[:, 2], dtype=float),
                                     self._sg_jump, self._sg_jr, self._sg_flat)

                t = None
                series = {}
                if len(imu):
                    t = np.asarray(imu[:, 1], dtype=float)
                    for ch in chans:
                        if ch == "raw":
                            continue
                        col = imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)]
                        if np.isfinite(col).any():
                            series[ch] = col
                if len(strain) and "raw" in chans:
                    series["raw"] = np.asarray(strain[:, 2], dtype=float)
                    if t is None:
                        t = np.asarray(strain[:, 1], dtype=float)

                fs = _estimate_fs(t) if t is not None else None
                filt = _make_filters(fs) if fs else None
                # 起始点 / 截断点（V36 两种口径）：
                #   默认 —— 这段是**对消的拟合段**：指标仍按整块算，
                #           只有 cancel / auto 在这段里找线、拟合幅相，
                #           减的时候减整块（和计算页左图一致）。
                #   勾了「指标也只算这段」—— 老口径：数据被截，指标只算这段。
                trim = int(prm.get("trim") or 0)
                keep = int(prm.get("cut") or 0)
                metric_win = bool(prm.get("metric_win"))
                if metric_win:
                    # 老口径：先砍前 N 点，再在剩下的里取末尾 M 点
                    if trim > 0 and t is not None and t.size > trim:
                        t2 = t[trim:] - float(t[trim])
                        trimmed = {}
                        for ch, sig in series.items():
                            arr = np.asarray(sig, dtype=float)
                            trimmed[ch] = arr[trim:] if arr.size > trim else arr
                        series = trimmed
                        t = t2
                    if keep > 0:
                        if t is not None:
                            n_now = t.size
                        else:                       # 没有时间列时看第一个通道
                            n_now = (next(iter(series.values())).size
                                     if series else 0)
                        if n_now > keep:
                            if t is not None:
                                t = t[-keep:] - float(t[-keep])
                            series = {ch: np.asarray(sig, dtype=float)[-keep:]
                                      for ch, sig in series.items()}
                m = {}
                fidx_map = {}
                for ch, sig in series.items():
                    arr = np.asarray(sig, dtype=float)
                    fidx = None
                    fit_win = None
                    if not metric_win:
                        # 拟合段按**这一路自己的点数**算（应变片和 IMU 点数不同）
                        w = _fit_window(arr.size, trim, keep)
                        if w is not None:
                            fidx = np.arange(w[0], w[1])
                            fit_win = (int(w[0]), int(w[1]))
                    fidx_map[ch] = fidx
                    # 2.6.10 口径：按计算页公式算出 y，后 5% 幅值最大 = 信号；
                    # 噪声直接用日志每块记录的 notch_noise（没有才退回前 95% 最大）。
                    m[ch] = formula_metrics(
                        arr, t, fs, expr=bexpr,
                        axis=prm.get("calc_ch") or ch, data=series,
                        tail=prm["tail"], snr_th=prm.get("snr"), filt=filt,
                        chain=prm.get("chain"), notches=prm.get("notches"),
                        f0=prm["f0"], q=prm["q"], fit_win=fit_win,
                        noise_fixed=blk.get("notch_noise"))
                # 「动态阈值」视图：每块多算一遍「峰值 ÷ 底噪」的倍率。
                # 只多一次 base_sub，比能量包络便宜得多；别的视图不算。
                rto = None
                if prm.get("ratio"):
                    rto = {ch: ratio_metrics(sig, prm.get("rhead"),
                                             prm.get("rwin"), prm.get("tail"))
                           for ch, sig in series.items()}
                rows.append(dict(idx=i, point=blk.get("point"),
                                 x=blk.get("x"), y=blk.get("y"),
                                 sample=blk.get("sample"),
                                 run=blk.get("run"), m=m, sg=sg,
                                 ratio=rto,
                                 lines=(auto_lines(np.asarray(series[lch],
                                                              dtype=float), fs,
                                                   fit_idx=fidx_map.get(lch))
                                        if (want_lines and lch in series and fs)
                                        else None),
                                 fs=fs))
                if pos % 8 == 0 or pos == total - 1:
                    q.put(("prog", token, pos + 1, total))
            q.put(("done", token, rows, key))
        except Exception as e:                  # noqa: BLE001
            q.put(("err", token, f"{type(e).__name__}: {e}"))


    def _stat_poll(self):
        """主线程轮询后台进度（Tk 不是线程安全的，只在主线程动控件）。"""
        try:
            while True:
                msg = self._stat_q.get_nowait()
                kind = msg[0]
                if kind == "prog":
                    _, tok, i, n = msg
                    if tok == self._stat_token:
                        self._stat_set_prog(
                            f"计算中… {i}/{n}（{i * 100 // max(n, 1)}%）")
                elif kind == "done":
                    _, tok, rows, key = msg
                    if tok == self._stat_token:
                        self._stat_rows = rows
                        self._stat_key = key
                        self._stat_busy = False
                        self._stat_set_prog(
                            f"完成：{len(rows)} 块 / {self.log.n_blocks} 块")
                        self._stat_render()
                        return
                elif kind == "err":
                    _, tok, txt = msg
                    if tok == self._stat_token:
                        self._stat_busy = False
                        self._stat_set_prog("计算失败")
                        self._stat_draw_msg("统计失败：\n" + txt)
                        return
        except queue.Empty:
            pass
        if self._stat_busy:
            self.after(120, self._stat_poll)


    def _stat_sash_init(self, event=None):
        """首次布局时把分隔条放到 60%：左边留图，右边留表。"""
        if self._stat_sash_done:
            return
        w = event.width if event is not None else 0
        if w < 500:
            return
        self._stat_sash_done = True

        def _place():
            try:
                # tk.PanedWindow 用 sash_place(index, x, y)；ttk 才是 sashpos
                self.stat_body.sash_place(0, int(w * 0.58), 0)
            except Exception:       # noqa: BLE001
                pass

        # 等几何管理把首次布局跑完再放分隔条，否则会被它覆盖回去
        self.after(150, _place)


    def _stat_set_prog(self, text):
        try:
            self.stat_prog.configure(text=text)
        except tk.TclError:
            pass


    # ---------------- 统计页：重绘 ----------------

    def _stat_render_later(self, delay=80):
        """合并短时间内的多次重绘（拖滑块时别每一像素都重画一遍）。"""
        if self._stat_job:
            try:
                self.after_cancel(self._stat_job)
            except tk.TclError:
                pass
        self._stat_job = self.after(delay, self._stat_flush)


    def _stat_flush(self):
        self._stat_job = None
        self._stat_render()


    def _stat_show_ratio_bar(self, on):
        """「动态阈值」那一行参数只在选中该视图时出现，别的视图不占高度。

        上面两行工具栏已经排满了（第二行要 1300 px、实际只有 1120），
        所以这两个参数不能挤进去。
        """
        bar = getattr(self, "stat_ratio_bar", None)
        if bar is None:
            return
        try:
            shown = bool(bar.winfo_ismapped())
            if on and not shown:
                # 插在「公式 / 导出」那一行前面（pack 默认会排到最后，
                # 那就跑到公式行下面去了）
                anchor = getattr(self, "stat_formula", None)
                kw = {"before": anchor.master} if anchor is not None else {}
                bar.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 2), **kw)
            elif not on and shown:
                bar.pack_forget()
        except tk.TclError:
            pass


    def _stat_on_view(self, _event=None):
        """换视图。

        前三种视图共用同一批指标，只重画；「对消频段」要在每块上额外跑
        一遍自动找线（结果不存在行里），所以第一次切过去必须重算一遍。
        """
        self._stat_show_ratio_bar(self._stat_view_mode() == "ratio")
        if self._stat_view_mode() == "freq":
            need = any(r.get("lines") is None for r in (self._stat_rows or []))
            if need or not self._stat_rows:
                self._stat_go()
                return
        if self._stat_view_mode() == "ratio":
            # 倍率是另一套口径（不差分 / 不陷波），切过来第一次必须补算一遍。
            # 走 force：ratio 这个开关不在参数指纹里（切来切去不该反复重算），
            # 所以只能靠「行里有没有 ratio」判断，缺了就得强制算。
            need = any(r.get("ratio") is None for r in (self._stat_rows or []))
            if need or not self._stat_rows:
                self._stat_go(force=True)
                return
        self._stat_render()


    def _stat_on_show(self):
        """切到统计页：没算过就开算；参数被别处改过（比如计算页同步）也重算。"""
        # 页面刚映射时几何尺寸还没落定，等一拍再按实际宽度给公式行折行
        self.after(80, lambda: self._stat_formula_wrap(None))
        if self.log is None:
            self._stat_draw_msg("请先打开文件（Ctrl+O）")
            return
        if self._stat_busy:
            return
        if not self._stat_rows or self._stat_key_for() != self._stat_key:
            self._stat_go()
        else:
            self._stat_render()


    ALIGN_HINTS = {"尾部对齐": "每次采集的末点摆到 0，往左是撞击前多少 ms",
                   "峰值对齐": "每次采集的撞击峰摆到 0",
                   "窗口归一化": "按块内位置 0–100% 摆"}


    def _stat_on_align(self, _event=None):
        """换对齐方式：只重画，不重算（对齐只影响怎么摆，不影响指标）。"""
        try:
            self.stat_align_hint.configure(
                text=self.ALIGN_HINTS.get(self.stat_align_var.get(), ""))
        except tk.TclError:
            pass
        self._stat_render()


    def _stat_on_data_changed(self):
        """主界面换块/换文件：统计页只在可见时重画（不可见就等切过去再说）。"""
        if not getattr(self, "stat_fig", None):
            return
        try:
            visible = str(self.nb.select()) == str(self.page_stat)
        except tk.TclError:
            return
        if not visible:
            return
        # 换了文件 / 计算页换了公式 / 还没算过 → 必须重算，不能只重画，
        # 否则切文件后统计页会停在上一个文件的结果上
        if (not self._stat_rows) or self._stat_key_for() != self._stat_key:
            self._stat_on_show()
            return
        if self.stat_mode_var.get() != "当前测点":
            return          # 全数据点模式与「当前是第几块」无关，不用跟着翻页重画
        self._stat_on_show()


    def _stat_render(self):
        """按当前模式重画整页。"""
        if not getattr(self, "stat_fig", None):
            return
        # 参数行跟着视图走（切文件 / 程序里改视图时也要跟上）
        self._stat_show_ratio_bar(self._stat_view_mode() == "ratio")
        if self.log is None:
            self._stat_draw_msg("请先打开文件（Ctrl+O）")
            return
        self._stat_sync_file_threshold()
        # 换了文件：选中的坐标作废（新文件里同坐标是另一批数据，留着会误导）
        if self._stat_pick and self._stat_pick_log is not self.log:
            self._stat_pick = None
        if self._stat_freq_pick and self._stat_freq_log is not self.log:
            self._stat_freq_pick = None
        ch = self.stat_ch_var.get() or self._stat_default_channel()
        rows, nbad = self._stat_pick_rows(ch)
        if self._stat_view_mode() == "freq":
            # 「对消频段」不按 SNR 过滤：az 是平的（SNR 算不出）也一样有干扰线，
            # 这里要的是「这块减掉了什么频率」，和指标能不能算无关
            rows = [r for r in (self._stat_rows or [])
                    if r.get("lines") is not None]
            nbad = 0
        if self._stat_view_mode() == "ratio":
            # 「动态阈值」同理：倍率算的是「峰值 ÷ 底噪」，块本身过不过 SNR
            # 判据跟它没关系。而且倍率低的点正是要看的那些，不能先被筛掉。
            rows = [r for r in (self._stat_rows or [])
                    if (r.get("ratio") or {}).get(ch) is not None]
            nbad = 0
        point_mode = self.stat_mode_var.get() == "当前测点"
        # SG 视图看「全部记录」（含失效），和「记录范围」无关；
        # 当前测点模式没有热点图，视图下拉是置灰的，不用算
        sgr = (self._stat_sg_rows()
               if (self._stat_view_mode() == "sg" and not point_mode) else [])
        if not rows and not sgr:
            if self._stat_busy:
                self._stat_draw_msg("计算中…")
            elif nbad:
                self._stat_draw_msg(
                    f"通道 {ch} 的 {nbad} 条记录全部因应变片失效被剔除\n"
                    f"把「记录范围」切到「全部记录」可以看全量")
            elif not self._stat_rows and self._calc_excluded:
                self._stat_draw_msg(
                    "参与计算的测点都被勾掉了\n"
                    "在测点下拉里把勾去掉即可重新算上")
            else:
                self._stat_draw_msg(
                    f"通道 {ch} 没有可用数据\n"
                    f"（本文件有 {len(self._stat_rows)} 块记录）")
            return
        th = self._stat_threshold()
        self._stat_formula_text(ch)
        # 对齐只影响「当前测点」左侧那张波形叠加图；
        # 全数据点模式下面是柱状图，没有叠加，置灰免得白拖
        try:
            self.stat_align_cb.configure(
                state="readonly" if point_mode else "disabled")
            self.stat_align_hint.configure(
                text=(self.ALIGN_HINTS.get(self.stat_align_var.get(), "")
                      if point_mode else "（只在「当前测点」模式用）"))
        except (AttributeError, tk.TclError):
            pass
        # 「视图」只决定全数据点那张图看什么，当前测点模式没有热点图，置灰
        try:
            self.stat_view_cb.configure(
                state="disabled" if point_mode else "readonly")
        except (AttributeError, tk.TclError):
            pass
        if point_mode:
            self._stat_render_point(rows, ch, th, nbad)
        else:
            self._stat_render_grid(rows, ch, th, nbad, sgr)


    def _stat_formula_wrap(self, event=None):
        """公式那一行按剩余宽度换行。

        这一行是「一条表达式 + 噪声 / 撞击峰 / SNR 三段说明」，长度随公式变，
        1440 宽的窗口就已经差 40 px 了（右边的「导出 CSV」「完成：n/m 块」会被切）。
        这里按 label 实际拿到的宽度设 wraplength：宽了单行，窄了折两行，
        一个字的说明都不丢。改幅小于 12 px 就不动，避免和 <Configure> 互相触发。
        """
        lbl = getattr(self, "stat_formula", None)
        if lbl is None:
            return
        try:
            # 不能拿 lbl.winfo_width() 当可用宽度：label 是按 reqwidth 摆的，
            # 而 reqwidth 又由 wraplength 决定 —— 用它等于自己咬自己，
            # 每缩一次窗口 wrap 就小一圈，最后折成一堆窄行（实测会一路缩到
            # 228 px）。改成「父行宽度 − 右侧兄弟的宽度」，两个数都和 label
            # 无关，来回缩放能稳定回到同一个值。
            par = lbl.master
            used = 0
            for w in par.pack_slaves():
                if w is lbl:
                    continue
                # 取 req 和实宽的较大者：pack 会把右侧控件压窄，只看实宽
                # 会少算，wrap 偏大一点就被右边缘切掉。
                used += max(w.winfo_reqwidth(), w.winfo_width())
            base = (event.width if event is not None and event.width > 60
                    else par.winfo_width())
            avail = base - used - 16
            if avail <= 60:
                # 首帧还没排版，退回行宽估算
                avail = max(0, (event.width if event is not None else 0) - 280)
            if avail <= 60:
                return
            want = max(160, int(avail) - 4)
            cur = int(float(lbl.cget("wraplength") or 0))
            if abs(cur - want) > 12:
                lbl.configure(wraplength=want)
        except (tk.TclError, ValueError, TypeError):
            pass
        except (tk.TclError, ValueError, TypeError):
            pass


    def _stat_expr_for(self, ch, expr, calc_ch):
        """把计算页公式里的「轴」换成统计页当前选的轴，其余原样保留。

        2.6.6 起统计页按公式原文 eval（`formula_metrics`），单轴公式的轴会被
        换成当前通道的数据；这里只是让显示的公式跟着一致（选 AZ 时显示
        notch(az, …) 而不是 notch(ay, …)）。多轴公式（az - ax）不改 ——
        它是拿各轴的真值算的，换轴名反而会显示歪。

        只替换作为独立标识符出现的轴名；没引到或 ch 是 raw 时原样返回。
        """
        if not expr or ch == "raw" or not calc_ch or ch == calc_ch:
            return expr
        chans = set(IMU_CHANNELS) | {"raw"}
        used = {t for t in re.findall(r"[A-Za-z_]\w*", expr) if t in chans}
        if len(used) != 1:
            return expr
        try:
            return re.sub(r"\b" + re.escape(str(calc_ch)) + r"\b",
                          lambda _m: ch, expr)
        except re.error:
            return expr


    def _log_has_block_notch(self):
        """日志里是不是记着固件每块扫出的频点（notch_freq_hz）。

        只抽查开头几十块 —— 有这个字段就说明「按块取频点」才是本该用的口径，
        统计页若退成单一公式必须说出来，不能让成功率悄悄掉几格。
        """
        log = getattr(self, "log", None)
        if log is None:
            return False
        try:
            n = int(getattr(log, "n_blocks", 0) or 0)
        except Exception:                   # noqa: BLE001
            return False
        for i in range(min(n, 64)):
            try:
                blk = log.block_meta(i)
            except Exception:               # noqa: BLE001
                continue
            if isinstance(blk, dict) and blk.get("notch_freq_hz"):
                return True
        return False

    def _stat_formula_text(self, ch):
        """灰色那行：直接显示**计算页**的公式（统计页不自己拼、也不让改）。

        统计页只负责「怎么判」（尾段、阈值）和「抽多少块」，
        公式原文全部以计算页为准。

        通道在统计页是可以换的（`_stat_on_ch`）：换了轴以后，这里把公式里的
        轴名换成当前选的轴再显示 —— 不然选着 AZ 却写着 notch(ay, …)，看着像没生效。
        除轴以外的部分（公式其余字符）一个字都不改。

        整行的结构固定两段：**计算页公式原文** + 「噪声 / 撞击峰 / SNR」三句判据解释。
        公式后面不加任何注脚（多级陷波也不加），公式长什么样就显示什么样。
        """
        prm = self._stat_params()
        calc = getattr(self, "_calc_prm", None)
        name = ch.upper() if ch != "raw" else self._strain_name()
        bb = prm.get("by_block") or (calc or {}).get("by_block") or {}
        bp = prm.get("by_point") or (calc or {}).get("by_point") or {}
        if bb:
            head = (f"公式（计算页）：自动频点陷波 · 按块用文件记录的 3 个频点"
                    f"（{len(bb)} 块 / {len(set(bb.values()))} 种公式；当前轴 {name}）")
        elif bp:
            head = (f"公式（计算页）：自动频点陷波 · 按坐标自适应"
                    f"（{len(bp)} 个测点各用本测点主峰频点；当前轴 {name}）")
        elif calc and calc.get("expr"):
            expr = self._stat_expr_for(ch, calc["expr"], calc.get("ch"))
            head = f"公式（计算页）：{expr}"
            if expr != calc["expr"]:
                head += f"（轴 → {name}）"
            if self._log_has_block_notch():
                head += ("　⚠ 所有块共用这一条公式 —— 文件里每块都记了 3 个频点，"
                         "点计算页「自动频点陷波」恢复按块口径")
        else:
            head = (f"公式（计算页）：还没设 → 暂用默认 "
                    f"notch({name}, {prm['f0']:g}, {prm['q']:g})")
            if self._log_has_block_notch():
                head += ("　⚠ 文件里每块都记了 3 个频点，"
                         "点计算页「自动频点陷波」按块算")
        # 这一段**只放公式原文 + 判据解释**（10-31 用户要求）：多级陷波时
        # 不要再追加「［实际陷波 …］」之类的注脚，公式长什么样就写什么样，
        # 后面固定跟「噪声 / 撞击峰 / SNR」三句说明。
        # 「动态阈值」视图比的是倍率、不走计算页公式，这一行跟着换口径，
        # 否则会拿 SNR 的三句说明去理解倍率（11-06 用户报的问题）。
        if self._stat_view_mode() == "ratio":
            # 这一行故意写短：它和右边「导出 CSV / 完成 n/m 块」共用一行，
            # 1000 宽的窗口只有 450 px 出头，写全「单次 = …　综合 = …」会被切。
            # 单次 / 综合的说明已经写在两张图的标题里，这里只留计算公式。
            txt = (f"倍率 = 峰值 / 底噪"
                   f"　　底噪 = max((前 {prm['rhead']} 点 − 中位)²)"
                   f"　　峰值 = max({prm['rwin']:g} 点基线后² 的最后 "
                   f"{prm['tail']:g}%)")
        else:
            txt = (f"{head}"
                   f"　　噪声 = 文件记录的 notch_noise（无则 max(|y| 前 {100 - prm['tail']:g}%)）"
                   f"　　撞击峰 = max(|y| 后 {prm['tail']:g}%)"
                   f"　　SNR = 撞击峰 / 噪声")
        try:
            self.stat_formula.configure(text=txt)
            # 换文本会让 reqwidth 变，但此时还没重排；排到空闲再按新宽度折行。
            # 页面首次映射时父容器宽度还是 1，空闲回调会提前返回，所以再补
            # 一次 120 ms 后的重排，保证不会停在 wraplength=0 把尾字裁掉。
            self.stat_formula.after_idle(
                lambda: self._stat_formula_wrap(None))
            self.after(120, lambda: self._stat_formula_wrap(None))
        except tk.TclError:
            pass


    def _stat_draw_msg(self, text):
        fig = self.stat_fig
        fig.clear()
        ax = fig.add_subplot(111)
        ax.set_axis_off()
        ax.text(.5, .5, text, ha="center", va="center", fontsize=11,
                color="#888888", transform=ax.transAxes, linespacing=1.6)
        self.stat_canvas.draw_idle()


    # ---- 全数据点模式 ----

    def _stat_render_grid(self, rows, ch, th, nbad=0, sgr=None):
        fig = self.stat_fig
        fig.clear()
        if self._stat_view_mode() == "sg" and not sgr:
            # 没有应变片列（point 格式那一列装的是 az）就没有体检可看
            self._stat_draw_msg(
                "本文件没有应变片数据，画不出 SG 视图\n"
                "SG 视图要有「应变片」那一列（采集记录格式里那列是 az，不算）")
            return
        if not self._stat_grid_figure(fig, rows, ch, th, nbad, rows_all=sgr):
            self._stat_draw_msg("本文件没有网格坐标（扁平记录）\n"
                                "请把「模式」切到「当前测点」")
            return
        self.stat_canvas.draw_idle()
        if self._stat_view_mode() == "freq":
            # 对消频段：右边给频段汇总；点阵图上点过就是该测点的频段分布
            self._stat_fill_freq_table(rows, ch)
            return
        if self._stat_view_mode() == "ratio":
            # 动态阈值：点过格子就是该测点逐轮，没点就是按 K 排序的汇总
            if self._stat_pick and self._stat_fill_ratio_pick(
                    rows, ch, self._stat_pick[0], self._stat_pick[1]):
                return
            self._stat_fill_ratio_table(rows, ch, th)
            return
        sg_view = (self._stat_view_mode() == "sg" and sgr)
        # 点了格子 → 右侧换成「这个测点所有块的分布」；没点就是按测点汇总。
        # 点到的坐标在这个文件里找不到（换了文件）时自动退回汇总，不用手工清。
        if self._stat_pick and self._stat_fill_pick_table(
                rows, ch, th, nbad, sg_rows=sgr if sg_view else None):
            return
        if sg_view:
            self._stat_fill_sg_table(sgr)
        else:
            self._stat_fill_grid_table(rows, ch, th, nbad)


    # ---- 「动态阈值」视图（倍率 / 比例） ----

    RUN_AUTO = "自动（最后一轮）"


    def _stat_ratio_table(self, rows, ch):
        """把逐块倍率整理成「轮 × 测点」：单次（某一轮）与综合（全部轮次）。

        V49 口径（2026-11-07 用户指定：**不再归一化**）：

        1. **同一轮同一测点的多块先取聚合**（中位 / 均值，看「聚合」下拉）。
           同一次调平里同一个点撞了 3~6 次，速度、阈值都一样，先合成一个数
           —— 这就是「这一次调平、这个点的倍率」`raw_run`。**原始倍率，不做
           任何除法**，10 就是 10，不再压成 0~1。
        2. **综合** = 该测点全部轮次的块合在一起取聚合 → `med`；另给最大值
           `mx`、块数 `n`、跨轮 IQR（各轮倍率的 (q3-q1)/中位）。
        3. `krel` = 该点中位 ÷ 全点中位（≈1 = 中等强度）。**只给「建议阈值」
           用** —— 固件要的是一个相对倍数（阈值 = 基础阈值 × 该比例），不是
           0~1 的归一化；表格里这一列叫「相对强度」。

        返回 dict：
          keys [(x,y)]  pt {(x,y): 测点号}  runs [轮次]
          med / mx / krel / iqr / n     {(x,y): 值}
          level [(轮次, 该轮中位, 该轮最大)]    看整体漂移
          raw_run / cnt_run {轮次: {(x,y): 值}}  单次图就是 raw_run[轮次]
          vals {(x,y): [(轮次, 倍率), ...]}      单点明细用（按文件顺序）
        """
        agg = self.stat_agg_var.get()
        per = {}          # run -> {(x,y): [倍率, ...]}
        allv = {}         # (x,y) -> [(run, 倍率), ...]   全轮合并
        pt = {}
        for r in rows:
            d = (r.get("ratio") or {}).get(ch)
            if not d or not d.get("ok"):
                continue
            x, y = r.get("x"), r.get("y")
            if x is None or y is None:
                continue
            v = float(d.get("ratio", float("nan")))
            if not np.isfinite(v) or v <= 0:
                continue
            kk = (x, y)
            pt.setdefault(kk, r.get("point"))
            per.setdefault(r.get("run"), {}).setdefault(kk, []).append(v)
            allv.setdefault(kk, []).append((r.get("run"), v))

        raw_run, cnt_run, level = {}, {}, []
        for run in sorted(per, key=lambda s: (s is None, s)):
            vals = {}
            for kk, v in per[run].items():
                m = _agg(v, agg)
                if np.isfinite(m) and m > 0:
                    vals[kk] = m
            # 一张「空间分布」图至少要有两个点才谈得上分布
            if len(vals) < 2:
                continue
            raw_run[run] = vals
            cnt_run[run] = {kk: len(per[run][kk]) for kk in vals}
            level.append((run, float(_agg(list(vals.values()), agg)),
                          float(max(vals.values()))))

        keys = sorted({kk for d in raw_run.values() for kk in d})
        MED, MX, KREL, IQR, N = {}, {}, {}, {}, {}
        # 全点基准：每个测点先算自己的中位，再取这些中位的中位（每点等权，
        # 不会因为某个点的块多就把基准拉过去）
        _pm = [_agg([v for _r, v in allv[kk]], agg)
               for kk in keys if kk in allv]
        _base = float(np.median(_pm)) if _pm else float("nan")
        for kk in keys:
            vs = [v for _r, v in allv.get(kk, [])]
            if not vs:
                continue
            MED[kk] = _agg(vs, agg)
            MX[kk] = float(np.max(vs))
            N[kk] = len(vs)
            # 跨轮离散度：拿「每轮这个点的倍率」算，不再用归一化值
            rv = np.asarray([raw_run[r][kk] for r in raw_run
                             if kk in raw_run[r]], dtype=float)
            rv = rv[np.isfinite(rv)]
            if rv.size > 2:
                q1, q3 = np.percentile(rv, [25, 75])
                m = float(np.median(rv))
                IQR[kk] = (q3 - q1) / m if m else float("nan")
            if np.isfinite(_base) and _base > 0:
                KREL[kk] = MED[kk] / _base

        return dict(keys=keys, pt=pt, runs=[r for r in raw_run],
                    med=MED, mx=MX, krel=KREL, iqr=IQR, n=N,
                    level=level, agg=agg,
                    raw_run=raw_run, cnt_run=cnt_run, vals=allv)


    @staticmethod
    def _ratio_grid(tb, key):
        """{(x,y): 值} → (xs, ys, 矩阵, 块数矩阵)。

        `key` 可以是 tb 里的名字（"med" / "raw" …），也可以直接传一个
        {(x,y): 值} 字典 —— 「单次」图就是拿 `raw_run[轮次]` 这样传的。
        """
        xs = sorted({k[0] for k in tb["keys"]})
        ys = sorted({k[1] for k in tb["keys"]})
        d = tb[key] if isinstance(key, str) else (key or {})
        A = np.full((len(ys), len(xs)), np.nan)
        C = np.zeros((len(ys), len(xs)), dtype=int)
        for (x, y), v in d.items():
            if x not in xs or y not in ys:
                continue
            i, j = ys.index(y), xs.index(x)
            A[i, j] = v
            C[i, j] = tb["n"].get((x, y), 0)
        return xs, ys, A, C


    def _stat_cur_run(self, runs):
        """当前选中的那一轮：下拉填的是「第 N 次」，找不到就退回最后一轮。"""
        var = getattr(self, "stat_run_var", None)
        s = str(var.get()) if var is not None else ""
        m = re.match(r"第\s*(-?[\d.]+)\s*次", s)
        if m:
            want = float(m.group(1))
            for r in runs:
                if r is not None and abs(float(r) - want) < 1e-9:
                    return r
        return runs[-1] if runs else None


    def _stat_fill_run_combo(self, runs):
        """「本轮」下拉：选项跟着文件里的轮次走，当前值不在列表里就回到自动。"""
        cb = getattr(self, "stat_run_cb", None)
        if cb is None:
            return
        vals = [self.RUN_AUTO] + [f"第 {r:g} 次" for r in runs if r is not None]
        try:
            if list(cb.cget("values")) != vals:
                cb.configure(values=vals)
            if self.stat_run_var.get() not in vals:
                self.stat_run_var.set(vals[0])
        except tk.TclError:
            pass


    def _stat_ratio_figure(self, fig, rows, ch, nbad=0):
        """动态阈值视图：上「单次」、下「综合」，两张都是原始倍率。

        V49（2026-11-07）：**不再归一化**，只留两张图。
        V49.1（2026-11-08）：由 1×2 横排改成 **2×1 上下叠**。横排时统计页
        左栏只有 600~700 px，两张图各剩 300 px 出头，整块图区被拉成一条横向
        长带，格子挤、色标还互相压；上下叠之后每张图都能占满左栏宽度，
        5×5 的格子反而更宽裕（项目里「热床差值」页早就验证过这个结论）。

          上 单次 —— 下拉「本轮」选第几次调平。同一次调平、同一个速度、
                    同一个阈值下，各个测点撞出来的倍率。看它跟位置相不相关。
          下 综合 —— 全部轮次的块合并后，每个点的中位倍率。看整体规律。

        两张都是原始倍率（十几到一百多的量级），**不再除以本轮最大值**，
        所以各自按自己的范围上色：综合是几十轮的中位，峰谷被平均掉，范围
        天然比单次窄。跨图比颜色没意义，要比就看格子里的数字。
        """
        tb = self._stat_ratio_table(rows, ch)
        self._stat_fill_run_combo(tb["runs"])
        if not tb["keys"]:
            return False
        xs = sorted({k[0] for k in tb["keys"]})
        ys = sorted({k[1] for k in tb["keys"]})
        run = self._stat_cur_run(tb["runs"])
        _, _, A1, _ = self._ratio_grid(tb, tb["raw_run"].get(run, {}))
        _, _, A2, _ = self._ratio_grid(tb, tb["med"])
        if fig is getattr(self, "stat_fig", None):
            self._stat_heat_axes = []

        # 上下叠放后只剩一条右边界，不存在「左图色标压右图 Y 标签」的问题；
        # 但左边界要留够 Y 轴标签，两图之间要留够「上图 x 标签 + 下图标题」。
        try:
            fig_px = float(fig.get_size_inches()[0]) * float(fig.dpi)
            fig_py = float(fig.get_size_inches()[1]) * float(fig.dpi)
        except (AttributeError, TypeError, ValueError):
            fig_px, fig_py = 1000.0, 700.0
        wide = fig_px >= 900.0
        # 上下叠放后每张图独占整行宽度，600 px 的画布也放得下完整标题；
        # 以前 1×2 并排时每张只剩 300 px，才需要 900 px 以上才敢写全。
        long_title = fig_px >= 560.0
        # 小窗口（1000×700）时画布只有 ~380×400：两张图上下叠，高度各剩
        # 150 px 出头，X/Y 轴标签很容易顶到画布边缘被切。矮画布多留上下、
        # 压紧图间距；窄画布左边多让一点给「Y (mm)」。
        short = fig_py < 560.0
        narrow = fig_px < 520.0
        left = 0.14 if narrow else (0.082 if wide else 0.115)
        right = 0.905 if narrow else 0.915
        top = 0.900 if short else 0.925
        bottom = 0.115 if short else 0.078
        hspace = 0.46 if short else 0.58

        gs = _mpl.GridSpec(2, 1, figure=fig,
                      left=left, right=right, top=top, bottom=bottom,
                      hspace=hspace, height_ratios=[1, 1])
        ax1 = fig.add_subplot(gs[0, 0])
        ax2 = fig.add_subplot(gs[1, 0])

        def _span(A):
            f = A[np.isfinite(A)]
            if not f.size:
                return float("nan"), float("nan"), 0
            return float(f.min()), float(f.max()), int(f.size)


        # 左：单次（选中的那一次调平）
        lo1, hi1, n1 = _span(A1)
        rlab = (f"第 {run:g} 次调平" if run is not None else "无轮次信息")
        if n1:
            t1 = (f"单次 · {rlab}　倍率 {lo1:.1f} ~ {hi1:.1f}（{n1} 点）"
                  if long_title else f"单次 {rlab}")
            self._stat_heat(ax1, xs, ys, A1, None, t1, "RdYlBu_r",
                            vmin=lo1, vmax=hi1, fmt=lambda v: f"{v:.0f}")
        else:
            ax1.clear()
            ax1.set_axisoff()
            ax1.text(.5, .5, "这一轮没有可用数据\n换一次调平看看",
                     ha="center", va="center", fontsize=9, color="#888888",
                     transform=ax1.transAxes, linespacing=1.6)

        # 右：综合（全部轮次）
        lo2, hi2, n2 = _span(A2)
        nrun = len(tb["runs"])
        t2 = (f"综合 · 全部 {nrun} 轮中位　倍率 {lo2:.1f} ~ {hi2:.1f}"
              f"（{n2} 点）" if long_title else f"综合 {nrun} 轮")
        if n2:
            self._stat_heat(ax2, xs, ys, A2, None, t2, "RdYlBu_r",
                            vmin=lo2, vmax=hi2, fmt=lambda v: f"{v:.0f}")
        else:
            ax2.clear()
            ax2.set_axisoff()
            ax2.text(.5, .5, "没有可画的数据", ha="center", va="center",
                     fontsize=9, color="#888888", transform=ax2.transAxes)
        return True


    def _stat_fill_ratio_table(self, rows, ch, th):
        """右侧汇总：按综合倍率（中位）从大到小排。

        列口径（V49，**不归一化**）：
          中位倍率 / 最大倍率  —— 该点全部轮次的所有块合在一起算
          跨轮 IQR %          —— 各轮这个点倍率的 (q3-q1)/中位，越小越稳
          建议阈值            —— 基础阈值 × (该点中位 ÷ 全点中位)，比例限
                                 0.5~2；这是固件要的那个相对倍数，不是归一化
        """
        tb = self._stat_ratio_table(rows, ch)
        if not tb["keys"]:
            return False
        base = float(th)
        heads = ["测点", "X", "Y", "块数", "中位倍率", "最大倍率",
                 "跨轮IQR", "建议阈值"]
        widths = [44, 38, 38, 42, 66, 66, 60, 74]
        body = []
        for kk in sorted(tb["keys"],
                         key=lambda k: -(tb["med"].get(k) or 0)):
            med = tb["med"].get(kk, float("nan"))
            mx = tb["mx"].get(kk, float("nan"))
            krel = tb["krel"].get(kk, float("nan"))
            iq = tb["iqr"].get(kk, float("nan"))
            # K(相对) 夹在 [RATIO_K_MIN, RATIO_K_MAX] 再乘基础阈值：弱耦合点
            # （0.5 那种）不能把阈值一路压到噪声里去，否则天天误触发
            kc = (min(max(krel, RATIO_K_MIN), RATIO_K_MAX)
                  if np.isfinite(krel) else float("nan"))
            # 越偏离 1（全点中位）越红：偏强要防误触发，偏弱要防漏触发
            dev = abs(krel - 1.0) if np.isfinite(krel) else 0.0
            tag = "g" if dev <= 0.15 else ("y" if dev <= 0.35 else "r")
            body.append(((
                tb["pt"].get(kk, ""), _fnum(kk[0], 0), _fnum(kk[1], 0),
                tb["n"].get(kk, 0), _fnum(med, 1), _fnum(mx, 1),
                "—" if not np.isfinite(iq) else f"{iq * 100:.0f}%",
                _fnum(base * kc, 2),
            ), tag))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("ratio")
        try:
            self.stat_tbl_title.configure(
                text=f"按综合倍率从大到小（{len(body)} 个点）"
                     f"　中位/最大 = 全部 {len(tb['runs'])} 轮合并"
                     f"　建议阈值 = {base:g} × 相对强度"
                     f"（限 {RATIO_K_MIN:g}~{RATIO_K_MAX:g}）"
                     f"　点格子看逐轮")
        except tk.TclError:
            pass
        return True


    def _stat_fill_ratio_pick(self, rows, ch, x, y):
        """点中热点图上的格子 → 这个测点逐轮的倍率。

        V49：不再有归一化列。只列 轮次 / 倍率 / 块数——这一列就是「单次图」
        里该格子在每一次调平时的原始值，按大小排序，最大最小一眼看到。
        """
        tb = self._stat_ratio_table(rows, ch)
        kk = (x, y)
        if kk not in tb["med"]:
            return False
        heads = ["第几次", "倍率", "块数"]
        widths = [66, 78, 56]
        items = [(tb["raw_run"][run][kk], run) for run in tb["runs"]
                 if kk in tb["raw_run"].get(run, {})]
        # 再点同一格翻转排序方向（和别的视图一致）
        _desc = bool(getattr(self, "_stat_pick_desc", True))
        base = float(tb["med"].get(kk, float("nan")) or float("nan"))
        items.sort(key=lambda t: -t[0] if _desc else t[0])
        body = []
        for rv, run in items:
            # 跟本点中位比：高 15% 以上标红、低 15% 以下标绿，中间黄
            d = (rv / base - 1.0) if np.isfinite(base) and base > 0 else 0.0
            body.append(((
                "—" if run is None else f"{run:g}",
                _fnum(rv, 1),
                tb["cnt_run"][run].get(kk, 0),
            ), "r" if d > 0.15 else ("g" if d < -0.15 else "y")))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("ratiopick")
        iq = tb["iqr"].get(kk, float("nan"))
        try:
            self.stat_tbl_title.configure(
                text=f"测点 ({x:g}, {y:g}) 逐轮　综合中位 = {base:.1f}"
                     f"（跨轮 IQR "
                     f"{'—' if not np.isfinite(iq) else f'{iq * 100:.0f}%'}）"
                     f"　按倍率从大到小")
        except tk.TclError:
            pass
        return True


    # ---- 「对消频段」视图的公共小工具 ----

    @staticmethod
    def _freq_clusters(freqs):
        """把一串频率按 `SCAN_MERGE_HZ` 聚成频段。

        返回 [(中心 Hz, [f...]), ...]，按根的条数从多到少。
        聚类不能按整数 round：实测 250 Hz 那根会漂 ±1 Hz，round 会把
        249 / 250 劈成两簇，看着像两根不同的线。
        """
        cl = []
        for f0 in sorted(float(x) for x in freqs):
            for c in cl:
                if abs(f0 - float(np.mean(c))) <= SCAN_MERGE_HZ:
                    c.append(f0)
                    break
            else:
                cl.append([f0])
        out = [(float(np.mean(c)), c) for c in cl]
        out.sort(key=lambda t: -len(t[1]))
        return out


    @staticmethod
    def _stat_freq_dom(row):
        """一块的主导噪声频点：lines 里峰/谱底最高的那根。返回 (f, ratio) 或 None。

        用户口径「基本最大的噪声频点就行」—— 每块只留最显眼的一根，
        一堆弱线不掺进来，平面图和分布表才看得清。
        """
        ls = row.get("lines") or []
        if not ls:
            return None
        f0, ratio, _amp = max(ls, key=lambda t: float(t[1]))
        return float(f0), float(ratio)


    def _stat_freq_cells(self):
        """按坐标归并**每块的全部干扰线**：{(x, y): [块, ...]}。

        每个块记成::

            {"sample": 第几次采样, "idx": 块下标,
             "dom":    (主导频率, 峰/谱底),      # 平面图按它上色
             "lines":  [(f, 峰/谱底), ...]}       # 这一块所有过判据的线

        V37 之前这里只存「每块最强的那一根」，点开坐标只能看到各块的主导频段，
        同一个点还有哪些别的干扰线完全看不到 —— 用户要的正是后者，所以全存。

        返回 (cells, skipped)：skipped = 没有坐标 / 一根线都没找到的块数。
        """
        cells = {}
        skipped = 0
        for r in (self._stat_rows or []):
            ls = r.get("lines")
            if ls is None:
                continue
            x, y = r.get("x"), r.get("y")
            if x is None or y is None or not ls:
                skipped += 1
                continue
            try:
                lines = [(float(f), float(rt)) for f, rt, _a in ls]
            except (TypeError, ValueError):
                skipped += 1
                continue
            f0, r0 = max(lines, key=lambda t: t[1])
            cells.setdefault((float(x), float(y)), []).append(
                {"sample": r.get("sample"), "idx": r.get("idx"),
                 "dom": (f0, r0), "lines": lines})
        return cells, skipped


    def _stat_freq_band_of(self, f, bands):
        """频率 f 落在哪个频段（bands 是 `_freq_clusters` 的结果）。

        先按成员表精确命中（聚类可能把 123~140 连成一段，用中心距离会分错），
        实在找不到再退回最近中心。
        """
        for k, (_c, members) in enumerate(bands):
            if f in members:
                return k
        centers = [c for c, _m in bands] or [0.0]
        return int(np.argmin([abs(float(f) - c) for c in centers]))


    def _stat_freq_point_rows(self, blocks):
        """一个坐标的全部块 → 频段分布行，**含每块的所有线**。

        返回 [(中心 Hz, 块数, 主导块数, 峰/谱底中位, [第几次采样...]), ...]，
        按「块数 → 主导块数」从多到少。块数 = 有多少块出现过这个频段。
        """
        allf = [f for b in blocks for f, _r in b["lines"]]
        bands = self._freq_clusters(allf)
        out = []
        for c, members in bands:
            hit = [b for b in blocks
                   if any(f in members for f, _r in b["lines"])]
            dom = [b for b in blocks if b["dom"][0] in members]
            ratios = [r for b in hit for f, r in b["lines"] if f in members]
            samples = sorted(b["sample"] for b in hit
                             if b.get("sample") is not None)
            out.append((float(c), len(hit), len(dom),
                        float(np.median(ratios)) if ratios else 0.0, samples))
        out.sort(key=lambda t: (-t[1], -t[2], t[0]))
        return out


    def _stat_freq_have(self):
        """当前这批行里「跑过自动找线」的那些块（lines 为 None 的不算）。"""
        return [r for r in (self._stat_rows or [])
                if r.get("lines") is not None]


    def _stat_on_freq_click(self, event):
        """平面图上点一个坐标 → 右侧表切成「这个坐标的噪声频点分布」。

        找最近的格子（和热点图一个点法）。再点同一个格子 = 取消，
        回到全局频段汇总。
        """
        if self._stat_view_mode() != "freq":
            return
        ax = getattr(self, "_stat_freq_ax", None)
        if ax is None or event.inaxes is not ax:
            return
        if event.xdata is None or event.ydata is None:
            return
        xs = getattr(self, "_stat_freq_xs", None)
        ys = getattr(self, "_stat_freq_ys", None)
        if not xs or not ys:
            return
        try:
            j = int(round(float(event.xdata)))
            i = int(round(float(event.ydata)))
        except (TypeError, ValueError):
            return
        j = min(max(j, 0), len(xs) - 1)
        i = min(max(i, 0), len(ys) - 1)
        pick = (xs[j], ys[i])
        old = self._stat_freq_pick
        if (old and self._stat_freq_log is self.log
                and abs(old[0] - pick[0]) < 1e-6
                and abs(old[1] - pick[1]) < 1e-6):
            self._stat_freq_pick = None       # 再点一下 = 取消
        else:
            self._stat_freq_pick = pick
            self._stat_freq_log = self.log
        self._stat_render()


    def _stat_freq_figure(self, fig, rows, ch, nbad=0):
        """「噪声频点」视图（V37）：热床平面 + 频段覆盖柱。

        和 SNR 热点图同一个坐标系（X × Y 一格一个测点）：

          上：每格颜色 = 这个坐标**主导的噪声频段**（每块取峰/谱底最高的
              一根，再取这些频点的中位数）。色标只列**平面图上真用到的**
              频段，一个频段一个颜色 —— 旧版把全局十几个频段全塞进色标，
              一半颜色图上根本没有，看着像随机色块。
              格内两行：主导频率 / 「N块·M段」。M = 这个坐标**所有块的
              所有线**聚出来的频段数，M>1 说明这点除了主导频段还有别的
              干扰线（点开能看全）。
          下：每个频段出现在多少块（按「所有线」算，不只主导），柱子颜色
              跟平面图一致，超过 8 段时其余合成「其他 N 段」。

        点某个格子 → 右侧表列出这个坐标的**全部**频段（不只主导），
        再点一下取消。灰格 = 这个坐标一根干扰线都没找到。
        """
        import matplotlib
        from matplotlib.colors import BoundaryNorm, ListedColormap
        from matplotlib.patches import Rectangle

        cells, skipped = self._stat_freq_cells()
        if not cells:
            ax = fig.add_subplot(111)
            ax.axis("off")
            if skipped and not [r for r in rows if r.get("x") is not None]:
                ax.text(0.5, 0.5,
                        "本文件没有网格坐标（扁平记录），画不出热床平面图\n"
                        "换带 X/Y 坐标的日志，或把「模式」切到「当前测点」",
                        ha="center", va="center", fontsize=11,
                        color="#888888", transform=ax.transAxes,
                        linespacing=1.7)
            else:
                ax.text(0.5, 0.5,
                        "这个视图要重新算一遍才有数据\n（切到本视图会自动开始）",
                        ha="center", va="center", fontsize=12,
                        color="#666666", transform=ax.transAxes)
            return True

        xs = sorted({x for x, _y in cells})
        ys = sorted({y for _x, y in cells})
        # 平面图只按**主导**频点上色（用户口径：每块基本最大的那根就够）
        doms = [b["dom"][0] for lst in cells.values() for b in lst]
        bands = self._freq_clusters(doms)[:16]
        centers = [c for c, _m in bands]

        F = np.full((len(ys), len(xs)), np.nan)        # 主导频率
        BI = np.full((len(ys), len(xs)), -1, dtype=int)  # 落在哪个频段
        NB = np.zeros((len(ys), len(xs)), dtype=int)   # 这个坐标有几块
        NS = np.zeros((len(ys), len(xs)), dtype=int)   # 这个坐标有几段
        for (x, y), lst in cells.items():
            j = xs.index(x)
            i = ys.index(y)
            med = float(np.median([b["dom"][0] for b in lst]))
            F[i, j] = med
            BI[i, j] = self._stat_freq_band_of(med, bands)
            NB[i, j] = len(lst)
            NS[i, j] = len({self._stat_freq_band_of(f, bands)
                            for b in lst for f, _r in b["lines"]})

        # 只有图上真出现的频段才给颜色（色标 = 图例，不多不少）。
        # 按**频率**排，不按块数排：色标从下到上就是低频到高频，
        # 不然同一张图里「颜色顺序」和「频率顺序」对不上，看着像乱配的。
        used = sorted({int(v) for v in BI[BI >= 0]}, key=lambda b: centers[b])
        rank = {b: k for k, b in enumerate(used)}
        K = np.full(F.shape, np.nan)
        for i in range(len(ys)):
            for j in range(len(xs)):
                if BI[i, j] >= 0:
                    K[i, j] = rank[int(BI[i, j])]
        try:
            base = matplotlib.colormaps["turbo"]
        except (AttributeError, KeyError):      # matplotlib < 3.6
            from matplotlib import cm as _cm
            base = _cm.get_cmap("turbo")
        n_used = max(len(used), 1)
        cols = [base(v) for v in np.linspace(0.05, 0.95, max(n_used, 2))][:n_used]

        gs = _mpl.GridSpec(2, 1, figure=fig, height_ratios=[2.5, 1.05],
                      left=0.095, right=0.885, top=0.845, bottom=0.085,
                      hspace=0.46)
        ax1 = fig.add_subplot(gs[0, 0])
        cmap = ListedColormap(cols)
        cmap.set_bad("#e9e9e9")
        norm = BoundaryNorm(np.arange(-0.5, n_used + 0.5, 1.0), n_used)
        ax1.imshow(K, origin="lower", cmap=cmap, norm=norm, aspect="auto",
                   interpolation="nearest")
        ax1.set_xticks(range(len(xs)))
        ax1.set_xticklabels([f"{v:g}" for v in xs],
                            fontsize=8 if len(xs) <= 20 else 5.5)
        ax1.set_yticks(range(len(ys)))
        ax1.set_yticklabels([f"{v:g}" for v in ys],
                            fontsize=8 if len(ys) <= 20 else 5.5)
        ax1.set_xlabel("X (mm)", fontsize=8.5)
        ax1.set_ylabel("Y (mm)", fontsize=8.5)
        ax1.set_title("热床平面：每格主导噪声频段 / 块数·段数"
                      "（灰 = 没找到线）",
                      fontsize=9.5, fontweight="bold")

        # 格内两行：上面主导频率（大），下面「N块·M段」（小）
        big = min(len(xs), len(ys)) <= 8
        fs1 = 10.5 if big else 7.0
        fs2 = fs1 - 3.4
        for i in range(len(ys)):
            for j in range(len(xs)):
                if np.isnan(K[i, j]):
                    ax1.text(j, i, "—", ha="center", va="center",
                             fontsize=fs1, color="#aaaaaa")
                    continue
                rgba = cols[int(K[i, j])]
                lum = (0.299 * rgba[0] + 0.587 * rgba[1] + 0.114 * rgba[2])
                tc = "#111111" if lum > 0.62 else "#ffffff"
                ax1.text(j, i + 0.14, f"{F[i, j]:.0f}", ha="center",
                         va="center", fontsize=fs1, color=tc,
                         fontweight="bold", zorder=3)
                ax1.text(j, i - 0.22, f"{NB[i, j]}块·{NS[i, j]}段",
                         ha="center", va="center", fontsize=fs2, color=tc,
                         alpha=0.92, zorder=3)

        # 网格线：一格一格分开
        ax1.set_xticks(np.arange(-0.5, len(xs), 1.0), minor=True)
        ax1.set_yticks(np.arange(-0.5, len(ys), 1.0), minor=True)
        ax1.grid(which="minor", color="#ffffff", linewidth=0.9)
        ax1.tick_params(which="both", length=0)

        cb = fig.colorbar(ax1.images[0], ax=ax1, fraction=0.05, pad=0.03)
        cb.set_ticks(range(n_used))
        cb.set_ticklabels([f"{centers[b]:.0f}" for b in used] or ["-"])
        cb.ax.tick_params(labelsize=7)
        cb.set_label("主导频段 (Hz)", fontsize=7.5)

        # 点中的格子描黑框，其余压暗（一眼知道右边表说的是哪一格）
        pick = getattr(self, "_stat_freq_pick", None)
        if pick and pick in cells:
            j = xs.index(pick[0])
            i = ys.index(pick[1])
            for jj in range(len(xs)):
                for ii in range(len(ys)):
                    if (jj, ii) != (j, i):
                        ax1.add_patch(Rectangle((jj - 0.5, ii - 0.5), 1, 1,
                                                facecolor="#ffffff",
                                                alpha=0.58,
                                                edgecolor="none", zorder=4))
            ax1.add_patch(Rectangle((j - 0.5, i - 0.5), 1, 1, fill=False,
                                    edgecolor="#111111", linewidth=2.6,
                                    zorder=6))

        # ---- 下图：各频段出现在多少块（含非主导的线） ----
        ax2 = fig.add_subplot(gs[1, 0])
        n_blk = sum(len(v) for v in cells.values())
        stats = []
        for k, (c, members) in enumerate(bands):
            nb = sum(1 for lst in cells.values() for b in lst
                     if any(f in members for f, _r in b["lines"]))
            if nb:
                stats.append((k, centers[k], nb))
        stats.sort(key=lambda t: -t[2])
        top, rest = stats[:8], stats[8:]
        bars = [(c, nb, (cols[rank[k]] if k in rank else "#c9d6e3"))
                for k, c, nb in top]
        if rest:
            rk = [k for k, _c, _nb in rest]
            nb = sum(1 for lst in cells.values() for b in lst
                     if any(f in bands[k][1] for k in rk
                            for f, _r in b["lines"]))
            bars.append((None, nb, "#e2e2e2"))
        if bars:
            pos = np.arange(len(bars))
            ax2.barh(pos, [b[1] for b in bars], height=0.62,
                     color=[b[2] for b in bars],
                     edgecolor="#ffffff", linewidth=0.6)
            ax2.set_yticks(pos)
            ax2.set_yticklabels([(f"{c:.0f}" if c is not None
                                  else f"其他{len(rest)}段")
                                 for c, _n, _col in bars], fontsize=7)
            ax2.set_ylim(len(bars) - 0.4, -0.6)      # 块数多的排在最上面
            ax2.set_xlim(0, max(b[1] for b in bars) * 1.22 + 0.5)
            for p, b in zip(pos, bars):
                ax2.text(b[1] + max(b[1] for b in bars) * 0.02, p,
                         f"{b[1]}", va="center", fontsize=6.8, color="#444")
            ax2.set_xlabel("出现的块数", fontsize=7.5)
            ax2.set_title(f"各频段出现在多少块（共 {n_blk} 块，含非主导的线）",
                          fontsize=8.2, fontweight="bold")
            ax2.tick_params(axis="x", labelsize=7)
            ax2.grid(axis="x", color="#e8e8e8", linewidth=0.6)
            ax2.set_axisbelow(True)
            for s in ("top", "right"):
                ax2.spines[s].set_visible(False)

        # 点击绑定：重画一次接一次，先断开旧的，别越积越多
        try:
            if self._stat_freq_cid is not None:
                fig.canvas.mpl_disconnect(self._stat_freq_cid)
        except (AttributeError, ValueError):
            pass
        self._stat_freq_ax = ax1
        self._stat_freq_xs = xs
        self._stat_freq_ys = ys
        try:
            self._stat_freq_cid = fig.canvas.mpl_connect(
                "button_press_event", self._stat_on_freq_click)
        except (AttributeError, ValueError):
            self._stat_freq_cid = None

        # ---- 标题 ----
        prm = self._stat_params()
        npt = int(prm.get("npt") or 0)
        npt_txt = f"　只算前 {npt} 个测点" if npt > 0 else ""
        n_cell = len(cells)
        n_gray = len(xs) * len(ys) - n_cell
        n_line = sum(len(b["lines"]) for lst in cells.values() for b in lst)
        fig.suptitle(
            f"{ch.upper()}　噪声频点平面　{len(bands)} 个频段 / "
            f"{n_blk} 块 / {n_line} 根线 / {n_cell} 个坐标（{n_gray} 格无线）"
            f"{npt_txt}\n"
            f"格内：主导频率 + 块数·段数（段数>1 = 这点还有别的频段）；"
            f"点格子看该点全部频段，再点取消",
            fontsize=9.2, fontweight="bold")
        return True


    def _stat_fill_freq_table(self, rows, ch):
        """「噪声频点」右侧表：没点格子 = 全局频段汇总；点了 = 该坐标的分布。

        全局按**所有线**统计（不只是各块的主导），否则「这个点还有 245 Hz」
        这类信息就被主导频段盖掉了。
        """
        cells, _skipped = self._stat_freq_cells()
        if not cells:
            self._stat_set_cols(self.stat_tree, ["提示"], [480],
                                [(("这个视图要先算出干扰线，且文件要有坐标",),
                                  "dim")])
            self._stat_set_mode("freq")
            return
        pick = getattr(self, "_stat_freq_pick", None)
        if pick and pick in cells:
            self._stat_fill_freq_point_table(cells, ch, pick)
            return
        if pick:
            self._stat_freq_pick = None          # 这个坐标已经不在了

        # ---- 全局：频段汇总 ----
        n_blk = sum(len(v) for v in cells.values())
        n_pt = len(cells)
        allf = [f for lst in cells.values() for b in lst
                for f, _r in b["lines"]]
        bands = self._freq_clusters(allf)
        heads = ["频段 Hz", "出现块", "主导块", "覆盖坐标", "峰/谱底", "范围 Hz"]
        widths = [62, 52, 52, 68, 60, 100]
        body = []
        for c, members in bands:
            n_seg = sum(1 for lst in cells.values() for b in lst
                        if any(f in members for f, _r in b["lines"]))
            n_dom = sum(1 for lst in cells.values() for b in lst
                        if b["dom"][0] in members)
            cov = sum(1 for lst in cells.values()
                      if any(f in members for b in lst for f, _r in b["lines"]))
            ratios = [r for lst in cells.values() for b in lst
                      for f, r in b["lines"] if f in members]
            tag = ("g" if cov >= max(n_pt * 0.8, 1) else
                   ("y" if cov >= max(n_pt * 0.4, 1) else ""))
            body.append(((
                f"{c:.1f}", str(n_seg), str(n_dom), f"{cov}/{n_pt}",
                f"{np.median(ratios):.0f}" if ratios else "-",
                f"{min(members):.1f}~{max(members):.1f}",
            ), tag))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("freq")
        try:
            self.stat_tbl_title.configure(
                text=f"全部干扰频段（{len(bands)} 段 / {n_blk} 块 / "
                     f"{n_pt} 坐标）　出现块 = 有这根线的块数（含非主导）")
        except tk.TclError:
            pass


    def _stat_fill_freq_point_table(self, cells, ch, pick):
        """点中某坐标：这个点**全部**块的全部频段，按块数排。

        和 V35 的区别：那时每块只算主导那一根，所以「这个点还有 245 Hz」
        根本不会出现；现在每块的所有线都进来，「块数」和「主导」两列
        一起看，就能分清「每块都有的常驻干扰」和「偶尔冒出来的那几块」。
        """
        x0, y0 = pick
        blocks = cells.get((x0, y0), [])
        n_blk = len(blocks)
        rowsx = self._stat_freq_point_rows(blocks)
        # 图上那一格的颜色 = 主导块最多的段，黄行跟着它走
        top_c = None
        if rowsx:
            top_c = max(rowsx, key=lambda t: (t[2], t[1], -t[0]))[0]
        heads = ["频段 Hz", "块数", "占该点", "主导", "峰/谱底", "第几次采样"]
        widths = [62, 44, 52, 44, 56, 168]
        body = []
        sel_idx = None
        for c, n_seg, n_dom, rmed, samples in rowsx:
            share = n_seg / max(n_blk, 1) * 100.0
            stxt = ",".join(str(s) for s in samples[:14])
            if len(samples) > 14:
                stxt += f" …共{len(samples)}"
            is_pick = (top_c is not None
                       and abs(c - top_c) <= SCAN_MERGE_HZ)
            if is_pick and sel_idx is None:
                sel_idx = len(body)
            body.append(((
                f"{c:.1f}", str(n_seg), f"{share:.0f}%",
                f"{n_dom}/{n_seg}", f"{rmed:.0f}", stxt,
            ), "sel" if is_pick else ("g" if share >= 80 else "")))
        if not body:
            body = [(("这个坐标没有干扰线", "", "", "", "", ""), "dim")]
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("freqpick")
        if sel_idx is not None:
            try:
                it = self.stat_tree.get_children()[sel_idx]
                self.stat_tree.selection_set(it)
                self.stat_tree.see(it)
            except (tk.TclError, IndexError):
                pass
        n_band = len(rowsx)
        try:
            self.stat_tbl_title.configure(
                text=f"坐标 (X={x0:g}, Y={y0:g})：{n_blk} 块 / {n_band} 个频段"
                     f"　黄 = 主导段；每块的所有线都在这里")
        except tk.TclError:
            pass


    def _stat_grid_figure(self, fig, rows, ch, th, nbad=0, rows_all=None):
        """在给定 Figure 上画全数据点热点图 + 柱状图。

        视图有三种（`stat_view_var`，见 `_stat_view_mode()`）：

          SNR / 成功率 —— 左 SNR、右成功率，看「哪一格不合格」；
          数值         —— 左撞击峰、右噪声，看「信号有多强 / 底噪有多大」，
                          按「统计量」聚合，格子里的数字就是幅值；
          SG           —— 左应变片有效率、右 SNR，看「探头到底抬起来没有」，
                          下面的柱状图换成每个点的台阶信噪比（跳变 ÷ 噪声）。
                          SG 这组按**全部记录**算（`rows_all`，含失效），
                          不受「记录范围」影响 —— 否则「剔除失效」会把失败的
                          块先删掉，有效率永远是 100%，这张图就没意义了。

        返回 True = 画好了；False = 本文件没有网格坐标（调用方自己出提示）。
        导出 HTML 报告直接复用它 —— 报告里那张图和屏幕上这张一模一样，
        不会出现「界面上一套、报告里另一套」。

        nbad = 因应变片失效被剔除的条数（范围选「全部记录」时也有值，
        只是那些块还在 rows 里），写进标题让人一眼看出分母是怎么来的。
        rows_all = SG 视图用的全量行；不给就退回 rows。
        """
        agg = self.stat_agg_var.get()
        mode = self._stat_view_mode()
        if mode == "freq":
            # 对消频段是另一套图（散点 / 直方 / 命中率柱），不走热点图那条路
            return self._stat_freq_figure(fig, rows, ch, nbad)
        if mode == "ratio":
            # 动态阈值也是另一套图（K 图 / 原始倍率 / 逐轮水平 / 图案一致性）
            return self._stat_ratio_figure(fig, rows, ch, nbad)
        # 本次重画会重新建轴：先把「轴 → 坐标」的登记表清空，否则点击会
        # 落到上一张图已经销毁的轴上
        if fig is getattr(self, "stat_fig", None):
            self._stat_heat_axes = []
        sg_view = mode == "sg"
        if sg_view and not (rows_all or any(r.get("sg") for r in rows)):
            sg_view = False     # 没有应变片列就退回 SNR 视图，别画两张空图
        numeric = mode == "num"
        src = rows_all if (sg_view and rows_all) else rows
        pts = {}
        for r in src:
            pts.setdefault(r["point"], []).append(r)
        xs = sorted({r["x"] for r in src if r["x"] is not None})
        ys = sorted({r["y"] for r in src if r["y"] is not None})
        if not xs or not ys:
            return False

        S = np.full((len(ys), len(xs)), np.nan)
        P = np.full((len(ys), len(xs)), np.nan)
        PK = np.full((len(ys), len(xs)), np.nan)
        NZ = np.full((len(ys), len(xs)), np.nan)
        OKR = np.full((len(ys), len(xs)), np.nan)    # SG 有效率 %
        JR = np.full((len(ys), len(xs)), np.nan)     # SG 台阶信噪比
        CNT = np.zeros((len(ys), len(xs)), dtype=int)
        for rs in pts.values():
            x, y = rs[0]["x"], rs[0]["y"]
            if x is None or y is None:
                continue
            i, j = ys.index(y), xs.index(x)
            if sg_view:
                sgs = [r["sg"] for r in rs if r.get("sg")]
                if sgs:
                    JR[i, j] = _agg([g.get("jr", np.nan) for g in sgs], agg)
                    OKR[i, j] = float(
                        np.mean([bool(g.get("ok")) for g in sgs]) * 100.0)
                    CNT[i, j] = len(sgs)
            ms = [r["m"][ch] for r in rs if ch in (r.get("m") or {})]
            if not ms:
                continue
            snrs = np.asarray([m["snr"] for m in ms], dtype=float)
            S[i, j] = _agg(snrs, agg)
            if not sg_view:
                P[i, j] = float(np.mean(snrs >= th) * 100.0)
                PK[i, j] = _agg([m["peak"] for m in ms], agg)
                NZ[i, j] = _agg([m["noise"] for m in ms], agg)
                CNT[i, j] = int(snrs.size)

        # top 从 0.90 降到 0.855：suptitle 有两行，0.90 时第二行会压在
        # 两张热图的轴标题上（截图实测重叠），这里给标题区多留出一截。
        gs = _mpl.GridSpec(2, 2, figure=fig, height_ratios=[1.85, 0.85],
                      left=0.090, right=0.945, top=0.855, bottom=0.12,
                      hspace=0.62, wspace=0.32)
        ax1 = fig.add_subplot(gs[0, 0])
        ax2 = fig.add_subplot(gs[0, 1])
        ax3 = fig.add_subplot(gs[1, :])
        if sg_view:
            # 两张都沿用 RdYlGn：绿 = 好（抬起来了 / SNR 高），红 = 差。
            # 有效率和成功率同量纲（0–100%），SNR 走对数色标。
            self._stat_heat(
                ax1, xs, ys, OKR, CNT,
                "应变片有效率　绿 = 每次抬起",
                "RdYlGn", vmin=0.0, vmax=100.0, unit="%")
            self._stat_heat(
                ax2, xs, ys, S, CNT,
                f"SNR（{agg}，{ch.upper()}）　绿 = 高 / 红 = 低",
                "RdYlGn", log=True)
        elif numeric:
            # 两张图**共用一个单位**（10-31 用户要求）：左右读的是同一批幅值，
            # 一个 ×1e6 一个 ×1e3 就没法横向比「撞击峰是噪声的几倍」。
            # 幂次取两张里小的那个（保噪声的精度），峰值被抬成 6 位数才往上提一档。
            sp, up = self._stat_scale_shared(PK, NZ)
            sn = sp
            # 5×5 标称网格一格够宽，放 5 个字；13~15 列的日志一格只有 20 px，只能放 4 个
            budget = 5 if max(len(xs), len(ys)) <= 9 else 4

            def _cell(v):
                """格子数字控制在 budget 个字符内，列多的时候才不互相压住。

                共用单位后两张图量级差 20 倍以上，小数位按量级自适应：
                818 印成「818」、39 印成「39.0」，否则「818.00」既占地方又没信息。
                budget 跟网格密度走（15 列的日志一格只有 20 px，只能放 4 个字）。
                """
                a = abs(v)
                if a >= 100:
                    txt = f"{v:.0f}"
                elif a >= 10:
                    txt = f"{v:.1f}" if budget >= 4 else f"{v:.0f}"
                elif a >= 0.1:
                    txt = f"{v:.2f}" if budget >= 4 else f"{v:.1f}"
                else:
                    txt = f"{v:.3g}"
                return txt if len(txt) <= budget else f"{v:.0f}"

            self._stat_heat(
                ax1, xs, ys, PK / sp, CNT,
                f"撞击峰（{agg}，幅值{up}）　亮 = 有效信号强",
                "YlGnBu", log=True, fmt=_cell, cbar_label=f"幅值{up}")
            self._stat_heat(
                ax2, xs, ys, NZ / sn, CNT,
                f"噪声（{agg}，幅值{up}）　亮 = 底噪大",
                "Oranges", log=True, fmt=_cell, cbar_label=f"幅值{up}")
        else:
            # SNR 用 RdYlGn（红=差 / 绿=好）：整张图偏亮，格子里的字黑底白底都读得清；
            # 语义也和右边成功率图一致，绿色都是「好」。
            self._stat_heat(ax1, xs, ys, S, CNT,
                            f"SNR（{agg}，{ch.upper()}）　绿 = 高 / 红 = 低",
                            "RdYlGn", log=True)
            self._stat_heat(ax2, xs, ys, P, CNT,
                            f"成功率（SNR ≥ {th:g}，{ch.upper()}）",
                            "RdYlGn", vmin=0.0, vmax=100.0, unit="%")

        allsnr = np.asarray([r["m"][ch]["snr"] for r in src
                             if ch in (r.get("m") or {})], dtype=float)
        rate = (float(np.mean(allsnr >= th) * 100.0) if allsnr.size
                else float("nan"))
        _prm = self._stat_params()
        capb = _prm["capb"]
        # 只算了一部分测点时要写在标题上，否则截图/报告看不出分母是怎么来的
        npt = int(_prm.get("npt") or 0)
        npt_txt = f"　只算前 {npt} 个测点" if npt > 0 else ""
        samp = ""
        if capb > 0:
            # 「有没有抽样」要跟**范围内的总块数**比，不能跟整个文件的块数比：
            # 只算前 25 个测点时 src 天然就比 n_blocks 少，会误标成「抽样」
            keep = ({p.get("point") for p in list(self.log.points)[:npt]}
                    if npt > 0 else None)
            tot_in = 0
            for i in range(self.log.n_blocks):
                if keep is None or self.log.block_meta(i).get("point") in keep:
                    tot_in += 1
            if len(src) < tot_in:
                samp = f"（抽样 ≤{capb}/点）"
        scope = getattr(self, "stat_scope_var", None)
        allrec = scope is not None and scope.get() == "全部记录"
        sg_txt = (f"　含失效 {nbad} 条" if (nbad and allrec)
                  else (f"　失效已剔除 {nbad} 条" if nbad else ""))
        # 标题分两行：一行放网格和样本量，一行放这个视图的结论。
        # 挤成一行时（尤其 13 列那种日志）两边都会被裁掉。
        if sg_view:
            sgs_all = [r["sg"] for r in src if r.get("sg")]
            jrs = np.asarray([g.get("jr", np.nan) for g in sgs_all],
                             dtype=float)
            okp = float(np.mean([bool(g.get("ok")) for g in sgs_all]) * 100.0)
            head = (f"SG 视图　{len(xs)}×{len(ys)} 网格 / {len(sgs_all)} 块"
                    f"（全部记录）{npt_txt}")
            sub = (f"应变片有效 {okp:.0f}%"
                   f"（跳变 ≥{self._sg_jump:g}、比值 ≥{self._sg_jr:g}）"
                   f"　台阶信噪比中位 {np.nanmedian(jrs):.1f}"
                   f"　SNR 中位 "
                   f"{np.median(allsnr) if allsnr.size else float('nan'):.1f}")
        else:
            head = (f"{ch.upper()}　全数据点　{len(xs)}×{len(ys)} 网格 / "
                    f"{allsnr.size} 块{samp}{npt_txt}{sg_txt}")
            if numeric:
                peaks = np.asarray([r["m"][ch]["peak"] for r in rows
                                    if ch in (r.get("m") or {})], dtype=float)
                noises = np.asarray([r["m"][ch]["noise"] for r in rows
                                     if ch in (r.get("m") or {})], dtype=float)
                sub = (f"数值视图 · {agg}　撞击峰中位 "
                       f"{_fmt_sig(np.nanmedian(peaks) / sp)} / 噪声中位 "
                       f"{_fmt_sig(np.nanmedian(noises) / sp)} 幅值{up}")
            else:
                sub = (f"成功率 {rate:.0f}%（SNR ≥ {th:g}）　"
                       f"SNR 中位 {np.median(allsnr):.1f}")
        fig.suptitle(f"{head}\n{sub}", fontsize=9.8, fontweight="bold",
                     y=0.985, va="top")
        if sg_view:
            self._stat_sg_bars(ax3, src, agg)
        else:
            self._stat_bars(ax3, rows, ch, th)
        return True


    @classmethod
    def _stat_scale(cls, A):
        """挑一个 10³ 的整数次幂当显示单位，返回 (scale, 后缀)。

        幅值的量级动辄上百万，格子里的数字直接印会挤成一团；
        统一除一个 10³ 的幂、把单位写进标题和色标，读起来才不费劲。
        后缀写成 ASCII 的 ×1e6：matplotlib 默认字体没有上标 ⁶，
        用 Unicode 上标会渲染成方框。
        """
        v = np.asarray(A, dtype=float)
        v = v[np.isfinite(v)]
        v = v[v > 0]
        if v.size == 0:
            return 1.0, ""
        p90 = float(np.percentile(v, 90))
        if p90 <= 0:
            return 1.0, ""
        e = int(np.floor(np.log10(p90) / 3.0) * 3)
        if e == 0:
            return 1.0, ""
        return 10.0 ** e, f"×1e{e}"


    @classmethod
    def _stat_scale_shared(cls, *arrays):
        """给几张**同量纲**的图挑同一个显示单位，返回 (scale, 后缀)。

        「数值」视图左右两张读的是同一批幅值，单位必须一致，否则
        左边 ×1e6、右边 ×1e3，看着像两套数据，也没法一眼比出「撞击峰是
        噪声的几倍」。所以这里不用 `_stat_scale` 各挑各的，而是：
        取各张里**最小**的幂次（保小量级那张的精度），只有当大量级那张
        因此被抬到 6 位整数以上时，才整体往上提一档 —— 宁可小量级多两位
        小数，也不让格子里的数字溢出。

        后缀仍是 ASCII 的 ×1e6（matplotlib 默认字体没有上标 ⁶）。
        """
        es = []
        tops = []
        for A in arrays:
            scale, _ = cls._stat_scale(A)
            if scale > 0:
                es.append(int(round(np.log10(scale))))
            v = np.asarray(A, dtype=float)
            v = v[np.isfinite(v)]
            v = v[v > 0]
            if v.size:
                tops.append(float(np.percentile(v, 90)))
        if not es:
            return 1.0, ""
        e = min(es)
        top = max(tops) if tops else 0.0
        while top / 10.0 ** e > 1e5:
            e += 3
        if e == 0:
            return 1.0, ""
        return 10.0 ** e, f"×1e{e}"


    def _stat_heat(self, ax, xs, ys, A, CNT, title, cmap, log=False,
                   vmin=None, vmax=None, unit="", fmt=None, cbar_label=None):
        """一格一个测点的热点图（对数色标 / 0–100% 色标两种）。

        格子里的数字按「背景实际亮度」自动取黑/白，再加一圈反色描边——
        色标深色端（深蓝、深红）也能看清，不会出现黑字糊在深蓝底上。

        fmt = 自定义格子文字（「数值」视图用，值已被除过显示单位）；
        cbar_label = 色标轴上写单位（例如 幅值×10⁶）。
        """
        from matplotlib.colors import LogNorm
        from matplotlib import patheffects as pe
        ax.clear()
        finite = A[np.isfinite(A)]
        use_log = bool(log)
        if log:
            # 下限只防 0（LogNorm 不接受 0），不设「业务下限」：
            # 「数值」视图两张图共用单位后，小量级那张的值可能不到 1，
            # 原来写死 0.1 会把它们全压到色标最底端，白白丢掉对比度。
            lo = (max(1e-4, float(np.percentile(finite, 5)))
                  if finite.size else 0.5)
            hi = float(np.percentile(finite, 95)) if finite.size else 10.0
            hi = max(hi, lo * 3.0)
            if hi / lo < 15.0:
                # 跨度不到 15 倍时对数色标只标得出「1」和「10」两格，
                # 换成线性更好读（本项目 SNR 大多落在 1–15）
                use_log = False
                kw = dict(vmin=lo, vmax=hi)
            else:
                kw = dict(norm=LogNorm(vmin=lo, vmax=hi))
        else:
            kw = dict(vmin=vmin, vmax=vmax)
        # 等宽格子铺满坐标轴。刻度仍是真实毫米，不按间距把格子挤小。
        # 格子越密字号越小：13 列时 7.5pt 的数字会互相压住，读不出来。
        nedge = max(len(xs), len(ys))
        if nedge <= 5:
            fs = 11
        elif nedge <= 9:
            fs = 9
        elif nedge <= 12:
            fs = 7
        else:
            fs = 6
        tick_fs = 9 if nedge <= 6 else 8
        show_n = nedge <= 6
        xe = np.arange(len(xs) + 1) - 0.5
        ye = np.arange(len(ys) + 1) - 0.5
        X, Y = np.meshgrid(xe, ye)
        cm = ax.pcolormesh(X, Y, np.ma.masked_invalid(A), shading="flat",
                           cmap=cmap, **kw)
        for i, _y in enumerate(ys):
            for j, _x in enumerate(xs):
                v = A[i, j]
                if not np.isfinite(v):
                    ax.text(j, i, "—", ha="center", va="center",
                            fontsize=fs, color="#999999")
                    continue
                # 信噪比没有单位，始终留一位小数。跨度小改成线性色标时
                # 不能退回整数，否则 12.6 会显示成 13。成功率仍是整数百分比。
                # 「数值」视图给了 fmt，值已经除过显示单位。
                if fmt is not None:
                    txt = fmt(v)
                else:
                    txt = (f"{v:.1f}" if (use_log or not unit)
                           else f"{v:.0f}{unit}")
                if show_n and CNT is not None and CNT[i, j] > 1:
                    txt += f"\n{CNT[i, j]}块"
                # 按 pcolormesh 实际取到的颜色算亮度，比用归一化位置猜准得多
                try:
                    r_, g_, b_, _a = cm.cmap(cm.norm(v))
                    lum = 0.299 * r_ + 0.587 * g_ + 0.114 * b_
                except (TypeError, ValueError, AttributeError):
                    lum = 0.5
                light = lum < 0.58          # 背景偏暗 → 白字
                # 密网格的描边也要细一点，否则相邻两格的描边先叠在一起
                ax.text(j, i, txt, ha="center", va="center", fontsize=fs,
                        color="#ffffff" if light else "#111111",
                        linespacing=1.05,
                        path_effects=[pe.withStroke(
                            linewidth=2.2 if nedge <= 9 else 1.4,
                            foreground="#101010" if light else "#ffffff")])
        ax.set_xlim(-0.5, len(xs) - 0.5)
        ax.set_ylim(-0.5, len(ys) - 0.5)
        ax.set_xticks(range(len(xs)))
        ax.set_yticks(range(len(ys)))
        rot = 45 if len(xs) > 6 else 0
        ax.set_xticklabels([f"{v:g}" for v in xs], fontsize=tick_fs,
                           rotation=rot,
                           ha="right" if rot else "center")
        ax.set_yticklabels([f"{v:g}" for v in ys], fontsize=tick_fs)
        ax.set_xlabel("X (mm)", fontsize=8.5)
        ax.set_ylabel("Y (mm)", fontsize=8.5)
        ax.set_title(title, fontsize=9.5, fontweight="bold", pad=6)
        cb = ax.figure.colorbar(cm, ax=ax, fraction=0.045, pad=0.03)
        cb.ax.tick_params(labelsize=7)
        if cbar_label:
            cb.set_label(cbar_label, fontsize=7.5)
        if use_log:
            # 对数色标默认只给一个 10^1 的刻度，看不出量级分布；
            # 改成 0.5/1/2/5/10/20 这种一眼能读的刻度
            from matplotlib.ticker import LogLocator, NullFormatter
            from matplotlib.ticker import ScalarFormatter
            cb.ax.yaxis.set_major_locator(LogLocator(numticks=7))
            cb.ax.yaxis.set_minor_formatter(NullFormatter())
            cb.ax.yaxis.set_major_formatter(ScalarFormatter())

        # 只有统计页自己那张图才接点击（导出报告用的是另一张裸 Figure，
        # 那里接了也没人点，还会把 _stat_heat_axes 冲掉）
        if ax.figure is getattr(self, "stat_fig", None):
            self._stat_heat_axes.append((ax, list(xs), list(ys)))
            ax.figure.canvas.mpl_connect("button_press_event",
                                         self._stat_on_heat_click)
            self._stat_heat_mark(ax, xs, ys)


    def _stat_heat_mark(self, ax, xs, ys):
        """给当前选中的格子描一圈黑框，让人知道右侧的表说的是哪个点。"""
        pick = getattr(self, "_stat_pick", None)
        if not pick:
            return
        try:
            j = xs.index(pick[0])
            i = ys.index(pick[1])
        except (ValueError, TypeError):
            return
        from matplotlib.patches import Rectangle
        ax.add_patch(Rectangle((j - 0.5, i - 0.5), 1, 1, fill=False,
                               edgecolor="#111111", linewidth=2.2,
                               zorder=6))


    def _stat_on_heat_click(self, event):
        """点热点图的格子 → 右侧表切成「该测点所有块的分布」。

        再点同一个格子 = 翻转排序方向（大→小 / 小→大），
        这样「最差的几次」和「最好的几次」都能一眼看到头几行。
        只重画，不重算：所有块的值早就在 `_stat_rows` 里了。
        """
        if event.inaxes is None or not getattr(self, "_stat_heat_axes", None):
            return
        for ax, xs, ys in self._stat_heat_axes:
            if ax is not event.inaxes:
                continue
            if event.xdata is None or event.ydata is None:
                return
            j = int(round(event.xdata))
            i = int(round(event.ydata))
            if not (0 <= i < len(ys) and 0 <= j < len(xs)):
                return
            xy = (float(xs[j]), float(ys[i]))
            if self._stat_pick == xy and self._stat_pick_log is self.log:
                self._stat_pick_desc = not self._stat_pick_desc
            else:
                self._stat_pick = xy
                self._stat_pick_log = self.log
                self._stat_pick_desc = True
            self._stat_render()
            return


    def _stat_pick_clear(self):
        """「← 汇总」：取消选中，右侧表回到按测点汇总。

        热点图的格子和「对消频段」点阵图的点共用这个按钮。
        """
        if self._stat_pick is None and self._stat_freq_pick is None:
            return
        self._stat_pick = None
        self._stat_freq_pick = None
        self._stat_render()


    @staticmethod
    def _stat_align_x(t_ms, peak_i, mode):
        """把一块的时间轴换成对齐后的横轴（尾部 / 峰值 / 归一化）。"""
        t = np.asarray(t_ms, dtype=float)
        if t.size == 0:
            return t
        if mode == "峰值对齐":
            k = int(min(max(peak_i, 0), t.size - 1))
            return t - t[k]
        if mode == "窗口归一化":
            return np.linspace(0.0, 100.0, t.size)
        return t - t[-1]                    # 尾部对齐（默认）


    def _stat_bars(self, ax, rows, ch, th):
        """每个测点两根柱：噪声（灰）和撞击峰（绿=通过 / 红=不通过）。

        两根柱是同一个单位（幅值），所以「撞击峰是噪声的几倍」就是 SNR：
          · 灰柱整体抬高 → 是噪声变大了（该查接地 / 屏蔽 / 干扰）；
          · 灰柱不动、彩柱矮下去 → 是撞击能量传不过来（该查结构 / 装法）。
        测点按 Y 分组排成一条，组间留空档并标 Y 值。
        """
        ax.clear()
        agg = self.stat_agg_var.get()
        groups = {}
        for r in rows:
            groups.setdefault(r["point"], []).append(r)
        items = []
        for _pno, rs in groups.items():
            ms = [r["m"][ch] for r in rs]
            snrs = np.asarray([m["snr"] for m in ms], dtype=float)
            items.append(dict(
                x=rs[0]["x"], y=rs[0]["y"],
                noise=_agg([m["noise"] for m in ms], agg),
                peak=_agg([m["peak"] for m in ms], agg),
                snr=_agg(snrs, agg)))
        items.sort(key=lambda d: ((d["y"] if d["y"] is not None else 0.0),
                                  (d["x"] if d["x"] is not None else 0.0)))
        if not items:
            ax.set_axis_off()
            return

        # 摆位置：一个测点占 1 格，换 Y 行时多留 1.5 的空档（不然两组标签挤在一起）
        pos, ticks, labels, gaps = [], [], [], []
        cur = 0.0
        lasty = None
        for d in items:
            if lasty is not None and d["y"] != lasty:
                gaps.append(cur + 0.25)     # 上一组末（cur-1）与本组首（cur+1.5）的中点
                cur += 1.5
            lasty = d["y"]
            pos.append(cur)
            ticks.append(cur)
            labels.append(f"{d['x']:g}" if d["x"] is not None else "")
            cur += 1.0
        pos = np.asarray(pos, dtype=float)

        noise = np.asarray([d["noise"] for d in items], dtype=float)
        peak = np.asarray([d["peak"] for d in items], dtype=float)
        ok = np.asarray([d["snr"] >= th for d in items], dtype=bool)
        w = 0.36
        floor = 1e-6

        ax.bar(pos - w / 2 - 0.02, np.maximum(noise, floor), w,
               color="#90a4ae", edgecolor="#546e7a", linewidth=.5, zorder=2)
        ax.bar(pos + w / 2 + 0.02, np.maximum(peak, floor), w,
               color=["#2e7d32" if o else "#c62828" for o in ok],
               edgecolor="#37474f", linewidth=.5, zorder=2)

        vals = np.concatenate([noise[np.isfinite(noise)],
                               peak[np.isfinite(peak)]])
        vals = vals[vals > 0]
        ax.set_yscale("log")
        if vals.size:
            ax.set_ylim(float(vals.min()) * 0.35, float(vals.max()) * 3.5)

        ax.set_xticks(ticks)
        ax.set_xticklabels(labels, fontsize=7)
        ax.set_xlim(-0.85, cur - 0.15)
        for gx in gaps:
            ax.axvline(gx, color="#cfcfcf", lw=.8, zorder=1)

        # Y 行标签（写在坐标轴下方，不占数据区）
        for yv in sorted({d["y"] for d in items if d["y"] is not None}):
            idx = [i for i, d in enumerate(items) if d["y"] == yv]
            ax.annotate(f"Y={yv:g}", xy=(float(np.mean(pos[idx])), 0),
                        xycoords=("data", "axes fraction"),
                        xytext=(0, -25), textcoords="offset points",
                        ha="center", va="top", fontsize=7.5, color="#455a64",
                        fontweight="bold", annotation_clip=False)

        from matplotlib.patches import Patch
        handles = [Patch(facecolor="#90a4ae", edgecolor="#546e7a",
                         label="噪声（撞击前底噪）"),
                   Patch(facecolor="#2e7d32", edgecolor="#37474f",
                         label=f"撞击峰 · 通过（SNR ≥ {th:g}）"),
                   Patch(facecolor="#c62828", edgecolor="#37474f",
                         label="撞击峰 · 不通过")]
        ax.legend(handles=handles, fontsize=7.2, ncol=3, loc="upper left",
                  framealpha=.9, borderpad=.3, handlelength=1.4)

        ax.set_xlabel("X (mm)　每组 = 同一 Y 行的测点",
                      fontsize=8.5, labelpad=17)
        ax.set_ylabel("幅值 |y|（对数）", fontsize=8.5)
        ax.set_title(f"每个测点的噪声 vs 撞击峰（{ch.upper()}，{agg}）　"
                     f"灰柱越高 = 噪声越大，彩柱越高 = 撞击越强；两者之比 = SNR",
                     fontsize=9.5, fontweight="bold", pad=4)
        ax.grid(True, axis="y", alpha=.25, zorder=0)
        ax.tick_params(labelsize=8)


    def _stat_sg_bars(self, ax, rows, agg="中位"):
        """SG 视图下面那张：每个测点一根柱 = 台阶信噪比（跳变 ÷ 噪声）。

        柱高 = 台阶有多明显（对数轴），颜色 = 有效率（绿 100% / 红 0%），
        虚线 = 判据里的「跳变 ÷ 噪声」下限。于是三种情况一眼分开：
          · 柱高、绿色 —— 每次都抬起，台阶清楚（好点）；
          · 柱矮、绿色 —— 抬起了但台阶不明显，判据擦边（容易漏触发）；
          · 柱矮、红色 —— 基本没抬起（探头/调零有问题）。
        """
        ax.clear()
        groups = {}
        for r in rows:
            sg = r.get("sg")
            if sg:
                groups.setdefault(r["point"], []).append(sg)
        xy = {}
        for r in rows:
            xy.setdefault(r["point"], (r.get("x"), r.get("y")))
        items = []
        for pno, gs in groups.items():
            jrs = [g.get("jr", np.nan) for g in gs]
            px, py = xy.get(pno, (None, None))
            items.append(dict(
                x=px, y=py,
                jr=_agg(jrs, agg),
                rate=float(np.mean([bool(g.get("ok")) for g in gs]) * 100.0),
                nb=len(gs)))
        items.sort(key=lambda d: ((d["y"] if d["y"] is not None else 0.0),
                                  (d["x"] if d["x"] is not None else 0.0)))
        if not items:
            ax.set_axis_off()
            return

        pos, ticks, labels, gaps = [], [], [], []
        cur = 0.0
        lasty = None
        for d in items:
            if lasty is not None and d["y"] != lasty:
                gaps.append(cur + 0.25)
                cur += 1.5
            lasty = d["y"]
            pos.append(cur)
            ticks.append(cur)
            labels.append(f"{d['x']:g}" if d["x"] is not None else "")
            cur += 1.0
        pos = np.asarray(pos, dtype=float)

        from matplotlib import cm as mcm
        from matplotlib.colors import Normalize
        norm = Normalize(0.0, 100.0)
        jr = np.asarray([d["jr"] for d in items], dtype=float)
        rate = np.asarray([d["rate"] for d in items], dtype=float)
        colors = [mcm.RdYlGn(norm(v)) if np.isfinite(v) else "#bdbdbd"
                  for v in rate]
        floor = 1e-2
        ax.bar(pos, np.maximum(jr, floor), 0.62, color=colors,
               edgecolor="#37474f", linewidth=.5, zorder=2)

        ax.set_yscale("log")
        vals = jr[np.isfinite(jr) & (jr > 0)]
        if vals.size:
            ax.set_ylim(float(vals.min()) * 0.4,
                        max(float(vals.max()) * 3.0, self._sg_jr * 3.0))
        ax.axhline(self._sg_jr, color="#ef6c00", lw=1.2, ls="--", zorder=3,
                   label=f"判据 跳变÷噪声 ≥ {self._sg_jr:g}")

        ax.set_xticks(ticks)
        ax.set_xticklabels(labels, fontsize=7)
        ax.set_xlim(-0.85, cur - 0.15)
        for gx in gaps:
            ax.axvline(gx, color="#cfcfcf", lw=.8, zorder=1)
        for yv in sorted({d["y"] for d in items if d["y"] is not None}):
            idx = [i for i, d in enumerate(items) if d["y"] == yv]
            ax.annotate(f"Y={yv:g}", xy=(float(np.mean(pos[idx])), 0),
                        xycoords=("data", "axes fraction"),
                        xytext=(0, -25), textcoords="offset points",
                        ha="center", va="top", fontsize=7.5, color="#455a64",
                        fontweight="bold", annotation_clip=False)

        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch
        handles = [Patch(facecolor=mcm.RdYlGn(norm(100.0)),
                         edgecolor="#37474f", label="每次都抬起（100%）"),
                   Patch(facecolor=mcm.RdYlGn(norm(50.0)),
                         edgecolor="#37474f", label="时好时坏"),
                   Patch(facecolor=mcm.RdYlGn(norm(0.0)),
                         edgecolor="#37474f", label="基本没抬起（0%）"),
                   Line2D([], [], color="#ef6c00", lw=1.2, ls="--",
                          label=f"判据 跳变÷噪声 ≥ {self._sg_jr:g}")]
        ax.legend(handles=handles, fontsize=7.2, ncol=4, loc="upper left",
                  framealpha=.9, borderpad=.3, handlelength=1.4)

        ax.set_xlabel("X (mm)　每组 = 同一 Y 行的测点",
                      fontsize=8.5, labelpad=17)
        ax.set_ylabel("跳变 ÷ 噪声（对数）", fontsize=8.5)
        ax.set_title(f"每个测点的应变片台阶信噪比（{agg}）　"
                     f"柱高 = 台阶多明显，颜色 = 有效率",
                     fontsize=9.5, fontweight="bold", pad=4)
        ax.grid(True, axis="y", alpha=.25, zorder=0)
        ax.tick_params(labelsize=8)


    def _stat_overlay(self, ax, rows, ch, th):
        """多次采集的公式结果幅值叠在一张图上：绿=通过 / 红=不通过 / 黑=中位。

        只给「当前测点」模式用（那张图是半幅宽，标题要短）。
        """
        ax.clear()
        mode = self.stat_align_var.get()
        curves = []
        for r in rows:
            m = r["m"][ch]
            e = m.get("env")
            tm = m.get("t_ms")
            if e is None or tm is None or len(e) < 8:
                continue
            x = self._stat_align_x(tm, m.get("peak_i", 0), mode)
            if x.size != e.size or x[-1] <= x[0]:
                continue
            curves.append((x, np.asarray(e, float), float(m["snr"])))
        if not curves:
            ax.set_axis_off()
            return

        lo = min(float(c[0][0]) for c in curves)
        hi = max(float(c[0][-1]) for c in curves)
        if not (np.isfinite(lo) and np.isfinite(hi)) or hi <= lo:
            ax.set_axis_off()
            return
        grid = np.linspace(lo, hi, 260)
        mat = []
        snrs = []
        for x, e, s in curves:
            mat.append(np.interp(grid, x, e, left=np.nan, right=np.nan))
            snrs.append(s)
        mat = np.asarray(mat, dtype=float)
        if mat.size == 0:
            ax.set_axis_off()
            return
        snrs = np.asarray(snrs, dtype=float)

        # 曲线太多就等间隔抽一批来画（中位曲线仍用全部数据算）
        show = mat.shape[0]
        pick = np.arange(show)
        if show > 200:
            pick = np.linspace(0, show - 1, 200).round().astype(int)
        for k in pick:
            ok = snrs[k] >= th
            ax.plot(grid, np.maximum(mat[k], 1e-3), lw=.6,
                    color=("#2e7d32" if ok else "#c62828"),
                    alpha=.22 if ok else .16, zorder=1)
        med = np.nanmedian(mat, axis=0)
        ax.plot(grid, np.maximum(med, 1e-3), lw=1.9, color="#111111",
                label=f"中位（{mat.shape[0]} 条）", zorder=3)
        ax.set_yscale("log")
        # 收紧 y 轴：差分后的头几点会贴近 0，不裁掉的话整张图被压成一条
        try:
            lo_y = float(np.nanpercentile(mat, 0.5))
            hi_y = float(np.nanmax(mat)) * 2.0
            if np.isfinite(lo_y) and np.isfinite(hi_y) and hi_y > lo_y > 0:
                ax.set_ylim(max(lo_y * 0.8, 1e-3), hi_y)
        except (TypeError, ValueError):
            pass
        ax.set_xlabel({"尾部对齐": "距窗口末端 (ms)　负 = 撞击前，0 = 撞击时刻",
                       "峰值对齐": "距撞击峰 (ms)　负 = 撞击前",
                       "窗口归一化": "窗口位置 (%)"}.get(mode, "ms"),
                      fontsize=8.5)
        ax.set_ylabel("幅值 |y|（对数）", fontsize=8.5)
        if mode != "窗口归一化":
            ax.axvline(0, color="#ef6c00", lw=1.2, ls="--", zorder=2)
            ax.annotate("撞击时刻（对齐点）", xy=(0, 0.96),
                        xycoords=("data", "axes fraction"),
                        xytext=(-5, 0), textcoords="offset points",
                        fontsize=7.5, color="#e65100", va="top", ha="right")
        ax.set_title("本测点每次采集的公式结果（绿 = 通过 / 红 = 不通过 / 黑 = 中位）",
                     fontsize=8.8, fontweight="bold", pad=4)
        ax.grid(True, alpha=.25)
        ax.tick_params(labelsize=8)
        ax.legend(fontsize=7.5, loc="lower left", framealpha=.85)


    def _stat_aggregate(self, rows, ch, th):
        """按测点聚合，供表格和 CSV 共用。"""
        agg = self.stat_agg_var.get()
        groups = {}
        for r in rows:
            groups.setdefault(r["point"], []).append(r)
        out = []
        for pno, rs in groups.items():
            ms = [r["m"][ch] for r in rs]
            snrs = np.asarray([m["snr"] for m in ms], dtype=float)
            ns = np.asarray([m["n"] for m in ms], dtype=float)
            out.append(dict(
                pt=pno, x=rs[0]["x"], y=rs[0]["y"], nb=len(rs),
                nmin=int(np.nanmin(ns)), nmax=int(np.nanmax(ns)),
                fs=float(np.nanmedian([m["fs"] for m in ms])),
                win=float(np.nanmedian([m["dur_ms"] for m in ms])),
                pos=float(np.nanmedian([m["peak_pos"] for m in ms])),
                noise=_agg([m["noise"] for m in ms], agg),
                peak=_agg([m["peak"] for m in ms], agg),
                snr=_agg(snrs, agg),
                npass=int(np.sum(snrs >= th)),
                rate=float(np.mean(snrs >= th) * 100.0),
            ))
        out.sort(key=lambda d: (d["y"] if d["y"] is not None else 0.0,
                                d["x"] if d["x"] is not None else 0.0))
        return out


    # ---- 当前测点模式 ----

    def _stat_sg_aggregate(self, rows):
        """按测点汇总应变片体检结果（SG 视图的表格用）。

        和 IMU 那张表分开：这里只关心「探头抬起那次台阶」，
        跳变 / 噪声 / 比值都是 `strain_gate` 算出来的原值。
        """
        groups = {}
        for r in rows:
            if r.get("sg"):
                groups.setdefault(r["point"], []).append(r)
        out = []
        for pno, rs in groups.items():
            gs = [r["sg"] for r in rs]
            nok = int(sum(bool(g.get("ok")) for g in gs))
            out.append(dict(
                pt=pno, x=rs[0]["x"], y=rs[0]["y"], nb=len(gs), nok=nok,
                rate=nok * 100.0 / len(gs),
                jump=_agg([g.get("jump", np.nan) for g in gs], "中位"),
                noise=_agg([g.get("noise", np.nan) for g in gs], "中位"),
                jr=_agg([g.get("jr", np.nan) for g in gs], "中位")))
        out.sort(key=lambda d: (d["y"] if d["y"] is not None else 0.0,
                                d["x"] if d["x"] is not None else 0.0))
        return out


    def _stat_fill_sg_table(self, rows):
        """SG 视图右侧的表：每个测点多少次有效、跳变和噪声各是多少。"""
        ag = self._stat_sg_aggregate(rows)
        heads = ["测点", "X", "Y", "块数", "有效", "有效率",
                 "跳变", "噪声", "比值"]
        widths = [44, 40, 40, 42, 42, 54, 56, 56, 48]
        body = []
        for d in ag:
            tag = ("g" if d["rate"] >= 99.9 else
                   ("y" if d["rate"] >= 50 else "r"))
            body.append(((
                d["pt"], _fnum(d["x"], 0), _fnum(d["y"], 0), d["nb"],
                d["nok"], f"{d['rate']:.0f}%", _fnum(d["jump"], 0),
                _fnum(d["noise"], 0), _fnum(d["jr"], 1),
            ), tag))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("sg")
        try:
            self.stat_tbl_title.configure(
                text=f"应变片体检（{len(ag)} 个点，跳变 ≥{self._sg_jump:g} ADC "
                     f"且 比值 ≥{self._sg_jr:g}）　点格子看该点分布")
        except tk.TclError:
            pass


    def _stat_render_point(self, rows, ch, th, nbad=0):
        fig = self.stat_fig
        fig.clear()
        rp = [r for r in rows if r["point"] == self.cur_point]
        if not rp:
            self._stat_draw_msg("当前测点没有可用数据")
            return
        rp.sort(key=lambda r: (r["sample"] or 0))

        gs = _mpl.GridSpec(1, 2, figure=fig, width_ratios=[1.5, 1.0],
                      left=0.075, right=0.975, top=0.88, bottom=0.13,
                      wspace=0.26)
        ax1 = fig.add_subplot(gs[0, 0])
        ax2 = fig.add_subplot(gs[0, 1])
        self._stat_overlay(ax1, rp, ch, th)

        ax2.clear()
        snr = np.asarray([r["m"][ch]["snr"] for r in rp], dtype=float)
        smp = [r["sample"] for r in rp]
        idx = np.arange(len(rp))
        ax2.bar(idx, snr, width=.75, alpha=.85,
                color=["#2e7d32" if v >= th else "#c62828" for v in snr])
        ax2.axhline(th, color="#ef6c00", lw=1.4, ls="--",
                    label=f"阈值 {th:g}")
        # 动态范围大才用对数轴；只有几倍差距时对数轴会把柱子压成一样高
        top = max(float(np.nanmax(snr)), th) * 1.35
        if snr.max() / max(float(np.nanmin(snr)), 1e-9) > 20:
            ax2.set_yscale("log")
            ax2.set_ylim(max(float(np.nanmin(snr)) * 0.6, 1e-3), top)
        else:
            ax2.set_ylim(0, top)
        step = max(1, len(idx) // 12)
        ax2.set_xticks(idx[::step])
        ax2.set_xticklabels([str(smp[i]) for i in idx[::step]], fontsize=7.5)
        ax2.set_xlabel("第几次采集", fontsize=8.5)
        ax2.set_ylabel("SNR（对数）" if ax2.get_yscale() == "log" else "SNR",
                       fontsize=8.5)
        ax2.set_title(f"逐次 SNR：通过 {int(np.sum(snr >= th))}/{snr.size}",
                      fontsize=9.5, fontweight="bold")
        ax2.grid(True, axis="y", alpha=.25)
        ax2.tick_params(labelsize=8)
        ax2.legend(fontsize=7.5)

        b = self.log.block_meta(self.cur_idx)
        sg_txt = f"　已剔除应变片失效 {nbad} 条" if nbad else ""
        fig.suptitle(
            f"当前测点 {b['point']}/{b['point_total']}"
            f"（X={_fnum(b.get('x'), 1)}, Y={_fnum(b.get('y'), 1)}）"
            f"　{ch.upper()}　{rp[0]['m'][ch]['n']} 点/块　{len(rp)} 次采集"
            f"{sg_txt}",
            fontsize=10.5, fontweight="bold")
        self.stat_canvas.draw_idle()
        self._stat_fill_point_table(rp, ch, th)


    # ---- 表格 ----

    @staticmethod
    def _stat_set_cols(tree, heads, widths, body):
        """重设列 + 重填行（两种模式共用同一个 Treeview）。"""
        cols = [f"c{i}" for i in range(len(heads))]
        tree.configure(columns=cols, displaycolumns=cols)
        for cid, text, w in zip(cols, heads, widths):
            tree.heading(cid, text=text)
            tree.column(cid, width=w, anchor="center", stretch=False)
        for it in tree.get_children():
            tree.delete(it)
        for vals, tag in body:
            tree.insert("", "end", values=vals, tags=(tag,) if tag else ())


    def _stat_fill_grid_table(self, rows, ch, th, nbad=0):
        ag = self._stat_aggregate(rows, ch, th)
        heads = ["测点", "X", "Y", "块数", "样本 min~max", "fs Hz", "窗口 ms",
                 "峰位 %", "噪声", "撞击峰", "SNR", "通过", "通过率"]
        widths = [42, 38, 38, 38, 86, 48, 54, 46, 64, 74, 50, 42, 50]
        body = []
        for d in ag:
            tag = ("g" if d["rate"] >= 90 else
                   ("y" if d["rate"] >= 50 else "r"))
            n_txt = (f"{d['nmin']}" if d["nmin"] == d["nmax"]
                     else f"{d['nmin']}~{d['nmax']}")
            body.append(((
                d["pt"], _fnum(d["x"], 0), _fnum(d["y"], 0), d["nb"], n_txt,
                _fnum(d["fs"], 0), _fnum(d["win"], 0), _fnum(d["pos"], 0),
                _fnum(d["noise"], 0), _fnum(d["peak"], 0),
                _fnum(d["snr"], 1), f"{d['npass']}/{d['nb']}",
                f"{d['rate']:.0f}%",
            ), tag))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("grid")
        sg_txt = (f"　已剔除应变片失效 {nbad} 条" if nbad else "")
        try:
            self.stat_tbl_title.configure(
                text=f"按测点汇总（{len(ag)} 个点，SNR ≥ {th:g}）{sg_txt}"
                     f"　点格子看该点分布 / 双击跳测点")
        except tk.TclError:
            pass


    def _stat_set_mode(self, mode):
        """右侧表当前在说什么：grid（汇总）/ pick（单点分布）/ point / sg /
        freq（频段汇总）/ freqpick（某测点的频段分布）/
        ratio（K 汇总）/ ratiopick（某测点逐轮）。

        只有 pick / freqpick / ratiopick 才显示「← 汇总」按钮，其余模式藏起来。
        """
        self._stat_tbl_mode = mode
        btn = getattr(self, "stat_pick_back", None)
        if btn is None:
            return
        try:
            if mode in ("pick", "freqpick", "ratiopick"):
                btn.grid()
            else:
                btn.grid_remove()
        except tk.TclError:
            pass


    def _stat_fill_pick_table(self, rows, ch, th, nbad=0, sg_rows=None):
        """点中某个坐标格后，右侧列出这个测点**所有块**的值，按指标排序。

        这就是「点 5,5 这一格 → 右边跳出 5,5 这个点所有的 SNR，从大到小排」。
        排序指标跟着当前视图走：

          SNR / 成功率 → SNR
          数值         → 撞击峰（幅值）
          SG           → 台阶信噪比（跳变 ÷ 噪声）

        返回 True = 填好了；False = 这个坐标在数据里找不到（换了文件之类），
        调用方会退回「按测点汇总」，不需要另外清状态。
        """
        pick = getattr(self, "_stat_pick", None)
        if not pick:
            return False
        x0, y0 = float(pick[0]), float(pick[1])
        sg_mode = sg_rows is not None
        src = sg_rows if sg_mode else rows
        rp = [r for r in src
              if r.get("x") is not None and r.get("y") is not None
              and abs(float(r["x"]) - x0) < 1e-6
              and abs(float(r["y"]) - y0) < 1e-6]
        if not rp:
            # 空格子也要给个回应，否则点了像没反应。换了文件的情况在
            # `_stat_render` 里已经靠 `_stat_pick_log` 把选中清掉了，
            # 所以走到这里就是「这个坐标确实没有数据」。
            self._stat_set_cols(self.stat_tree, ["提示"], [480],
                                [(("该测点没有可用数据"
                                   "（可能全部被判应变片失效，"
                                   "把「记录范围」切到「全部记录」看看）",),
                                  "dim")])
            self._stat_set_mode("pick")
            self._stat_pick_sorted = []
            try:
                self.stat_tbl_title.configure(
                    text=f"测点（X={x0:g}, Y={y0:g}）　没有可用数据")
            except tk.TclError:
                pass
            return True

        def _k(v):
            """排序键：非数值统一沉到最底下，别让 NaN 把顺序搅乱。"""
            try:
                v = float(v)
            except (TypeError, ValueError):
                return float("-inf")
            return v if np.isfinite(v) else float("-inf")

        if sg_mode:
            mname = "台阶信噪比"
            keyf = lambda r: _k((r.get("sg") or {}).get("jr"))      # noqa: E731
        elif self._stat_view_mode() == "num":
            mname = "撞击峰"
            keyf = lambda r: _k(((r.get("m") or {}).get(ch) or {})  # noqa: E731
                                .get("peak"))
        else:
            mname = "SNR"
            keyf = lambda r: _k(((r.get("m") or {}).get(ch) or {})  # noqa: E731
                                .get("snr"))
        desc = bool(getattr(self, "_stat_pick_desc", True))
        rp.sort(key=keyf, reverse=desc)

        body = []
        for n, r in enumerate(rp, 1):
            blk_no = int(r.get("idx", 0)) + 1
            if sg_mode:
                g = r.get("sg") or {}
                ok = bool(g.get("ok"))
                body.append(((
                    n, _fnum(g.get("jr"), 1), "✔" if ok else "✘",
                    r.get("sample"), blk_no,
                    _fnum(g.get("jump"), 0), _fnum(g.get("noise"), 0),
                ), "g" if ok else "r"))
            else:
                m = (r.get("m") or {}).get(ch) or {}
                ok = _k(m.get("snr")) >= th
                body.append(((
                    n, _fnum(m.get("snr"), 1), r.get("sample"), blk_no,
                    _fnum(m.get("peak"), 0), _fnum(m.get("noise"), 0),
                    m.get("n"), _fnum(m.get("fs"), 0),
                    _fnum(m.get("dur_ms"), 0), _fnum(m.get("peak_pos"), 0),
                    "✔" if ok else "✘",
                ), "g" if ok else "r"))

        if sg_mode:
            # 排序用的那一列放在第 2 列：右侧面板只有 300 多像素宽，
            # 排到后面就得横向拖才看得见，等于白排
            heads = ["#", "比值", "有效", "第几次", "块号", "跳变", "噪声"]
            widths = [28, 52, 44, 50, 46, 72, 72]
        else:
            heads = ["#", "SNR", "第几次", "块号", "撞击峰", "噪声",
                     "点数", "fs Hz", "窗口 ms", "峰位 %", "判定"]
            widths = [28, 54, 50, 46, 76, 76, 42, 46, 52, 46, 36]
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("pick")
        self._stat_pick_sorted = rp

        order = "降序" if desc else "升序"
        # 失效条数要按**这个测点**数，不能用全文件的 nbad ——
        # 单点表里写「剔除 6 条」会让人以为这 6 条是这个点的
        nb_pt = 0
        for r in (self._stat_rows or []):
            g = r.get("sg")
            if g is None or g.get("ok", True):
                continue
            if r.get("x") is None or r.get("y") is None:
                continue
            if (abs(float(r["x"]) - x0) < 1e-6
                    and abs(float(r["y"]) - y0) < 1e-6):
                nb_pt += 1
        extra = f"（失效 {nb_pt} 条已剔除）" if (nb_pt and not sg_mode) else ""
        try:
            self.stat_tbl_title.configure(
                text=f"测点 {rp[0].get('point')}（X={x0:g}, Y={y0:g}）"
                     f"　{len(rp)} 块{extra} · 按 {mname} {order}")
        except tk.TclError:
            pass
        return True


    def _stat_fill_point_table(self, rp, ch, th):
        heads = ["第几次", "点数", "fs Hz", "窗口 ms", "峰位 %",
                 "噪声", "撞击峰", "SNR", "判定"]
        widths = [54, 50, 54, 62, 52, 74, 88, 58, 44]
        body = []
        for r in rp:
            m = r["m"][ch]
            ok = m["snr"] >= th
            body.append(((
                r["sample"], m["n"], _fnum(m["fs"], 0), _fnum(m["dur_ms"], 0),
                _fnum(m["peak_pos"], 0), _fnum(m["noise"], 0),
                _fnum(m["peak"], 0), _fnum(m["snr"], 1),
                "✔" if ok else "✘",
            ), "g" if ok else "r"))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("point")
        try:
            self.stat_tbl_title.configure(
                text=f"当前测点逐次明细（{len(rp)} 次，SNR ≥ {th:g}）"
                     f"　双击一行跳到该次采集")
        except tk.TclError:
            pass


    def _stat_tree_activate(self, _event=None):
        """双击表格：汇总模式跳到该测点，分布模式跳到那一块，当前测点跳该次采集。

        跳完落到「波形」页看这一条（和筛选 / 偏移页双击一致），计算页也停在同一条。
        """
        if self.log is None:
            return
        sel = self.stat_tree.selection()
        if not sel:
            return
        vals = self.stat_tree.item(sel[0], "values")
        try:
            if self._stat_tbl_mode == "pick":
                # 按「行号」回查排好序的那一份，不靠列位置 ——
                # 列顺序以后怎么调都不会把跳转搞坏
                pos = self.stat_tree.index(sel[0])
                rp = getattr(self, "_stat_pick_sorted", []) or []
                if not (0 <= pos < len(rp)):
                    return
                idx = int(rp[pos].get("idx", -1))
                if not (0 <= idx < self.log.n_blocks):
                    return
                # 直接按全局块号定位：不用「先回测点再找第几次」绕一圈
                # （不同测点的第 N 次不是同一个块，绕一圈容易落错）
                self._goto_block(idx)
            elif self.stat_mode_var.get() == "当前测点":
                self.set_sample(int(float(vals[0])))
            else:
                pno = int(float(vals[0]))
                pts = [p["point"] for p in self.log.points]
                if pno not in pts:
                    return
                self._goto_point_pos(pts.index(pno))
            self._stat_after_jump()
        except (ValueError, IndexError, TypeError, tk.TclError):
            return

    def _stat_after_jump(self):
        """双击统计表跳完：切到波形页，并让计算页也停在同一条。

        计算页平时跟「自动刷新」走（默认勾着，换块时已经重画过）；
        那个勾去掉后它就不动了，双击一行是明确要看这一条 —— 不管勾没勾都补画一次。
        """
        cp = getattr(self, "calc_panel", None)
        if cp is not None:
            try:
                if not cp.follow_var.get():
                    cp.plot()
            except (AttributeError, tk.TclError):
                pass
        try:
            self.nb.select(self.page_wave)
        except (tk.TclError, AttributeError):
            pass


    # ---- 导出 / 与计算页同步 ----

    def _stat_export(self):
        """导出统计 CSV：先一段口径说明，再按测点汇总，最后逐条明细。"""
        if not self._stat_rows:
            messagebox.showinfo("提示", "还没有统计数据，先点「重算」",
                                parent=self)
            return
        ch = self.stat_ch_var.get() or self._stat_default_channel()
        th = self._stat_threshold()
        prm = self._stat_params()
        rows, nbad = self._stat_pick_rows(ch)
        if self._stat_view_mode() == "ratio":
            # 和屏幕上的「动态阈值」视图保持同一批块：那一组不套 SNR 判据、
            # 也不套应变片剔除（倍率跟这两件事无关）。不这样的话，
            # 应变片判据把整份文件都判失效时，导出的 K 表会是空的。
            rows = [r for r in (self._stat_rows or [])
                    if (r.get("ratio") or {}).get(ch) is not None]
            nbad = 0
        name = self.log.path.replace("\\", "/").split("/")[-1]
        path = filedialog.asksaveasfilename(
            parent=self, title="导出统计数据", defaultextension=".csv",
            initialfile=f"统计_{name.rsplit('.', 1)[0]}_{ch}.csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["# 文件", name])
                w.writerow(["# 通道", ch])
                calc = getattr(self, "_calc_prm", None)
                _prm_csv = self._stat_params()
                bb = (_prm_csv.get("by_block")
                      or (calc or {}).get("by_block") or {})
                bp = (_prm_csv.get("by_point")
                      or (calc or {}).get("by_point") or {})
                if bb:
                    cnt = {}
                    for v in bb.values():
                        cnt[v] = cnt.get(v, 0) + 1
                    w.writerow(["# 公式（来自计算页·自动频点陷波）",
                                f"按块用文件记录的 notch_freq_hz：{len(bb)} 块，"
                                f"共 {len(cnt)} 种公式"])
                    for e, c in cnt.items():
                        w.writerow([f"# 公式（{c} 块）", e])
                elif bp:
                    w.writerow(["# 公式（来自计算页·自动频点陷波）",
                                f"按坐标自适应：{len(bp)} 个测点，"
                                f"每个测点用自己的 3 个频点陷波"])
                    for k in sorted(bp, key=lambda v: (str(type(v)), str(v))):
                        w.writerow([f"# 测点 {k} 公式", bp[k]])
                elif calc and calc.get("expr"):
                    w.writerow(["# 公式（来自计算页）", calc["expr"]])
                    if self._log_has_block_notch():
                        w.writerow(["# 注意",
                                    "所有块共用这一条公式；文件每块都记录了 "
                                    "notch_freq_hz，点计算页「自动频点陷波」"
                                    "恢复按块口径"])
                else:
                    w.writerow(["# 公式（默认）",
                                f"y = notch({ch}, {prm['f0']:g}, "
                                f"{prm['q']:g})"])
                w.writerow(["# 噪声",
                            f"文件记录的 notch_noise（无则 max(|y| 前 {100 - prm['tail']:g}%)）"])
                w.writerow(["# 撞击峰", f"max(|y| 后 {prm['tail']:g}%)"])
                w.writerow(["# SNR", "撞击峰 / 噪声"])
                w.writerow(["# 通过判据", f"SNR >= {th:g}"])
                w.writerow(["# 对齐方式", self.stat_align_var.get()])
                w.writerow(["# 热力图视图", self.stat_view_var.get()])
                scope = getattr(self, "stat_scope_var", None)
                w.writerow(["# 记录范围",
                            (scope.get() if scope else "剔除应变片失败")])
                _npt = int(self._stat_params().get("npt") or 0)
                if _npt > 0:
                    w.writerow(["# 测点范围", f"只算前 {_npt} 个测点"])
                if nbad:
                    w.writerow(["# 应变片失效",
                                f"{nbad} 条（末端跳变 < {self._sg_jump:g} ADC "
                                f"或 跳变/噪声 < {self._sg_jr:g}；"
                                f"基线取前 n-{self._sg_flat} 点）"
                                + ("，已剔除" if (scope is None or
                                                scope.get() != "全部记录")
                                   else "，仍计入")])
                w.writerow([])
                w.writerow(["测点", "X", "Y", "块数", "样本min", "样本max",
                            "fs Hz", "窗口 ms", "峰位 %", "噪声", "撞击峰",
                            "SNR", "通过数", "通过率 %"])
                for d in self._stat_aggregate(rows, ch, th):
                    w.writerow([d["pt"], _fnum(d["x"], 3), _fnum(d["y"], 3),
                                d["nb"], d["nmin"], d["nmax"],
                                _fnum(d["fs"], 2), _fnum(d["win"], 1),
                                _fnum(d["pos"], 1), _fnum(d["noise"], 1),
                                _fnum(d["peak"], 1), _fnum(d["snr"], 3),
                                d["npass"], f"{d['rate']:.1f}"])
                # 视图切到「动态阈值」时，附一段 K 表 —— 这张表是直接灌固件用的
                if self._stat_view_mode() == "ratio":
                    tb = self._stat_ratio_table(rows, ch)
                    w.writerow([])
                    w.writerow(["# 动态阈值：倍率 / 比例（V49 口径，不做归一化）"])
                    w.writerow(["# 底噪",
                                f"max(({ch}[:{prm['rhead']}] - "
                                f"median({ch}[:{prm['rhead']}]))^2)"])
                    w.writerow(["# 峰值",
                                f"max((base_sub({ch}, {prm['rwin']}))^2 的"
                                f"最后 {prm['tail']:g}%)"])
                    w.writerow(["# 倍率", "峰值 / 底噪"])
                    w.writerow(["# 单次",
                                "同一轮同一点多块取中位，不除以任何数"])
                    w.writerow(["# 综合",
                                f"全部 {len(tb['runs'])} 轮的块合并取中位"])
                    w.writerow(["# 建议阈值",
                                f"= {th:g} × (该点中位 ÷ 全点中位)，比例限 "
                                f"{RATIO_K_MIN:g}~{RATIO_K_MAX:g}"])
                    w.writerow(["测点", "X", "Y", "块数", "中位倍率", "最大倍率",
                                "跨轮IQR %", "建议阈值"])
                    for kk in sorted(tb["keys"],
                                     key=lambda k: -(tb["med"].get(k) or 0)):
                        krel = tb["krel"].get(kk, float("nan"))
                        kc = (min(max(krel, RATIO_K_MIN), RATIO_K_MAX)
                              if np.isfinite(krel) else float("nan"))
                        iq = tb["iqr"].get(kk, float("nan"))
                        w.writerow([tb["pt"].get(kk, ""),
                                    _fnum(kk[0], 3), _fnum(kk[1], 3),
                                    tb["n"].get(kk, 0),
                                    _fnum(tb["med"].get(kk), 2),
                                    _fnum(tb["mx"].get(kk), 2),
                                    "" if not np.isfinite(iq)
                                    else f"{iq * 100:.1f}",
                                    _fnum(th * kc, 3)])
                    # 逐轮明细：每轮每点的倍率（单次图取的就是这一列）
                    w.writerow([])
                    w.writerow(["# 逐轮明细",
                                "倍率 = 该轮该点多块中位，原始值不归一"])
                    w.writerow(["第几次", "测点", "X", "Y", "块数", "倍率"])
                    for run in tb["runs"]:
                        for kk in sorted(tb["raw_run"].get(run, {})):
                            w.writerow(["—" if run is None else f"{run:g}",
                                        tb["pt"].get(kk, ""),
                                        _fnum(kk[0], 3), _fnum(kk[1], 3),
                                        tb["cnt_run"][run].get(kk, 0),
                                        _fnum(tb["raw_run"][run][kk], 2)])
                # 视图切到 SG 时，再附一段应变片体检（按全部记录，含失效）
                sgr = (self._stat_sg_rows()
                       if self._stat_view_mode() == "sg" else [])
                if sgr:
                    w.writerow([])
                    w.writerow(["应变片体检（全部记录，含失效）"])
                    w.writerow(["# 判据", f"跳变 >= {self._sg_jump:g} ADC 且 "
                                          f"跳变/噪声 >= {self._sg_jr:g}"])
                    w.writerow(["测点", "X", "Y", "块数", "有效数",
                                "有效率 %", "跳变中位", "噪声中位", "比值中位"])
                    for d in self._stat_sg_aggregate(sgr):
                        w.writerow([d["pt"], _fnum(d["x"], 3),
                                    _fnum(d["y"], 3), d["nb"], d["nok"],
                                    f"{d['rate']:.1f}", _fnum(d["jump"], 1),
                                    _fnum(d["noise"], 2), _fnum(d["jr"], 2)])
                w.writerow([])
                w.writerow(["逐条明细"])
                w.writerow(["测点", "X", "Y", "第几次", "点数", "fs Hz",
                            "窗口 ms", "峰位 %", "噪声", "撞击峰", "SNR",
                            "判定"])
                for r in rows:
                    m = r["m"][ch]
                    w.writerow([r["point"], _fnum(r["x"], 3),
                                _fnum(r["y"], 3), r["sample"], m["n"],
                                _fnum(m["fs"], 2), _fnum(m["dur_ms"], 1),
                                _fnum(m["peak_pos"], 1),
                                _fnum(m["noise"], 1), _fnum(m["peak"], 1),
                                _fnum(m["snr"], 3),
                                "通过" if m["snr"] >= th else "不通过"])
        except OSError as e:
            messagebox.showerror("错误", f"写文件失败：\n{e}", parent=self)
            return
        messagebox.showinfo("完成", f"已导出：\n{path}", parent=self)


    # ---------------- 导出 HTML 报告 ----------------

    def _export_report(self):
        '''导出报告：只导出「当前所在页签」的数据，生成单文件 HTML。

        当前停在哪个页就只导哪一页：
          统计 → SNR/成功率热点图 + 汇总表 + 逐次明细
          计算 → 表达式曲线 + 数值摘要
          频谱 → 幅值谱 / Welch / 时频图 + 主峰表
          偏移 → 明细 + 统计摘要 + 各点达标判定 + 探点热点图
          筛选 → 判据公式（默认 = 计算页公式）+ 四类统计 + 逐块结果 + 曲线图
          波形 / 数据表 / 拐点 / 时间 / 网床 → 该页的图 + 表格（通用抓取）
        图片走 base64 内嵌，报告是一个 .html 单文件，可以直接发出去。
        '''
        if self.log is None:
            messagebox.showinfo("提示", "请先打开文件（Ctrl+O）", parent=self)
            return
        name = os.path.basename(self.log.path)
        stem = os.path.splitext(name)[0]

        # 当前页签 → 标识 / 中文名
        cur = str(self.nb.select())
        page_map = {
            str(getattr(self, "page_wave", "")): "wave",
            str(getattr(self, "page_table", "")): "table",
            str(getattr(self, "page_stat", "")): "stat",
            str(getattr(self, "page_calc", "")): "calc",
            str(getattr(self, "page_knee", "")): "knee",
            str(getattr(self, "page_spec", "")): "spec",
            str(getattr(self, "page_time", "")): "time",
            str(getattr(self, "page_mesh", "")): "mesh",
            str(getattr(self, "page_filter", "")): "filter",
            str(getattr(self, "page_bst", "")): "bst",
        }
        page_key = page_map.get(cur, "stat")
        page_name = {"wave": "波形", "table": "数据表", "stat": "统计",
                     "calc": "计算", "knee": "拐点", "spec": "频谱",
                     "time": "时间", "mesh": "网床", "filter": "筛选",
                     "bst": "偏移"}.get(page_key, page_key)

        parts = []
        parts.append(f"<h1>{_esc(name)}　{page_name}报告</h1>")
        parts.append(
            f'<p class="meta">只导出当前「{_esc(page_name)}」页的数据　·　'
            f'{self.log.n_blocks} 块记录　·　'
            f'生成于 {time.strftime("%Y-%m-%d %H:%M")}</p>')

        if page_key == "stat":
            ch = self.stat_ch_var.get() or self._stat_default_channel()
            th = self._stat_threshold()
            prm = self._stat_params()
            rows, nbad = self._stat_pick_rows(ch)
            if not rows:
                messagebox.showinfo(
                    "提示",
                    "统计数据还没算完。\n\n"
                    "先到「统计」页点一下「重算」，等进度跑完再导出报告。",
                    parent=self)
                return

            name = os.path.basename(self.log.path)
            cname = ch.upper() if ch != "raw" else self._strain_name()
            agg = self.stat_agg_var.get()
            view_txt = self.stat_view_var.get()
            snrs = np.asarray([r["m"][ch]["snr"] for r in rows], dtype=float)
            noises = np.asarray([r["m"][ch]["noise"] for r in rows], dtype=float)
            peaks = np.asarray([r["m"][ch]["peak"] for r in rows], dtype=float)
            rate = float(np.mean(snrs >= th) * 100.0)
            npt = len({r["point"] for r in rows})
            scope = getattr(self, "stat_scope_var", None)
            allrec = scope is not None and scope.get() == "全部记录"
            calc = getattr(self, "_calc_prm", None)
            bb = (calc or {}).get("by_block") or {}
            bp = (calc or {}).get("by_point") or {}
            if bb:
                f_txt = (f"自动频点陷波（按块用文件记录的 3 个频点）："
                         f"{len(bb)} 块，共 {len(set(bb.values()))} 种公式")
                f_src = "计算页「自动频点陷波」按钮（notch_freq_hz）"
            elif bp:
                f_txt = (f"自动频点陷波（按坐标自适应）：{len(bp)} 个测点，"
                         f"每个测点用自己的 3 个频点陷波")
                f_src = "计算页「自动频点陷波」按钮"
            elif calc and calc.get("expr"):
                f_txt = calc["expr"]
                f_src = "计算页表达式"
            else:
                f_txt = (f"notch({cname}, {prm['f0']:g}, {prm['q']:g}) → "
                         f"diff → square → movmean({prm['smooth']})")
                f_src = "计算页还没设公式，用默认口径"

            # 统计页 meta
            _cn = ch.upper() if ch != "raw" else self._strain_name()
            parts.append(f'<p class="meta">统计通道 {_esc(_cn)}　·　'
                         f'{len(rows)} 条统计记录　·　阈值 {th:g}</p>')
            # ---------- 关键指标 ----------
            parts.append('<div class="kpi">' + "".join(
                f"<div><span>{_esc(k)}</span><b>{_esc(v)}</b></div>"
                for k, v in (
                    ("成功率", f"{rate:.0f}%"),
                    ("SNR 中位", f"{float(np.median(snrs)):.1f}"),
                    ("噪声中位", _fmt(np.median(noises), 0)),
                    ("撞击峰中位", _fmt(np.median(peaks), 0)),
                    ("统计块数", f"{snrs.size}"),
                    ("通道 / 阈值", f"{cname} ≥ {th:g}"),
                    ("应变片失效", (f"{nbad} 条" + ("·仍计入" if allrec else "·已剔除"))
                     if nbad else "无"),
                )) + "</div>")

            # ---------- 0 口径 ----------
            parts.append("<h2>0　口径</h2>")
            parts.append(f'<div class="formula">{_esc(f_txt)}'
                         f'<br><span style="color:#8a95a3">— {_esc(f_src)}</span>'
                         '</div>')
            parts.append(
                '<div class="note">'
                '逐块按计算页公式算出结果 <code>y</code>；'
                '噪声 = 日志每块记录的 <code>notch_noise</code>'
                f'（没有该字段才退回 max(|y| 前 {100 - prm["tail"]:g}%)）　·　'
                f'撞击峰 = max(|y| 后 {prm["tail"]:g}%)　·　SNR = 撞击峰 ÷ 噪声。<br>'
                '两者都取<b>最大值</b>而不是中位数：采集端是固定阈值实时判触发，'
                '一次毛刺就会误触，用中位数会把这种风险藏起来。<br>'
                f'热力图视图：{_esc(view_txt)}'
                '（「数值」视图里格子数字是幅值；「SG」视图左图是应变片有效率、'
                '右图是 SNR，按全部记录算，不受「记录范围」影响）<br>'
                f'统计量取{_esc(agg)}；每点最多算 '
                f'{prm["capb"] if prm["capb"] else "全部"} 块'
                '（大日志按等间隔抽样，热力图照样准）。<br>'
                + (f'<b>应变片失效 {nbad} 条已剔除</b>：末端单点跳变 '
                   f'&lt; {self._sg_jump:g} ADC 或 跳变 ÷ 基线噪声 '
                   f'&lt; {self._sg_jr:g}'
                   '（调零失败，整条作废，分母不含它们）。'
                   if (nbad and not allrec) else
                   (f'本报告按「全部记录」统计，其中 {nbad} 条应变片失效记录仍计在分母里。'
                    if nbad else ''))
                + '</div>')
            # ---------- 1 统计 ----------
            parts.append("<h2>1　统计</h2>")
            sgr = self._stat_sg_rows() if self._stat_view_mode() == "sg" else []
            rfig = _mpl.Figure(figsize=(9.8, 8.0), dpi=115)
            if self._stat_grid_figure(rfig, rows, ch, th, nbad, rows_all=sgr):
                parts.append(f'<img src="data:image/png;base64,'
                             f'{_fig_png(rfig, 115)}">')
            else:
                parts.append('<div class="note">本文件没有网格坐标（扁平记录），'
                             '没有热点图。</div>')

            # SG 视图额外附一张应变片体检表（全部记录，含失效）
            if sgr:
                sag = self._stat_sg_aggregate(sgr)
                parts.append(f"<h3>应变片体检（{len(sag)} 个点 / 全部 "
                             f"{len(sgr)} 块含失效）</h3>")
                parts.append(_html_table(
                    ["测点", "X", "Y", "块数", "有效", "有效率",
                     "跳变", "噪声", "比值"],
                    [[d["pt"], _fmt(d["x"], 0), _fmt(d["y"], 0), d["nb"],
                      d["nok"], f"{d['rate']:.0f}%", _fmt(d["jump"], 0),
                      _fmt(d["noise"], 0), _fmt(d["jr"], 1)] for d in sag]))

            ag = self._stat_aggregate(rows, ch, th)
            heads = ["测点", "X", "Y", "块数", "fs Hz", "窗口 ms", "峰位 %",
                     "噪声", "撞击峰", "SNR", "通过", "通过率"]
            body = [[d["pt"], _fmt(d["x"], 0), _fmt(d["y"], 0), d["nb"],
                     _fmt(d["fs"], 0), _fmt(d["win"], 0), _fmt(d["pos"], 0),
                     _fmt(d["noise"], 0), _fmt(d["peak"], 0), _fmt(d["snr"], 1),
                     f"{d['npass']}/{d['nb']}", f"{d['rate']:.0f}%"]
                    for d in ag]
            parts.append(f"<h3>按测点汇总（{len(ag)} 个点，SNR ≥ {th:g}）</h3>")
            parts.append(_html_table(heads, body))

            # 当前测点逐次明细（截 30 行，全量看界面上的表或导 CSV）
            rp = sorted([r for r in rows if r["point"] == self.cur_point],
                        key=lambda r: (r["sample"] or 0))
            if rp:
                show = rp[:30]
                body = []
                for r in show:
                    m = r["m"][ch]
                    ok = m["snr"] >= th
                    body.append([r["sample"], m["n"], _fmt(m["fs"], 0),
                                 _fmt(m["dur_ms"], 0), _fmt(m["peak_pos"], 0),
                                 _fmt(m["noise"], 0), _fmt(m["peak"], 0),
                                 _fmt(m["snr"], 1), "✔" if ok else "✘"])
                parts.append(f"<h3>当前测点 {self.cur_point} 的逐次明细"
                             f"（{len(rp)} 次"
                             + (f"，只列前 {len(show)} 次" if len(rp) > len(show)
                                else "") + "）</h3>")
                parts.append(_html_table(
                    ["第几次", "点数", "fs Hz", "窗口 ms", "峰位 %", "噪声",
                     "撞击峰", "SNR", "判定"], body))
        elif page_key == "calc":
            # ---------- 2 计算 ----------
            parts.append("<h2>2　计算</h2>")
            cp = self.calc_panel
            cres = getattr(cp, "_res", None) if cp is not None else None
            if not cres:
                parts.append('<div class="note">「计算」页还没出过结果。'
                             '去那边按一下「绘图」，再导出这一节就有内容了。'
                             '</div>')
            else:
                parts.append('<div class="formula">'
                             + "<br>".join(_esc(e) for e in cres) + "</div>")
                parts.append(f'<img src="data:image/png;base64,'
                             f'{_fig_png(cp.fig, 115)}">')
                body = []
                for e, arr in cres.items():
                    a = np.asarray(arr, dtype=float)
                    fin = a[np.isfinite(a)]
                    if fin.size:
                        body.append([e, fin.size, _fmt(fin.min(), 2),
                                     _fmt(fin.max(), 2), _fmt(fin.mean(), 2),
                                     _fmt(fin.std(), 2), _fmt(_ac_rms(a), 3)])
                    else:
                        body.append([e, 0, "—", "—", "—", "—", "—"])
                parts.append("<h3>表达式数值摘要</h3>")
                parts.append(_html_table(
                    ["表达式", "点数", "最小", "最大", "均值", "标准差",
                     "交流 RMS"], body, left_cols=1))
        elif page_key == "spec":
            # ---------- 3 频谱 ----------
            parts.append("<h2>3　频谱</h2>")
            sp = self.spec_panel
            sres = getattr(sp, "_res", None) if sp is not None else None
            if not sres:
                parts.append('<div class="note">「频谱」页还没出过结果。'
                             '去那边按一下「绘图」，再导出这一节就有内容了。'
                             '</div>')
            else:
                parts.append(
                    f'<p class="meta">方法 {_esc(sp.method_var.get())}　·　'
                    f'窗 {_esc(sp.win_var.get())}　·　'
                    f'{_esc(sp.status_var.get())}</p>')
                parts.append(f'<img src="data:image/png;base64,'
                             f'{_fig_png(sp.fig, 115)}">')
                heads = ["通道", "点数", "df Hz", "主峰1 Hz", "幅值", "能量占比",
                         "主峰2 Hz", "幅值", "主峰3 Hz", "幅值"]
                body = []
                for label, r in sres.items():
                    if not isinstance(r, dict) or "y" not in r:
                        continue
                    f, y = r["f"], r["y"]
                    dfh = r.get("df") or 0.0
                    pw = np.asarray(r["amp"], dtype=float) ** 2
                    row = [label, int(f.size), _fmt(dfh, 3)]
                    for k, j in enumerate(_find_peaks(f, y, k=3, df=dfh)):
                        row += [_fmt(f[j], 1), _fmt(y[j], 2)]
                        if k == 0:
                            row.append(f"{_peak_share(f, pw, j, dfh):.0f}%")
                    while len(row) < len(heads):
                        row.append("—")
                    body.append(row)
                if body:
                    parts.append(f"<h3>各通道主峰（{_esc(sp.method_var.get())}）"
                                 "</h3>")
                    parts.append(_html_table(heads, body, left_cols=1))
                else:
                    parts.append('<div class="note">当前是时频图（STFT），'
                                 '没有单条幅值谱可比，峰表略。</div>')
        elif page_key == "bst":
            # ---------- 4 偏移 ----------
            # 偏移页是惰性创建的，用户可能没点过它；导出前先确保面板存在并已加载日志。
            try:
                if getattr(self, "bst_panel", None) is None:
                    self._ensure_bst()
                if self.bst_panel is not None:
                    self.bst_panel.on_show()
            except Exception:                          # noqa: BLE001
                pass
            bp = getattr(self, "bst_panel", None)
            bdat = bp.report_data() if bp is not None else None
            parts.append("<h2>4　偏移</h2>")
            if not bdat:
                parts.append('<div class="note">「偏移」页还没有数据。'
                             '先打开一份带块头数值字段（如 bst_zoft）的日志，'
                             '到「偏移」页选好指标和点，再来导出这一节。</div>')
            else:
                where = (bdat["sel_xy"] if bdat["sel_xy"]
                         else "全部点")
                mode = "每 3 次取中位" if bdat["group3"] else "全部一起算"
                parts.append(
                    f'<p class="meta">指标 {_esc(bdat["metric"])}　·　{_esc(where)}'
                    f'　·　统计口径：{mode}　·　共 {len(bdat["body"])} 行明细</p>')
                fig = bdat.get("fig")
                if fig is not None:
                    try:
                        parts.append(f'<img src="data:image/png;base64,'
                                     f'{_fig_png(fig, 115)}">')
                    except Exception:                  # noqa: BLE001
                        pass
                parts.append("<h3>统计摘要</h3>")
                parts.append(_html_table(["统计项", "数值"], bdat["stat_rows"]))
                cap = (f"偏移明细（{len(bdat['body'])} 行" +
                       (f"，只列前 30 行" if len(bdat["body"]) > 30 else "") + "）")
                parts.append(f"<h3>{cap}</h3>")
                show = bdat["body"][:30]
                # 前 2 列（块号/坐标）左对齐，数值列居中
                parts.append(_html_table(bdat["heads"], show, left_cols=2))
                if len(bdat["body"]) > 30:
                    parts.append('<div class="note">只列了前 30 行，'
                                 '全量明细请到「偏移」页点「导出 CSV」。</div>')

                # 各点达标判定（极差 ≤ 0.02 且 标准差 ≤ 0.003）
                q = bdat.get("quality")
                if q and q["items"]:
                    nb = q["njudge"] - q["nbad"]
                    parts.append("<h3>各点达标判定</h3>")
                    parts.append(
                        f'<p class="meta">判据：极差 ≤ {q["range_lim"]:g}　且　'
                        f'标准差 ≤ {q["std_lim"]:g}　·　'
                        f'口径：{_esc("每 3 次取中位" if q["group3"] else "原始探测")}'
                        f'　·　'
                        f'<b style="color:#2e9e5b">{nb}/{q["njudge"]} 达标</b>'
                        + (f'　·　<b style="color:#d64541">{q["nbad"]} 不达标</b>'
                           if q["nbad"] else "")
                        + (f'　·　<span style="color:#7a8894">{q["nshort"]} '
                           f'点样本不足（只采到 1 条，判不了）</span>'
                           if q.get("nshort") else "") + "</p>")
                    nfb = sum(1 for it in q["items"] if it.get("fallback"))
                    if nfb:
                        parts.append('<div class="note">有 '
                                    f'{nfb} 点原始探测不足 3 条、按「每3取中位」'
                                    '只剩 1 组；这些点已回退按原始探测值判定'
                                    '（表中「组数」列为 0 的行），避免误标样本不足。</div>')
                    qheads = ["坐标", "组数", "原始条数", "中位数", "极差",
                              "标准差", "极差判定", "标准差判定", "综合"]
                    qbody = []
                    for it in q["items"]:
                        xy = _bst_xy(it["x"], it["y"]) or "—"
                        enough = it.get("enough", True)
                        qbody.append([
                            xy, it.get("n_group", it["n"]),
                            it.get("n_raw", it["n"]),
                            _fmt_sig(it["med"], 4),
                            _fmt_sig(it["rng"], 4) if enough else "—",
                            _fmt_sig(it["std"], 4) if enough else "—",
                            ("✔" if it["ok_rng"] else "✘") if enough else "—",
                            ("✔" if it["ok_std"] else "✘") if enough else "—",
                            (("达标" if it["ok"] else "不达标")
                             + ("（原始）" if it.get("fallback") else ""))
                            if enough else "样本不足"])
                    parts.append(_html_table(qheads, qbody))
        elif page_key == "filter":
            # ---------- 5 筛选（波形评价） ----------
            # 口径和筛选页当前显示完全一致：默认就是「计算」页的公式；
            # 改过计算页公式后回来导出，report_data() 会先按新公式重扫再取数。
            try:
                if getattr(self, "filter_panel", None) is None:
                    self._ensure_filter()
                fp = getattr(self, "filter_panel", None)
                if fp is not None:
                    fp.on_show()
            except Exception:                      # noqa: BLE001
                fp = getattr(self, "filter_panel", None)
            parts.append("<h2>5　筛选 · 波形评价</h2>")
            fdat = fp.report_data() if fp is not None else None
            if not fdat or not fdat.get("n"):
                why = ((fdat or {}).get("note")
                       or "这份日志没有可评价的 IMU 通道，或「计算」页公式不可用。")
                parts.append(
                    f'<div class="note">「筛选」页还没有评价结果：{_esc(why)}'
                    '　先在「计算」页写好公式并让它出图，再回「筛选」页查看 / 重新扫描。</div>')
            else:
                n = int(fdat["n"])
                cls = fdat["classes"]
                by = {c["label"]: c for c in cls}
                parts.append(
                    f'<p class="meta">判据曲线来源：{_esc(fdat["src"])}　·　'
                    f'共 {n} 块参与评价　·　判据曲线公式：</p>')
                parts.append(f'<div class="formula">{_esc(fdat["formula"] or "—")}</div>')
                if fdat.get("auto_note"):
                    parts.append(
                        f'<div class="note">{_esc(fdat["auto_note"])}：每块按自己的公式求值，'
                        '和统计页「自动频点陷波」同一口径。</div>')
                if fdat.get("n_err"):
                    parts.append(
                        f'<div class="note">共 {int(fdat["n_err"])} 块的判据曲线算不出来'
                        '（原因见逐块结果表「说明」列；请到「计算」页检查公式）。</div>')
                kpi = [("评价块数", str(n))]
                for c in cls:
                    kpi.append((c["label"], f'{c["n"]}（{c["pct"]:.1f}%）'))
                parts.append('<div class="kpi">' + "".join(
                    f"<div><span>{_esc(k)}</span><b>{_esc(v)}</b></div>"
                    for k, v in kpi) + "</div>")
                try:
                    fig = fdat.get("fig")
                    if fig is not None:
                        parts.append(f'<img src="data:image/png;base64,'
                                     f'{_fig_png(fig, 115)}">')
                        parts.append(
                            f'<p class="meta">上图：当前选中第 {fdat["selected"]} 块的判据曲线'
                            '（拐点 / 峰值 / 拐点前后拟合段 / 拐角标注）与拐角分布直方图、'
                            '各块拐角散点（按类别着色）。</p>')
                except Exception:                  # noqa: BLE001
                    pass
                body = []
                for c in cls:
                    body.append([
                        c["label"], c["n"], f'{c["pct"]:.1f}%',
                        (f'{c["angle"]:.1f}°' if "angle" in c else "—"),
                        (_fmt(c.get("peak"), 0) if "peak" in c else "—"),
                    ])
                parts.append("<h3>分类统计</h3>")
                parts.append(_html_table(
                    ["类别", "个数", "占比", "拐角中位", "峰值中位"], body))
                if fdat.get("used") and len(fdat["used"]) > 1:
                    parts.append("<h3>回退选用（逐块实际采纳哪一路）</h3>")
                    parts.append(_html_table(["通道 / 路", "块数", "占比"], fdat["used"]))
                parts.append("<h3>判据参数</h3>")
                parts.append(_html_table(["参数", "取值"], fdat["params"], left_cols=1))
                bad = fdat.get("bad") or []
                if bad:
                    parts.append(f"<h3>误触发 / 不好清单（{len(bad)} 块）</h3>")
                    show = bad[:60]
                    parts.append(_html_table(
                        ["类别", "#", "测点", "次", "拐角", "通道"], show))
                    if len(bad) > len(show):
                        parts.append('<div class="note">清单只列前 60 块，'
                                     '完整明细请到「筛选」页点「导出 CSV」。</div>')
                rows = fdat["rows"]
                show = rows[:60]
                parts.append(f"<h3>逐块结果（共 {n} 块，列前 {len(show)} 行）</h3>")
                parts.append(_html_table(
                    ["#", "测点", "次", "类别", "通道", "表达式", "拐角°",
                     "单调比", "峰值", "说明"], show, left_cols=1))
                if n > len(show):
                    parts.append('<div class="note">只列前 60 行；完整逐块结果请到'
                                 '「筛选」页点「导出 CSV」。</div>')
        else:

            # 其它页：抓该页的 figure + Treeview 表格
            page = getattr(self, {"wave": "page_wave", "table": "page_table",
                                  "knee": "page_knee", "time": "page_time",
                                  "mesh": "page_mesh",
                                  "filter": "page_filter"}.get(page_key, ""), None)
            fig = None
            if page_key == "wave":
                fig = getattr(self, "fig", None)
            else:
                _pa = {"knee": "knee_panel", "time": "time_panel",
                       "mesh": "mesh_panel", "filter": "filter_panel"}.get(page_key)
                if _pa:
                    _panel = getattr(self, _pa, None)
                    fig = getattr(_panel, "fig", None) if _panel is not None else None
            if fig is not None:
                try:
                    parts.append(f'<img src="data:image/png;base64,'
                                 f'{_fig_png(fig, 115)}">')
                except Exception:                      # noqa: BLE001
                    pass
            trees = []
            def _walk(w):
                try:
                    for _c in w.winfo_children():
                        if isinstance(_c, ttk.Treeview):
                            trees.append(_c)
                        _walk(_c)
                except tk.TclError:
                    pass
            if page is not None and hasattr(page, "winfo_children"):
                _walk(page)
            for tv in trees:
                cols = [tv.heading(c, "text") for c in tv["columns"]]
                all_ids = list(tv.get_children())
                out = [list(tv.item(iid, "values")) for iid in all_ids[:60]]
                if cols and out:
                    cap = f"表格（{len(out)} 行"
                    if len(all_ids) > 60:
                        cap += "，只列前 60 行"
                    parts.append(f"<h3>{cap}）</h3>")
                    parts.append(_html_table(cols, out))
            if fig is None and not trees:
                parts.append('<div class="note">这一页当前没有可导出的图或表格。'
                             '先到该页点「绘图 / 计算」生成结果，再回来导出。</div>')
        html = (
            '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            f"<title>{_esc(name)} 波形统计报告</title>"
            f"<style>{REPORT_CSS}</style></head><body><div class=\"wrap\">"
            + "\n".join(parts)
            + "<footer>波形分析器　·　作者：周晓伟　·　"
            + time.strftime("%Y-%m-%d %H:%M:%S")
            + "　·　图片已内嵌，单文件可直接转发</footer>"
            "</div></body></html>")

        stem = os.path.splitext(name)[0]
        path = filedialog.asksaveasfilename(
            parent=self, title="导出 HTML 报告", defaultextension=".html",
            filetypes=[("HTML 报告", "*.html"), ("所有文件", "*.*")],
            initialfile=f"报告_{stem}_{page_key}.html")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fp:
                fp.write(html)
        except OSError as e:
            messagebox.showerror("导出失败", f"写文件失败：\n{e}", parent=self)
            return
        if messagebox.askyesno(
                "导出完成",
                f"报告已保存：\n{path}\n\n共 {len(parts)} 个区块，"
                f"约 {len(html) / 1024:.0f} KB。\n\n现在打开看看？",
                parent=self):
            try:
                os.startfile(path)          # 仅 Windows
            except (AttributeError, OSError):
                messagebox.showinfo("提示", f"文件已保存，请手动打开：\n{path}",
                                    parent=self)


    # ---------------- 计算页 → 统计页（唯一的口径来源） ----------------

    def _parse_calc_expr(self):
        """从「计算」页的表达式里取口径：选哪一行、哪个通道、原文是什么。

        2.6.6 起统计页只认计算页的**公式原文**（`expr`）——用 eval 直接算出
        结果 y，再按 95 / 5 取噪声和信号。所以 parses 的核心任务变成了
        「从可能的多行表达式里挑出该当口径的那一行」。

        挑行顺序：
          1. 同一行里既有处理函数（notch / cancel / deny / autocancel /
             baseline）又有 movmean 的 —— 老「能量包络」写法的行；
          2. 任意含处理函数的行（只写 notch 链 / 对消链 / 均值基线）；
          3. 2.6.6 新增：任意引用了通道变量（ax..gz / raw）的行 ——
             这样计算页写 `abs(diff(az))`、`movmean(az, 8)`、`az - mean(az)`
             这类自定义公式时，统计页也照它算，不再要求必须是陷波结构。

        仍然顺带解析 chain / notches / f0 / q / smooth：这些给统计页别的
        功能用（「对消频段」找线、「公式」栏显示、旧代码兜底），但真正的
        指标计算只吃 `expr` 和 `ch`。

        返回 dict(ch, f0, q, notches, chain, smooth, expr)；一行都认不出来
        返回 None。
        """
        panel = getattr(self, "calc_panel", None)
        if panel is None:
            return None
        try:
            text = panel.expr_text.get("1.0", "end")
        except (AttributeError, tk.TclError):
            return None
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        num = r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
        # 平滑点：找以 movmean(..., n) 结尾的行。`.*` 必须贪婪到行尾，
        # 否则会抓到 notch(ay, 125, 20.83) 里的 20.83。仅作指纹/兼容保留。
        sm = METRIC_DEFAULTS["smooth"]
        for ln in lines:
            m2 = re.search(r"movmean\(.*,\s*(" + num + r")\s*\)\s*$", ln)
            if not m2:
                continue
            try:
                sm = max(1, int(round(float(m2.group(1)))))
            except ValueError:
                pass
            break
        # 优先「同一行既有处理函数又有 movmean」的完整能量包络，其次任意含
        # 处理函数的行。三种写法都认：notch 链 / cancel 链 / denoise 一步到位
        keys = ("notch(", "cancel(", "denoise(", "autocancel(", "baseline(")
        for need_movmean in (True, False):
            for ln in lines:
                if not any(k in ln for k in keys):
                    continue
                if need_movmean and "movmean(" not in ln:
                    continue
                ch, ops = filter_chain(ln)
                if not (ch and ops):
                    continue
                nch = [(f, q) for k, f, q in ops if k == "notch"]
                # 没有陷波时，f0 取第一级「真滤波」的频率；只写均值基线的话
                # 那个数字是窗口点数（32），不能当频率用 —— 退回默认 250
                f0 = nch[0][0] if nch else next(
                    (f for k, f, _ in ops if k != "base"),
                    METRIC_DEFAULTS["f0"])
                return dict(ch=ch.lower(),
                            f0=float(f0),
                            q=float(nch[0][1] if nch else METRIC_DEFAULTS["q"]),
                            notches=list(nch), chain=list(ops),
                            smooth=sm, expr=ln)
        # 2.6.6：任意表达式 —— 一行里引用了哪个通道变量就用哪一列当默认轴。
        # 计算页默认那一行 `ax + ay - az` 也能被认出来（ch 取第一个出现的 ax）。
        chans = set(IMU_CHANNELS) | {"raw"}
        for ln in lines:
            used = [t for t in re.findall(r"[A-Za-z_]\w*", ln) if t in chans]
            if not used:
                continue
            return dict(ch=used[0].lower(),
                        f0=float(METRIC_DEFAULTS["f0"]),
                        q=float(METRIC_DEFAULTS["q"]),
                        notches=[], chain=[], smooth=sm, expr=ln)
        return None


    def _calc_to_stat(self, silent=False):
        """计算页 → 统计页：把计算页的公式定为统计口径，参数变了才重算。

        计算页重画后自动调（silent=True）：表达式没变就什么都不做，
        所以反复绘图不会反复重算。
        """
        # 起始点 / 截断点和公式无关，先无条件取下来存住：
        # 表达式不是能量包络结构时也要生效（用户只是想让统计页少算前/后一段）。
        # V36：metric_win = 勾了「指标也只算这段」（老口径，数据被截）。
        rng = {"trim": 0, "cut": 0, "metric_win": 0}
        cp = getattr(self, "calc_panel", None)
        if cp is not None:
            for key, var in (("trim", "trim_var"), ("cut", "cut_var")):
                try:
                    rng[key] = int(getattr(cp, var).get())
                except (AttributeError, tk.TclError, ValueError):
                    rng[key] = 0
            try:
                rng["metric_win"] = int(bool(cp.metric_win_var.get()))
            except (AttributeError, tk.TclError, ValueError):
                rng["metric_win"] = 0
        rng_changed = rng != getattr(self, "_calc_range", None)
        self._calc_range = rng

        got = self._parse_calc_expr()
        if got is None:
            # 公式认不出来，但范围变了统计页也得按新范围重算一次
            if rng_changed and getattr(self, "stat_tail_var", None) \
                    and self.log is not None:
                try:
                    self._stat_go(force=True)
                except Exception:           # noqa: BLE001
                    pass
            if not silent:
                messagebox.showinfo(
                    "提示",
                    "计算页当前表达式里认不出通道，没法当统计口径：\n\n"
                    "    需要至少一行引用了 ax / ay / az / gx / gy / gz（或 raw）\n"
                    "    的表达式，例如：\n\n"
                    "        notch(ay, 125, 20)\n"
                    "        movmean(abs(diff(az)), 2)\n"
                    "        baseline(az, 32)\n\n"
                    "统计页还在用上一次的公式口径（起始点 / 截断点仍然生效）。\n"
                    "在计算页写好公式并点「绘图」后会自动同步过来。",
                    parent=self)
            return False

        old = getattr(self, "_calc_prm", None)
        got.update(rng)                     # 起始点 / 截断点进统计口径
        # 自动频点陷波：按钮生成「块/测点 → 公式」表跟着口径一起走。
        # （文件记录的 notch_freq_hz 按块放 by_block；旧日志扫谱的按测点放 by_point。
        #  表达式框里那行只代表当前块/当前测点。）
        auto = None
        if cp is not None and hasattr(cp, "get_auto_notch"):
            try:
                auto = cp.get_auto_notch()
            except Exception:               # noqa: BLE001
                auto = None
        if auto and auto.get("exprs"):
            if auto.get("src") == "file":
                got["by_block"] = dict(auto["exprs"])
            else:
                got["by_point"] = dict(auto["exprs"])
        # 先记下参数：统计页是惰性建的，还没建出来时也要把口径存住，
        # 等它建出来（_stat_on_show）直接就用这份，不会退回默认值
        self._calc_prm = got
        if not getattr(self, "stat_tail_var", None):
            return True                     # 统计页还没建出来，先存着

        # 通道：只有用户没在统计页自己选过轴（_stat_ch_user=False）才跟计算页走。
        # 一旦用户选过，统计页的轴就由他作主 —— 计算页换了轴也不许抢回去。
        # 跟随时只换一列数字，不用重算（所有轴早就一起算好了）。
        follow_ch = not getattr(self, "_stat_ch_user", False)
        if follow_ch and got["ch"] in (self._stat_chans or []) \
                and self.stat_ch_var.get() != got["ch"]:
            try:
                self.stat_ch_var.set(got["ch"])
            except tk.TclError:
                pass

        # 口径看计算页公式原文（2.6.6 起）；旧字段 chain / smooth 仍进指纹，
        # 兼容「还没设公式 → 默认 notch」那条路。**换轴不算改口径** ——
        # 指标对所有轴都算过一遍了，没必要为了换轴重跑几分钟。
        def _sig(p):
            if not p:
                return None
            bb = p.get("by_block")
            if bb:
                # 文件记录频点：口径就是「块下标 → 公式」这张表；
                # 表达式框/当前块变了不算改口径
                return ("by_block",
                        tuple(sorted((int(k), str(v))
                                     for k, v in bb.items())),
                        int(p.get("trim") or 0), int(p.get("cut") or 0))
            bp = p.get("by_point")
            if bp:
                # 按测点自适应：口径就是这张映射表；表达式框/当前测点变了不算改口径
                return ("by_point",
                        tuple(sorted((str(k), str(v))
                                     for k, v in bp.items())),
                        int(p.get("trim") or 0), int(p.get("cut") or 0))
            expr = p.get("expr") or ""
            chain = p.get("chain")
            if chain:
                ops = tuple((str(k), round(float(f), 6),
                             None if q is None else round(float(q), 6))
                            for k, f, q in chain)
            else:
                pairs = p.get("notches") or [(p.get("f0"), p.get("q"))]
                ops = tuple(("notch", round(float(a), 6), round(float(b), 6))
                            for a, b in pairs)
            return (expr, ops, int(p.get("smooth") or 0),
                    int(p.get("trim") or 0), int(p.get("cut") or 0))

        if old and _sig(old) == _sig(got):
            if follow_ch and self._stat_rows and not self._stat_busy:
                self._stat_render_later(40)   # 轴跟着变了，重画一次即可
            return True                     # 参数没变：不重算、不打扰

        if not silent:
            try:
                self.nb.select(self.page_stat)
            except tk.TclError:
                pass
        # 参数变了就立刻按新口径重算（后台线程，不卡界面）。
        # 统计页不可见时也算好，切过去直接看结果，不用等。
        try:
            self._stat_go(force=True)
        except Exception:                   # noqa: BLE001
            pass
        return True


    def _fill_stats(self, strain, imu, blk):
        fmt = getattr(self.log, "fmt", "grid")
        if fmt == "probe":
            head = [
                f"文件      : {self.log.path}",
                f"格式      : 新采集固件 probe（应变片 + IMU 六轴）",
                f"测点      : {blk['point']}/{blk['point_total']}"
                f"{self._coord_text(blk)}",
                f"采集序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次",
                "（新格式无硬件 tick，表格「序号」列为采样点序）",
            ]
            run = blk.get("run") or 0
            if run:
                rtot = blk.get("run_total") or 0
                head.insert(-1, f"调平      : 第 {run} 次" +
                            (f" / 共 {rtot} 次" if rtot else ""))
        elif fmt == "point":
            head = [
                f"文件      : {self.log.path}",
                f"格式      : 采集记录（POINT 分组 + PRES_DATA_CH0_SRC，"
                f"只有 {self._strain_name()}）",
                f"测点      : {blk['point']}/{blk['point_total']}"
                f"{self._coord_text(blk)}",
                f"采样序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次",
                "（此格式没有 IMU 六轴，也没有硬件 tick）",
            ]
            kv = blk.get("kv") or {}
            rows = [f"{label}\t{kv[key]}\t{desc}"
                    for key, label, desc in POINT_PARAMS if key in kv]
            if rows:
                head += ["", "── 触发参数（文件记录头）──",
                         "参数\t数值\t说明"] + rows
        elif fmt == "presbuf":
            head = [
                f"文件      : {self.log.path}",
                "格式      : presbuf（无坐标连续采集，#### 分隔块）",
                f"测点      : {blk['point']}/{blk['point_total']}   无坐标",
                f"采样序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次",
            ]
        elif fmt == "merge":
            head = [
                f"来源文件  : {blk.get('src_name') or '—'}",
                f"文件夹    : {self.log.folder}",
                f"测点      : {blk['point']}/{blk['point_total']}"
                f"{self._coord_text(blk)}",
                f"采样序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次"
                "（所有文件在这个测点上的合计）",
                f"整批      : {self.log.n_files} 个文件 / "
                f"{self.log.n_blocks} 块（不合并文件，只按测点归并索引）",
            ]
        else:
            head = [
                f"文件      : {self.log.path}",
                f"测点      : {blk['point']}/{blk['point_total']}"
                f"{self._coord_text(blk, with_z=True)}",
                f"采样序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次",
            ]

        lines = head + [""]
        if self._avail_imu:
            # 用 \t 分列（Text 里配了像素制表位），中文宽度不影响列起点
            lines += [f"── IMU（{len(imu)} 点）──",
                      "通道\t最小\t最大\t均值\t峰峰值"]
            if len(imu):
                for ch in self._avail_imu:
                    y = imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)]
                    if not np.isfinite(y).any():
                        lines.append(f"{ch}\t（本块无数据）")
                        continue
                    ymin, ymax = np.nanmin(y), np.nanmax(y)
                    lines.append(f"{ch}\t{ymin:.0f}\t{ymax:.0f}"
                                 f"\t{np.nanmean(y):.1f}\t{ymax - ymin:.0f}")
            else:
                lines.append("（本块没有采集到 IMU 数据）")
            lines.append("")

        lines += ["", f"── {self._strain_name()}（{len(strain)} 点）──"]
        if len(strain):
            raw = strain[:, 2]
            lines += [
                f"最小     : {raw.min():.0f}",
                f"最大     : {raw.max():.0f}",
                f"均值     : {raw.mean():.2f}",
                f"标准差   : {raw.std():.2f}",
                f"峰峰值   : {raw.max() - raw.min():.0f}",
            ]
        self.stat_text.configure(state="normal")
        self.stat_text.delete("1.0", tk.END)
        self.stat_text.insert(tk.END, "\n".join(lines))
        self.stat_text.configure(state="disabled")
