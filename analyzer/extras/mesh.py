# -*- coding: utf-8 -*-
"""网床页：25 点网床拟合与曲面显示。

拆分自原单文件主程序，逻辑未改动。
"""

import math
import numpy as np
import tkinter as tk
from tkinter import ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import BAR_BG, UI_FONT
from analyzer.dsp.mesh import mesh_fit, mesh_formula_text
from analyzer.ui.kit import ToolTip, flowify

__all__ = ["MeshPanel"]


class MeshPanel(tk.Frame):
    """网床：左边「实测面」、右边「拟合面」，再加一张 25 点明细表。

    数据不是波形，而是固件每次调平结束后追加在日志末尾的那段网床结果
    （格式见 _parse_mesh_block）：
        X,Y,SOURCE,MESH_Z,FIT_Z,ERROR
    25 个点里 SOURCE=probe 是真测的，fit/idw 是缺角补点、由固件预测的。
    **补点行的 MESH_Z 不是实测**：固件会把预测值回填进这一列（与 FIT_Z 逐位
    相同、ERROR 为空），所以实测面和表格都只认 probe 点，补点位置留空。

    拟合公式可调：阶数 1~4、含不含交叉项、只用实测点还是全部点。
    默认「2 阶 + 含交叉项 + 只用实测点」= 固件 fit_quadratic_surface 那 6 项，
    所以算出来的拟合值应该和固件写出的 FIT_Z 基本一致；状态栏给出
    「与固件 FIT_Z 最大差」，对不上就说明口径理解偏了。
    """

    ORDERS = ["1 阶 · 平面 3 项", "2 阶 · 二次曲面 6 项",
              "3 阶 · 三次曲面 10 项", "4 阶 · 四次曲面 15 项"]

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._blocks = []
        self._key = None            # 当前日志的网床块指纹，判断要不要重建下拉
        self._narrow = None         # 画布是否窄到要上下叠放（<620px）
        self._build()

    # ---------------- 界面 ----------------

    def _build(self):
        F = (UI_FONT, 9)
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))
        tk.Label(r1, text="第几次调平", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        self.idx_var = tk.StringVar()
        self.idx_cb = ttk.Combobox(r1, textvariable=self.idx_var, state="readonly",
                                   width=30)
        self.idx_cb.pack(side=tk.LEFT, padx=(4, 12))
        self.idx_cb.bind("<<ComboboxSelected>>", lambda ev: self.plot())
        ToolTip(self.idx_cb,
                "日志里每次调平结束都会追加一段网床结果，这里按出现顺序列出。\n"
                "默认选最后一次（最新那次调平）。")

        tk.Label(r1, text="拟合公式", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        self.order_var = tk.StringVar(value=self.ORDERS[1])
        self.order_cb = ttk.Combobox(r1, textvariable=self.order_var,
                                     state="readonly", values=self.ORDERS,
                                     width=16)
        self.order_cb.pack(side=tk.LEFT, padx=(4, 8))
        self.order_cb.bind("<<ComboboxSelected>>", lambda ev: self.plot())
        ToolTip(self.order_cb,
                "拟合曲面的多项式阶数（z 对 x、y 的多项式）：\n"
                "1 阶 = 平面；2 阶 = 二次曲面（固件补点就是这 6 项）；\n"
                "3 / 4 阶能贴得更紧，但只有 25 个点，阶数越高越容易把噪声也拟合进去。")

        self.cross_var = tk.BooleanVar(value=True)
        cb = ttk.Checkbutton(r1, text="含交叉项", variable=self.cross_var,
                             command=self.plot)
        cb.pack(side=tk.LEFT)
        ToolTip(cb,
                "勾上：2 阶是 1, u, v, u², uv, v² 六项（固件口径）。\n"
                "去掉：不要 u·v、u²·v 这类交叉项，2 阶只剩 5 项。")
        flowify(r1)

        self.meas_var = tk.BooleanVar(value=True)

        r2 = tk.Frame(bar, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))
        self.status_var = tk.StringVar(value="")
        self.formula_var = tk.StringVar(value="")
        # 状态 + 公式合并成一个两行 Label：分成两个 Label 时下面那行会被
        # 父框架的高度吃掉一半（Tk 按首行高度请求，第二行被截）。
        self.info_var = tk.StringVar(value="")
        # 重算按钮放状态行右端：1000px 宽的窗口里，选项行再塞一个按钮就挤出界
        b = ttk.Button(r2, text="重算", style="GV.TButton", command=self.plot)
        b.pack(side=tk.RIGHT, padx=(8, 0))
        cb2 = ttk.Checkbutton(r2, text="只用实测点拟合", variable=self.meas_var,
                              command=self.plot)
        cb2.pack(side=tk.RIGHT, padx=(10, 0))
        ToolTip(cb2,
                "勾上：只用 SOURCE=probe 的点拟合，再把 fit/idw 点当未知量预测 ——\n"
                "这才是固件补点的真实过程（缺角那几个点本来就没参与拟合）。\n"
                "去掉：25 个点一起拟合；注意补点行的 MESH_Z 是固件回填的预测值，\n"
                "不是实测，混进来等于用预测值去约束拟合，只适合看整体形状。")
        self._info_lbl = tk.Label(r2, textvariable=self.info_var, anchor="w",
                                  background=BAR_BG, foreground="#333333",
                                  font=(UI_FONT, 9), justify="left")
        self._info_lbl.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        r2.bind("<Configure>", self._on_bar_resize)

        body = tk.Frame(self, bg="#ffffff")
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        # 右边表格先 pack（一行混用 LEFT/RIGHT 时先摆 RIGHT 的内容）
        right = tk.Frame(body, width=360, bg="#fafafa")
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)
        self._build_table(right)

        left = tk.Frame(body, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.fig = _mpl.Figure(figsize=(8.6, 4.6), dpi=100)
        # 用 add_axes 显式铺满：subplot + 3D 会在宽扁画布里留一大片空白
        # 两图之间留 5% 空隙给左边图的 Z 刻度；右边图右边也留一点
        self.ax_real = self.fig.add_axes([0.025, 0.030, 0.435, 0.860],
                                         projection="3d")
        self.ax_fit = self.fig.add_axes([0.525, 0.030, 0.435, 0.860],
                                        projection="3d")
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._relayout_job = None
        self.canvas.get_tk_widget().bind("<Configure>", self._on_canvas_resize,
                                         add="+")
        tbf = tk.Frame(left)
        tbf.pack(side=tk.BOTTOM, fill=tk.X)
        _mpl.NavigationToolbar2Tk(self.canvas, tbf)

    def _on_canvas_resize(self, event):
        """画布变窄时改成上下叠放：并排时每张只剩 170px，刻度全挤在一起。"""
        if self._relayout_job is not None:
            try:
                self.after_cancel(self._relayout_job)
            except tk.TclError:
                pass
        self._relayout_job = self.after(140, lambda: self._apply_layout(event.width))

    def _apply_layout(self, w=None):
        """宽画布左右并排；窄画布（<620px）上下叠放，并换小一号字。"""
        self._relayout_job = None
        if w is None:
            w = self.canvas.get_tk_widget().winfo_width()
        narrow = w < 620
        try:
            if not narrow:
                self.ax_real.set_position([0.025, 0.030, 0.435, 0.860])
                self.ax_fit.set_position([0.525, 0.030, 0.435, 0.860])
            else:
                self.ax_real.set_position([0.050, 0.517, 0.890, 0.435])
                self.ax_fit.set_position([0.050, 0.038, 0.890, 0.435])
        except (ValueError, AttributeError):
            return
        if narrow != getattr(self, "_narrow", None):
            self._narrow = narrow
            if self._blocks:
                try:
                    self.plot()          # 字号/标题按宽窄换一套
                    return
                except Exception:        # noqa: BLE001
                    pass
        self.canvas.draw_idle()

    def _build_table(self, parent):
        tk.Label(parent, text="25 点明细", background="#fafafa", foreground="#333333",
                 font=(UI_FONT, 9, "bold")).pack(anchor="w", padx=8,
                                                           pady=(8, 0))
        tk.Label(parent, text="★ = 该点没实测，由曲面补出", background="#fafafa",
                 foreground="#c00000", font=(UI_FONT, 8)).pack(
            anchor="w", padx=8, pady=(0, 2))
        holder = tk.Frame(parent, bg="#fafafa")
        holder.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=(8, 4), pady=(2, 8))
        self.tbl = tk.Text(holder, wrap="none", font=("Consolas", 9), bd=0,
                           background="#ffffff", highlightthickness=1,
                           highlightbackground="#e0e0e0",
                           tabs=(70, 136, 198, 256))
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.tbl.yview)
        self.tbl.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tbl.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tbl.tag_configure("head", font=("Consolas", 9, "bold"),
                               background="#f0f0f0", foreground="#333333")
        self.tbl.tag_configure("pred", foreground="#c00000")
        self.tbl.tag_configure("sum", background="#f7f7f7", foreground="#333333")
        self.tbl.configure(state="disabled")

    def _on_bar_resize(self, event):
        """状态行 / 公式行随窗口宽度换行，别被右边缘硬切。"""
        w = max(240, int(event.width) - 196)
        try:
            self._info_lbl.configure(wraplength=w)
        except tk.TclError:
            pass

    def _sync_info(self):
        """状态行 + 公式行合成一个两行文本。"""
        s = self.status_var.get()
        f = self.formula_var.get()
        self.info_var.set(s + (("\n" + f) if f else ""))

    # ---------------- 取数 ----------------

    def on_show(self):
        """切到本页：重新从当前日志取网床块，当前选择尽量保持不变。"""
        log = getattr(self.viewer, "log", None)
        blocks = list(getattr(log, "mesh_blocks", None) or [])
        key = (getattr(log, "path", ""), len(blocks),
               blocks[0]["time"] if blocks else "",
               blocks[-1]["time"] if blocks else "")
        if key != self._key:
            self._key = key
            self._blocks = blocks
            self._refresh_combo()
        if not self._blocks:
            self.status_var.set("这份日志里没有网床数据")
            self.formula_var.set("")
            self._sync_info()
            self._fill_table([], [], None)
            if getattr(log, "fmt", "") in ("imu_csv", "yraw_csv"):
                self._draw_empty("这份日志是连续采样 / 逐帧加速度 CSV，\n"
                                 "没有网床坐标和 MESH_Z 网格数据。\n"
                                 "（只有 probe 日志调平结束后追加的网床段才有）")
            else:
                self._draw_empty("这份日志里没有网床数据\n"
                                 "（只有 probe 日志、并且调平结束后才会追加\n"
                                 "X,Y,SOURCE,MESH_Z,FIT_Z,ERROR 那一段）")
            return
        self.plot()

    def _refresh_combo(self):
        labels = []
        for i, b in enumerate(self._blocks):
            t = (b.get("time") or "无时间").strip()
            # 只留 HH:MM:SS：日期对一堆「第 N 次」没有区分度，还占宽
            if " " in t:
                t = t.split(" ")[-1]
            nf = sum(1 for r in b["rows"] if r["src"] != "probe")
            labels.append("第 %d 次 · %s · %d 点%s"
                          % (i + 1, t, len(b["rows"]),
                             ("（%d 预测）" % nf) if nf else ""))
        self.idx_cb.configure(values=labels)
        if labels:
            # 默认看最后一次调平的结果
            self.idx_cb.current(len(labels) - 1)
            self.idx_var.set(labels[-1])
        else:
            self.idx_var.set("")

    def _cur_index(self):
        i = self.idx_cb.current()
        if i < 0 or i >= len(self._blocks):
            i = len(self._blocks) - 1
        return max(0, i)

    # ---------------- 计算 + 画图 ----------------

    @staticmethod
    def _grid(rows, pred):
        """25 点摆成网格 → (X, Y, 实测矩阵, 拟合矩阵, 来源矩阵)。缺的点是 NaN。

        注意：SOURCE=fit/idw 的行，日志里的 MESH_Z 是固件把**预测值回填**
        进去的（和 FIT_Z 逐位相同、ERROR 为空），它不是实测值。所以实测矩阵
        只收 probe 点，补点位置留 NaN —— 画出来就是一个空角，而不是拿预测值
        冒充实测。
        """
        xs = sorted({round(r["x"], 3) for r in rows})
        ys = sorted({round(r["y"], 3) for r in rows})
        xi = {x: i for i, x in enumerate(xs)}
        yi = {y: j for j, y in enumerate(ys)}
        Z = np.full((len(ys), len(xs)), np.nan)
        F = np.full((len(ys), len(xs)), np.nan)
        S = np.full((len(ys), len(xs)), "", dtype=object)
        for k, r in enumerate(rows):
            j = yi[round(r["y"], 3)]
            i = xi[round(r["x"], 3)]
            if r["src"] == "probe":
                Z[j, i] = r["mesh"]
            S[j, i] = r["src"]
            if k < len(pred) and pred[k] is not None:
                F[j, i] = pred[k]
        X, Y = np.meshgrid(np.array(xs, float), np.array(ys, float))
        return X, Y, Z, F, S

    def plot(self):
        if not self._blocks:
            return
        idx = self._cur_index()
        blk = self._blocks[idx]
        rows = blk["rows"]
        try:
            order = int(str(self.order_var.get()).split()[0])
        except (ValueError, IndexError):
            order = 2
        try:
            fit = mesh_fit(rows, order=order, cross=bool(self.cross_var.get()),
                           measured_only=bool(self.meas_var.get()))
        except ValueError as e:
            self.status_var.set("拟合失败：%s" % e)
            self.formula_var.set("")
            self._sync_info()
            self._draw_empty("拟合失败\n%s" % e)
            self._fill_table(rows, [None] * len(rows), None)
            return

        pred = fit["pred"]
        X, Y, Z, F, S = self._grid(rows, pred)
        self._draw(X, Y, Z, F, rows, blk, idx, fit, order)
        self._fill_table(rows, pred, fit)
        self._set_status(rows, pred, blk, idx, fit)

    @staticmethod
    def _nice_ticks(lo, hi, n=5):
        """在 [lo, hi] 里挑 n 个「整」刻度（步长取 0.05 / 0.1 / 0.2 这种）。"""
        span = max(hi - lo, 1e-6)
        raw = span / max(1, n - 1)
        for step in (0.01, 0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 1.0, 2.0, 5.0):
            if raw <= step:
                break
        else:
            step = math.ceil(raw)
        start = math.ceil(lo / step) * step
        vals = []
        v = start
        while v <= hi + 1e-9:
            vals.append(round(v, 4))
            v += step
        if len(vals) < 2:
            vals = [round(lo, 4), round(hi, 4)]
        return vals

    @staticmethod
    def _surface_quads(ax, X, Y, Z, lo, hi):
        """按格子画四边形曲面，**四个角都有值才画**，缺角就留空洞。

        不用 `plot_surface`：它对含 NaN 的格子处理不干净（缺角会被画成
        稀奇古怪的面片，看着像是补了一块）。自己拼四边形最直观 ——
        没测的角就是空的，不会拿预测值冒充实测。
        """
        from matplotlib.colors import Normalize
        from mpl_toolkits.mplot3d.art3d import Poly3DCollection
        try:
            from matplotlib import colormaps
            cmap = colormaps["coolwarm"]
        except Exception:                      # 老版本 matplotlib
            import matplotlib.cm as _cm
            cmap = _cm.get_cmap("coolwarm")
        norm = Normalize(vmin=lo, vmax=hi)
        polys, cols = [], []
        ny, nx = Z.shape
        for j in range(ny - 1):
            for i in range(nx - 1):
                zq = Z[j:j + 2, i:i + 2]
                if not np.all(np.isfinite(zq)):
                    continue
                polys.append([(X[j, i], Y[j, i], Z[j, i]),
                              (X[j, i + 1], Y[j, i + 1], Z[j, i + 1]),
                              (X[j + 1, i + 1], Y[j + 1, i + 1], Z[j + 1, i + 1]),
                              (X[j + 1, i], Y[j + 1, i], Z[j + 1, i])])
                cols.append(cmap(norm(float(zq.mean()))))
        if not polys:
            return None
        pc = Poly3DCollection(polys, facecolors=cols, edgecolors="#4a4a4a",
                              linewidths=0.4, antialiased=True)
        ax.add_collection3d(pc)
        return pc

    def _draw(self, X, Y, Z, F, rows, blk, idx, fit, order):
        for ax in (self.ax_real, self.ax_fit):
            ax.clear()
            ax.set_axis_on()

        vals = np.concatenate([Z[np.isfinite(Z)].ravel(),
                               F[np.isfinite(F)].ravel()])
        if vals.size:
            lo, hi = float(vals.min()), float(vals.max())
        else:
            lo, hi = -0.1, 0.1
        if hi - lo < 1e-6:
            lo, hi = lo - 0.05, hi + 0.05
        pad = (hi - lo) * 0.08

        # 两张面共用同一套颜色上下限，颜色/高度才可比
        # 注意：3D 轴上**不能**用 set_major_locator（mpl 3.8 会把 z 刻度算到
        # 画布外，标签直接消失），只能显式 set_zticks / set_xticks。
        from matplotlib.ticker import FormatStrFormatter
        narrow = bool(self._narrow)
        fs_lbl = 7 if narrow else 8
        fs_tick = 6 if narrow else 7
        zoom = 1.00 if narrow else 1.15
        zticks = self._nice_ticks(lo - pad, hi + pad, 4 if narrow else 5)
        for ax, M in ((self.ax_real, Z), (self.ax_fit, F)):
            if np.isfinite(M).any():
                self._surface_quads(ax, X, Y, M, lo, hi)
                # 自己拼四边形不会自动扩坐标范围，这里显式给（留 2% 余量）
                x0, x1 = float(X.min()), float(X.max())
                y0, y1 = float(Y.min()), float(Y.max())
                mx, my = (x1 - x0) * 0.02, (y1 - y0) * 0.02
                ax.set_xlim(x0 - mx, x1 + mx)
                ax.set_ylim(y0 - my, y1 + my)
            ax.set_xlabel("X (mm)", fontsize=fs_lbl, labelpad=0)
            ax.set_ylabel("Y (mm)", fontsize=fs_lbl, labelpad=0)
            # label 用默认的「沿轴旋转」，改成横排会挤到右边那张图下面
            ax.set_zlabel("Z (mm)", fontsize=fs_lbl, labelpad=2)
            # x / y 刻度就打在实际测点坐标上（5 / 40 / 75 / 110 / 145）
            ax.set_xticks(np.round(X[0], 3))
            ax.set_yticks(np.round(Y[:, 0], 3))
            ax.set_zticks(zticks)
            ax.zaxis.set_major_formatter(FormatStrFormatter("%.2f"))
            ax.tick_params(labelsize=fs_tick, pad=0)
            ax.set_zlim(lo - pad, hi + pad)
            ax.view_init(elev=30, azim=-58)
            try:
                ax.set_box_aspect((1.0, 1.0, 0.85), zoom=zoom)
            except TypeError:              # 老 matplotlib 没有 zoom 参数
                ax.set_box_aspect((1.0, 1.0, 0.58))
            except Exception:              # noqa: BLE001
                pass

        # 实测面只叠真测点（黑点）。补点**没有实测值**（日志里的 MESH_Z 是
        # 固件回填的预测值），所以不能往实测面上放，改在右边拟合面上用
        # 黄底红边标出来 —— 表示「这个角是算出来的」。
        mx = [r["x"] for r in rows if r["src"] == "probe"]
        my = [r["y"] for r in rows if r["src"] == "probe"]
        mz = [r["mesh"] for r in rows if r["src"] == "probe"]
        if mx:
            self.ax_real.scatter(mx, my, mz, s=9, c="#222222", depthshade=False)
        fx, fy, fz = [], [], []
        for k, r in enumerate(rows):
            if r["src"] == "probe":
                continue
            p = fit["pred"][k] if k < len(fit["pred"]) else None
            if p is None or not np.isfinite(p):
                continue
            fx.append(r["x"])
            fy.append(r["y"])
            fz.append(p)
        if fx:
            self.ax_fit.scatter(fx, fy, fz, s=52, c="#ffd400",
                                edgecolors="#b00000", linewidths=1.3,
                                depthshade=False)
        n_probe = len(mx)

        t = (blk.get("time") or "").strip()
        if narrow:
            # 窄画布上下叠，每张只有 200px 高：标题会压到上一张的 X 轴标签上，
            # 所以不用 axes 标题，改成画在图内左上角的小字。
            self.ax_real.text2D(0.03, 0.96, "实测 MESH_Z · %d/%d 点" % (n_probe, len(rows)),
                                transform=self.ax_real.transAxes,
                                fontsize=8, fontweight="bold", color="#333333",
                                va="top")
            self.ax_fit.text2D(0.03, 0.96, "拟合 · %d 阶 %d 项" % (order, len(fit["terms"])),
                               transform=self.ax_fit.transAxes, fontsize=8,
                               fontweight="bold", color="#333333", va="top")
            self.fig.suptitle("第 %d 次 · Z %+.2f ~ %+.2f mm" % (idx + 1, lo, hi),
                              fontsize=8.5, fontweight="bold", y=0.992)
        else:
            self.ax_real.set_title("实测网床 MESH_Z · %d/%d 点" % (n_probe, len(rows)),
                                   fontsize=9.5, fontweight="bold")
            self.ax_fit.set_title("拟合曲面 · %d 阶 %d 项" % (order, len(fit["terms"])),
                                  fontsize=9.5, fontweight="bold")
            self.fig.suptitle("第 %d 次调平%s　Z %+.3f ~ %+.3f mm"
                              % (idx + 1, ("　" + t) if t else "", lo, hi),
                              fontsize=10, fontweight="bold", y=0.975)
        self.canvas.draw_idle()

    def _draw_empty(self, msg):
        for ax in (self.ax_real, self.ax_fit):
            ax.clear()
            ax.set_axis_off()
            ax.text2D(0.5, 0.5, msg, transform=ax.transAxes, ha="center",
                      va="center", fontsize=9.5, color="#888888", linespacing=1.6)
        self.fig.suptitle("网床平面图", fontsize=10, fontweight="bold", y=0.975)
        self.canvas.draw_idle()

    def _fill_table(self, rows, pred, fit):
        self.tbl.configure(state="normal")
        self.tbl.delete("1.0", tk.END)
        self.tbl.insert("end", "X, Y\t实测\t拟合\t偏差\t★来源\n", "head")
        nmax = 0.0
        for k, r in enumerate(rows):
            p = pred[k] if k < len(pred) else None
            pred_pt = r["src"] != "probe"
            src = "实测" if not pred_pt else ("预测" if r["src"] == "fit" else "插值")
            ok_p = p is not None and np.isfinite(p)
            if pred_pt:
                # 补点行日志里的 MESH_Z 是固件回填的预测值（和 FIT_Z 逐位相同），
                # 不是实测 —— 所以「实测」「偏差」都留空，只给拟合值 + ★ 标记。
                self.tbl.insert("end", "%.0f,%.0f\t—\t%s\t—\t★ %s\n"
                                % (r["x"], r["y"],
                                   ("%+.4f" % p) if ok_p else "—", src),
                                ("pred",))
                continue
            if not ok_p:
                self.tbl.insert("end", "%.0f,%.0f\t%+.4f\t—\t—\t  %s\n"
                                % (r["x"], r["y"], r["mesh"], src))
                continue
            dev = r["mesh"] - p
            nmax = max(nmax, abs(dev))
            self.tbl.insert("end", "%.0f,%.0f\t%+.4f\t%+.4f\t%+.4f\t  %s\n"
                            % (r["x"], r["y"], r["mesh"], p, dev, src))
        if fit is not None:
            self.tbl.insert("end", "\n", "sum")
            self.tbl.insert("end", "最大偏差  %.4f mm\n" % nmax, "sum")
            self.tbl.insert("end", "拟合 RMS  %.4f mm\n" % fit["rms"], "sum")
            self.tbl.insert("end", "★ = 补点，无实测值\n", "sum")
        self.tbl.configure(state="disabled")

    def _set_status(self, rows, pred, blk, idx, fit):
        nm = sum(1 for r in rows if r["src"] == "probe")
        nf = len(rows) - nm
        # 偏差只在**实测点**上算：补点行的 MESH_Z 是固件回填的预测值，
        # 跟拟合值比永远等于 0，混进来会把「最大偏差」稀释掉。
        devs = [abs(r["mesh"] - p) for r, p in zip(rows, pred)
                if r["src"] == "probe" and p is not None and np.isfinite(p)]
        maxd = max(devs) if devs else 0.0
        fw = [abs(p - r["fit"]) for r, p in zip(rows, pred)
              if np.isfinite(r.get("fit", np.nan))]
        fwmax = max(fw) if fw else 0.0
        msg = ("%d 点（实测 %d / 补点 %d，补点无实测值）　拟合用 %d 点　最大偏差 %.4f mm"
               % (len(rows), nm, nf, fit["used"], maxd))
        if fit["fallback"]:
            msg += "　（实测点不够 %d 项，已退回全部点）" % len(fit["terms"])
        if blk.get("z_offset"):
            msg += "　z_offset=%+.4f" % blk["z_offset"]
        self.status_var.set(msg)
        # 和固件的对比放第二行：状态行在 1000px 窗口里只放得下一行，
        # 塞太多数值会被换行吃掉
        self.formula_var.set("%s　｜与固件 FIT_Z 最大差 %.4f mm"
                             % (mesh_formula_text(fit["terms"]), fwmax))
        self._sync_info()
