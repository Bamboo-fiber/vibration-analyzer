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



def _px(value):
    """pack 的 padx/pady 值 → 整数像素（兼容单值 / 二元组 / 字符串）。"""
    if value is None:
        return 0
    if isinstance(value, (tuple, list)):
        return _px(value[0]) if value else 0
    try:
        return int(float(value))
    except (TypeError, ValueError):
        try:
            return int(float(str(value).split()[-1]))
        except Exception:   # noqa: BLE001
            return 0


def _pad_pair(value):
    if isinstance(value, (tuple, list)):
        if not value:
            return 0, 0
        if len(value) == 1:
            return _px(value[0]), _px(value[0])
        return _px(value[0]), _px(value[1])
    return _px(value), _px(value)


def _frame_pads(frame):
    """ttk.Frame 的 padding → (left, top, right, bottom)。

    ttk 的 height 只管内容区，必须自己把上下 padding 加回去，
    否则带 padding 的行（如设备配置页）会被切掉底下一截。
    """
    try:
        pad = frame.cget("padding")
    except tk.TclError:
        return 0, 0, 0, 0
    if pad is None or pad == "":
        return 0, 0, 0, 0
    if isinstance(pad, str):
        nums = [_px(x) for x in pad.split()]
    elif isinstance(pad, (tuple, list)):
        nums = [_px(x) for x in pad]
    else:
        nums = [_px(pad)]
    if not nums:
        return 0, 0, 0, 0
    if len(nums) == 1:
        return nums[0], nums[0], nums[0], nums[0]
    if len(nums) == 2:
        return nums[0], nums[1], nums[0], nums[1]
    if len(nums) == 3:
        return nums[0], nums[1], nums[2], nums[1]
    return nums[0], nums[1], nums[2], nums[3]


def flowify(frame, vgap=2):
    """把工具栏里原本 ``pack(side=LEFT)`` 的一行改成放不下就自动换行。

    用法：一行控件全部 pack 完之后调一次 ``flowify(row)``，返回原 frame。
    原理：接管这行现有的 pack 子控件（``pack_forget`` 后改用 ``place``），
    按 frame 当前宽度从左往右排；下一个控件放不下就另起一行，frame 高度
    按行数自动长高。原来 ``expand=True`` 的输入框/下拉框占满本行剩余宽度。

    窗口缩放时自动重排，所以窄窗口下按钮不会被挤出可视区或丢掉。
    """
    try:
        slaves = list(frame.pack_slaves())
    except tk.TclError:
        return frame
    if not slaves:
        return frame

    items = []
    for w in slaves:
        try:
            info = w.pack_info()
        except tk.TclError:
            continue
        padx = _pad_pair(info.get("padx", 0))
        pady = _pad_pair(info.get("pady", 0))
        fill = str(info.get("fill", "none")).lower()
        try:
            expand = bool(int(info.get("expand", 0)))
        except (TypeError, ValueError):
            expand = False
        is_sep = False
        try:
            is_sep = (isinstance(w, ttk.Separator)
                      and str(w.cget("orient")).lower() == "vertical")
        except Exception:   # noqa: BLE001
            pass
        vfill = is_sep or ("y" in fill)
        items.append((w, padx, pady, expand, vfill))
        w.pack_forget()

    # 高度由我们按行数算，不能让 pack 按当前 place 子控件反推（place 不参与
    # propagate，但显式关掉更稳：窗口变窄时高度要能长高，不能被旧值卡住）。
    frame.pack_propagate(False)
    pad_l, pad_t, pad_r, pad_b = _frame_pads(frame)
    state = {"job": None, "busy": False}

    def _schedule():
        if state["busy"]:
            return
        job = state["job"]
        if job is not None:
            try:
                frame.after_cancel(job)
            except Exception:   # noqa: BLE001
                pass
            state["job"] = None
        try:
            state["job"] = frame.after_idle(_relayout)
        except tk.TclError:
            pass

    def _relayout():
        state["job"] = None
        if state["busy"]:
            return
        state["busy"] = True
        try:
            if not frame.winfo_exists():
                return
            avail = frame.winfo_width() - pad_l - pad_r
            if frame.winfo_width() <= 1:
                par = frame.master
                pw = par.winfo_width() if par is not None else 1
                avail = max(1, pw - 16) if pw > 1 else 600
            avail = max(1, avail)

            rows, cur, curw = [], [], 0
            for it in items:
                w = it[0]
                try:
                    if not w.winfo_exists():
                        continue
                    rw = w.winfo_reqwidth() + it[1][0] + it[1][1]
                except tk.TclError:
                    continue
                if cur and curw + rw > avail:
                    rows.append((cur, curw))
                    cur, curw = [], 0
                cur.append(it)
                curw += rw
            if cur:
                rows.append((cur, curw))

            y = 0
            for ri, (row, basew) in enumerate(rows):
                try:
                    rowh = max(it[0].winfo_reqheight() + it[2][0] + it[2][1]
                               for it in row)
                except tk.TclError:
                    continue
                exps = [it for it in row if it[3]]
                extra = max(0, avail - basew) // len(exps) if exps else 0
                x = 0
                for (w, (pl, pr), (pt, pb), expand, vfill) in row:
                    try:
                        reqw = w.winfo_reqwidth()
                        reqh = w.winfo_reqheight()
                    except tk.TclError:
                        continue
                    ww = reqw + extra if expand else reqw
                    px = x + pl
                    args = {"x": int(px),
                            "y": int(y + pt)}
                    if expand:
                        args["width"] = max(reqw, int(min(
                            ww, max(reqw, avail - px - pr))))
                        args["y"] = int(y + pt + max(
                            0, (rowh - pt - pb - reqh) // 2))
                    elif vfill:
                        args["y"] = int(y + pt)
                        args["height"] = max(reqh, int(rowh - pt - pb))
                    else:
                        args["y"] = int(y + pt + max(
                            0, (rowh - pt - pb - reqh) // 2))
                    try:
                        w.place(**args)
                    except tk.TclError:
                        pass
                    x += ww + pl + pr
                y += rowh + (vgap if ri < len(rows) - 1 else 0)

            # ttk.Frame 的 height 是内容高度：上下 padding 要另加
            total = max(1, int(y))
            want_h = total + pad_t + pad_b
            try:
                cur_h = int(frame.cget("height") or 0)
            except (tk.TclError, ValueError):
                cur_h = 0
            if cur_h != want_h:
                try:
                    frame.configure(height=want_h)
                except tk.TclError:
                    pass
        except Exception:   # noqa: BLE001
            pass
        finally:
            state["busy"] = False

    frame._flow_state = state
    frame._flow_items = items
    frame._flow_refresh = _schedule
    frame.bind("<Configure>", lambda _e: _schedule(), add="+")
    # 子控件自己变大（比如标签文字改了、下拉候选变长）也要重新分行
    for it in items:
        try:
            it[0].bind("<Configure>", lambda _e: _schedule(), add="+")
        except tk.TclError:
            pass
    _schedule()
    return frame
