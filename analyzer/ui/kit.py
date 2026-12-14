"""UI 基础件。

Windows 高 DPI 适配、窗口尺寸自适应、ttk 统一样式、画布尺寸同步、
鼠标悬停提示。不依赖业务逻辑。
"""

import sys
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace

from ..config import BAR_BG, UI_FONT

_DPI_DONE = False


_DPI_DONE = False


def enable_dpi_awareness():
    """Windows 高 DPI 适配：让界面在缩放 125%/150% 的屏幕上不发虚。

    必须在创建 Tk 根窗口之前调用，重复调用无副作用。
    """
    global _DPI_DONE
    if _DPI_DONE:
        return
    _DPI_DONE = True
    try:
        import ctypes
        try:
            # 1 = PROCESS_PER_MONITOR_DPI_AWARE
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


def ui_scale():
    """返回 Windows 显示缩放系数（1.0 = 100%），用于换算窗口尺寸。"""
    try:
        import ctypes
        dpi = ctypes.windll.user32.GetDpiForSystem()
        if dpi:
            return max(1.0, dpi / 96.0)
    except Exception:  # noqa: BLE001
        pass
    return 1.0


def _work_area(win):
    """返回屏幕工作区 (x, y, w, h)：已扣掉任务栏，拿不到时退化为全屏。

    Tk 的 winfo_screenheight() 返回的是【全屏高度】，包含任务栏占据的
    区域。若直接用它居中，窗口会被任务栏压住一截，所以要优先取
    Windows 的 SPI_GETWORKAREA（有任务栏的话更准）。
    """
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        rect = RECT()
        # SPI_GETWORKAREA = 0x0030
        if ctypes.windll.user32.SystemParametersInfoW(
                0x0030, 0, ctypes.byref(rect), 0):
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w > 200 and h > 200:
                return rect.left, rect.top, w, h
    except Exception:  # noqa: BLE001
        pass
    return 0, 0, win.winfo_screenwidth(), win.winfo_screenheight()


def fit_geometry(win, want_w, want_h, min_w=900, min_h=560,
                 max_ratio_w=0.94, max_ratio_h=0.94):
    """按屏幕【工作区】自适应窗口尺寸并居中（自动考虑 DPI 缩放）。

    关键点：用工作区而不是全屏来算尺寸和位置，否则窗口会被任务栏压住，
    或在 1080p 这种"高度吃紧"的屏幕上贴到任务栏边缘。
    """
    win.update_idletasks()
    wx, wy, ww, wh = _work_area(win)     # 工作区（已扣任务栏）
    s = ui_scale()                       # 高 DPI 屏幕上放大窗口，保持信息密度

    # 以工作区为基准：既不超出任务栏，也不超出屏幕
    w = min(int(want_w * s), int(ww * max_ratio_w))
    h = min(int(want_h * s), int(wh * max_ratio_h))
    w = max(w, min(int(min_w * s), int(ww * 0.95)))
    h = max(h, min(int(min_h * s), int(wh * 0.95)))

    # 硬兜底：任何情况下都不许超过工作区
    w = min(w, ww)
    h = min(h, wh)

    x = wx + max(0, (ww - w) // 2)
    y = wy + max(0, (wh - h) // 2)
    win.geometry(f"{w}x{h}+{x}+{y}")
    # 最小尺寸不能大于实际尺寸，也不能大于工作区，否则用户没法把窗口缩小
    win.minsize(min(min_w, w), min(min_h, h))


def apply_ui_fonts():
    """Linux / WSL 上把 Tk 默认字体换成有中文的家族。

    没单独写 font 的控件（页签、菜单、多数 ttk 标签）走这套命名字体。
    Windows 自带的默认字体已经能显示中文，这里不动。
    必须在创建根窗口之后调用。
    """
    if sys.platform == "win32":
        return
    import tkinter.font as tkfont
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                 "TkCaptionFont", "TkSmallCaptionFont", "TkIconFont",
                 "TkTooltipFont"):
        try:
            tkfont.nametofont(name).configure(family=UI_FONT)
        except tk.TclError:
            pass


def setup_ttk_style():
    """统一 ttk 控件样式（多个窗口共用）。"""
    style = ttk.Style()
    try:
        style.theme_use("vista")
    except Exception:  # noqa: BLE001
        pass
    base = (UI_FONT, 9)
    # Linux 主题默认字体不含中文。页签、勾选框、分组标题没单独写 font，
    # 这里统一换成 UI_FONT。Windows 沿用系统主题字体。
    if sys.platform != "win32":
        for spec in ("TLabel", "TButton", "TCheckbutton", "TRadiobutton",
                     "TLabelframe.Label", "TNotebook.Tab", "Treeview",
                     "Treeview.Heading", "TMenubutton"):
            style.configure(spec, font=base)
    # 与主程序 Toolbar.TButton 保持同一 padding / 字号，按钮观感统一
    style.configure("GV.TButton", padding=(10, 6), font=base)
    style.configure("Quick.TButton", padding=(4, 3), font=base)
    style.configure("Var.TButton", padding=(4, 3),
                    font=("Consolas", 10, "bold"))
    style.configure("GVInfo.TLabel", font=base, foreground="#555",
                    background=BAR_BG)


def sync_canvas_size(canvas):
    """把画布里的 Figure / 位图，与画布控件当前的像素尺寸对齐。

    TkAgg 的画布其实有两套尺寸：Figure 的像素尺寸（figsize × dpi）和
    真正贴在控件上的那张位图（PhotoImage）。两者必须和控件一样大，
    否则多出来的部分会被裁掉——表现就是"窗口放大后，右边的子图、
    底部的横轴少了一节"。

    窗口刚显示时（尤其 Windows 125% / 150% 缩放），第一次 <Configure>
    可能在 matplotlib 拿到 DPI 比例之前就跑了，Figure 会算大 1.25 倍，
    位图也可能停在初始尺寸。这里做一次校验，不一致就借用 matplotlib
    自己的 canvas.resize() 把两者一起修正。

    返回是否真的改动过尺寸。
    """
    try:
        widget = canvas.get_tk_widget()
        w, h = widget.winfo_width(), widget.winfo_height()
    except (tk.TclError, AttributeError):
        return False
    if w < 120 or h < 80:
        return False
    fig = getattr(canvas, "figure", None)
    if fig is None:
        return False
    try:
        dpi = fig.get_dpi() or 100.0
        fw, fh = fig.get_size_inches()
        same = (int(canvas._tkphoto.width()) == w
                and int(canvas._tkphoto.height()) == h
                and abs(round(fw * dpi) - w) <= 1
                and abs(round(fh * dpi) - h) <= 1)
    except Exception:   # noqa: BLE001 - 私有属性缺失时按"不一致"处理
        same = False
    if same:
        return False
    try:
        canvas.resize(SimpleNamespace(width=w, height=h))
    except Exception:   # noqa: BLE001
        return False
    return True


class ToolTip:
    """轻量鼠标悬停提示（不依赖第三方库）。"""
    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _show(self, _event=None):
        if self.tip is not None or not self.text:
            return
        try:
            rx = self.widget.winfo_rootx()
            ry = self.widget.winfo_rooty()
            hh = self.widget.winfo_height()
        except tk.TclError:
            return
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        tk.Label(self.tip, text=self.text, justify="left",
                 background="#ffffe0", foreground="#222",
                 relief="solid", borderwidth=1,
                 font=(UI_FONT, 9),
                 padx=8, pady=5).pack()
        # 先量出提示框多大，再夹回**窗口**里（窗口比屏幕小的时候只夹屏幕
        # 还是会飘到界面外面去）。
        # 计算页右下角的「起始点 / 截断点」贴着窗口底边，照老办法往控件
        # **下方**摆，提示会掉到窗口外面根本看不见 —— 下面放不下就翻到
        # 控件上方，右边出界就往左挪，实在挤不下才退回屏幕边界。
        self.tip.update_idletasks()
        try:
            w = self.tip.winfo_reqwidth()
            h = self.tip.winfo_reqheight()
            sw = self.widget.winfo_screenwidth()
            sh = self.widget.winfo_screenheight()
            tl = self.widget.winfo_toplevel()
            wx = tl.winfo_rootx()
            wy = tl.winfo_rooty()
            ww = tl.winfo_width()
            wh = tl.winfo_height()
        except tk.TclError:
            w = h = sw = sh = 0
            wx = wy = ww = wh = 0
        x = rx + 16
        y = ry + hh + 4
        if w > 0 and sh > 0:
            # 1) 纵向：下方放不下 → 翻到控件上方 → 再不行贴窗口顶
            if y + h > wy + wh - 4:
                y = ry - h - 4
            if y < wy + 4:
                y = wy + 4
            if y + h > sh - 8:              # 窗口本身就超出屏幕时兜底
                y = max(sh - h - 8, 8)
            # 2) 横向：右边出界 → 往左挪（先按窗口，再按屏幕）
            right = min(wx + ww, sw) if ww > 0 else sw
            if x + w > right - 4:
                x = right - w - 4
            if x < max(wx, 0) + 4:
                x = max(wx, 0) + 4
            if x < 8:
                x = 8
        self.tip.wm_geometry(f"+{int(x)}+{int(y)}")

    def _hide(self, _event=None):
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None

