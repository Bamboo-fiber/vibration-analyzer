# -*- coding: utf-8 -*-
"""波形页：画布布局、六轴/单轴/应变片绘制、框选时段、块导航。

由主窗口 AnalyzerWindow 按页拆出的 Mixin，
方法体未改动；主窗口多继承这几个 Mixin 拼回原来的类。
"""

import numpy as np
import tkinter as tk

from analyzer.ui import mpl as _mpl

from analyzer.config import (
    IMU_CHANNELS, IMU_COL0, IMU_COLORS, IMU_TITLES, SEL_BAND, STRAIN_COLOR,
)
from analyzer.ui.kit import sync_canvas_size


class WavePageMixin:
    """波形页"""

    # 超长波形（实时采集 CSV 几十万点）按桶做 min/max 包络显示：
    # 每张子图最多画约 2 * PLOT_BUCKETS 个点，滚轮缩放时再按新的
    # x 范围重新分桶，放大到几千点以内就自动显示原始点。
    PLOT_BUCKETS = 2000

    @classmethod
    def _minmax_env(cls, seg, buckets, off=0):
        """把一段数据分成 buckets 桶，每桶保留 min / max 两个点（按出现顺序）。

        几十万点不能整条丢给 matplotlib（会卡好几秒）；按像素分桶取包络
        既快又不漏尖峰。用 2 维 reshape 一次向量化算完（逐桶 nanargmin
        在 30 万点 / 2000 桶时要 0.7 s，向量化后只要几毫秒）。
        返回 (x, y)，x 仍是原始点序号（1 起）。
        """
        n = len(seg)
        if n <= 0 or buckets <= 0:
            return np.empty(0), np.empty(0)
        w = (n + buckets - 1) // buckets
        buf = np.full(buckets * w, np.nan, dtype=float)
        buf[:n] = seg
        mat = buf.reshape(buckets, w)
        finite = np.isfinite(mat)
        has = finite.any(axis=1)                 # 桶里真有数据
        row_start = np.arange(buckets, dtype=np.int64) * w
        # 非有限值（NaN）不参与极值，全 NaN 的桶只输出一个 NaN 点占位
        lo = np.where(finite, mat, np.inf)
        hi = np.where(finite, mat, -np.inf)
        imin = lo.argmin(axis=1)
        imax = hi.argmax(axis=1)
        a_col = np.minimum(imin, imax)           # 先出现的点
        b_col = np.maximum(imin, imax)           # 后出现的点
        rows = np.arange(buckets)
        base = row_start + off + 1

        ok1 = np.where(has, row_start + a_col < n, row_start < n)
        ok2 = has & (b_col != a_col) & (row_start + b_col < n)
        xs = np.empty((buckets, 2), dtype=float)
        yv = np.empty((buckets, 2), dtype=float)
        ok = np.zeros((buckets, 2), dtype=bool)
        xs[:, 0] = base + a_col
        yv[:, 0] = mat[rows, a_col]
        ok[:, 0] = ok1
        xs[:, 1] = base + b_col
        yv[:, 1] = mat[rows, b_col]
        ok[:, 1] = ok2
        keep = ok.ravel()
        return xs.ravel()[keep], yv.ravel()[keep]

    @classmethod
    def _wave_xy(cls, y, lo=0, hi=None):
        """取 [lo, hi) 区间用于绘制的 (x, y, 是否压缩)。

        点数不超过 2 * PLOT_BUCKETS 时原样返回；否则做 min/max 包络。
        """
        n = len(y)
        if hi is None:
            hi = n
        lo = min(max(int(lo), 0), n)
        hi = min(max(int(hi), lo), n)
        m = hi - lo
        if m <= 0:
            return np.empty(0), np.empty(0), False
        if m <= cls.PLOT_BUCKETS * 2:
            return np.arange(lo + 1, hi + 1, dtype=float), y[lo:hi], False
        xs, yv = cls._minmax_env(y[lo:hi], cls.PLOT_BUCKETS, off=lo)
        return xs, yv, True

    def _bind_wave_zoom(self, ax):
        """给子图绑 xlim 变化回调：缩放后按可见范围重新取包络。

        每次 `_plot_wave` 都是在 `ax.clear()` 之后，clear 会把旧回调清掉，
        所以这里每次重新连接一次即可（重复连接也只是幂等的重采样）。
        """
        def _on_xlim(_ax):
            try:
                self._wave_zoom_resample(_ax)
            except Exception:       # noqa: BLE001
                pass

        ax.callbacks.connect("xlim_changed", _on_xlim)

    def _wave_zoom_resample(self, ax):
        """按当前 xlim 重取该子图的绘制数据（放大后能看到原始细节）。"""
        y = getattr(ax, "_gv_wave_raw", None)
        line = getattr(ax, "_gv_wave_line", None)
        if y is None or line is None or line.axes is not ax:
            return
        x0, x1 = ax.get_xlim()
        if not (np.isfinite(x0) and np.isfinite(x1)):
            return
        n = len(y)
        lo = min(max(int(np.floor(x0 - 1)), 0), n)
        hi = min(max(int(np.ceil(x1)), lo), n)
        if (lo, hi) == getattr(ax, "_gv_wave_span", None):
            return
        ax._gv_wave_span = (lo, hi)
        x, yv, _ds = self._wave_xy(y, lo, hi)
        line.set_data(x, yv)

    def _plot_wave(self, ax, y, color, linewidth, marker=None,
                   markersize=None):
        """画一条波形：超长时先做包络降采样，并记录原始 y 供缩放重取。

        返回是否发生了降采样（调用方拿它给标题/状态栏加提示）。
        """
        x, yv, ds = self._wave_xy(y)
        line, = ax.plot(x, yv, color=color, linewidth=linewidth,
                        marker=marker, markersize=markersize)
        ax._gv_wave_raw = y
        ax._gv_wave_line = line
        ax._gv_wave_span = (0, len(y))
        self._bind_wave_zoom(ax)
        return ds


    def _sync_canvas(self):
        """让 Figure / 位图与画布当前尺寸对齐，并按新高度重排边距。"""
        if not sync_canvas_size(self.canvas):
            return
        try:
            self._last_cv_size = (self.canvas.get_tk_widget().winfo_width(),
                                  self.canvas.get_tk_widget().winfo_height())
        except tk.TclError:
            pass
        self._wave_adjust()
        if self.log is None:
            return          # 还没数据，先不画
        try:
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass


    def _wave_adjust(self):
        """按当前查看模式 + 图表高度设子图边距。

        小窗口（图很矮）时：
          - top 收紧，否则总标题会和第一行子图标题叠在一起；
          - hspace 放大，否则上一行的 x 轴刻度会压到下一行的标题；
          - 刻度字号调小，让 6+1 个子图不至于糊成一团。
        """
        try:
            fig_h = self.fig.get_size_inches()[1]
        except Exception:   # noqa: BLE001
            fig_h = 8.0
        self._short_fig = fig_h < 5.6
        rows = getattr(self, "_n_rows", 4)
        top = 0.845 if self._short_fig else 0.90
        hspace = self._hspace_for(rows, self._short_fig)
        self._tick_fs = 7 if self._short_fig else 8
        if self.view_mode == "all" and getattr(self, "_gridspec", None) is not None:
            # 注意：用 GridSpec 建出来的子图，间距由 **GridSpec 自己**的
            # hspace/top/bottom 决定，`fig.subplots_adjust()` 对它无效。
            gs = self._gridspec
            gs.update(left=0.055, right=0.985, top=top, bottom=0.085,
                      hspace=hspace, wspace=0.22)
        else:
            self.fig.subplots_adjust(left=0.07, right=0.985, top=top,
                                     bottom=0.09)


    def _rebuild_axes(self):
        """按当前查看模式重建子图。

        「全览」按本文件实际有数据的通道动态排行列——有多少画多少：
          1 个通道 → 一行（跨满宽）
          n 个通道 → 两列若干行，奇数时最后一个跨两列
          有单通道数据（应变片 / IMU az）→ 最后整行
        """
        self.fig.clear()
        self.imu_axes = {}
        self.ax_strain = None
        self.ax_single = None
        self._gridspec = None
        self._n_rows = 1

        imu = list(self._avail_imu) if self._avail_imu else []
        if self.view_mode != "all" or (not imu and not self._has_strain):
            self.ax_single = self.fig.add_subplot(111)
            return

        n = len(imu)
        rows = (n + 1) // 2 + (1 if self._has_strain else 0)
        self._n_rows = max(1, rows)

        fig_h = self.fig.get_size_inches()[1]
        short = fig_h < 5.6
        top = 0.845 if short else 0.90
        hspace = self._hspace_for(rows, short)
        height_ratios = [1.0] * rows
        if self._has_strain:
            height_ratios[-1] = 1.2

        gs = _mpl.GridSpec(rows, 2, figure=self.fig,
                      height_ratios=height_ratios,
                      left=0.055, right=0.985, top=top,
                      bottom=0.085, hspace=hspace, wspace=0.24)
        self._gridspec = gs
        for k, ch in enumerate(imu):
            if n % 2 == 1 and k == n - 1:
                self.imu_axes[ch] = self.fig.add_subplot(gs[(n + 1) // 2 - 1, :])
            else:
                r, c = divmod(k, 2)
                self.imu_axes[ch] = self.fig.add_subplot(gs[r, c])
        if self._has_strain:
            self.ax_strain = self.fig.add_subplot(gs[rows - 1, :])


    @staticmethod
    def _hspace_for(rows, short):
        """子图行间距：行越少越紧凑；图很矮时要放大，否则刻度压到下一行标题。"""
        if short:
            return 0.95
        if rows >= 4:
            return 0.62
        if rows == 3:
            return 0.45
        return 0.34


    def _on_view_change(self, _event=None):
        """切换「六轴全览 / 单通道」后重建子图并重画。"""
        label_of = {v: k for k, v in self._view_items}
        self.view_mode = label_of.get(self.view_var.get(), "all")
        self._rebuild_axes()
        self.refresh(keep_sel=True)      # 还是同一块数据，选区继续有效


    def _on_reverse_toggle(self):
        """勾选 / 取消「倒序显示」后重画（波形与表格行序一起翻转）。"""
        if self.log is None:
            return
        self.refresh(keep_sel=True)      # 只是显示翻转，选区不变


    def _series(self, y):
        """返回绘图用的 y；勾选「倒序」时整体翻转（x 仍从 1 递增）。"""
        arr = np.asarray(y, dtype=float)
        if self.reverse_var.get():
            return arr[::-1]
        return arr


    # ---------------- 坐标轴范围（V34 起只留自动 + 手填两档） ----------------
    # 原「纵轴/横轴固定」的勾选回调、后台扫描（_ylim_start/_ylim_worker/_ylim_poll）、
    # _fixed_ylim / _fixed_xmax / _scan_scope_text 已随勾选框一起删除。
    # 留白规则不变：数据占画面 90%，两边各留 5%。

    @staticmethod
    def _pad_for(span, ratio=0.05):
        """留白量：让留白各占**画面**的 ratio（数据占 1-2*ratio）。

        `span` 是数据跨度。画面宽 = span + 2*pad，要求 pad/画面 = ratio，
        解得 pad = span*ratio/(1-2*ratio)。ratio=5% → span/18。
        """
        return max(1.0, span) * ratio / (1.0 - 2.0 * ratio)


    def _xlim_for(self, kind, n):
        """横轴右界（点序号）：本块点数。"""
        return self._x_range_for(kind, n)[2]


    def _x_range_for(self, kind, n):
        """横轴左右界：按本块点数，两边各留 5% 画面。

        kind 参数保留（历史签名），横轴现在只看本块——
        想固定横轴用「坐标范围」行手填。
        返回 (x0, x1, base)：base 是「数据到第几个点」，画轴标题时要用。
        """
        pad = self._pad_for(n - 1)
        return 1.0 - pad, n + pad, n


    @staticmethod
    def _xlabel_text(n, base):
        """横轴标题：现在恒为 1~n（base 保留是为了兼容旧签名）。"""
        return f"点序号 (1~{n})"


    # ---------------- 框选时段（截取一段给频谱页分析） ----------------

    def _sel_axes(self):
        """当前查看模式下可以框选的坐标轴列表。"""
        if self.view_mode == "all":
            axes = list(self.imu_axes.values())
            if self.ax_strain is not None:
                axes.append(self.ax_strain)
        else:
            axes = [self.ax_single] if self.ax_single is not None else []
        return [a for a in axes if a is not None]


    def _sel_axis_time(self, ax):
        """坐标轴对应序列的 (时间列, 点数)。"""
        if self.view_mode == "all":
            t = (self._cur_strain_t
                 if (self.ax_strain is not None and ax is self.ax_strain)
                 else self._cur_imu_t)
        else:
            t = (self._cur_strain_t if self.view_mode == "strain"
                 else self._cur_imu_t)
        if t is None:
            return None, 0
        return np.asarray(t, dtype=float), int(len(t))


    def _mpl_busy(self):
        """matplotlib 工具栏正在缩放/平移时，不抢它的左键。"""
        try:
            return bool(getattr(self.mpl_toolbar, "mode", ""))
        except (AttributeError, tk.TclError):
            return False


    def _x_to_idx(self, x, n):
        """把鼠标处的横坐标（点号 1..n）换算成**数据正序**的 1 起点点号。"""
        try:
            i = int(round(float(x)))
        except (TypeError, ValueError):
            return None
        i = min(max(i, 1), max(n, 1))
        if self.reverse_var.get():
            i = n + 1 - i          # 倒序显示时 x 与数据顺序相反
        return i


    def _sel_press(self, event):
        if (self.log is None or self._sel_state is not None
                or self._mpl_busy() or event is None or event.inaxes is None):
            return
        if event.inaxes not in self._sel_axes():
            return
        t, n = self._sel_axis_time(event.inaxes)
        if t is None or n < 2 or not np.all(np.diff(t) >= 0):
            return                      # 没有可靠时间列就不框选
        i0 = self._x_to_idx(event.xdata, n)
        if i0 is None:
            return
        self._sel_ax = event.inaxes     # 拖动只能在这一条上进行（各轴点数不同）
        self._sel_last = i0
        self._sel_state = (t, n, float(t[i0 - 1]), i0)


    def _sel_same_series(self, ax):
        """ax 是否和开始拖动的那条序列是同一套（用点数判断）。

        六轴子图点数一样、时间轴也一样，可以从 az 拖到 ay 再松手；
        应变片子图点数不同（64 vs 近千），拖过去就不认，免得选区乱跳。
        """
        if self._sel_ax is None or ax is None:
            return False
        if ax is self._sel_ax:
            return True
        try:
            return (self._sel_axis_time(ax)[1]
                    == self._sel_axis_time(self._sel_ax)[1])
        except (AttributeError, TypeError):
            return False


    def _sel_drag(self, event):
        if self._sel_state is None or event is None or event.inaxes is None:
            return
        t, n, _t0, _i0 = self._sel_state
        if not self._sel_same_series(event.inaxes):
            return
        i1 = self._x_to_idx(event.xdata, n)
        if i1 is None:
            return
        self._sel_last = i1          # 记一下，拖出画布后按它收尾
        self._sel_apply(i1, t, n)


    def _sel_apply(self, i1, t, n):
        """按当前拖到第 i1 点刷新选区、底色和标签。

        t / n 是开始拖动那条序列的时间列和点数：拖动过程中和松手收尾
        都可能用到它，所以显式传进来，不依赖中间被清掉的状态。
        """
        if self._sel_state is None or i1 is None or t is None or n is None:
            return
        _t0, _n, t0, i0 = self._sel_state
        t1 = float(t[i1 - 1])
        self.sel_time = (min(t0, t1), max(t0, t1))
        self.sel_idx = (min(i0, i1), max(i0, i1))
        self._sel_src_n = n
        self._sel_draw()
        self._sel_update_label()
        try:
            self.canvas.draw_idle()
        except Exception:                   # noqa: BLE001
            pass


    def _sel_finish(self, i1):
        """松开鼠标：定下选区（拖得太短就当取消）。

        阈值取 8 个采样点：手抖点一下通常只偏几个点，不算框选；
        频谱那边也要求至少 8 点才值得算。
        """
        if self._sel_state is None:
            return
        t, n, t0, i0 = self._sel_state
        if i1 is None:
            # 松手的位置不在坐标轴上（拖到子图之间的空白/画布外），
            # 按最后拖到的那个点定，别把已经拖出来的选区丢了
            i1 = self._sel_last
        if i1 is None or abs(i1 - i0) < 8:
            self._sel_state = None
            self._sel_clear()
            return
        # 松手点可能比最后一次拖动还远，按松手点再定一次型
        self._sel_apply(i1, t, n)
        self._sel_state = None
        self._sel_notify_spec()


    def _sel_release(self, event):
        """matplotlib 的松开（鼠标还在画布内）。"""
        if self._sel_state is None:
            return
        _t, n, _t0, _i0 = self._sel_state
        i1 = None
        if event is not None and self._sel_same_series(event.inaxes):
            i1 = self._x_to_idx(event.xdata, n)
        self._sel_finish(i1)


    def _sel_release_outside(self, _event=None):
        """tk 层的松开兜底：鼠标拖到画布外面才松手时用。"""
        if self._sel_state is not None:
            self._sel_finish(self._sel_last)


    def _sel_clear(self):
        """取消框选。"""
        had = self.sel_time is not None or self._sel_state is not None
        self._sel_state = None
        self._sel_ax = None
        self._sel_last = None
        self.sel_time = None
        self.sel_idx = None
        self._sel_src_n = 0
        self._sel_draw()
        self._sel_update_label()
        try:
            if had:
                self.canvas.draw_idle()
        except tk.TclError:
            pass
        self._sel_notify_spec()


    def _sel_draw(self):
        """给当前选中的时段在各子图上铺一块底色。

        选区按「时刻」存，这里再按每条序列自己的时间列换算成点号，
        所以应变片（64 点）和 IMU（近千点）上的高亮是同一段时间。
        倒序显示时同步左右镜像。
        """
        for ax in self._sel_axes():
            for p in list(ax.patches):
                if getattr(p, "_gv_sel", False):
                    p.remove()
        if self.sel_time is None and self.sel_idx is None:
            return
        for ax in self._sel_axes():
            t, n = self._sel_axis_time(ax)
            if n < 1:
                continue
            a = b = None
            if self.sel_time is not None and t is not None:
                lo = int(np.searchsorted(t, self.sel_time[0] - 1e-9, "left"))
                hi = int(np.searchsorted(t, self.sel_time[1] + 1e-9, "right"))
                if hi > lo:
                    a, b = lo + 1, min(hi, n)      # 1 起点闭区间
            elif (self.sel_idx is not None
                    and n == self._sel_src_n):     # 没有时间列时按点号兜底
                a, b = sorted(self.sel_idx)
            if a is None:
                continue
            if self.reverse_var.get():
                a, b = n + 1 - b, n + 1 - a
            p = ax.axvspan(a - 0.5, b + 0.5, color=SEL_BAND, alpha=0.32,
                           zorder=0.5, linewidth=0)
            p._gv_sel = True


    def _sel_update_label(self):
        """更新波形页顶部的选区说明。"""
        try:
            if self.sel_time is None:
                self.sel_var.set("未截取：在波形上按住左键拖一段，"
                                 "频谱会标出这一段的频段")
            else:
                d = (self.sel_time[1] - self.sel_time[0]) * 1000.0
                self.sel_var.set(f"已选 {self.sel_time[0]:.3f} ~ "
                                 f"{self.sel_time[1]:.3f} s（{d:.0f} ms）")
        except tk.TclError:
            pass


    def _sel_notify_spec(self):
        """选区变化后同步频谱页 / 计算页的选区开关。

        频谱页：只标出选中段频段，频谱主体仍按整段算，所以勾选状态只是
        「有没有选区就标不标」，在当前页时立即重画。
        计算页：仍按其「只算波形页选中的时段」开关决定是否重画。
        """
        sp = self.spec_panel
        if sp is not None:
            try:
                sp.sel_only_var.set(self.sel_time is not None)
            except (AttributeError, tk.TclError):
                pass
            try:
                if str(self.nb.select()) == str(self.page_spec):
                    sp.plot()
            except (tk.TclError, AttributeError):
                pass
        cp = self.calc_panel
        if cp is not None:
            try:
                on_calc = str(self.nb.select()) == str(self.page_calc)
                if on_calc and cp.follow_var.get():
                    cp.plot()
            except (tk.TclError, AttributeError):
                pass


    # ---------------- 画图 ----------------

    def _draw_all(self, strain, imu):
        """全览：每个有数据的 IMU 通道一张子图 + 底部单通道（应变片）。

        注意：新固件的 IMU 点数（可上千）和应变片点数（64）**不一样**，
        每路必须按自己的长度设 x 范围，不能统一用 strain 的长度。
        """
        n_imu = len(imu)
        mx, _my = self._manual_lims()   # X 全局；Y 按通道各取各的
        # 横轴左右界：按本块点数，两边各留 5% 画面
        x_lo, x_hi, _ = self._x_range_for("imu", n_imu)
        self._wave_downsampled = False

        for ch, ax in self.imu_axes.items():
            ax.clear()
            y = None
            if n_imu:
                col = imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)]
                if np.isfinite(col).any():
                    y = self._series(col)
            if y is not None:
                title = ""
                if n_imu:
                    ds = self._plot_wave(
                        ax, y, IMU_COLORS[ch], 1.3,
                        marker="o" if n_imu <= 200 else None,
                        markersize=2.2)
                    self._wave_downsampled = self._wave_downsampled or ds
                    if ds:
                        title = f"  ·  {n_imu} 点"
                ymin, ymax = np.nanmin(y), np.nanmax(y)
                ax.set_title(
                    f"{IMU_TITLES[ch]}    "
                    f"min={ymin:.0f}  max={ymax:.0f}  "
                    f"均值={np.nanmean(y):.1f}{title}",
                    fontsize=9.5, fontweight="bold")
                pad = self._pad_for(ymax - ymin)
                ax.set_ylim(ymin - pad, ymax + pad)
                ax.set_xlim(x_lo, x_hi)
                my = self._manual_ylim(ch)
                self._apply_manual(ax, mx, my)
                self._wave_zoom_resample(ax)
                self._note_out_of_range(ax, ymin, ymax, my)
            else:
                ax.set_title(f"{IMU_TITLES[ch]}  (本块无数据)", fontsize=9.5)
                ax.set_xticks([])
                ax.set_yticks([])
            ax.grid(True, alpha=0.3)
            ax.tick_params(labelsize=self._tick_fs)
            # 不画 x 轴标题：多行挤在一起时它会和下面一行的标题撞在一起，
            # 刻度值本身已经说明横轴是点序号。

        ax = self.ax_strain
        if ax is None:
            return
        ax.clear()
        n = len(strain)
        if n:
            raw = self._series(strain[:, 2])
            ds = self._plot_wave(ax, raw, STRAIN_COLOR, 1.4,
                                 marker="o", markersize=2.4)
            self._wave_downsampled = self._wave_downsampled or ds
            ax.set_title(
                f"{self._strain_name()}    min={raw.min():.0f}  "
                f"max={raw.max():.0f}  "
                f"均值={raw.mean():.1f}  峰峰值={raw.max() - raw.min():.0f}"
                + (f"  ·  {n} 点" if ds else ""),
                fontsize=10, fontweight="bold")
            pad = self._pad_for(raw.max() - raw.min())
            ax.set_ylim(raw.min() - pad, raw.max() + pad)
            x0, x1, base = self._x_range_for("strain", n)
            ax.set_xlim(x0, x1)
            my = self._manual_ylim("strain")
            self._apply_manual(ax, mx, my)
            self._wave_zoom_resample(ax)
            self._note_out_of_range(ax, float(raw.min()), float(raw.max()), my)
            if mx:
                ax.set_xlabel(f"点序号 ({mx[0]:g}~{mx[1]:g})", fontsize=8.5)
            else:
                ax.set_xlabel(self._xlabel_text(n, base), fontsize=8.5)
        else:
            ax.set_title(f"{self._strain_name()}  (无数据)", fontsize=10)
        ax.grid(True, alpha=0.3)
        ax.set_ylabel("raw", fontsize=8.5)
        ax.tick_params(labelsize=self._tick_fs)


    def _draw_single(self, strain, imu):
        """单通道大图：只看应变片或某一轴。"""
        ax = self.ax_single
        ax.clear()
        self._wave_downsampled = False

        ch = self.view_mode
        if ch == "strain":
            y0 = strain[:, 2] if len(strain) else np.empty(0)
            title = self._strain_name()
            color = STRAIN_COLOR
            ylab = "raw"
        else:
            k = IMU_CHANNELS.index(ch)
            y0 = imu[:, IMU_COL0 + k] if len(imu) else np.empty(0)
            title = IMU_TITLES[ch]
            color = IMU_COLORS[ch]
            ylab = "原始值"
            # 有些块只采到部分通道，缺的那路是全 NaN，当作"无数据"
            if len(y0) and not np.isfinite(y0).any():
                y0 = np.empty(0)

        if not len(y0):
            ax.text(0.5, 0.5, f"{title}：本块没有采集到数据",
                    ha="center", va="center", fontsize=12, color="#999999",
                    transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            ax.set_title(f"{title}  (无数据)", fontsize=11)
            return

        y = self._series(y0)
        n = len(y)
        ds = self._plot_wave(ax, y, color, 1.2,
                             marker="o" if n <= 200 else None,
                             markersize=2.4)
        self._wave_downsampled = ds
        ax.set_title(
            f"{title}    min={y.min():.0f}  max={y.max():.0f}  "
            f"均值={y.mean():.1f}  峰峰值={y.max() - y.min():.0f}  "
            f"（{n} 点{'，压缩显示' if ds else ''}）",
            fontsize=11, fontweight="bold")
        pad = self._pad_for(y.max() - y.min())
        ax.set_ylim(y.min() - pad, y.max() + pad)
        kind = "strain" if ch == "strain" else "imu"
        x0, x1, base = self._x_range_for(kind, n)
        ax.set_xlim(x0, x1)
        mx, my = self._manual_lims()
        my = self._manual_ylim(ch)
        self._apply_manual(ax, mx, my)
        self._wave_zoom_resample(ax)
        self._note_out_of_range(ax, float(y.min()), float(y.max()), my)
        if mx:
            ax.set_xlabel(f"点序号 ({mx[0]:g}~{mx[1]:g})", fontsize=9)
        else:
            ax.set_xlabel(self._xlabel_text(n, base), fontsize=9)
        ax.set_ylabel(ylab, fontsize=9)
        ax.grid(True, alpha=0.3)
        ax.tick_params(labelsize=8)
