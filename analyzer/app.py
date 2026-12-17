# -*- coding: utf-8 -*-
"""主窗口 AnalyzerWindow —— 只做「拼装」，不放任何功能代码。

一个页签一个文件，窗口类靠多继承把它们拼回同一个窗口：

    ShellMixin      窗口框架：工具栏、目录栏、查看栏、打开文件、刷新、导出
                    → analyzer/ui/shell.py
    WavePageMixin   波形页（六轴全览 / 单轴 / 应变片、框选时段）  → analyzer/extras/wave.py
    TablePageMixin  数据表页（逐块明细 / 导出 CSV）              → analyzer/extras/table.py
    StatPageMixin   统计页（SNR 热点图 / 当前测点叠加）           → analyzer/extras/stat.py

其余页签的面板不在这里 import：切到那一页时由 shell 按需创建，
各自来自 analyzer/extras/<页签>.py（计算 / 拐点 / 频谱 / 时间 / 网床 / 筛选 / 偏移 /
实时采集 / 设备配置）。

日志格式、算法口径、帧协议等说明不在本文件——见 docs/使用说明.html 与各模块头注释。
"""

import tkinter as tk

from analyzer.ui.shell import ShellMixin
from analyzer.extras.wave import WavePageMixin
from analyzer.extras.table import TablePageMixin
from analyzer.extras.stat import StatPageMixin


class AnalyzerWindow(ShellMixin, WavePageMixin, TablePageMixin,
                     StatPageMixin, tk.Toplevel):
    """波形分析器主窗口（11 个页签，每页一个 extras/*.py）。"""


def open_viewer(parent=None, path=None):
    """开一个查看窗口：没有父窗口时自己建 Tk 根窗口并隐藏。"""
    if parent is None:
        root = tk.Tk()
        root.withdraw()
        win = AnalyzerWindow(root, path)
        win.protocol("WM_DELETE_WINDOW",
                     lambda: (win.destroy(), root.destroy()))
        return win, root
    return AnalyzerWindow(parent, path), None
