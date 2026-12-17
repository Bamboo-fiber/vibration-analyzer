# -*- coding: utf-8 -*-
"""波形分析器 —— 上位机入口（整个程序唯一被双击 / 被打包成 exe 的文件）。

它是整个上位机唯一被双击 / 被打包成 exe 的文件，只负责三件事：
    · 解析命令行（拖入的日志文件、文件夹）
    · 建 Tk 根窗口、开主窗口 AnalyzerWindow
    · 进事件循环

界面代码在 analyzer/app.py 与 analyzer/extras/、analyzer/ui/，
算法在 analyzer/dsp/，日志解析在 analyzer/data/，设备对接在 analyzer/imu/。

用法::

    python analyzer/main.py [日志文件|文件夹 ...]
    python -m analyzer.main [日志文件|文件夹 ...]
"""

import os
import sys

# 直接按脚本运行时（python analyzer/main.py），sys.path[0] 是 analyzer/ 本身，
# 里面没有 analyzer 包，因此把仓库根补进去，包内导入才成立。
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tkinter as tk

from analyzer.app import AnalyzerWindow
from analyzer.ui.kit import apply_ui_fonts, enable_dpi_awareness
from analyzer.ui.mpl import prewarm_mpl


def parse_targets(argv):
    """把命令行参数分成「要一起打开的文件列表」和「要批量分析的文件夹」。"""
    files = []
    folder = ""
    for arg in argv:
        if os.path.isfile(arg):
            files.append(arg)
        elif os.path.isdir(arg) and not folder:
            folder = arg
    return files, folder


def main(argv=None):
    """启动界面。没有参数时开空窗口，不弹选文件框。"""
    argv = sys.argv[1:] if argv is None else list(argv)
    files, folder = parse_targets(argv)

    enable_dpi_awareness()
    prewarm_mpl()                      # 先把 matplotlib 拉起来，首绘图不卡

    root = tk.Tk()
    apply_ui_fonts()
    root.withdraw()
    win = AnalyzerWindow(root, files[0] if len(files) == 1 else None)
    win.protocol("WM_DELETE_WINDOW", lambda: (win.destroy(), root.destroy()))

    if len(files) > 1:
        # 选中多个日志「用本程序打开」：走和目录多选同一条合并路径
        win.after(80, lambda ps=tuple(files): win.open_files_together(ps))
    elif folder:
        # 拖进来的是文件夹：等窗口摆好再弹批量分析
        win.after(300, lambda d=folder: win.open_folder_path(d))

    win.lift()
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
