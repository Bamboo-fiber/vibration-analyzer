# -*- coding: utf-8 -*-
"""频谱页：FFT 幅值谱 / dB / Welch / 时频图与主峰表。

拆分自原单文件主程序，逻辑未改动。
"""

import csv
import math
import warnings
import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import BAR_BG, IMU_CHANNELS, IMU_COL0, IMU_TITLES, UI_FONT
from analyzer.dsp.spectrum import (
    _amplitude_spectrum, _estimate_fs, _find_peaks, _peak_share,
    _segment_bands, _stft, _welch_psd,
)
from analyzer.ui.kit import ToolTip, flowify, sync_canvas_size

__all__ = ["SpectrumPanel"]


class SpectrumPanel(tk.Frame):
    """频谱分析：FFT 幅值谱 / 幅值谱 dB / Welch 功率谱 / 时频图。

    针对 IMU 原始整数数据设计，四种方法各有各的用处：

      - **FFT 幅值谱**：纵轴就是原始值，某个频率上有多大的干扰一眼看得出，
        适合确认 50/100 Hz 工频、电机转频这类单频干扰的幅值。
      - **FFT 幅值谱 dB**：动态范围大，既能看清大尖峰也能看清很低的噪声底。
      - **Welch 功率谱**：分段加窗平均，噪声本底平滑，适合判断"噪声能量
        主要堆在哪个频段"，也就是判断这是宽带白噪声还是低频漂移。
      - **时频图**：横轴时间、纵轴频率，看某个干扰是全程都在，还是只在
        撞击/动作那一下才冒出来。

    下方还有一条**能量累计曲线**：直接读出「多少比例的能量集中在多少 Hz 以下」，
    量化"低频为主"还是"高频为主"。

    采样率从数据时间列自动估算（probe 的 imu_time 精度够用），也能手填。
    """

    METHODS = [
        ("amp", "FFT 幅值谱"),
        ("ampdb", "FFT 幅值谱 dB"),
        ("psd", "功率谱 Welch (dB/Hz)"),
        ("spec", "时频图 STFT (dB)"),
    ]
    DETRENDS = [("mean", "去均值"), ("linear", "去线性趋势"),
                ("none", "不去趋势")]
    WINDOWS = ["汉宁", "汉明", "布莱克曼", "平顶", "矩形"]
    SEGS = ["自动", "128", "256", "512", "1024", "2048", "4096"]
    # 主峰小点配色：跟各通道曲线颜色错开，且每个峰各自一色，方便一眼对应
    PEAK_COLORS = ["#ff8f00", "#1565c0", "#2e7d32", "#7b1fa2"]

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._chans = []            # [(key, 显示名, BooleanVar)]
        self._chan_sig = None       # 当前通道集合签名，变了才重建勾选框
        self._res = {}              # 最近一次结果，导出用
        self._method = "amp"
        self._sel_note = ""         # 选中时段的说明（信息栏里显示）
        self._sel_segs = {}         # 通道名 -> 选中段的点（只用于标频段，不替换整段）
        self._sel_bands = {}        # 通道名 -> _segment_bands 的结果
        self._fs_auto = 0.0         # 上次自动估出来的 fs（用来判断是否被手改）
        self._t_src = None          # 时间列来源：imu / strain，换了要重估 fs
        self._fs_src = None         # 上一次算 fs 用的来源
        self._peak_marks = []       # 主峰点 [(ax, f, y, 悬停文字, 短标签, 颜色)]
        self._peak_annots = []      # 已经摆好的主峰文字标注（不遮挡才画）
        self._relayout_job = None   # 画布尺寸变化后的重排句柄
        self._hover_tip = None      # 悬停浮窗（懒创建，复用）
        self._hover_label = None
        self._hover_txt = None      # 当前浮窗正在显示的峰文字
        # 建面板时主窗口已经有框选了，就默认打开「标出选中段频段」
        self.sel_only_var = tk.BooleanVar(
            value=bool(getattr(viewer, "sel_time", None)))

        self._build_toolbar()
        self._build_body()
        self.rebuild_channels(force=True)
        self.after(80, self.plot)

    # ---------------- 界面 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---- 第 1 行：数据范围 / 方法 / 通道 ----
        row = tk.Frame(bar, background=BAR_BG)
        row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        ttk.Label(row, text="数据：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.scope_var = tk.StringVar(value="当前块")
        self.scope_combo = ttk.Combobox(
            row, textvariable=self.scope_var, width=11, state="readonly",
            values=["当前块", "本测点全部"])
        self.scope_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.scope_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.scope_combo,
                "当前块：只算波形页正在显示的这一块。\n"
                "本测点全部：把这个测点下所有采样块首尾接起来一起算，\n"
                "样本更长、频率分辨率更细；块与块之间可能有台阶。")

        ttk.Separator(row, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        ttk.Label(row, text="方法：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.method_var = tk.StringVar(value=self.METHODS[0][1])
        self.method_combo = ttk.Combobox(
            row, textvariable=self.method_var, width=20, state="readonly",
            values=[v for _, v in self.METHODS])
        self.method_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.method_combo.bind("<<ComboboxSelected>>",
                               lambda e: self._on_method_change())
        ToolTip(self.method_combo,
                "FFT 幅值谱      ：纵轴=原始值，看单频干扰有多强\n"
                "FFT 幅值谱 dB   ：动态范围大，噪声底和大尖峰同屏\n"
                "功率谱 Welch    ：分段平均，噪声能量密度最可靠\n"
                "时频图 STFT     ：横轴时间，看干扰是否持续")

        ttk.Separator(row, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        ttk.Label(row, text="通道：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self._chan_box = tk.Frame(row, background=BAR_BG)
        self._chan_box.pack(side=tk.LEFT)
        flowify(row)

        # ---- 第 2 行：参数 ----
        row2 = tk.Frame(bar, background=BAR_BG)
        row2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 2))

        ttk.Label(row2, text="采样率：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.fs_var = tk.StringVar(value="1000")
        self.fs_entry = ttk.Entry(row2, textvariable=self.fs_var, width=9)
        self.fs_entry.pack(side=tk.LEFT)
        self.fs_entry.bind("<Return>", lambda e: self.plot())
        ttk.Label(row2, text="Hz", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT, padx=(2, 2))
        b_auto = ttk.Button(row2, text="自动", width=5, style="Quick.TButton",
                            command=self._on_auto_fs)
        b_auto.pack(side=tk.LEFT, padx=(0, 4))
        ToolTip(b_auto, "按数据的时间列重新估算采样率（打开新文件时也会自动算）。")

        ttk.Separator(row2, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        ttk.Label(row2, text="去趋势：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.detrend_var = tk.StringVar(value=self.DETRENDS[0][1])
        self.detrend_combo = ttk.Combobox(
            row2, textvariable=self.detrend_var, width=11, state="readonly",
            values=[v for _, v in self.DETRENDS])
        self.detrend_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.detrend_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.detrend_combo,
                "去均值：减掉常数，只影响 0 Hz 那一根。\n"
                "去线性趋势：连缓慢漂移一起去掉，看噪声时推荐用这个，\n"
                "            否则几十 Hz 以下会被漂移的能量淹没。\n"
                "不去趋势：原始数据直接变换。")

        ttk.Label(row2, text="窗：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.win_var = tk.StringVar(value="汉宁")
        self.win_combo = ttk.Combobox(row2, textvariable=self.win_var,
                                      width=7, state="readonly",
                                      values=self.WINDOWS)
        self.win_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.win_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.win_combo,
                "汉宁/汉明：通用，泄漏小。\n"
                "平顶：幅值最准，适合量 50Hz 工频这种单频干扰的大小。\n"
                "矩形：不外加窗，频率分辨率最高，但泄漏大。")

        ttk.Label(row2, text="段长：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.seg_var = tk.StringVar(value="自动")
        self.seg_combo = ttk.Combobox(row2, textvariable=self.seg_var,
                                      width=7, state="readonly",
                                      values=self.SEGS)
        self.seg_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.seg_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.seg_combo,
                "只对「功率谱 Welch」和「时频图」有效。\n"
                "段越长 → 频率分辨率越细，但平均次数少、噪声底不平。\n"
                "自动：取不超过数据一半的最大 2 的幂。")

        flowify(row2)

        # ---- 第 3 行：标注 / 动作 ----
        row3 = tk.Frame(bar, background=BAR_BG)
        row3.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 2))

        ttk.Label(row3, text="标注：", background=BAR_BG,
                  font=(UI_FONT, 9)).pack(side=tk.LEFT)
        self.mark_var = tk.StringVar(value="")
        self.mark_combo = ttk.Combobox(row3, textvariable=self.mark_var,
                                       width=8, state="readonly")
        self.mark_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.mark_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.mark_combo,
                "只给这个通道在图上标主峰、右侧列出峰表。\n"
                "六条线全标会糊成一团，所以一次只看一路。")

        ttk.Separator(row3, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        cb_sel = ttk.Checkbutton(row3, text="标出选中段频段",
                                 variable=self.sel_only_var,
                                 command=self.plot)
        cb_sel.pack(side=tk.LEFT, padx=(0, 10))
        ToolTip(cb_sel,
                "频谱仍按整段数据算（N、df 都不变）。\n"
                "勾上后，把波形页框选那段时间的点单独做一份谱（补零对齐到同一\n"
                "频率网格），在图上用半透明色带标出其中有明显能量的频段，\n"
                "右侧信息栏列出每段的频率范围和能量占比。\n"
                "去波形页按住左键横向拖动即可框选（松开生效，只点一下取消）；\n"
                "没框选时这一项不起作用。")

        self.logx_var = tk.BooleanVar(value=False)
        cbx = ttk.Checkbutton(row3, text="对数频率轴", variable=self.logx_var,
                              command=self.plot)
        cbx.pack(side=tk.LEFT, padx=(0, 10))
        ToolTip(cbx, "横轴改对数刻度：低频段挤在一起的问题能拉开，"
                     "看低频噪声分布时更直观。")

        ttk.Button(row3, text="绘图", width=8, style="GV.TButton",
                   command=self.plot).pack(side=tk.LEFT, padx=2)
        b_exp = ttk.Button(row3, text="导出频谱 CSV", width=13,
                           style="GV.TButton", command=self.export_csv)
        b_exp.pack(side=tk.LEFT, padx=2)
        ToolTip(b_exp, "把当前显示的频率轴和各通道谱值导出成 CSV。")

        # 状态条贴右边，不占一整行高度
        self.status_var = tk.StringVar(value="")
        tk.Label(row3, textvariable=self.status_var, anchor="e",
                 background=BAR_BG, foreground="#333",
                 font=(UI_FONT, 9), padx=8).pack(
            side=tk.RIGHT, fill=tk.Y, padx=(0, 4))
        flowify(row3)

    def _build_body(self):
        area = tk.Frame(self, bg="#ffffff")
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        # 右侧信息栏（峰表 + 统计），固定宽度，不跟图抢地方。
        # 42 → 34 字符：这块窄一点，频谱图就能宽出约 60 px（峰表内容仍够排）。
        self.info_text = tk.Text(
            area, width=34, font=("Consolas", 9), relief="flat",
            bg="#fafafa", highlightthickness=1,
            highlightbackground="#cccccc", state="disabled", wrap="none")
        sb = ttk.Scrollbar(area, orient="vertical",
                           command=self.info_text.yview)
        self.info_text.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.info_text.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 2))

        left = tk.Frame(area, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        tb_frame = tk.Frame(left)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.fig = _mpl.Figure(figsize=(9.5, 5.4), dpi=100)
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        _mpl.NavigationToolbar2Tk(self.canvas, tb_frame)

        cv = self.canvas.get_tk_widget()
        cv.bind("<Configure>", self._on_canvas_resize, add="+")
        cv.bind("<Map>", lambda e: self.after(80, self._sync_canvas), add="+")
        cv.bind("<Motion>", self._on_canvas_motion, add="+")
        cv.bind("<Leave>", lambda e: self._hide_hover(), add="+")
        self.after(150, self._sync_canvas)

    def _on_canvas_resize(self, event):
        if event.width < 120 or event.height < 80:
            return
        self._adjust_layout()
        self._schedule_peak_relayout()
        try:
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass

    def _adjust_layout(self, height=None):
        if height is None:
            try:
                height = self.canvas.get_tk_widget().winfo_height()
            except tk.TclError:
                height = 420
        short = height < 330
        if self._method == "spec":
            self.fig.subplots_adjust(left=0.085, right=0.99,
                                     top=0.93 if not short else 0.90,
                                     bottom=0.15 if not short else 0.20)
        else:
            self.fig.subplots_adjust(
                left=0.085, right=0.99,
                top=0.94 if not short else 0.92,
                bottom=0.10 if not short else 0.16,
                hspace=0.45 if not short else 0.62)

    def _sync_canvas(self):
        sync_canvas_size(self.canvas)
        self._adjust_layout()
        self._schedule_peak_relayout(60)

    # ---------------- 通道勾选框 ----------------

    def _signature(self):
        v = self.viewer
        return tuple(v._avail_imu) + (("__single__",) if v._has_strain else ())

    def rebuild_channels(self, force=False):
        """按本文件实际有的通道重建勾选框（通道集合变了才重建）。"""
        sig = self._signature()
        if not force and sig == self._chan_sig:
            return
        self._chan_sig = sig

        old = {k: var.get() for k, _lab, var in self._chans}
        for w in self._chan_box.winfo_children():
            w.destroy()
        self._chans = []

        items = [(c, IMU_TITLES[c]) for c in self.viewer._avail_imu]
        if self.viewer._has_strain:
            items.append(("__single__", self.viewer._strain_name()))

        # 默认勾选规则：
        #   - 六轴按用户上次的选择沿用（只看某一轴时切文件不用重勾）；
        #   - 单通道（应变片）点数少、采样点和 IMU 不同，混图会误导，
        #     所以有六轴时默认不勾；整个文件只有它时默认勾上，
        #     并且不看上次的选择（上次关掉没意义）。
        has_imu = bool(self.viewer._avail_imu)
        for i, (key, label) in enumerate(items):
            short = label.split()[-1] if " " in label else label
            if key == "__single__":
                default = not has_imu
            else:
                default = old.get(key, True)
            var = tk.BooleanVar(value=default)
            cb = ttk.Checkbutton(self._chan_box, text=short, variable=var,
                                 command=self.plot)
            cb.grid(row=0, column=i, padx=(0, 7))
            ToolTip(cb, label)
            self._chans.append((key, label, var))

        labels = [lab for _, lab, _ in self._chans]
        self.mark_combo.configure(values=labels)
        if labels and self.mark_var.get() not in labels:
            self.mark_var.set(labels[0])
        self._on_auto_fs(silent=True)

    # ---------------- 取数 ----------------

    def _collect(self):
        """返回 (信号字典 名称->数组, 时间列, 数据范围)。

        频谱主体**始终按整段数据算**（当前块 = 这块的全部点；本测点全部 =
        整测点），框选不改变 N 和 df。框选的时段另存在 self._sel_segs 里，
        只用来标出「选中段有能量的频段」（用各自的时间列切，应变片和 IMU
        点数不同也能对上同一段）。
        """
        v = self.viewer
        self._sel_segs = {}
        self._sel_note = ""
        if v.log is None:
            return {}, None, ""
        scope = self.scope_var.get()
        try:
            if scope == "本测点全部":
                strain, imu, _s = v.log.load_point_all(v.cur_point)
            else:
                strain, imu = v.log.load_block(v.cur_idx)
        except Exception:   # noqa: BLE001
            return {}, None, scope

        sel = None
        if self.sel_only_var.get():
            cand = getattr(v, "sel_time", None)
            if cand is None:
                self._sel_note = "还没框选时段：去「波形」页按住左键拖一段"
            else:
                sel = cand

        # 采样率按**实际画出去的那一路**的时间列估：只看应变片时用应变片的
        # （probe 格式里应变片和 IMU 采样率不一样，混用会算错 df）
        want_imu = any(k != "__single__" and v.get()
                       for k, _l, v in self._chans)
        t = None
        if len(imu) and (want_imu or not len(strain)):
            t = np.asarray(imu[:, 1], dtype=float)
        elif len(strain):
            t = np.asarray(strain[:, 1], dtype=float)
        self._t_src = ("strain" if (not want_imu and len(strain)) else
                       ("imu" if len(imu) else None))

        sigs = {}
        n_before = n_after = 0
        for key, label, var in self._chans:
            if not var.get():
                continue
            if key == "__single__":
                if not len(strain):
                    continue
                arr = np.asarray(strain[:, 2], dtype=float)
                tt = np.asarray(strain[:, 1], dtype=float)
            else:
                if not len(imu):
                    continue
                arr = np.asarray(
                    imu[:, IMU_COL0 + IMU_CHANNELS.index(key)], dtype=float)
                tt = np.asarray(imu[:, 1], dtype=float)
            if arr.size and np.isfinite(arr).any():
                sigs[label] = arr
                if sel is not None and len(tt) == len(arr) and len(tt) >= 8:
                    mseg = (tt >= sel[0] - 1e-9) & (tt <= sel[1] + 1e-9)
                    if mseg.sum() >= 8:
                        self._sel_segs[label] = (arr[mseg], len(arr))
                        if not n_after:
                            n_before, n_after = len(arr), int(mseg.sum())
                    elif not n_after:
                        n_before, n_after = len(arr), int(mseg.sum())

        if sel is not None and n_after and self._sel_segs:
            extra = ("（每个采样块各取一次同样的时段）"
                     if scope == "本测点全部" and n_before > n_after else "")
            self._sel_note = (f"选中段 {sel[0]:.4f}~{sel[1]:.4f} s，"
                              f"取 {n_after} / {n_before} 点；"
                              f"频谱仍按整块 {n_before} 点算{extra}")
        elif sel is not None:
            self._sel_note = ("选中的时段太短（不足 8 点）或不在当前数据内："
                              "去「波形」页重新拖长一点")
        return sigs, t, scope

    def _current_fs(self, t, force=False):
        """当前采样率：用户手填过的值优先，否则按时间列估算。

        force=True 时强制重估（切换了数据来源——比如从「看 IMU」换成
        「只看应变片」，两路采样率不一样，不能沿用上一个）。
        """
        if not force:
            try:
                fs = float(self.fs_var.get())
                if fs > 0 and abs(fs - self._fs_auto) > 1e-9:
                    return fs          # 手填的值，不覆盖
            except (TypeError, ValueError, tk.TclError):
                pass
        fs = _estimate_fs(t)
        if not fs or fs <= 0:
            try:
                fs = float(self.fs_var.get())
            except (TypeError, ValueError, tk.TclError):
                fs = 0.0
        if not fs or fs <= 0:
            fs = 1000.0
        self._fs_auto = fs
        try:
            self.fs_var.set(f"{fs:.2f}")
        except tk.TclError:
            pass
        return fs

    def _on_auto_fs(self, silent=False):
        """按时间列重算采样率。"""
        _sigs, t, _scope = self._collect()
        fs = _estimate_fs(t)
        if fs:
            self.fs_var.set(f"{fs:.2f}")
        elif not silent:
            self.status_var.set("这批数据没有可用的时间列，采样率请手动填")
        if not silent:
            self.plot()

    def _seg_len(self, sigs):
        n = min(len(v) for v in sigs.values())
        txt = self.seg_var.get()
        if txt != "自动":
            try:
                return int(min(int(txt), n))
            except ValueError:
                pass
        target = 64
        while target * 2 <= max(64, n // 2) and target < 2048:
            target *= 2
        return int(min(target, n))

    def _on_method_change(self):
        self._method = dict((v, k) for k, v in self.METHODS)[
            self.method_var.get()]
        self.plot()

    # ---------------- 绘图 ----------------

    def plot(self):
        sigs, t, scope = self._collect()
        if not sigs:
            self._hide_hover()
            self._peak_marks = []
            self._peak_annots = []
            self.fig.clear()
            ax = self.fig.add_subplot(111)
            ax.text(0.5, 0.5, "没有可用数据，请先在主窗口打开文件、并勾选至少一个通道",
                    ha="center", va="center", fontsize=11, color="#999999",
                    transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.canvas.draw()
            self._set_info(["无数据"])
            self.status_var.set(
                ("无数据：" + self._sel_note) if self._sel_note else "无数据")
            return

        fs = self._current_fs(t, force=(self._t_src != self._fs_src))
        self._fs_src = self._t_src
        method = dict((v, k) for k, v in self.METHODS)[self.method_var.get()]
        self._method = method
        detrend = dict((v, k) for k, v in self.DETRENDS)[
            self.detrend_var.get()]
        win = self.win_var.get()
        seg = self._seg_len(sigs)
        logx = self.logx_var.get() and method != "spec"
        mark = self.mark_var.get()
        self._sel_bands = {}
        for label, (xseg, nfull) in (getattr(self, "_sel_segs", {}) or {}).items():
            bands = _segment_bands(xseg, fs, nfull, win, detrend, rel=0.1)
            if bands:
                self._sel_bands[label] = bands

        self._hide_hover()
        self._res = {}
        self._peak_marks = []
        self._peak_annots = []
        # 上一张图是对数频率轴时，matplotlib 清理坐标轴会因为默认的 0~1
        # 范围报几条无害的 UserWarning，这里直接压掉，避免控制台刷屏
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            self.fig.clear()
        if method == "spec":
            ax = self.fig.add_subplot(111)
            ax2 = None
        else:
            gs = _mpl.GridSpec(2, 1, figure=self.fig, height_ratios=[3.4, 1.0],
                          left=0.085, right=0.99, top=0.88, bottom=0.10,
                          hspace=0.45)
            ax = self.fig.add_subplot(gs[0])
            ax2 = self.fig.add_subplot(gs[1], sharex=ax)

        palette = ["#d62728", "#2ca02c", "#1f77b4", "#ff7f0e",
                   "#9467bd", "#17becf", "#8c564b", "#e377c2"]

        if method == "spec":
            self._plot_spectrogram(ax, sigs, fs, win, detrend, seg, mark)
        else:
            self._plot_spectra(ax, ax2, sigs, fs, win, detrend, seg,
                               method, logx, mark, palette)

        ax.grid(True, alpha=0.3)
        ax.tick_params(labelsize=8)
        self._adjust_layout()
        self.canvas.draw()
        # 排完版再摆主峰文字：只写不被曲线/其它文字遮住的，摆不下就不写
        if self._peak_marks:
            self._place_peak_labels()
            self.canvas.draw_idle()

        df = self._res.get("_df", 0.0)
        n = self._res.get("_n", 0)
        sel_tag = "    选中段频段" if getattr(self, "_sel_bands", None) else ""
        self.status_var.set(
            f"{len(sigs)} 通道    fs={fs:.2f} Hz    N={n}    "
            f"df={df:.3f} Hz    {win}窗    "
            f"{dict(self.DETRENDS)[detrend]}{sel_tag}")
        self._fill_info(sigs, fs, df, n, method, win, seg, scope, mark)

    def _plot_spectra(self, ax, ax2, sigs, fs, win, detrend, seg,
                      method, logx, mark, palette):
        """幅值谱 / dB 谱 / PSD：主图叠各通道，副图画能量累计。"""
        peak_info = []
        for i, (label, x) in enumerate(sigs.items()):
            color = palette[i % len(palette)]
            x = np.asarray(x, dtype=float)
            if method == "psd":
                f, p = _welch_psd(x, fs, win, detrend, seg)
                y = 10 * np.log10(np.maximum(p, 1e-20))
                amp = p
                ylab = "功率谱密度 (dB/Hz)"
            else:
                f, a = _amplitude_spectrum(x, fs, win, detrend)
                amp = a
                if method == "ampdb":
                    y = 20 * np.log10(np.maximum(a, 1e-12))
                    ylab = "幅值 (dB)"
                else:
                    y = a
                    ylab = "幅值 (raw)"
            self._res[label] = dict(f=f, y=y, amp=amp, kind=method,
                                    color=color,
                                    df=float(f[1] - f[0]) if f.size > 1 else 0.0)
            fx, yx = (f[1:], y[1:]) if logx else (f, y)
            ax.plot(fx, yx, color=color, linewidth=1.1, label=label)
            peak_info.append((label, f, y, amp, color))

        # 选中段有能量的频段：半透明色带标在主图上（用该通道自己的颜色）
        bands_map = getattr(self, "_sel_bands", {}) or {}
        for i, label in enumerate(sigs):
            color = palette[i % len(palette)]
            for b in bands_map.get(label, []):
                ax.axvspan(b["lo"], b["hi"], color=color, alpha=0.11,
                           linewidth=0, zorder=0)

        # 通道长度可能不一样（应变片 64 点 vs IMU 近千点），
        # 面板级的"分辨率 / 点数"以第一个通道为准，各自的实际 df 存在
        # 每通道结果里，标峰 / 峰表都用自己的
        first = list(sigs)[0]
        self._res["_df"] = self._res[first]["df"]
        self._res["_n"] = int(len(sigs[first]))

        # ---- 主图坐标轴 ----
        if logx:
            ax.set_xscale("log")
            fmin = max(self._res["_df"], 1.0)
            ax.set_xlim(fmin, f[-1] * 1.05)
        else:
            ax.set_xlim(0, f[-1] * 1.02)
        if method != "amp":
            top = max(float(np.nanmax(r["y"])) for r in self._res.values()
                      if isinstance(r, dict) and "y" in r)
            ax.set_ylim(top - 80, top + 12)
        else:
            # 幅值谱原先没设上界，主峰贴着轴顶时「26.0Hz」那行标注
            # （点上方偏移 7 pt）会顶出画布被裁掉。顶部留 18% 余量。
            top = max(float(np.nanmax(r["y"])) for r in self._res.values()
                      if isinstance(r, dict) and "y" in r)
            if np.isfinite(top) and top > 0:
                ax.set_ylim(0, top * 1.18)
        ax.set_xlabel("频率 (Hz)", fontsize=9)
        ax.set_ylabel(ylab, fontsize=9)
        # 图例挪到坐标轴上方排成一横排：6 条通道竖排在图内右上角时会占掉
        # 一大块高度，高频主峰的标注（如 201.8Hz）直接压在图例上。
        ncol = max(1, min(len(sigs), 6))
        ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.015),
                  ncol=ncol, fontsize=8, framealpha=0.9,
                  borderaxespad=0.0, handlelength=1.6, columnspacing=1.2)

        # ---- 主峰打点（只标「标注通道」）：彩色圆点 + 不遮挡才写频率 ----
        self._peak_marks = []
        unit = {"amp": "raw", "ampdb": "dB", "psd": "dB/Hz"}.get(method, "")
        for label, f, y, amp, color in peak_info:
            if label != mark:
                continue
            df = self._res[label]["df"]
            for m, j in enumerate(_find_peaks(f, y, k=4, df=df)):
                pcol = self.PEAK_COLORS[m % len(self.PEAK_COLORS)]
                ax.plot([f[j]], [y[j]], "o", ms=7.5, mfc=pcol,
                        mec="#ffffff", mew=1.0, zorder=6)
                txt = f"{f[j]:.1f} Hz　{y[j]:.1f} {unit}".strip()
                short = f"{f[j]:.1f}Hz"
                self._peak_marks.append(
                    (ax, float(f[j]), float(y[j]), txt, short, pcol))

        # ---- 副图：能量累计 ----
        if ax2 is None:
            return
        for i, (label, x) in enumerate(sigs.items()):
            color = palette[i % len(palette)]
            r = self._res[label]
            pw = np.asarray(r["amp"], dtype=float) ** 2
            tot = pw.sum()
            if tot <= 0:
                continue
            cum = np.cumsum(pw) / tot * 100.0
            fx, cx = (r["f"][1:], cum[1:]) if logx else (r["f"], cum)
            ax2.plot(fx, cx, color=color, linewidth=1.1)
            self._res[label]["cum"] = cum
        ax2.axhline(90, color="#999999", linestyle="--", linewidth=0.8)
        ax2.set_ylim(0, 105)
        ax2.set_xlabel("频率 (Hz)", fontsize=9)
        ax2.set_ylabel("累计能量 %", fontsize=8.5)
        ax2.set_title("能量累计曲线（与 90% 的交点 = 主要噪声能量的截止频率）",
                      fontsize=8.5, color="#555555")
        ax2.grid(True, alpha=0.3)
        ax2.tick_params(labelsize=7.5)

    def _clear_peak_annots(self):
        for t in getattr(self, "_peak_annots", None) or []:
            try:
                t.remove()
            except Exception:   # noqa: BLE001
                pass
        self._peak_annots = []

    def _schedule_peak_relayout(self, delay=120):
        """画布尺寸变了：等布局稳定后重新摆主峰文字。"""
        if not getattr(self, "_peak_marks", None):
            return
        if self._relayout_job is not None:
            try:
                self.after_cancel(self._relayout_job)
            except Exception:   # noqa: BLE001
                pass
        self._relayout_job = self.after(delay, self._replot_peak_labels)

    def _replot_peak_labels(self):
        self._relayout_job = None
        if not getattr(self, "_peak_marks", None):
            return
        try:
            self.canvas.draw()
            self._place_peak_labels()
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass

    @staticmethod
    def _peak_label_candidates():
        """文字候选偏移 (dx_pt, dy_pt, ha, va)：由近到远绕峰点一圈。"""
        out = []
        for r in (11, 15, 20, 27, 36, 48, 62, 78):
            for ang in (90, -90, 0, 180, 45, 135, -45, -135,
                        60, 120, -60, -120, 25, 155, -25, -155):
                rad = math.radians(ang)
                dx, dy = r * math.cos(rad), r * math.sin(rad)
                ha = "left" if dx > 0.5 else ("right" if dx < -0.5 else "center")
                va = "bottom" if dy > 0.5 else ("top" if dy < -0.5 else "center")
                out.append((dx, dy, ha, va))
        return out

    @staticmethod
    def _segments_hit_rect(pts, x0, y0, x1, y1):
        """折线段是否穿过矩形（Liang-Barsky，向量化）。"""
        if pts is None or len(pts) < 2:
            return False
        p0, p1 = pts[:-1], pts[1:]
        dx = p1[:, 0] - p0[:, 0]
        dy = p1[:, 1] - p0[:, 1]
        t0 = np.zeros(len(dx))
        t1 = np.ones(len(dx))
        ok = np.ones(len(dx), dtype=bool)
        for pp, qq in ((-dx, p0[:, 0] - x0), (dx, x1 - p0[:, 0]),
                       (-dy, p0[:, 1] - y0), (dy, y1 - p0[:, 1])):
            zero = pp == 0
            ok &= np.where(zero, qq >= 0, True)
            with np.errstate(divide="ignore", invalid="ignore"):
                r = np.where(zero, 0.0, qq / np.where(zero, 1.0, pp))
            neg = (~zero) & (pp < 0)
            pos = (~zero) & (pp > 0)
            t0 = np.where(neg, np.maximum(t0, r), t0)
            t1 = np.where(pos, np.minimum(t1, r), t1)
        return bool(np.any(ok & (t0 <= t1)))

    def _place_peak_labels(self):
        """主峰频率文字：只写「完全没被曲线/其它文字/圆点遮挡」的位置。

        每个峰从近到远试一圈候选位置，文字框碰到坐标轴边界、图例、已写
        的文字、任意通道曲线（含线段穿过）或峰点圆点就直接跳过；一圈都
        放不下就不写这个峰，鼠标凑近仍会弹浮窗看数值。
        """
        self._clear_peak_annots()
        marks = getattr(self, "_peak_marks", None) or []
        if not marks:
            return
        try:
            renderer = self.canvas.get_renderer()
        except Exception:   # noqa: BLE001
            return

        def overlap(a, b, pad=0.0):
            return not (a.x1 + pad < b.x0 or a.x0 - pad > b.x1
                        or a.y1 + pad < b.y0 or a.y0 - pad > b.y1)

        curve_cache = {}

        def curves_of(ax):
            key = id(ax)
            if key in curve_cache:
                return curve_cache[key]
            out = []
            for ln in ax.get_lines():
                ls = ln.get_linestyle()
                if ls is None or str(ls).lower() in ("none", ""):
                    continue
                if float(ln.get_linewidth() or 0) <= 0:
                    continue
                xd = np.asarray(ln.get_xdata(), dtype=float)
                yd = np.asarray(ln.get_ydata(), dtype=float)
                if xd.size < 2 or yd.size != xd.size:
                    continue
                m = np.isfinite(xd) & np.isfinite(yd)
                if not m.any():
                    continue
                try:
                    out.append(ax.transData.transform(
                        np.column_stack([xd[m], yd[m]])))
                except Exception:   # noqa: BLE001
                    continue
            curve_cache[key] = out
            return out

        # 峰点圆点（ms=7.5 pt，dpi≈100 时半径约 5.2 px）也当障碍，别贴上去
        dot_boxes = []
        for ax, xv, yv, _txt, _short, _color in marks:
            try:
                px, py = ax.transData.transform((xv, yv))
                dot_boxes.append((px - 6.5, py - 6.5, px + 6.5, py + 6.5))
            except Exception:   # noqa: BLE001
                dot_boxes.append(None)

        placed = []
        cands = self._peak_label_candidates()
        for k, (ax, xv, yv, _hover, short, color) in enumerate(marks):
            try:
                ax_bb = ax.get_window_extent(renderer)
            except Exception:   # noqa: BLE001
                continue
            leg = ax.get_legend()
            try:
                leg_bb = (leg.get_window_extent(renderer)
                          if leg is not None else None)
            except Exception:   # noqa: BLE001
                leg_bb = None
            curves = curves_of(ax)
            try:
                ann = ax.annotate(short, (xv, yv), textcoords="offset points",
                                  xytext=(0, 11), ha="center", va="bottom",
                                  fontsize=7.5, color=color, zorder=7)
            except Exception:   # noqa: BLE001
                continue
            fitted = False
            for dx, dy, ha, va in cands:
                try:
                    ann.set_position((dx, dy))
                    ann.set_ha(ha)
                    ann.set_va(va)
                    bb = ann.get_window_extent(renderer)
                except Exception:   # noqa: BLE001
                    continue
                # 1) 必须完整落在主图坐标轴内（不压轴边/刻度）
                if (bb.x0 < ax_bb.x0 + 1 or bb.x1 > ax_bb.x1 - 1
                        or bb.y0 < ax_bb.y0 + 1 or bb.y1 > ax_bb.y1 - 1):
                    continue
                # 2) 不压已写文字、图例、任意峰点小圆点
                if any(overlap(bb, pb, 2.0) for pb in placed):
                    continue
                if leg_bb is not None and overlap(bb, leg_bb, 2.0):
                    continue
                if any(db is not None
                       and not (bb.x1 + 1 < db[0] or bb.x0 - 1 > db[2]
                                or bb.y1 + 1 < db[1] or bb.y0 - 1 > db[3])
                       for db in dot_boxes):
                    continue
                # 3) 不压任意通道曲线（线宽 1.1 + 抗锯齿，向外扩 1.5 px）
                x0, y0 = bb.x0 - 1.5, bb.y0 - 1.5
                x1, y1 = bb.x1 + 1.5, bb.y1 + 1.5
                hit = False
                for pts in curves:
                    if (np.any((pts[:, 0] >= x0) & (pts[:, 0] <= x1)
                               & (pts[:, 1] >= y0) & (pts[:, 1] <= y1))
                            or self._segments_hit_rect(pts, x0, y0, x1, y1)):
                        hit = True
                        break
                if hit:
                    continue
                fitted = True
                break
            if not fitted:
                try:
                    ann.remove()
                except Exception:   # noqa: BLE001
                    pass
                continue
            self._peak_annots.append(ann)
            placed.append(bb)

    def _ensure_hover_tip(self):
        """鼠标悬停浮窗（懒创建，复用同一个 Toplevel）。"""
        if self._hover_tip is not None:
            try:
                if self._hover_tip.winfo_exists():
                    return
            except tk.TclError:
                pass
        tip = tk.Toplevel(self)
        tip.withdraw()
        tip.overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        lab = tk.Label(tip, text="", font=(UI_FONT, 9), bg="#fffbe6",
                       fg="#222222", relief="solid", borderwidth=1,
                       padx=6, pady=2)
        lab.pack()
        self._hover_tip = tip
        self._hover_label = lab
        self._hover_txt = None

    def _hide_hover(self):
        self._hover_txt = None
        tip = self._hover_tip
        if tip is not None:
            try:
                if tip.winfo_exists():
                    tip.withdraw()
            except tk.TclError:
                pass

    def _on_canvas_motion(self, event):
        """鼠标靠近主峰点（12 px 内）才弹频率/幅值小浮窗，离开就收起。

        图上只留小圆点、不常驻数字，避免几个峰挨得近时数字互相压住。
        """
        marks = getattr(self, "_peak_marks", None) or []
        if not marks:
            self._hide_hover()
            return
        cv = self.canvas.get_tk_widget()
        # matplotlib 显示坐标原点在左下，Tk 事件坐标原点在左上
        ex = float(event.x)
        ey = float(cv.winfo_height() - event.y)
        best, best_d2, best_col = None, 12.0 * 12.0, "#222222"
        for ax, xv, yv, txt, _short, color in marks:
            try:
                px, py = ax.transData.transform((xv, yv))
            except Exception:   # noqa: BLE001
                continue
            d2 = (px - ex) ** 2 + (py - ey) ** 2
            if d2 <= best_d2:
                best, best_d2, best_col = txt, d2, color
        if best is None:
            self._hide_hover()
            return
        self._ensure_hover_tip()
        if best != self._hover_txt:
            self._hover_label.configure(text=best, fg=best_col)
            self._hover_txt = best
        # 浮窗跟着鼠标走；贴到屏幕右边/下边时往左/往上翻，别跑出屏幕
        x = event.x_root + 14
        y = event.y_root + 14
        try:
            w = self._hover_tip.winfo_reqwidth()
            h = self._hover_tip.winfo_reqheight()
            sw = self._hover_tip.winfo_screenwidth()
            sh = self._hover_tip.winfo_screenheight()
            if x + w > sw:
                x = event.x_root - w - 14
            if y + h > sh:
                y = event.y_root - h - 14
        except tk.TclError:
            return
        self._hover_tip.geometry(f"+{int(x)}+{int(y)}")
        try:
            self._hover_tip.deiconify()
        except tk.TclError:
            pass

    def _plot_spectrogram(self, ax, sigs, fs, win, detrend, seg, mark):
        label = mark if mark in sigs else next(iter(sigs))
        f, tt, s = _stft(np.asarray(sigs[label], dtype=float), fs,
                         win, detrend, seg)
        mesh = ax.pcolormesh(tt, f, s, shading="auto", cmap="magma")
        cb = self.fig.colorbar(mesh, ax=ax, pad=0.01)
        cb.set_label("功率谱密度 (dB/Hz)", fontsize=8.5)
        cb.ax.tick_params(labelsize=7.5)
        ax.set_xlabel("时间 (s)", fontsize=9)
        ax.set_ylabel("频率 (Hz)", fontsize=9)
        ax.set_title(f"时频图 — {label}", fontsize=10, fontweight="bold")
        for b in (getattr(self, "_sel_bands", {}) or {}).get(label, []):
            ax.axhspan(b["lo"], b["hi"], facecolor="none",
                       edgecolor="#7fe3ff", linewidth=1.0, linestyle="--")
        self._res[label] = dict(f=f, kind="spec", t=tt, s=s)
        self._res["_df"] = float(f[1] - f[0]) if f.size > 1 else 0.0
        self._res["_n"] = int(len(sigs[label]))

    # ---------------- 右侧信息栏 ----------------

    def _set_info(self, lines):
        self.info_text.configure(state="normal")
        self.info_text.delete("1.0", tk.END)
        self.info_text.insert(tk.END, "\n".join(lines))
        self.info_text.configure(state="disabled")

    def _fill_info(self, sigs, fs, df, n, method, win, seg, scope, mark):
        nyq = fs / 2.0
        lines = [
            f"采样率 fs : {fs:.2f} Hz",
            f"点数 N    : {n}",
            f"分辨率 df : {df:.3f} Hz",
            f"奈奎斯特  : {nyq:.2f} Hz",
            f"数据范围  : {scope}",
            f"方法/窗   : {self.method_var.get()} / {win}",
            "",
        ]
        note = getattr(self, "_sel_note", "")
        if note:
            lines.extend(note.split("；"))
            lines.append("")
        bands_map = getattr(self, "_sel_bands", {}) or {}
        if self._sel_segs:
            lines.append("── 选中段频段 (≥主峰10%) ──")
            if bands_map:
                for label in sigs:
                    bs = bands_map.get(label, [])
                    if not bs:
                        continue
                    lines.append(f"{label}:")
                    for b in bs:
                        lines.append(
                            f" {b['lo']:6.1f}~{b['hi']:6.1f} Hz "
                            f"{b['amp']:5.2f} {b['share']:3.0f}%")
            else:
                lines.append("未检出明显频段（都低于主峰 10%）")
            lines.append("")
        for label, x in sigs.items():
            r = self._res.get(label)
            if not r or "f" not in r or "y" not in r:
                continue
            f, y = r["f"], r["y"]
            dfh = r.get("df") or df or 1.0
            idx = _find_peaks(f, y, k=1, df=dfh)
            if idx:
                j = idx[0]
                pk = f"{f[j]:8.2f} {y[j]:9.2f}"
            else:
                pk = f"{'—':>8} {'—':>9}"
            rms = float(np.sqrt(np.mean(np.asarray(x, float) ** 2)))
            lines.append(f"{label:<8} {rms:8.1f}  {pk}")

        # ---- 主峰列表 ----
        r = self._res.get(mark)
        if r and "f" in r and method != "spec":
            f, y, amp = r["f"], r["y"], r["amp"]
            dfm = r.get("df") or df or 1.0
            pw = np.asarray(amp, float) ** 2
            lines += ["", f"── {mark} 主峰 ──",
                      "频率Hz    幅值       能量占比"]
            for j in _find_peaks(f, y, k=6, df=dfm):
                lines.append(f"{f[j]:7.2f}  {y[j]:9.2f}   "
                             f"{_peak_share(f, pw, j, dfm):7.2f}%")

            # ---- 工频 / 谐波 ----
            if method in ("amp", "ampdb") and nyq > 45:
                lines += ["", "── 工频/谐波幅值 ──"]
                for f0 in (50, 100, 150, 200, 250, 300):
                    if f0 >= nyq:
                        break
                    k = int(round(f0 / dfm))
                    if 0 <= k < len(amp):
                        lines.append(f"{f0:4d} Hz : {amp[k]:9.2f}")

        # ---- 能量截止频率 ----
        r = self._res.get(mark)
        if r and "cum" in r:
            f, cum = r["f"], r["cum"]
            lines += ["", "── 能量分布 ──"]
            for pct in (50, 90, 99):
                k = int(np.searchsorted(cum, pct))
                k = min(k, len(f) - 1)
                lines.append(f"{pct:2d}% 能量在 {f[k]:7.2f} Hz 以下")
        self._set_info(lines)

    # ---------------- 导出 ----------------

    def export_csv(self):
        if not self._res or "_n" not in self._res:
            messagebox.showinfo("提示", "没有可导出的频谱，请先点「绘图」",
                                parent=self)
            return
        cols = [(lab, r) for lab, r in self._res.items()
                if isinstance(r, dict) and "f" in r and "y" in r]
        if not cols:
            messagebox.showinfo("提示", "当前方法（时频图）不支持导出频谱 CSV",
                                parent=self)
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="导出频谱", defaultextension=".csv",
            initialfile="频谱.csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        f = cols[0][1]["f"]
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as fp:
                w = csv.writer(fp)
                w.writerow([f"# fs={self.fs_var.get()} Hz  "
                            f"{self.method_var.get()}  {self.win_var.get()}窗  "
                            f"{self.detrend_var.get()}"])
                w.writerow(["频率Hz"] + [lab for lab, _ in cols])
                for i in range(len(f)):
                    w.writerow([f"{f[i]:.4f}"]
                               + [f"{r['y'][i]:.6g}"
                                  for _, r in cols if i < len(r["y"])])
        except OSError as e:
            messagebox.showerror("错误", f"导出失败：\n{e}", parent=self)
            return
        messagebox.showinfo("完成", f"已导出到：\n{path}", parent=self)

    def on_parent_changed(self):
        """主界面切换数据后回调。"""
        self.rebuild_channels()
        if getattr(self, "follow", True):
            self.plot()
