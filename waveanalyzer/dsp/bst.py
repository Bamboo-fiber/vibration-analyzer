# -*- coding: utf-8 -*-
"""偏移（bst_zoft）：记录头键值提取与数字格式化。

拆分自原 grid_viewer.py，逻辑未改动。
"""

import re
import numpy as np


__all__ = ["BST_SAMPLES_PER_POINT", "BST_OK_RANGE", "BST_OK_STD", "BST_OK_COLORS", "_BST_KV_RE", "_BST_SKIP", "_BST_SEQ_RE", "_bst_fmt", "_bst_xy"]


_BST_KV_RE = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"
    r"(-?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)(?![/\w])")



# 块头里这几个不是「指标」：坐标 / 编号已经在表格列里，别塞进下拉
_BST_SKIP = {"x", "y", "X", "Y", "point", "sample", "run", "no"}



# 块头的探测序号：`--- #12 bst_indx=62 … ---`（PointLog 存的是 `#12 …`）。
# 这个 #N 是**同一个测点内的第几次探测**，每个新测点重新从 #1 开始。
_BST_SEQ_RE = re.compile(r"^\s*(?:-{2,}[ \t]*)?#[ \t]*(\d+)")



# 一个测点要探测多少次（固件 PROBE_ACCURACY 的 samples）。只用来把
# 「探测次数」换算成「几个点」——日志里点数不是 100 时照样按序号分组。
BST_SAMPLES_PER_POINT = 100



# 探点达标判据（偏移页热点图 / 报告共用）：极差 ≤ 0.02 且 标准差 ≤ 0.003（千分之3）。
BST_OK_RANGE = 0.02


BST_OK_STD = 0.003


BST_OK_COLORS = {"ok": "#2e9e5b", "bad": "#d64541", "none": "#9aa8b5"}




def _bst_fmt(x, nd=4):
    """紧凑数字：≥1000 千分位、≥1 去尾零、<1 保留 nd 位小数。"""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(x):
        return "—"
    a = abs(x)
    if a >= 1000:
        return f"{x:,.0f}"
    if a >= 1:
        return f"{x:.{nd}f}".rstrip("0").rstrip(".")
    return f"{x:.{nd}f}"




def _bst_xy(x, y, nd=3):
    """坐标文本 `X=40, Y=5`；任一坐标缺失/非数就返回空串。

    坐标来自块头/分组头的 X=.. Y=..；偏移页的下拉、统计条、图表标题、
    明细表、CSV 都用它，保证同一个点在各处显示一致。
    """
    try:
        if x is None or y is None:
            return ""
        xf, yf = float(x), float(y)
        if not (np.isfinite(xf) and np.isfinite(yf)):
            return ""
        return f"X={_bst_fmt(xf, nd)}, Y={_bst_fmt(yf, nd)}"
    except (TypeError, ValueError):
        return ""
