"""
波形日志查看器（IMU 六轴 / 应变片）

打开 .log 文件后自动识别格式，直接进入 IMU 六轴查看器：
  - probe 新固件：`=== probe at X=.., Y=.. run=N/M ===`
    （应变片 + IMU 六轴，块头带 run 参数 → 显示「第几次调平」）
  - 网格日志：`# PRTOUCH_GRID_LOG` + `#PT n/m ...`（应变片 + IMU 六轴）
  - 采集记录：`=== POINT #N ===` + `PRES_DATA_CH0_SRC`（只有 IMU az）

启动直接进入空窗口，文件从界面左侧「打开目录」或工具栏打开。
把 .log 或文件夹拖到 exe 上时仍直接打开。
"""

import os
import sys
import tkinter as tk
from tkinter import messagebox

try:
    from grid_viewer import (GridViewerWindow, enable_dpi_awareness,
                             prewarm_mpl)
    _HAS_VIEWER = True
except Exception:   # noqa: BLE001
    GridViewerWindow = None
    _HAS_VIEWER = False

    def enable_dpi_awareness():
        """grid_viewer 缺失时的空实现。"""
        return None

    def prewarm_mpl():
        """grid_viewer 缺失时的空实现。"""
        return None


def choose_file_and_run():
    enable_dpi_awareness()
    root = tk.Tk()
    root.withdraw()

    # 支持把 .log 文件直接拖到 exe 图标上（带路径参数就不弹对话框）
    # 也支持拖一个**文件夹**：直接进「文件夹批量分析」，一次算完里面所有日志
    filename = ""
    folder = ""
    if len(sys.argv) > 1:
        arg = sys.argv[1]
        if os.path.isfile(arg):
            filename = arg
        elif os.path.isdir(arg):
            folder = arg

    if not _HAS_VIEWER:
        messagebox.showerror(
            "错误",
            "未找到 grid_viewer 模块。\n"
            "请确认 grid_viewer.py 与本程序在同一目录。")
        root.destroy()
        return

    # 直接进六轴查看器。没有拖入文件时是空窗口，不弹选文件框。
    prewarm_mpl()
    win = GridViewerWindow(root, filename or None)
    win.protocol("WM_DELETE_WINDOW", lambda: (win.destroy(), root.destroy()))
    if folder:
        # 拖进来的是文件夹：稍等一下让主窗口先摆好，再弹批量分析
        win.after(300, lambda: win.open_folder_path(folder))
    root.mainloop()


if __name__ == "__main__":
    choose_file_and_run()
