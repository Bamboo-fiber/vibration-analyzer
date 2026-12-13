# -*- coding: utf-8 -*-
"""拐点页：压入曲线拐点检测与参数调节。

拆分自原 grid_viewer.py，逻辑未改动。
"""

import csv
import os
import re
import numpy as np
import tkinter as tk
from tkinter import filedialog, ttk

from waveanalyzer.ui import mpl as _mpl

from waveanalyzer.config import BAR_BG
from waveanalyzer.dsp.expr import eval_expr
from waveanalyzer.dsp.knee import KNEE_DEFAULTS, knee_pipeline
from waveanalyzer.ui.kit import ToolTip

__all__ = ["KneePanel"]


class KneePanel(tk.Frame):
    """拐点计算：拿「计算」页算出来的序列，按设备上真跑的那套算法算拐点。

    数据来源是「计算」页当前表达式的求值结果（通道、滤波、时段全都沿用
    计算页），只取它的**末尾 N 点**（默认 64，= 固件 PRES_BUF_LEN）——
    等价于固件冻结那一刻缓冲里剩下的那 64 个样本。

    两条链合并成一条（顺序固定，参数全可调，默认值 = 固件 + 主机的现值）::

        去基线(前 32 点) → 平方 → T(5 点钳位) → H(中间 1/3 均值)
        → L(一阶 IIR，默认关) → 归一化 → 旋转 -atan(Δ)*1.2 → 取最小值

    上图看「哪一步把波形变成了什么样」，下图看真正取谷的那条旋转曲线。
    """

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._res = {}
        self._src_note = ""
        self._plot_job = None
        self._last_size = (0, 0)
        self._build_toolbar()
        self._build_body()
        self.after(60, self.plot)

    # ---------------- 界面 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        row = tk.Frame(bar, background=BAR_BG)
        row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        self.follow_var = tk.BooleanVar(value=True)
        chk = ttk.Checkbutton(row, text="自动刷新（切数据就重算）",
                              variable=self.follow_var)
        chk.pack(side=tk.LEFT)
        ToolTip(chk,
                "勾着（默认）：主窗口换文件 / 换测点 / 翻采样时自动重算拐点。\n"
                "取消勾选后只有点「重算」才更新。")

        ttk.Button(row, text="重算", command=self.plot,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="恢复默认参数", command=self.reset_params,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="导出结果 CSV", command=self.export_csv,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)

        # ---- 参数 ----
        pbox = tk.LabelFrame(
            bar, background=BAR_BG, foreground="#444",
            font=("Microsoft YaHei", 9), bd=1, relief="groove",
            text=" 链路参数（默认值 = 固件 pres_tri_check + 主机 get_bst_time "
                 "的现值，悬停看每一项对应哪一步） ")
        pbox.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 4))

        row2 = tk.Frame(pbox, background=BAR_BG)
        row2.pack(side=tk.TOP, fill=tk.X, pady=(3, 2))

        self.base_var = tk.StringVar(value=str(KNEE_DEFAULTS["base"]))
        self.twin_var = tk.StringVar(value=str(KNEE_DEFAULTS["t_win"]))
        self.lcoef_var = tk.StringVar(value=str(KNEE_DEFAULTS["l_coef"]))
        self.rot_var = tk.StringVar(value=str(KNEE_DEFAULTS["rot"]))
        self.h_on_var = tk.BooleanVar(value=KNEE_DEFAULTS["h_on"])
        self.sq_on_var = tk.BooleanVar(value=KNEE_DEFAULTS["square"])
        self.debase_on_var = tk.BooleanVar(value=KNEE_DEFAULTS["debase"])

        def _lab(txt, tip=None):
            lb = tk.Label(row2, text=txt, background=BAR_BG,
                          font=("Microsoft YaHei", 9))
            lb.pack(side=tk.LEFT)
            if tip:
                ToolTip(lb, tip)
            return lb

        _lab("基线点数", "去基线用前多少个点求均值，填 0 = 自动取前半段。\n"
                        "固件 PRES_BUF_MID 就是缓冲长度的一半（32/64）。\n"
                        "这个基线是「接触之前的静默电平」，填大了会把接触段也算进去。")
        e = tk.Entry(row2, textvariable=self.base_var, width=5)
        e.pack(side=tk.LEFT, padx=(2, 10))
        e.bind("<Return>", lambda ev: self.plot())

        _lab("T 窗口", "T 滤波：窗口内挑「与上一点最接近」的样本，是钳位不是均值。\n"
                      "固件 ned_tftr / 主机 cal_fter[0] 默认都是 5；填 0 = 关闭。")
        e = tk.Entry(row2, textvariable=self.twin_var, width=4)
        e.pack(side=tk.LEFT, padx=(2, 10))
        e.bind("<Return>", lambda ev: self.plot())

        cb = ttk.Checkbutton(row2, text="H 去基线", variable=self.h_on_var)
        cb.pack(side=tk.LEFT, padx=(0, 8))
        ToolTip(cb, "H 滤波：排序后取中间 1/3 的均值减掉。\n"
                    "主机 cal_fter[1] 默认 1 = 开，这一步把平方后的「本底功率」扣掉。")

        _lab("L 系数", "L 滤波：一阶 IIR y=a*x+(1-a)*y_prev，0 = 关闭。\n"
                      "主机 cal_fter[2] 默认 0；固件侧的同一个参数默认 0.8。\n"
                      "注意主机 613 行把系数写成了 a*x+a*y_prev（笔误），\n"
                      "这里按标准形式算，所以开 L 之后和实机不完全一致。")
        e = tk.Entry(row2, textvariable=self.lcoef_var, width=5)
        e.pack(side=tk.LEFT, padx=(2, 10))
        e.bind("<Return>", lambda ev: self.plot())

        _lab("旋转倍率", "旋转去趋势时的过转系数：先把首尾连线转平，再乘这个倍率。\n"
                        "主机固定 1.2（多转 20%，让谷更凸）。\n"
                        "首尾差越大，过转越容易把最小值推向尾部，拐点会偏晚。")
        e = tk.Entry(row2, textvariable=self.rot_var, width=5)
        e.pack(side=tk.LEFT, padx=(2, 10))
        e.bind("<Return>", lambda ev: self.plot())

        cb = ttk.Checkbutton(row2, text="平方", variable=self.sq_on_var)
        cb.pack(side=tk.LEFT, padx=(0, 8))
        ToolTip(cb, "固件在算触发前把 (x-基线) 平方成「功率」，日志里的 cs1237 是"
                    "平方**之前**的原始 ADC，所以离线要自己补这一步。\n"
                    "关掉它可以看纯线性域的曲线，用来对比平方到底改变了什么。")

        cb = ttk.Checkbutton(row2, text="减基线", variable=self.debase_on_var)
        cb.pack(side=tk.LEFT)
        ToolTip(cb, "先减掉前半段均值再平方（固件的顺序）。\n"
                    "不勾就是直接平方，等于把直流偏置也平方成了一个大本底。")

        self.logy_var = tk.BooleanVar(value=False)
        cb = ttk.Checkbutton(row2, text="对数 Y", variable=self.logy_var,
                             command=self.plot)
        cb.pack(side=tk.LEFT, padx=(10, 0))
        ToolTip(cb, "上图 y 轴改成对数。平方之后是「功率」，本底和峰值能差好几个量级，\n"
                    "线性轴下接触前的细节会被末端的大尖峰压成一条直线。\n"
                    "曲线里有非正值（关掉平方、或者 H 滤波后过零）时对数是画不出来的，\n"
                    "这时会自动退回线性轴并在状态栏提示。")

        row3 = tk.Frame(pbox, background=BAR_BG)
        row3.pack(side=tk.TOP, fill=tk.X, pady=(0, 3))
        tk.Label(row3, text="数据源：「计算」页的",
                 background=BAR_BG, font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.src_var = tk.StringVar(value="")
        self.src_cb = ttk.Combobox(row3, textvariable=self.src_var,
                                   state="readonly", width=42)
        self.src_cb.pack(side=tk.LEFT, padx=(4, 4))
        self.src_cb.bind("<<ComboboxSelected>>", lambda ev: self.plot())
        ToolTip(self.src_cb,
                "直接复用「计算」页的通道和公式（连该页的时段选择、对消一起算进来），\n"
                "这里不另写表达式。想换通道/改公式就去计算页改，回来点「重算」即可。\n"
                "下拉里列出计算页当前写着的每一条表达式。")
        tk.Label(row3, text="末尾", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.tail_var = tk.StringVar(value=str(KNEE_DEFAULTS["tail"]))
        e_tail = tk.Entry(row3, textvariable=self.tail_var, width=5)
        e_tail.pack(side=tk.LEFT, padx=(3, 3))
        e_tail.bind("<Return>", lambda ev: self.plot())
        ToolTip(e_tail,
                "只取计算结果末尾多少个点来做拐点，默认 64 = 固件 PRES_BUF_LEN。\n"
                "固件触发时缓冲里正好剩 64 个样本（前 32 个当基线），\n"
                "所以想复现实机口径就保持 64。数据不够时按实际点数算并提示。")
        tk.Label(row3, text="点（64 = 固件 PRES_BUF_LEN）", background=BAR_BG,
                 foreground="#777777",
                 font=("Microsoft YaHei", 8)).pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.status_var, anchor="w",
                 background=BAR_BG, foreground="#333",
                 font=("Microsoft YaHei", 9), padx=8,
                 justify="left").pack(side=tk.TOP, fill=tk.X, pady=(0, 4))

    def _build_body(self):
        area = tk.Frame(self, bg="#ffffff")
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        tb_frame = tk.Frame(area)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.fig = _mpl.Figure(figsize=(10, 5.6), dpi=100)
        gs = self.fig.add_gridspec(2, 1, height_ratios=[1.15, 0.85])
        self.ax1 = self.fig.add_subplot(gs[0])
        self.ax2 = self.fig.add_subplot(gs[1], sharex=self.ax1)
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=area)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        _mpl.NavigationToolbar2Tk(self.canvas, tb_frame)
        cv = self.canvas.get_tk_widget()
        cv.bind("<Map>", lambda e: self.after(80, self._adjust_layout), add="+")
        cv.bind("<Configure>", self._on_resize, add="+")
        self.after(150, self._adjust_layout)

    # ---------------- 版面 ----------------

    def _on_resize(self, event=None):
        """尺寸真变了才重排边距，避免 Configure 自己触发自己。"""
        size = (event.width, event.height) if event is not None else (0, 0)
        if size == self._last_size:
            return
        self._last_size = size
        self._adjust_layout()

    def _adjust_layout(self, _event=None):
        try:
            h = self.canvas.get_tk_widget().winfo_height()
        except tk.TclError:
            return
        if h < 80:
            return
        # 图很矮时把上边距压一点，否则标题会被裁
        top = 0.93 if h > 420 else 0.88
        try:
            self.fig.subplots_adjust(left=0.085, right=0.985, top=top,
                                     bottom=0.10, hspace=0.30)
        except (ValueError, tk.TclError):
            return
        self.canvas.draw_idle()

    # ---------------- 数据 ----------------

    def _fs_of(self, t):
        t = np.asarray(t, dtype=float)
        if t.size < 2:
            return 0.0
        d = np.diff(t)
        d = d[np.isfinite(d) & (d > 0)]
        return float(1.0 / np.median(d)) if d.size else 0.0

    # ---------------- 数据源：「计算」页 ----------------

    def _calc_page(self):
        """取计算页面板；从没建过就顺手建一个（不切页）。"""
        cp = getattr(self.viewer, "calc_panel", None)
        if cp is None and getattr(self.viewer, "log", None) is not None:
            try:
                self.viewer._ensure_calc()
            except Exception:                  # noqa: BLE001
                return None
            cp = getattr(self.viewer, "calc_panel", None)
        return cp

    @staticmethod
    def _expr_lines(cp):
        """计算页当前写着的非空表达式（一行一条曲线）。"""
        try:
            txt = cp.expr_text.get("1.0", "end-1c")
        except (AttributeError, tk.TclError):
            return []
        return [ln.strip() for ln in txt.splitlines() if ln.strip()]

    def _sync_source_list(self, lines):
        """刷新下拉选项；能保住用户原来选的那一条就保住。"""
        vals = [f"{i + 1}. {ln}" for i, ln in enumerate(lines)]
        cur = (self.src_var.get() or "").strip()
        try:
            if tuple(self.src_cb.cget("values")) != tuple(vals):
                self.src_cb.configure(values=vals)
        except tk.TclError:
            return
        if cur in vals:
            return
        m = re.match(r"^(\d+)\.", cur)
        k = int(m.group(1)) - 1 if m else 0
        self.src_var.set(vals[max(0, min(k, len(vals) - 1))] if vals else "")

    def _picked_index(self, lines):
        m = re.match(r"^(\d+)\.", (self.src_var.get() or "").strip())
        if m:
            return max(0, min(int(m.group(1)) - 1, len(lines) - 1))
        return 0

    def _source_series(self):
        """取「计算」页某条表达式的求值结果，截掉前面的、只留末尾 N 点。

        为什么复用计算页：通道、滤波函数、时段选择、对消全都在那边配好，
        这里再写一遍表达式只会两边打架。应变片那条通道不再单独喂进来 ——
        它在设备端已经是「去基线 + 平方」之后的功率值。

        返回 (值, t, idx, 说明)；失败时值为 None，说明里写原因。
        """
        cp = self._calc_page()
        if cp is None:
            return None, None, None, "「计算」页还没有数据，先在主窗口打开日志"
        lines = self._expr_lines(cp)
        if not lines:
            return None, None, None, "「计算」页还没写表达式，先去那边写一条"
        try:
            env, title = cp._get_env()
        except Exception as e:                 # noqa: BLE001
            return None, None, None, f"取计算页数据失败：{e}"
        if env is None:
            return None, None, None, title or "「计算」页没有可用数据"
        self._sync_source_list(lines)
        i = self._picked_index(lines)
        expr = lines[i]
        try:
            with np.errstate(all="ignore"):
                arr = np.atleast_1d(np.asarray(eval_expr(expr, env),
                                               dtype=float)).ravel()
        except Exception as e:                 # noqa: BLE001
            return None, None, None, f"计算页第 {i + 1} 条表达式错误：{e}"
        if arr.size < 2:
            return None, None, None, f"计算页第 {i + 1} 条只算出 {arr.size} 个点"
        if not np.isfinite(arr).any():
            return None, None, None, f"计算页第 {i + 1} 条结果全是 NaN/Inf"

        n_tail = int(max(4.0, self._num(self.tail_var, KNEE_DEFAULTS["tail"])))
        n_full = arr.size                # 截断前的长度，下面判断时间列能不能用
        note = f"计算页第 {i + 1} 条：{expr}　·　取末尾 {min(n_tail, arr.size)} 点"
        if arr.size < n_tail:
            note += f"（数据只有 {arr.size} 点，不足 {n_tail}）"
        elif arr.size > n_tail:
            arr = arr[-n_tail:]
        # 时间列：只有表达式**没改变长度**（az+gy 这种）时才对得上，
        # 那就取同样的一段尾巴；diff/movmean/滤波削边会改长度，这时宁可
        # 不给时间（状态栏退回点号），也别把错位的时间当成真的写出去
        t = None
        tv = env.get("t")
        if tv is not None:
            tv = np.asarray(tv, dtype=float).ravel()
            if tv.size == n_full and n_full >= arr.size:
                t = tv[-arr.size:]
        idx = np.arange(1, arr.size + 1, dtype=float)
        return arr, t, idx, note

    @staticmethod
    def _num(var, default):
        try:
            return float(str(var.get()).strip())
        except (tk.TclError, TypeError, ValueError):
            return float(default)

    # ---------------- 计算 + 画图 ----------------

    def plot(self):
        raw, t, idx, src_note = self._source_series()
        self._src_note = src_note or ""
        if raw is None:
            self._res = {}          # 别让「导出」把上一次的结果当这次的
            self._draw_empty(src_note or "没有数据，请先在主窗口打开日志")
            self.status_var.set(src_note or "无数据")
            return

        res = knee_pipeline(
            raw,
            base_n=self._num(self.base_var, KNEE_DEFAULTS["base"]),
            t_win=self._num(self.twin_var, KNEE_DEFAULTS["t_win"]),
            h_on=bool(self.h_on_var.get()),
            l_coef=self._num(self.lcoef_var, KNEE_DEFAULTS["l_coef"]),
            rot_k=self._num(self.rot_var, KNEE_DEFAULTS["rot"]),
            square=bool(self.sq_on_var.get()),
            debase=bool(self.debase_on_var.get()))
        self._res = res
        if res["bst_indx"] < 0:
            self._res = {}
            self._draw_empty("数据点太少（至少要 4 点）")
            self.status_var.set("数据点太少，算不出拐点")
            return

        k = res["bst_indx"]
        n = raw.size
        t_k = float(t[k]) if t is not None and t.size == n else 0.0
        t_end = float(t[-1]) if t is not None and t.size == n else 0.0
        # 固件的时间轴是「末点 = 0」，拐点时间是负数，这里两种都给
        dt_rel = t_k - t_end
        fs = self._fs_of(t) if t is not None else 0.0

        self.ax1.clear()
        self.ax1.plot(idx, raw, color="#b8b8b8", linewidth=1.0,
                      linestyle="--", label="计算页结果（未平方）", zorder=1)
        self.ax1.plot(idx, res["pre"], color="#1f77b4", linewidth=1.3,
                      label="去基线 + 平方", zorder=2)
        self.ax1.plot(idx, res["ftr"], color="#d62728", linewidth=1.6,
                      label="T / H / L 滤波后", zorder=3)
        self.ax1.axvline(idx[k], color="#ff7f0e", linewidth=1.4,
                         linestyle="--", label=f"拐点 #{k}", zorder=4)
        self.ax1.plot([idx[k]], [res["ftr"][k]], marker="o", markersize=6,
                      color="#ff7f0e", zorder=5)
        self.ax1.set_ylabel("计算页结果（平方后）", fontsize=9)
        self.ax1.grid(True, alpha=0.3)
        # 平方后本底和峰值差好几个量级，线性轴会把接触前压成一条线。
        # 全为正 -> 直接用对数；H 滤波后过零 -> 改对称对数（symlog），
        # 零点附近留一小段线性，两边照样按量级展开。
        logy_note = ""
        if self.logy_var.get():
            both = np.concatenate([np.asarray(res["pre"], dtype=float),
                                   np.asarray(res["ftr"], dtype=float)])
            both = both[np.isfinite(both)]
            ymin = float(both.min()) if both.size else 0.0
            ymax = float(both.max()) if both.size else 1.0
            if ymin > 0:
                self.ax1.set_yscale("log")
            else:
                lin = max(abs(ymax) * 1e-4, 1e-12)
                self.ax1.set_yscale("symlog", linthresh=lin)
                logy_note = "　（曲线含负值，对数 Y 用对称对数轴 symlog）"
        self.ax1.legend(loc="upper left", fontsize=8.5, ncol=2)

        self.ax2.clear()
        self.ax2.plot(idx, res["norm"], color="#9ecae1", linewidth=1.1,
                      label="归一化 0~1", zorder=1)
        self.ax2.plot(idx, res["rot"], color="#2ca02c", linewidth=1.6,
                      label=f"旋转 {np.degrees(res['angle']):+.1f}° 后", zorder=2)
        self.ax2.axvline(idx[k], color="#ff7f0e", linewidth=1.4,
                         linestyle="--", zorder=3)
        self.ax2.plot([idx[k]], [res["rot"][k]], marker="v", markersize=8,
                      color="#ff7f0e", zorder=4, label=f"谷值 {res['rot'][k]:.4f}")
        self.ax2.axhline(0, color="#cccccc", linewidth=0.8, zorder=0)
        self.ax2.set_xlabel("点序号", fontsize=9)
        self.ax2.set_ylabel("归一化 / 旋转后", fontsize=9)
        self.ax2.grid(True, alpha=0.3)
        self.ax2.legend(loc="upper left", fontsize=8.5, ncol=2)

        blk = self.viewer.current_block_meta() or {}
        where = ""
        if blk.get("point") is not None:
            where = (f"　测点 {blk.get('point')}/{blk.get('point_total')} "
                     f"第 {blk.get('sample')} 次")
        self.fig.suptitle(
            f"拐点计算　——　「计算」页结果 末尾 {n} 点"
            f"{('，%.1f Hz' % fs) if fs > 0 else ''}{where}",
            fontsize=10.5, fontweight="bold")
        self._adjust_layout()
        self.canvas.draw()

        peak = float(np.max(res["ftr"]))
        low = float(np.min(res["ftr"]))
        msg = ((self._src_note + "\n") if self._src_note else "") + (
            f"拐点 #{k} / 共 {n} 点　·　相对末点 t={dt_rel:+.4f} s"
            f"（末点=0，与固件一致）　·　绝对 t={t_k:.4f} s\n"
            f"归一化谷值 {res['rot'][k]:.4f}　·　滤波后 min={low:.4g} "
            f"max={peak:.4g}　·　基线={res['base']:.4g}　·　"
            f"旋转角={np.degrees(res['angle']):+.1f}°　·　"
            f"旋转判定点 #{res['fst_indx']}（原始序列上继续创新极值的点数）")
        if not self.sq_on_var.get():
            msg += ("\n注意：平方已关。这套算法假定「接触后曲线往上走」，"
                    "线性域的应变片信号极性相反，此时拐点基本没有意义。")
        if logy_note:
            msg += logy_note
        # 采集记录格式的块头里带固件当时算出来的判定点，有就摆出来对比
        kv = (self.viewer.current_block_meta() or {}).get("kv") or {}
        fw = [(tag, kv.get(key)) for key, tag in
              (("pres_bst_indx", "pres"), ("std_indx", "std"),
               ("rot_indx", "rot")) if kv.get(key) is not None]
        if fw:
            msg += ("\n固件记录 " + "，".join(f"{t}={v}" for t, v in fw)
                    + f"　←→　本工具 std={k}，rot={res['fst_indx']}")
        self.status_var.set(msg)

    def _draw_empty(self, msg):
        for ax in (self.ax1, self.ax2):
            ax.clear()
            ax.text(0.5, 0.5, msg, ha="center", va="center", fontsize=11,
                    color="#888888", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
        self.canvas.draw_idle()

    def _schedule_plot(self, delay=500):
        """表达式改完停手一会儿再重算，别每敲一个键就跑一遍。"""
        if self._plot_job is not None:
            try:
                self.after_cancel(self._plot_job)
            except (tk.TclError, ValueError):
                pass
        self._plot_job = self.after(delay, self._auto_plot)

    def _auto_plot(self):
        self._plot_job = None
        self.plot()

    # ---------------- 与主界面联动 ----------------

    def on_parent_changed(self):
        """主界面切数据后回调。"""
        if self.follow_var.get():
            self.plot()
        else:
            self.status_var.set("数据已切换，勾上「自动刷新」或点「重算」再看")

    def reset_params(self):
        self.base_var.set(str(KNEE_DEFAULTS["base"]))
        self.twin_var.set(str(KNEE_DEFAULTS["t_win"]))
        self.lcoef_var.set(str(KNEE_DEFAULTS["l_coef"]))
        self.rot_var.set(str(KNEE_DEFAULTS["rot"]))
        self.h_on_var.set(KNEE_DEFAULTS["h_on"])
        self.sq_on_var.set(KNEE_DEFAULTS["square"])
        self.debase_on_var.set(KNEE_DEFAULTS["debase"])
        self.tail_var.set(str(KNEE_DEFAULTS["tail"]))
        self.plot()

    def export_csv(self):
        res = self._res
        if not res or res.get("bst_indx", -1) < 0:
            self.status_var.set("先算出结果再导出")
            return
        try:
            init = ""
            path = getattr(getattr(self.viewer, "log", None), "path", "") or ""
            if path and not os.path.isdir(path):
                init = os.path.dirname(path)
            out = filedialog.asksaveasfilename(
                title="导出拐点计算结果", defaultextension=".csv",
                initialdir=init or None,
                filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
                initialfile="knee_result.csv")
        except tk.TclError:
            return
        if not out:
            return
        try:
            raw = res["raw"]
            with open(out, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["# 基线", "%.6f" % res["base"]])
                w.writerow(["# 旋转角(度)", "%.4f" % float(np.degrees(res["angle"]))])
                w.writerow(["# 拐点索引(0起)", res["bst_indx"]])
                w.writerow(["# 旋转判定点索引", res["fst_indx"]])
                w.writerow(["idx", "raw", "pre", "ftr", "norm", "rot"])
                for i in range(raw.size):
                    w.writerow([i + 1,
                                "%.6f" % raw[i],
                                "%.6f" % res["pre"][i],
                                "%.6f" % res["ftr"][i],
                                "%.6f" % res["norm"][i],
                                "%.6f" % res["rot"][i]])
            self.status_var.set(f"已导出 {raw.size} 行 → {out}")
        except Exception as e:                 # noqa: BLE001
            self.status_var.set(f"导出失败：{e}")
