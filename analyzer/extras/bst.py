# -*- coding: utf-8 -*-
"""偏移页：块头 bst_zoft 等数值的逐点分布。

拆分自原单文件主程序，逻辑未改动。
"""

import csv
import os
import re
import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import BAR_BG, SEL_BAND, UI_FONT
from analyzer.dsp.bst import (
    BST_OK_COLORS, BST_OK_RANGE, BST_OK_STD, BST_SAMPLES_PER_POINT, _BST_KV_RE,
    _BST_SEQ_RE, _BST_SKIP, _bst_fmt, _bst_xy,
)
from analyzer.ui.kit import ToolTip, flowify

__all__ = ["BstPanel"]


class BstPanel(tk.Frame):
    """偏移：逐点看块头里的 bst_zoft（峰值偏移，mm），给出中位数与极差。

    数据就是主窗口**当前这份日志**：每个块的块头（`--- #N k=v ... ---`
    或 probe 的块头）里所有 `key=数值` 都会收进来，下拉默认选 bst_zoft，
    也能切 bst_indx / rot_indx / trigger_z 等任何数值字段。

    左图一个点一个值（中位数虚线 + 极差色带 + 最高最低标注），右图看取值
    分布（不同取值少时画计数条，多了转直方图），下表逐条明细。点一行左图
    就圈出来，双击直接跳到那个块的波形去核对。
    """

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._key = None         # (路径, 块数, id(log))：变了才重扫
        self.rows = []           # 每块一条 dict：no/pt/smp/x/y + 块头数值
        self.fields = []         # 下拉里的字段（按出现次数排，bst_zoft 第一）
        self.metric = "bst_zoft"
        self.stats = None
        self._vals = np.zeros(0)
        self._all_disp = np.zeros(0)  # 全部测点的显示值：热点图不受「点」筛选影响
        self._hl = []            # 左图上的高亮 artist
        self._sel = None         # 选中的块索引（0 起）
        self._hm_cells = {}      # 达标图 (行, 列) -> 测点分组号
        self._hm_cursor = None   # 当前鼠标指针样式（手型 / 默认）
        # 「3点取中位」开关：勾上后每 3 次探测取一个中位数，
        # 极差/均值/标准差、两张图、下表、CSV 都按组中位数来算；
        # 不勾则按原来「全部一起算」的方式。
        self.group3_var = tk.BooleanVar(value=False)
        self._grp_range = {}     # 代表行索引 -> (组内起止探测序号)，表格显示用
        self._grp_xy = {}        # 点号 -> 坐标文本 "X=..., Y=..."
        self._hm_cbar = None     # 探点图色标；每次刷新必须先移除旧的再建
        # 合并模式（FolderLog：打开文件夹 / 目录栏多选）的块里没有块头原文，
        # 只有 (文件, 偏移)，扫块头时按偏移补读一行，句柄缓存在这里。
        self._head_fh = {}
        self._build()

    # ---------------- 界面 ----------------

    def _build(self):
        F = (UI_FONT, 9)
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        tk.Label(bar, text="指标", background=BAR_BG, foreground="#333",
                 font=F).pack(side=tk.LEFT, padx=(10, 3))
        self.metric_var = tk.StringVar(value=self.metric)
        self.metric_cb = ttk.Combobox(bar, textvariable=self.metric_var,
                                      width=15, state="readonly")
        self.metric_cb.pack(side=tk.LEFT, pady=6)
        self.metric_cb.bind("<<ComboboxSelected>>", self._on_metric)
        ToolTip(self.metric_cb,
                "块头里能取到的数值字段，默认 bst_zoft（峰值偏移，mm）。\n"
                "字段来自每个块的块头，比如\n"
                "  --- #1 bst_indx=62 std_indx=62 rot_indx=63 bst_zoft=0.0050 ---\n"
                "换一种日志，这里会列它自己有的字段（trigger_z、bst_pose …）。\n\n"
                "块头的 #N 是同一个测点内的第几次探测。\n"
                "偏移页按日志里的 X/Y 坐标分点，坐标相同的块归为一个点，\n"
                "下拉框和明细表只显示坐标，统计条上的「次探测」是记录条数。")

        tk.Label(bar, text="坐标", background=BAR_BG, foreground="#333",
                 font=F).pack(side=tk.LEFT, padx=(12, 3))
        self.point_var = tk.StringVar(value="全部")
        self.point_cb = ttk.Combobox(bar, textvariable=self.point_var,
                                     width=8, state="readonly")
        self.point_cb.pack(side=tk.LEFT, pady=6)
        self.point_cb.bind("<<ComboboxSelected>>", self._on_point)
        ToolTip(self.point_cb,
                "按日志里的热床坐标 X/Y 分点：同一个坐标就是一个点，\n"
                "下拉里直接显示坐标（不显示点号）。\n"
                "选「全部」看整体，选某个坐标就只看那个点的探测。\n"
                "也可以直接点击下方「探点达标图」里的格子来切换。\n"
                "统计、三张图和下表都会跟着变。")

        # 「3点取中位」：每 3 次探测一组，取中位数，后面统计都按组中位数来。
        # 用 Checkbutton（复核框）而不是一次性按钮——用户可以随时切回来
        # 对比「全部一起算」的原结果。
        self.group3_cb = tk.Checkbutton(
            bar, text="3点取中位", variable=self.group3_var,
            command=self._on_group3, background=BAR_BG, foreground="#333",
            activebackground=BAR_BG, selectcolor="#ffffff",
            font=F, cursor="hand2")
        self.group3_cb.pack(side=tk.LEFT, padx=(12, 2), pady=6)
        ToolTip(self.group3_cb,
                "勾上：每个测点内按顺序每 3 次探测分一组，取每组的中位数。\n"
                "      中位数 / 极差 / 均值 / 标准差、两张图、明细表和 CSV\n"
                "      全部改为基于这些『组中位数』计算（末尾不足 3 次\n"
                "      的零头也单独成组，不丢数据）。\n\n"
                "不勾（默认）：和以前一样，把范围内所有探测值放在一起算。")

        self.stat_var = tk.StringVar(value="—")
        tk.Label(bar, textvariable=self.stat_var, background=BAR_BG,
                 foreground="#333", font=F).pack(side=tk.LEFT, padx=(14, 4))

        ttk.Button(bar, text="跳到该块波形", command=self._jump,
                   style="GV.TButton").pack(side=tk.RIGHT, padx=(2, 8), pady=6)
        ttk.Button(bar, text="导出 CSV", command=self.export_csv,
                   style="GV.TButton").pack(side=tk.RIGHT, padx=(4, 2), pady=6)
        flowify(bar)

        # 表格先占底部分配空间，图再吃剩下的，窗口变矮时图先让位。
        # 高度写死：不写死的话 pack 会按 Treeview 的请求高度算，最后一行
        # 常被压掉几个像素，看着像被窗口切了。
        self._tbl = tbl = tk.Frame(self, background="#f5f5f5", height=178)
        tbl.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(2, 6))
        tbl.pack_propagate(False)

        cols = ("no", "xy", "smp", "val", "dev", "pct")
        titles = {"no": "#", "xy": "坐标", "smp": "本点第几次",
                  "val": "值", "dev": "偏离中位", "pct": "相对中位 %"}
        self.tree = ttk.Treeview(tbl, columns=cols, show="headings",
                                 height=6, selectmode="browse")
        for c in cols:
            self.tree.heading(c, text=titles[c])
            self.tree.column(c, width=110, minwidth=50, anchor="center",
                             stretch=True)
        self.tree.column("no", width=60, anchor="center", stretch=False)
        vs = ttk.Scrollbar(tbl, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vs.pack(side=tk.LEFT, fill=tk.Y)
        self.tree.bind("<<TreeviewSelect>>", self._on_pick)
        self.tree.bind("<Double-1>", lambda e: self._jump())
        self.tree.bind("<Configure>", self._fit_cols)

        box = tk.Frame(self, background="#f5f5f5")
        box.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=(2, 0))
        self.fig = _mpl.Figure(figsize=(12.0, 4.0), dpi=100)
        # 上排：逐次值 + 取值分布；下排：热床探点达标图（跨两列）。
        gs = self.fig.add_gridspec(2, 2, height_ratios=[1.15, 1.0])
        self.ax1 = self.fig.add_subplot(gs[0, 0])
        self.ax2 = self.fig.add_subplot(gs[0, 1])
        self.ax3 = self.fig.add_subplot(gs[1, :])
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=box)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH,
                                         expand=True)
        self.canvas.mpl_connect("button_press_event", self._on_heat_click)
        self.canvas.mpl_connect("motion_notify_event", self._on_heat_hover)
        self.bind("<Configure>", self._on_resize, add="+")

    def _fit_cols(self, evt=None):
        """各列按比例铺满表格宽度（坐标列放 X/Y，给宽一点）。"""
        w = self.tree.winfo_width() - 18
        if w < 300:
            return
        ratios = {"no": 0.5, "xy": 2.0, "smp": 0.9,
                  "val": 1.6, "dev": 1.6, "pct": 1.6}
        tot = sum(ratios.values())
        for c, r in ratios.items():
            self.tree.column(c, width=max(48, int(w * r / tot)))

    # ---------------- 取数 ----------------

    def on_show(self):
        """切到本页 / 换文件时调用。"""
        log = getattr(self.viewer, "log", None)
        key = (getattr(log, "path", "") or "", getattr(log, "n_blocks", 0),
               id(log))
        if key != self._key:
            self._key = key
            self._rescan()
        elif not self.rows:
            self._rescan()

    def _kv_of(self, log, i):
        """取第 i 块块头里的 k=v（能用的字典）。

        「打开文件夹 / 目录栏多选」用的是 FolderLog：它的块只记
        (文件, 偏移, 长度)，不留块头原文 —— 这时按偏移去文件里补读
        一行块头，合并模式下偏移页才照样能取到 bst_zoft 等指标。
        """
        try:
            b = log.block_meta(i)
        except Exception:                          # noqa: BLE001
            try:
                b = log.blocks[i]
            except Exception:                      # noqa: BLE001
                return {}, {}
        if not isinstance(b, dict):
            return {}, {}
        kv = b.get("kv")
        if isinstance(kv, dict) and kv:
            return b, kv
        head = b.get("head") or ""
        if not head:
            head = self._head_from_disk(b)
        kv = dict(_BST_KV_RE.findall(head)) if head else {}
        return b, kv

    def _head_from_disk(self, b):
        """按 (文件, 偏移) 补读块头那一行；没有这两项就直接返回空。"""
        path, off = b.get("path"), b.get("offset")
        if not path or off is None:
            return ""
        fh = self._head_fh.get(path)
        if fh is None:
            try:
                fh = open(path, "rb")
            except OSError:
                return ""
            self._head_fh[path] = fh
        try:
            fh.seek(int(off))
            line = fh.readline(16384)
        except (OSError, ValueError):
            return ""
        return line.decode("utf-8", "ignore").strip()

    def _close_head_fh(self):
        for fh in self._head_fh.values():
            try:
                fh.close()
            except Exception:                      # noqa: BLE001
                pass
        self._head_fh.clear()

    def _rescan(self):
        """把当前日志所有块的块头数值收进来。"""
        log = getattr(self.viewer, "log", None)
        self.rows, self.fields = [], []
        self._grp_xy = {}          # 换文件清掉上一份的点坐标
        self._close_head_fh()      # 上一轮补读块头用的文件句柄
        if log is None or not getattr(log, "n_blocks", 0):
            self._draw_empty("还没打开文件\n（先在上面打开一份日志，"
                             "这块会自动列出每个块头的 bst_zoft）")
            self._clear_all()
            return

        seen = {}
        grp = 1
        cnt = 0
        prev_seq = None
        prev_pt = None
        prev_xy = None
        # 坐标 -> 连续点号（1,2,3…按首次出现顺序）。
        # 不能拿块号当点号：块头的 P1/P2… 前缀会让块号每块 +1，
        # 于是同坐标的点号变成 1、6、11… 这种跳号。
        xy_keys = {}                 # 坐标 (x,y) -> 连续点号
        xy_cnt = {}                  # 坐标 (x,y) -> 该点内第几次探测
        next_g = 1
        for i in range(log.n_blocks):
            b, kv = self._kv_of(log, i)
            head = b.get("head") or ""
            m = _BST_SEQ_RE.match(head)
            seq = int(m.group(1)) if m else None
            pt = b.get("point")
            # 坐标：优先用 PointLog 分组头解析出的 x/y；块头自己的 X=/Y=
            # 也兜底取一下（有些日志分组头没坐标、只有记录头带 X=.. Y=..）。
            bx, by = b.get("x"), b.get("y")
            if bx is None or by is None:
                hx = kv.get("X", kv.get("x"))
                hy = kv.get("Y", kv.get("y"))
                try:
                    if bx is None and hx is not None:
                        bx = float(hx)
                    if by is None and hy is not None:
                        by = float(hy)
                except (TypeError, ValueError):
                    pass
            # 把坐标量化成键（0.001 mm 精度），同一物理位置算同一个点。
            try:
                cur_xy = (round(float(bx), 3), round(float(by), 3)) \
                    if (bx is not None and by is not None) else None
            except (TypeError, ValueError):
                cur_xy = None

            # 换点的判据（按优先级）：
            #   0. 热床坐标变了（P1 #1 X=.. Y=.. 这类块头没有 #N 序号，
            #      唯一可靠的分点依据就是坐标）——同坐标重复出现归回原点号
            #   1. 本点已经满 100 条 → 下一条起是新点
            #   2. 序号回到 1 / 倒退（每个点从头数）
            #   3. PointLog 的 `=== POINT #N ===` 分组变了
            first = False
            if i > 0:
                if cur_xy is not None and prev_xy is not None \
                        and cur_xy != prev_xy:
                    first = True
                elif cur_xy is None:
                    # 没坐标才用序号 / 100 条 / 测点号这些兜底判据
                    if cnt >= BST_SAMPLES_PER_POINT:
                        first = True
                    elif seq is not None and prev_seq is not None \
                            and seq <= prev_seq:
                        first = True
                    elif pt is not None and prev_pt is not None and pt != prev_pt:
                        first = True
            if first:
                grp += 1
                cnt = 0
            cnt += 1
            prev_seq, prev_pt, prev_xy = seq, pt, cur_xy
            if cur_xy is not None:
                # 按坐标分配连续点号；同坐标（哪怕不连续出现）永远归回同一点
                if cur_xy not in xy_keys:
                    xy_keys[cur_xy] = next_g
                    next_g += 1
                g = xy_keys[cur_xy]
                # 「本点第几次」按该坐标自己的块数累加，不受 P1/P2 前缀影响
                k = xy_cnt.get(cur_xy, 0) + 1
                xy_cnt[cur_xy] = k
            else:
                # 没有坐标的日志（probe / 网格）：沿用序号 / 测点号 / 分号
                g = grp if seq is not None else (pt if pt is not None else grp)
                k = cnt
            d = {"no": i + 1, "grp": g, "k": k, "seq": seq, "pt": pt,
                 "smp": b.get("sample"), "x": bx, "y": by}
            # 记下这个点的坐标（同一个点多块都一样，取第一个有效的即可）
            xy = _bst_xy(bx, by)
            if xy and g not in self._grp_xy:
                self._grp_xy[g] = xy
            for k, v in kv.items():
                if k in _BST_SKIP:      # 坐标/编号走表格的「测点」列，不当指标
                    continue
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                if not np.isfinite(fv):
                    continue
                d[k] = fv
                seen[k] = seen.get(k, 0) + 1
            self.rows.append(d)

        self._close_head_fh()      # 块头读完了，句柄不用一直占着

        if not seen:
            if getattr(log, "fmt", "") in ("imu_csv", "yraw_csv"):
                self._draw_empty(
                    "这是连续采样 / 逐帧加速度 CSV。\n"
                    "文件里没有块头指标（bst_zoft 等），\n"
                    "偏移页需要带块头字段的日志。")
            else:
                self._draw_empty("这份日志的块头里没有数值字段\n"
                                 "（要形如 `--- #N bst_indx=62 … bst_zoft=0.0050 ---`；\n"
                                 "probe / 网格日志的块头只有 X Y run，所以这里是空的）")
            self._clear_all()
            return

        # bst_zoft 永远排第一，其余按“出现得多 → 少”排
        self.fields = sorted(seen, key=lambda k: (k != "bst_zoft",
                                                  -seen[k], k))
        if self.metric not in self.fields:
            self.metric = "bst_zoft" if "bst_zoft" in self.fields \
                else self.fields[0]
        self.metric_var.set(self.metric)
        self.metric_cb["values"] = self.fields
        self._update_points()
        self._refresh()

    def _opt_of(self, g):
        """下拉里某个点的显示文字：只用坐标，没坐标才退化为点号。"""
        return self._grp_xy.get(g, "") or f"点 {g}"

    def _update_points(self):
        """刷新「点」下拉：全部 / X=40, Y=5 / …（只显示坐标，不显示点号）。"""
        gs = sorted({d["grp"] for d in self.rows})
        opts = ["全部"] + [self._opt_of(g) for g in gs]
        self.point_cb["values"] = opts
        # 按最长项动态加宽，坐标能完整显示；没坐标时仍是紧凑宽度。
        def _dw(s):
            return sum(2 if 0x2E80 <= ord(c) <= 0xFFEF else 1 for c in s)
        self.point_cb["width"] = max(8, min(26, max((_dw(o) for o in opts),
                                                    default=8) + 2))
        cur = self.point_var.get()
        # 换文件后旧选项失效就回到「全部」；同坐标仍然选中（按文字比对）
        self.point_var.set(cur if cur in opts else "全部")

    def _point_sel(self):
        """下拉选的点号（内部编号，界面不显示）；None = 全部。"""
        s = self.point_var.get()
        if not s or s == "全部":
            return None
        for d in self.rows:
            g = d.get("grp")
            if self._opt_of(g) == s:
                return g
        m = re.match(r"点\s*(\d+)", s)       # 兼容历史保存的值
        return int(m.group(1)) if m else None

    def _on_point(self, _evt=None):
        self._sel = None
        self._refresh()

    def _clear_all(self):
        """没有可用字段时把表格 / 统计 / 高亮一起清干净，别留着上一个文件的。"""
        self.stat_var.set("—")
        self.stats = None
        self._st = None
        self._vals = np.zeros(0)
        self._all_disp = np.zeros(0)
        self._hm_cells = {}
        self._hl = []
        self._sel = None
        try:
            self.tree.delete(*self.tree.get_children())
            self.metric_cb["values"] = []
            self.point_cb["values"] = ["全部"]
            self.point_var.set("全部")
        except tk.TclError:
            pass

    def _on_metric(self, _evt=None):
        m = self.metric_var.get()
        if m and m != self.metric:
            self.metric = m
            self._sel = None
            self._refresh()

    def _collect(self, g="__cur__", use_sel=True):
        """当前「点」下拉范围内的值；范围外留 NaN，画图/表格会自动跳过。

        g=None 且 use_sel=False 时取全部测点（热点图用，不能跟当前筛选变）。
        """
        if use_sel:
            g = self._point_sel()
        vals = np.full(len(self.rows), np.nan)
        for i, d in enumerate(self.rows):
            if g is not None and d.get("grp") != g:
                continue
            v = d.get(self.metric)
            if v is not None:
                vals[i] = v
        return vals

    def _on_group3(self, _evt=None):
        """勾 / 取消「3点取中位」：重建显示序列并重画。"""
        self._sel = None
        self._refresh()

    def _build_disp(self, vals, gsel):
        """把「范围内原始值」变成「当前要显示的值」。

        不勾 3点取中位：直接返回原序列（行为与旧版完全一致）。

        勾上：在每个测点内部，按探测顺序每 3 个有效值分一组，取组中位数；
        组与组之间不跨测点，末尾不足 3 个的零头也单独成组（不丢数据）。
        组中位数放在「组内中间那一次探测」对应的行索引上，其余行置 NaN，
        这样画图、表格选中、跳块、导出 CSV 都沿用原来的行索引逻辑，不用改。
        """
        n = len(self.rows)
        xs = np.asarray([(d.get("k") if gsel is not None else d["no"])
                         for d in self.rows], dtype=float)
        self._grp_range = {}
        if not self.group3_var.get():
            return vals.copy(), xs

        disp = np.full(n, np.nan)
        bucket = []              # [(行索引, 值), ...]
        cur_grp = None

        def flush():
            if not bucket:
                return
            vs = np.array([t[1] for t in bucket], dtype=float)
            mid = len(bucket) // 2
            ri, _ = bucket[mid]   # 代表行：组内中间那次探测
            disp[ri] = float(np.median(vs))
            first_k = self.rows[bucket[0][0]].get("k")
            last_k = self.rows[bucket[-1][0]].get("k")
            self._grp_range[ri] = (first_k, last_k)

        for i, d in enumerate(self.rows):
            v = vals[i]
            if not np.isfinite(v):
                flush()
                bucket = []
                cur_grp = None
                continue
            grp = d.get("grp")
            if cur_grp is not None and grp != cur_grp:
                flush()            # 不跨测点分组
                bucket = []
            cur_grp = grp
            bucket.append((i, v))
            if len(bucket) >= 3:
                flush()
                bucket = []
        flush()
        return disp, xs

    # ---------------- 统计 + 画图 ----------------

    def _refresh(self):
        vals = self._collect()
        ok = np.isfinite(vals)
        if not ok.any():
            self._draw_empty(f"这份日志的块头里没有 {self.metric}")
            self.stat_var.set("—")
            self._st = None
            return
        # 显示序列：勾了「3点取中位」就换成组中位数，否则与原版完全一致。
        # self._vals 始终是「当前显示值」，self._xs 是对应的横轴坐标；
        # 表格选中 / 跳块 / 导出都按行索引取值，因此这里替换后各处自动跟随。
        gsel = self._point_sel()
        # 热点图始终按全部测点判定：选中某个点只筛选上面两张图 / 表格，
        # 否则再点热点图里别的格子就没有入口了。
        if gsel is None:
            disp, xs = self._build_disp(vals, None)
            self._all_disp = disp
        else:
            all_raw = self._collect(g=None, use_sel=False)
            self._all_disp, _ = self._build_disp(all_raw, None)
            disp, xs = self._build_disp(vals, gsel)
        self._vals = disp
        self._xs = xs
        v = disp[np.isfinite(disp)]
        st = {"n": int(v.size), "med": float(np.median(v)),
              "lo": float(v.min()), "hi": float(v.max()),
              "mean": float(v.mean()),
              "std": float(v.std(ddof=1)) if v.size > 1 else 0.0}
        st["rng"] = st["hi"] - st["lo"]
        st["group3"] = bool(self.group3_var.get())
        # 「点」= 每 100 条记录一组（块头 #N 回到 1 也会换点）。
        # 这里统计的是**全量**各点条数，跟当前下拉范围无关——下拉要列出所有点。
        gcnt = {}
        for d in self.rows:
            gcnt[d["grp"]] = gcnt.get(d["grp"], 0) + 1
        st["gcnt"] = gcnt
        st["npt"] = len(gcnt)
        st["gsel"] = self._point_sel()
        st["has_seq"] = any(d.get("seq") is not None for d in self.rows)
        self.stats = st

        self._st = st
        self._set_stat()

        # 边距按画布实际像素算：这个页签在标签页里高度浮动很大，
        # 固定比例在矮画布上会把 x 轴标签挤没、在高画布上留一大片空白。
        ph = max(150.0, float(self.canvas.get_tk_widget().winfo_height()))
        pw = max(320.0, float(self.canvas.get_tk_widget().winfo_width()))
        bottom = min(0.30, max(0.12, 54.0 / ph))
        # 全部视图顶部要放各点坐标标签 + 标题，留够纵向空间
        _many = (st.get("gsel") is None and (st.get("npt") or 1) > 1)
        top = 1.0 - min(0.24, max(0.07, (60.0 if _many else 30.0) / ph))
        self._ph = ph
        self._draw_left(disp, st, ph)
        self._draw_right(v, st)
        self._draw_heatmap(self.point_quality())
        # 下排探点图要单独留纵向空间：top/bottom 之外再给 hspace。
        self.fig.subplots_adjust(left=0.055, right=0.985,
                                 bottom=bottom, top=top,
                                 hspace=0.52 if ph >= 420 else 0.42,
                                 wspace=0.19 if pw >= 760 else 0.27)
        self.canvas.draw_idle()
        self._fill_table(disp, st)
        self._clear_hl()
        # 重画（窗口缩放 / 换指标）后把刚才选中的那一行找回来
        if self._sel is not None:
            try:
                if str(self._sel) in self.tree.get_children():
                    self.tree.selection_set(str(self._sel))
                else:
                    self._sel = None
            except tk.TclError:
                self._sel = None

    def _set_stat(self):
        """统计条：窗口窄就只留探测次数 / 点数 / 中位数 / 极差，宽了再补均值和标准差。

        「点」不是一条记录：块头的 #N 是**同一个测点内的第几次探测**，
        一个点要探测 100 次（`BST_SAMPLES_PER_POINT`），序号回到 1 就换点。
        """
        st = getattr(self, "_st", None)
        if not st:
            self.stat_var.set("—")
            return
        cnts = list((st.get("gcnt") or {}).values())
        npt = st.get("npt") or 0
        g = st.get("gsel")
        # 勾了「3点取中位」时，n 已经是组中位数的个数，不能再叫「次探测」
        cnt_txt = (f"{st['n']} 组（3点取中位）" if st.get("group3")
                   else f"{st['n']} 次探测")
        if g is not None:
            # 只看某一个点：统计条只报这个点的坐标
            ptag = self._opt_of(g)
            base = (f"{ptag}　·　{cnt_txt}　·　"
                    f"中位数 {_bst_fmt(st['med'])}　·　"
                    f"极差 {_bst_fmt(st['rng'])}")
        elif not st.get("has_seq"):
            # 块头没有 #N（probe / 网格日志）：还是按块说，别硬套探测次数
            if st.get("group3"):
                pts = f"{st['n']} 组（3点取中位）"
            else:
                pts = (f"{st['n']} 个块" if npt <= 1
                       else f"{st['n']} 个块 · {npt} 个测点")
            base = (f"{pts}　·　中位数 {_bst_fmt(st['med'])}　·　"
                    f"极差 {_bst_fmt(st['rng'])}")
        elif npt <= 1:
            c = cnts[0] if cnts else st["n"]
            base = (f"{cnt_txt}　·　1 个点"
                    f"（{c}/{BST_SAMPLES_PER_POINT} 次）　·　"
                    f"中位数 {_bst_fmt(st['med'])}　·　"
                    f"极差 {_bst_fmt(st['rng'])}")
        else:
            show = "/".join(str(c) for c in cnts[:6])
            if len(cnts) > 6:
                show += "/…"
            base = (f"{cnt_txt}　·　{npt} 个点（{show} 次）　·　"
                    f"中位数 {_bst_fmt(st['med'])}　·　"
                    f"极差 {_bst_fmt(st['rng'])}")
        try:
            wide = self.winfo_width() >= 1120
        except tk.TclError:
            wide = True
        if wide:
            base += (f"（{_bst_fmt(st['hi'])} − {_bst_fmt(st['lo'])}）"
                     f"　·　均值 {_bst_fmt(st['mean'])}"
                     f"　·　标准差 {_bst_fmt(st['std'])}")
        self.stat_var.set(base)

    def _on_resize(self, _evt=None):
        if getattr(self, "_st", None) is not None:
            self._set_stat()
        # 窗口矮的时候让几行表格出来给图，不然 x 轴标签会被压住
        try:
            h = self.winfo_height()
            want = 178 if h >= 760 else (146 if h >= 680 else 122)
            if int(self._tbl.cget("height")) != want:
                self._tbl.configure(height=want)
        except (tk.TclError, ValueError, AttributeError):
            pass
        # 画布像素变了要重画：边距、最高/最低标不标都看实际高度。
        # 防抖一下，拖动窗口时别每秒重画几十次。
        job = getattr(self, "_rs_job", None)
        if job is not None:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
        self._rs_job = self.after(320, self._rs_done)

    def _rs_done(self):
        self._rs_job = None
        if self.rows and getattr(self, "_st", None) is not None:
            self._refresh()

    def _draw_empty(self, msg):
        # 色标是 figure 上的独立 axes，ax.clear() 清不掉，先单独移除
        if getattr(self, "_hm_cbar", None) is not None:
            try:
                self._hm_cbar.remove()
            except Exception:                       # noqa: BLE001
                pass
            self._hm_cbar = None
        for ax in (self.ax1, self.ax2, getattr(self, "ax3", None)):
            if ax is None:
                continue
            ax.clear()
            ax.set_xticks([])
            ax.set_yticks([])
        self.ax1.text(0.5, 0.5, msg, ha="center", va="center",
                      transform=self.ax1.transAxes, fontsize=10,
                      color="#999999", linespacing=1.7)
        self.canvas.draw_idle()

    def _draw_left(self, vals, st, ph=None):
        ax = self.ax1
        ax.clear()
        self._hl = []
        # 横轴坐标在 _refresh 里算好：3点取中位时，组中位数落在组内中间
        # 那次探测的 x 上，组与组的间距正好是 3，看着就是一条平滑后的序列。
        xs = self._xs
        gsel = st.get("gsel")
        ok = np.isfinite(vals)
        lo, hi, med = st["lo"], st["hi"], st["med"]

        ax.axhspan(lo, hi, color="#4a90d9", alpha=0.045, zorder=0)
        for _y, _c in ((hi, "#9aa8b5"), (lo, "#9aa8b5")):
            ax.axhline(_y, color=_c, lw=0.9, ls=":", zorder=1)
        # 连线只在「同一个点内部、相邻有效探测」之间画；跨点或中间有断档
        # 就插入 NaN 断开。否则 20 个点会被一根根长竖线串成一片，看着像乱码。
        px, py = [], []
        _pg = None
        for i, d in enumerate(self.rows):
            v = vals[i]
            gi = d.get("grp")
            if not np.isfinite(v):
                if py and not np.isnan(py[-1]):
                    px.append(np.nan)
                    py.append(np.nan)
                _pg = None
                continue
            if _pg is not None and gi != _pg:
                px.append(np.nan)       # 换点：断开，不跨点连线
                py.append(np.nan)
            px.append(xs[i])
            py.append(v)
            _pg = gi
        ax.plot(px, py, "-", color="#b8d4e8", lw=1.0, zorder=1)
        ax.scatter(xs[ok], vals[ok], s=24, c="#1f6fb2",
                   edgecolors="white", linewidths=0.6, zorder=3)
        ax.axhline(med, color="#c0392b", ls="--", lw=1.2, zorder=2)
        many_pts = (gsel is None and (st.get("npt") or 1) > 1)
        head = "3点中位 · " if st.get("group3") else ""
        ax.text(0.012, 0.965,
                head + f"中位数 {_bst_fmt(med)}　极差 {_bst_fmt(st['rng'])}",
                transform=ax.transAxes, fontsize=8.5, color="#555555",
                va="top", ha="left", zorder=5)

        # 画布太矮时最高/最低的标注会顶到标题和坐标轴，干脆不标；
        # 全部视图点太多，最高/最低会压住统计文字，也不标。
        marks = (("最高", 13), ("最低", -17)) \
            if ((ph or 400) >= 300 and not many_pts) else ()
        for tag, dy in marks:
            idx = int(np.nanargmax(vals)) if tag == "最高" \
                else int(np.nanargmin(vals))
            ax.annotate(f"{tag} {_bst_fmt(vals[idx])}",
                        xy=(xs[idx], vals[idx]), xytext=(0, dy),
                        textcoords="offset points", fontsize=8,
                        color="#444444", ha="center")

        # 看全部且不止一个点：在点边界画竖线并标坐标，
        # 否则两段的点会被一条线连起来，看着像突变。
        grps = [d.get("grp") for d in self.rows]
        if gsel is None and (st.get("npt") or 1) > 1:
            prev = None
            segs = {}
            for i, gi in enumerate(grps):
                if not ok[i]:
                    prev = None
                    continue
                segs.setdefault(gi, []).append(xs[i])
                if prev is not None and gi != prev:
                    ax.axvline(xs[i] - 0.5, color="#9aa8b5",
                               lw=1.0, ls="-.", zorder=1)
                prev = gi
            # 标签别铺满：点多了（>6 段）等距抽几个标，横排放在图内顶部，
            # 避免原来 20 个竖排标签挤成一团、还顶到标题上。
            items = sorted(segs.items(), key=lambda t: min(t[1]))
            n_seg = len(items)
            step = max(1, int(np.ceil(n_seg / 6.0)))
            x0, x1 = ax.get_xlim()
            span = max(float(x1) - float(x0), 1e-9)
            placed = []
            for j, (gi, sk) in enumerate(items):
                if j % step:
                    continue
                cx = (min(sk) + max(sk)) / 2.0
                # 窄段的标签会挤在同一个位置（比如末尾十几个只采了 2 块的
                # 点），图上间距不到 13% 就别标了，否则叠成一团糊字。
                if any(abs(cx - c) < span * 0.13 for c in placed):
                    continue
                placed.append(cx)
                xy = self._grp_xy.get(gi, "")
                lab = xy if xy else f"点 {gi}"
                ax.text(cx, 1.006, lab,
                        transform=ax.get_xaxis_transform(),
                        fontsize=7, color="#5f6b76", ha="center",
                        va="bottom", zorder=5, clip_on=False)

        tail = "（3点中位）" if st.get("group3") else ""
        if gsel is not None:
            title = f"{self._opt_of(gsel)} 的 {self.metric}"
        else:
            title = f"每次探测的 {self.metric}"
        ax.set_xlabel("第几次探测（本点内）" if gsel is not None
                      else "第几次探测（块号）", fontsize=9)
        ax.set_ylabel(self.metric, fontsize=9)
        # 顶部标了坐标时，标题要往上抬，别和标签挤在一起
        ax.set_title(title + tail, fontsize=10,
                     pad=20 if many_pts else 6)
        ax.grid(True, alpha=0.25, ls=":")
        ax.tick_params(labelsize=8)
        ax.margins(x=0.012, y=0.16)
        # 显式给 x 范围：切「点」下拉后 matplotlib 有时沿用上一次的
        # xlim（250 个块的宽度），一进一退看着像数据跑到右边去了
        if ok.any():
            xv = xs[ok]
            pad = max(0.6, float(xv.max() - xv.min()) * 0.02)
            ax.set_xlim(float(xv.min()) - pad, float(xv.max()) + pad)
        if np.ptp(vals[ok]) == 0:
            pad = max(abs(med) * 0.05, 5e-4)      # 值全一样时别用 ±1
            ax.set_ylim(med - pad, med + pad)

    def _draw_right(self, v, st):
        ax = self.ax2
        ax.clear()
        cnt_unit = "组" if st.get("group3") else "块"
        uniq = np.unique(v)
        if uniq.size <= 12:
            counts = np.array([int(np.sum(v == u)) for u in uniq])
            ys = np.arange(uniq.size)
            mid = int(np.argmin(np.abs(uniq - st["med"])))
            colors = ["#1f6fb2" if i == mid else "#7fb3d5"
                      for i in range(uniq.size)]
            ax.barh(ys, counts, height=0.62, color=colors,
                    edgecolor="white", linewidth=0.8)
            for y, c in zip(ys, counts):
                ax.text(c + max(counts) * 0.02, y, str(c), va="center",
                        fontsize=8, color="#444444")
            ax.set_yticks(ys)
            ax.set_yticklabels([_bst_fmt(u) for u in uniq], fontsize=8)
            ax.set_xlim(0, max(counts) * 1.18 + 0.5)
            ax.set_xlabel("出现次数", fontsize=9)
            ax.set_ylabel(self.metric, fontsize=9)
            ax.set_title("取值分布（深色 = 中位数）", fontsize=10, pad=6)
        else:
            nb = int(np.clip(np.sqrt(v.size) * 1.6, 6, 30))
            ax.hist(v, bins=nb, color="#7fb3d5", edgecolor="white",
                    linewidth=0.8)
            ax.axvline(st["med"], color="#c0392b", ls="--", lw=1.2,
                       label=f"中位 {_bst_fmt(st['med'])}")
            ax.set_xlabel(self.metric, fontsize=9)
            ax.set_ylabel(f"{cnt_unit}个数", fontsize=9)
            ax.set_title("分布直方图", fontsize=10, pad=6)
            ax.legend(loc="upper right", fontsize=8, frameon=False)
        ax.grid(True, axis="x", alpha=0.25, ls=":")
        ax.tick_params(labelsize=8)

    # ---------------- 表格 ----------------

    def _fill_table(self, vals, st):
        self.tree.delete(*self.tree.get_children())
        med = st["med"]
        gsel = st.get("gsel")
        grp3 = bool(st.get("group3"))
        self.tree.heading("smp", text="组(探测序号)" if grp3 else "本点第几次")
        gnum = 0
        for i, d in enumerate(self.rows):
            if gsel is not None and d.get("grp") != gsel:
                continue                      # 只看某个点时，别的点不列
            v = vals[i]
            if grp3 and not np.isfinite(v):
                continue                      # 3点取中位：只列每一组，非代表行不列
            if not np.isfinite(v):
                val = dev = pct = "—"
            else:
                val = _bst_fmt(v)
                dev = f"{v - med:+.4f}"
                pct = ("—" if med == 0
                       else f"{(v - med) / abs(med) * 100:+.1f}%")
            no = d["no"]
            smp = d.get("k") or ""
            if grp3:
                gnum += 1
                no = gnum                     # # 列改成组号，跳块仍按 iid（原始行）
                rg = self._grp_range.get(i)
                if rg is not None:
                    a, b = rg
                    smp = f"{a}-{b}" if a != b else f"{a}"
            xy = _bst_xy(d.get("x"), d.get("y"))
            self.tree.insert("", "end", iid=str(i), values=(
                no, xy, smp, val, dev, pct))

    def _clear_hl(self):
        for a in self._hl:
            try:
                a.remove()
            except Exception:                      # noqa: BLE001
                pass
        self._hl = []

    def _on_pick(self, _evt=None):
        sel = self.tree.selection()
        self._clear_hl()
        if not sel:
            self._sel = None
            self.canvas.draw_idle()
            return
        i = int(sel[0])
        self._sel = i
        v = self._vals[i] if i < self._vals.size else np.nan
        if not np.isfinite(v):
            self.canvas.draw_idle()
            return
        x = self._xs[i] if i < len(getattr(self, "_xs", [])) \
            else self.rows[i]["no"]
        self._hl.append(self.ax1.axvline(x, color="#e6a23c", lw=1.0,
                                         ls=":", zorder=2))
        self._hl.append(self.ax1.scatter([x], [v], s=90, facecolors="none",
                                         edgecolors="#c0392b", linewidths=1.8,
                                         zorder=5))
        self.canvas.draw_idle()

    def _cell_grp_at(self, event):
        """鼠标事件落在达标图的哪个格子上 → 该格测点分组号；空白处返回 None。"""
        if getattr(event, "inaxes", None) is not getattr(self, "ax3", None):
            return None
        try:
            x, y = float(event.xdata), float(event.ydata)
        except (TypeError, ValueError):
            return None
        if not (np.isfinite(x) and np.isfinite(y)):
            return None
        j = int(np.floor(x + 0.5))
        i = int(np.floor(y + 0.5))
        return self._hm_cells.get((i, j))

    def _on_heat_hover(self, event):
        """悬停在有色格子上时切换成手型指针；不在格子上恢复默认。"""
        tb = getattr(self, "mpl_toolbar", None)
        if tb is not None and getattr(tb, "mode", ""):
            return
        cur = "hand2" if self._cell_grp_at(event) is not None else ""
        if cur == self._hm_cursor:
            return
        try:
            self.canvas.get_tk_widget().configure(cursor=cur)
            self._hm_cursor = cur
        except tk.TclError:
            pass

    def _on_heat_click(self, event):
        """点击达标图格子：把「坐标」切换到该测点，上面两张图和表格一起刷新。"""
        if getattr(event, "button", None) != 1:
            return
        tb = getattr(self, "mpl_toolbar", None)
        if tb is not None and getattr(tb, "mode", ""):
            return
        g = self._cell_grp_at(event)
        if g is None:
            return
        lab = self._opt_of(g)
        if self.point_var.get() != lab:
            self.point_var.set(lab)
            self._on_point()

    def _jump(self):
        """跳到这个块在波形页的样子（双击表格也行）。"""
        if self._sel is None:
            return
        try:
            self.viewer._goto_block(int(self._sel))
            self.viewer.nb.select(self.viewer.page_wave)
        except (tk.TclError, AttributeError):
            pass

    # ---------------- 导出 ----------------

    def export_csv(self):
        if not self.rows or self.stats is None:
            messagebox.showinfo("导出 CSV", "先打开一份日志，本页有数据再导。")
            return
        st = self.stats
        path = getattr(self.viewer, "log", None)
        base = os.path.splitext(os.path.basename(getattr(path, "path", "") or
                                                "bst"))[0]
        out = filedialog.asksaveasfilename(
            title="导出 CSV", defaultextension=".csv",
            initialfile=f"{base}_{self.metric}.csv",
            filetypes=[("CSV 文件", "*.csv")])
        if not out:
            return
        vals = self._vals
        grp3 = bool(st.get("group3"))
        try:
            with open(out, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["组号" if grp3 else "块号", "坐标",
                            "组(探测序号)" if grp3 else "本点第几次",
                            "块头序号", self.metric, "偏离中位", "相对中位%"])
                gsel = st.get("gsel")
                gnum = 0
                for i, d in enumerate(self.rows):
                    if gsel is not None and d.get("grp") != gsel:
                        continue
                    v = vals[i] if i < vals.size else np.nan
                    if grp3 and not np.isfinite(v):
                        continue                  # 只导每一组，非代表行不导
                    seq = d.get("seq")
                    if seq is None:
                        seq = d.get("smp")
                    no = d["no"]
                    smp = d.get("k")
                    if grp3:
                        gnum += 1
                        no = gnum
                        rg = self._grp_range.get(i)
                        if rg is not None:
                            smp = (f"{rg[0]}-{rg[1]}" if rg[0] != rg[1]
                                   else f"{rg[0]}")
                    xy = _bst_xy(d.get("x"), d.get("y"))
                    if not np.isfinite(v):
                        w.writerow([no, xy, smp,
                                    "" if seq is None else seq, "", "", ""])
                        continue
                    dev = v - st["med"]
                    pct = ("" if st["med"] == 0
                           else f"{dev / abs(st['med']) * 100:.2f}")
                    w.writerow([no, xy, smp, "" if seq is None else seq,
                                f"{v:.6g}", f"{dev:+.6g}", pct])
                w.writerow([])
                w.writerow(["统计", "数值"])
                w.writerow(["组数（每组3次取中位）" if grp3 else "探测次数",
                            st["n"]])
                w.writerow(["点数", st["npt"]])
                for g, c in (st.get("gcnt") or {}).items():
                    w.writerow([f"{self._opt_of(g)} 探测次数", c])
                w.writerow(["中位数", f"{st['med']:.6g}"])
                w.writerow(["极差", f"{st['rng']:.6g}"])
                w.writerow(["最小", f"{st['lo']:.6g}"])
                w.writerow(["最大", f"{st['hi']:.6g}"])
                w.writerow(["均值", f"{st['mean']:.6g}"])
                w.writerow(["标准差", f"{st['std']:.6g}"])
        except Exception as e:                     # noqa: BLE001
            messagebox.showerror("导出 CSV", f"导出失败：{e}")
            return
        cnt_txt = (f"{st['n']} 组（3点取中位）" if grp3
                   else f"{st['n']} 次探测")
        self.stat_var.set(f"已导出 {os.path.basename(out)}　·　"
                          f"{cnt_txt}　·　中位数 "
                          f"{_bst_fmt(st['med'])}"
                          f"　·　极差 {_bst_fmt(st['rng'])}")

    def report_data(self):
        """供全局 HTML 报告复用的偏移数据（当前「点」下拉范围内的明细+偏差+统计）。

        口径与界面表格 / export_csv 完全一致：3点取中位、坐标、偏离中位、相对中位%
        都按当前 `_vals` / `_st` 走。返回 dict；没有可用数据时返回 None。
        """
        st = getattr(self, "_st", None)
        if not st or not self.rows:
            return None
        vals = self._vals
        grp3 = bool(st.get("group3"))
        gsel = st.get("gsel")
        med = st["med"]
        heads = ["组号" if grp3 else "块号", "坐标",
                 "组(探测序号)" if grp3 else "本点第几次", "块头序号",
                 self.metric, "偏离中位", "相对中位%"]
        body = []
        gnum = 0
        for i, d in enumerate(self.rows):
            if gsel is not None and d.get("grp") != gsel:
                continue
            v = vals[i] if i < vals.size else np.nan
            if grp3 and not np.isfinite(v):
                continue                          # 只列每组代表行
            seq = d.get("seq")
            if seq is None:
                seq = d.get("smp")
            no = d["no"]
            smp = d.get("k") or ""
            if grp3:
                gnum += 1
                no = gnum
                rg = self._grp_range.get(i)
                if rg is not None:
                    smp = (f"{rg[0]}-{rg[1]}" if rg[0] != rg[1]
                           else f"{rg[0]}")
            xy = _bst_xy(d.get("x"), d.get("y"))
            seq_txt = "" if seq is None else seq
            if not np.isfinite(v):
                body.append([no, xy, smp, seq_txt, "—", "—", "—"])
                continue
            dev = v - med
            pct = ("—" if med == 0
                   else f"{dev / abs(med) * 100:+.1f}%")
            body.append([no, xy, smp, seq_txt,
                         _bst_fmt(v), f"{dev:+.4f}", pct])

        # 统计摘要（和导出 CSV 尾部一致）
        stat_rows = [
            ["组数（每组3次取中位）" if grp3 else "探测次数", st["n"]],
            ["点数", st["npt"]],
        ]
        for g, c in (st.get("gcnt") or {}).items():
            stat_rows.append([f"{self._opt_of(g)} 探测次数", c])
        stat_rows += [
            ["中位数", f"{st['med']:.6g}"],
            ["极差", f"{st['rng']:.6g}"],
            ["最小", f"{st['lo']:.6g}"],
            ["最大", f"{st['hi']:.6g}"],
            ["均值", f"{st['mean']:.6g}"],
            ["标准差", f"{st['std']:.6g}"],
        ]
        # 当前点的坐标（下拉里那串），给报告标题用
        sel_xy = self._grp_xy.get(gsel, "") if gsel is not None else ""
        return {"heads": heads, "body": body, "stat_rows": stat_rows,
                "metric": self.metric, "gsel": gsel, "sel_xy": sel_xy,
                "group3": grp3, "fig": getattr(self, "fig", None),
                "quality": self.point_quality()}

    # ---------------- 探点达标判定 / 热点图 ----------------

    def point_quality(self):
        """按点分组算极差/标准差并按判据判定，返回热点图与报告共用数据。

        判据：极差 ≤ BST_OK_RANGE(0.02) 且 标准差 ≤ BST_OK_STD(0.003)。
        用全部测点的显示序列 self._all_disp：勾了「3点取中位」就按组中位数
        判定，否则按每个点的全部探测值判定——与界面统计口径保持一致。
        不受「坐标」下拉筛选影响，热点图始终显示全部点。
        返回 dict：{items:[{grp,x,y,n,med,rng,std,ok,...}], nok, nbad, ...}
        """
        if not getattr(self, "_st", None) or not self.rows:
            return None
        vals = self._all_disp if self._all_disp.size else self._vals
        grp3 = bool(self._st.get("group3"))
        # 每个点的有效值 + 原始探测值 + 坐标（取该点第一行带坐标的 x/y）
        # 多文件合并时同坐标的块首尾相接，原始探测数是「该点一共几次」；
        # 3点中位下这些原始块会被压成组，组数可能只剩 1（原始只有 2~3 条）。
        buckets = {}                     # grp -> 当前口径值（组中位数 / 原始值）
        raws = {}                        # grp -> 原始探测值（不分/group3时同 buckets）
        xy = {}                          # grp -> (x, y)
        for i, d in enumerate(self.rows):
            g = d.get("grp")
            rv = d.get(self.metric)
            if rv is not None and np.isfinite(float(rv)):
                raws.setdefault(g, []).append(float(rv))
            v = vals[i] if i < vals.size else np.nan
            if np.isfinite(v):
                buckets.setdefault(g, []).append(float(v))
            if g not in xy and d.get("x") is not None and d.get("y") is not None:
                xy[g] = (d["x"], d["y"])
        items = []
        for g in sorted(buckets, key=lambda k: (k is None, k)):
            shown = np.asarray(buckets[g], dtype=float)   # 当前口径（组）
            raw = np.asarray(raws.get(g, []), dtype=float)  # 原始探测
            n_raw = int(raw.size)
            fallback = False
            # 3点取中位：一个点原本只有 2~3 次探测时会被压成 1 组。
            # 只有 1 组算不了极差/标准差，但原始探测本身有 2~3 个值，
            # 完全够判——回退到原始值判定，别把「数据少」误标成「样本不足」。
            # 只有真正 1 条原始探测的点才判样本不足（极差/标准差恒 0）。
            if grp3 and shown.size < 2 and n_raw >= 2:
                a = raw
                fallback = True
            else:
                a = shown
            rng = float(a.max() - a.min())
            std = float(a.std(ddof=1)) if a.size > 1 else 0.0
            med = float(np.median(a))
            enough = a.size >= 2
            ok_rng = enough and rng <= BST_OK_RANGE
            ok_std = enough and std <= BST_OK_STD
            items.append({"grp": g, "x": xy.get(g, (None, None))[0],
                          "y": xy.get(g, (None, None))[1],
                          "n": int(a.size), "n_raw": n_raw,
                          "n_group": int(shown.size), "fallback": fallback,
                          "med": med, "rng": rng,
                          "std": std, "enough": enough,
                          "ok_rng": ok_rng, "ok_std": ok_std,
                          "ok": bool(enough and ok_rng and ok_std)})
        judged = [it for it in items if it["enough"]]
        nbad = sum(1 for it in judged if not it["ok"])
        nxy = sum(1 for it in items if it["x"] is not None and it["y"] is not None)
        return {"items": items, "nok": len(items), "njudge": len(judged),
                "nshort": len(items) - len(judged), "nbad": nbad, "nxy": nxy,
                "range_lim": BST_OK_RANGE, "std_lim": BST_OK_STD,
                "group3": bool(self._st.get("group3")),
                "metric": self.metric}

    def _draw_heatmap(self, q):
        """探点达标热点图：一格一个点（按 X/Y 坐标排布），绿=达标 红=不达标。

        样式对齐统计页的热点图：方格阵列、每格两行文字（极差值 / 块数）、
        右侧色标。判据是二值（极差 ≤ 0.02 且 标准差 ≤ 0.003），所以用
        绿/红离散配色，色标图例直接写「达标/不达标」。
        """
        from matplotlib import patheffects as pe
        from matplotlib.colors import ListedColormap, BoundaryNorm
        from matplotlib.patches import Rectangle
        ax = getattr(self, "ax3", None)
        if ax is None:
            return
        # 关键：colorbar 是 figure 上的独立 axes，ax.clear() 清不掉它。
        # 每次刷新都新建一个的话，色标会不断堆叠、把主图挤成细长条。
        if self._hm_cbar is not None:
            try:
                self._hm_cbar.remove()
            except Exception:                       # noqa: BLE001
                pass
            self._hm_cbar = None
        ax.clear()
        self._hm_cells = {}
        if not q or not q["items"]:
            ax.set_xticks([]); ax.set_yticks([])
            ax.text(0.5, 0.5, "没有可判定的点", ha="center", va="center",
                    transform=ax.transAxes, fontsize=10, color="#999999")
            return
        items = q["items"]
        pts = [it for it in items
               if it["x"] is not None and it["y"] is not None]
        if not pts:
            # 没有坐标：退化成一行格子，按点号排
            pts = [dict(it, x=float(it["grp"]) if it["grp"] is not None
                        else i + 1, y=0.0) for i, it in enumerate(items)]
        xs = sorted({round(float(it["x"]), 3) for it in pts})
        ys = sorted({round(float(it["y"]), 3) for it in pts})
        nx, ny = len(xs), len(ys)
        xi = {v: j for j, v in enumerate(xs)}
        yi = {v: i for i, v in enumerate(ys)}
        A = np.full((ny, nx), np.nan)        # 主显示值：极差
        # 判定：1=达标 0=不达标 -1=样本不足（只有 1 个值，判不了）
        # NaN=该 X/Y 坐标根本没有测点（网格是坐标笛卡尔积，会有空洞），
        # 必须和「有测点但样本不足」区分开，否则空洞会被误画成灰色格子。
        JUDGE = np.full((ny, nx), np.nan)
        EN = np.zeros((ny, nx), dtype=bool)
        CNT = np.zeros((ny, nx), dtype=int)
        FB = np.zeros((ny, nx), dtype=bool)   # 3点中位下回退原始值判定的点
        for it in pts:
            j = xi[round(float(it["x"]), 3)]
            i = yi[round(float(it["y"]), 3)]
            A[i, j] = it["rng"]
            EN[i, j] = bool(it.get("enough", True))
            JUDGE[i, j] = (1.0 if it["ok"] else 0.0) if EN[i, j] else -1.0
            CNT[i, j] = it["n"]
            FB[i, j] = bool(it.get("fallback", False))
            if it.get("grp") is not None:
                self._hm_cells[(i, j)] = it["grp"]
        # 字号随网格密度缩放
        nedge = max(nx, ny)
        fs = 10 if nedge <= 5 else (8 if nedge <= 9 else (6.5 if nedge <= 13 else 5.5))
        tick_fs = 9 if nedge <= 6 else 7.5
        xe = np.arange(nx + 1) - 0.5
        ye = np.arange(ny + 1) - 0.5
        X, Y = np.meshgrid(xe, ye)
        # 颜色必须和数值一一对上：灰=样本不足，红=不达标，绿=达标；
        # 无测点的格子（NaN）用透明留白，不能画成灰色。
        cmap = ListedColormap([BST_OK_COLORS["none"], BST_OK_COLORS["bad"],
                               BST_OK_COLORS["ok"]])
        cmap.set_bad((1.0, 1.0, 1.0, 0.0))
        norm = BoundaryNorm([-1.5, -0.5, 0.5, 1.5], cmap.N)
        cm = ax.pcolormesh(X, Y, np.ma.masked_invalid(JUDGE), shading="flat",
                           cmap=cmap, norm=norm)
        unit = "组" if q["group3"] else "块"
        # 每格文字：上排极差值，下排块数（和统计页「值 / N块」一致）
        for i in range(ny):
            for j in range(nx):
                v = A[i, j]
                if not np.isfinite(v):
                    # 该 X/Y 坐标没有测点：留白，不画任何文字
                    continue
                if not EN[i, j]:
                    # 格子矮时两行会挤到相邻格里，只留一个「—」；
                    # 标题图例已经写了「灰=样本不足」，不会看不懂。
                    txt = "—\n样本不足" if fs >= 9 else "—"
                else:
                    txt = f"{v:.4g}"
                    if FB[i, j]:
                        # 原始探测不足一组（2~3 条）：按原始值判定，标出来
                        txt += f"\n原始{CNT[i, j]}块"
                    elif CNT[i, j] > 1:
                        txt += f"\n{CNT[i, j]}{unit}"
                ax.text(j, i, txt, ha="center", va="center", fontsize=fs,
                        color="#ffffff", linespacing=1.05,
                        path_effects=[pe.withStroke(linewidth=1.6,
                                                    foreground="#101010")])
        ax.set_xlim(-0.5, nx - 0.5)
        ax.set_ylim(-0.5, ny - 0.5)
        ax.set_xticks(range(nx))
        ax.set_yticks(range(ny))
        rot = 45 if nx > 6 else 0
        ax.set_xticklabels([f"{v:g}" for v in xs], fontsize=tick_fs,
                           rotation=rot, ha="right" if rot else "center")
        ax.set_yticklabels([f"{v:g}" for v in ys], fontsize=tick_fs)
        ax.set_xlabel("X (mm)　·　点击色块切换上方两图", fontsize=8.5)
        ax.set_ylabel("Y (mm)", fontsize=8.5)
        mode = "3点中位" if q["group3"] else "原始探测"
        short = (f"　·　{q['nshort']} 点样本不足" if q.get("nshort") else "")
        nfb = sum(1 for it in pts if it.get("fallback"))
        fb_txt = (f"　·　{nfb} 点按原始判定(标注原始)" if nfb else "")
        ax.set_title(f"探点达标图 · {q['metric']}（{mode}）　"
                     f"绿=达标 红=不达标 灰=样本不足\n"
                     f"{q['njudge'] - q['nbad']}/{q['njudge']} 达标{short}{fb_txt}"
                     f"　·　判据 极差 ≤ {q['range_lim']:g} "
                     f"且 标准差 ≤ {q['std_lim']:g}",
                     fontsize=9, fontweight="bold", pad=6)
        cb = ax.figure.colorbar(cm, ax=ax, fraction=0.035, pad=0.02,
                                ticks=[-1.0, 0.0, 1.0])
        cb.ax.set_yticklabels(["样本不足", "不达标", "达标"], fontsize=8)
        cb.ax.tick_params(labelsize=8)
        self._hm_cbar = cb
        # 当前选中的测点：给对应格子描边（白底 + 琥珀色内框，红/绿格都看得清）
        gsel = (getattr(self, "_st", None) or {}).get("gsel")
        if gsel is not None:
            for (i, j), g in self._hm_cells.items():
                if g == gsel:
                    ax.add_patch(Rectangle((j - 0.5, i - 0.5), 1, 1,
                                           fill=False, edgecolor="#ffffff",
                                           linewidth=3.0, zorder=6))
                    ax.add_patch(Rectangle((j - 0.5, i - 0.5), 1, 1,
                                           fill=False, edgecolor=SEL_BAND,
                                           linewidth=1.8, zorder=7))
                    break
