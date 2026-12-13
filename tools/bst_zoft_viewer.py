# -*- coding: utf-8 -*-
"""bst_zoft 分布小工具。

读日志里每个块头 `--- #N .. bst_zoft=0.0050 ---` 的数值字段，
把「每个点一个值」摊开看：逐点曲线、取值分布、中位数与极差。
"""

from __future__ import annotations

import csv
import os
import re
import sys

import numpy as np
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import matplotlib

matplotlib.use("TkAgg")
from matplotlib import rcParams                                     # noqa: E402
from matplotlib.figure import Figure                                # noqa: E402
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg     # noqa: E402

rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS"]
rcParams["axes.unicode_minus"] = False

APP_TITLE = "bst_zoft 分布查看器"
BG = "#f4f5f7"
BAR_BG = "#eaeaea"
CARD_BG = "#ffffff"
DIM = "#666666"
INK = "#222222"
ACCENT = "#1f6fb2"
HOT = "#c0392b"
COOL = "#7fb3d5"

BLOCK_RE = re.compile(r"^---\s*#(\d+)([^\r\n]*?)---[ \t]*\r?$", re.M)
KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"
                   r"([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)")
BARE_RE = re.compile(r"bst_zoft\s*=\s*"
                     r"([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)")


# ----------------------------------------------------------------- 系统适配
def enable_dpi_awareness():
    """Windows 高 DPI：必须在 tk.Tk() 之前调用，否则界面发虚。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:                                       # noqa: BLE001
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:                                           # noqa: BLE001
        pass


def _work_area(win):
    """屏幕工作区（扣掉任务栏）。拿不到就退回整屏。"""
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                        ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        r = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(
                0x0030, 0, ctypes.byref(r), 0):
            return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:                                           # noqa: BLE001
        pass
    return 0, 0, win.winfo_screenwidth(), win.winfo_screenheight()


def fit_geometry(win, want_w, want_h, min_w=980, min_h=640):
    """按工作区自适应并居中，保证不压任务栏、不超出屏幕。"""
    win.update_idletasks()
    wx, wy, ww, wh = _work_area(win)
    w = min(want_w, int(ww * 0.96))
    h = min(want_h, int(wh * 0.95))
    w = max(w, min(min_w, int(ww * 0.95)))
    h = max(h, min(min_h, int(wh * 0.95)))
    x = wx + (ww - w) // 2
    y = wy + max(0, (wh - h) // 2 - 20)
    win.geometry(f"{w}x{h}+{x}+{y}")
    win.minsize(min(min_w, ww), min(min_h, wh))


def setup_style():
    style = ttk.Style()
    try:
        style.theme_use("vista")
    except Exception:                                           # noqa: BLE001
        pass
    base = ("Microsoft YaHei", 9)
    style.configure("TButton", padding=(10, 6), font=base)
    style.configure("Treeview", font=base, rowheight=22)
    style.configure("Treeview.Heading", font=("Microsoft YaHei", 9, "bold"))


# --------------------------------------------------------------------- 解析
def read_text(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def parse_log(path):
    """返回 (rows, fields)。

    rows 里每项形如 {"__no": 12, "bst_zoft": 0.005, ...}，一个块一条。
    块头一个都没匹配上时，退化为全文逐个 `bst_zoft=` 计数。
    """
    text = read_text(path)
    rows = []
    seen = {}
    for m in BLOCK_RE.finditer(text):
        head = m.group(2)
        kv = {"__no": int(m.group(1))}
        for k, v in KV_RE.findall(head):
            try:
                kv[k] = float(v)
            except ValueError:
                continue
        if len(kv) <= 1:
            continue
        rows.append(kv)
        for k in kv:
            if k != "__no":
                seen[k] = seen.get(k, 0) + 1

    if not rows:
        for i, m in enumerate(BARE_RE.finditer(text), 1):
            rows.append({"__no": i, "bst_zoft": float(m.group(1))})
        seen = {"bst_zoft": len(rows)}

    if not seen:
        return [], []
    fields = sorted(seen, key=lambda k: (k != "bst_zoft", -seen[k], k))
    for r in rows:
        r.setdefault("__no", len(rows))
    rows.sort(key=lambda r: r["__no"])
    return rows, fields


def calc_stats(vals):
    v = np.asarray([x for x in vals if x is not None and np.isfinite(x)],
                   dtype=float)
    if v.size == 0:
        return None
    lo, hi = float(v.min()), float(v.max())
    return {
        "n": int(v.size),
        "med": float(np.median(v)),
        "lo": lo,
        "hi": hi,
        "rng": hi - lo,
        "mean": float(v.mean()),
        "std": float(v.std(ddof=1)) if v.size > 1 else 0.0,
    }


def fmt(x, nd=4):
    """数值紧凑显示：整数不带小数点，小数保留有效位。"""
    if x is None or not np.isfinite(x):
        return "—"
    a = abs(x)
    if a >= 1000:
        return f"{x:,.0f}"
    if a >= 1:
        return f"{x:.{nd}f}".rstrip("0").rstrip(".") if nd else f"{x:.0f}"
    return f"{x:.{nd}f}"


def signed(x, nd=4):
    if x is None or not np.isfinite(x):
        return "—"
    s = f"{x:+.{nd}f}"
    return s


# ------------------------------------------------------------------- 主界面
class BstViewer(tk.Frame):
    def __init__(self, master, path=None):
        super().__init__(master, bg=BG)
        self.pack(fill=tk.BOTH, expand=True)

        self.rows = []
        self.fields = []
        self.metric = "bst_zoft"
        self.path = None
        self.stats = None
        self._hl = []            # 左图上的高亮元素，重画前清掉

        # 纵向分配：图 2 份、表格 1 份，都给最小高度，小窗口也不至于压扁表格
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=2, minsize=230)
        self.grid_rowconfigure(3, weight=1, minsize=140)

        self._build_toolbar()
        self._build_stats()
        self._build_chart()
        self._build_table()
        self._build_status()

        self.after(50, lambda: self.load(path) if path else self._empty())

    # ------------------------------------------------------------ 工具栏
    def _build_toolbar(self):
        bar = tk.Frame(self, bg=BAR_BG, height=44)
        bar.grid(row=0, column=0, sticky="ew")
        bar.grid_propagate(False)

        btn = ttk.Button(bar, text="打开文件…", command=self.ask_open)
        btn.pack(side=tk.LEFT, padx=(10, 6), pady=7)

        ttk.Button(bar, text="导出 CSV", command=self.export_csv).pack(
            side=tk.LEFT, padx=(0, 14), pady=7)

        tk.Frame(bar, bg="#cfcfcf", width=1, height=22).pack(
            side=tk.LEFT, pady=11)

        tk.Label(bar, text="指标", bg=BAR_BG, fg="#333",
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(14, 4))
        self.metric_var = tk.StringVar(value=self.metric)
        self.metric_box = ttk.Combobox(bar, textvariable=self.metric_var,
                                       state="readonly", width=12,
                                       font=("Microsoft YaHei", 9))
        self.metric_box.pack(side=tk.LEFT, pady=7)
        self.metric_box.bind("<<ComboboxSelected>>", self._on_metric)

        self.info_var = tk.StringVar(value="还没打开文件")
        tk.Label(bar, textvariable=self.info_var, bg=BAR_BG, fg="#555",
                 font=("Microsoft YaHei", 9), anchor="w").pack(
            side=tk.LEFT, padx=(14, 10), fill=tk.X, expand=True)

    # ------------------------------------------------------------ 统计条
    def _build_stats(self):
        wrap = tk.Frame(self, bg=BG)
        wrap.grid(row=1, column=0, sticky="ew", padx=10, pady=(10, 4))

        self.cards = {}
        specs = [("n", "点数"), ("med", "中位数"), ("rng", "极差"),
                 ("lo", "最小"), ("hi", "最大"), ("mean", "均值"),
                 ("std", "标准差")]
        for key, title in specs:
            card = tk.Frame(wrap, bg=CARD_BG, highlightthickness=1,
                            highlightbackground="#dcdcdc")
            card.pack(side=tk.LEFT, padx=(0, 8), ipadx=12, ipady=5)
            tk.Label(card, text=title, bg=CARD_BG, fg=DIM,
                     font=("Microsoft YaHei", 8)).pack(anchor="w")
            val = tk.Label(card, text="—", bg=CARD_BG, fg=INK,
                           font=("Microsoft YaHei", 13, "bold"))
            val.pack(anchor="w")
            self.cards[key] = val

    # -------------------------------------------------------------- 图
    def _build_chart(self):
        box = tk.Frame(self, bg=BG)
        box.grid(row=2, column=0, sticky="nsew", padx=10, pady=(0, 4))

        self.fig = Figure(figsize=(11.6, 4.0), dpi=100)
        self.gs = self.fig.add_gridspec(1, 2, width_ratios=[1.5, 1],
                                       left=0.060, right=0.985,
                                       bottom=0.160, top=0.905, wspace=0.22)
        self.ax1 = self.fig.add_subplot(self.gs[0, 0])
        self.ax2 = self.fig.add_subplot(self.gs[0, 1])

        self.canvas = FigureCanvasTkAgg(self.fig, master=box)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

    # ------------------------------------------------------------ 明细表
    def _build_table(self):
        box = tk.Frame(self, bg=BG)
        box.grid(row=3, column=0, sticky="nsew", padx=10, pady=(0, 4))

        head = tk.Frame(box, bg=BG)
        head.pack(side=tk.TOP, fill=tk.X)
        self.table_title = tk.Label(
            head, text="每个点", bg=BG, fg="#333",
            font=("Microsoft YaHei", 9, "bold"))
        self.table_title.pack(side=tk.LEFT)
        self.table_hint = tk.Label(
            head, text="点一行，左图会圈出来", bg=BG, fg=DIM,
            font=("Microsoft YaHei", 8))
        self.table_hint.pack(side=tk.LEFT, padx=(8, 0))

        wrap = tk.Frame(box, bg=BG)
        wrap.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        cols = ("no", "val", "dev", "pct")
        self.tree = ttk.Treeview(wrap, columns=cols, show="headings",
                                 height=6, selectmode="browse")
        titles = {"no": "#", "val": "值", "dev": "偏离中位",
                  "pct": "相对中位 %"}
        widths = {"no": 74, "val": 150, "dev": 145, "pct": 145}
        for c in cols:
            self.tree.heading(c, text=titles[c])
            self.tree.column(c, width=widths[c], minwidth=56,
                             anchor="center" if c == "no" else "e",
                             stretch=False)
        vs = ttk.Scrollbar(wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vs.pack(side=tk.LEFT, fill=tk.Y)
        self.tree.bind("<<TreeviewSelect>>", self._on_pick)

    def _build_status(self):
        bar = tk.Frame(self, bg=BAR_BG, height=26)
        bar.grid(row=4, column=0, sticky="ew")
        bar.grid_propagate(False)
        self.status_var = tk.StringVar(
            value="口径：块头 `--- #N … ---` 里取一个数值，一个块算一个点；"
                  "中位数取全部点的中位，极差 = 最大 − 最小。")
        tk.Label(bar, textvariable=self.status_var, bg=BAR_BG, fg="#555",
                 font=("Microsoft YaHei", 8), anchor="w").pack(
            side=tk.LEFT, padx=10, fill=tk.X, expand=True)

    # ------------------------------------------------------------ 载入
    def ask_open(self):
        path = filedialog.askopenfilename(
            title="选择日志文件",
            initialdir=os.path.dirname(self.path) if self.path else None,
            initialfile="pres_wave.log",
            filetypes=[("日志文件", "*.log"), ("文本文件", "*.txt"),
                       ("所有文件", "*.*")])
        if path:
            self.load(path)

    def load(self, path):
        try:
            rows, fields = parse_log(path)
        except Exception as e:                                  # noqa: BLE001
            messagebox.showerror(APP_TITLE, f"读取失败：{e}")
            return
        if not rows or not fields:
            messagebox.showwarning(
                APP_TITLE,
                "没在文件里找到 `--- #N … ---` 块头，也没有 bst_zoft=… 。\n"
                "确认一下选的是不是这个格式的日志。")
            return

        self.path = path
        self.rows = rows
        self.fields = fields
        if self.metric not in fields:
            self.metric = fields[0]
        self.metric_var.set(self.metric)
        self.metric_box["values"] = fields
        self.info_var.set(
            f"{os.path.basename(path)}　·　{len(rows)} 个点　·　"
            f"可选指标 {len(fields)} 个")
        self._refresh()

    def _on_metric(self, _evt=None):
        m = self.metric_var.get()
        if m and m != self.metric:
            self.metric = m
            self._refresh()

    def _empty(self):
        for ax in (self.ax1, self.ax2):
            ax.clear()
            ax.set_xticks([])
            ax.set_yticks([])
        self.ax1.set_title("还没打开文件", fontsize=11, color="#888")
        self.canvas.draw_idle()

    def _vals(self):
        vals = []
        for r in self.rows:
            v = r.get(self.metric)
            vals.append(float(v) if v is not None else np.nan)
        return np.asarray(vals, dtype=float)

    def _refresh(self):
        vals = self._vals()
        st = calc_stats(vals)
        self.stats = st
        if not st:
            self._empty()
            return
        self._update_cards(st)
        self._draw_left(vals, st)
        self._draw_right(vals, st)
        self.fig.subplots_adjust(left=0.060, right=0.985,
                                 bottom=0.160, top=0.905, wspace=0.22)
        self.canvas.draw_idle()
        self._fill_table(vals, st)
        self.status_var.set(
            f"口径：{self.metric} 每个块取一个值，一个块算一个点；"
            f"中位数 {fmt(st['med'])}，极差 {fmt(st['rng'])}"
            f"（{fmt(st['hi'])} − {fmt(st['lo'])}），"
            f"有 {int(np.unique(vals[np.isfinite(vals)]).size)} 种不同取值。")

    def _update_cards(self, st):
        self.cards["n"].config(text=f"{st['n']}")
        self.cards["med"].config(text=fmt(st["med"]))
        self.cards["rng"].config(text=fmt(st["rng"]), fg=HOT)
        self.cards["lo"].config(text=fmt(st["lo"]))
        self.cards["hi"].config(text=fmt(st["hi"]))
        self.cards["mean"].config(text=fmt(st["mean"]))
        self.cards["std"].config(text=fmt(st["std"]))

    # ---------------------------------------------------------- 左图
    def _draw_left(self, vals, st):
        ax = self.ax1
        ax.clear()
        self._hl = []
        nos = np.array([r["__no"] for r in self.rows], dtype=float)
        ok = np.isfinite(vals)
        if not ok.any():
            ax.set_title(f"{self.metric} 全是空值", fontsize=10)
            return

        lo, hi, med = st["lo"], st["hi"], st["med"]
        ax.axhspan(lo, hi, color=ACCENT, alpha=0.07, zorder=0)
        ax.plot(nos[ok], vals[ok], "-", color="#b8d4e8", lw=1.0, zorder=1)
        ax.scatter(nos[ok], vals[ok], s=26, c=ACCENT,
                   edgecolors="white", linewidths=0.7, zorder=3)
        ax.axhline(med, color=HOT, ls="--", lw=1.3, zorder=2)
        ax.text(0.012, 0.965,
                f"中位数 {fmt(med)}　极差 {fmt(st['rng'])}"
                f"（{fmt(hi)} − {fmt(lo)}）",
                transform=ax.transAxes, fontsize=8.5, color="#555",
                va="top", ha="left")

        # 最高 / 最低各标一个（y 方向留白，标注不会顶到边框）
        for v, tag, dy in ((hi, "最高", 13), (lo, "最低", -17)):
            idx = int(np.nanargmax(vals)) if tag == "最高" else \
                int(np.nanargmin(vals))
            ax.annotate(f"{tag} {fmt(v)}",
                        xy=(nos[idx], vals[idx]),
                        xytext=(0, dy), textcoords="offset points",
                        fontsize=8, color="#444", ha="center")

        ax.set_xlabel("点序号（块号）", fontsize=9)
        ax.set_ylabel(self.metric, fontsize=9)
        ax.set_title(f"每个点的 {self.metric}", fontsize=10.5, pad=8)
        ax.grid(True, alpha=0.25, ls=":")
        ax.tick_params(labelsize=8)
        ax.margins(x=0.012, y=0.16)
        if np.ptp(vals[ok]) == 0:                 # 全平，给点纵向余量
            ax.set_ylim(med - 1, med + 1)

    # ---------------------------------------------------------- 右图
    def _draw_right(self, vals, st):
        ax = self.ax2
        ax.clear()
        v = vals[np.isfinite(vals)]
        if v.size == 0:
            return
        uniq = np.unique(v)
        if uniq.size <= 12:
            counts = np.array([int(np.sum(v == u)) for u in uniq])
            ys = np.arange(uniq.size)
            mid = int(np.argmin(np.abs(uniq - st["med"])))
            colors = [ACCENT if i == mid else COOL for i in range(uniq.size)]
            ax.barh(ys, counts, height=0.62, color=colors,
                    edgecolor="white", linewidth=0.8)
            for y, c in zip(ys, counts):
                ax.text(c + max(counts) * 0.02, y, str(c), va="center",
                        fontsize=8, color="#444")
            ax.set_yticks(ys)
            ax.set_yticklabels([fmt(u) for u in uniq], fontsize=8)
            ax.set_xlim(0, max(counts) * 1.18 + 0.5)
            ax.set_xlabel("出现次数", fontsize=9)
            ax.set_ylabel(self.metric, fontsize=9)
            ax.set_title("取值分布（深色 = 中位数）", fontsize=10.5, pad=8)
        else:
            nb = int(np.clip(np.sqrt(v.size) * 1.6, 6, 30))
            ax.hist(v, bins=nb, color=COOL, edgecolor="white", linewidth=0.8)
            ax.axvline(st["med"], color=HOT, ls="--", lw=1.3,
                       label=f"中位 {fmt(st['med'])}")
            ax.set_xlabel(self.metric, fontsize=9)
            ax.set_ylabel("点个数", fontsize=9)
            ax.set_title("分布直方图", fontsize=10.5, pad=8)
            ax.legend(loc="upper right", fontsize=8, frameon=False)
        ax.grid(True, axis="x", alpha=0.25, ls=":")
        ax.tick_params(labelsize=8)

    # ---------------------------------------------------------- 表格
    def _fill_table(self, vals, st):
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(self.rows):
            v = vals[i]
            if not np.isfinite(v):
                dev = pct = "—"
            else:
                dev = signed(v - st["med"])
                pct = ("—" if st["med"] == 0
                       else f"{(v - st['med']) / abs(st['med']) * 100:+.1f}%")
            self.tree.insert("", "end", iid=str(i),
                             values=(f"{r['__no']}", fmt(v), dev, pct))
        self.table_title.config(text=f"每个点（{len(self.rows)} 行）")

    def _on_pick(self, _evt=None):
        sel = self.tree.selection()
        for a in self._hl:
            try:
                a.remove()
            except Exception:                                   # noqa: BLE001
                pass
        self._hl = []
        if not sel:
            self.canvas.draw_idle()
            return
        i = int(sel[0])
        v = self._vals()[i]
        if not np.isfinite(v):
            return
        no = self.rows[i]["__no"]
        self._hl.append(self.ax1.axvline(no, color="#e6a23c", lw=1.0,
                                         ls=":", zorder=2))
        self._hl.append(self.ax1.scatter([no], [v], s=90, facecolors="none",
                                         edgecolors=HOT, linewidths=1.8,
                                         zorder=5))
        self.canvas.draw_idle()

    # ---------------------------------------------------------- 导出
    def export_csv(self):
        if not self.rows:
            messagebox.showinfo(APP_TITLE, "先打开一个文件。")
            return
        st = self.stats
        base = os.path.splitext(os.path.basename(self.path or "export"))[0]
        path = filedialog.asksaveasfilename(
            title="导出 CSV", defaultextension=".csv",
            initialfile=f"{base}_{self.metric}.csv",
            filetypes=[("CSV 文件", "*.csv")])
        if not path:
            return
        vals = self._vals()
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["点号", self.metric, "偏离中位",
                            "相对中位%"])
                for i, r in enumerate(self.rows):
                    v = vals[i]
                    if not np.isfinite(v):
                        w.writerow([r["__no"], "", "", ""])
                        continue
                    dev = v - st["med"]
                    pct = ("" if st["med"] == 0
                           else f"{dev / abs(st['med']) * 100:.2f}")
                    w.writerow([r["__no"], f"{v:.6g}", f"{dev:+.6g}", pct])
                w.writerow([])
                w.writerow(["统计", "数值"])
                w.writerow(["点数", st["n"]])
                w.writerow(["中位数", f"{st['med']:.6g}"])
                w.writerow(["极差", f"{st['rng']:.6g}"])
                w.writerow(["最小", f"{st['lo']:.6g}"])
                w.writerow(["最大", f"{st['hi']:.6g}"])
                w.writerow(["均值", f"{st['mean']:.6g}"])
                w.writerow(["标准差", f"{st['std']:.6g}"])
        except Exception as e:                                  # noqa: BLE001
            messagebox.showerror(APP_TITLE, f"导出失败：{e}")
            return
        self.status_var.set(f"已导出：{path}")


# ---------------------------------------------------------------------- 入口
def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    enable_dpi_awareness()
    root = tk.Tk()
    root.title(APP_TITLE)
    setup_style()
    root.configure(bg=BG)
    fit_geometry(root, 1240, 840, 980, 640)
    path = argv[0] if argv else None
    if path and not os.path.isfile(path):
        path = None
    BstViewer(root, path)
    root.mainloop()


if __name__ == "__main__":
    main()
