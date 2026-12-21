# -*- coding: utf-8 -*-
"""测点下拉框（波形页左上角的点号选择器）。

由原单文件主程序拆出，逻辑未改动。
"""

import tkinter as tk
from tkinter import ttk

from analyzer.config import BAR_BG, UI_FONT
from analyzer.ui.kit import ToolTip


class PointDrop(tk.Frame):
    """测点下拉：点文字切换波形，勾上表示这个点不参与统计。"""

    def __init__(self, master, on_pick, on_exclude):
        super().__init__(master, background=BAR_BG)
        self._on_pick = on_pick
        self._on_exclude = on_exclude
        self._points = []
        self._total = 0
        self._idx = -1
        self._excluded = set()
        self._pop = None
        self._out_id = None
        self.btn = ttk.Button(self, text="未选择", width=34,
                              style="GV.TButton", command=self._toggle)
        self.btn.pack(side=tk.LEFT)
        ToolTip(self.btn,
                "点开后：勾上的测点不参与统计（热点图 / SNR 不算它）。\n"
                "点文字切换当前波形，波形里仍可查看被勾掉的点。")

    def set_points(self, points, total=0):
        self._close()
        self._points = list(points or [])
        self._total = int(total or len(self._points))
        self._idx = 0 if self._points else -1
        self._excluded = set()
        self._refresh_btn()

    def current(self, index=None):
        if index is None:
            return self._idx
        if not self._points:
            self._idx = -1
        else:
            self._idx = max(0, min(len(self._points) - 1, int(index)))
        self._refresh_btn()
        return self._idx

    def _fmt_xy(self, v):
        return f"{v:.1f}" if isinstance(v, (int, float)) else "—"

    def _row_text(self, p):
        if p.get("label"):
            return f"{p['point']}/{self._total}  ({p['label']})"
        if p.get("x") is None or p.get("y") is None:
            return f"{p['point']}/{self._total}  (无坐标)"
        return (f"{p['point']}/{self._total}  "
                f"(X={self._fmt_xy(p.get('x'))}, Y={self._fmt_xy(p.get('y'))})")

    def _refresh_btn(self):
        if self._idx < 0 or self._idx >= len(self._points):
            text = "未选择"
        else:
            text = self._row_text(self._points[self._idx])
        n = len(self._excluded)
        if n:
            text += f"   已排除 {n}"
        try:
            self.btn.configure(text=text)
        except tk.TclError:
            pass

    def _toggle(self):
        if self._pop is not None:
            self._close()
            return
        if not self._points:
            return
        pop = tk.Toplevel(self)
        pop.overrideredirect(True)
        try:
            pop.attributes("-topmost", True)
        except tk.TclError:
            pass
        self._pop = pop
        self.update_idletasks()
        ph = min(460, 28 * len(self._points) + 36)
        x = self.btn.winfo_rootx()
        y = self.btn.winfo_rooty() + self.btn.winfo_height()
        sh = self.winfo_screenheight()
        if y + ph > sh - 48:
            y = max(0, self.btn.winfo_rooty() - ph)
        pop.geometry(f"360x{ph}+{x}+{y}")

        tk.Label(pop, text="勾上 = 不参与计算　　点文字 = 看这个点的波形",
                 anchor="w", font=(UI_FONT, 8),
                 fg="#666666").pack(fill=tk.X, padx=6, pady=(4, 0))
        body = tk.Frame(pop)
        body.pack(fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(body, highlightthickness=0, width=340)
        sb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas)
        win_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)

        def _fit(_e=None):
            # 弹层刚建好时 canvas 还没排版，winfo_width() 是 1；照这个值设
            # 窗口项宽度会把整列压成 1px（列表看着是空的，得点一下滚动条
            # 触发重排才显示）。所以小于 8 就当没量到，等 Configure 再来一次。
            w = canvas.winfo_width()
            if w > 8:
                canvas.itemconfigure(win_id, width=w)
            canvas.configure(scrollregion=canvas.bbox("all"))

        inner.bind("<Configure>", _fit)
        canvas.bind("<Configure>", _fit)     # 第一次排版完再修一次宽度
        pop.after_idle(_fit)

        def _wheel(e):
            canvas.yview_scroll(int(-e.delta / 120), "units")
            return "break"

        inner.bind("<MouseWheel>", _wheel)
        canvas.bind("<MouseWheel>", _wheel)
        pop.bind("<MouseWheel>", _wheel)

        for i, p in enumerate(self._points):
            row = tk.Frame(inner, bg="#fff8e1" if i == self._idx else "#ffffff")
            row.pack(fill=tk.X)
            var = tk.BooleanVar(value=p["point"] in self._excluded)
            fg = "#999999" if p["point"] in self._excluded else "#222222"
            lb = tk.Label(row, text=self._row_text(p), anchor="w", fg=fg,
                          bg=row["bg"], font=(UI_FONT, 9),
                          cursor="hand2")
            tk.Checkbutton(
                row, variable=var, bg=row["bg"],
                command=lambda pt=p["point"], v=var, lab=lb: self._set_ex(pt, v, lab)
            ).pack(side=tk.LEFT)
            lb.pack(side=tk.LEFT, fill=tk.X, expand=True)
            lb.bind("<Button-1>", lambda e, k=i: self._pick(k))

        pop.bind("<Escape>", lambda e: self._close())
        top = self.winfo_toplevel()
        self._out_id = top.bind("<ButtonPress-1>", self._outside, add="+")
        pop.focus_set()

    def _outside(self, event):
        if self._pop is None:
            return
        w = event.widget
        if w is self.btn:
            return
        try:
            parent = w
            while parent is not None:
                if parent is self or parent is self._pop:
                    return
                parent = getattr(parent, "master", None)
        except tk.TclError:
            return
        self._close()

    def _set_ex(self, pt, var, lab=None):
        if var.get():
            self._excluded.add(pt)
        else:
            self._excluded.discard(pt)
        if lab is not None:
            try:
                lab.configure(fg="#999999" if var.get() else "#222222")
            except tk.TclError:
                pass
        self._refresh_btn()
        if self._on_exclude:
            self._on_exclude(set(self._excluded))

    def _pick(self, index):
        self.current(index)
        self._close()
        if self._on_pick:
            self._on_pick()

    def _close(self):
        top = None
        try:
            top = self.winfo_toplevel()
        except tk.TclError:
            top = None
        if top is not None and self._out_id:
            try:
                top.unbind("<ButtonPress-1>", self._out_id)
            except tk.TclError:
                pass
        self._out_id = None
        if self._pop is not None:
            try:
                self._pop.destroy()
            except tk.TclError:
                pass
            self._pop = None
