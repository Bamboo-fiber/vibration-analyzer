# -*- coding: utf-8 -*-
"""matplotlib 延迟导入。

matplotlib（含 backend_tkagg）导入要 0.8s 左右。双击 exe 后先弹文件对话框，
等真正选完文件再导入，对话框就能几乎立刻出现，不再卡在导入上。
主程序还会在对话框打开期间用后台线程预先导入（见 prewarm_mpl），
用户选文件那几秒正好把这段时间盖住。

其它模块统一这样用：

    from analyzer.ui import mpl
    mpl.ensure_mpl()
    fig = mpl.Figure(figsize=(8, 6), dpi=100)

注意：这里必须是**模块属性**访问（mpl.Figure），不能在别处 `from
analyzer.ui.mpl import Figure` —— 那样拿到的是导入那一刻的 None，
延迟导入就失效了。
"""

import threading

Figure = None
FigureCanvasTkAgg = None
NavigationToolbar2Tk = None
GridSpec = None
_mpl_ready = False
_mpl_lock = threading.Lock()


def _register_cjk_fonts():
    """matplotlib 的字体缓存经常扫不到 Noto 的 .ttc，图上中文就会掉成方块。

    名字已经在缓存里就什么都不做。否则把系统里的思源黑体注册进去。
    Windows 上微软雅黑本来就在缓存里，这里不会走到注册。
    """
    import os
    from matplotlib import font_manager
    known = {f.name for f in font_manager.fontManager.ttflist}
    if known.intersection(("Microsoft YaHei", "SimHei", "Noto Sans CJK SC",
                           "WenQuanYi Zen Hei")):
        return
    for path in (
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"):
        if os.path.isfile(path):
            try:
                font_manager.fontManager.addfont(path)
            except (OSError, RuntimeError, ValueError):
                pass


def ensure_mpl():
    """按需导入 matplotlib 并配好中文字体（只执行一次）。"""
    global Figure, FigureCanvasTkAgg, NavigationToolbar2Tk, GridSpec
    global _mpl_ready
    if _mpl_ready:
        return
    with _mpl_lock:
        if _mpl_ready:
            return
        import matplotlib
        matplotlib.use("TkAgg")
        _register_cjk_fonts()
        # Windows fonts first, then the Linux CJK families installed by
        # `apt install fonts-noto-cjk`; matplotlib takes the first one that
        # actually exists, so one list works on both platforms.
        matplotlib.rcParams["font.sans-serif"] = [
            "Microsoft YaHei", "SimHei",
            "Noto Sans CJK SC", "Noto Sans CJK JP", "WenQuanYi Zen Hei",
            "Arial Unicode MS", "DejaVu Sans"]
        matplotlib.rcParams["axes.unicode_minus"] = False
        from matplotlib.backends.backend_tkagg import (
            FigureCanvasTkAgg as _Canvas, NavigationToolbar2Tk as _Toolbar)
        from matplotlib.figure import Figure as _Figure
        from matplotlib.gridspec import GridSpec as _GridSpec
        Figure, FigureCanvasTkAgg, NavigationToolbar2Tk = (
            _Figure, _Canvas, _Toolbar)
        GridSpec = _GridSpec
        _mpl_ready = True


def prewarm_mpl():
    """后台线程预导入 matplotlib：和文件对话框并行，省掉选完文件后的等待。"""
    threading.Thread(target=ensure_mpl, daemon=True,
                     name="mpl-prewarm").start()


__all__ = ["Figure", "FigureCanvasTkAgg", "NavigationToolbar2Tk", "GridSpec",
           "ensure_mpl", "prewarm_mpl"]
