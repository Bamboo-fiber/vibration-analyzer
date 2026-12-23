# -*- coding: utf-8 -*-
"""计算页：自由表达式运算、轴噪声滤波、滤波链、对比曲线。

拆分自原单文件主程序，逻辑未改动。
"""

import csv
import re
import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import (
    BAR_BG, IMU_CHANNELS, IMU_COL0, PEAK_COUNT, PEAK_SIDE_W, UI_FONT)
from analyzer.dsp.basic import _ac_rms, _num, _stat_text
from analyzer.dsp.expr import eval_expr
from analyzer.dsp.filters import (
    FILTER_KINDS, _filter_expr, _make_cancels, _make_filters, _parse_bands,
    _signal, filter_chain,
)
from analyzer.dsp.linecancel import (
    AUTO_MAX, AUTO_MIN_RATIO, SCAN_MERGE_HZ, _fit_window, _guard_points,
    auto_lines, cancel_line,
)
from analyzer.dsp.spectrum import (
    _amplitude_spectrum, _auto_notch_expr, _auto_notch_freqs, _estimate_fs,
    _find_peaks, _peak_share,
)
from analyzer.dsp.wavelet import WAV_BASES, WAV_KINDS, WAV_NORMS, _cwt_power
from analyzer.ui.kit import ToolTip, flowify, sync_canvas_size
from analyzer.ui.labels import QUICK_GROUPS, QUICK_OPS, VAR_DESC

__all__ = ["CalcPanel", "_scan_auto_notch"]

AUTO_NOTCH_K = 3            # 每个坐标点扫几个频点
AUTO_NOTCH_BW = 8.0         # 每个频点的陷波总带宽（Hz，±4 Hz）→ Q = f / bw
AUTO_NOTCH_WIN = 32         # 当前表达式没写 baseline 窗时的默认
AUTO_NOTCH_MAX_BLOCKS = 48  # 每个测点最多平均多少块（均匀抽样）


def _recorded_notch_freqs(log):
    """读日志每块元数据里的 ``notch_freq_hz``（固件记录的 3 个频点）。

    返回 {块下标: [f1, f2, f3]}；没有这个字段（旧日志 / 合成日志）返回 {}。
    """
    out = {}
    n = int(getattr(log, "n_blocks", 0) or 0)
    for i in range(n):
        try:
            blk = log.block_meta(i)
        except Exception:                   # noqa: BLE001
            continue
        if not isinstance(blk, dict):
            continue
        raw = blk.get("notch_freq_hz")
        if raw is None:
            continue
        if isinstance(raw, str):
            parts = raw.split(",")
        elif isinstance(raw, (list, tuple)):
            parts = raw
        else:
            continue
        vals = []
        for v in parts:
            try:
                f = float(v)
            except (TypeError, ValueError):
                continue
            if np.isfinite(f) and f > 0:
                vals.append(round(f, 4))
        if vals:
            out[i] = vals[:AUTO_NOTCH_K]
    return out


def _scan_auto_notch(log, ch="az", k=AUTO_NOTCH_K,
                     max_blocks=AUTO_NOTCH_MAX_BLOCKS):
    """按坐标（测点）扫干扰频点：同测点多块幅值谱取平均，再取前 k 个峰。

    一个测点有 20~30 块 650 点数据，单块谱噪声大；逐块算单边幅值谱
    （去均值 + 汉宁窗，和主峰栏 / 频谱页同一口径）按块平均后再找峰，
    主峰更稳。块太多时每个测点最多均匀抽 max_blocks 块。

    返回 {point: {"x":.., "y":.., "freqs": [Hz, ...], "n": 实际用的块数}}；
    没有可用数据的测点不出现在结果里。
    """
    if log is None or not getattr(log, "n_blocks", 0):
        return {}
    xy = {}
    for p in (getattr(log, "points", None) or []):
        xy[p.get("point")] = (p.get("x"), p.get("y"))
    by_pt = {}
    for i in range(int(log.n_blocks)):
        try:
            pt = log.block_meta(i).get("point")
        except Exception:                   # noqa: BLE001
            continue
        if pt is not None:
            by_pt.setdefault(pt, []).append(i)

    is_imu_ch = ch in IMU_CHANNELS
    out = {}
    for pt, ids in by_pt.items():
        if max_blocks > 0 and len(ids) > max_blocks:
            pick = sorted({int(round(j * (len(ids) - 1) / (max_blocks - 1)))
                           for j in range(max_blocks)})
            ids = [ids[j] for j in pick]
        f = None
        acc = None
        fs0 = 0.0
        used = 0
        for i in ids:
            try:
                strain, imu = log.load_block(i)
            except Exception:               # noqa: BLE001
                continue
            if is_imu_ch and len(imu):
                t = np.asarray(imu[:, 1], dtype=float)
                x = np.asarray(
                    imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)], dtype=float)
            elif len(strain):
                t = np.asarray(strain[:, 1], dtype=float)
                x = np.asarray(strain[:, 2], dtype=float)
            else:
                continue
            if x.size < 16:
                continue
            fin = np.isfinite(x)
            if not fin.any():
                continue
            if not fin.all():
                x = np.where(fin, x, float(np.nanmedian(x)))
            fs = _estimate_fs(t)
            if not fs:
                continue
            ff, amp = _amplitude_spectrum(x, fs, "汉宁", "mean")
            if f is None:
                f, acc, fs0, used = ff, amp.astype(float), float(fs), 1
            elif ff.size == f.size and abs(fs - fs0) <= 0.01 * fs0:
                acc += amp
                used += 1
        if f is None or not used:
            continue
        dfm = float(f[1] - f[0]) if f.size > 1 else None
        freqs = _auto_notch_freqs(f, acc / used, k=k, df=dfm)
        gx, gy = xy.get(pt, (None, None))
        out[pt] = {"x": gx, "y": gy, "freqs": freqs, "n": used}
    return out


class CalcPanel(tk.Frame):
    """对 IMU 六通道（或应变片 raw）做自由表达式运算并出图。

    作为查看器「计算」标签页的内容嵌入，不再单独弹窗口。
    有 IMU 的格式可用 ax..gz；老格式没有 IMU，此时提供 raw 变量。
    """

    DEFAULT_EXPR = "ax + ay - az"

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._undo_stack = []       # 快速运算前的文本快照，便于整体撤销
        self._filt_lines = []       # [(表达式, 通道)] 「应用滤波」生成的滤波行
        self._filt_base = []        # 被折进滤波行的底层表达式（如 baseline(az, 32)）
        self._chain = []            # 滤波链：[dict] 同时生效的多路滤波器
        self._chain_txt = []        # 链列表当前显示的文字（变了才重画）
        self._filt_chans = {}       # 通道名 -> BooleanVar（滤波栏的勾选）
        self._peaks = []            # [(通道, 频率Hz, 能量占比%, df)] 频谱主峰
        self._peaks_txt = []        # 峰表当前显示的文字（变了才重画）
        self._fs_manual = False     # fs 是不是用户手填的（手填就不自动覆盖）
        self._res = {}              # 表达式 -> 算出来的数组（导出报告用）
        self._plot_job = None       # 表达式改动后的自动重画防抖句柄
        # 自动频点陷波（按钮扫描结果）：None = 未启用；否则见 _auto_notch_click
        self._auto_notch = None
        self._auto_notch_revive_miss = None   # 重建失败缓存：(log_key, 表达式原文)
        self.axw = None             # 小波尺度图的轴（勾了「尺度图」才有）
        self._cbar_ax = None        # 尺度图的色标轴
        self._wav_cache = None      # (key, 时间轴, 频率轴, dB 矩阵)：重画时复用

        self._build_toolbar()
        self._build_body()

        # 老格式没有六轴，默认表达式换成单通道 raw
        self.expr_text.delete("1.0", tk.END)
        self.expr_text.insert("1.0", self._default_expr())

        self.after(60, self.plot)

    # ---------------- 界面 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        row = tk.Frame(bar, background=BAR_BG)
        row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        self.follow_var = tk.BooleanVar(value=True)
        chk = ttk.Checkbutton(row, text="自动刷新（改表达式 / 切数据）",
                              variable=self.follow_var)
        chk.pack(side=tk.LEFT)
        ToolTip(chk,
                "勾着（默认）：表达式改完停手 0.5 秒就自动重画，\n"
                "主界面换文件 / 换测点 / 翻采样也跟着重画，\n"
                "并且公式里的陷波 Hz / Q / 平滑点会立刻同步到统计页。\n"
                "取消勾选就退回手动：只有点「绘图」才重画。")

        # 「只看末尾 N 点」（V56.2，V56.3 改成勾选框）：数据仍按整块算 ——
        # 统计、主峰、状态行、拐点页、频谱页看到的都还是全部点，只是**画的时候**
        # 只显示最后 N 个点，方便盯撞击那一下。不勾 = 显示全部。
        tail_box = tk.Frame(row, background=BAR_BG)
        tail_box.pack(side=tk.LEFT, padx=(10, 0))

        self.tail_on_var = tk.BooleanVar(value=True)
        cb_tail = ttk.Checkbutton(tail_box, text="只看末尾",
                                  variable=self.tail_on_var,
                                  command=self._on_tail_toggle)
        cb_tail.pack(side=tk.LEFT)
        ToolTip(cb_tail,
                "勾着（默认）：图上只画最后 N 个点，看撞击那一下用。\n"
                "**只是不画前面，数据没少**：状态行的 min/max/均值/峰值、\n"
                "右边主峰栏、统计页、拐点页、频谱页都还是整块算。\n"
                "取消勾选 = 显示全部（整块）。")

        self.tail_var = tk.StringVar(value="64")
        self.tail_entry = ttk.Entry(tail_box, textvariable=self.tail_var, width=5)
        self.tail_entry.pack(side=tk.LEFT, padx=(4, 0))
        tk.Label(tail_box, text="点", background=BAR_BG, foreground="#333",
                 font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(2, 0))
        self.tail_entry.bind("<KeyRelease>", self._on_tail_key)
        self.tail_entry.bind("<Return>", lambda e: self.plot())
        ToolTip(self.tail_entry,
                "末尾保留多少个点（默认 64）。勾选框取消后这一格变灰、不生效。\n"
                "0 = 显示全部；块本身不到 N 点也照样整块画。")

        ttk.Button(row, text="绘图", command=self.plot,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="撤销", command=self.undo,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="恢复默认表达式", command=self.reset_expr,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="导出结果 CSV", command=self.export_csv,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)

        # 高级区默认收起：滤波和小波加起来 200 多 px，收起来图能高一倍
        self._adv_on = tk.BooleanVar(value=False)
        cb_adv = ttk.Checkbutton(row, text="高级：滤波 / 小波",
                                 variable=self._adv_on,
                                 command=self._toggle_adv)
        cb_adv.pack(side=tk.RIGHT, padx=(0, 6))
        ToolTip(cb_adv,
                "勾上展开「轴噪声滤波」和「小波」两块，收起时只剩一行。\n"
                "默认收起是为了把高度让给波形图 —— 两块加起来要 200 多 px。")
        flowify(row)        # 窄窗口自动换行，右边按钮不再被挤出界

        # ---- 变量 + 快速运算（合到一个框里：少一层标题行）----
        tools = tk.LabelFrame(
            bar, background=BAR_BG, foreground="#444",
            font=(UI_FONT, 9), bd=1, relief="groove",
            text=" 变量（点一下插到光标处）　·　快速运算（选中文字则只包裹选中部分，"
                 "否则作用于光标所在整行；可连点叠加；鼠标悬停看说明） ")
        tools.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 4))
        self._tools_box = tools

        var_row = tk.Frame(tools, background=BAR_BG)
        var_row.pack(side=tk.TOP, fill=tk.X)
        self._vars_box = var_row
        self._var_btns = []
        self._var_names = []
        self._build_var_buttons()
        flowify(var_row)

        ops = tk.Frame(tools, background=BAR_BG)
        ops.pack(side=tk.TOP, fill=tk.X, pady=(2, 3))
        by_label = {lbl: (tpl, desc) for lbl, tpl, desc in QUICK_OPS}

        def _add_btn(parent, label, width=10):
            """快速运算按钮：统一宽度，整行留白一致。"""
            if label == "对消诊断":
                btn = ttk.Button(parent, text=label, width=width,
                                 style="GV.TButton", command=self.cancel_diag)
                ToolTip(btn,
                        "看「自动对消」到底找到了哪几根线：频率、峰/谱底比值、幅值，\n"
                        "以及每减掉一根以后基线噪声降到多少。\n"
                        "还能扫前 N 块，看这个频率在一批数据里漂不漂。\n"
                        "不确定该不该用自动模式时，先点这里看一眼。")
            elif label == "自动频点陷波":
                btn = ttk.Button(parent, text=label, width=width,
                                 style="GV.TButton",
                                 command=self._auto_notch_click)
                ToolTip(btn,
                        "优先用日志里每块记录的 notch_freq_hz（固件扫出的 3 个频点），\n"
                        "给每个测点/轮次生成自己的陷波公式：\n"
                        "    diff(square(baseline(notch(notch(notch(az, f1, Q1, 1), f2, Q2, 1),\n"
                        "        f3, Q3, 1), 32, 64)))\n"
                        "口径与固件 pres_notch 触发判定一致：因果 RBJ 陷波（第4参数 1）→\n"
                        "64 窗前32点基线 → 平方 → 差分。\n"
                        "（没有 notch_freq_hz 的旧日志才退回按幅值谱扫描。）\n"
                        "每个频点的陷波总带宽固定 8 Hz（±4 Hz），Q 按 Q = f / 8 逐点算。\n"
                        "基线窗沿用当前表达式里的写法（没写就 32）。\n"
                        "表达式框显示当前块的公式；统计页按每块自己的频点算 SNR。\n"
                        "手动改表达式框任意字符（或换文件）就退出自适应。")
            else:
                tpl, desc = by_label[label]
                btn = ttk.Button(parent, text=label, width=width,
                                 style="Quick.TButton",
                                 command=lambda t=tpl: self.apply_quick(t))
                ToolTip(btn, f"{label}：{tpl.format(x='…')}\n{desc}")
            btn.pack(side=tk.LEFT, padx=2, pady=1)
            return btn

        def _add_sep(parent):
            sep = tk.Frame(parent, background="#c9c9c9", width=1, height=22)
            sep.pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=2)
            sep.pack_propagate(False)

        used = set()
        for row_i, row_groups in enumerate(QUICK_GROUPS):
            ops_row = tk.Frame(ops, background=BAR_BG)
            ops_row.pack(side=tk.TOP, fill=tk.X,
                         pady=(0, 2) if row_i == 0 else 0)
            for gi, (_gname, labels) in enumerate(row_groups):
                if gi:
                    _add_sep(ops_row)
                for lbl in labels:
                    used.add(lbl)
                    # 「自动频点陷波」6 个字要宽一点，其余统一 10 个字宽
                    _add_btn(ops_row, lbl,
                             12 if len(lbl) > 5 else 10)
            flowify(ops_row)    # 宽度不够按组自动折行，按钮不丢
        # 兜底：QUICK_OPS 里新增了但没归进 QUICK_GROUPS 的按钮，别丢
        left_lbls = [lbl for lbl, _tpl, _desc in QUICK_OPS if lbl not in used]
        if left_lbls:
            ops_row = tk.Frame(ops, background=BAR_BG)
            ops_row.pack(side=tk.TOP, fill=tk.X)
            for lbl in left_lbls:
                _add_btn(ops_row, lbl, 12 if len(lbl) > 5 else 10)
            flowify(ops_row)

        # ---- 高级区容器（轴噪声滤波 + 小波），默认不显示 ----
        self._adv = tk.Frame(bar, background=BAR_BG)

        # ---- 轴噪声滤波（截止频率照右侧主峰栏填） ----
        flt = tk.LabelFrame(
            self._adv, background=BAR_BG, foreground="#444",
            font=(UI_FONT, 9), bd=1, relief="groove",
            text=" 轴噪声滤波：勾中的轴各加一路滤波器；截止频率照右边「主峰」栏填，"
                 "分号可一次填多处（125;250），也可逐条「加入滤波链」叠加应用 ")
        flt.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 4))

        left = tk.Frame(flt, background=BAR_BG)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        r1 = tk.Frame(left, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, pady=(3, 1))
        self._filt_chan_row = r1
        self._rebuild_filt_chans()

        r2 = tk.Frame(left, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, pady=(1, 3))

        tk.Label(r2, text="类型：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.filt_kind_var = tk.StringVar(value="陷波")
        cbk = ttk.Combobox(r2, textvariable=self.filt_kind_var, width=6,
                           state="readonly", values=FILTER_KINDS)
        cbk.pack(side=tk.LEFT)
        ToolTip(cbk,
                "低通：只留低频，压高频噪声。\n"
                "高通：去掉低频漂移。\n"
                "带通：只留某一频段。\n"
                "带阻：挖掉某一频段（宽）。\n"
                "陷波：挖掉一个很窄的频段，专治频谱图上的单频尖峰。")

        tk.Label(r2, text="频率 Hz：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.freq_var = tk.StringVar(value="")
        efreq = ttk.Entry(r2, textvariable=self.freq_var, width=16)
        efreq.pack(side=tk.LEFT)
        ToolTip(efreq,
                "截止频率，支持一次填多处、用分号隔开：\n"
                "   125               低通 125 Hz 以下 / 陷波中心 125 Hz\n"
                "   118,132  118-132  一个频带（带通/带阻上下边）\n"
                "   125;250           陷波：125 和 250 各挖一刀\n"
                "   118,132;245,255   带阻：挖两段\n"
                "低通/高通只填一组。\n"
                "陷波只给一个数时，按 ±3 Hz（不低于 1.5）自动展开成频带。\n"
                "最省事：点右边峰表里的主峰，自动填好。")

        tk.Label(r2, text="阶数：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.order_var = tk.StringVar(value="4")
        ttk.Combobox(r2, textvariable=self.order_var, width=4,
                     state="readonly",
                     values=["2", "3", "4", "6", "8"]).pack(side=tk.LEFT)

        tk.Label(r2, text="fs：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.fs_var = tk.StringVar(value="自动")
        efs = ttk.Entry(r2, textvariable=self.fs_var, width=7)
        efs.pack(side=tk.LEFT)
        efs.bind("<KeyRelease>", self._on_fs_edit)
        ToolTip(efs,
                "采样率（Hz）。默认按数据时间列（imu_time / t_s）自动估算：\n"
                "先求「相邻点间隔的众数」当基准周期，用它剔掉丢包造成的\n"
                "异常间隔，再按内点的平均速率换算成 Hz——所以个别点抖动、\n"
                "中间丢过一两包都不会把采样率带偏。\n"
                "时间列不可靠时在这里手工填，频谱页填了多少这里就跟着用。")

        self.cmp_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(r2, text="叠加原始曲线",
                        variable=self.cmp_var).pack(side=tk.LEFT, padx=(8, 0))

        ttk.Button(r2, text="加入滤波链", width=11, style="GV.TButton",
                   command=self._chain_add_row).pack(side=tk.LEFT, padx=(10, 2))
        ttk.Button(r2, text="应用滤波", width=9, style="GV.TButton",
                   command=self._apply_filter).pack(side=tk.LEFT, padx=2)
        ttk.Button(r2, text="清除滤波", width=9, style="GV.TButton",
                   command=self._clear_filter).pack(side=tk.LEFT, padx=2)
        tk.Label(r2, text="写入上面输入框，可继续手工改",
                 background=BAR_BG, foreground="#777",
                 font=(UI_FONT, 8)).pack(side=tk.LEFT)

        # ---- 第 3 行：滤波链（同时生效的多路滤波器）----
        r3 = tk.Frame(left, background=BAR_BG)
        r3.pack(side=tk.TOP, fill=tk.X, pady=(1, 3))
        tk.Label(r3, text="滤波链：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.chain_list = tk.Listbox(r3, height=3, font=("Consolas", 9),
                                     exportselection=False, activestyle="none")
        self.chain_list.pack(side=tk.LEFT, fill=tk.X, expand=True)
        chain_sb = ttk.Scrollbar(r3, orient="vertical",
                                 command=self.chain_list.yview)
        chain_sb.pack(side=tk.LEFT, fill=tk.Y)
        self.chain_list.configure(yscrollcommand=chain_sb.set)
        self.chain_list.bind("<MouseWheel>", self._on_chain_wheel)
        ToolTip(self.chain_list,
                "这里列出的每一路都会同时生效（按顺序嵌套作用）。\n"
                "加一路：上面选好类型/频率，点「加入滤波链」；\n"
                "       或在右边峰表选中主峰，点「峰→陷波入链」。\n"
                "删一路：选中后点「删除所选」。\n"
                "每一路记住的是加入时勾中的轴；改过勾选再点「应用滤波」，\n"
                "只对当前还勾着的轴出结果。\n"
                "嫌麻烦也可以不建链：频率框里用分号一次填多处，如 125;250。")
        b_del = ttk.Button(r3, text="删除所选", width=9, style="GV.TButton",
                           command=self._chain_remove)
        b_del.pack(side=tk.LEFT, padx=(6, 2))
        ttk.Button(r3, text="清空链", width=7, style="GV.TButton",
                   command=self._chain_clear).pack(side=tk.LEFT, padx=2)
        flowify(r3)

        # 主峰表已挪到右侧独立栏（见 _build_peak_side）：原来塞在这里只有
        # 3 行高、18 字符宽，五个峰看不全，也没法按通道切。

        # ---- 小波：尺度图（时频）+ 小波降噪 ----
        # 这里用一行普通 Frame 而不是 LabelFrame：计算页工具栏本来就很高，
        # 少一层分组框的标题行能给下面的图多留 25 px（720 高的屏上很值）
        ttk.Separator(self._adv, orient="horizontal").pack(
            side=tk.TOP, fill=tk.X, padx=8, pady=(3, 0))
        wav = tk.Frame(self._adv, background=BAR_BG)
        wav.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 4))
        wl = tk.Label(wav, text="小波：", background=BAR_BG, foreground="#444",
                      font=(UI_FONT, 9, "bold"))
        wl.pack(side=tk.LEFT, padx=(4, 2))
        ToolTip(wl,
                "勾「尺度图」下方多一张小波时间-频率图（scalogram）：\n"
                "撞击 / 干扰出现的时刻、集中在哪个频段，一眼看得出。\n"
                "「小波降噪」把勾中的轴换成 wdenoise(...) 表达式，\n"
                "按系数大小削噪声，撞击的尖边沿比低通保得更好。")

        self.wav_on_var = tk.BooleanVar(value=False)
        cbw = ttk.Checkbutton(wav, text="尺度图", variable=self.wav_on_var,
                              command=self.plot)
        cbw.pack(side=tk.LEFT, padx=(0, 2))
        ToolTip(cbw,
                "在曲线下方加一张小波尺度图：横轴时间、纵轴频率（对数），\n"
                "越亮 = 该时刻该频率的能量越强。\n"
                "和「频谱」页的 STFT 时频图比：小波的相对带宽恒定，\n"
                "低频分得细、高频分得粗，而且不用挑窗长和分段，\n"
                "一块很短的数据也能看；缺点是频率刻度不是等间隔的。\n"
                "勾上之后上面的曲线横轴也从「点序号」换成「秒」，方便对齐。")

        self.wav_kind_var = tk.StringVar(value=WAV_KINDS[0])
        cwk = ttk.Combobox(wav, textvariable=self.wav_kind_var, width=9,
                           state="readonly", values=WAV_KINDS)
        cwk.pack(side=tk.LEFT)
        cwk.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(cwk,
                "复 Morlet（ω0=6）：频率分辨率好，看单频干扰 / 工频最合适。\n"
                "墨西哥帽（Ricker）：时间定位更准，看撞击发生在哪一点更利落。")

        tk.Label(wav, text="频带 Hz：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.wav_band_var = tk.StringVar(value="自动")
        ebw = ttk.Entry(wav, textvariable=self.wav_band_var, width=10)
        ebw.pack(side=tk.LEFT)
        ebw.bind("<Return>", lambda e: self.plot())
        ToolTip(ebw,
                "尺度图只画这一段频率。留「自动」按数据定：\n"
                "   下限 = max(1, 4×fs/N)，上限 = 0.49×fs\n"
                "也可以填 5,300（低,高）；只填一个数就当上限。\n"
                "想只盯 125 Hz 那条干扰，填 60,200 会看得更清楚。")

        tk.Label(wav, text="对象：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.wav_obj_var = tk.StringVar(value="第一条表达式")
        self.wav_obj_combo = ttk.Combobox(
            wav, textvariable=self.wav_obj_var, width=13, state="readonly",
            values=["第一条表达式"])
        self.wav_obj_combo.pack(side=tk.LEFT)
        self.wav_obj_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.wav_obj_combo,
                "对谁做小波变换：默认用表达式框里的第一条结果，\n"
                "也可以直接选一路原始通道。\n"
                "想看去噪后的效果，先「小波降噪」把表达式写进去，\n"
                "这里再选「第一条表达式」就变成去噪后的尺度图。")

        tk.Label(wav, text="色标：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.wav_norm_var = tk.StringVar(value=WAV_NORMS[0])
        cwn = ttk.Combobox(wav, textvariable=self.wav_norm_var, width=9,
                           state="readonly", values=WAV_NORMS)
        cwn.pack(side=tk.LEFT)
        cwn.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(cwn,
                "全局 dB：所有频率共用一个色标，亮 = 能量大。\n"
                "看「撞击那一下主要激起了哪些频率」用它，\n"
                "但撞击特别大时，其余时段会被压成全黑。\n"
                "按频率归一：每个频率各按自己的中位数归一（±10 dB），\n"
                "亮 = 这个时刻比它平时强，暗 = 比平时弱。\n"
                "判断「125 Hz 干扰是全程都在、还是只在撞击时才冒出」用它。")

        ttk.Separator(wav, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        tk.Label(wav, text="降噪：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT)
        tk.Label(wav, text="层数", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(0, 2))
        self.wav_level_var = tk.StringVar(value="3")
        cwl = ttk.Combobox(wav, textvariable=self.wav_level_var, width=3,
                           state="readonly",
                           values=["1", "2", "3", "4", "5", "6"])
        cwl.pack(side=tk.LEFT)
        ToolTip(cwl,
                "分解层数。层数越多去掉的频带越低：\n"
                "1~2 层只削最高频的毛刺，3~4 层是常用的折中，\n"
                "5~6 层连较慢的波动一起削，撞击的台阶可能被削圆。\n"
                "点数太少时会自动降到能分得开的层数。")
        self.wav_base_var = tk.StringVar(value="db4")
        cwb2 = ttk.Combobox(wav, textvariable=self.wav_base_var, width=5,
                            state="readonly", values=WAV_BASES)
        cwb2.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(cwb2,
                "小波基（越往下越平滑、支撑越长）：\n"
                "haar：最简单，阶跃保得最硬，但去噪后有台阶感。\n"
                "db2 / db4：常用折中（默认 db4）。\n"
                "db6：更平滑，但短数据边缘容易起振铃。")
        self.wav_thr_var = tk.StringVar(value="软阈值")
        cwt2 = ttk.Combobox(wav, textvariable=self.wav_thr_var, width=7,
                            state="readonly", values=["软阈值", "硬阈值"])
        cwt2.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(cwt2,
                "软阈值：超过阈值的一律减掉阈值，曲线连续、更平滑，\n"
                "但会把大幅值也削掉一点（撞击峰约低几个百分点）。\n"
                "硬阈值：超过就原样保留，幅值更准，代价是偶有台阶感。\n"
                "要比幅值大小就用硬阈值，要看干净波形就用软阈值。")
        ttk.Button(wav, text="小波降噪", width=9, style="GV.TButton",
                   command=self._apply_wdenoise).pack(side=tk.LEFT, padx=(8, 2))
        flowify(wav)

        flowify(r2)         # 滤波参数行：窄窗口换行
        # 说明压成一行，详细内容放到表达式框的悬停提示里（原来三行太占高度）
        hint = tk.Label(
            bar, anchor="w", justify="left",
            text="每行一个表达式；变量用上方按钮插入，函数与说明把鼠标放到输入框上看",
            background=BAR_BG, foreground="#555",
            font=(UI_FONT, 9))
        hint.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 2))

        self.expr_text = tk.Text(bar, height=2, font=("Consolas", 11),
                                 relief="flat", bg="#ffffff",
                                 highlightthickness=1,
                                 highlightbackground="#bbbbbb",
                                 undo=True, maxundo=-1, autoseparators=True)
        self.expr_text.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))
        self.expr_text.insert("1.0", self.DEFAULT_EXPR)
        self.expr_text.bind("<Control-Return>", lambda e: (self.plot(), "break"))
        self.expr_text.bind("<Control-z>", lambda e: (self.undo(), "break"))
        # 改完表达式停手 0.5 s 就自动重画并同步到统计页，不用点「绘图」
        self.expr_text.bind("<KeyRelease>", self._on_expr_key)
        self.expr_text.bind("<<Paste>>", lambda e: self._schedule_plot(120))
        self.expr_text.bind("<<Cut>>", lambda e: self._schedule_plot(120))
        ToolTip(self.expr_text,
                "每行一个表达式，可写多条（叠加对比）。\n"
                "变量：本文件实际有的通道（六轴 ax ay az gx gy gz，或单通道 az / raw）、\n"
                "      t（时间 t_s）、idx（点序号）、fs（采样率 Hz）\n"
                "函数：abs sqrt square diff cumsum gradient movmean normalize rms\n"
                "      ptp mean std max min sum clip where log exp sin cos tan round\n"
                "滤波：lowpass(x,fc)  highpass(x,fc)  bandpass(x,f1,f2)\n"
                "      bandstop(x,f1,f2)  notch(x,f0,Q)\n"
                "      例：lowpass(ax, 120)   notch(az, 125, 30)\n"
                "      （截止频率照「频谱」页主峰填，fs 用上面滤波栏里的值）\n"
                "小波：wdenoise(x, 层数, \"db4\", \"soft\")  ← 小波降噪，长度不变\n"
                "      层数 1~6，基 haar/db2/db4/db6，阈值 soft/hard")
        hint.bind("<Configure>",
                  lambda e: hint.configure(wraplength=max(200, e.width - 8)))

        self.status_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.status_var, anchor="w",
                 background=BAR_BG, foreground="#333",
                 font=(UI_FONT, 9),
                 padx=8).pack(side=tk.TOP, fill=tk.X, pady=(0, 4))

    def _toggle_adv(self):
        """展开 / 收起高级区（轴噪声滤波 + 小波）。

        收起时那两块完全不占高度，波形图能多出 200 多 px；
        展开后插在「变量 / 快速运算」框的下面，位置和原来一致。
        """
        try:
            if self._adv_on.get():
                self._adv.pack(side=tk.TOP, fill=tk.X, after=self._tools_box)
            else:
                self._adv.pack_forget()
        except (tk.TclError, AttributeError):
            return
        self.after(40, self._sync_canvas)

    def _build_var_buttons(self, force=False):
        """按当前文件实际通道重建变量按钮（切换文件后才重建）。"""
        names = list(self.viewer.calc_vars())
        if not force and names == self._var_names:
            return
        self._var_names = names
        for b in self._var_btns:
            b.destroy()
        self._var_btns = []
        for i, name in enumerate(names):
            btn = ttk.Button(self._vars_box, text=name, width=7,
                             style="Var.TButton",
                             command=lambda n=name: self.insert_token(n))
            btn.grid(row=0, column=i, padx=3, pady=3)
            desc = VAR_DESC.get(name)
            if desc:
                ToolTip(btn, f"{name}\n{desc}")
            self._var_btns.append(btn)
        # 通道集合变了，「轴噪声滤波」栏的勾选框也跟着重建
        self._rebuild_filt_chans()

    def _build_body(self):
        area = tk.Frame(self, bg="#ffffff")
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        # 右侧主峰栏先 pack（固定宽度），剩下的横向空间全给波形图
        self._build_peak_side(area)

        left = tk.Frame(area, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        tb_frame = tk.Frame(left)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.fig = _mpl.Figure(figsize=(10, 5.4), dpi=100)
        self.ax = self.fig.add_subplot(111)
        self.axw = None            # 小波尺度图的轴，勾「尺度图」时由 plot() 建
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        _mpl.NavigationToolbar2Tk(self.canvas, tb_frame)
        # 高分屏下首屏可能画得比画布大，显示出来后补一次尺寸对齐
        cv = self.canvas.get_tk_widget()
        cv.bind("<Map>", lambda e: self.after(80, self._sync_canvas), add="+")
        # 窗口一变大变小都重新排一下边距，否则标题/横轴会被裁
        cv.bind("<Configure>", self._on_canvas_resize, add="+")
        self.after(150, self._sync_canvas)

    def _build_peak_side(self, area):
        """右侧「主峰」栏：选一个通道，列它最强的 5 个峰。

        以前这张表塞在「轴噪声滤波」框的右角上，只有 3 行高、18 字符宽，
        五个峰根本看不全，也不好点。单独一栏之后行高、字号都能给足。
        """
        side = tk.Frame(area, width=PEAK_SIDE_W, bg="#f7f7f7")
        side.pack(side=tk.RIGHT, fill=tk.Y)
        side.pack_propagate(False)
        self._peak_side = side

        head = tk.Frame(side, bg="#f7f7f7")
        head.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(8, 2))
        tk.Label(head, text="主峰", bg="#f7f7f7", fg="#222",
                 font=(UI_FONT, 10, "bold")).pack(side=tk.LEFT)

        self.peak_ch_var = tk.StringVar(value="")
        self.peak_ch_combo = ttk.Combobox(
            head, textvariable=self.peak_ch_var, width=6, state="readonly")
        self.peak_ch_combo.pack(side=tk.LEFT, padx=(8, 0))
        self.peak_ch_combo.bind("<<ComboboxSelected>>",
                                lambda e: self._refresh_peaks())
        ToolTip(self.peak_ch_combo,
                "选哪个通道，就只列这个通道最强的 5 个峰。\n"
                "换通道不用重画图，只重算这一栏。\n"
                "不选时自动跟着表达式里出现的第一个轴走。")

        # 数据范围一句话：块 / 测点全部 / 选中时段
        self.peak_scope_lbl = tk.Label(
            side, text="", bg="#f7f7f7", fg="#666666", anchor="w",
            justify="left", font=(UI_FONT, 8), wraplength=PEAK_SIDE_W - 20)
        self.peak_scope_lbl.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 0))

        self.sel_only_var = tk.BooleanVar(value=True)
        cb_sel = ttk.Checkbutton(side, text="只算波形页选中的时段",
                                 variable=self.sel_only_var,
                                 command=self.plot)
        cb_sel.pack(side=tk.TOP, anchor="w", padx=8, pady=(4, 0))
        ToolTip(cb_sel,
                "勾着（默认）：波形页上按住左键拖出来的那一段，计算页和这一栏\n"
                "都只用这一段算（各路按自己的时间列切，应变片和 IMU 也对得上）。\n"
                "没框选时不起作用；框了之后想回到整块，取消勾选即可。")

        # 起始截取点：V36 起 = **对消的拟合段**（不是把数据裁掉）。
        # 这段里找干扰线、拟合幅相；减的时候减整条数据，左边图还是全链路。
        # 0 = 不指定（老口径：每段开头 75% 当基线）。
        trim_row = tk.Frame(side, bg="#f7f7f7")
        trim_row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(4, 0))
        tk.Label(trim_row, text="起始点", bg="#f7f7f7", fg="#444",
                 font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.trim_var = tk.IntVar(value=0)
        sp = ttk.Spinbox(trim_row, from_=0, to=1000000, increment=50,
                         width=7, textvariable=self.trim_var)
        sp.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(sp,
                "对消拟合段的**起点**（0 = 不指定）。\n"
                "比如填 700：前 700 个点不参与找干扰线，\n"
                "从第 700 点开始的那一段用来估频率和幅相。\n"
                "减的时候仍然减整条数据，左边的图还是全链路。\n"
                "统计页每个块也用自己那一段来对消。\n"
                "改了会自动重画并同步到统计页。")
        sp.bind("<KeyRelease>", lambda e: self._schedule_plot(400))
        sp.bind("<<Increment>>", lambda e: self._schedule_plot(200))
        sp.bind("<<Decrement>>", lambda e: self._schedule_plot(200))

        # 截断点：拟合段只保留**末尾** M 个点（从最后一个点往前数），0 = 不指定。
        # 和「起始点」是一对：起始点砍前面、截断点砍后面，两个都设时先砍前再留末尾。
        cut_row = tk.Frame(side, bg="#f7f7f7")
        cut_row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 0))
        tk.Label(cut_row, text="截断点", bg="#f7f7f7", fg="#444",
                 font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.cut_var = tk.IntVar(value=0)
        spc = ttk.Spinbox(cut_row, from_=0, to=1000000, increment=50,
                          width=7, textvariable=self.cut_var)
        spc.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(spc,
                "对消拟合段只留**最后 M 个点**（0 = 不指定）。\n"
                "比如填 300：从最后一个点往前数 300 个，\n"
                "就拿这一段来算对消的频段（估频率、拟合幅相），\n"
                "减的时候减到全数据上，左边的图还是全链路。\n"
                "和「起始点」一起用时先跳前 N 点、再取剩余里的末尾 M 点；\n"
                "M 比剩下的还多就全留。\n"
                "改了会自动重画并同步到统计页。")
        spc.bind("<KeyRelease>", lambda e: self._schedule_plot(400))
        spc.bind("<<Increment>>", lambda e: self._schedule_plot(200))
        spc.bind("<<Decrement>>", lambda e: self._schedule_plot(200))

        # 老口径开关：默认「起始点 / 截断点」只管对消找线，指标按整块算；
        # 勾上以后数据本身也被截，噪声 / 撞击峰 / SNR 只算这一段。
        self.metric_win_var = tk.BooleanVar(value=False)
        cb_mw = ttk.Checkbutton(side, text="指标也只算这段",
                                variable=self.metric_win_var,
                                command=self.plot)
        cb_mw.pack(side=tk.TOP, anchor="w", padx=8, pady=(2, 0))
        ToolTip(cb_mw,
                "默认不勾（V36 口径）：\n"
                "  起始点 / 截断点 = **对消的拟合段**（找线用），\n"
                "  噪声 / 撞击峰 / SNR 仍按**整块**算，左图也是全链路。\n"
                "勾上以后回到老口径：数据被截掉，指标也只算这一段。\n"
                "两种口径统计页都会跟着重算。")

        cols = ("no", "f", "share")
        self.pk_tree = ttk.Treeview(side, columns=cols, show="headings",
                                    height=8, selectmode="browse")
        for c, txt, w, anc in (("no", "#", 26, "center"),
                               ("f", "频率 Hz", 92, "e"),
                               ("share", "能量 %", 70, "e")):
            self.pk_tree.heading(c, text=txt)
            self.pk_tree.column(c, width=w, anchor=anc, stretch=(c == "f"))
        pksb = ttk.Scrollbar(side, orient="vertical",
                             command=self.pk_tree.yview)
        self.pk_tree.configure(yscrollcommand=pksb.set)
        pksb.pack(side=tk.RIGHT, fill=tk.Y, pady=(6, 0))
        self.pk_tree.pack(side=tk.TOP, fill=tk.BOTH, expand=True,
                          padx=(8, 0), pady=(6, 0))
        self.pk_tree.tag_configure("odd", background="#fbfbfb")
        self.pk_tree.bind("<<TreeviewSelect>>", self._on_peak_pick)
        self.pk_tree.bind("<Double-1>", self._on_peak_pick)
        self._pk_tip = ToolTip(self.pk_tree, "")

        foot = tk.Frame(side, bg="#f7f7f7")
        foot.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 8))
        ttk.Button(foot, text="刷新", width=7, style="GV.TButton",
                   command=self._refresh_peaks_click).pack(side=tk.LEFT)
        b_pn = ttk.Button(foot, text="峰→陷波入链", width=12,
                          style="GV.TButton", command=self._peak_to_notch)
        b_pn.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(b_pn,
                "把选中的峰直接作为「陷波」加进滤波链，频率框都不用填。\n"
                "几个峰挨个点一遍，再点「应用滤波」。")

    def _on_canvas_resize(self, event):
        if event.width < 120 or event.height < 80:
            return
        self._adjust_layout(event.height, event.width)
        try:
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass

    def _adjust_layout(self, height=None, width=None):
        """按图表高度/宽度调边距/字号：图很矮时收紧上下留白，避免标题和横轴被裁。

        图例也跟着窗口缩放：宽度变窄或表达式很长时自动缩小图例字号，
        避免图例文字比图还宽、盖住曲线（原来固定 9pt 不会变）。

        勾了小波尺度图时是上下两张图，边距单独一套（右边还要留色标的位置）。
        """
        if height is None or width is None:
            try:
                wgt = self.canvas.get_tk_widget()
                if height is None:
                    height = wgt.winfo_height()
                if width is None:
                    width = wgt.winfo_width()
            except tk.TclError:
                height = 400 if height is None else height
                width = 900 if width is None else width
        short = height < 320
        if self.axw is not None:
            self.fig.subplots_adjust(
                left=0.075, right=0.905,
                top=0.94 if not short else 0.91,
                bottom=0.13 if not short else 0.18,
                hspace=0.42 if not short else 0.55)
            for ax in (self.ax, self.axw):
                ax.tick_params(labelsize=6 if short else 8)
            if self.ax.title:
                self.ax.title.set_fontsize(9 if short else 11)
            self._fit_legend(width, height)
            self._place_cbar()
            return
        self.fig.subplots_adjust(
            left=0.075, right=0.99,
            top=0.90 if short else 0.93,
            bottom=0.20 if short else 0.15)
        self.ax.tick_params(labelsize=7 if short else 9)
        if self.ax.title:
            self.ax.title.set_fontsize(9 if short else 11)
        self._fit_legend(width, height)

    def _fit_legend(self, width, height):
        """图例字号随窗口宽高自适应：窗口缩小/表达式很长时自动变小。"""
        leg = self.ax.get_legend()
        if leg is None:
            return
        base = 9.0 if height >= 320 else 7.0
        fs = base * min(1.0, max(0.5, width / 980.0))
        texts = [t.get_text() for t in leg.get_texts()]
        if texts:
            maxlen = max(len(t) for t in texts)
            if maxlen > 0:
                avail = max(120.0, width * 0.86)      # 图例可用像素宽（估算）
                dpi = getattr(self.fig, "dpi", 100) or 100
                fit = avail / (maxlen * 0.52) * 72.0 / dpi
                fs = min(fs, fit)
        fs = float(max(4.5, fs))
        for t in leg.get_texts():
            t.set_fontsize(fs)

    def _place_cbar(self):
        """把尺度图的色标贴到右下子图的右边（subplots_adjust 不会管它）。"""
        ca = self._cbar_ax
        if ca is None or self.axw is None:
            return
        try:
            p = self.axw.get_position()
            ca.set_position([p.x1 + 0.010, p.y0, 0.011, p.height])
        except (AttributeError, ValueError, tk.TclError):
            pass

    def _sync_canvas(self):
        """让本页 Figure / 位图和画布尺寸保持一致（见 sync_canvas_size）。"""
        sync_canvas_size(self.canvas)
        self._adjust_layout()

    # ---------------- 逻辑 ----------------

    def _snapshot(self):
        """记录当前表达式文本，供撤销按钮整体回退。"""
        try:
            self._undo_stack.append(self.expr_text.get("1.0", "end-1c"))
        except tk.TclError:
            return
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)

    def reset_expr(self):
        self._snapshot()
        default = self._default_expr()
        self.expr_text.delete("1.0", tk.END)
        self.expr_text.insert("1.0", default)
        self.plot()

    def _default_expr(self):
        """按当前文件实际有的通道选默认表达式。

        新固件有的只采 ay / az 两路，写死 ``ax + ay - az`` 会得到一整条 NaN，
        图上只剩坐标轴 —— 所以缺轴时按实有的轴拼。
        """
        if not self.viewer._avail_imu:
            return self.viewer.single_var_name()
        chans = list(self.viewer._avail_imu)
        if all(c in chans for c in ("ax", "ay", "az")):
            return self.DEFAULT_EXPR
        if len(chans) == 1:
            return chans[0]
        return " + ".join(chans[:3])

    def undo(self):
        """撤销：优先回退快速运算按钮的操作，其次交给 Tk 原生撤销。"""
        if self._undo_stack:
            text = self._undo_stack.pop()
            try:
                self.expr_text.delete("1.0", tk.END)
                self.expr_text.insert("1.0", text)
            except tk.TclError:
                return
            self.plot()
            return
        try:
            self.expr_text.edit_undo()
        except tk.TclError:
            self.status_var.set("没有可撤销的操作")
            return
        self.plot()

    def insert_token(self, token):
        """把变量名（ax/ay/…）插入到光标处；有选中则替换选中内容。"""
        txt = self.expr_text
        try:
            start, end = txt.index(tk.SEL_FIRST), txt.index(tk.SEL_LAST)
        except tk.TclError:
            start = end = txt.index(tk.INSERT)
        self._snapshot()
        txt.delete(start, end)
        txt.insert(start, token)
        try:
            txt.mark_set(tk.INSERT, f"{start}+{len(token)}c")
            txt.see(tk.INSERT)
            txt.focus_set()
        except tk.TclError:
            pass
        self.plot()

    def apply_quick(self, template):
        """把快速运算套用到选中内容；没有选中时作用于光标所在整行。

        连续点击可以叠加，例如先点「差分」再点「平方」得到 square(diff(ax))。
        """
        txt = self.expr_text
        try:
            start, end = txt.index(tk.SEL_FIRST), txt.index(tk.SEL_LAST)
            core = txt.get(start, end).strip()
        except tk.TclError:
            line = int(str(txt.index(tk.INSERT)).split(".")[0])
            start, end = f"{line}.0", f"{line}.end"
            core = txt.get(start, end).strip()
            if not core:
                core = "ax"          # 空行时默认对 ax 运算

        self._snapshot()
        new = template.format(x=core)
        txt.delete(start, end)
        txt.insert(start, new)
        try:
            txt.mark_set(tk.INSERT, f"{start}+{len(new)}c")
            txt.see(tk.INSERT)
        except tk.TclError:
            pass
        self.plot()

    def _expr_channel_vars(self):
        """表达式里引用到的数据通道（ax..gz / raw；t、idx、fs 永远都有，不算）。"""
        known = set(IMU_CHANNELS) | {"raw"}
        out = set()
        for m in re.findall(r"[A-Za-z_][A-Za-z0-9_]*",
                            self.expr_text.get("1.0", tk.END)):
            if m in known:
                out.add(m)
        return out

    def on_parent_changed(self):
        """主界面切换数据后回调。"""
        names = set(self.viewer.calc_vars())
        # 换了数据格式（六轴 ↔ 单通道）时，旧表达式里引用的通道有的已经不存在了，
        # 恢复默认表达式，免得满屏都是 NameError
        used = self._expr_channel_vars()
        if used and not used <= names:
            self._snapshot()
            self._set_expr_text([self._default_expr()])
            self._filt_lines = []
            self._filt_base = []
            self._chain = []          # 通道都不一样了，链也没有意义
            self._chain_refresh()
        self._build_var_buttons()     # 通道集合变了才重建按钮
        # 换了数据块/文件，采样率重新估一次；手填过的值不覆盖
        if not self._fs_manual:
            try:
                self.fs_var.set("自动")
            except tk.TclError:
                pass
        if self.follow_var.get():
            self.plot()

    def _get_env(self):
        """取当前数据块；顺手注入采样率 fs 和一组滤波函数。

        波形页框了时段、并且「只算波形页选中的时段」勾着时，这里就把
        所有通道按各自的时间列切到那一段 —— 表达式、图、右侧主峰栏
        用的都是同一段数据，不会出现「图画整块、主峰却按选中段算」的错位。

        **V36：左图永远是全链路。**「起始点 / 截断点」不再裁数据，
        而是当**对消的拟合段**：在这段里找干扰线、拟合幅相，减的时候
        减整条数据（_make_cancels(fit_win=…)）。只有勾了「指标也只算这段」
        才回到老口径 —— 数据本身被截，指标也只算那一段。
        """
        env, title = self.viewer.current_arrays()
        if env is None:
            return None, "无数据"
        env = dict(env)
        # 顺序不能反：选区用**绝对时间**判断，而起始截取会把 t 平移到 0。
        # 先切片（绝对时间还对得上）再按点号砍，两个功能同时用才不会错位。
        note = self._slice_env(env)
        bounds = self._range_bounds(env)
        fit_win = None
        if self._metric_win_on():
            # 老口径：数据本身截掉，指标只算这一段（找线仍按这段开头 75%）
            trim_note = self._trim_env(env, bounds)
            if trim_note:
                note = f"{trim_note}　·　{note}" if note else trim_note
        elif bounds is not None:
            # 新口径：数据不截（左边还是全链路），这段只用来给对消找线
            start, end = bounds[0], bounds[1]
            if end - start >= 8:          # 拟合至少要 8 点
                fit_win = (start, end)
            fnote = self._fit_note(bounds)
            note = f"{fnote}　·　{note}" if note else fnote
        if note:
            title = f"{title}　·　{note}"
        fs = self._resolve_fs(env.get("t"))
        env["fs"] = fs if fs else float("nan")
        env.update(_make_filters(env["fs"]))
        env.update(_make_cancels(env["fs"], fit_win=fit_win))
        return env, title

    def _metric_win_on(self):
        """「指标也只算这段」勾没勾（没这个控件时按没勾算）。"""
        try:
            return bool(self.metric_win_var.get())
        except (AttributeError, tk.TclError):
            return False

    def _fit_window_for(self, n):
        """当前「起始点 / 截断点」在长度为 n 的数据上的拟合段 (start, end)。

        勾了「指标也只算这段」时返回 None —— 那种口径下数据已经被截过，
        找线按老规矩（这段开头 75%）来。
        """
        if self._metric_win_on():
            return None
        try:
            n0 = int(self.trim_var.get())
        except (tk.TclError, ValueError):
            n0 = 0
        try:
            keep = int(getattr(self, "cut_var", None).get())
        except (tk.TclError, ValueError, AttributeError):
            keep = 0
        return _fit_window(n, n0, keep)

    def _range_bounds(self, env):
        """「起始点 / 截断点」在当前 env 上的区间。

        返回 ``(start, end, n0, keep, ref)``；没填（或填得太离谱）返回 None。

        起始点 N：从第 N 个点开始（前面 N 点不要）。
        截断点 M：只留**最后** M 个点 —— 先跳前 N 点、再取剩余里的末尾 M 点。
        """
        try:
            n0 = int(self.trim_var.get())
        except (tk.TclError, ValueError):
            n0 = 0
        try:
            keep = int(getattr(self, "cut_var", None).get())
        except (tk.TclError, ValueError, AttributeError):
            keep = 0
        if n0 <= 0 and keep <= 0:
            return None
        # 找一个参考长度（优先 idx，其次 t，再次第一个通道数组）
        ref = None
        for k in ("idx", "t"):
            v = env.get(k)
            if isinstance(v, np.ndarray) and v.ndim == 1:
                ref = v.size
                break
        if ref is None:
            for v in env.values():
                if isinstance(v, np.ndarray) and v.ndim == 1 and v.size > 0:
                    ref = v.size
                    break
        if ref is None or ref < 16:
            return None
        w = _fit_window(ref, n0, keep, min_pts=1)
        if w is None:
            return None
        return (w[0], w[1], n0, keep, ref)

    def _fit_note(self, bounds):
        """拟合段的一句话说明（显示在标题上）。"""
        _s, _e, n0, keep, _ref = bounds
        if n0 > 0 and keep > 0:
            return f"对消拟合段：跳过前 {n0} 点、末尾 {keep} 点"
        if n0 > 0:
            return f"对消拟合段：跳过前 {n0} 点"
        return f"对消拟合段：末尾 {keep} 点"

    def _trim_env(self, env, bounds=None):
        """按「起始点 / 截断点」截取每个通道；返回一句说明（没截返回空串）。

        起始点 N：从第 N 个点开始（0 = 从头）。
        截断点 M：只留**最后** M 个点（0 = 到末尾）。
        两个都按点号数（和采样率无关），顺序是**先砍前 N 点、再在剩下的里
        取末尾 M 点**；M 比剩下的还多就全留。

        和选区切片不同：选区用时间列切（应变片和 IMU 点数不同时也对得上），
        这里按点号砍——用户要的是「第几个点」，和采样率无关。
        所有等长的一维数组同步砍，t / idx 也跟着砍，时间列重新对齐到 0。

        **V36 起只有勾了「指标也只算这段」才走这里**；默认不截数据。

        **必须在 `_slice_env` 之后调**：它会平移时间列，先平移再按绝对时间
        找选区就找错位置了。同时框了选区时，N 是相对「框出来的那段」数的，
        和图上看到的点号一致。
        """
        if bounds is None:
            bounds = self._range_bounds(env)
        if bounds is None:
            return ""
        start, end, n0, keep, ref = bounds
        if start == 0 and end == ref:
            return ""
        for k, v in list(env.items()):
            if isinstance(v, np.ndarray) and v.ndim == 1 and v.size == ref:
                env[k] = v[start:end]
        # 时间列平移到 0（选区切片和频谱都从 t[0]=0 算起）
        t = env.get("t")
        if isinstance(t, np.ndarray) and t.size > 0:
            env["t"] = t - float(t[0])
        idx = env.get("idx")
        if isinstance(idx, np.ndarray) and idx.size > 0:
            env["idx"] = np.arange(1, idx.size + 1, dtype=float)
        parts = []
        if n0:
            parts.append(f"跳过前 {n0} 点")
        if start > n0:
            parts.append(f"只留末尾 {ref - start} 点")
        # 只设截断点时「只留末尾 M 点」已经把留多少说清楚了，不再重复
        if len(parts) == 1 and start > n0:
            return parts[0]
        return "　·　".join(parts) + f"（留 {end - start}）"

    def _slice_env(self, env):
        """按波形页的选区把各路信号切开；返回一句说明（没切就返回空串）。

        用**时间列**判断而不是点号：应变片和 IMU 点数不一样，按点号切
        两边会错开。
        """
        sv = getattr(self, "sel_only_var", None)
        if sv is None or not sv.get():
            return ""
        sel = getattr(self.viewer, "sel_time", None)
        t = env.get("t")
        if sel is None or t is None:
            return ""
        tt = np.asarray(t, dtype=float)
        if tt.size < 16:
            return ""
        m = (tt >= sel[0] - 1e-9) & (tt <= sel[1] + 1e-9)
        if m.sum() < 16:
            return ""
        for k, v in list(env.items()):
            if isinstance(v, np.ndarray) and v.ndim == 1 and v.size == tt.size:
                env[k] = v[m]
        return f"只算选中 {(sel[1] - sel[0]) * 1000:.1f} ms / {int(m.sum())} 点"

    def _resolve_fs(self, t):
        """采样率：优先用手工填的，否则按时间列估算（并回填到框里）。"""
        try:
            txt = self.fs_var.get().strip()
        except (AttributeError, tk.TclError):
            txt = ""
        if txt and txt not in ("自动", "auto", "Auto"):
            try:
                v = float(txt)
                if v > 0:
                    return v
            except ValueError:
                pass
        fs = _estimate_fs(t)
        if fs:
            try:
                self.fs_var.set(f"{fs:.2f}")
                self._fs_manual = False
            except tk.TclError:
                pass
        return fs

    def _on_fs_edit(self, _event=None):
        """手填过 fs 就记住，换数据时不再被自动估算覆盖。"""
        try:
            txt = self.fs_var.get().strip()
        except tk.TclError:
            return
        self._fs_manual = bool(txt) and txt not in ("自动", "auto", "Auto")

    def _rebuild_filt_chans(self):
        """按当前文件的实际通道重建滤波栏的勾选框（通道集合变了才动）。"""
        row = getattr(self, "_filt_chan_row", None)
        if row is None:
            return
        old = {k: v.get() for k, v in self._filt_chans.items()}
        for w in row.winfo_children():
            w.destroy()
        self._filt_chans = {}
        tk.Label(row, text="通道：", background=BAR_BG,
                 font=(UI_FONT, 9)).pack(side=tk.LEFT)
        for name in self.viewer.calc_vars():
            var = tk.BooleanVar(value=old.get(name, True))
            cb = ttk.Checkbutton(row, text=name, variable=var)
            cb.pack(side=tk.LEFT, padx=(0, 3))
            ToolTip(cb, f"勾中就给 {name} 这一路加同一个滤波器")
            self._filt_chans[name] = var
        ttk.Button(row, text="全选", width=5, style="GV.TButton",
                   command=self._filt_select_all).pack(side=tk.LEFT, padx=2)
        ttk.Button(row, text="全不选", width=6, style="GV.TButton",
                   command=self._filt_select_none).pack(side=tk.LEFT, padx=2)
        # 换了文件/格式，链里引用已消失通道的一路就没意义了，摘掉
        if self._chain:
            avail = set(self._filt_chans)
            keep = [it for it in self._chain if set(it["chans"]) & avail]
            if len(keep) != len(self._chain):
                self._chain = keep
                self._chain_refresh()

    def _filt_select_all(self):
        for v in self._filt_chans.values():
            v.set(True)

    def _filt_select_none(self):
        for v in self._filt_chans.values():
            v.set(False)

    def _tail_n(self):
        """「只看末尾」的点数；没勾 / 填 0 / 空 / 填错都当「显示全部」。"""
        try:
            if not self.tail_on_var.get():
                return 0
        except (AttributeError, tk.TclError):
            return 0
        try:
            v = int(float(self.tail_var.get()))
        except (AttributeError, TypeError, ValueError, tk.TclError):
            return 0
        return max(0, v)

    def _on_tail_toggle(self):
        """勾上 / 取消「只看末尾」：输入框跟着可编辑或变灰，并立刻重画。"""
        on = True
        try:
            on = bool(self.tail_on_var.get())
        except (AttributeError, tk.TclError):
            pass
        try:
            self.tail_entry.state(["!disabled"] if on else ["disabled"])
        except (AttributeError, tk.TclError):
            pass
        self.plot()

    def _on_tail_key(self, _ev=None):
        """改「只看末尾」就重画。

        不走 _schedule_plot：那个受「自动刷新」开关管，而这里只动**显示**——
        开关关着的时候改个显示范围还非得点「绘图」就说不过去了。
        """
        if self._plot_job:
            try:
                self.after_cancel(self._plot_job)
            except Exception:                   # noqa: BLE001
                pass
        self._plot_job = self.after(250, self.plot)

    def plot(self):
        self._auto_notch_sync()
        env, title = self._get_env()
        if env is None:
            self.ax.clear()
            self.ax.set_title("没有可用数据，请先在主窗口打开文件",
                              fontsize=11)
            self.canvas.draw()
            self.status_var.set("无数据")
            return

        exprs = [ln.strip() for ln in self.expr_text.get("1.0", tk.END).splitlines()
                 if ln.strip()]
        if not exprs:
            self.status_var.set("请输入至少一条表达式")
            return
        self._res = {}
        self._sync_wav_objs()

        fs = env.get("fs")
        fs = float(fs) if fs and np.isfinite(fs) else 0.0
        # 勾了「尺度图」且有采样率就上下两张图；否则还是原来那张单图
        wav = self._wav_on() and fs > 0
        wav_no_fs = self._wav_on() and not fs     # 勾了但没 fs：末尾提示一句
        if wav != (self.axw is not None):
            self.fig.clear()
            self._cbar_ax = None
            if wav:
                gs = self.fig.add_gridspec(2, 1, height_ratios=[1.0, 0.85])
                self.ax = self.fig.add_subplot(gs[0])
                self.axw = self.fig.add_subplot(gs[1])
            else:
                self.ax = self.fig.add_subplot(111)
                self.axw = None
        self.ax.clear()

        # 尺度图的横轴是秒，两张图共用同一段横轴才看得懂撞击发生在哪
        n_all = int(len(env["idx"]))
        tsec = (np.arange(n_all) / fs) if wav else None
        x_full = tsec if wav else env["idx"]
        # 「只看末尾 N 点」：只截横轴和画出来的点，算还是按整块算。
        # sl 同时用来切「原始曲线」和长度对不上的那些表达式（同一条尾巴）。
        n_tail = self._tail_n()
        if 0 < n_tail < n_all:
            sl = slice(n_all - n_tail, None)
        else:
            n_tail = 0
            sl = slice(None)
        x = x_full[sl]
        # 「应用滤波」生成的表达式行，勾了「叠加原始曲线」就垫一张灰色原图
        ref_map = ({e: ch for e, ch in self._filt_lines}
                   if self.cmp_var.get() else {})

        msgs = []
        drawn = 0
        lo = hi = None          # 画出的数据的 y 范围（决定 y 轴缩放）
        palette = ["#1f77b4", "#d62728", "#2ca02c", "#ff7f0e",
                   "#9467bd", "#17becf", "#8c564b", "#e377c2"]
        for i, expr in enumerate(exprs):
            try:
                with np.errstate(all="ignore"):
                    val = eval_expr(expr, env)
                arr = np.atleast_1d(np.asarray(val, dtype=float))
            except Exception as e:      # noqa: BLE001
                msgs.append(f"✗ {expr} → 错误：{e}")
                continue
            ch = ref_map.get(expr)
            if ch and ch in env:
                orig = np.asarray(env[ch], dtype=float)
                if orig.size == n_all:
                    self.ax.plot(x, orig[sl], linewidth=1.0, color="#b8b8b8",
                                 linestyle="--", label=f"原始 {ch}", zorder=1)
            if arr.size == 1:
                self.ax.axhline(float(arr[0]), linewidth=1.6,
                                color=palette[i % len(palette)],
                                label=f"{expr}  (常数 {float(arr[0]):.4g})")
            elif arr.size == n_all:
                self.ax.plot(x, arr[sl], linewidth=1.5,
                             color=palette[i % len(palette)], label=expr)
            else:
                # 长度对不上（diff / movmean 之类的常规情况）：wav 模式下横轴
                # 是秒，就按同样的采样率截一段，别把「点序号」画到秒轴上
                if wav and arr.size < n_all:
                    xs = x_full[:arr.size]
                else:
                    xs = np.arange(1, arr.size + 1)
                self.ax.plot(xs[sl], arr[sl], linewidth=1.5,
                             color=palette[i % len(palette)],
                             label=f"{expr}  (长度 {arr.size})")
            # 画多高按**画出来的那段**算（看着才饱满）；状态行仍报整块
            shown = arr[sl] if n_tail else arr
            fin = shown[np.isfinite(shown)]
            if fin.size:
                a, b = float(fin.min()), float(fin.max())
                lo = a if lo is None else min(lo, a)
                hi = b if hi is None else max(hi, b)
            drawn += 1
            self._res[expr] = np.asarray(arr, dtype=float)
            msg = f"✓ {expr} → " + _stat_text(arr)
            # 滤波行额外报一下降噪效果：交流 RMS 降了多少
            if ch and ch in env:
                r0, r1 = _ac_rms(env[ch]), _ac_rms(arr)
                if r0 > 0 and np.isfinite(r1):
                    tag = "降" if r1 <= r0 else "升"
                    msg += (f"   [交流RMS {r0:.4g}→{r1:.4g}，"
                            f"{tag}{abs(1 - r1 / r0) * 100:.0f}%]")
            msgs.append(msg)

        # y 轴按数据实际范围缩放。零线只有落在范围内才画——
        # 否则 axhline(0) 会把 y 轴拉到 0，az 这类 -2000 附近的数据会被压成一条线
        if lo is not None and hi is not None and hi > lo:
            pad = (hi - lo) * 0.06
            self.ax.set_ylim(lo - pad, hi + pad)
            if lo <= 0 <= hi:
                self.ax.axhline(0, color="#cccccc", linewidth=0.8, zorder=0)
        if drawn:
            self.ax.legend(loc="best", fontsize=9)
        self.ax.grid(True, alpha=0.3)
        xlab = "时间 (s)" if wav else "点序号"
        if n_tail:
            xlab += f"　（只显示末尾 {n_tail} 点）"
        self.ax.set_xlabel(xlab, fontsize=9)
        self.ax.set_ylabel("计算结果", fontsize=9)
        self.ax.set_title(f"计算结果    ——    {title}", fontsize=10.5,
                          fontweight="bold")
        # 尺度图（勾了才有）：画在下面那张，出错也不该把整页弄崩
        if self.axw is not None:
            try:
                self._draw_scalogram(env, exprs, fs)
            except Exception as e:              # noqa: BLE001
                self.axw.clear()
                self.axw.text(0.5, 0.5, f"尺度图算不出来：{e}",
                              ha="center", va="center", fontsize=10,
                              transform=self.axw.transAxes, color="#c0392b")
        # 不用 tight_layout：图很矮时它算出来的留白会让标题/横轴被裁，
        # 统一用 _adjust_layout 按高度给边距
        self._adjust_layout()
        self.canvas.draw()
        # 顺手刷新一下滤波栏的峰表（抄频谱页结果，或自己现算）
        try:
            self._refresh_peaks(env)
        except Exception:                       # noqa: BLE001
            pass
        msg = "   |   ".join(msgs) if msgs else "无结果"
        if wav_no_fs:
            msg += "   （「尺度图」要先有采样率：在 fs 框里手工填一个）"
        if not drawn and "raw" in env:
            name = getattr(self.viewer, "_strain_name", lambda: "单通道")()
            msg += f"   （本文件是采集记录格式，只有 {name} raw 变量，"
            msg += "可点「恢复默认表达式」）"
        self.status_var.set(msg)

        # 计算页 → 统计页：表达式里的 f0/Q/平滑点/通道变了就同步过去，
        # 值没变时 _calc_to_stat 内部直接返回，不会有循环刷新
        try:
            self.viewer._calc_to_stat(silent=True)
        except Exception:                       # noqa: BLE001
            pass

    # ---------------- 表达式改动后自动重画 ----------------

    # 这些键不改变文本内容，按了不用重画
    _NO_PLOT_KEYS = {
        "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next",
        "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        "Caps_Lock", "Num_Lock", "Escape", "Tab", "Insert",
        "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10",
        "F11", "F12", "Menu", "Print", "Pause", "Scroll_Lock",
    }

    def _on_expr_key(self, event=None):
        """表达式一改就排一次重画（防抖 0.5 s），不用再点「绘图」。"""
        if event is not None and event.keysym in self._NO_PLOT_KEYS:
            return
        self._schedule_plot()

    def _schedule_plot(self, delay=500):
        """延迟重画：连续打字只算最后一次，免得每个字符都重算一遍。

        跟随开关（「切换数据后自动刷新」）关掉时不动，保持原来的手动语义。
        """
        try:
            if not self.follow_var.get():
                return
        except (AttributeError, tk.TclError):
            return
        if self._plot_job:
            try:
                self.after_cancel(self._plot_job)
            except tk.TclError:
                pass
        self._plot_job = self.after(delay, self._auto_plot)

    def _auto_plot(self):
        self._plot_job = None
        self.plot()

    # ---------------- 小波（尺度图 + 降噪） ----------------

    WAV_DB = 60.0          # 尺度图色标的动态范围（dB），相对全局最大值
    WAV_NF = 48            # 频率方向的采样点数（对数分布）

    def _wav_on(self):
        try:
            return bool(self.wav_on_var.get())
        except (AttributeError, tk.TclError):
            return False

    def _sync_wav_objs(self):
        """「对象」下拉：第一条表达式 + 本文件实际通道（内容变了才重建）。"""
        combo = getattr(self, "wav_obj_combo", None)
        if combo is None:
            return
        vals = ["第一条表达式"] + list(self.viewer.calc_vars())
        try:
            if tuple(combo.cget("values")) == tuple(vals):
                return
            combo.configure(values=vals)
            if self.wav_obj_var.get() not in vals:
                self.wav_obj_var.set(vals[0])
        except tk.TclError:
            pass

    def _wav_band(self, fs, n):
        """尺度图的频率范围：框里填了就用框里的，否则按数据自动定。"""
        nyq = fs / 2.0
        lo = hi = None
        txt = ""
        try:
            txt = str(self.wav_band_var.get() or "").strip()
        except (AttributeError, tk.TclError):
            txt = ""
        if txt and txt not in ("自动", "auto", "Auto"):
            s = txt.replace("，", ",").replace("~", ",").replace("-", ",")
            parts = [p for p in re.split(r"[,\s]+", s) if p]
            try:
                vals = [float(p) for p in parts]
            except ValueError:
                vals = []
            if len(vals) >= 2:
                lo, hi = min(vals[0], vals[1]), max(vals[0], vals[1])
            elif len(vals) == 1:                 # 只填一个数就当上限
                lo, hi = max(1.0, vals[0] / 8.0), vals[0]
        if lo is None:
            # 自动：下限按「这一块里至少能装下 4 个周期」，上限贴奈奎斯特
            lo = max(1.0, 4.0 * fs / max(n, 1))
            hi = nyq * 0.98
        lo = max(float(lo), 0.5)
        hi = min(float(hi), nyq * 0.98)
        if hi <= lo * 1.05:                      # 填反了 / 太窄，撑开一点
            hi = min(nyq * 0.98, max(lo * 1.5, lo + 1.0))
        return lo, hi

    def _draw_scalogram(self, env, exprs, fs):
        """在下半张图画小波尺度图；同样的数据 + 参数直接复用上次结果。"""
        ax = self.axw
        ax.clear()

        # ---- 取要分析的信号：默认表达式第一条，也可以直接选一路通道 ----
        obj = self.wav_obj_var.get() if hasattr(self, "wav_obj_var") else ""
        sig, label = None, ""
        if obj and obj != "第一条表达式" and obj in env:
            sig = np.atleast_1d(np.asarray(env[obj], dtype=float))
            label = obj
        elif exprs:
            with np.errstate(all="ignore"):
                sig = np.atleast_1d(
                    np.asarray(eval_expr(exprs[0], env), dtype=float))
            label = exprs[0]
        if sig is None or sig.size < 16:
            ax.text(0.5, 0.5, "数据太短，画不出尺度图", ha="center",
                    va="center", fontsize=10, transform=ax.transAxes,
                    color="#777")
            return

        kind = "mexh" if str(self.wav_kind_var.get()).startswith("墨") \
            else "morlet"
        norm = "row" if str(self.wav_norm_var.get()).startswith("按") else "max"
        f_lo, f_hi = self._wav_band(fs, sig.size)
        freqs = np.geomspace(f_lo, f_hi, self.WAV_NF)

        # 点数特别多时抽稀（分段平均，顺便当低通），否则每次重画都要等
        step = 1
        sig2 = sig
        if sig.size > 40000:
            step = int(np.ceil(sig.size / 40000.0))
            m = (sig.size // step) * step
            sig2 = sig[:m].reshape(-1, step).mean(axis=1)
        fs2 = fs / step

        # 缓存的是**功率矩阵**（dB 换算和色标模式有关，画的时候再算）
        key = (label, round(fs2, 6), round(f_lo, 6), round(f_hi, 6), kind,
               int(sig2.size), hash(np.ascontiguousarray(sig2).tobytes()))
        if self._wav_cache and self._wav_cache[0] == key:
            tt, ff, pw = self._wav_cache[1:]
        else:
            pw = _cwt_power(sig2, fs2, freqs, kind)
            tt = np.arange(sig2.size) / fs2
            ff = freqs
            self._wav_cache = (key, tt, ff, pw)

        floor = np.finfo(float).tiny
        if norm == "row":
            # 每个频率按自己的**中位数**归一：亮 = 此刻比这个频率的常态强。
            # 参考值不能用 95% 分位：撞击这类信号里高能量段正好占几个百分点，
            # p95 会被冲击本身顶上去，整张图除冲击外全变黑（10_22 实测）；
            # 中位数对「少数时刻特别大」是稳的。窗口 ±10 dB 是有意收窄的，
            # 太宽的话一半格子都落在亮区，反而看不出结构
            ref = np.percentile(pw, 50.0, axis=1, keepdims=True)
            # 参考值不能取到 0：某一档几乎全是 0（包络类信号的低频段就是这样）
            # 时，比值会冲到几百 dB，整条带子都糊成最亮。夹到该档最大值的
            # 万分之一，比值最多 40 dB，安静段仍然是暗的
            rowmax = np.max(pw, axis=1, keepdims=True)
            ref = np.maximum(ref, np.maximum(rowmax * 1e-4, floor))
            db = 10.0 * np.log10(np.maximum(pw, floor) / ref)
            vmin, vmax = -10.0, 10.0
            span_txt = "按频率归一（中位数，±10 dB）"
        else:
            top = float(np.nanmax(pw)) if pw.size else 0.0
            if not np.isfinite(top) or top <= 0:
                top = 1.0
            db = 10.0 * np.log10(np.maximum(pw, top * 1e-8))
            vmax = float(np.nanmax(db))
            vmin = vmax - self.WAV_DB
            span_txt = f"{self.WAV_DB:.0f} dB"
        db = np.nan_to_num(db, nan=vmin, posinf=vmax, neginf=vmin)

        im = ax.pcolormesh(tt, ff, db, shading="auto", cmap="magma",
                           vmin=vmin, vmax=vmax)
        ax.set_yscale("log")
        ax.set_xlim(0, float(tt[-1]) if tt.size > 1 else 1.0)
        ax.set_xlabel("时间 (s)", fontsize=8.5)
        ax.set_ylabel("频率 (Hz)", fontsize=8.5)
        extra = f"，已抽稀 ×{step}" if step > 1 else ""
        ax.set_title(f"小波尺度图 — {self.wav_kind_var.get()} ／ {label}"
                     f"（{f_lo:.4g}~{f_hi:.4g} Hz，{span_txt}{extra}）",
                     fontsize=9, color="#444444")
        ax.grid(False)

        # ---- 色标：subplots_adjust 不管它，位置由 _place_cbar 负责 ----
        if self._cbar_ax is not None:
            try:
                self._cbar_ax.remove()
            except (ValueError, AttributeError):
                pass
            self._cbar_ax = None
        try:
            self._cbar_ax = self.fig.add_axes([0.91, 0.2, 0.011, 0.5])
            cb = self.fig.colorbar(im, cax=self._cbar_ax)
            cb.set_label("相对功率 (dB)", fontsize=8)
            cb.ax.tick_params(labelsize=7)
        except Exception:                       # noqa: BLE001
            self._cbar_ax = None
        self._place_cbar()

    def _apply_wdenoise(self):
        """把勾选通道换成 wdenoise(...) 表达式（和「应用滤波」同一套行管理）。"""
        env, _t = self._get_env()
        if env is None:
            self.status_var.set("没有可用数据，请先在主窗口打开文件")
            return
        chans = [c for c, v in self._filt_chans.items() if v.get()]
        if not chans:
            self.status_var.set("请先在上面的「通道」里勾选要降噪的轴")
            return
        try:
            lvl = int(self.wav_level_var.get())
        except (ValueError, tk.TclError):
            lvl = 3
        base = self.wav_base_var.get() or "db4"
        mode = "hard" if str(self.wav_thr_var.get()).startswith("硬") \
            else "soft"
        lines = [(f'wdenoise({c}, {lvl}, "{base}", "{mode}")', c)
                 for c in chans]
        self._commit_lines(lines)

        notes = []
        for text, c in lines:
            try:
                with np.errstate(all="ignore"):
                    y = np.atleast_1d(
                        np.asarray(eval_expr(text, env), dtype=float))
            except Exception:                   # noqa: BLE001
                continue
            r0, r1 = _ac_rms(env[c]), _ac_rms(y)
            if r0 > 0 and np.isfinite(r1):
                tag = "降" if r1 <= r0 else "升"
                notes.append(f"{c} {r0:.4g}→{r1:.4g}"
                             f"（{tag}{abs(1 - r1 / r0) * 100:.0f}%）")
        self.status_var.set(
            f"已做 {lvl} 层 {base} 小波降噪（{self.wav_thr_var.get()}）；"
            "交流RMS：" + ("  ".join(notes) if notes else "—")
            + "；表达式已写入输入框，层数/基可直接改")

    # ---------------- 轴噪声滤波 ----------------

    def _set_expr_text(self, lines):
        self.expr_text.delete("1.0", tk.END)
        self.expr_text.insert("1.0", "\n".join(lines))

    def _line_channels(self, text):
        """一行表达式里引用到的数据通道名（用当前文件真有的通道算）。"""
        try:
            known = set(self.viewer.calc_vars())
        except Exception:                       # noqa: BLE001
            known = set(IMU_CHANNELS) | {"raw"}
        return {m for m in re.findall(r"[A-Za-z_]\w*", text) if m in known}

    def _strip_filter_lines(self):
        """把上次「应用滤波」生成的表达式行挑掉，返回剩下的行。

        上次折进去的底层表达式（例如 baseline(az, 32)）要放回去：重算时
        拿它当内层继续套新链，不然换一次频率 / 加一路滤波器就把基线丢了。
        """
        old = {e for e, _ in self._filt_lines}
        rest = [ln.strip()
                for ln in self.expr_text.get("1.0", tk.END).splitlines()
                if ln.strip() and ln.strip() not in old]
        have = set(rest)
        for base in getattr(self, "_filt_base", []):
            t = base.strip()
            if t and t not in have:
                rest.append(t)
                have.add(t)
        return rest

    def _apply_filter(self):
        """按「滤波链」生成表达式，写进输入框并重画。

        滤波链 = 之前「加入滤波链」/「峰→陷波入链」逐条攒下的多路滤波器。
        「应用滤波」时如果频率框里还填着内容，会先把当前这一行也加进链，
        所以：只填一排点一次 = 老用法；分号填多个 / 分几次加 = 多频段。
        """
        env, _title = self._get_env()
        if env is None:
            self.status_var.set("没有可用数据，请先在主窗口打开文件")
            return
        chans = [c for c, v in self._filt_chans.items() if v.get()]
        if not chans:
            self.status_var.set("请先勾选要滤波的通道")
            return
        fs = self._resolve_fs(env.get("t"))
        if not fs:
            self.status_var.set("没能从时间列估算出采样率，请在 fs 框里手工填一个")
            return
        kind = self.filt_kind_var.get()
        try:
            order = int(self.order_var.get())
        except (ValueError, tk.TclError):
            order = 4
        # 频率框空 = 只用链里已有的；填了才解析（分号可填多处）
        bands = []
        if str(self.freq_var.get() or "").strip():
            try:
                bands = _parse_bands(self.freq_var.get(), fs / 2.0, kind)
            except ValueError as e:
                self.status_var.set(f"频率填得不对：{e}")
                return
        if bands:
            self._chain_append(kind, bands, order, chans)
        if not self._chain:
            self.status_var.set("先在「频率」框填截止频率（分号可填多处），"
                                "或从右边峰表「峰→陷波入链」")
            return
        self._run_chain(env, chans, fs)

    def _chain_append(self, kind, bands, order, chans):
        """往滤波链里加一路（一模一样的一路不重复加）。"""
        chans = tuple(chans)
        key = (kind, tuple(round(b[0], 6) for b in bands),
               tuple(round(b[1], 6) for b in bands), int(order), chans)
        for it in self._chain:
            if it["key"] == key:
                return False
        self._chain.append({"key": key, "kind": kind, "bands": list(bands),
                            "order": int(order), "chans": list(chans)})
        self._chain_refresh()
        return True

    def _commit_lines(self, lines, bases=None, rest=None, drop=()):
        """把生成好的 (表达式, 通道) 行写进输入框并重画。

        「应用滤波」「小波降噪」共用：先摘掉上一次生成的同类行，再换成这次的，
        这样连点几次不会越堆越多。bases 是这次折进新过滤波里的底层表达式
        （记下来，下次 _strip_filter_lines 会还原）；rest / drop 由调用方
        已经算好时直接传入，避免重复读输入框。
        """
        self._snapshot()
        if rest is None:
            rest = self._strip_filter_lines()
        gone = {d.strip() for d in (drop or ()) if d.strip()}
        if gone:
            rest = [ln for ln in rest if ln.strip() not in gone]
        self._set_expr_text(rest + [t for t, _ in lines])
        self._filt_lines = lines
        self._filt_base = [b.strip() for b in (bases or []) if b.strip()]
        self.plot()

    def _run_chain(self, env, chans, fs):
        """把整条链嵌套成表达式写进输入框，并逐通道报降噪效果。

        「先去基线，再陷波」：输入框里如果这一路已经有一条只引用该通道的
        表达式（如 baseline(az, 32)），就以它为内层继续往外套，得到
        ``notch(baseline(az, 32), 125, 20.8)``——不会另外再起一行对原始 az
        滤波。没有这样的行才从句原始通道起头。被折进去的底层行由
        ``_filt_base`` 记着，下次重算会先还原再重新套链，不会丢。
        """
        rest = self._strip_filter_lines()
        base_of = {}
        for ln in rest:
            used = self._line_channels(ln)
            if len(used) == 1:              # 只引用一个通道 → 这一路自己的运算
                base_of.setdefault(next(iter(used)), []).append(ln)
        lines = []
        folded = []
        for c in chans:
            hits = [it for it in self._chain if c in it["chans"]]
            if not hits:
                continue
            cands = base_of.get(c) or []
            if len(cands) == 1:             # 唯一一条才折；多条时不敢乱挑
                expr = cands[0]
                folded.append(expr)
            else:
                expr = c
            for it in hits:
                for (lo, hi) in it["bands"]:
                    expr = _filter_expr(it["kind"], expr, lo, hi, it["order"])
            lines.append((expr, c))
        if not lines:
            self.status_var.set(
                "滤波链里的通道和当前勾选的对不上：重新勾选通道再点「应用滤波」")
            return

        self._commit_lines(lines, bases=folded, rest=rest, drop=folded)

        # 把每路的降噪效果也报出来。RMS 一律用去直流后的（ac_rms）——
        # az 常年停在 -2000 附近，带直流的 RMS 会被偏置吃掉，看不出变化
        notes = []
        for text, c in lines:
            try:
                with np.errstate(all="ignore"):
                    y = np.atleast_1d(
                        np.asarray(eval_expr(text, env), dtype=float))
            except Exception:                   # noqa: BLE001
                continue
            r0, r1 = _ac_rms(env[c]), _ac_rms(y)
            if r0 > 0 and np.isfinite(r1):
                tag = "降" if r1 <= r0 else "升"
                notes.append(f"{c} {r0:.4g}→{r1:.4g}"
                             f"（{tag}{abs(1 - r1 / r0) * 100:.0f}%）")
        chain_txt = "  ＋  ".join(self._chain_label(it) for it in self._chain)
        eng = "scipy IIR 零相位" if _signal() is not None else "FFT 频域"
        self.status_var.set(
            f"已应用 {len(self._chain)} 路滤波：{chain_txt}"
            f"（fs={fs:.2f}，{eng}）  交流RMS："
            + ("  ".join(notes) if notes else "—")
            + "；表达式已写入输入框，可直接改参数")

    def _chain_label(self, it):
        """链列表 / 状态行里显示的一路滤波。"""
        kind, bands = it["kind"], it["bands"]

        def one(lo, hi):
            if kind == "低通":
                return f"≤{_num(hi)}Hz"
            if kind == "高通":
                return f"≥{_num(lo)}Hz"
            return f"{_num(lo)}~{_num(hi)}Hz"

        band = " + ".join(one(lo, hi) for lo, hi in bands)
        if len(it["chans"]) == len(self._filt_chans):
            who = "全部轴"
        else:
            who = " ".join(it["chans"])
        return f"{kind} {band} → {who}"

    def _chain_refresh(self):
        """按 self._chain 重画链列表（内容没变就不动，免得闪烁）。"""
        txt = [self._chain_label(it) for it in self._chain]
        if txt == self._chain_txt:
            return
        self._chain_txt = txt
        lb = getattr(self, "chain_list", None)
        if lb is None:
            return
        lb.delete(0, tk.END)
        for s in txt or ["（空：填好上面的类型/频率，点「加入滤波链」）"]:
            lb.insert(tk.END, s)

    def _chain_add_row(self):
        """把上面这一行（类型 + 频率）加进滤波链，先不应用。"""
        env, _t = self._get_env()
        if env is None:
            self.status_var.set("没有可用数据")
            return
        chans = [c for c, v in self._filt_chans.items() if v.get()]
        if not chans:
            self.status_var.set("请先勾选要滤波的通道")
            return
        fs = self._resolve_fs(env.get("t"))
        if not fs:
            self.status_var.set("没能从时间列估算出采样率，请在 fs 框里手工填一个")
            return
        kind = self.filt_kind_var.get()
        try:
            order = int(self.order_var.get())
        except (ValueError, tk.TclError):
            order = 4
        try:
            bands = _parse_bands(self.freq_var.get(), fs / 2.0, kind)
        except ValueError as e:
            self.status_var.set(f"频率填得不对：{e}")
            return
        if not bands:
            self.status_var.set("先在「频率」框填截止频率（分号可填多处），"
                                "或从右边峰表「峰→陷波入链」")
            return
        self._chain_append(kind, bands, order, chans)
        self.status_var.set(
            f"已加入滤波链：{self._chain_label(self._chain[-1])}"
            f"（链上现有 {len(self._chain)} 路）；点「应用滤波」生效")

    def _on_chain_wheel(self, event):
        """链列表里滚鼠标滚轮。"""
        try:
            self.chain_list.yview_scroll(-int(event.delta) // 120, "units")
        except (tk.TclError, ValueError, ZeroDivisionError):
            pass
        return "break"

    def _chain_remove(self):
        """删掉链列表里选中的几路。"""
        lb = getattr(self, "chain_list", None)
        if lb is None:
            return
        sel = [int(i) for i in lb.curselection()]
        if not sel:
            self.status_var.set("先在滤波链里选中要删的一路")
            return
        for i in sorted(sel, reverse=True):
            if 0 <= i < len(self._chain):
                self._chain.pop(i)
        self._chain_refresh()
        self.status_var.set(f"已删掉 {len(sel)} 路，链上还剩 {len(self._chain)} 路")

    def _chain_clear(self):
        """清空整条链（表达式里已经写进去的滤波行不动）。"""
        if not self._chain:
            self.status_var.set("滤波链已经是空的")
            return
        self._chain = []
        self._chain_refresh()
        self.status_var.set("滤波链已清空（输入框里的表达式要另点「清除滤波」删）")

    def _clear_filter(self):
        """删掉「应用滤波」生成的表达式行（手写的表达式保留）。"""
        if not self._filt_lines:
            self.status_var.set("当前没有「应用滤波」生成的表达式")
            return
        self._snapshot()
        self._set_expr_text(self._strip_filter_lines())
        self._filt_lines = []
        self._filt_base = []
        self.plot()
        self.status_var.set("已删掉滤波生成的表达式，其他表达式保留")

    def _refresh_peaks_click(self):
        env, _title = self._get_env()
        self._refresh_peaks(env)
        self.status_var.set("主峰已刷新")

    # ---------------- 自动频点陷波（按坐标自适应） ----------------

    def _auto_notch_params(self):
        """陷波带宽固定 8 Hz（±4 Hz）；基线窗沿用当前表达式里的写法，没写就 32。"""
        bw, win = AUTO_NOTCH_BW, AUTO_NOTCH_WIN
        try:
            text = self.expr_text.get("1.0", "end-1c")
        except tk.TclError:
            text = ""
        for ln in text.splitlines():
            if "notch(" not in ln and "baseline(" not in ln:
                continue
            try:
                _c, ops = filter_chain(ln)
            except Exception:               # noqa: BLE001
                ops = None
            if not ops:
                continue
            nb = [int(round(float(v))) for kind, v, _p in ops
                  if kind == "base" and v]
            if nb:
                win = nb[0]
            break
        return float(bw), max(2, int(win))

    def _auto_notch_log_key(self, log=None):
        """日志身份：路径 + 块数。

        原来只比 ``id(log)``：同一个文件重新打开（对象换了一个）就被当成
        「换文件」把按块频点表清掉，而表达式框里还留着那条自动公式 ——
        统计页于是悄悄退回「所有块共用这一条公式」，成功率看着掉几格却
        没有任何提示（12-23 用户截图里 97%/94% 那几格就是这么来的）。
        """
        if log is None:
            log = getattr(self.viewer, "log", None)
        if log is None:
            return None
        try:
            n = int(getattr(log, "n_blocks", 0) or 0)
        except Exception:                   # noqa: BLE001
            n = 0
        ident = (getattr(log, "path", None) or getattr(log, "folder", None)
                 or "")
        return (str(ident), n)

    def _auto_notch_revive(self):
        """状态丢了但表达式框里还留着某块的自动公式 → 按文件频点把表重建回来。

        只有表达式框原文**逐字等于**某块按文件记录的频点生成的自动公式时才
        重建；用户手改过的公式一个字符对不上就照旧按单一公式算，不会被硬拽
        回按块口径。
        """
        log = getattr(self.viewer, "log", None)
        key = self._auto_notch_log_key(log)
        if log is None or key is None or not key[1]:
            return None
        try:
            txt = self.expr_text.get("1.0", "end-1c").strip()
        except tk.TclError:
            return None
        if "notch(" not in txt or "baseline(" not in txt:
            return None
        if getattr(self, "_auto_notch_revive_miss", None) == (key, txt):
            return None                    # 刚试过，不对就别每次绘图都重试
        rec = _recorded_notch_freqs(log)
        if not rec:
            self._auto_notch_revive_miss = (key, txt)
            return None
        try:
            ch, _ops = filter_chain(txt)
        except Exception:                   # noqa: BLE001
            ch = ""
        if not ch:
            self._auto_notch_revive_miss = (key, txt)
            return None
        bw, win = self._auto_notch_params()
        expr_cache = {}
        exprs = {}
        freqs = {}
        hit = False
        for i in range(int(getattr(log, "n_blocks", 0) or 0)):
            fqs = rec.get(i) or []
            k = tuple(fqs)
            e = expr_cache.get(k)
            if e is None:
                e = _auto_notch_expr(ch, fqs, bw=bw, win=win)
                expr_cache[k] = e
            exprs[i] = e
            if fqs:
                freqs[i] = list(fqs)
            if e == txt:
                hit = True
        if not hit:
            self._auto_notch_revive_miss = (key, txt)
            return None
        self._auto_notch = {"ch": ch, "bw": bw, "win": win,
                            "k": AUTO_NOTCH_K, "src": "file",
                            "freqs": freqs, "exprs": exprs,
                            "log_id": id(log), "log_key": key}
        self._auto_notch_revive_miss = None
        return self._auto_notch

    def get_auto_notch(self):
        """当前生效的「自动频点陷波」状态（统计页同步口径用）。"""
        st = getattr(self, "_auto_notch", None)
        key = self._auto_notch_log_key()
        if st and key is not None and st.get("log_key") == key:
            return st
        if st and st.get("log_key") is None \
                and st.get("log_id") == id(getattr(self.viewer, "log", None)):
            return st                        # 老状态（没存 log_key）按 id 兜底
        self._auto_notch = None              # 真的换文件了
        return self._auto_notch_revive()

    def _auto_notch_sync(self):
        """切到别的测点/轮次时把表达式框换成那一块用的公式；手改则退出自适应。

        浏览不同测点或轮次只是换公式文本，统计口径（by_block / by_point）
        没变，`_calc_to_stat` 看指纹相同不会重算；用户在框里改了任意
        字符（或撤销、换文件）就退出自适应，统计回到单一公式口径。
        """
        st = self._auto_notch
        if not st:
            st = self._auto_notch_revive()
            if not st:
                return
        key = self._auto_notch_log_key()
        if key is not None and st.get("log_key") not in (None, key):
            self._auto_notch = None
            return
        exprs = st.get("exprs") or {}
        if st.get("src") == "file":
            idx = getattr(self.viewer, "cur_idx", None)
            target = exprs.get(idx)
        else:
            try:
                blk = self.viewer.current_block_meta() or {}
            except Exception:               # noqa: BLE001
                blk = {}
            target = exprs.get(blk.get("point"))
        if not target:
            return
        try:
            txt = self.expr_text.get("1.0", "end-1c").strip()
        except tk.TclError:
            return
        if txt == target:
            return
        if txt in set(exprs.values()):
            self._set_expr_text([target])   # 还是自动公式，只是别的块/测点
            return
        self._auto_notch = None             # 用户改过表达式 → 退出

    def _auto_notch_click(self):
        """「自动频点陷波」：优先用文件记录的 notch_freq_hz，缺字段才扫频谱。"""
        log = getattr(self.viewer, "log", None)
        env, _title = self._get_env()
        if env is None or log is None or not getattr(log, "n_blocks", 0):
            self.status_var.set("没有可用数据，请先在主窗口打开文件")
            return
        # 扫描通道：优先用当前表达式里引用的轴（公式是 az 就扫 az），
        # 表达式里没认出来再跟主峰栏当前通道
        ch = ""
        try:
            used = self._expr_channel_vars()
        except Exception:                   # noqa: BLE001
            used = set()
        if used:
            cands = [c for c in self.viewer.calc_vars() if c in used]
            ch = cands[0] if cands else sorted(used)[0]
        if not ch:
            ch = self._peak_channel(env) or "az"
        bw, win = self._auto_notch_params()

        # ---- 1. 文件里每块都记着固件扫出的 3 个频点（notch_freq_hz）----
        rec = _recorded_notch_freqs(log)
        if rec:
            expr_cache = {}
            exprs = {}
            freqs = {}
            for i in range(int(log.n_blocks)):
                fqs = rec.get(i) or []
                key = tuple(fqs)
                e = expr_cache.get(key)
                if e is None:
                    e = _auto_notch_expr(ch, fqs, bw=bw, win=win)
                    expr_cache[key] = e
                exprs[i] = e
                if fqs:
                    freqs[i] = list(fqs)
            cur_idx = int(getattr(self.viewer, "cur_idx", 0) or 0)
            cur = exprs.get(cur_idx) or next(iter(exprs.values()))
            try:
                blk = self.viewer.current_block_meta() or {}
            except Exception:               # noqa: BLE001
                blk = {}
            pt = blk.get("point")
            gx, gy = blk.get("x"), blk.get("y")
            where = ("(%.0f,%.0f)" % (gx, gy)) \
                if (gx is not None and gy is not None) else ""
            run = blk.get("run")
            run_txt = f" 第 {run} 轮" if run else ""
            self._auto_notch = {
                "ch": ch, "bw": bw, "win": win, "k": AUTO_NOTCH_K,
                "src": "file", "freqs": freqs, "exprs": exprs,
                "log_id": id(log), "log_key": self._auto_notch_log_key(log),
            }
            self._snapshot()
            self._set_expr_text([cur])
            self.plot()
            npt = len(getattr(log, "points", None) or []) or len(
                {log.block_meta(i).get("point")
                 for i in range(int(log.n_blocks))})
            fqs = " / ".join("%.2f" % v for v in (freqs.get(cur_idx) or []))
            fqs = (fqs + " Hz") if fqs else "该块没记录频点"
            self.status_var.set(
                f"自动频点陷波（文件记录）：{npt} 个测点 / {len(exprs)} 块，"
                f"共 {len(expr_cache)} 组频点（{ch}，固定带宽 {bw:g} Hz / "
                f"±{bw / 2:g} Hz，基线 {win} 点）；"
                f"当前块 测点 {pt}{where}{run_txt}：{fqs}；"
                "统计页已按各块记录的频点同步")
            return

        # ---- 2. 旧日志没有 notch_freq_hz：退回按测点扫幅值谱 ----
        try:
            self.configure(cursor="watch")
            self.update_idletasks()
        except tk.TclError:
            pass
        try:
            res = _scan_auto_notch(log, ch, k=AUTO_NOTCH_K)
        except Exception as e:              # noqa: BLE001
            messagebox.showerror("自动频点陷波", f"扫描频点失败：\n{e}",
                                 parent=self)
            res = None
        try:
            self.configure(cursor="")
        except tk.TclError:
            pass
        if res is None:
            return
        if not res:
            self.status_var.set("没扫到可用的测点数据，自动频点陷波未生效")
            return
        exprs = {pt: _auto_notch_expr(ch, d["freqs"], bw=bw, win=win)
                 for pt, d in res.items()}
        try:
            blk = self.viewer.current_block_meta() or {}
        except Exception:                   # noqa: BLE001
            blk = {}
        pt = blk.get("point")
        cur = exprs.get(pt) or next(iter(exprs.values()))
        self._auto_notch = {
            "ch": ch, "bw": bw, "win": win, "k": AUTO_NOTCH_K,
            "src": "scan",
            "freqs": {p: list(d["freqs"]) for p, d in res.items()},
            "exprs": exprs,
            "xy": {p: (d.get("x"), d.get("y")) for p, d in res.items()},
            "log_id": id(log), "log_key": self._auto_notch_log_key(log),
        }
        self._snapshot()
        self._set_expr_text([cur])
        self.plot()
        info = res.get(pt) or {}
        gx, gy = info.get("x"), info.get("y")
        where = ("(%.0f,%.0f)" % (gx, gy)) \
            if (gx is not None and gy is not None) else ""
        fqs = " / ".join("%.2f" % v for v in (info.get("freqs") or []))
        fqs = (fqs + " Hz") if fqs else "未找到明显峰"
        self.status_var.set(
            f"自动频点陷波（无 notch_freq_hz，按频谱扫描）：{len(res)} 个测点 "
            f"× 最多 {AUTO_NOTCH_K} 个频点"
            f"（{ch}，固定带宽 {bw:g} Hz / ±{bw / 2:g} Hz，基线 {win} 点）；"
            f"当前测点 {pt}{where}：{fqs}；"
            "统计页已按各测点自己的公式同步")

    def _peak_channels(self, env=None):
        """主峰栏能选的通道：本文件实有的 IMU 轴；没有就单通道 raw。"""
        out = []
        for c in self.viewer.calc_vars():
            if env is None or c in env:
                out.append(c)
        return out

    def _peak_channel(self, env=None):
        """当前该看哪个通道：下拉选的优先，否则取表达式里出现的第一个轴。"""
        chans = self._peak_channels(env)
        if not chans:
            return ""
        try:
            cur = self.peak_ch_var.get()
        except (AttributeError, tk.TclError):
            cur = ""
        if cur in chans:
            return cur
        try:
            expr = self.expr_text.get("1.0", "end-1c")
        except (AttributeError, tk.TclError):
            expr = ""
        for c in chans:
            if re.search(r"\b%s\b" % re.escape(c), expr):
                return c
        return chans[0]

    def _peak_slice(self, env, ch):
        """取这个通道的样本 + 一句范围说明。

        选区已经在 `_get_env` 里切好了，这里只负责把「切了多长」写出来，
        免得勾了「只算选中时段」却看不出到底用了哪一段。
        """
        x = np.asarray(env.get(ch), dtype=float)
        sv = getattr(self, "sel_only_var", None)
        if sv is not None and sv.get():
            sel = getattr(self.viewer, "sel_time", None)
            if sel is not None and x.size:
                return x, f"选中 {(sel[1] - sel[0]) * 1000:.1f} ms / {x.size} 点"
        return x, ""

    def _refresh_peaks(self, env=None):
        """刷新右侧「主峰」栏：只算当前通道，列它最强的 5 个峰。

        和以前不一样：不再把所有通道混在一张表里（一路占三行，五路就把
        3 行的框撑爆了），也不再抄频谱页的结果 —— 这一栏要跟着
        「当前通道 + 波形页选区」走，现算才准。
        """
        if env is None:
            env, _t = self._get_env()
        if env is None:
            return
        chans = self._peak_channels(env)
        if not chans:
            self._peaks = []
            self._fill_peak_tree([])
            return
        try:
            self.peak_ch_combo.configure(values=chans)
        except tk.TclError:
            pass
        ch = self._peak_channel(env)
        try:
            self.peak_ch_var.set(ch)
        except tk.TclError:
            pass

        x, note = self._peak_slice(env, ch)
        fs = self._resolve_fs(env.get("t"))
        items = []
        if fs and x.size >= 16:
            f, amp = _amplitude_spectrum(x, fs, "汉宁", "mean")
            dfm = float(f[1] - f[0]) if f.size > 1 else 1.0
            pw = amp ** 2
            for j in _find_peaks(f, amp, k=PEAK_COUNT, df=dfm):
                items.append((ch, float(f[j]), _peak_share(f, pw, j, dfm), dfm))

        # 挨得很近的几个峰（块边界 / 窗泄漏造成的）合并成一个，
        # 只留能量最大的那个，否则同一个峰能在表里占两三行
        merged = []
        for lab, fq, sh, dfm in sorted(items, key=lambda it: it[2],
                                       reverse=True):
            tol = max(2.0, 3.0 * dfm)
            if any(abs(fq - f2) <= tol for _l, f2, _s, _d in merged):
                continue
            merged.append((lab, fq, sh, dfm))
        self._peaks = merged[:PEAK_COUNT]
        self._fill_peak_tree(self._peaks)

        # 标题下面那行小字：范围 + 分辨率
        bits = [ch]
        bits.append(note if note else f"整块 {x.size} 点")
        if fs:
            bits.append(f"fs {fs:.0f} Hz")
            if self._peaks:
                bits.append(f"df {self._peaks[0][3]:.2f} Hz")
        else:
            bits.append("没有时间列 → 手动填 fs")
        try:
            self.peak_scope_lbl.configure(text="　".join(bits))
        except tk.TclError:
            pass
        self._pk_tip.text = (
            "点一行把它的频率填进「频率」框（陷波会自动带带宽）；\n"
            "要一次滤好几个峰，点下面的「峰→陷波入链」。\n"
            "能量 % = 该峰附近占总能量的比例。\n"
            "想让频率分辨率更细：去波形页框更长的一段，"
            "或在频谱页选「本测点全部」。")

    def _fill_peak_tree(self, items):
        """把峰填进右侧表格；没有峰时给一行提示，别留一张空表。"""
        try:
            for iid in self.pk_tree.get_children():
                self.pk_tree.delete(iid)
        except tk.TclError:
            return
        if not items:
            self.pk_tree.insert("", "end", values=("", "（没找到明显主峰）", ""),
                                tags=("odd",))
            self._peaks_txt = []
            return
        txt = []
        for i, (_lab, fq, sh, _df) in enumerate(items, 1):
            tags = ("odd",) if i % 2 == 0 else ()
            self.pk_tree.insert("", "end", iid=str(i - 1),
                                values=(i, f"{fq:.2f}", f"{sh:.1f}"),
                                tags=tags)
            txt.append((fq, sh))
        self._peaks_txt = txt

    def _peak_sel_index(self):
        """表格里选中的是第几个峰；没选中返回 -1。"""
        try:
            sel = self.pk_tree.selection()
        except tk.TclError:
            return -1
        if not sel:
            return -1
        try:
            return int(sel[0])
        except (TypeError, ValueError):
            return -1

    def _on_peak_pick(self, _event=None):
        i = self._peak_sel_index()
        if not (0 <= i < len(self._peaks)):
            return
        lab, fq, sh, dfm = self._peaks[i]
        # 默认陷多宽：±3 个频率分辨率，但不窄于 ±3 Hz（噪声常常是一小片而不是
        # 一根线，挖太窄会剩一截），也不超过峰频率的 10%（低频峰别越界）
        half = min(max(3.0, 3.0 * dfm), max(1.5, 0.1 * fq))
        if self.filt_kind_var.get() in ("低通", "高通"):
            self.freq_var.set(_num(fq))
        else:
            self.freq_var.set(f"{_num(fq - half)},{_num(fq + half)}")
        self.status_var.set(
            f"已填入 {lab} 的主峰 {fq:.2f} Hz（能量占比 {sh:.1f}%）；"
            f"当前类型「{self.filt_kind_var.get()}」，确认后点「应用滤波」。"
            f"想多个峰一起滤，改点「峰→陷波入链」")

    def _peak_to_notch(self):
        """把峰表里选中的主峰直接作为「陷波」加进滤波链。

        几个峰挨个点一遍这个按钮，最后「应用滤波」一次成型，
        不用手工往频率框里抄频率。
        """
        i = self._peak_sel_index()
        if not (0 <= i < len(self._peaks)):
            self.status_var.set("先在右边「主峰」栏里选中一行")
            return
        lab, fq, sh, dfm = self._peaks[i]
        # 带宽同「点峰表填入」的规则：±3 个频率分辨率，窄不过 ±3 Hz（噪声常常
        # 是一小片而不是一根线），宽不过峰频率的 10%
        half = min(max(3.0, 3.0 * dfm), max(1.5, 0.1 * fq))
        chans = [c for c, v in self._filt_chans.items() if v.get()]
        if not chans:
            self.status_var.set("请先勾选要滤波的通道（决定这几路陷波加在哪些轴上）")
            return
        half = min(max(3.0, 3.0 * dfm), max(1.5, 0.1 * fq))
        lo, hi = fq - half, fq + half
        if lo <= 0:                       # 极低频的峰：f0-pad 不能翻到负值
            lo, hi = 1e-9, min(2.0 * half, 0.45 * fq * 2)
        added = self._chain_append("陷波", [(lo, hi)], 4, chans)
        self.status_var.set(
            (f"已把 {lab} 的 {fq:.2f} Hz（能量占比 {sh:.1f}%）作为陷波加入链，"
             if added else
             f"{lab} 的 {fq:.2f} Hz 链上已经有了（通道和带宽一样，没重复加）：")
            + f"带宽 ±{half:.2f} Hz；链上现有 {len(self._chain)} 路，"
              f"继续点别的峰，或点「应用滤波」")

    # ---------------- 对消诊断 ----------------

    def cancel_diag(self):
        """看「自动对消」在每块上到底找到了什么线。

        自动模式最怕「悄悄乱减」，所以把判断依据摆出来：每根线的频率、
        峰/谱底比值、幅值，以及**减掉它以后基线 σ 降多少**。
        再扫前 N 块，看这个频率漂不漂 —— 漂得厉害就说明固定频率去减迟早跑偏，
        该用 autocancel 而不是写死 125 / 250。
        """
        old = getattr(self, "_canc_dlg", None)
        if old is not None and old.winfo_exists():
            old.deiconify()
            old.lift()
            old.focus_set()
            return
        env, _t = self._get_env()
        if env is None:
            messagebox.showinfo("提示", "没有可用数据", parent=self)
            return

        dlg = tk.Toplevel(self)
        self._canc_dlg = dlg
        dlg.title("对消诊断：自动找到了哪几根线")
        dlg.transient(self)
        dlg.configure(bg="#f5f5f5")
        dlg.geometry("680x440+150+130")

        F = (UI_FONT, 9)
        top = tk.Frame(dlg, bg="#f5f5f5")
        top.pack(fill=tk.X, padx=12, pady=(10, 2))
        tk.Label(top, text="通道：", bg="#f5f5f5", font=F).pack(side=tk.LEFT)
        chans = self._peak_channels(env) or []
        v_ch = tk.StringVar(value=self._peak_channel(env)
                            or (chans[0] if chans else ""))
        ttk.Combobox(top, textvariable=v_ch, values=chans, width=7,
                     state="readonly").pack(side=tk.LEFT, padx=(2, 10))

        v_nmax = tk.StringVar(value=str(AUTO_MAX))
        tk.Label(top, text="最多", bg="#f5f5f5", font=F).pack(side=tk.LEFT)
        ttk.Entry(top, textvariable=v_nmax, width=3).pack(side=tk.LEFT, padx=2)
        tk.Label(top, text="根　峰/谱底 ≥", bg="#f5f5f5", font=F).pack(side=tk.LEFT)
        v_ratio = tk.StringVar(value=f"{AUTO_MIN_RATIO:g}")
        ttk.Entry(top, textvariable=v_ratio, width=4).pack(side=tk.LEFT, padx=2)

        box = tk.Frame(dlg, bg="#f5f5f5")
        box.pack(fill=tk.BOTH, expand=True, padx=12, pady=(6, 2))
        tv = ttk.Treeview(box, show="headings", height=8,
                          columns=("i", "f", "ratio", "amp", "sig"))
        for c, txt, w, anchor in (
                ("i", "#", 36, "center"), ("f", "频率 Hz", 96, "e"),
                ("ratio", "峰/谱底", 76, "e"), ("amp", "幅值 ADC", 96, "e"),
                ("sig", "减完基线 σ", 110, "e")):
            tv.heading(c, text=txt)
            tv.column(c, width=w, anchor=anchor, stretch=True)
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb = ttk.Scrollbar(box, orient="vertical", command=tv.yview)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.configure(yscrollcommand=sb.set)

        info = tk.Label(dlg, text="", bg="#f5f5f5", foreground="#555555",
                        font=(UI_FONT, 8), anchor="w",
                        justify="left", wraplength=640)
        info.pack(fill=tk.X, padx=12, pady=(4, 2))

        bot = tk.Frame(dlg, bg="#f5f5f5")
        bot.pack(fill=tk.X, padx=12, pady=(2, 10))
        v_scan = tk.StringVar(value="20")
        ttk.Button(bot, text="重算", style="GV.TButton",
                   command=lambda: _fill()).pack(side=tk.LEFT)
        ttk.Button(bot, text="扫前", style="GV.TButton",
                   command=lambda: _scan()).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Entry(bot, textvariable=v_scan, width=4).pack(side=tk.LEFT, padx=2)
        tk.Label(bot, text="块看频率漂移", bg="#f5f5f5", font=F).pack(side=tk.LEFT)
        ttk.Button(bot, text="关闭", style="GV.TButton",
                   command=dlg.destroy).pack(side=tk.RIGHT)

        def _pars():
            try:
                nmax = max(1, int(round(float(v_nmax.get()))))
            except (TypeError, ValueError, tk.TclError):
                nmax = AUTO_MAX
            try:
                ratio = float(v_ratio.get())
            except (TypeError, ValueError, tk.TclError):
                ratio = AUTO_MIN_RATIO
            return nmax, max(1.0, ratio)

        def _fill():
            tv.delete(*tv.get_children())
            env2, _ = self._get_env()
            if env2 is None:
                info.configure(text="没有数据")
                return
            ch = v_ch.get() or self._peak_channel(env2)
            x = env2.get(ch) if ch else None
            fs = self._resolve_fs(env2.get("t"))
            if x is None or not fs:
                info.configure(text="这个通道没有数据，或者估不出采样率")
                return
            x = np.asarray(x, dtype=float)
            win = self._fit_window_for(x.size)
            fidx = np.arange(win[0], win[1]) if win else None
            # 基线 σ：就在拟合段上量（没指定拟合段就量开头 75%）
            base_sel = fidx if fidx is not None else \
                np.arange(_guard_points(x.size))
            sd0 = float(np.std(x[base_sel]))
            nmax, ratio = _pars()
            lines = auto_lines(x, fs, n_max=nmax, min_ratio=ratio,
                               fit_idx=fidx)
            y, sd = x, sd0
            for k, (f0, r, a) in enumerate(lines, 1):
                y = cancel_line(y, f0, fs, fit_idx=fidx)
                sd = float(np.std(y[base_sel]))
                tv.insert("", "end", values=(k, f"{f0:.2f}", f"{r:.0f}",
                                             f"{a:.0f}", f"{sd:.1f}"))
            head = (f"{ch}　找到 {len(lines)} 根　fs {fs:.0f} Hz　"
                    f"基线 σ {sd0:.1f} → {sd:.1f}（-{100 * (1 - sd / sd0):.0f}%）"
                    if sd0 > 0 else f"{ch}　基线全平，没什么可减的")
            if win:
                head = (f"{ch}　拟合段 {win[0]}–{win[1]} 点　" + head)
            if not lines:
                head = (f"{ch}　没有明显高于谱底的线（判据 ≥ {ratio:g}）——"
                        f"这根轴不用对消，硬减只会伤信号")
            info.configure(text=head)

        def _scan():
            nmax, ratio = _pars()
            try:
                trim = int(self.trim_var.get())
            except (tk.TclError, ValueError):
                trim = 0
            try:
                keep = int(getattr(self, "cut_var", None).get())
            except (tk.TclError, ValueError, AttributeError):
                keep = 0
            log = getattr(self.winfo_toplevel(), "log", None)
            if log is None:
                info.configure(text="没有打开文件")
                return
            try:
                n = max(1, min(int(round(float(v_scan.get()))), log.n_blocks))
            except (TypeError, ValueError, tk.TclError):
                n = 20
            ch = v_ch.get()
            info.configure(text=f"扫描前 {n} 块…")
            dlg.update_idletasks()
            freq, hit = [], 0
            for i in range(n):
                try:
                    strain, imu = log.load_block(i)
                except Exception:            # noqa: BLE001
                    continue
                if ch == "raw" and len(strain):
                    sig = np.asarray(strain[:, 2], dtype=float)
                    tcol = np.asarray(strain[:, 1], dtype=float)
                elif len(imu) and ch in IMU_CHANNELS:
                    sig = np.asarray(imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)],
                                     dtype=float)
                    tcol = np.asarray(imu[:, 1], dtype=float)
                else:
                    continue
                fs2 = _estimate_fs(tcol)
                fidx = None
                if not self._metric_win_on():
                    w = _fit_window(int(np.asarray(sig).size), trim, keep)
                    if w is not None:
                        fidx = np.arange(w[0], w[1])
                for f0, _r, _a in auto_lines(sig, fs2, n_max=nmax,
                                             min_ratio=ratio, fit_idx=fidx):
                    freq.append(f0)
                    hit += 1
            if not freq:
                info.configure(text=f"扫了 {n} 块，一根线都没找到 —— "
                                    f"这批数据可能本来就没有窄带干扰")
                return
            # 同一根线在不同块上会估成 249.4 / 250.0，直接按整数分组会劈成
            # 「249 Hz ×6 / 250 Hz ×13」两簇，看着像两根线。按频率聚类。
            clusters = []
            for f0 in sorted(freq):
                if clusters and f0 - clusters[-1][-1] <= SCAN_MERGE_HZ:
                    clusters[-1].append(f0)
                else:
                    clusters.append([f0])
            clusters.sort(key=len, reverse=True)
            parts = []
            for v in clusters[:6]:
                c = sum(v) / len(v)
                if len(v) == 1:
                    parts.append(f"{c:.0f} Hz ×1")
                elif max(v) - min(v) < 0.15:
                    parts.append(f"{c:.0f} Hz ×{len(v)}")
                else:
                    parts.append(f"{c:.0f} Hz ×{len(v)}"
                                 f"（{min(v):.1f}–{max(v):.1f}）")
            info.configure(text=f"扫 {n} 块，共找到 {hit} 根："
                                + "　".join(parts)
                                + "　（×N = 出现在几块里，括号是估到的频率范围）")

        _fill()
        dlg.after(120, dlg.lift)

    def export_csv(self):
        env, title = self._get_env()
        if env is None:
            messagebox.showinfo("提示", "没有可用数据", parent=self)
            return
        exprs = [ln.strip() for ln in self.expr_text.get("1.0", tk.END).splitlines()
                 if ln.strip()]
        if not exprs:
            messagebox.showinfo("提示", "请先输入表达式", parent=self)
            return

        cols, names = [], []
        for expr in exprs:
            try:
                with np.errstate(all="ignore"):
                    arr = np.atleast_1d(
                        np.asarray(eval_expr(expr, env), dtype=float))
            except Exception:           # noqa: BLE001
                continue
            if arr.size == 1:
                arr = np.full(len(env["idx"]), float(arr[0]))
            if arr.size != len(env["idx"]):
                continue
            cols.append(arr)
            names.append(expr)

        if not cols:
            messagebox.showerror("错误", "没有可导出的有效表达式结果",
                                 parent=self)
            return

        path = filedialog.asksaveasfilename(
            parent=self, title="导出计算结果", defaultextension=".csv",
            initialfile="IMU计算结果.csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        data = np.column_stack([env["idx"]] + cols)
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow([title])
                w.writerow(["点序号"] + names)
                for row in data:
                    w.writerow([f"{row[0]:.0f}"] + [f"{v:.6g}" for v in row[1:]])
        except OSError as e:
            messagebox.showerror("错误", f"导出失败：\n{e}", parent=self)
            return
        messagebox.showinfo("完成", f"已导出到：\n{path}", parent=self)
