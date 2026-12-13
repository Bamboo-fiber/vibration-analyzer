# -*- coding: utf-8 -*-
"""
IMU 六轴 + 应变片 查看器（标签页界面：波形 / 数据表 / 统计 / 计算 / 拐点 / 频谱 / 时间）

三种日志格式，打开时自动识别：

1) 老格式 PRTOUCH_GRID_LOG（如 pres_wave.log）::

    # PRTOUCH_GRID_LOG count=5 samples=1000 clock=120000000.0

    #PT 1/25 sample=1 x=5.000 y=5.000 z=1.9110 trigger_tick=2887167669
    STRAIN,tick,t_s,raw
    <64 行>  tick,t_s,raw
    IMU,tick,t_s,ax,ay,az,gx,gy,gz
    <64 行>  tick,t_s,ax,ay,az,gx,gy,gz

2) 新采集固件（李工）probe 块（如 pres_buf.log）::

    === probe at X=5.000, Y=145.000 run=1/1 ===
    ##################
    cs1237_time: [64 个 float]
    cs1237:      [-2111, -2100, ...]        # 应变片 64 点
    imu_time:    [N 个 float]
    accel_x / accel_y / accel_z: [N 个 int]
    gyro_x  / gyro_y  / gyro_z:  [N 个 int]
    imu_samples_logged: 2340                # 0 表示这块没采到 IMU
    ##################

    # 有的固件只导短键名，且只采部分轴（如 pres_buf.log 只有 ay / az）：
    #   ay: [N 个 int]
    #   az: [N 个 int]
    # 解析器长短键名都认（ax/ay/az/gx/gy/gz 与 accel_x…/gyro_x… 等价），
    # 缺的轴补 NaN，界面按实有通道显示。

3) 采集记录格式（POINT 分组，如 pres_buf.log）::

    === POINT #1 X=40.000 Y=5.000 ===
    --- #1 pres_bst_indx=60 ... trigger_z=3.2810 ... ---
    PRES_TIME_CH0_SRC=-0.0189,...,0.0000    # 64 个时间
    PRES_DATA_CH0_SRC=2916,4489,...         # 64 个 IMU az 值（只有这一种数据）
    # 这种格式没有 IMU 六轴，界面自动只保留单通道视图，列名显示「IMU az」

功能：
  1. 一次性扫描文件、只记录每个块的字节偏移，之后按需 seek 读取；
     大文件也能秒级打开，且内存占用极低。
  2. 标签页布局：波形（六轴全览 / 单轴 / 应变片）、数据表、统计、计算、频谱。
  3. 「查看」下拉：六轴全览 / 应变片 / 单独某一轴（单轴大图）；
     没有 IMU 的格式自动只留「应变片」。
  4. 「倒序」勾选框：数据按相反顺序显示。
  5. 应变片 raw 曲线可视化。
  6. 计算页：对 IMU 六通道（或应变片 raw）做自由表达式运算并实时出图；
     并可「轴噪声滤波」——勾通道、选类型、按频谱页主峰填截止频率，
     一键生成 lowpass/highpass/bandpass/bandstop/notch 表达式；
     频率框支持分号一次填多处，也可以逐条攒成「滤波链」同时生效，
     同时叠加原始曲线、报出滤波前后的 RMS 变化。
  7. 频谱页：FFT 幅值谱 / 幅值谱 dB / Welch 功率谱 / 时频图，
     附带能量累计曲线和主峰表，用来看噪声能量落在哪些频率上。
     波形页上按住左键横向拖动可框选一段时间，频谱页勾「只分析选中时段」
     就只对这段做变换（样本变短、df 变粗，但排除段外干扰）。
  8. 调平次数：块头带 run=N/M 的 probe 文件显示「第几次调平」并可用下拉跳转；
     网格日志 / 采集记录没有 run，按单点重复测试处理，不标调平。
  9. 统计页两种模式：
       · 全数据点 —— 每个测点一格，出「SNR 热点图」和「成功率热点图」，
         下面再画一条「噪声 vs 撞击峰」柱状图（每测点两根柱，
         一眼看出是噪声大了还是撞击弱了）；SNR 阈值可拖滑块实时改，
         只换判据不重算，热点图立刻跟着变；
       · 当前测点 —— 只看当前测点的每次采集，左侧各次能量曲线叠加
         （对齐方式在这里才有意义）+ 逐次 SNR 柱状图 + 明细表。
     指标公式与「计算」页共用 energy_envelope()：
         n    = movmean(square(diff(notch(x, f0, Q))), smooth)
         噪声 = max(n 前 100-tail%)   撞击峰 = max(n 后 tail%)
         SNR  = 撞击峰 / 噪声         通过 = SNR >= 阈值
     多块波形按「尾部对齐 / 峰值对齐 / 窗口归一化」摆到一起比，
     旁边的表格给出每点的块数、样本范围、采样率、窗口时长、峰位置，
     用来核对各块是否真的可比（对齐不一致的点一眼就能看出来）。
"""

import base64
import collections
import csv
import glob
import math
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
import warnings
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from types import SimpleNamespace

import numpy as np

# ---------------- matplotlib 延迟导入 ----------------
# matplotlib（含 backend_tkagg）导入要 0.8s 左右。双击 exe 后先弹文件对话框，
# 等真正选完文件再导入，对话框就能几乎立刻出现，不再卡在导入上。
# 主程序还会在对话框打开期间用后台线程预先导入（见 prewarm_mpl），
# 用户选文件那几秒正好把这段时间盖住。
Figure = None
FigureCanvasTkAgg = None
NavigationToolbar2Tk = None
GridSpec = None
_mpl_ready = False
_mpl_lock = threading.Lock()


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
        matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei",
                                                  "Arial Unicode MS"]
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

# ============================================================
# 常量
# ============================================================

BLOCK_SAMPLES = 64                      # 每个数据块内应变/IMU 的点数
# 版本号：语义化版本 MAJOR.MINOR.PATCH（规则见同目录 CHANGELOG.md）
#   MAJOR  大功能 / 不兼容改动（文件格式、界面大改）→ +1，后两位置 0
#   MINOR  新增小功能（多一个开关、多一列、多一张图）→ +1，补丁位置 0
#   PATCH  只修 bug、不改行为 → +1
APP_VERSION = "2.3.5"
# 固件兼容下限：低于这个版本才提示烧写。上位机单独升补丁版时，已烧的固件
# 不必跟着重烧，版本不一致不应误报（v2.3.5 起改为按兼容下限判断）。
MIN_FW_VERSION = "2.3.3"
APP_TITLE = "波形分析器"
BAR_BG = "#eaeaea"                      # 工具栏底色（统一，别处也用这个）
# IMU 数据行列序：tick, t_s, ax, ay, az, gx, gy, gz  ->  ax 从第 2 列开始
IMU_COL0 = 2
IMU_CHANNELS = ["ax", "ay", "az", "gx", "gy", "gz"]
# 固件 IMU 日志缓冲上限（prtouch_v3_wrapper: pres_log_count, default=650,
# maxval=650）。正常块 imu_time / az / gy 都 ≤650；超了就是固件 FIFO 没停在
# 上限上（实测 2 号机 单次调平_失败_5_5.log 有 142 块超，最多 2601 点）。
IMU_LOG_CAP = 650
IMU_TITLES = {
    "ax": "加速度 ax", "ay": "加速度 ay", "az": "加速度 az",
    "gx": "角速度 gx", "gy": "角速度 gy", "gz": "角速度 gz",
}
IMU_COLORS = {
    "ax": "#d62728", "ay": "#2ca02c", "az": "#1f77b4",
    "gx": "#ff7f0e", "gy": "#9467bd", "gz": "#17becf",
}
STRAIN_COLOR = "#8c564b"
SEL_BAND = "#f0b429"                     # 波形上「选中时段」的底色（琥珀色）
PEAK_SIDE_W = 236                        # 计算页右侧「主峰」栏宽度（固定，不跟图抢）
PEAK_COUNT = 5                           # 主峰栏列几个峰（用户 10-29 指定 5 个）

# 块头：#PT 1/25 sample=1 x=5.000 y=5.000 z=1.9110 trigger_tick=2887167669
_PT_RE = re.compile(
    rb"^#PT\s+(\d+)\s*/\s*(\d+)\s+sample=(\d+)\s+"
    rb"x=([-\d.eE+]+)\s+y=([-\d.eE+]+)\s+z=([-\d.eE+]+)\s+"
    rb"trigger_tick=(\d+)",
    re.MULTILINE,
)
_HEADER_RE = re.compile(rb"^#\s*PRTOUCH_GRID_LOG\s*(.*)$", re.MULTILINE)
_PT_MARK = b"#PT"        # 建索引时先用 bytes.find 定位，再就地正则解析

# 新采集固件（李工）probe 块头：
#   === probe at X=5.000, Y=145.000 ===
#   === probe at X=5.000, Y=145.000 run=1/1 ===
_PROBE_RE = re.compile(
    rb"^[ \t]*=+[ \t]*probe[ \t]+at[ \t]*X=([-\d.]+)[ \t]*,[ \t]*Y=([-\d.]+)"
    rb".*?=+[ \t]*\r?$",
    re.MULTILINE,
)
_PROBE_MARK = b"probe at"                 # 建索引用 bytes.find 定位
_PROBE_RUN_RE = re.compile(rb"run=(\d+)\s*/\s*(\d+)")
# 块内 "键: 值" 行
_KV_RE = re.compile(r"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*:[ \t]*(.*?)[ \t]*\r?$",
                    re.MULTILINE)

# 老格式（格式 A）：
#   === POINT #1 X=40.000 Y=5.000 ===
#   --- #1 pres_bst_indx=60 ... trigger_z=3.2810 ... bst_pose=3.2660 ---
#   PRES_TIME_CH0_SRC=-0.0189,...,0.0000      # 64 个时间
#   PRES_DATA_CH0_SRC=2916,4489,...           # 64 个 IMU az 值
# 分组头 / 记录头（建索引时改用 bytes.find 扫，见 _REC_MARK / _POINT_MARK）
_POINT_HEAD_RE = re.compile(
    rb"^[ \t]*=+[ \t]*POINT[ \t]*#\d+[ \t]*X=[-\d.]+[ \t]*Y=[-\d.]+", re.MULTILINE)
_REC_HEAD_RE = re.compile(rb"(?m)^[ \t]*---[ \t]*([^\r\n]*?)[ \t]*---[ \t]*\r?$")
_TIME_RE = re.compile(rb"^[ \t]*PRES_TIME_CH0_SRC=([^\r\n]*)", re.MULTILINE)
_DATA_RE = re.compile(rb"^[ \t]*PRES_DATA_CH0_SRC=([^\r\n]*)", re.MULTILINE)
# 记录头里的 key=value（trigger_z=3.2810 这类）
_KV_PAIR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([-\d.eE+]+)")

# 同一点反复探测时探针会漂零点几毫米（实测同一格出现过 75.000 / 75.488 /
# 75.500 / 75.513 / 76.000），热床点位间距 35mm，用 1mm 容差归并既能把
# 漂移收回原位，也不会把相邻点误并成一个。
_XY_SNAP = 1.0


def _cluster_coords(vals, tol=_XY_SNAP):
    """把间距 ≤tol 的一串坐标归并，返回 {原值: 代表值}。

    代表值取簇内出现次数最多的那个（并列取小），所以文件里真正的主网格
    值优先，漂移出来的小数被吸收掉。
    """
    cnt = {}
    for v in vals:
        try:
            k = round(float(v), 3)
        except (TypeError, ValueError):
            continue
        cnt[k] = cnt.get(k, 0) + 1
    uniq = sorted(cnt)
    if not uniq:
        return {}
    groups, cur = [], [uniq[0]]
    for v in uniq[1:]:
        if v - cur[-1] <= tol:
            cur.append(v)
        else:
            groups.append(cur)
            cur = [v]
    groups.append(cur)
    out = {}
    for g in groups:
        rep = max(g, key=lambda v: (cnt[v], -v))
        for v in g:
            out[v] = rep
    return out

# ---------------- 快速索引用的标记 ----------------
# 老格式（POINT 分组）建索引用 bytes.find 直接扫标记，比 "^...$" 多行正则
# 快一个数量级（50MB 文件：0.7s -> 0.06s）。
_REC_MARK = b"---"
_POINT_MARK = b"POINT #"
_POINT_LINE_RE = re.compile(
    rb"[ \t]*=+[ \t]*POINT[ \t]*#(\d+)[ \t]*X=([-\d.]+)[ \t]*Y=([-\d.]+)")

# probe 块里 IMU 通道的键名。老固件用长名（accel_x / gyro_z），
# 新固件（如 pres_buf.log）只导短名（ay / az），两种都要认。
_PROBE_CHAN_ALIASES = {
    "ax": ("accel_x", "ax"),
    "ay": ("accel_y", "ay"),
    "az": ("accel_z", "az"),
    "gx": ("gyro_x", "gx"),
    "gy": ("gyro_y", "gy"),
    "gz": ("gyro_z", "gz"),
}
# 快速扫描用：只要出现 `键: [数字` 就算这个通道有数据
_PROBE_CHAN_SCAN = re.compile(
    rb"(?<![A-Za-z0-9_])"
    rb"(accel_x|accel_y|accel_z|gyro_x|gyro_y|gyro_z|ax|ay|az|gx|gy|gz)"
    rb"[ \t]*:[ \t]*\[[ \t]*-?[\d]")
_PROBE_STRAIN_SCAN = re.compile(rb"cs1237[ \t]*:[ \t]*\[[ \t]*-?[\d]")
# probe 文件只扫前 4MB 找通道：同一份文件的通道集合基本一致，
# 扫太多纯浪费启动时间（32MB 时要多花 0.2s+）
_CHAN_SCAN_LIMIT = 4 << 20

# ---------------- 网床（bed_mesh 25 点） ----------------
# 每次调平结束，固件往日志末尾追加一段网床结果（prtouch_v3_wrapper
# _append_mesh_fit_log）：
#     time=2026-11-08 14:34:22
#     z_offset=0.000000
#     mesh_fit_points=(5.000,5.000) (145.000,5.000)
#     X,Y,SOURCE,MESH_Z,FIT_Z,ERROR
#     5.000,5.000,fit,0.240823,0.240823,
#     40.000,5.000,probe,0.217000,0.230286,-0.013286
#     ...
# SOURCE：probe = 真测的；fit = 该点没测、由二次曲面补的（缺角网床补点）；
#        idw = 反距离插值补的。ERROR 只有 probe 行填（= MESH_Z - FIT_Z）。
_MESH_MARK = b"mesh_fit_points="
_MESH_BLOCK_MAX = 32768        # 一段网床文本不会超过这么大，找不到段尾就按此截
_MESH_PT_RE = re.compile(r"\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)")


def _parse_mesh_block(text):
    """解析一段网床文本（从 mesh_fit_points= 那行开始）。

    返回 {"time", "z_offset", "fit_points", "rows"}；
    rows 每行 {"x","y","src","mesh","fit","err"}，err 可能为 None。
    """
    out = {"time": "", "z_offset": 0.0, "fit_points": [], "rows": []}
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        s = ln.strip()
        if s.startswith("mesh_fit_points="):
            out["fit_points"] = [
                (float(m.group(1)), float(m.group(2)))
                for m in _MESH_PT_RE.finditer(s)]
        elif s.startswith("X,Y,"):
            for row in lines[i + 1:]:
                row = row.strip()
                if not row:
                    break
                parts = [t.strip() for t in row.split(",")]
                if len(parts) < 5:
                    break
                try:
                    x, y = float(parts[0]), float(parts[1])
                    mz, fz = float(parts[3]), float(parts[4])
                except ValueError:
                    break
                err = None
                if len(parts) > 5 and parts[5]:
                    try:
                        err = float(parts[5])
                    except ValueError:
                        err = None
                out["rows"].append({"x": x, "y": y, "src": parts[2].lower(),
                                    "mesh": mz, "fit": fz, "err": err})
            break
    # time / z_offset 在 mesh_fit_points 之前，补扫一遍块头那几行
    for ln in lines[:12]:
        s = ln.strip()
        if s.startswith("time=") and not out["time"]:
            out["time"] = s[5:].strip()
        elif s.startswith("z_offset="):
            try:
                out["z_offset"] = float(s[9:].strip())
            except ValueError:
                pass
        elif s.startswith("X,Y,"):
            break
    return out


def mesh_terms(order=2, cross=True):
    """多项式阶数 → 单项式 [(i, j), ...]（u^i · v^j，i+j ≤ order）。

    顺序与固件 `fit_quadratic_surface` 的设计矩阵一致：
        1, u, v, u², uv, v²     ← 2 阶 6 项
    `cross=False` 去掉 u·v / u²·v 这类交叉项（2 阶只剩 5 项）。
    """
    order = max(1, min(4, int(order)))
    out = []
    for s in range(order + 1):
        for i in range(s, -1, -1):
            j = s - i
            if not cross and i > 0 and j > 0:
                continue
            out.append((i, j))
    return out


def _mono(i, j):
    """(i, j) → 可读单项式，如 (1,1) → u·v、(2,0) → u²。"""
    sup = {2: "²", 3: "³", 4: "⁴"}
    a = "" if i == 0 else "u" + (sup.get(i, "^%d" % i) if i > 1 else "")
    b = "" if j == 0 else "v" + (sup.get(j, "^%d" % j) if j > 1 else "")
    return "·".join(t for t in (a, b) if t)


def mesh_formula_text(terms):
    """项列表 → 公式串，例如 z = a + b·u + c·v + d·u² + e·u·v + f·v²。"""
    names = "abcdefghijklmnopqrst"
    parts = []
    for k, (i, j) in enumerate(terms):
        nm = names[k] if k < len(names) else "c%d" % k
        m = _mono(i, j)
        parts.append(nm + ("·" + m if m else ""))
    return "z = " + " + ".join(parts)


def mesh_fit(rows, order=2, cross=True, measured_only=True):
    """用多项式曲面拟合网床点，返回每点拟合值与误差统计。

    和固件一样在**归一化坐标**下拟合：u=(x-cx)/sx、v=(y-cy)/sy，
    cx/cy 取参与拟合点的均值，sx/sy 取最大绝对偏差。不归一化的话
    x、y 都在 150 附近，1 / x / x² 三列量级差 4 个数量级，lstsq 会病态。

    measured_only=True 只用 SOURCE=probe 的点拟合（固件就是这么补点的）；
    剩下的点由拟合面预测，这才是「补点」场景的真实还原。
    """
    pts = [r for r in rows if np.isfinite(r.get("mesh", np.nan))]
    if len(pts) < 3:
        raise ValueError("网床点太少（只有 %d 个），没法拟合" % len(pts))
    xs = np.array([r["x"] for r in pts], float)
    ys = np.array([r["y"] for r in pts], float)
    zs = np.array([r["mesh"] for r in pts], float)

    use = [r for r in pts if r["src"] == "probe"] if measured_only else pts
    terms = mesh_terms(order, cross)
    fallback = False
    if len(use) < len(terms):
        if measured_only and len(pts) >= len(terms):
            use = pts                      # 实测点不够 → 退回全部点
            fallback = True
        else:
            raise ValueError("参与拟合的点只有 %d 个，少于 %d 项，请把阶数调低"
                             % (len(use), len(terms)))

    cx, cy = float(xs.mean()), float(ys.mean())
    sx = float(np.max(np.abs(xs - cx))) or 1.0
    sy = float(np.max(np.abs(ys - cy))) or 1.0

    def design(px, py):
        u = (np.atleast_1d(np.asarray(px, float)) - cx) / sx
        v = (np.atleast_1d(np.asarray(py, float)) - cy) / sy
        return np.column_stack([(u ** i) * (v ** j) for i, j in terms])

    ux = np.array([r["x"] for r in use], float)
    uy = np.array([r["y"] for r in use], float)
    uz = np.array([r["mesh"] for r in use], float)
    coef, _res, rank, _sv = np.linalg.lstsq(design(ux, uy), uz, rcond=None)
    if rank < len(terms):
        raise ValueError("拟合矩阵秩亏（rank %d / %d 项），点可能在一条线上"
                         % (rank, len(terms)))

    allx = np.array([r["x"] for r in rows], float)
    ally = np.array([r["y"] for r in rows], float)
    pred = [float(v) for v in (design(allx, ally) @ coef)]
    res = uz - (design(ux, uy) @ coef)
    return {
        "pred": pred,                       # 与 rows 同序
        "coef": coef, "terms": terms,
        "rms": float(np.sqrt(np.mean(res ** 2))),
        "max_err": float(np.max(np.abs(res))),
        "used": len(use), "fallback": fallback,
        "cx": cx, "cy": cy, "sx": sx, "sy": sy,
    }


# 查看模式：(键, 显示名)
VIEW_ITEMS = ([("all", "六轴全览"), ("strain", "应变片")]
              + [(c, IMU_TITLES[c]) for c in IMU_CHANNELS])
VIEW_LABEL = {k: v for k, v in VIEW_ITEMS}
VIEW_LABEL_OF = {v: k for k, v in VIEW_ITEMS}


def _movmean(a, w=5):
    """移动平均（窗口 w）：只算窗口**完全落在数据内**的位置，不补假想点。

    输出长度 = N - w + 1，每个点都是 w 个真实采样点的算术平均：

        out[j] = (a[j] + a[j+1] + ... + a[j+w-1]) / w      j = 0 .. N-w

    所以 ``movmean(x, 2)`` 只算到倒数第二个起点（最后一个窗口覆盖末两点），
    ``movmean(x, 5)`` 少 4 个点。末端不再用 0 填充，因此撞击峰不会被
    「假想点」稀释、峰位也不会被往里挤。

    代价是长度比输入短 w-1 点；调用方（计算页绘图、能量包络的时间轴）
    都按实际长度处理，不做补点。
    """
    arr = np.asarray(a, dtype=float)
    if arr.size == 0:
        return arr
    w = max(1, int(w))
    if w <= 1:
        return arr
    if w > arr.size:
        w = arr.size
    return np.convolve(arr, np.ones(w) / w, mode="valid")


def base_sub(x, win=32):
    """把「win 点滑动均值」当基线，逐点减掉 —— 去掉直流 / 慢漂移，撞击尖峰留着。

    窗口取「**以这个点结尾**的 win 个点」（和 MATLAB 的 movmean 末端对齐方式一致）：

        base[i] = mean(x[i-win+1 .. i])
        y[i]    = x[i] - base[i]

    为什么不用居中窗口（前后各半个窗口）：这批数据的撞击就在**块尾最后几个点**，
    居中取窗会把最后 win/2 个点挖空 —— 正好挖掉要看的撞击峰。取尾窗只空开头
    win-1 点（那段本来就是静置段），尾部一点不丢。

    代价是基线比瞬时值滞后半个窗口（32 点窗、fs 700 Hz 时约 23 ms），
    所以撞击边沿之后的基线会跟着抬起来，残余曲线在峰后有一点下冲 —— 这不影响
    「撞击峰 / 噪声」这两个指标（它们看的是差分后的最大值）。

    开头凑不满窗口的 win-1 个点**不补值**，直接留 NaN：补 0 会在开头造出
    一段假的大负值，补边界值又会把直流留在那儿。长度不变，点序号严格对齐。

    win 就是窗口点数（默认 32，可改）：小于 2 按 2 算，大于数据长度按整段算。
    NaN 点（probe 文件缺轴时整列 NaN）不参与求均值，也不会污染邻近点。
    """
    arr = np.asarray(x, dtype=float)
    n = int(arr.size)
    if n < 2:
        return arr.copy()
    try:
        w = int(round(float(win)))
    except (TypeError, ValueError):
        w = 32
    w = max(2, min(w, n))
    fin = np.isfinite(arr)
    if not fin.any():
        return arr.copy()
    y = np.full(n, np.nan)
    if n < w:
        return y
    v = np.where(fin, arr, 0.0)
    cs = np.concatenate(([0.0], np.cumsum(v)))
    cn = np.concatenate(([0.0], np.cumsum(fin.astype(float))))
    # s[k] = 窗口 [k, k+w) 的和 → 记到窗口末尾那个点 k+w-1 上
    s = cs[w:] - cs[:-w]
    m = cn[w:] - cn[:-w]
    with np.errstate(invalid="ignore", divide="ignore"):
        base = np.divide(s, m, out=np.full(s.size, np.nan), where=m > 0)
    y[w - 1:] = arr[w - 1:] - base
    return y


def _fill_holes(a):
    """把 NaN 洞按邻近有效值线性填上（**只给整段滤波过一手用**，不写回结果）。

    陷波是整段滤波（filtfilt / FFT）：只要有一个 NaN，输出就整条变 NaN。
    均值基线开头留空正好会踩到这个坑，所以滤波前先填洞、滤完再还原空位。
    """
    arr = np.asarray(a, dtype=float)
    fin = np.isfinite(arr)
    if fin.all() or not fin.any():
        return arr
    idx = np.arange(arr.size)
    return np.interp(idx, idx[fin], arr[fin])


def _rms(a):
    """均方根。"""
    arr = np.asarray(a, dtype=float)
    return float(np.sqrt(np.mean(arr ** 2))) if arr.size else float("nan")


def _ac_rms(a):
    """去直流后的 RMS（= 标准差）：衡量交流/噪声能量。

    IMU 的 az 常年停在 -2000 附近，直接用 RMS 会被直流偏置吃掉，
    滤波前后几乎看不出变化；去直流后才能反映"噪声到底降了多少"。
    """
    arr = np.asarray(a, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return float("nan")
    return float(np.sqrt(np.mean((arr - arr.mean()) ** 2)))


def _normalize(a):
    """按最大绝对值归一化到 [-1, 1]。"""
    arr = np.asarray(a, dtype=float)
    m = np.max(np.abs(arr)) if arr.size else 0.0
    return arr / m if m else arr


# 表达式求值允许的函数（白名单，禁掉 __builtins__）
_SAFE_FUNCS = {
    "abs": np.abs, "sqrt": np.sqrt, "square": np.square, "power": np.power,
    "sin": np.sin, "cos": np.cos, "tan": np.tan,
    "arcsin": np.arcsin, "arccos": np.arccos, "arctan": np.arctan,
    "exp": np.exp, "log": np.log, "log10": np.log10,
    "mean": np.mean, "std": np.std, "var": np.var, "median": np.median,
    "max": np.max, "min": np.min, "ptp": np.ptp,
    "sum": np.sum, "clip": np.clip, "where": np.where,
    "floor": np.floor, "ceil": np.ceil, "round": np.round,
    "deg2rad": np.deg2rad, "rad2deg": np.rad2deg,
    "diff": np.diff, "cumsum": np.cumsum, "gradient": np.gradient,
    "movmean": _movmean, "rms": _rms, "normalize": _normalize,
    "baseline": base_sub,
    "pi": np.pi, "e": np.e,
}
# wdenoise 定义在 2.5b 节（小波），定义完再挂进白名单：
# 这里不能直接写进上面的字面量，否则模块加载时会 NameError

# 计算页变量的悬停说明（按钮按文件实际通道动态生成，见 calc_vars）
QUICK_VARS = [
    ("ax", "加速度 ax —— 三轴加速度的 X 分量（原始整数值）"),
    ("ay", "加速度 ay —— 三轴加速度的 Y 分量"),
    ("az", "加速度 az —— 三轴加速度的 Z 分量；"
           "本文件只有这一路数据时它就是那条单通道值"),
    ("gx", "角速度 gx —— 三轴陀螺仪的 X 分量"),
    ("gy", "角速度 gy —— 三轴陀螺仪的 Y 分量"),
    ("gz", "角速度 gz —— 三轴陀螺仪的 Z 分量"),
    ("raw", "应变片 raw —— 单通道应变片的原始整数值"),
]
VAR_DESC = dict(QUICK_VARS)

# 采集记录（POINT）记录头里的触发参数：键名, 中文名, 说明
POINT_PARAMS = [
    ("pres_bst_indx", "压力判定点", "压力突增判据的触发点序号"),
    ("std_indx", "标准判定点", "标准判据的触发点序号"),
    ("rot_indx", "旋转判定点", "旋转判据的触发点序号"),
    ("step_bst_indx", "步进判定点", "步进判据的触发点序号"),
    ("trigger_z", "触发高度 Z", "判定已触到时的 Z 高度（mm）"),
    ("halt_z", "停机高度 Z", "触发后停机的 Z 高度（mm）"),
    ("tri_pose", "触发位置", "触发时刻的位置读数（mm）"),
    ("bst_pose", "峰值位置", "压力峰值时刻的位置读数（mm）"),
    ("bst_zoft", "峰值偏移", "峰值相对触发的偏移（触发−峰值，mm）"),
]

# 快速运算按钮：(按钮文字, 表达式模板, 悬停说明)。
# {x} 会被替换为选中的内容 / 光标所在行；可连点叠加。
QUICK_OPS = [
    ("差分", "diff({x})",
     "一阶差分：后一点减前一点，用来看变化率 / 突变位置。\n"
     "结果比原数据少 1 个点。"),
    ("平方", "square({x})",
     "逐点平方：放大大幅值、压低小幅值，常用于能量 / 幅值对比。\n"
     "注意数值会被显著放大。"),
    ("绝对值", "abs({x})",
     "取绝对值：负值翻正，只看幅值大小，不看方向。"),
    ("平方根", "sqrt(abs({x}))",
     "先取绝对值再开方：压缩大值、保留小值细节。"),
    ("取负", "(-({x}))",
     "整体取负：波形上下翻转，便于与另一路信号对照。"),
    ("归一化", "normalize({x})",
     "除以最大绝对值，缩放到 [-1, 1]：消除量纲，便于多路叠加比较。"),
    ("滑动均5", "movmean({x}, 5)",
     "5 点滑动平均：平滑曲线、抑制高频噪声。\n"
     "只算窗口完整落在数据内的位置，结果比原数据少 4 个点（不补边）。\n"
     "窗口大小可自行改成 3 / 10 等。"),
    ("均值基线", "baseline({x}, 32)",
     "32 点滑动均值当基线，逐点减掉：去掉直流 / 慢漂移，撞击尖峰留着。\n"
     "窗口取「以这个点结尾的 32 个点」，所以**尾部撞击一点不丢**\n"
     "（居中取窗会把最后 16 点挖空，这批数据的撞击正好在那儿）。\n"
     "开头凑不满 32 点的位置留空不补值，图上从第 32 点开始画。\n"
     "\n"
     "写法 baseline(x, 32)：第二个数就是窗口点数，可改成 16 / 64 / 8。\n"
     "窗口越小越贴局部、去漂移越狠、峰保得越全；越大越接近「只去直流」。\n"
     "和「滑动均5」的区别：那个是平滑（输出变短），这个是减基线（长度不变）。"),
    ("累加", "cumsum({x})",
     "逐点累加（离散积分）：反映累积量 / 位移趋势。"),
    ("梯度", "gradient({x})",
     "中心差分梯度：长度不变，比「差分」更平滑，更适合求导。"),
    ("取均值", "mean({x})",
     "整段求平均：结果是一个常数，图上显示为一条水平线。"),
    ("均方根", "rms({x})",
     "均方根 sqrt(mean(x²))：衡量振动能量大小，结果是常数。"),
    ("峰峰值", "ptp({x})",
     "最大值 − 最小值：衡量波动范围，结果是常数。"),
    ("取对数", "log(abs({x}) + 1)",
     "对数压缩动态范围：适合幅值跨度很大的信号。\n"
     "加 1 是为了避免取到 0 的对数。"),
    ("平滑差分", "diff(movmean({x}, 5))",
     "先 5 点平滑再差分：抑制噪声后再看变化率，比裸差分更干净。"),
    # ---- 能量包络（统计页/热点图用的就是这一条，两边同一公式）----
    ("能量包络", "movmean(square(diff(notch({x}, 250, 6))), 2)",
     "统计页与热点图用的公式：陷波 250 Hz（Q=6）→ 一阶差分 → 平方 → "
     "2 点滑动平均。\n"
     "噪声 = 前 95% 段最大值，撞击峰 = 后 5% 段最大值，SNR = 两者相除。\n"
     "搭好这条之后按「绘图」，统计页会自动照它算——\n"
     "统计页那边不再单独填陷波 Hz / Q / 平滑点，改了这里就是改了统计口径。"),
    # ---- 滤波（截止频率照频谱页主峰填，详见「轴噪声滤波」栏）----
    ("低通", "lowpass({x}, 120)",
     "四阶巴特沃斯低通，只保留 120 Hz 以下：压高频噪声。\n"
     "截止频率可自己改，也能照频谱页的主峰填。"),
    ("高通", "highpass({x}, 5)",
     "高通：滤掉 5 Hz 以下的缓慢漂移，只看振动部分。"),
    ("陷波", "notch({x}, 125, 30)",
     "陷波器：挖掉 125 Hz 附近（Q=30，约 4 Hz 宽）的成分，\n"
     "专治频谱图上的单频尖峰，其他频率基本不动。\n"
     "\n"
     "默认是零相位（filtfilt，峰位不动），只能离线算。\n"
     "要在设备上实时跑就写 notch(x, 250, 6, 1) —— 最后一个 1 = 单遍因果。\n"
     "Q 别取太大：Q=30 的振铃要 38 ms 才衰完，Q=6 只要 7.6 ms。"),
    # ---- 实时链路模拟（见 _iir 的 causal 参数）----
    ("单遍低通", "lowpass({x}, 74, 4, 1)",
     "和「低通」同一条曲线，但**只滤一遍、顺着时间跑**（lfilter）。\n"
     "设备上要实时出数就只能这么算 —— filtfilt 要「未来」的点，实时拿不到。\n"
     "\n"
     "拿它和上面的「低通」并排画，就是「设备看到的」和「事后能算到的」的差距：\n"
     "74 Hz / 4 阶，峰晚 6.3 ms，100 Hz 处只掉 10.9 dB（零相位版掉 21.8 dB，\n"
     "正好差一倍）。想要一样的压制力，单遍得把阶数加或把 fc 降低。\n"
     "\n"
     "写法 lowpass(x, fc, 阶数, 1)，最后那个 1 就是「单遍」。\n"
     "高通 / 带通 / 带阻 / 陷波 都认这个参数，位置都在最后一个。"),
    # ---- 单频对消（移植自 denoise.py，见 2.6b 节）----
    ("对消", "cancel({x}, 125)",
     "单频对消：只用这段开头 75% 的静置数据拟合出一根 125 Hz 正弦，\n"
     "再从整段里减掉它 —— 不挖频带，邻近频率一点不动。\n"
     "\n"
     "和「陷波」的区别：陷波在频域挖坑，坑里的撞击成分一起没了；\n"
     "对消只减这一根，撞击里的同频成分能保住。\n"
     "\n"
     "写法 cancel(x, 频率, 基线点数)：第三个参数可省（省了用前 75%），\n"
     "填 0.5 = 用前 50%，填 500 = 用前 500 个点。\n"
     "前提：每段开头那段必须是没撞击的静置段。"),
    ("一键去干扰", "denoise({x})",
     "依次对消 62.5 / 125 / 250 Hz 三根干扰，等于 cancel 串三层。\n"
     "频率填的是标称值，真实频率每段自己在 ±2 Hz 内估。\n"
     "要换一组就写 denoise(x, 60, 120, 240)。\n"
     "和「陷波」比：不挖频带，撞击波形保得更完整；\n"
     "但要求每段开头是静置段，否则幅度相位会估歪。"),
    ("对消包络", "movmean(square(diff(cancel({x}, 125))), 2)",
     "统计页/热点图用的公式，但把「陷波」换成「对消」：\n"
     "对消 125 Hz → 一阶差分 → 平方 → 2 点滑动平均。\n"
     "噪声 = 前 95% 段最大值，撞击峰 = 后 5% 段最大值，SNR = 两者相除。\n"
     "搭好这条按「绘图」，统计页会自动照它算。\n"
     "和「能量包络」的区别只在那一步去干扰：陷波挖坑 vs 对消减一根。"),
    # ---- 自适应：不用报频率（见 2.6b 节 auto_lines / auto_cancel）----
    ("自动对消", "autocancel({x})",
     "不用填频率：只看这段开头 75% 的静置数据，在频谱里找「明显高于谱底」\n"
     "的窄线（峰/谱底 ≥ 10 才算一根），最多减 10 根，按强弱依次减掉。\n"
     "\n"
     "换一批数据、干扰频率变了、或者根本不知道干扰在哪，用它最省事。\n"
     "没有干扰的块它一根都不减（不会把撞击当成干扰削掉）。\n"
     "根数上限只是保险：判据过关的线通常只有 3~5 根，到不了 10。\n"
     "\n"
     "写法 autocancel(x, 根数, 忽略多少 Hz 以下)：\n"
     "    autocancel(ay, 6)     最多 6 根\n"
     "    autocancel(ay, 3, 40) 最多 3 根，40 Hz 以下不管（漂移在那）"),
    # ---- 小波（详见计算页「小波」栏）----
    ("小波降噪", "wdenoise({x}, 3)",
     "三层 db4 小波降噪：按系数大小削噪声，长度不变。\n"
     "和低通的区别：它不按频率一刀切，撞击这种又尖又大的边沿能保住，\n"
     "全频带的小幅毛刺被削平，所以常常比低通更干净也不糊。\n"
     "写法 wdenoise(x, 层数, \"db4\", \"soft\"/\"hard\")，层数 1~6。"),
]


def eval_expr(expr, env):
    """在受限命名空间中求值表达式，返回标量或 ndarray。"""
    g = {"__builtins__": {}}
    g.update(_SAFE_FUNCS)
    g.update(env)
    return eval(expr, g, g)          # noqa: S307 - 已用白名单限制


def _stat_text(arr):
    """把结果数组整理成一行可读统计（全 NaN / 含 NaN 都能安全处理）。"""
    if arr.size == 1:
        return f"常数 {float(arr[0]):.6g}"
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        return f"长度 {arr.size}，结果全为 NaN/Inf"
    head = f"长度 {arr.size}，min={finite.min():.4g} max={finite.max():.4g} " \
           f"均值={finite.mean():.4g} 峰峰值={finite.max() - finite.min():.4g}"
    if finite.size != arr.size:
        head += f"（含 {arr.size - finite.size} 个 NaN/Inf，已忽略）"
    return head


# ============================================================
# 2.5 轴噪声滤波（计算页「轴噪声滤波」栏 + 表达式里的滤波函数）
# ============================================================

FILTER_KINDS = ["低通", "高通", "带通", "带阻", "陷波"]
_FILTER_NAMES = ("lowpass", "highpass", "bandpass", "bandstop", "notch")

# scipy 的 butter/filtfilt 时域特性最好；没装 scipy 就退回 FFT 频域滤波，
# 结果可用（只是过渡带稍宽）。惰性导入：不滤波就不加载，也不拖慢启动
# （和 matplotlib 一个思路）。
_SCIPY_SIGNAL = None
_SCIPY_TRIED = False
_SIGNAL_LOCK = threading.Lock()     # 见 _signal()：导入要在锁里做完再置 TRIED


def _signal():
    """惰性导入 scipy.signal；拿不到返回 None（改走 FFT 滤波）。

    **必须加锁，而且 `_SCIPY_TRIED` 要等导入真做完才置位**：
    统计页在后台线程里算指标，界面线程同时在画计算页，两边会同时调这里。
    原来先把 `_SCIPY_TRIED = True` 再 import，后台线程会看到「已试过」但
    `_SCIPY_SIGNAL` 还是 None，于是退回 FFT 滤波 —— 同一个公式、同一块数据，
    自动算和重算出来的噪声差 20%（10-31 实测 SNR 中位 131.5 / 146.1）。
    """
    global _SCIPY_SIGNAL, _SCIPY_TRIED
    if _SCIPY_TRIED:
        return _SCIPY_SIGNAL
    with _SIGNAL_LOCK:
        if not _SCIPY_TRIED:
            try:
                from scipy import signal as _sg
                _SCIPY_SIGNAL = _sg
            except Exception:                   # 没装 / 装坏了都不算致命
                _SCIPY_SIGNAL = None
            _SCIPY_TRIED = True                 # 导入彻底结束（成功或失败）才置位
    return _SCIPY_SIGNAL


def _num(v):
    """把频率/阶数格式化成紧凑字符串，避免表达式里出现 120.00000000001。"""
    return f"{float(v):.6g}"


def _soft_band(f, lo, hi, tw):
    """频率增益：lo~hi 之间为 1，两侧各 tw 宽度内余弦过渡，之外为 0。"""
    g = np.clip((f - (lo - tw)) / tw, 0.0, 1.0)
    return np.minimum(g, np.clip(((hi + tw) - f) / tw, 0.0, 1.0))


def _fft_filter(x, fs, lo, hi, stop=False):
    """FFT 频域滤波（零相移）。

    stop=True 表示**抑制** lo~hi 这一段（带阻 / 陷波），否则只保留这一段。
    过渡带用余弦斜坡而不是砖墙，抑制Gibbs振铃。
    """
    x = np.asarray(x, dtype=float)
    n = x.size
    if n < 16 or fs <= 0:
        return x.copy()
    f = np.fft.rfftfreq(n, d=1.0 / fs)
    tw = max(2.0 * fs / n, 0.25)              # 过渡带至少 2 个频率分辨率
    g = _soft_band(f, lo, hi, tw)
    if stop:
        g = 1.0 - g
    return np.fft.irfft(np.fft.rfft(x) * g, n=n)


def _iir(x, b, a, fallback, causal=False):
    """IIR 滤波，两种跑法。

    causal=False（默认，离线）：``filtfilt`` 正反各滤一遍 → **零相位**，
        峰位一点不动。代价是它要**整段数据**（末端还得靠未来点算初值），
        实时链路里物理上做不到。
    causal=True（单遍，实时）：``lfilter`` 顺着跑一遍 → 一个点进来出一个点，
        **可以逐采样实时跑**。代价是带群延迟、相位有移动，波形和离线不一样。

    单遍这条路**必须先把滤波器状态预置成「第一个采样点的稳态」**（``lfilter_zi``），
    否则状态从 0 起步，信号本身却在 -2050，头几十毫秒是一段纯假的衰减振荡 ——
    11_3 的应变数据上，这段假振荡比真撞击还大，直接把噪声项顶高 1.6 倍
    （实测 81.4k → 133.3k）。固件里对应的做法就是：**先拿第一个 ADC 读数把
    递推寄存器灌满，再开始输出**（或者上电后丢掉前 ~10 个时间常数的点）。

    数据太短或滤波器不稳时退回 fallback()（FFT 频域，只有零相位一种）。
    """
    x = np.asarray(x, dtype=float)
    sg = _signal()
    if sg is not None:
        try:
            if causal:
                zi = None
                if x.size and np.isfinite(x[0]):
                    try:
                        zi = sg.lfilter_zi(b, a) * x[0]
                    except Exception:            # noqa: BLE001 - 老 scipy 没有
                        zi = None
                return sg.lfilter(b, a, x, zi=zi)[0] if zi is not None \
                    else sg.lfilter(b, a, x)
            return sg.filtfilt(b, a, x)
        except Exception:                       # noqa: BLE001
            if causal:
                raise
    if causal:
        raise ValueError("单遍因果滤波（第 4 个参数填 1）需要 scipy；"
                         "当前环境没有 scipy，只能用零相位版本")
    return fallback()


def _make_filters(fs):
    """按采样率造一组滤波函数，注入计算页表达式环境。

    计算页的表达式里可以直接写::

        lowpass(ax, 120)            四阶巴特沃斯低通，截至 120 Hz
        highpass(az, 5, 2)          高通，截至 5 Hz，2 阶
        bandpass(gx, 100, 130)      只留 100~130 Hz
        bandstop(ax, 118, 132)      抑制 118~132 Hz
        notch(ax, 125, 30)          陷波：125 Hz、Q=30（-3dB 带宽约 4 Hz）

    默认都是**零相位**（filtfilt，正反各一遍，峰位不动），要整段数据才算得出来。
    最后一个参数填 1 = **单遍因果**（lfilter，顺着跑一遍）::

        lowpass(ay, 74, 4, 1)       单遍四阶低通，能逐采样实时跑
        notch(ay, 250, 30, 1)       单遍陷波，同上

    单遍的代价是群延迟 + 相位移动，波形和零相位版不一样；它存在的意义是
    「离线模拟实时链路」—— 看设备上会输出成什么样、峰晚多少毫秒。

    fs 未知时返回的函数会抛错，提示回「轴噪声滤波」栏手工填采样率。
    """
    try:
        fs = float(fs)
    except (TypeError, ValueError):
        fs = 0.0
    if not np.isfinite(fs) or fs <= 0:
        def _no_fs(*_a, **_k):
            raise ValueError("采样率未知：请在「轴噪声滤波」栏的 fs 里手工填一个，"
                             "或换一个有正常时间列的数据块")
        return {n: _no_fs for n in _FILTER_NAMES}

    nyq = fs / 2.0

    def _chk(*freqs):
        for v in freqs:
            if v <= 0 or v >= nyq:
                raise ValueError(
                    f"频率 {_num(v)} Hz 超出范围：要 > 0 且 < 奈奎斯特频率 "
                    f"{nyq:.2f} Hz")

    def lowpass(x, fc, order=4, causal=0):
        _chk(fc)
        sg = _signal()
        if sg is not None:
            b, a = sg.butter(int(order), fc / nyq, btype="low")
            return _iir(x, b, a, lambda: _fft_filter(x, fs, 0.0, fc),
                        causal=bool(causal))
        return _fft_filter(x, fs, 0.0, fc)

    def highpass(x, fc, order=4, causal=0):
        _chk(fc)
        sg = _signal()
        if sg is not None:
            b, a = sg.butter(int(order), fc / nyq, btype="high")
            return _iir(x, b, a, lambda: _fft_filter(x, fs, fc, nyq),
                        causal=bool(causal))
        return _fft_filter(x, fs, fc, nyq)

    def bandpass(x, f1, f2, order=4, causal=0):
        lo, hi = min(f1, f2), max(f1, f2)
        _chk(lo, hi)
        sg = _signal()
        if sg is not None:
            b, a = sg.butter(int(order), [lo / nyq, hi / nyq], btype="bandpass")
            return _iir(x, b, a, lambda: _fft_filter(x, fs, lo, hi),
                        causal=bool(causal))
        return _fft_filter(x, fs, lo, hi)

    def bandstop(x, f1, f2, order=4, causal=0):
        lo, hi = min(f1, f2), max(f1, f2)
        _chk(lo, hi)
        sg = _signal()
        if sg is not None:
            b, a = sg.butter(int(order), [lo / nyq, hi / nyq], btype="bandstop")
            return _iir(x, b, a, lambda: _fft_filter(x, fs, lo, hi, stop=True),
                        causal=bool(causal))
        return _fft_filter(x, fs, lo, hi, stop=True)

    def notch(x, f0, q=30.0, causal=0):
        _chk(f0)
        q = max(float(q), 0.5)
        bw = f0 / q                                  # -3 dB 带宽
        lo = max(f0 - bw / 2.0, 1e-9)
        hi = min(f0 + bw / 2.0, nyq * 0.999)
        sg = _signal()
        if sg is not None:
            try:
                b, a = sg.iirnotch(f0 / nyq, q)
                return _iir(x, b, a, lambda: _fft_filter(x, fs, lo, hi,
                                                        stop=True),
                            causal=bool(causal))
            except Exception:                        # noqa: BLE001
                pass
        return _fft_filter(x, fs, lo, hi, stop=True)

    return {"lowpass": lowpass, "highpass": highpass, "bandpass": bandpass,
            "bandstop": bandstop, "notch": notch}


def _make_cancels(fs, fit_win=None):
    """按采样率造一组**单频对消**函数，注入计算页表达式环境。

    表达式里可以直接写::

        cancel(ay, 125)            减掉 125 Hz 那根干扰（基线取前 75%）
        cancel(ay, 125, 500)       基线用前 500 个点
        cancel(ay, 125, 0.5)       基线用前 50%（0~1 之间按比例）
        denoise(ay)                依次对消 62.5 / 125 / 250 Hz
        denoise(ay, 60, 120, 240)  换一组频率
        autocancel(ay)             不用报频率：在基线区频谱里自动找最多 10 根线
        autocancel(ay, 5)          最多找 5 根
        autocancel(ay, 3, 40)      最多 3 根，且忽略 40 Hz 以下的

    和 notch 的区别：notch 在频域挖坑，坑里的撞击成分一起没了；cancel 只减
    这一根正弦，邻近频率不动。代价是它假设每段开头是「没撞击」的静置段。

    fit_win（V36）：``(start, end)`` —— **拟合段**。在这段里找线、拟合幅相，
    减的时候减整条数据（「用安静的尾巴估出干扰线，再减到全数据上」）。
    None = 老口径（每段开头 75%）。
    """
    try:
        fs = float(fs)
    except (TypeError, ValueError):
        fs = 0.0
    if not np.isfinite(fs) or fs <= 0:
        def _no_fs(*_a, **_k):
            raise ValueError("采样率未知：单频对消要按时间换算相位，"
                             "请在「轴噪声滤波」栏的 fs 里手工填一个")
        return {"cancel": _no_fs, "denoise": _no_fs, "autocancel": _no_fs}

    def _fit(x):
        """把拟合段换算成当前数组的下标（数组长度变了也不会越界）。"""
        if not fit_win:
            return None
        try:
            n = int(np.asarray(x).size)
        except Exception:           # noqa: BLE001
            return None
        s = max(0, min(int(fit_win[0]), n))
        e = max(s, min(int(fit_win[1]), n))
        if e - s < 8:
            return None
        return np.arange(s, e)

    def cancel(x, f0, guard=None):
        return cancel_line(x, f0, fs, guard, fit_idx=_fit(x))

    def denoise(x, *freqs):
        y = np.asarray(x, dtype=float)
        for f0 in (freqs or DENOISE_LINES):
            y = cancel_line(y, f0, fs, fit_idx=_fit(y))
        return y

    def autocancel(x, n_max=None, fmin=None):
        return auto_cancel(x, fs, n_max=n_max, fmin=fmin, fit_idx=_fit(x))

    return {"cancel": cancel, "denoise": denoise, "autocancel": autocancel}


def _band_edges(txt, nyq, kind, pad=3.0):
    """把频率框里的文字解析成 (lo, hi)。

    接受 "120" 或 "118,132" / "118 132" / "118-132"。
    低通/高通只要一个截止频率；带通/带阻/陷波只给一个数时按 ±pad 展开成频带
    （pad 一般取 3 个频率分辨率，随峰表一起变）。
    """
    s = str(txt or "").replace("，", ",").replace("~", "-").strip()
    if not s:
        raise ValueError("截止频率是空的")
    parts = [p for p in re.split(r"[,\s\-]+", s) if p]
    if not parts:
        raise ValueError("截止频率是空的")
    try:
        vals = [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"看不懂的频率 {s!r}，只认数字，例如 120 或 118,132")
    if len(vals) > 2:
        raise ValueError("最多只能填两个频率（频带的上下边）")
    for v in vals:
        if v <= 0:
            raise ValueError(f"频率 {_num(v)} Hz 必须大于 0")
        if v >= nyq:
            raise ValueError(f"频率 {_num(v)} Hz 超过奈奎斯特频率 {nyq:.2f} Hz")

    if kind in ("低通", "高通"):
        if len(vals) == 2:
            raise ValueError("低通/高通只需要一个截止频率")
        return (0.0, vals[0]) if kind == "低通" else (vals[0], nyq)

    if len(vals) == 2:
        lo, hi = min(vals), max(vals)
    else:
        f0 = vals[0]
        lo, hi = f0 - pad, f0 + pad
        if lo <= 0:                      # 别让负频率把频带中心拉偏
            lo, hi = 1e-9, min(2.0 * pad, nyq * 0.999)
        if hi >= nyq:
            hi = nyq * 0.999
            lo = max(hi - 2.0 * pad, 1e-9)
    if hi - lo < 1e-6:                   # 两个数填成一样了，稍微撑开一点
        hi = min(lo + 1.0, nyq * 0.999)
    return (lo, hi)


def _parse_bands(txt, nyq, kind, pad=3.0, maxn=8):
    """把频率框里的文字解析成**一组**频带 ``[(lo, hi), ...]``。

    多段频率用分号隔开，一次应用就能同时挖掉好几处：

        125                 一个数：低通/高通截止频率，或陷波中心
        118,132             一个频带（也可写 118-132）
        125;250             陷波：125 Hz 和 250 Hz 各挖一刀
        118,132;245,255     带阻：挖两段
        40;125;250          三个陷波， cascaded

    低通/高通只允许一组一个数（多个截止频率没有意义）。
    """
    s = str(txt or "").replace("，", ";").replace("；", ";").strip()
    if not s:
        raise ValueError("截止频率是空的")
    groups = [g for g in s.split(";") if g.strip()]
    if len(groups) > maxn:
        raise ValueError(f"最多 {maxn} 组频率（分号隔开），收到 {len(groups)} 组")
    if kind in ("低通", "高通") and len(groups) > 1:
        raise ValueError(f"{kind}只需要一组截止频率，不用分号")
    return [_band_edges(g, nyq, kind, pad) for g in groups]


def _filter_expr(kind, ch, lo, hi, order):
    """按滤波器类型生成计算页表达式文本，如 lowpass(ax, 120, 4)。"""
    order = int(order)
    if kind == "低通":
        return f"lowpass({ch}, {_num(hi)}, {order})"
    if kind == "高通":
        return f"highpass({ch}, {_num(lo)}, {order})"
    if kind == "带通":
        return f"bandpass({ch}, {_num(lo)}, {_num(hi)}, {order})"
    if kind == "带阻":
        return f"bandstop({ch}, {_num(lo)}, {_num(hi)}, {order})"
    f0 = (lo + hi) / 2.0
    q = f0 / max(hi - lo, 1e-9)
    return f"notch({ch}, {_num(f0)}, {_num(q)})"


# ============================================================
# 2.5b 小波变换（计算页「小波」栏 + 表达式函数 wdenoise）
# ============================================================
# 只用 numpy 实现，不依赖 PyWavelets（exe 少一个二进制依赖）：
#
#   * 连续小波变换 CWT —— 走频域：每个频率把信号频谱乘上小波频响再反变换，
#     得到「时间 × 频率」的功率图，也就是尺度图 / scalogram。
#     和频谱页的 STFT 时频图互补：小波的相对带宽恒定，低频分得细、高频分得粗，
#     而且不用挑窗长和分段，一块短数据也能看。
#   * 离散小波变换 DWT —— 正交小波 + 周期延拓的滤波器组，可完美重构，
#     用来做小波降噪：细节系数软阈值后重构，长度不变。
#
# 归一化约定：ψ̂ 峰值归一到 1，于是「幅值为 A 的正弦」在任何频率上都得到
# 同样的 |W| ≈ A/2，dB 色标可以横着比不同频段的强弱。

# 正交小波分解低通滤波器系数（与 PyWavelets 一致，Σh = √2）
_WAV_FILTERS = {
    "haar": np.array([0.7071067811865476, 0.7071067811865476]),
    "db2": np.array([0.4829629131445341, 0.8365163037378079,
                     0.2241438680420134, -0.12940952255126037]),
    "db4": np.array([-0.010597401784997278, 0.032883011666982945,
                     0.030841381835986965, -0.18703481171888114,
                     -0.02798376941698385, 0.6308807679295904,
                     0.7148465705525415, 0.23037781330885523]),
    "db6": np.array([0.11154074335008017, 0.4946238903983854,
                     0.7511339080210959, 0.3152503517091982,
                     -0.22626469396516913, -0.1297668675672625,
                     0.09750160558707936, 0.02752286553001629,
                     -0.031582039318031156, 0.0005538422009938016,
                     0.004777257511010651, -0.0010773010853084796]),
}

WAV_BASES = ["haar", "db2", "db4", "db6"]
WAV_KINDS = ["复 Morlet", "墨西哥帽"]
WAV_NORMS = ["全局 dB", "按频率归一"]


def _wav_pair(name):
    """返回正交小波的 (分解低通 h, 分解高通 g)，g[k] = (-1)^k h[L-1-k]。"""
    h = _WAV_FILTERS.get(str(name).strip().lower(), _WAV_FILTERS["db4"])
    k = np.arange(h.size)
    g = ((-1.0) ** k) * h[::-1]
    return h, g


def _dwt_step(a, h, g):
    """一级分解（周期延拓）：长度 N -> N/2 的 (近似, 细节)。"""
    n = a.size
    n2 = n // 2
    j = 2 * np.arange(n2)

    def dec(k):
        out = np.zeros(n2)
        for i, v in enumerate(k):
            out += v * a[(j + i) % n]
        return out

    return dec(h), dec(g)


def _idwt_step(ca, cd, h, g):
    """一级重构（周期延拓），是 _dwt_step 的逆：长度 N/2 -> N。"""
    n2 = ca.size
    n = n2 * 2
    out = np.zeros(n)
    for src, f in ((ca, h), (cd, g)):
        ev = np.zeros(n2)          # 偶数位来自 h/g 的偶数抽头
        od = np.zeros(n2)          # 奇数位来自奇数抽头
        for i, v in enumerate(f[0::2]):
            ev += v * np.roll(src, i)
        for i, v in enumerate(f[1::2]):
            od += v * np.roll(src, i)
        out[0::2] += ev
        out[1::2] += od
    return out


def _wav_threshold(d, t, mode="soft"):
    """细节系数阈值：soft=软阈值（连续、更平滑），hard=硬阈值（保幅值、有台阶）。"""
    if mode == "hard":
        return np.where(np.abs(d) >= t, d, 0.0)
    if mode == "none":
        return d
    return np.sign(d) * np.maximum(np.abs(d) - t, 0.0)


def wdenoise(x, level=3, kind="db4", mode="soft"):
    """小波降噪：多级 DWT → 细节系数阈值 → 重构，长度与输入一致。

    计算页表达式里直接写::

        wdenoise(az)                    3 层 db4 软阈值（默认）
        wdenoise(az, 4)                 4 层
        wdenoise(az, 3, "db6")          换小波基（haar / db2 / db4 / db6）
        wdenoise(az, 3, "db4", "hard")  硬阈值

    阈值用通用阈值（sqtwolog）σ√(2lnN)，σ 按每层细节系数的
    median(|d|)/0.6745 估——这一层噪声大就多削一点，各层独立。
    比低通温和的地方在于：它按「系数大小」而不是「频率」取舍，
    所以撞击这种又尖又大的边沿能保住，而全频带的小幅噪声被削平。
    """
    x = np.asarray(x, dtype=float)
    n = x.size
    if n < 8:
        return x.copy()
    finite = np.isfinite(x)
    if not finite.all():                 # 有 NaN 就只处理有限段，别把整条弄坏
        out = x.copy()
        if finite.sum() >= 8:
            out[finite] = wdenoise(x[finite], level, kind, mode)
        return out
    maxlev = max(1, int(np.log2(n)) - 2)
    try:
        level = int(level)
    except (TypeError, ValueError):
        level = 3
    level = max(1, min(level, maxlev))
    h, g = _wav_pair(kind)
    m = 1 << level
    pad = (-n) % m                       # 补到 2^level 的整数倍（对称延拓）
    ca = np.pad(x, (0, pad), mode="symmetric") if pad else x.copy()
    dets = []
    for _ in range(level):
        ca, cd = _dwt_step(ca, h, g)
        sig = float(np.median(np.abs(cd))) / 0.6745 if cd.size else 0.0
        t = sig * float(np.sqrt(2.0 * np.log(max(x.size, 2))))
        dets.append(_wav_threshold(cd, t, mode))
    for cd in reversed(dets):
        ca = _idwt_step(ca, cd, h, g)
    return np.asarray(ca[:n], dtype=float)


def _cwt_power(x, fs, freqs, kind="morlet", w0=6.0):
    """连续小波变换，返回功率矩阵 (len(freqs), len(x))。

    频域实现：ψ̂ 峰值归一化到 1（见本节开头的约定），所以单位幅值的正弦
    在任意频率上都给出同样的功率，纵向比较才有意义。
    kind="mexh" 用墨西哥帽（Ricker），时间定位更准；否则用复 Morlet（ω0=6）。
    """
    x = np.asarray(x, dtype=float)
    freqs = np.asarray(freqs, dtype=float)
    n = x.size
    if n < 8 or freqs.size == 0 or not fs or fs <= 0:
        return np.zeros((max(1, freqs.size), max(1, n)))
    if not np.all(np.isfinite(x)):
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    x = x - x.mean()
    nfft = 1 << int(np.ceil(np.log2(max(2 * n, 2))))     # 补零到 2n，避免环绕
    X = np.fft.fft(x, nfft)
    w = 2.0 * np.pi * np.fft.fftfreq(nfft, d=1.0 / float(fs))
    out = np.empty((freqs.size, n))
    for i, f in enumerate(freqs):
        f = max(float(f), 1e-9)
        if kind == "mexh":
            s = np.sqrt(2.0) / (2.0 * np.pi * f)         # Ricker 峰值频率反解
            z = s * w
            psi = np.where(z > 0,
                           (z ** 2) * np.exp(-(z ** 2) / 2.0) * (np.e / 2.0),
                           0.0)
        else:
            s = w0 / (2.0 * np.pi * f)                   # Morlet 中心频率反解
            z = s * w
            psi = np.where(z > 0, np.exp(-((z - w0) ** 2) / 2.0), 0.0)
        conv = np.fft.ifft(X * psi)
        out[i] = np.abs(conv[:n]) ** 2
    return out


_SAFE_FUNCS["wdenoise"] = wdenoise      # 计算页表达式里可直接写 wdenoise(az, 3)


# ============================================================
# 2.6 指标：陷波 → 能量包络 → 噪声 / 撞击峰 / SNR
# ============================================================
# 统计页和「计算」页用的是**同一个公式**（energy_envelope），改参数两边一起变：
#
#     n    = movmean(square(diff(notch(x, f0, Q))), smooth)
#     噪声  = max(n[前 (100-tail)%])        ← 取最大值，不取中位数
#     撞击峰 = max(n[后 tail%])
#     SNR  = 撞击峰 / 噪声                  ← 通过判据：SNR >= 阈值
#
# 为什么噪声取最大值而不是中位数：采集端是拿一个固定阈值做实时判断的，
# 一次毛刺就会误触，所以这里量的是「最坏那一次」，不是平均摆动幅度。

METRIC_DEFAULTS = {
    "f0": 250.0,        # 陷波中心（Hz）
    "q": 6.0,           # 陷波 Q（带宽 = f0/Q ≈ 41.7 Hz）
    "tail": 5.0,        # 窗口最后百分之几算撞击段
    "smooth": 2,        # 能量包络的滑动平均点数
    "snr": 5.0,         # SNR 通过线
    "cap": 480,         # 能量包络最多存多少点（只用于画对齐叠加，省内存）
    "capb": 20,         # 每个测点最多算多少块（0 = 全部）；大文件上万分块时保命
}

# 统计页「视图」的三种口径：
#   SNR / 成功率 —— 判定结果（哪一格好、哪一格不好）
#   数值         —— 原始量（撞击峰 / 噪声各是多少 ADC²），按「统计量」聚合
#   SG           —— 应变片自己的体检：左有效率、右 SNR，下面柱状图是台阶信噪比。
#                   这一组按**全部记录**算（不受「记录范围」影响），否则
#                   「剔除失效」会把失败的块先删掉，有效率永远是 100%
#   FREQ         —— 自动对消到底在减哪些频率：左边散点（测点 × 频率），
#                   右边按频率汇总的命中块数，下面每个测点的命中率。
#                   数据来自每块跑一遍 auto_lines()，不是读公式里写死的频率
#   RATIO        —— 动态阈值：每块的「峰值 ÷ 底噪」倍率，给出每个测点该乘
#                   的倍数 K。热床上不同位置的撞击耦合强度不一样，
#                   同一个固定阈值在弱耦合点会漏触发、在强耦合点会误触发。
STAT_VIEWS = ["SNR / 成功率", "数值：撞击峰 / 噪声", "SG：有效率 / 信噪比",
              "噪声频点：热床平面 / 分布", "动态阈值：倍率 / 比例"]

# ---- 动态阈值（倍率 / 比例）的口径，11-6 用户定，11-7 去掉归一化（V49）----
#   底噪段 = 前 head 点，减掉这一段的**中位数**（直流基线）后平方，取最大：
#            噪声底 = max((x[:head] − median(x[:head]))²)
#   峰值段 = head 之后，用 win 点尾窗均值作基线后平方，取最后 tail% 的最大：
#            峰值 = max((base_sub(x, win)² 的最后 tail%))
#   倍率   = 峰值 / 噪声底
# 同一轮同一点的多个块取中位 → 「这一次调平、这个点的倍率」（单次图）。
# **不再除以本轮最大值** —— 用户 11-07 明确要求去掉归一化，两张图直接看原始
# 倍率：上「单次」、下「综合」（全部轮次合并取中位）。V49.1 起上下叠放。
# 「建议阈值」仍按相对强度算：阈值 = 基础阈值 × (该点中位 ÷ 全点中位)，
# 这是灌固件用的倍数，不是把数据压到 0~1 的那种归一化。
RATIO_HEAD = 200        # 噪声底取前多少个点（3333 Hz 时 200 点 = 60 ms）
RATIO_WIN = 32          # 均值基线的窗口点数
RATIO_K_MIN = 0.5       # 「建议阈值」里相对强度的下限（防误触发）
RATIO_K_MAX = 2.0       # 相对强度的上限

# ---- 应变片有效性判据（10-22 定稿；10-28 起阈值可在统计页「判据…」里调）----
# 应变片 64 点里必须出现一次「探头抬起」的离散台阶；没有台阶的那几条
# （锯齿振荡 + 缓慢爬升、末端平的）是调零失败，**整条作废，不进入任何统计**。
# 两条同时满足才算有效：
#     末端单点跳变 >= jump_min ADC         有效实测 3537–8399，失效 19–202
#     跳变 / 基线噪声 >= jr_min            有效 ≥ 11.4，失效 ≤ 0.8
SG_JUMP_MIN = 1000.0    # 末端单点跳变下限（ADC，默认值）
SG_JR_MIN = 3.0         # 跳变 ÷ 基线噪声 下限（默认值）
SG_FLAT = 6             # 用前 n-6 点当基线（末尾 6 点可能正踩着台阶）
# 界面上能填的范围：填错 / 留空都退回默认值，不让一个手滑把判据搞崩
SG_LIMITS = dict(jump=(1.0, 1e6), jr=(0.0, 1e3), flat=(1, 60))


def sg_clip(jump_min=None, jr_min=None, flat=None):
    """把用户填的判据夹到合理范围内，返回 (jump_min, jr_min, flat)。"""
    def _f(v, dflt, lo, hi):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return float(dflt)
        if not np.isfinite(v):
            return float(dflt)
        return float(min(max(v, lo), hi))

    lo, hi = SG_LIMITS["jump"]
    jm = _f(jump_min, SG_JUMP_MIN, lo, hi)
    lo, hi = SG_LIMITS["jr"]
    jlo = _f(jr_min, SG_JR_MIN, lo, hi)
    lo, hi = SG_LIMITS["flat"]
    fl = int(round(_f(flat, SG_FLAT, lo, hi)))
    return jm, jlo, fl


def sg_recheck(sg, jump_min=None, jr_min=None):
    """按新判据重判一次（jump / jr 算指标时就存下来了，不用重算指标）。

    统计页改判据走这条：只把 `ok` 重新算一遍，立刻能重画。
    注意「基线尾点」改了没法这样补 —— jump / jr 本身就是按它算的，得重算。
    """
    if not sg:
        return sg
    jm, jlo, _fl = sg_clip(jump_min, jr_min, None)
    jump = sg.get("jump", float("nan"))
    jr = sg.get("jr", float("nan"))
    sg["ok"] = bool(np.isfinite(jump) and np.isfinite(jr)
                    and jump >= jm and jr >= jlo)
    return sg


def strain_gate(raw, jump_min=None, jr_min=None, flat=None):
    """应变片有效性：末端有没有那次离散台阶。

    返回 dict(base, noise, jump, jr, H, ok, n)。`ok=False` 就是失效记录，
    整条作废 —— IMU 数据是同一次采集里出来的，探头都没抬起，IMU 那条也不算数。

    jump / jr 是**原始测量值**，`ok` 只是拿它们跟判据比一下；所以统计页
    调判据时可以只重判、不重算（见 sg_recheck）。
    """
    jm, jlo, flat_n = sg_clip(jump_min, jr_min, flat)
    c = np.asarray(raw, dtype=float)
    c = c[np.isfinite(c)]
    n = int(c.size)
    if n < flat_n + 2:
        return dict(base=float("nan"), noise=float("nan"),
                    jump=float("nan"), jr=float("nan"), H=float("nan"),
                    ok=False, n=n)
    flat = c[:n - flat_n]
    base = float(np.median(flat))
    noise = float(np.std(flat - base))
    jump = float(abs(c[-1] - c[-2]))
    jr = jump / max(noise, 1e-9)
    H = float(np.median(c[-2:]) - base)
    return dict(base=base, noise=noise, jump=jump, jr=jr, H=H,
                ok=bool(jump >= jm and jr >= jlo), n=n)


def energy_envelope(x, fs=None, f0=None, q=None, smooth=None, filt=None,
                    notches=None, chain=None, cancels=None, fit_idx=None):
    """陷波 / 对消 → 一阶差分 → 平方 → 滑动平均，返回 (处理后波形, 能量包络, 是否真做了)。

    对应 MATLAB 的 ``movmean(square(diff(notch(x, f0, Q))), smooth)``，但**两端不补点**：
    包络只保留窗口完整落在数据内的位置，长度 = 点数 − smooth（见 ``_movmean``）。
    所以末端不会出现「假想 0」把撞击峰稀释掉的情况，峰位也不会被往里挤。

    chain：计算页公式拆出来的**有序**处理链，按列表顺序依次作用（内层在前）。
    每条是 ``('notch', f0, Q)`` / ``('cancel', f0, guard)`` / ``('auto', 最多几根, 忽略多少 Hz 以下)``
    / ``('base', 窗口点数, None)``。
    给了它就完全按它来，忽略 f0 / q / notches。
    这样计算页写 ``notch(notch(ay,125,20.8),250,41.7)``、``cancel(cancel(ay,62.5),125)``
    或 ``autocancel(ay)`` 时，统计页逐级跟着做，两边算出来的数才对得上（10-31 用户报的问题）。
    ``auto`` 那一条是**每块自己找频率**的，所以不同块减掉的频点可以不一样。
    ``base`` 是「均值基线」：两端凑不满窗口的点是 NaN，长度不变、峰位不挪。

    notches / cancels：老的简写方式，仍然支持（只给陷波 / 只给对消频率时用）。

    陷波与对消都不引入时移（陷波用零相位 filtfilt，对消是整段减同一根正弦），
    否则多块波形就对不齐了。

    fit_idx（V36）：对消 / 自动对消**只在这些点上拟合**，减的时候减整条 x。
    计算页的「起始点 / 截断点」定出那段之后，就靠它传进来。
    """
    arr = np.asarray(x, dtype=float)
    if chain:
        ops = [(str(k), float(f), None if p is None else float(p))
               for k, f, p in chain]
    elif notches:
        ops = [("notch", float(a), float(b)) for a, b in notches]
    else:
        ops = [("notch",
                METRIC_DEFAULTS["f0"] if f0 is None else float(f0),
                METRIC_DEFAULTS["q"] if q is None else float(q))]
    if cancels:
        ops += [("cancel", float(f), None) for f in cancels]
    smooth = METRIC_DEFAULTS["smooth"] if smooth is None else int(smooth)
    if arr.size < 4:
        return arr.copy(), np.zeros(0, dtype=float), False
    if filt is None:
        filt = _make_filters(fs)
    xf = arr.copy()
    ok = True
    for kind, f_, p_ in ops:
        try:
            if kind == "cancel":
                xf = cancel_line(xf, f_, fs, p_, fit_idx=fit_idx)
            elif kind == "auto":
                # ("auto", 最多几根, 忽略多少 Hz 以下)：每块自己找频率，
                # 所以同一套口径在不同块上会减掉不同的频点 —— 这正是要的
                xf = auto_cancel(xf, fs, n_max=int(f_), fmin=p_,
                                 fit_idx=fit_idx)
            elif kind == "base":
                # ("base", 窗口点数, None)：均值基线。长度不变，两端凑不满
                # 窗口的点是 NaN —— 后面取最大值要按有值的点算（见 block_metrics）
                xf = base_sub(xf, int(f_))
            else:
                # 陷波是整段滤波，NaN 会被 filtfilt / FFT 撒满全段（均值基线
                # 两端留空就会踩到）。先按邻近值填洞、滤完再把空位还原：
                # 只在中间过一手，该空的地方输出还是空。
                hole = ~np.isfinite(xf)
                src = _fill_holes(xf) if hole.any() else xf
                xf = np.asarray(filt["notch"](src, f_, p_), dtype=float)
                if hole.any():
                    xf = np.where(hole, np.nan, xf)
        except Exception:   # noqa: BLE001 - fs 未知 / f0 超过奈奎斯特：这一段不做
            ok = False
            break
    env = _movmean(np.square(np.diff(xf)), max(1, smooth))
    return xf, env, ok


# ============================================================
# 2.6b 单频对消（移植自「报告分析/denoise.py」）
# ============================================================
# 干扰是采集链上串进来的**稳态正弦**，撞击段里也一直存在。两种去法：
#
#   notch()   在频域挖坑，坑里的能量全削 —— 撞击信号里同频的成分一起没了；
#             坑窄了压不住频率漂移，坑宽了伤信号，Q 要反复调。
#   cancel()  不挖坑：用**每段开头那段静置数据**拟合出这根正弦的幅度和相位，
#             再从整段里减掉这一根。只减这一个频点，邻近频谱一点不动。
#
# 注意 cancel 的前提：每段开头 `guard` 点必须是「没撞击」的基线。它按段算，
# 相位零点就是该段自己的第 0 个点，所以每段各拟合各的、互不影响。
CANCEL_GUARD = 0.75        # 默认拿每段开头 75% 的点做基线（denoise.py 里是 500/650）
CANCEL_HALF = 2.0          # 真实频率在标称值 ±2 Hz 内搜索
DENOISE_LINES = (62.5, 125.0, 250.0)   # denoise(x) 不带频率时依次对消这三根


def _guard_points(n, guard=None):
    """基线用多少个点：None → 75%；0 < guard < 1 → 按比例；≥ 1 → 按点数。"""
    n = max(1, int(n))
    if guard is None:
        g = int(round(CANCEL_GUARD * n))
    else:
        guard = float(guard)
        g = int(round(guard * n)) if 0 < guard < 1 else int(round(guard))
    return max(8, min(g, n))


def _fit_window(n, trim=0, cut=0, min_pts=8):
    """「起始点 / 截断点」定出来的**对消拟合段**，返回 (start, end)。

    起始点 N：从第 N 个点开始（前面 N 点不参与找线）。
    截断点 M：只留**末尾** M 个点（和指标的算法一致：起点往后推）。
    两个都填时先跳前 N 点、再取剩余里的末尾 M 点。

    两个都没填 → 返回 None（表示「不指定拟合段」，按老口径用每段开头 75%）。
    min_pts：这段至少要剩几个点才作数（拟合至少要 8 点；指标口径只要 1 点）。
    """
    n = max(0, int(n))
    trim = max(0, int(trim or 0))
    cut = max(0, int(cut or 0))
    if trim <= 0 and cut <= 0:
        return None
    start = min(trim, max(n - 1, 0))
    if cut > 0:
        start = max(start, n - cut)
    start = max(0, min(start, max(n - 1, 0)))
    if n - start < max(1, int(min_pts)):   # 剩不下几个点，别硬凑
        return None
    return (start, n)


def _est_line_freq(seg, f0, fs, half=CANCEL_HALF, nfft=None):
    """在 f0±half 内估这根干扰的**真实**频率（零填充 FFT + 抛物线插值）。

    只用传进来的这一段 —— 调用方给的是每段开头的基线区，所以估出来的是
    「这一段」的频率，不是全文件的平均值（干扰频率会随温度 / 负载漂）。
    精度约 0.1 Hz；点数太少或采样率未知就退回标称值 f0。
    """
    seg = np.asarray(seg, dtype=float)
    n = seg.size
    try:
        fs = float(fs)
    except (TypeError, ValueError):
        return float(f0)
    if n < 8 or not np.isfinite(fs) or fs <= 0:
        return float(f0)
    if nfft is None:                     # 32 倍补零：500 点 → 16384，和 denoise.py 一致
        nfft = int(2 ** np.ceil(np.log2(max(n * 32, 8192))))
        nfft = min(nfft, 16384)
    w = np.hanning(n)
    P = np.abs(np.fft.rfft((seg - seg.mean()) * w, nfft))
    f = np.fft.rfftfreq(nfft, 1.0 / fs)
    m = (f >= f0 - half) & (f <= f0 + half)
    if not m.any():
        return float(f0)
    j = int(np.where(m)[0][int(np.argmax(P[m]))])
    if 0 < j < P.size - 1:               # 抛物线插值：把峰位细化到亚 bin
        a, b, c = P[j - 1], P[j], P[j + 1]
        den = a - 2.0 * b + c
        if abs(den) > 1e-20:
            return float(f[j] + 0.5 * (a - c) / den * (f[1] - f[0]))
    return float(f[j])


def cancel_line(x, f0, fs, guard=None, half=CANCEL_HALF, fix_freq=False,
                return_freq=False, fit_idx=None):
    """减掉 x 里频率为 f0 的那一根稳态正弦；直流和趋势保持不动。

    三步（与 denoise.py 完全一致）：

      1. **频率**：取这段开头 `guard` 点，零填充 FFT + 抛物线插值，
         在 f0±half 内找真实峰值 → f
      2. **幅度/相位**：在**同一批基线点**上最小二乘拟合
         ``x ≈ A·cos(2πft) + B·sin(2πft) + C + D·t``
         撞击段不参与，免得瞬态把估计拉偏
      3. **整段减去** ``A·cos + B·sin``；C、D 不减 → 波形不会整体被抬高或压平

    相位零点 = 这段数据自己的第 0 点（``t = arange(n)/fs``）。所以每段各自
    对齐、互不影响 —— 但也要求每段开头确实是静置基线。

    guard：基线点数。None → 75%；0 < guard < 1 → 按比例；≥ 1 → 按点数。
    fs 未知时抛 ValueError（调用方按「没做成对消」处理）。

    fit_idx（V36）：指定**用哪些点拟合**。给了就用这些点估频率和幅相，
    减的时候减整条 x —— 「用安静的尾巴估出干扰线，再减到全数据上」。
    没给就是老口径：拿开头 guard 点当基线。
    """
    x = np.asarray(x, dtype=float)
    n = int(x.size)
    try:
        fs = float(fs)
    except (TypeError, ValueError):
        fs = 0.0
    if not np.isfinite(fs) or fs <= 0:
        raise ValueError("采样率未知：单频对消要按时间换算相位，"
                         "请在「轴噪声滤波」栏的 fs 里手工填一个")
    if n < 8:
        return (x.copy(), float(f0)) if return_freq else x.copy()

    # ---- 拟合段（V36）----------------------------------------------------
    # fit_idx 给了：只用它指定的那些点估频率和幅相，估完减**整条**；
    # 没给就走老口径：取开头 guard 点当基线（默认 75%）。
    if fit_idx is not None:
        idx = np.asarray(fit_idx, dtype=int).ravel()
        idx = idx[(idx >= 0) & (idx < n)]
        if idx.size == 0:
            return (x.copy(), float(f0)) if return_freq else x.copy()
        if guard is not None:            # 表达式里写了 guard → 取拟合段开头这些点
            g = _guard_points(idx.size, guard)
            idx = idx[:g]
    else:
        g = _guard_points(n, guard)
        idx = np.arange(g)
    if idx.size < 8:
        return (x.copy(), float(f0)) if return_freq else x.copy()

    base = x[idx]
    fin = np.isfinite(base)
    if fin.sum() < 8:                    # 基线全 NaN：没得估，原样返回
        return (x.copy(), float(f0)) if return_freq else x.copy()

    f = float(f0) if fix_freq else _est_line_freq(base[fin], f0, fs, half)
    if not np.isfinite(f) or f <= 0 or f >= fs / 2.0:
        return (x.copy(), float(f0)) if return_freq else x.copy()

    # 相位零点 = 整条数据的第 0 点：拟合段即使不在开头，时间基准仍按绝对点号，
    # 这样减出来的正弦和整条数据对得上（否则整段会歪）。
    # 趋势列用**中心化**的 tc = tb − mean(tb)：拟合段很短时（比如就末尾 300 点）
    # 「常数列」和「趋势列」几乎共线，直接拟合会把噪声算到 A/B 上；
    # 中心化后两列正交，估计的 A/B 干净得多（数学上完全等价，只是条件数好）。
    t = np.arange(n) / fs
    tb = idx.astype(float) / fs
    tc = tb - float(tb.mean())
    wg = 2.0 * np.pi * f * tb
    Ag = np.column_stack([np.cos(wg), np.sin(wg), np.ones(tb.size), tc])[fin]
    try:
        c, *_ = np.linalg.lstsq(Ag, base[fin], rcond=None)
    except np.linalg.LinAlgError:
        return (x.copy(), f) if return_freq else x.copy()

    w = 2.0 * np.pi * f * t
    y = x - (c[0] * np.cos(w) + c[1] * np.sin(w))
    return (y, f) if return_freq else y


AUTO_MIN_RATIO = 10.0   # 峰 / 谱底 ≥ 这个值才算一根「线」，否则当噪声
AUTO_FMIN = 20.0        # 这个频率以下不找（漂移、撞击的低频成分都在这里）
AUTO_MAX = 10           # 默认最多减几根（判据 ≥10 倍才是硬门槛，实际很少超过 5 根）
SCAN_MERGE_HZ = 1.5     # 诊断窗「扫前 N 块」把多近的两根算同一根线


def auto_lines(x, fs, guard=None, n_max=None, fmin=None, min_ratio=None,
               nfft=16384, fit_idx=None):
    """在**基线区**频谱里找最强的几根窄带干扰线 —— 不用你报频率。

    步骤：

      1. 取基线区（默认前 guard 点 = 75%；给了 fit_idx 就取它指定的那些点），
         去均值、加汉宁窗、补零到 16384 做 FFT
      2. 谱底 = 全带（fmin ~ 0.45·fs）幅值的**中位数**。窄线拉不动中位数，
         所以它基本等于噪声地板
      3. 反复取最大值：``峰 / 谱底 ≥ min_ratio`` 才收下；收下后把这个峰的
         主瓣（±1.5 倍半宽）压掉 —— 补零以后峰顶是平的，不压的话同一个峰
         会被反复选中

    返回 ``[(f0, ratio, amp), ...]``，按强度从大到小；一根都没有返回 ``[]``。

    **为什么用「峰/谱底」而不是「直接取最大」**：没有干扰的块里，最大的峰
    就是信号本身（撞击的宽带能量、或低频漂移）。只看最大值会把它减掉，
    等于把信号削平。加上这个判据以后，干净的块一根都不减（实测 σ 和撞击峰
    完全不变），有干扰的块才动手 —— 宁可漏减，也不能乱减。

    fit_idx（V36）：指定在**哪些点**上找线（比如计算页的「起始点 / 截断点」
    定出来的那一段）。找完的频率照样可以减到整条数据上。
    """
    x = np.asarray(x, dtype=float)
    n = int(x.size)
    try:
        fs = float(fs)
    except (TypeError, ValueError):
        fs = 0.0
    if n < 32 or not np.isfinite(fs) or fs <= 0:
        return []
    if fit_idx is not None:
        idx = np.asarray(fit_idx, dtype=int).ravel()
        idx = idx[(idx >= 0) & (idx < n)]
        if idx.size == 0:
            return []
        if guard is not None:            # 表达式里写了 guard → 取拟合段开头这些点
            g = _guard_points(idx.size, guard)
            idx = idx[:g]
        seg = x[idx]
    else:
        seg = x[:_guard_points(n, guard)]
    seg = seg[np.isfinite(seg)]
    if seg.size < 16:
        return []
    seg = seg - seg.mean()

    nfft = max(int(nfft), 2 ** int(np.ceil(np.log2(seg.size * 8))))
    P = np.abs(np.fft.rfft(seg * np.hanning(seg.size), nfft))
    f = np.fft.rfftfreq(nfft, 1.0 / fs)
    hw = 2.0 * fs / seg.size             # 汉宁窗主瓣半宽（= 2 个 bin）

    fmin = AUTO_FMIN if fmin is None else float(fmin)
    min_ratio = AUTO_MIN_RATIO if min_ratio is None else float(min_ratio)
    n_max = AUTO_MAX if n_max is None else int(n_max)
    m = (f >= max(fmin, 2.0 * hw)) & (f <= 0.45 * fs)
    if m.sum() < 8:
        return []
    floor = float(np.median(P[m]))
    if not np.isfinite(floor) or floor <= 0:
        return []

    Pw = P.copy()
    out = []
    for _ in range(max(1, n_max)):
        Pm = np.where(m, Pw, 0.0)
        i = int(np.argmax(Pm))
        if Pm[i] <= 0:
            break
        ratio = float(P[i] / floor)
        if ratio < min_ratio:
            break
        f0 = float(f[i])
        out.append((f0, ratio, float(P[i])))
        Pw[(f >= f0 - 1.5 * hw) & (f <= f0 + 1.5 * hw)] = 0.0
    return out


def auto_cancel(x, fs, guard=None, n_max=None, fmin=None, min_ratio=None,
                return_info=False, fit_idx=None):
    """自动找线 + 逐根对消。返回处理后的波形，或 ``(y, lines)``。

    和 ``cancel`` 的区别只有一个：频率不用你填，每段自己在基线区频谱里找。
    换一批数据、干扰频率变了、或者根本不知道干扰在哪，都可以直接用它。

    fit_idx（V36）：在这些点上找线，减的时候减整条 x。
    """
    arr = np.asarray(x, dtype=float)
    try:
        fs = float(fs)
    except (TypeError, ValueError):
        fs = 0.0
    if not np.isfinite(fs) or fs <= 0:
        raise ValueError("采样率未知：自动对消要先做频谱，"
                         "请在「轴噪声滤波」栏的 fs 里手工填一个")
    lines = auto_lines(arr, fs, guard, n_max, fmin, min_ratio,
                        fit_idx=fit_idx)
    y = arr
    for f0, _r, _a in lines:
        y = cancel_line(y, f0, fs, guard, fit_idx=fit_idx)
    return (y, lines) if return_info else y


def filter_chain(expr):
    """按**作用顺序**拆出表达式里全部 ``notch`` / ``cancel`` / ``baseline`` 调用。

    ``notch(cancel(notch(ay, 125, 20.8), 62.5), 250, 41.7)``
        → ``('ay', [('notch', 125.0, 20.8), ('cancel', 62.5, None),
                    ('notch', 250.0, 41.7)])``

    返回 ``(axis, ops)``。ops 每条是 ``(kind, f0, param)``：
    notch 的 param 是 Q；cancel 的 param 是基线点数（None = 用默认比例）；
    baseline 的 f0 是**窗口点数**（``("base", 32.0, None)``，减均值基线）。
    ``denoise(x, a, b)`` 展开成若干条 cancel；不带频率就用 DENOISE_LINES。

    嵌套时内层先作用，所以按括号起点**倒序**收集；轴名取最内层那个调用的
    第一个参数（真正被处理的那一列）。参数不是数字（比如 ``notch(x, f0, q)``
    里的变量）就跳过。用括号配平而不是正则：正则匹配不到外层调用（它的
    第一个参数是嵌套调用，不是标识符），只认一个陷波正是 10-31 修的 bug。
    """
    num = re.compile(r"^[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$")
    calls = []
    for name in ("notch", "cancel", "denoise", "autocancel", "baseline"):
        key = name + "("
        i = 0
        while True:
            i = expr.find(key, i)
            if i < 0:
                break
            # `autocancel(` 里也含 `cancel(`：前面紧跟标识符字符的要跳过，
            # 否则同一处会被拆成 cancel + autocancel 两条
            if i > 0 and (expr[i - 1].isalnum() or expr[i - 1] == "_"):
                i += 1
                continue
            j = i + len(key)
            depth = 1
            while j < len(expr) and depth:
                if expr[j] == "(":
                    depth += 1
                elif expr[j] == ")":
                    depth -= 1
                j += 1
            if depth:                    # 括号没配平：这一条放弃
                break
            args, cur, d = [], "", 0
            for c in expr[i + len(key):j - 1]:
                if c == "(":
                    d += 1
                elif c == ")":
                    d -= 1
                if c == "," and d == 0:
                    args.append(cur.strip())
                    cur = ""
                else:
                    cur += c
            args.append(cur.strip())
            calls.append((i, name, args))
            i += 1
    if not calls:
        return None, []
    calls.sort(key=lambda c: c[0], reverse=True)    # 起点大的在前 = 内层先作用
    axis = calls[0][2][0] if calls[0][2] else None
    if not re.fullmatch(r"[A-Za-z_]\w*", axis or ""):
        axis = None

    ops = []
    for _i, name, args in calls:
        if name == "notch":
            if len(args) >= 3 and num.match(args[1]) and num.match(args[2]):
                f0, q = float(args[1]), float(args[2])
                if f0 > 0 and q > 0:
                    ops.append(("notch", f0, q))
        elif name == "cancel":
            if len(args) >= 2 and num.match(args[1]):
                f0 = float(args[1])
                guard = None
                if len(args) >= 3 and num.match(args[2]):
                    guard = float(args[2])
                if f0 > 0:
                    ops.append(("cancel", f0, guard))
        elif name == "autocancel":
            # 频率留空 = 每段自己找。op 里存的是「最多几根」和「忽略多少 Hz 以下」
            nmax, fmin = AUTO_MAX, AUTO_FMIN
            if len(args) >= 2 and num.match(args[1]):
                nmax = max(1, int(round(float(args[1]))))
            if len(args) >= 3 and num.match(args[2]):
                fmin = float(args[2])
            ops.append(("auto", float(nmax), float(fmin)))
        elif name == "baseline":
            # 均值基线：第一个数字是窗口点数（默认 32）
            w = 32
            if len(args) >= 2 and num.match(args[1]):
                w = max(2, int(round(float(args[1]))))
            ops.append(("base", float(w), None))
        else:                            # denoise：展开成几级 cancel
            freqs = [float(a) for a in args[1:] if num.match(a)]
            for f0 in (freqs or list(DENOISE_LINES)):
                if f0 > 0:
                    ops.append(("cancel", f0, None))
    return axis, ops

def notch_chain(expr):
    """兼容旧接口：只要陷波那几级 ``[(f0, Q), ...]``（内层在前）。"""
    axis, ops = filter_chain(expr)
    return axis, [(f, q) for k, f, q in ops if k == "notch"]


# ============================================================
# 2.7 导出 HTML 报告：工具函数
# ============================================================

def _esc(s):
    """HTML 转义（文件名、通道名里可能有 & < >）。"""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _fmt(v, nd=1):
    """数字转字符串；None / NaN / 非数字统一给「—」。"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(v):
        return "—"
    return f"{v:.{nd}f}"


def _fmt_sig(v, nd=4):
    """按有效数字转字符串，1e-3 ~ 1e4 之间不用科学计数法。

    标题 / KPI 里写「2300 / 14.2」比「2.3e+03 / 14.2」好读；超出这个区间
    才退回科学计数法（.3g），免得出现一长串 0。None / NaN 统一给「—」。
    """
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(v):
        return "—"
    if v == 0 or 1e-3 <= abs(v) < 1e4:
        return f"{v:.{nd}g}"
    return f"{v:.{max(1, nd - 1)}g}"


def _fig_png(fig, dpi=110):
    """Figure → base64 PNG（不落临时文件，报告单文件自包含）。"""
    from io import BytesIO
    buf = BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor="#ffffff",
                bbox_inches="tight", pad_inches=0.12)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _html_table(heads, rows, left_cols=0):
    """生成 HTML 表格；前 left_cols 列左对齐，其余居中。"""
    def cell(tag, i, v):
        cls = ' class="l"' if i < left_cols else ""
        return f"<{tag}{cls}>{_esc(v)}</{tag}>"
    th = "".join(cell("th", i, h) for i, h in enumerate(heads))
    body = "".join("<tr>" + "".join(cell("td", i, v)
                                    for i, v in enumerate(r)) + "</tr>"
                   for r in rows)
    return (f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>")


REPORT_CSS = """
*{box-sizing:border-box}
body{margin:0;padding:34px 20px 70px;background:#fff;color:#1f2933;
     font:14px/1.75 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1060px;margin:0 auto}
h1{font-size:25px;margin:0 0 4px;letter-spacing:.3px}
h2{font-size:18px;margin:40px 0 12px;padding-bottom:8px;
   border-bottom:2px solid #d7dce3}
h3{font-size:15px;margin:24px 0 8px;color:#1565c0}
p{margin:8px 0}
.meta{color:#5f6b7a;font-size:13px}
.kpi{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0}
.kpi div{flex:1 1 148px;background:#f5f7fa;border-radius:8px;padding:10px 14px}
.kpi b{display:block;font-size:20px;margin-top:2px;font-weight:600}
.kpi span{font-size:12px;color:#5f6b7a}
table{border-collapse:collapse;width:100%;font-size:13px;margin:10px 0}
th,td{border:1px solid #d7dce3;padding:5px 8px;text-align:center}
th{background:#f5f7fa;font-weight:600;white-space:nowrap}
td.l,th.l{text-align:left}
tbody tr:nth-child(even) td{background:#fafbfc}
img{max-width:100%;border:1px solid #d7dce3;border-radius:6px;margin:10px 0;
    display:block}
code{background:#f5f7fa;padding:1px 5px;border-radius:4px;
     font-family:Consolas,monospace;font-size:13px}
.note{background:#f0f6ff;border-left:3px solid #1565c0;padding:9px 13px;
      margin:12px 0;font-size:13px}
.formula{background:#f5f7fa;border:1px solid #d7dce3;border-radius:6px;
         padding:9px 13px;font-family:Consolas,monospace;font-size:13px;
         margin:8px 0;word-break:break-all}
.ok{color:#1b5e20}.bad{color:#b71c1c}.warn{color:#e65100}
footer{margin-top:50px;padding-top:14px;border-top:1px solid #d7dce3;
       color:#8a95a3;font-size:12px}
@media print{body{padding:0}h2{page-break-after:avoid}
             img,table{page-break-inside:avoid}}
"""


def _agg(vals, mode="中位"):
    """一列数的聚合：中位 / 均值 / 最小 / 最大（NaN 自动剔除）。"""
    v = np.asarray([x for x in vals if np.isfinite(x)], dtype=float)
    if v.size == 0:
        return float("nan")
    if mode == "均值":
        return float(v.mean())
    if mode == "最小":
        return float(v.min())
    if mode == "最大":
        return float(v.max())
    return float(np.median(v))


def _fnum(v, nd=0):
    """数值转字符串；None / NaN / 非数字统一给「—」，表格里不留空白。"""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(v):
        return "—"
    return f"{v:.{nd}f}"


def block_metrics(x, t=None, fs=None, f0=None, q=None, tail=None, smooth=None,
                  snr_th=None, filt=None, cap=None, notches=None, chain=None,
                  fit_idx=None):
    """单块指标：噪声 / 撞击峰 / SNR / 峰位置 / 窗口时长。

    返回 dict：

      n        有效点数
      fs       采样率（Hz，估不出来为 NaN）
      dur_ms   窗口时长（ms）
      noise    噪声 = 能量包络前 (100-tail)% 段的最大值
      peak     撞击峰 = 能量包络后 tail% 段的最大值
      snr      peak / noise
      peak_pos 撞击峰在窗口里的相对位置（%，0 = 起点，100 = 末端）
      filt     是否真的做了陷波（fs 未知或 f0 越界时为 False）
      env      能量包络（float32，最多 cap 点，只用于画图）
      t_ms     与 env 对应的时刻（ms，从窗口起点算）
      peak_i   撞击峰在 env 里的下标（对齐用）
      ok       snr >= snr_th

    fit_idx（V36）：对消只在这些点上拟合（计算页的「起始点 / 截断点」那段），
    减的时候减整条 x。
    """
    arr = np.asarray(x, dtype=float)
    n = int(arr.size)
    out = dict(n=n, fs=float("nan"), dur_ms=float("nan"),
               noise=float("nan"), peak=float("nan"), snr=float("nan"),
               peak_pos=float("nan"), filt=False,
               env=np.zeros(0, dtype=np.float32),
               t_ms=np.zeros(0, dtype=np.float32),
               peak_i=0, ok=False)
    if n < 8:
        return out
    finite = np.isfinite(arr)
    if not finite.any():
        return out
    if not finite.all():                 # 个别 NaN（缺通道补的）用中位数填上
        arr = np.where(finite, arr, float(np.nanmedian(arr)))

    if fs is None or not np.isfinite(fs) or fs <= 0:
        fs = _estimate_fs(t) if t is not None else None
    out["fs"] = float(fs) if fs else float("nan")

    tail = METRIC_DEFAULTS["tail"] if tail is None else float(tail)
    tail = min(max(tail, 0.5), 50.0)

    xf, env, ok = energy_envelope(arr, fs, f0, q, smooth, filt=filt,
                                  notches=notches, chain=chain,
                                  fit_idx=fit_idx)
    out["filt"] = ok
    if env.size < 4:
        return out

    k = int(round((1.0 - tail / 100.0) * env.size))
    k = max(1, min(k, env.size - 1))
    # 包络里可能有 NaN：均值基线（base_sub）开头凑不满窗口的点就是留空的，
    # 直接 np.max 会被一个 NaN 整片污染成 NaN。这里只按**有值**的点取最大，
    # 没有值的点既不抬高也不压低噪声 / 撞击峰。
    head_seg = env[:k]
    head_fin = head_seg[np.isfinite(head_seg)]
    noise = float(np.max(head_fin)) if head_fin.size else float("nan")
    tail_seg = env[k:]
    tail_fin = np.isfinite(tail_seg)
    if tail_fin.any():
        j = int(np.argmax(np.where(tail_fin, tail_seg, -np.inf)))
        peak = float(tail_seg[j])
    else:
        j = 0
        peak = float("nan")
    out["noise"] = noise
    out["peak"] = peak
    if not (np.isfinite(noise) and np.isfinite(peak)):
        out["snr"] = float("nan")
    elif noise > 0:
        out["snr"] = peak / noise
    else:
        out["snr"] = float("inf")
    peak_i = int(k + j)
    out["peak_pos"] = 100.0 * peak_i / max(env.size - 1, 1)

    # 时间轴：优先用时间列，没有就按 fs 推
    tt = None
    if t is not None:
        cand = np.asarray(t, dtype=float)
        if cand.size == n and np.isfinite(cand).any():
            tt = cand - cand[0]
            out["dur_ms"] = float(tt[-1] * 1000.0)
    if tt is None:
        if fs:
            tt = np.arange(n, dtype=float) / float(fs)
            out["dur_ms"] = float(tt[-1] * 1000.0)
        else:
            tt = np.arange(n, dtype=float)
    # 时间轴对齐。链条是 xf(n) → sq=diff(xf)(n-1) → env=valid卷积(sq, w)(n-w)。
    # sq[i] 代表 t[i]~t[i+1] 之间的变化，env[j] 覆盖 sq[j .. j+w-1]，
    # 中心落在 sq 的 j+(w-1)/2，换回原始时间就是 t[0.5 + (w-1)/2 + j]，
    # 所以整条包络相对原波形右移 off 个点（w=2 时 off=1，与旧版一致）。
    w_eff = max(1, int(n) - int(env.size))      # env = valid(sq, w)，sq 长 n-1
    off = int(round(0.5 + (w_eff - 1) / 2.0))
    tt = tt[off:off + env.size]
    if tt.size != env.size:              # 兜底：长度对不上就退化成序号
        tt = np.arange(env.size, dtype=float) / (float(fs) if fs else 1.0)

    cap = METRIC_DEFAULTS["cap"] if cap is None else int(cap)
    e = np.asarray(env, dtype=np.float32)
    tm = np.asarray(tt * 1000.0, dtype=np.float32)
    if e.size > cap > 4:
        idx = np.linspace(0, e.size - 1, cap).astype(int)
        e = e[idx]
        tm = tm[idx]
        peak_i = int(np.argmin(np.abs(idx - peak_i)))
    out["env"] = e
    out["t_ms"] = tm
    out["peak_i"] = int(min(max(peak_i, 0), max(e.size - 1, 0)))

    snr_th = METRIC_DEFAULTS["snr"] if snr_th is None else float(snr_th)
    out["ok"] = bool(out["snr"] >= snr_th)
    return out


def ratio_metrics(x, head=None, win=None, tail=None):
    """单块的「动态阈值」口径：峰值 ÷ 底噪 的倍率。

    **V48 口径（2026-11-06 用户指定）—— 两段各用各的基线：**

        底噪段（前 head 点，默认 200，就是撞击前的静置段）
            b0    = 这一段的中位数            ← 直接以它当直流基线
            e     = (x[:head] − b0)²
            底噪  = max(e)                    ← 减完就平方取最大，**不再套滑动均值**

        峰值段（head 之后一直到末尾）
            e     = base_sub(x, win)²         ← 以每点结尾的 win 点均值当基线
            峰值  = max(e[-tail%:])           ← 最后 tail%（默认 5%）里的最大值

        倍率 = 峰值 / 底噪

    为什么分两段：静置段本来就很平，再套 32 点滑动均值等于把底噪也平滑掉了，
    分母偏小、倍率虚高；撞击段有慢漂移，必须逐点减局部均值才量得准。V47 及
    以前两段都用滑动均值，用户 2026-11-06 指出口径不对，改成上面这样。

    和 `block_metrics` 的区别：那边是 `movmean(square(diff(notch(x))))`，
    差分 + 陷波 + 平滑，量的是「变化有多快」，用来看 SNR；这边**不差分、
    不陷波、不平滑**，直接量「偏离基线的幅度有多大」，为的是拿到一个能跟
    底噪比、能跨测点横向比的倍率。

    噪声底和峰值都取 **max**（不是中位 / 均值）：采集端是拿一个固定阈值做
    实时判断的，所以要比的是「最坏那一处」，不是平均摆幅。代价是单块波动大
    （实测同一个测点的点内 IQR 约 50%），所以**倍率不能单块直接用**，要按
    「轮 × 测点」聚合（中位）—— 见统计页「动态阈值」视图。

    块比 head 还短（应变片只有 64 点）时，底噪段退回「前 1/4 段」，否则整块
    都会被当成静置段。

    tail 沿用统计页「尾段 %」那个框（默认 5%）；head / win 是这一组自己的。
    返回 dict：n / head_n / tail_n / noise / peak / ratio / ok。
    """
    arr = np.asarray(x, dtype=float)
    n = int(arr.size)
    head = RATIO_HEAD if head is None else int(head)
    win = RATIO_WIN if win is None else int(win)
    tail = METRIC_DEFAULTS["tail"] if tail is None else float(tail)
    out = dict(n=n, head_n=0, tail_n=0, noise=float("nan"),
               peak=float("nan"), ratio=float("nan"), ok=False)
    if n < 16:
        return out
    finite = np.isfinite(arr)
    if not finite.any():
        return out
    if not finite.all():                 # 缺通道补的 NaN 用中位数填上
        arr = np.where(finite, arr, float(np.nanmedian(arr)))

    # ---- 底噪段：直接减这一段的直流基线（中位数）后平方，取最大 ----
    h = int(head)
    if h > n - 8:                        # 块本身比 head 短
        h = max(4, n // 4)               # 退回「前 1/4 段」，别把整块都算静置
    h = max(2, min(h, n - 2))
    seg = arr[:h]
    b0 = float(np.median(seg))
    noise = float(np.max(np.square(seg - b0)))

    # ---- 峰值段：32 点尾窗均值基线后平方，取最后 tail% 里的最大 ----
    e = np.square(base_sub(arr, win))
    # 均值基线开头凑不满窗口的点是 NaN，不能参与取最大（一个 NaN 会污染整片）
    t_pct = min(max(float(tail), 0.5), 50.0)
    k = int(round((1.0 - t_pct / 100.0) * n))
    k = max(h, min(k, n - 1))
    tseg = e[k:]
    tseg = tseg[np.isfinite(tseg)]
    out["head_n"] = int(h)
    out["tail_n"] = int(tseg.size)
    if tseg.size < 2 or not np.isfinite(noise):
        return out
    peak = float(np.max(tseg))
    out["noise"] = noise
    out["peak"] = peak
    if noise > 0:
        out["ratio"] = peak / noise
        out["ok"] = True
    return out


def is_grid_log(path, probe=8192):
    """快速判断文件是不是本查看器能读的日志（只读文件头）。

    支持三种：老格式 `# PRTOUCH_GRID_LOG` / `#PT`，新固件 `=== probe at X=.. ===`，
    以及 `=== POINT #N ===` + `PRES_DATA_CH0_SRC=` 的采集记录格式。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(probe)
    except OSError:
        return False
    if b"PRTOUCH_GRID_LOG" in head:
        return True
    if _PT_RE.search(head) is not None:
        return True
    if _PROBE_RE.search(head) is not None:
        return True
    if _POINT_HEAD_RE.search(head) is not None:
        return True
    if b"PRES_DATA_CH0_SRC=" in head:
        return True
    # 块头可能不在前 8KB（比如带很长的前置信息），再扫一遍前 1MB
    if probe < (1 << 20):
        try:
            with open(path, "rb") as f:
                head2 = f.read(1 << 20)
        except OSError:
            return False
        return (_PROBE_RE.search(head2) is not None
                or _POINT_HEAD_RE.search(head2) is not None)
    return False


# ---------------- 界面适配辅助 ----------------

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


def setup_ttk_style():
    """统一 ttk 控件样式（多个窗口共用）。"""
    style = ttk.Style()
    try:
        style.theme_use("vista")
    except Exception:  # noqa: BLE001
        pass
    base = ("Microsoft YaHei", 9)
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
                 font=("Microsoft YaHei", 9),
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


# ============================================================
# 1. 日志解析
# ============================================================

class GridLog:
    """网格日志：索引 + 按需加载。"""

    fmt = "grid"
    strain_name = "应变片"        # 「数值」通道的显示名（PointLog 里是 IMU az）

    def __init__(self, path):
        self.path = path
        self.header = {}          # PRTOUCH_GRID_LOG 头里的键值对
        self.blocks = []          # 每个 #PT 块的元数据（含字节偏移）
        self._by_ps = {}          # (point, sample) -> 块下标
        self._points = []         # [(point, x, y, sample_count), ...]
        self._cache_idx = None
        self._cache_data = None
        # 块缓存是「界面线程 + 统计后台线程」共用的，读写都要加锁（见 load_block）
        self._cache_lock = threading.Lock()
        # 本格式固定六轴齐全
        self.imu_channels = list(IMU_CHANNELS)
        self.has_strain = True
        # 网格日志是单点重复测试，没有 run（第几次调平）概念
        self.runs = []
        self._run_first = {}
        # 也没有网床结果段（那是 probe 日志调平结束才追加的）
        self.mesh_blocks = []
        self._build_index()

    def first_block_of_run(self, run):
        return self._run_first.get(run)

    # ---------------- 索引 ----------------

    def _build_index(self):
        with open(self.path, "rb") as f:
            data = f.read()

        hm = _HEADER_RE.search(data[:4096])
        if hm:
            for tok in hm.group(1).decode("utf-8", "ignore").split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    self.header[k] = v

        # 先用 bytes.find 定位块头标记，再在命中处就地正则解析。
        # 直接 finditer 全扫 100MB 要 1s 以上，这样能压到几十毫秒。
        pos = 0
        while True:
            i = data.find(_PT_MARK, pos)
            if i < 0:
                break
            m = _PT_RE.match(data, i)   # 带 ^MULTILINE，非行首会自动不匹配
            if m is None:
                pos = i + len(_PT_MARK)
                continue
            self.blocks.append({
                "point": int(m.group(1)),
                "point_total": int(m.group(2)),
                "sample": int(m.group(3)),
                "x": float(m.group(4)),
                "y": float(m.group(5)),
                "z": float(m.group(6)),
                "trigger_tick": int(m.group(7)),
                "offset": m.start(),
            })
            pos = m.end()
        del data

        self.dropped = 0

        # (point, sample) -> 下标；同时汇总测点坐标
        pt_xy = {}
        pt_cnt = {}
        for i, b in enumerate(self.blocks):
            self._by_ps[(b["point"], b["sample"])] = i
            pt_xy.setdefault(b["point"], (b["x"], b["y"]))
            pt_cnt[b["point"]] = pt_cnt.get(b["point"], 0) + 1
        self._points = [
            {"point": p, "x": xy[0], "y": xy[1], "count": pt_cnt[p]}
            for p, xy in sorted(pt_xy.items())
        ]

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self.blocks)

    @property
    def points(self):
        return self._points

    def point_total(self):
        # 用过滤之后实际剩下的测点数，不用文件头里写的值
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        return self.blocks[idx]

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        """返回 (strain, imu)。strain: (N,3) [tick,t_s,raw]；imu: (N,8)。

        缓存是**两个线程共用**的（界面画波形 + 统计页后台算指标），所以
        查缓存 / 写缓存都要加锁：不然后台线程刚判完 `_cache_idx == idx`，
        界面那边就把缓存换成别的块，后台会拿到**别的块的数据**——每块点数
        都一样，长度不报错，指标却全错（10-31 实测：同一公式两次算出的
        SNR 中位 131.5 / 146.1）。解析本身在锁外做，不影响并发速度。
        """
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self.blocks[idx]
        end = self.blocks[idx + 1]["offset"] if idx + 1 < len(self.blocks) else None
        with open(self.path, "rb") as f:
            f.seek(blk["offset"])
            size = (end - blk["offset"]) if end else 65536
            chunk = f.read(max(size, 1024))
        strain, imu = _parse_block_text(chunk.decode("utf-8", "ignore"))
        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        """把某个测点下所有采样的块按顺序拼起来，返回 (strain, imu, samples)。"""
        idxs = [i for i, b in enumerate(self.blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)), np.empty((0,), dtype=int))
        start = self.blocks[idxs[0]]["offset"]
        last = idxs[-1]
        end = (self.blocks[last + 1]["offset"]
               if last + 1 < len(self.blocks) else None)
        with open(self.path, "rb") as f:
            f.seek(start)
            chunk = f.read((end - start) if end else (1 << 30))

        text = chunk.decode("utf-8", "ignore")
        strain_parts, imu_parts, sample_parts = [], [], []
        for line in text.splitlines():
            if line.startswith("#PT"):
                m = _PT_RE.match(line.encode("utf-8", "ignore"))
                sample_parts.append(int(m.group(3)) if m else 0)

        # 按 #PT 切块后逐块解析（保证块间不串行）
        chunks = re.split(r"(?m)^(?=#PT\s)", text)
        for c in chunks:
            if not c.startswith("#PT"):
                continue
            s, im = _parse_block_text(c)
            if s is not None and len(s):
                strain_parts.append(s)
            if im is not None and len(im):
                imu_parts.append(im)
        strain = (np.vstack(strain_parts) if strain_parts
                  else np.empty((0, 3)))
        imu = (np.vstack(imu_parts) if imu_parts else np.empty((0, 8)))
        return strain, imu, np.asarray(sample_parts, dtype=int)

    def close(self):
        self._cache_idx = None
        self._cache_data = None


def _parse_block_text(text):
    """从一块文本里解析出 STRAIN 与 IMU 两个数组。"""
    lines = text.splitlines()
    n = len(lines)
    strain = None
    imu = None
    i = 0
    while i < n:
        line = lines[i]
        if strain is None and line.startswith("STRAIN,"):
            rows = []
            j = i + 1
            while j < n and len(rows) < BLOCK_SAMPLES:
                parts = lines[j].split(",")
                if len(parts) >= 3:
                    try:
                        rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
                    except ValueError:
                        break
                j += 1
            strain = np.asarray(rows, dtype=float)
            i = j
            continue
        if imu is None and line.startswith("IMU,"):
            rows = []
            j = i + 1
            while j < n and len(rows) < BLOCK_SAMPLES:
                parts = lines[j].split(",")
                if len(parts) >= 8:
                    try:
                        rows.append(tuple(float(x) for x in parts[:8]))
                    except ValueError:
                        break
                j += 1
            imu = np.asarray(rows, dtype=float)
            i = j
            continue
        i += 1
    if strain is None:
        strain = np.empty((0, 3))
    if imu is None:
        imu = np.empty((0, 8))
    return strain, imu


# ---------------- 新采集固件（李工）probe 格式 ----------------

def _num_array(text):
    """把 `[1, -2.5, 3]` 解析成 numpy 数组；空 / 非法时返回空数组。"""
    if not text:
        return np.empty(0, dtype=float)
    s = text.strip()
    if not (s.startswith("[") and s.endswith("]")):
        return np.empty(0, dtype=float)
    body = s[1:-1].strip()
    if not body:
        return np.empty(0, dtype=float)
    try:
        return np.array([float(x) for x in body.split(",") if x.strip()],
                        dtype=float)
    except ValueError:
        return np.empty(0, dtype=float)


def _parse_probe_text(text):
    """解析一个 probe 块，返回 (strain, imu, kv)。

    strain: (N,3) [序号, t_s, cs1237]      —— 序号当 tick 用（新格式无硬件 tick）
    imu   : (M,8) [序号, t_s, ax..gz]      —— 没采到 IMU 时为 (0,8)
    """
    kv = {}
    for m in _KV_RE.finditer(text):
        kv.setdefault(m.group(1), m.group(2))

    cs = _num_array(kv.get("cs1237"))
    ct = _num_array(kv.get("cs1237_time"))
    if cs.size:
        if ct.size != cs.size:
            ct = np.arange(cs.size, dtype=float)
        strain = np.column_stack(
            [np.arange(1, cs.size + 1, dtype=float), ct, cs])
    else:
        strain = np.empty((0, 3), dtype=float)

    it = _num_array(kv.get("imu_time"))
    # 长名（accel_x/gyro_z）和短名（ax/ay/az）都试一遍，谁有数据用谁
    chans = []
    for ch in IMU_CHANNELS:
        arr = np.empty(0, dtype=float)
        for key in _PROBE_CHAN_ALIASES[ch]:
            arr = _num_array(kv.get(key))
            if arr.size:
                break
        chans.append(arr)
    m = max([it.size] + [c.size for c in chans])
    if m:
        # 宽松处理：有几个通道给几个通道，缺列 / 短列补 NaN，
        # 不再要求六路齐全——有的块只采到部分通道（比如只有 az）
        cols = []
        for c in chans:
            if c.size == m:
                cols.append(c)
            else:
                col = np.full(m, np.nan)
                col[:c.size] = c
                cols.append(col)
        if it.size != m:
            it = np.arange(m, dtype=float)
        imu = np.column_stack(
            [np.arange(1, m + 1, dtype=float), it] + cols)
    else:
        imu = np.empty((0, 8), dtype=float)

    return strain, imu, kv


def _imu_forward(imu):
    """把 probe 日志的 IMU 数组统一成「旧 → 新」的时间正序。

    现在的固件导出的 `imu_time` 是从采集起点算起的相对时间，数组本身就是
    0 → 最大 的正序（`imu_align_mode: full_capture_end_aligned`），直接画
    即可，**不能再翻转**——一翻六个轴就全成倒序，和应变片方向对不上。

    早期固件是从环形缓冲「最新 → 最旧」倒着导出的，那种文件的时间列会
    递减。这里按时间列的单调性自动判断：只有确实递减时才整段翻转，
    所以新旧固件都能画成正序。

    **时间基准不能改（V44）**：`imu_time` 和 `cs1237_time` 在文件里是同一个
    基准的，这里只许翻转、不许平移。两种 align 模式都验证过：
      · `full_capture_end_aligned` —— 都以「采集起点」为 0，
        imu 0→1.284、cs1237 1.2347→1.2841，应变片落在 IMU 窗口尾巴上；
      · `fifo_print_time` —— 都以「触发时刻」为 0，
        imu −0.3588→+0.0147、cs1237 −0.0494→0，应变片落在窗口最后 49 ms。
    老版本在这里无条件 `t - t.min()` 把 IMU 单独挪到 0 起，`fifo_print_time`
    的文件就两路错开（pres_buf 那份差 0.359 s），框选同步按秒换算过去只剩
    1 个点。只有**开头缺测**（时间列前几个是 NaN）时才挪，免得轴悬空。

    imu 列：[序号, t_s, ax, ay, az, gx, gy, gz]
    """
    if len(imu) < 2:
        return imu
    out = imu.copy()
    t = np.asarray(out[:, 1], dtype=float)
    finite = t[np.isfinite(t)]
    # 时间递减 → 说明是倒着存的，翻转一次；否则保持原样
    if finite.size >= 2 and finite[-1] < finite[0]:
        out = out[::-1].copy()
        t = np.asarray(out[:, 1], dtype=float)
        finite = t[np.isfinite(t)]
    out[:, 0] = np.arange(1, len(out) + 1, dtype=float)
    if finite.size and not np.isfinite(t[0]):
        # 只有开头缺测才把时间轴挪到从 0 起；否则保留文件里的原始基准
        out[:, 1] = t - finite.min()
    return out


class ProbeLog:
    """新固件 probe 日志：索引 + 按需加载。

    对外接口与 `GridLog` 完全一致（points / sample_total / find_block /
    block_meta / load_block / load_point_all），查看器不需要区分格式。
    """

    fmt = "probe"
    strain_name = "应变片"

    def __init__(self, path):
        self.path = path
        self.header = {}
        self.blocks = []
        self._by_ps = {}
        self._points = []
        self._cache_idx = None
        self._cache_data = None
        self._cache_lock = threading.Lock()
        # probe 块里可能只有部分通道（比如只采到 az），打开时扫一遍确定
        self.imu_channels = []
        self.has_strain = False
        self._build_index()

    # ---------------- 索引 ----------------

    def _build_index(self):
        with open(self.path, "rb") as f:
            data = f.read()

        # 用 bytes.find 定位块头，再就地正则解析（比 finditer 全扫快很多）
        starts = []
        pos = 0
        while True:
            i = data.find(_PROBE_MARK, pos)
            if i < 0:
                break
            # 回到行首，保证 _PROBE_RE 的 ^MULTILINE 能命中
            ls = data.rfind(b"\n", 0, i) + 1
            m = _PROBE_RE.match(data, ls)
            if m is None:
                pos = i + len(_PROBE_MARK)
                continue
            rm = _PROBE_RUN_RE.search(m.group(0))
            run = int(rm.group(1)) if rm else 0
            run_total = int(rm.group(2)) if rm else 0
            starts.append((m.start(), m.group(1), m.group(2), run, run_total))
            pos = m.end()

        for i, (s, gx, gy, run, run_total) in enumerate(starts):
            end = starts[i + 1][0] if i + 1 < len(starts) else len(data)
            self.blocks.append({
                "point": 0,
                "point_total": 0,
                "sample": 0,
                "x": float(gx),
                "y": float(gy),
                "z": 0.0,
                "trigger_tick": 0,
                "run": run,
                "run_total": run_total,
                "offset": s,
                "end": end,
            })

        # 这份文件里究竟有哪些通道有数据（有的固件只采 az）。
        # 只扫前 32MB：同一份文件的通道集合基本一致，避免超大文件多花时间。
        head = data[:_CHAN_SCAN_LIMIT]
        have = {m.group(1).decode() for m in _PROBE_CHAN_SCAN.finditer(head)}
        self.imu_channels = [
            ch for ch, aliases in _PROBE_CHAN_ALIASES.items()
            if any(a in have for a in aliases)
        ]
        self.has_strain = bool(_PROBE_STRAIN_SCAN.search(head))

        # ---- 网床块：每次调平结束追加的一段 X,Y,SOURCE,MESH_Z,FIT_Z,ERROR ----
        # 段很小（25 行 ≈ 1.2KB），顺手在这里解析掉，不进按需加载那一套。
        self.mesh_blocks = []
        pos = 0
        while True:
            i = data.find(_MESH_MARK, pos)
            if i < 0:
                break
            ls = data.rfind(b"\n", 0, i) + 1
            # 段头还有 time= / z_offset= 两行（在 mesh_fit_points 上面），
            # 一起切进来，否则 state 栏没有时间可显示
            st = data.rfind(b"\ntime=", 0, i)
            if st >= 0 and i - st < 512:
                ls = st + 1
            # 段尾：下一个 "#####" 分隔行或下一个 probe 块头，都没有就按上限截
            ends = [x for x in (data.find(b"\n#####", i),
                               data.find(_PROBE_MARK, i)) if x > 0]
            end = min(ends) if ends else len(data)
            end = min(max(end, i), i + _MESH_BLOCK_MAX)
            blk = _parse_mesh_block(data[ls:end].decode("utf-8", "ignore"))
            if blk["rows"]:
                self.mesh_blocks.append(blk)
            pos = max(end, i + len(_MESH_MARK))
        del data

        self.dropped = 0

        # 同一坐标 (X,Y) 的多次 run 归为同一个测点
        point_of_xy = {}
        for b in self.blocks:
            key = (round(b["x"], 3), round(b["y"], 3))
            if key not in point_of_xy:
                point_of_xy[key] = len(point_of_xy) + 1
            b["point"] = point_of_xy[key]

        seen = {}
        for b in self.blocks:
            seen[b["point"]] = seen.get(b["point"], 0) + 1
            b["sample"] = seen[b["point"]]
            b["point_total"] = len(point_of_xy)

        # ---- 按测点重排：同一个点的各次采集连续排在一起 ----
        # 文件是「按调平次数」写的：第 1 次调平走遍 25 个点，再写第 2 次……
        # 照文件顺序翻页的话，想看 (5,5) 的第 2 次，得先翻过第一轮的全部点。
        # 按 (测点, 第几次) 排序后，滚轮就变成「一个点一个点地走」：
        # 5,5 的第 1、2、3… 次连着看，看完再进下一个点。
        # 每块的 offset / end 都在建索引时存好了，重排不影响按需读文件。
        self.blocks.sort(key=lambda b: (b["point"], b["sample"]))
        for i, b in enumerate(self.blocks):
            self._by_ps[(b["point"], b["sample"])] = i

        self.runs = sorted({b["run"] for b in self.blocks if b.get("run")})
        self._run_first = {}
        for i, b in enumerate(self.blocks):
            self._run_first.setdefault(b["run"], i)

        pt_xy = {}
        for b in self.blocks:
            pt_xy.setdefault(b["point"], (b["x"], b["y"]))
        self._points = [
            {"point": p, "x": xy[0], "y": xy[1],
             "count": seen.get(p, 0)}
            for p, xy in sorted(pt_xy.items())
        ]

    def first_block_of_run(self, run):
        """该次调平的第一块下标（找不到返回 None）。"""
        return self._run_first.get(run)

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self.blocks)

    @property
    def points(self):
        return self._points

    def point_total(self):
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        return self.blocks[idx]

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        """返回 (strain, imu)，形状与 GridLog 一致（缓存加锁，见 GridLog）。"""
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self.blocks[idx]
        with open(self.path, "rb") as f:
            f.seek(blk["offset"])
            raw = f.read(blk["end"] - blk["offset"])
        strain, imu, _kv = _parse_probe_text(raw.decode("utf-8", "ignore"))
        imu = _imu_forward(imu)
        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        """把某个测点下所有采集块拼起来，返回 (strain, imu, samples)。

        **逐块按各自的 offset/end 读**：文件是按「调平次数」写的，
        同一个测点的块在文件里并不连续（中间夹着别的点），
        从第一块一路读到最后一个字节会把别人的数据也算进来。
        """
        idxs = [i for i, b in enumerate(self.blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)),
                    np.empty((0,), dtype=int))

        strain_parts, imu_parts, samples = [], [], []
        with open(self.path, "rb") as f:
            for i in idxs:
                blk = self.blocks[i]
                off = int(blk["offset"])
                end = int(blk["end"]) if blk.get("end") else None
                f.seek(off)
                raw = f.read((end - off) if end else (1 << 20))
                s, im, _kv = _parse_probe_text(
                    raw.decode("utf-8", "ignore"))
                if s.size:
                    strain_parts.append(s)
                if im.size:
                    imu_parts.append(_imu_forward(im))
                samples.append(int(blk.get("sample") or (len(samples) + 1)))

        strain = (np.vstack(strain_parts) if strain_parts
                  else np.empty((0, 3)))
        imu = (np.vstack(imu_parts) if imu_parts else np.empty((0, 8)))
        return strain, imu, np.asarray(samples, dtype=int)

    def close(self):
        self._cache_idx = None
        self._cache_data = None


def _parse_point_block(raw):
    """解析一条老格式记录，返回单通道数组 (N,3) = [序号, t_s, raw]。

    这一通道（PRES_DATA_CH0_SRC）其实是 IMU 的 az 数据。
    """
    tm = _TIME_RE.search(raw)
    dm = _DATA_RE.search(raw)
    if not tm or not dm:
        return np.empty((0, 3))

    def _nums(text):
        out = []
        for part in text.decode("utf-8", "ignore").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                out.append(float(part))
            except ValueError:
                continue
        return out

    t = _nums(tm.group(1))
    v = _nums(dm.group(1))
    n = min(len(t), len(v))
    if n <= 0:
        return np.empty((0, 3))

    arr = np.empty((n, 3), dtype=float)
    arr[:, 0] = np.arange(1, n + 1, dtype=float)
    arr[:, 1] = t[:n]
    arr[:, 2] = v[:n]
    return arr


class PointLog:
    """老格式日志（POINT 分组 + PRES_DATA_CH0_SRC）：索引 + 按需加载。

    对外接口与 `GridLog` / `ProbeLog` 完全一致。这种格式每条记录只有
    64 点数据、**没有 IMU 六轴**——这一通道其实是 IMU 的 az（界面上
    显示为「IMU az」而不是应变片），所以 `load_block` 返回的 imu 恒为
    空数组 (0, 8)，查看器只显示单通道相关的视图。
    """

    fmt = "point"
    strain_name = "IMU az"

    def __init__(self, path):
        self.path = path
        self.header = {}
        self.blocks = []
        self._by_ps = {}
        self._points = []
        self._cache_idx = None
        self._cache_data = None
        self._cache_lock = threading.Lock()
        # 本格式没有 IMU 六轴，只有一路单通道数据（其实是 IMU az）
        self.imu_channels = []
        self.has_strain = True
        # 采集记录是单点重复测试，没有 run（第几次调平）概念
        self.runs = []
        self._run_first = {}
        self.mesh_blocks = []
        self._build_index()

    def first_block_of_run(self, run):
        return self._run_first.get(run)

    # ---------------- 索引 ----------------

    def _build_index(self):
        with open(self.path, "rb") as f:
            data = f.read()

        # 记录头/分组头的位置全部用 bytes.find 扫（find 走 memchr，比
        # "^...$" 多行正则快一个数量级：50MB / 23000 条 从 0.7s 降到 0.06s）
        rec_pos = []
        i = data.find(_REC_MARK)
        while i >= 0:
            if i == 0 or data[i - 1:i] == b"\n":
                eol = data.find(b"\n", i)
                if eol < 0:
                    eol = len(data)
                rec_pos.append((i, eol))
                i = data.find(_REC_MARK, eol)
            else:
                i = data.find(_REC_MARK, i + len(_REC_MARK))

        heads = []          # [(行首偏移, point, x, y), ...]
        i = data.find(_POINT_MARK)
        while i >= 0:
            ls = data.rfind(b"\n", 0, i) + 1
            m = _POINT_LINE_RE.match(data, ls)
            if m:
                heads.append((ls, int(m.group(1)),
                              float(m.group(2)), float(m.group(3))))
            i = data.find(_POINT_MARK, i + len(_POINT_MARK))

        cur_point, cur_x, cur_y = 1, None, None
        hi = 0
        cnt = {}
        for start, eol in rec_pos:
            while hi < len(heads) and heads[hi][0] < start:
                cur_point, cur_x, cur_y = heads[hi][1], heads[hi][2], heads[hi][3]
                hi += 1
            cnt[cur_point] = cnt.get(cur_point, 0) + 1
            seg = data[start:eol]
            inner = seg[len(_REC_MARK):].rstrip()
            if inner.endswith(_REC_MARK):
                inner = inner[:-len(_REC_MARK)]
            self.blocks.append({
                "point": cur_point,
                "point_total": 0,
                "sample": cnt[cur_point],
                "x": cur_x,
                "y": cur_y,
                "z": None,
                "trigger_tick": None,
                "offset": start,
                "end": None,
                "head": inner.decode("utf-8", "ignore").strip(),
            })
        del data

        self.dropped = 0

        # 每块的结束偏移 = 下一块的起点（最后一块读到文件尾）。
        # 必须在按测点重排之前算：end 跟的是文件里的物理顺序。
        for i, b in enumerate(self.blocks):
            b["end"] = (self.blocks[i + 1]["offset"]
                        if i + 1 < len(self.blocks) else None)

        # ---- 坐标以**记录头自己的 X=/Y=** 为准，分组头只作兜底 ----
        # 以前只认 `=== POINT #N X=.. Y=.. ===` 分组头，于是文件末尾追加的
        # 重测记录（块头写成 `--- 2026-11-30_13-46-19 X=145.000 Y=40.000 ---`，
        # 没有自己的分组头）全部被算成最后一个点的坐标——Y=40 那一整排就
        # 这样并进了 (145,145)，偏移页只看到 16 个点。
        own = []
        for b in self.blocks:
            kv = dict(_KV_PAIR_RE.findall(b.get("head", "")))
            try:
                ox = float(kv["X"]) if "X" in kv else None
                oy = float(kv["Y"]) if "Y" in kv else None
            except (TypeError, ValueError):
                ox = oy = None
            own.append((ox if ox is not None else b.get("x"),
                        oy if oy is not None else b.get("y")))

        kx = _cluster_coords([p[0] for p in own if p[0] is not None])
        ky = _cluster_coords([p[1] for p in own if p[1] is not None])
        for b, (ox, oy) in zip(self.blocks, own):
            b["x_raw"], b["y_raw"] = ox, oy
            if ox is None or oy is None:
                continue
            b["x"] = kx.get(round(float(ox), 3), float(ox))
            b["y"] = ky.get(round(float(oy), 3), float(oy))

        # ---- 测点号：同坐标 = 同一点，按首次出现顺序编号 ----
        pt_of = {}
        cnt2 = {}
        for b in self.blocks:
            x, y = b.get("x"), b.get("y")
            if x is None or y is None:
                # 没有坐标的老日志：沿用分组头给的点号，别把不同点并成一块
                g = b.get("point") or 1
            else:
                key = (round(float(x), 3), round(float(y), 3))
                if key not in pt_of:
                    pt_of[key] = len(pt_of) + 1
                g = pt_of[key]
            b["point"] = g
            cnt2[g] = cnt2.get(g, 0) + 1
            b["sample"] = cnt2[g]

        # ---- 按测点重排：同一点的各次探测连续排在一起 ----
        # 文件是「先把 P1..P16 各跑 500 次，再在末尾追加各点重测记录」，
        # 重排后逐点看、逐点统计才是连续的，`load_point_all` 也才能按块读。
        self.blocks.sort(key=lambda b: (b["point"], b["sample"]))
        for i, b in enumerate(self.blocks):
            self._by_ps[(b["point"], b["sample"])] = i

        pt_xy = {}
        for b in self.blocks:
            pt_xy.setdefault(b["point"], (b["x"], b["y"]))
        total = len(pt_xy)
        for b in self.blocks:
            b["point_total"] = total
        self._points = [
            {"point": p, "x": xy[0] or 0.0, "y": xy[1] or 0.0,
             "count": cnt2.get(p, 0)}
            for p, xy in sorted(pt_xy.items())
        ]

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self.blocks)

    @property
    def points(self):
        return self._points

    def point_total(self):
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        b = self.blocks[idx]
        if "kv" not in b:
            # 记录头里的 trigger_z / bst_pose 等，第一次用到时再解析
            b["kv"] = dict(_KV_PAIR_RE.findall(b.get("head", "")))
            z = b["kv"].get("trigger_z")
            try:
                b["z"] = float(z) if z is not None else None
            except (TypeError, ValueError):
                b["z"] = None
        return b

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        """返回 (strain, imu)；本格式没有 IMU 六轴，imu 恒为空 (0, 8)。
        strain 列里装的其实是 IMU az（见类 docstring）。缓存加锁，见 GridLog。"""
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self.blocks[idx]
        end = blk["end"] if blk["end"] is not None else blk["offset"] + 65536
        with open(self.path, "rb") as f:
            f.seek(blk["offset"])
            raw = f.read(max(1024, end - blk["offset"]))
        strain = _parse_point_block(raw)
        imu = np.empty((0, 8))
        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        """把某个测点下所有记录拼起来，返回 (strain, imu, samples)。

        逐块按 (offset, end) 读，不再「从第一块读到最后一字节」：建索引时
        已按测点重排，同一点的块在数组里连续、在文件里却可能隔开（重测
        记录追加在文件末尾），读一大段会把别的点也读进来。
        """
        idxs = [i for i, b in enumerate(self.blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)),
                    np.empty((0,), dtype=int))
        parts = []
        with open(self.path, "rb") as f:
            for i in idxs:
                b = self.blocks[i]
                end = b["end"]
                if end is None:
                    f.seek(b["offset"])
                    raw = f.read(1 << 20)
                else:
                    f.seek(b["offset"])
                    raw = f.read(max(1024, end - b["offset"]))
                s = _parse_point_block(raw)
                if len(s):
                    parts.append(s)

        strain = np.vstack(parts) if parts else np.empty((0, 3))
        samples = np.asarray([self.blocks[i]["sample"] for i in idxs], dtype=int)
        return strain, np.empty((0, 8)), samples

    def close(self):
        self._cache_idx = None
        self._cache_data = None


# ---------------- 时间查日志（只有时间戳，没有波形） ----------------

# 一行一次触发，形如：
#   run=1/1 sample=1 x=5.000 y=145.000 t_z=138.201076 t_imu=138.326434
#   t_trig=138.827201 imu_after_z_s=0.125358 z_cmd_to_trigger_s=0.626125
_TIMELOG_RE = re.compile(rb"(?m)^[ \t]*run=\S+[ \t]+sample=\d+.*?t_z=")
_TIME_KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([^\s]+)")


class TimeLog:
    """时间查日志：每次触发一行，只有时间戳和固件已经算好的两个差值。

    字段含义（时间单位：秒，同一次采集的 t_z < t_imu < t_trig）：

      t_z      Z 轴收到运动指令的时刻
      t_imu    IMU 收到采集请求的时刻
      t_trig   传感器真正触发的时刻
      imu_after_z_s       = t_imu  - t_z   （指令 → IMU，约 0.10 s，很稳）
      z_cmd_to_trigger_s  = t_trig - t_z   （指令 → 触发，约 0.65 s，含机械行程）

    没有波形，所以 blocks 恒为空；时间页直接读 self.rows，
    不走 GridLog / ProbeLog 那套按块加载的流程。
    """

    fmt = "time"
    strain_name = "时间"

    def __init__(self, path):
        self.path = path
        self.rows = []          # 每行一次触发
        self.points = []        # 按 (x, y) 去重，point 从 1 开始编号
        self.blocks = []
        self.imu_channels = []
        self.has_strain = False
        self.runs = []
        self._parse()

    def _parse(self):
        seen = {}
        try:
            fh = open(self.path, "r", encoding="utf-8", errors="ignore")
        except OSError:
            return
        with fh:
            for line in fh:
                if "t_z=" not in line:
                    continue
                d = dict(_TIME_KV_RE.findall(line))
                try:
                    x = float(d["x"])
                    y = float(d["y"])
                    tz = float(d["t_z"])
                except (KeyError, ValueError):
                    continue
                # 差值优先用文件里写好的；缺了就自己减，保证两列总有值
                try:
                    d_imu = float(d["imu_after_z_s"])
                except (KeyError, ValueError):
                    try:
                        d_imu = float(d["t_imu"]) - tz
                    except (KeyError, ValueError):
                        d_imu = float("nan")
                try:
                    d_trig = float(d["z_cmd_to_trigger_s"])
                except (KeyError, ValueError):
                    try:
                        d_trig = float(d["t_trig"]) - tz
                    except (KeyError, ValueError):
                        d_trig = float("nan")
                key = (x, y)
                if key not in seen:
                    seen[key] = len(seen) + 1
                self.rows.append(dict(
                    run=d.get("run", ""), sample=d.get("sample", ""),
                    x=x, y=y, point=seen[key],
                    t_z=tz,
                    t_imu=float(d.get("t_imu", "nan")),
                    t_trig=float(d.get("t_trig", "nan")),
                    d_imu=d_imu, d_trig=d_trig))
        cnt = {}
        for r in self.rows:
            cnt[(r["x"], r["y"])] = cnt.get((r["x"], r["y"]), 0) + 1
        self.points = [dict(point=p, x=xy[0], y=xy[1], sample_count=cnt[xy])
                       for xy, p in seen.items()]
        self.runs = sorted({r["run"] for r in self.rows if r["run"]})

    def close(self):
        pass


# ---------------- probe 日志的块级时序（时间页也能看） ----------------

# 每块开头几行里有这些键（一行一个，值不换行）：
#   ref_tick: 3872552614
#   ref_time: 32.271272
#   imu_time_range_abs: [-0.358816, 0.014678]
#   imu_samples_logged: 621
_NUMB = rb"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_PROBE_REF_TICK_RE = re.compile(rb"(?m)^ref_tick:[ \t]*(\d+)")
_PROBE_REF_TIME_RE = re.compile(rb"(?m)^ref_time:[ \t]*(" + _NUMB + rb")")
_PROBE_IMU_RANGE_RE = re.compile(
    rb"(?m)^imu_time_range_abs:[ \t]*\[[ \t]*(" + _NUMB + rb")[ \t]*,"
    rb"[ \t]*(" + _NUMB + rb")[ \t]*\]")
_PROBE_NLOG_RE = re.compile(rb"(?m)^imu_samples_logged:[ \t]*(\d+)")
# 新固件（V45）在块头多写了三组「电机 / IMU / 结束」时刻，正好是排查要的两个量：
#   imu_start_tick: 961226148      IMU 开始采集的时刻
#   z_start_tick:   0              Z 轴电机开始动的时刻（现在固件还写 0）
#   end_tick:       0              撞击停止的时刻（同上）
#   dt_z_imu_s:     0.0            = (z_start - imu_start) / freq
#   dt_end_z_s:     0.0            = (end - z_start) / freq
_PROBE_IMU_START_RE = re.compile(rb"(?m)^imu_start_tick:[ \t]*(\d+)")
_PROBE_Z_START_RE = re.compile(rb"(?m)^z_start_tick:[ \t]*(\d+)")
_PROBE_END_TICK_RE = re.compile(rb"(?m)^end_tick:[ \t]*(\d+)")
_PROBE_DT_Z_IMU_RE = re.compile(rb"(?m)^dt_z_imu_s:[ \t]*(" + _NUMB + rb")")
_PROBE_DT_END_Z_RE = re.compile(rb"(?m)^dt_end_z_s:[ \t]*(" + _NUMB + rb")")
# 另一支固件（一号机 / 二号机那批）根本不写 tick，改在块头直接给三个绝对时刻
# 和两个算好的差值，口径与「时间查日志」完全一致：
#   t_z: 119.489789                 Z 轴电机开始动的时刻（秒，MCU 时钟）
#   t_imu: 119.595373               IMU 开始采集的时刻
#   t_trig: 120.34287               撞击被检测到的时刻
#   imu_after_z_s: 0.105585         = t_imu  - t_z
#   z_cmd_to_trigger_s: 0.853081    = t_trig - t_z
_PROBE_T_Z_RE = re.compile(rb"(?m)^t_z:[ \t]*(" + _NUMB + rb")")
_PROBE_T_IMU_RE = re.compile(rb"(?m)^t_imu:[ \t]*(" + _NUMB + rb")")
_PROBE_T_TRIG_RE = re.compile(rb"(?m)^t_trig:[ \t]*(" + _NUMB + rb")")
_PROBE_IAZ_RE = re.compile(rb"(?m)^imu_after_z_s:[ \t]*(" + _NUMB + rb")")
_PROBE_ZCT_RE = re.compile(rb"(?m)^z_cmd_to_trigger_s:[ \t]*(" + _NUMB + rb")")

# 固件 tick：ref_time = ref_tick / 120e6（11-5 的 22 块全对得上），
# 32 位 → 每 2^32/1.2e8 ≈ 35.79 s 回绕一次。
_PROBE_TICK_HZ = 120e6
_TICK_WRAP = 1 << 32


class ProbeTimingLog:
    """把 probe 日志的每块时间戳抽成「时间查」行，给时间页用。

    一个块 = 一次采集。要的是两个「以 Z 轴电机开始动那一刻为起点」的时间差。
    固件有两支，字段不同，这里都认：

    **A. 有绝对时刻的（一号机 / 二号机那批）**
        d_imu  = imu_after_z_s        = t_imu  - t_z
        d_trig = z_cmd_to_trigger_s   = t_trig - t_z

    **B. 只有 tick 的（测试机 / 1号机那批）**
        d_imu  = imu_start_tick - z_start_tick
        d_trig = end_tick       - z_start_tick

    两套口径统一成同一个符号：**正值 = 比 Z 电机开始晚**，所以 IMU 正常
    （电机先动、IMU 后开）是正数，约 0.10~0.13 s。

    另外还留了几个原始量，别的页要用：
        ref_tick            撞击时刻的计数器（cs1237_time 的 0 点）
        ref_time            = ref_tick / 120e6
        d_gap               采集间隔，距上一次采集（回绕安全）
        d_win               IMU 窗口长度，本块实际采了多久

    **注意**：B 支固件的 `z_start_tick` / `end_tick` 现在全写 0（11-5 三份日志
    118/176/58 块全 0），这时两列会是空的 —— 界面上会直接说清楚缺什么，
    别让用户以为算错了。

    行按**文件顺序**排 —— 也就是采集顺序，明细表从上到下就是时间顺序。
    """

    fmt = "probe_time"
    strain_name = "时间"
    time_labels = "probe_time"      # 时间页按这张表换标题（见 TimePanel.LABELS）

    def __init__(self, path, probe=None):
        self.path = path
        self.rows = []
        self.points = []
        self.blocks = []
        self.imu_channels = []
        self.has_strain = False
        self.runs = []
        self.tick_hz = _PROBE_TICK_HZ
        self.wrap_s = _TICK_WRAP / _PROBE_TICK_HZ
        self.missing = []           # 缺哪些块头字段（给界面提示用）
        self._parse(probe)

    def _parse(self, probe=None):
        # 主窗口已经建过索引时直接复用，别为了一张时间表再扫一遍整个文件
        probe = probe if probe is not None else ProbeLog(self.path)
        order = sorted(range(probe.n_blocks),
                       key=lambda i: probe.block_meta(i)["offset"])
        info = []
        with open(self.path, "rb") as f:
            for i in order:
                b = probe.block_meta(i)
                f.seek(int(b["offset"]))
                raw = f.read(max(0, int(b["end"]) - int(b["offset"])))
                tk_ = _PROBE_REF_TICK_RE.search(raw)
                rt = _PROBE_REF_TIME_RE.search(raw)
                ir = _PROBE_IMU_RANGE_RE.search(raw)
                nl = _PROBE_NLOG_RE.search(raw)
                isx = _PROBE_IMU_START_RE.search(raw)
                zs = _PROBE_Z_START_RE.search(raw)
                en = _PROBE_END_TICK_RE.search(raw)
                d1 = _PROBE_DT_Z_IMU_RE.search(raw)
                d2 = _PROBE_DT_END_Z_RE.search(raw)
                tz = _PROBE_T_Z_RE.search(raw)
                ti = _PROBE_T_IMU_RE.search(raw)
                tt = _PROBE_T_TRIG_RE.search(raw)
                ia = _PROBE_IAZ_RE.search(raw)
                zc = _PROBE_ZCT_RE.search(raw)
                info.append(dict(
                    x=b["x"], y=b["y"], point=b.get("point", 0),
                    sample=b.get("sample", 0), run=b.get("run", 0),
                    run_total=b.get("run_total", 0),
                    tick=int(tk_.group(1)) if tk_ else None,
                    ref=float(rt.group(1)) if rt else float("nan"),
                    win=((float(ir.group(2)) - float(ir.group(1)))
                         if ir else float("nan")),
                    n=int(nl.group(1)) if nl else 0,
                    imu_start=int(isx.group(1)) if isx else 0,
                    z_start=int(zs.group(1)) if zs else 0,
                    end=int(en.group(1)) if en else 0,
                    dt_zi=float(d1.group(1)) if d1 else float("nan"),
                    dt_ez=float(d2.group(1)) if d2 else float("nan"),
                    t_z=float(tz.group(1)) if tz else float("nan"),
                    t_imu=float(ti.group(1)) if ti else float("nan"),
                    t_trig=float(tt.group(1)) if tt else float("nan"),
                    iaz=float(ia.group(1)) if ia else float("nan"),
                    zct=float(zc.group(1)) if zc else float("nan"),
                ))

        rate = self._guess_rate(info)
        self.tick_hz = rate
        self.wrap_s = _TICK_WRAP / rate

        prev = None
        t_rel = 0.0
        for it in info:
            if prev is None:
                gap = float("nan")
            elif prev["tick"] is not None and it["tick"] is not None:
                # 按 tick 差算：32 位计数器回绕自动绕回来
                gap = ((it["tick"] - prev["tick"]) % _TICK_WRAP) / rate
            else:
                gap = it["ref"] - prev["ref"]
                if np.isfinite(gap) and gap < 0:
                    gap += self.wrap_s
            if np.isfinite(gap):
                t_rel += gap
            run = it["run"]
            if it["run_total"]:
                run = "%d/%d" % (it["run"], it["run_total"])
            self.rows.append(dict(
                run=run, sample=it["sample"], x=it["x"], y=it["y"],
                point=it["point"],
                # IMU 开始 − Z 电机开始（正 = IMU 比电机晚开）
                d_imu=self._first(
                    self._nz(it["iaz"]),                # 固件算好的
                    self._sub(it["t_imu"], it["t_z"]),  # 两个绝对时刻
                    self._span(it["imu_start"], it["z_start"],
                               it["dt_zi"], rate)),
                # 撞击段 = 撞击停止 − Z 电机开始
                d_trig=self._first(
                    self._nz(it["zct"]),
                    self._sub(it["t_trig"], it["t_z"]),
                    self._span(it["end"], it["z_start"],
                               it["dt_ez"], rate)),
                d_gap=gap, d_win=it["win"],
                t_rel=t_rel, ref=it["ref"], n=it["n"],
                t_z=it["t_z"], t_imu=it["t_imu"], t_trig=it["t_trig"]))
            prev = it

        # 缺字段统计：整份文件一个数都算不出来才提示（个别块缺不吵）
        if not any(np.isfinite(r["d_imu"]) for r in self.rows):
            self.missing.append("imu_start_tick / t_imu")
        if not any(np.isfinite(r["d_trig"]) for r in self.rows):
            self.missing.append("end_tick / t_trig")

        seen = {}
        for r in self.rows:
            seen.setdefault((r["x"], r["y"]), r["point"])
        cnt = {}
        for r in self.rows:
            cnt[(r["x"], r["y"])] = cnt.get((r["x"], r["y"]), 0) + 1
        self.points = [dict(point=p, x=xy[0], y=xy[1], count=cnt[xy])
                       for xy, p in seen.items()]
        self.runs = sorted({r["run"] for r in self.rows if r["run"]})

    @staticmethod
    def _first(*vals):
        """按顺序取第一个「有数的」候选值，全没有就 NaN。"""
        for v in vals:
            try:
                if v is not None and np.isfinite(v):
                    return float(v)
            except (TypeError, ValueError):
                pass
        return float("nan")

    @staticmethod
    def _nz(v):
        """固件写的「算好的秒数」：0 一律当没采到（0.0 是占位，不是真值）。"""
        try:
            if v is not None and np.isfinite(v) and abs(v) > 1e-12:
                return float(v)
        except (TypeError, ValueError):
            pass
        return float("nan")

    @staticmethod
    def _sub(a, b):
        """a − b；任一不是数就 NaN（别让 NaN 参与运算后变成 0）。"""
        try:
            if np.isfinite(a) and np.isfinite(b):
                return float(a) - float(b)
        except (TypeError, ValueError):
            pass
        return float("nan")

    @staticmethod
    def _span(a, b, secs, rate):
        """a − b（秒）。优先用 tick 差自己算，tick 为 0 才退回固件的 `dt_*_s`。

        **为什么 tick 优先**：`dt_*_s` 本来就是固件拿 tick 算出来的，精度一样；
        而两支固件对 `dt_z_imu_s` 的符号定义不一致（一支是 z − imu、一支是
        imu − z），自己算才保证全程序一个口径。ticks 是 32 位、120 MHz，
        差值可能跨回绕，所以先取模再按「超过半圈就是负数」折回来。
        任一时刻是 0（固件没写）就给 NaN —— 0 在这里表示「没采到」，
        不是「第 0 个 tick」。
        """
        try:
            ai = int(a or 0)
            bi = int(b or 0)
        except (TypeError, ValueError):
            ai = bi = 0
        if ai and bi:
            d = (ai - bi) % _TICK_WRAP
            if d > (_TICK_WRAP >> 1):
                d -= _TICK_WRAP
            return d / float(rate or _PROBE_TICK_HZ)
        try:
            if secs is not None and np.isfinite(secs) and abs(secs) > 1e-12:
                return float(secs)
        except (TypeError, ValueError):
            pass
        return float("nan")

    @staticmethod
    def _guess_rate(info):
        """用「tick 差 / ref_time 差」反推 tick 频率；反推不出来就用 120 MHz。

        只取 ref_time 确实变大了的相邻对（变小说明跨过回绕，比值不可信）。
        """
        rs = []
        for a, b in zip(info, info[1:]):
            if a["tick"] is None or b["tick"] is None:
                continue
            dr = b["ref"] - a["ref"]
            if not (0.2 < dr < 30.0):
                continue
            dt = (b["tick"] - a["tick"]) % _TICK_WRAP
            if dt <= 0:
                continue
            r = dt / dr
            if 1e5 < r < 1e9:
                rs.append(r)
        if not rs:
            return _PROBE_TICK_HZ
        return float(np.median(rs))

    def close(self):
        pass


def parse_probe_timing(src):
    """把 probe 日志（路径或 ProbeLog）转成时间页能用的 ProbeTimingLog。

    解析失败（文件读不动 / 不是 probe 格式）就返回一个空表，
    时间页会显示「没有时间戳」的提示，不会抛异常。
    """
    try:
        if isinstance(src, ProbeLog):
            return ProbeTimingLog(src.path, probe=src)
        return ProbeTimingLog(src)
    except (OSError, ValueError, AttributeError):
        return _empty_timing(src)


def _empty_timing(src):
    obj = ProbeTimingLog.__new__(ProbeTimingLog)
    obj.path = src.path if isinstance(src, ProbeLog) else str(src)
    obj.rows, obj.points, obj.blocks = [], [], []
    obj.imu_channels, obj.has_strain, obj.runs = [], False, []
    obj.tick_hz, obj.wrap_s = _PROBE_TICK_HZ, _TICK_WRAP / _PROBE_TICK_HZ
    obj.missing = []
    return obj


def merge_probe_timing(paths, limit=80):
    """把多个 probe 文件的时序拼成一张表（间隔只在各自文件内部算）。

    文件夹模式（FolderLog）用：它对外是一张合并索引，但块级时间戳得回每个
    文件里读，所以这里逐个文件抽一遍再按文件顺序接起来。
    文件太多只取前 limit 个 —— 时间页是看趋势的，不是做全量统计的。
    """
    paths = [p for p in (paths or [])][:limit]
    out = _empty_timing(paths[0] if paths else "")
    rows = []
    miss = set()
    for p in paths:
        try:
            tl = ProbeTimingLog(p)
        except (OSError, ValueError):
            continue
        rows.extend(tl.rows)
        miss.update(getattr(tl, "missing", None) or ())
    if not rows:
        return out
    out.rows = rows
    out.missing = [k for k in ("imu_start_tick / t_imu", "end_tick / t_trig")
                   if k in miss]
    seen = {}
    for r in rows:
        seen.setdefault((r["x"], r["y"]), len(seen) + 1)
    cnt = {}
    for r in rows:
        cnt[(r["x"], r["y"])] = cnt.get((r["x"], r["y"]), 0) + 1
    out.points = [dict(point=p, x=xy[0], y=xy[1], count=cnt[xy])
                  for xy, p in seen.items()]
    out.runs = sorted({r["run"] for r in rows if r["run"]})
    return out


def load_log(path, probe=65536):
    """按文件头自动选解析器：时间查日志 -> TimeLog，probe 日志 -> ProbeLog，
    POINT/PRES_DATA 老格式 -> PointLog，其余 -> GridLog。"""
    try:
        with open(path, "rb") as f:
            head = f.read(probe)
    except OSError:
        head = b""
    if _TIMELOG_RE.search(head) is not None:
        return TimeLog(path)
    if _PROBE_RE.search(head) is not None or b"probe at X=" in head:
        return ProbeLog(path)
    if _POINT_HEAD_RE.search(head) is not None or b"PRES_DATA_CH0_SRC=" in head:
        return PointLog(path)
    return GridLog(path)


# ============================================================
# 2. 主查看窗口
# ============================================================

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
                 anchor="w", font=("Microsoft YaHei", 8),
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
                          bg=row["bg"], font=("Microsoft YaHei", 9),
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


class GridViewerWindow(tk.Toplevel):
    """IMU 六轴 + 应变片 查看窗口（标签页：波形 / 数据表 / 统计 / 计算 / 频谱）。"""

    def __init__(self, master, path=None):
        # 真正要画图了才导入 matplotlib（启动时只弹对话框，不等它）
        ensure_mpl()
        super().__init__(master)
        self.title(f"{APP_TITLE}")

        self.log = None
        self.cur_idx = 0
        self.cur_point = 1
        self.cur_sample = 1
        self.calc_panel = None
        self.spec_panel = None
        self._folder_busy = False       # 正在读文件夹（索引还没建完）
        self._folder_alive = True       # False = 用户按 Esc 取消
        self._folder_q = None
        self._folder_total = 1
        self._folder_prev_label = "未打开文件"
        self._suppress = False
        self.view_mode = "all"                  # 'all' / 'strain' / 'ax'..'gz'
        self._view_items = list(VIEW_ITEMS)     # 当前格式可用的查看项（随格式变化）
        self._avail_imu = list(IMU_CHANNELS)    # 本文件实际有数据的 IMU 通道
        self._has_strain = True                 # 本文件是否有单通道（应变片/az）数据
        self._calc_excluded = set()             # 不参与统计计算的测点号
        self.reverse_var = tk.BooleanVar(value=False)   # 倒序显示
        # V34：原来的「纵轴固定 / 横轴固定」勾选框和整批扫描（_ylim_*）已删——
        # 有了手填坐标范围（V32）之后它们是多余的：想定轴就填上下限，
        # 不填就每块自动缩放（轴贴合本块，波形最饱满）。

        # 手动坐标范围（V32）：直接填上下限，填了就按填的画；留空 = 自动。
        # 四个输入框里的文字是唯一真源，不额外存一份数值（改了立刻生效）。
        self.xlim_lo_var = tk.StringVar(value="")
        self.xlim_hi_var = tk.StringVar(value="")
        self.ylim_lo_var = tk.StringVar(value="")
        self.ylim_hi_var = tk.StringVar(value="")
        # Y 范围按通道分开存：{"全部": (lo, hi), "az": (lo, hi), …, "strain": …}。
        # 输入框里显示的是「当前下拉选中的那一格」，切目标时先存再读。
        self._ylim_map = {}
        self.lim_ch_var = tk.StringVar(value="全部通道")
        self._lim_last_key = "全部"     # 上一格是谁：切下拉时要把值存回去
        self._lim_job = None           # 打字防抖
        self._lim_hint = None          # 行尾那句提示（填错时改成红字说明）
        self.sel_time = None           # 选中时段 (t_lo, t_hi)，频谱页按它切片
        self.sel_idx = None            # 同一时段的点号区间 (i0, i1)（1 起，正序）
        self._sel_src_n = 0            # 做选择时那条序列有多少点（兜底比对用）
        self._sel_state = None         # 拖动中：(时间列, 点数, 起点时刻, 起点 idx)
        self._sel_last = None         # 拖动中最后落到第几个点（画布外松手兜底用）
        self._sel_ax = None            # 拖动开始时的坐标轴（各轴点数不同，别跨轴）
        self._cur_imu_t = None         # 当前块 IMU 时间列（框选换算用）
        self._cur_strain_t = None      # 当前块单通道时间列
        self._short_fig = False     # 图很矮（小窗口）时用更紧的排版
        self._tick_fs = 8           # 子图刻度字号

        self._setup_style()
        self._build_toolbar()
        self._build_body()

        # 按屏幕自适应尺寸并居中
        fit_geometry(self, 1420, 960, min_w=960, min_h=620)

        self._bind_keys()

        if path:
            self.after(50, lambda: self.open_path(path))

    # ---------------- 样式 ----------------

    def _setup_style(self):
        setup_ttk_style()

    # ---------------- 工具栏 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ================= 第 1 行：文件 / 导出 =================
        self._row1 = row1 = tk.Frame(bar, background=BAR_BG)
        row1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        b_dir = ttk.Button(row1, text="打开目录", command=self._pick_dir_list,
                           width=13, style="GV.TButton")
        b_dir.pack(side=tk.LEFT)
        ToolTip(b_dir,
                "选一个大文件夹，左侧按子文件夹分级列出里面的日志。\n"
                "点中哪个文件就直接算哪个文件（波形 / 频谱 / 计算页\n"
                "跟着刷新，不用再点「计算此文件」）。\n"
                "点文件夹节点再按「计算此文件夹」= 整批一起算，\n"
                "不合并文件，相同坐标归到同一个测点。")

        self._sep(row1)
        b_exp = ttk.Button(row1, text="导出 CSV", command=self.export_current,
                           width=13, style="GV.TButton")
        b_exp.pack(side=tk.LEFT)
        ToolTip(b_exp,
                "导出某一个坐标点的全部时域数据。\n"
                "先选通道，再选测点，每次采集按时间接在一起。")

        b_rep = ttk.Button(row1, text="导出报告", command=self._export_report,
                           width=13, style="GV.TButton")
        b_rep.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(b_rep,
                "只导出「当前所在页签」的数据，生成一份 HTML 报告：\n"
                "  · 停在统计页 → 热点图 + 汇总表 + 逐次明细\n"
                "  · 停在计算页 → 表达式曲线 + 数值摘要\n"
                "  · 停在频谱页 → 幅值谱 / 主峰表\n"
                "  · 停在偏移页 → 明细 + 偏差 + 各点达标判定 + 探点热点图\n"
                "  · 停在波形 / 数据表 / 拐点 / 时间 / 网床 / 筛选页\n"
                "    → 该页当前的图 + 表格\n"
                "\n"
                "图片以 base64 内嵌，导出来是单个 .html，可以直接发人。")

        # 文件信息紧跟按钮后面，不再占满整行（避免中间留一大段空白）
        self.file_var = tk.StringVar(value="未打开文件")
        self.file_label = tk.Label(
            row1, textvariable=self.file_var, background=BAR_BG,
            foreground="#666666", font=("Microsoft YaHei", 9), anchor="w")
        self.file_label.pack(side=tk.LEFT, padx=(12, 0))

        # ================= 第 2 行：测点 / 采样 / 调平 / 翻页 =================
        self._row2 = row2 = tk.Frame(bar, background=BAR_BG)
        row2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))

        ttk.Label(row2, text="测点：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.point_menu = PointDrop(row2, on_pick=self._on_point_selected,
                                    on_exclude=self._on_point_exclude)
        self.point_menu.pack(side=tk.LEFT, padx=(0, 4))

        self._sep(row2)
        ttk.Label(row2, text="采样：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        ttk.Button(row2, text="◀", command=self.prev_block,
                   width=3, style="GV.TButton").pack(side=tk.LEFT, padx=2)
        self.sample_var = tk.StringVar(value="1")
        self.sample_spin = ttk.Spinbox(row2, from_=1, to=1, width=7,
                                       textvariable=self.sample_var,
                                       command=self._on_sample_spin)
        self.sample_spin.pack(side=tk.LEFT, padx=2)
        self.sample_spin.bind("<Return>", lambda e: self._on_sample_spin())
        ttk.Button(row2, text="▶", command=self.next_block,
                   width=3, style="GV.TButton").pack(side=tk.LEFT, padx=2)

        # 调平次数：只有带 run 参数的 probe 文件才有（网格/采集记录是单点重复测试）
        self._sep(row2)
        ttk.Label(row2, text="调平：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.run_var = tk.StringVar(value="第 1 次")
        self.run_combo = ttk.Combobox(row2, textvariable=self.run_var,
                                      width=12, state="disabled")
        self.run_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.run_combo.bind("<<ComboboxSelected>>", self._on_run_selected)

        self._sep(row2)
        ttk.Button(row2, text="◀◀ 上一测点", command=self.prev_point,
                   width=12, style="GV.TButton").pack(side=tk.LEFT, padx=2)
        ttk.Button(row2, text="下一测点 ▶▶", command=self.next_point,
                   width=12, style="GV.TButton").pack(side=tk.LEFT, padx=2)

        # 全局位置：第几条 / 共几条。滚轮、方向键、◀▶ 翻的就是这个序号，
        # 它会跨测点一直数下去，不受「采样」范围限制。
        self.pos_var = tk.StringVar(value="")
        self.pos_label = tk.Label(row2, textvariable=self.pos_var,
                                  background=BAR_BG, foreground="#888888",
                                  font=("Microsoft YaHei", 9))
        self.pos_label.pack(side=tk.RIGHT, padx=(8, 4))
        ToolTip(self.pos_label,
                "当前是全部数据里的第几条（跨测点连续编号），\n"
                "后面跟着「测点 N 第几次/共几次」。\n"
                "块是按测点分组的：同一个点的各次采集连在一起，\n"
                "滚轮上下滚 / ←→ / ◀▶ 依次看完这个点的每一次，\n"
                "翻到最后一条才进下一个测点。\n"
                "按住 Ctrl 再滚轮，一次跳 10 条。")

    @staticmethod
    def _sep(parent):
        """工具栏分组之间的竖线。"""
        return ttk.Separator(parent, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

    # ---------------- 主体（标签页：波形 / 数据表 / 统计 / 计算 / 频谱） ----------------

    def _build_body(self):
        wrap = tk.Frame(self)
        wrap.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._build_dirbar(wrap)
        nb = ttk.Notebook(wrap)
        nb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.nb = nb

        # ---- 波形 ----
        self.page_wave = tk.Frame(nb, bg="#ffffff")
        nb.add(self.page_wave, text="  波形  ")
        self._build_view_bar(self.page_wave)
        self._wave_chart = tk.Frame(self.page_wave, bg="#ffffff")
        self._wave_chart.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._make_chart(self._wave_chart)
        self.imu_live = None        # 实时采集面板（第一次点「实时采集」才建）

        # ---- 数据表 ----
        self.page_table = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_table, text="  数据表  ")
        self._make_tables(self.page_table)

        # ---- 统计 ----
        self.page_stat = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_stat, text="  统计  ")
        self._make_stats(self.page_stat)

        # ---- 计算（第一次切到这个标签才建，省启动时间） ----
        self.page_calc = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_calc, text="  计算  ")
        self.calc_panel = None

        # ---- 拐点（应变片：去基线 → 平方 → T/H/L → 归一化 → 旋转 → 取谷） ----
        self.page_knee = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_knee, text="  拐点  ")
        self.knee_panel = None

        # ---- 频谱（同样惰性创建） ----
        self.page_spec = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_spec, text="  频谱  ")
        self.spec_panel = None

        # ---- 时间（时间查日志：热床图 + 每次触发的明细，惰性创建） ----
        self.page_time = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_time, text="  时间  ")
        self.time_panel = None

        # ---- 网床（每次调平结束的 25 点结果：实测面 + 拟合面，惰性创建） ----
        self.page_mesh = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_mesh, text="  网床  ")
        self.mesh_panel = None

        # ---- 筛选（按 az 末段上升斜率剔掉撞得不干脆的块，惰性创建） ----
        self.page_filter = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_filter, text="  筛选  ")
        self.filter_panel = None


        # ---- 偏移（块头 bst_zoft 等数值：逐点看中位数 / 极差，惰性创建） ----
        self.page_bst = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_bst, text="  偏移  ")
        self.bst_panel = None

        # ---- 设备配置（读写工程 sdkconfig + WSL 构建烧写，惰性创建） ----
        self.page_dev = tk.Frame(nb, bg="#f5f5f5")
        nb.add(self.page_dev, text="  设备配置  ")
        self.imu_dev = None

        nb.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _build_dirbar(self, parent):
        """左侧：按子文件夹分级列出日志，再选择算一个文件或某一级。"""
        side = tk.Frame(parent, width=280, bg="#f3f3f3")
        side.pack(side=tk.LEFT, fill=tk.Y)
        side.pack_propagate(False)
        self._dir_folder = ""
        self._dir_nodes = {}
        self._dir_job = None            # 选中文件的防抖句柄

        self.dir_var = tk.StringVar(value="未选择目录")
        tk.Label(side, textvariable=self.dir_var, bg="#f3f3f3", fg="#555555",
                 font=("Microsoft YaHei", 8), anchor="w", justify="left",
                 wraplength=260).pack(fill=tk.X, padx=8, pady=(8, 4))

        foot = tk.Frame(side, bg="#f3f3f3")
        foot.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=8)
        b_sel = ttk.Button(foot, text="计算选中的文件",
                           command=self._calc_dir_file, style="GV.TButton")
        b_sel.pack(fill=tk.X)
        ToolTip(b_sel,
                "算左边选中的文件。\n"
                "按住 Ctrl（或 Shift）可以一次选多个文件，\n"
                "选中后会自动按「一批」算：\n"
                "坐标相同的块归成同一个测点的不同次采集，\n"
                "统计页一次就出这几份日志合起来的结论。")
        b_dir = ttk.Button(foot, text="计算此文件夹",
                           command=self._calc_dir_folder, style="GV.TButton")
        b_dir.pack(fill=tk.X, pady=(4, 0))

        box = tk.Frame(side, bg="#f3f3f3")
        box.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=(0, 4))
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        style = ttk.Style()
        style.configure("Dir.Treeview", font=("Microsoft YaHei", 9),
                        rowheight=22)
        self.dir_tree = ttk.Treeview(box, show="tree",
                                     selectmode="extended",   # 支持 Ctrl 多选
                                     style="Dir.Treeview")
        self.dir_tree.column("#0", width=420, minwidth=160, stretch=True)
        sbv = ttk.Scrollbar(box, orient="vertical", command=self.dir_tree.yview)
        sbh = ttk.Scrollbar(box, orient="horizontal",
                            command=self.dir_tree.xview)
        self.dir_tree.configure(yscrollcommand=sbv.set, xscrollcommand=sbh.set)
        self.dir_tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.dir_tree.bind("<Double-1>", self._on_dir_tree_open)
        # 选中即算：点中哪个文件就直接解析、出波形 / 频谱 / 计算曲线，
        # 不用再点「计算此文件」，也不用再点计算页的「绘图」
        self.dir_tree.bind("<<TreeviewSelect>>", self._on_dir_tree_select)

    def _pick_dir_list(self):
        """只列出目录里的日志，不立刻开始算。"""
        init = self._dir_folder or None
        try:
            folder = filedialog.askdirectory(
                title="选择日志目录", parent=self,
                initialdir=init, mustexist=True)
        except tk.TclError:
            folder = filedialog.askdirectory(title="选择日志目录", parent=self)
        if not folder:
            return
        try:
            items = scan_log_folder(folder)
        except OSError as e:
            messagebox.showerror("错误", f"扫描文件夹失败：\n{e}", parent=self)
            return
        self._dir_folder = folder
        self._fill_dir_tree(items)
        name = os.path.basename(os.path.abspath(folder)) or folder
        if items:
            self.dir_var.set(f"{name}　·　{len(items)} 个文件")
        else:
            self.dir_var.set(f"{name}　·　没有 .log / .txt")

    def _fill_dir_tree(self, items):
        """按相对路径逐级建树。文件夹是父节点，日志是叶子。"""
        tree = self.dir_tree
        tree.delete(*tree.get_children())
        self._dir_nodes = {}
        folders = {}

        def ensure_dir(rel):
            rel = rel.replace("\\", "/").strip("/")
            if not rel:
                return ""
            if rel in folders:
                return folders[rel]
            parent_rel, _, name = rel.rpartition("/")
            parent = ensure_dir(parent_rel)
            iid = "dir:" + rel
            tree.insert(parent, "end", iid=iid, text=name, open=False)
            folders[rel] = iid
            self._dir_nodes[iid] = {
                "kind": "dir",
                "path": os.path.join(self._dir_folder,
                                     rel.replace("/", os.sep)),
            }
            return iid

        for it in items:
            rel = it["rel"].replace("\\", "/")
            parent_rel, _, name = rel.rpartition("/")
            parent = ensure_dir(parent_rel)
            iid = "file:" + rel
            tree.insert(parent, "end", iid=iid, text=name)
            self._dir_nodes[iid] = {
                "kind": "file",
                "path": it["path"],
                "dir": os.path.dirname(it["path"]),
            }
        for child in tree.get_children(""):
            tree.item(child, open=True)

    def _dir_selected(self):
        sel = self.dir_tree.selection()
        if not sel:
            return None
        return self._dir_nodes.get(sel[0])

    def _dir_selected_files(self):
        """当前选中的所有**文件**节点（按树里的顺序）。

        Ctrl / Shift 多选时 `selection()` 里会有好几个 iid，文件夹节点忽略。
        """
        out = []
        for iid in self.dir_tree.selection():
            node = self._dir_nodes.get(iid)
            if node and node["kind"] == "file" and node.get("path"):
                out.append(node["path"])
        return out

    def _on_dir_tree_open(self, _event=None):
        node = self._dir_selected()
        if node and node["kind"] == "file":
            self.open_path(node["path"])

    def _on_dir_tree_select(self, _event=None):
        """左侧目录里选中哪个文件，就直接算哪个文件。

        加 150 ms 防抖：按住方向键连翻时只算最后停下的那一个，
        不会把一路上扫过的文件全解析一遍（大文件解析要几百毫秒）。
        Ctrl / Shift 多选了几个文件时，把它们当成**一批**一起算
        （同「打开文件夹」：按 (X, Y) 归并测点，统计页一次出整批结论），
        多选时防抖放长到 320 ms —— 一次 Ctrl 连点会连着触发好几次选中事件。
        """
        files = self._dir_selected_files()
        if not files:
            return
        if self._dir_job:
            try:
                self.after_cancel(self._dir_job)
            except tk.TclError:
                pass
        if len(files) == 1:
            self._dir_job = self.after(
                150, lambda p=files[0]: self._open_dir_file(p))
        else:
            self._dir_job = self.after(
                320, lambda ps=files: self._open_dir_files(ps))

    def _open_dir_file(self, path):
        """目录里选中文件后真正打开它；已经开着同一个文件就不重复解析。"""
        self._dir_job = None
        if getattr(self, "_folder_busy", False):
            return
        cur = getattr(self.log, "path", None)
        try:
            if cur and os.path.abspath(cur) == os.path.abspath(path):
                return
        except (OSError, ValueError):
            pass
        self.open_path(path)

    def _open_dir_files(self, paths):
        """Ctrl 多选的几个文件：当成一批一起算。

        已经开着同一批（顺序无关）就不重复解析，免得来回点选中时反复读盘。
        """
        self._dir_job = None
        if getattr(self, "_folder_busy", False):
            return
        paths = [p for p in paths if p and os.path.isfile(p)]
        if not paths:
            return
        if len(paths) == 1:
            self._open_dir_file(paths[0])
            return
        cur = getattr(self.log, "paths", None)
        if cur:
            try:
                if (sorted(os.path.abspath(p) for p in cur)
                        == sorted(os.path.abspath(p) for p in paths)):
                    return
            except (OSError, ValueError):
                pass
        self.open_files_together(paths)

    def _calc_dir_file(self):
        if not self._dir_folder:
            messagebox.showinfo("提示", "请先打开目录", parent=self)
            return
        files = self._dir_selected_files()
        if not files:
            messagebox.showinfo("提示", "请先在左侧选一个文件", parent=self)
            return
        if len(files) > 1:
            self._open_dir_files(files)
            return
        self.open_path(files[0])

    def _calc_dir_folder(self):
        if not self._dir_folder:
            messagebox.showinfo("提示", "请先打开目录", parent=self)
            return
        node = self._dir_selected()
        if not node:
            folder = self._dir_folder
        elif node["kind"] == "dir":
            folder = node["path"]
        else:
            folder = node["dir"]
        self.open_folder_path(folder)

    def _build_view_bar(self, parent):
        """波形页顶部：查看模式。"""
        bar = tk.Frame(parent, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)
        self._view_bar = bar

        ttk.Label(bar, text="查看：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT,
                                                    padx=(8, 0), pady=4)
        self.view_var = tk.StringVar(value=VIEW_LABEL[self.view_mode])
        self.view_combo = ttk.Combobox(bar, textvariable=self.view_var,
                                       width=14, state="readonly",
                                       values=[v for _, v in VIEW_ITEMS])
        self.view_combo.pack(side=tk.LEFT, padx=4, pady=4)
        self.view_combo.bind("<<ComboboxSelected>>", self._on_view_change)

        # 倒序显示：手动把波形左右翻转（只影响显示，不改数据本身）
        self.rev_chk = ttk.Checkbutton(
            bar, text="倒序显示", variable=self.reverse_var,
            command=self._on_reverse_toggle)
        self.rev_chk.pack(side=tk.LEFT, padx=(16, 0))
        ToolTip(self.rev_chk,
                "把波形左右翻转显示（点序号仍从 1 递增）。\n"
                "只影响显示，不改变数据本身；\n"
                "正常情况不用勾，数据已经是时间正序。")

        # ---- 实时采集：不打开日志，直接接收设备推流画六轴 ----
        self._live_on = False
        self.btn_live = ttk.Button(bar, text="实时采集", width=10,
                                   style="GV.TButton", command=self._toggle_live)
        self.btn_live.pack(side=tk.LEFT, padx=(14, 0))
        ToolTip(self.btn_live,
                "不用打开日志文件，直接接收设备推流，在这一页实时画六轴波形。\n"
                "支持 Wi-Fi UDP / USB 串口 / 模拟数据三种来源；\n"
                "再点一次（或点页内的「退出实时」）回到文件回放。")

        # V34：「纵轴固定 / 横轴固定」勾选框已删。
        # 想定轴用下面的「坐标范围」行手填上下限，不填就是每块自动缩放。

        # ---- 框选时段（给频谱页截取分析范围用）----
        # 提示语和按钮都贴右：窗口窄（最小 960）时被挤掉的是那句提示，
        # 「清除截取」按钮不会被挤到看不见。
        self.sel_var = tk.StringVar(value="")
        b_clearsel = ttk.Button(bar, text="清除截取", width=9,
                                style="GV.TButton", command=self._sel_clear)
        b_clearsel.pack(side=tk.RIGHT, padx=(6, 8))
        ToolTip(b_clearsel,
                "取消框选的时段。\n"
                "框选方法：在下面任意一条波形上按住鼠标左键横向拖动，\n"
                "松开即选中这一段；只点一下（不拖）也能取消。\n"
                "选好后去「频谱」页，勾上「只分析选中时段」即可。")
        self._sel_lbl = tk.Label(bar, textvariable=self.sel_var, background=BAR_BG,
                                 foreground="#8a5a00", anchor="e",
                                 font=("Microsoft YaHei", 9))
        self._sel_lbl.pack(side=tk.RIGHT, padx=(16, 4))
        self._sel_update_label()

        self.view_hint = ttk.Label(bar, text="", style="GVInfo.TLabel",
                                   anchor="e")
        self.view_hint.pack(side=tk.RIGHT, padx=8)

        self._build_lim_row(parent)

    # ---------------- 手动坐标范围（V32，V34 起 Y 可按通道分别填） ----------------

    LIM_ALL = "全部通道"

    def _build_lim_row(self, parent):
        """波形页第二行：先选「Y 作用于哪个通道」，再填 X / Y 的上下限。

        用户口径：「我直接填 xy 上下限就好了，不要你自适应了」，
        后来又说「坐标范围前面有个下拉框，可以固定某一个数据的上下界」——
        所以 Y 不再是六路共用一对数：下拉选哪个通道就填哪个通道的，
        每个通道各存一份，切来切去不互相覆盖。
        """
        row = tk.Frame(parent, background=BAR_BG)
        row.pack(side=tk.TOP, fill=tk.X)
        self._lim_row = row

        def lab(text, pad=(8, 0), fg=None):
            w = tk.Label(row, text=text, background=BAR_BG,
                         foreground=fg or "#333",
                         font=("Microsoft YaHei", 9))
            w.pack(side=tk.LEFT, padx=pad)
            return w

        def ent(var, tip):
            e = ttk.Entry(row, textvariable=var, width=7,
                          font=("Consolas", 9))
            e.pack(side=tk.LEFT, padx=(2, 0))
            e.bind("<Return>", self._lim_apply_now)
            e.bind("<FocusOut>", self._lim_apply_now)
            e.bind("<KeyRelease>", self._lim_changed)
            ToolTip(e, tip)
            return e

        lab("坐标范围", pad=(8, 0))
        # Y 的作用目标：全部通道 / 某一轴 / 应变片
        self.lim_ch_combo = ttk.Combobox(
            row, textvariable=self.lim_ch_var, width=8, state="readonly",
            values=self._lim_targets())
        self.lim_ch_combo.pack(side=tk.LEFT, padx=(6, 0))
        self.lim_ch_combo.bind("<<ComboboxSelected>>", self._lim_on_target)
        ToolTip(self.lim_ch_combo,
                "Y 的上下限作用在哪个通道上。\n"
                "选「全部通道」= 六路 IMU + 应变片共用这一对（和以前一样）；\n"
                "选某一轴（AZ / AY …）= 只改那一路的纵轴，其余照样自动；\n"
                "每个通道各存一份，来回切换不会互相覆盖。\n"
                "X（点序号）与通道无关，一直是全局的。")
        lab("X", pad=(10, 0), fg="#1f5f8b")
        ent(self.xlim_lo_var, "横轴下限（点序号）。留空 = 自动。\n"
                              "上下限都填了才生效；填反了自动忽略。")
        lab("~", pad=(3, 0))
        ent(self.xlim_hi_var, "横轴上限（点序号）。留空 = 自动。")
        lab("Y", pad=(14, 0), fg="#8b1f1f")
        ent(self.ylim_lo_var, "纵轴下限（数值）。留空 = 自动。\n"
                              "只作用于左边下拉选中的那个通道。")
        lab("~", pad=(3, 0))
        ent(self.ylim_hi_var, "纵轴上限（数值）。留空 = 自动。")

        b = ttk.Button(row, text="清空", width=5, style="GV.TButton",
                       command=self._lim_clear)
        b.pack(side=tk.LEFT, padx=(10, 0))
        ToolTip(b, "所有通道的 X / Y 范围全部清空，回到自动缩放。")

        self._lim_hint = tk.Label(row, text="留空 = 自动", background=BAR_BG,
                                  foreground="#777777",
                                  font=("Microsoft YaHei", 9))
        self._lim_hint.pack(side=tk.LEFT, padx=(10, 0))

    # ---- Y 范围的作用目标（下拉框） ----

    def _lim_targets(self):
        """下拉里的选项：全部通道 + 本文件实际有的通道。"""
        vals = [self.LIM_ALL]
        for ch in (getattr(self, "_avail_imu", None) or IMU_CHANNELS):
            vals.append(ch.upper())
        if getattr(self, "_has_strain", True):
            vals.append("应变片")
        return vals

    def _lim_target_key(self, label=None):
        """下拉文字 → 内部键（"全部" / "az" / … / "strain"）。"""
        s = str(label if label is not None else self.lim_ch_var.get()).strip()
        if not s or s == self.LIM_ALL:
            return "全部"
        if s == "应变片":
            return "strain"
        return s.lower()

    def _lim_refresh_targets(self):
        """换文件后通道变了：下拉选项跟着换，选中的那个不在了就回到「全部」。"""
        cb = getattr(self, "lim_ch_combo", None)
        if cb is None:
            return
        vals = self._lim_targets()
        try:
            cb.configure(values=vals)
            if str(self.lim_ch_var.get()) not in vals:
                self.lim_ch_var.set(self.LIM_ALL)
                self._lim_last_key = "全部"
                lo, hi = self._ylim_map.get("全部", (None, None))
                self.ylim_lo_var.set("" if lo is None else f"{lo:g}")
                self.ylim_hi_var.set("" if hi is None else f"{hi:g}")
        except (tk.TclError, AttributeError):
            pass

    def _lim_save(self, key):
        """把输入框里的两个数存进 key 那一格（填错 / 留空就删掉这格）。"""
        y0 = self._lim_val(self.ylim_lo_var)
        y1 = self._lim_val(self.ylim_hi_var)
        if y0 is not None and y1 is not None and y1 > y0:
            self._ylim_map[key] = (y0, y1)
        else:
            self._ylim_map.pop(key, None)

    def _lim_sync(self):
        """输入框里正在编辑的值先落盘到「上一次选中的那一格」。"""
        self._lim_save(getattr(self, "_lim_last_key", "全部"))

    def _lim_on_target(self, _event=None):
        """切换 Y 的作用目标：先把当前输入存好，再把这个通道的值读出来。"""
        self._lim_save(getattr(self, "_lim_last_key", "全部"))
        key = self._lim_target_key()
        self._lim_last_key = key
        lo, hi = self._ylim_map.get(key, (None, None))
        self.ylim_lo_var.set("" if lo is None else f"{lo:g}")
        self.ylim_hi_var.set("" if hi is None else f"{hi:g}")
        self._lim_update_hint()
        if self.log is not None:
            self.refresh(keep_sel=True)

    @staticmethod
    def _lim_val(var):
        """输入框里的一个数；空 / 非数字返回 None。"""
        try:
            s = str(var.get()).strip()
        except (AttributeError, tk.TclError):
            return None
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None

    def _manual_lims(self):
        """返回 (x, y)：x 是全局横轴，y 是**当前选中目标**的纵轴；没有就 None。"""
        self._lim_sync()
        x0 = self._lim_val(self.xlim_lo_var)
        x1 = self._lim_val(self.xlim_hi_var)
        x = (x0, x1) if (x0 is not None and x1 is not None and x1 > x0) else None
        return x, self._ylim_map.get(self._lim_target_key())

    def _manual_ylim(self, ch):
        """某个通道手填的纵轴范围：先找它自己那份，再退到「全部通道」。"""
        self._lim_sync()
        key = "strain" if ch == "strain" else ch
        y = self._ylim_map.get(key)
        if y:
            return y
        return self._ylim_map.get("全部")

    def _lim_changed(self, _event=None):
        """打字时防抖重画（别每敲一个字符就整图重绘）。"""
        if self._lim_job:
            try:
                self.after_cancel(self._lim_job)
            except tk.TclError:
                pass
        self._lim_job = self.after(450, self._lim_apply_now)

    def _lim_apply_now(self, _event=None):
        """回车 / 失焦 / 防抖到点：按当前输入重画。"""
        if self._lim_job:
            try:
                self.after_cancel(self._lim_job)
            except tk.TclError:
                pass
            self._lim_job = None
        self._lim_sync()
        self._lim_update_hint()
        if self.log is not None:
            self.refresh(keep_sel=True)

    def _lim_clear(self):
        for v in (self.xlim_lo_var, self.xlim_hi_var,
                  self.ylim_lo_var, self.ylim_hi_var):
            v.set("")
        self._ylim_map.clear()
        self._lim_apply_now()

    def _lim_update_hint(self):
        """行尾提示：填了就说按手填画、作用在哪个通道；填错了说清哪里不对。"""
        if self._lim_hint is None:
            return
        x, y = self._manual_lims()
        x0 = self._lim_val(self.xlim_lo_var)
        x1 = self._lim_val(self.xlim_hi_var)
        y0 = self._lim_val(self.ylim_lo_var)
        y1 = self._lim_val(self.ylim_hi_var)
        tgt = str(self.lim_ch_var.get()) or self.LIM_ALL
        msg, color = "留空 = 自动", "#777777"
        bad = []
        if x0 is not None and x1 is not None and x1 <= x0:
            bad.append("X 上限要大于下限")
        if y0 is not None and y1 is not None and y1 <= y0:
            bad.append("Y 上限要大于下限")
        if bad:
            msg, color = "；".join(bad), "#b00020"
        elif x and y:
            msg, color = f"X 手填 · Y 只作用于{tgt}", "#0a7a2f"
        elif x:
            msg, color = "X 按手填，Y 自动", "#0a7a2f"
        elif y:
            msg, color = f"{tgt} 的 Y 按手填，其余自动", "#0a7a2f"
        try:
            self._lim_hint.configure(text=msg, foreground=color)
        except tk.TclError:
            pass

    def _apply_manual(self, ax, x, y):
        """把手填的上下限盖到这张子图上（最后一步，压过自动缩放）。"""
        if y:
            ax.set_ylim(*y)
        if x:
            ax.set_xlim(*x)

    def _note_out_of_range(self, ax, lo, hi, y):
        """手填的 Y 把整条波形挡在框外时写一句提示，免得以为图坏了。"""
        if not y or not (np.isfinite(lo) and np.isfinite(hi)):
            return
        if hi < y[0] or lo > y[1]:
            ax.text(0.5, 0.5, f"波形在填的范围外（{lo:.0f} ~ {hi:.0f}）",
                    ha="center", va="center", transform=ax.transAxes,
                    fontsize=9, color="#999999")

    def _on_tab_changed(self, _event=None):
        try:
            cur = str(self.nb.select())
        except tk.TclError:
            return
        # 离开「设备配置」页就把串口还回去：那边只是在线改参数用，
        # 没必要一直占着 COM 口（实时采集、usbipd 都要用）。
        dev = getattr(self, "imu_dev", None)
        if dev is not None and cur != str(self.page_dev) and dev.link is not None:
            try:
                dev._disconnect()
            except Exception:              # noqa: BLE001
                pass
        if cur == str(self.page_calc):
            self._ensure_calc()
        elif cur == str(self.page_knee):
            existed = self.knee_panel is not None
            self._ensure_knee()
            # 拐点页吃的是「计算」页当前那条表达式，用户很可能刚在那边改过
            # 公式再切回来，所以每次切到这里都重算一次（首次创建时自己会算）
            if existed and self.knee_panel is not None:
                try:
                    self.knee_panel.plot()
                except Exception:              # noqa: BLE001
                    pass
        elif cur == str(self.page_spec):
            self._ensure_spec()
        elif cur == str(self.page_time):
            self._ensure_time()
        elif cur == str(self.page_mesh):
            self._ensure_mesh()
            if self.mesh_panel is not None:
                try:
                    self.mesh_panel.on_show()
                except Exception:              # noqa: BLE001
                    pass
        elif cur == str(self.page_filter):
            self._ensure_filter()
            if self.filter_panel is not None:
                try:
                    self.filter_panel.on_show()
                except Exception:              # noqa: BLE001
                    pass
        elif cur == str(self.page_bst):
            self._ensure_bst()
            if self.bst_panel is not None:
                try:
                    self.bst_panel.on_show()
                except Exception:              # noqa: BLE001
                    pass
        elif cur == str(self.page_stat):
            self._stat_on_show()
        elif cur == str(self.page_dev):
            self._ensure_imu_dev()
        elif cur == str(self.page_wave):
            # 隐藏再显示后 matplotlib 画布可能变空白，重画一次
            try:
                self.canvas.draw_idle()
            except Exception:   # noqa: BLE001
                pass

    # ---------------- 实时采集 / 设备配置 ----------------

    def _ensure_imu_dev(self):
        """惰性创建「设备配置」页。"""
        if self.imu_dev is not None:
            # 已经建过：每次切回来重新读一遍 sdkconfig，避免界面显示的还是
            # 上次的快照（用户在 WSL 里改过文件、或另一处写入过配置）。
            self.imu_dev._load_config(silent=True)
            return self.imu_dev
        self.imu_dev = ImuDevicePanel(self.page_dev, self)
        self.imu_dev.pack(fill=tk.BOTH, expand=True)
        return self.imu_dev

    def _toggle_live(self):
        """波形页：文件回放 ⇄ 实时采集（六轴直接画在这一页）。"""
        if self._live_on:
            self._live_off()
            return
        if self.imu_live is None:
            self.imu_live = ImuLivePanel(self.page_wave, self,
                                         on_exit=self._live_off)
        else:
            # 面板只建一次，但 sdkconfig 可能被改过（用户直接编辑、或设备配置页
            # 写入过）。每次进实时模式重新同步一次 ODR / 量程，否则界面会一直
            # 用第一次读到的旧值，波形数值和帧率都会对不上。
            if not self.imu_live.collecting:
                self.imu_live._preset_from_project()
        self._live_on = True
        for w in (self._view_bar, self._lim_row, self._wave_chart):
            try:
                w.pack_forget()
            except Exception:               # noqa: BLE001
                pass
        self.imu_live.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.btn_live.configure(text="退出实时")

    def _live_off(self):
        if self.imu_live is not None:
            try:
                self.imu_live._stop()
            except Exception:               # noqa: BLE001
                pass
            self.imu_live.pack_forget()
        self._live_on = False
        # 按原顺序重新铺回去：查看栏 → 坐标范围栏 → 文件波形图
        self._view_bar.pack(side=tk.TOP, fill=tk.X)
        self._lim_row.pack(side=tk.TOP, fill=tk.X)
        self._wave_chart.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.btn_live.configure(text="实时采集")
        try:
            self.canvas.draw_idle()
        except Exception:                   # noqa: BLE001
            pass

    def destroy(self):
        for p in (getattr(self, "imu_live", None),
                  getattr(self, "imu_dev", None)):
            if p is not None:
                try:
                    p.shutdown()
                except Exception:           # noqa: BLE001
                    pass
        super().destroy()

    def _ensure_calc(self):
        """惰性创建计算面板。"""
        if self.calc_panel is not None:
            return
        self.calc_panel = CalcPanel(self.page_calc, self)
        self.calc_panel.pack(fill=tk.BOTH, expand=True)

    def _ensure_knee(self):
        """惰性创建拐点面板。"""
        if self.knee_panel is not None:
            return
        self.knee_panel = KneePanel(self.page_knee, self)
        self.knee_panel.pack(fill=tk.BOTH, expand=True)

    def _ensure_spec(self):
        """惰性创建频谱面板。"""
        if self.spec_panel is not None:
            return
        self.spec_panel = SpectrumPanel(self.page_spec, self)
        self.spec_panel.pack(fill=tk.BOTH, expand=True)

    def _ensure_time(self):
        """惰性创建时间面板（时间查日志）。"""
        if self.time_panel is not None:
            return
        self.time_panel = TimePanel(self.page_time, self)
        self.time_panel.pack(fill=tk.BOTH, expand=True)

    def _ensure_mesh(self):
        """惰性创建网床面板。"""
        if self.mesh_panel is not None:
            return
        self.mesh_panel = MeshPanel(self.page_mesh, self)
        self.mesh_panel.pack(fill=tk.BOTH, expand=True)

    def _ensure_filter(self):
        """惰性创建筛选面板。"""
        if self.filter_panel is not None:
            return
        self.filter_panel = FilterPanel(self.page_filter, self)
        self.filter_panel.pack(fill=tk.BOTH, expand=True)

    def _ensure_bst(self):
        """惰性创建偏移面板。"""
        if self.bst_panel is not None:
            return
        self.bst_panel = BstPanel(self.page_bst, self)
        self.bst_panel.pack(fill=tk.BOTH, expand=True)

    def _make_chart(self, area):
        self.fig = Figure(figsize=(12.5, 8.2), dpi=100)

        # 工具栏贴底，画布占满剩余
        tb_frame = tk.Frame(area)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.canvas = FigureCanvasTkAgg(self.fig, master=area)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.mpl_toolbar = NavigationToolbar2Tk(self.canvas, tb_frame)
        self.mpl_toolbar.update()

        # 画布尺寸跟随页面。
        #
        # 这里必须用 add="+" 追加绑定，不能直接 bind 覆盖：
        # matplotlib 自己在画布的 <Configure> 上绑了 resize()，它做两件事——
        #   1) 按新像素尺寸重设 Figure；
        #   2) 把真正贴在画布上的那张位图（_tkphoto）也改成同样大小。
        # 一旦把它覆盖掉，第 2 步就再也不会执行，位图永远停在初始尺寸
        # （1250x820 这种），窗口一放大，图就只显示左上角那一块，
        # 右边一列子图和底部应变片被裁掉 —— 也就是"最大化后少了一节"。
        cv = self.canvas.get_tk_widget()
        cv.bind("<Configure>", self._on_chart_resize, add="+")
        self._last_cv_size = None

        # 滚轮翻条不在画布上单独绑，改绑在整个窗口上（见 _bind_keys），
        # 这样波形 / 数据表 / 统计 / 计算 / 频谱 五页都能用滚轮翻。

        # ---- 框选时段：在波形上按住左键拖一段，频谱页可只算这一段 ----
        # 走 matplotlib 的事件系统（拿得到 inaxes / xdata），不用 tk 的
        # <Button-1>——那边给的是 tk.Event，没有坐标轴和数值坐标。
        # 工具栏在缩放/平移时 _sel_press 自己会退让，不抢它的左键。
        self.canvas.mpl_connect("button_press_event", self._sel_press)
        self.canvas.mpl_connect("motion_notify_event", self._sel_drag)
        self.canvas.mpl_connect("button_release_event", self._sel_release)
        # 兜底：拖到画布外面松开时 matplotlib 收不到 release，用 tk 这层收尾
        cv.bind("<ButtonRelease-1>", self._sel_release_outside, add="+")

        self._rebuild_axes()

        # 高分屏（125% / 150% 缩放）下，第一次 <Configure> 可能发生在
        # matplotlib 拿到 DPI 比例之前，算出来的 Figure 会比画布大 1.25 倍；
        # 等窗口真正显示出来后再对齐一次，保证首屏就不被裁。
        cv.bind("<Map>", lambda e: self.after(80, self._sync_canvas), add="+")
        self.after(120, self._sync_canvas)

    def _on_chart_resize(self, event):
        """画布尺寸变化后重排子图边距。

        Figure 尺寸与位图尺寸由 matplotlib 自己的 <Configure> 处理
        （用 add="+" 绑定，排在它后面执行），这里只负责边距，
        不要再手工 set_size_inches，否则两者会打架。
        """
        w, h = event.width, event.height
        if w < 120 or h < 80:
            return
        if (w, h) == self._last_cv_size:
            return
        self._last_cv_size = (w, h)
        # 重排子图间距，让新尺寸下标题/刻度不被切
        self._wave_adjust()
        if self.log is None:
            return          # 还没数据，先不画（省掉一次空图全量绘制）
        try:
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass

    def _sync_canvas(self):
        """让 Figure / 位图与画布当前尺寸对齐，并按新高度重排边距。"""
        if not sync_canvas_size(self.canvas):
            return
        try:
            self._last_cv_size = (self.canvas.get_tk_widget().winfo_width(),
                                  self.canvas.get_tk_widget().winfo_height())
        except tk.TclError:
            pass
        self._wave_adjust()
        if self.log is None:
            return          # 还没数据，先不画
        try:
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass

    def _wave_adjust(self):
        """按当前查看模式 + 图表高度设子图边距。

        小窗口（图很矮）时：
          - top 收紧，否则总标题会和第一行子图标题叠在一起；
          - hspace 放大，否则上一行的 x 轴刻度会压到下一行的标题；
          - 刻度字号调小，让 6+1 个子图不至于糊成一团。
        """
        try:
            fig_h = self.fig.get_size_inches()[1]
        except Exception:   # noqa: BLE001
            fig_h = 8.0
        self._short_fig = fig_h < 5.6
        rows = getattr(self, "_n_rows", 4)
        top = 0.845 if self._short_fig else 0.90
        hspace = self._hspace_for(rows, self._short_fig)
        self._tick_fs = 7 if self._short_fig else 8
        if self.view_mode == "all" and getattr(self, "_gridspec", None) is not None:
            # 注意：用 GridSpec 建出来的子图，间距由 **GridSpec 自己**的
            # hspace/top/bottom 决定，`fig.subplots_adjust()` 对它无效。
            gs = self._gridspec
            gs.update(left=0.055, right=0.985, top=top, bottom=0.085,
                      hspace=hspace, wspace=0.22)
        else:
            self.fig.subplots_adjust(left=0.07, right=0.985, top=top,
                                     bottom=0.09)

    def _rebuild_axes(self):
        """按当前查看模式重建子图。

        「全览」按本文件实际有数据的通道动态排行列——有多少画多少：
          1 个通道 → 一行（跨满宽）
          n 个通道 → 两列若干行，奇数时最后一个跨两列
          有单通道数据（应变片 / IMU az）→ 最后整行
        """
        self.fig.clear()
        self.imu_axes = {}
        self.ax_strain = None
        self.ax_single = None
        self._gridspec = None
        self._n_rows = 1

        imu = list(self._avail_imu) if self._avail_imu else []
        if self.view_mode != "all" or (not imu and not self._has_strain):
            self.ax_single = self.fig.add_subplot(111)
            return

        n = len(imu)
        rows = (n + 1) // 2 + (1 if self._has_strain else 0)
        self._n_rows = max(1, rows)

        fig_h = self.fig.get_size_inches()[1]
        short = fig_h < 5.6
        top = 0.845 if short else 0.90
        hspace = self._hspace_for(rows, short)
        height_ratios = [1.0] * rows
        if self._has_strain:
            height_ratios[-1] = 1.2

        gs = GridSpec(rows, 2, figure=self.fig,
                      height_ratios=height_ratios,
                      left=0.055, right=0.985, top=top,
                      bottom=0.085, hspace=hspace, wspace=0.24)
        self._gridspec = gs
        for k, ch in enumerate(imu):
            if n % 2 == 1 and k == n - 1:
                self.imu_axes[ch] = self.fig.add_subplot(gs[(n + 1) // 2 - 1, :])
            else:
                r, c = divmod(k, 2)
                self.imu_axes[ch] = self.fig.add_subplot(gs[r, c])
        if self._has_strain:
            self.ax_strain = self.fig.add_subplot(gs[rows - 1, :])

    @staticmethod
    def _hspace_for(rows, short):
        """子图行间距：行越少越紧凑；图很矮时要放大，否则刻度压到下一行标题。"""
        if short:
            return 0.95
        if rows >= 4:
            return 0.62
        if rows == 3:
            return 0.45
        return 0.34

    def _on_view_change(self, _event=None):
        """切换「六轴全览 / 单通道」后重建子图并重画。"""
        label_of = {v: k for k, v in self._view_items}
        self.view_mode = label_of.get(self.view_var.get(), "all")
        self._rebuild_axes()
        self.refresh(keep_sel=True)      # 还是同一块数据，选区继续有效

    def _on_reverse_toggle(self):
        """勾选 / 取消「倒序显示」后重画（波形与表格行序一起翻转）。"""
        if self.log is None:
            return
        self.refresh(keep_sel=True)      # 只是显示翻转，选区不变

    def _series(self, y):
        """返回绘图用的 y；勾选「倒序」时整体翻转（x 仍从 1 递增）。"""
        arr = np.asarray(y, dtype=float)
        if self.reverse_var.get():
            return arr[::-1]
        return arr

    # ---------------- 坐标轴范围（V34 起只留自动 + 手填两档） ----------------
    # 原「纵轴/横轴固定」的勾选回调、后台扫描（_ylim_start/_ylim_worker/_ylim_poll）、
    # _fixed_ylim / _fixed_xmax / _scan_scope_text 已随勾选框一起删除。
    # 留白规则不变：数据占画面 90%，两边各留 5%。

    @staticmethod
    def _pad_for(span, ratio=0.05):
        """留白量：让留白各占**画面**的 ratio（数据占 1-2*ratio）。

        `span` 是数据跨度。画面宽 = span + 2*pad，要求 pad/画面 = ratio，
        解得 pad = span*ratio/(1-2*ratio)。ratio=5% → span/18。
        """
        return max(1.0, span) * ratio / (1.0 - 2.0 * ratio)

    def _xlim_for(self, kind, n):
        """横轴右界（点序号）：本块点数。"""
        return self._x_range_for(kind, n)[2]

    def _x_range_for(self, kind, n):
        """横轴左右界：按本块点数，两边各留 5% 画面。

        kind 参数保留（历史签名），横轴现在只看本块——
        想固定横轴用「坐标范围」行手填。
        返回 (x0, x1, base)：base 是「数据到第几个点」，画轴标题时要用。
        """
        pad = self._pad_for(n - 1)
        return 1.0 - pad, n + pad, n

    @staticmethod
    def _xlabel_text(n, base):
        """横轴标题：现在恒为 1~n（base 保留是为了兼容旧签名）。"""
        return f"点序号 (1~{n})"

    # ---------------- 框选时段（截取一段给频谱页分析） ----------------

    def _sel_axes(self):
        """当前查看模式下可以框选的坐标轴列表。"""
        if self.view_mode == "all":
            axes = list(self.imu_axes.values())
            if self.ax_strain is not None:
                axes.append(self.ax_strain)
        else:
            axes = [self.ax_single] if self.ax_single is not None else []
        return [a for a in axes if a is not None]

    def _sel_axis_time(self, ax):
        """坐标轴对应序列的 (时间列, 点数)。"""
        if self.view_mode == "all":
            t = (self._cur_strain_t
                 if (self.ax_strain is not None and ax is self.ax_strain)
                 else self._cur_imu_t)
        else:
            t = (self._cur_strain_t if self.view_mode == "strain"
                 else self._cur_imu_t)
        if t is None:
            return None, 0
        return np.asarray(t, dtype=float), int(len(t))

    def _mpl_busy(self):
        """matplotlib 工具栏正在缩放/平移时，不抢它的左键。"""
        try:
            return bool(getattr(self.mpl_toolbar, "mode", ""))
        except (AttributeError, tk.TclError):
            return False

    def _x_to_idx(self, x, n):
        """把鼠标处的横坐标（点号 1..n）换算成**数据正序**的 1 起点点号。"""
        try:
            i = int(round(float(x)))
        except (TypeError, ValueError):
            return None
        i = min(max(i, 1), max(n, 1))
        if self.reverse_var.get():
            i = n + 1 - i          # 倒序显示时 x 与数据顺序相反
        return i

    def _sel_press(self, event):
        if (self.log is None or self._sel_state is not None
                or self._mpl_busy() or event is None or event.inaxes is None):
            return
        if event.inaxes not in self._sel_axes():
            return
        t, n = self._sel_axis_time(event.inaxes)
        if t is None or n < 2 or not np.all(np.diff(t) >= 0):
            return                      # 没有可靠时间列就不框选
        i0 = self._x_to_idx(event.xdata, n)
        if i0 is None:
            return
        self._sel_ax = event.inaxes     # 拖动只能在这一条上进行（各轴点数不同）
        self._sel_last = i0
        self._sel_state = (t, n, float(t[i0 - 1]), i0)

    def _sel_same_series(self, ax):
        """ax 是否和开始拖动的那条序列是同一套（用点数判断）。

        六轴子图点数一样、时间轴也一样，可以从 az 拖到 ay 再松手；
        应变片子图点数不同（64 vs 近千），拖过去就不认，免得选区乱跳。
        """
        if self._sel_ax is None or ax is None:
            return False
        if ax is self._sel_ax:
            return True
        try:
            return (self._sel_axis_time(ax)[1]
                    == self._sel_axis_time(self._sel_ax)[1])
        except (AttributeError, TypeError):
            return False

    def _sel_drag(self, event):
        if self._sel_state is None or event is None or event.inaxes is None:
            return
        t, n, _t0, _i0 = self._sel_state
        if not self._sel_same_series(event.inaxes):
            return
        i1 = self._x_to_idx(event.xdata, n)
        if i1 is None:
            return
        self._sel_last = i1          # 记一下，拖出画布后按它收尾
        self._sel_apply(i1, t, n)

    def _sel_apply(self, i1, t, n):
        """按当前拖到第 i1 点刷新选区、底色和标签。

        t / n 是开始拖动那条序列的时间列和点数：拖动过程中和松手收尾
        都可能用到它，所以显式传进来，不依赖中间被清掉的状态。
        """
        if self._sel_state is None or i1 is None or t is None or n is None:
            return
        _t0, _n, t0, i0 = self._sel_state
        t1 = float(t[i1 - 1])
        self.sel_time = (min(t0, t1), max(t0, t1))
        self.sel_idx = (min(i0, i1), max(i0, i1))
        self._sel_src_n = n
        self._sel_draw()
        self._sel_update_label()
        try:
            self.canvas.draw_idle()
        except Exception:                   # noqa: BLE001
            pass

    def _sel_finish(self, i1):
        """松开鼠标：定下选区（拖得太短就当取消）。

        阈值取 8 个采样点：手抖点一下通常只偏几个点，不算框选；
        频谱那边也要求至少 8 点才值得算。
        """
        if self._sel_state is None:
            return
        t, n, t0, i0 = self._sel_state
        if i1 is None:
            # 松手的位置不在坐标轴上（拖到子图之间的空白/画布外），
            # 按最后拖到的那个点定，别把已经拖出来的选区丢了
            i1 = self._sel_last
        if i1 is None or abs(i1 - i0) < 8:
            self._sel_state = None
            self._sel_clear()
            return
        # 松手点可能比最后一次拖动还远，按松手点再定一次型
        self._sel_apply(i1, t, n)
        self._sel_state = None
        self._sel_notify_spec()

    def _sel_release(self, event):
        """matplotlib 的松开（鼠标还在画布内）。"""
        if self._sel_state is None:
            return
        _t, n, _t0, _i0 = self._sel_state
        i1 = None
        if event is not None and self._sel_same_series(event.inaxes):
            i1 = self._x_to_idx(event.xdata, n)
        self._sel_finish(i1)

    def _sel_release_outside(self, _event=None):
        """tk 层的松开兜底：鼠标拖到画布外面才松手时用。"""
        if self._sel_state is not None:
            self._sel_finish(self._sel_last)

    def _sel_clear(self):
        """取消框选。"""
        had = self.sel_time is not None or self._sel_state is not None
        self._sel_state = None
        self._sel_ax = None
        self._sel_last = None
        self.sel_time = None
        self.sel_idx = None
        self._sel_src_n = 0
        self._sel_draw()
        self._sel_update_label()
        try:
            if had:
                self.canvas.draw_idle()
        except tk.TclError:
            pass
        self._sel_notify_spec()

    def _sel_draw(self):
        """给当前选中的时段在各子图上铺一块底色。

        选区按「时刻」存，这里再按每条序列自己的时间列换算成点号，
        所以应变片（64 点）和 IMU（近千点）上的高亮是同一段时间。
        倒序显示时同步左右镜像。
        """
        for ax in self._sel_axes():
            for p in list(ax.patches):
                if getattr(p, "_gv_sel", False):
                    p.remove()
        if self.sel_time is None and self.sel_idx is None:
            return
        for ax in self._sel_axes():
            t, n = self._sel_axis_time(ax)
            if n < 1:
                continue
            a = b = None
            if self.sel_time is not None and t is not None:
                lo = int(np.searchsorted(t, self.sel_time[0] - 1e-9, "left"))
                hi = int(np.searchsorted(t, self.sel_time[1] + 1e-9, "right"))
                if hi > lo:
                    a, b = lo + 1, min(hi, n)      # 1 起点闭区间
            elif (self.sel_idx is not None
                    and n == self._sel_src_n):     # 没有时间列时按点号兜底
                a, b = sorted(self.sel_idx)
            if a is None:
                continue
            if self.reverse_var.get():
                a, b = n + 1 - b, n + 1 - a
            p = ax.axvspan(a - 0.5, b + 0.5, color=SEL_BAND, alpha=0.32,
                           zorder=0.5, linewidth=0)
            p._gv_sel = True

    def _sel_update_label(self):
        """更新波形页顶部的选区说明。"""
        try:
            if self.sel_time is None:
                self.sel_var.set("未截取：在波形上按住左键拖一段，"
                                 "频谱就只算这一段")
            else:
                d = (self.sel_time[1] - self.sel_time[0]) * 1000.0
                self.sel_var.set(f"已选 {self.sel_time[0]:.3f} ~ "
                                 f"{self.sel_time[1]:.3f} s（{d:.0f} ms）")
        except tk.TclError:
            pass

    def _sel_notify_spec(self):
        """选区变化后同步频谱页 / 计算页的「只分析选中时段」。

        两个页面都勾着这一项时，框选完就立刻重算；没在当前页的只改勾选状态，
        等切过去时自己会重画（频谱页的 plot 在切页时触发，计算页靠
        「自动刷新」）。
        """
        sp = self.spec_panel
        if sp is not None:
            try:
                sp.sel_only_var.set(self.sel_time is not None)
            except (AttributeError, tk.TclError):
                pass
            try:
                if str(self.nb.select()) == str(self.page_spec):
                    sp.plot()
            except (tk.TclError, AttributeError):
                pass
        cp = self.calc_panel
        if cp is not None:
            try:
                on_calc = str(self.nb.select()) == str(self.page_calc)
                if on_calc and cp.follow_var.get():
                    cp.plot()
            except (tk.TclError, AttributeError):
                pass

    def _make_tables(self, page):
        """数据表页：左 IMU 六轴明细、右应变片明细，并排显示。"""
        body = tk.Frame(page, bg="#f5f5f5")
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        # --- 左：IMU ---
        self.imu_wrap = tk.Frame(body, bg="#f5f5f5")
        tk.Label(self.imu_wrap, text="IMU 六轴明细", bg="#f5f5f5",
                 font=("Microsoft YaHei", 9, "bold"),
                 anchor="w").pack(side=tk.TOP, fill=tk.X, pady=(0, 2))
        box = tk.Frame(self.imu_wrap, bg="#f5f5f5")
        box.pack(fill=tk.BOTH, expand=True)

        cols = ("idx", "tick", "t_s") + tuple(IMU_CHANNELS)
        self.tree_imu = ttk.Treeview(box, columns=cols, show="headings",
                                     height=6)
        for cid, text, w in (("idx", "点", 46), ("tick", "tick", 96),
                             ("t_s", "t_s", 88)):
            self.tree_imu.heading(cid, text=text)
            self.tree_imu.column(cid, width=w, anchor="center", stretch=False)
        for ch in IMU_CHANNELS:
            self.tree_imu.heading(ch, text=ch)
            self.tree_imu.column(ch, width=64, anchor="center", stretch=False)
        sb1 = ttk.Scrollbar(box, orient="vertical",
                            command=self.tree_imu.yview)
        self.tree_imu.configure(yscrollcommand=sb1.set)
        self.tree_imu.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb1.pack(side=tk.RIGHT, fill=tk.Y)

        # --- 右：应变片 / IMU az（PointLog）---
        self.strain_wrap = tk.Frame(body, bg="#f5f5f5")
        self._strain_title_lbl = tk.Label(
            self.strain_wrap, text="应变片明细", bg="#f5f5f5",
            font=("Microsoft YaHei", 9, "bold"), anchor="w")
        self._strain_title_lbl.pack(side=tk.TOP, fill=tk.X, pady=(0, 2))
        box2 = tk.Frame(self.strain_wrap, bg="#f5f5f5")
        box2.pack(fill=tk.BOTH, expand=True)

        cols2 = ("idx", "tick", "t_s", "raw")
        self.tree_strain = ttk.Treeview(box2, columns=cols2,
                                        show="headings", height=6)
        for cid, text, w in (("idx", "点", 56), ("tick", "tick", 120),
                             ("t_s", "t_s", 110), ("raw", "raw 原始值", 130)):
            self.tree_strain.heading(cid, text=text)
            self.tree_strain.column(cid, width=w, anchor="center",
                                    stretch=False)
        sb2 = ttk.Scrollbar(box2, orient="vertical",
                            command=self.tree_strain.yview)
        self.tree_strain.configure(yscrollcommand=sb2.set)
        self.tree_strain.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb2.pack(side=tk.RIGHT, fill=tk.Y)

        # 默认两者都显示；没有 IMU 通道时只留右表（见 _apply_channel_layout）
        self.imu_wrap.pack(side=tk.LEFT, fill=tk.BOTH, expand=True,
                           padx=(0, 6))
        self.strain_wrap.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._imu_visible = True

    def _strain_name(self):
        """「数值」通道的显示名：应变片 / IMU az（PointLog）。"""
        if self.log is None:
            return "应变片"
        return getattr(self.log, "strain_name", "应变片")

    def single_var_name(self):
        """单通道格式在计算页里的变量名：采集记录就是 az，其余是 raw。"""
        return "az" if self._strain_name() == "IMU az" else "raw"

    def calc_vars(self):
        """计算页可用的通道变量名（只列本文件真有的通道）。"""
        if self._avail_imu:
            return list(self._avail_imu)
        return [self.single_var_name()]

    def _update_view_hint(self, n_imu=None):
        """状态栏那句提示：缺通道 + 本块 IMU 点数越界。

        固件 IMU 缓冲上限是 650 点（prtouch_v3_wrapper 的 pres_log_count），
        超了说明 FIFO 没停在触发上 —— 数据本身越界，不是读多了。
        实测 2 号机 单次调平_失败_5_5.log 有 142 块超，最多 2601 点。
        """
        hint = getattr(self, "_chan_hint", "")
        if n_imu is not None and n_imu > IMU_LOG_CAP:
            over = f"本块 IMU {n_imu} 点，超过固件上限 {IMU_LOG_CAP}"
            hint = (hint + "　" + over) if hint else over
        try:
            self.view_hint.configure(text=hint)
        except tk.TclError:
            pass

    def _current_view_items(self):
        """当前文件可用的查看项 (key, label) 列表。

        按"文件里有多少通道就给多少"来生成：
          - 有 IMU 通道 → 「全览」 + 每个单轴；
          - 有单通道数据（应变片 / IMU az）→ 单通道项；
          - 两样都没有 → 只留全览（空图）。
        """
        imu = list(self._avail_imu)
        items = []
        if len(imu) > 1:
            items.append(("all", "全览"))
            items += [(c, IMU_TITLES[c]) for c in imu]
        elif imu:
            # 只有一路通道：全览就是这一路，不必再列一次单轴
            items.append(("all", IMU_TITLES[imu[0]]))
        if self._has_strain:
            items.append(("strain", self._strain_name()))
        if not items:
            items = [("all", "全览")]
        return items

    def _apply_channel_layout(self):
        """按本文件实际有的通道决定界面元素。

        有的固件只采 az、有的六轴齐全——有多少显示多少：
          - 没有 IMU 通道：隐藏左侧 IMU 表；
          - 有 IMU 但缺某些轴：表格只显示实际有的列。

        注意：不要用 `winfo_ismapped()` 判断是否已显示——窗口刚创建、
        还没映射到屏幕时它恒为 0。这里用显式标记记录当前状态。
        """
        imu = list(self._avail_imu)
        if imu:
            if not self._imu_visible:
                self.imu_wrap.pack(side=tk.LEFT, fill=tk.BOTH, expand=True,
                                   padx=(0, 6))
            self._imu_visible = True
            try:
                self.tree_imu.configure(
                    displaycolumns=("idx", "tick", "t_s") + tuple(imu))
            except tk.TclError:
                pass
        else:
            if self._imu_visible:
                self.imu_wrap.pack_forget()
            self._imu_visible = False

        # 提示文本：缺通道时说明一下，六轴齐全时不占地方
        missing = [c for c in IMU_CHANNELS if c not in imu]
        if not imu and self._has_strain:
            hint = f"本文件只有 {self._strain_name()} 数据，没有 IMU 六轴"
        elif imu and missing:
            have_txt, miss_txt = "、".join(imu), "、".join(missing)
            hint = (f"本文件只有 {have_txt} 有数据（{miss_txt} 未采集）"
                    if len(imu) > 1 else
                    f"本文件只采到 {have_txt}（{miss_txt} 未采集）")
        else:
            hint = ""
        self._chan_hint = hint
        self._update_view_hint()

        items = self._current_view_items()
        self._view_items = items
        self.view_combo.configure(values=[v for _, v in items])
        keys = [k for k, _ in items]
        if self.view_mode not in keys:
            self.view_mode = "all" if "all" in keys else keys[0]
        self.view_var.set(dict(items)[self.view_mode])
        # 「坐标范围」的 Y 目标下拉也跟着本文件的通道走
        self._lim_refresh_targets()
        self._rebuild_axes()

    # ============================================================
    # 统计页：全数据点热点图 / 单点逐次统计
    # ============================================================

    def _make_stats(self, page):
        """统计页。

        两种模式：
          全数据点 —— 每个测点一格，出「SNR 热点图」「成功率热点图」，
                      下面画「噪声 vs 撞击峰」柱状图（每测点两根柱，
                      两柱之比就是 SNR，能分清噪声变大还是撞击变弱）；
          当前测点 —— 只看当前测点的每一次采集，逐次 SNR 柱状图 + 明细表
                      （右下角文本区仍是以前那块单块统计，一字未改）。

        指标公式与「计算」页共用 energy_envelope()：

            n = movmean(square(diff(notch(x, f0, Q))), smooth)
            噪声 = max(n 前 100-tail%)   撞击峰 = max(n 后 tail%)
            SNR  = 撞击峰 / 噪声         通过 = SNR >= 阈值

        **f0 / Q / smooth 不在这一页调**：它们只认「计算」页的表达式，
        计算页按「绘图」后 `_calc_to_stat()` 会把参数和原文同步过来
        （存在 `_calc_prm`），底部灰色那行显示的就是计算页的公式。
        统计页只留三个自己的开关：尾段 %（撞击段怎么切）、每点最多块（抽样）、
        记录范围（要不要把应变片失效的那几条算进去）。
        计算页还没设公式时退回 METRIC_DEFAULTS（250 Hz / Q=6 / 平滑 2 点）。

        SNR 阈值只改判据、不重算指标 —— 拖滑块热点图立刻跟着变。
        「记录范围」也一样：应变片判据在后台算指标时就一并算好存在
        `r["sg"]` 里了，切开关只是重新挑行，不重算。
        """
        self._stat_rows = []   # 每块一行 {idx, point, x, y, sample, m:{通道: 指标}, sg}
        self._stat_key = None         # 参数指纹，变了才重算
        self._stat_token = 0          # 后台任务令牌，新任务作废旧任务
        self._stat_busy = False
        self._stat_job = None         # 重绘防抖的 after id
        self._stat_q = queue.Queue()
        self._stat_chans = []
        # 统计页的通道自己作主：用户在下拉框里选过轴（_stat_ch_user=True）以后，
        # 计算页再怎么换轴都不会把统计页拽回去。没选过就跟着计算页走。
        self._stat_ch_user = False
        # 点击热点图选中的格子 (x, y)；右侧表格这时从「按测点汇总」切成
        # 「该测点所有块的数值分布」。_stat_pick_desc = 按指标降序（大 → 小）。
        self._stat_pick = None
        self._stat_pick_log = None       # 选中时是哪个文件：换文件就作废
        self._stat_pick_desc = True
        self._stat_tbl_mode = "grid"     # grid / point / pick / sg / freq / freqpick
        # 本次重画里「哪块轴对应哪组坐标」，点击时用它反查 i/j
        self._stat_heat_axes = []
        # 「对消频段」点阵图上点中的 (测点, 频段中心 Hz)：右侧表切成
        # 「这个测点每个频段命中几块」，再点同一个位置就退回全局汇总。
        self._stat_freq_pick = None
        self._stat_freq_log = None       # 选中时是哪个文件：换文件就作废
        self._stat_freq_ax = None        # 点阵图轴（判断点的是不是这张图）
        self._stat_freq_cid = None       # 事件连接 id：重画前断开，别越积越多
        # 计算页同步过来的口径：dict(ch, f0, q, smooth, expr)；None = 还没设公式
        self._calc_prm = None
        # 计算页的起始点 / 截断点（和公式无关，公式认不出来也照样生效）
        self._calc_range = None
        # 应变片判据（「判据…」里可调）。只影响挑哪些块，不重算指标；
        # 唯独「基线尾点」改了必须重算 —— jump/jr 本身就是按它算出来的。
        self._sg_jump = SG_JUMP_MIN
        self._sg_jr = SG_JR_MIN
        self._sg_flat = SG_FLAT
        self._sg_dlg = None

        F = ("Microsoft YaHei", 9)

        bar = tk.Frame(page, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---------- 第 1 行：模式 / 通道 / 统计量 / 对齐 / 按钮 ----------
        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        tk.Label(r1, text="模式：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        self.stat_mode_var = tk.StringVar(value="全数据点")
        cb_mode = ttk.Combobox(r1, textvariable=self.stat_mode_var, width=9,
                               state="readonly",
                               values=["全数据点", "当前测点"])
        cb_mode.pack(side=tk.LEFT)
        cb_mode.bind("<<ComboboxSelected>>", lambda e: self._stat_render())
        ToolTip(cb_mode,
                "全数据点：每个测点一格，出 SNR / 成功率热点图。\n"
                "当前测点：只看当前测点的每一次采集（和以前的统计一样）。")

        ttk.Separator(r1, orient="vertical").pack(side=tk.LEFT, fill=tk.Y,
                                                  padx=8, pady=2)

        tk.Label(r1, text="通道：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        self.stat_ch_var = tk.StringVar(value="")
        self.stat_ch_combo = ttk.Combobox(r1, textvariable=self.stat_ch_var,
                                          width=7, state="readonly", values=[])
        self.stat_ch_combo.pack(side=tk.LEFT)
        self.stat_ch_combo.bind("<<ComboboxSelected>>", self._stat_on_ch)
        ToolTip(self.stat_ch_combo,
                "统计用哪个轴。\n"
                "\n"
                "公式不变：陷波频率、Q、平滑点全部还是计算页那一条表达式里的，\n"
                "这里只把「轴」代进去（比如计算页写 notch(ay, 250, 6)，\n"
                "这里选 AZ 就按 notch(az, 250, 6) 算）。\n"
                "\n"
                "换轴不用重算：一次重算会把文件里所有轴一起算好，\n"
                "切换只是换一列数字来看，立刻出图。\n"
                "\n"
                "选过之后统计页就自己作主了，计算页再换轴也不会把它改回来；\n"
                "注意：不同轴的噪声底不一样，跨轴比噪声没有意义。")

        tk.Label(r1, text="统计量：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(10, 0))
        self.stat_agg_var = tk.StringVar(value="中位")
        cb_agg = ttk.Combobox(r1, textvariable=self.stat_agg_var, width=6,
                              state="readonly",
                              values=["中位", "均值", "最小", "最大"])
        cb_agg.pack(side=tk.LEFT)
        cb_agg.bind("<<ComboboxSelected>>", lambda e: self._stat_render())
        ToolTip(cb_agg,
                "一个测点采了很多次，这一格显示哪一次的数：\n"
                "    中位 / 均值 / 最小 / 最大\n"
                "\n"
                "「视图 = SNR / 成功率」时作用在 SNR 上；\n"
                "「视图 = 数值」时同时作用在撞击峰和噪声上；\n"
                "「视图 = SG」时作用在台阶信噪比上（有效率按全部块算，\n"
                "    不受这里影响）。\n"
                "看稳定性用中位，看最坏情况用最大。")

        tk.Label(r1, text="视图：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(10, 0))
        self.stat_view_var = tk.StringVar(value=STAT_VIEWS[0])
        cb_view = ttk.Combobox(r1, textvariable=self.stat_view_var, width=15,
                               state="readonly", values=STAT_VIEWS)
        cb_view.pack(side=tk.LEFT)
        cb_view.bind("<<ComboboxSelected>>", self._stat_on_view)
        self.stat_view_cb = cb_view      # 「当前测点」模式下要置灰（那里没有热点图）
        ToolTip(cb_view,
                "SNR / 成功率：判定结果。左边 SNR 高低、右边过阈值比例，\n"
                "    一眼看出整张网格哪几格不合格。\n"
                "\n"
                "数值：撞击峰 / 噪声：原始量，单位 (ADC)²。\n"
                "    左图 = 撞击峰（有效信号有多大），右图 = 噪声（底噪有多大），\n"
                "    两张图共用一个单位（标题和色标上写着 ADC²×1e3 这种），\n"
                "    格子里的数字就是该测点的撞击峰 / 噪声（按上面「统计量」聚合），\n"
                "    左右两边的数字可以直接比大小。\n"
                "    分不清「是信号弱还是噪声大」的时候切过来看：\n"
                "    信号弱 → 查结构 / 装法；噪声大 → 查接地 / 屏蔽 / 干扰。\n"
                "\n"
                "SG：有效率 / 信噪比：应变片自己的体检。\n"
                "    左图 = 每个测点有多少比例的采集「探头抬起来了」\n"
                "    （跳变和比值都过判据才算有效，绿 = 每次都对，红 = 基本没抬起）；\n"
                "    右图 = SNR（和第一组一样，放在一起看「SG 失效的点 SNR 是不是也低」）；\n"
                "    下面柱状图 = 每个点的台阶信噪比（跳变 ÷ 噪声）。\n"
                "    这一组按**全部记录**算，不受「记录范围」影响——\n"
                "    否则「剔除失效」会把失败的块先删掉，有效率永远是 100%。\n"
                "\n"
                "噪声频点：热床平面 / 分布：每个坐标的主导噪声频率，点格子看分布。\n"
                "    每块真的跑一遍「自动找线」（峰/谱底 ≥ 10 才算一根），不是读公式。\n"
                "    左上 = 测点 × 频率散点（颜色 = 峰/谱底，越红越像真干扰）；\n"
                "    右上 = 按频率汇总的命中块数；下面 = 每个测点的命中率。\n"
                "    图里的蓝色虚线 = 计算页公式里**写死**的陷波 / 对消频率，\n"
                "    和散点对得上说明写对了；对不上就说明该用「自动对消」。\n"
                "    右边表格按命中块数排序列出每个频段（含漂移范围）。\n"
                "    第一次切到这个视图要重算一遍（每块多一次 FFT）。\n"
                "\n"
                "动态阈值：倍率 / 比例：给「每个位置该乘多少」这张表。\n"
                "    倍率口径（V49，不做任何归一化）：\n"
                "        底噪 = max((前 N 点 − 这段中位数)²)      前 N 默认 200\n"
                "        峰值 = max((32 点基线后的波形)² 的最后 5%)\n"
                "        倍率 = 峰值 / 底噪\n"
                "    同一轮同一点的多个块先取中位（「聚合」下拉可换均值），\n"
                "    得到的就是这一次调平、这个点的倍率，**不再除以本轮最大**。\n"
                "    上面「单次」= 下拉「本轮」选中的那一次调平：同一个速度、\n"
                "    同一个阈值，看各点倍率和位置有没有关系；\n"
                "    下面「综合」= 全部轮次的块合并后取中位，看整体规律。\n"
                "    两张图各自按自己的范围上色，跨图比颜色没意义，比数字。\n"
                "    点任意一格 → 右边表格换成该点逐轮的倍率（按大小排序）。\n"
                "    汇总表的中位/最大倍率把全部轮次合起来算；\n"
                "    最后一列「建议阈值」= 当前阈值 × (该点中位 ÷ 全点中位)，\n"
                "    比例夹在 0.5~2 之间，免得弱耦合点把阈值压进噪声里。\n"
                "    这一组不套 SNR 判据、也不套应变片剔除 —— 倍率跟这两件事无关。\n"
                "    第一次切过来要重算一遍（每块多一次 base_sub，很快）。\n"
                "\n"
                "任意视图下都可以【点热点图里的一格】：\n"
                "    右边表格立刻换成该测点所有块的数值，按大小排序\n"
                "    （SNR 视图按 SNR、数值视图按撞击峰、SG 视图按台阶信噪比），\n"
                "    再点同一格翻转升序 / 降序，点「← 汇总」回到按测点汇总。\n"
                "    分布表里双击一行会跳到那一块。")

        tk.Label(r1, text="对齐：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(10, 0))
        self.stat_align_var = tk.StringVar(value="尾部对齐")
        cb_align = ttk.Combobox(r1, textvariable=self.stat_align_var, width=10,
                                state="readonly",
                                values=["尾部对齐", "峰值对齐", "窗口归一化"])
        cb_align.pack(side=tk.LEFT)
        cb_align.bind("<<ComboboxSelected>>", self._stat_on_align)
        self.stat_align_cb = cb_align      # 全数据点模式下要置灰（那里没有叠加图）
        ToolTip(cb_align,
                "「当前测点」模式左侧那张波形叠加图，各次采集怎么摆到一起：\n"
                "\n"
                "尾部对齐：每次采集都把【最后一个采样点】摆到 x=0，\n"
                "    往左是「撞击前多少 ms」。因为撞击都发生在窗口末端\n"
                "    （峰位 98–99%），这样对齐后各次的撞击事件就落在同一处，\n"
                "    可以直接比「撞击前的底噪」和「撞击那一刻的能量」。\n"
                "\n"
                "峰值对齐：每次把【自己撞击最高那一点】摆到 x=0。\n"
                "    适合撞击时刻不固定的数据；这里撞击本来就在末端，\n"
                "    和尾部对齐几乎重合。\n"
                "\n"
                "窗口归一化：按块内位置 0–100% 摆，消掉窗口长短差异。\n"
                "    块长不一样时用它；缺点是 1% 不再是固定的毫秒数。")

        # 对齐方式的一句话解释，跟着下拉实时变（很多人看不出三种的区别）
        self.stat_align_hint = tk.Label(r1, text="", background=BAR_BG,
                                        foreground="#666666",
                                        font=("Microsoft YaHei", 8))
        self.stat_align_hint.pack(side=tk.LEFT, padx=(6, 0))

        ttk.Button(r1, text="重算", width=6, style="GV.TButton",
                   command=lambda: self._stat_go(force=True)).pack(
            side=tk.LEFT, padx=(12, 2))

        # ---------- 第 2 行：SNR 阈值 + 指标参数 ----------
        r2 = tk.Frame(bar, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 2))

        tk.Label(r2, text="SNR 阈值：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        # 滑块走「对数位置」0–1，实际阈值 0.5–1000：
        # 线性拖到 1000 的话 0–10 这一段只有 1% 的行程，根本拖不动；
        # 对数下 5 / 10 / 100 / 1000 分别落在 29% / 43% / 72% / 100%，都能精确停住。
        self.stat_snr_pos = tk.DoubleVar(
            value=self._snr_to_pos(float(METRIC_DEFAULTS["snr"])))
        sc = ttk.Scale(r2, from_=0.0, to=1.0, orient="horizontal",
                       length=150, variable=self.stat_snr_pos,
                       command=self._stat_on_slider)
        sc.pack(side=tk.LEFT)
        self.stat_snr_txt = tk.StringVar(value=f"{METRIC_DEFAULTS['snr']:g}")
        e_th = ttk.Entry(r2, textvariable=self.stat_snr_txt, width=7)
        e_th.pack(side=tk.LEFT, padx=(4, 0))
        e_th.bind("<Return>", self._stat_on_snr_entry)
        e_th.bind("<FocusOut>", self._stat_on_snr_entry)
        ToolTip(e_th,
                "SNR 通过线，可以填到 1000。只改判据、不重算指标：\n"
                "拖滑块或改这里，成功率热点图立刻跟着变。\n"
                "滑块是对数刻度：0.5 → 5 → 10 → 100 → 1000。\n"
                "常用：5（达标）/ 10（严格）/ 20（很干净）。")

        ttk.Separator(r2, orient="vertical").pack(side=tk.LEFT, fill=tk.Y,
                                                  padx=8, pady=2)

        def _entry(label, var, width, tip):
            tk.Label(r2, text=label, background=BAR_BG,
                     font=F).pack(side=tk.LEFT)
            ent = ttk.Entry(r2, textvariable=var, width=width)
            ent.pack(side=tk.LEFT, padx=(0, 6))
            ent.bind("<Return>", lambda ev: self._stat_go(force=True))
            ToolTip(ent, tip + "\n改完按回车重算。")
            return ent

        # 陷波 Hz / Q / 平滑点 不在统计页调：它们由「计算」页的公式决定，
        # 计算页一绘图就自动同步过来（见 _calc_to_stat）。这里只留
        # 「撞击段怎么切」和「大文件抽多少块」两个统计侧参数。
        self.stat_tail_var = tk.StringVar(value=f"{METRIC_DEFAULTS['tail']:g}")
        _entry("尾段 %：", self.stat_tail_var, 5,
               "窗口最后百分之几算「撞击段」，其余算「噪声段」。\n"
               "默认 5%：噪声 = 前 95% 的最大值，撞击峰 = 后 5% 的最大值。\n"
               "「动态阈值」视图里的峰值也按这个比例取最后这么多点。")

        # ---- 「动态阈值」视图的两个参数 ----
        # 单独一行，只在选中那个视图时才 pack 出来：上面两行已经排满了
        # （第二行要 1300 px、实际只有 1120），硬塞会把最右边的「判据…」
        # 和它的提示文字挤出窗口。
        self.stat_ratio_bar = tk.Frame(bar, background=BAR_BG)
        r3 = self.stat_ratio_bar
        tk.Label(r3, text="噪声底前", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(8, 0))
        self.stat_rhead_var = tk.StringVar(value=str(RATIO_HEAD))
        e_rh = ttk.Entry(r3, textvariable=self.stat_rhead_var, width=4)
        e_rh.pack(side=tk.LEFT, padx=(2, 0))
        tk.Label(r3, text="点　峰值：基线", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(2, 0))
        self.stat_rwin_var = tk.StringVar(value=str(RATIO_WIN))
        e_rw = ttk.Entry(r3, textvariable=self.stat_rwin_var, width=3)
        e_rw.pack(side=tk.LEFT, padx=(2, 0))
        tk.Label(r3, text="点（取最后「尾段 %」）　｜　本轮",
                 background=BAR_BG, font=F).pack(side=tk.LEFT, padx=(2, 6))
        # 「本轮」下拉：左边那张「单次」图看的是哪一次调平
        self.stat_run_var = tk.StringVar(value=self.RUN_AUTO)
        self.stat_run_cb = ttk.Combobox(r3, textvariable=self.stat_run_var,
                                        width=14, state="readonly",
                                        values=[self.RUN_AUTO])
        self.stat_run_cb.pack(side=tk.LEFT)
        self.stat_run_cb.bind("<<ComboboxSelected>>",
                              lambda _e: self._stat_render())
        ToolTip(self.stat_run_cb,
                "上图「单次」看的是第几次调平。\n"
                "\n"
                "同一次调平里，速度、阈值都没变，所以这一轮的 23 个点可以直接\n"
                "横向比：倍率就是原始值（峰值 ÷ 底噪），不再除以本轮最大值。\n"
                "看的就是「同一个点阵里倍率跟位置有没有关系」。\n"
                "\n"
                "自动（最后一轮）= 文件里最后一次调平。\n"
                "换轮次只重画，不重算。")
        tk.Label(r3, text="（上单次 / 下综合）",
                 background=BAR_BG, foreground="#777777",
                 font=("Microsoft YaHei", 8)).pack(side=tk.LEFT, padx=(4, 0))
        for _e, _tip in (
            (e_rh,
             "「动态阈值」视图的噪声底：取每块开头这么多个点，\n"
             "减掉这一段自己的中位数（直流基线）后平方，取里面的最大值。\n"
             "默认 200 点 —— 本机 3333 Hz，正好 60 ms，是撞击前的静置段。\n"
             "换台机器 fs 不一样时，同样 200 点的物理时长会变，按需要调。\n"
             "块比这个点数还短（应变片只有 64 点）时自动退回「前 1/4 段」。\n"
             "改完按回车重算。"),
            (e_rw,
             "峰值段的均值基线窗口（点数）。\n"
             "从第「噪声底点数」个点往后，逐点减掉「以它结尾的这么多个点的\n"
             "均值」，平方后取最后「尾段 %」里的最大值当峰值。\n"
             "默认 32 点（约 10 ms）。窗口越大基线越平滑、越跟得上慢漂移；\n"
             "太小会把撞击本身的低频成分也当成基线减掉。\n"
             "改完按回车重算。"),
        ):
            _e.bind("<Return>", lambda ev: self._stat_go(force=True))
            ToolTip(_e, _tip)

        self.stat_capb_var = tk.StringVar(value=str(METRIC_DEFAULTS["capb"]))
        _entry("每点最多块：", self.stat_capb_var, 4,
               "一个测点最多算多少块（0 = 全部算完）。\n"
               "有的日志一个测点采了上千次，全算要几分钟；\n"
               "按这个上限在每个测点里等间隔抽几块，热力图照样准。\n"
               "要精确统计某个测点时，把它调大或填 0。\n"
               "\n"
               "「动态阈值」视图按「测点 × 轮次」抽，不是按测点抽 ——\n"
               "否则一个点 192 块抽 20 块，50 轮会只剩 20 轮，看不出每轮的趋势。")

        # ---------- 记录范围：全算 / 剔除应变片失败 ----------
        # 应变片末端没有离散台阶 = 调零失败，那条数据整条作废（IMU 是同一次
        # 采集出来的，探头都没抬起，IMU 那条也不算数）。默认剔除；
        # 切到「全部记录」可以看两种口径差多少。
        tk.Label(r2, text="记录范围：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(8, 0))
        self.stat_scope_var = tk.StringVar(value="剔除应变片失败")
        rb_scope = []
        for _txt in ("全部记录", "剔除应变片失败"):
            rb = ttk.Radiobutton(r2, text=_txt, value=_txt,
                                 variable=self.stat_scope_var,
                                 command=self._stat_render)
            rb.pack(side=tk.LEFT, padx=(0, 4))
            rb_scope.append(rb)
        ToolTip(rb_scope[0],
                "应变片末端没有离散台阶 = 调零失败，那条数据整条作废。\n"
                "\n"
                "剔除应变片失败（默认）：分母只数应变片有效的记录；\n"
                "全部记录：把失效的也算进去，分母变大、成功率被拉低。\n"
                "\n"
                "判据是两条同时满足才算有效，具体阈值点右边「判据…」调：\n"
                "    末端单点跳变 ≥ 阈值 ADC\n"
                "    跳变 ÷ 基线噪声 ≥ 阈值\n"
                "只影响挑哪些块，不重算指标，切过去热力图立刻变。")

        # 测点范围：只算前 N 个测点（0 = 全部算）。
        # 有的日志把补测点（±0.25 mm 偏移）也算进来，或者只想先看头 25 个标称
        # 测点，填个 25 就只算这 25 个点的块 —— 少算的块不读盘、不进热力图。
        tk.Label(r2, text="｜", background=BAR_BG, font=F,
                 foreground="#9a9a9a").pack(side=tk.LEFT, padx=(6, 0))
        tk.Label(r2, text="测点前", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(2, 0))
        self.stat_npt_var = tk.StringVar(value="0")
        e_npt = ttk.Entry(r2, textvariable=self.stat_npt_var, width=3)
        e_npt.pack(side=tk.LEFT, padx=(2, 0))
        tk.Label(r2, text="个", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(2, 0))
        e_npt.bind("<Return>", lambda ev: self._stat_on_npt())
        e_npt.bind("<FocusOut>", lambda ev: self._stat_on_npt())
        ToolTip(e_npt,
                "只算前 N 个测点，默认 0 = 全部算。\n"
                "填 25 就只算测点 1~25 的块（热力图、柱状图、汇总表、CSV、\n"
                "报告都只含这些点），后面的测点既不读盘也不算。\n"
                "测点顺序按文件里的记录顺序（就是「测点」下拉的顺序）。\n"
                "改完按回车重算；只影响「全数据点」模式的统计，\n"
                "「当前测点」模式下选中的点不在范围内时会没有数据。")

        # 判据阈值可调：改完只重判（jump / jr 早就存下来了），不重算指标。
        # 阈值直接写在按钮右边，不开对话框就知道当前判的是多少。
        self.stat_sg_btn = ttk.Button(r2, text="判据…", width=6,
                                      style="GV.TButton",
                                      command=self._stat_sg_dialog)
        self.stat_sg_btn.pack(side=tk.LEFT, padx=(4, 2))
        self.stat_sg_hint = tk.Label(r2, text="", background=BAR_BG,
                                     foreground="#666666",
                                     font=("Microsoft YaHei", 8))
        self.stat_sg_hint.pack(side=tk.LEFT, padx=(2, 0))
        self._stat_sg_hint_text()
        ToolTip(self.stat_sg_btn,
                "按钮上的「1000/3」就是当前判据：\n"
                "    末端跳变 ≥ 1000 ADC ／ 跳变 ÷ 基线噪声 ≥ 3。\n"
                "点开可以改，改完这两项立刻生效（只重新判定，不重算指标）。\n"
                "\n"
                "对话框里能改三个数：\n"
                "    末端单点跳变下限（ADC）——默认 1000\n"
                "    跳变 ÷ 基线噪声 下限  ——默认 3\n"
                "    基线尾点             ——默认 6\n"
                "对话框里会实时报「按这组判据有多少条有效 / 失效」。\n"
                "\n"
                "「基线尾点」改完要按「重算」，因为跳变值本身是按它算的。\n"
                "\n"
                "什么时候要调：换了一种探头 / 换了放大倍数，跳变绝对值\n"
                "整体变大或变小；或者某批数据被误判成失效。先看「数值」视图\n"
                "里那批点的跳变，再把下限放到中间。")

        # （原来这里还有一行「陷波 X Hz / Q / 平滑 ← 计算页」的小字。
        #  第三行的「公式（计算页）」已经把整条表达式原样印出来了，
        #  这几个参数就写在里面；删掉它，把宽度留给「判据」。）

        # ---------- 第 3 行：公式（左） + 导出 / 进度（右） ----------
        r3 = tk.Frame(bar, background=BAR_BG)
        r3.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 4))
        self.stat_prog = tk.Label(r3, text="", background=BAR_BG,
                                  foreground="#1b5e20", font=F, anchor="e")
        self.stat_prog.pack(side=tk.RIGHT)

        b_csv = ttk.Button(r3, text="导出 CSV", width=9, style="GV.TButton",
                           command=self._stat_export)
        b_csv.pack(side=tk.RIGHT, padx=(2, 8))

        self.stat_formula = tk.Label(r3, text="", background=BAR_BG,
                                     foreground="#555555",
                                     font=("Consolas", 9), anchor="w",
                                     justify="left")
        self.stat_formula.pack(side=tk.LEFT)
        # 公式那一行最容易超宽（一条表达式 + 三段口径说明）。窗口窄的时候
        # 宁可折成两行，也不要把右边的字切掉——以前是靠「够宽就行」，
        # 1440 的窗口其实已经差 40 px 了。
        r3.bind("<Configure>", self._stat_formula_wrap, add="+")

        # ---------- 主体：左图 / 右表 ----------
        body = tk.PanedWindow(page, orient="horizontal", sashwidth=6,
                              bg="#dcdcdc", bd=0)
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))
        self.stat_body = body
        self._stat_sash_done = False
        body.bind("<Configure>", self._stat_sash_init, add="+")

        left = tk.Frame(body, bg="#ffffff")
        right = tk.Frame(body, bg="#f5f5f5")
        body.add(left, stretch="always", minsize=400)
        body.add(right, stretch="never", minsize=330, width=560)

        self.stat_fig = Figure(figsize=(8.4, 6.2), dpi=100)
        self.stat_canvas = FigureCanvasTkAgg(self.stat_fig, master=left)
        self.stat_canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        # 画布尺寸变了要重排（否则最大化后右侧子图、色标会被切掉）
        self.stat_canvas.get_tk_widget().bind(
            "<Configure>", lambda e: self._stat_render_later(220), add="+")

        # 标题行：左边是标题，右边是「← 汇总」（只在点了格子、右侧切成分布时出现）。
        # 这里用 grid 而不是 pack：pack 一旦让左边那个 expand 的标签吃掉整行，
        # 后 pack 的按钮就再也要不到宽度了；grid_remove/grid 可以原地隐藏再显示。
        tbar = tk.Frame(right, bg="#f5f5f5")
        tbar.pack(side=tk.TOP, fill=tk.X, padx=2, pady=(2, 2))
        tbar.columnconfigure(0, weight=1)
        self.stat_tbl_title = tk.Label(tbar, text="明细", bg="#f5f5f5",
                                       font=("Microsoft YaHei", 9, "bold"),
                                       anchor="w")
        self.stat_tbl_title.grid(row=0, column=0, sticky="ew")
        self.stat_pick_back = ttk.Button(
            tbar, text="← 汇总", width=8, style="GV.TButton",
            command=self._stat_pick_clear)
        self.stat_pick_back.grid(row=0, column=1, padx=(4, 0))
        self.stat_pick_back.grid_remove()

        tb = tk.Frame(right, bg="#f5f5f5")
        tb.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        tb.rowconfigure(0, weight=1)
        tb.columnconfigure(0, weight=1)
        self.stat_tree = ttk.Treeview(tb, columns=("c0",), show="headings",
                                      height=9)
        for tag, col in (("g", "#1b5e20"), ("y", "#e65100"),
                         ("r", "#b71c1c"), ("dim", "#888888")):
            self.stat_tree.tag_configure(tag, foreground=col)
        # 对消频段：点中的那一行标黄，和点阵图上的十字对上
        self.stat_tree.tag_configure("sel", background="#ffe9a8",
                                     foreground="#111111")
        sbv = ttk.Scrollbar(tb, orient="vertical",
                            command=self.stat_tree.yview)
        sbh = ttk.Scrollbar(tb, orient="horizontal",
                            command=self.stat_tree.xview)
        self.stat_tree.configure(yscrollcommand=sbv.set,
                                 xscrollcommand=sbh.set)
        self.stat_tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.stat_tree.bind("<Double-1>", self._stat_tree_activate)

        box = tk.LabelFrame(right, text=" 当前块统计（与以前一致） ",
                            bg="#f5f5f5", fg="#444", bd=1, relief="groove",
                            font=("Microsoft YaHei", 9))
        box.pack(side=tk.BOTTOM, fill=tk.X, pady=(4, 0))
        self.stat_text = tk.Text(box, height=9, font=("Consolas", 10),
                                 relief="flat", bg="#fafafa",
                                 highlightthickness=1,
                                 highlightbackground="#cccccc",
                                 state="disabled", wrap="none",
                                 # 像素/点制表位：统计表的列起点不随中文宽度漂移
                                 tabs=("80p", "190p", "290p", "380p"))
        sb3 = ttk.Scrollbar(box, orient="vertical",
                            command=self.stat_text.yview)
        self.stat_text.configure(yscrollcommand=sb3.set)
        self.stat_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb3.pack(side=tk.RIGHT, fill=tk.Y)

        self._stat_fill_channels()
        self._stat_on_align()
        self._stat_draw_msg("打开文件后自动开始统计\n（也可以点「重算」手动触发）")

    # ---------------- 统计页：参数 ----------------

    def _stat_params(self):
        """统计口径 = 计算页的公式（f0 / Q / 平滑点）+ 统计页自己的尾段和抽样。

        陷波频率、Q、平滑点**不在统计页调**：计算页一绘图就会同步过来
        （`_calc_to_stat` 把结果存在 `_calc_prm`）。计算页还没设公式时
        退回 METRIC_DEFAULTS（250 / 6 / 2）。
        """
        def _f(var, dflt):
            try:
                v = float(str(var.get()).strip())
            except (AttributeError, TypeError, ValueError, tk.TclError):
                return dflt
            return v if np.isfinite(v) else dflt

        prm = dict(f0=METRIC_DEFAULTS["f0"], q=METRIC_DEFAULTS["q"],
                   smooth=METRIC_DEFAULTS["smooth"], chain=None,
                   notches=[(METRIC_DEFAULTS["f0"], METRIC_DEFAULTS["q"])])
        calc = getattr(self, "_calc_prm", None)
        if calc:
            pairs = calc.get("notches") or [(calc["f0"], calc["q"])]
            prm.update(f0=float(pairs[0][0]), q=float(pairs[0][1]),
                       smooth=int(calc["smooth"]),
                       notches=[(float(a), float(b)) for a, b in pairs])
            # chain 才是真正逐级执行的那份（含 notch / cancel，按作用顺序）
            chain = calc.get("chain")
            if chain:
                prm["chain"] = [(str(k), float(f),
                                 None if p is None else float(p))
                                for k, f, p in chain]
        # 起始点 / 截断点：计算页另存了一份 `_calc_range`，
        # 公式认不出来时（_calc_prm 没更新）也照样生效
        rng = getattr(self, "_calc_range", None)
        if rng:
            prm["trim"] = int(rng.get("trim") or 0)
            prm["cut"] = int(rng.get("cut") or 0)
            prm["metric_win"] = int(rng.get("metric_win") or 0)
        elif calc:
            prm["trim"] = int(calc.get("trim") or 0)
            prm["cut"] = int(calc.get("cut") or 0)
            prm["metric_win"] = int(calc.get("metric_win") or 0)
        prm["tail"] = _f(self.stat_tail_var, METRIC_DEFAULTS["tail"])
        prm["capb"] = int(max(0, _f(self.stat_capb_var,
                                    METRIC_DEFAULTS["capb"])))
        # 测点范围：只算前 N 个测点（0 = 全部）。它决定**算哪些块**，
        # 所以改了必须重算，也进参数指纹（见 _stat_key_for）。
        prm["npt"] = int(max(0, _f(getattr(self, "stat_npt_var", None), 0)))
        # 「对消频段」视图要每块额外跑一遍自动找线（auto_lines）。
        # 别的视图不需要，就别白花那 1 ms/块。
        prm["lines"] = self._stat_view_mode() == "freq"
        if prm["lines"]:
            prm["lines_ch"] = self._stat_lines_ch()
        # 「动态阈值」视图要每块额外算一遍 ratio_metrics（只多一次 base_sub，
        # 很便宜）。head / win 改了必须重算，所以它们进参数指纹。
        prm["ratio"] = self._stat_view_mode() == "ratio"
        prm["rhead"] = int(max(8, _f(getattr(self, "stat_rhead_var", None),
                                     RATIO_HEAD)))
        prm["rwin"] = int(max(2, _f(getattr(self, "stat_rwin_var", None),
                                    RATIO_WIN)))
        return prm

    def _stat_lines_ch(self):
        """「对消频段」在哪一列上找线：跟计算页整理出的那段数据走。

        优先用统计页手动选的轴（`_stat_ch_user`）；没手动选过就跟计算页
        公式的底轴（`_calc_prm["ch"]`）—— 用户口径是「我在计算页整理出的
        那段数据，看它会被减掉哪些频率」，所以默认要跟着计算页，而不是
        统计页下拉里那个默认值。
        """
        if getattr(self, "_stat_ch_user", False):
            try:
                v = str(self.stat_ch_var.get())
                if v:
                    return v
            except (AttributeError, tk.TclError):
                pass
        calc = getattr(self, "_calc_prm", None) or {}
        ch = calc.get("ch")
        if ch:
            return str(ch)
        try:
            return str(self.stat_ch_var.get())
        except (AttributeError, tk.TclError):
            return ""

    def _stat_on_npt(self):
        """「测点前 N 个」改完：数字规整一下，变了才重算。

        空 / 乱填当 0（= 全部）；超过文件里的测点数就按实际点数封顶，
        免得填 999 以后标签写着「前 999 个」让人以为漏算了。
        走 `_stat_go()` 而不是 force：npt 在参数指纹里，没变就只重画。
        """
        total = len(getattr(self.log, "points", []) or []) if self.log else 0
        try:
            v = int(round(float(str(self.stat_npt_var.get()).strip() or 0)))
        except (TypeError, ValueError, tk.TclError):
            v = 0
        v = max(0, v)
        if total and v > total:
            v = total
        try:
            self.stat_npt_var.set(str(v))
        except tk.TclError:
            return
        self._stat_go()

    # ---- 应变片判据：阈值可调（只重判，不重算指标） ----
    def _stat_sg_hint_text(self):
        """把当前判据写在按钮右边，不开对话框也知道阈值是多少。"""
        try:
            self.stat_sg_hint.configure(
                text=f"跳变≥{self._sg_jump:g} ADC｜比值≥{self._sg_jr:g}")
        except (AttributeError, tk.TclError):
            pass

    def _stat_sg_dialog(self):
        """调应变片判据的小窗：三个数 + 实时预览。

        前两个数改完只重新判定（jump / jr 算指标时就存下来了），立刻能重画；
        「基线尾点」改完必须重算 —— 跳变和基线噪声本身就是按它算的。
        """
        old = getattr(self, "_sg_dlg", None)
        if old is not None and old.winfo_exists():
            old.deiconify()
            old.lift()
            old.focus_set()
            return

        dlg = tk.Toplevel(self)
        self._sg_dlg = dlg
        dlg.title("应变片有效性判据")
        dlg.transient(self)
        dlg.resizable(False, False)
        dlg.configure(bg="#f5f5f5")

        F = ("Microsoft YaHei", 9)
        box = tk.Frame(dlg, bg="#f5f5f5")
        box.pack(fill=tk.BOTH, expand=True, padx=12, pady=10)

        tk.Label(box, text="两条同时满足才算「应变片有效」，否则整条作废：",
                 bg="#f5f5f5", font=F, anchor="w").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

        v_jump = tk.StringVar(value=f"{self._sg_jump:g}")
        v_jr = tk.StringVar(value=f"{self._sg_jr:g}")
        v_flat = tk.StringVar(value=str(self._sg_flat))

        def _row(r, label, var, tip):
            tk.Label(box, text=label, bg="#f5f5f5", font=F,
                     anchor="e").grid(row=r, column=0, sticky="e", pady=2)
            ent = ttk.Entry(box, textvariable=var, width=10)
            ent.grid(row=r, column=1, sticky="w", padx=(6, 6))
            tk.Label(box, text=tip, bg="#f5f5f5", foreground="#666666",
                     font=("Microsoft YaHei", 8), anchor="w").grid(
                row=r, column=2, sticky="w")
            return ent

        e1 = _row(1, "末端跳变 ≥", v_jump,
                  "ADC；有效实测 3537–8399，失效 19–202")
        e2 = _row(2, "跳变/噪声 ≥", v_jr, "有效实测 ≥ 11.4，失效 ≤ 0.8")
        e3 = _row(3, "基线尾点", v_flat, "末尾几个点不算基线（可能正踩着台阶）")

        prev = tk.Label(box, text="", bg="#f5f5f5", foreground="#1b5e20",
                        font=F, anchor="w")
        prev.grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 2))

        tk.Label(box, text="前两项改完立刻生效（只重新判定，不重算指标）；"
                           "改「基线尾点」要重算，因为跳变值是按它算出来的。",
                 bg="#f5f5f5", foreground="#777777",
                 font=("Microsoft YaHei", 8), anchor="w", justify="left",
                 wraplength=400).grid(row=5, column=0, columnspan=3,
                                      sticky="w")

        btns = tk.Frame(box, bg="#f5f5f5")
        btns.grid(row=6, column=0, columnspan=3, sticky="e", pady=(10, 0))

        def _preview(*_a):
            jm, jlo, _fl = sg_clip(v_jump.get(), v_jr.get(), v_flat.get())
            sgs = [r.get("sg") for r in (self._stat_rows or []) if r.get("sg")]
            if not sgs:
                prev.configure(text="还没有判据结果：先回统计页点「重算」",
                               foreground="#888888")
                return
            ok = sum(1 for s in sgs
                     if np.isfinite(s.get("jump", np.nan))
                     and np.isfinite(s.get("jr", np.nan))
                     and s["jump"] >= jm and s["jr"] >= jlo)
            bad = len(sgs) - ok
            prev.configure(
                text=f"按这组判据：{len(sgs)} 条记录里 {ok} 条有效 / "
                     f"{bad} 条失效（有效 {ok * 100.0 / len(sgs):.0f}%）",
                foreground=("#1b5e20" if not bad
                            else ("#e65100" if ok else "#b71c1c")))

        def _defaults():
            v_jump.set(f"{SG_JUMP_MIN:g}")
            v_jr.set(f"{SG_JR_MIN:g}")
            v_flat.set(str(SG_FLAT))
            _preview()

        def _apply():
            jm, jlo, fl = sg_clip(v_jump.get(), v_jr.get(), v_flat.get())
            v_jump.set(f"{jm:g}")
            v_jr.set(f"{jlo:g}")
            v_flat.set(str(fl))
            old_flat = self._sg_flat
            self._sg_jump, self._sg_jr, self._sg_flat = jm, jlo, fl
            self._stat_sg_hint_text()
            dlg.destroy()
            self._sg_dlg = None
            if fl != old_flat:
                # 基线尾点变了：jump / noise 都得按新的重算
                self._stat_go(force=True)
                return
            for r in (self._stat_rows or []):
                sg_recheck(r.get("sg"), jm, jlo)
            if self._stat_rows:
                self._stat_render()

        ttk.Button(btns, text="恢复默认", width=9,
                   command=_defaults).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="取消", width=7,
                   command=dlg.destroy).pack(side=tk.RIGHT)
        ttk.Button(btns, text="应用", width=7, style="GV.TButton",
                   command=_apply).pack(side=tk.RIGHT, padx=(0, 6))
        for _e in (e1, e2, e3):
            _e.bind("<KeyRelease>", _preview)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _preview()
        dlg.update_idletasks()
        try:
            # 显式给宽高：只写 +x+y 时 Windows 会沿用默认的 200x200 左右，
            # 底下的按钮就被切掉一截
            w = max(int(dlg.winfo_reqwidth()), 430)
            h = int(dlg.winfo_reqheight())
            x = (self.winfo_rootx()
                 + (self.winfo_width() - w) // 2)
            y = self.winfo_rooty() + 120
            dlg.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")
        except tk.TclError:
            pass
        e1.focus_set()

    # ---- SNR 阈值：滑块是 0–1 的对数位置，阈值是 0.5–1000 的实数 ----

    SNR_MIN = 0.5
    SNR_MAX = 1000.0

    def _snr_to_pos(self, v):
        """阈值 → 滑块位置（0–1）。对数映射，低端才拖得准。"""
        try:
            v = min(max(float(v), self.SNR_MIN), self.SNR_MAX)
        except (TypeError, ValueError):
            v = float(METRIC_DEFAULTS["snr"])
        return float(np.log(v / self.SNR_MIN) /
                     np.log(self.SNR_MAX / self.SNR_MIN))

    def _pos_to_snr(self, p):
        """滑块位置（0–1）→ 阈值。"""
        try:
            p = min(max(float(p), 0.0), 1.0)
        except (TypeError, ValueError):
            p = 0.0
        v = self.SNR_MIN * (self.SNR_MAX / self.SNR_MIN) ** p
        return round(v, 2) if v < 100 else round(v)

    def _stat_threshold(self):
        """SNR 通过线（滑块 / 输入框同一份）。"""
        try:
            v = float(str(self.stat_snr_txt.get()).strip())
            if np.isfinite(v) and v > 0:
                return min(max(v, self.SNR_MIN), self.SNR_MAX)
        except (AttributeError, TypeError, ValueError, tk.TclError):
            pass
        return float(METRIC_DEFAULTS["snr"])

    def _stat_pick_rows(self, ch):
        """挑出参与统计的块：通道有数据、SNR 有限，再按「记录范围」决定
        要不要把应变片失效的那几条算进去。

        应变片末端没有离散台阶 = 调零失败，那条数据整条作废——IMU 数据是
        同一次采集里出来的，探头都没抬起，IMU 那条也不算数。但也要能随时
        看到「全算」和「剔除后」差多少，所以做成两个开关，默认剔除。

        返回 (rows, n_bad)。n_bad = 被判失效的条数；范围选「全部记录」时
        它们仍然在 rows 里，n_bad 只用来在标题上提示。
        """
        scope = getattr(self, "stat_scope_var", None)
        drop = scope is None or scope.get() != "全部记录"
        rows, nbad = [], 0
        for r in (self._stat_rows or []):
            m = r.get("m") or {}
            if ch not in m or not np.isfinite(m[ch]["snr"]):
                continue
            sg = r.get("sg")
            if sg is not None and not sg.get("ok", True):
                nbad += 1
                if drop:
                    continue
            rows.append(r)
        return rows, nbad

    def _stat_view_mode(self):
        """当前「视图」：snr / num / sg / freq / ratio。"""
        v = getattr(self, "stat_view_var", None)
        s = str(v.get()) if v is not None else ""
        if s.startswith("噪声频点"):
            return "freq"
        if s.startswith("动态阈值"):
            return "ratio"
        if s.startswith("SG"):
            return "sg"
        if s.startswith("数值"):
            return "num"
        return "snr"

    def _stat_sg_rows(self):
        """SG 视图用的行：**全部**算过的块（含失效），不受「记录范围」影响。

        为什么不能跟着「剔除应变片失败」走：那个开关会把失效的块先删掉，
        剩下的全是 ok=True，有效率永远 100%，这张图就没意义了。
        顺手按当前判据重判一次 ok（只改 ok，jump / jr 早存好了，不用重算）。
        """
        out = []
        for r in (self._stat_rows or []):
            sg = r.get("sg")
            if not sg:
                continue
            sg_recheck(sg, self._sg_jump, self._sg_jr)
            out.append(r)
        return out

    def _stat_on_slider(self, val=None):
        """拖滑块：只改阈值，不重算指标。"""
        try:
            v = self._pos_to_snr(val)
        except (TypeError, ValueError):
            return
        self.stat_snr_txt.set(f"{v:g}")
        if self._stat_rows and not self._stat_busy:
            self._stat_render_later(60)

    def _stat_on_snr_entry(self, _event=None):
        """手填阈值后回车 / 失焦：同步滑块并重画。"""
        v = self._stat_threshold()
        try:
            self.stat_snr_pos.set(self._snr_to_pos(v))
        except tk.TclError:
            pass
        self.stat_snr_txt.set(f"{v:g}")
        if self._stat_rows and not self._stat_busy:
            self._stat_render_later(40)

    def _stat_channels(self):
        """统计可用的通道：有 IMU 就用 IMU 各轴，否则用单通道（应变片 / IMU az）。"""
        if self._avail_imu:
            return [(c, IMU_TITLES[c]) for c in self._avail_imu]
        return [("raw", self._strain_name())]

    def _stat_default_channel(self):
        """默认通道：按本项目的惯例，AY 优先，其次 AZ（贴散热片看 AY，底部看 AZ）。"""
        chans = [c for c, _ in self._stat_channels()]
        for prefer in ("ay", "az", "ax", "gy", "gz", "gx", "raw"):
            if prefer in chans:
                return prefer
        return chans[0] if chans else "raw"

    def _stat_fill_channels(self):
        """按本文件实际有的通道重建下拉框。"""
        chans = [c for c, _ in self._stat_channels()]
        self._stat_chans = chans
        try:
            self.stat_ch_combo.configure(values=chans)
            cur = self.stat_ch_var.get()
            self.stat_ch_var.set(cur if cur in chans
                                 else self._stat_default_channel())
        except tk.TclError:
            pass

    def _stat_on_ch(self, _event=None):
        """换轴：只重画，不重算。

        指标在重算时已经把文件里**所有**轴一次算完了（`_stat_worker` 里
        `for ch in chans`），所以换轴只是换一列数字来看，立刻出图；
        公式（陷波频率 / Q / 平滑点）仍然用计算页那一份，只把轴代进去。

        顺手把 `_stat_ch_user` 立起来：从这一刻起统计页的轴由用户说了算，
        `_calc_to_stat` 不再跟着计算页的轴把它改回去。
        """
        self._stat_ch_user = True
        if not self._stat_rows or self._stat_busy:
            return
        if self._stat_view_mode() == "freq":
            # 「对消频段」的找线结果是按通道算的，换通道必须重算（别的视图不用）
            self._stat_go()
            return
        self._stat_render()

    # ---------------- 统计页：后台计算 ----------------

    def _stat_key_for(self, prm=None):
        """参数指纹：只有这些变了才需要重算（阈值 / 统计量 / 对齐都不用）。"""
        prm = prm or self._stat_params()
        chain = prm.get("chain")
        if chain:
            ops = tuple((str(k), round(float(f), 6),
                         None if p is None else round(float(p), 6))
                        for k, f, p in chain)
        else:
            pairs = prm.get("notches") or [(prm["f0"], prm["q"])]
            ops = tuple(("notch", round(float(a), 6), round(float(b), 6))
                        for a, b in pairs)
        return (id(self.log), ops, prm["tail"], prm["smooth"],
                prm["capb"], prm.get("npt", 0), prm.get("trim", 0),
                prm.get("cut", 0), prm.get("metric_win", 0),
                # 「对消频段」视图的找线结果是按通道算的，换通道要重算
                bool(prm.get("lines")), prm.get("lines_ch", ""),
                # 「动态阈值」的 head / 基线窗改了也要重算
                prm.get("rhead", RATIO_HEAD), prm.get("rwin", RATIO_WIN))

    def _stat_go(self, force=False):
        """开始统计。参数没变就直接重画，变了才起后台线程重算。"""
        if self.log is None:
            self._stat_draw_msg("请先打开文件（Ctrl+O）")
            return
        prm = self._stat_params()
        key = self._stat_key_for(prm)
        if (not force) and key == self._stat_key and self._stat_rows:
            self._stat_render()
            return
        self._stat_fill_channels()
        self._stat_token += 1
        self._stat_busy = True
        self._stat_rows = []
        self._stat_key = None
        self._stat_set_prog(f"计算中… 0/{self.log.n_blocks}")
        self._stat_draw_msg("计算中…\n每块按计算页的公式算一遍能量包络，块多时要几秒")
        threading.Thread(target=self._stat_worker,
                         args=(self._stat_token, prm, list(self._stat_chans),
                               key),
                         daemon=True, name="stat-metrics").start()
        self.after(120, self._stat_poll)

    def _stat_worker(self, token, prm, chans, key):
        """后台线程：逐块算指标。只往队列里塞消息，绝不碰 Tk 控件。"""
        q = self._stat_q
        try:
            log = self.log
            n = log.n_blocks
            rows = []
            # 应变片判据只对「真的有应变片」的格式开；采集记录格式（point）
            # 那一列装的是 IMU az，没有探头抬起的台阶，套这个判据会误杀
            sg_on = (bool(getattr(log, "has_strain", False))
                     and str(getattr(log, "strain_name", "")) == "应变片")
            # 「对消频段」视图：每块多跑一遍自动找线（只看一个通道，省时间）
            want_lines = bool(prm.get("lines"))
            lch = prm.get("lines_ch") or ""

            # 抽样：一个测点动辄上千块时全算要几分钟，这里按上限等间隔抽。
            # 先丢掉「计算」里取消勾选的测点，上限只作用在剩下的块上。
            excluded = set(getattr(self, "_calc_excluded", ()) or ())
            todo = [i for i in range(n)
                    if log.block_meta(i).get("point") not in excluded]
            # 测点范围：只算前 npt 个测点（0 = 全部）。按 `log.points` 的顺序
            # （就是「测点」下拉的顺序），后面的测点连盘都不读。
            npt = int(prm.get("npt") or 0)
            if npt > 0:
                keep = {p.get("point") for p in list(log.points)[:npt]}
                todo = [i for i in todo
                        if log.block_meta(i).get("point") in keep]
            capb = int(prm.get("capb") or 0)
            if capb > 0:
                # 抽样单元：普通视图按「测点」，动态阈值按「测点 × 轮次」。
                # 后者必须这样抽 —— 一个测点 192 块按测点抽 20 块，会把 50 轮
                # 抽成 20 轮（linspace 均匀跨过），「每一轮的趋势」就没了。
                # 按 (point, run) 分组后，每一轮都保证有块进来。
                if prm.get("ratio"):
                    def _unit(b):
                        return (b.get("point"), b.get("run"))
                else:
                    def _unit(b):
                        return b.get("point")
                by_unit = {}
                for i in todo:
                    by_unit.setdefault(_unit(log.block_meta(i)), []).append(i)
                if any(len(v) > capb for v in by_unit.values()):
                    todo = []
                    for lst in by_unit.values():
                        if len(lst) <= capb:
                            todo.extend(lst)
                        else:
                            pick = np.linspace(0, len(lst) - 1,
                                               capb).round().astype(int)
                            todo.extend(lst[k] for k in sorted(set(pick)))
                    todo.sort()
            total = len(todo)

            for pos, i in enumerate(todo):
                if token != self._stat_token:
                    return                      # 有更新的任务了，直接退出
                blk = log.block_meta(i)
                strain, imu = log.load_block(i)

                # 应变片有效性：末端没有离散台阶的整条作废（见 strain_gate）
                # 判据阈值取统计页「判据…」里那一份（默认 1000 / 3 / 6）
                sg = None
                if sg_on and len(strain):
                    sg = strain_gate(np.asarray(strain[:, 2], dtype=float),
                                     self._sg_jump, self._sg_jr, self._sg_flat)

                t = None
                series = {}
                if len(imu):
                    t = np.asarray(imu[:, 1], dtype=float)
                    for ch in chans:
                        if ch == "raw":
                            continue
                        col = imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)]
                        if np.isfinite(col).any():
                            series[ch] = col
                if len(strain) and "raw" in chans:
                    series["raw"] = np.asarray(strain[:, 2], dtype=float)
                    if t is None:
                        t = np.asarray(strain[:, 1], dtype=float)

                fs = _estimate_fs(t) if t is not None else None
                filt = _make_filters(fs) if fs else None
                # 起始点 / 截断点（V36 两种口径）：
                #   默认 —— 这段是**对消的拟合段**：指标仍按整块算，
                #           只有 cancel / auto 在这段里找线、拟合幅相，
                #           减的时候减整块（和计算页左图一致）。
                #   勾了「指标也只算这段」—— 老口径：数据被截，指标只算这段。
                trim = int(prm.get("trim") or 0)
                keep = int(prm.get("cut") or 0)
                metric_win = bool(prm.get("metric_win"))
                if metric_win:
                    # 老口径：先砍前 N 点，再在剩下的里取末尾 M 点
                    if trim > 0 and t is not None and t.size > trim:
                        t2 = t[trim:] - float(t[trim])
                        trimmed = {}
                        for ch, sig in series.items():
                            arr = np.asarray(sig, dtype=float)
                            trimmed[ch] = arr[trim:] if arr.size > trim else arr
                        series = trimmed
                        t = t2
                    if keep > 0:
                        if t is not None:
                            n_now = t.size
                        else:                       # 没有时间列时看第一个通道
                            n_now = (next(iter(series.values())).size
                                     if series else 0)
                        if n_now > keep:
                            if t is not None:
                                t = t[-keep:] - float(t[-keep])
                            series = {ch: np.asarray(sig, dtype=float)[-keep:]
                                      for ch, sig in series.items()}
                m = {}
                fidx_map = {}
                for ch, sig in series.items():
                    arr = np.asarray(sig, dtype=float)
                    fidx = None
                    if not metric_win:
                        # 拟合段按**这一路自己的点数**算（应变片和 IMU 点数不同）
                        w = _fit_window(arr.size, trim, keep)
                        if w is not None:
                            fidx = np.arange(w[0], w[1])
                    fidx_map[ch] = fidx
                    m[ch] = block_metrics(arr, t, fs, prm["f0"], prm["q"],
                                          prm["tail"], prm["smooth"],
                                          snr_th=prm.get("snr"), filt=filt,
                                          notches=prm.get("notches"),
                                          chain=prm.get("chain"),
                                          fit_idx=fidx)
                # 「动态阈值」视图：每块多算一遍「峰值 ÷ 底噪」的倍率。
                # 只多一次 base_sub，比能量包络便宜得多；别的视图不算。
                rto = None
                if prm.get("ratio"):
                    rto = {ch: ratio_metrics(sig, prm.get("rhead"),
                                             prm.get("rwin"), prm.get("tail"))
                           for ch, sig in series.items()}
                rows.append(dict(idx=i, point=blk.get("point"),
                                 x=blk.get("x"), y=blk.get("y"),
                                 sample=blk.get("sample"),
                                 run=blk.get("run"), m=m, sg=sg,
                                 ratio=rto,
                                 lines=(auto_lines(np.asarray(series[lch],
                                                              dtype=float), fs,
                                                   fit_idx=fidx_map.get(lch))
                                        if (want_lines and lch in series and fs)
                                        else None),
                                 fs=fs))
                if pos % 8 == 0 or pos == total - 1:
                    q.put(("prog", token, pos + 1, total))
            q.put(("done", token, rows, key))
        except Exception as e:                  # noqa: BLE001
            q.put(("err", token, f"{type(e).__name__}: {e}"))

    def _stat_poll(self):
        """主线程轮询后台进度（Tk 不是线程安全的，只在主线程动控件）。"""
        try:
            while True:
                msg = self._stat_q.get_nowait()
                kind = msg[0]
                if kind == "prog":
                    _, tok, i, n = msg
                    if tok == self._stat_token:
                        self._stat_set_prog(
                            f"计算中… {i}/{n}（{i * 100 // max(n, 1)}%）")
                elif kind == "done":
                    _, tok, rows, key = msg
                    if tok == self._stat_token:
                        self._stat_rows = rows
                        self._stat_key = key
                        self._stat_busy = False
                        self._stat_set_prog(
                            f"完成：{len(rows)} 块 / {self.log.n_blocks} 块")
                        self._stat_render()
                        return
                elif kind == "err":
                    _, tok, txt = msg
                    if tok == self._stat_token:
                        self._stat_busy = False
                        self._stat_set_prog("计算失败")
                        self._stat_draw_msg("统计失败：\n" + txt)
                        return
        except queue.Empty:
            pass
        if self._stat_busy:
            self.after(120, self._stat_poll)

    def _stat_sash_init(self, event=None):
        """首次布局时把分隔条放到 60%：左边留图，右边留表。"""
        if self._stat_sash_done:
            return
        w = event.width if event is not None else 0
        if w < 500:
            return
        self._stat_sash_done = True

        def _place():
            try:
                # tk.PanedWindow 用 sash_place(index, x, y)；ttk 才是 sashpos
                self.stat_body.sash_place(0, int(w * 0.58), 0)
            except Exception:       # noqa: BLE001
                pass

        # 等几何管理把首次布局跑完再放分隔条，否则会被它覆盖回去
        self.after(150, _place)

    def _stat_set_prog(self, text):
        try:
            self.stat_prog.configure(text=text)
        except tk.TclError:
            pass

    # ---------------- 统计页：重绘 ----------------

    def _stat_render_later(self, delay=80):
        """合并短时间内的多次重绘（拖滑块时别每一像素都重画一遍）。"""
        if self._stat_job:
            try:
                self.after_cancel(self._stat_job)
            except tk.TclError:
                pass
        self._stat_job = self.after(delay, self._stat_flush)

    def _stat_flush(self):
        self._stat_job = None
        self._stat_render()

    def _stat_show_ratio_bar(self, on):
        """「动态阈值」那一行参数只在选中该视图时出现，别的视图不占高度。

        上面两行工具栏已经排满了（第二行要 1300 px、实际只有 1120），
        所以这两个参数不能挤进去。
        """
        bar = getattr(self, "stat_ratio_bar", None)
        if bar is None:
            return
        try:
            shown = bool(bar.winfo_ismapped())
            if on and not shown:
                # 插在「公式 / 导出」那一行前面（pack 默认会排到最后，
                # 那就跑到公式行下面去了）
                anchor = getattr(self, "stat_formula", None)
                kw = {"before": anchor.master} if anchor is not None else {}
                bar.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 2), **kw)
            elif not on and shown:
                bar.pack_forget()
        except tk.TclError:
            pass

    def _stat_on_view(self, _event=None):
        """换视图。

        前三种视图共用同一批指标，只重画；「对消频段」要在每块上额外跑
        一遍自动找线（结果不存在行里），所以第一次切过去必须重算一遍。
        """
        self._stat_show_ratio_bar(self._stat_view_mode() == "ratio")
        if self._stat_view_mode() == "freq":
            need = any(r.get("lines") is None for r in (self._stat_rows or []))
            if need or not self._stat_rows:
                self._stat_go()
                return
        if self._stat_view_mode() == "ratio":
            # 倍率是另一套口径（不差分 / 不陷波），切过来第一次必须补算一遍。
            # 走 force：ratio 这个开关不在参数指纹里（切来切去不该反复重算），
            # 所以只能靠「行里有没有 ratio」判断，缺了就得强制算。
            need = any(r.get("ratio") is None for r in (self._stat_rows or []))
            if need or not self._stat_rows:
                self._stat_go(force=True)
                return
        self._stat_render()

    def _stat_on_show(self):
        """切到统计页：没算过就开算；参数被别处改过（比如计算页同步）也重算。"""
        if self.log is None:
            self._stat_draw_msg("请先打开文件（Ctrl+O）")
            return
        if self._stat_busy:
            return
        if not self._stat_rows or self._stat_key_for() != self._stat_key:
            self._stat_go()
        else:
            self._stat_render()

    ALIGN_HINTS = {"尾部对齐": "每次采集的末点摆到 0，往左是撞击前多少 ms",
                   "峰值对齐": "每次采集的撞击峰摆到 0",
                   "窗口归一化": "按块内位置 0–100% 摆"}

    def _stat_on_align(self, _event=None):
        """换对齐方式：只重画，不重算（对齐只影响怎么摆，不影响指标）。"""
        try:
            self.stat_align_hint.configure(
                text=self.ALIGN_HINTS.get(self.stat_align_var.get(), ""))
        except tk.TclError:
            pass
        self._stat_render()

    def _stat_on_data_changed(self):
        """主界面换块/换文件：统计页只在可见时重画（不可见就等切过去再说）。"""
        if not getattr(self, "stat_fig", None):
            return
        try:
            visible = str(self.nb.select()) == str(self.page_stat)
        except tk.TclError:
            return
        if not visible:
            return
        # 换了文件 / 计算页换了公式 / 还没算过 → 必须重算，不能只重画，
        # 否则切文件后统计页会停在上一个文件的结果上
        if (not self._stat_rows) or self._stat_key_for() != self._stat_key:
            self._stat_on_show()
            return
        if self.stat_mode_var.get() != "当前测点":
            return          # 全数据点模式与「当前是第几块」无关，不用跟着翻页重画
        self._stat_on_show()

    def _stat_render(self):
        """按当前模式重画整页。"""
        if not getattr(self, "stat_fig", None):
            return
        # 参数行跟着视图走（切文件 / 程序里改视图时也要跟上）
        self._stat_show_ratio_bar(self._stat_view_mode() == "ratio")
        if self.log is None:
            self._stat_draw_msg("请先打开文件（Ctrl+O）")
            return
        # 换了文件：选中的坐标作废（新文件里同坐标是另一批数据，留着会误导）
        if self._stat_pick and self._stat_pick_log is not self.log:
            self._stat_pick = None
        if self._stat_freq_pick and self._stat_freq_log is not self.log:
            self._stat_freq_pick = None
        ch = self.stat_ch_var.get() or self._stat_default_channel()
        rows, nbad = self._stat_pick_rows(ch)
        if self._stat_view_mode() == "freq":
            # 「对消频段」不按 SNR 过滤：az 是平的（SNR 算不出）也一样有干扰线，
            # 这里要的是「这块减掉了什么频率」，和指标能不能算无关
            rows = [r for r in (self._stat_rows or [])
                    if r.get("lines") is not None]
            nbad = 0
        if self._stat_view_mode() == "ratio":
            # 「动态阈值」同理：倍率算的是「峰值 ÷ 底噪」，块本身过不过 SNR
            # 判据跟它没关系。而且倍率低的点正是要看的那些，不能先被筛掉。
            rows = [r for r in (self._stat_rows or [])
                    if (r.get("ratio") or {}).get(ch) is not None]
            nbad = 0
        point_mode = self.stat_mode_var.get() == "当前测点"
        # SG 视图看「全部记录」（含失效），和「记录范围」无关；
        # 当前测点模式没有热点图，视图下拉是置灰的，不用算
        sgr = (self._stat_sg_rows()
               if (self._stat_view_mode() == "sg" and not point_mode) else [])
        if not rows and not sgr:
            if self._stat_busy:
                self._stat_draw_msg("计算中…")
            elif nbad:
                self._stat_draw_msg(
                    f"通道 {ch} 的 {nbad} 条记录全部因应变片失效被剔除\n"
                    f"把「记录范围」切到「全部记录」可以看全量")
            elif not self._stat_rows and self._calc_excluded:
                self._stat_draw_msg(
                    "参与计算的测点都被勾掉了\n"
                    "在测点下拉里把勾去掉即可重新算上")
            else:
                self._stat_draw_msg(
                    f"通道 {ch} 没有可用数据\n"
                    f"（本文件有 {len(self._stat_rows)} 块记录）")
            return
        th = self._stat_threshold()
        self._stat_formula_text(ch)
        # 对齐只影响「当前测点」左侧那张波形叠加图；
        # 全数据点模式下面是柱状图，没有叠加，置灰免得白拖
        try:
            self.stat_align_cb.configure(
                state="readonly" if point_mode else "disabled")
            self.stat_align_hint.configure(
                text=(self.ALIGN_HINTS.get(self.stat_align_var.get(), "")
                      if point_mode else "（只在「当前测点」模式用）"))
        except (AttributeError, tk.TclError):
            pass
        # 「视图」只决定全数据点那张图看什么，当前测点模式没有热点图，置灰
        try:
            self.stat_view_cb.configure(
                state="disabled" if point_mode else "readonly")
        except (AttributeError, tk.TclError):
            pass
        if point_mode:
            self._stat_render_point(rows, ch, th, nbad)
        else:
            self._stat_render_grid(rows, ch, th, nbad, sgr)

    def _stat_formula_wrap(self, event=None):
        """公式那一行按剩余宽度换行。

        这一行是「一条表达式 + 噪声 / 撞击峰 / SNR 三段说明」，长度随公式变，
        1440 宽的窗口就已经差 40 px 了（右边的「导出 CSV」「完成：n/m 块」会被切）。
        这里按 label 实际拿到的宽度设 wraplength：宽了单行，窄了折两行，
        一个字的说明都不丢。改幅小于 12 px 就不动，避免和 <Configure> 互相触发。
        """
        lbl = getattr(self, "stat_formula", None)
        if lbl is None:
            return
        try:
            # 不能拿 lbl.winfo_width() 当可用宽度：label 是按 reqwidth 摆的，
            # 而 reqwidth 又由 wraplength 决定 —— 用它等于自己咬自己，
            # 每缩一次窗口 wrap 就小一圈，最后折成一堆窄行（实测会一路缩到
            # 228 px）。改成「父行宽度 − 右侧兄弟的宽度」，两个数都和 label
            # 无关，来回缩放能稳定回到同一个值。
            par = lbl.master
            used = 0
            for w in par.pack_slaves():
                if w is lbl:
                    continue
                # 取 req 和实宽的较大者：pack 会把右侧控件压窄，只看实宽
                # 会少算，wrap 偏大一点就被右边缘切掉。
                used += max(w.winfo_reqwidth(), w.winfo_width())
            base = (event.width if event is not None and event.width > 60
                    else par.winfo_width())
            avail = base - used - 16
            if avail <= 60:
                # 首帧还没排版，退回行宽估算
                avail = max(0, (event.width if event is not None else 0) - 280)
            if avail <= 60:
                return
            want = max(160, int(avail) - 4)
            cur = int(float(lbl.cget("wraplength") or 0))
            if abs(cur - want) > 12:
                lbl.configure(wraplength=want)
        except (tk.TclError, ValueError, TypeError):
            pass
        except (tk.TclError, ValueError, TypeError):
            pass

    def _stat_expr_for(self, ch, expr, calc_ch):
        """把计算页公式里的「轴」换成统计页当前选的轴，其余原样保留。

        只动 `notch(轴, …)` / `cancel(轴, …)` / `denoise(轴, …)` 的第一个参数
        （能量包络的固定结构，见 `_parse_calc_expr`）。表达式里没有这些、
        或者拿不准轴名时原样返回 —— 宁可不换，也不能把公式显示歪了。

        注意：这里只是**显示**用。真正的计算走 `block_metrics(sig, …)`，
        轴是靠传进去的那一列信号决定的，和这行字无关。
        """
        if not expr or ch == "raw" or not calc_ch or ch == calc_ch:
            return expr
        pat = (r"(?i)\b(autocancel|notch|cancel|denoise)\(\s*"
               + re.escape(str(calc_ch)) + r"\s*([,)])")
        try:
            return re.sub(pat, lambda m: f"{m.group(1)}({ch}{m.group(2)}",
                          expr, count=1)
        except re.error:
            return expr

    def _stat_formula_text(self, ch):
        """灰色那行：直接显示**计算页**的公式（统计页不自己拼、也不让改）。

        统计页只负责「怎么判」（尾段、阈值）和「抽多少块」，
        陷波频率 / Q / 平滑点全部以计算页为准。

        通道在统计页是可以换的（`_stat_on_ch`）：换了轴以后，这里把公式里的
        轴名换成当前选的轴再显示 —— 不然选着 AZ 却写着 notch(ay, …)，看着像没生效。
        除轴以外的部分（频率 / Q / 平滑点 / 外层函数）一个字都不改。

        整行的结构固定两段：**计算页公式原文** + 「噪声 / 撞击峰 / SNR」三句判据解释。
        公式后面不加任何注脚（多级陷波也不加），公式长什么样就显示什么样。
        """
        prm = self._stat_params()
        calc = getattr(self, "_calc_prm", None)
        name = ch.upper() if ch != "raw" else self._strain_name()
        if calc and calc.get("expr"):
            expr = self._stat_expr_for(ch, calc["expr"], calc.get("ch"))
            head = f"公式（计算页）：{expr}"
            if expr != calc["expr"]:
                head += f"（轴 → {name}）"
        else:
            head = (f"公式（计算页）：还没设 → 暂用默认 "
                    f"notch({name}, {prm['f0']:g}, {prm['q']:g})，"
                    f"movmean 平滑 {prm['smooth']} 点")
        # 这一段**只放公式原文 + 判据解释**（10-31 用户要求）：多级陷波时
        # 不要再追加「［实际陷波 …］」之类的注脚，公式长什么样就写什么样，
        # 后面固定跟「噪声 / 撞击峰 / SNR」三句说明。
        # 「动态阈值」视图比的是倍率、不走计算页公式，这一行跟着换口径，
        # 否则会拿 SNR 的三句说明去理解倍率（11-06 用户报的问题）。
        if self._stat_view_mode() == "ratio":
            # 这一行故意写短：它和右边「导出 CSV / 完成 n/m 块」共用一行，
            # 1000 宽的窗口只有 450 px 出头，写全「单次 = …　综合 = …」会被切。
            # 单次 / 综合的说明已经写在两张图的标题里，这里只留计算公式。
            txt = (f"倍率 = 峰值 / 底噪"
                   f"　　底噪 = max((前 {prm['rhead']} 点 − 中位)²)"
                   f"　　峰值 = max({prm['rwin']:g} 点基线后² 的最后 "
                   f"{prm['tail']:g}%)")
        else:
            txt = (f"{head}"
                   f"　　噪声 = max(n 前 {100 - prm['tail']:g}%)"
                   f"　　撞击峰 = max(n 后 {prm['tail']:g}%)"
                   f"　　SNR = 撞击峰 / 噪声")
        try:
            self.stat_formula.configure(text=txt)
            # 换文本会让 reqwidth 变，但此时还没重排；排到空闲再按新宽度折行
            self.stat_formula.after_idle(
                lambda: self._stat_formula_wrap(None))
        except tk.TclError:
            pass

    def _stat_draw_msg(self, text):
        fig = self.stat_fig
        fig.clear()
        ax = fig.add_subplot(111)
        ax.set_axis_off()
        ax.text(.5, .5, text, ha="center", va="center", fontsize=11,
                color="#888888", transform=ax.transAxes, linespacing=1.6)
        self.stat_canvas.draw_idle()

    # ---- 全数据点模式 ----

    def _stat_render_grid(self, rows, ch, th, nbad=0, sgr=None):
        fig = self.stat_fig
        fig.clear()
        if self._stat_view_mode() == "sg" and not sgr:
            # 没有应变片列（point 格式那一列装的是 az）就没有体检可看
            self._stat_draw_msg(
                "本文件没有应变片数据，画不出 SG 视图\n"
                "SG 视图要有「应变片」那一列（采集记录格式里那列是 az，不算）")
            return
        if not self._stat_grid_figure(fig, rows, ch, th, nbad, rows_all=sgr):
            self._stat_draw_msg("本文件没有网格坐标（扁平记录）\n"
                                "请把「模式」切到「当前测点」")
            return
        self.stat_canvas.draw_idle()
        if self._stat_view_mode() == "freq":
            # 对消频段：右边给频段汇总；点阵图上点过就是该测点的频段分布
            self._stat_fill_freq_table(rows, ch)
            return
        if self._stat_view_mode() == "ratio":
            # 动态阈值：点过格子就是该测点逐轮，没点就是按 K 排序的汇总
            if self._stat_pick and self._stat_fill_ratio_pick(
                    rows, ch, self._stat_pick[0], self._stat_pick[1]):
                return
            self._stat_fill_ratio_table(rows, ch, th)
            return
        sg_view = (self._stat_view_mode() == "sg" and sgr)
        # 点了格子 → 右侧换成「这个测点所有块的分布」；没点就是按测点汇总。
        # 点到的坐标在这个文件里找不到（换了文件）时自动退回汇总，不用手工清。
        if self._stat_pick and self._stat_fill_pick_table(
                rows, ch, th, nbad, sg_rows=sgr if sg_view else None):
            return
        if sg_view:
            self._stat_fill_sg_table(sgr)
        else:
            self._stat_fill_grid_table(rows, ch, th, nbad)

    # ---- 「动态阈值」视图（倍率 / 比例） ----

    RUN_AUTO = "自动（最后一轮）"

    def _stat_ratio_table(self, rows, ch):
        """把逐块倍率整理成「轮 × 测点」：单次（某一轮）与综合（全部轮次）。

        V49 口径（2026-11-07 用户指定：**不再归一化**）：

        1. **同一轮同一测点的多块先取聚合**（中位 / 均值，看「聚合」下拉）。
           同一次调平里同一个点撞了 3~6 次，速度、阈值都一样，先合成一个数
           —— 这就是「这一次调平、这个点的倍率」`raw_run`。**原始倍率，不做
           任何除法**，10 就是 10，不再压成 0~1。
        2. **综合** = 该测点全部轮次的块合在一起取聚合 → `med`；另给最大值
           `mx`、块数 `n`、跨轮 IQR（各轮倍率的 (q3-q1)/中位）。
        3. `krel` = 该点中位 ÷ 全点中位（≈1 = 中等强度）。**只给「建议阈值」
           用** —— 固件要的是一个相对倍数（阈值 = 基础阈值 × 该比例），不是
           0~1 的归一化；表格里这一列叫「相对强度」。

        返回 dict：
          keys [(x,y)]  pt {(x,y): 测点号}  runs [轮次]
          med / mx / krel / iqr / n     {(x,y): 值}
          level [(轮次, 该轮中位, 该轮最大)]    看整体漂移
          raw_run / cnt_run {轮次: {(x,y): 值}}  单次图就是 raw_run[轮次]
          vals {(x,y): [(轮次, 倍率), ...]}      单点明细用（按文件顺序）
        """
        agg = self.stat_agg_var.get()
        per = {}          # run -> {(x,y): [倍率, ...]}
        allv = {}         # (x,y) -> [(run, 倍率), ...]   全轮合并
        pt = {}
        for r in rows:
            d = (r.get("ratio") or {}).get(ch)
            if not d or not d.get("ok"):
                continue
            x, y = r.get("x"), r.get("y")
            if x is None or y is None:
                continue
            v = float(d.get("ratio", float("nan")))
            if not np.isfinite(v) or v <= 0:
                continue
            kk = (x, y)
            pt.setdefault(kk, r.get("point"))
            per.setdefault(r.get("run"), {}).setdefault(kk, []).append(v)
            allv.setdefault(kk, []).append((r.get("run"), v))

        raw_run, cnt_run, level = {}, {}, []
        for run in sorted(per, key=lambda s: (s is None, s)):
            vals = {}
            for kk, v in per[run].items():
                m = _agg(v, agg)
                if np.isfinite(m) and m > 0:
                    vals[kk] = m
            # 一张「空间分布」图至少要有两个点才谈得上分布
            if len(vals) < 2:
                continue
            raw_run[run] = vals
            cnt_run[run] = {kk: len(per[run][kk]) for kk in vals}
            level.append((run, float(_agg(list(vals.values()), agg)),
                          float(max(vals.values()))))

        keys = sorted({kk for d in raw_run.values() for kk in d})
        MED, MX, KREL, IQR, N = {}, {}, {}, {}, {}
        # 全点基准：每个测点先算自己的中位，再取这些中位的中位（每点等权，
        # 不会因为某个点的块多就把基准拉过去）
        _pm = [_agg([v for _r, v in allv[kk]], agg)
               for kk in keys if kk in allv]
        _base = float(np.median(_pm)) if _pm else float("nan")
        for kk in keys:
            vs = [v for _r, v in allv.get(kk, [])]
            if not vs:
                continue
            MED[kk] = _agg(vs, agg)
            MX[kk] = float(np.max(vs))
            N[kk] = len(vs)
            # 跨轮离散度：拿「每轮这个点的倍率」算，不再用归一化值
            rv = np.asarray([raw_run[r][kk] for r in raw_run
                             if kk in raw_run[r]], dtype=float)
            rv = rv[np.isfinite(rv)]
            if rv.size > 2:
                q1, q3 = np.percentile(rv, [25, 75])
                m = float(np.median(rv))
                IQR[kk] = (q3 - q1) / m if m else float("nan")
            if np.isfinite(_base) and _base > 0:
                KREL[kk] = MED[kk] / _base

        return dict(keys=keys, pt=pt, runs=[r for r in raw_run],
                    med=MED, mx=MX, krel=KREL, iqr=IQR, n=N,
                    level=level, agg=agg,
                    raw_run=raw_run, cnt_run=cnt_run, vals=allv)

    @staticmethod
    def _ratio_grid(tb, key):
        """{(x,y): 值} → (xs, ys, 矩阵, 块数矩阵)。

        `key` 可以是 tb 里的名字（"med" / "raw" …），也可以直接传一个
        {(x,y): 值} 字典 —— 「单次」图就是拿 `raw_run[轮次]` 这样传的。
        """
        xs = sorted({k[0] for k in tb["keys"]})
        ys = sorted({k[1] for k in tb["keys"]})
        d = tb[key] if isinstance(key, str) else (key or {})
        A = np.full((len(ys), len(xs)), np.nan)
        C = np.zeros((len(ys), len(xs)), dtype=int)
        for (x, y), v in d.items():
            if x not in xs or y not in ys:
                continue
            i, j = ys.index(y), xs.index(x)
            A[i, j] = v
            C[i, j] = tb["n"].get((x, y), 0)
        return xs, ys, A, C

    def _stat_cur_run(self, runs):
        """当前选中的那一轮：下拉填的是「第 N 次」，找不到就退回最后一轮。"""
        var = getattr(self, "stat_run_var", None)
        s = str(var.get()) if var is not None else ""
        m = re.match(r"第\s*(-?[\d.]+)\s*次", s)
        if m:
            want = float(m.group(1))
            for r in runs:
                if r is not None and abs(float(r) - want) < 1e-9:
                    return r
        return runs[-1] if runs else None

    def _stat_fill_run_combo(self, runs):
        """「本轮」下拉：选项跟着文件里的轮次走，当前值不在列表里就回到自动。"""
        cb = getattr(self, "stat_run_cb", None)
        if cb is None:
            return
        vals = [self.RUN_AUTO] + [f"第 {r:g} 次" for r in runs if r is not None]
        try:
            if list(cb.cget("values")) != vals:
                cb.configure(values=vals)
            if self.stat_run_var.get() not in vals:
                self.stat_run_var.set(vals[0])
        except tk.TclError:
            pass

    def _stat_ratio_figure(self, fig, rows, ch, nbad=0):
        """动态阈值视图：上「单次」、下「综合」，两张都是原始倍率。

        V49（2026-11-07）：**不再归一化**，只留两张图。
        V49.1（2026-11-08）：由 1×2 横排改成 **2×1 上下叠**。横排时统计页
        左栏只有 600~700 px，两张图各剩 300 px 出头，整块图区被拉成一条横向
        长带，格子挤、色标还互相压；上下叠之后每张图都能占满左栏宽度，
        5×5 的格子反而更宽裕（项目里「热床差值」页早就验证过这个结论）。

          上 单次 —— 下拉「本轮」选第几次调平。同一次调平、同一个速度、
                    同一个阈值下，各个测点撞出来的倍率。看它跟位置相不相关。
          下 综合 —— 全部轮次的块合并后，每个点的中位倍率。看整体规律。

        两张都是原始倍率（十几到一百多的量级），**不再除以本轮最大值**，
        所以各自按自己的范围上色：综合是几十轮的中位，峰谷被平均掉，范围
        天然比单次窄。跨图比颜色没意义，要比就看格子里的数字。
        """
        tb = self._stat_ratio_table(rows, ch)
        self._stat_fill_run_combo(tb["runs"])
        if not tb["keys"]:
            return False
        xs = sorted({k[0] for k in tb["keys"]})
        ys = sorted({k[1] for k in tb["keys"]})
        run = self._stat_cur_run(tb["runs"])
        _, _, A1, _ = self._ratio_grid(tb, tb["raw_run"].get(run, {}))
        _, _, A2, _ = self._ratio_grid(tb, tb["med"])
        if fig is getattr(self, "stat_fig", None):
            self._stat_heat_axes = []

        # 上下叠放后只剩一条右边界，不存在「左图色标压右图 Y 标签」的问题；
        # 但左边界要留够 Y 轴标签，两图之间要留够「上图 x 标签 + 下图标题」。
        try:
            fig_px = float(fig.get_size_inches()[0]) * float(fig.dpi)
            fig_py = float(fig.get_size_inches()[1]) * float(fig.dpi)
        except (AttributeError, TypeError, ValueError):
            fig_px, fig_py = 1000.0, 700.0
        wide = fig_px >= 900.0
        # 上下叠放后每张图独占整行宽度，600 px 的画布也放得下完整标题；
        # 以前 1×2 并排时每张只剩 300 px，才需要 900 px 以上才敢写全。
        long_title = fig_px >= 560.0
        # 小窗口（1000×700）时画布只有 ~380×400：两张图上下叠，高度各剩
        # 150 px 出头，X/Y 轴标签很容易顶到画布边缘被切。矮画布多留上下、
        # 压紧图间距；窄画布左边多让一点给「Y (mm)」。
        short = fig_py < 560.0
        narrow = fig_px < 520.0
        left = 0.14 if narrow else (0.082 if wide else 0.115)
        right = 0.905 if narrow else 0.915
        top = 0.900 if short else 0.925
        bottom = 0.115 if short else 0.078
        hspace = 0.46 if short else 0.58

        gs = GridSpec(2, 1, figure=fig,
                      left=left, right=right, top=top, bottom=bottom,
                      hspace=hspace, height_ratios=[1, 1])
        ax1 = fig.add_subplot(gs[0, 0])
        ax2 = fig.add_subplot(gs[1, 0])

        def _span(A):
            f = A[np.isfinite(A)]
            if not f.size:
                return float("nan"), float("nan"), 0
            return float(f.min()), float(f.max()), int(f.size)


        # 左：单次（选中的那一次调平）
        lo1, hi1, n1 = _span(A1)
        rlab = (f"第 {run:g} 次调平" if run is not None else "无轮次信息")
        if n1:
            t1 = (f"单次 · {rlab}　倍率 {lo1:.1f} ~ {hi1:.1f}（{n1} 点）"
                  if long_title else f"单次 {rlab}")
            self._stat_heat(ax1, xs, ys, A1, None, t1, "RdYlBu_r",
                            vmin=lo1, vmax=hi1, fmt=lambda v: f"{v:.0f}")
        else:
            ax1.clear()
            ax1.set_axisoff()
            ax1.text(.5, .5, "这一轮没有可用数据\n换一次调平看看",
                     ha="center", va="center", fontsize=9, color="#888888",
                     transform=ax1.transAxes, linespacing=1.6)

        # 右：综合（全部轮次）
        lo2, hi2, n2 = _span(A2)
        nrun = len(tb["runs"])
        t2 = (f"综合 · 全部 {nrun} 轮中位　倍率 {lo2:.1f} ~ {hi2:.1f}"
              f"（{n2} 点）" if long_title else f"综合 {nrun} 轮")
        if n2:
            self._stat_heat(ax2, xs, ys, A2, None, t2, "RdYlBu_r",
                            vmin=lo2, vmax=hi2, fmt=lambda v: f"{v:.0f}")
        else:
            ax2.clear()
            ax2.set_axisoff()
            ax2.text(.5, .5, "没有可画的数据", ha="center", va="center",
                     fontsize=9, color="#888888", transform=ax2.transAxes)
        return True

    def _stat_fill_ratio_table(self, rows, ch, th):
        """右侧汇总：按综合倍率（中位）从大到小排。

        列口径（V49，**不归一化**）：
          中位倍率 / 最大倍率  —— 该点全部轮次的所有块合在一起算
          跨轮 IQR %          —— 各轮这个点倍率的 (q3-q1)/中位，越小越稳
          建议阈值            —— 基础阈值 × (该点中位 ÷ 全点中位)，比例限
                                 0.5~2；这是固件要的那个相对倍数，不是归一化
        """
        tb = self._stat_ratio_table(rows, ch)
        if not tb["keys"]:
            return False
        base = float(th)
        heads = ["测点", "X", "Y", "块数", "中位倍率", "最大倍率",
                 "跨轮IQR", "建议阈值"]
        widths = [44, 38, 38, 42, 66, 66, 60, 74]
        body = []
        for kk in sorted(tb["keys"],
                         key=lambda k: -(tb["med"].get(k) or 0)):
            med = tb["med"].get(kk, float("nan"))
            mx = tb["mx"].get(kk, float("nan"))
            krel = tb["krel"].get(kk, float("nan"))
            iq = tb["iqr"].get(kk, float("nan"))
            # K(相对) 夹在 [RATIO_K_MIN, RATIO_K_MAX] 再乘基础阈值：弱耦合点
            # （0.5 那种）不能把阈值一路压到噪声里去，否则天天误触发
            kc = (min(max(krel, RATIO_K_MIN), RATIO_K_MAX)
                  if np.isfinite(krel) else float("nan"))
            # 越偏离 1（全点中位）越红：偏强要防误触发，偏弱要防漏触发
            dev = abs(krel - 1.0) if np.isfinite(krel) else 0.0
            tag = "g" if dev <= 0.15 else ("y" if dev <= 0.35 else "r")
            body.append(((
                tb["pt"].get(kk, ""), _fnum(kk[0], 0), _fnum(kk[1], 0),
                tb["n"].get(kk, 0), _fnum(med, 1), _fnum(mx, 1),
                "—" if not np.isfinite(iq) else f"{iq * 100:.0f}%",
                _fnum(base * kc, 2),
            ), tag))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("ratio")
        try:
            self.stat_tbl_title.configure(
                text=f"按综合倍率从大到小（{len(body)} 个点）"
                     f"　中位/最大 = 全部 {len(tb['runs'])} 轮合并"
                     f"　建议阈值 = {base:g} × 相对强度"
                     f"（限 {RATIO_K_MIN:g}~{RATIO_K_MAX:g}）"
                     f"　点格子看逐轮")
        except tk.TclError:
            pass
        return True

    def _stat_fill_ratio_pick(self, rows, ch, x, y):
        """点中热点图上的格子 → 这个测点逐轮的倍率。

        V49：不再有归一化列。只列 轮次 / 倍率 / 块数——这一列就是「单次图」
        里该格子在每一次调平时的原始值，按大小排序，最大最小一眼看到。
        """
        tb = self._stat_ratio_table(rows, ch)
        kk = (x, y)
        if kk not in tb["med"]:
            return False
        heads = ["第几次", "倍率", "块数"]
        widths = [66, 78, 56]
        items = [(tb["raw_run"][run][kk], run) for run in tb["runs"]
                 if kk in tb["raw_run"].get(run, {})]
        # 再点同一格翻转排序方向（和别的视图一致）
        _desc = bool(getattr(self, "_stat_pick_desc", True))
        base = float(tb["med"].get(kk, float("nan")) or float("nan"))
        items.sort(key=lambda t: -t[0] if _desc else t[0])
        body = []
        for rv, run in items:
            # 跟本点中位比：高 15% 以上标红、低 15% 以下标绿，中间黄
            d = (rv / base - 1.0) if np.isfinite(base) and base > 0 else 0.0
            body.append(((
                "—" if run is None else f"{run:g}",
                _fnum(rv, 1),
                tb["cnt_run"][run].get(kk, 0),
            ), "r" if d > 0.15 else ("g" if d < -0.15 else "y")))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("ratiopick")
        iq = tb["iqr"].get(kk, float("nan"))
        try:
            self.stat_tbl_title.configure(
                text=f"测点 ({x:g}, {y:g}) 逐轮　综合中位 = {base:.1f}"
                     f"（跨轮 IQR "
                     f"{'—' if not np.isfinite(iq) else f'{iq * 100:.0f}%'}）"
                     f"　按倍率从大到小")
        except tk.TclError:
            pass
        return True

    # ---- 「对消频段」视图的公共小工具 ----

    @staticmethod
    def _freq_clusters(freqs):
        """把一串频率按 `SCAN_MERGE_HZ` 聚成频段。

        返回 [(中心 Hz, [f...]), ...]，按根的条数从多到少。
        聚类不能按整数 round：实测 250 Hz 那根会漂 ±1 Hz，round 会把
        249 / 250 劈成两簇，看着像两根不同的线。
        """
        cl = []
        for f0 in sorted(float(x) for x in freqs):
            for c in cl:
                if abs(f0 - float(np.mean(c))) <= SCAN_MERGE_HZ:
                    c.append(f0)
                    break
            else:
                cl.append([f0])
        out = [(float(np.mean(c)), c) for c in cl]
        out.sort(key=lambda t: -len(t[1]))
        return out

    @staticmethod
    def _stat_freq_dom(row):
        """一块的主导噪声频点：lines 里峰/谱底最高的那根。返回 (f, ratio) 或 None。

        用户口径「基本最大的噪声频点就行」—— 每块只留最显眼的一根，
        一堆弱线不掺进来，平面图和分布表才看得清。
        """
        ls = row.get("lines") or []
        if not ls:
            return None
        f0, ratio, _amp = max(ls, key=lambda t: float(t[1]))
        return float(f0), float(ratio)

    def _stat_freq_cells(self):
        """按坐标归并**每块的全部干扰线**：{(x, y): [块, ...]}。

        每个块记成::

            {"sample": 第几次采样, "idx": 块下标,
             "dom":    (主导频率, 峰/谱底),      # 平面图按它上色
             "lines":  [(f, 峰/谱底), ...]}       # 这一块所有过判据的线

        V37 之前这里只存「每块最强的那一根」，点开坐标只能看到各块的主导频段，
        同一个点还有哪些别的干扰线完全看不到 —— 用户要的正是后者，所以全存。

        返回 (cells, skipped)：skipped = 没有坐标 / 一根线都没找到的块数。
        """
        cells = {}
        skipped = 0
        for r in (self._stat_rows or []):
            ls = r.get("lines")
            if ls is None:
                continue
            x, y = r.get("x"), r.get("y")
            if x is None or y is None or not ls:
                skipped += 1
                continue
            try:
                lines = [(float(f), float(rt)) for f, rt, _a in ls]
            except (TypeError, ValueError):
                skipped += 1
                continue
            f0, r0 = max(lines, key=lambda t: t[1])
            cells.setdefault((float(x), float(y)), []).append(
                {"sample": r.get("sample"), "idx": r.get("idx"),
                 "dom": (f0, r0), "lines": lines})
        return cells, skipped

    def _stat_freq_band_of(self, f, bands):
        """频率 f 落在哪个频段（bands 是 `_freq_clusters` 的结果）。

        先按成员表精确命中（聚类可能把 123~140 连成一段，用中心距离会分错），
        实在找不到再退回最近中心。
        """
        for k, (_c, members) in enumerate(bands):
            if f in members:
                return k
        centers = [c for c, _m in bands] or [0.0]
        return int(np.argmin([abs(float(f) - c) for c in centers]))

    def _stat_freq_point_rows(self, blocks):
        """一个坐标的全部块 → 频段分布行，**含每块的所有线**。

        返回 [(中心 Hz, 块数, 主导块数, 峰/谱底中位, [第几次采样...]), ...]，
        按「块数 → 主导块数」从多到少。块数 = 有多少块出现过这个频段。
        """
        allf = [f for b in blocks for f, _r in b["lines"]]
        bands = self._freq_clusters(allf)
        out = []
        for c, members in bands:
            hit = [b for b in blocks
                   if any(f in members for f, _r in b["lines"])]
            dom = [b for b in blocks if b["dom"][0] in members]
            ratios = [r for b in hit for f, r in b["lines"] if f in members]
            samples = sorted(b["sample"] for b in hit
                             if b.get("sample") is not None)
            out.append((float(c), len(hit), len(dom),
                        float(np.median(ratios)) if ratios else 0.0, samples))
        out.sort(key=lambda t: (-t[1], -t[2], t[0]))
        return out

    def _stat_freq_have(self):
        """当前这批行里「跑过自动找线」的那些块（lines 为 None 的不算）。"""
        return [r for r in (self._stat_rows or [])
                if r.get("lines") is not None]

    def _stat_on_freq_click(self, event):
        """平面图上点一个坐标 → 右侧表切成「这个坐标的噪声频点分布」。

        找最近的格子（和热点图一个点法）。再点同一个格子 = 取消，
        回到全局频段汇总。
        """
        if self._stat_view_mode() != "freq":
            return
        ax = getattr(self, "_stat_freq_ax", None)
        if ax is None or event.inaxes is not ax:
            return
        if event.xdata is None or event.ydata is None:
            return
        xs = getattr(self, "_stat_freq_xs", None)
        ys = getattr(self, "_stat_freq_ys", None)
        if not xs or not ys:
            return
        try:
            j = int(round(float(event.xdata)))
            i = int(round(float(event.ydata)))
        except (TypeError, ValueError):
            return
        j = min(max(j, 0), len(xs) - 1)
        i = min(max(i, 0), len(ys) - 1)
        pick = (xs[j], ys[i])
        old = self._stat_freq_pick
        if (old and self._stat_freq_log is self.log
                and abs(old[0] - pick[0]) < 1e-6
                and abs(old[1] - pick[1]) < 1e-6):
            self._stat_freq_pick = None       # 再点一下 = 取消
        else:
            self._stat_freq_pick = pick
            self._stat_freq_log = self.log
        self._stat_render()

    def _stat_freq_figure(self, fig, rows, ch, nbad=0):
        """「噪声频点」视图（V37）：热床平面 + 频段覆盖柱。

        和 SNR 热点图同一个坐标系（X × Y 一格一个测点）：

          上：每格颜色 = 这个坐标**主导的噪声频段**（每块取峰/谱底最高的
              一根，再取这些频点的中位数）。色标只列**平面图上真用到的**
              频段，一个频段一个颜色 —— 旧版把全局十几个频段全塞进色标，
              一半颜色图上根本没有，看着像随机色块。
              格内两行：主导频率 / 「N块·M段」。M = 这个坐标**所有块的
              所有线**聚出来的频段数，M>1 说明这点除了主导频段还有别的
              干扰线（点开能看全）。
          下：每个频段出现在多少块（按「所有线」算，不只主导），柱子颜色
              跟平面图一致，超过 8 段时其余合成「其他 N 段」。

        点某个格子 → 右侧表列出这个坐标的**全部**频段（不只主导），
        再点一下取消。灰格 = 这个坐标一根干扰线都没找到。
        """
        import matplotlib
        from matplotlib.colors import BoundaryNorm, ListedColormap
        from matplotlib.patches import Rectangle

        cells, skipped = self._stat_freq_cells()
        if not cells:
            ax = fig.add_subplot(111)
            ax.axis("off")
            if skipped and not [r for r in rows if r.get("x") is not None]:
                ax.text(0.5, 0.5,
                        "本文件没有网格坐标（扁平记录），画不出热床平面图\n"
                        "换带 X/Y 坐标的日志，或把「模式」切到「当前测点」",
                        ha="center", va="center", fontsize=11,
                        color="#888888", transform=ax.transAxes,
                        linespacing=1.7)
            else:
                ax.text(0.5, 0.5,
                        "这个视图要重新算一遍才有数据\n（切到本视图会自动开始）",
                        ha="center", va="center", fontsize=12,
                        color="#666666", transform=ax.transAxes)
            return True

        xs = sorted({x for x, _y in cells})
        ys = sorted({y for _x, y in cells})
        # 平面图只按**主导**频点上色（用户口径：每块基本最大的那根就够）
        doms = [b["dom"][0] for lst in cells.values() for b in lst]
        bands = self._freq_clusters(doms)[:16]
        centers = [c for c, _m in bands]

        F = np.full((len(ys), len(xs)), np.nan)        # 主导频率
        BI = np.full((len(ys), len(xs)), -1, dtype=int)  # 落在哪个频段
        NB = np.zeros((len(ys), len(xs)), dtype=int)   # 这个坐标有几块
        NS = np.zeros((len(ys), len(xs)), dtype=int)   # 这个坐标有几段
        for (x, y), lst in cells.items():
            j = xs.index(x)
            i = ys.index(y)
            med = float(np.median([b["dom"][0] for b in lst]))
            F[i, j] = med
            BI[i, j] = self._stat_freq_band_of(med, bands)
            NB[i, j] = len(lst)
            NS[i, j] = len({self._stat_freq_band_of(f, bands)
                            for b in lst for f, _r in b["lines"]})

        # 只有图上真出现的频段才给颜色（色标 = 图例，不多不少）。
        # 按**频率**排，不按块数排：色标从下到上就是低频到高频，
        # 不然同一张图里「颜色顺序」和「频率顺序」对不上，看着像乱配的。
        used = sorted({int(v) for v in BI[BI >= 0]}, key=lambda b: centers[b])
        rank = {b: k for k, b in enumerate(used)}
        K = np.full(F.shape, np.nan)
        for i in range(len(ys)):
            for j in range(len(xs)):
                if BI[i, j] >= 0:
                    K[i, j] = rank[int(BI[i, j])]
        try:
            base = matplotlib.colormaps["turbo"]
        except (AttributeError, KeyError):      # matplotlib < 3.6
            from matplotlib import cm as _cm
            base = _cm.get_cmap("turbo")
        n_used = max(len(used), 1)
        cols = [base(v) for v in np.linspace(0.05, 0.95, max(n_used, 2))][:n_used]

        gs = GridSpec(2, 1, figure=fig, height_ratios=[2.5, 1.05],
                      left=0.095, right=0.885, top=0.845, bottom=0.085,
                      hspace=0.46)
        ax1 = fig.add_subplot(gs[0, 0])
        cmap = ListedColormap(cols)
        cmap.set_bad("#e9e9e9")
        norm = BoundaryNorm(np.arange(-0.5, n_used + 0.5, 1.0), n_used)
        ax1.imshow(K, origin="lower", cmap=cmap, norm=norm, aspect="auto",
                   interpolation="nearest")
        ax1.set_xticks(range(len(xs)))
        ax1.set_xticklabels([f"{v:g}" for v in xs],
                            fontsize=8 if len(xs) <= 20 else 5.5)
        ax1.set_yticks(range(len(ys)))
        ax1.set_yticklabels([f"{v:g}" for v in ys],
                            fontsize=8 if len(ys) <= 20 else 5.5)
        ax1.set_xlabel("X (mm)", fontsize=8.5)
        ax1.set_ylabel("Y (mm)", fontsize=8.5)
        ax1.set_title("热床平面：每格主导噪声频段 / 块数·段数"
                      "（灰 = 没找到线）",
                      fontsize=9.5, fontweight="bold")

        # 格内两行：上面主导频率（大），下面「N块·M段」（小）
        big = min(len(xs), len(ys)) <= 8
        fs1 = 10.5 if big else 7.0
        fs2 = fs1 - 3.4
        for i in range(len(ys)):
            for j in range(len(xs)):
                if np.isnan(K[i, j]):
                    ax1.text(j, i, "—", ha="center", va="center",
                             fontsize=fs1, color="#aaaaaa")
                    continue
                rgba = cols[int(K[i, j])]
                lum = (0.299 * rgba[0] + 0.587 * rgba[1] + 0.114 * rgba[2])
                tc = "#111111" if lum > 0.62 else "#ffffff"
                ax1.text(j, i + 0.14, f"{F[i, j]:.0f}", ha="center",
                         va="center", fontsize=fs1, color=tc,
                         fontweight="bold", zorder=3)
                ax1.text(j, i - 0.22, f"{NB[i, j]}块·{NS[i, j]}段",
                         ha="center", va="center", fontsize=fs2, color=tc,
                         alpha=0.92, zorder=3)

        # 网格线：一格一格分开
        ax1.set_xticks(np.arange(-0.5, len(xs), 1.0), minor=True)
        ax1.set_yticks(np.arange(-0.5, len(ys), 1.0), minor=True)
        ax1.grid(which="minor", color="#ffffff", linewidth=0.9)
        ax1.tick_params(which="both", length=0)

        cb = fig.colorbar(ax1.images[0], ax=ax1, fraction=0.05, pad=0.03)
        cb.set_ticks(range(n_used))
        cb.set_ticklabels([f"{centers[b]:.0f}" for b in used] or ["-"])
        cb.ax.tick_params(labelsize=7)
        cb.set_label("主导频段 (Hz)", fontsize=7.5)

        # 点中的格子描黑框，其余压暗（一眼知道右边表说的是哪一格）
        pick = getattr(self, "_stat_freq_pick", None)
        if pick and pick in cells:
            j = xs.index(pick[0])
            i = ys.index(pick[1])
            for jj in range(len(xs)):
                for ii in range(len(ys)):
                    if (jj, ii) != (j, i):
                        ax1.add_patch(Rectangle((jj - 0.5, ii - 0.5), 1, 1,
                                                facecolor="#ffffff",
                                                alpha=0.58,
                                                edgecolor="none", zorder=4))
            ax1.add_patch(Rectangle((j - 0.5, i - 0.5), 1, 1, fill=False,
                                    edgecolor="#111111", linewidth=2.6,
                                    zorder=6))

        # ---- 下图：各频段出现在多少块（含非主导的线） ----
        ax2 = fig.add_subplot(gs[1, 0])
        n_blk = sum(len(v) for v in cells.values())
        stats = []
        for k, (c, members) in enumerate(bands):
            nb = sum(1 for lst in cells.values() for b in lst
                     if any(f in members for f, _r in b["lines"]))
            if nb:
                stats.append((k, centers[k], nb))
        stats.sort(key=lambda t: -t[2])
        top, rest = stats[:8], stats[8:]
        bars = [(c, nb, (cols[rank[k]] if k in rank else "#c9d6e3"))
                for k, c, nb in top]
        if rest:
            rk = [k for k, _c, _nb in rest]
            nb = sum(1 for lst in cells.values() for b in lst
                     if any(f in bands[k][1] for k in rk
                            for f, _r in b["lines"]))
            bars.append((None, nb, "#e2e2e2"))
        if bars:
            pos = np.arange(len(bars))
            ax2.barh(pos, [b[1] for b in bars], height=0.62,
                     color=[b[2] for b in bars],
                     edgecolor="#ffffff", linewidth=0.6)
            ax2.set_yticks(pos)
            ax2.set_yticklabels([(f"{c:.0f}" if c is not None
                                  else f"其他{len(rest)}段")
                                 for c, _n, _col in bars], fontsize=7)
            ax2.set_ylim(len(bars) - 0.4, -0.6)      # 块数多的排在最上面
            ax2.set_xlim(0, max(b[1] for b in bars) * 1.22 + 0.5)
            for p, b in zip(pos, bars):
                ax2.text(b[1] + max(b[1] for b in bars) * 0.02, p,
                         f"{b[1]}", va="center", fontsize=6.8, color="#444")
            ax2.set_xlabel("出现的块数", fontsize=7.5)
            ax2.set_title(f"各频段出现在多少块（共 {n_blk} 块，含非主导的线）",
                          fontsize=8.2, fontweight="bold")
            ax2.tick_params(axis="x", labelsize=7)
            ax2.grid(axis="x", color="#e8e8e8", linewidth=0.6)
            ax2.set_axisbelow(True)
            for s in ("top", "right"):
                ax2.spines[s].set_visible(False)

        # 点击绑定：重画一次接一次，先断开旧的，别越积越多
        try:
            if self._stat_freq_cid is not None:
                fig.canvas.mpl_disconnect(self._stat_freq_cid)
        except (AttributeError, ValueError):
            pass
        self._stat_freq_ax = ax1
        self._stat_freq_xs = xs
        self._stat_freq_ys = ys
        try:
            self._stat_freq_cid = fig.canvas.mpl_connect(
                "button_press_event", self._stat_on_freq_click)
        except (AttributeError, ValueError):
            self._stat_freq_cid = None

        # ---- 标题 ----
        prm = self._stat_params()
        npt = int(prm.get("npt") or 0)
        npt_txt = f"　只算前 {npt} 个测点" if npt > 0 else ""
        n_cell = len(cells)
        n_gray = len(xs) * len(ys) - n_cell
        n_line = sum(len(b["lines"]) for lst in cells.values() for b in lst)
        fig.suptitle(
            f"{ch.upper()}　噪声频点平面　{len(bands)} 个频段 / "
            f"{n_blk} 块 / {n_line} 根线 / {n_cell} 个坐标（{n_gray} 格无线）"
            f"{npt_txt}\n"
            f"格内：主导频率 + 块数·段数（段数>1 = 这点还有别的频段）；"
            f"点格子看该点全部频段，再点取消",
            fontsize=9.2, fontweight="bold")
        return True

    def _stat_fill_freq_table(self, rows, ch):
        """「噪声频点」右侧表：没点格子 = 全局频段汇总；点了 = 该坐标的分布。

        全局按**所有线**统计（不只是各块的主导），否则「这个点还有 245 Hz」
        这类信息就被主导频段盖掉了。
        """
        cells, _skipped = self._stat_freq_cells()
        if not cells:
            self._stat_set_cols(self.stat_tree, ["提示"], [480],
                                [(("这个视图要先算出干扰线，且文件要有坐标",),
                                  "dim")])
            self._stat_set_mode("freq")
            return
        pick = getattr(self, "_stat_freq_pick", None)
        if pick and pick in cells:
            self._stat_fill_freq_point_table(cells, ch, pick)
            return
        if pick:
            self._stat_freq_pick = None          # 这个坐标已经不在了

        # ---- 全局：频段汇总 ----
        n_blk = sum(len(v) for v in cells.values())
        n_pt = len(cells)
        allf = [f for lst in cells.values() for b in lst
                for f, _r in b["lines"]]
        bands = self._freq_clusters(allf)
        heads = ["频段 Hz", "出现块", "主导块", "覆盖坐标", "峰/谱底", "范围 Hz"]
        widths = [62, 52, 52, 68, 60, 100]
        body = []
        for c, members in bands:
            n_seg = sum(1 for lst in cells.values() for b in lst
                        if any(f in members for f, _r in b["lines"]))
            n_dom = sum(1 for lst in cells.values() for b in lst
                        if b["dom"][0] in members)
            cov = sum(1 for lst in cells.values()
                      if any(f in members for b in lst for f, _r in b["lines"]))
            ratios = [r for lst in cells.values() for b in lst
                      for f, r in b["lines"] if f in members]
            tag = ("g" if cov >= max(n_pt * 0.8, 1) else
                   ("y" if cov >= max(n_pt * 0.4, 1) else ""))
            body.append(((
                f"{c:.1f}", str(n_seg), str(n_dom), f"{cov}/{n_pt}",
                f"{np.median(ratios):.0f}" if ratios else "-",
                f"{min(members):.1f}~{max(members):.1f}",
            ), tag))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("freq")
        try:
            self.stat_tbl_title.configure(
                text=f"全部干扰频段（{len(bands)} 段 / {n_blk} 块 / "
                     f"{n_pt} 坐标）　出现块 = 有这根线的块数（含非主导）")
        except tk.TclError:
            pass

    def _stat_fill_freq_point_table(self, cells, ch, pick):
        """点中某坐标：这个点**全部**块的全部频段，按块数排。

        和 V35 的区别：那时每块只算主导那一根，所以「这个点还有 245 Hz」
        根本不会出现；现在每块的所有线都进来，「块数」和「主导」两列
        一起看，就能分清「每块都有的常驻干扰」和「偶尔冒出来的那几块」。
        """
        x0, y0 = pick
        blocks = cells.get((x0, y0), [])
        n_blk = len(blocks)
        rowsx = self._stat_freq_point_rows(blocks)
        # 图上那一格的颜色 = 主导块最多的段，黄行跟着它走
        top_c = None
        if rowsx:
            top_c = max(rowsx, key=lambda t: (t[2], t[1], -t[0]))[0]
        heads = ["频段 Hz", "块数", "占该点", "主导", "峰/谱底", "第几次采样"]
        widths = [62, 44, 52, 44, 56, 168]
        body = []
        sel_idx = None
        for c, n_seg, n_dom, rmed, samples in rowsx:
            share = n_seg / max(n_blk, 1) * 100.0
            stxt = ",".join(str(s) for s in samples[:14])
            if len(samples) > 14:
                stxt += f" …共{len(samples)}"
            is_pick = (top_c is not None
                       and abs(c - top_c) <= SCAN_MERGE_HZ)
            if is_pick and sel_idx is None:
                sel_idx = len(body)
            body.append(((
                f"{c:.1f}", str(n_seg), f"{share:.0f}%",
                f"{n_dom}/{n_seg}", f"{rmed:.0f}", stxt,
            ), "sel" if is_pick else ("g" if share >= 80 else "")))
        if not body:
            body = [(("这个坐标没有干扰线", "", "", "", "", ""), "dim")]
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("freqpick")
        if sel_idx is not None:
            try:
                it = self.stat_tree.get_children()[sel_idx]
                self.stat_tree.selection_set(it)
                self.stat_tree.see(it)
            except (tk.TclError, IndexError):
                pass
        n_band = len(rowsx)
        try:
            self.stat_tbl_title.configure(
                text=f"坐标 (X={x0:g}, Y={y0:g})：{n_blk} 块 / {n_band} 个频段"
                     f"　黄 = 主导段；每块的所有线都在这里")
        except tk.TclError:
            pass

    def _stat_grid_figure(self, fig, rows, ch, th, nbad=0, rows_all=None):
        """在给定 Figure 上画全数据点热点图 + 柱状图。

        视图有三种（`stat_view_var`，见 `_stat_view_mode()`）：

          SNR / 成功率 —— 左 SNR、右成功率，看「哪一格不合格」；
          数值         —— 左撞击峰、右噪声，看「信号有多强 / 底噪有多大」，
                          按「统计量」聚合，格子里的数字就是 ADC² 的值；
          SG           —— 左应变片有效率、右 SNR，看「探头到底抬起来没有」，
                          下面的柱状图换成每个点的台阶信噪比（跳变 ÷ 噪声）。
                          SG 这组按**全部记录**算（`rows_all`，含失效），
                          不受「记录范围」影响 —— 否则「剔除失效」会把失败的
                          块先删掉，有效率永远是 100%，这张图就没意义了。

        返回 True = 画好了；False = 本文件没有网格坐标（调用方自己出提示）。
        导出 HTML 报告直接复用它 —— 报告里那张图和屏幕上这张一模一样，
        不会出现「界面上一套、报告里另一套」。

        nbad = 因应变片失效被剔除的条数（范围选「全部记录」时也有值，
        只是那些块还在 rows 里），写进标题让人一眼看出分母是怎么来的。
        rows_all = SG 视图用的全量行；不给就退回 rows。
        """
        agg = self.stat_agg_var.get()
        mode = self._stat_view_mode()
        if mode == "freq":
            # 对消频段是另一套图（散点 / 直方 / 命中率柱），不走热点图那条路
            return self._stat_freq_figure(fig, rows, ch, nbad)
        if mode == "ratio":
            # 动态阈值也是另一套图（K 图 / 原始倍率 / 逐轮水平 / 图案一致性）
            return self._stat_ratio_figure(fig, rows, ch, nbad)
        # 本次重画会重新建轴：先把「轴 → 坐标」的登记表清空，否则点击会
        # 落到上一张图已经销毁的轴上
        if fig is getattr(self, "stat_fig", None):
            self._stat_heat_axes = []
        sg_view = mode == "sg"
        if sg_view and not (rows_all or any(r.get("sg") for r in rows)):
            sg_view = False     # 没有应变片列就退回 SNR 视图，别画两张空图
        numeric = mode == "num"
        src = rows_all if (sg_view and rows_all) else rows
        pts = {}
        for r in src:
            pts.setdefault(r["point"], []).append(r)
        xs = sorted({r["x"] for r in src if r["x"] is not None})
        ys = sorted({r["y"] for r in src if r["y"] is not None})
        if not xs or not ys:
            return False

        S = np.full((len(ys), len(xs)), np.nan)
        P = np.full((len(ys), len(xs)), np.nan)
        PK = np.full((len(ys), len(xs)), np.nan)
        NZ = np.full((len(ys), len(xs)), np.nan)
        OKR = np.full((len(ys), len(xs)), np.nan)    # SG 有效率 %
        JR = np.full((len(ys), len(xs)), np.nan)     # SG 台阶信噪比
        CNT = np.zeros((len(ys), len(xs)), dtype=int)
        for rs in pts.values():
            x, y = rs[0]["x"], rs[0]["y"]
            if x is None or y is None:
                continue
            i, j = ys.index(y), xs.index(x)
            if sg_view:
                sgs = [r["sg"] for r in rs if r.get("sg")]
                if sgs:
                    JR[i, j] = _agg([g.get("jr", np.nan) for g in sgs], agg)
                    OKR[i, j] = float(
                        np.mean([bool(g.get("ok")) for g in sgs]) * 100.0)
                    CNT[i, j] = len(sgs)
            ms = [r["m"][ch] for r in rs if ch in (r.get("m") or {})]
            if not ms:
                continue
            snrs = np.asarray([m["snr"] for m in ms], dtype=float)
            S[i, j] = _agg(snrs, agg)
            if not sg_view:
                P[i, j] = float(np.mean(snrs >= th) * 100.0)
                PK[i, j] = _agg([m["peak"] for m in ms], agg)
                NZ[i, j] = _agg([m["noise"] for m in ms], agg)
                CNT[i, j] = int(snrs.size)

        gs = GridSpec(2, 2, figure=fig, height_ratios=[1.85, 0.85],
                      left=0.075, right=0.945, top=0.90, bottom=0.12,
                      hspace=0.62, wspace=0.32)
        ax1 = fig.add_subplot(gs[0, 0])
        ax2 = fig.add_subplot(gs[0, 1])
        ax3 = fig.add_subplot(gs[1, :])
        if sg_view:
            # 两张都沿用 RdYlGn：绿 = 好（抬起来了 / SNR 高），红 = 差。
            # 有效率和成功率同量纲（0–100%），SNR 走对数色标。
            self._stat_heat(
                ax1, xs, ys, OKR, CNT,
                "应变片有效率　绿 = 每次抬起",
                "RdYlGn", vmin=0.0, vmax=100.0, unit="%")
            self._stat_heat(
                ax2, xs, ys, S, CNT,
                f"SNR（{agg}，{ch.upper()}）　绿 = 高 / 红 = 低",
                "RdYlGn", log=True)
        elif numeric:
            # 两张图**共用一个单位**（10-31 用户要求）：左右读的是同一批 ADC² 值，
            # 一个 ×1e6 一个 ×1e3 就没法横向比「撞击峰是噪声的几倍」。
            # 幂次取两张里小的那个（保噪声的精度），峰值被抬成 6 位数才往上提一档。
            sp, up = self._stat_scale_shared(PK, NZ)
            sn = sp
            # 5×5 标称网格一格够宽，放 5 个字；13~15 列的日志一格只有 20 px，只能放 4 个
            budget = 5 if max(len(xs), len(ys)) <= 9 else 4

            def _cell(v):
                """格子数字控制在 budget 个字符内，列多的时候才不互相压住。

                共用单位后两张图量级差 20 倍以上，小数位按量级自适应：
                818 印成「818」、39 印成「39.0」，否则「818.00」既占地方又没信息。
                budget 跟网格密度走（15 列的日志一格只有 20 px，只能放 4 个字）。
                """
                a = abs(v)
                if a >= 100:
                    txt = f"{v:.0f}"
                elif a >= 10:
                    txt = f"{v:.1f}" if budget >= 4 else f"{v:.0f}"
                elif a >= 0.1:
                    txt = f"{v:.2f}" if budget >= 4 else f"{v:.1f}"
                else:
                    txt = f"{v:.3g}"
                return txt if len(txt) <= budget else f"{v:.0f}"

            self._stat_heat(
                ax1, xs, ys, PK / sp, CNT,
                f"撞击峰（{agg}，ADC²{up}）　亮 = 有效信号强",
                "YlGnBu", log=True, fmt=_cell, cbar_label=f"ADC²{up}")
            self._stat_heat(
                ax2, xs, ys, NZ / sn, CNT,
                f"噪声（{agg}，ADC²{up}）　亮 = 底噪大",
                "Oranges", log=True, fmt=_cell, cbar_label=f"ADC²{up}")
        else:
            # SNR 用 RdYlGn（红=差 / 绿=好）：整张图偏亮，格子里的字黑底白底都读得清；
            # 语义也和右边成功率图一致，绿色都是「好」。
            self._stat_heat(ax1, xs, ys, S, CNT,
                            f"SNR（{agg}，{ch.upper()}）　绿 = 高 / 红 = 低",
                            "RdYlGn", log=True)
            self._stat_heat(ax2, xs, ys, P, CNT,
                            f"成功率（SNR ≥ {th:g}，{ch.upper()}）",
                            "RdYlGn", vmin=0.0, vmax=100.0, unit="%")

        allsnr = np.asarray([r["m"][ch]["snr"] for r in src
                             if ch in (r.get("m") or {})], dtype=float)
        rate = (float(np.mean(allsnr >= th) * 100.0) if allsnr.size
                else float("nan"))
        _prm = self._stat_params()
        capb = _prm["capb"]
        # 只算了一部分测点时要写在标题上，否则截图/报告看不出分母是怎么来的
        npt = int(_prm.get("npt") or 0)
        npt_txt = f"　只算前 {npt} 个测点" if npt > 0 else ""
        samp = ""
        if capb > 0:
            # 「有没有抽样」要跟**范围内的总块数**比，不能跟整个文件的块数比：
            # 只算前 25 个测点时 src 天然就比 n_blocks 少，会误标成「抽样」
            keep = ({p.get("point") for p in list(self.log.points)[:npt]}
                    if npt > 0 else None)
            tot_in = 0
            for i in range(self.log.n_blocks):
                if keep is None or self.log.block_meta(i).get("point") in keep:
                    tot_in += 1
            if len(src) < tot_in:
                samp = f"（抽样 ≤{capb}/点）"
        scope = getattr(self, "stat_scope_var", None)
        allrec = scope is not None and scope.get() == "全部记录"
        sg_txt = (f"　含失效 {nbad} 条" if (nbad and allrec)
                  else (f"　失效已剔除 {nbad} 条" if nbad else ""))
        # 标题分两行：一行放网格和样本量，一行放这个视图的结论。
        # 挤成一行时（尤其 13 列那种日志）两边都会被裁掉。
        if sg_view:
            sgs_all = [r["sg"] for r in src if r.get("sg")]
            jrs = np.asarray([g.get("jr", np.nan) for g in sgs_all],
                             dtype=float)
            okp = float(np.mean([bool(g.get("ok")) for g in sgs_all]) * 100.0)
            head = (f"SG 视图　{len(xs)}×{len(ys)} 网格 / {len(sgs_all)} 块"
                    f"（全部记录）{npt_txt}")
            sub = (f"应变片有效 {okp:.0f}%"
                   f"（跳变 ≥{self._sg_jump:g}、比值 ≥{self._sg_jr:g}）"
                   f"　台阶信噪比中位 {np.nanmedian(jrs):.1f}"
                   f"　SNR 中位 "
                   f"{np.median(allsnr) if allsnr.size else float('nan'):.1f}")
        else:
            head = (f"{ch.upper()}　全数据点　{len(xs)}×{len(ys)} 网格 / "
                    f"{allsnr.size} 块{samp}{npt_txt}{sg_txt}")
            if numeric:
                peaks = np.asarray([r["m"][ch]["peak"] for r in rows
                                    if ch in (r.get("m") or {})], dtype=float)
                noises = np.asarray([r["m"][ch]["noise"] for r in rows
                                     if ch in (r.get("m") or {})], dtype=float)
                sub = (f"数值视图 · {agg}　撞击峰中位 "
                       f"{_fmt_sig(np.nanmedian(peaks) / sp)} / 噪声中位 "
                       f"{_fmt_sig(np.nanmedian(noises) / sp)} ADC²{up}")
            else:
                sub = (f"成功率 {rate:.0f}%（SNR ≥ {th:g}）　"
                       f"SNR 中位 {np.median(allsnr):.1f}")
        fig.suptitle(f"{head}\n{sub}", fontsize=9.8, fontweight="bold")
        if sg_view:
            self._stat_sg_bars(ax3, src, agg)
        else:
            self._stat_bars(ax3, rows, ch, th)
        return True

    @classmethod
    def _stat_scale(cls, A):
        """挑一个 10³ 的整数次幂当显示单位，返回 (scale, 后缀)。

        ADC² 的量级动辄上百万，格子里的数字直接印会挤成一团；
        统一除一个 10³ 的幂、把单位写进标题和色标，读起来才不费劲。
        后缀写成 ASCII 的 ×1e6：matplotlib 默认字体没有上标 ⁶，
        用 Unicode 上标会渲染成方框。
        """
        v = np.asarray(A, dtype=float)
        v = v[np.isfinite(v)]
        v = v[v > 0]
        if v.size == 0:
            return 1.0, ""
        p90 = float(np.percentile(v, 90))
        if p90 <= 0:
            return 1.0, ""
        e = int(np.floor(np.log10(p90) / 3.0) * 3)
        if e == 0:
            return 1.0, ""
        return 10.0 ** e, f"×1e{e}"

    @classmethod
    def _stat_scale_shared(cls, *arrays):
        """给几张**同量纲**的图挑同一个显示单位，返回 (scale, 后缀)。

        「数值」视图左右两张读的是同一批 ADC² 值，单位必须一致，否则
        左边 ×1e6、右边 ×1e3，看着像两套数据，也没法一眼比出「撞击峰是
        噪声的几倍」。所以这里不用 `_stat_scale` 各挑各的，而是：
        取各张里**最小**的幂次（保小量级那张的精度），只有当大量级那张
        因此被抬到 6 位整数以上时，才整体往上提一档 —— 宁可小量级多两位
        小数，也不让格子里的数字溢出。

        后缀仍是 ASCII 的 ×1e6（matplotlib 默认字体没有上标 ⁶）。
        """
        es = []
        tops = []
        for A in arrays:
            scale, _ = cls._stat_scale(A)
            if scale > 0:
                es.append(int(round(np.log10(scale))))
            v = np.asarray(A, dtype=float)
            v = v[np.isfinite(v)]
            v = v[v > 0]
            if v.size:
                tops.append(float(np.percentile(v, 90)))
        if not es:
            return 1.0, ""
        e = min(es)
        top = max(tops) if tops else 0.0
        while top / 10.0 ** e > 1e5:
            e += 3
        if e == 0:
            return 1.0, ""
        return 10.0 ** e, f"×1e{e}"

    def _stat_heat(self, ax, xs, ys, A, CNT, title, cmap, log=False,
                   vmin=None, vmax=None, unit="", fmt=None, cbar_label=None):
        """一格一个测点的热点图（对数色标 / 0–100% 色标两种）。

        格子里的数字按「背景实际亮度」自动取黑/白，再加一圈反色描边——
        色标深色端（深蓝、深红）也能看清，不会出现黑字糊在深蓝底上。

        fmt = 自定义格子文字（「数值」视图用，值已被除过显示单位）；
        cbar_label = 色标轴上写单位（例如 ADC²×10⁶）。
        """
        from matplotlib.colors import LogNorm
        from matplotlib import patheffects as pe
        ax.clear()
        finite = A[np.isfinite(A)]
        use_log = bool(log)
        if log:
            # 下限只防 0（LogNorm 不接受 0），不设「业务下限」：
            # 「数值」视图两张图共用单位后，小量级那张的值可能不到 1，
            # 原来写死 0.1 会把它们全压到色标最底端，白白丢掉对比度。
            lo = (max(1e-4, float(np.percentile(finite, 5)))
                  if finite.size else 0.5)
            hi = float(np.percentile(finite, 95)) if finite.size else 10.0
            hi = max(hi, lo * 3.0)
            if hi / lo < 15.0:
                # 跨度不到 15 倍时对数色标只标得出「1」和「10」两格，
                # 换成线性更好读（本项目 SNR 大多落在 1–15）
                use_log = False
                kw = dict(vmin=lo, vmax=hi)
            else:
                kw = dict(norm=LogNorm(vmin=lo, vmax=hi))
        else:
            kw = dict(vmin=vmin, vmax=vmax)
        # 等宽格子铺满坐标轴。刻度仍是真实毫米，不按间距把格子挤小。
        # 格子越密字号越小：13 列时 7.5pt 的数字会互相压住，读不出来。
        nedge = max(len(xs), len(ys))
        if nedge <= 5:
            fs = 11
        elif nedge <= 9:
            fs = 9
        elif nedge <= 12:
            fs = 7
        else:
            fs = 6
        tick_fs = 9 if nedge <= 6 else 8
        show_n = nedge <= 6
        xe = np.arange(len(xs) + 1) - 0.5
        ye = np.arange(len(ys) + 1) - 0.5
        X, Y = np.meshgrid(xe, ye)
        cm = ax.pcolormesh(X, Y, np.ma.masked_invalid(A), shading="flat",
                           cmap=cmap, **kw)
        for i, _y in enumerate(ys):
            for j, _x in enumerate(xs):
                v = A[i, j]
                if not np.isfinite(v):
                    ax.text(j, i, "—", ha="center", va="center",
                            fontsize=fs, color="#999999")
                    continue
                # 信噪比没有单位，始终留一位小数。跨度小改成线性色标时
                # 不能退回整数，否则 12.6 会显示成 13。成功率仍是整数百分比。
                # 「数值」视图给了 fmt，值已经除过显示单位。
                if fmt is not None:
                    txt = fmt(v)
                else:
                    txt = (f"{v:.1f}" if (use_log or not unit)
                           else f"{v:.0f}{unit}")
                if show_n and CNT is not None and CNT[i, j] > 1:
                    txt += f"\n{CNT[i, j]}块"
                # 按 pcolormesh 实际取到的颜色算亮度，比用归一化位置猜准得多
                try:
                    r_, g_, b_, _a = cm.cmap(cm.norm(v))
                    lum = 0.299 * r_ + 0.587 * g_ + 0.114 * b_
                except (TypeError, ValueError, AttributeError):
                    lum = 0.5
                light = lum < 0.58          # 背景偏暗 → 白字
                # 密网格的描边也要细一点，否则相邻两格的描边先叠在一起
                ax.text(j, i, txt, ha="center", va="center", fontsize=fs,
                        color="#ffffff" if light else "#111111",
                        linespacing=1.05,
                        path_effects=[pe.withStroke(
                            linewidth=2.2 if nedge <= 9 else 1.4,
                            foreground="#101010" if light else "#ffffff")])
        ax.set_xlim(-0.5, len(xs) - 0.5)
        ax.set_ylim(-0.5, len(ys) - 0.5)
        ax.set_xticks(range(len(xs)))
        ax.set_yticks(range(len(ys)))
        rot = 45 if len(xs) > 6 else 0
        ax.set_xticklabels([f"{v:g}" for v in xs], fontsize=tick_fs,
                           rotation=rot,
                           ha="right" if rot else "center")
        ax.set_yticklabels([f"{v:g}" for v in ys], fontsize=tick_fs)
        ax.set_xlabel("X (mm)", fontsize=8.5)
        ax.set_ylabel("Y (mm)", fontsize=8.5)
        ax.set_title(title, fontsize=9.5, fontweight="bold", pad=6)
        cb = ax.figure.colorbar(cm, ax=ax, fraction=0.045, pad=0.03)
        cb.ax.tick_params(labelsize=7)
        if cbar_label:
            cb.set_label(cbar_label, fontsize=7.5)
        if use_log:
            # 对数色标默认只给一个 10^1 的刻度，看不出量级分布；
            # 改成 0.5/1/2/5/10/20 这种一眼能读的刻度
            from matplotlib.ticker import LogLocator, NullFormatter
            from matplotlib.ticker import ScalarFormatter
            cb.ax.yaxis.set_major_locator(LogLocator(numticks=7))
            cb.ax.yaxis.set_minor_formatter(NullFormatter())
            cb.ax.yaxis.set_major_formatter(ScalarFormatter())

        # 只有统计页自己那张图才接点击（导出报告用的是另一张裸 Figure，
        # 那里接了也没人点，还会把 _stat_heat_axes 冲掉）
        if ax.figure is getattr(self, "stat_fig", None):
            self._stat_heat_axes.append((ax, list(xs), list(ys)))
            ax.figure.canvas.mpl_connect("button_press_event",
                                         self._stat_on_heat_click)
            self._stat_heat_mark(ax, xs, ys)

    def _stat_heat_mark(self, ax, xs, ys):
        """给当前选中的格子描一圈黑框，让人知道右侧的表说的是哪个点。"""
        pick = getattr(self, "_stat_pick", None)
        if not pick:
            return
        try:
            j = xs.index(pick[0])
            i = ys.index(pick[1])
        except (ValueError, TypeError):
            return
        from matplotlib.patches import Rectangle
        ax.add_patch(Rectangle((j - 0.5, i - 0.5), 1, 1, fill=False,
                               edgecolor="#111111", linewidth=2.2,
                               zorder=6))

    def _stat_on_heat_click(self, event):
        """点热点图的格子 → 右侧表切成「该测点所有块的分布」。

        再点同一个格子 = 翻转排序方向（大→小 / 小→大），
        这样「最差的几次」和「最好的几次」都能一眼看到头几行。
        只重画，不重算：所有块的值早就在 `_stat_rows` 里了。
        """
        if event.inaxes is None or not getattr(self, "_stat_heat_axes", None):
            return
        for ax, xs, ys in self._stat_heat_axes:
            if ax is not event.inaxes:
                continue
            if event.xdata is None or event.ydata is None:
                return
            j = int(round(event.xdata))
            i = int(round(event.ydata))
            if not (0 <= i < len(ys) and 0 <= j < len(xs)):
                return
            xy = (float(xs[j]), float(ys[i]))
            if self._stat_pick == xy and self._stat_pick_log is self.log:
                self._stat_pick_desc = not self._stat_pick_desc
            else:
                self._stat_pick = xy
                self._stat_pick_log = self.log
                self._stat_pick_desc = True
            self._stat_render()
            return

    def _stat_pick_clear(self):
        """「← 汇总」：取消选中，右侧表回到按测点汇总。

        热点图的格子和「对消频段」点阵图的点共用这个按钮。
        """
        if self._stat_pick is None and self._stat_freq_pick is None:
            return
        self._stat_pick = None
        self._stat_freq_pick = None
        self._stat_render()

    @staticmethod
    def _stat_align_x(t_ms, peak_i, mode):
        """把一块的时间轴换成对齐后的横轴（尾部 / 峰值 / 归一化）。"""
        t = np.asarray(t_ms, dtype=float)
        if t.size == 0:
            return t
        if mode == "峰值对齐":
            k = int(min(max(peak_i, 0), t.size - 1))
            return t - t[k]
        if mode == "窗口归一化":
            return np.linspace(0.0, 100.0, t.size)
        return t - t[-1]                    # 尾部对齐（默认）

    def _stat_bars(self, ax, rows, ch, th):
        """每个测点两根柱：噪声（灰）和撞击峰（绿=通过 / 红=不通过）。

        两根柱是同一个单位（ADC²），所以「撞击峰是噪声的几倍」就是 SNR：
          · 灰柱整体抬高 → 是噪声变大了（该查接地 / 屏蔽 / 干扰）；
          · 灰柱不动、彩柱矮下去 → 是撞击能量传不过来（该查结构 / 装法）。
        测点按 Y 分组排成一条，组间留空档并标 Y 值。
        """
        ax.clear()
        agg = self.stat_agg_var.get()
        groups = {}
        for r in rows:
            groups.setdefault(r["point"], []).append(r)
        items = []
        for _pno, rs in groups.items():
            ms = [r["m"][ch] for r in rs]
            snrs = np.asarray([m["snr"] for m in ms], dtype=float)
            items.append(dict(
                x=rs[0]["x"], y=rs[0]["y"],
                noise=_agg([m["noise"] for m in ms], agg),
                peak=_agg([m["peak"] for m in ms], agg),
                snr=_agg(snrs, agg)))
        items.sort(key=lambda d: ((d["y"] if d["y"] is not None else 0.0),
                                  (d["x"] if d["x"] is not None else 0.0)))
        if not items:
            ax.set_axis_off()
            return

        # 摆位置：一个测点占 1 格，换 Y 行时多留 1.5 的空档（不然两组标签挤在一起）
        pos, ticks, labels, gaps = [], [], [], []
        cur = 0.0
        lasty = None
        for d in items:
            if lasty is not None and d["y"] != lasty:
                gaps.append(cur + 0.25)     # 上一组末（cur-1）与本组首（cur+1.5）的中点
                cur += 1.5
            lasty = d["y"]
            pos.append(cur)
            ticks.append(cur)
            labels.append(f"{d['x']:g}" if d["x"] is not None else "")
            cur += 1.0
        pos = np.asarray(pos, dtype=float)

        noise = np.asarray([d["noise"] for d in items], dtype=float)
        peak = np.asarray([d["peak"] for d in items], dtype=float)
        ok = np.asarray([d["snr"] >= th for d in items], dtype=bool)
        w = 0.36
        floor = 1e-6

        ax.bar(pos - w / 2 - 0.02, np.maximum(noise, floor), w,
               color="#90a4ae", edgecolor="#546e7a", linewidth=.5, zorder=2)
        ax.bar(pos + w / 2 + 0.02, np.maximum(peak, floor), w,
               color=["#2e7d32" if o else "#c62828" for o in ok],
               edgecolor="#37474f", linewidth=.5, zorder=2)

        vals = np.concatenate([noise[np.isfinite(noise)],
                               peak[np.isfinite(peak)]])
        vals = vals[vals > 0]
        ax.set_yscale("log")
        if vals.size:
            ax.set_ylim(float(vals.min()) * 0.35, float(vals.max()) * 3.5)

        ax.set_xticks(ticks)
        ax.set_xticklabels(labels, fontsize=7)
        ax.set_xlim(-0.85, cur - 0.15)
        for gx in gaps:
            ax.axvline(gx, color="#cfcfcf", lw=.8, zorder=1)

        # Y 行标签（写在坐标轴下方，不占数据区）
        for yv in sorted({d["y"] for d in items if d["y"] is not None}):
            idx = [i for i, d in enumerate(items) if d["y"] == yv]
            ax.annotate(f"Y={yv:g}", xy=(float(np.mean(pos[idx])), 0),
                        xycoords=("data", "axes fraction"),
                        xytext=(0, -25), textcoords="offset points",
                        ha="center", va="top", fontsize=7.5, color="#455a64",
                        fontweight="bold", annotation_clip=False)

        from matplotlib.patches import Patch
        handles = [Patch(facecolor="#90a4ae", edgecolor="#546e7a",
                         label="噪声（撞击前底噪）"),
                   Patch(facecolor="#2e7d32", edgecolor="#37474f",
                         label=f"撞击峰 · 通过（SNR ≥ {th:g}）"),
                   Patch(facecolor="#c62828", edgecolor="#37474f",
                         label="撞击峰 · 不通过")]
        ax.legend(handles=handles, fontsize=7.2, ncol=3, loc="upper left",
                  framealpha=.9, borderpad=.3, handlelength=1.4)

        ax.set_xlabel("X (mm)　每组 = 同一 Y 行的测点",
                      fontsize=8.5, labelpad=17)
        ax.set_ylabel("能量包络 (ADC²，对数)", fontsize=8.5)
        ax.set_title(f"每个测点的噪声 vs 撞击峰（{ch.upper()}，{agg}）　"
                     f"灰柱越高 = 噪声越大，彩柱越高 = 撞击越强；两者之比 = SNR",
                     fontsize=9.5, fontweight="bold", pad=4)
        ax.grid(True, axis="y", alpha=.25, zorder=0)
        ax.tick_params(labelsize=8)

    def _stat_sg_bars(self, ax, rows, agg="中位"):
        """SG 视图下面那张：每个测点一根柱 = 台阶信噪比（跳变 ÷ 噪声）。

        柱高 = 台阶有多明显（对数轴），颜色 = 有效率（绿 100% / 红 0%），
        虚线 = 判据里的「跳变 ÷ 噪声」下限。于是三种情况一眼分开：
          · 柱高、绿色 —— 每次都抬起，台阶清楚（好点）；
          · 柱矮、绿色 —— 抬起了但台阶不明显，判据擦边（容易漏触发）；
          · 柱矮、红色 —— 基本没抬起（探头/调零有问题）。
        """
        ax.clear()
        groups = {}
        for r in rows:
            sg = r.get("sg")
            if sg:
                groups.setdefault(r["point"], []).append(sg)
        xy = {}
        for r in rows:
            xy.setdefault(r["point"], (r.get("x"), r.get("y")))
        items = []
        for pno, gs in groups.items():
            jrs = [g.get("jr", np.nan) for g in gs]
            px, py = xy.get(pno, (None, None))
            items.append(dict(
                x=px, y=py,
                jr=_agg(jrs, agg),
                rate=float(np.mean([bool(g.get("ok")) for g in gs]) * 100.0),
                nb=len(gs)))
        items.sort(key=lambda d: ((d["y"] if d["y"] is not None else 0.0),
                                  (d["x"] if d["x"] is not None else 0.0)))
        if not items:
            ax.set_axis_off()
            return

        pos, ticks, labels, gaps = [], [], [], []
        cur = 0.0
        lasty = None
        for d in items:
            if lasty is not None and d["y"] != lasty:
                gaps.append(cur + 0.25)
                cur += 1.5
            lasty = d["y"]
            pos.append(cur)
            ticks.append(cur)
            labels.append(f"{d['x']:g}" if d["x"] is not None else "")
            cur += 1.0
        pos = np.asarray(pos, dtype=float)

        from matplotlib import cm as mcm
        from matplotlib.colors import Normalize
        norm = Normalize(0.0, 100.0)
        jr = np.asarray([d["jr"] for d in items], dtype=float)
        rate = np.asarray([d["rate"] for d in items], dtype=float)
        colors = [mcm.RdYlGn(norm(v)) if np.isfinite(v) else "#bdbdbd"
                  for v in rate]
        floor = 1e-2
        ax.bar(pos, np.maximum(jr, floor), 0.62, color=colors,
               edgecolor="#37474f", linewidth=.5, zorder=2)

        ax.set_yscale("log")
        vals = jr[np.isfinite(jr) & (jr > 0)]
        if vals.size:
            ax.set_ylim(float(vals.min()) * 0.4,
                        max(float(vals.max()) * 3.0, self._sg_jr * 3.0))
        ax.axhline(self._sg_jr, color="#ef6c00", lw=1.2, ls="--", zorder=3,
                   label=f"判据 跳变÷噪声 ≥ {self._sg_jr:g}")

        ax.set_xticks(ticks)
        ax.set_xticklabels(labels, fontsize=7)
        ax.set_xlim(-0.85, cur - 0.15)
        for gx in gaps:
            ax.axvline(gx, color="#cfcfcf", lw=.8, zorder=1)
        for yv in sorted({d["y"] for d in items if d["y"] is not None}):
            idx = [i for i, d in enumerate(items) if d["y"] == yv]
            ax.annotate(f"Y={yv:g}", xy=(float(np.mean(pos[idx])), 0),
                        xycoords=("data", "axes fraction"),
                        xytext=(0, -25), textcoords="offset points",
                        ha="center", va="top", fontsize=7.5, color="#455a64",
                        fontweight="bold", annotation_clip=False)

        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch
        handles = [Patch(facecolor=mcm.RdYlGn(norm(100.0)),
                         edgecolor="#37474f", label="每次都抬起（100%）"),
                   Patch(facecolor=mcm.RdYlGn(norm(50.0)),
                         edgecolor="#37474f", label="时好时坏"),
                   Patch(facecolor=mcm.RdYlGn(norm(0.0)),
                         edgecolor="#37474f", label="基本没抬起（0%）"),
                   Line2D([], [], color="#ef6c00", lw=1.2, ls="--",
                          label=f"判据 跳变÷噪声 ≥ {self._sg_jr:g}")]
        ax.legend(handles=handles, fontsize=7.2, ncol=4, loc="upper left",
                  framealpha=.9, borderpad=.3, handlelength=1.4)

        ax.set_xlabel("X (mm)　每组 = 同一 Y 行的测点",
                      fontsize=8.5, labelpad=17)
        ax.set_ylabel("跳变 ÷ 噪声（对数）", fontsize=8.5)
        ax.set_title(f"每个测点的应变片台阶信噪比（{agg}）　"
                     f"柱高 = 台阶多明显，颜色 = 有效率",
                     fontsize=9.5, fontweight="bold", pad=4)
        ax.grid(True, axis="y", alpha=.25, zorder=0)
        ax.tick_params(labelsize=8)

    def _stat_overlay(self, ax, rows, ch, th):
        """多次采集的能量包络叠在一张图上：绿=通过 / 红=不通过 / 黑=中位。

        只给「当前测点」模式用（那张图是半幅宽，标题要短）。
        """
        ax.clear()
        mode = self.stat_align_var.get()
        curves = []
        for r in rows:
            m = r["m"][ch]
            e = m.get("env")
            tm = m.get("t_ms")
            if e is None or tm is None or len(e) < 8:
                continue
            x = self._stat_align_x(tm, m.get("peak_i", 0), mode)
            if x.size != e.size or x[-1] <= x[0]:
                continue
            curves.append((x, np.asarray(e, float), float(m["snr"])))
        if not curves:
            ax.set_axis_off()
            return

        lo = min(float(c[0][0]) for c in curves)
        hi = max(float(c[0][-1]) for c in curves)
        if not (np.isfinite(lo) and np.isfinite(hi)) or hi <= lo:
            ax.set_axis_off()
            return
        grid = np.linspace(lo, hi, 260)
        mat = []
        snrs = []
        for x, e, s in curves:
            mat.append(np.interp(grid, x, e, left=np.nan, right=np.nan))
            snrs.append(s)
        mat = np.asarray(mat, dtype=float)
        if mat.size == 0:
            ax.set_axis_off()
            return
        snrs = np.asarray(snrs, dtype=float)

        # 曲线太多就等间隔抽一批来画（中位曲线仍用全部数据算）
        show = mat.shape[0]
        pick = np.arange(show)
        if show > 200:
            pick = np.linspace(0, show - 1, 200).round().astype(int)
        for k in pick:
            ok = snrs[k] >= th
            ax.plot(grid, np.maximum(mat[k], 1e-3), lw=.6,
                    color=("#2e7d32" if ok else "#c62828"),
                    alpha=.22 if ok else .16, zorder=1)
        med = np.nanmedian(mat, axis=0)
        ax.plot(grid, np.maximum(med, 1e-3), lw=1.9, color="#111111",
                label=f"中位（{mat.shape[0]} 条）", zorder=3)
        ax.set_yscale("log")
        # 收紧 y 轴：差分后的头几点会贴近 0，不裁掉的话整张图被压成一条
        try:
            lo_y = float(np.nanpercentile(mat, 0.5))
            hi_y = float(np.nanmax(mat)) * 2.0
            if np.isfinite(lo_y) and np.isfinite(hi_y) and hi_y > lo_y > 0:
                ax.set_ylim(max(lo_y * 0.8, 1e-3), hi_y)
        except (TypeError, ValueError):
            pass
        ax.set_xlabel({"尾部对齐": "距窗口末端 (ms)　负 = 撞击前，0 = 撞击时刻",
                       "峰值对齐": "距撞击峰 (ms)　负 = 撞击前",
                       "窗口归一化": "窗口位置 (%)"}.get(mode, "ms"),
                      fontsize=8.5)
        ax.set_ylabel("能量包络 (ADC²，对数)", fontsize=8.5)
        if mode != "窗口归一化":
            ax.axvline(0, color="#ef6c00", lw=1.2, ls="--", zorder=2)
            ax.annotate("撞击时刻（对齐点）", xy=(0, 0.96),
                        xycoords=("data", "axes fraction"),
                        xytext=(-5, 0), textcoords="offset points",
                        fontsize=7.5, color="#e65100", va="top", ha="right")
        ax.set_title("本测点每次采集的能量曲线（绿 = 通过 / 红 = 不通过 / 黑 = 中位）",
                     fontsize=8.8, fontweight="bold", pad=4)
        ax.grid(True, alpha=.25)
        ax.tick_params(labelsize=8)
        ax.legend(fontsize=7.5, loc="lower left", framealpha=.85)

    def _stat_aggregate(self, rows, ch, th):
        """按测点聚合，供表格和 CSV 共用。"""
        agg = self.stat_agg_var.get()
        groups = {}
        for r in rows:
            groups.setdefault(r["point"], []).append(r)
        out = []
        for pno, rs in groups.items():
            ms = [r["m"][ch] for r in rs]
            snrs = np.asarray([m["snr"] for m in ms], dtype=float)
            ns = np.asarray([m["n"] for m in ms], dtype=float)
            out.append(dict(
                pt=pno, x=rs[0]["x"], y=rs[0]["y"], nb=len(rs),
                nmin=int(np.nanmin(ns)), nmax=int(np.nanmax(ns)),
                fs=float(np.nanmedian([m["fs"] for m in ms])),
                win=float(np.nanmedian([m["dur_ms"] for m in ms])),
                pos=float(np.nanmedian([m["peak_pos"] for m in ms])),
                noise=_agg([m["noise"] for m in ms], agg),
                peak=_agg([m["peak"] for m in ms], agg),
                snr=_agg(snrs, agg),
                npass=int(np.sum(snrs >= th)),
                rate=float(np.mean(snrs >= th) * 100.0),
            ))
        out.sort(key=lambda d: (d["y"] if d["y"] is not None else 0.0,
                                d["x"] if d["x"] is not None else 0.0))
        return out

    # ---- 当前测点模式 ----

    def _stat_sg_aggregate(self, rows):
        """按测点汇总应变片体检结果（SG 视图的表格用）。

        和 IMU 那张表分开：这里只关心「探头抬起那次台阶」，
        跳变 / 噪声 / 比值都是 `strain_gate` 算出来的原值。
        """
        groups = {}
        for r in rows:
            if r.get("sg"):
                groups.setdefault(r["point"], []).append(r)
        out = []
        for pno, rs in groups.items():
            gs = [r["sg"] for r in rs]
            nok = int(sum(bool(g.get("ok")) for g in gs))
            out.append(dict(
                pt=pno, x=rs[0]["x"], y=rs[0]["y"], nb=len(gs), nok=nok,
                rate=nok * 100.0 / len(gs),
                jump=_agg([g.get("jump", np.nan) for g in gs], "中位"),
                noise=_agg([g.get("noise", np.nan) for g in gs], "中位"),
                jr=_agg([g.get("jr", np.nan) for g in gs], "中位")))
        out.sort(key=lambda d: (d["y"] if d["y"] is not None else 0.0,
                                d["x"] if d["x"] is not None else 0.0))
        return out

    def _stat_fill_sg_table(self, rows):
        """SG 视图右侧的表：每个测点多少次有效、跳变和噪声各是多少。"""
        ag = self._stat_sg_aggregate(rows)
        heads = ["测点", "X", "Y", "块数", "有效", "有效率",
                 "跳变", "噪声", "比值"]
        widths = [44, 40, 40, 42, 42, 54, 56, 56, 48]
        body = []
        for d in ag:
            tag = ("g" if d["rate"] >= 99.9 else
                   ("y" if d["rate"] >= 50 else "r"))
            body.append(((
                d["pt"], _fnum(d["x"], 0), _fnum(d["y"], 0), d["nb"],
                d["nok"], f"{d['rate']:.0f}%", _fnum(d["jump"], 0),
                _fnum(d["noise"], 0), _fnum(d["jr"], 1),
            ), tag))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("sg")
        try:
            self.stat_tbl_title.configure(
                text=f"应变片体检（{len(ag)} 个点，跳变 ≥{self._sg_jump:g} ADC "
                     f"且 比值 ≥{self._sg_jr:g}）　点格子看该点分布")
        except tk.TclError:
            pass

    def _stat_render_point(self, rows, ch, th, nbad=0):
        fig = self.stat_fig
        fig.clear()
        rp = [r for r in rows if r["point"] == self.cur_point]
        if not rp:
            self._stat_draw_msg("当前测点没有可用数据")
            return
        rp.sort(key=lambda r: (r["sample"] or 0))

        gs = GridSpec(1, 2, figure=fig, width_ratios=[1.5, 1.0],
                      left=0.075, right=0.975, top=0.88, bottom=0.13,
                      wspace=0.26)
        ax1 = fig.add_subplot(gs[0, 0])
        ax2 = fig.add_subplot(gs[0, 1])
        self._stat_overlay(ax1, rp, ch, th)

        ax2.clear()
        snr = np.asarray([r["m"][ch]["snr"] for r in rp], dtype=float)
        smp = [r["sample"] for r in rp]
        idx = np.arange(len(rp))
        ax2.bar(idx, snr, width=.75, alpha=.85,
                color=["#2e7d32" if v >= th else "#c62828" for v in snr])
        ax2.axhline(th, color="#ef6c00", lw=1.4, ls="--",
                    label=f"阈值 {th:g}")
        # 动态范围大才用对数轴；只有几倍差距时对数轴会把柱子压成一样高
        top = max(float(np.nanmax(snr)), th) * 1.35
        if snr.max() / max(float(np.nanmin(snr)), 1e-9) > 20:
            ax2.set_yscale("log")
            ax2.set_ylim(max(float(np.nanmin(snr)) * 0.6, 1e-3), top)
        else:
            ax2.set_ylim(0, top)
        step = max(1, len(idx) // 12)
        ax2.set_xticks(idx[::step])
        ax2.set_xticklabels([str(smp[i]) for i in idx[::step]], fontsize=7.5)
        ax2.set_xlabel("第几次采集", fontsize=8.5)
        ax2.set_ylabel("SNR（对数）" if ax2.get_yscale() == "log" else "SNR",
                       fontsize=8.5)
        ax2.set_title(f"逐次 SNR：通过 {int(np.sum(snr >= th))}/{snr.size}",
                      fontsize=9.5, fontweight="bold")
        ax2.grid(True, axis="y", alpha=.25)
        ax2.tick_params(labelsize=8)
        ax2.legend(fontsize=7.5)

        b = self.log.block_meta(self.cur_idx)
        sg_txt = f"　已剔除应变片失效 {nbad} 条" if nbad else ""
        fig.suptitle(
            f"当前测点 {b['point']}/{b['point_total']}"
            f"（X={_fnum(b.get('x'), 1)}, Y={_fnum(b.get('y'), 1)}）"
            f"　{ch.upper()}　{rp[0]['m'][ch]['n']} 点/块　{len(rp)} 次采集"
            f"{sg_txt}",
            fontsize=10.5, fontweight="bold")
        self.stat_canvas.draw_idle()
        self._stat_fill_point_table(rp, ch, th)

    # ---- 表格 ----

    @staticmethod
    def _stat_set_cols(tree, heads, widths, body):
        """重设列 + 重填行（两种模式共用同一个 Treeview）。"""
        cols = [f"c{i}" for i in range(len(heads))]
        tree.configure(columns=cols, displaycolumns=cols)
        for cid, text, w in zip(cols, heads, widths):
            tree.heading(cid, text=text)
            tree.column(cid, width=w, anchor="center", stretch=False)
        for it in tree.get_children():
            tree.delete(it)
        for vals, tag in body:
            tree.insert("", "end", values=vals, tags=(tag,) if tag else ())

    def _stat_fill_grid_table(self, rows, ch, th, nbad=0):
        ag = self._stat_aggregate(rows, ch, th)
        heads = ["测点", "X", "Y", "块数", "样本 min~max", "fs Hz", "窗口 ms",
                 "峰位 %", "噪声", "撞击峰", "SNR", "通过", "通过率"]
        widths = [42, 38, 38, 38, 86, 48, 54, 46, 64, 74, 50, 42, 50]
        body = []
        for d in ag:
            tag = ("g" if d["rate"] >= 90 else
                   ("y" if d["rate"] >= 50 else "r"))
            n_txt = (f"{d['nmin']}" if d["nmin"] == d["nmax"]
                     else f"{d['nmin']}~{d['nmax']}")
            body.append(((
                d["pt"], _fnum(d["x"], 0), _fnum(d["y"], 0), d["nb"], n_txt,
                _fnum(d["fs"], 0), _fnum(d["win"], 0), _fnum(d["pos"], 0),
                _fnum(d["noise"], 0), _fnum(d["peak"], 0),
                _fnum(d["snr"], 1), f"{d['npass']}/{d['nb']}",
                f"{d['rate']:.0f}%",
            ), tag))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("grid")
        sg_txt = (f"　已剔除应变片失效 {nbad} 条" if nbad else "")
        try:
            self.stat_tbl_title.configure(
                text=f"按测点汇总（{len(ag)} 个点，SNR ≥ {th:g}）{sg_txt}"
                     f"　点格子看该点分布 / 双击跳测点")
        except tk.TclError:
            pass

    def _stat_set_mode(self, mode):
        """右侧表当前在说什么：grid（汇总）/ pick（单点分布）/ point / sg /
        freq（频段汇总）/ freqpick（某测点的频段分布）/
        ratio（K 汇总）/ ratiopick（某测点逐轮）。

        只有 pick / freqpick / ratiopick 才显示「← 汇总」按钮，其余模式藏起来。
        """
        self._stat_tbl_mode = mode
        btn = getattr(self, "stat_pick_back", None)
        if btn is None:
            return
        try:
            if mode in ("pick", "freqpick", "ratiopick"):
                btn.grid()
            else:
                btn.grid_remove()
        except tk.TclError:
            pass

    def _stat_fill_pick_table(self, rows, ch, th, nbad=0, sg_rows=None):
        """点中某个坐标格后，右侧列出这个测点**所有块**的值，按指标排序。

        这就是「点 5,5 这一格 → 右边跳出 5,5 这个点所有的 SNR，从大到小排」。
        排序指标跟着当前视图走：

          SNR / 成功率 → SNR
          数值         → 撞击峰（ADC²）
          SG           → 台阶信噪比（跳变 ÷ 噪声）

        返回 True = 填好了；False = 这个坐标在数据里找不到（换了文件之类），
        调用方会退回「按测点汇总」，不需要另外清状态。
        """
        pick = getattr(self, "_stat_pick", None)
        if not pick:
            return False
        x0, y0 = float(pick[0]), float(pick[1])
        sg_mode = sg_rows is not None
        src = sg_rows if sg_mode else rows
        rp = [r for r in src
              if r.get("x") is not None and r.get("y") is not None
              and abs(float(r["x"]) - x0) < 1e-6
              and abs(float(r["y"]) - y0) < 1e-6]
        if not rp:
            # 空格子也要给个回应，否则点了像没反应。换了文件的情况在
            # `_stat_render` 里已经靠 `_stat_pick_log` 把选中清掉了，
            # 所以走到这里就是「这个坐标确实没有数据」。
            self._stat_set_cols(self.stat_tree, ["提示"], [480],
                                [(("该测点没有可用数据"
                                   "（可能全部被判应变片失效，"
                                   "把「记录范围」切到「全部记录」看看）",),
                                  "dim")])
            self._stat_set_mode("pick")
            self._stat_pick_sorted = []
            try:
                self.stat_tbl_title.configure(
                    text=f"测点（X={x0:g}, Y={y0:g}）　没有可用数据")
            except tk.TclError:
                pass
            return True

        def _k(v):
            """排序键：非数值统一沉到最底下，别让 NaN 把顺序搅乱。"""
            try:
                v = float(v)
            except (TypeError, ValueError):
                return float("-inf")
            return v if np.isfinite(v) else float("-inf")

        if sg_mode:
            mname = "台阶信噪比"
            keyf = lambda r: _k((r.get("sg") or {}).get("jr"))      # noqa: E731
        elif self._stat_view_mode() == "num":
            mname = "撞击峰"
            keyf = lambda r: _k(((r.get("m") or {}).get(ch) or {})  # noqa: E731
                                .get("peak"))
        else:
            mname = "SNR"
            keyf = lambda r: _k(((r.get("m") or {}).get(ch) or {})  # noqa: E731
                                .get("snr"))
        desc = bool(getattr(self, "_stat_pick_desc", True))
        rp.sort(key=keyf, reverse=desc)

        body = []
        for n, r in enumerate(rp, 1):
            blk_no = int(r.get("idx", 0)) + 1
            if sg_mode:
                g = r.get("sg") or {}
                ok = bool(g.get("ok"))
                body.append(((
                    n, _fnum(g.get("jr"), 1), "✔" if ok else "✘",
                    r.get("sample"), blk_no,
                    _fnum(g.get("jump"), 0), _fnum(g.get("noise"), 0),
                ), "g" if ok else "r"))
            else:
                m = (r.get("m") or {}).get(ch) or {}
                ok = _k(m.get("snr")) >= th
                body.append(((
                    n, _fnum(m.get("snr"), 1), r.get("sample"), blk_no,
                    _fnum(m.get("peak"), 0), _fnum(m.get("noise"), 0),
                    m.get("n"), _fnum(m.get("fs"), 0),
                    _fnum(m.get("dur_ms"), 0), _fnum(m.get("peak_pos"), 0),
                    "✔" if ok else "✘",
                ), "g" if ok else "r"))

        if sg_mode:
            # 排序用的那一列放在第 2 列：右侧面板只有 300 多像素宽，
            # 排到后面就得横向拖才看得见，等于白排
            heads = ["#", "比值", "有效", "第几次", "块号", "跳变", "噪声"]
            widths = [28, 52, 44, 50, 46, 72, 72]
        else:
            heads = ["#", "SNR", "第几次", "块号", "撞击峰", "噪声",
                     "点数", "fs Hz", "窗口 ms", "峰位 %", "判定"]
            widths = [28, 54, 50, 46, 76, 76, 42, 46, 52, 46, 36]
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("pick")
        self._stat_pick_sorted = rp

        order = "降序" if desc else "升序"
        # 失效条数要按**这个测点**数，不能用全文件的 nbad ——
        # 单点表里写「剔除 6 条」会让人以为这 6 条是这个点的
        nb_pt = 0
        for r in (self._stat_rows or []):
            g = r.get("sg")
            if g is None or g.get("ok", True):
                continue
            if r.get("x") is None or r.get("y") is None:
                continue
            if (abs(float(r["x"]) - x0) < 1e-6
                    and abs(float(r["y"]) - y0) < 1e-6):
                nb_pt += 1
        extra = f"（失效 {nb_pt} 条已剔除）" if (nb_pt and not sg_mode) else ""
        try:
            self.stat_tbl_title.configure(
                text=f"测点 {rp[0].get('point')}（X={x0:g}, Y={y0:g}）"
                     f"　{len(rp)} 块{extra} · 按 {mname} {order}")
        except tk.TclError:
            pass
        return True

    def _stat_fill_point_table(self, rp, ch, th):
        heads = ["第几次", "点数", "fs Hz", "窗口 ms", "峰位 %",
                 "噪声", "撞击峰", "SNR", "判定"]
        widths = [54, 50, 54, 62, 52, 74, 88, 58, 44]
        body = []
        for r in rp:
            m = r["m"][ch]
            ok = m["snr"] >= th
            body.append(((
                r["sample"], m["n"], _fnum(m["fs"], 0), _fnum(m["dur_ms"], 0),
                _fnum(m["peak_pos"], 0), _fnum(m["noise"], 0),
                _fnum(m["peak"], 0), _fnum(m["snr"], 1),
                "✔" if ok else "✘",
            ), "g" if ok else "r"))
        self._stat_set_cols(self.stat_tree, heads, widths, body)
        self._stat_set_mode("point")
        try:
            self.stat_tbl_title.configure(
                text=f"当前测点逐次明细（{len(rp)} 次，SNR ≥ {th:g}）"
                     f"　双击一行跳到该次采集")
        except tk.TclError:
            pass

    def _stat_tree_activate(self, _event=None):
        """双击表格：汇总模式跳到该测点，分布模式跳到那一块，当前测点跳该次采集。"""
        if self.log is None:
            return
        sel = self.stat_tree.selection()
        if not sel:
            return
        vals = self.stat_tree.item(sel[0], "values")
        try:
            if self._stat_tbl_mode == "pick":
                # 按「行号」回查排好序的那一份，不靠列位置 ——
                # 列顺序以后怎么调都不会把跳转搞坏
                pos = self.stat_tree.index(sel[0])
                rp = getattr(self, "_stat_pick_sorted", []) or []
                if not (0 <= pos < len(rp)):
                    return
                idx = int(rp[pos].get("idx", -1))
                if not (0 <= idx < self.log.n_blocks):
                    return
                blk = self.log.block_meta(idx)
                pts = [p["point"] for p in self.log.points]
                if blk.get("point") in pts:
                    self._goto_point_pos(pts.index(blk["point"]))
                self.set_sample(blk.get("sample") or 1)
            elif self.stat_mode_var.get() == "当前测点":
                self.set_sample(int(float(vals[0])))
            else:
                pno = int(float(vals[0]))
                pts = [p["point"] for p in self.log.points]
                if pno in pts:
                    self._goto_point_pos(pts.index(pno))
        except (ValueError, IndexError, TypeError, tk.TclError):
            return

    # ---- 导出 / 与计算页同步 ----

    def _stat_export(self):
        """导出统计 CSV：先一段口径说明，再按测点汇总，最后逐条明细。"""
        if not self._stat_rows:
            messagebox.showinfo("提示", "还没有统计数据，先点「重算」",
                                parent=self)
            return
        ch = self.stat_ch_var.get() or self._stat_default_channel()
        th = self._stat_threshold()
        prm = self._stat_params()
        rows, nbad = self._stat_pick_rows(ch)
        if self._stat_view_mode() == "ratio":
            # 和屏幕上的「动态阈值」视图保持同一批块：那一组不套 SNR 判据、
            # 也不套应变片剔除（倍率跟这两件事无关）。不这样的话，
            # 应变片判据把整份文件都判失效时，导出的 K 表会是空的。
            rows = [r for r in (self._stat_rows or [])
                    if (r.get("ratio") or {}).get(ch) is not None]
            nbad = 0
        name = self.log.path.replace("\\", "/").split("/")[-1]
        path = filedialog.asksaveasfilename(
            parent=self, title="导出统计数据", defaultextension=".csv",
            initialfile=f"统计_{name.rsplit('.', 1)[0]}_{ch}.csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["# 文件", name])
                w.writerow(["# 通道", ch])
                calc = getattr(self, "_calc_prm", None)
                if calc and calc.get("expr"):
                    w.writerow(["# 公式（来自计算页）", calc["expr"]])
                else:
                    w.writerow(["# 公式（默认）",
                                f"n = movmean(square(diff(notch({ch}, "
                                f"{prm['f0']:g}, {prm['q']:g}))), "
                                f"{prm['smooth']})"])
                w.writerow(["# 噪声",
                            f"max(n 前 {100 - prm['tail']:g}%)"])
                w.writerow(["# 撞击峰", f"max(n 后 {prm['tail']:g}%)"])
                w.writerow(["# SNR", "撞击峰 / 噪声"])
                w.writerow(["# 通过判据", f"SNR >= {th:g}"])
                w.writerow(["# 对齐方式", self.stat_align_var.get()])
                w.writerow(["# 热力图视图", self.stat_view_var.get()])
                scope = getattr(self, "stat_scope_var", None)
                w.writerow(["# 记录范围",
                            (scope.get() if scope else "剔除应变片失败")])
                _npt = int(self._stat_params().get("npt") or 0)
                if _npt > 0:
                    w.writerow(["# 测点范围", f"只算前 {_npt} 个测点"])
                if nbad:
                    w.writerow(["# 应变片失效",
                                f"{nbad} 条（末端跳变 < {self._sg_jump:g} ADC "
                                f"或 跳变/噪声 < {self._sg_jr:g}；"
                                f"基线取前 n-{self._sg_flat} 点）"
                                + ("，已剔除" if (scope is None or
                                                scope.get() != "全部记录")
                                   else "，仍计入")])
                w.writerow([])
                w.writerow(["测点", "X", "Y", "块数", "样本min", "样本max",
                            "fs Hz", "窗口 ms", "峰位 %", "噪声", "撞击峰",
                            "SNR", "通过数", "通过率 %"])
                for d in self._stat_aggregate(rows, ch, th):
                    w.writerow([d["pt"], _fnum(d["x"], 3), _fnum(d["y"], 3),
                                d["nb"], d["nmin"], d["nmax"],
                                _fnum(d["fs"], 2), _fnum(d["win"], 1),
                                _fnum(d["pos"], 1), _fnum(d["noise"], 1),
                                _fnum(d["peak"], 1), _fnum(d["snr"], 3),
                                d["npass"], f"{d['rate']:.1f}"])
                # 视图切到「动态阈值」时，附一段 K 表 —— 这张表是直接灌固件用的
                if self._stat_view_mode() == "ratio":
                    tb = self._stat_ratio_table(rows, ch)
                    w.writerow([])
                    w.writerow(["# 动态阈值：倍率 / 比例（V49 口径，不做归一化）"])
                    w.writerow(["# 底噪",
                                f"max(({ch}[:{prm['rhead']}] - "
                                f"median({ch}[:{prm['rhead']}]))^2)"])
                    w.writerow(["# 峰值",
                                f"max((base_sub({ch}, {prm['rwin']}))^2 的"
                                f"最后 {prm['tail']:g}%)"])
                    w.writerow(["# 倍率", "峰值 / 底噪"])
                    w.writerow(["# 单次",
                                "同一轮同一点多块取中位，不除以任何数"])
                    w.writerow(["# 综合",
                                f"全部 {len(tb['runs'])} 轮的块合并取中位"])
                    w.writerow(["# 建议阈值",
                                f"= {th:g} × (该点中位 ÷ 全点中位)，比例限 "
                                f"{RATIO_K_MIN:g}~{RATIO_K_MAX:g}"])
                    w.writerow(["测点", "X", "Y", "块数", "中位倍率", "最大倍率",
                                "跨轮IQR %", "建议阈值"])
                    for kk in sorted(tb["keys"],
                                     key=lambda k: -(tb["med"].get(k) or 0)):
                        krel = tb["krel"].get(kk, float("nan"))
                        kc = (min(max(krel, RATIO_K_MIN), RATIO_K_MAX)
                              if np.isfinite(krel) else float("nan"))
                        iq = tb["iqr"].get(kk, float("nan"))
                        w.writerow([tb["pt"].get(kk, ""),
                                    _fnum(kk[0], 3), _fnum(kk[1], 3),
                                    tb["n"].get(kk, 0),
                                    _fnum(tb["med"].get(kk), 2),
                                    _fnum(tb["mx"].get(kk), 2),
                                    "" if not np.isfinite(iq)
                                    else f"{iq * 100:.1f}",
                                    _fnum(th * kc, 3)])
                    # 逐轮明细：每轮每点的倍率（单次图取的就是这一列）
                    w.writerow([])
                    w.writerow(["# 逐轮明细",
                                "倍率 = 该轮该点多块中位，原始值不归一"])
                    w.writerow(["第几次", "测点", "X", "Y", "块数", "倍率"])
                    for run in tb["runs"]:
                        for kk in sorted(tb["raw_run"].get(run, {})):
                            w.writerow(["—" if run is None else f"{run:g}",
                                        tb["pt"].get(kk, ""),
                                        _fnum(kk[0], 3), _fnum(kk[1], 3),
                                        tb["cnt_run"][run].get(kk, 0),
                                        _fnum(tb["raw_run"][run][kk], 2)])
                # 视图切到 SG 时，再附一段应变片体检（按全部记录，含失效）
                sgr = (self._stat_sg_rows()
                       if self._stat_view_mode() == "sg" else [])
                if sgr:
                    w.writerow([])
                    w.writerow(["应变片体检（全部记录，含失效）"])
                    w.writerow(["# 判据", f"跳变 >= {self._sg_jump:g} ADC 且 "
                                          f"跳变/噪声 >= {self._sg_jr:g}"])
                    w.writerow(["测点", "X", "Y", "块数", "有效数",
                                "有效率 %", "跳变中位", "噪声中位", "比值中位"])
                    for d in self._stat_sg_aggregate(sgr):
                        w.writerow([d["pt"], _fnum(d["x"], 3),
                                    _fnum(d["y"], 3), d["nb"], d["nok"],
                                    f"{d['rate']:.1f}", _fnum(d["jump"], 1),
                                    _fnum(d["noise"], 2), _fnum(d["jr"], 2)])
                w.writerow([])
                w.writerow(["逐条明细"])
                w.writerow(["测点", "X", "Y", "第几次", "点数", "fs Hz",
                            "窗口 ms", "峰位 %", "噪声", "撞击峰", "SNR",
                            "判定"])
                for r in rows:
                    m = r["m"][ch]
                    w.writerow([r["point"], _fnum(r["x"], 3),
                                _fnum(r["y"], 3), r["sample"], m["n"],
                                _fnum(m["fs"], 2), _fnum(m["dur_ms"], 1),
                                _fnum(m["peak_pos"], 1),
                                _fnum(m["noise"], 1), _fnum(m["peak"], 1),
                                _fnum(m["snr"], 3),
                                "通过" if m["snr"] >= th else "不通过"])
        except OSError as e:
            messagebox.showerror("错误", f"写文件失败：\n{e}", parent=self)
            return
        messagebox.showinfo("完成", f"已导出：\n{path}", parent=self)

    # ---------------- 导出 HTML 报告 ----------------

    def _export_report(self):
        '''导出报告：只导出「当前所在页签」的数据，生成单文件 HTML。

        当前停在哪个页就只导哪一页：
          统计 → SNR/成功率热点图 + 汇总表 + 逐次明细
          计算 → 表达式曲线 + 数值摘要
          频谱 → 幅值谱 / Welch / 时频图 + 主峰表
          偏移 → 明细 + 统计摘要 + 各点达标判定 + 探点热点图
          波形 / 数据表 / 拐点 / 时间 / 网床 / 筛选 → 该页的图 + 表格（通用抓取）
        图片走 base64 内嵌，报告是一个 .html 单文件，可以直接发出去。
        '''
        if self.log is None:
            messagebox.showinfo("提示", "请先打开文件（Ctrl+O）", parent=self)
            return
        name = os.path.basename(self.log.path)
        stem = os.path.splitext(name)[0]

        # 当前页签 → 标识 / 中文名
        cur = str(self.nb.select())
        page_map = {
            str(getattr(self, "page_wave", "")): "wave",
            str(getattr(self, "page_table", "")): "table",
            str(getattr(self, "page_stat", "")): "stat",
            str(getattr(self, "page_calc", "")): "calc",
            str(getattr(self, "page_knee", "")): "knee",
            str(getattr(self, "page_spec", "")): "spec",
            str(getattr(self, "page_time", "")): "time",
            str(getattr(self, "page_mesh", "")): "mesh",
            str(getattr(self, "page_filter", "")): "filter",
            str(getattr(self, "page_bst", "")): "bst",
        }
        page_key = page_map.get(cur, "stat")
        page_name = {"wave": "波形", "table": "数据表", "stat": "统计",
                     "calc": "计算", "knee": "拐点", "spec": "频谱",
                     "time": "时间", "mesh": "网床", "filter": "筛选",
                     "bst": "偏移"}.get(page_key, page_key)

        parts = []
        parts.append(f"<h1>{_esc(name)}　{page_name}报告</h1>")
        parts.append(
            f'<p class="meta">只导出当前「{_esc(page_name)}」页的数据　·　'
            f'{self.log.n_blocks} 块记录　·　'
            f'生成于 {time.strftime("%Y-%m-%d %H:%M")}</p>')

        if page_key == "stat":
            ch = self.stat_ch_var.get() or self._stat_default_channel()
            th = self._stat_threshold()
            prm = self._stat_params()
            rows, nbad = self._stat_pick_rows(ch)
            if not rows:
                messagebox.showinfo(
                    "提示",
                    "统计数据还没算完。\n\n"
                    "先到「统计」页点一下「重算」，等进度跑完再导出报告。",
                    parent=self)
                return

            name = os.path.basename(self.log.path)
            cname = ch.upper() if ch != "raw" else self._strain_name()
            agg = self.stat_agg_var.get()
            view_txt = self.stat_view_var.get()
            snrs = np.asarray([r["m"][ch]["snr"] for r in rows], dtype=float)
            noises = np.asarray([r["m"][ch]["noise"] for r in rows], dtype=float)
            peaks = np.asarray([r["m"][ch]["peak"] for r in rows], dtype=float)
            rate = float(np.mean(snrs >= th) * 100.0)
            npt = len({r["point"] for r in rows})
            scope = getattr(self, "stat_scope_var", None)
            allrec = scope is not None and scope.get() == "全部记录"
            calc = getattr(self, "_calc_prm", None)
            if calc and calc.get("expr"):
                f_txt = calc["expr"]
                f_src = "计算页表达式"
            else:
                f_txt = (f"notch({cname}, {prm['f0']:g}, {prm['q']:g}) → "
                         f"diff → square → movmean({prm['smooth']})")
                f_src = "计算页还没设公式，用默认口径"

            # 统计页 meta
            _cn = ch.upper() if ch != "raw" else self._strain_name()
            parts.append(f'<p class="meta">统计通道 {_esc(_cn)}　·　'
                         f'{len(rows)} 条统计记录　·　阈值 {th:g}</p>')
            # ---------- 关键指标 ----------
            parts.append('<div class="kpi">' + "".join(
                f"<div><span>{_esc(k)}</span><b>{_esc(v)}</b></div>"
                for k, v in (
                    ("成功率", f"{rate:.0f}%"),
                    ("SNR 中位", f"{float(np.median(snrs)):.1f}"),
                    ("噪声中位", _fmt(np.median(noises), 0)),
                    ("撞击峰中位", _fmt(np.median(peaks), 0)),
                    ("统计块数", f"{snrs.size}"),
                    ("通道 / 阈值", f"{cname} ≥ {th:g}"),
                    ("应变片失效", (f"{nbad} 条" + ("·仍计入" if allrec else "·已剔除"))
                     if nbad else "无"),
                )) + "</div>")

            # ---------- 0 口径 ----------
            parts.append("<h2>0　口径</h2>")
            parts.append(f'<div class="formula">{_esc(f_txt)}'
                         f'<br><span style="color:#8a95a3">— {_esc(f_src)}</span>'
                         '</div>')
            parts.append(
                '<div class="note">'
                '能量包络 <code>n = movmean(square(diff(notch(x, f0, Q))), 平滑点)</code>'
                '，单位 (ADC)²。<br>'
                f'噪声 = max(n 前 {100 - prm["tail"]:g}%)　·　'
                f'撞击峰 = max(n 后 {prm["tail"]:g}%)　·　SNR = 撞击峰 ÷ 噪声。<br>'
                '两者都取<b>最大值</b>而不是中位数：采集端是固定阈值实时判触发，'
                '一次毛刺就会误触，用中位数会把这种风险藏起来。<br>'
                f'热力图视图：{_esc(view_txt)}'
                '（「数值」视图里格子数字是 ADC²；「SG」视图左图是应变片有效率、'
                '右图是 SNR，按全部记录算，不受「记录范围」影响）<br>'
                f'统计量取{_esc(agg)}；每点最多算 '
                f'{prm["capb"] if prm["capb"] else "全部"} 块'
                '（大日志按等间隔抽样，热力图照样准）。<br>'
                + (f'<b>应变片失效 {nbad} 条已剔除</b>：末端单点跳变 '
                   f'&lt; {self._sg_jump:g} ADC 或 跳变 ÷ 基线噪声 '
                   f'&lt; {self._sg_jr:g}'
                   '（调零失败，整条作废，分母不含它们）。'
                   if (nbad and not allrec) else
                   (f'本报告按「全部记录」统计，其中 {nbad} 条应变片失效记录仍计在分母里。'
                    if nbad else ''))
                + '</div>')
            # ---------- 1 统计 ----------
            parts.append("<h2>1　统计</h2>")
            sgr = self._stat_sg_rows() if self._stat_view_mode() == "sg" else []
            rfig = Figure(figsize=(9.8, 8.0), dpi=115)
            if self._stat_grid_figure(rfig, rows, ch, th, nbad, rows_all=sgr):
                parts.append(f'<img src="data:image/png;base64,'
                             f'{_fig_png(rfig, 115)}">')
            else:
                parts.append('<div class="note">本文件没有网格坐标（扁平记录），'
                             '没有热点图。</div>')

            # SG 视图额外附一张应变片体检表（全部记录，含失效）
            if sgr:
                sag = self._stat_sg_aggregate(sgr)
                parts.append(f"<h3>应变片体检（{len(sag)} 个点 / 全部 "
                             f"{len(sgr)} 块含失效）</h3>")
                parts.append(_html_table(
                    ["测点", "X", "Y", "块数", "有效", "有效率",
                     "跳变", "噪声", "比值"],
                    [[d["pt"], _fmt(d["x"], 0), _fmt(d["y"], 0), d["nb"],
                      d["nok"], f"{d['rate']:.0f}%", _fmt(d["jump"], 0),
                      _fmt(d["noise"], 0), _fmt(d["jr"], 1)] for d in sag]))

            ag = self._stat_aggregate(rows, ch, th)
            heads = ["测点", "X", "Y", "块数", "fs Hz", "窗口 ms", "峰位 %",
                     "噪声", "撞击峰", "SNR", "通过", "通过率"]
            body = [[d["pt"], _fmt(d["x"], 0), _fmt(d["y"], 0), d["nb"],
                     _fmt(d["fs"], 0), _fmt(d["win"], 0), _fmt(d["pos"], 0),
                     _fmt(d["noise"], 0), _fmt(d["peak"], 0), _fmt(d["snr"], 1),
                     f"{d['npass']}/{d['nb']}", f"{d['rate']:.0f}%"]
                    for d in ag]
            parts.append(f"<h3>按测点汇总（{len(ag)} 个点，SNR ≥ {th:g}）</h3>")
            parts.append(_html_table(heads, body))

            # 当前测点逐次明细（截 30 行，全量看界面上的表或导 CSV）
            rp = sorted([r for r in rows if r["point"] == self.cur_point],
                        key=lambda r: (r["sample"] or 0))
            if rp:
                show = rp[:30]
                body = []
                for r in show:
                    m = r["m"][ch]
                    ok = m["snr"] >= th
                    body.append([r["sample"], m["n"], _fmt(m["fs"], 0),
                                 _fmt(m["dur_ms"], 0), _fmt(m["peak_pos"], 0),
                                 _fmt(m["noise"], 0), _fmt(m["peak"], 0),
                                 _fmt(m["snr"], 1), "✔" if ok else "✘"])
                parts.append(f"<h3>当前测点 {self.cur_point} 的逐次明细"
                             f"（{len(rp)} 次"
                             + (f"，只列前 {len(show)} 次" if len(rp) > len(show)
                                else "") + "）</h3>")
                parts.append(_html_table(
                    ["第几次", "点数", "fs Hz", "窗口 ms", "峰位 %", "噪声",
                     "撞击峰", "SNR", "判定"], body))
        elif page_key == "calc":
            # ---------- 2 计算 ----------
            parts.append("<h2>2　计算</h2>")
            cp = self.calc_panel
            cres = getattr(cp, "_res", None) if cp is not None else None
            if not cres:
                parts.append('<div class="note">「计算」页还没出过结果。'
                             '去那边按一下「绘图」，再导出这一节就有内容了。'
                             '</div>')
            else:
                parts.append('<div class="formula">'
                             + "<br>".join(_esc(e) for e in cres) + "</div>")
                parts.append(f'<img src="data:image/png;base64,'
                             f'{_fig_png(cp.fig, 115)}">')
                body = []
                for e, arr in cres.items():
                    a = np.asarray(arr, dtype=float)
                    fin = a[np.isfinite(a)]
                    if fin.size:
                        body.append([e, fin.size, _fmt(fin.min(), 2),
                                     _fmt(fin.max(), 2), _fmt(fin.mean(), 2),
                                     _fmt(fin.std(), 2), _fmt(_ac_rms(a), 3)])
                    else:
                        body.append([e, 0, "—", "—", "—", "—", "—"])
                parts.append("<h3>表达式数值摘要</h3>")
                parts.append(_html_table(
                    ["表达式", "点数", "最小", "最大", "均值", "标准差",
                     "交流 RMS"], body, left_cols=1))
        elif page_key == "spec":
            # ---------- 3 频谱 ----------
            parts.append("<h2>3　频谱</h2>")
            sp = self.spec_panel
            sres = getattr(sp, "_res", None) if sp is not None else None
            if not sres:
                parts.append('<div class="note">「频谱」页还没出过结果。'
                             '去那边按一下「绘图」，再导出这一节就有内容了。'
                             '</div>')
            else:
                parts.append(
                    f'<p class="meta">方法 {_esc(sp.method_var.get())}　·　'
                    f'窗 {_esc(sp.win_var.get())}　·　'
                    f'{_esc(sp.status_var.get())}</p>')
                parts.append(f'<img src="data:image/png;base64,'
                             f'{_fig_png(sp.fig, 115)}">')
                heads = ["通道", "点数", "df Hz", "主峰1 Hz", "幅值", "能量占比",
                         "主峰2 Hz", "幅值", "主峰3 Hz", "幅值"]
                body = []
                for label, r in sres.items():
                    if not isinstance(r, dict) or "y" not in r:
                        continue
                    f, y = r["f"], r["y"]
                    dfh = r.get("df") or 0.0
                    pw = np.asarray(r["amp"], dtype=float) ** 2
                    row = [label, int(f.size), _fmt(dfh, 3)]
                    for k, j in enumerate(_find_peaks(f, y, k=3, df=dfh)):
                        row += [_fmt(f[j], 1), _fmt(y[j], 2)]
                        if k == 0:
                            row.append(f"{_peak_share(f, pw, j, dfh):.0f}%")
                    while len(row) < len(heads):
                        row.append("—")
                    body.append(row)
                if body:
                    parts.append(f"<h3>各通道主峰（{_esc(sp.method_var.get())}）"
                                 "</h3>")
                    parts.append(_html_table(heads, body, left_cols=1))
                else:
                    parts.append('<div class="note">当前是时频图（STFT），'
                                 '没有单条幅值谱可比，峰表略。</div>')
        elif page_key == "bst":
            # ---------- 4 偏移 ----------
            # 偏移页是惰性创建的，用户可能没点过它；导出前先确保面板存在并已加载日志。
            try:
                if getattr(self, "bst_panel", None) is None:
                    self._ensure_bst()
                if self.bst_panel is not None:
                    self.bst_panel.on_show()
            except Exception:                          # noqa: BLE001
                pass
            bp = getattr(self, "bst_panel", None)
            bdat = bp.report_data() if bp is not None else None
            parts.append("<h2>4　偏移</h2>")
            if not bdat:
                parts.append('<div class="note">「偏移」页还没有数据。'
                             '先打开一份带块头数值字段（如 bst_zoft）的日志，'
                             '到「偏移」页选好指标和点，再来导出这一节。</div>')
            else:
                where = (bdat["sel_xy"] if bdat["sel_xy"]
                         else "全部点")
                mode = "每 3 次取中位" if bdat["group3"] else "全部一起算"
                parts.append(
                    f'<p class="meta">指标 {_esc(bdat["metric"])}　·　{_esc(where)}'
                    f'　·　统计口径：{mode}　·　共 {len(bdat["body"])} 行明细</p>')
                fig = bdat.get("fig")
                if fig is not None:
                    try:
                        parts.append(f'<img src="data:image/png;base64,'
                                     f'{_fig_png(fig, 115)}">')
                    except Exception:                  # noqa: BLE001
                        pass
                parts.append("<h3>统计摘要</h3>")
                parts.append(_html_table(["统计项", "数值"], bdat["stat_rows"]))
                cap = (f"偏移明细（{len(bdat['body'])} 行" +
                       (f"，只列前 30 行" if len(bdat["body"]) > 30 else "") + "）")
                parts.append(f"<h3>{cap}</h3>")
                show = bdat["body"][:30]
                # 前 2 列（块号/坐标）左对齐，数值列居中
                parts.append(_html_table(bdat["heads"], show, left_cols=2))
                if len(bdat["body"]) > 30:
                    parts.append('<div class="note">只列了前 30 行，'
                                 '全量明细请到「偏移」页点「导出 CSV」。</div>')

                # 各点达标判定（极差 ≤ 0.02 且 标准差 ≤ 0.003）
                q = bdat.get("quality")
                if q and q["items"]:
                    nb = q["njudge"] - q["nbad"]
                    parts.append("<h3>各点达标判定</h3>")
                    parts.append(
                        f'<p class="meta">判据：极差 ≤ {q["range_lim"]:g}　且　'
                        f'标准差 ≤ {q["std_lim"]:g}　·　'
                        f'口径：{_esc("每 3 次取中位" if q["group3"] else "原始探测")}'
                        f'　·　'
                        f'<b style="color:#2e9e5b">{nb}/{q["njudge"]} 达标</b>'
                        + (f'　·　<b style="color:#d64541">{q["nbad"]} 不达标</b>'
                           if q["nbad"] else "")
                        + (f'　·　<span style="color:#7a8894">{q["nshort"]} '
                           f'点样本不足（只采到 1 条，判不了）</span>'
                           if q.get("nshort") else "") + "</p>")
                    nfb = sum(1 for it in q["items"] if it.get("fallback"))
                    if nfb:
                        parts.append('<div class="note">有 '
                                    f'{nfb} 点原始探测不足 3 条、按「每3取中位」'
                                    '只剩 1 组；这些点已回退按原始探测值判定'
                                    '（表中「组数」列为 0 的行），避免误标样本不足。</div>')
                    qheads = ["坐标", "组数", "原始条数", "中位数", "极差",
                              "标准差", "极差判定", "标准差判定", "综合"]
                    qbody = []
                    for it in q["items"]:
                        xy = _bst_xy(it["x"], it["y"]) or "—"
                        enough = it.get("enough", True)
                        qbody.append([
                            xy, it.get("n_group", it["n"]),
                            it.get("n_raw", it["n"]),
                            _fmt_sig(it["med"], 4),
                            _fmt_sig(it["rng"], 4) if enough else "—",
                            _fmt_sig(it["std"], 4) if enough else "—",
                            ("✔" if it["ok_rng"] else "✘") if enough else "—",
                            ("✔" if it["ok_std"] else "✘") if enough else "—",
                            (("达标" if it["ok"] else "不达标")
                             + ("（原始）" if it.get("fallback") else ""))
                            if enough else "样本不足"])
                    parts.append(_html_table(qheads, qbody))
        else:

            # 其它页：抓该页的 figure + Treeview 表格
            page = getattr(self, {"wave": "page_wave", "table": "page_table",
                                  "knee": "page_knee", "time": "page_time",
                                  "mesh": "page_mesh",
                                  "filter": "page_filter"}.get(page_key, ""), None)
            fig = None
            if page_key == "wave":
                fig = getattr(self, "fig", None)
            else:
                _pa = {"knee": "knee_panel", "time": "time_panel",
                       "mesh": "mesh_panel", "filter": "filter_panel"}.get(page_key)
                if _pa:
                    _panel = getattr(self, _pa, None)
                    fig = getattr(_panel, "fig", None) if _panel is not None else None
            if fig is not None:
                try:
                    parts.append(f'<img src="data:image/png;base64,'
                                 f'{_fig_png(fig, 115)}">')
                except Exception:                      # noqa: BLE001
                    pass
            trees = []
            def _walk(w):
                try:
                    for _c in w.winfo_children():
                        if isinstance(_c, ttk.Treeview):
                            trees.append(_c)
                        _walk(_c)
                except tk.TclError:
                    pass
            if page is not None and hasattr(page, "winfo_children"):
                _walk(page)
            for tv in trees:
                cols = [tv.heading(c, "text") for c in tv["columns"]]
                all_ids = list(tv.get_children())
                out = [list(tv.item(iid, "values")) for iid in all_ids[:60]]
                if cols and out:
                    cap = f"表格（{len(out)} 行"
                    if len(all_ids) > 60:
                        cap += "，只列前 60 行"
                    parts.append(f"<h3>{cap}）</h3>")
                    parts.append(_html_table(cols, out))
            if fig is None and not trees:
                parts.append('<div class="note">这一页当前没有可导出的图或表格。'
                             '先到该页点「绘图 / 计算」生成结果，再回来导出。</div>')
        html = (
            '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            f"<title>{_esc(name)} 波形统计报告</title>"
            f"<style>{REPORT_CSS}</style></head><body><div class=\"wrap\">"
            + "\n".join(parts)
            + "<footer>波形分析工具　·　"
            + time.strftime("%Y-%m-%d %H:%M:%S")
            + "　·　图片已内嵌，单文件可直接转发</footer>"
            "</div></body></html>")

        stem = os.path.splitext(name)[0]
        path = filedialog.asksaveasfilename(
            parent=self, title="导出 HTML 报告", defaultextension=".html",
            filetypes=[("HTML 报告", "*.html"), ("所有文件", "*.*")],
            initialfile=f"报告_{stem}_{page_key}.html")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fp:
                fp.write(html)
        except OSError as e:
            messagebox.showerror("导出失败", f"写文件失败：\n{e}", parent=self)
            return
        if messagebox.askyesno(
                "导出完成",
                f"报告已保存：\n{path}\n\n共 {len(parts)} 个区块，"
                f"约 {len(html) / 1024:.0f} KB。\n\n现在打开看看？",
                parent=self):
            try:
                os.startfile(path)          # 仅 Windows
            except (AttributeError, OSError):
                messagebox.showinfo("提示", f"文件已保存，请手动打开：\n{path}",
                                    parent=self)

    # ---------------- 计算页 → 统计页（唯一的口径来源） ----------------

    def _parse_calc_expr(self):
        """从「计算」页的表达式里抠出 通道 / 处理链 / 平滑点数 / 原文。

        结构上只认「去干扰 + 滑动平均」，但**宽容三种写法**：

            movmean(square(diff(notch(notch(ay, 125, 20.83), 250, 41.67))), 5)
            notch(notch(ay, 125, 20.83), 250, 41.67)      ← 只写陷波也算
            cancel(cancel(ay, 62.5), 125)                 ← 只写对消也算
            movmean(square(diff(baseline(ay, 32))), 2)    ← 均值基线也算

        第三种是 11-01 加的（移植 denoise.py）：对消和陷波一样是「去干扰」的一步，
        统计页必须按同样的顺序做一遍，否则两边算出来的噪声 / 撞击峰对不上。
        第四种是 11-04 加的：均值基线（baseline）也是链上的一级，只写它、
        或把它套在陷波 / 对消外面，统计页都照做。

        第二种是 10-31 用户报的坑：计算页只写陷波链（看滤波后的波形），
        统计页却显示「还没设 → 暂用默认」。现在只要表达式里有处理函数，就把
        处理链和轴取过来；平滑点取文本里 movmean(..., n) 的 n，找不到用默认
        （2 点）—— 统计口径本来就是「去干扰 → 差分 → 平方 → 滑动平均」，
        缺的那几步按定义补上就行，没必要因为少写一层外壳就整条作废。

        处理**可以混着来、可以有任意多级**（`filter_chain` 按作用顺序拆）：

            movmean(square(diff(notch(notch(ay, 125, 20.83), 250, 41.67))), 5)
                                        └─内层─┘        └─外层─┘

        全部按顺序记进 `chain`，统计页才会逐级照做。原来只用正则抓第一个
        `notch(标识符, f, Q)`，外层调用（第一个参数是嵌套调用）根本匹配不到
        —— 于是改外层的频率 / Q，统计页的数一动不动。

        返回 dict(ch, f0, q, notches, chain, smooth, expr)；一个处理函数都找不到返回 None。
        """
        panel = getattr(self, "calc_panel", None)
        if panel is None:
            return None
        try:
            text = panel.expr_text.get("1.0", "end")
        except (AttributeError, tk.TclError):
            return None
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        num = r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"
        # 平滑点：找以 movmean(..., n) 结尾的行。`.*` 必须贪婪到行尾，
        # 否则会抓到 notch(ay, 125, 20.83) 里的 20.83
        sm = METRIC_DEFAULTS["smooth"]
        for ln in lines:
            m2 = re.search(r"movmean\(.*,\s*(" + num + r")\s*\)\s*$", ln)
            if not m2:
                continue
            try:
                sm = max(1, int(round(float(m2.group(1)))))
            except ValueError:
                pass
            break
        # 优先「同一行既有处理函数又有 movmean」的完整能量包络，其次任意含
        # 处理函数的行。三种写法都认：notch 链 / cancel 链 / denoise 一步到位
        keys = ("notch(", "cancel(", "denoise(", "autocancel(", "baseline(")
        for need_movmean in (True, False):
            for ln in lines:
                if not any(k in ln for k in keys):
                    continue
                if need_movmean and "movmean(" not in ln:
                    continue
                ch, ops = filter_chain(ln)
                if not (ch and ops):
                    continue
                nch = [(f, q) for k, f, q in ops if k == "notch"]
                # 没有陷波时，f0 取第一级「真滤波」的频率；只写均值基线的话
                # 那个数字是窗口点数（32），不能当频率用 —— 退回默认 250
                f0 = nch[0][0] if nch else next(
                    (f for k, f, _ in ops if k != "base"),
                    METRIC_DEFAULTS["f0"])
                return dict(ch=ch.lower(),
                            f0=float(f0),
                            q=float(nch[0][1] if nch else METRIC_DEFAULTS["q"]),
                            notches=list(nch), chain=list(ops),
                            smooth=sm, expr=ln)
        return None

    def _calc_to_stat(self, silent=False):
        """计算页 → 统计页：把计算页的公式定为统计口径，参数变了才重算。

        计算页重画后自动调（silent=True）：表达式没变就什么都不做，
        所以反复绘图不会反复重算。
        """
        # 起始点 / 截断点和公式无关，先无条件取下来存住：
        # 表达式不是能量包络结构时也要生效（用户只是想让统计页少算前/后一段）。
        # V36：metric_win = 勾了「指标也只算这段」（老口径，数据被截）。
        rng = {"trim": 0, "cut": 0, "metric_win": 0}
        cp = getattr(self, "calc_panel", None)
        if cp is not None:
            for key, var in (("trim", "trim_var"), ("cut", "cut_var")):
                try:
                    rng[key] = int(getattr(cp, var).get())
                except (AttributeError, tk.TclError, ValueError):
                    rng[key] = 0
            try:
                rng["metric_win"] = int(bool(cp.metric_win_var.get()))
            except (AttributeError, tk.TclError, ValueError):
                rng["metric_win"] = 0
        rng_changed = rng != getattr(self, "_calc_range", None)
        self._calc_range = rng

        got = self._parse_calc_expr()
        if got is None:
            # 公式认不出来，但范围变了统计页也得按新范围重算一次
            if rng_changed and getattr(self, "stat_tail_var", None) \
                    and self.log is not None:
                try:
                    self._stat_go(force=True)
                except Exception:           # noqa: BLE001
                    pass
            if not silent:
                messagebox.showinfo(
                    "提示",
                    "计算页当前表达式里没找到能量包络结构：\n\n"
                    "    movmean(square(diff(notch(AY, 250, 6))), 2)\n"
                    "    movmean(square(diff(cancel(AY, 250))), 2)\n"
                    "    movmean(square(diff(baseline(AY, 32))), 2)\n\n"
                    "统计页还在用上一次的公式口径（起始点 / 截断点仍然生效）。\n"
                    "可以在计算页点「能量包络」或「对消」快速运算按钮生成。",
                    parent=self)
            return False

        old = getattr(self, "_calc_prm", None)
        got.update(rng)                     # 起始点 / 截断点进统计口径
        # 先记下参数：统计页是惰性建的，还没建出来时也要把口径存住，
        # 等它建出来（_stat_on_show）直接就用这份，不会退回默认值
        self._calc_prm = got
        if not getattr(self, "stat_tail_var", None):
            return True                     # 统计页还没建出来，先存着

        # 通道：只有用户没在统计页自己选过轴（_stat_ch_user=False）才跟计算页走。
        # 一旦用户选过，统计页的轴就由他作主 —— 计算页换了轴也不许抢回去。
        # 跟随时只换一列数字，不用重算（所有轴早就一起算好了）。
        follow_ch = not getattr(self, "_stat_ch_user", False)
        if follow_ch and got["ch"] in (self._stat_chans or []) \
                and self.stat_ch_var.get() != got["ch"]:
            try:
                self.stat_ch_var.set(got["ch"])
            except tk.TclError:
                pass

        # 口径只看处理链 / 平滑点。**换轴不算改口径** ——
        # 指标对所有轴都算过一遍了，没必要为了换轴重跑几分钟。
        # 处理链要逐级比：两级陷波里改外层（第二个）也必须触发重算；
        # notch / cancel 混着写时连「谁先谁后」都算进指纹（顺序影响结果）。
        def _sig(p):
            if not p:
                return None
            chain = p.get("chain")
            if chain:
                ops = tuple((str(k), round(float(f), 6),
                             None if q is None else round(float(q), 6))
                            for k, f, q in chain)
            else:
                pairs = p.get("notches") or [(p.get("f0"), p.get("q"))]
                ops = tuple(("notch", round(float(a), 6), round(float(b), 6))
                            for a, b in pairs)
            return (ops, int(p.get("smooth") or 0), int(p.get("trim") or 0),
                    int(p.get("cut") or 0))

        if old and _sig(old) == _sig(got):
            if follow_ch and self._stat_rows and not self._stat_busy:
                self._stat_render_later(40)   # 轴跟着变了，重画一次即可
            return True                     # 参数没变：不重算、不打扰

        if not silent:
            try:
                self.nb.select(self.page_stat)
            except tk.TclError:
                pass
        # 参数变了就立刻按新口径重算（后台线程，不卡界面）。
        # 统计页不可见时也算好，切过去直接看结果，不用等。
        try:
            self._stat_go(force=True)
        except Exception:                   # noqa: BLE001
            pass
        return True

    def _bind_keys(self):
        # ←→↑↓ 逐条翻，跨测点连续走（和滚轮一致）
        self.bind("<Left>", lambda e: self.prev_block())
        self.bind("<Right>", lambda e: self.next_block())
        self.bind("<Up>", lambda e: self.prev_block())
        self.bind("<Down>", lambda e: self.next_block())
        self.bind("<Prior>", lambda e: self.prev_point())   # PageUp：跳测点
        self.bind("<Next>", lambda e: self.next_point())    # PageDown：跳测点
        self.bind("<Home>", lambda e: self.first_block())
        self.bind("<End>", lambda e: self.last_block())
        self.bind("<Control-o>", lambda e: self._pick_dir_list())
        self.bind("<Escape>", lambda e: self._cancel_folder())

        # 滚轮翻条：绑在窗口上，五个标签页通用（子控件的事件会冒泡上来）
        self.bind("<MouseWheel>", self._on_wheel, add="+")
        self.bind("<Button-4>", self._on_wheel_linux, add="+")
        self.bind("<Button-5>", self._on_wheel_linux, add="+")

    # ---------------- 打开文件 ----------------

    def open_file(self):
        # 允许一次多选：选了几个就当成一批合并计算（同一坐标的数据首尾相接）
        paths = filedialog.askopenfilenames(
            title="选择网格日志文件（可 Ctrl/Shift 多选）",
            initialfile="pres_wave.log",
            filetypes=[("日志文件", "*.log"), ("文本文件", "*.txt"),
                       ("所有文件", "*.*")],
        )
        if not paths:
            return
        paths = [p for p in paths if p]
        if len(paths) == 1:
            self.open_path(paths[0])
        else:
            self.open_files_together(paths)

    def _set_cursor(self, value):
        """安全设置鼠标指针（窗口可能已被销毁）。"""
        try:
            self.configure(cursor=value)
        except tk.TclError:
            pass

    def _set_file_label(self, text):
        try:
            self.file_var.set(text)
        except tk.TclError:
            pass

    def open_path(self, path):
        try:
            self.configure(cursor="watch")
            self.file_var.set("解析中…")
            self.update_idletasks()
        except tk.TclError:
            return
        try:
            log = load_log(path)
        except Exception as e:      # noqa: BLE001
            messagebox.showerror("错误", f"解析文件失败：\n{e}", parent=self)
            self._set_file_label("未打开文件")
            return
        finally:
            self._set_cursor("")

        name = path.replace("\\", "/").split("/")[-1]

        # 时间查日志没有波形，不进 _attach_log 那套流程，
        # 直接交给「时间」页（其它页保持原来打开的文件不变）。
        if getattr(log, "fmt", "") == "time":
            self._set_file_label(name + "　（时间查）")
            try:
                self.nb.select(self.page_time)
            except tk.TclError:
                pass
            self._ensure_time()
            self.time_panel.load_log(log)
            return

        if not log.blocks:
            messagebox.showerror(
                "错误",
                "该文件没有解析到任何数据块。\n"
                "支持：probe 块（新采集固件）、#PT 块（PRTOUCH_GRID_LOG）、"
                "以及 === POINT #N === 采集记录格式。",
                parent=self)
            self._set_file_label("未打开文件")
            return

        kind_map = {"probe": "probe", "grid": "网格", "point": "采集记录"}
        self._attach_log(log, name, kind_map.get(getattr(log, "fmt", "grid"),
                                                 "网格"))

    def _attach_log(self, log, name, kind):
        """把一个日志（单文件或文件夹索引）接到界面上，五个标签页共用。"""
        # 上一次打开的是时间查日志时，页签停在「时间」上；
        # 再打开波形日志就回到波形页，不然会看着一张空图。
        try:
            if str(self.nb.select()) == str(self.page_time):
                self.nb.select(self.page_wave)
        except tk.TclError:
            pass
        if self.log is not None:
            self.log.close()
        self.log = log

        # 时间页：probe 日志也有块级时间戳（ref_tick），顺手把时序接过去；
        # 时间页还没建过（没点过那个标签）就等它第一次打开时自己取。
        if self.time_panel is not None:
            self.time_panel.load_viewer_log(log)

        # 网床页：打开新文件时当前就在这个页签上时不会触发 <<NotebookTabChanged>>，
        # 必须主动刷一次，否则还停在上一个文件的网床结果
        if self.mesh_panel is not None:
            try:
                self.mesh_panel.on_show()
            except Exception:              # noqa: BLE001
                pass

        # 筛选页：同理，换文件时它可能正开着
        if self.filter_panel is not None:
            try:
                self.filter_panel.on_show()
            except Exception:              # noqa: BLE001
                pass

        # 偏移页：同理，bst_zoft 跟着文件走
        if self.bst_panel is not None:
            try:
                self.bst_panel.on_show()
            except Exception:              # noqa: BLE001
                pass

        # 新格式 / 老格式都没有硬件 tick，表格里把 tick 列改叫「序号」
        fmt = getattr(log, "fmt", "grid")
        tick_txt = "tick" if fmt == "grid" else "序号"
        try:
            self.tree_strain.heading("tick", text=tick_txt)
            self.tree_imu.heading("tick", text=tick_txt)
        except tk.TclError:
            pass

        # 本文件实际有哪些通道：有多少显示多少（六轴 / 只有 az / 只有应变片…）
        self._avail_imu = list(getattr(log, "imu_channels", IMU_CHANNELS))
        self._has_strain = bool(getattr(log, "has_strain", True))

        # 按实际通道调整界面（没有 IMU 就只留单通道；缺轴就只画有的）
        # 数据表标题跟着通道名走（应变片 / IMU az）
        self._apply_channel_layout()
        try:
            self._strain_title_lbl.configure(text=f"{self._strain_name()}明细")
        except tk.TclError:
            pass

        # 默认正序；「倒序」只作为手动切换的显示开关，不改变数据本身
        self.reverse_var.set(False)

        # 下拉：测点列表（勾选状态随文件清空）
        self._calc_excluded = set()
        # 换了文件以后「测点前 N 个」可能超过新文件的点数：夹到实际点数，
        # 免得标题写着「只算前 25 个」而文件里只有 10 个
        try:
            if getattr(self, "stat_npt_var", None) is not None:
                _tot = len(log.points)
                _v = int(round(float(str(self.stat_npt_var.get()).strip() or 0)))
                if _v > _tot:
                    self.stat_npt_var.set(str(_tot))
        except (TypeError, ValueError, tk.TclError):
            pass
        self._suppress = True
        self.point_menu.set_points(log.points, log.point_total())
        self.point_menu.current(0)
        self._suppress = False

        smax = log.sample_total(log.points[0]["point"]) or 1
        self.sample_spin.configure(from_=1, to=smax)

        # 调平下拉：只有带 run 参数的 probe 文件才有（网格/采集记录是单点重复测试）
        runs = getattr(log, "runs", [])
        if runs:
            self.run_combo.configure(state="readonly",
                                     values=[f"第 {r} 次" for r in runs])
            self.run_var.set(f"第 {runs[0]} 次")
        else:
            self.run_combo.configure(state="disabled", values=[])
            self.run_var.set("—")

        self.cur_point = log.points[0]["point"]
        self.cur_sample = 1
        self.cur_idx = log.find_block(self.cur_point, 1) or 0

        # 统计页：换文件了，旧结果全部作废；通道下拉按新文件重建
        self._stat_token += 1          # 作废还在跑的后台任务
        self._stat_busy = False
        self._stat_rows = []
        self._stat_key = None
        self._stat_fill_channels()

        drop_note = ""
        drop = getattr(log, "dropped", 0)
        if drop:
            drop_note = f"   |   已忽略 {drop} 块"

        if fmt == "merge":
            fail_note = ""
            if getattr(log, "n_failed", 0):
                fail_note = f"   |   {log.n_failed} 个文件没读出来"
            drop_txt = ""
            if drop:
                drop_txt = f"   |   已忽略 {drop} 块"
            info = (f"{name}   |   {log.n_files} 文件 · {log.n_blocks} 块"
                    f"   |   {log.point_total()} 测点 × {smax} 采样"
                    f"{drop_txt}{fail_note}")
        elif runs:
            info = (f"{name}   |   {kind}  |   {log.point_total()} 测点 × "
                    f"{smax} 采样   |   共 {max(runs)} 次调平{drop_note}")
        else:
            info = (f"{name}   |   {kind}  |   {log.point_total()} 测点 × "
                    f"{smax} 采样{drop_note}")
        self.file_var.set(info)
        # 标题显示软件名（不带版本号，按用户要求）；加载文件后补上文件名
        self.title(f"{APP_TITLE} —— {name}")
        self.refresh()

    # ---------------- 导航 ----------------

    def _sample_max(self):
        if self.log is None:
            return 1
        return self.log.sample_total(self.cur_point) or 1

    def _on_point_exclude(self, excluded):
        """测点下拉里勾掉的点：全局生效 —— 统计、时间页都不再算它们。"""
        self._calc_excluded = set(excluded)
        if self._stat_rows or self._stat_busy:
            self._stat_go(force=True)
        # V50.1：以前只有统计页跟着排除，时间页仍旧全画，两边对不上
        tp = getattr(self, "time_panel", None)
        if tp is not None:
            try:
                tp._sel = None
                tp._reload()
            except Exception:                  # noqa: BLE001
                pass

    def _on_point_selected(self, _event=None):
        if self._suppress or self.log is None:
            return
        pos = self.point_menu.current()
        if pos < 0:
            return
        p = self.log.points[pos]
        self.cur_point = p["point"]
        self.sample_spin.configure(from_=1, to=p["count"] or 1)
        self.set_sample(min(self.cur_sample, p["count"] or 1))

    def _on_sample_spin(self):
        if self._suppress or self.log is None:
            return
        try:
            v = int(float(self.sample_var.get()))
        except ValueError:
            self.sample_var.set(str(self.cur_sample))
            return
        self.set_sample(v)

    def set_sample(self, sample):
        if self.log is None:
            return
        sample = max(1, min(self._sample_max(), int(sample)))
        idx = self.log.find_block(self.cur_point, sample)
        if idx is None:
            return
        self.cur_sample = sample
        self.cur_idx = idx
        self.refresh()

    def prev_sample(self):
        self.set_sample(self.cur_sample - 1)

    def next_sample(self):
        self.set_sample(self.cur_sample + 1)

    # ---- 跨测点连续翻（滚轮 / 方向键 / ◀▶ 用） ----

    def prev_block(self):
        self.step_block(-1)

    def next_block(self):
        self.step_block(1)

    def first_block(self):
        self._goto_block(0)

    def last_block(self):
        if self.log is None or not self.log.blocks:
            return
        self._goto_block(self.log.n_blocks - 1)

    def step_block(self, delta):
        """按全局块序号前后移动 delta 条，可以跨测点。

        块在索引里是**按测点分组**的（见 ProbeLog._build_index）：同一个点的
        各次采集连续排在一起，所以往下滚就是「这个点的第 1、2、3…次」，
        滚到该点最后一条才进下一个点，不用先翻完一整轮其它点。
        """
        if self.log is None or not self.log.blocks:
            return
        self._goto_block(self.cur_idx + int(delta))

    def _goto_block(self, idx):
        """跳到全局第 idx 条，并把「测点 / 采样」两个控件同步过去。"""
        if self.log is None or not self.log.blocks:
            return
        idx = max(0, min(self.log.n_blocks - 1, int(idx)))
        blk = self.log.block_meta(idx)
        self.cur_idx = idx
        self.cur_point = blk["point"]
        self.cur_sample = blk["sample"]

        pts = [p["point"] for p in self.log.points]
        if self.cur_point in pts:
            self._suppress = True
            try:
                self.point_menu.current(pts.index(self.cur_point))
                # 各测点的条数可能不一样（有的是 6 条、有的是 3 条）
                self.sample_spin.configure(
                    from_=1, to=self.log.sample_total(self.cur_point) or 1)
            finally:
                self._suppress = False
        self.refresh()

    def prev_point(self):
        if self.log is None:
            return
        pts = [p["point"] for p in self.log.points]
        if self.cur_point not in pts:
            return
        k = pts.index(self.cur_point)
        self._goto_point_pos((k - 1) % len(pts))

    def next_point(self):
        if self.log is None:
            return
        pts = [p["point"] for p in self.log.points]
        if self.cur_point not in pts:
            return
        k = pts.index(self.cur_point)
        self._goto_point_pos((k + 1) % len(pts))

    def _goto_point_pos(self, pos):
        self._suppress = True
        self.point_menu.current(pos)
        self._suppress = False
        p = self.log.points[pos]
        self.cur_point = p["point"]
        self.sample_spin.configure(from_=1, to=p["count"] or 1)
        self.set_sample(1)

    def _on_run_selected(self, _event=None):
        """选择了调平次数：跳到该次调平的第一块。"""
        if self.log is None or not self.log.runs:
            return
        s = self.run_var.get()
        try:
            run = int(s.replace("第", "").replace("次", "").strip())
        except ValueError:
            return
        idx = self.log.first_block_of_run(run)
        if idx is None:
            return
        b = self.log.block_meta(idx)
        self.cur_idx = idx
        self.cur_point = b["point"]
        self.cur_sample = b["sample"]
        pts = [p["point"] for p in self.log.points]
        if self.cur_point in pts:
            self._suppress = True
            self.point_menu.current(pts.index(self.cur_point))
            self.sample_spin.configure(
                from_=1, to=self.log.sample_total(self.cur_point) or 1)
            self._suppress = False
        self.refresh()

    # 这些控件自带滚动条/可滚动内容/输入框，滚轮留给它们自己用
    _WHEEL_OWN = (ttk.Entry, tk.Entry, ttk.Spinbox, tk.Spinbox,
                  ttk.Combobox, ttk.Treeview, tk.Text, tk.Listbox,
                  tk.Scrollbar, ttk.Scrollbar)

    def _on_wheel(self, event):
        """滚轮翻数据条：整个窗口都生效，五个标签页通用。

        波形 / 计算 / 频谱三页的图上滚 = 上一条，下滚 = 下一条，
        跨测点连续走；按住 Ctrl 一次跳 10 条。
        数据表、统计文字、下拉列表、输入框这些自己会滚动的控件不抢。
        """
        if self.log is None:
            return
        if isinstance(event.widget, self._WHEEL_OWN):
            return
        # Ctrl + 滚轮：一次跳 10 条，长文件快速翻
        step = 10 if (event.state & 0x0004) else 1
        if event.delta > 0:
            self.step_block(-step)
        elif event.delta < 0:
            self.step_block(step)
        return "break"

    def _on_wheel_linux(self, event):
        """Linux 下滚轮是 Button-4 / Button-5，没有 delta。"""
        if self.log is None:
            return
        if isinstance(event.widget, self._WHEEL_OWN):
            return
        self.step_block(-1 if event.num == 4 else 1)
        return "break"

    # ---------------- 刷新 ----------------

    def refresh(self, keep_sel=False):
        if self.log is None:
            return
        blk = self.log.block_meta(self.cur_idx)
        strain, imu = self.log.load_block(self.cur_idx)
        self._update_view_hint(len(imu))    # 顺带标一句「本块 IMU 超 650 点」

        # 记下当前块的时间列：框选时要按它把「点号」换算成「时刻」，
        # 这样同一个选区对应到应变片和 IMU（点数不同）上都是同一段时间
        self._cur_imu_t = (np.asarray(imu[:, 1], dtype=float)
                           if len(imu) else None)
        self._cur_strain_t = (np.asarray(strain[:, 1], dtype=float)
                              if len(strain) else None)
        if not keep_sel and self.sel_time is not None:
            # 换了数据块/文件，旧的选区已经没有意义
            self.sel_time = self.sel_idx = None
            self._sel_src_n = 0
            self._sel_update_label()
            self._sel_notify_spec()

        self._suppress = True
        self.sample_var.set(str(self.cur_sample))
        self._suppress = False

        # V34：「纵轴/横轴固定」及其后台扫描已删，换文件不再需要重扫。

        # 全局位置（跨测点连续编号）—— 滚轮 / 方向键翻的就是这个序号
        # 后面再带一句「本测点第几次」，滚轮时一眼看出这个点还剩多少次
        pt_cnt = self.log.sample_total(blk["point"]) or 0
        self.pos_var.set(
            f"第 {self.cur_idx + 1}/{self.log.n_blocks} 条"
            f"　·　测点 {blk['point']} 第 {blk['sample']}/{pt_cnt} 次")

        # 同步调平下拉（只有带 run 的 probe 文件才有）
        if self.log.runs and self.log.fmt == "probe":
            r = blk.get("run") or 0
            if r:
                self._suppress = True
                self.run_var.set(f"第 {r} 次")
                self._suppress = False

        if self.view_mode == "all":
            self._draw_all(strain, imu)
        else:
            self._draw_single(strain, imu)

        # ---- 总标题 ----
        fmt = getattr(self.log, "fmt", "grid")
        if fmt == "probe":
            extra = f"第 {blk['sample']} 次采集"
            run = blk.get("run") or 0
            if run:
                rtot = blk.get("run_total") or 0
                extra += f"    第 {run} 次调平" + (f"/共 {rtot} 次" if rtot else "")
        elif fmt == "point":
            z = blk.get("z")
            ztxt = f"    trigger_z={z:.4f}" if z is not None else ""
            extra = f"第 {blk['sample']} 次采样{ztxt}"
        elif fmt == "merge":
            # 文件夹模式：第 N 次是「这个测点在所有文件里的第 N 块」，
            # 后面缀上这一块来自哪个文件，别让人以为是一个大文件
            z = blk.get("z")
            ztxt = f"  z={z:.4f}" if z is not None else ""
            extra = (f"第 {blk['sample']} 次采样{ztxt}"
                     f"    ← {blk.get('src_name') or '—'}")
        else:
            extra = f"第 {blk['sample']} 次采样    z={blk['z']:.4f}"
        rev = "    倒序" if self.reverse_var.get() else ""
        # 有的老日志（扁平记录、没有 POINT 分组头）没有 X/Y，别让它炸
        if blk.get("x") is None or blk.get("y") is None:
            coord = "(无坐标)"
        else:
            coord = f"(X={blk['x']:.1f}, Y={blk['y']:.1f})"
        self.fig.suptitle(
            f"测点 {blk['point']}/{blk['point_total']}  "
            f"{coord}    {extra}{rev}",
            fontsize=10.5, fontweight="bold")

        self._wave_adjust()
        self._sel_draw()          # 选中时段的底色（数据被 clear 掉过，重新铺）
        self.canvas.draw()

        self._fill_tables(strain, imu)
        self._fill_stats(strain, imu, blk)

        if self.calc_panel is not None:
            self.calc_panel.on_parent_changed()
        if self.knee_panel is not None:
            self.knee_panel.on_parent_changed()
        if self.spec_panel is not None:
            self.spec_panel.on_parent_changed()
        self._stat_on_data_changed()

    # ---------------- 画图 ----------------

    def _draw_all(self, strain, imu):
        """全览：每个有数据的 IMU 通道一张子图 + 底部单通道（应变片）。

        注意：新固件的 IMU 点数（可上千）和应变片点数（64）**不一样**，
        每路必须按自己的长度设 x 范围，不能统一用 strain 的长度。
        """
        n_imu = len(imu)
        x_imu = np.arange(1, n_imu + 1, dtype=float)
        mx, _my = self._manual_lims()   # X 全局；Y 按通道各取各的
        # 横轴左右界：按本块点数，两边各留 5% 画面
        x_lo, x_hi, _ = self._x_range_for("imu", n_imu)

        for ch, ax in self.imu_axes.items():
            ax.clear()
            y = None
            if n_imu:
                col = imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)]
                if np.isfinite(col).any():
                    y = self._series(col)
            if y is not None:
                ax.plot(x_imu, y, color=IMU_COLORS[ch], linewidth=1.3,
                        marker="o" if n_imu <= 200 else None, markersize=2.2)
                ymin, ymax = np.nanmin(y), np.nanmax(y)
                ax.set_title(
                    f"{IMU_TITLES[ch]}    "
                    f"min={ymin:.0f}  max={ymax:.0f}  "
                    f"均值={np.nanmean(y):.1f}",
                    fontsize=9.5, fontweight="bold")
                pad = self._pad_for(ymax - ymin)
                ax.set_ylim(ymin - pad, ymax + pad)
                ax.set_xlim(x_lo, x_hi)
                my = self._manual_ylim(ch)
                self._apply_manual(ax, mx, my)
                self._note_out_of_range(ax, ymin, ymax, my)
            else:
                ax.set_title(f"{IMU_TITLES[ch]}  (本块无数据)", fontsize=9.5)
                ax.set_xticks([])
                ax.set_yticks([])
            ax.grid(True, alpha=0.3)
            ax.tick_params(labelsize=self._tick_fs)
            # 不画 x 轴标题：多行挤在一起时它会和下面一行的标题撞在一起，
            # 刻度值本身已经说明横轴是点序号。

        ax = self.ax_strain
        if ax is None:
            return
        ax.clear()
        n = len(strain)
        if n:
            raw = self._series(strain[:, 2])
            ax.plot(np.arange(1, n + 1, dtype=float), raw,
                    color=STRAIN_COLOR, linewidth=1.4,
                    marker="o", markersize=2.4)
            ax.set_title(
                f"{self._strain_name()}    min={raw.min():.0f}  "
                f"max={raw.max():.0f}  "
                f"均值={raw.mean():.1f}  峰峰值={raw.max() - raw.min():.0f}",
                fontsize=10, fontweight="bold")
            pad = self._pad_for(raw.max() - raw.min())
            ax.set_ylim(raw.min() - pad, raw.max() + pad)
            x0, x1, base = self._x_range_for("strain", n)
            ax.set_xlim(x0, x1)
            my = self._manual_ylim("strain")
            self._apply_manual(ax, mx, my)
            self._note_out_of_range(ax, float(raw.min()), float(raw.max()), my)
            if mx:
                ax.set_xlabel(f"点序号 ({mx[0]:g}~{mx[1]:g})", fontsize=8.5)
            else:
                ax.set_xlabel(self._xlabel_text(n, base), fontsize=8.5)
        else:
            ax.set_title(f"{self._strain_name()}  (无数据)", fontsize=10)
        ax.grid(True, alpha=0.3)
        ax.set_ylabel("raw", fontsize=8.5)
        ax.tick_params(labelsize=self._tick_fs)

    def _draw_single(self, strain, imu):
        """单通道大图：只看应变片或某一轴。"""
        ax = self.ax_single
        ax.clear()

        ch = self.view_mode
        if ch == "strain":
            y0 = strain[:, 2] if len(strain) else np.empty(0)
            title = self._strain_name()
            color = STRAIN_COLOR
            ylab = "raw"
        else:
            k = IMU_CHANNELS.index(ch)
            y0 = imu[:, IMU_COL0 + k] if len(imu) else np.empty(0)
            title = IMU_TITLES[ch]
            color = IMU_COLORS[ch]
            ylab = "原始值"
            # 有些块只采到部分通道，缺的那路是全 NaN，当作"无数据"
            if len(y0) and not np.isfinite(y0).any():
                y0 = np.empty(0)

        if not len(y0):
            ax.text(0.5, 0.5, f"{title}：本块没有采集到数据",
                    ha="center", va="center", fontsize=12, color="#999999",
                    transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            ax.set_title(f"{title}  (无数据)", fontsize=11)
            return

        y = self._series(y0)
        n = len(y)
        ax.plot(np.arange(1, n + 1, dtype=float), y, color=color,
                linewidth=1.2, marker="o" if n <= 200 else None,
                markersize=2.4)
        ax.set_title(
            f"{title}    min={y.min():.0f}  max={y.max():.0f}  "
            f"均值={y.mean():.1f}  峰峰值={y.max() - y.min():.0f}  "
            f"（{n} 点）",
            fontsize=11, fontweight="bold")
        pad = self._pad_for(y.max() - y.min())
        ax.set_ylim(y.min() - pad, y.max() + pad)
        kind = "strain" if ch == "strain" else "imu"
        x0, x1, base = self._x_range_for(kind, n)
        ax.set_xlim(x0, x1)
        mx, my = self._manual_lims()
        my = self._manual_ylim(ch)
        self._apply_manual(ax, mx, my)
        self._note_out_of_range(ax, float(y.min()), float(y.max()), my)
        if mx:
            ax.set_xlabel(f"点序号 ({mx[0]:g}~{mx[1]:g})", fontsize=9)
        else:
            ax.set_xlabel(self._xlabel_text(n, base), fontsize=9)
        ax.set_ylabel(ylab, fontsize=9)
        ax.grid(True, alpha=0.3)
        ax.tick_params(labelsize=8)

    def _fill_tables(self, strain, imu):
        """填底部两张明细表；勾选「倒序」时行序也跟着翻转。"""
        rev = self.reverse_var.get()

        for row in self.tree_imu.get_children():
            self.tree_imu.delete(row)
        order_imu = range(len(imu) - 1, -1, -1) if rev else range(len(imu))
        for i in order_imu:
            vals = [i + 1, f"{imu[i, 0]:.0f}", f"{imu[i, 1]:.6f}"]
            vals += [f"{imu[i, IMU_COL0 + k]:.0f}" for k in range(6)]
            self.tree_imu.insert("", "end", values=vals)

        for row in self.tree_strain.get_children():
            self.tree_strain.delete(row)
        order_st = (range(len(strain) - 1, -1, -1) if rev
                    else range(len(strain)))
        for i in order_st:
            self.tree_strain.insert("", "end", values=(
                i + 1, f"{strain[i, 0]:.0f}", f"{strain[i, 1]:.6f}",
                f"{strain[i, 2]:.0f}"))

    def _coord_text(self, blk, with_z=False):
        """把块的 X/Y 格式化成文本。

        老日志（扁平记录、没有 `=== POINT #N X= Y= ===` 分组头）没有坐标，
        这时给「无坐标」而不是让 `f"{None:.3f}"` 抛 TypeError。
        """
        if blk.get("x") is None or blk.get("y") is None:
            return "   无坐标"
        s = f"   X={blk['x']:.3f}  Y={blk['y']:.3f}"
        if with_z and blk.get("z") is not None:
            s += f"  z={blk['z']:.4f}"
        return s

    def _fill_stats(self, strain, imu, blk):
        fmt = getattr(self.log, "fmt", "grid")
        if fmt == "probe":
            head = [
                f"文件      : {self.log.path}",
                f"格式      : 新采集固件 probe（应变片 + IMU 六轴）",
                f"测点      : {blk['point']}/{blk['point_total']}"
                f"{self._coord_text(blk)}",
                f"采集序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次",
                "（新格式无硬件 tick，表格「序号」列为采样点序）",
            ]
            run = blk.get("run") or 0
            if run:
                rtot = blk.get("run_total") or 0
                head.insert(-1, f"调平      : 第 {run} 次" +
                            (f" / 共 {rtot} 次" if rtot else ""))
        elif fmt == "point":
            head = [
                f"文件      : {self.log.path}",
                f"格式      : 采集记录（POINT 分组 + PRES_DATA_CH0_SRC，"
                f"只有 {self._strain_name()}）",
                f"测点      : {blk['point']}/{blk['point_total']}"
                f"{self._coord_text(blk)}",
                f"采样序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次",
                "（此格式没有 IMU 六轴，也没有硬件 tick）",
            ]
            kv = blk.get("kv") or {}
            rows = [f"{label}\t{kv[key]}\t{desc}"
                    for key, label, desc in POINT_PARAMS if key in kv]
            if rows:
                head += ["", "── 触发参数（文件记录头）──",
                         "参数\t数值\t说明"] + rows
        elif fmt == "merge":
            head = [
                f"来源文件  : {blk.get('src_name') or '—'}",
                f"文件夹    : {self.log.folder}",
                f"测点      : {blk['point']}/{blk['point_total']}"
                f"{self._coord_text(blk)}",
                f"采样序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次"
                "（所有文件在这个测点上的合计）",
                f"整批      : {self.log.n_files} 个文件 / "
                f"{self.log.n_blocks} 块（不合并文件，只按测点归并索引）",
            ]
        else:
            head = [
                f"文件      : {self.log.path}",
                f"测点      : {blk['point']}/{blk['point_total']}"
                f"{self._coord_text(blk, with_z=True)}",
                f"采样序号  : 第 {blk['sample']} 次 / 共 "
                f"{self.log.sample_total(blk['point'])} 次",
            ]

        lines = head + [""]
        if self._avail_imu:
            # 用 \t 分列（Text 里配了像素制表位），中文宽度不影响列起点
            lines += [f"── IMU（{len(imu)} 点）──",
                      "通道\t最小\t最大\t均值\t峰峰值"]
            if len(imu):
                for ch in self._avail_imu:
                    y = imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)]
                    if not np.isfinite(y).any():
                        lines.append(f"{ch}\t（本块无数据）")
                        continue
                    ymin, ymax = np.nanmin(y), np.nanmax(y)
                    lines.append(f"{ch}\t{ymin:.0f}\t{ymax:.0f}"
                                 f"\t{np.nanmean(y):.1f}\t{ymax - ymin:.0f}")
            else:
                lines.append("（本块没有采集到 IMU 数据）")
            lines.append("")

        lines += ["", f"── {self._strain_name()}（{len(strain)} 点）──"]
        if len(strain):
            raw = strain[:, 2]
            lines += [
                f"最小     : {raw.min():.0f}",
                f"最大     : {raw.max():.0f}",
                f"均值     : {raw.mean():.2f}",
                f"标准差   : {raw.std():.2f}",
                f"峰峰值   : {raw.max() - raw.min():.0f}",
            ]
        self.stat_text.configure(state="normal")
        self.stat_text.delete("1.0", tk.END)
        self.stat_text.insert(tk.END, "\n".join(lines))
        self.stat_text.configure(state="disabled")

    # ---------------- 导出 ----------------

    def _export_channels(self):
        """本文件实际有的通道：(键, 显示名)。"""
        items = [(c, IMU_TITLES.get(c, c)) for c in (self._avail_imu or [])]
        if self._has_strain:
            items.append(("raw", self._strain_name()))
        return items

    def export_current(self):
        """选一个坐标点和若干通道，导出该点每一次采集的全部时域。"""
        if self.log is None or not self.log.points:
            messagebox.showinfo("提示", "请先打开文件", parent=self)
            return
        chans = self._export_channels()
        if not chans:
            messagebox.showinfo("提示", "这个文件没有可导出的通道", parent=self)
            return
        win = tk.Toplevel(self)
        win.title("导出时域 CSV")
        win.transient(self)
        fit_geometry(win, 480, 460, min_w=380, min_h=320)
        tk.Label(win, text="导出选中测点的每一次采集，按时间接在一起。",
                 font=("Microsoft YaHei", 9)).pack(anchor="w", padx=12, pady=(10, 4))

        row = tk.Frame(win)
        row.pack(fill=tk.X, padx=12)
        tk.Label(row, text="坐标点：", font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        labels = []
        ids = []
        for p in self.log.points:
            xs = f"{p['x']:g}" if p.get("x") is not None else "—"
            ys = f"{p['y']:g}" if p.get("y") is not None else "—"
            labels.append(f"#{p['point']}    X={xs}    Y={ys}")
            ids.append(p["point"])
        pt_var = tk.StringVar()
        combo = ttk.Combobox(row, textvariable=pt_var, values=labels,
                             state="readonly", width=28)
        combo.pack(side=tk.LEFT, padx=6)
        try:
            combo.current(ids.index(self.cur_point))
        except ValueError:
            combo.current(0)

        tk.Label(win, text="通道：", font=("Microsoft YaHei", 9)).pack(
            anchor="w", padx=12, pady=(10, 2))
        box = tk.Frame(win)
        box.pack(fill=tk.X, padx=20)
        cvars = []
        for key, title in chans:
            v = tk.BooleanVar(value=True)
            cvars.append((key, v))
            tk.Checkbutton(box, text=f"{key}    {title}", variable=v,
                           font=("Microsoft YaHei", 9), anchor="w").pack(anchor="w")

        def go():
            try:
                point = ids[labels.index(pt_var.get())]
            except ValueError:
                messagebox.showinfo("提示", "请选择坐标点", parent=win)
                return
            picked = [k for k, v in cvars if v.get()]
            if not picked:
                messagebox.showinfo("提示", "至少选一个通道", parent=win)
                return
            meta = next(p for p in self.log.points if p["point"] == point)
            xs = f"{meta['x']:g}" if meta.get("x") is not None else "na"
            ys = f"{meta['y']:g}" if meta.get("y") is not None else "na"
            path = filedialog.asksaveasfilename(
                parent=win, title="保存时域 CSV",
                defaultextension=".csv",
                initialfile=f"p{point}_X{xs}_Y{ys}.csv",
                filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
            if not path:
                return
            try:
                n = self._write_point_csv(path, point, picked)
            except OSError as e:
                messagebox.showerror("错误", f"导出失败：\n{e}", parent=win)
                return
            win.destroy()
            messagebox.showinfo("完成", f"已导出 {n} 次采集：\n{path}", parent=self)

        ttk.Button(win, text="导出", width=10, command=go).pack(pady=12)

    @staticmethod
    def _csv_num(v):
        try:
            f = float(v)
        except (TypeError, ValueError):
            return ""
        if not np.isfinite(f):
            return ""
        return f"{f:.6g}"

    def _write_point_csv(self, path, point, picked):
        """该测点的全部采样写成一个 CSV。IMU 与单通道长度不同时分成两段。"""
        imu_ch = [c for c in picked if c in IMU_CHANNELS]
        want_raw = "raw" in picked
        raw_name = self._strain_name()
        idxs = [i for i in range(self.log.n_blocks)
                if self.log.block_meta(i).get("point") == point]
        loaded = []
        differ = False
        prev = self.file_var.get()
        try:
            for n_i, i in enumerate(idxs):
                self.file_var.set(f"导出 CSV  {n_i + 1}/{len(idxs)}")
                self.update_idletasks()
                blk = self.log.block_meta(i)
                strain, imu = self.log.load_block(i)
                strain = (np.asarray(strain) if strain is not None
                          else np.empty((0, 3)))
                imu = np.asarray(imu) if imu is not None else np.empty((0, 8))
                loaded.append((blk, strain, imu))
                if imu_ch and want_raw and len(imu) != len(strain):
                    differ = True
        finally:
            try:
                self.file_var.set(prev)
            except tk.TclError:
                pass

        def imu_vals(imu, k):
            return [self._csv_num(imu[k, IMU_COL0 + IMU_CHANNELS.index(c)])
                    for c in imu_ch]

        wrote = 0
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            if not differ:
                header = ["第几次", "t_s"] + list(imu_ch)
                if want_raw:
                    header.append(raw_name)
                w.writerow(header)
                for blk, strain, imu in loaded:
                    sample = blk.get("sample")
                    n = len(imu) if imu_ch else len(strain)
                    if n == 0:
                        continue
                    wrote += 1
                    for k in range(n):
                        if imu_ch:
                            t = float(imu[k, 1])
                            row = [sample, f"{t:.6f}"] + imu_vals(imu, k)
                        else:
                            t = float(strain[k, 1])
                            row = [sample, f"{t:.6f}"]
                        if want_raw:
                            row.append(self._csv_num(strain[k, 2])
                                       if k < len(strain) else "")
                        w.writerow(row)
            else:
                if imu_ch:
                    w.writerow(["第几次", "t_s"] + list(imu_ch))
                    for blk, strain, imu in loaded:
                        if not len(imu):
                            continue
                        wrote += 1
                        sample = blk.get("sample")
                        for k in range(len(imu)):
                            t = float(imu[k, 1])
                            w.writerow([sample, f"{t:.6f}"] + imu_vals(imu, k))
                    w.writerow([])
                if want_raw:
                    w.writerow(["第几次", "t_s", raw_name])
                    for blk, strain, imu in loaded:
                        if not len(strain):
                            continue
                        if not imu_ch:
                            wrote += 1
                        sample = blk.get("sample")
                        for k in range(len(strain)):
                            t = float(strain[k, 1])
                            w.writerow([sample, f"{t:.6f}",
                                        self._csv_num(strain[k, 2])])
        return wrote


    # ---------------- 计算窗口 ----------------

    def open_calc(self):
        """切到「计算」标签页（旧接口保留）。"""
        try:
            self.nb.select(self.page_calc)
        except tk.TclError:
            pass

    # ---------------- 供计算面板取数 ----------------

    def current_arrays(self):
        """返回 (env, title)。env 内含 ax..gz / t / idx 等 numpy 数组。"""
        if self.log is None:
            return None, "无数据"
        strain, imu = self.log.load_block(self.cur_idx)
        blk = self.log.block_meta(self.cur_idx)
        env = {}
        if len(imu):
            env = {ch: imu[:, IMU_COL0 + k].copy()
                   for k, ch in enumerate(IMU_CHANNELS)}
            env["t"] = imu[:, 1].copy()
            env["idx"] = np.arange(1, len(imu) + 1, dtype=float)
            title = (f"测点 {blk['point']}/{blk['point_total']} "
                     f"第 {blk['sample']} 次采样（{len(imu)} 点 IMU）")
        elif len(strain):
            # 老格式没有 IMU 六轴，单通道那一路其实就是 IMU az
            env = {self.single_var_name(): strain[:, 2].copy()}
            env["t"] = strain[:, 1].copy()
            env["idx"] = strain[:, 0].copy()
            title = (f"测点 {blk['point']}/{blk['point_total']} "
                     f"第 {blk['sample']} 次采样"
                     f"（{len(strain)} 点{self._strain_name()}）")
        else:
            return None, "无数据"
        return env, title

    def current_strain(self):
        if self.log is None:
            return None
        strain, _ = self.log.load_block(self.cur_idx)
        return strain

    def current_block_meta(self):
        if self.log is None:
            return None
        return self.log.block_meta(self.cur_idx)

    # ---------------- 打开文件夹（多个文件一起算） ----------------

    def open_folder(self):
        """选一个文件夹：里面所有日志**一起算**，但不合并成一个文件。"""
        init = None
        if self.log is not None and getattr(self.log, "path", ""):
            p = self.log.path
            init = p if os.path.isdir(p) else os.path.dirname(p)
        try:
            folder = filedialog.askdirectory(
                title="选择日志文件夹（含子目录也行）",
                initialdir=init, mustexist=True)
        except tk.TclError:
            folder = filedialog.askdirectory(title="选择日志文件夹")
        if folder:
            self.open_folder_path(folder)

    def open_folder_path(self, folder):
        """扫文件夹 → 后台建块索引 → 直接在主窗口里打开（不弹任何新窗口）。

        索引期间工具栏的文件名标签就是进度条；想中断按 Esc。
        """
        if not folder or not os.path.isdir(folder):
            return None
        if getattr(self, "_folder_busy", False):
            return None
        try:
            items = scan_log_folder(folder)
        except OSError as e:
            messagebox.showerror("错误", f"扫描文件夹失败：\n{e}", parent=self)
            return None
        if not items:
            messagebox.showinfo(
                "提示",
                "这个文件夹里没有找到 .log 文件（支持 .log / .txt，含子目录）。",
                parent=self)
            return None

        paths = [d["path"] for d in items]
        self._folder_total = len(paths)
        self._folder_word = "读取文件夹"
        self._folder_kind = "文件夹"
        self._folder_prev_label = self.file_var.get()
        self._folder_busy = True
        self._folder_alive = True
        self._folder_q = queue.Queue()
        self._set_cursor("watch")
        self._set_file_label(f"读取文件夹… 0/{len(paths)}")
        threading.Thread(target=self._folder_worker,
                         args=(folder, paths), daemon=True,
                         name="folder-index").start()
        self.after(80, self._folder_poll)
        return None

    def open_files_together(self, paths):
        """把选中的几个文件当成一批打开（和「打开文件夹」同一套逻辑）。

        目录栏里 Ctrl 多选文件走这里：不合并成一个新文件、不落盘，
        只是把这几份日志的块按 (X, Y) 归并成一张索引 —— 同一个坐标的
        块算同一个测点的不同次采集，统计页一次出整批的结论。
        """
        paths = [p for p in (paths or []) if p and os.path.isfile(p)]
        if not paths:
            return None
        if len(paths) == 1:
            return self.open_path(paths[0])
        if getattr(self, "_folder_busy", False):
            return None
        try:
            folder = os.path.commonpath(
                [os.path.dirname(os.path.abspath(p)) for p in paths])
        except ValueError:                  # 跨盘符：退到第一个文件所在目录
            folder = os.path.dirname(os.path.abspath(paths[0]))
        self._folder_total = len(paths)
        self._folder_word = f"读取 {len(paths)} 个文件"
        self._folder_kind = "多选"
        self._folder_prev_label = self.file_var.get()
        self._folder_busy = True
        self._folder_alive = True
        self._folder_q = queue.Queue()
        self._set_cursor("watch")
        self._set_file_label(f"{self._folder_word}… 0/{len(paths)}")
        threading.Thread(target=self._folder_worker,
                         args=(folder, paths), daemon=True,
                         name="folder-index").start()
        self.after(80, self._folder_poll)
        return None

    def _folder_worker(self, folder, paths):
        """后台线程：只建索引，不碰任何 Tk 控件。"""
        q = self._folder_q
        log = FolderLog(folder, paths)
        try:
            ok = log.build(
                progress=lambda i, n: q.put(("p", i, n)),
                should_stop=lambda: not self._folder_alive)
        except Exception as e:                  # noqa: BLE001
            q.put(("err", f"{type(e).__name__}: {e}"))
            return
        q.put(("done", log if ok else None))

    def _folder_poll(self):
        """主线程收进度 / 收结果。"""
        try:
            while True:
                msg = self._folder_q.get_nowait()
                kind = msg[0]
                if kind == "p":
                    _, i, name = msg
                    tot = max(int(getattr(self, "_folder_total", 1)), 1)
                    word = getattr(self, "_folder_word", "读取文件夹")
                    self._set_file_label(
                        f"{word}… {i}/{tot}（{i * 100 // tot}%）  {name}")
                    continue
                self._folder_busy = False
                self._set_cursor("")
                if kind == "err":
                    messagebox.showerror("错误",
                                         f"读取文件夹失败：\n{msg[1]}",
                                         parent=self)
                    self._set_file_label(getattr(
                        self, "_folder_prev_label", "未打开文件"))
                    return
                log = msg[1]
                if log is None:                 # 按 Esc 取消了
                    # 恢复到读之前那行信息（别留一句过期的进度）
                    self._set_file_label(getattr(
                        self, "_folder_prev_label", "未打开文件"))
                    return
                if not log.blocks:
                    messagebox.showerror(
                        "错误",
                        "这些文件里没有解析到任何数据块。\n"
                        "支持：probe 块（新采集固件）、#PT 块（PRTOUCH_GRID_LOG）、"
                        "以及 === POINT #N === 采集记录格式。",
                        parent=self)
                    self._set_file_label("未打开文件")
                    return
                name = os.path.basename(log.folder.rstrip("\\/")) or log.folder
                kind = getattr(self, "_folder_kind", "文件夹")
                if kind == "多选":
                    # 合并模式下面本来就会写「N 文件 · M 块」，
                    # 这里只标一句「多选」，别把文件数写两遍
                    name = f"{name}（多选）"
                self._attach_log(log, name, kind)
                return
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            if self._folder_busy:
                self.after(80, self._folder_poll)
        except tk.TclError:
            pass

    def _cancel_folder(self):
        """读取文件夹途中按 Esc：让后台线程在下一个文件处收手。"""
        if getattr(self, "_folder_busy", False):
            self._folder_alive = False
            self._set_file_label("正在取消…")


# ============================================================
# 2.8 文件夹模式（多个文件一起算，但不合并成一个文件）
# ============================================================
# 实际用法：桌面上一个 data 文件夹，里面按工况分了十几层子目录
# （1#1 / 1#2 / 静止冷调 / 振动热调 …），每个子目录几十上百个
# BED_MESH_CALIBRATE_*_presbuf.log，采的是同一块网格（5×5 或 9×9，含小数坐标），
# 只是分文件存的。一个个打开看 SNR 显然不现实。
#
# 这里做的**不是**把文件拼成一个新日志：数据仍然留在各自的 .log 里，
# 内存里只有一张索引表。只是把「同一个测点」的块排到一起，
# 于是统计页一次就能算出整批的 SNR / 成功率（所有文件的同一测点合在一起），
# 波形页 / 数据表 / 计算 / 频谱 照旧按「当前这一块」显示，
# 标题上会写清楚这一块来自哪个文件。

BATCH_EXTS = (".log", ".txt")


def _human_size(n):
    """字节数 → 人类可读（B / KB / MB / GB）。"""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(n):
        return "—"
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def scan_log_folder(root, exts=BATCH_EXTS):
    """递归扫描文件夹里的日志，返回 [{path, name, group, rel, size}]。

    `group`（工况名）= 相对 root 的父目录路径；直接放在 root 下的文件
    归到「(根目录)」。子目录里还有子目录时用 `a/b` 这种相对路径当工况名，
    不会把不同层的同名目录混到一起。
    """
    root = os.path.abspath(root)
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            if not fn.lower().endswith(exts):
                continue
            full = os.path.join(dirpath, fn)
            try:
                size = os.path.getsize(full)
            except OSError:
                size = 0
            rel = os.path.relpath(full, root)
            parent = os.path.dirname(rel)
            group = parent.replace("\\", "/") if parent else "(根目录)"
            out.append(dict(path=full, name=fn, group=group,
                            rel=rel, size=size))
    out.sort(key=lambda x: (x["group"], x["name"]))
    return out


class FolderLog:
    """一个文件夹里的所有日志 → 一张统一的块索引（**不合并文件、不落盘**）。

    对外接口与 `GridLog` / `ProbeLog` / `PointLog` 完全一致，所以波形页、
    数据表、统计页、计算页、频谱页都不用改就能用。差别只有两点：

      1. **测点按 (X, Y) 归并**：不同文件里坐标相同的就是同一个测点，
         于是「所有相同的点」自然排在一起，统计页的热点图 / 成功率
         就是整批的结论，而不是一个文件的结论；
      2. **每块都记着来源**：`block_meta(i)["src_name"]` 是它来自哪个
         .log，界面照常显示，不会变成一个说不清出处的合并体。

    数据本身仍然在各文件里：`load_block()` 按 (path, offset, end) 直接
    seek 读那一块，不会把整份文件读进内存，也不生成任何中间文件。
    """

    fmt = "merge"
    strain_name = "应变片"
    src_label = "文件夹"

    def __init__(self, folder, paths):
        self.folder = os.path.abspath(folder)
        self.path = self.folder           # 导出报告等地方按 path 取名字
        self.paths = list(paths)
        self.blocks = []
        self._by_ps = {}
        self._points = []
        self._cache_idx = None
        self._cache_data = None
        self._cache_lock = threading.Lock()
        self.imu_channels = []
        self.has_strain = False
        self.strain_name = "应变片"
        self.runs = []
        self._run_first = {}
        self.dropped = 0
        self.n_files = 0                  # 成功索引的文件数
        self.n_failed = 0
        self.failed = []                  # [(path, 原因)]
        self.formats = {}                 # {'probe': 104, ...}
        self.total_bytes = 0

    # ---------------- 建索引 ----------------

    def build(self, progress=None, should_stop=None):
        """逐个文件建索引，返回是否正常结束（被取消时返回 False）。

        只读文件头 + 扫块标记，不解析波形；`load_block` 才是真正读数据。
        """
        raw = []
        chans = []
        fmts = {}
        strain_names = set()

        for fi, p in enumerate(self.paths):
            if should_stop is not None and should_stop():
                return False
            if progress is not None:
                progress(fi, os.path.basename(p))
            try:
                log = load_log(p)
            except Exception as e:                      # noqa: BLE001
                self.n_failed += 1
                self.failed.append((p, f"{type(e).__name__}: {e}"))
                continue
            try:
                n = log.n_blocks
                if not n:
                    self.n_failed += 1
                    self.failed.append((p, "没有数据块"))
                    continue
                fmt = getattr(log, "fmt", "grid")
                fmts[fmt] = fmts.get(fmt, 0) + 1
                for c in (getattr(log, "imu_channels", None) or []):
                    if c not in chans:
                        chans.append(c)
                if getattr(log, "has_strain", False):
                    self.has_strain = True
                    strain_names.add(str(getattr(log, "strain_name", "应变片")))
                self.dropped += int(getattr(log, "dropped", 0) or 0)
                try:
                    size = os.path.getsize(p)
                except OSError:
                    size = 0
                self.total_bytes += size

                blks = log.blocks
                name = os.path.basename(p)
                for i in range(n):
                    b = blks[i]          # 直接用原始块表，跳过 block_meta 的懒解析
                    off = int(b.get("offset") or 0)
                    end = b.get("end")
                    if end is None:
                        end = (int(blks[i + 1].get("offset") or 0)
                               if i + 1 < n else size)
                    raw.append(dict(
                        point=b.get("point"), x=b.get("x"), y=b.get("y"),
                        z=b.get("z"), sample=b.get("sample"),
                        path=p, offset=off, end=int(end), fmt=fmt,
                        src=fi, src_name=name))
                self.n_files += 1
            finally:
                try:
                    log.close()
                except Exception:                       # noqa: BLE001
                    pass

        if progress is not None:
            progress(len(self.paths), "汇总测点…")
        if not raw:
            return True

        # ---- 按 (X, Y) 归并测点：不同文件里坐标相同 = 同一个测点 ----
        pt_no = {}
        order = []          # [(key, x, y)]
        for b in raw:
            x, y = b.get("x"), b.get("y")
            if x is None or y is None:
                # 没有坐标的老日志：只能按「文件 + 原测点号」分开，避免误并
                key = ("noxy", b["src"], b.get("point"))
            else:
                key = (round(float(x), 1), round(float(y), 1))
            no = pt_no.get(key)
            if no is None:
                no = len(order) + 1
                pt_no[key] = no
                order.append((key, x, y))
            b["mpoint"] = no

        # ---- 排序：测点优先，同测点内按文件顺序 / 原采样号 ----
        # 这样「所有相同的点」是连续的，翻页、抽样、逐次叠加都自然按测点走
        raw.sort(key=lambda b: (b["mpoint"], b["src"],
                                int(b.get("sample") or 0)))

        cnt = {}
        total_pt = len(order)
        for b in raw:
            p = b["mpoint"]
            cnt[p] = cnt.get(p, 0) + 1
            b["sample"] = cnt[p]
            b["point"] = p
            b["point_total"] = total_pt

        self.blocks = raw
        for i, b in enumerate(raw):
            self._by_ps[(b["point"], b["sample"])] = i

        xy = {}
        for key, x, y in order:
            xy[key] = (x, y)
        self._points = [
            {"point": no,
             "x": float(xy[k][0]) if xy[k][0] is not None else 0.0,
             "y": float(xy[k][1]) if xy[k][1] is not None else 0.0,
             "count": cnt.get(no, 0)}
            for k, no in sorted(pt_no.items(), key=lambda kv: kv[1])
        ]

        self.imu_channels = [c for c in IMU_CHANNELS if c in chans]
        self.formats = fmts
        if fmts and set(fmts) == {"point"}:
            self.strain_name = "IMU az"
        elif "应变片" in strain_names:
            self.strain_name = "应变片"
        elif strain_names:
            self.strain_name = sorted(strain_names)[0]
        # 调平（run）是每个文件自己的概念，合并后没有意义，这里不提供
        return True

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self.blocks)

    @property
    def points(self):
        return self._points

    def point_total(self):
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        return self.blocks[idx]

    def first_block_of_run(self, run):
        return None

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        """按索引里的 (文件, 偏移, 长度) 读一块并解析，返回 (strain, imu)。
        缓存加锁，见 GridLog：统计页后台线程和界面会同时读。"""
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self.blocks[idx]
        size = max(int(blk["end"]) - int(blk["offset"]), 1024)
        with open(blk["path"], "rb") as f:
            f.seek(int(blk["offset"]))
            raw = f.read(size)

        fmt = blk.get("fmt")
        if fmt == "probe":
            strain, imu, _kv = _parse_probe_text(raw.decode("utf-8", "ignore"))
            imu = _imu_forward(imu)
        elif fmt == "point":
            strain = _parse_point_block(raw)
            imu = np.empty((0, 8))
        else:
            strain, imu = _parse_block_text(raw.decode("utf-8", "ignore"))

        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        """把某个测点下**所有文件**的块拼起来，返回 (strain, imu, samples)。"""
        idxs = [i for i, b in enumerate(self.blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)),
                    np.empty((0,), dtype=int))
        strain_parts, imu_parts, samples = [], [], []
        for i in idxs:
            s, im = self.load_block(i)
            if len(s):
                strain_parts.append(s)
            if len(im):
                imu_parts.append(im)
            samples.append(self.blocks[i]["sample"])
        strain = (np.vstack(strain_parts) if strain_parts
                  else np.empty((0, 3)))
        imu = (np.vstack(imu_parts) if imu_parts else np.empty((0, 8)))
        return strain, imu, np.asarray(samples, dtype=int)

    def close(self):
        self._cache_idx = None
        self._cache_data = None


# ============================================================
# 3. IMU / 应变片 计算面板（嵌在「计算」标签页里）
# ============================================================

class CalcPanel(tk.Frame):
    """对 IMU 六通道（或应变片 raw）做自由表达式运算并出图。

    作为查看器「计算」标签页的内容嵌入，不再单独弹窗口。
    有 IMU 的格式可用 ax..gz；老格式没有 IMU，此时提供 raw 变量。
    """

    DEFAULT_EXPR = "ax + ay - az"

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._undo_stack = []       # 快速运算前的文本快照，便于整体撤销
        self._filt_lines = []       # [(表达式, 通道)] 「应用滤波」生成的滤波行
        self._chain = []            # 滤波链：[dict] 同时生效的多路滤波器
        self._chain_txt = []        # 链列表当前显示的文字（变了才重画）
        self._filt_chans = {}       # 通道名 -> BooleanVar（滤波栏的勾选）
        self._peaks = []            # [(通道, 频率Hz, 能量占比%, df)] 频谱主峰
        self._peaks_txt = []        # 峰表当前显示的文字（变了才重画）
        self._fs_manual = False     # fs 是不是用户手填的（手填就不自动覆盖）
        self._res = {}              # 表达式 -> 算出来的数组（导出报告用）
        self._plot_job = None       # 表达式改动后的自动重画防抖句柄
        self.axw = None             # 小波尺度图的轴（勾了「尺度图」才有）
        self._cbar_ax = None        # 尺度图的色标轴
        self._wav_cache = None      # (key, 时间轴, 频率轴, dB 矩阵)：重画时复用

        self._build_toolbar()
        self._build_body()

        # 老格式没有六轴，默认表达式换成单通道 raw
        self.expr_text.delete("1.0", tk.END)
        self.expr_text.insert("1.0", self._default_expr())

        self.after(60, self.plot)

    # ---------------- 界面 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        row = tk.Frame(bar, background=BAR_BG)
        row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        self.follow_var = tk.BooleanVar(value=True)
        chk = ttk.Checkbutton(row, text="自动刷新（改表达式 / 切数据）",
                              variable=self.follow_var)
        chk.pack(side=tk.LEFT)
        ToolTip(chk,
                "勾着（默认）：表达式改完停手 0.5 秒就自动重画，\n"
                "主界面换文件 / 换测点 / 翻采样也跟着重画，\n"
                "并且公式里的陷波 Hz / Q / 平滑点会立刻同步到统计页。\n"
                "取消勾选就退回手动：只有点「绘图」才重画。")

        # 「只看末尾 N 点」（V56.2，V56.3 改成勾选框）：数据仍按整块算 ——
        # 统计、主峰、状态行、拐点页、频谱页看到的都还是全部点，只是**画的时候**
        # 只显示最后 N 个点，方便盯撞击那一下。不勾 = 显示全部。
        tail_box = tk.Frame(row, background=BAR_BG)
        tail_box.pack(side=tk.LEFT, padx=(10, 0))

        self.tail_on_var = tk.BooleanVar(value=True)
        cb_tail = ttk.Checkbutton(tail_box, text="只看末尾",
                                  variable=self.tail_on_var,
                                  command=self._on_tail_toggle)
        cb_tail.pack(side=tk.LEFT)
        ToolTip(cb_tail,
                "勾着（默认）：图上只画最后 N 个点，看撞击那一下用。\n"
                "**只是不画前面，数据没少**：状态行的 min/max/均值/峰值、\n"
                "右边主峰栏、统计页、拐点页、频谱页都还是整块算。\n"
                "取消勾选 = 显示全部（整块）。")

        self.tail_var = tk.StringVar(value="64")
        self.tail_entry = ttk.Entry(tail_box, textvariable=self.tail_var, width=5)
        self.tail_entry.pack(side=tk.LEFT, padx=(4, 0))
        tk.Label(tail_box, text="点", background=BAR_BG, foreground="#333",
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(2, 0))
        self.tail_entry.bind("<KeyRelease>", self._on_tail_key)
        self.tail_entry.bind("<Return>", lambda e: self.plot())
        ToolTip(self.tail_entry,
                "末尾保留多少个点（默认 64）。勾选框取消后这一格变灰、不生效。\n"
                "0 = 显示全部；块本身不到 N 点也照样整块画。")

        ttk.Button(row, text="绘图", command=self.plot,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="撤销", command=self.undo,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="恢复默认表达式", command=self.reset_expr,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="导出结果 CSV", command=self.export_csv,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        b_diag = ttk.Button(row, text="对消诊断", command=self.cancel_diag,
                            style="GV.TButton")
        b_diag.pack(side=tk.LEFT, padx=4)
        ToolTip(b_diag,
                "看「自动对消」到底找到了哪几根线：频率、峰/谱底比值、幅值，\n"
                "以及每减掉一根以后基线噪声降到多少。\n"
                "还能扫前 N 块，看这个频率在一批数据里漂不漂。\n"
                "不确定该不该用自动模式时，先点这里看一眼。")

        # 高级区默认收起：滤波和小波加起来 200 多 px，收起来图能高一倍
        self._adv_on = tk.BooleanVar(value=False)
        cb_adv = ttk.Checkbutton(row, text="高级：滤波 / 小波",
                                 variable=self._adv_on,
                                 command=self._toggle_adv)
        cb_adv.pack(side=tk.RIGHT, padx=(0, 6))
        ToolTip(cb_adv,
                "勾上展开「轴噪声滤波」和「小波」两块，收起时只剩一行。\n"
                "默认收起是为了把高度让给波形图 —— 两块加起来要 200 多 px。")

        # ---- 变量 + 快速运算（合到一个框里：少一层标题行）----
        tools = tk.LabelFrame(
            bar, background=BAR_BG, foreground="#444",
            font=("Microsoft YaHei", 9), bd=1, relief="groove",
            text=" 变量（点一下插到光标处）　·　快速运算（选中文字则只包裹选中部分，"
                 "否则作用于光标所在整行；可连点叠加；鼠标悬停看说明） ")
        tools.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 4))
        self._tools_box = tools

        var_row = tk.Frame(tools, background=BAR_BG)
        var_row.pack(side=tk.TOP, fill=tk.X)
        self._vars_box = var_row
        self._var_btns = []
        self._var_names = []
        self._build_var_buttons()

        ops = tk.Frame(tools, background=BAR_BG)
        ops.pack(side=tk.TOP, fill=tk.X)
        cols = 17          # 17 个按钮正好一行放完（原来 14 个/行，最后 3 个独占一行）
        for i, (label, tpl, desc) in enumerate(QUICK_OPS):
            r, c = divmod(i, cols)
            # 中文一个字约等于两个 width 单位：3 字以内用 6 就够，
            # 4 字（平滑差分 / 能量包络）要 8，5 字（一键去干扰）要 10，
            # 否则按钮上的字会被截成「平滑差…」
            wbtn = 6 + 2 * max(0, len(label) - 3)
            btn = ttk.Button(ops, text=label, width=wbtn, style="Quick.TButton",
                             command=lambda t=tpl: self.apply_quick(t))
            btn.grid(row=r, column=c, padx=1, pady=1)
            ToolTip(btn, f"{label}：{tpl.format(x='…')}\n{desc}")

        # ---- 高级区容器（轴噪声滤波 + 小波），默认不显示 ----
        self._adv = tk.Frame(bar, background=BAR_BG)

        # ---- 轴噪声滤波（截止频率照右侧主峰栏填） ----
        flt = tk.LabelFrame(
            self._adv, background=BAR_BG, foreground="#444",
            font=("Microsoft YaHei", 9), bd=1, relief="groove",
            text=" 轴噪声滤波：勾中的轴各加一路滤波器；截止频率照右边「主峰」栏填，"
                 "分号可一次填多处（125;250），也可逐条「加入滤波链」叠加应用 ")
        flt.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 4))

        left = tk.Frame(flt, background=BAR_BG)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        r1 = tk.Frame(left, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, pady=(3, 1))
        self._filt_chan_row = r1
        self._rebuild_filt_chans()

        r2 = tk.Frame(left, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, pady=(1, 3))

        tk.Label(r2, text="类型：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.filt_kind_var = tk.StringVar(value="陷波")
        cbk = ttk.Combobox(r2, textvariable=self.filt_kind_var, width=6,
                           state="readonly", values=FILTER_KINDS)
        cbk.pack(side=tk.LEFT)
        ToolTip(cbk,
                "低通：只留低频，压高频噪声。\n"
                "高通：去掉低频漂移。\n"
                "带通：只留某一频段。\n"
                "带阻：挖掉某一频段（宽）。\n"
                "陷波：挖掉一个很窄的频段，专治频谱图上的单频尖峰。")

        tk.Label(r2, text="频率 Hz：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.freq_var = tk.StringVar(value="")
        efreq = ttk.Entry(r2, textvariable=self.freq_var, width=16)
        efreq.pack(side=tk.LEFT)
        ToolTip(efreq,
                "截止频率，支持一次填多处、用分号隔开：\n"
                "   125               低通 125 Hz 以下 / 陷波中心 125 Hz\n"
                "   118,132  118-132  一个频带（带通/带阻上下边）\n"
                "   125;250           陷波：125 和 250 各挖一刀\n"
                "   118,132;245,255   带阻：挖两段\n"
                "低通/高通只填一组。\n"
                "陷波只给一个数时，按 ±3 Hz（不低于 1.5）自动展开成频带。\n"
                "最省事：点右边峰表里的主峰，自动填好。")

        tk.Label(r2, text="阶数：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.order_var = tk.StringVar(value="4")
        ttk.Combobox(r2, textvariable=self.order_var, width=4,
                     state="readonly",
                     values=["2", "3", "4", "6", "8"]).pack(side=tk.LEFT)

        tk.Label(r2, text="fs：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.fs_var = tk.StringVar(value="自动")
        efs = ttk.Entry(r2, textvariable=self.fs_var, width=7)
        efs.pack(side=tk.LEFT)
        efs.bind("<KeyRelease>", self._on_fs_edit)
        ToolTip(efs,
                "采样率（Hz）。默认按数据时间列（imu_time / t_s）自动估算：\n"
                "先求「相邻点间隔的众数」当基准周期，用它剔掉丢包造成的\n"
                "异常间隔，再按内点的平均速率换算成 Hz——所以个别点抖动、\n"
                "中间丢过一两包都不会把采样率带偏。\n"
                "时间列不可靠时在这里手工填，频谱页填了多少这里就跟着用。")

        self.cmp_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(r2, text="叠加原始曲线",
                        variable=self.cmp_var).pack(side=tk.LEFT, padx=(8, 0))

        ttk.Button(r2, text="加入滤波链", width=11, style="GV.TButton",
                   command=self._chain_add_row).pack(side=tk.LEFT, padx=(10, 2))
        ttk.Button(r2, text="应用滤波", width=9, style="GV.TButton",
                   command=self._apply_filter).pack(side=tk.LEFT, padx=2)
        ttk.Button(r2, text="清除滤波", width=9, style="GV.TButton",
                   command=self._clear_filter).pack(side=tk.LEFT, padx=2)
        tk.Label(r2, text="写入上面输入框，可继续手工改",
                 background=BAR_BG, foreground="#777",
                 font=("Microsoft YaHei", 8)).pack(side=tk.LEFT)

        # ---- 第 3 行：滤波链（同时生效的多路滤波器）----
        r3 = tk.Frame(left, background=BAR_BG)
        r3.pack(side=tk.TOP, fill=tk.X, pady=(1, 3))
        tk.Label(r3, text="滤波链：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.chain_list = tk.Listbox(r3, height=3, font=("Consolas", 9),
                                     exportselection=False, activestyle="none")
        self.chain_list.pack(side=tk.LEFT, fill=tk.X, expand=True)
        chain_sb = ttk.Scrollbar(r3, orient="vertical",
                                 command=self.chain_list.yview)
        chain_sb.pack(side=tk.LEFT, fill=tk.Y)
        self.chain_list.configure(yscrollcommand=chain_sb.set)
        self.chain_list.bind("<MouseWheel>", self._on_chain_wheel)
        ToolTip(self.chain_list,
                "这里列出的每一路都会同时生效（按顺序嵌套作用）。\n"
                "加一路：上面选好类型/频率，点「加入滤波链」；\n"
                "       或在右边峰表选中主峰，点「峰→陷波入链」。\n"
                "删一路：选中后点「删除所选」。\n"
                "每一路记住的是加入时勾中的轴；改过勾选再点「应用滤波」，\n"
                "只对当前还勾着的轴出结果。\n"
                "嫌麻烦也可以不建链：频率框里用分号一次填多处，如 125;250。")
        b_del = ttk.Button(r3, text="删除所选", width=9, style="GV.TButton",
                           command=self._chain_remove)
        b_del.pack(side=tk.LEFT, padx=(6, 2))
        ttk.Button(r3, text="清空链", width=7, style="GV.TButton",
                   command=self._chain_clear).pack(side=tk.LEFT, padx=2)

        # 主峰表已挪到右侧独立栏（见 _build_peak_side）：原来塞在这里只有
        # 3 行高、18 字符宽，五个峰看不全，也没法按通道切。

        # ---- 小波：尺度图（时频）+ 小波降噪 ----
        # 这里用一行普通 Frame 而不是 LabelFrame：计算页工具栏本来就很高，
        # 少一层分组框的标题行能给下面的图多留 25 px（720 高的屏上很值）
        ttk.Separator(self._adv, orient="horizontal").pack(
            side=tk.TOP, fill=tk.X, padx=8, pady=(3, 0))
        wav = tk.Frame(self._adv, background=BAR_BG)
        wav.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 4))
        wl = tk.Label(wav, text="小波：", background=BAR_BG, foreground="#444",
                      font=("Microsoft YaHei", 9, "bold"))
        wl.pack(side=tk.LEFT, padx=(4, 2))
        ToolTip(wl,
                "勾「尺度图」下方多一张小波时间-频率图（scalogram）：\n"
                "撞击 / 干扰出现的时刻、集中在哪个频段，一眼看得出。\n"
                "「小波降噪」把勾中的轴换成 wdenoise(...) 表达式，\n"
                "按系数大小削噪声，撞击的尖边沿比低通保得更好。")

        self.wav_on_var = tk.BooleanVar(value=False)
        cbw = ttk.Checkbutton(wav, text="尺度图", variable=self.wav_on_var,
                              command=self.plot)
        cbw.pack(side=tk.LEFT, padx=(0, 2))
        ToolTip(cbw,
                "在曲线下方加一张小波尺度图：横轴时间、纵轴频率（对数），\n"
                "越亮 = 该时刻该频率的能量越强。\n"
                "和「频谱」页的 STFT 时频图比：小波的相对带宽恒定，\n"
                "低频分得细、高频分得粗，而且不用挑窗长和分段，\n"
                "一块很短的数据也能看；缺点是频率刻度不是等间隔的。\n"
                "勾上之后上面的曲线横轴也从「点序号」换成「秒」，方便对齐。")

        self.wav_kind_var = tk.StringVar(value=WAV_KINDS[0])
        cwk = ttk.Combobox(wav, textvariable=self.wav_kind_var, width=9,
                           state="readonly", values=WAV_KINDS)
        cwk.pack(side=tk.LEFT)
        cwk.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(cwk,
                "复 Morlet（ω0=6）：频率分辨率好，看单频干扰 / 工频最合适。\n"
                "墨西哥帽（Ricker）：时间定位更准，看撞击发生在哪一点更利落。")

        tk.Label(wav, text="频带 Hz：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.wav_band_var = tk.StringVar(value="自动")
        ebw = ttk.Entry(wav, textvariable=self.wav_band_var, width=10)
        ebw.pack(side=tk.LEFT)
        ebw.bind("<Return>", lambda e: self.plot())
        ToolTip(ebw,
                "尺度图只画这一段频率。留「自动」按数据定：\n"
                "   下限 = max(1, 4×fs/N)，上限 = 0.49×fs\n"
                "也可以填 5,300（低,高）；只填一个数就当上限。\n"
                "想只盯 125 Hz 那条干扰，填 60,200 会看得更清楚。")

        tk.Label(wav, text="对象：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.wav_obj_var = tk.StringVar(value="第一条表达式")
        self.wav_obj_combo = ttk.Combobox(
            wav, textvariable=self.wav_obj_var, width=13, state="readonly",
            values=["第一条表达式"])
        self.wav_obj_combo.pack(side=tk.LEFT)
        self.wav_obj_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.wav_obj_combo,
                "对谁做小波变换：默认用表达式框里的第一条结果，\n"
                "也可以直接选一路原始通道。\n"
                "想看去噪后的效果，先「小波降噪」把表达式写进去，\n"
                "这里再选「第一条表达式」就变成去噪后的尺度图。")

        tk.Label(wav, text="色标：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(8, 0))
        self.wav_norm_var = tk.StringVar(value=WAV_NORMS[0])
        cwn = ttk.Combobox(wav, textvariable=self.wav_norm_var, width=9,
                           state="readonly", values=WAV_NORMS)
        cwn.pack(side=tk.LEFT)
        cwn.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(cwn,
                "全局 dB：所有频率共用一个色标，亮 = 能量大。\n"
                "看「撞击那一下主要激起了哪些频率」用它，\n"
                "但撞击特别大时，其余时段会被压成全黑。\n"
                "按频率归一：每个频率各按自己的中位数归一（±10 dB），\n"
                "亮 = 这个时刻比它平时强，暗 = 比平时弱。\n"
                "判断「125 Hz 干扰是全程都在、还是只在撞击时才冒出」用它。")

        ttk.Separator(wav, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        tk.Label(wav, text="降噪：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        tk.Label(wav, text="层数", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(0, 2))
        self.wav_level_var = tk.StringVar(value="3")
        cwl = ttk.Combobox(wav, textvariable=self.wav_level_var, width=3,
                           state="readonly",
                           values=["1", "2", "3", "4", "5", "6"])
        cwl.pack(side=tk.LEFT)
        ToolTip(cwl,
                "分解层数。层数越多去掉的频带越低：\n"
                "1~2 层只削最高频的毛刺，3~4 层是常用的折中，\n"
                "5~6 层连较慢的波动一起削，撞击的台阶可能被削圆。\n"
                "点数太少时会自动降到能分得开的层数。")
        self.wav_base_var = tk.StringVar(value="db4")
        cwb2 = ttk.Combobox(wav, textvariable=self.wav_base_var, width=5,
                            state="readonly", values=WAV_BASES)
        cwb2.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(cwb2,
                "小波基（越往下越平滑、支撑越长）：\n"
                "haar：最简单，阶跃保得最硬，但去噪后有台阶感。\n"
                "db2 / db4：常用折中（默认 db4）。\n"
                "db6：更平滑，但短数据边缘容易起振铃。")
        self.wav_thr_var = tk.StringVar(value="软阈值")
        cwt2 = ttk.Combobox(wav, textvariable=self.wav_thr_var, width=7,
                            state="readonly", values=["软阈值", "硬阈值"])
        cwt2.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(cwt2,
                "软阈值：超过阈值的一律减掉阈值，曲线连续、更平滑，\n"
                "但会把大幅值也削掉一点（撞击峰约低几个百分点）。\n"
                "硬阈值：超过就原样保留，幅值更准，代价是偶有台阶感。\n"
                "要比幅值大小就用硬阈值，要看干净波形就用软阈值。")
        ttk.Button(wav, text="小波降噪", width=9, style="GV.TButton",
                   command=self._apply_wdenoise).pack(side=tk.LEFT, padx=(8, 2))

        # 说明压成一行，详细内容放到表达式框的悬停提示里（原来三行太占高度）
        hint = tk.Label(
            bar, anchor="w", justify="left",
            text="每行一个表达式；变量用上方按钮插入，函数与说明把鼠标放到输入框上看",
            background=BAR_BG, foreground="#555",
            font=("Microsoft YaHei", 9))
        hint.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 2))

        self.expr_text = tk.Text(bar, height=2, font=("Consolas", 11),
                                 relief="flat", bg="#ffffff",
                                 highlightthickness=1,
                                 highlightbackground="#bbbbbb",
                                 undo=True, maxundo=-1, autoseparators=True)
        self.expr_text.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))
        self.expr_text.insert("1.0", self.DEFAULT_EXPR)
        self.expr_text.bind("<Control-Return>", lambda e: (self.plot(), "break"))
        self.expr_text.bind("<Control-z>", lambda e: (self.undo(), "break"))
        # 改完表达式停手 0.5 s 就自动重画并同步到统计页，不用点「绘图」
        self.expr_text.bind("<KeyRelease>", self._on_expr_key)
        self.expr_text.bind("<<Paste>>", lambda e: self._schedule_plot(120))
        self.expr_text.bind("<<Cut>>", lambda e: self._schedule_plot(120))
        ToolTip(self.expr_text,
                "每行一个表达式，可写多条（叠加对比）。\n"
                "变量：本文件实际有的通道（六轴 ax ay az gx gy gz，或单通道 az / raw）、\n"
                "      t（时间 t_s）、idx（点序号）、fs（采样率 Hz）\n"
                "函数：abs sqrt square diff cumsum gradient movmean normalize rms\n"
                "      ptp mean std max min sum clip where log exp sin cos tan round\n"
                "滤波：lowpass(x,fc)  highpass(x,fc)  bandpass(x,f1,f2)\n"
                "      bandstop(x,f1,f2)  notch(x,f0,Q)\n"
                "      例：lowpass(ax, 120)   notch(az, 125, 30)\n"
                "      （截止频率照「频谱」页主峰填，fs 用上面滤波栏里的值）\n"
                "小波：wdenoise(x, 层数, \"db4\", \"soft\")  ← 小波降噪，长度不变\n"
                "      层数 1~6，基 haar/db2/db4/db6，阈值 soft/hard")
        hint.bind("<Configure>",
                  lambda e: hint.configure(wraplength=max(200, e.width - 8)))

        self.status_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.status_var, anchor="w",
                 background=BAR_BG, foreground="#333",
                 font=("Microsoft YaHei", 9),
                 padx=8).pack(side=tk.TOP, fill=tk.X, pady=(0, 4))

    def _toggle_adv(self):
        """展开 / 收起高级区（轴噪声滤波 + 小波）。

        收起时那两块完全不占高度，波形图能多出 200 多 px；
        展开后插在「变量 / 快速运算」框的下面，位置和原来一致。
        """
        try:
            if self._adv_on.get():
                self._adv.pack(side=tk.TOP, fill=tk.X, after=self._tools_box)
            else:
                self._adv.pack_forget()
        except (tk.TclError, AttributeError):
            return
        self.after(40, self._sync_canvas)

    def _build_var_buttons(self, force=False):
        """按当前文件实际通道重建变量按钮（切换文件后才重建）。"""
        names = list(self.viewer.calc_vars())
        if not force and names == self._var_names:
            return
        self._var_names = names
        for b in self._var_btns:
            b.destroy()
        self._var_btns = []
        for i, name in enumerate(names):
            btn = ttk.Button(self._vars_box, text=name, width=7,
                             style="Var.TButton",
                             command=lambda n=name: self.insert_token(n))
            btn.grid(row=0, column=i, padx=3, pady=3)
            desc = VAR_DESC.get(name)
            if desc:
                ToolTip(btn, f"{name}\n{desc}")
            self._var_btns.append(btn)
        # 通道集合变了，「轴噪声滤波」栏的勾选框也跟着重建
        self._rebuild_filt_chans()

    def _build_body(self):
        area = tk.Frame(self, bg="#ffffff")
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        # 右侧主峰栏先 pack（固定宽度），剩下的横向空间全给波形图
        self._build_peak_side(area)

        left = tk.Frame(area, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        tb_frame = tk.Frame(left)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.fig = Figure(figsize=(10, 5.4), dpi=100)
        self.ax = self.fig.add_subplot(111)
        self.axw = None            # 小波尺度图的轴，勾「尺度图」时由 plot() 建
        self.canvas = FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        NavigationToolbar2Tk(self.canvas, tb_frame)
        # 高分屏下首屏可能画得比画布大，显示出来后补一次尺寸对齐
        cv = self.canvas.get_tk_widget()
        cv.bind("<Map>", lambda e: self.after(80, self._sync_canvas), add="+")
        # 窗口一变大变小都重新排一下边距，否则标题/横轴会被裁
        cv.bind("<Configure>", self._on_canvas_resize, add="+")
        self.after(150, self._sync_canvas)

    def _build_peak_side(self, area):
        """右侧「主峰」栏：选一个通道，列它最强的 5 个峰。

        以前这张表塞在「轴噪声滤波」框的右角上，只有 3 行高、18 字符宽，
        五个峰根本看不全，也不好点。单独一栏之后行高、字号都能给足。
        """
        side = tk.Frame(area, width=PEAK_SIDE_W, bg="#f7f7f7")
        side.pack(side=tk.RIGHT, fill=tk.Y)
        side.pack_propagate(False)
        self._peak_side = side

        head = tk.Frame(side, bg="#f7f7f7")
        head.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(8, 2))
        tk.Label(head, text="主峰", bg="#f7f7f7", fg="#222",
                 font=("Microsoft YaHei", 10, "bold")).pack(side=tk.LEFT)

        self.peak_ch_var = tk.StringVar(value="")
        self.peak_ch_combo = ttk.Combobox(
            head, textvariable=self.peak_ch_var, width=6, state="readonly")
        self.peak_ch_combo.pack(side=tk.LEFT, padx=(8, 0))
        self.peak_ch_combo.bind("<<ComboboxSelected>>",
                                lambda e: self._refresh_peaks())
        ToolTip(self.peak_ch_combo,
                "选哪个通道，就只列这个通道最强的 5 个峰。\n"
                "换通道不用重画图，只重算这一栏。\n"
                "不选时自动跟着表达式里出现的第一个轴走。")

        # 数据范围一句话：块 / 测点全部 / 选中时段
        self.peak_scope_lbl = tk.Label(
            side, text="", bg="#f7f7f7", fg="#666666", anchor="w",
            justify="left", font=("Microsoft YaHei", 8), wraplength=PEAK_SIDE_W - 20)
        self.peak_scope_lbl.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 0))

        self.sel_only_var = tk.BooleanVar(value=True)
        cb_sel = ttk.Checkbutton(side, text="只算波形页选中的时段",
                                 variable=self.sel_only_var,
                                 command=self.plot)
        cb_sel.pack(side=tk.TOP, anchor="w", padx=8, pady=(4, 0))
        ToolTip(cb_sel,
                "勾着（默认）：波形页上按住左键拖出来的那一段，计算页和这一栏\n"
                "都只用这一段算（各路按自己的时间列切，应变片和 IMU 也对得上）。\n"
                "没框选时不起作用；框了之后想回到整块，取消勾选即可。")

        # 起始截取点：V36 起 = **对消的拟合段**（不是把数据裁掉）。
        # 这段里找干扰线、拟合幅相；减的时候减整条数据，左边图还是全链路。
        # 0 = 不指定（老口径：每段开头 75% 当基线）。
        trim_row = tk.Frame(side, bg="#f7f7f7")
        trim_row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(4, 0))
        tk.Label(trim_row, text="起始点", bg="#f7f7f7", fg="#444",
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.trim_var = tk.IntVar(value=0)
        sp = ttk.Spinbox(trim_row, from_=0, to=1000000, increment=50,
                         width=7, textvariable=self.trim_var)
        sp.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(sp,
                "对消拟合段的**起点**（0 = 不指定）。\n"
                "比如填 700：前 700 个点不参与找干扰线，\n"
                "从第 700 点开始的那一段用来估频率和幅相。\n"
                "减的时候仍然减整条数据，左边的图还是全链路。\n"
                "统计页每个块也用自己那一段来对消。\n"
                "改了会自动重画并同步到统计页。")
        sp.bind("<KeyRelease>", lambda e: self._schedule_plot(400))
        sp.bind("<<Increment>>", lambda e: self._schedule_plot(200))
        sp.bind("<<Decrement>>", lambda e: self._schedule_plot(200))

        # 截断点：拟合段只保留**末尾** M 个点（从最后一个点往前数），0 = 不指定。
        # 和「起始点」是一对：起始点砍前面、截断点砍后面，两个都设时先砍前再留末尾。
        cut_row = tk.Frame(side, bg="#f7f7f7")
        cut_row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 0))
        tk.Label(cut_row, text="截断点", bg="#f7f7f7", fg="#444",
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.cut_var = tk.IntVar(value=0)
        spc = ttk.Spinbox(cut_row, from_=0, to=1000000, increment=50,
                          width=7, textvariable=self.cut_var)
        spc.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(spc,
                "对消拟合段只留**最后 M 个点**（0 = 不指定）。\n"
                "比如填 300：从最后一个点往前数 300 个，\n"
                "就拿这一段来算对消的频段（估频率、拟合幅相），\n"
                "减的时候减到全数据上，左边的图还是全链路。\n"
                "和「起始点」一起用时先跳前 N 点、再取剩余里的末尾 M 点；\n"
                "M 比剩下的还多就全留。\n"
                "改了会自动重画并同步到统计页。")
        spc.bind("<KeyRelease>", lambda e: self._schedule_plot(400))
        spc.bind("<<Increment>>", lambda e: self._schedule_plot(200))
        spc.bind("<<Decrement>>", lambda e: self._schedule_plot(200))

        # 老口径开关：默认「起始点 / 截断点」只管对消找线，指标按整块算；
        # 勾上以后数据本身也被截，噪声 / 撞击峰 / SNR 只算这一段。
        self.metric_win_var = tk.BooleanVar(value=False)
        cb_mw = ttk.Checkbutton(side, text="指标也只算这段",
                                variable=self.metric_win_var,
                                command=self.plot)
        cb_mw.pack(side=tk.TOP, anchor="w", padx=8, pady=(2, 0))
        ToolTip(cb_mw,
                "默认不勾（V36 口径）：\n"
                "  起始点 / 截断点 = **对消的拟合段**（找线用），\n"
                "  噪声 / 撞击峰 / SNR 仍按**整块**算，左图也是全链路。\n"
                "勾上以后回到老口径：数据被截掉，指标也只算这一段。\n"
                "两种口径统计页都会跟着重算。")

        cols = ("no", "f", "share")
        self.pk_tree = ttk.Treeview(side, columns=cols, show="headings",
                                    height=8, selectmode="browse")
        for c, txt, w, anc in (("no", "#", 26, "center"),
                               ("f", "频率 Hz", 92, "e"),
                               ("share", "能量 %", 70, "e")):
            self.pk_tree.heading(c, text=txt)
            self.pk_tree.column(c, width=w, anchor=anc, stretch=(c == "f"))
        pksb = ttk.Scrollbar(side, orient="vertical",
                             command=self.pk_tree.yview)
        self.pk_tree.configure(yscrollcommand=pksb.set)
        pksb.pack(side=tk.RIGHT, fill=tk.Y, pady=(6, 0))
        self.pk_tree.pack(side=tk.TOP, fill=tk.BOTH, expand=True,
                          padx=(8, 0), pady=(6, 0))
        self.pk_tree.tag_configure("odd", background="#fbfbfb")
        self.pk_tree.bind("<<TreeviewSelect>>", self._on_peak_pick)
        self.pk_tree.bind("<Double-1>", self._on_peak_pick)
        self._pk_tip = ToolTip(self.pk_tree, "")

        foot = tk.Frame(side, bg="#f7f7f7")
        foot.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 8))
        ttk.Button(foot, text="刷新", width=7, style="GV.TButton",
                   command=self._refresh_peaks_click).pack(side=tk.LEFT)
        b_pn = ttk.Button(foot, text="峰→陷波入链", width=12,
                          style="GV.TButton", command=self._peak_to_notch)
        b_pn.pack(side=tk.LEFT, padx=(4, 0))
        ToolTip(b_pn,
                "把选中的峰直接作为「陷波」加进滤波链，频率框都不用填。\n"
                "几个峰挨个点一遍，再点「应用滤波」。")

    def _on_canvas_resize(self, event):
        if event.width < 120 or event.height < 80:
            return
        self._adjust_layout(event.height)
        try:
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass

    def _adjust_layout(self, height=None):
        """按图表高度调边距/字号：图很矮时收紧上下留白，避免标题和横轴被裁。

        勾了小波尺度图时是上下两张图，边距单独一套（右边还要留色标的位置）。
        """
        if height is None:
            try:
                height = self.canvas.get_tk_widget().winfo_height()
            except tk.TclError:
                height = 400
        short = height < 320
        if self.axw is not None:
            self.fig.subplots_adjust(
                left=0.075, right=0.905,
                top=0.94 if not short else 0.91,
                bottom=0.13 if not short else 0.18,
                hspace=0.42 if not short else 0.55)
            for ax in (self.ax, self.axw):
                ax.tick_params(labelsize=6 if short else 8)
            if self.ax.title:
                self.ax.title.set_fontsize(9 if short else 11)
            self._place_cbar()
            return
        self.fig.subplots_adjust(
            left=0.075, right=0.99,
            top=0.90 if short else 0.93,
            bottom=0.20 if short else 0.15)
        self.ax.tick_params(labelsize=7 if short else 9)
        if self.ax.title:
            self.ax.title.set_fontsize(9 if short else 11)

    def _place_cbar(self):
        """把尺度图的色标贴到右下子图的右边（subplots_adjust 不会管它）。"""
        ca = self._cbar_ax
        if ca is None or self.axw is None:
            return
        try:
            p = self.axw.get_position()
            ca.set_position([p.x1 + 0.010, p.y0, 0.011, p.height])
        except (AttributeError, ValueError, tk.TclError):
            pass

    def _sync_canvas(self):
        """让本页 Figure / 位图和画布尺寸保持一致（见 sync_canvas_size）。"""
        sync_canvas_size(self.canvas)
        self._adjust_layout()

    # ---------------- 逻辑 ----------------

    def _snapshot(self):
        """记录当前表达式文本，供撤销按钮整体回退。"""
        try:
            self._undo_stack.append(self.expr_text.get("1.0", "end-1c"))
        except tk.TclError:
            return
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)

    def reset_expr(self):
        self._snapshot()
        default = self._default_expr()
        self.expr_text.delete("1.0", tk.END)
        self.expr_text.insert("1.0", default)
        self.plot()

    def _default_expr(self):
        """按当前文件实际有的通道选默认表达式。

        新固件有的只采 ay / az 两路，写死 ``ax + ay - az`` 会得到一整条 NaN，
        图上只剩坐标轴 —— 所以缺轴时按实有的轴拼。
        """
        if not self.viewer._avail_imu:
            return self.viewer.single_var_name()
        chans = list(self.viewer._avail_imu)
        if all(c in chans for c in ("ax", "ay", "az")):
            return self.DEFAULT_EXPR
        if len(chans) == 1:
            return chans[0]
        return " + ".join(chans[:3])

    def undo(self):
        """撤销：优先回退快速运算按钮的操作，其次交给 Tk 原生撤销。"""
        if self._undo_stack:
            text = self._undo_stack.pop()
            try:
                self.expr_text.delete("1.0", tk.END)
                self.expr_text.insert("1.0", text)
            except tk.TclError:
                return
            self.plot()
            return
        try:
            self.expr_text.edit_undo()
        except tk.TclError:
            self.status_var.set("没有可撤销的操作")
            return
        self.plot()

    def insert_token(self, token):
        """把变量名（ax/ay/…）插入到光标处；有选中则替换选中内容。"""
        txt = self.expr_text
        try:
            start, end = txt.index(tk.SEL_FIRST), txt.index(tk.SEL_LAST)
        except tk.TclError:
            start = end = txt.index(tk.INSERT)
        self._snapshot()
        txt.delete(start, end)
        txt.insert(start, token)
        try:
            txt.mark_set(tk.INSERT, f"{start}+{len(token)}c")
            txt.see(tk.INSERT)
            txt.focus_set()
        except tk.TclError:
            pass
        self.plot()

    def apply_quick(self, template):
        """把快速运算套用到选中内容；没有选中时作用于光标所在整行。

        连续点击可以叠加，例如先点「差分」再点「平方」得到 square(diff(ax))。
        """
        txt = self.expr_text
        try:
            start, end = txt.index(tk.SEL_FIRST), txt.index(tk.SEL_LAST)
            core = txt.get(start, end).strip()
        except tk.TclError:
            line = int(str(txt.index(tk.INSERT)).split(".")[0])
            start, end = f"{line}.0", f"{line}.end"
            core = txt.get(start, end).strip()
            if not core:
                core = "ax"          # 空行时默认对 ax 运算

        self._snapshot()
        new = template.format(x=core)
        txt.delete(start, end)
        txt.insert(start, new)
        try:
            txt.mark_set(tk.INSERT, f"{start}+{len(new)}c")
            txt.see(tk.INSERT)
        except tk.TclError:
            pass
        self.plot()

    def _expr_channel_vars(self):
        """表达式里引用到的数据通道（ax..gz / raw；t、idx、fs 永远都有，不算）。"""
        known = set(IMU_CHANNELS) | {"raw"}
        out = set()
        for m in re.findall(r"[A-Za-z_][A-Za-z0-9_]*",
                            self.expr_text.get("1.0", tk.END)):
            if m in known:
                out.add(m)
        return out

    def on_parent_changed(self):
        """主界面切换数据后回调。"""
        names = set(self.viewer.calc_vars())
        # 换了数据格式（六轴 ↔ 单通道）时，旧表达式里引用的通道有的已经不存在了，
        # 恢复默认表达式，免得满屏都是 NameError
        used = self._expr_channel_vars()
        if used and not used <= names:
            self._snapshot()
            self._set_expr_text([self._default_expr()])
            self._filt_lines = []
            self._chain = []          # 通道都不一样了，链也没有意义
            self._chain_refresh()
        self._build_var_buttons()     # 通道集合变了才重建按钮
        # 换了数据块/文件，采样率重新估一次；手填过的值不覆盖
        if not self._fs_manual:
            try:
                self.fs_var.set("自动")
            except tk.TclError:
                pass
        if self.follow_var.get():
            self.plot()

    def _get_env(self):
        """取当前数据块；顺手注入采样率 fs 和一组滤波函数。

        波形页框了时段、并且「只算波形页选中的时段」勾着时，这里就把
        所有通道按各自的时间列切到那一段 —— 表达式、图、右侧主峰栏
        用的都是同一段数据，不会出现「图画整块、主峰却按选中段算」的错位。

        **V36：左图永远是全链路。**「起始点 / 截断点」不再裁数据，
        而是当**对消的拟合段**：在这段里找干扰线、拟合幅相，减的时候
        减整条数据（_make_cancels(fit_win=…)）。只有勾了「指标也只算这段」
        才回到老口径 —— 数据本身被截，指标也只算那一段。
        """
        env, title = self.viewer.current_arrays()
        if env is None:
            return None, "无数据"
        env = dict(env)
        # 顺序不能反：选区用**绝对时间**判断，而起始截取会把 t 平移到 0。
        # 先切片（绝对时间还对得上）再按点号砍，两个功能同时用才不会错位。
        note = self._slice_env(env)
        bounds = self._range_bounds(env)
        fit_win = None
        if self._metric_win_on():
            # 老口径：数据本身截掉，指标只算这一段（找线仍按这段开头 75%）
            trim_note = self._trim_env(env, bounds)
            if trim_note:
                note = f"{trim_note}　·　{note}" if note else trim_note
        elif bounds is not None:
            # 新口径：数据不截（左边还是全链路），这段只用来给对消找线
            start, end = bounds[0], bounds[1]
            if end - start >= 8:          # 拟合至少要 8 点
                fit_win = (start, end)
            fnote = self._fit_note(bounds)
            note = f"{fnote}　·　{note}" if note else fnote
        if note:
            title = f"{title}　·　{note}"
        fs = self._resolve_fs(env.get("t"))
        env["fs"] = fs if fs else float("nan")
        env.update(_make_filters(env["fs"]))
        env.update(_make_cancels(env["fs"], fit_win=fit_win))
        return env, title

    def _metric_win_on(self):
        """「指标也只算这段」勾没勾（没这个控件时按没勾算）。"""
        try:
            return bool(self.metric_win_var.get())
        except (AttributeError, tk.TclError):
            return False

    def _fit_window_for(self, n):
        """当前「起始点 / 截断点」在长度为 n 的数据上的拟合段 (start, end)。

        勾了「指标也只算这段」时返回 None —— 那种口径下数据已经被截过，
        找线按老规矩（这段开头 75%）来。
        """
        if self._metric_win_on():
            return None
        try:
            n0 = int(self.trim_var.get())
        except (tk.TclError, ValueError):
            n0 = 0
        try:
            keep = int(getattr(self, "cut_var", None).get())
        except (tk.TclError, ValueError, AttributeError):
            keep = 0
        return _fit_window(n, n0, keep)

    def _range_bounds(self, env):
        """「起始点 / 截断点」在当前 env 上的区间。

        返回 ``(start, end, n0, keep, ref)``；没填（或填得太离谱）返回 None。

        起始点 N：从第 N 个点开始（前面 N 点不要）。
        截断点 M：只留**最后** M 个点 —— 先跳前 N 点、再取剩余里的末尾 M 点。
        """
        try:
            n0 = int(self.trim_var.get())
        except (tk.TclError, ValueError):
            n0 = 0
        try:
            keep = int(getattr(self, "cut_var", None).get())
        except (tk.TclError, ValueError, AttributeError):
            keep = 0
        if n0 <= 0 and keep <= 0:
            return None
        # 找一个参考长度（优先 idx，其次 t，再次第一个通道数组）
        ref = None
        for k in ("idx", "t"):
            v = env.get(k)
            if isinstance(v, np.ndarray) and v.ndim == 1:
                ref = v.size
                break
        if ref is None:
            for v in env.values():
                if isinstance(v, np.ndarray) and v.ndim == 1 and v.size > 0:
                    ref = v.size
                    break
        if ref is None or ref < 16:
            return None
        w = _fit_window(ref, n0, keep, min_pts=1)
        if w is None:
            return None
        return (w[0], w[1], n0, keep, ref)

    def _fit_note(self, bounds):
        """拟合段的一句话说明（显示在标题上）。"""
        _s, _e, n0, keep, _ref = bounds
        if n0 > 0 and keep > 0:
            return f"对消拟合段：跳过前 {n0} 点、末尾 {keep} 点"
        if n0 > 0:
            return f"对消拟合段：跳过前 {n0} 点"
        return f"对消拟合段：末尾 {keep} 点"

    def _trim_env(self, env, bounds=None):
        """按「起始点 / 截断点」截取每个通道；返回一句说明（没截返回空串）。

        起始点 N：从第 N 个点开始（0 = 从头）。
        截断点 M：只留**最后** M 个点（0 = 到末尾）。
        两个都按点号数（和采样率无关），顺序是**先砍前 N 点、再在剩下的里
        取末尾 M 点**；M 比剩下的还多就全留。

        和选区切片不同：选区用时间列切（应变片和 IMU 点数不同时也对得上），
        这里按点号砍——用户要的是「第几个点」，和采样率无关。
        所有等长的一维数组同步砍，t / idx 也跟着砍，时间列重新对齐到 0。

        **V36 起只有勾了「指标也只算这段」才走这里**；默认不截数据。

        **必须在 `_slice_env` 之后调**：它会平移时间列，先平移再按绝对时间
        找选区就找错位置了。同时框了选区时，N 是相对「框出来的那段」数的，
        和图上看到的点号一致。
        """
        if bounds is None:
            bounds = self._range_bounds(env)
        if bounds is None:
            return ""
        start, end, n0, keep, ref = bounds
        if start == 0 and end == ref:
            return ""
        for k, v in list(env.items()):
            if isinstance(v, np.ndarray) and v.ndim == 1 and v.size == ref:
                env[k] = v[start:end]
        # 时间列平移到 0（选区切片和频谱都从 t[0]=0 算起）
        t = env.get("t")
        if isinstance(t, np.ndarray) and t.size > 0:
            env["t"] = t - float(t[0])
        idx = env.get("idx")
        if isinstance(idx, np.ndarray) and idx.size > 0:
            env["idx"] = np.arange(1, idx.size + 1, dtype=float)
        parts = []
        if n0:
            parts.append(f"跳过前 {n0} 点")
        if start > n0:
            parts.append(f"只留末尾 {ref - start} 点")
        # 只设截断点时「只留末尾 M 点」已经把留多少说清楚了，不再重复
        if len(parts) == 1 and start > n0:
            return parts[0]
        return "　·　".join(parts) + f"（留 {end - start}）"

    def _slice_env(self, env):
        """按波形页的选区把各路信号切开；返回一句说明（没切就返回空串）。

        用**时间列**判断而不是点号：应变片和 IMU 点数不一样，按点号切
        两边会错开。
        """
        sv = getattr(self, "sel_only_var", None)
        if sv is None or not sv.get():
            return ""
        sel = getattr(self.viewer, "sel_time", None)
        t = env.get("t")
        if sel is None or t is None:
            return ""
        tt = np.asarray(t, dtype=float)
        if tt.size < 16:
            return ""
        m = (tt >= sel[0] - 1e-9) & (tt <= sel[1] + 1e-9)
        if m.sum() < 16:
            return ""
        for k, v in list(env.items()):
            if isinstance(v, np.ndarray) and v.ndim == 1 and v.size == tt.size:
                env[k] = v[m]
        return f"只算选中 {(sel[1] - sel[0]) * 1000:.1f} ms / {int(m.sum())} 点"

    def _resolve_fs(self, t):
        """采样率：优先用手工填的，否则按时间列估算（并回填到框里）。"""
        try:
            txt = self.fs_var.get().strip()
        except (AttributeError, tk.TclError):
            txt = ""
        if txt and txt not in ("自动", "auto", "Auto"):
            try:
                v = float(txt)
                if v > 0:
                    return v
            except ValueError:
                pass
        fs = _estimate_fs(t)
        if fs:
            try:
                self.fs_var.set(f"{fs:.2f}")
                self._fs_manual = False
            except tk.TclError:
                pass
        return fs

    def _on_fs_edit(self, _event=None):
        """手填过 fs 就记住，换数据时不再被自动估算覆盖。"""
        try:
            txt = self.fs_var.get().strip()
        except tk.TclError:
            return
        self._fs_manual = bool(txt) and txt not in ("自动", "auto", "Auto")

    def _rebuild_filt_chans(self):
        """按当前文件的实际通道重建滤波栏的勾选框（通道集合变了才动）。"""
        row = getattr(self, "_filt_chan_row", None)
        if row is None:
            return
        old = {k: v.get() for k, v in self._filt_chans.items()}
        for w in row.winfo_children():
            w.destroy()
        self._filt_chans = {}
        tk.Label(row, text="通道：", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        for name in self.viewer.calc_vars():
            var = tk.BooleanVar(value=old.get(name, True))
            cb = ttk.Checkbutton(row, text=name, variable=var)
            cb.pack(side=tk.LEFT, padx=(0, 3))
            ToolTip(cb, f"勾中就给 {name} 这一路加同一个滤波器")
            self._filt_chans[name] = var
        ttk.Button(row, text="全选", width=5, style="GV.TButton",
                   command=self._filt_select_all).pack(side=tk.LEFT, padx=2)
        ttk.Button(row, text="全不选", width=6, style="GV.TButton",
                   command=self._filt_select_none).pack(side=tk.LEFT, padx=2)
        # 换了文件/格式，链里引用已消失通道的一路就没意义了，摘掉
        if self._chain:
            avail = set(self._filt_chans)
            keep = [it for it in self._chain if set(it["chans"]) & avail]
            if len(keep) != len(self._chain):
                self._chain = keep
                self._chain_refresh()

    def _filt_select_all(self):
        for v in self._filt_chans.values():
            v.set(True)

    def _filt_select_none(self):
        for v in self._filt_chans.values():
            v.set(False)

    def _tail_n(self):
        """「只看末尾」的点数；没勾 / 填 0 / 空 / 填错都当「显示全部」。"""
        try:
            if not self.tail_on_var.get():
                return 0
        except (AttributeError, tk.TclError):
            return 0
        try:
            v = int(float(self.tail_var.get()))
        except (AttributeError, TypeError, ValueError, tk.TclError):
            return 0
        return max(0, v)

    def _on_tail_toggle(self):
        """勾上 / 取消「只看末尾」：输入框跟着可编辑或变灰，并立刻重画。"""
        on = True
        try:
            on = bool(self.tail_on_var.get())
        except (AttributeError, tk.TclError):
            pass
        try:
            self.tail_entry.state(["!disabled"] if on else ["disabled"])
        except (AttributeError, tk.TclError):
            pass
        self.plot()

    def _on_tail_key(self, _ev=None):
        """改「只看末尾」就重画。

        不走 _schedule_plot：那个受「自动刷新」开关管，而这里只动**显示**——
        开关关着的时候改个显示范围还非得点「绘图」就说不过去了。
        """
        if self._plot_job:
            try:
                self.after_cancel(self._plot_job)
            except Exception:                   # noqa: BLE001
                pass
        self._plot_job = self.after(250, self.plot)

    def plot(self):
        env, title = self._get_env()
        if env is None:
            self.ax.clear()
            self.ax.set_title("没有可用数据，请先在主窗口打开文件",
                              fontsize=11)
            self.canvas.draw()
            self.status_var.set("无数据")
            return

        exprs = [ln.strip() for ln in self.expr_text.get("1.0", tk.END).splitlines()
                 if ln.strip()]
        if not exprs:
            self.status_var.set("请输入至少一条表达式")
            return
        self._res = {}
        self._sync_wav_objs()

        fs = env.get("fs")
        fs = float(fs) if fs and np.isfinite(fs) else 0.0
        # 勾了「尺度图」且有采样率就上下两张图；否则还是原来那张单图
        wav = self._wav_on() and fs > 0
        wav_no_fs = self._wav_on() and not fs     # 勾了但没 fs：末尾提示一句
        if wav != (self.axw is not None):
            self.fig.clear()
            self._cbar_ax = None
            if wav:
                gs = self.fig.add_gridspec(2, 1, height_ratios=[1.0, 0.85])
                self.ax = self.fig.add_subplot(gs[0])
                self.axw = self.fig.add_subplot(gs[1])
            else:
                self.ax = self.fig.add_subplot(111)
                self.axw = None
        self.ax.clear()

        # 尺度图的横轴是秒，两张图共用同一段横轴才看得懂撞击发生在哪
        n_all = int(len(env["idx"]))
        tsec = (np.arange(n_all) / fs) if wav else None
        x_full = tsec if wav else env["idx"]
        # 「只看末尾 N 点」：只截横轴和画出来的点，算还是按整块算。
        # sl 同时用来切「原始曲线」和长度对不上的那些表达式（同一条尾巴）。
        n_tail = self._tail_n()
        if 0 < n_tail < n_all:
            sl = slice(n_all - n_tail, None)
        else:
            n_tail = 0
            sl = slice(None)
        x = x_full[sl]
        # 「应用滤波」生成的表达式行，勾了「叠加原始曲线」就垫一张灰色原图
        ref_map = ({e: ch for e, ch in self._filt_lines}
                   if self.cmp_var.get() else {})

        msgs = []
        drawn = 0
        lo = hi = None          # 画出的数据的 y 范围（决定 y 轴缩放）
        palette = ["#1f77b4", "#d62728", "#2ca02c", "#ff7f0e",
                   "#9467bd", "#17becf", "#8c564b", "#e377c2"]
        for i, expr in enumerate(exprs):
            try:
                with np.errstate(all="ignore"):
                    val = eval_expr(expr, env)
                arr = np.atleast_1d(np.asarray(val, dtype=float))
            except Exception as e:      # noqa: BLE001
                msgs.append(f"✗ {expr} → 错误：{e}")
                continue
            ch = ref_map.get(expr)
            if ch and ch in env:
                orig = np.asarray(env[ch], dtype=float)
                if orig.size == n_all:
                    self.ax.plot(x, orig[sl], linewidth=1.0, color="#b8b8b8",
                                 linestyle="--", label=f"原始 {ch}", zorder=1)
            if arr.size == 1:
                self.ax.axhline(float(arr[0]), linewidth=1.6,
                                color=palette[i % len(palette)],
                                label=f"{expr}  (常数 {float(arr[0]):.4g})")
            elif arr.size == n_all:
                self.ax.plot(x, arr[sl], linewidth=1.5,
                             color=palette[i % len(palette)], label=expr)
            else:
                # 长度对不上（diff / movmean 之类的常规情况）：wav 模式下横轴
                # 是秒，就按同样的采样率截一段，别把「点序号」画到秒轴上
                if wav and arr.size < n_all:
                    xs = x_full[:arr.size]
                else:
                    xs = np.arange(1, arr.size + 1)
                self.ax.plot(xs[sl], arr[sl], linewidth=1.5,
                             color=palette[i % len(palette)],
                             label=f"{expr}  (长度 {arr.size})")
            # 画多高按**画出来的那段**算（看着才饱满）；状态行仍报整块
            shown = arr[sl] if n_tail else arr
            fin = shown[np.isfinite(shown)]
            if fin.size:
                a, b = float(fin.min()), float(fin.max())
                lo = a if lo is None else min(lo, a)
                hi = b if hi is None else max(hi, b)
            drawn += 1
            self._res[expr] = np.asarray(arr, dtype=float)
            msg = f"✓ {expr} → " + _stat_text(arr)
            # 滤波行额外报一下降噪效果：交流 RMS 降了多少
            if ch and ch in env:
                r0, r1 = _ac_rms(env[ch]), _ac_rms(arr)
                if r0 > 0 and np.isfinite(r1):
                    tag = "降" if r1 <= r0 else "升"
                    msg += (f"   [交流RMS {r0:.4g}→{r1:.4g}，"
                            f"{tag}{abs(1 - r1 / r0) * 100:.0f}%]")
            msgs.append(msg)

        # y 轴按数据实际范围缩放。零线只有落在范围内才画——
        # 否则 axhline(0) 会把 y 轴拉到 0，az 这类 -2000 附近的数据会被压成一条线
        if lo is not None and hi is not None and hi > lo:
            pad = (hi - lo) * 0.06
            self.ax.set_ylim(lo - pad, hi + pad)
            if lo <= 0 <= hi:
                self.ax.axhline(0, color="#cccccc", linewidth=0.8, zorder=0)
        if drawn:
            self.ax.legend(loc="best", fontsize=9)
        self.ax.grid(True, alpha=0.3)
        xlab = "时间 (s)" if wav else "点序号"
        if n_tail:
            xlab += f"　（只显示末尾 {n_tail} 点）"
        self.ax.set_xlabel(xlab, fontsize=9)
        self.ax.set_ylabel("计算结果", fontsize=9)
        self.ax.set_title(f"计算结果    ——    {title}", fontsize=10.5,
                          fontweight="bold")
        # 尺度图（勾了才有）：画在下面那张，出错也不该把整页弄崩
        if self.axw is not None:
            try:
                self._draw_scalogram(env, exprs, fs)
            except Exception as e:              # noqa: BLE001
                self.axw.clear()
                self.axw.text(0.5, 0.5, f"尺度图算不出来：{e}",
                              ha="center", va="center", fontsize=10,
                              transform=self.axw.transAxes, color="#c0392b")
        # 不用 tight_layout：图很矮时它算出来的留白会让标题/横轴被裁，
        # 统一用 _adjust_layout 按高度给边距
        self._adjust_layout()
        self.canvas.draw()
        # 顺手刷新一下滤波栏的峰表（抄频谱页结果，或自己现算）
        try:
            self._refresh_peaks(env)
        except Exception:                       # noqa: BLE001
            pass
        msg = "   |   ".join(msgs) if msgs else "无结果"
        if wav_no_fs:
            msg += "   （「尺度图」要先有采样率：在 fs 框里手工填一个）"
        if not drawn and "raw" in env:
            name = getattr(self.viewer, "_strain_name", lambda: "单通道")()
            msg += f"   （本文件是采集记录格式，只有 {name} raw 变量，"
            msg += "可点「恢复默认表达式」）"
        self.status_var.set(msg)

        # 计算页 → 统计页：表达式里的 f0/Q/平滑点/通道变了就同步过去，
        # 值没变时 _calc_to_stat 内部直接返回，不会有循环刷新
        try:
            self.viewer._calc_to_stat(silent=True)
        except Exception:                       # noqa: BLE001
            pass

    # ---------------- 表达式改动后自动重画 ----------------

    # 这些键不改变文本内容，按了不用重画
    _NO_PLOT_KEYS = {
        "Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next",
        "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        "Caps_Lock", "Num_Lock", "Escape", "Tab", "Insert",
        "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10",
        "F11", "F12", "Menu", "Print", "Pause", "Scroll_Lock",
    }

    def _on_expr_key(self, event=None):
        """表达式一改就排一次重画（防抖 0.5 s），不用再点「绘图」。"""
        if event is not None and event.keysym in self._NO_PLOT_KEYS:
            return
        self._schedule_plot()

    def _schedule_plot(self, delay=500):
        """延迟重画：连续打字只算最后一次，免得每个字符都重算一遍。

        跟随开关（「切换数据后自动刷新」）关掉时不动，保持原来的手动语义。
        """
        try:
            if not self.follow_var.get():
                return
        except (AttributeError, tk.TclError):
            return
        if self._plot_job:
            try:
                self.after_cancel(self._plot_job)
            except tk.TclError:
                pass
        self._plot_job = self.after(delay, self._auto_plot)

    def _auto_plot(self):
        self._plot_job = None
        self.plot()

    # ---------------- 小波（尺度图 + 降噪） ----------------

    WAV_DB = 60.0          # 尺度图色标的动态范围（dB），相对全局最大值
    WAV_NF = 48            # 频率方向的采样点数（对数分布）

    def _wav_on(self):
        try:
            return bool(self.wav_on_var.get())
        except (AttributeError, tk.TclError):
            return False

    def _sync_wav_objs(self):
        """「对象」下拉：第一条表达式 + 本文件实际通道（内容变了才重建）。"""
        combo = getattr(self, "wav_obj_combo", None)
        if combo is None:
            return
        vals = ["第一条表达式"] + list(self.viewer.calc_vars())
        try:
            if tuple(combo.cget("values")) == tuple(vals):
                return
            combo.configure(values=vals)
            if self.wav_obj_var.get() not in vals:
                self.wav_obj_var.set(vals[0])
        except tk.TclError:
            pass

    def _wav_band(self, fs, n):
        """尺度图的频率范围：框里填了就用框里的，否则按数据自动定。"""
        nyq = fs / 2.0
        lo = hi = None
        txt = ""
        try:
            txt = str(self.wav_band_var.get() or "").strip()
        except (AttributeError, tk.TclError):
            txt = ""
        if txt and txt not in ("自动", "auto", "Auto"):
            s = txt.replace("，", ",").replace("~", ",").replace("-", ",")
            parts = [p for p in re.split(r"[,\s]+", s) if p]
            try:
                vals = [float(p) for p in parts]
            except ValueError:
                vals = []
            if len(vals) >= 2:
                lo, hi = min(vals[0], vals[1]), max(vals[0], vals[1])
            elif len(vals) == 1:                 # 只填一个数就当上限
                lo, hi = max(1.0, vals[0] / 8.0), vals[0]
        if lo is None:
            # 自动：下限按「这一块里至少能装下 4 个周期」，上限贴奈奎斯特
            lo = max(1.0, 4.0 * fs / max(n, 1))
            hi = nyq * 0.98
        lo = max(float(lo), 0.5)
        hi = min(float(hi), nyq * 0.98)
        if hi <= lo * 1.05:                      # 填反了 / 太窄，撑开一点
            hi = min(nyq * 0.98, max(lo * 1.5, lo + 1.0))
        return lo, hi

    def _draw_scalogram(self, env, exprs, fs):
        """在下半张图画小波尺度图；同样的数据 + 参数直接复用上次结果。"""
        ax = self.axw
        ax.clear()

        # ---- 取要分析的信号：默认表达式第一条，也可以直接选一路通道 ----
        obj = self.wav_obj_var.get() if hasattr(self, "wav_obj_var") else ""
        sig, label = None, ""
        if obj and obj != "第一条表达式" and obj in env:
            sig = np.atleast_1d(np.asarray(env[obj], dtype=float))
            label = obj
        elif exprs:
            with np.errstate(all="ignore"):
                sig = np.atleast_1d(
                    np.asarray(eval_expr(exprs[0], env), dtype=float))
            label = exprs[0]
        if sig is None or sig.size < 16:
            ax.text(0.5, 0.5, "数据太短，画不出尺度图", ha="center",
                    va="center", fontsize=10, transform=ax.transAxes,
                    color="#777")
            return

        kind = "mexh" if str(self.wav_kind_var.get()).startswith("墨") \
            else "morlet"
        norm = "row" if str(self.wav_norm_var.get()).startswith("按") else "max"
        f_lo, f_hi = self._wav_band(fs, sig.size)
        freqs = np.geomspace(f_lo, f_hi, self.WAV_NF)

        # 点数特别多时抽稀（分段平均，顺便当低通），否则每次重画都要等
        step = 1
        sig2 = sig
        if sig.size > 40000:
            step = int(np.ceil(sig.size / 40000.0))
            m = (sig.size // step) * step
            sig2 = sig[:m].reshape(-1, step).mean(axis=1)
        fs2 = fs / step

        # 缓存的是**功率矩阵**（dB 换算和色标模式有关，画的时候再算）
        key = (label, round(fs2, 6), round(f_lo, 6), round(f_hi, 6), kind,
               int(sig2.size), hash(np.ascontiguousarray(sig2).tobytes()))
        if self._wav_cache and self._wav_cache[0] == key:
            tt, ff, pw = self._wav_cache[1:]
        else:
            pw = _cwt_power(sig2, fs2, freqs, kind)
            tt = np.arange(sig2.size) / fs2
            ff = freqs
            self._wav_cache = (key, tt, ff, pw)

        floor = np.finfo(float).tiny
        if norm == "row":
            # 每个频率按自己的**中位数**归一：亮 = 此刻比这个频率的常态强。
            # 参考值不能用 95% 分位：撞击这类信号里高能量段正好占几个百分点，
            # p95 会被冲击本身顶上去，整张图除冲击外全变黑（10_22 实测）；
            # 中位数对「少数时刻特别大」是稳的。窗口 ±10 dB 是有意收窄的，
            # 太宽的话一半格子都落在亮区，反而看不出结构
            ref = np.percentile(pw, 50.0, axis=1, keepdims=True)
            # 参考值不能取到 0：某一档几乎全是 0（包络类信号的低频段就是这样）
            # 时，比值会冲到几百 dB，整条带子都糊成最亮。夹到该档最大值的
            # 万分之一，比值最多 40 dB，安静段仍然是暗的
            rowmax = np.max(pw, axis=1, keepdims=True)
            ref = np.maximum(ref, np.maximum(rowmax * 1e-4, floor))
            db = 10.0 * np.log10(np.maximum(pw, floor) / ref)
            vmin, vmax = -10.0, 10.0
            span_txt = "按频率归一（中位数，±10 dB）"
        else:
            top = float(np.nanmax(pw)) if pw.size else 0.0
            if not np.isfinite(top) or top <= 0:
                top = 1.0
            db = 10.0 * np.log10(np.maximum(pw, top * 1e-8))
            vmax = float(np.nanmax(db))
            vmin = vmax - self.WAV_DB
            span_txt = f"{self.WAV_DB:.0f} dB"
        db = np.nan_to_num(db, nan=vmin, posinf=vmax, neginf=vmin)

        im = ax.pcolormesh(tt, ff, db, shading="auto", cmap="magma",
                           vmin=vmin, vmax=vmax)
        ax.set_yscale("log")
        ax.set_xlim(0, float(tt[-1]) if tt.size > 1 else 1.0)
        ax.set_xlabel("时间 (s)", fontsize=8.5)
        ax.set_ylabel("频率 (Hz)", fontsize=8.5)
        extra = f"，已抽稀 ×{step}" if step > 1 else ""
        ax.set_title(f"小波尺度图 — {self.wav_kind_var.get()} ／ {label}"
                     f"（{f_lo:.4g}~{f_hi:.4g} Hz，{span_txt}{extra}）",
                     fontsize=9, color="#444444")
        ax.grid(False)

        # ---- 色标：subplots_adjust 不管它，位置由 _place_cbar 负责 ----
        if self._cbar_ax is not None:
            try:
                self._cbar_ax.remove()
            except (ValueError, AttributeError):
                pass
            self._cbar_ax = None
        try:
            self._cbar_ax = self.fig.add_axes([0.91, 0.2, 0.011, 0.5])
            cb = self.fig.colorbar(im, cax=self._cbar_ax)
            cb.set_label("相对功率 (dB)", fontsize=8)
            cb.ax.tick_params(labelsize=7)
        except Exception:                       # noqa: BLE001
            self._cbar_ax = None
        self._place_cbar()

    def _apply_wdenoise(self):
        """把勾选通道换成 wdenoise(...) 表达式（和「应用滤波」同一套行管理）。"""
        env, _t = self._get_env()
        if env is None:
            self.status_var.set("没有可用数据，请先在主窗口打开文件")
            return
        chans = [c for c, v in self._filt_chans.items() if v.get()]
        if not chans:
            self.status_var.set("请先在上面的「通道」里勾选要降噪的轴")
            return
        try:
            lvl = int(self.wav_level_var.get())
        except (ValueError, tk.TclError):
            lvl = 3
        base = self.wav_base_var.get() or "db4"
        mode = "hard" if str(self.wav_thr_var.get()).startswith("硬") \
            else "soft"
        lines = [(f'wdenoise({c}, {lvl}, "{base}", "{mode}")', c)
                 for c in chans]
        self._commit_lines(lines)

        notes = []
        for text, c in lines:
            try:
                with np.errstate(all="ignore"):
                    y = np.atleast_1d(
                        np.asarray(eval_expr(text, env), dtype=float))
            except Exception:                   # noqa: BLE001
                continue
            r0, r1 = _ac_rms(env[c]), _ac_rms(y)
            if r0 > 0 and np.isfinite(r1):
                tag = "降" if r1 <= r0 else "升"
                notes.append(f"{c} {r0:.4g}→{r1:.4g}"
                             f"（{tag}{abs(1 - r1 / r0) * 100:.0f}%）")
        self.status_var.set(
            f"已做 {lvl} 层 {base} 小波降噪（{self.wav_thr_var.get()}）；"
            "交流RMS：" + ("  ".join(notes) if notes else "—")
            + "；表达式已写入输入框，层数/基可直接改")

    # ---------------- 轴噪声滤波 ----------------

    def _set_expr_text(self, lines):
        self.expr_text.delete("1.0", tk.END)
        self.expr_text.insert("1.0", "\n".join(lines))

    def _strip_filter_lines(self):
        """把上次「应用滤波」生成的表达式行挑掉，返回剩下的行。"""
        old = {e for e, _ in self._filt_lines}
        return [ln.strip()
                for ln in self.expr_text.get("1.0", tk.END).splitlines()
                if ln.strip() and ln.strip() not in old]

    def _apply_filter(self):
        """按「滤波链」生成表达式，写进输入框并重画。

        滤波链 = 之前「加入滤波链」/「峰→陷波入链」逐条攒下的多路滤波器。
        「应用滤波」时如果频率框里还填着内容，会先把当前这一行也加进链，
        所以：只填一排点一次 = 老用法；分号填多个 / 分几次加 = 多频段。
        """
        env, _title = self._get_env()
        if env is None:
            self.status_var.set("没有可用数据，请先在主窗口打开文件")
            return
        chans = [c for c, v in self._filt_chans.items() if v.get()]
        if not chans:
            self.status_var.set("请先勾选要滤波的通道")
            return
        fs = self._resolve_fs(env.get("t"))
        if not fs:
            self.status_var.set("没能从时间列估算出采样率，请在 fs 框里手工填一个")
            return
        kind = self.filt_kind_var.get()
        try:
            order = int(self.order_var.get())
        except (ValueError, tk.TclError):
            order = 4
        # 频率框空 = 只用链里已有的；填了才解析（分号可填多处）
        bands = []
        if str(self.freq_var.get() or "").strip():
            try:
                bands = _parse_bands(self.freq_var.get(), fs / 2.0, kind)
            except ValueError as e:
                self.status_var.set(f"频率填得不对：{e}")
                return
        if bands:
            self._chain_append(kind, bands, order, chans)
        if not self._chain:
            self.status_var.set("先在「频率」框填截止频率（分号可填多处），"
                                "或从右边峰表「峰→陷波入链」")
            return
        self._run_chain(env, chans, fs)

    def _chain_append(self, kind, bands, order, chans):
        """往滤波链里加一路（一模一样的一路不重复加）。"""
        chans = tuple(chans)
        key = (kind, tuple(round(b[0], 6) for b in bands),
               tuple(round(b[1], 6) for b in bands), int(order), chans)
        for it in self._chain:
            if it["key"] == key:
                return False
        self._chain.append({"key": key, "kind": kind, "bands": list(bands),
                            "order": int(order), "chans": list(chans)})
        self._chain_refresh()
        return True

    def _commit_lines(self, lines):
        """把生成好的 (表达式, 通道) 行写进输入框并重画。

        「应用滤波」「小波降噪」共用：先摘掉上一次生成的同类行，再换成这次的，
        这样连点几次不会越堆越多。
        """
        self._snapshot()
        self._set_expr_text(self._strip_filter_lines() + [t for t, _ in lines])
        self._filt_lines = lines
        self.plot()

    def _run_chain(self, env, chans, fs):
        """把整条链嵌套成表达式写进输入框，并逐通道报降噪效果。"""
        lines = []
        for c in chans:
            hits = [it for it in self._chain if c in it["chans"]]
            if not hits:
                continue
            expr = c
            for it in hits:
                for (lo, hi) in it["bands"]:
                    expr = _filter_expr(it["kind"], expr, lo, hi, it["order"])
            lines.append((expr, c))
        if not lines:
            self.status_var.set(
                "滤波链里的通道和当前勾选的对不上：重新勾选通道再点「应用滤波」")
            return

        self._commit_lines(lines)

        # 把每路的降噪效果也报出来。RMS 一律用去直流后的（ac_rms）——
        # az 常年停在 -2000 附近，带直流的 RMS 会被偏置吃掉，看不出变化
        notes = []
        for text, c in lines:
            try:
                with np.errstate(all="ignore"):
                    y = np.atleast_1d(
                        np.asarray(eval_expr(text, env), dtype=float))
            except Exception:                   # noqa: BLE001
                continue
            r0, r1 = _ac_rms(env[c]), _ac_rms(y)
            if r0 > 0 and np.isfinite(r1):
                tag = "降" if r1 <= r0 else "升"
                notes.append(f"{c} {r0:.4g}→{r1:.4g}"
                             f"（{tag}{abs(1 - r1 / r0) * 100:.0f}%）")
        chain_txt = "  ＋  ".join(self._chain_label(it) for it in self._chain)
        eng = "scipy IIR 零相位" if _signal() is not None else "FFT 频域"
        self.status_var.set(
            f"已应用 {len(self._chain)} 路滤波：{chain_txt}"
            f"（fs={fs:.2f}，{eng}）  交流RMS："
            + ("  ".join(notes) if notes else "—")
            + "；表达式已写入输入框，可直接改参数")

    def _chain_label(self, it):
        """链列表 / 状态行里显示的一路滤波。"""
        kind, bands = it["kind"], it["bands"]

        def one(lo, hi):
            if kind == "低通":
                return f"≤{_num(hi)}Hz"
            if kind == "高通":
                return f"≥{_num(lo)}Hz"
            return f"{_num(lo)}~{_num(hi)}Hz"

        band = " + ".join(one(lo, hi) for lo, hi in bands)
        if len(it["chans"]) == len(self._filt_chans):
            who = "全部轴"
        else:
            who = " ".join(it["chans"])
        return f"{kind} {band} → {who}"

    def _chain_refresh(self):
        """按 self._chain 重画链列表（内容没变就不动，免得闪烁）。"""
        txt = [self._chain_label(it) for it in self._chain]
        if txt == self._chain_txt:
            return
        self._chain_txt = txt
        lb = getattr(self, "chain_list", None)
        if lb is None:
            return
        lb.delete(0, tk.END)
        for s in txt or ["（空：填好上面的类型/频率，点「加入滤波链」）"]:
            lb.insert(tk.END, s)

    def _chain_add_row(self):
        """把上面这一行（类型 + 频率）加进滤波链，先不应用。"""
        env, _t = self._get_env()
        if env is None:
            self.status_var.set("没有可用数据")
            return
        chans = [c for c, v in self._filt_chans.items() if v.get()]
        if not chans:
            self.status_var.set("请先勾选要滤波的通道")
            return
        fs = self._resolve_fs(env.get("t"))
        if not fs:
            self.status_var.set("没能从时间列估算出采样率，请在 fs 框里手工填一个")
            return
        kind = self.filt_kind_var.get()
        try:
            order = int(self.order_var.get())
        except (ValueError, tk.TclError):
            order = 4
        try:
            bands = _parse_bands(self.freq_var.get(), fs / 2.0, kind)
        except ValueError as e:
            self.status_var.set(f"频率填得不对：{e}")
            return
        if not bands:
            self.status_var.set("先在「频率」框填截止频率（分号可填多处），"
                                "或从右边峰表「峰→陷波入链」")
            return
        self._chain_append(kind, bands, order, chans)
        self.status_var.set(
            f"已加入滤波链：{self._chain_label(self._chain[-1])}"
            f"（链上现有 {len(self._chain)} 路）；点「应用滤波」生效")

    def _on_chain_wheel(self, event):
        """链列表里滚鼠标滚轮。"""
        try:
            self.chain_list.yview_scroll(-int(event.delta) // 120, "units")
        except (tk.TclError, ValueError, ZeroDivisionError):
            pass
        return "break"

    def _chain_remove(self):
        """删掉链列表里选中的几路。"""
        lb = getattr(self, "chain_list", None)
        if lb is None:
            return
        sel = [int(i) for i in lb.curselection()]
        if not sel:
            self.status_var.set("先在滤波链里选中要删的一路")
            return
        for i in sorted(sel, reverse=True):
            if 0 <= i < len(self._chain):
                self._chain.pop(i)
        self._chain_refresh()
        self.status_var.set(f"已删掉 {len(sel)} 路，链上还剩 {len(self._chain)} 路")

    def _chain_clear(self):
        """清空整条链（表达式里已经写进去的滤波行不动）。"""
        if not self._chain:
            self.status_var.set("滤波链已经是空的")
            return
        self._chain = []
        self._chain_refresh()
        self.status_var.set("滤波链已清空（输入框里的表达式要另点「清除滤波」删）")

    def _clear_filter(self):
        """删掉「应用滤波」生成的表达式行（手写的表达式保留）。"""
        if not self._filt_lines:
            self.status_var.set("当前没有「应用滤波」生成的表达式")
            return
        self._snapshot()
        self._set_expr_text(self._strip_filter_lines())
        self._filt_lines = []
        self.plot()
        self.status_var.set("已删掉滤波生成的表达式，其他表达式保留")

    def _refresh_peaks_click(self):
        env, _title = self._get_env()
        self._refresh_peaks(env)
        self.status_var.set("主峰已刷新")

    def _peak_channels(self, env=None):
        """主峰栏能选的通道：本文件实有的 IMU 轴；没有就单通道 raw。"""
        out = []
        for c in self.viewer.calc_vars():
            if env is None or c in env:
                out.append(c)
        return out

    def _peak_channel(self, env=None):
        """当前该看哪个通道：下拉选的优先，否则取表达式里出现的第一个轴。"""
        chans = self._peak_channels(env)
        if not chans:
            return ""
        try:
            cur = self.peak_ch_var.get()
        except (AttributeError, tk.TclError):
            cur = ""
        if cur in chans:
            return cur
        try:
            expr = self.expr_text.get("1.0", "end-1c")
        except (AttributeError, tk.TclError):
            expr = ""
        for c in chans:
            if re.search(r"\b%s\b" % re.escape(c), expr):
                return c
        return chans[0]

    def _peak_slice(self, env, ch):
        """取这个通道的样本 + 一句范围说明。

        选区已经在 `_get_env` 里切好了，这里只负责把「切了多长」写出来，
        免得勾了「只算选中时段」却看不出到底用了哪一段。
        """
        x = np.asarray(env.get(ch), dtype=float)
        sv = getattr(self, "sel_only_var", None)
        if sv is not None and sv.get():
            sel = getattr(self.viewer, "sel_time", None)
            if sel is not None and x.size:
                return x, f"选中 {(sel[1] - sel[0]) * 1000:.1f} ms / {x.size} 点"
        return x, ""

    def _refresh_peaks(self, env=None):
        """刷新右侧「主峰」栏：只算当前通道，列它最强的 5 个峰。

        和以前不一样：不再把所有通道混在一张表里（一路占三行，五路就把
        3 行的框撑爆了），也不再抄频谱页的结果 —— 这一栏要跟着
        「当前通道 + 波形页选区」走，现算才准。
        """
        if env is None:
            env, _t = self._get_env()
        if env is None:
            return
        chans = self._peak_channels(env)
        if not chans:
            self._peaks = []
            self._fill_peak_tree([])
            return
        try:
            self.peak_ch_combo.configure(values=chans)
        except tk.TclError:
            pass
        ch = self._peak_channel(env)
        try:
            self.peak_ch_var.set(ch)
        except tk.TclError:
            pass

        x, note = self._peak_slice(env, ch)
        fs = self._resolve_fs(env.get("t"))
        items = []
        if fs and x.size >= 16:
            f, amp = _amplitude_spectrum(x, fs, "汉宁", "mean")
            dfm = float(f[1] - f[0]) if f.size > 1 else 1.0
            pw = amp ** 2
            for j in _find_peaks(f, amp, k=PEAK_COUNT, df=dfm):
                items.append((ch, float(f[j]), _peak_share(f, pw, j, dfm), dfm))

        # 挨得很近的几个峰（块边界 / 窗泄漏造成的）合并成一个，
        # 只留能量最大的那个，否则同一个峰能在表里占两三行
        merged = []
        for lab, fq, sh, dfm in sorted(items, key=lambda it: it[2],
                                       reverse=True):
            tol = max(2.0, 3.0 * dfm)
            if any(abs(fq - f2) <= tol for _l, f2, _s, _d in merged):
                continue
            merged.append((lab, fq, sh, dfm))
        self._peaks = merged[:PEAK_COUNT]
        self._fill_peak_tree(self._peaks)

        # 标题下面那行小字：范围 + 分辨率
        bits = [ch]
        bits.append(note if note else f"整块 {x.size} 点")
        if fs:
            bits.append(f"fs {fs:.0f} Hz")
            if self._peaks:
                bits.append(f"df {self._peaks[0][3]:.2f} Hz")
        else:
            bits.append("没有时间列 → 手动填 fs")
        try:
            self.peak_scope_lbl.configure(text="　".join(bits))
        except tk.TclError:
            pass
        self._pk_tip.text = (
            "点一行把它的频率填进「频率」框（陷波会自动带带宽）；\n"
            "要一次滤好几个峰，点下面的「峰→陷波入链」。\n"
            "能量 % = 该峰附近占总能量的比例。\n"
            "想让频率分辨率更细：去波形页框更长的一段，"
            "或在频谱页选「本测点全部」。")

    def _fill_peak_tree(self, items):
        """把峰填进右侧表格；没有峰时给一行提示，别留一张空表。"""
        try:
            for iid in self.pk_tree.get_children():
                self.pk_tree.delete(iid)
        except tk.TclError:
            return
        if not items:
            self.pk_tree.insert("", "end", values=("", "（没找到明显主峰）", ""),
                                tags=("odd",))
            self._peaks_txt = []
            return
        txt = []
        for i, (_lab, fq, sh, _df) in enumerate(items, 1):
            tags = ("odd",) if i % 2 == 0 else ()
            self.pk_tree.insert("", "end", iid=str(i - 1),
                                values=(i, f"{fq:.2f}", f"{sh:.1f}"),
                                tags=tags)
            txt.append((fq, sh))
        self._peaks_txt = txt

    def _peak_sel_index(self):
        """表格里选中的是第几个峰；没选中返回 -1。"""
        try:
            sel = self.pk_tree.selection()
        except tk.TclError:
            return -1
        if not sel:
            return -1
        try:
            return int(sel[0])
        except (TypeError, ValueError):
            return -1

    def _on_peak_pick(self, _event=None):
        i = self._peak_sel_index()
        if not (0 <= i < len(self._peaks)):
            return
        lab, fq, sh, dfm = self._peaks[i]
        # 默认陷多宽：±3 个频率分辨率，但不窄于 ±3 Hz（噪声常常是一小片而不是
        # 一根线，挖太窄会剩一截），也不超过峰频率的 10%（低频峰别越界）
        half = min(max(3.0, 3.0 * dfm), max(1.5, 0.1 * fq))
        if self.filt_kind_var.get() in ("低通", "高通"):
            self.freq_var.set(_num(fq))
        else:
            self.freq_var.set(f"{_num(fq - half)},{_num(fq + half)}")
        self.status_var.set(
            f"已填入 {lab} 的主峰 {fq:.2f} Hz（能量占比 {sh:.1f}%）；"
            f"当前类型「{self.filt_kind_var.get()}」，确认后点「应用滤波」。"
            f"想多个峰一起滤，改点「峰→陷波入链」")

    def _peak_to_notch(self):
        """把峰表里选中的主峰直接作为「陷波」加进滤波链。

        几个峰挨个点一遍这个按钮，最后「应用滤波」一次成型，
        不用手工往频率框里抄频率。
        """
        i = self._peak_sel_index()
        if not (0 <= i < len(self._peaks)):
            self.status_var.set("先在右边「主峰」栏里选中一行")
            return
        lab, fq, sh, dfm = self._peaks[i]
        # 带宽同「点峰表填入」的规则：±3 个频率分辨率，窄不过 ±3 Hz（噪声常常
        # 是一小片而不是一根线），宽不过峰频率的 10%
        half = min(max(3.0, 3.0 * dfm), max(1.5, 0.1 * fq))
        chans = [c for c, v in self._filt_chans.items() if v.get()]
        if not chans:
            self.status_var.set("请先勾选要滤波的通道（决定这几路陷波加在哪些轴上）")
            return
        half = min(max(3.0, 3.0 * dfm), max(1.5, 0.1 * fq))
        lo, hi = fq - half, fq + half
        if lo <= 0:                       # 极低频的峰：f0-pad 不能翻到负值
            lo, hi = 1e-9, min(2.0 * half, 0.45 * fq * 2)
        added = self._chain_append("陷波", [(lo, hi)], 4, chans)
        self.status_var.set(
            (f"已把 {lab} 的 {fq:.2f} Hz（能量占比 {sh:.1f}%）作为陷波加入链，"
             if added else
             f"{lab} 的 {fq:.2f} Hz 链上已经有了（通道和带宽一样，没重复加）：")
            + f"带宽 ±{half:.2f} Hz；链上现有 {len(self._chain)} 路，"
              f"继续点别的峰，或点「应用滤波」")

    # ---------------- 对消诊断 ----------------

    def cancel_diag(self):
        """看「自动对消」在每块上到底找到了什么线。

        自动模式最怕「悄悄乱减」，所以把判断依据摆出来：每根线的频率、
        峰/谱底比值、幅值，以及**减掉它以后基线 σ 降多少**。
        再扫前 N 块，看这个频率漂不漂 —— 漂得厉害就说明固定频率去减迟早跑偏，
        该用 autocancel 而不是写死 125 / 250。
        """
        old = getattr(self, "_canc_dlg", None)
        if old is not None and old.winfo_exists():
            old.deiconify()
            old.lift()
            old.focus_set()
            return
        env, _t = self._get_env()
        if env is None:
            messagebox.showinfo("提示", "没有可用数据", parent=self)
            return

        dlg = tk.Toplevel(self)
        self._canc_dlg = dlg
        dlg.title("对消诊断：自动找到了哪几根线")
        dlg.transient(self)
        dlg.configure(bg="#f5f5f5")
        dlg.geometry("680x440+150+130")

        F = ("Microsoft YaHei", 9)
        top = tk.Frame(dlg, bg="#f5f5f5")
        top.pack(fill=tk.X, padx=12, pady=(10, 2))
        tk.Label(top, text="通道：", bg="#f5f5f5", font=F).pack(side=tk.LEFT)
        chans = self._peak_channels(env) or []
        v_ch = tk.StringVar(value=self._peak_channel(env)
                            or (chans[0] if chans else ""))
        ttk.Combobox(top, textvariable=v_ch, values=chans, width=7,
                     state="readonly").pack(side=tk.LEFT, padx=(2, 10))

        v_nmax = tk.StringVar(value=str(AUTO_MAX))
        tk.Label(top, text="最多", bg="#f5f5f5", font=F).pack(side=tk.LEFT)
        ttk.Entry(top, textvariable=v_nmax, width=3).pack(side=tk.LEFT, padx=2)
        tk.Label(top, text="根　峰/谱底 ≥", bg="#f5f5f5", font=F).pack(side=tk.LEFT)
        v_ratio = tk.StringVar(value=f"{AUTO_MIN_RATIO:g}")
        ttk.Entry(top, textvariable=v_ratio, width=4).pack(side=tk.LEFT, padx=2)

        box = tk.Frame(dlg, bg="#f5f5f5")
        box.pack(fill=tk.BOTH, expand=True, padx=12, pady=(6, 2))
        tv = ttk.Treeview(box, show="headings", height=8,
                          columns=("i", "f", "ratio", "amp", "sig"))
        for c, txt, w, anchor in (
                ("i", "#", 36, "center"), ("f", "频率 Hz", 96, "e"),
                ("ratio", "峰/谱底", 76, "e"), ("amp", "幅值 ADC", 96, "e"),
                ("sig", "减完基线 σ", 110, "e")):
            tv.heading(c, text=txt)
            tv.column(c, width=w, anchor=anchor, stretch=True)
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb = ttk.Scrollbar(box, orient="vertical", command=tv.yview)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.configure(yscrollcommand=sb.set)

        info = tk.Label(dlg, text="", bg="#f5f5f5", foreground="#555555",
                        font=("Microsoft YaHei", 8), anchor="w",
                        justify="left", wraplength=640)
        info.pack(fill=tk.X, padx=12, pady=(4, 2))

        bot = tk.Frame(dlg, bg="#f5f5f5")
        bot.pack(fill=tk.X, padx=12, pady=(2, 10))
        v_scan = tk.StringVar(value="20")
        ttk.Button(bot, text="重算", style="GV.TButton",
                   command=lambda: _fill()).pack(side=tk.LEFT)
        ttk.Button(bot, text="扫前", style="GV.TButton",
                   command=lambda: _scan()).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Entry(bot, textvariable=v_scan, width=4).pack(side=tk.LEFT, padx=2)
        tk.Label(bot, text="块看频率漂移", bg="#f5f5f5", font=F).pack(side=tk.LEFT)
        ttk.Button(bot, text="关闭", style="GV.TButton",
                   command=dlg.destroy).pack(side=tk.RIGHT)

        def _pars():
            try:
                nmax = max(1, int(round(float(v_nmax.get()))))
            except (TypeError, ValueError, tk.TclError):
                nmax = AUTO_MAX
            try:
                ratio = float(v_ratio.get())
            except (TypeError, ValueError, tk.TclError):
                ratio = AUTO_MIN_RATIO
            return nmax, max(1.0, ratio)

        def _fill():
            tv.delete(*tv.get_children())
            env2, _ = self._get_env()
            if env2 is None:
                info.configure(text="没有数据")
                return
            ch = v_ch.get() or self._peak_channel(env2)
            x = env2.get(ch) if ch else None
            fs = self._resolve_fs(env2.get("t"))
            if x is None or not fs:
                info.configure(text="这个通道没有数据，或者估不出采样率")
                return
            x = np.asarray(x, dtype=float)
            win = self._fit_window_for(x.size)
            fidx = np.arange(win[0], win[1]) if win else None
            # 基线 σ：就在拟合段上量（没指定拟合段就量开头 75%）
            base_sel = fidx if fidx is not None else \
                np.arange(_guard_points(x.size))
            sd0 = float(np.std(x[base_sel]))
            nmax, ratio = _pars()
            lines = auto_lines(x, fs, n_max=nmax, min_ratio=ratio,
                               fit_idx=fidx)
            y, sd = x, sd0
            for k, (f0, r, a) in enumerate(lines, 1):
                y = cancel_line(y, f0, fs, fit_idx=fidx)
                sd = float(np.std(y[base_sel]))
                tv.insert("", "end", values=(k, f"{f0:.2f}", f"{r:.0f}",
                                             f"{a:.0f}", f"{sd:.1f}"))
            head = (f"{ch}　找到 {len(lines)} 根　fs {fs:.0f} Hz　"
                    f"基线 σ {sd0:.1f} → {sd:.1f}（-{100 * (1 - sd / sd0):.0f}%）"
                    if sd0 > 0 else f"{ch}　基线全平，没什么可减的")
            if win:
                head = (f"{ch}　拟合段 {win[0]}–{win[1]} 点　" + head)
            if not lines:
                head = (f"{ch}　没有明显高于谱底的线（判据 ≥ {ratio:g}）——"
                        f"这根轴不用对消，硬减只会伤信号")
            info.configure(text=head)

        def _scan():
            nmax, ratio = _pars()
            try:
                trim = int(self.trim_var.get())
            except (tk.TclError, ValueError):
                trim = 0
            try:
                keep = int(getattr(self, "cut_var", None).get())
            except (tk.TclError, ValueError, AttributeError):
                keep = 0
            log = getattr(self.winfo_toplevel(), "log", None)
            if log is None:
                info.configure(text="没有打开文件")
                return
            try:
                n = max(1, min(int(round(float(v_scan.get()))), log.n_blocks))
            except (TypeError, ValueError, tk.TclError):
                n = 20
            ch = v_ch.get()
            info.configure(text=f"扫描前 {n} 块…")
            dlg.update_idletasks()
            freq, hit = [], 0
            for i in range(n):
                try:
                    strain, imu = log.load_block(i)
                except Exception:            # noqa: BLE001
                    continue
                if ch == "raw" and len(strain):
                    sig = np.asarray(strain[:, 2], dtype=float)
                    tcol = np.asarray(strain[:, 1], dtype=float)
                elif len(imu) and ch in IMU_CHANNELS:
                    sig = np.asarray(imu[:, IMU_COL0 + IMU_CHANNELS.index(ch)],
                                     dtype=float)
                    tcol = np.asarray(imu[:, 1], dtype=float)
                else:
                    continue
                fs2 = _estimate_fs(tcol)
                fidx = None
                if not self._metric_win_on():
                    w = _fit_window(int(np.asarray(sig).size), trim, keep)
                    if w is not None:
                        fidx = np.arange(w[0], w[1])
                for f0, _r, _a in auto_lines(sig, fs2, n_max=nmax,
                                             min_ratio=ratio, fit_idx=fidx):
                    freq.append(f0)
                    hit += 1
            if not freq:
                info.configure(text=f"扫了 {n} 块，一根线都没找到 —— "
                                    f"这批数据可能本来就没有窄带干扰")
                return
            # 同一根线在不同块上会估成 249.4 / 250.0，直接按整数分组会劈成
            # 「249 Hz ×6 / 250 Hz ×13」两簇，看着像两根线。按频率聚类。
            clusters = []
            for f0 in sorted(freq):
                if clusters and f0 - clusters[-1][-1] <= SCAN_MERGE_HZ:
                    clusters[-1].append(f0)
                else:
                    clusters.append([f0])
            clusters.sort(key=len, reverse=True)
            parts = []
            for v in clusters[:6]:
                c = sum(v) / len(v)
                if len(v) == 1:
                    parts.append(f"{c:.0f} Hz ×1")
                elif max(v) - min(v) < 0.15:
                    parts.append(f"{c:.0f} Hz ×{len(v)}")
                else:
                    parts.append(f"{c:.0f} Hz ×{len(v)}"
                                 f"（{min(v):.1f}–{max(v):.1f}）")
            info.configure(text=f"扫 {n} 块，共找到 {hit} 根："
                                + "　".join(parts)
                                + "　（×N = 出现在几块里，括号是估到的频率范围）")

        _fill()
        dlg.after(120, dlg.lift)

    def export_csv(self):
        env, title = self._get_env()
        if env is None:
            messagebox.showinfo("提示", "没有可用数据", parent=self)
            return
        exprs = [ln.strip() for ln in self.expr_text.get("1.0", tk.END).splitlines()
                 if ln.strip()]
        if not exprs:
            messagebox.showinfo("提示", "请先输入表达式", parent=self)
            return

        cols, names = [], []
        for expr in exprs:
            try:
                with np.errstate(all="ignore"):
                    arr = np.atleast_1d(
                        np.asarray(eval_expr(expr, env), dtype=float))
            except Exception:           # noqa: BLE001
                continue
            if arr.size == 1:
                arr = np.full(len(env["idx"]), float(arr[0]))
            if arr.size != len(env["idx"]):
                continue
            cols.append(arr)
            names.append(expr)

        if not cols:
            messagebox.showerror("错误", "没有可导出的有效表达式结果",
                                 parent=self)
            return

        path = filedialog.asksaveasfilename(
            parent=self, title="导出计算结果", defaultextension=".csv",
            initialfile="IMU计算结果.csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        data = np.column_stack([env["idx"]] + cols)
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow([title])
                w.writerow(["点序号"] + names)
                for row in data:
                    w.writerow([f"{row[0]:.0f}"] + [f"{v:.6g}" for v in row[1:]])
        except OSError as e:
            messagebox.showerror("错误", f"导出失败：\n{e}", parent=self)
            return
        messagebox.showinfo("完成", f"已导出到：\n{path}", parent=self)


# ============================================================
# 3.5 频谱分析（嵌在「频谱」标签页里）
# ============================================================

def _flat_top(n):
    """平顶窗：主瓣宽、旁瓣低，单频幅值读数最准（量干扰幅值用它）。"""
    n = max(2, int(n))
    k = np.arange(n, dtype=float)
    a = (0.21557895, 0.41663158, 0.277263158,
         0.083578947, 0.006947368)
    m = max(1, n - 1)
    return (a[0]
            - a[1] * np.cos(2 * np.pi * k / m)
            + a[2] * np.cos(4 * np.pi * k / m)
            - a[3] * np.cos(6 * np.pi * k / m)
            + a[4] * np.cos(8 * np.pi * k / m))


_SPEC_WINDOWS = {
    "汉宁": np.hanning,
    "汉明": np.hamming,
    "布莱克曼": np.blackman,
    "矩形": lambda n: np.ones(max(2, int(n))),
}


def _get_window(name, n):
    n = max(2, int(n))
    if name == "平顶":
        return _flat_top(n)
    return _SPEC_WINDOWS.get(name, np.hanning)(n)


def _detrend(x, mode):
    """去趋势：mean=只减均值，linear=减一条最小二乘直线，none=原样。"""
    x = np.asarray(x, dtype=float)
    if x.size == 0:
        return x
    if mode == "none":
        return x
    if mode == "linear" and x.size >= 3:
        i = np.arange(x.size, dtype=float)
        a, b = np.polyfit(i, x, 1)
        return x - (a * i + b)
    return x - np.mean(x)


FS_MODE_TOL = 3.0        # 内点判据：间隔 <= 众数 × 这个倍数才算正常采样


def _fs_interval_mode(d, quantum=1e-6):
    """逐点间隔的众数（秒）。

    时间戳量化到 µs（有的固件只到 ms），先按 quantum 归并再数出现次数，
    否则 0.0015 和 0.001501 会被当成两个不同的值，众数就散了。
    """
    d = np.asarray(d, dtype=float)
    if d.size == 0:
        return None
    q = np.rint(d / quantum).astype(np.int64)
    vals, counts = np.unique(q, return_counts=True)
    if vals.size == 0:
        return None
    m = float(vals[int(np.argmax(counts))]) * quantum
    return m if m > 0 else None


def _estimate_fs(t):
    """从时间列（imu_time / t_s）估采样率（Hz）—— 按「点间隔的众数」定基准。

    为什么不直接 1/众数：定时器本身是量化的。实测 imu_time 的相邻间隔在
    **1.2 ms / 1.5 ms 之间交替**（还有 0.3 ms、2.1 ms 的零星值），
    众数落在 1.5 ms → 666.67 Hz，而真实平均速率是 698 Hz，差 4.5%。
    所以分三步：

      1. 先求间隔众数 m —— 它代表「正常一次采样有多长」，不受个别抖动影响；
      2. 拿 m 当基准，把 > 3m 的间隔当丢包 / 多块拼接造成的跳变剔掉；
      3. 剩下的内点用「内点个数 / 内点总时长」求平均速率。

    这样既不像「取某一个间隔」那样被单点抖动带偏，也不像「整段总跨度」
    那样被一次丢包带偏。点数太少（< 4 个间隔）时众数没意义，退回总跨度。
    """
    t = np.asarray(t, dtype=float) if t is not None else np.empty(0)
    t = t[np.isfinite(t)]
    if t.size < 3:
        return None
    d = np.diff(t)
    d = d[d > 0]                     # 重复时间戳 / 倒序段先扔掉
    if d.size == 0:
        return None
    if d.size < 4:
        span = float(t[-1] - t[0])
        return (t.size - 1) / span if span > 0 else None

    m = _fs_interval_mode(d)
    if not m:
        return None
    keep = d[d <= FS_MODE_TOL * m]
    if keep.size < 2:
        keep = d
    span = float(keep.sum())
    if span <= 0:
        return None
    fs = keep.size / span
    return fs if fs > 0 else None


def _amplitude_spectrum(x, fs, win_name, detrend_mode):
    """单边幅值谱：峰值处读数 ≈ 该频率分量的原始幅值（raw 单位）。"""
    n = len(x)
    w = _get_window(win_name, n)
    xw = _detrend(x, detrend_mode) * w
    spec = np.fft.rfft(xw)
    amp = 2.0 * np.abs(spec) / max(w.sum(), 1e-12)
    amp[0] *= 0.5                      # 直流不折半
    if n % 2 == 0:
        amp[-1] *= 0.5                 # 奈奎斯特点也不折半
    f = np.fft.rfftfreq(n, d=1.0 / fs)
    return f, amp


def _welch_psd(x, fs, win_name, detrend_mode, seg):
    """Welch 功率谱密度（raw²/Hz）：分段加窗、50% 重叠、逐段平均。

    分段平均能把噪声本底压平，比单次 FFT 更容易看出"噪声能量集中在哪"。
    """
    n = len(x)
    seg = int(min(max(16, seg), n))
    step = max(1, seg // 2)
    starts = list(range(0, n - seg + 1, step)) or [0]
    w = _get_window(win_name, seg)
    u = float(np.sum(w ** 2)) or 1e-12
    acc = np.zeros(seg // 2 + 1, dtype=float)
    for s in starts:
        xs = _detrend(x[s:s + seg], detrend_mode) * w
        acc += np.abs(np.fft.rfft(xs)) ** 2
    p = acc / (len(starts) * fs * u)
    if seg % 2 == 0:
        p[1:-1] *= 2.0
    else:
        p[1:] *= 2.0
    f = np.fft.rfftfreq(seg, d=1.0 / fs)
    return f, p


def _stft(x, fs, win_name, detrend_mode, seg):
    """短时傅里叶：返回 (频率, 时间中心, dB 矩阵)，看干扰是持续的还是一阵一阵。"""
    n = len(x)
    seg = int(min(max(16, seg), n))
    step = max(1, seg // 2)
    w = _get_window(win_name, seg)
    u = float(np.sum(w ** 2)) or 1e-12
    cols, times = [], []
    for s in range(0, n - seg + 1, step):
        xs = _detrend(x[s:s + seg], detrend_mode) * w
        p = np.abs(np.fft.rfft(xs)) ** 2 / (fs * u)
        if seg % 2 == 0:
            p[1:-1] *= 2.0
        else:
            p[1:] *= 2.0
        cols.append(10 * np.log10(np.maximum(p, 1e-20)))
        times.append((s + seg / 2) / fs)
    if not cols:
        return np.zeros(1), np.zeros(1), np.zeros((1, 1))
    return (np.fft.rfftfreq(seg, d=1.0 / fs), np.asarray(times),
            np.column_stack(cols))


def _find_peaks(f, y, k=4, df=None, fmin=0.5):
    """找谱峰：局部极大值里按幅值取前 k 个，峰间至少隔 3 个分辨率单元。"""
    y = np.asarray(y, dtype=float)
    if y.size < 3:
        return []
    df = df or max(float(f[1] - f[0]) if f.size > 1 else 1.0, 1e-9)
    idx = np.where((y[1:-1] > y[:-2]) & (y[1:-1] >= y[2:]))[0] + 1
    idx = [i for i in idx if f[i] >= fmin]
    idx.sort(key=lambda i: y[i], reverse=True)
    out = []
    for i in idx:
        if all(abs(f[i] - f[j]) > 3 * df for j in out):
            out.append(i)
        if len(out) >= k:
            break
    return out


def _peak_share(f, pw, j, df):
    """主峰 j 附近占总能量的比例。

    带宽取 min(±max(2 Hz, 3 个分辨率), ±10% 峰频率)：固定成物理带宽，
    这样「当前块」和「本测点全部」两种范围算出来的占比才敢放在一起比
    （纯按 bin 数算的话，样本越长占比越虚高；块很短时也不能把半个频谱
    都算进一个峰的账上）。
    """
    f = np.asarray(f, dtype=float)
    pw = np.asarray(pw, dtype=float)
    f0 = float(f[j]) if j < f.size else 1.0
    hw = min(max(2.0, 3.0 * (df or 1.0)), max(1.5, 0.1 * abs(f0)))
    m = np.abs(f - f0) <= hw
    tot = float(pw.sum()) or 1.0
    return float(pw[m].sum()) / tot * 100.0


# ============================================================
# 4a. 拐点计算
# ============================================================
# 这条链路要和设备上真跑的两段拼起来看，顺序不能调：
#
#   固件 src/prtouch_v3.c  pres_tri_check()（决定什么时候停电机）
#       减前半段均值（PRES_BUF_MID = 32/64）→ 平方 → H(16 点均值)
#       → T(5 点钳位) → L(一阶 IIR) → 与阈值比
#
#   主机 prtouch_v3_wrapper.py  get_bst_time()（决定补多少 Z）
#       T(5 点钳位) → H(排序中间 1/3 均值) → L(默认关) → 归一化 0~1
#       → 旋转 -atan(Δ)*1.2 → 取最小值
#
# 数据来源：**「计算」页当前那条表达式算出来的数组的末尾 N 点**
# （N 默认 64 = 固件 PRES_BUF_LEN）。应变片通道不再单独喂进来 ——
# 那一路在设备端是实时去基线 + 平方过的，离线再拿它当输入，
# 等于把两步做了两遍。
#
# 参数默认值全部照抄固件 / 主机的现值，改一个就能看出它影响多少。

KNEE_DEFAULTS = {
    "base": 32,     # 基线点数 = 固件 PRES_BUF_MID（64 点缓冲的前一半）；
                    #   填 0 = 自动取「本次分析点数」的一半
    "t_win": 5,     # T 滤波窗口（固件 ned_tftr / 主机 cal_fter[0]，两边默认都是 5）
    "h_on": True,   # H 滤波（主机 cal_fter[1] 默认 1 = 开）
    "l_coef": 0.0,  # L 滤波系数（主机 cal_fter[2] 默认 0 = 关；
                    #   固件侧 pres_tri_fter[2] 默认 0.8，只影响停车时机）
    "rot": 1.2,     # 旋转过转系数（主机固定 1.2）
    "square": True,  # 平方（固件做了；计算页给的若是线性域数据，这里补上）
    "debase": True,  # 减基线（同上）
    "tail": 64,      # 只取计算页结果的末尾多少个点（= 固件 PRES_BUF_LEN）
}


def knee_pipeline(raw, base_n=0, t_win=5, h_on=True, l_coef=0.0, rot_k=1.2,
                  square=True, debase=True):
    """按固件 + 主机的同一套算法算拐点，返回各阶段的数组和索引。

    参数与返回值都是纯 numpy，不碰界面，方便单独跑数验证。
    返回 dict：
        raw   原始（表达式算出来的）序列
        pre   减基线 + 平方之后
        ftr   T/H/L 滤波之后
        norm  归一化 0~1
        rot   旋转去趋势之后（取最小值的对象）
        bst_indx  拐点索引（rot 的第一个最小值，= 固件 bst_indx）
        fst_indx  原始数据上的「继续创新极值」计数（= 固件 fre_bst_index）
        angle     实际旋转角（弧度，正 = 原曲线在上升）
        base      被减掉的基线值
    """
    x = np.asarray(raw, dtype=float).ravel()
    n = x.size
    out = {"raw": x, "pre": x, "ftr": x, "norm": x, "rot": x,
           "bst_indx": -1, "fst_indx": -1, "angle": 0.0, "base": 0.0}
    if n < 4:
        return out

    y = x.astype(float, copy=True)

    # 1) 去基线：前半段均值。固件是每来一个样本重算一次（滚动基线），
    #    离线只有一段数据，取整体前半段等价于「窗口最老的那一半」。
    m = int(base_n) if base_n and int(base_n) > 0 else n // 2
    m = max(1, min(m, n))
    base = float(np.mean(y[:m]))
    out["base"] = base
    if debase:
        y = y - base

    # 2) 平方：把「偏离基线的幅值」变成「功率」，极性与传感器接法无关
    if square:
        y = y * y
    out["pre"] = y.copy()

    # 3) T 滤波：窗口内挑与上一点最接近的那个样本（不是均值，是钳位去毛刺）。
    #    窗口**含当前点、并且往前看**，所以是非因果的，会整体把边沿往前拖。
    win = int(t_win or 0)
    if win > 0 and n >= 5:
        y[0] = float(np.sort(y[:5])[2])          # 首点取前 5 个的中位数
        for j in range(1, n - 2):                # 末两位不滤（照抄固件）
            seg = y[j:min(j + win, n)]
            if not seg.size:
                break
            k = int(np.argmin(np.abs(seg - y[j - 1])))
            y[j] = seg[k]

    # 4) H 滤波：排序后取中间 1/3 的均值当基线减掉 —— 抗尖峰的中位数近似
    if h_on:
        s = np.sort(y)
        lo, hi = int(n / 3), int(n * 2 / 3)
        if hi > lo:
            y = y - float(np.mean(s[lo:hi]))

    # 5) L 滤波：一阶 IIR。固件写的是 a*x + (1-a)*y_prev；
    #    主机 613 行写成 a*x + a*y_prev（两个系数都是 a），属笔误，
    #    这里按标准形式实现，a=0 时整条跳过。
    a = float(l_coef or 0.0)
    if 0.0 < a < 1.0:
        for j in range(1, n):
            y[j] = y[j] * a + y[j - 1] * (1.0 - a)
    out["ftr"] = y.copy()

    # 6) 归一化 0~1
    lo, hi = float(np.min(y)), float(np.max(y))
    z = (y - lo) / (hi - lo) if hi > lo else np.zeros_like(y)
    out["norm"] = z.copy()

    # 7) 旋转去趋势：把首尾连线转平，1.2 是过转系数（让谷更突出）。
    #    横轴 j/n 落在 0~1，所以角度只由归一化后的首尾差决定。
    ang = float(np.arctan((z[-1] - z[0]) / 1.0)) * float(rot_k or 0.0)
    sn, cs = np.sin(-ang), np.cos(-ang)
    xs = np.arange(n, dtype=float) / n
    out["rot"] = xs * sn + z * cs
    out["angle"] = ang

    # 8) 取谷：第一个最小值（= list.index(min(...)) 的语义）
    out["bst_indx"] = int(np.argmin(out["rot"]))

    # 9) 原始序列上的「还在创新极值」计数（固件 fre_bst_index）
    fi = out["bst_indx"]
    if x[0] > x[-1]:
        v = x[0]
        for i in range(out["bst_indx"], n):
            if x[i] < v:
                v = x[i]
            else:
                fi += 1
    else:
        v = x[0]
        for i in range(out["bst_indx"], n):
            if x[i] > v:
                v = x[i]
            else:
                fi += 1
    out["fst_indx"] = int(min(max(fi, 0), n - 1))
    return out


class KneePanel(tk.Frame):
    """拐点计算：拿「计算」页算出来的序列，按设备上真跑的那套算法算拐点。

    数据来源是「计算」页当前表达式的求值结果（通道、滤波、时段全都沿用
    计算页），只取它的**末尾 N 点**（默认 64，= 固件 PRES_BUF_LEN）——
    等价于固件冻结那一刻缓冲里剩下的那 64 个样本。

    两条链合并成一条（顺序固定，参数全可调，默认值 = 固件 + 主机的现值）::

        去基线(前 32 点) → 平方 → T(5 点钳位) → H(中间 1/3 均值)
        → L(一阶 IIR，默认关) → 归一化 → 旋转 -atan(Δ)*1.2 → 取最小值

    上图看「哪一步把波形变成了什么样」，下图看真正取谷的那条旋转曲线。
    """

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._res = {}
        self._src_note = ""
        self._plot_job = None
        self._last_size = (0, 0)
        self._build_toolbar()
        self._build_body()
        self.after(60, self.plot)

    # ---------------- 界面 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        row = tk.Frame(bar, background=BAR_BG)
        row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        self.follow_var = tk.BooleanVar(value=True)
        chk = ttk.Checkbutton(row, text="自动刷新（切数据就重算）",
                              variable=self.follow_var)
        chk.pack(side=tk.LEFT)
        ToolTip(chk,
                "勾着（默认）：主窗口换文件 / 换测点 / 翻采样时自动重算拐点。\n"
                "取消勾选后只有点「重算」才更新。")

        ttk.Button(row, text="重算", command=self.plot,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="恢复默认参数", command=self.reset_params,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="导出结果 CSV", command=self.export_csv,
                   style="GV.TButton").pack(side=tk.LEFT, padx=4)

        # ---- 参数 ----
        pbox = tk.LabelFrame(
            bar, background=BAR_BG, foreground="#444",
            font=("Microsoft YaHei", 9), bd=1, relief="groove",
            text=" 链路参数（默认值 = 固件 pres_tri_check + 主机 get_bst_time "
                 "的现值，悬停看每一项对应哪一步） ")
        pbox.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 4))

        row2 = tk.Frame(pbox, background=BAR_BG)
        row2.pack(side=tk.TOP, fill=tk.X, pady=(3, 2))

        self.base_var = tk.StringVar(value=str(KNEE_DEFAULTS["base"]))
        self.twin_var = tk.StringVar(value=str(KNEE_DEFAULTS["t_win"]))
        self.lcoef_var = tk.StringVar(value=str(KNEE_DEFAULTS["l_coef"]))
        self.rot_var = tk.StringVar(value=str(KNEE_DEFAULTS["rot"]))
        self.h_on_var = tk.BooleanVar(value=KNEE_DEFAULTS["h_on"])
        self.sq_on_var = tk.BooleanVar(value=KNEE_DEFAULTS["square"])
        self.debase_on_var = tk.BooleanVar(value=KNEE_DEFAULTS["debase"])

        def _lab(txt, tip=None):
            lb = tk.Label(row2, text=txt, background=BAR_BG,
                          font=("Microsoft YaHei", 9))
            lb.pack(side=tk.LEFT)
            if tip:
                ToolTip(lb, tip)
            return lb

        _lab("基线点数", "去基线用前多少个点求均值，填 0 = 自动取前半段。\n"
                        "固件 PRES_BUF_MID 就是缓冲长度的一半（32/64）。\n"
                        "这个基线是「接触之前的静默电平」，填大了会把接触段也算进去。")
        e = tk.Entry(row2, textvariable=self.base_var, width=5)
        e.pack(side=tk.LEFT, padx=(2, 10))
        e.bind("<Return>", lambda ev: self.plot())

        _lab("T 窗口", "T 滤波：窗口内挑「与上一点最接近」的样本，是钳位不是均值。\n"
                      "固件 ned_tftr / 主机 cal_fter[0] 默认都是 5；填 0 = 关闭。")
        e = tk.Entry(row2, textvariable=self.twin_var, width=4)
        e.pack(side=tk.LEFT, padx=(2, 10))
        e.bind("<Return>", lambda ev: self.plot())

        cb = ttk.Checkbutton(row2, text="H 去基线", variable=self.h_on_var)
        cb.pack(side=tk.LEFT, padx=(0, 8))
        ToolTip(cb, "H 滤波：排序后取中间 1/3 的均值减掉。\n"
                    "主机 cal_fter[1] 默认 1 = 开，这一步把平方后的「本底功率」扣掉。")

        _lab("L 系数", "L 滤波：一阶 IIR y=a*x+(1-a)*y_prev，0 = 关闭。\n"
                      "主机 cal_fter[2] 默认 0；固件侧的同一个参数默认 0.8。\n"
                      "注意主机 613 行把系数写成了 a*x+a*y_prev（笔误），\n"
                      "这里按标准形式算，所以开 L 之后和实机不完全一致。")
        e = tk.Entry(row2, textvariable=self.lcoef_var, width=5)
        e.pack(side=tk.LEFT, padx=(2, 10))
        e.bind("<Return>", lambda ev: self.plot())

        _lab("旋转倍率", "旋转去趋势时的过转系数：先把首尾连线转平，再乘这个倍率。\n"
                        "主机固定 1.2（多转 20%，让谷更凸）。\n"
                        "首尾差越大，过转越容易把最小值推向尾部，拐点会偏晚。")
        e = tk.Entry(row2, textvariable=self.rot_var, width=5)
        e.pack(side=tk.LEFT, padx=(2, 10))
        e.bind("<Return>", lambda ev: self.plot())

        cb = ttk.Checkbutton(row2, text="平方", variable=self.sq_on_var)
        cb.pack(side=tk.LEFT, padx=(0, 8))
        ToolTip(cb, "固件在算触发前把 (x-基线) 平方成「功率」，日志里的 cs1237 是"
                    "平方**之前**的原始 ADC，所以离线要自己补这一步。\n"
                    "关掉它可以看纯线性域的曲线，用来对比平方到底改变了什么。")

        cb = ttk.Checkbutton(row2, text="减基线", variable=self.debase_on_var)
        cb.pack(side=tk.LEFT)
        ToolTip(cb, "先减掉前半段均值再平方（固件的顺序）。\n"
                    "不勾就是直接平方，等于把直流偏置也平方成了一个大本底。")

        self.logy_var = tk.BooleanVar(value=False)
        cb = ttk.Checkbutton(row2, text="对数 Y", variable=self.logy_var,
                             command=self.plot)
        cb.pack(side=tk.LEFT, padx=(10, 0))
        ToolTip(cb, "上图 y 轴改成对数。平方之后是「功率」，本底和峰值能差好几个量级，\n"
                    "线性轴下接触前的细节会被末端的大尖峰压成一条直线。\n"
                    "曲线里有非正值（关掉平方、或者 H 滤波后过零）时对数是画不出来的，\n"
                    "这时会自动退回线性轴并在状态栏提示。")

        row3 = tk.Frame(pbox, background=BAR_BG)
        row3.pack(side=tk.TOP, fill=tk.X, pady=(0, 3))
        tk.Label(row3, text="数据源：「计算」页的",
                 background=BAR_BG, font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.src_var = tk.StringVar(value="")
        self.src_cb = ttk.Combobox(row3, textvariable=self.src_var,
                                   state="readonly", width=42)
        self.src_cb.pack(side=tk.LEFT, padx=(4, 4))
        self.src_cb.bind("<<ComboboxSelected>>", lambda ev: self.plot())
        ToolTip(self.src_cb,
                "直接复用「计算」页的通道和公式（连该页的时段选择、对消一起算进来），\n"
                "这里不另写表达式。想换通道/改公式就去计算页改，回来点「重算」即可。\n"
                "下拉里列出计算页当前写着的每一条表达式。")
        tk.Label(row3, text="末尾", background=BAR_BG,
                 font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.tail_var = tk.StringVar(value=str(KNEE_DEFAULTS["tail"]))
        e_tail = tk.Entry(row3, textvariable=self.tail_var, width=5)
        e_tail.pack(side=tk.LEFT, padx=(3, 3))
        e_tail.bind("<Return>", lambda ev: self.plot())
        ToolTip(e_tail,
                "只取计算结果末尾多少个点来做拐点，默认 64 = 固件 PRES_BUF_LEN。\n"
                "固件触发时缓冲里正好剩 64 个样本（前 32 个当基线），\n"
                "所以想复现实机口径就保持 64。数据不够时按实际点数算并提示。")
        tk.Label(row3, text="点（64 = 固件 PRES_BUF_LEN）", background=BAR_BG,
                 foreground="#777777",
                 font=("Microsoft YaHei", 8)).pack(side=tk.LEFT)

        self.status_var = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.status_var, anchor="w",
                 background=BAR_BG, foreground="#333",
                 font=("Microsoft YaHei", 9), padx=8,
                 justify="left").pack(side=tk.TOP, fill=tk.X, pady=(0, 4))

    def _build_body(self):
        area = tk.Frame(self, bg="#ffffff")
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        tb_frame = tk.Frame(area)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.fig = Figure(figsize=(10, 5.6), dpi=100)
        gs = self.fig.add_gridspec(2, 1, height_ratios=[1.15, 0.85])
        self.ax1 = self.fig.add_subplot(gs[0])
        self.ax2 = self.fig.add_subplot(gs[1], sharex=self.ax1)
        self.canvas = FigureCanvasTkAgg(self.fig, master=area)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        NavigationToolbar2Tk(self.canvas, tb_frame)
        cv = self.canvas.get_tk_widget()
        cv.bind("<Map>", lambda e: self.after(80, self._adjust_layout), add="+")
        cv.bind("<Configure>", self._on_resize, add="+")
        self.after(150, self._adjust_layout)

    # ---------------- 版面 ----------------

    def _on_resize(self, event=None):
        """尺寸真变了才重排边距，避免 Configure 自己触发自己。"""
        size = (event.width, event.height) if event is not None else (0, 0)
        if size == self._last_size:
            return
        self._last_size = size
        self._adjust_layout()

    def _adjust_layout(self, _event=None):
        try:
            h = self.canvas.get_tk_widget().winfo_height()
        except tk.TclError:
            return
        if h < 80:
            return
        # 图很矮时把上边距压一点，否则标题会被裁
        top = 0.93 if h > 420 else 0.88
        try:
            self.fig.subplots_adjust(left=0.085, right=0.985, top=top,
                                     bottom=0.10, hspace=0.30)
        except (ValueError, tk.TclError):
            return
        self.canvas.draw_idle()

    # ---------------- 数据 ----------------

    def _fs_of(self, t):
        t = np.asarray(t, dtype=float)
        if t.size < 2:
            return 0.0
        d = np.diff(t)
        d = d[np.isfinite(d) & (d > 0)]
        return float(1.0 / np.median(d)) if d.size else 0.0

    # ---------------- 数据源：「计算」页 ----------------

    def _calc_page(self):
        """取计算页面板；从没建过就顺手建一个（不切页）。"""
        cp = getattr(self.viewer, "calc_panel", None)
        if cp is None and getattr(self.viewer, "log", None) is not None:
            try:
                self.viewer._ensure_calc()
            except Exception:                  # noqa: BLE001
                return None
            cp = getattr(self.viewer, "calc_panel", None)
        return cp

    @staticmethod
    def _expr_lines(cp):
        """计算页当前写着的非空表达式（一行一条曲线）。"""
        try:
            txt = cp.expr_text.get("1.0", "end-1c")
        except (AttributeError, tk.TclError):
            return []
        return [ln.strip() for ln in txt.splitlines() if ln.strip()]

    def _sync_source_list(self, lines):
        """刷新下拉选项；能保住用户原来选的那一条就保住。"""
        vals = [f"{i + 1}. {ln}" for i, ln in enumerate(lines)]
        cur = (self.src_var.get() or "").strip()
        try:
            if tuple(self.src_cb.cget("values")) != tuple(vals):
                self.src_cb.configure(values=vals)
        except tk.TclError:
            return
        if cur in vals:
            return
        m = re.match(r"^(\d+)\.", cur)
        k = int(m.group(1)) - 1 if m else 0
        self.src_var.set(vals[max(0, min(k, len(vals) - 1))] if vals else "")

    def _picked_index(self, lines):
        m = re.match(r"^(\d+)\.", (self.src_var.get() or "").strip())
        if m:
            return max(0, min(int(m.group(1)) - 1, len(lines) - 1))
        return 0

    def _source_series(self):
        """取「计算」页某条表达式的求值结果，截掉前面的、只留末尾 N 点。

        为什么复用计算页：通道、滤波函数、时段选择、对消全都在那边配好，
        这里再写一遍表达式只会两边打架。应变片那条通道不再单独喂进来 ——
        它在设备端已经是「去基线 + 平方」之后的功率值。

        返回 (值, t, idx, 说明)；失败时值为 None，说明里写原因。
        """
        cp = self._calc_page()
        if cp is None:
            return None, None, None, "「计算」页还没有数据，先在主窗口打开日志"
        lines = self._expr_lines(cp)
        if not lines:
            return None, None, None, "「计算」页还没写表达式，先去那边写一条"
        try:
            env, title = cp._get_env()
        except Exception as e:                 # noqa: BLE001
            return None, None, None, f"取计算页数据失败：{e}"
        if env is None:
            return None, None, None, title or "「计算」页没有可用数据"
        self._sync_source_list(lines)
        i = self._picked_index(lines)
        expr = lines[i]
        try:
            with np.errstate(all="ignore"):
                arr = np.atleast_1d(np.asarray(eval_expr(expr, env),
                                               dtype=float)).ravel()
        except Exception as e:                 # noqa: BLE001
            return None, None, None, f"计算页第 {i + 1} 条表达式错误：{e}"
        if arr.size < 2:
            return None, None, None, f"计算页第 {i + 1} 条只算出 {arr.size} 个点"
        if not np.isfinite(arr).any():
            return None, None, None, f"计算页第 {i + 1} 条结果全是 NaN/Inf"

        n_tail = int(max(4.0, self._num(self.tail_var, KNEE_DEFAULTS["tail"])))
        n_full = arr.size                # 截断前的长度，下面判断时间列能不能用
        note = f"计算页第 {i + 1} 条：{expr}　·　取末尾 {min(n_tail, arr.size)} 点"
        if arr.size < n_tail:
            note += f"（数据只有 {arr.size} 点，不足 {n_tail}）"
        elif arr.size > n_tail:
            arr = arr[-n_tail:]
        # 时间列：只有表达式**没改变长度**（az+gy 这种）时才对得上，
        # 那就取同样的一段尾巴；diff/movmean/滤波削边会改长度，这时宁可
        # 不给时间（状态栏退回点号），也别把错位的时间当成真的写出去
        t = None
        tv = env.get("t")
        if tv is not None:
            tv = np.asarray(tv, dtype=float).ravel()
            if tv.size == n_full and n_full >= arr.size:
                t = tv[-arr.size:]
        idx = np.arange(1, arr.size + 1, dtype=float)
        return arr, t, idx, note

    @staticmethod
    def _num(var, default):
        try:
            return float(str(var.get()).strip())
        except (tk.TclError, TypeError, ValueError):
            return float(default)

    # ---------------- 计算 + 画图 ----------------

    def plot(self):
        raw, t, idx, src_note = self._source_series()
        self._src_note = src_note or ""
        if raw is None:
            self._res = {}          # 别让「导出」把上一次的结果当这次的
            self._draw_empty(src_note or "没有数据，请先在主窗口打开日志")
            self.status_var.set(src_note or "无数据")
            return

        res = knee_pipeline(
            raw,
            base_n=self._num(self.base_var, KNEE_DEFAULTS["base"]),
            t_win=self._num(self.twin_var, KNEE_DEFAULTS["t_win"]),
            h_on=bool(self.h_on_var.get()),
            l_coef=self._num(self.lcoef_var, KNEE_DEFAULTS["l_coef"]),
            rot_k=self._num(self.rot_var, KNEE_DEFAULTS["rot"]),
            square=bool(self.sq_on_var.get()),
            debase=bool(self.debase_on_var.get()))
        self._res = res
        if res["bst_indx"] < 0:
            self._res = {}
            self._draw_empty("数据点太少（至少要 4 点）")
            self.status_var.set("数据点太少，算不出拐点")
            return

        k = res["bst_indx"]
        n = raw.size
        t_k = float(t[k]) if t is not None and t.size == n else 0.0
        t_end = float(t[-1]) if t is not None and t.size == n else 0.0
        # 固件的时间轴是「末点 = 0」，拐点时间是负数，这里两种都给
        dt_rel = t_k - t_end
        fs = self._fs_of(t) if t is not None else 0.0

        self.ax1.clear()
        self.ax1.plot(idx, raw, color="#b8b8b8", linewidth=1.0,
                      linestyle="--", label="计算页结果（未平方）", zorder=1)
        self.ax1.plot(idx, res["pre"], color="#1f77b4", linewidth=1.3,
                      label="去基线 + 平方", zorder=2)
        self.ax1.plot(idx, res["ftr"], color="#d62728", linewidth=1.6,
                      label="T / H / L 滤波后", zorder=3)
        self.ax1.axvline(idx[k], color="#ff7f0e", linewidth=1.4,
                         linestyle="--", label=f"拐点 #{k}", zorder=4)
        self.ax1.plot([idx[k]], [res["ftr"][k]], marker="o", markersize=6,
                      color="#ff7f0e", zorder=5)
        self.ax1.set_ylabel("计算页结果（平方后）", fontsize=9)
        self.ax1.grid(True, alpha=0.3)
        # 平方后本底和峰值差好几个量级，线性轴会把接触前压成一条线。
        # 全为正 -> 直接用对数；H 滤波后过零 -> 改对称对数（symlog），
        # 零点附近留一小段线性，两边照样按量级展开。
        logy_note = ""
        if self.logy_var.get():
            both = np.concatenate([np.asarray(res["pre"], dtype=float),
                                   np.asarray(res["ftr"], dtype=float)])
            both = both[np.isfinite(both)]
            ymin = float(both.min()) if both.size else 0.0
            ymax = float(both.max()) if both.size else 1.0
            if ymin > 0:
                self.ax1.set_yscale("log")
            else:
                lin = max(abs(ymax) * 1e-4, 1e-12)
                self.ax1.set_yscale("symlog", linthresh=lin)
                logy_note = "　（曲线含负值，对数 Y 用对称对数轴 symlog）"
        self.ax1.legend(loc="upper left", fontsize=8.5, ncol=2)

        self.ax2.clear()
        self.ax2.plot(idx, res["norm"], color="#9ecae1", linewidth=1.1,
                      label="归一化 0~1", zorder=1)
        self.ax2.plot(idx, res["rot"], color="#2ca02c", linewidth=1.6,
                      label=f"旋转 {np.degrees(res['angle']):+.1f}° 后", zorder=2)
        self.ax2.axvline(idx[k], color="#ff7f0e", linewidth=1.4,
                         linestyle="--", zorder=3)
        self.ax2.plot([idx[k]], [res["rot"][k]], marker="v", markersize=8,
                      color="#ff7f0e", zorder=4, label=f"谷值 {res['rot'][k]:.4f}")
        self.ax2.axhline(0, color="#cccccc", linewidth=0.8, zorder=0)
        self.ax2.set_xlabel("点序号", fontsize=9)
        self.ax2.set_ylabel("归一化 / 旋转后", fontsize=9)
        self.ax2.grid(True, alpha=0.3)
        self.ax2.legend(loc="upper left", fontsize=8.5, ncol=2)

        blk = self.viewer.current_block_meta() or {}
        where = ""
        if blk.get("point") is not None:
            where = (f"　测点 {blk.get('point')}/{blk.get('point_total')} "
                     f"第 {blk.get('sample')} 次")
        self.fig.suptitle(
            f"拐点计算　——　「计算」页结果 末尾 {n} 点"
            f"{('，%.1f Hz' % fs) if fs > 0 else ''}{where}",
            fontsize=10.5, fontweight="bold")
        self._adjust_layout()
        self.canvas.draw()

        peak = float(np.max(res["ftr"]))
        low = float(np.min(res["ftr"]))
        msg = ((self._src_note + "\n") if self._src_note else "") + (
            f"拐点 #{k} / 共 {n} 点　·　相对末点 t={dt_rel:+.4f} s"
            f"（末点=0，与固件一致）　·　绝对 t={t_k:.4f} s\n"
            f"归一化谷值 {res['rot'][k]:.4f}　·　滤波后 min={low:.4g} "
            f"max={peak:.4g}　·　基线={res['base']:.4g}　·　"
            f"旋转角={np.degrees(res['angle']):+.1f}°　·　"
            f"旋转判定点 #{res['fst_indx']}（原始序列上继续创新极值的点数）")
        if not self.sq_on_var.get():
            msg += ("\n注意：平方已关。这套算法假定「接触后曲线往上走」，"
                    "线性域的应变片信号极性相反，此时拐点基本没有意义。")
        if logy_note:
            msg += logy_note
        # 采集记录格式的块头里带固件当时算出来的判定点，有就摆出来对比
        kv = (self.viewer.current_block_meta() or {}).get("kv") or {}
        fw = [(tag, kv.get(key)) for key, tag in
              (("pres_bst_indx", "pres"), ("std_indx", "std"),
               ("rot_indx", "rot")) if kv.get(key) is not None]
        if fw:
            msg += ("\n固件记录 " + "，".join(f"{t}={v}" for t, v in fw)
                    + f"　←→　本工具 std={k}，rot={res['fst_indx']}")
        self.status_var.set(msg)

    def _draw_empty(self, msg):
        for ax in (self.ax1, self.ax2):
            ax.clear()
            ax.text(0.5, 0.5, msg, ha="center", va="center", fontsize=11,
                    color="#888888", transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
        self.canvas.draw_idle()

    def _schedule_plot(self, delay=500):
        """表达式改完停手一会儿再重算，别每敲一个键就跑一遍。"""
        if self._plot_job is not None:
            try:
                self.after_cancel(self._plot_job)
            except (tk.TclError, ValueError):
                pass
        self._plot_job = self.after(delay, self._auto_plot)

    def _auto_plot(self):
        self._plot_job = None
        self.plot()

    # ---------------- 与主界面联动 ----------------

    def on_parent_changed(self):
        """主界面切数据后回调。"""
        if self.follow_var.get():
            self.plot()
        else:
            self.status_var.set("数据已切换，勾上「自动刷新」或点「重算」再看")

    def reset_params(self):
        self.base_var.set(str(KNEE_DEFAULTS["base"]))
        self.twin_var.set(str(KNEE_DEFAULTS["t_win"]))
        self.lcoef_var.set(str(KNEE_DEFAULTS["l_coef"]))
        self.rot_var.set(str(KNEE_DEFAULTS["rot"]))
        self.h_on_var.set(KNEE_DEFAULTS["h_on"])
        self.sq_on_var.set(KNEE_DEFAULTS["square"])
        self.debase_on_var.set(KNEE_DEFAULTS["debase"])
        self.tail_var.set(str(KNEE_DEFAULTS["tail"]))
        self.plot()

    def export_csv(self):
        res = self._res
        if not res or res.get("bst_indx", -1) < 0:
            self.status_var.set("先算出结果再导出")
            return
        try:
            init = ""
            path = getattr(getattr(self.viewer, "log", None), "path", "") or ""
            if path and not os.path.isdir(path):
                init = os.path.dirname(path)
            out = filedialog.asksaveasfilename(
                title="导出拐点计算结果", defaultextension=".csv",
                initialdir=init or None,
                filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
                initialfile="knee_result.csv")
        except tk.TclError:
            return
        if not out:
            return
        try:
            raw = res["raw"]
            with open(out, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["# 基线", "%.6f" % res["base"]])
                w.writerow(["# 旋转角(度)", "%.4f" % float(np.degrees(res["angle"]))])
                w.writerow(["# 拐点索引(0起)", res["bst_indx"]])
                w.writerow(["# 旋转判定点索引", res["fst_indx"]])
                w.writerow(["idx", "raw", "pre", "ftr", "norm", "rot"])
                for i in range(raw.size):
                    w.writerow([i + 1,
                                "%.6f" % raw[i],
                                "%.6f" % res["pre"][i],
                                "%.6f" % res["ftr"][i],
                                "%.6f" % res["norm"][i],
                                "%.6f" % res["rot"][i]])
            self.status_var.set(f"已导出 {raw.size} 行 → {out}")
        except Exception as e:                 # noqa: BLE001
            self.status_var.set(f"导出失败：{e}")


class SpectrumPanel(tk.Frame):
    """频谱分析：FFT 幅值谱 / 幅值谱 dB / Welch 功率谱 / 时频图。

    针对 IMU 原始整数数据设计，四种方法各有各的用处：

      - **FFT 幅值谱**：纵轴就是原始值，某个频率上有多大的干扰一眼看得出，
        适合确认 50/100 Hz 工频、电机转频这类单频干扰的幅值。
      - **FFT 幅值谱 dB**：动态范围大，既能看清大尖峰也能看清很低的噪声底。
      - **Welch 功率谱**：分段加窗平均，噪声本底平滑，适合判断"噪声能量
        主要堆在哪个频段"，也就是判断这是宽带白噪声还是低频漂移。
      - **时频图**：横轴时间、纵轴频率，看某个干扰是全程都在，还是只在
        撞击/动作那一下才冒出来。

    下方还有一条**能量累计曲线**：直接读出「多少比例的能量集中在多少 Hz 以下」，
    量化"低频为主"还是"高频为主"。

    采样率从数据时间列自动估算（probe 的 imu_time 精度够用），也能手填。
    """

    METHODS = [
        ("amp", "FFT 幅值谱"),
        ("ampdb", "FFT 幅值谱 dB"),
        ("psd", "功率谱 Welch (dB/Hz)"),
        ("spec", "时频图 STFT (dB)"),
    ]
    DETRENDS = [("mean", "去均值"), ("linear", "去线性趋势"),
                ("none", "不去趋势")]
    WINDOWS = ["汉宁", "汉明", "布莱克曼", "平顶", "矩形"]
    SEGS = ["自动", "128", "256", "512", "1024", "2048", "4096"]

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._chans = []            # [(key, 显示名, BooleanVar)]
        self._chan_sig = None       # 当前通道集合签名，变了才重建勾选框
        self._res = {}              # 最近一次结果，导出用
        self._method = "amp"
        self._sel_note = ""         # 选中时段的说明（信息栏里显示）
        self._fs_auto = 0.0         # 上次自动估出来的 fs（用来判断是否被手改）
        self._t_src = None          # 时间列来源：imu / strain，换了要重估 fs
        self._fs_src = None         # 上一次算 fs 用的来源
        # 建面板时主窗口已经有框选了，就默认勾上
        self.sel_only_var = tk.BooleanVar(
            value=bool(getattr(viewer, "sel_time", None)))

        self._build_toolbar()
        self._build_body()
        self.rebuild_channels(force=True)
        self.after(80, self.plot)

    # ---------------- 界面 ----------------

    def _build_toolbar(self):
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---- 第 1 行：数据范围 / 方法 / 通道 ----
        row = tk.Frame(bar, background=BAR_BG)
        row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        ttk.Label(row, text="数据：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.scope_var = tk.StringVar(value="当前块")
        self.scope_combo = ttk.Combobox(
            row, textvariable=self.scope_var, width=11, state="readonly",
            values=["当前块", "本测点全部"])
        self.scope_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.scope_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.scope_combo,
                "当前块：只算波形页正在显示的这一块。\n"
                "本测点全部：把这个测点下所有采样块首尾接起来一起算，\n"
                "样本更长、频率分辨率更细；块与块之间可能有台阶。")

        ttk.Separator(row, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        ttk.Label(row, text="方法：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.method_var = tk.StringVar(value=self.METHODS[0][1])
        self.method_combo = ttk.Combobox(
            row, textvariable=self.method_var, width=20, state="readonly",
            values=[v for _, v in self.METHODS])
        self.method_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.method_combo.bind("<<ComboboxSelected>>",
                               lambda e: self._on_method_change())
        ToolTip(self.method_combo,
                "FFT 幅值谱      ：纵轴=原始值，看单频干扰有多强\n"
                "FFT 幅值谱 dB   ：动态范围大，噪声底和大尖峰同屏\n"
                "功率谱 Welch    ：分段平均，噪声能量密度最可靠\n"
                "时频图 STFT     ：横轴时间，看干扰是否持续")

        ttk.Separator(row, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        ttk.Label(row, text="通道：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self._chan_box = tk.Frame(row, background=BAR_BG)
        self._chan_box.pack(side=tk.LEFT)

        # ---- 第 2 行：参数 ----
        row2 = tk.Frame(bar, background=BAR_BG)
        row2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 2))

        ttk.Label(row2, text="采样率：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.fs_var = tk.StringVar(value="1000")
        self.fs_entry = ttk.Entry(row2, textvariable=self.fs_var, width=9)
        self.fs_entry.pack(side=tk.LEFT)
        self.fs_entry.bind("<Return>", lambda e: self.plot())
        ttk.Label(row2, text="Hz", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT, padx=(2, 2))
        b_auto = ttk.Button(row2, text="自动", width=5, style="Quick.TButton",
                            command=self._on_auto_fs)
        b_auto.pack(side=tk.LEFT, padx=(0, 4))
        ToolTip(b_auto, "按数据的时间列重新估算采样率（打开新文件时也会自动算）。")

        ttk.Separator(row2, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        ttk.Label(row2, text="去趋势：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.detrend_var = tk.StringVar(value=self.DETRENDS[0][1])
        self.detrend_combo = ttk.Combobox(
            row2, textvariable=self.detrend_var, width=11, state="readonly",
            values=[v for _, v in self.DETRENDS])
        self.detrend_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.detrend_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.detrend_combo,
                "去均值：减掉常数，只影响 0 Hz 那一根。\n"
                "去线性趋势：连缓慢漂移一起去掉，看噪声时推荐用这个，\n"
                "            否则几十 Hz 以下会被漂移的能量淹没。\n"
                "不去趋势：原始数据直接变换。")

        ttk.Label(row2, text="窗：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.win_var = tk.StringVar(value="汉宁")
        self.win_combo = ttk.Combobox(row2, textvariable=self.win_var,
                                      width=7, state="readonly",
                                      values=self.WINDOWS)
        self.win_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.win_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.win_combo,
                "汉宁/汉明：通用，泄漏小。\n"
                "平顶：幅值最准，适合量 50Hz 工频这种单频干扰的大小。\n"
                "矩形：不外加窗，频率分辨率最高，但泄漏大。")

        ttk.Label(row2, text="段长：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.seg_var = tk.StringVar(value="自动")
        self.seg_combo = ttk.Combobox(row2, textvariable=self.seg_var,
                                      width=7, state="readonly",
                                      values=self.SEGS)
        self.seg_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.seg_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.seg_combo,
                "只对「功率谱 Welch」和「时频图」有效。\n"
                "段越长 → 频率分辨率越细，但平均次数少、噪声底不平。\n"
                "自动：取不超过数据一半的最大 2 的幂。")

        # ---- 第 3 行：标注 / 动作 ----
        row3 = tk.Frame(bar, background=BAR_BG)
        row3.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(2, 2))

        ttk.Label(row3, text="标注：", background=BAR_BG,
                  font=("Microsoft YaHei", 9)).pack(side=tk.LEFT)
        self.mark_var = tk.StringVar(value="")
        self.mark_combo = ttk.Combobox(row3, textvariable=self.mark_var,
                                       width=8, state="readonly")
        self.mark_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.mark_combo.bind("<<ComboboxSelected>>", lambda e: self.plot())
        ToolTip(self.mark_combo,
                "只给这个通道在图上标主峰、右侧列出峰表。\n"
                "六条线全标会糊成一团，所以一次只看一路。")

        ttk.Separator(row3, orient="vertical").pack(
            side=tk.LEFT, fill=tk.Y, padx=8, pady=2)

        cb_sel = ttk.Checkbutton(row3, text="只分析选中时段",
                                 variable=self.sel_only_var,
                                 command=self.plot)
        cb_sel.pack(side=tk.LEFT, padx=(0, 10))
        ToolTip(cb_sel,
                "只对「波形」页上用左键拖出来的那一段时间做变换。\n"
                "去波形页按住左键横向拖动即可框选（松开生效，只点一下取消）。\n"
                "样本变短 → 频率分辨率变粗（df = fs / N），但排除了段外干扰，\n"
                "适合细看某一次撞击/某一段平稳期的频率成分。\n"
                "数据范围选「本测点全部」时，会在每个采样块里各取一次\n"
                "同样的时段再接到一起算。\n"
                "没框选时这一项不起作用。")

        self.logx_var = tk.BooleanVar(value=False)
        cbx = ttk.Checkbutton(row3, text="对数频率轴", variable=self.logx_var,
                              command=self.plot)
        cbx.pack(side=tk.LEFT, padx=(0, 10))
        ToolTip(cbx, "横轴改对数刻度：低频段挤在一起的问题能拉开，"
                     "看低频噪声分布时更直观。")

        ttk.Button(row3, text="绘图", width=8, style="GV.TButton",
                   command=self.plot).pack(side=tk.LEFT, padx=2)
        b_exp = ttk.Button(row3, text="导出频谱 CSV", width=13,
                           style="GV.TButton", command=self.export_csv)
        b_exp.pack(side=tk.LEFT, padx=2)
        ToolTip(b_exp, "把当前显示的频率轴和各通道谱值导出成 CSV。")

        # 状态条贴右边，不占一整行高度
        self.status_var = tk.StringVar(value="")
        tk.Label(row3, textvariable=self.status_var, anchor="e",
                 background=BAR_BG, foreground="#333",
                 font=("Microsoft YaHei", 9), padx=8).pack(
            side=tk.RIGHT, fill=tk.Y, padx=(0, 4))

    def _build_body(self):
        area = tk.Frame(self, bg="#ffffff")
        area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        # 右侧信息栏（峰表 + 统计），固定宽度，不跟图抢地方。
        # 42 → 34 字符：这块窄一点，频谱图就能宽出约 60 px（峰表内容仍够排）。
        self.info_text = tk.Text(
            area, width=34, font=("Consolas", 9), relief="flat",
            bg="#fafafa", highlightthickness=1,
            highlightbackground="#cccccc", state="disabled", wrap="none")
        sb = ttk.Scrollbar(area, orient="vertical",
                           command=self.info_text.yview)
        self.info_text.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.info_text.pack(side=tk.RIGHT, fill=tk.Y, padx=(0, 2))

        left = tk.Frame(area, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        tb_frame = tk.Frame(left)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.fig = Figure(figsize=(9.5, 5.4), dpi=100)
        self.canvas = FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        NavigationToolbar2Tk(self.canvas, tb_frame)

        cv = self.canvas.get_tk_widget()
        cv.bind("<Configure>", self._on_canvas_resize, add="+")
        cv.bind("<Map>", lambda e: self.after(80, self._sync_canvas), add="+")
        self.after(150, self._sync_canvas)

    def _on_canvas_resize(self, event):
        if event.width < 120 or event.height < 80:
            return
        self._adjust_layout()
        try:
            self.canvas.draw_idle()
        except Exception:   # noqa: BLE001
            pass

    def _adjust_layout(self, height=None):
        if height is None:
            try:
                height = self.canvas.get_tk_widget().winfo_height()
            except tk.TclError:
                height = 420
        short = height < 330
        if self._method == "spec":
            self.fig.subplots_adjust(left=0.085, right=0.99,
                                     top=0.93 if not short else 0.90,
                                     bottom=0.15 if not short else 0.20)
        else:
            self.fig.subplots_adjust(
                left=0.085, right=0.99,
                top=0.94 if not short else 0.92,
                bottom=0.10 if not short else 0.16,
                hspace=0.45 if not short else 0.62)

    def _sync_canvas(self):
        sync_canvas_size(self.canvas)
        self._adjust_layout()

    # ---------------- 通道勾选框 ----------------

    def _signature(self):
        v = self.viewer
        return tuple(v._avail_imu) + (("__single__",) if v._has_strain else ())

    def rebuild_channels(self, force=False):
        """按本文件实际有的通道重建勾选框（通道集合变了才重建）。"""
        sig = self._signature()
        if not force and sig == self._chan_sig:
            return
        self._chan_sig = sig

        old = {k: var.get() for k, _lab, var in self._chans}
        for w in self._chan_box.winfo_children():
            w.destroy()
        self._chans = []

        items = [(c, IMU_TITLES[c]) for c in self.viewer._avail_imu]
        if self.viewer._has_strain:
            items.append(("__single__", self.viewer._strain_name()))

        # 默认勾选规则：
        #   - 六轴按用户上次的选择沿用（只看某一轴时切文件不用重勾）；
        #   - 单通道（应变片）点数少、采样点和 IMU 不同，混图会误导，
        #     所以有六轴时默认不勾；整个文件只有它时默认勾上，
        #     并且不看上次的选择（上次关掉没意义）。
        has_imu = bool(self.viewer._avail_imu)
        for i, (key, label) in enumerate(items):
            short = label.split()[-1] if " " in label else label
            if key == "__single__":
                default = not has_imu
            else:
                default = old.get(key, True)
            var = tk.BooleanVar(value=default)
            cb = ttk.Checkbutton(self._chan_box, text=short, variable=var,
                                 command=self.plot)
            cb.grid(row=0, column=i, padx=(0, 7))
            ToolTip(cb, label)
            self._chans.append((key, label, var))

        labels = [lab for _, lab, _ in self._chans]
        self.mark_combo.configure(values=labels)
        if labels and self.mark_var.get() not in labels:
            self.mark_var.set(labels[0])
        self._on_auto_fs(silent=True)

    # ---------------- 取数 ----------------

    def _collect(self):
        """返回 (信号字典 名称->数组, 时间列, 数据范围)。

        勾了「只分析选中时段」时，按波形页框选的那段时间把各路信号切开
        （用各自的**时间列**判断，应变片和 IMU 点数不同也能切到同一段）。
        """
        v = self.viewer
        if v.log is None:
            return {}, None, ""
        scope = self.scope_var.get()
        try:
            if scope == "本测点全部":
                strain, imu, _s = v.log.load_point_all(v.cur_point)
            else:
                strain, imu = v.log.load_block(v.cur_idx)
        except Exception:   # noqa: BLE001
            return {}, None, scope

        sel = None
        self._sel_note = ""
        if self.sel_only_var.get():
            cand = getattr(v, "sel_time", None)
            if cand is None:
                self._sel_note = "还没框选时段：去「波形」页按住左键拖一段"
            else:
                sel = cand

        def mask(tt):
            """按 sel 生成布尔掩码；没选/太短/长度对不上就返回 None。"""
            if sel is None or tt is None or len(tt) < 8:
                return None
            m = (tt >= sel[0] - 1e-9) & (tt <= sel[1] + 1e-9)
            return m if m.sum() >= 8 else None

        # 采样率按**实际画出去的那一路**的时间列估：只看应变片时用应变片的
        # （probe 格式里应变片和 IMU 采样率不一样，混用会算错 df）
        want_imu = any(k != "__single__" and v.get()
                       for k, _l, v in self._chans)
        t = None
        if len(imu) and (want_imu or not len(strain)):
            t = np.asarray(imu[:, 1], dtype=float)
        elif len(strain):
            t = np.asarray(strain[:, 1], dtype=float)
        m_t = mask(t)
        if m_t is not None:
            t = t[m_t]
        self._t_src = ("strain" if (not want_imu and len(strain)) else
                       ("imu" if len(imu) else None))

        sigs = {}
        n_before = n_after = 0
        for key, label, var in self._chans:
            if not var.get():
                continue
            if key == "__single__":
                if not len(strain):
                    continue
                arr = np.asarray(strain[:, 2], dtype=float)
                tt = np.asarray(strain[:, 1], dtype=float)
            else:
                if not len(imu):
                    continue
                arr = np.asarray(
                    imu[:, IMU_COL0 + IMU_CHANNELS.index(key)], dtype=float)
                tt = np.asarray(imu[:, 1], dtype=float)
            m = mask(tt)
            if m is not None:
                if not n_after:            # 按实际画出去的那一路报点数
                    n_before, n_after = len(arr), int(m.sum())
                arr = arr[m]
            if arr.size and np.isfinite(arr).any():
                sigs[label] = arr

        if sel is not None and n_after:
            extra = ("（每个采样块各取一次同样的时段）"
                     if scope == "本测点全部" and n_before > n_after else "")
            self._sel_note = (f"选中时段 {sel[0]:.4f}~{sel[1]:.4f} s，"
                              f"取 {n_after} 点（原 {n_before} 点）{extra}")
        elif sel is not None and not n_after and t is not None:
            self._sel_note = ("选中的时段太短（不足 8 点），这次按全段算。"
                              "去「波形」页重新拖长一点")
        return sigs, t, scope

    def _current_fs(self, t, force=False):
        """当前采样率：用户手填过的值优先，否则按时间列估算。

        force=True 时强制重估（切换了数据来源——比如从「看 IMU」换成
        「只看应变片」，两路采样率不一样，不能沿用上一个）。
        """
        if not force:
            try:
                fs = float(self.fs_var.get())
                if fs > 0 and abs(fs - self._fs_auto) > 1e-9:
                    return fs          # 手填的值，不覆盖
            except (TypeError, ValueError, tk.TclError):
                pass
        fs = _estimate_fs(t)
        if not fs or fs <= 0:
            try:
                fs = float(self.fs_var.get())
            except (TypeError, ValueError, tk.TclError):
                fs = 0.0
        if not fs or fs <= 0:
            fs = 1000.0
        self._fs_auto = fs
        try:
            self.fs_var.set(f"{fs:.2f}")
        except tk.TclError:
            pass
        return fs

    def _on_auto_fs(self, silent=False):
        """按时间列重算采样率。"""
        _sigs, t, _scope = self._collect()
        fs = _estimate_fs(t)
        if fs:
            self.fs_var.set(f"{fs:.2f}")
        elif not silent:
            self.status_var.set("这批数据没有可用的时间列，采样率请手动填")
        if not silent:
            self.plot()

    def _seg_len(self, sigs):
        n = min(len(v) for v in sigs.values())
        txt = self.seg_var.get()
        if txt != "自动":
            try:
                return int(min(int(txt), n))
            except ValueError:
                pass
        target = 64
        while target * 2 <= max(64, n // 2) and target < 2048:
            target *= 2
        return int(min(target, n))

    def _on_method_change(self):
        self._method = dict((v, k) for k, v in self.METHODS)[
            self.method_var.get()]
        self.plot()

    # ---------------- 绘图 ----------------

    def plot(self):
        sigs, t, scope = self._collect()
        if not sigs:
            self.fig.clear()
            ax = self.fig.add_subplot(111)
            ax.text(0.5, 0.5, "没有可用数据，请先在主窗口打开文件、并勾选至少一个通道",
                    ha="center", va="center", fontsize=11, color="#999999",
                    transform=ax.transAxes)
            ax.set_xticks([])
            ax.set_yticks([])
            self.canvas.draw()
            self._set_info(["无数据"])
            self.status_var.set(
                ("无数据：" + self._sel_note) if self._sel_note else "无数据")
            return

        fs = self._current_fs(t, force=(self._t_src != self._fs_src))
        self._fs_src = self._t_src
        method = dict((v, k) for k, v in self.METHODS)[self.method_var.get()]
        self._method = method
        detrend = dict((v, k) for k, v in self.DETRENDS)[
            self.detrend_var.get()]
        win = self.win_var.get()
        seg = self._seg_len(sigs)
        logx = self.logx_var.get() and method != "spec"
        mark = self.mark_var.get()

        self._res = {}
        # 上一张图是对数频率轴时，matplotlib 清理坐标轴会因为默认的 0~1
        # 范围报几条无害的 UserWarning，这里直接压掉，避免控制台刷屏
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            self.fig.clear()
        if method == "spec":
            ax = self.fig.add_subplot(111)
            ax2 = None
        else:
            gs = GridSpec(2, 1, figure=self.fig, height_ratios=[3.4, 1.0],
                          left=0.085, right=0.99, top=0.94, bottom=0.10,
                          hspace=0.45)
            ax = self.fig.add_subplot(gs[0])
            ax2 = self.fig.add_subplot(gs[1], sharex=ax)

        palette = ["#d62728", "#2ca02c", "#1f77b4", "#ff7f0e",
                   "#9467bd", "#17becf", "#8c564b", "#e377c2"]

        if method == "spec":
            self._plot_spectrogram(ax, sigs, fs, win, detrend, seg, mark)
        else:
            self._plot_spectra(ax, ax2, sigs, fs, win, detrend, seg,
                               method, logx, mark, palette)

        ax.grid(True, alpha=0.3)
        ax.tick_params(labelsize=8)
        self._adjust_layout()
        self.canvas.draw()

        df = self._res.get("_df", 0.0)
        n = self._res.get("_n", 0)
        sel_tag = "    选中时段" if self._sel_note.startswith("选中时段") else ""
        self.status_var.set(
            f"{len(sigs)} 通道    fs={fs:.2f} Hz    N={n}    "
            f"df={df:.3f} Hz    {win}窗    "
            f"{dict(self.DETRENDS)[detrend]}{sel_tag}")
        self._fill_info(sigs, fs, df, n, method, win, seg, scope, mark)

    def _plot_spectra(self, ax, ax2, sigs, fs, win, detrend, seg,
                      method, logx, mark, palette):
        """幅值谱 / dB 谱 / PSD：主图叠各通道，副图画能量累计。"""
        peak_info = []
        for i, (label, x) in enumerate(sigs.items()):
            color = palette[i % len(palette)]
            x = np.asarray(x, dtype=float)
            if method == "psd":
                f, p = _welch_psd(x, fs, win, detrend, seg)
                y = 10 * np.log10(np.maximum(p, 1e-20))
                amp = p
                ylab = "功率谱密度 (dB/Hz)"
            else:
                f, a = _amplitude_spectrum(x, fs, win, detrend)
                amp = a
                if method == "ampdb":
                    y = 20 * np.log10(np.maximum(a, 1e-12))
                    ylab = "幅值 (dB)"
                else:
                    y = a
                    ylab = "幅值 (raw)"
            self._res[label] = dict(f=f, y=y, amp=amp, kind=method,
                                    color=color,
                                    df=float(f[1] - f[0]) if f.size > 1 else 0.0)
            fx, yx = (f[1:], y[1:]) if logx else (f, y)
            ax.plot(fx, yx, color=color, linewidth=1.1, label=label)
            peak_info.append((label, f, y, amp, color))

        # 通道长度可能不一样（应变片 64 点 vs IMU 近千点），
        # 面板级的"分辨率 / 点数"以第一个通道为准，各自的实际 df 存在
        # 每通道结果里，标峰 / 峰表都用自己的
        first = list(sigs)[0]
        self._res["_df"] = self._res[first]["df"]
        self._res["_n"] = int(len(sigs[first]))

        # ---- 主图坐标轴 ----
        if logx:
            ax.set_xscale("log")
            fmin = max(self._res["_df"], 1.0)
            ax.set_xlim(fmin, f[-1] * 1.05)
        else:
            ax.set_xlim(0, f[-1] * 1.02)
        if method != "amp":
            top = max(float(np.nanmax(r["y"])) for r in self._res.values()
                      if isinstance(r, dict) and "y" in r)
            ax.set_ylim(top - 80, top + 6)
        ax.set_xlabel("频率 (Hz)", fontsize=9)
        ax.set_ylabel(ylab, fontsize=9)
        ax.legend(loc="upper right", fontsize=8, framealpha=0.9)

        # ---- 主峰标注（只标「标注通道」，否则六条线全是字）----
        for label, f, y, amp, color in peak_info:
            if label != mark:
                continue
            df = self._res[label]["df"]
            for j in _find_peaks(f, y, k=4, df=df):
                ax.plot([f[j]], [y[j]], "o", ms=5, mfc="none",
                        mec=color, mew=1.4)
                ax.annotate(f"{f[j]:.1f}Hz", (f[j], y[j]),
                            textcoords="offset points", xytext=(0, 7),
                            ha="center", fontsize=7.5, color=color)

        # ---- 副图：能量累计 ----
        if ax2 is None:
            return
        for i, (label, x) in enumerate(sigs.items()):
            color = palette[i % len(palette)]
            r = self._res[label]
            pw = np.asarray(r["amp"], dtype=float) ** 2
            tot = pw.sum()
            if tot <= 0:
                continue
            cum = np.cumsum(pw) / tot * 100.0
            fx, cx = (r["f"][1:], cum[1:]) if logx else (r["f"], cum)
            ax2.plot(fx, cx, color=color, linewidth=1.1)
            self._res[label]["cum"] = cum
        ax2.axhline(90, color="#999999", linestyle="--", linewidth=0.8)
        ax2.set_ylim(0, 105)
        ax2.set_xlabel("频率 (Hz)", fontsize=9)
        ax2.set_ylabel("累计能量 %", fontsize=8.5)
        ax2.set_title("能量累计曲线（与 90% 的交点 = 主要噪声能量的截止频率）",
                      fontsize=8.5, color="#555555")
        ax2.grid(True, alpha=0.3)
        ax2.tick_params(labelsize=7.5)

    def _plot_spectrogram(self, ax, sigs, fs, win, detrend, seg, mark):
        label = mark if mark in sigs else next(iter(sigs))
        f, tt, s = _stft(np.asarray(sigs[label], dtype=float), fs,
                         win, detrend, seg)
        mesh = ax.pcolormesh(tt, f, s, shading="auto", cmap="magma")
        cb = self.fig.colorbar(mesh, ax=ax, pad=0.01)
        cb.set_label("功率谱密度 (dB/Hz)", fontsize=8.5)
        cb.ax.tick_params(labelsize=7.5)
        ax.set_xlabel("时间 (s)", fontsize=9)
        ax.set_ylabel("频率 (Hz)", fontsize=9)
        ax.set_title(f"时频图 — {label}", fontsize=10, fontweight="bold")
        self._res[label] = dict(f=f, kind="spec", t=tt, s=s)
        self._res["_df"] = float(f[1] - f[0]) if f.size > 1 else 0.0
        self._res["_n"] = int(len(sigs[label]))

    # ---------------- 右侧信息栏 ----------------

    def _set_info(self, lines):
        self.info_text.configure(state="normal")
        self.info_text.delete("1.0", tk.END)
        self.info_text.insert(tk.END, "\n".join(lines))
        self.info_text.configure(state="disabled")

    def _fill_info(self, sigs, fs, df, n, method, win, seg, scope, mark):
        nyq = fs / 2.0
        lines = [
            f"采样率 fs : {fs:.2f} Hz",
            f"点数 N    : {n}",
            f"分辨率 df : {df:.3f} Hz",
            f"奈奎斯特  : {nyq:.2f} Hz",
            f"数据范围  : {scope}",
            f"方法/窗   : {self.method_var.get()} / {win}",
            "",
        ]
        note = getattr(self, "_sel_note", "")
        if note:
            lines.append(f"{note}")
            lines.append("")
        for label, x in sigs.items():
            r = self._res.get(label)
            if not r or "f" not in r or "y" not in r:
                continue
            f, y = r["f"], r["y"]
            dfh = r.get("df") or df or 1.0
            idx = _find_peaks(f, y, k=1, df=dfh)
            if idx:
                j = idx[0]
                pk = f"{f[j]:8.2f} {y[j]:9.2f}"
            else:
                pk = f"{'—':>8} {'—':>9}"
            rms = float(np.sqrt(np.mean(np.asarray(x, float) ** 2)))
            lines.append(f"{label:<8} {rms:8.1f}  {pk}")

        # ---- 主峰列表 ----
        r = self._res.get(mark)
        if r and "f" in r and method != "spec":
            f, y, amp = r["f"], r["y"], r["amp"]
            dfm = r.get("df") or df or 1.0
            pw = np.asarray(amp, float) ** 2
            lines += ["", f"── {mark} 主峰 ──",
                      "频率Hz    幅值       能量占比"]
            for j in _find_peaks(f, y, k=6, df=dfm):
                lines.append(f"{f[j]:7.2f}  {y[j]:9.2f}   "
                             f"{_peak_share(f, pw, j, dfm):7.2f}%")

            # ---- 工频 / 谐波 ----
            if method in ("amp", "ampdb") and nyq > 45:
                lines += ["", "── 工频/谐波幅值 ──"]
                for f0 in (50, 100, 150, 200, 250, 300):
                    if f0 >= nyq:
                        break
                    k = int(round(f0 / dfm))
                    if 0 <= k < len(amp):
                        lines.append(f"{f0:4d} Hz : {amp[k]:9.2f}")

        # ---- 能量截止频率 ----
        r = self._res.get(mark)
        if r and "cum" in r:
            f, cum = r["f"], r["cum"]
            lines += ["", "── 能量分布 ──"]
            for pct in (50, 90, 99):
                k = int(np.searchsorted(cum, pct))
                k = min(k, len(f) - 1)
                lines.append(f"{pct:2d}% 能量在 {f[k]:7.2f} Hz 以下")
        self._set_info(lines)

    # ---------------- 导出 ----------------

    def export_csv(self):
        if not self._res or "_n" not in self._res:
            messagebox.showinfo("提示", "没有可导出的频谱，请先点「绘图」",
                                parent=self)
            return
        cols = [(lab, r) for lab, r in self._res.items()
                if isinstance(r, dict) and "f" in r and "y" in r]
        if not cols:
            messagebox.showinfo("提示", "当前方法（时频图）不支持导出频谱 CSV",
                                parent=self)
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="导出频谱", defaultextension=".csv",
            initialfile="频谱.csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        f = cols[0][1]["f"]
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as fp:
                w = csv.writer(fp)
                w.writerow([f"# fs={self.fs_var.get()} Hz  "
                            f"{self.method_var.get()}  {self.win_var.get()}窗  "
                            f"{self.detrend_var.get()}"])
                w.writerow(["频率Hz"] + [lab for lab, _ in cols])
                for i in range(len(f)):
                    w.writerow([f"{f[i]:.4f}"]
                               + [f"{r['y'][i]:.6g}"
                                  for _, r in cols if i < len(r["y"])])
        except OSError as e:
            messagebox.showerror("错误", f"导出失败：\n{e}", parent=self)
            return
        messagebox.showinfo("完成", f"已导出到：\n{path}", parent=self)

    def on_parent_changed(self):
        """主界面切换数据后回调。"""
        self.rebuild_channels()
        if getattr(self, "follow", True):
            self.plot()


# ============================================================
# 3.5 时间查：热床图 + 每次触发明细
# ============================================================

class TimePanel(tk.Frame):
    """时间查日志：左边热床图，右边每次触发的明细 + 按测点统计。

    只关心固件算好的两个差值（都以 Z 轴指令时刻 t_z 为起点）：

        imu_after_z_s      = t_imu  - t_z   指令 → IMU 收到（约 0.10 s）
        z_cmd_to_trigger_s = t_trig - t_z   指令 → 传感器触发（约 0.65 s）

    原始三个时间戳不显示，只在点某一行时放到提示里。
    每个测点按它的全部采集次数统计 **中位数 / 最大值 / 最小值**：
    热床图用中位数上色，格子里三个数一起写出来；右下表逐点列全。
    """

    METRICS = [("both", "两个差值"), ("imu", "imu_after_z_s"),
               ("trig", "z_cmd_to_trigger_s")]
    # 统计量：名字 → 在 (n, 中位, 最大, 最小) 里的下标
    STATS = [("中位数", 1), ("最大值", 2), ("最小值", 3)]
    NAMES = {"d_imu": "imu_after_z_s", "d_trig": "z_cmd_to_trigger_s"}
    TITLES = {"d_imu": "imu_after_z_s = t_imu − t_z",
              "d_trig": "z_cmd_to_trigger_s = t_trig − t_z"}

    # 两种日志的列名 / 标题 / 单位。时间查日志有 t_z/t_imu/t_trig 三个时间戳，
    # probe 日志只有块级 ref_tick，能算的是「采集间隔」和「IMU 窗口」。
    LABELS = {
        "time": dict(
            unit="s",
            metric=METRICS,
            titles=TITLES,
            heads={"d_imu": "imu_after_z (s)", "d_trig": "z_cmd→trig (s)"},
            shorts={"d_imu": "imu", "d_trig": "trig"}),
        "probe_time": dict(
            unit="s",
            metric=[("both", "两个差值"), ("imu", "IMU 相对电机"),
                    ("trig", "撞击段时长")],
            titles={"d_imu": "IMU 开始 − Z 电机开始（正 = IMU 比电机晚开）",
                    "d_trig": "撞击段时长 = 撞击停止 − Z 电机开始"},
            heads={"d_imu": "IMU−电机 (s)", "d_trig": "撞击段 (s)"},
            shorts={"d_imu": "IMU−电机", "d_trig": "撞击段"}),
    }

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self.log = None             # TimeLog
        self._dir = ""
        self._files = []
        self._metric = "both"
        self._color = 1             # 上色用的统计量（1=中位 2=最大 3=最小）
        self._sub = 3               # 格子下方小字用的统计量；0 = 不显示
        self._sel = None            # 明细里选中的 (x, y)，图上画蓝框
        self._stat = {}             # {key: {(x,y): (n, 中位, 最大, 最小)}}
        self._xs = []
        self._ys = []
        self._empty = "正在扫描同目录下文件名带「时间」的日志…"
        self._job = None            # 重绘防抖句柄
        self._lab = self.LABELS["time"]   # 当前日志用哪套列名 / 标题
        self._build()
        self.after(80, self._auto_load)

    # ---------------- 界面 ----------------

    def _build(self):
        F = ("Microsoft YaHei", 9)

        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---------- 第 0 行：测点范围 ----------
        # 和统计页「测点前 [N] 个」一个口径：只保留文件里前 N 个测点，
        # 0 = 全部。日志里常带补测点（±0.25 mm 偏移）或跑到 36 个点，
        # 只关心标称 25 个点时填 25，热床图和两张表都只算这些点。
        r0 = tk.Frame(bar, background=BAR_BG)
        r0.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 0))
        tk.Label(r0, text="测点前", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.npt_var = tk.StringVar(value="0")
        e_npt = ttk.Entry(r0, textvariable=self.npt_var, width=4)
        e_npt.pack(side=tk.LEFT, padx=(3, 0))
        tk.Label(r0, text="个", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(3, 0))
        tk.Label(r0, text="（0 = 全部）", background=BAR_BG,
                 foreground="#777777", font=("Microsoft YaHei", 8)).pack(
            side=tk.LEFT, padx=(6, 0))
        e_npt.bind("<Return>", lambda ev: self._on_npt())
        e_npt.bind("<FocusOut>", lambda ev: self._on_npt())
        ToolTip(e_npt,
                "只算前 N 个测点，默认 0 = 全部算。\n"
                "填 25 就只保留测点 1~25 的行（热床图、明细表、按测点统计\n"
                "都只含这些点），后面的测点直接不画。\n"
                "测点顺序按文件里的记录顺序。改完按回车生效。")

        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(4, 5))

        tk.Label(r1, text="文件：", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.file_var = tk.StringVar(value="")
        self.file_combo = ttk.Combobox(r1, textvariable=self.file_var, width=36,
                                       state="readonly")
        self.file_combo.pack(side=tk.LEFT, padx=(0, 4))
        self.file_combo.bind("<<ComboboxSelected>>", self._on_file_pick)
        ToolTip(self.file_combo,
                "列出同目录下所有文件名带「时间」的日志（时间查 / 时间差）。\n"
                "换一个文件，热床图和两张表立刻重算。")

        ttk.Button(r1, text="浏览…", width=7, style="Quick.TButton",
                   command=self._browse).pack(side=tk.LEFT, padx=2)
        b_ref = ttk.Button(r1, text="刷新", width=6, style="Quick.TButton",
                           command=self._rescan)
        b_ref.pack(side=tk.LEFT, padx=2)
        ToolTip(b_ref, "重新扫描同目录，找新导出的时间查日志。")

        ttk.Separator(r1, orient="vertical").pack(side=tk.LEFT, fill=tk.Y,
                                                  padx=8, pady=2)

        tk.Label(r1, text="指标：", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.metric_var = tk.StringVar(value=self.METRICS[0][1])
        cb = ttk.Combobox(r1, textvariable=self.metric_var, width=18,
                          state="readonly", values=[v for _, v in self.METRICS])
        cb.pack(side=tk.LEFT)
        cb.bind("<<ComboboxSelected>>", self._on_metric)
        self.metric_cb = cb          # 换日志类型时改 values（见 _apply_labels）
        ToolTip(cb,
                "两个差值：上下两张热床图，一张一个指标。\n"
                "单看一个：只画一张，格子更大、字更清楚。")

        ttk.Separator(r1, orient="vertical").pack(side=tk.LEFT, fill=tk.Y,
                                                  padx=8, pady=2)

        tk.Label(r1, text="上色：", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.color_var = tk.StringVar(value=self.STATS[0][0])
        cb_c = ttk.Combobox(r1, textvariable=self.color_var, width=7,
                            state="readonly",
                            values=[n for n, _ in self.STATS])
        cb_c.pack(side=tk.LEFT)
        cb_c.bind("<<ComboboxSelected>>", self._on_stat_pick)
        ToolTip(cb_c,
                "热床图按哪个统计量上色，格子里的大字也是它。\n"
                "默认中位数；换成最小值可以看「最乐观」的那一次，\n"
                "换成最大值看最坏的一次。")

        tk.Label(r1, text="副值：", background=BAR_BG,
                 font=F).pack(side=tk.LEFT, padx=(8, 0))
        self.sub_var = tk.StringVar(value="最小值")
        cb_s = ttk.Combobox(r1, textvariable=self.sub_var, width=7,
                            state="readonly",
                            values=[n for n, _ in self.STATS] + ["不显示"])
        cb_s.pack(side=tk.LEFT)
        cb_s.bind("<<ComboboxSelected>>", self._on_stat_pick)
        ToolTip(cb_s,
                "格子下方那行小字显示哪个统计量。\n"
                "默认最小值；选「不显示」就只留上面的大字。")

        self.info_var = tk.StringVar(value="")
        tk.Label(r1, textvariable=self.info_var, background=BAR_BG,
                 foreground="#555555", font=F).pack(side=tk.RIGHT, padx=(6, 2))

        # ---------- 主体：左图 / 右表 ----------
        body = tk.PanedWindow(self, orient="horizontal", sashwidth=6,
                              bg="#dcdcdc", bd=0)
        body.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))

        left = tk.Frame(body, bg="#ffffff")
        right = tk.Frame(body, bg="#f5f5f5")
        body.add(left, stretch="always", minsize=420)
        body.add(right, stretch="never", minsize=380, width=520)

        self.fig = Figure(figsize=(8.4, 6.4), dpi=100)
        self.canvas = FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        # 拖动窗口时 <Configure> 会连发几十次，每次重画整张热图会卡，
        # 攒 180 ms 再画一次。
        self.canvas.get_tk_widget().bind("<Configure>", self._on_resize,
                                         add="+")

        # 右侧上下两块：明细 / 按测点统计
        rp = tk.PanedWindow(right, orient="vertical", sashwidth=6,
                            bg="#dcdcdc", bd=0)
        rp.pack(fill=tk.BOTH, expand=True)
        top = tk.Frame(rp, bg="#f5f5f5")
        bot = tk.Frame(rp, bg="#f5f5f5")
        rp.add(top, stretch="always", minsize=190)
        rp.add(bot, stretch="always", minsize=150)

        tk.Label(top, text="每次触发明细", bg="#f5f5f5",
                 font=("Microsoft YaHei", 9, "bold"), anchor="w").pack(
            fill=tk.X, padx=2, pady=(2, 2))

        box = tk.Frame(top, bg="#f5f5f5")
        box.pack(fill=tk.BOTH, expand=True)
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        cols = ("n", "run", "sample", "x", "y", "d_imu", "d_trig")
        heads = ("#", "run", "sample", "X", "Y",
                 "imu_after_z (s)", "z_cmd→trig (s)")
        widths = (42, 46, 56, 52, 52, 118, 118)
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=10)
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, minwidth=40, anchor="center",
                             stretch=False)
        self.tree.tag_configure("odd", background="#fafafa")
        self.tree.tag_configure("hi", background="#ffe9a8")
        sbv = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sbh = ttk.Scrollbar(box, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sbv.set, xscrollcommand=sbh.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._on_row_pick)

        tk.Label(bot, text="按测点统计（中位 / 最大 / 最小，单位 s）",
                 bg="#f5f5f5", font=("Microsoft YaHei", 9, "bold"),
                 anchor="w").pack(fill=tk.X, padx=2, pady=(2, 2))

        box2 = tk.Frame(bot, bg="#f5f5f5")
        box2.pack(fill=tk.BOTH, expand=True)
        box2.rowconfigure(0, weight=1)
        box2.columnconfigure(0, weight=1)
        scols = ("x", "y", "n", "i_med", "i_max", "i_min",
                 "t_med", "t_max", "t_min")
        sheads = ("X", "Y", "n", "imu 中位", "imu 最大", "imu 最小",
                  "trig 中位", "trig 最大", "trig 最小")
        self.stree = ttk.Treeview(box2, columns=scols, show="headings", height=8)
        for c, h in zip(scols, sheads):
            self.stree.heading(c, text=h)
            # 100 起步：「IMU−电机 中位」这种长表头 80 会被截成「IMU−电机 中」
            self.stree.column(c, width=100 if c not in ("x", "y", "n") else 42,
                              minwidth=40, anchor="center", stretch=False)
        self.stree.tag_configure("odd", background="#fafafa")
        sbv2 = ttk.Scrollbar(box2, orient="vertical", command=self.stree.yview)
        sbh2 = ttk.Scrollbar(box2, orient="horizontal", command=self.stree.xview)
        self.stree.configure(yscrollcommand=sbv2.set, xscrollcommand=sbh2.set)
        self.stree.grid(row=0, column=0, sticky="nsew")
        sbv2.grid(row=0, column=1, sticky="ns")
        sbh2.grid(row=1, column=0, sticky="ew")

    # ---------------- 文件 ----------------

    def _base_dir(self):
        if self._dir:
            return self._dir
        log = getattr(self.viewer, "log", None)
        p = getattr(log, "path", "") if log is not None else ""
        return os.path.dirname(p) if p else os.getcwd()

    def _scan(self):
        d = self._base_dir()
        try:
            # 文件名按「时间」认（时间查 / 时间差 都有人叫），
            # 真正是不是这种格式由 load_log 解析结果说了算。
            names = sorted(n for n in os.listdir(d)
                           if n.lower().endswith(".log") and "时间" in n)
        except OSError:
            names = []
        self._files = [os.path.join(d, n) for n in names]
        self.file_combo["values"] = names
        return names

    def _rescan(self):
        keep = self.file_var.get()
        names = self._scan()
        if keep in names:
            self.file_var.set(keep)
        elif names:
            self.file_var.set(names[0])
            self.load_path(self._files[0])

    def _auto_load(self):
        if self.log is not None and self.log.rows:
            return                  # 打开文件时已经直接传进来了，别重复解析
        log = getattr(self.viewer, "log", None)
        if isinstance(log, TimeLog):
            self.load_log(log)
            return
        # probe 日志：用块级 ref_tick / IMU 窗口当场算一份时序，不用另找文件
        if isinstance(log, ProbeLog) or (
                getattr(log, "fmt", "") == "merge"
                and "probe" in (getattr(log, "formats", None) or ())):
            self.load_viewer_log(log)
            if self.log is not None and self.log.rows:
                return
        p = getattr(log, "path", "") if log is not None else ""
        if p:
            self._dir = os.path.dirname(p)
        names = self._scan()
        if names:
            self.file_var.set(names[0])
            self.load_path(self._files[0])
        else:
            self._empty = ("同目录下没有找到文件名带「时间」的日志。\n"
                           "点上面的「浏览…」直接选一个文件。")
            self._plot()

    def load_viewer_log(self, log):
        """主窗口换了文件：probe 日志就把它的块级时序接到时间页。

        单文件走 ProbeTimingLog；文件夹模式（FolderLog）逐个文件抽完再接起来。
        网格 / 采集记录没有块级时间戳，这里不动（保持原来的内容）。
        """
        tl = None
        if isinstance(log, ProbeLog):
            tl = parse_probe_timing(log)
        elif getattr(log, "fmt", "") == "merge":
            # 文件夹里得真有 probe 文件才去逐个解析（网格文件夹没有块级时间戳）
            if "probe" not in (getattr(log, "formats", None) or ()):
                return
            tl = merge_probe_timing(getattr(log, "paths", None))
        else:
            # 换成了网格 / 采集记录：要是当前显示的正是上一个 probe 文件的时序，
            # 就清掉，免得看着旧文件的时间以为新文件也这样。
            if getattr(self.log, "fmt", "") == "probe_time":
                self.log = None
                self._empty = ("当前文件没有块级时间戳。\n"
                               "打开 probe 日志或时间查日志再看这一页。")
                self._reload()
            return
        if tl is not None and tl.rows:
            self.load_log(tl)
        else:
            self.log = None
            self._empty = "这个日志里没有 ref_tick / ref_time，取不到采集时刻。"
            self._reload()

    def _on_file_pick(self, _evt=None):
        name = self.file_var.get()
        for p in self._files:
            if os.path.basename(p) == name:
                self.load_path(p)
                return

    def _browse(self):
        p = filedialog.askopenfilename(
            title="选择时间查 / 时间差日志",
            initialdir=self._base_dir(),
            filetypes=[("时间日志", "*时间*.log"), ("日志文件", "*.log"),
                       ("所有文件", "*.*")])
        if p:
            self.load_path(p)

    def load_path(self, path):
        try:
            log = load_log(path)
        except Exception as e:      # noqa: BLE001
            messagebox.showerror("错误", f"解析时间查日志失败：\n{e}",
                                 parent=self)
            return
        # probe 日志也能看：没有 t_z/t_imu/t_trig，改用「采集间隔 / IMU 窗口」
        if getattr(log, "fmt", "") == "probe":
            tl = parse_probe_timing(path)
            if not tl.rows:
                messagebox.showerror(
                    "取不到时间",
                    "这个 probe 日志里没有 ref_tick / ref_time，\n"
                    "拿不到每次采集的时刻。",
                    parent=self)
                return
            log = tl
        if getattr(log, "fmt", "") not in ("time", "probe_time"):
            messagebox.showerror(
                "不是时间日志",
                "这个文件里既没有「run=… sample=… t_z=…」这样的行，\n"
                "也不是带 ref_tick 的 probe 日志。\n"
                "时间页只认这两种：\n"
                "  · 时间查日志（每次触发一行的纯时间戳文件）\n"
                "  · probe 日志（每块开头有 ref_time / ref_tick）",
                parent=self)
            return
        self.load_log(log)

    def load_log(self, log):
        if self.log is not None and self.log is not log:
            try:
                self.log.close()
            except Exception:       # noqa: BLE001
                pass
        self.log = log
        self._apply_labels(getattr(log, "time_labels", "time"))
        self._dir = os.path.dirname(log.path) or self._dir
        names = self._scan()
        self.file_var.set(os.path.basename(log.path))
        if not names:
            self.file_combo["values"] = [os.path.basename(log.path)]
            self.file_var.set(os.path.basename(log.path))
        self._sel = None
        self._reload()

    def _apply_labels(self, key):
        """换一套列名 / 标题（时间查日志 vs probe 日志的指标含义不同）。"""
        lab = self.LABELS.get(key, self.LABELS["time"])
        self._lab = lab
        try:
            self.metric_cb.configure(values=[v for _, v in lab["metric"]])
            self.metric_var.set(lab["metric"][0][1])
            self._metric = lab["metric"][0][0]
            self.tree.heading("d_imu", text=lab["heads"]["d_imu"])
            self.tree.heading("d_trig", text=lab["heads"]["d_trig"])
            si = lab["shorts"]["d_imu"]
            st = lab["shorts"]["d_trig"]
            for c, s in zip(("i_med", "i_max", "i_min"), ("中位", "最大", "最小")):
                self.stree.heading(c, text="%s %s" % (si, s))
            for c, s in zip(("t_med", "t_max", "t_min"), ("中位", "最大", "最小")):
                self.stree.heading(c, text="%s %s" % (st, s))
        except tk.TclError:
            pass

    # ---------------- 测点范围 ----------------

    def _npt(self):
        """「测点前 N 个」的当前值（0 = 全部）。"""
        try:
            v = int(round(float(str(self.npt_var.get()).strip() or 0)))
        except (TypeError, ValueError):
            v = 0
        return max(0, v)

    def _on_npt(self):
        v = self._npt()
        self.npt_var.set(str(v))        # 非数字 / 负数当场规整回去
        self._sel = None
        self._reload()

    def _excluded_xy(self):
        """主窗口「测点」里取消勾选的测点 → {(x, y)}。

        时间页读的是同目录下另一份「时间」日志，行里只有 (x, y) 没有测点号，
        所以用主日志的 points 把测点号翻译成坐标，再按坐标过滤。
        坐标统一保留 3 位小数，避免 40 和 40.0 这种浮点差异漏掉一行。
        """
        ex = set(getattr(self.viewer, "_calc_excluded", ()) or ())
        if not ex:
            return set()
        # 优先用时间日志自己的测点表，没有就退回主日志的
        pts = (list(getattr(self.log, "points", None) or [])
               or list(getattr(getattr(self.viewer, "log", None),
                               "points", None) or []))
        out = set()
        for p in pts:
            if p.get("point") in ex:
                try:
                    out.add((round(float(p.get("x")), 3),
                             round(float(p.get("y")), 3)))
                except (TypeError, ValueError):
                    continue
        return out

    def _rows(self):
        """当前该显示的行：按「测点前 N 个」+ 主窗口的全局排除过滤。

        测点顺序取 `log.points`（就是文件里的记录顺序）。N=0 时原样返回，
        免得每次都复制一遍大列表。
        """
        rows = self.log.rows if self.log is not None else []
        n = self._npt()
        if (n > 0 or self._excluded_xy()) and rows:
            keep = None
            if n > 0:
                pts = list(getattr(self.log, "points", None) or [])[:n]
                keep = {(round(float(p["x"]), 3), round(float(p["y"]), 3))
                        for p in pts}
                rows = [r for r in rows
                        if (round(float(r["x"]), 3), round(float(r["y"]), 3)) in keep]
            ex = self._excluded_xy()
            if ex:
                rows = [r for r in rows
                        if (round(float(r["x"]), 3), round(float(r["y"]), 3)) not in ex]
        return rows

    # ---------------- 计算 ----------------

    def _metric_keys(self):
        return {"both": ["d_imu", "d_trig"], "imu": ["d_imu"],
                "trig": ["d_trig"]}.get(self._metric, ["d_imu"])

    def _on_metric(self, _evt=None):
        for k, v in self._lab["metric"]:
            if v == self.metric_var.get():
                self._metric = k
                break
        self._plot()

    def _on_stat_pick(self, _evt=None):
        for n, i in self.STATS:
            if n == self.color_var.get():
                self._color = i
            if n == self.sub_var.get():
                self._sub = i
        if self.sub_var.get() == "不显示":
            self._sub = 0
        self._plot()

    def _compute(self):
        self._stat = {}
        rows = self._rows()
        self._xs = sorted({r["x"] for r in rows})
        self._ys = sorted({r["y"] for r in rows})
        for key in ("d_imu", "d_trig"):
            buckets = {}
            for r in rows:
                buckets.setdefault((r["x"], r["y"]), []).append(r[key])
            out = {}
            for xy, vals in buckets.items():
                a = np.asarray([v for v in vals if np.isfinite(v)], dtype=float)
                if a.size == 0:
                    continue
                out[xy] = (int(a.size), float(np.median(a)),
                           float(a.max()), float(a.min()))
            self._stat[key] = out

    # ---------------- 填充 ----------------

    def _reload(self):
        self._compute()
        self._fill_detail()
        self._fill_stat()
        self._update_info()
        self._plot()

    def _fill_detail(self):
        self.tree.delete(*self.tree.get_children())
        rows = self._rows()
        for i, r in enumerate(rows):
            tags = ("odd",) if i % 2 else ()
            self.tree.insert("", "end", iid=str(i), tags=tags, values=(
                i + 1, r["run"], r["sample"], "%.0f" % r["x"], "%.0f" % r["y"],
                self._fmt(r["d_imu"]), self._fmt(r["d_trig"])))

    def _fill_stat(self):
        self.stree.delete(*self.stree.get_children())
        for i, y in enumerate(self._ys):
            for x in self._xs:
                im = self._stat.get("d_imu", {}).get((x, y))
                tg = self._stat.get("d_trig", {}).get((x, y))
                n = (im or tg or (0,))[0]
                tags = ("odd",) if i % 2 else ()
                self.stree.insert("", "end", tags=tags, values=(
                    "%.0f" % x, "%.0f" % y, n,
                    self._fmt(im[1]) if im else "—",
                    self._fmt(im[2]) if im else "—",
                    self._fmt(im[3]) if im else "—",
                    self._fmt(tg[1]) if tg else "—",
                    self._fmt(tg[2]) if tg else "—",
                    self._fmt(tg[3]) if tg else "—"))

    @staticmethod
    def _fmt(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return "—"
        if not np.isfinite(v):
            return "—"
        return "%.4f" % v

    def _update_info(self):
        if self.log is None:
            self.info_var.set("")
            return
        rows = self._rows()
        n = len(rows)
        pts = len(self._xs) * len(self._ys)
        per = {}
        for r in rows:
            per[(r["x"], r["y"])] = per.get((r["x"], r["y"]), 0) + 1
        cnts = sorted(set(per.values()))
        ctext = "/".join(str(c) for c in cnts)
        txt = "%d 测点 · %d 次触发 · 每点 %s 次" % (len(per) or pts, n, ctext)
        npt = self._npt()
        if npt > 0:
            total = len(list(getattr(self.log, "points", None) or []))
            txt += "　·　只算前 %d/%d 个测点" % (min(npt, total), total)
        # 缺哪个块头字段不写在这里（标签会被挤掉），图中间已经说全了
        self.info_var.set(txt)

    # ---------------- 画图 ----------------

    def _plot(self):
        if Figure is None:          # matplotlib 还没就绪
            return
        self.fig.clear()
        rows = self._rows()
        if self.log is None or not rows:
            ax = self.fig.add_subplot(111)
            ax.axis("off")
            msg = self._empty
            if self.log is not None and self.log.rows:
                # 有数据但被「测点前 N 个」筛空了（N 比实际测点数还小）
                msg = ("「测点前 %d 个」把这些行都筛掉了。\n"
                       "填 0 看全部，或填大一点的数。" % self._npt())
            ax.text(0.5, 0.5, msg, ha="center", va="center",
                    fontsize=11.5, color="#888888", linespacing=1.8)
            self.canvas.draw_idle()
            return

        import matplotlib
        from matplotlib.patches import Rectangle
        # 有行、但两个指标全是 NaN：多半是固件块头里没写这几组时刻。
        # 直接说清楚缺什么，别让人对着空图猜。
        if not any(self._stat.get(k) for k in ("d_imu", "d_trig")):
            miss = list(getattr(self.log, "missing", None) or [])
            if miss:
                msg = ("这两个差值算不出来：块头里没有 %s。\n"
                       "等固件把「Z 电机开始 / IMU 开始 / 撞击停止」的时刻"
                       "写进块头，这一页就自动有数。\n\n"
                       "（现在能看的是「波形 / 数据表 / 统计」三页）"
                       % " / ".join(miss))
            else:
                msg = "所有块里这几个时间字段都是空的。"
            ax = self.fig.add_subplot(111)
            ax.axis("off")
            ax.text(0.5, 0.45, msg, ha="center", va="center",
                    fontsize=11.0, color="#888888", linespacing=1.9)
            # 占位图也留标题：不然一进这一页只剩一段灰字，看不出是哪两个指标
            ax.set_title("\n".join(self._lab["titles"].get(k, k)
                                   for k in self._metric_keys()),
                         fontsize=10.2, pad=10)
            self.canvas.draw_idle()
            return
        try:
            cmap = matplotlib.colormaps["RdYlGn_r"].copy()
        except Exception:           # noqa: BLE001  老版本 matplotlib
            cmap = matplotlib.cm.get_cmap("RdYlGn_r").copy()
        cmap.set_bad("#eceff1")

        keys = self._metric_keys()
        nx, ny = len(self._xs), len(self._ys)
        big = len(keys) == 1
        for k, key in enumerate(keys):
            st = self._stat.get(key, {})
            # 两个指标上下叠：左栏宽约 600 px，并排时每张只剩 300 px、
            # 格子 40 px 放不下两行字；上下叠每格 60 px，反而更宽裕。
            ax = self.fig.add_subplot(len(keys), 1, k + 1)
            ci = self._color          # 上色 + 大字用这个统计量
            si = self._sub            # 下方小字用这个（0 = 不显示）
            K = np.full((ny, nx), np.nan, dtype=float)
            for (x, y), cell in st.items():
                if x in self._xs and y in self._ys:
                    K[self._ys.index(y), self._xs.index(x)] = cell[ci]
            vals = [v[ci] for v in st.values() if np.isfinite(v[ci])]
            if vals:
                vmin, vmax = min(vals), max(vals)
                if vmax - vmin < 1e-9:
                    vmin -= 0.005
                    vmax += 0.005
                pad = (vmax - vmin) * 0.10
                vmin, vmax = vmin - pad, vmax + pad
            else:
                vmin, vmax = 0.0, 1.0
            # aspect="auto"：格子填满子图框。用 equal 时 5×5 被锁成正方形，
            # 上下叠两张就只能各占画布高度的一半，左右再各空出三分之一，
            # 整页看着像被挤在中间一条竖带里。
            im = ax.imshow(K, origin="lower", cmap=cmap, vmin=vmin, vmax=vmax,
                           aspect="auto", interpolation="nearest")

            for j, y in enumerate(self._ys):
                for i, x in enumerate(self._xs):
                    cell = st.get((x, y))
                    if cell is None:
                        continue
                    cv = cell[ci]
                    frac = (cv - vmin) / (vmax - vmin) if vmax > vmin else .5
                    # 字色跟着格子底色走：RdYlGn_r 两端（深绿/深红）都偏暗，
                    # 按感知亮度判断，别只看 frac —— 深绿格配黑字根本看不清。
                    rgb = cmap(frac)[:3]
                    lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
                    fg = "#ffffff" if lum < 0.55 else "#1b1b1b"
                    # 主值（中位数）在上，最大/最小一行小字在下。
                    # 副值只保留 3 位小数：格子宽约 70 px，4 位会顶到相邻格子。
                    ax.text(i, j + (0.15 if big else 0.18), "%.4f" % cv,
                            ha="center", va="center",
                            fontsize=11.6 if big else 9.8,
                            fontweight="bold", color=fg)
                    if si:
                        ax.text(i, j - (0.19 if big else 0.22),
                                "%.4f" % cell[si],
                                ha="center", va="center",
                                fontsize=8.0 if big else 6.6, color=fg)

            ax.set_xticks(range(nx))
            ax.set_xticklabels(["%.0f" % v for v in self._xs], fontsize=8.5)
            ax.set_yticks(range(ny))
            ax.set_yticklabels(["%.0f" % v for v in self._ys], fontsize=8.5)
            ax.set_xticks(np.arange(-.5, nx, 1), minor=True)
            ax.set_yticks(np.arange(-.5, ny, 1), minor=True)
            ax.grid(which="minor", color="white", lw=2.0)
            ax.tick_params(which="both", length=0)
            ax.set_xlabel("X (mm)", fontsize=9)
            ax.set_ylabel("Y (mm)", fontsize=9)
            cname = self.color_var.get()
            label = cname + ((" / " + self.sub_var.get()) if si else "")
            ax.set_title("%s\n格内：%s（%s）"
                         % (self._lab["titles"].get(key, key), label,
                            self._lab["unit"]),
                         fontsize=10.2 if big else 9.4, pad=6)

            if self._sel is not None and self._sel in st:
                x, y = self._sel
                if x in self._xs and y in self._ys:
                    i, j = self._xs.index(x), self._ys.index(y)
                    ax.add_patch(Rectangle((i - .5, j - .5), 1, 1, fill=False,
                                           ec="#1565c0", lw=2.6, zorder=5))

            cb = self.fig.colorbar(im, ax=ax, fraction=0.032, pad=0.015)
            cb.set_label("%s (s)" % self.color_var.get(), fontsize=8.5)
            cb.ax.tick_params(labelsize=8)

        if len(keys) == 1:
            self.fig.subplots_adjust(left=0.10, right=0.855, top=0.925,
                                     bottom=0.075)
        else:
            # right 要留够色标 + 竖排标签（「中位数 (s)」比「中位 (s)」宽）
            self.fig.subplots_adjust(left=0.075, right=0.825, top=0.945,
                                     bottom=0.065, hspace=0.40)
        self.canvas.draw_idle()

    def _on_resize(self, _evt=None):
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except Exception:       # noqa: BLE001
                pass
        self._job = self.after(180, self._plot)

    def _on_row_pick(self, _evt=None):
        sel = self.tree.selection()
        if not sel:
            return
        try:
            r = self._rows()[int(sel[0])]   # iid 是**过滤后**的下标
        except (ValueError, IndexError):
            return
        self._sel = (r["x"], r["y"])
        self._plot()


# ============================================================
# 3b. 网床平面图（每次调平结束的 25 点结果）
# ============================================================

class MeshPanel(tk.Frame):
    """网床：左边「实测面」、右边「拟合面」，再加一张 25 点明细表。

    数据不是波形，而是固件每次调平结束后追加在日志末尾的那段网床结果
    （格式见 _parse_mesh_block）：
        X,Y,SOURCE,MESH_Z,FIT_Z,ERROR
    25 个点里 SOURCE=probe 是真测的，fit/idw 是缺角补点、由固件预测的。
    **补点行的 MESH_Z 不是实测**：固件会把预测值回填进这一列（与 FIT_Z 逐位
    相同、ERROR 为空），所以实测面和表格都只认 probe 点，补点位置留空。

    拟合公式可调：阶数 1~4、含不含交叉项、只用实测点还是全部点。
    默认「2 阶 + 含交叉项 + 只用实测点」= 固件 fit_quadratic_surface 那 6 项，
    所以算出来的拟合值应该和固件写出的 FIT_Z 基本一致；状态栏给出
    「与固件 FIT_Z 最大差」，对不上就说明口径理解偏了。
    """

    ORDERS = ["1 阶 · 平面 3 项", "2 阶 · 二次曲面 6 项",
              "3 阶 · 三次曲面 10 项", "4 阶 · 四次曲面 15 项"]

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._blocks = []
        self._key = None            # 当前日志的网床块指纹，判断要不要重建下拉
        self._narrow = None         # 画布是否窄到要上下叠放（<620px）
        self._build()

    # ---------------- 界面 ----------------

    def _build(self):
        F = ("Microsoft YaHei", 9)
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))
        tk.Label(r1, text="第几次调平", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        self.idx_var = tk.StringVar()
        self.idx_cb = ttk.Combobox(r1, textvariable=self.idx_var, state="readonly",
                                   width=30)
        self.idx_cb.pack(side=tk.LEFT, padx=(4, 12))
        self.idx_cb.bind("<<ComboboxSelected>>", lambda ev: self.plot())
        ToolTip(self.idx_cb,
                "日志里每次调平结束都会追加一段网床结果，这里按出现顺序列出。\n"
                "默认选最后一次（最新那次调平）。")

        tk.Label(r1, text="拟合公式", background=BAR_BG,
                 font=F).pack(side=tk.LEFT)
        self.order_var = tk.StringVar(value=self.ORDERS[1])
        self.order_cb = ttk.Combobox(r1, textvariable=self.order_var,
                                     state="readonly", values=self.ORDERS,
                                     width=16)
        self.order_cb.pack(side=tk.LEFT, padx=(4, 8))
        self.order_cb.bind("<<ComboboxSelected>>", lambda ev: self.plot())
        ToolTip(self.order_cb,
                "拟合曲面的多项式阶数（z 对 x、y 的多项式）：\n"
                "1 阶 = 平面；2 阶 = 二次曲面（固件补点就是这 6 项）；\n"
                "3 / 4 阶能贴得更紧，但只有 25 个点，阶数越高越容易把噪声也拟合进去。")

        self.cross_var = tk.BooleanVar(value=True)
        cb = ttk.Checkbutton(r1, text="含交叉项", variable=self.cross_var,
                             command=self.plot)
        cb.pack(side=tk.LEFT)
        ToolTip(cb,
                "勾上：2 阶是 1, u, v, u², uv, v² 六项（固件口径）。\n"
                "去掉：不要 u·v、u²·v 这类交叉项，2 阶只剩 5 项。")

        self.meas_var = tk.BooleanVar(value=True)

        r2 = tk.Frame(bar, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))
        self.status_var = tk.StringVar(value="")
        self.formula_var = tk.StringVar(value="")
        # 状态 + 公式合并成一个两行 Label：分成两个 Label 时下面那行会被
        # 父框架的高度吃掉一半（Tk 按首行高度请求，第二行被截）。
        self.info_var = tk.StringVar(value="")
        # 重算按钮放状态行右端：1000px 宽的窗口里，选项行再塞一个按钮就挤出界
        b = ttk.Button(r2, text="重算", style="GV.TButton", command=self.plot)
        b.pack(side=tk.RIGHT, padx=(8, 0))
        cb2 = ttk.Checkbutton(r2, text="只用实测点拟合", variable=self.meas_var,
                              command=self.plot)
        cb2.pack(side=tk.RIGHT, padx=(10, 0))
        ToolTip(cb2,
                "勾上：只用 SOURCE=probe 的点拟合，再把 fit/idw 点当未知量预测 ——\n"
                "这才是固件补点的真实过程（缺角那几个点本来就没参与拟合）。\n"
                "去掉：25 个点一起拟合；注意补点行的 MESH_Z 是固件回填的预测值，\n"
                "不是实测，混进来等于用预测值去约束拟合，只适合看整体形状。")
        self._info_lbl = tk.Label(r2, textvariable=self.info_var, anchor="w",
                                  background=BAR_BG, foreground="#333333",
                                  font=("Microsoft YaHei", 9), justify="left")
        self._info_lbl.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        r2.bind("<Configure>", self._on_bar_resize)

        body = tk.Frame(self, bg="#ffffff")
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        # 右边表格先 pack（一行混用 LEFT/RIGHT 时先摆 RIGHT 的内容）
        right = tk.Frame(body, width=360, bg="#fafafa")
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)
        self._build_table(right)

        left = tk.Frame(body, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.fig = Figure(figsize=(8.6, 4.6), dpi=100)
        # 用 add_axes 显式铺满：subplot + 3D 会在宽扁画布里留一大片空白
        # 两图之间留 5% 空隙给左边图的 Z 刻度；右边图右边也留一点
        self.ax_real = self.fig.add_axes([0.025, 0.030, 0.435, 0.860],
                                         projection="3d")
        self.ax_fit = self.fig.add_axes([0.525, 0.030, 0.435, 0.860],
                                        projection="3d")
        self.canvas = FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._relayout_job = None
        self.canvas.get_tk_widget().bind("<Configure>", self._on_canvas_resize,
                                         add="+")
        tbf = tk.Frame(left)
        tbf.pack(side=tk.BOTTOM, fill=tk.X)
        NavigationToolbar2Tk(self.canvas, tbf)

    def _on_canvas_resize(self, event):
        """画布变窄时改成上下叠放：并排时每张只剩 170px，刻度全挤在一起。"""
        if self._relayout_job is not None:
            try:
                self.after_cancel(self._relayout_job)
            except tk.TclError:
                pass
        self._relayout_job = self.after(140, lambda: self._apply_layout(event.width))

    def _apply_layout(self, w=None):
        """宽画布左右并排；窄画布（<620px）上下叠放，并换小一号字。"""
        self._relayout_job = None
        if w is None:
            w = self.canvas.get_tk_widget().winfo_width()
        narrow = w < 620
        try:
            if not narrow:
                self.ax_real.set_position([0.025, 0.030, 0.435, 0.860])
                self.ax_fit.set_position([0.525, 0.030, 0.435, 0.860])
            else:
                self.ax_real.set_position([0.050, 0.517, 0.890, 0.435])
                self.ax_fit.set_position([0.050, 0.038, 0.890, 0.435])
        except (ValueError, AttributeError):
            return
        if narrow != getattr(self, "_narrow", None):
            self._narrow = narrow
            if self._blocks:
                try:
                    self.plot()          # 字号/标题按宽窄换一套
                    return
                except Exception:        # noqa: BLE001
                    pass
        self.canvas.draw_idle()

    def _build_table(self, parent):
        tk.Label(parent, text="25 点明细", background="#fafafa", foreground="#333333",
                 font=("Microsoft YaHei", 9, "bold")).pack(anchor="w", padx=8,
                                                           pady=(8, 0))
        tk.Label(parent, text="★ = 该点没实测，由曲面补出", background="#fafafa",
                 foreground="#c00000", font=("Microsoft YaHei", 8)).pack(
            anchor="w", padx=8, pady=(0, 2))
        holder = tk.Frame(parent, bg="#fafafa")
        holder.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=(8, 4), pady=(2, 8))
        self.tbl = tk.Text(holder, wrap="none", font=("Consolas", 9), bd=0,
                           background="#ffffff", highlightthickness=1,
                           highlightbackground="#e0e0e0",
                           tabs=(70, 136, 198, 256))
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.tbl.yview)
        self.tbl.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tbl.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tbl.tag_configure("head", font=("Consolas", 9, "bold"),
                               background="#f0f0f0", foreground="#333333")
        self.tbl.tag_configure("pred", foreground="#c00000")
        self.tbl.tag_configure("sum", background="#f7f7f7", foreground="#333333")
        self.tbl.configure(state="disabled")

    def _on_bar_resize(self, event):
        """状态行 / 公式行随窗口宽度换行，别被右边缘硬切。"""
        w = max(240, int(event.width) - 196)
        try:
            self._info_lbl.configure(wraplength=w)
        except tk.TclError:
            pass

    def _sync_info(self):
        """状态行 + 公式行合成一个两行文本。"""
        s = self.status_var.get()
        f = self.formula_var.get()
        self.info_var.set(s + (("\n" + f) if f else ""))

    # ---------------- 取数 ----------------

    def on_show(self):
        """切到本页：重新从当前日志取网床块，当前选择尽量保持不变。"""
        log = getattr(self.viewer, "log", None)
        blocks = list(getattr(log, "mesh_blocks", None) or [])
        key = (getattr(log, "path", ""), len(blocks),
               blocks[0]["time"] if blocks else "",
               blocks[-1]["time"] if blocks else "")
        if key != self._key:
            self._key = key
            self._blocks = blocks
            self._refresh_combo()
        if not self._blocks:
            self.status_var.set("这份日志里没有网床数据")
            self.formula_var.set("")
            self._sync_info()
            self._fill_table([], [], None)
            self._draw_empty("这份日志里没有网床数据\n"
                             "（只有 probe 日志、并且调平结束后才会追加\n"
                             "X,Y,SOURCE,MESH_Z,FIT_Z,ERROR 那一段）")
            return
        self.plot()

    def _refresh_combo(self):
        labels = []
        for i, b in enumerate(self._blocks):
            t = (b.get("time") or "无时间").strip()
            # 只留 HH:MM:SS：日期对一堆「第 N 次」没有区分度，还占宽
            if " " in t:
                t = t.split(" ")[-1]
            nf = sum(1 for r in b["rows"] if r["src"] != "probe")
            labels.append("第 %d 次 · %s · %d 点%s"
                          % (i + 1, t, len(b["rows"]),
                             ("（%d 预测）" % nf) if nf else ""))
        self.idx_cb.configure(values=labels)
        if labels:
            # 默认看最后一次调平的结果
            self.idx_cb.current(len(labels) - 1)
            self.idx_var.set(labels[-1])
        else:
            self.idx_var.set("")

    def _cur_index(self):
        i = self.idx_cb.current()
        if i < 0 or i >= len(self._blocks):
            i = len(self._blocks) - 1
        return max(0, i)

    # ---------------- 计算 + 画图 ----------------

    @staticmethod
    def _grid(rows, pred):
        """25 点摆成网格 → (X, Y, 实测矩阵, 拟合矩阵, 来源矩阵)。缺的点是 NaN。

        注意：SOURCE=fit/idw 的行，日志里的 MESH_Z 是固件把**预测值回填**
        进去的（和 FIT_Z 逐位相同、ERROR 为空），它不是实测值。所以实测矩阵
        只收 probe 点，补点位置留 NaN —— 画出来就是一个空角，而不是拿预测值
        冒充实测。
        """
        xs = sorted({round(r["x"], 3) for r in rows})
        ys = sorted({round(r["y"], 3) for r in rows})
        xi = {x: i for i, x in enumerate(xs)}
        yi = {y: j for j, y in enumerate(ys)}
        Z = np.full((len(ys), len(xs)), np.nan)
        F = np.full((len(ys), len(xs)), np.nan)
        S = np.full((len(ys), len(xs)), "", dtype=object)
        for k, r in enumerate(rows):
            j = yi[round(r["y"], 3)]
            i = xi[round(r["x"], 3)]
            if r["src"] == "probe":
                Z[j, i] = r["mesh"]
            S[j, i] = r["src"]
            if k < len(pred) and pred[k] is not None:
                F[j, i] = pred[k]
        X, Y = np.meshgrid(np.array(xs, float), np.array(ys, float))
        return X, Y, Z, F, S

    def plot(self):
        if not self._blocks:
            return
        idx = self._cur_index()
        blk = self._blocks[idx]
        rows = blk["rows"]
        try:
            order = int(str(self.order_var.get()).split()[0])
        except (ValueError, IndexError):
            order = 2
        try:
            fit = mesh_fit(rows, order=order, cross=bool(self.cross_var.get()),
                           measured_only=bool(self.meas_var.get()))
        except ValueError as e:
            self.status_var.set("拟合失败：%s" % e)
            self.formula_var.set("")
            self._sync_info()
            self._draw_empty("拟合失败\n%s" % e)
            self._fill_table(rows, [None] * len(rows), None)
            return

        pred = fit["pred"]
        X, Y, Z, F, S = self._grid(rows, pred)
        self._draw(X, Y, Z, F, rows, blk, idx, fit, order)
        self._fill_table(rows, pred, fit)
        self._set_status(rows, pred, blk, idx, fit)

    @staticmethod
    def _nice_ticks(lo, hi, n=5):
        """在 [lo, hi] 里挑 n 个「整」刻度（步长取 0.05 / 0.1 / 0.2 这种）。"""
        span = max(hi - lo, 1e-6)
        raw = span / max(1, n - 1)
        for step in (0.01, 0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 1.0, 2.0, 5.0):
            if raw <= step:
                break
        else:
            step = math.ceil(raw)
        start = math.ceil(lo / step) * step
        vals = []
        v = start
        while v <= hi + 1e-9:
            vals.append(round(v, 4))
            v += step
        if len(vals) < 2:
            vals = [round(lo, 4), round(hi, 4)]
        return vals

    @staticmethod
    def _surface_quads(ax, X, Y, Z, lo, hi):
        """按格子画四边形曲面，**四个角都有值才画**，缺角就留空洞。

        不用 `plot_surface`：它对含 NaN 的格子处理不干净（缺角会被画成
        稀奇古怪的面片，看着像是补了一块）。自己拼四边形最直观 ——
        没测的角就是空的，不会拿预测值冒充实测。
        """
        from matplotlib.colors import Normalize
        from mpl_toolkits.mplot3d.art3d import Poly3DCollection
        try:
            from matplotlib import colormaps
            cmap = colormaps["coolwarm"]
        except Exception:                      # 老版本 matplotlib
            import matplotlib.cm as _cm
            cmap = _cm.get_cmap("coolwarm")
        norm = Normalize(vmin=lo, vmax=hi)
        polys, cols = [], []
        ny, nx = Z.shape
        for j in range(ny - 1):
            for i in range(nx - 1):
                zq = Z[j:j + 2, i:i + 2]
                if not np.all(np.isfinite(zq)):
                    continue
                polys.append([(X[j, i], Y[j, i], Z[j, i]),
                              (X[j, i + 1], Y[j, i + 1], Z[j, i + 1]),
                              (X[j + 1, i + 1], Y[j + 1, i + 1], Z[j + 1, i + 1]),
                              (X[j + 1, i], Y[j + 1, i], Z[j + 1, i])])
                cols.append(cmap(norm(float(zq.mean()))))
        if not polys:
            return None
        pc = Poly3DCollection(polys, facecolors=cols, edgecolors="#4a4a4a",
                              linewidths=0.4, antialiased=True)
        ax.add_collection3d(pc)
        return pc

    def _draw(self, X, Y, Z, F, rows, blk, idx, fit, order):
        for ax in (self.ax_real, self.ax_fit):
            ax.clear()
            ax.set_axis_on()

        vals = np.concatenate([Z[np.isfinite(Z)].ravel(),
                               F[np.isfinite(F)].ravel()])
        if vals.size:
            lo, hi = float(vals.min()), float(vals.max())
        else:
            lo, hi = -0.1, 0.1
        if hi - lo < 1e-6:
            lo, hi = lo - 0.05, hi + 0.05
        pad = (hi - lo) * 0.08

        # 两张面共用同一套颜色上下限，颜色/高度才可比
        # 注意：3D 轴上**不能**用 set_major_locator（mpl 3.8 会把 z 刻度算到
        # 画布外，标签直接消失），只能显式 set_zticks / set_xticks。
        from matplotlib.ticker import FormatStrFormatter
        narrow = bool(self._narrow)
        fs_lbl = 7 if narrow else 8
        fs_tick = 6 if narrow else 7
        zoom = 1.00 if narrow else 1.15
        zticks = self._nice_ticks(lo - pad, hi + pad, 4 if narrow else 5)
        for ax, M in ((self.ax_real, Z), (self.ax_fit, F)):
            if np.isfinite(M).any():
                self._surface_quads(ax, X, Y, M, lo, hi)
                # 自己拼四边形不会自动扩坐标范围，这里显式给（留 2% 余量）
                x0, x1 = float(X.min()), float(X.max())
                y0, y1 = float(Y.min()), float(Y.max())
                mx, my = (x1 - x0) * 0.02, (y1 - y0) * 0.02
                ax.set_xlim(x0 - mx, x1 + mx)
                ax.set_ylim(y0 - my, y1 + my)
            ax.set_xlabel("X (mm)", fontsize=fs_lbl, labelpad=0)
            ax.set_ylabel("Y (mm)", fontsize=fs_lbl, labelpad=0)
            # label 用默认的「沿轴旋转」，改成横排会挤到右边那张图下面
            ax.set_zlabel("Z (mm)", fontsize=fs_lbl, labelpad=2)
            # x / y 刻度就打在实际测点坐标上（5 / 40 / 75 / 110 / 145）
            ax.set_xticks(np.round(X[0], 3))
            ax.set_yticks(np.round(Y[:, 0], 3))
            ax.set_zticks(zticks)
            ax.zaxis.set_major_formatter(FormatStrFormatter("%.2f"))
            ax.tick_params(labelsize=fs_tick, pad=0)
            ax.set_zlim(lo - pad, hi + pad)
            ax.view_init(elev=30, azim=-58)
            try:
                ax.set_box_aspect((1.0, 1.0, 0.85), zoom=zoom)
            except TypeError:              # 老 matplotlib 没有 zoom 参数
                ax.set_box_aspect((1.0, 1.0, 0.58))
            except Exception:              # noqa: BLE001
                pass

        # 实测面只叠真测点（黑点）。补点**没有实测值**（日志里的 MESH_Z 是
        # 固件回填的预测值），所以不能往实测面上放，改在右边拟合面上用
        # 黄底红边标出来 —— 表示「这个角是算出来的」。
        mx = [r["x"] for r in rows if r["src"] == "probe"]
        my = [r["y"] for r in rows if r["src"] == "probe"]
        mz = [r["mesh"] for r in rows if r["src"] == "probe"]
        if mx:
            self.ax_real.scatter(mx, my, mz, s=9, c="#222222", depthshade=False)
        fx, fy, fz = [], [], []
        for k, r in enumerate(rows):
            if r["src"] == "probe":
                continue
            p = fit["pred"][k] if k < len(fit["pred"]) else None
            if p is None or not np.isfinite(p):
                continue
            fx.append(r["x"])
            fy.append(r["y"])
            fz.append(p)
        if fx:
            self.ax_fit.scatter(fx, fy, fz, s=52, c="#ffd400",
                                edgecolors="#b00000", linewidths=1.3,
                                depthshade=False)
        n_probe = len(mx)

        t = (blk.get("time") or "").strip()
        if narrow:
            # 窄画布上下叠，每张只有 200px 高：标题会压到上一张的 X 轴标签上，
            # 所以不用 axes 标题，改成画在图内左上角的小字。
            self.ax_real.text2D(0.03, 0.96, "实测 MESH_Z · %d/%d 点" % (n_probe, len(rows)),
                                transform=self.ax_real.transAxes,
                                fontsize=8, fontweight="bold", color="#333333",
                                va="top")
            self.ax_fit.text2D(0.03, 0.96, "拟合 · %d 阶 %d 项" % (order, len(fit["terms"])),
                               transform=self.ax_fit.transAxes, fontsize=8,
                               fontweight="bold", color="#333333", va="top")
            self.fig.suptitle("第 %d 次 · Z %+.2f ~ %+.2f mm" % (idx + 1, lo, hi),
                              fontsize=8.5, fontweight="bold", y=0.992)
        else:
            self.ax_real.set_title("实测网床 MESH_Z · %d/%d 点" % (n_probe, len(rows)),
                                   fontsize=9.5, fontweight="bold")
            self.ax_fit.set_title("拟合曲面 · %d 阶 %d 项" % (order, len(fit["terms"])),
                                  fontsize=9.5, fontweight="bold")
            self.fig.suptitle("第 %d 次调平%s　Z %+.3f ~ %+.3f mm"
                              % (idx + 1, ("　" + t) if t else "", lo, hi),
                              fontsize=10, fontweight="bold", y=0.975)
        self.canvas.draw_idle()

    def _draw_empty(self, msg):
        for ax in (self.ax_real, self.ax_fit):
            ax.clear()
            ax.set_axis_off()
            ax.text2D(0.5, 0.5, msg, transform=ax.transAxes, ha="center",
                      va="center", fontsize=9.5, color="#888888", linespacing=1.6)
        self.fig.suptitle("网床平面图", fontsize=10, fontweight="bold", y=0.975)
        self.canvas.draw_idle()

    def _fill_table(self, rows, pred, fit):
        self.tbl.configure(state="normal")
        self.tbl.delete("1.0", tk.END)
        self.tbl.insert("end", "X, Y\t实测\t拟合\t偏差\t★来源\n", "head")
        nmax = 0.0
        for k, r in enumerate(rows):
            p = pred[k] if k < len(pred) else None
            pred_pt = r["src"] != "probe"
            src = "实测" if not pred_pt else ("预测" if r["src"] == "fit" else "插值")
            ok_p = p is not None and np.isfinite(p)
            if pred_pt:
                # 补点行日志里的 MESH_Z 是固件回填的预测值（和 FIT_Z 逐位相同），
                # 不是实测 —— 所以「实测」「偏差」都留空，只给拟合值 + ★ 标记。
                self.tbl.insert("end", "%.0f,%.0f\t—\t%s\t—\t★ %s\n"
                                % (r["x"], r["y"],
                                   ("%+.4f" % p) if ok_p else "—", src),
                                ("pred",))
                continue
            if not ok_p:
                self.tbl.insert("end", "%.0f,%.0f\t%+.4f\t—\t—\t  %s\n"
                                % (r["x"], r["y"], r["mesh"], src))
                continue
            dev = r["mesh"] - p
            nmax = max(nmax, abs(dev))
            self.tbl.insert("end", "%.0f,%.0f\t%+.4f\t%+.4f\t%+.4f\t  %s\n"
                            % (r["x"], r["y"], r["mesh"], p, dev, src))
        if fit is not None:
            self.tbl.insert("end", "\n", "sum")
            self.tbl.insert("end", "最大偏差  %.4f mm\n" % nmax, "sum")
            self.tbl.insert("end", "拟合 RMS  %.4f mm\n" % fit["rms"], "sum")
            self.tbl.insert("end", "★ = 补点，无实测值\n", "sum")
        self.tbl.configure(state="disabled")

    def _set_status(self, rows, pred, blk, idx, fit):
        nm = sum(1 for r in rows if r["src"] == "probe")
        nf = len(rows) - nm
        # 偏差只在**实测点**上算：补点行的 MESH_Z 是固件回填的预测值，
        # 跟拟合值比永远等于 0，混进来会把「最大偏差」稀释掉。
        devs = [abs(r["mesh"] - p) for r, p in zip(rows, pred)
                if r["src"] == "probe" and p is not None and np.isfinite(p)]
        maxd = max(devs) if devs else 0.0
        fw = [abs(p - r["fit"]) for r, p in zip(rows, pred)
              if np.isfinite(r.get("fit", np.nan))]
        fwmax = max(fw) if fw else 0.0
        msg = ("%d 点（实测 %d / 补点 %d，补点无实测值）　拟合用 %d 点　最大偏差 %.4f mm"
               % (len(rows), nm, nf, fit["used"], maxd))
        if fit["fallback"]:
            msg += "　（实测点不够 %d 项，已退回全部点）" % len(fit["terms"])
        if blk.get("z_offset"):
            msg += "　z_offset=%+.4f" % blk["z_offset"]
        self.status_var.set(msg)
        # 和固件的对比放第二行：状态行在 1000px 窗口里只放得下一行，
        # 塞太多数值会被换行吃掉
        self.formula_var.set("%s　｜与固件 FIT_Z 最大差 %.4f mm"
                             % (mesh_formula_text(fit["terms"]), fwmax))
        self._sync_info()


# ============================================================
# 3.9 筛选页：square(baseline(az, 32)) 的末段上升斜率
# ============================================================
#
# 口径固定为「取 az 整段 → 减 32 点尾窗均值 → 平方 → 留最后 64 点」。
# 为什么看这段：probe 块是「触发瞬间截断」的，64 点里前面是静置基线，
# 最后 1~3 点才是撞击上升沿（100 次日志里 98.8% 的峰值就落在最后一个点）。
# 所以「末段斜率」= 这一下撞得干不干脆：
#   · 斜率大、前段干净、峰值就在末位  → 触发干脆，可用；
#   · 斜率小                          → 撞得慢 / 探针没真正接触，剔除；
#   · 前段就有大尖峰                  → 提前误触发，剔除；
#   · 末位明显低于峰值                → 峰值在窗口内已经过去了，剔除。


def _probe_chan_tail(raw, ch, need):
    """从一块原始字节里只取某通道的**最后 need 个**采样值。

    整块解析（_parse_probe_text）要把六路几千个数都过一遍，1.3 万块要几十秒；
    这里只找 `az: [...]` 那一行、从尾部截一段再拆，够用且快两个数量级。
    返回 None 表示这块没有该通道。
    """
    for alias in _PROBE_CHAN_ALIASES.get(ch, (ch,)):
        key = b"\n" + alias.encode() + b": ["
        i = raw.find(key)
        if i < 0:
            continue
        i += len(key)
        j = raw.find(b"]", i)
        if j < 0:
            continue
        seg = raw[i:j]
        # 每个数最多占 9 个字符（负号 + 数字 + 逗号 + 空格），从尾部多切一截，
        # 切点可能落在数字中间，所以取 cut 之后的完整字段
        cut = seg.rfind(b",", 0, max(0, len(seg) - need * 9))
        if cut > 0:
            seg = seg[cut + 1:]
        try:
            return np.array(seg.replace(b",", b" ").split(), dtype=float)
        except ValueError:
            return None
    return None


def scan_az_tails(log, ch="az", base=32, tail=64):
    """扫一遍日志的所有块，返回 (Y[n_block, tail], 有效掩码)。

    每行是 square(baseline(az, base)) 的最后 tail 个点。
    尾窗均值需要往前多看 base-1 个点，所以实际取的是最后 tail+base-1 个原始值
    ——这与「先对整段做 baseline 再截尾」逐位相同（已验证最大差 0）。
    """
    base = max(2, int(base))
    tail = max(4, int(tail))
    need = tail + base - 1
    n = int(getattr(log, "n_blocks", 0) or 0)
    Y = np.full((n, tail), np.nan)
    ok = np.zeros(n, dtype=bool)
    if not n:
        return Y, ok
    with open(log.path, "rb") as f:
        for i, b in enumerate(log.blocks):
            off = int(b["offset"])
            end = int(b["end"]) if b.get("end") else off + (1 << 20)
            f.seek(off)
            raw = f.read(end - off)
            v = _probe_chan_tail(raw, ch, need)
            if v is None or v.size < need:
                continue
            y = np.square(base_sub(v, base))[-tail:]
            if y.size != tail or not np.isfinite(y).all():
                continue
            Y[i] = y
            ok[i] = True
    return Y, ok


def tail_features(Y, k=4):
    """一次算完几条判据需要的量。

    返回 (斜率, 峰值, 前段/峰值, 末位/峰值, 角度, 激增倍数, 肩高, 上升沿宽度)：
      斜率       最后 k 点的最小二乘斜率（每点增量）
      前段/峰值  前 L-k 点的最大值 ÷ 峰值 —— **主判据**：越小说明撞之前越平
      末位/峰值  最后一点 ÷ 峰值 —— 峰值不在末位说明撞击已经过去了
      角度       atan(斜率 ÷ 峰值) 的度数 —— 归一化到本块峰值的上升角（默认不参与）
      激增倍数   末点 ÷ 前 L-k 点的最大值
      肩高       倒数第 6~3 点里的最大值 ÷ 峰值
      上升沿宽度 从末点往回连续高于起跳线的采样点数 —— **主判据**（见 rise_width）

    为什么加「前段/峰值」（V56）：用户给的那批「不要」里，有一类前段有几十毫伏
    的鼓包（块 61 前段最大 3717、占峰值 31.5%；块 4546 占 15.7%），但它们最后
    一点确实是直接冲顶的，只看激增倍数会放过。这条直接量「撞之前那段有多脏」。

    为什么还要「肩高」：光看激增倍数会把「台阶式」的块放过去 —— 前面几十点确实
    很平（激增能到 9 倍），但最后是「先抬到半山腰停一两个点、再冲顶」的两三级
    台阶（实测块 566/586/601：肩高 0.63 / 0.64 / 0.52）。真正的干净撞击在最后一
    跳之前一直贴着 0（好块肩高 0.03~0.04），所以「最后一跳的起点有多高」直接量
    到了这个差别：两台机 95% 的块肩高都在 0.17 以下，0.3 之后就是台阶式那一群。

    为什么「激增倍数」最好用：正常撞击的形状是「前面几十个点几乎贴着 0，最后一个点
    猛地冲上去」，所以「末点比前面的最大值高多少倍」直接量到的就是这个形状，而且
    分子分母都是本块自己的值，跟通道量纲、整机增益、峰值大小全都无关：
      二号机 P5 4.5× / 中位 38×，测试机 P5 3.1× / 中位 12×，取 ≥3× 时两机通过率
      96.3% 与 95.2% —— 是几条候选判据里跨机一致性最好的。
    而斜率绝对值两台机差 4 倍，角度又会随「斜率点数」漂（同一个好块 k=2 是 44°、
    k=5 只剩 11.5°），所以角度只当辅助。
    """
    n, L = Y.shape
    k = max(2, min(int(k), L))
    t = np.arange(k, dtype=float)
    t -= t.mean()
    slope = (Y[:, -k:] * t).sum(axis=1) / float((t * t).sum())
    peak = Y.max(axis=1)
    end = Y[:, -1]
    pre = Y[:, :max(1, L - k)].max(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        prer = np.where(peak > 0, pre / peak, 1.0)
        endr = np.where(peak > 0, end / peak, 0.0)
        # 峰值为 0（全零块）时分母兜底为 1，角度自然算成 0
        ang = np.degrees(np.arctan(slope / np.where(peak > 0, peak, 1.0)))
        # 前段几乎全零时倍数是无穷大，用峰值的千分之一兜底，封顶 1000 倍
        floor = np.maximum(peak * 1e-3, 1e-9)
        boost = end / np.maximum(pre, floor)
        # 肩高：最后一跳的起跳高度。窗口取 -6~-3，避开末点本身和「末两点等高」
        # 的饱和顶（那种块 -2 点就等于峰值，但不该算台阶）
        seg = Y[:, max(0, L - 6):max(1, L - 2)]
        sh = np.where(peak > 0, seg.max(axis=1) / np.where(peak > 0, peak, 1.0), 1.0)
    width = rise_width(Y, peak)
    return slope, peak, prer, endr, ang, boost, sh, width


def rise_width(Y, peak=None, frac=0.05, mad_k=3.0):
    """上升沿宽度：从末点往回数，连续高于「起跳线」的采样点数。

    起跳线 = max(峰值×5%, 前段 MAD×3, 1)。取这个上限是为了弱峰块：峰值只有
    几百时「5% 峰值」可能落到噪声里，一往回走就断，宽度会乱跳。

    为什么要这条（V56）：用户指出的「不要」里有一类是**末段斜着爬上去**的
    —— 块 70 是 `967→1868→2678→8783→34075` 跨 4 个采样点，块 77 跨 5 个。
    它们的激增倍数并不低（12.6× / 5.4×）、前段也很干净，只有「抬了几个点」
    这个量能抓住。真要的块 4532 是 `1→6104→50667`，只跨 2 点。
    """
    n, L = Y.shape
    if peak is None:
        peak = Y.max(axis=1)
    seg = Y[:, :max(1, L - 4)]
    med = np.median(seg, axis=1, keepdims=True)
    mad = np.median(np.abs(seg - med), axis=1)
    thr = np.maximum(peak * frac, np.maximum(mad * mad_k, 1.0))
    # 倒着看：每行开头连续 >= 起跳线的个数就是宽度
    above = Y[:, ::-1] >= thr[:, None]
    w = np.argmin(above, axis=1)          # 第一个 False 的下标
    w = np.where(above.all(axis=1), L, w)
    return np.maximum(w, 1).astype(int)


class FilterPanel(tk.Frame):
    """筛选：只留「前面平、最后一下弹起来」的块。

    判据三条（都可调）：
        1. 前段 ≤ A（前 L-k 点最大值 ÷ 峰值，默认 0.10）—— 主判据：撞之前不能有鼓包
        2. 上升沿 ≤ B 点（从末点往回连续高于起跳线的采样数，默认 3）—— 主判据：
           必须是「一下」弹起来，不是斜着爬上去
        3. 激增 ≥ N 倍（末点 ÷ 前段最大值，默认 3）—— 保底，防止前段平但没有激增
    另有「末位 ≥」「角度 ≥」两条可选的加严手段，默认都不参与。
    表格按「只看坏 / 只看通过 / 全部」列出，↑↓ 逐条预览，双击/按钮→跳波形页。
    """

    MODES = ["自动 · P1", "自动 · P2", "自动 · P5",
             "自动 · P10", "自动 · P20", "手动"]
    PCT = {"自动 · P1": 1, "自动 · P2": 2, "自动 · P5": 5,
           "自动 · P10": 10, "自动 · P20": 20}
    VIEWS = ["只看坏", "只看通过", "全部"]
    ANG_MAX = 40.0       # 滑块上限：实测两台机器落在 5~21°，40° 足够
    _VIEW_MAX = 20000    # 表格最多塞这么多行（1.3 万行 Tk 也能扛，只是慢一点）

    def __init__(self, master, viewer):
        super().__init__(master, background="#f5f5f5")
        self.viewer = viewer
        self._path = None          # 已扫描的文件
        self._sig = None           # 已扫描的参数指纹（通道/基线窗/尾段）
        self.Y = np.empty((0, 64))
        self.ok = np.zeros(0, dtype=bool)
        self.slope = self.peak = self.prer = self.endr = np.zeros(0)
        self.ang = np.zeros(0)
        self.boost = np.zeros(0)
        self.sh = np.ones(0)       # 肩高：最后一跳的起跳高度 ÷ 峰值
        self.width = np.zeros(0, dtype=int)   # 上升沿宽度（采样点数）
        self.th = 0.0              # 角度阈值（度）
        self.passed = np.zeros(0, dtype=bool)
        self._sel_idx = None
        self._pass_list = []
        self._view_list = []
        self._view_set = set()
        self._sync = False         # 回填控件时屏蔽回调
        self._last_sync = -1.0     # 上次程序回填的角度值
        self._in_draw = False
        self._job = None
        self._build()

    # ---------------- 界面 ----------------

    def _build(self):
        F = ("Microsoft YaHei", 9)
        bar = tk.Frame(self, background=BAR_BG)
        bar.pack(side=tk.TOP, fill=tk.X)

        # ---- 第一行：处理参数 ----
        r1 = tk.Frame(bar, background=BAR_BG)
        r1.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(6, 2))

        tk.Label(r1, text="通道", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.chan_var = tk.StringVar(value="az")
        self.chan_cb = ttk.Combobox(r1, textvariable=self.chan_var, width=5,
                                    state="readonly",
                                    values=list(IMU_CHANNELS))
        self.chan_cb.pack(side=tk.LEFT, padx=(3, 10))
        self.chan_cb.bind("<<ComboboxSelected>>", self._on_param)

        self.base_var = tk.StringVar(value="32")
        self.tail_var = tk.StringVar(value="64")
        self.k_var = tk.StringVar(value="4")
        for lbl, var, w, tip in (
                ("基线窗", self.base_var, 5,
                 "baseline(x, N) 的窗口点数，默认 32。\n"
                 "改这个要整份重扫（13000 块约 1 秒）。"),
                ("尾段点数", self.tail_var, 5,
                 "只保留最后多少个点。默认 64，即用户口径的最后 64 点。"),
                ("斜率点数", self.k_var, 4,
                 "用最后几个点拟合斜率。\n"
                 "上升沿通常只有 1~3 点，4 点既包含整条上升沿、又留 1 点基线，"
                 "再少容易被单点噪声带偏，再多会被基线稀释。")):
            tk.Label(r1, text=lbl, background=BAR_BG, font=F).pack(side=tk.LEFT)
            sp = ttk.Spinbox(r1, textvariable=var, width=w, from_=2, to=999,
                             increment=1, command=self._on_param)
            sp.pack(side=tk.LEFT, padx=(3, 10))
            sp.bind("<Return>", self._on_param)
            sp.bind("<FocusOut>", self._on_param)
            ToolTip(sp, tip)

        tk.Label(r1, text="角度阈值", background=BAR_BG, font=F).pack(side=tk.LEFT)
        # 默认「手动 0°」= 角度这条不参与筛选：它会把「激增 27 倍但上升沿跨
        # 3~4 个点」的好块判死（实测块 8 就是这样）。要用再拖滑杆或选自动分位。
        self.mode_var = tk.StringVar(value="手动")
        self.mode_cb = ttk.Combobox(r1, textvariable=self.mode_var, width=9,
                                    state="readonly", values=self.MODES)
        self.mode_cb.pack(side=tk.LEFT, padx=(3, 4))
        self.mode_cb.bind("<<ComboboxSelected>>", self._on_threshold_mode)
        ToolTip(self.mode_cb,
                "辅助判据，默认「手动 0」= 不参与筛选。\n"
                "上升角 = atan(末 k 点斜率 ÷ 本块峰值)；自动按本文件分位取值。\n"
                "注意它会随「斜率点数」漂：同一个好块 k=2 是 44°、k=5 只剩 11.5°，\n"
                "而且分布只有 15~17°，拖 0.5° 就砍掉一大片 —— 主要在「激增 ×」不够用时加严。")

        self.th_var = tk.StringVar(value="0.0")
        self.th_sp = ttk.Spinbox(r1, textvariable=self.th_var, width=6,
                                 from_=0.0, to=self.ANG_MAX, increment=0.1,
                                 command=self._on_th_entry)
        self.th_sp.pack(side=tk.LEFT, padx=(0, 3))
        self.th_sp.bind("<Return>", self._on_th_entry)
        self.th_sp.bind("<FocusOut>", self._on_th_entry)
        ToolTip(self.th_sp,
                "角度阈值（度）。直接改这里会切到「手动」。\n"
                "改完按回车或点别处生效。")

        self.th_scale = tk.Scale(r1, from_=0.0, to=self.ANG_MAX,
                                 resolution=0.1, orient=tk.HORIZONTAL,
                                 length=150, width=11, showvalue=0,
                                 sliderlength=16, bd=0, highlightthickness=0,
                                 background=BAR_BG, troughcolor="#cfcfcf",
                                 sliderrelief="raised",
                                 activebackground="#4a90d9",
                                 command=self._on_scale)
        self.th_scale.pack(side=tk.LEFT, padx=(0, 2))
        tk.Label(r1, text="°", background=BAR_BG, font=F).pack(side=tk.LEFT)
        ToolTip(self.th_scale,
                "辅助判据：默认 0°（不参与）。拖动即切「手动」，松手 0.15 秒重筛。\n"
                "角度分布很窄（两台机都在 15~17°），拖 0.5° 就会砍掉一大片；\n"
                "它还会随「斜率点数」漂（同一个好块 k=2 是 44°、k=5 只剩 11.5°）。\n"
                "平时看「激增 ×」就够了，这里只在需要再加严时用。")

        # ---- 第二行：另两条判据 + 状态 ----
        r2 = tk.Frame(bar, background=BAR_BG)
        r2.pack(side=tk.TOP, fill=tk.X, padx=8, pady=(0, 6))

        tk.Label(r2, text="前段 ≤", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.pre_var = tk.StringVar(value="0.10")
        sp = ttk.Spinbox(r2, textvariable=self.pre_var, width=5, from_=0.0,
                         to=1.0, increment=0.01, command=self._refilter)
        sp.pack(side=tk.LEFT, padx=(3, 10))
        sp.bind("<Return>", self._refilter)
        sp.bind("<FocusOut>", self._refilter)
        ToolTip(sp,
                "前段最大 ÷ 峰值。默认 0.10，即「撞之前那段不能高过峰值的 10%」。\n"
                "要的块（#4532 峰值 50667）：前段最大 1860 → 0.037；\n"
                "不要的块（#61）：前段有两个 3717 的鼓包 → 0.315；\n"
                "#4546 → 0.157、#77 → 0.185，都会被这条挡掉。\n"
                "注意两台机的基线噪声差 3 倍（中位 0.026 vs 0.086），所以这个数\n"
                "没有「通用值」：切文件后看通过率，30% 以下就放宽到 0.15 左右。\n"
                "填 1.0 = 不判这一条。")

        tk.Label(r2, text="上升沿 ≤", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.w_var = tk.StringVar(value="3")
        sp = ttk.Spinbox(r2, textvariable=self.w_var, width=4, from_=1, to=64,
                         increment=1, command=self._refilter)
        sp.pack(side=tk.LEFT, padx=(3, 1))
        sp.bind("<Return>", self._refilter)
        sp.bind("<FocusOut>", self._refilter)
        tk.Label(r2, text="点", background=BAR_BG, font=F).pack(side=tk.LEFT,
                                                              padx=(0, 10))
        ToolTip(sp,
                "从末点往回数，连续高于「起跳线」的采样点数。起跳线 =\n"
                "max(峰值×5%, 前段噪声×3)。默认 3 点。\n"
                "要的块 #4532 是 `1→6104→50667`，跨 2 点；\n"
                "不要的块 #70 是 `967→1868→2678→8783→34075`，跨 4 点；\n"
                "#77 跨 5 点 —— 这类「斜着爬上去」的只有这条抓得住，\n"
                "它们的激增倍数（12.6× / 5.4×）和前段（0.079 / 0.185）看着都不差。\n"
                "填 64 = 不判这一条。")

        tk.Label(r2, text="激增 ≥", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.boost_var = tk.StringVar(value="3.0")
        sp = ttk.Spinbox(r2, textvariable=self.boost_var, width=5, from_=0.0,
                         to=10000.0, increment=0.5, command=self._refilter)
        sp.pack(side=tk.LEFT, padx=(3, 1))
        sp.bind("<Return>", self._refilter)
        sp.bind("<FocusOut>", self._refilter)
        tk.Label(r2, text="×", background=BAR_BG, font=F).pack(side=tk.LEFT,
                                                              padx=(0, 8))
        ToolTip(sp,
                "保底判据：末点 ÷ 前段最大值，默认 3 倍。\n"
                "「前段 ≤」和「上升沿 ≤」已经能挑出形状，这条只用来挡\n"
                "「前面全零、最后一点也没起来」的块。填 0 = 不判。")

        tk.Label(r2, text="视图", background=BAR_BG, font=F).pack(side=tk.LEFT)
        self.view_var = tk.StringVar(value="只看坏")
        self.view_cb = ttk.Combobox(r2, textvariable=self.view_var, width=8,
                                    state="readonly", values=self.VIEWS)
        self.view_cb.pack(side=tk.LEFT, padx=(3, 8))
        self.view_cb.bind("<<ComboboxSelected>>",
                          lambda e: self._fill_tree())
        ToolTip(self.view_cb,
                "只看坏：只列被剔掉的块 —— 点一行后按 ↑↓ 就能一条条看波形。\n"
                "只看通过 / 全部：同样可以 ↑↓ 逐条走。")

        self.jump_var = tk.BooleanVar(value=False)
        cb = ttk.Checkbutton(r2, text="选中即跳转", variable=self.jump_var)
        cb.pack(side=tk.LEFT, padx=(0, 8))
        ToolTip(cb, "勾上：表格里选一行就跳到「波形」页看这一块的原始波形。\n"
                    "默认关闭 —— 开着的话 ↑↓ 逐条预览会被立刻跳走。\n"
                    "要看波形页时点右下「在波形页查看」或双击行。")

        b = ttk.Button(r2, text="重新扫描", style="GV.TButton",
                       command=lambda: self.scan(force=True))
        b.pack(side=tk.RIGHT)
        ToolTip(b, "重新读一遍文件。换了文件或改了基线窗 / 尾段点数会自动重扫，\n"
                   "这里用于手动强制刷新。")

        # 状态只在表格标题行显示（第二行在 1000px 窗口里已经排满，放不下）
        self.status_var = tk.StringVar(value="")

        # ---- 主体：左图 / 右表 ----
        body = tk.Frame(self, bg="#ffffff")
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._body = body

        right = tk.Frame(body, width=452, bg="#fafafa")
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)
        self._right = right
        self._right_w = 452
        self._build_table(right)

        left = tk.Frame(body, bg="#ffffff")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._left = left
        self._mode = "side"
        self.fig = Figure(figsize=(8.2, 4.6), dpi=100)
        self.ax_curve = self.fig.add_axes([0.090, 0.345, 0.895, 0.575])
        self.ax_hist = self.fig.add_axes([0.090, 0.085, 0.895, 0.175])
        self.canvas = FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self._cv_w = None
        self._cv_h = None
        self.canvas.get_tk_widget().bind("<Configure>", self._on_canvas_resize,
                                         add="+")
        tbf = tk.Frame(left)
        tbf.pack(side=tk.BOTTOM, fill=tk.X)
        NavigationToolbar2Tk(self.canvas, tbf)
        self.bind("<Configure>", self._on_panel_resize, add="+")
        self._draw()

    def _on_panel_resize(self, event):
        """窄窗口改成「上图下表」上下排：并排时表格要 450px 才放得下 8 列，
        1000px 窗口里留给图的就不到 300px，图会挤成一条。"""
        if event.width < 120:
            return
        mode = "stack" if event.width < 900 else "side"
        if mode == self._mode:
            return
        self._mode = mode
        self._right.pack_forget()
        self._left.pack_forget()
        if mode == "stack":
            self._right.configure(width=1, height=252)
            self._right.pack(side=tk.BOTTOM, fill=tk.X)
            self._left.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        else:
            self._right.configure(width=452, height=1)
            self._right.pack(side=tk.RIGHT, fill=tk.Y)
            self._left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._right_w = 452

    def _on_canvas_resize(self, event):
        """窄画布加大左边距，否则 -2000 这种刻度会被切掉。

        画布矮的时候（上下排布局）两张图不再叠着放，改成左右并排：
        叠着放时下图的 100px 会被压成 30px，刻度全糊在一起。
        """
        w, h = event.width, event.height
        if w < 120 or h < 60:
            return
        if self._cv_w is not None and abs(w - self._cv_w) < 24 \
                and abs(h - (self._cv_h or 0)) < 24:
            return
        self._cv_w, self._cv_h = w, h
        if h < 330 and w > 420:
            self.ax_curve.set_position([0.070, 0.155, 0.560, 0.745])
            self.ax_hist.set_position([0.742, 0.155, 0.240, 0.745])
        else:
            left = 0.135 if w < 560 else 0.090
            self.ax_curve.set_position([left, 0.345, 0.985 - left, 0.575])
            self.ax_hist.set_position([left, 0.085, 0.985 - left, 0.175])
        self._draw()

    def _build_table(self, parent):
        head = tk.Frame(parent, bg="#fafafa")
        head.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(6, 3))
        tk.Label(head, text="逐块结果", bg="#fafafa", fg="#333333",
                 font=("Microsoft YaHei", 9, "bold")).pack(side=tk.LEFT)
        # 状态挂在这行：第二行在 1000px 窗口里已经排满，放不下
        self._status_lbl = tk.Label(head, textvariable=self.status_var,
                                    bg="#fafafa", fg="#666666",
                                    font=("Microsoft YaHei", 8))
        self._status_lbl.pack(side=tk.LEFT, padx=(10, 4))
        self._cnt_lbl = tk.Label(head, text="", bg="#fafafa", fg="#777777",
                                 font=("Microsoft YaHei", 8))
        self._cnt_lbl.pack(side=tk.RIGHT)
        ToolTip(self._cnt_lbl,
                "通过率 · 当前列表行数 / 有效块数。\n"
                "鼠标点在表格里按 ↑↓ 就能逐条看波形。\n"
                "通过率会略低于下方分布的「角度达标」——另外两条判据还会再剔一点。")

        # 导航栏先 pack 到底部：后 pack 的话父框架高度不够时会被表格挤没
        nav = tk.Frame(parent, bg="#fafafa")
        nav.pack(side=tk.BOTTOM, fill=tk.X, padx=6, pady=6)
        ttk.Button(nav, text="‹ 上一条", width=8, style="GV.TButton",
                   command=lambda: self._step(-1)).pack(side=tk.LEFT)
        ttk.Button(nav, text="下一条 ›", width=8, style="GV.TButton",
                   command=lambda: self._step(1)).pack(side=tk.LEFT, padx=(4, 0))
        b = ttk.Button(nav, text="在波形页查看", style="Accent.TButton",
                       command=self._jump_cur)
        b.pack(side=tk.RIGHT)
        ToolTip(b, "跳到「波形」页看这一块的原始波形（双击表格行也可以）。")

        box = tk.Frame(parent, bg="#fafafa")
        box.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=6)
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        cols = ("n", "pt", "sm", "run", "pre", "wid", "bo", "res")
        heads = ("#", "测点", "第几次", "调平", "前段", "沿点", "激增×", "结论")
        widths = (46, 42, 50, 42, 52, 44, 54, 50)
        self.tree = ttk.Treeview(box, columns=cols, show="headings", height=6)
        for c, h, w in zip(cols, heads, widths):
            self.tree.heading(c, text=h)
            # 「结论」列吃掉多余宽度：上下排布局时表格会拉到 850px，
            # 全固定宽的话右边留一大片空表头
            self.tree.column(c, width=w, minwidth=40, anchor="center",
                             stretch=(c == "res"))
        self.tree.tag_configure("odd", background="#fbfbfb")
        self.tree.tag_configure("bad", background="#fdecec")
        self.tree.tag_configure("sel", background="#ffe9a8")
        sbv = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sbh = ttk.Scrollbar(box, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=sbv.set, xscrollcommand=sbh.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sbv.grid(row=0, column=1, sticky="ns")
        sbh.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self._on_row_pick)
        self.tree.bind("<Double-1>", lambda ev: self._jump_cur())
        # ↑↓ 在左侧列表里逐条走，右边曲线跟着换（接管默认绑定，顺便滚动到可见）
        self.tree.bind("<Up>", lambda e: self._key_step(-1))
        self.tree.bind("<Down>", lambda e: self._key_step(1))
        self.tree.bind("<Prior>", lambda e: self._key_step(-10))
        self.tree.bind("<Next>", lambda e: self._key_step(10))

    # ---------------- 扫描 / 计算 ----------------

    def on_show(self):
        """切到本页 / 换文件时调用。"""
        log = getattr(self.viewer, "log", None)
        path = getattr(log, "path", "") or ""
        if path != self._path:
            self.scan(force=True)
        elif not self.ok.any():
            self.scan(force=True)
        try:
            self.tree.focus_set()      # 进页面就能直接按 ↑↓ 逐条看
        except tk.TclError:
            pass

    def _log(self):
        log = getattr(self.viewer, "log", None)
        if log is None:
            return None
        if not getattr(log, "blocks", None):
            return None
        if getattr(log, "fmt", "") not in ("probe",):
            return None
        chans = getattr(log, "imu_channels", None) or []
        if self.chan_var.get() not in chans:
            return None
        return log

    def _params(self):
        def _i(var, dflt):
            try:
                return max(2, int(float(var.get())))
            except (TypeError, ValueError, tk.TclError):
                return dflt
        return (self.chan_var.get(), _i(self.base_var, 32),
                _i(self.tail_var, 64), _i(self.k_var, 4))

    def _on_param(self, _ev=None):
        """参数变了：基线窗 / 尾段要重扫，斜率点数只重算判据。"""
        log = self._log()
        if log is None:
            self.scan(force=True)
            return
        ch, base, tail, _k = self._params()
        if self._sig is not None and self._sig[:3] == (ch, base, tail):
            self._refilter()
        else:
            self.scan(force=True)

    def scan(self, force=False):
        log = self._log()
        self._path = getattr(getattr(self.viewer, "log", None), "path", "")
        if log is None:
            self._sig = None
            self.Y = np.empty((0, 64))
            self.ok = np.zeros(0, dtype=bool)
            self.slope = self.peak = self.prer = self.endr = np.zeros(0)
            self.ang = np.zeros(0)
            self.boost = np.zeros(0)
            self.sh = np.ones(0)
            self.width = np.zeros(0, dtype=int)
            self.passed = np.zeros(0, dtype=bool)
            self._pass_list = []
            self._view_list = []
            self._view_set = set()
            self._sel_idx = None
            try:
                self.tree.delete(*self.tree.get_children())
                self._cnt_lbl.configure(text="")
            except tk.TclError:
                pass
            self.status_var.set("需 probe 日志且有 az")
            self._draw()
            return
        ch, base, tail, _k = self._params()
        self.status_var.set("扫描中 %d 块…" % log.n_blocks)
        self.update_idletasks()
        t0 = time.time()
        self.Y, self.ok = scan_az_tails(log, ch, base, tail)
        self._sig = (ch, base, tail, tail)
        self._scan_ms = int((time.time() - t0) * 1000)
        self._sel_idx = None
        self._refilter()

    def _limits(self):
        """读三条判据的限值，解析失败按「不判」处理。"""
        def _f(var, dflt):
            try:
                return float(var.get())
            except (TypeError, ValueError, tk.TclError):
                return dflt
        # 前段是上限（1.0 = 不判），上升沿是上限（>=64 = 不判），激增是下限（0 = 不判）
        return _f(self.pre_var, 1.0), _f(self.w_var, 64.0), _f(self.boost_var, 0.0)

    def _refilter(self, _ev=None):
        self._job = None
        if not self.ok.any():
            return
        _ch, _base, _tail, k = self._params()
        (self.slope, self.peak, self.prer, self.endr,
         self.ang, self.boost, self.sh, self.width) = tail_features(self.Y, k)
        mode = self.mode_var.get()
        if mode in self.PCT:
            v = self.ang[self.ok]
            v = v[np.isfinite(v)]
            self.th = float(np.percentile(v, self.PCT[mode])) if v.size else 0.0
            self.th_sp.state(["disabled"])
            self._sync_th(self.th)
        else:
            self.th_sp.state(["!disabled"])
            try:
                self.th = float(self.th_var.get())
            except (TypeError, ValueError):
                self.th = 0.0
            self._sync_th(self.th)
        pre_lim, w_lim, boost_lim = self._limits()

        ones = np.ones(self.ok.shape, dtype=bool)
        cond_pre = (self.prer <= pre_lim) if pre_lim < 1.0 else ones
        cond_w = (self.width <= w_lim) if w_lim < 64 else ones
        cond_boost = (self.boost >= boost_lim) if boost_lim > 0 else ones
        self.passed = (cond_pre & cond_w & cond_boost
                       & (self.ang >= self.th) & self.ok)
        self._pass_list = np.flatnonzero(self.passed).tolist()
        self._fill_tree()
        self._draw()

    # ---------------- 阈值控件联动 ----------------

    def _sync_th(self, deg):
        """把角度值同时写进数字框和滑块，且不触发回调。

        tk.Scale.set() 也会走 command，所以记下这次同步的值：_on_scale 里
        发现「新值就是刚才写进去的值」就当程序回填，不切手动。
        """
        self._sync = True
        self._last_sync = round(deg, 3)
        try:
            self.th_var.set("%.1f" % deg)
            self.th_scale.set(deg)
        finally:
            self._sync = False

    def _to_manual(self):
        if self.mode_var.get() in self.PCT:
            self.mode_var.set("手动")
            self.th_sp.state(["!disabled"])

    def _on_scale(self, val):
        """拖滑块：立刻切手动，0.15 秒后再重筛（拖动中重建表格会卡）。"""
        if self._sync:
            return
        try:
            deg = float(val)
        except (TypeError, ValueError):
            return
        if abs(deg - self._last_sync) < 0.05 and self.mode_var.get() in self.PCT:
            return                     # 自动模式的回填，不是人拖的
        self._last_sync = deg
        self._to_manual()
        self._sync = True
        try:
            self.th_var.set("%.1f" % deg)
        finally:
            self._sync = False
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except Exception:
                pass
        self._job = self.after(150, self._refilter)

    def _on_th_entry(self, _ev=None):
        """直接在数字框里填角度。值没变（只是失焦）就不动模式。"""
        if self._sync:
            return
        try:
            deg = float(self.th_var.get())
        except (TypeError, ValueError):
            return
        if abs(deg - self.th) < 0.05:
            return
        self._to_manual()
        self._last_sync = deg
        self._sync = True
        try:
            self.th_scale.set(deg)
        finally:
            self._sync = False
        self._refilter()

    def _on_threshold_mode(self, _ev=None):
        self._refilter()

    # ---------------- 表格 ----------------

    def _reason(self, i):
        pre_lim, w_lim, boost_lim = self._limits()
        if boost_lim > 0 and self.boost[i] < boost_lim:
            return "无激增"
        if pre_lim < 1.0 and self.prer[i] > pre_lim:
            return "前段脏"
        if w_lim < 64 and self.width[i] > w_lim:
            return "上升沿长"
        if self.ang[i] < self.th:
            return "角度低"
        return "通过"

    def _fill_tree(self):
        if self._sig is None:
            return
        pre_lim, w_lim, _bl = self._limits()
        log = getattr(self.viewer, "log", None)
        if log is None or not getattr(log, "blocks", None):
            self.tree.delete(*self.tree.get_children())
            return
        if self.slope.size != self.ok.size or not self.ok.any():
            self.tree.delete(*self.tree.get_children())
            self._cnt_lbl.configure(text="")
            return
        view = self.view_var.get()
        if view == "只看坏":
            rows = np.flatnonzero(self.ok & ~self.passed)
        elif view == "只看通过":
            rows = np.flatnonzero(self.passed)
        else:
            rows = np.flatnonzero(self.ok)
        clipped = rows.size > self._VIEW_MAX
        if clipped:
            rows = rows[:self._VIEW_MAX]
        self._view_list = rows.tolist()
        self._view_set = set(self._view_list)
        items = []
        for n, i in enumerate(rows):
            b = log.block_meta(int(i))
            res = self._reason(int(i))
            items.append((str(i), (
                "%d" % (i + 1), "%d" % b.get("point", 0),
                "%d" % b.get("sample", 0),
                ("%d" % b["run"]) if b.get("run") else "—",
                "%.3f" % self.prer[i],
                "%d" % self.width[i],
                ("%.0f" if self.boost[i] >= 10 else "%.1f") % self.boost[i],
                res),
                ("odd",) if n % 2 else (), res != "通过"))
        self.tree.delete(*self.tree.get_children())
        for iid, vals, tags, bad in items:
            self.tree.insert("", "end", iid=iid, values=vals,
                             tags=(tags + ("bad",) if bad else tags))
        npass = int(self.passed.sum())
        nok = int(self.ok.sum())
        pct = 100.0 * npass / max(nok, 1)
        self._cnt_lbl.configure(
            text="%d 条 / 共 %d%s"
            % (len(self._view_list), nok, "（截断）" if clipped else ""))
        if pre_lim < 1.0 or w_lim < 64:
            self.status_var.set("通过 %.1f%% · 前段≤%.2f 沿≤%d点"
                                % (pct, pre_lim, int(w_lim)))
        else:
            self.status_var.set("通过 %.1f%%" % pct)

    def _on_row_pick(self, _ev=None):
        if self._in_draw:
            return
        sel = self.tree.selection()
        if not sel:
            return
        try:
            self._sel_idx = int(sel[0])
        except ValueError:
            return
        try:
            self.tree.focus_set()      # 点完一行就能直接用 ↑↓
        except tk.TclError:
            pass
        self._draw()
        if self.jump_var.get():
            self._jump_cur()

    # ---------------- 图 ----------------

    def _draw(self):
        self.ax_curve.clear()
        self.ax_hist.clear()
        if self.slope.size == 0 or not self.ok.any():
            for ax in (self.ax_curve, self.ax_hist):
                ax.set_xticks([])
                ax.set_yticks([])
            self.ax_curve.set_title("这份日志里没有可用的 az 数据\n"
                                    "（筛选页只支持 probe 日志）", fontsize=9)
            self.canvas.draw_idle()
            return

        # 上：选中块的 64 点曲线 + 末端拟合线
        i = self._sel_idx
        if i is None or not self.ok[i] or i not in self._view_set:
            if self._view_list:
                i = self._view_list[0]
            elif self._pass_list:
                i = self._pass_list[0]
            else:
                i = int(np.flatnonzero(self.ok)[0])
            self._sel_idx = i
            # 列表和选中项脱节时同步一下，否则 ↑↓ 起点不对
            try:
                if self.tree.exists(str(i)):
                    self._in_draw = True
                    self.tree.selection_set(str(i))
                    self.tree.see(str(i))
            except tk.TclError:
                pass
            finally:
                self._in_draw = False
        y = self.Y[i]
        n = y.size
        pre_lim, w_lim, _bl = self._limits()
        x = np.arange(1, n + 1)
        k = self._params()[3]
        k = max(2, min(k, n))
        self.ax_curve.plot(x, y, "-o", color="#1f77b4", lw=1.3, ms=2.8,
                           label="square(baseline(%s, %d))"
                                 % (self.chan_var.get(), self._params()[1]))
        xs = x[-k:]
        t = np.arange(k, dtype=float)
        A = np.polyfit(t, y[-k:], 1)
        self.ax_curve.plot(xs, np.polyval(A, t), "--", color="#d62728", lw=1.6,
                           label="末 %d 点 %.1f°（斜率 %.0f/点）"
                                 % (k, self.ang[i], A[0]))
        # 前段最大值的横线：这是「前段 ≤」判据的分子，离紫线越近越脏
        pre_max = float(y[:max(1, n - k)].max())
        self.ax_curve.axhline(pre_max, color="#ff7f0e", ls=":", lw=1.3,
                              label="前段最大 %.0f　占峰 %.3f（上限 %.2f）"
                                    % (pre_max, self.prer[i], pre_lim))
        # 紫线 = 允许的最高前段（峰值 × 上限）；曲线鼓包只要顶到它就是「前段脏」
        if pre_lim < 1.0:
            self.ax_curve.axhline(float(y.max()) * pre_lim, color="#8c564b",
                                  ls="--", lw=1.1)
        # 绿带 = 上升沿：从末点往回连续高于起跳线的那几个点，越窄越像「一下弹起来」
        w = int(self.width[i])
        if 0 < w < n:
            self.ax_curve.axvspan(n - w + 0.5, n + 0.5, color="#2ca02c",
                                  alpha=0.11, lw=0)
        self.ax_curve.plot([], [], color="#2ca02c", lw=5, alpha=0.45,
                           label="上升沿 %d 点（上限 %d）" % (w, int(w_lim)))
        b = self.viewer.log.block_meta(i)
        res = self._reason(i)
        if self._cv_w is not None and self._cv_w < 640:
            # 窄画布放不下长标题，只留最要紧的几项
            title = ("第 %d 块 · 测点 %d · 第 %d 次 · %s"
                     % (i + 1, b.get("point", 0), b.get("sample", 0), res))
        else:
            title = ("第 %d 块　测点 %d（X=%.0f, Y=%.0f）第 %d 次"
                     "　调平 %s　→ %s"
                     % (i + 1, b.get("point", 0), b.get("x") or 0,
                        b.get("y") or 0, b.get("sample", 0),
                        ("第 %s 次" % b["run"]) if b.get("run") else "—", res))
        self.ax_curve.set_title(title, fontsize=9.5, fontweight="bold")
        self.ax_curve.grid(True, alpha=0.3)
        self.ax_curve.tick_params(labelsize=8)
        self.ax_curve.legend(loc="upper left", fontsize=7.5, framealpha=0.85)

        # 下：正在生效的那条判据的分布（角度开了画角度，否则画「激增 × 前段」）
        if self.th > 0:
            self._plot_angle_cdf(k)
        else:
            self._plot_quadrant(i, pre_lim, w_lim)
        self.canvas.draw_idle()

    def _plot_angle_cdf(self, k):
        """角度累计分布 —— 回答「阈值取多少能筛掉百分之几」。"""
        v = self.ang[self.ok]
        v = v[np.isfinite(v)]
        pos = np.sort(v)
        if not pos.size:
            return
        cum = np.arange(1, pos.size + 1) / float(v.size) * 100.0
        self.ax_hist.plot(pos, cum, color="#2c7fb8", lw=1.6)
        lo = float(np.percentile(pos, 1.0))
        hi = float(np.percentile(pos, 99.5))
        pad = max(0.4, (hi - lo) * 0.10)
        self.ax_hist.set_xlim(min(lo - pad, self.th - 0.8),
                              max(hi + pad, self.th + 0.8))
        self.ax_hist.axvline(self.th, color="#d62728", ls="--", lw=1.2)
        pct = 100.0 * float((v >= self.th).mean())
        self.ax_hist.axhline(100.0 - pct, color="#999999", ls=":", lw=1.0)
        self.ax_hist.set_ylim(0, 100)
        # 这里只算「角度这一条」的达标率；另外几条判据还会再剔一点，
        # 所以最终通过率（标题行那个）会略低于这个数
        self.ax_hist.text(0.985, 0.70,
                          "阈值 %.1f° · 角度达标 %.1f%%" % (self.th, pct),
                          transform=self.ax_hist.transAxes, ha="right",
                          va="top", fontsize=8, color="#d62728",
                          bbox=dict(fc="white", ec="none", alpha=0.8))
        self.ax_hist.set_xlabel("末 %d 点上升角（° · 越陡越靠右）" % k, fontsize=8,
                                labelpad=1)
        self.ax_hist.set_ylabel("累计 %", fontsize=8, labelpad=1)
        self.ax_hist.grid(True, alpha=0.3)
        self.ax_hist.tick_params(labelsize=7.5)

    def _plot_quadrant(self, cur, pre_lim, w_lim):
        """「激增 × 前段」散点：把每块画成一个点，按被哪条判据剔掉上色。

        横轴往左 = 撞之前越平（前段最大 ÷ 峰值，对数轴），纵轴往上 = 末点比前段
        高得越多。要的块（前段 0.03、激增几十倍）挤在左上角；「前段有鼓包」的被
        推到右边成一片橙云；「无激增」的压在底部那条线上。两条阈值线一切，能直接
        看出当前阈值卡在哪、有没有明显的分界。当前选中的块画个红圈。
        """
        v = self.ok
        pre = np.clip(self.prer[v], 1e-4, 1.0)
        bo = np.clip(self.boost[v], 1e-2, 1e3)
        w = self.width[v]
        bl = self._lim_boost()
        ones_n = np.ones(pre.size, dtype=bool)
        c_pre = (self.prer[v] <= pre_lim) if pre_lim < 1.0 else ones_n
        c_w = (w <= w_lim) if w_lim < 64 else ones_n
        c_bo = (self.boost[v] >= bl) if bl > 0 else ones_n
        c_ang = (self.ang[v] >= self.th)
        c_all = c_pre & c_w & c_bo & c_ang
        step = max(1, int(pre.size // 9000))     # 一万多点抽一部分，画得更快
        groups = (
            (c_all, "#7fb3d5", "通过"),
            (~c_all & ~c_pre, "#e07a5f", "前段脏"),
            (~c_all & c_pre & ~c_w, "#d1495b", "上升沿长"),
            (~c_all & c_pre & c_w, "#b0a08c", "无激增/角度低"),
        )
        for m, col, lab in groups:
            if not m.any():
                continue
            self.ax_hist.plot(pre[m][::step], bo[m][::step], ".", ms=1.6,
                              color=col, alpha=0.55, label=lab)
        if bl > 0:
            self.ax_hist.axhline(bl, color="#d62728", ls=":", lw=1.0)
        if pre_lim < 1.0:
            self.ax_hist.axvline(pre_lim, color="#8c564b", ls="--", lw=1.2)
        if cur is not None:
            self.ax_hist.plot([min(max(self.prer[cur], 1e-4), 1.0)],
                              [min(max(self.boost[cur], 1e-2), 1e3)],
                              "o", ms=9, mfc="none", mec="#d62728", mew=1.6)
        pct = 100.0 * float(c_all.mean()) if c_all.size else 0.0
        self.ax_hist.set_xscale("log")
        self.ax_hist.set_yscale("log")
        self.ax_hist.set_xlim(2e-3, 1.0)
        self.ax_hist.set_ylim(1, 1000)
        self.ax_hist.set_xlabel("前段（前段最大 ÷ 峰值 · 越左越平，对数轴）",
                                fontsize=8, labelpad=1)
        self.ax_hist.set_ylabel("激增 ×", fontsize=8, labelpad=1)
        self.ax_hist.grid(True, alpha=0.3)
        self.ax_hist.tick_params(labelsize=7.5)
        self.ax_hist.legend(loc="upper right", fontsize=6.5, markerscale=3,
                            framealpha=0.8, ncol=2, handletextpad=0.3)
        self.ax_hist.text(0.015, 0.94, "通过 %.1f%%" % pct,
                          transform=self.ax_hist.transAxes, ha="left", va="top",
                          fontsize=8, color="#1f5c8b",
                          bbox=dict(fc="white", ec="none", alpha=0.75))

    def _lim_boost(self):
        try:
            return float(self.boost_var.get())
        except (TypeError, ValueError, tk.TclError):
            return 0.0

    # ---------------- 跳转 ----------------

    def _jump_cur(self):
        if self._sel_idx is None:
            return
        self.viewer._goto_block(int(self._sel_idx))
        try:
            self.viewer.nb.select(self.viewer.page_wave)
        except tk.TclError:
            pass

    def _step(self, d):
        """在当前列表（只看坏 / 只看通过 / 全部）里前后走，d 可以是 ±1 或 ±10。"""
        lst = self._view_list
        if not lst:
            return
        cur = self._sel_idx
        if cur in self._view_set:
            k = lst.index(cur) + d
        else:
            k = 0 if d > 0 else len(lst) - 1
        k = max(0, min(len(lst) - 1, k))
        idx = lst[k]
        self._sel_idx = idx
        if not self.tree.exists(str(idx)):
            self._draw()
            return
        if self.tree.selection() == (str(idx),):
            self._draw()
            if self.jump_var.get():
                self._jump_cur()
        else:
            # 换行会触发 <<TreeviewSelect>>，那边负责画图 / 跳转
            self.tree.selection_set(str(idx))
            self.tree.see(str(idx))
            self.tree.focus_set()

    def _key_step(self, d):
        """↑↓ / PgUp PgDn：接管 Treeview 默认绑定，走完不让它再动一次。"""
        self._step(d)
        return "break"


# ---------------- 偏移页（块头 bst_zoft 等数值的逐点分布） ----------------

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
        self._hl = []            # 左图上的高亮 artist
        self._sel = None         # 选中的块索引（0 起）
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
        F = ("Microsoft YaHei", 9)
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
        self.fig = Figure(figsize=(12.0, 4.0), dpi=100)
        # 上排：逐次值 + 取值分布；下排：热床探点达标图（跨两列）。
        gs = self.fig.add_gridspec(2, 2, height_ratios=[1.15, 1.0])
        self.ax1 = self.fig.add_subplot(gs[0, 0])
        self.ax2 = self.fig.add_subplot(gs[0, 1])
        self.ax3 = self.fig.add_subplot(gs[1, :])
        self.canvas = FigureCanvasTkAgg(self.fig, master=box)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH,
                                         expand=True)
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

    def _collect(self):
        """当前「点」下拉范围内的值；范围外留 NaN，画图/表格会自动跳过。"""
        g = self._point_sel()
        vals = np.full(len(self.rows), np.nan)
        for i, d in enumerate(self.rows):
            if g is not None and d.get("grp") != g:
                continue
            v = d.get(self.metric)
            if v is not None:
                vals[i] = v
        self._vals = vals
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
        用当前显示序列 self._vals：勾了「3点取中位」就按组中位数判定，
        否则按每个点的全部探测值判定——与界面统计口径保持一致。
        返回 dict：{items:[{grp,x,y,n,med,rng,std,ok,...}], nok, nbad, ...}
        """
        if not getattr(self, "_st", None) or not self.rows:
            return None
        vals = self._vals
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
        ax.set_xlabel("X (mm)", fontsize=8.5)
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


# ============================================================
# 3.5 IMU 实时采集 + 设备配置（对接 VIBRATION_ANALYZER 固件）
# ============================================================
# 固件帧格式（components/data_pipeline/include/imu_packet.h）：
#   0 magic 2B AA55 | 2 seq 2B | 4 ts_us 8B | 12 gyro 6B | 18 accel 6B
#   24 flags 2B | 26 crc16 2B（前 26 字节）| 28 reserved 4B  → 共 32B 小端
IMU_FRAME_SIZE = 32
IMU_MAGIC = b"\xAA\x55"
IMU_FRAME_FMT = "<2sHQhhh hhhHHI".replace(" ", "")
# 固件「Bulk transmission」之后，USB 实时流改成了紧凑批量包（没有 CRC）：
#   0 magic 2B A55A | 2 count u16 | 4 t0_us u64 | 12 period_us u32  → 16B 头
#   后面 count × 12B 样本，顺序 gyro xyz + accel xyz，int16 小端。
# Flash 录制和 UDP 仍是 32 字节 AA55 帧，串口流里两种都可能出现。
IMU_USB_MAGIC = b"\xA5\x5A"
IMU_USB_HDR_SIZE = 16
IMU_USB_SAMPLE_BYTES = 12
IMU_USB_MAX_COUNT = (2048 - IMU_USB_HDR_SIZE) // IMU_USB_SAMPLE_BYTES
# 批量包没有 CRC，count 和 period 是唯一能用来识别假帧头的字段。
# period 对应 104 Hz(9615us) ~ 6664 Hz(150us)，放宽到 10 Hz 以下才算异常。
IMU_USB_MAX_PERIOD_US = 100000
IMU_CH_KEYS = ("ax", "ay", "az", "gx", "gy", "gz")
IMU_AXIS_COLORS = ("#d62728", "#2ca02c", "#1f77b4")     # X 红 / Y 绿 / Z 蓝
IMU_ACCEL_LSB_MG = {2: 0.061, 4: 0.122, 8: 0.244, 16: 0.488}
IMU_GYRO_LSB_MDPS = {250: 8.75, 500: 17.5, 1000: 35.0, 2000: 70.0}
# LSM6DSO 的 ODR 档位（CTRL1_XL / CTRL2_G 的 ODR[3:0] 编码 0x04~0x0A）。
# 注意最高档是 6.66 kHz，固件里认的整数是 6664（不是 6667）——驱动 encode_odr()
# 只接受这几个值，别的会在初始化时报 "unsupported ODR"。
IMU_ODR_STEPS = (104, 208, 416, 833, 1666, 3332, 6664)
IMU_PROJECT_DEFAULT = (
    r"\\wsl.localhost\Ubuntu\home\zxw122929\projects\VIBRATION_ANALYZER"
    if os.name == "nt" else "/home/zxw122929/projects/VIBRATION_ANALYZER")


def _imu_crc_table():
    tab = []
    for i in range(256):
        c = i << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
        tab.append(c)
    return tab


_IMU_CRC_TAB = _imu_crc_table()


def imu_crc16(data):
    """CRC16-CCITT（固件里用的就是这个，多项式 0x1021，初值 0xFFFF）。"""
    crc = 0xFFFF
    for b in data:
        crc = ((crc << 8) ^ _IMU_CRC_TAB[((crc >> 8) ^ b) & 0xFF]) & 0xFFFF
    return crc


def imu_parse_frame(raw):
    """32 字节 → (seq, ts_us, accel3, gyro3, flags)；校验不过返回 None。"""
    if len(raw) != IMU_FRAME_SIZE or raw[:2] != IMU_MAGIC:
        return None
    _, seq, ts, gx, gy, gz, ax, ay, az, flags, crc, _res = \
        struct.unpack(IMU_FRAME_FMT, raw)
    if imu_crc16(raw[:26]) != crc:
        return None
    return seq, ts, (ax, ay, az), (gx, gy, gz), flags


def imu_parse_buffer(buf):
    """从字节流里抠出所有合法帧，返回 (frames, 剩余尾部)。

    串口是字节流，帧可能被切开；UDP 一次一个数据报（内含 N×32 字节），
    两种都走这一条路径。
    """
    frames = []
    while True:
        i = buf.find(IMU_MAGIC)
        if i < 0:
            return frames, (buf[-1:] if buf[-1:] == b"\xAA" else b"")
        if i > 0:
            buf = buf[i:]
        if len(buf) < IMU_FRAME_SIZE:
            return frames, buf
        f = imu_parse_frame(bytes(buf[:IMU_FRAME_SIZE]))
        if f is not None:
            frames.append(f)
            buf = buf[IMU_FRAME_SIZE:]
        else:
            buf = buf[2:]              # 假帧头，跳过继续找


def imu_parse_stream(buf, seq, state=None):
    """USB 串口字节流 → (frames, 剩余尾部, 新 seq, 本次检出的丢帧数)。

    批量包（A55A）和旧 32 字节帧（AA55）都要能解：固件升级前后、以及
    「dump」之类命令回吐的录制数据都会走这条流。

    批量包不带序号，所以主机自己连续编号——这意味着 _sink 里那套「靠 seq
    跳变数丢帧」对批量包**永远是 0**，固件真丢了帧也看不出来。丢帧改用包头
    时间戳的连续性来判断：下一个包的 t0 应该等于上一个包的 t0 + count*period，
    多出来的间隔按 period 折算成丢帧数。state 是调用方持有的 dict，跨多次
    调用记住上一个包的结束时间；不传就不做丢帧检测。

    注意丢帧数单独返回，**不能塞进帧的 flags 字段**：旧帧和 UDP 路径的
    flags 是固件自己的位域，拿它当丢帧数会算出天文数字。
    """
    frames = []
    drops = 0
    while buf:
        i_old = buf.find(IMU_MAGIC)
        i_new = buf.find(IMU_USB_MAGIC)
        if i_old < 0 and i_new < 0:
            tail = buf[-1:] if buf[-1:] in (b"\xAA", b"\xA5") else b""
            return frames, tail, seq, drops
        if i_new >= 0 and (i_old < 0 or i_new <= i_old):
            if i_new:
                buf = buf[i_new:]
            if len(buf) < IMU_USB_HDR_SIZE:
                return frames, buf, seq, drops
            count, t0, period = struct.unpack_from("<HQI", buf, 2)
            if (count == 0 or count > IMU_USB_MAX_COUNT
                    or period == 0 or period > IMU_USB_MAX_PERIOD_US):
                buf = buf[2:]          # 假帧头，跳过继续找
                continue
            need = IMU_USB_HDR_SIZE + count * IMU_USB_SAMPLE_BYTES
            if len(buf) < need:
                return frames, buf, seq, drops
            vals = struct.unpack_from("<%dh" % (count * 6), buf,
                                      IMU_USB_HDR_SIZE)
            if state is not None:
                last_end = state.get("end_us")
                # 用上一个包的 period 折算，这样中途改 ODR 也不会误判。
                ref = state.get("period") or period
                gap = t0 - last_end if last_end is not None else 0
                # gap <= 0：设备重启时间戳归零，不算丢帧。
                if gap > 0 and ref > 0:
                    n = gap // ref
                    if 0 < n <= IMU_USB_MAX_COUNT:
                        drops += int(n)
                state["end_us"] = t0 + count * period
                state["period"] = period
            for i in range(count):
                o = i * 6
                frames.append((((seq + i) & 0xFFFF), t0 + i * period,
                               (vals[o + 3], vals[o + 4], vals[o + 5]),
                               (vals[o], vals[o + 1], vals[o + 2]), 0))
            seq = (seq + count) & 0xFFFF
            buf = buf[need:]
        else:
            if i_old:
                buf = buf[i_old:]
            if len(buf) < IMU_FRAME_SIZE:
                return frames, buf, seq, drops
            f = imu_parse_frame(bytes(buf[:IMU_FRAME_SIZE]))
            if f is None:
                buf = buf[2:]
                continue
            frames.append(f)
            seq = (f[0] + 1) & 0xFFFF   # 旧帧自带序号，跟上它
            buf = buf[IMU_FRAME_SIZE:]
    return frames, b"", seq, drops


def imu_list_ports():
    """可用串口列表（pyserial 优先，没有就读注册表 / /dev）。"""
    try:
        import serial.tools.list_ports as lp
        return [p.device for p in lp.comports()]
    except Exception:                                   # noqa: BLE001
        pass
    if os.name == "nt":
        import winreg
        out = []
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                 r"HARDWARE\DEVICEMAP\SERIALCOMM")
            i = 0
            while True:
                try:
                    _n, val, _t = winreg.EnumValue(key, i)
                except OSError:
                    break
                out.append(str(val))
                i += 1
        except OSError:
            pass
        return sorted(set(out))
    return sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))


# 子进程一律不弹控制台窗口（Windows）。v2.3.4 漏了这个标志，导致每切一次
# 设备配置页就闪一个 PowerShell 窗口，还会同步阻塞 UI 线程让波形卡顿。
_NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

# 本机 IP 缓存：切页会调 imu_local_ipv4()，不能每次都同步启一个 PowerShell
# （进程启动约 0.3~1s，卡 UI）。IP 很少变，缓存 60 秒；点「用本机 IP」时
# 走 force=True 强制刷新，保证拿到刚切换网络后的地址。
_IPV4_CACHE = {"ts": 0.0, "ips": []}


def imu_local_ipv4(force=False):
    """本机 IPv4 候选（真实物理网卡优先）。

    VMware / WSL / Docker / 蓝牙 / APIPA 这些虚拟网卡的地址不能当目标主机 IP——
    它们排到前面时，板子的 UDP 会发到一个没人监听的地址，表现就是"0 帧"。
    Windows 上用 PowerShell 拿「网卡名 → IP」按名字过滤；其它平台退回 socket。
    结果缓存 60 秒且 PowerShell 窗口不显示；force=True 跳过缓存。
    """
    _now = time.monotonic()
    if not force and _IPV4_CACHE["ips"] and _now - _IPV4_CACHE["ts"] < 60.0:
        return list(_IPV4_CACHE["ips"])

    virt_marks = ("vmware", "virtual", "vethernet", "wsl", "docker",
                  "hyper-v", "loopback", "bluetooth", "蓝牙", "tunnel",
                  "vpn", "tap", "虚拟")

    def is_virtual(name):
        low = (name or "").lower()
        return any(m in low for m in virt_marks)

    def rank_name(name, ip):
        low = (name or "").lower()
        # 真实无线网卡排第一（板子连 Wi-Fi 时和它在同一网段）
        if ("wlan" in low or "wi-fi" in low or "无线" in name
                or "wireless" in low):
            return 0
        if "ethernet" in low or "以太" in name or "本地连接" in name:
            return 1
        return 2

    pairs = []          # [(ip, iface_name)]
    if os.name == "nt":
        try:
            import subprocess
            ps = (
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                "Get-NetIPAddress -AddressFamily IPv4 | "
                "Where-Object { $_.IPAddress -ne '127.0.0.1' } | "
                "ForEach-Object { \"$($_.IPAddress)|$($_.InterfaceAlias)\" }"
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=6,
                encoding="utf-8", errors="replace",
                creationflags=_NO_CONSOLE)
            for line in out.stdout.splitlines():
                if "|" in line:
                    ip, _, name = line.partition("|")
                    pairs.append((ip.strip(), name.strip()))
        except Exception:                               # noqa: BLE001
            pass

    if not pairs:
        # 兜底：socket 方式拿地址，但没有网卡名，只能靠地址段粗筛
        ips = set()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
            s.close()
        except OSError:
            pass
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ips.add(info[4][0])
        except OSError:
            pass
        pairs = [(ip, "") for ip in ips]

    # 过滤：回环、APIPA、虚拟网卡
    real = [(ip, name) for ip, name in pairs
            if not ip.startswith("127.")
            and not ip.startswith("169.254.")
            and not is_virtual(name)]

    real.sort(key=lambda p: (rank_name(p[1], p[0]), p[0]))
    _IPV4_CACHE["ips"] = [ip for ip, _ in real]
    _IPV4_CACHE["ts"] = time.monotonic()
    return list(_IPV4_CACHE["ips"])


def imu_to_posix(p):
    """Windows 侧路径 → WSL 里的路径（构建命令要用）。"""
    p = p.replace("\\", "/")
    low = p.lower()
    if low.startswith("//wsl.localhost/") or low.startswith("//wsl$/"):
        parts = p.split("/", 4)
        return "/" + parts[4] if len(parts) > 4 else p
    m = re.match(r"^([A-Za-z]):/(.*)$", p)
    if m:
        return "/mnt/%s/%s" % (m.group(1).lower(), m.group(2))
    return p


class ImuRawSerial:
    """不依赖 pyserial 的串口（本工程 USB 是 ESP32-S3 原生 USB-CDC，
    波特率对吞吐没影响，所以没装 pyserial 也能收 416 Hz 数据流）。"""

    def __init__(self, port, baud=921600):
        self.port = port
        self.baud = int(baud)
        if os.name == "nt":
            p = port if port.startswith("\\\\") else "\\\\.\\" + port
            self.fd = os.open(p, os.O_RDWR | getattr(os, "O_BINARY", 0))
            self._setup_win_comm()
        else:
            self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY)
            self._set_termios()

    def _setup_win_comm(self):
        """os.open 打开 COM 口**不会设波特率**，DCB 停在默认 9600——416 Hz
        × 33 B ≈ 13.7 KB/s 会被压到 700 B/s 左右。这里显式写 DCB，并把读
        超时改成「有多少读多少」，否则 os.read 会阻塞到读满缓冲区。"""
        try:
            import ctypes
            import msvcrt
            from ctypes import byref, windll
            from ctypes import wintypes

            class DCB(ctypes.Structure):
                _fields_ = [
                    ("DCBlength", wintypes.DWORD),
                    ("BaudRate", wintypes.DWORD),
                    ("flags", wintypes.DWORD),
                    ("wReserved", wintypes.WORD),
                    ("XonLim", wintypes.WORD),
                    ("XoffLim", wintypes.WORD),
                    ("ByteSize", wintypes.BYTE),
                    ("Parity", wintypes.BYTE),
                    ("StopBits", wintypes.BYTE),
                    ("XonChar", ctypes.c_char),
                    ("XoffChar", ctypes.c_char),
                    ("ErrorChar", ctypes.c_char),
                    ("EofChar", ctypes.c_char),
                    ("EvtChar", ctypes.c_char),
                    ("wReserved1", wintypes.WORD),
                ]

            class COMMTIMEOUTS(ctypes.Structure):
                _fields_ = [
                    ("ReadIntervalTimeout", wintypes.DWORD),
                    ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
                    ("ReadTotalTimeoutConstant", wintypes.DWORD),
                    ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
                    ("WriteTotalTimeoutConstant", wintypes.DWORD),
                ]

            k32 = windll.kernel32
            h = msvcrt.get_osfhandle(self.fd)
            k32.SetupComm(h, 1 << 16, 1 << 16)
            dcb = DCB()
            dcb.DCBlength = ctypes.sizeof(DCB)
            if k32.GetCommState(h, byref(dcb)):
                dcb.BaudRate = self.baud
                dcb.ByteSize = 8
                dcb.Parity = 0                       # NOPARITY
                dcb.StopBits = 0                     # ONESTOPBIT
                dcb.flags = 0x1011                   # fBinary | DTR_EN | RTS_EN
                k32.SetCommState(h, byref(dcb))
            # 立即返回已到达的数据，不等到读满
            k32.SetCommTimeouts(h, byref(COMMTIMEOUTS(0xFFFFFFFF, 0, 0, 0, 0)))
        except Exception:                            # noqa: BLE001
            pass

    def _set_termios(self):
        try:
            import termios
            speed = getattr(termios, "B%d" % self.baud, termios.B115200)
            attr = termios.tcgetattr(self.fd)
            attr[0] = 0
            attr[1] = 0
            attr[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attr[3] = 0
            attr[4] = speed
            attr[5] = speed
            attr[6][termios.VMIN] = 0
            attr[6][termios.VTIME] = 1
            termios.tcsetattr(self.fd, termios.TCSANOW, attr)
        except Exception:                               # noqa: BLE001
            pass

    def read(self, n=1024):
        try:
            return os.read(self.fd, n)
        except OSError:
            return b""

    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        os.write(self.fd, data)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


def imu_open_serial(port, baud):
    try:
        import serial                                   # pyserial 优先
        return serial.Serial(port, int(baud), timeout=0.2)
    except ImportError:
        return ImuRawSerial(port, baud)


def imu_usbipd_busid():
    """找到 ESP32-S3（303a:1001 / USB JTAG）在 usbipd 里的 BUSID。"""
    if os.name != "nt":
        return None
    try:
        out = subprocess.run(["usbipd", "list"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace",
                             timeout=15, creationflags=_NO_CONSOLE).stdout
    except Exception:                                   # noqa: BLE001
        return None
    for line in out.splitlines():
        low = line.lower()
        if "303a:1001" in low or "usb jtag" in low or "jtag/serial" in low:
            parts = line.split()
            if parts and parts[0].count("-") == 1 and parts[0][0].isdigit():
                return parts[0]
    return None


def imu_usbipd(state, busid, log=None):
    """把串口在 Windows ↔ WSL 之间搬。

    烧写走 WSL 里的 idf.py，必须有 /dev/ttyACM0；实时采集走 Windows 的 COMx，
    两边互斥。state 取 "attach"（→WSL）/ "detach"（→Windows）。
    """
    if os.name != "nt" or not busid:
        return False
    cmd = ["usbipd", state]
    if state == "attach":
        cmd += ["--wsl"]
    cmd += ["--busid", busid]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=90,
                           creationflags=_NO_CONSOLE)
        if r.returncode != 0 and log:
            msg = ((r.stderr or r.stdout) or "").strip().splitlines()
            log("[usbipd] %s 失败：%s"
                % (state, msg[-1][:180] if msg else "未知错误"))
        return r.returncode == 0
    except Exception as e:                              # noqa: BLE001
        if log:
            log("[usbipd] %s 异常：%s" % (state, e))
        return False


class ImuSdkConfig:
    """工程 sdkconfig 的读写：按 key 原位替换，写入前自动备份。"""

    def __init__(self, path):
        self.path = path
        self.text = ""
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                self.text = f.read()
        self.norm = self.text.replace("\r\n", "\n")

    def get(self, key):
        m = re.search(r"^CONFIG_%s=(.*)$" % re.escape(key), self.norm, re.M)
        if m:
            v = m.group(1).strip()
            if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                v = v[1:-1]
            return v
        return None

    def get_int(self, key, default=0):
        try:
            return int(self.get(key))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key):
        return self.get(key) == "y"

    @staticmethod
    def _line(k, v):
        if v is None:
            return "# CONFIG_%s is not set" % k
        if v is True or v == "y":
            return "CONFIG_%s=y" % k
        return "CONFIG_%s=%s" % (k, v)

    def set_many(self, kv):
        out, used = [], set()
        for line in self.norm.split("\n"):
            m = re.match(r"^CONFIG_([A-Za-z0-9_]+)=|^# CONFIG_([A-Za-z0-9_]+) is not set",
                         line)
            k = (m.group(1) or m.group(2)) if m else None
            if k and k in kv:
                out.append(self._line(k, kv[k]))
                used.add(k)
            else:
                out.append(line)
        for k, v in kv.items():
            if k not in used:
                out.append(self._line(k, v))
        self.norm = "\n".join(out)

    def save(self, backup=True):
        if not self.norm.endswith("\n"):
            self.norm += "\n"
        bak = None
        if backup and os.path.isfile(self.path):
            bak = self.path + ".bak_" + time.strftime("%Y%m%d_%H%M%S")
            shutil.copy2(self.path, bak)
        data = self.norm.replace("\n", "\r\n") if "\r\n" in self.text else self.norm
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(data)
        os.replace(tmp, self.path)
        return bak


class ImuSource(threading.Thread):
    """采集线程基类：把帧交给 sink，把文本交给 text_out。"""

    daemon = True

    def __init__(self, sink, text_out=None):
        super().__init__(daemon=True)
        self.sink = sink
        self.text_out = text_out
        self._stop_evt = threading.Event()
        self.error = None

    def stop(self):
        self._stop_evt.set()

    @property
    def stopped(self):
        return self._stop_evt.is_set()

    def deliver(self, frames, drops=0):
        if frames or drops:
            self.sink(frames, drops)


class ImuUdpSource(ImuSource):
    def __init__(self, port, sink, text_out=None):
        super().__init__(sink, text_out)
        self.port = int(port)

    def run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", self.port))
            sock.settimeout(0.3)
        except OSError as e:
            self.error = "无法监听 UDP %d：%s" % (self.port, e)
            sock.close()
            return
        while not self.stopped:
            try:
                data, _addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError as e:
                self.error = "UDP 接收出错：%s" % e
                break
            frames, _rest = imu_parse_buffer(bytearray(data))
            self.deliver(frames)
        sock.close()


class ImuSerialSource(ImuSource):
    def __init__(self, link, sink, text_out=None):
        super().__init__(sink, text_out)
        self.link = link
        self._seq = 0
        self._pstate = {}

    def run(self):
        # 固件里 CONFIG_IMU_USB_STREAM_DEFAULT_ON 默认是 n，上电不会往 USB 推
        # 二进制流——此时串口能打开、能读，但一帧数据都没有。这里主动发一次
        # 控制台命令把它打开（重复发是幂等的，回显文本由解析器自动跳过）。
        try:
            self.link.write(b"stream usb on\r\n")
            time.sleep(0.1)
        except Exception:                               # noqa: BLE001
            pass
        buf = bytearray()
        txt = ""
        try:
            while not self.stopped:
                chunk = self.link.read(8192)
                if not chunk:
                    time.sleep(0.005)      # COM 句柄无超时，空读不能忙等
                    continue
                buf.extend(chunk)
                frames, rest, self._seq, drops = imu_parse_stream(
                    buf, self._seq, self._pstate)
                buf = bytearray(rest)
                self.deliver(frames, drops)
                # 二进制采样里偶尔会出现可打印字节，只有大半是文本才当控制台
                # 输出，否则会把固件回显搅成一堆乱码。
                textish = sum(1 for b in chunk
                              if b in (9, 10, 13) or 32 <= b < 127)
                if textish * 4 < len(chunk) * 3:
                    continue
                s = "".join(ch for ch in chunk.decode("utf-8", "ignore")
                            if ch in "\r\n\t" or 32 <= ord(ch) < 127)
                if s.strip():
                    txt += s
                    if "\n" in txt and self.text_out:
                        self.text_out(txt)
                        txt = ""
        except Exception as e:                          # noqa: BLE001
            # 原来这里只有 finally：COM 口被抢、设备复位、读超时都会让线程
            # 静默退出，界面却还显示「采集中」，帧率就一直卡在 0 不报错。
            # 现在把原因记下来，_tick 会弹窗并自动停止。
            if not self.stopped:
                self.error = "串口采集中断：%s" % e
        finally:
            # 必须关掉句柄：否则停止采集后 COM 口仍被本进程占着，
            # usbipd attach 会失败（而烧写需要串口在 WSL 侧）。
            try:
                self.link.close()
            except Exception:                           # noqa: BLE001
                pass


class ImuDemoSource(ImuSource):
    """没接硬件时自检用：按设定帧率生成六轴正弦 + 噪声。"""

    def __init__(self, rate_hz, sink):
        super().__init__(sink)
        self.rate = max(1, int(rate_hz))

    def run(self):
        period = 1.0 / self.rate
        t0 = time.time()
        n = 0
        rng = np.random.default_rng(7)
        while not self.stopped:
            now = time.time() - t0
            want = int(now * self.rate)
            produce = min(max(0, want - n), max(8, self.rate // 5))
            if produce <= 0:
                time.sleep(0.01)
                continue
            idx = np.arange(n, n + produce)
            tt = idx * period
            acc = np.stack([600 * np.sin(2 * np.pi * 0.4 * tt + i)
                            for i in range(3)], axis=1)
            gyr = np.stack([400 * np.sin(2 * np.pi * 0.2 * tt + i)
                            for i in range(3)], axis=1)
            acc += rng.normal(0, 12, acc.shape)
            gyr += rng.normal(0, 8, gyr.shape)
            ts = (idx * period * 1e6).astype(np.int64)
            self.deliver([((n + i) & 0xFFFF, int(ts[i]),
                           tuple(int(v) for v in acc[i]),
                           tuple(int(v) for v in gyr[i]), 1)
                          for i in range(produce)])
            n += produce


class ImuLivePanel(tk.Frame):
    """「IMU 实时」页：UDP / 串口 / 模拟数据 → 六轴滚动波形。"""

    REDRAW_MS = 40
    CAP = 60000          # 每通道环形缓冲点数
    MAX_PLOT = 4000      # 单次最多画多少点（超出抽稀）

    def __init__(self, master, viewer=None, on_exit=None):
        super().__init__(master, bg="#f5f5f5")
        ensure_mpl()
        self.viewer = viewer
        self.on_exit = on_exit
        self.lock = threading.Lock()
        self.t_buf = collections.deque(maxlen=self.CAP)
        self.v_buf = {k: collections.deque(maxlen=self.CAP) for k in IMU_CH_KEYS}
        self._t0 = None
        self._t_last = 0.0
        self._last_seq = None
        self.total = 0
        self.drops = 0
        self.bad_crc = 0
        self.collecting = False
        self.source = None
        self.serial_link = None
        self.serial_worker = None
        self.recording = False
        self._csv_fh = None
        self._csv_w = None
        self._last_rate_t = time.time()
        self._last_rate_n = 0
        self.rate_hz = 0.0
        self.console_q = queue.Queue()

        self.project = tk.StringVar(value=IMU_PROJECT_DEFAULT)
        self.udp_port = tk.StringVar(value="5005")
        self.transport = tk.StringVar(value="Wi-Fi UDP")
        self.serial_port = tk.StringVar(value="")
        self.baud = tk.StringVar(value="921600")
        self.window_s = tk.StringVar(value="5")
        self.accel_fs = tk.IntVar(value=8)
        self.gyro_fs = tk.IntVar(value=2000)
        self.odr = tk.IntVar(value=416)
        self._asc = 0.244 / 1000.0      # 采集线程只读这两个 float
        self._gsc = 70.0 / 1000.0
        self.ip_hint = tk.StringVar(value="")
        self.stat_run = tk.StringVar(value="—")
        self.stat_pkt = tk.StringVar(value="—")
        self.stat_err = tk.StringVar(value="—")
        self.readout = {k: tk.StringVar(value="--") for k in IMU_CH_KEYS}

        self._build()
        self._preset_from_project()
        self._tick_job = self.after(self.REDRAW_MS, self._tick)

    # ---------------- 界面 ----------------

    def _build(self):
        # 外观跟波形页一致：灰底工具栏 + 雅黑 9 号 + 六个独立图框 + 底部缩放栏
        def lab(parent, text, pad=(8, 0), fg="#333"):
            w = tk.Label(parent, text=text, background=BAR_BG, foreground=fg,
                         font=("Microsoft YaHei", 9))
            w.pack(side=tk.LEFT, padx=pad, pady=4)
            return w

        ctl = tk.Frame(self, bg=BAR_BG)
        ctl.pack(side=tk.TOP, fill=tk.X)

        lab(ctl, "实时来源：")
        cb = ttk.Combobox(ctl, textvariable=self.transport, width=11,
                          state="readonly",
                          values=("Wi-Fi UDP", "USB 串口", "模拟数据"))
        cb.pack(side=tk.LEFT, padx=4, pady=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self._sync_source_widgets())

        self.tail = tk.Frame(ctl, bg=BAR_BG)
        self.udp_box = tk.Frame(ctl, bg=BAR_BG)
        lab(self.udp_box, "UDP 端口", pad=(0, 0))
        ttk.Spinbox(self.udp_box, from_=1, to=65535, width=7,
                    textvariable=self.udp_port).pack(side=tk.LEFT, padx=(4, 12))

        self.ser_box = tk.Frame(ctl, bg=BAR_BG)
        lab(self.ser_box, "串口", pad=(0, 0))
        self.cb_dev = ttk.Combobox(self.ser_box, textvariable=self.serial_port,
                                   width=9, values=imu_list_ports())
        self.cb_dev.pack(side=tk.LEFT, padx=(4, 4))
        ttk.Button(self.ser_box, text="刷新", width=5,
                   command=self._refresh_ports).pack(side=tk.LEFT, padx=(0, 10))
        lab(self.ser_box, "波特率", pad=(0, 0))
        ttk.Combobox(self.ser_box, textvariable=self.baud, width=8,
                     values=("115200", "460800", "921600", "1500000")).pack(
            side=tk.LEFT, padx=(4, 12))

        lab(self.tail, "时间窗", pad=(0, 0))
        ttk.Spinbox(self.tail, from_=1, to=120, width=5,
                    textvariable=self.window_s).pack(side=tk.LEFT, padx=(4, 12))
        self.btn_start = ttk.Button(self.tail, text="开始采集", command=self._start)
        self.btn_start.pack(side=tk.LEFT, padx=(4, 4))
        self.btn_stop = ttk.Button(self.tail, text="停止", command=self._stop,
                                   state="disabled")
        self.btn_stop.pack(side=tk.LEFT, padx=4)
        ttk.Button(self.tail, text="清空", command=self._clear).pack(
            side=tk.LEFT, padx=4)
        self.btn_rec = ttk.Button(self.tail, text="存 CSV…",
                                  command=self._toggle_record)
        self.btn_rec.pack(side=tk.LEFT, padx=4)
        if self.on_exit is not None:
            ttk.Button(self.tail, text="退出实时", command=self.on_exit).pack(
                side=tk.LEFT, padx=(10, 4))
        self.tail.pack(side=tk.LEFT)
        self.udp_box.pack(side=tk.LEFT, before=self.tail)

        rng = tk.Frame(self, bg=BAR_BG)
        rng.pack(side=tk.TOP, fill=tk.X)
        lab(rng, "加速度量程")
        ttk.Combobox(rng, textvariable=self.accel_fs, width=5, state="readonly",
                     values=(2, 4, 8, 16)).pack(side=tk.LEFT, padx=(2, 2), pady=4)
        lab(rng, "g", pad=(0, 14))
        lab(rng, "陀螺量程", pad=(0, 0))
        ttk.Combobox(rng, textvariable=self.gyro_fs, width=6, state="readonly",
                     values=(250, 500, 1000, 2000)).pack(side=tk.LEFT, padx=(2, 2),
                                                          pady=4)
        lab(rng, "°/s", pad=(0, 14))
        lab(rng, "", fg="#0969da")
        self._ip_lbl = rng.winfo_children()[-1]
        self._ip_lbl.configure(textvariable=self.ip_hint)

        # ---- 当前值 + 统计（先贴底，免得被图框的 expand 挤成 0 高）----
        bar = tk.Frame(self, bg=BAR_BG)
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        for var, pad in ((self.stat_run, (8, 16)), (self.stat_pkt, (0, 16)),
                         (self.stat_err, (0, 8))):
            w = tk.Label(bar, textvariable=var, background=BAR_BG,
                         foreground="#444", font=("Microsoft YaHei", 9))
            w.pack(side=tk.LEFT, padx=pad, pady=(0, 4))

        vals = tk.Frame(self, bg=BAR_BG)
        vals.pack(side=tk.BOTTOM, fill=tk.X)
        for i, k in enumerate(IMU_CH_KEYS):
            lab(vals, k.upper(), pad=(8 if i == 0 else 14, 0), fg=IMU_COLORS[k])
            w = tk.Label(vals, textvariable=self.readout[k], width=11,
                         background=BAR_BG, foreground="#111",
                         font=("Consolas", 10))
            w.pack(side=tk.LEFT, padx=(2, 0), pady=4)

        # ---- 六个轴各一个图框（2 列 × 3 行，和波形页「六轴全览」同款排版）----
        # 最后再 pack，让 expand 只吃剩下的空间
        chart = tk.Frame(self, bg="#ffffff")
        chart.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        tb_frame = tk.Frame(chart)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.fig = Figure(figsize=(12.5, 8.2), dpi=100)
        gs = GridSpec(3, 2, figure=self.fig, left=0.055, right=0.985,
                      top=0.90, bottom=0.085, hspace=0.62, wspace=0.24)
        self.axes = {}
        self.lines = {}
        for i, ch in enumerate(IMU_CH_KEYS):
            r, c = divmod(i, 2)
            ax = self.fig.add_subplot(gs[r, c])
            self.lines[ch], = ax.plot([], [], color=IMU_COLORS[ch],
                                      linewidth=1.3)
            ax.set_title(IMU_TITLES[ch], fontsize=9.5, fontweight="bold")
            ax.grid(True, alpha=0.3)
            ax.tick_params(labelsize=8)
            self.axes[ch] = ax
        self.canvas = FigureCanvasTkAgg(self.fig, master=chart)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.mpl_toolbar = NavigationToolbar2Tk(self.canvas, tb_frame)
        self.mpl_toolbar.update()
        cv = self.canvas.get_tk_widget()
        cv.bind("<Configure>", self._on_resize, add="+")
        self._cv_size = None

    def _on_resize(self, event):
        """画布尺寸变了，让 Figure / 位图跟着对齐（和波形页同一套处理）。"""
        if event.width < 200 or event.height < 150:
            return
        if (event.width, event.height) == self._cv_size:
            return
        self._cv_size = (event.width, event.height)
        try:
            sync_canvas_size(self.canvas)
        except Exception:                               # noqa: BLE001
            pass

    def _preset_from_project(self):
        """从工程 sdkconfig 带出端口 / 采样率 / 量程，省得手填。"""
        try:
            cfg = ImuSdkConfig(os.path.join(self.project.get(), "sdkconfig"))
            port = cfg.get_int("IMU_UDP_TARGET_PORT", 5005)
            self.udp_port.set(str(port))
            odr = cfg.get_int("IMU_ODR_HZ", 416)
            self.odr.set(odr)
            afs = cfg.get_int("IMU_ACCEL_FS_G", 8)
            if afs in IMU_ACCEL_LSB_MG:
                self.accel_fs.set(afs)
            gfs = cfg.get_int("IMU_GYRO_FS_DPS", 2000)
            if gfs in IMU_GYRO_LSB_MDPS:
                self.gyro_fs.set(gfs)
            # 换算系数也一起更新：采集线程只读这两个 float，不跟着改的话
            # 会拿旧量程去算新数据（_start() 里虽然也会重算，但这里保持一致
            # 更稳妥，界面上显示的系数也不会滞后）。
            self._asc = IMU_ACCEL_LSB_MG.get(self.accel_fs.get(), 0.244) / 1000.0
            self._gsc = IMU_GYRO_LSB_MDPS.get(self.gyro_fs.get(), 70.0) / 1000.0
            ips = imu_local_ipv4()
            self.ip_hint.set("设备 → %s:%d　本机 %s"
                             % (cfg.get("IMU_UDP_TARGET_IP") or "?", port,
                                ips[0] if ips else "?"))
        except Exception:                               # noqa: BLE001
            pass

    def _sync_source_widgets(self):
        for w in (self.udp_box, self.ser_box):
            w.pack_forget()
        if self.transport.get() == "Wi-Fi UDP":
            self.udp_box.pack(side=tk.LEFT, before=self.tail)
        elif self.transport.get() == "USB 串口":
            vals = imu_list_ports()
            if vals:
                self.cb_dev["values"] = vals
                if not self.serial_port.get():
                    self.serial_port.set(vals[0])
            self.ser_box.pack(side=tk.LEFT, before=self.tail)

    def _refresh_ports(self):
        ports = imu_list_ports()
        self.cb_dev["values"] = ports
        if ports and not self.serial_port.get():
            self.serial_port.set(ports[0])

    # ---------------- 采集 ----------------

    def _refresh_scales(self):
        """在主线程把量程换算成系数存成普通 float。

        采集线程不能碰 tkinter 变量（跨线程读 IntVar 会抛
        "main thread is not in main loop"），所以统一在这里取。
        """
        self._asc = IMU_ACCEL_LSB_MG.get(self.accel_fs.get(), 0.244) / 1000.0
        self._gsc = IMU_GYRO_LSB_MDPS.get(self.gyro_fs.get(), 70.0) / 1000.0

    def _sink(self, frames, drops=0):
        if not self.collecting:
            return
        asc = self._asc
        gsc = self._gsc
        with self.lock:
            # 批量包没有序号，seq 是主机自己连着编的，靠它数不出丢帧；
            # 解析器按包头时间戳的断档算好丢帧数单独传进来。
            if drops:
                self.drops += int(drops)
            for seq, ts, acc, gyr, _flags in frames:
                t = ts / 1e6
                if self._t0 is None:
                    self._t0 = t
                t -= self._t0
                if t < self._t_last - 0.5:          # 设备重启，时间戳归零
                    self._t0 = ts / 1e6
                    t = 0.0
                self._t_last = t
                self.t_buf.append(t)
                for i, k in enumerate(("ax", "ay", "az")):
                    self.v_buf[k].append(acc[i] * asc)
                for i, k in enumerate(("gx", "gy", "gz")):
                    self.v_buf[k].append(gyr[i] * gsc)
                if self._last_seq is not None:
                    d = (seq - self._last_seq - 1) & 0xFFFF
                    if 0 < d < 2000:
                        self.drops += d
                self._last_seq = seq
                self.total += 1
                if self.recording and self._csv_w is not None:
                    self._csv_w.writerow(
                        [seq, ts, acc[0], acc[1], acc[2],
                         gyr[0], gyr[1], gyr[2],
                         round(acc[0] * asc, 5), round(acc[1] * asc, 5),
                         round(acc[2] * asc, 5), round(gyr[0] * gsc, 4),
                         round(gyr[1] * gsc, 4), round(gyr[2] * gsc, 4)])

    def _tick(self):
        try:
            if self.collecting:
                self._refresh_scales()      # 主线程取量程，供采集线程用
                self._redraw()
                self._update_stats()
            err = None
            if self.source is not None and self.source.error:
                err = self.source.error
                self.source.error = None
            # 串口 worker 不挂在 source 上，线程静默死掉时界面会一直显示
            # 「采集中」而帧率恒为 0，所以这里单独查它的错误。
            w = self.serial_worker
            if w is not None and w.error:
                err = w.error
                w.error = None
            if err:
                self._stop()
                messagebox.showerror("采集出错", err, parent=self)
        except tk.TclError:
            return
        self._tick_job = self.after(self.REDRAW_MS, self._tick)

    def _redraw(self):
        with self.lock:
            if not self.t_buf:
                return
            t = np.fromiter(self.t_buf, float, len(self.t_buf))
            data = {k: np.fromiter(self.v_buf[k], float, len(self.v_buf[k]))
                    for k in IMU_CH_KEYS}
            last = {k: (self.v_buf[k][-1] if self.v_buf[k] else 0.0)
                    for k in IMU_CH_KEYS}
        try:
            win = max(1.0, float(self.window_s.get()))
        except ValueError:
            win = 5.0
        mask = t >= (t[-1] - win)
        tt = t[mask]
        if tt.size > self.MAX_PLOT:
            step = int(np.ceil(tt.size / self.MAX_PLOT))
            tt = tt[::step]
            sl = slice(None, None, step)
        else:
            sl = slice(None)
        for k in IMU_CH_KEYS:
            y = data[k][mask][sl]
            self.lines[k].set_data(tt, y)
            ax = self.axes[k]
            if y.size:
                lo, hi = float(np.min(y)), float(np.max(y))
                mu = float(np.mean(y))
                unit = "g" if k[0] == "a" else "°/s"
                fmt = "%.3f" if k[0] == "a" else "%.1f"
                ax.set_title(
                    "%s    min=%s  max=%s  均值=%s  （%s）"
                    % (IMU_TITLES[k], fmt % lo, fmt % hi, fmt % mu, unit),
                    fontsize=9.5, fontweight="bold")
                pad = (hi - lo) * 0.08 or (0.01 if k[0] == "a" else 0.5)
                ax.set_ylim(lo - pad, hi + pad)
            ax.set_xlim(float(tt[0]), float(max(tt[-1], tt[0] + 1e-3)))
        self.canvas.draw_idle()
        for k in IMU_CH_KEYS:
            unit = "g" if k[0] == "a" else "°/s"
            self.readout[k].set("%+.3f %s" % (last[k], unit))

    def _update_stats(self):
        now = time.time()
        dt = now - self._last_rate_t
        if dt >= 1.0:
            self.rate_hz = (self.total - self._last_rate_n) / dt
            self._last_rate_t, self._last_rate_n = now, self.total
        self.stat_run.set("帧率 %.1f Hz（设定 ODR %d Hz）"
                          % (self.rate_hz, self.odr.get()))
        self.stat_pkt.set("累计 %d 帧 · 丢帧 %d" % (self.total, self.drops))
        self.stat_err.set("CRC 错 %d%s" % (self.bad_crc,
                                           " · 正在存 CSV" if self.recording else ""))

    def _sync_from_device(self, link):
        """问固件要它当前真正生效的 ODR / 量程。

        sdkconfig 只是编译期默认值，设备上以 NVS 里存的为准。在线改过量程却
        不同步的话，波形会拿旧系数去换算，数值看着就不对。
        """
        try:
            link.write(b"stream usb off\r\n")
            time.sleep(0.15)
            link.read(65536)              # 丢掉停流前已经进缓冲的数据
            link.write(b"cfg\r\n")
            buf = bytearray()
            end = time.time() + 1.0
            while time.time() < end:
                chunk = link.read(4096)
                if not chunk:
                    time.sleep(0.02)
                    continue
                buf.extend(chunk)
            m = re.search(rb"CFG\s+odr=(\d+)\s+accfs=(\d+)\s+gyrfs=(\d+)",
                          bytes(buf))
            if not m:
                return False
            odr, afs, gfs = (int(m.group(i)) for i in (1, 2, 3))
            self.odr.set(odr)
            if afs in IMU_ACCEL_LSB_MG:
                self.accel_fs.set(afs)
            if gfs in IMU_GYRO_LSB_MDPS:
                self.gyro_fs.set(gfs)
            self._asc = IMU_ACCEL_LSB_MG.get(self.accel_fs.get(), 0.244) / 1000.0
            self._gsc = IMU_GYRO_LSB_MDPS.get(self.gyro_fs.get(), 70.0) / 1000.0
            return True
        except Exception:                               # noqa: BLE001
            return False

    def _start(self):
        mode = self.transport.get()
        self._refresh_scales()
        self._clear()
        self.collecting = True
        self._last_rate_t = time.time()
        self._last_rate_n = 0
        try:
            if mode == "Wi-Fi UDP":
                self.source = ImuUdpSource(self.udp_port.get(), self._sink)
            elif mode == "USB 串口":
                port = self.serial_port.get().strip()
                if not port:
                    raise RuntimeError("请先选择串口（点「刷新」可重新枚举）")
                if self.serial_link is None:
                    self.serial_link = imu_open_serial(port, self.baud.get())
                if self.serial_worker is None or not self.serial_worker.is_alive():
                    # 先跟固件核对量程，再开始收数据
                    self._sync_from_device(self.serial_link)
                    self.serial_worker = ImuSerialSource(self.serial_link,
                                                         self._sink)
                    self.serial_worker.start()
                self.source = None
            else:
                self.source = ImuDemoSource(self.odr.get(), self._sink)
            if self.source is not None:
                self.source.start()
        except Exception as e:                          # noqa: BLE001
            self.collecting = False
            messagebox.showerror("无法开始采集", str(e), parent=self)
            return
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")

    def _stop(self):
        self.collecting = False
        src = self.source
        self.source = None
        if src is not None:
            src.stop()
            src.join(1.2)      # 等线程跑到 finally 关掉串口句柄
        # 串口 worker 不挂在 source 上（它自己常驻），这里必须一并收掉：
        # 否则停止后 COM 口还被本进程占着，「设备配置」页连不上、
        # usbipd attach 也会失败。
        w = self.serial_worker
        self.serial_worker = None
        if w is not None and w.is_alive():
            w.stop()
            w.join(1.2)
        self.serial_link = None
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")

    def _clear(self):
        with self.lock:
            self.t_buf.clear()
            for k in IMU_CH_KEYS:
                self.v_buf[k].clear()
            self._t0 = None
            self._t_last = 0.0
            self._last_seq = None
            self.total = 0
            self.drops = 0
            self.bad_crc = 0
        for k in IMU_CH_KEYS:
            self.lines[k].set_data([], [])
            self.readout[k].set("--")
            self.axes[k].set_title(IMU_TITLES[k], fontsize=9.5,
                                   fontweight="bold")
        self.canvas.draw_idle()

    def _toggle_record(self):
        if self.recording:
            self.recording = False
            with self.lock:
                if self._csv_fh:
                    try:
                        self._csv_fh.close()
                    except Exception:                   # noqa: BLE001
                        pass
                self._csv_fh = None
                self._csv_w = None
            self.btn_rec.configure(text="存 CSV…")
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="保存 IMU 采集数据", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
            initialfile="imu_%s.csv" % time.strftime("%Y%m%d_%H%M%S"))
        if not path:
            return
        with self.lock:
            self._csv_fh = open(path, "w", newline="", encoding="utf-8")
            self._csv_w = csv.writer(self._csv_fh)
            self._csv_w.writerow(["seq", "ts_us", "ax_raw", "ay_raw", "az_raw",
                                  "gx_raw", "gy_raw", "gz_raw",
                                  "ax_g", "ay_g", "az_g",
                                  "gx_dps", "gy_dps", "gz_dps"])
        self.recording = True
        self.btn_rec.configure(text="停止保存")

    def shutdown(self):
        try:
            self.after_cancel(self._tick_job)
        except Exception:                               # noqa: BLE001
            pass
        try:
            self._stop()
        except Exception:                               # noqa: BLE001
            pass
        if self.serial_worker is not None:
            self.serial_worker.stop()
            self.serial_worker = None
        if self.serial_link is not None:
            try:
                self.serial_link.close()
            except Exception:                           # noqa: BLE001
                pass
            self.serial_link = None
        with self.lock:
            if self._csv_fh:
                try:
                    self._csv_fh.close()
                except Exception:                       # noqa: BLE001
                    pass
                self._csv_fh = None
                self._csv_w = None


class ImuDevicePanel(tk.Frame):
    """「设备配置」页：读写工程 sdkconfig + 调用 WSL 里的 ESP-IDF 构建烧写。"""

    def __init__(self, master, viewer=None):
        super().__init__(master, bg="#f5f5f5")
        self.viewer = viewer
        self.project = tk.StringVar(value=IMU_PROJECT_DEFAULT)
        self.link = None
        self._build()
        self._load_config(silent=True)
        self._scan_ports()

    def _build(self):
        top = ttk.Frame(self, padding=(10, 8, 10, 2))
        top.pack(fill=tk.X)
        ttk.Label(top, text="工程目录").pack(side=tk.LEFT)
        ttk.Entry(top, textvariable=self.project, width=70).pack(
            side=tk.LEFT, padx=6)
        ttk.Button(top, text="读取配置", command=self._load_config).pack(side=tk.LEFT)
        ttk.Button(top, text="打开目录", command=self._open_project).pack(
            side=tk.LEFT, padx=4)

        wrap = ttk.Frame(self, padding=10)
        wrap.pack(fill=tk.BOTH, expand=True)

        box0 = ttk.LabelFrame(
            wrap, text=" 在线配置（免烧写：改完立即生效并存入设备 NVS） ", padding=10)
        box0.grid(row=0, column=0, columnspan=2, sticky="nsew", pady=(0, 8))

        r0 = ttk.Frame(box0)
        r0.pack(fill=tk.X)
        ttk.Label(r0, text="串口").pack(side=tk.LEFT)
        self.cb_port = ttk.Combobox(r0, width=16, state="readonly")
        self.cb_port.pack(side=tk.LEFT, padx=6)
        ttk.Button(r0, text="刷新", command=self._scan_ports).pack(side=tk.LEFT)
        self.btn_conn = ttk.Button(r0, text="连接设备", command=self._connect)
        self.btn_conn.pack(side=tk.LEFT, padx=6)
        self.btn_disc = ttk.Button(r0, text="断开", command=self._disconnect,
                                   state="disabled")
        self.btn_disc.pack(side=tk.LEFT)
        self.lbl_dev = ttk.Label(r0, text="未连接", foreground="#666")
        self.lbl_dev.pack(side=tk.LEFT, padx=12)
        self.lbl_fw = ttk.Label(r0, text="", foreground="#666")
        self.lbl_fw.pack(side=tk.LEFT, padx=6)

        r1 = ttk.Frame(box0)
        r1.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(r1, text="采样率 ODR (Hz)").pack(side=tk.LEFT)
        self.cb_odr_live = ttk.Combobox(r1, width=9, state="readonly",
                                        values=IMU_ODR_STEPS)
        self.cb_odr_live.pack(side=tk.LEFT, padx=6)
        ttk.Label(r1, text="加速度量程 (g)").pack(side=tk.LEFT, padx=(10, 0))
        self.cb_afs_live = ttk.Combobox(r1, width=7, state="readonly",
                                        values=(2, 4, 8, 16))
        self.cb_afs_live.pack(side=tk.LEFT, padx=6)
        ttk.Label(r1, text="陀螺量程 (°/s)").pack(side=tk.LEFT, padx=(10, 0))
        self.cb_gfs_live = ttk.Combobox(r1, width=8, state="readonly",
                                        values=(250, 500, 1000, 2000))
        self.cb_gfs_live.pack(side=tk.LEFT, padx=6)
        ttk.Button(r1, text="读取设备配置",
                   command=self._query_cfg).pack(side=tk.LEFT, padx=(12, 4))
        self.btn_push_all = ttk.Button(r1, text="下发到设备（免烧写）",
                                       command=self._push_all)
        self.btn_push_all.pack(side=tk.LEFT)

        self.lbl_live = ttk.Label(box0, text="", foreground="#1a6b2f")
        self.lbl_live.pack(anchor="w", pady=(6, 0))

        # 采样率和量程已挪到上面的「在线配置」：它们现在存在设备 NVS 里，
        # 在这里改 sdkconfig 是不会生效的，只会误导人。真正只能编译期改的是
        # 芯片型号和 SPI / INT1 这几个硬件项。
        box1 = ttk.LabelFrame(wrap, text=" 硬件（编译期：改完要在 WSL 手动烧写） ",
                              padding=10)
        box1.grid(row=1, column=0, sticky="nsew", padx=(0, 10), pady=(0, 8))
        self.cb_chip = ttk.Combobox(box1, width=20, state="readonly",
                                    values=("LSM6DSO (0x6C)", "LSM6DS3 (0x69)",
                                            "LSM6DSV (0x70)"))
        self.sp_clk = ttk.Spinbox(box1, from_=1, to=10, width=10)
        self.sp_int1 = ttk.Spinbox(box1, from_=-1, to=48, width=10)
        for r, (lab, w) in enumerate([
                ("芯片型号", self.cb_chip),
                ("SPI 时钟 (MHz)", self.sp_clk), ("INT1 (DRDY) GPIO", self.sp_int1)]):
            ttk.Label(box1, text=lab).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, sticky="w", padx=8, pady=3)
        ttk.Label(box1, text="采样率 / 量程请用上面的「在线配置」下发，\n"
                             "改了这里不会生效（固件开机优先读 NVS）。",
                  foreground="#8a5a00", justify="left").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))

        box2 = ttk.LabelFrame(wrap, text=" Wi-Fi / UDP 实时传输 ", padding=10)
        box2.grid(row=1, column=1, sticky="nsew", pady=(0, 8))
        self.var_wifi = tk.BooleanVar(value=True)
        self.sp_ssid = ttk.Entry(box2, width=26)
        self.sp_pw = ttk.Entry(box2, width=26, show="*")
        self.sp_ip = ttk.Entry(box2, width=26)
        self.sp_tport = ttk.Spinbox(box2, from_=1, to=65535, width=12)
        self.sp_batch = ttk.Spinbox(box2, from_=1, to=40, width=12)
        ttk.Checkbutton(box2, text="启用 Wi-Fi UDP 推流",
                        variable=self.var_wifi).grid(row=0, column=0, columnspan=2,
                                                     sticky="w", pady=(0, 6))
        for r, (lab, w) in enumerate([
                ("SSID", self.sp_ssid), ("密码", self.sp_pw),
                ("目标主机 IP", self.sp_ip), ("目标端口", self.sp_tport),
                ("每包帧数", self.sp_batch)], start=1):
            ttk.Label(box2, text=lab).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, sticky="w", padx=8, pady=3)
        ttk.Button(box2, text="用本机 IP", width=9,
                   command=self._fill_local_ip).grid(row=3, column=2, sticky="w",
                                                     padx=(0, 4))
        self.lbl_local_ip = ttk.Label(box2, text="", foreground="#666")
        self.lbl_local_ip.grid(row=6, column=0, columnspan=3, sticky="w",
                               pady=(4, 0))
        ttk.Label(box2, text="填好后点左上角「在线配置」的「下发到设备（免烧写）」，"
                             "采样率/量程和 Wi-Fi 一起下发；回读值自动填回表单。",
                  foreground="#666").grid(row=7, column=0, columnspan=3,
                                          sticky="w", pady=(8, 0))

        box3 = ttk.LabelFrame(wrap, text=" USB 与本地存储 ", padding=10)
        box3.grid(row=2, column=0, sticky="nsew", padx=(0, 10))
        self.var_usb = tk.BooleanVar(value=False)
        self.sp_mount = ttk.Entry(box3, width=20)
        self.sp_flush = ttk.Spinbox(box3, from_=512, to=16384, increment=512,
                                    width=12)
        ttk.Checkbutton(box3, text="上电默认开 USB 数据流",
                        variable=self.var_usb).grid(row=0, column=0, columnspan=2,
                                                    sticky="w", pady=(0, 6))
        for r, (lab, w) in enumerate([("挂载点", self.sp_mount),
                                      ("刷盘阈值 (B)", self.sp_flush)], start=1):
            ttk.Label(box3, text=lab).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, sticky="w", padx=8, pady=3)

        box4 = ttk.LabelFrame(wrap, text=" 写入 sdkconfig（编译期默认值） ", padding=10)
        box4.grid(row=2, column=1, sticky="nsew")
        ttk.Label(box4, text="芯片 / SPI / INT1 / USB 是编译期配置，写入后要手动烧写。\n"
                             "采样率 / 量程 / Wi-Fi 参数都在「在线配置」里，\n"
                             "连上设备后点「下发到设备（免烧写）」一次全部下发。\n"
                             "这里的 sdkconfig 只是编译默认值，写入前自动备份。",
                  foreground="#444", justify="left").pack(anchor="w")
        rowb = ttk.Frame(box4)
        rowb.pack(anchor="w", pady=8)
        ttk.Button(rowb, text="读取当前配置",
                   command=self._load_config).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(rowb, text="写入 sdkconfig",
                   command=self._apply_config).pack(side=tk.LEFT)

        # 烧写按钮已移除：它要占着串口、还要在 WSL 和 Windows 之间来回搬，
        # 日常调参根本用不上。这里只留一块日志，看在线配置的读写结果。
        box5 = ttk.LabelFrame(wrap, text=" 设备日志 ", padding=10)
        box5.grid(row=3, column=0, columnspan=2, sticky="nsew")
        ttk.Label(box5, text="在线配置的读取 / 下发结果会显示在这里。",
                  foreground="#444").pack(anchor="w")
        self.log_txt = tk.Text(box5, height=7, bg="#111417", fg="#d6deeb",
                               insertbackground="#d6deeb", font=("Consolas", 9),
                               wrap="none")
        self.log_txt.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
        wrap.columnconfigure(0, weight=1)
        wrap.columnconfigure(1, weight=1)
        wrap.rowconfigure(3, weight=1)

    # ---------------- 在线配置（免烧写） ----------------

    def _scan_ports(self):
        ports = imu_list_ports()
        self.cb_port.configure(values=tuple(ports))
        if ports and not self.cb_port.get():
            self.cb_port.set(ports[0])

    def _live_busy(self):
        """实时采集页是否正占着串口。"""
        live = getattr(self.viewer, "imu_live", None)
        return bool(live is not None and live.collecting
                    and live.transport.get() == "USB 串口")

    def _read_text(self, timeout=1.2):
        """攒一段回显。串口是流，可能混着二进制，直接按字节收。"""
        if self.link is None:
            return b""
        buf = bytearray()
        end = time.time() + timeout
        while time.time() < end:
            chunk = self.link.read(4096)
            if not chunk:
                time.sleep(0.02)
                continue
            buf.extend(chunk)
        return bytes(buf)

    @staticmethod
    def _parse_cfg_line(data):
        m = re.search(rb"CFG\s+odr=(\d+)\s+accfs=(\d+)\s+gyrfs=(\d+)", data)
        if not m:
            return None
        return int(m.group(1)), int(m.group(2)), int(m.group(3))

    def _connect(self):
        port = self.cb_port.get().strip()
        if not port:
            messagebox.showwarning("在线配置",
                                   "请先选择串口（点「刷新」重新枚举）",
                                   parent=self)
            return
        if self._live_busy():
            messagebox.showwarning(
                "在线配置",
                "「实时采集」页正在用串口采集。\n"
                "请先回那一页点「停止采集」，再回来连接。", parent=self)
            return
        # 板子若被 WSL 占用，Windows 侧打不开 COM 口，先还回来
        busid = imu_usbipd_busid() if os.name == "nt" else None
        if busid:
            imu_usbipd("detach", busid, log=self._log)
            time.sleep(0.6)
        try:
            self.link = imu_open_serial(port, 921600)
        except Exception as e:                          # noqa: BLE001
            self.link = None
            messagebox.showerror(
                "连接失败",
                "打不开 %s：%s\n\n若板子被 WSL 占用，先在命令行执行\n"
                "usbipd detach --busid <BUSID>" % (port, e), parent=self)
            return
        # 配置期间要读纯文本回显，先把二进制流停掉
        try:
            self.link.write(b"stream usb off\r\n")
            time.sleep(0.2)
            self.link.read(65536)       # 丢掉停流前已经进缓冲的数据
        except Exception:                               # noqa: BLE001
            pass
        self.btn_conn.configure(state="disabled")
        self.btn_disc.configure(state="normal")
        self.cb_port.configure(state="disabled")
        self.lbl_dev.configure(text="已连接 %s" % port, foreground="#1a6b2f")
        self._query_cfg()

    def _disconnect(self):
        if self.link is not None:
            try:
                self.link.write(b"stream usb on\r\n")    # 把数据流还回去
                time.sleep(0.15)
            except Exception:                           # noqa: BLE001
                pass
            try:
                self.link.close()
            except Exception:                           # noqa: BLE001
                pass
            self.link = None
        self.btn_conn.configure(state="normal")
        self.btn_disc.configure(state="disabled")
        self.cb_port.configure(state="readonly")
        self.lbl_dev.configure(text="未连接", foreground="#666")
        self.lbl_fw.configure(text="")
        self.lbl_live.configure(text="")

    @staticmethod
    def _parse_ver_line(data):
        """解析固件的 VER 回显行，返回 (版本, 构建时间) 或 None。"""
        m = re.search(rb"VER fw=(\S+) build=(.+)", data)
        if not m:
            return None
        build = m.group(2).decode("utf-8", "replace").strip()
        return m.group(1).decode("utf-8", "replace"), build

    def _show_fw_version(self, data):
        ver = self._parse_ver_line(data)
        if ver is None:
            self.lbl_fw.configure(
                text="固件版本：未知（旧版固件无版本号，需烧写新版）",
                foreground="#b3261e")
            return
        fw, build = ver

        def vt(s):
            try:
                return tuple(int(x) for x in str(s).split("."))
            except ValueError:
                return (0,)

        if vt(fw) < vt(MIN_FW_VERSION):
            self.lbl_fw.configure(
                text="设备固件 v%s（构建 %s）过旧，低于兼容版本 v%s，建议烧写"
                     % (fw, build, MIN_FW_VERSION), foreground="#b3261e")
        else:
            self.lbl_fw.configure(
                text="设备固件 v%s（构建 %s）✓ 兼容（上位机 v%s）"
                     % (fw, build, APP_VERSION), foreground="#1a6b2f")
        self._log("[在线] 设备固件 v%s 构建 %s" % (fw, build))

    def _query_cfg(self):
        if self.link is None:
            messagebox.showwarning("在线配置", "请先点「连接设备」", parent=self)
            return
        try:
            self.link.write(b"cfg\r\n")
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("读取失败", str(e), parent=self)
            return
        data = self._read_text(1.2)
        self._show_fw_version(data)     # 顺带回读固件版本并显示
        parsed = self._parse_cfg_line(data)
        if parsed is None:
            self.lbl_live.configure(
                text="没读到设备配置——固件可能还是旧版（没有 cfg 命令）",
                foreground="#b3261e")
            self._log("[在线] cfg 无响应：%r" % data[-200:])
            return
        odr, afs, gfs = parsed
        for cb, v in ((self.cb_odr_live, odr), (self.cb_afs_live, afs),
                      (self.cb_gfs_live, gfs)):
            vals = [str(x) for x in cb.cget("values")]
            if str(v) not in vals:
                vals.append(str(v))
                cb.configure(values=tuple(vals))
            cb.set(str(v))
        self.lbl_live.configure(
            text="设备当前配置：ODR %d Hz · 加速度 ±%d g · 陀螺 ±%d °/s"
                 % (odr, afs, gfs), foreground="#1a6b2f")
        self._log("[在线] 设备配置 ODR=%d accfs=%d gyrfs=%d" % (odr, afs, gfs))
        # 新版固件的 cfg 回显会紧跟一行 WIFI，用它回填 Wi-Fi 表单
        wc = self._parse_wifi_line(data)
        if wc is not None:
            self.var_wifi.set(bool(wc["en"]))
            for w, val in ((self.sp_ssid, wc["ssid"]), (self.sp_ip, wc["ip"])):
                w.delete(0, "end")
                w.insert(0, val)
            for w, val in ((self.sp_tport, wc["port"]), (self.sp_batch, wc["batch"])):
                w.delete(0, "end")
                w.insert(0, str(val))
            self._update_ip_hint()

    def _push_cfg(self):
        if self.link is None:
            messagebox.showwarning("在线配置", "请先点「连接设备」", parent=self)
            return
        try:
            odr = int(self.cb_odr_live.get())
            afs = int(self.cb_afs_live.get())
            gfs = int(self.cb_gfs_live.get())
        except ValueError:
            messagebox.showerror("在线配置", "有数值项不是整数", parent=self)
            return
        if odr not in IMU_ODR_STEPS:
            messagebox.showerror(
                "在线配置",
                "ODR 只支持这几个档位（LSM6DSO 的硬件步进）：\n"
                "104 / 208 / 416 / 833 / 1666 / 3332 / 6664 Hz", parent=self)
            return
        cmd = "cfg set %d %d %d\r\n" % (odr, afs, gfs)
        try:
            self.link.write(cmd.encode("ascii"))
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("下发失败", str(e), parent=self)
            return
        data = self._read_text(1.5)
        if b"ERR" in data:
            self.lbl_live.configure(text="设备拒绝了这组参数",
                                    foreground="#b3261e")
            self._log("[在线] 下发被拒：%r" % data[-300:])
            return
        self._log("[在线] 已下发 %s" % cmd.strip())
        self._query_cfg()          # 以设备回读为准，不信本地状态

    def _push_all(self):
        """一个按钮下发全部：采样率/量程 + Wi-Fi 六项，全程免烧写。"""
        if self.link is None:
            messagebox.showwarning("在线配置", "请先点「连接设备」", parent=self)
            return

        # --- 采样率 / 量程 ---
        try:
            odr = int(self.cb_odr_live.get())
            afs = int(self.cb_afs_live.get())
            gfs = int(self.cb_gfs_live.get())
        except ValueError:
            messagebox.showerror("在线配置", "有数值项不是整数", parent=self)
            return
        if odr not in IMU_ODR_STEPS:
            messagebox.showerror(
                "在线配置",
                "ODR 只支持这几个档位（LSM6DSO 的硬件步进）：\n"
                "104 / 208 / 416 / 833 / 1666 / 3332 / 6664 Hz", parent=self)
            return

        # --- Wi-Fi 六项 ---
        ssid = self.sp_ssid.get()
        pw = self.sp_pw.get()
        ip = self.sp_ip.get().strip()
        try:
            tport = int(self.sp_tport.get())
            batch = int(self.sp_batch.get())
        except ValueError:
            messagebox.showerror("在线配置", "目标端口 / 每包帧数不是整数", parent=self)
            return
        if not (1 <= tport <= 65535 and 1 <= batch <= 40):
            messagebox.showerror("在线配置", "端口 1-65535，每包帧数 1-40", parent=self)
            return
        if not ssid:
            messagebox.showerror("在线配置", "SSID 不能为空", parent=self)
            return
        if any("|" in v for v in (ssid, pw, ip)):
            messagebox.showerror("在线配置",
                                 "SSID / 密码 / IP 不能包含 '|' 字符", parent=self)
            return
        en = 1 if self.var_wifi.get() else 0

        # cfg 先下发（纯参数，不碰 Wi-Fi 驱动）；wifi set 一次原子下发，
        # 避免逐条改凭据触发 ESP_ERR_WIFI_STATE。两条命令间留足处理时间。
        cfg_cmd = "cfg set %d %d %d" % (odr, afs, gfs)
        wifi_cmd = "wifi set %s|%s|%s|%d|%d|%d" % (
            ssid, pw, ip, tport, batch, en)
        try:
            self.link.write((cfg_cmd + "\r\n").encode("ascii"))
            time.sleep(0.15)
            self.link.write((wifi_cmd + "\r\n").encode("utf-8"))
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("下发失败", str(e), parent=self)
            return
        data = self._read_text(2.0)
        if b"ERR" in data:
            messagebox.showerror(
                "下发失败",
                "设备拒绝了参数（固件可能还是旧版，需先烧写新版）：\n%s"
                % data[-400:].decode("utf-8", "replace"), parent=self)
            self._log("[在线] 下发被拒：%r" % data[-400:])
            return
        self._log("[在线] 已一次下发 ODR=%d accfs=%d gyrfs=%d + Wi-Fi 六项"
                  % (odr, afs, gfs))
        self._query_cfg()          # 以设备回读为准，并回填 Wi-Fi 表单

    # ---------------- Wi-Fi 在线配置（免烧写） ----------------

    @staticmethod
    def _parse_wifi_line(data):
        """解析固件的 WIFI 回显行，返回 dict 或 None。"""
        m = re.search(
            rb"WIFI\s+en=(\d+)\s+ssid=(\S*)\s+ip=(\S*)\s+port=(\d+)\s+"
            rb"batch=(\d+)\s+conn=(\d+)", data)
        if not m:
            return None
        return {
            "en": int(m.group(1)),
            "ssid": m.group(2).decode("utf-8", "replace"),
            "ip": m.group(3).decode("utf-8", "replace"),
            "port": int(m.group(4)),
            "batch": int(m.group(5)),
            "conn": int(m.group(6)),
        }

    def _query_wifi(self):
        if self.link is None:
            messagebox.showwarning("Wi-Fi 在线配置", "请先在「在线配置」区点「连接设备」",
                                   parent=self)
            return
        try:
            self.link.write(b"wifi\r\n")
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("读取失败", str(e), parent=self)
            return
        data = self._read_text(1.2)
        cfg = self._parse_wifi_line(data)
        if cfg is None:
            messagebox.showwarning(
                "Wi-Fi 在线配置",
                "没读到 Wi-Fi 配置——固件可能还是旧版（没有 wifi 命令）。\n"
                "需要先在 WSL 里构建烧写一次新版固件。", parent=self)
            self._log("[Wi-Fi] wifi 无响应：%r" % data[-200:])
            return
        self.var_wifi.set(bool(cfg["en"]))
        for w, val in ((self.sp_ssid, cfg["ssid"]), (self.sp_ip, cfg["ip"])):
            w.delete(0, "end")
            w.insert(0, val)
        for w, val in ((self.sp_tport, cfg["port"]), (self.sp_batch, cfg["batch"])):
            w.delete(0, "end")
            w.insert(0, str(val))
        self._update_ip_hint()
        conn_txt = "已连上" if cfg["conn"] else "未连接"
        self._log("[Wi-Fi] 设备配置：en=%d ssid=%s -> %s:%d batch=%d（Wi-Fi %s）"
                  % (cfg["en"], cfg["ssid"], cfg["ip"], cfg["port"],
                     cfg["batch"], conn_txt))

    def _push_wifi(self):
        if self.link is None:
            messagebox.showwarning("Wi-Fi 在线配置", "请先在「在线配置」区点「连接设备」",
                                   parent=self)
            return
        ip = self.sp_ip.get().strip()
        ssid = self.sp_ssid.get()
        try:
            tport = int(self.sp_tport.get())
            batch = int(self.sp_batch.get())
        except ValueError:
            messagebox.showerror("Wi-Fi 在线配置", "目标端口 / 每包帧数不是整数", parent=self)
            return
        if not (1 <= tport <= 65535 and 1 <= batch <= 40):
            messagebox.showerror("Wi-Fi 在线配置", "端口 1-65535，每包帧数 1-40", parent=self)
            return
        if not ssid:
            messagebox.showerror("Wi-Fi 在线配置", "SSID 不能为空", parent=self)
            return
        pw = self.sp_pw.get()
        if "|" in ssid or "|" in pw or "|" in ip:
            messagebox.showerror("Wi-Fi 在线配置",
                                 "SSID / 密码 / IP 不能包含 '|' 字符", parent=self)
            return
        en = 1 if self.var_wifi.get() else 0
        # 一条原子命令下发全部 6 项：固件一次收齐再应用，避免逐条下发时
        # Wi-Fi 处于 connecting 反复 set_config 触发 ESP_ERR_WIFI_STATE。
        payload = "%s|%s|%s|%d|%d|%d" % (ssid, pw, ip, tport, batch, en)
        cmd = "wifi set " + payload
        try:
            self.link.write((cmd + "\r\n").encode("utf-8"))
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("下发失败", str(e), parent=self)
            return
        data = self._read_text(1.5)
        if b"ERR" in data:
            messagebox.showerror("Wi-Fi 下发失败", "设备拒绝了参数：\n%s"
                                 % data[-300:].decode("utf-8", "replace"), parent=self)
            self._log("[Wi-Fi] 下发被拒：%r" % data[-300:])
            return
        self._log("[Wi-Fi] 已一次下发 6 项参数（立即生效并存入 NVS）")
        self._query_wifi()          # 以设备回读为准

    # ---------------- 配置读写 ----------------

    def _project_dir(self):
        return self.project.get().strip().rstrip("\\/")

    def _sdk_path(self):
        return os.path.join(self._project_dir(), "sdkconfig")

    def _open_project(self):
        p = self._project_dir()
        try:
            if os.name == "nt":
                os.startfile(p)                         # noqa: S606
            else:
                subprocess.Popen(["xdg-open", p])
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("打开目录", str(e), parent=self)

    def _fill_local_ip(self):
        ips = imu_local_ipv4(force=True)   # 用户主动点「用本机 IP」，取最新值
        if not ips:
            messagebox.showinfo("本机 IP", "没取到本机 IPv4，请手动填写", parent=self)
            return
        self.sp_ip.delete(0, "end")
        self.sp_ip.insert(0, ips[0])
        self._update_ip_hint()

    def _update_ip_hint(self):
        ips = imu_local_ipv4()
        try:
            self.lbl_local_ip.configure(
                text="本机 IP：%s　（设备的「目标主机 IP」要填这里）"
                     % ("、".join(ips) if ips else "未取到"))
        except Exception:                               # noqa: BLE001
            pass
        return ips[0] if ips else "?"

    def _load_config(self, silent=False):
        path = self._sdk_path()
        if not os.path.isfile(path):
            if not silent:
                messagebox.showwarning("配置", "找不到 sdkconfig：\n%s" % path,
                                       parent=self)
            return
        cfg = ImuSdkConfig(path)
        self.cb_chip.set("LSM6DS3 (0x69)" if cfg.get_bool("IMU_CHIP_LSM6DS3")
                         else "LSM6DSV (0x70)" if cfg.get_bool("IMU_CHIP_LSM6DSV")
                         else "LSM6DSO (0x6C)")
        # ODR / 量程不再从 sdkconfig 读：设备上以 NVS 为准，只看「在线配置」。
        self.sp_clk.delete(0, "end")
        self.sp_clk.insert(0, str(cfg.get_int("IMU_SPI_CLOCK_MHZ", 10)))
        self.sp_int1.delete(0, "end")
        self.sp_int1.insert(0, str(cfg.get_int("IMU_INT1_GPIO", 14)))

        self.var_wifi.set(cfg.get_bool("IMU_WIFI_ENABLE"))
        for w, val in ((self.sp_ssid, cfg.get("IMU_WIFI_SSID") or ""),
                       (self.sp_pw, cfg.get("IMU_WIFI_PASSWORD") or ""),
                       (self.sp_ip, cfg.get("IMU_UDP_TARGET_IP") or "")):
            w.delete(0, "end")
            w.insert(0, val)
        for w, val in ((self.sp_tport, cfg.get_int("IMU_UDP_TARGET_PORT", 5005)),
                       (self.sp_batch, cfg.get_int("IMU_UDP_BATCH_FRAMES", 20))):
            w.delete(0, "end")
            w.insert(0, str(val))

        self.var_usb.set(cfg.get_bool("IMU_USB_STREAM_DEFAULT_ON"))
        self.sp_mount.delete(0, "end")
        self.sp_mount.insert(0, cfg.get("IMU_STORAGE_MOUNT_POINT") or "/storage")
        self.sp_flush.delete(0, "end")
        self.sp_flush.insert(0, str(cfg.get_int("IMU_STORAGE_FLUSH_BYTES", 4096)))
        self._update_ip_hint()
        self._log("[配置] 已读取 %s（UDP %s:%s）"
                  % (path, cfg.get("IMU_UDP_TARGET_IP"),
                     cfg.get("IMU_UDP_TARGET_PORT")))

    def _apply_config(self):
        path = self._sdk_path()
        if not os.path.isfile(path):
            messagebox.showwarning("配置", "找不到 sdkconfig：\n%s" % path, parent=self)
            return
        try:
            clk = int(self.sp_clk.get())
            int1 = int(self.sp_int1.get())
            tport = int(self.sp_tport.get())
            batch = int(self.sp_batch.get())
            flush = int(self.sp_flush.get())
        except ValueError:
            messagebox.showerror("配置", "有数值项不是整数，请检查", parent=self)
            return
        if not (1 <= tport <= 65535 and 1 <= batch <= 40 and 1 <= clk <= 10
                and -1 <= int1 <= 48 and 512 <= flush <= 16384):
            messagebox.showerror("配置",
                                 "端口 / 每包帧数 / SPI 时钟 / GPIO 超出范围",
                                 parent=self)
            return

        chip = self.cb_chip.get()
        # 故意不写 IMU_ODR_HZ / IMU_ACCEL_FS_G / IMU_GYRO_FS_DPS：
        # 这三项归「在线配置」管，写进 sdkconfig 也不会生效（固件开机优先读
        # NVS），只会让人以为改过了。保持文件里的原值不动。
        kv = {
            "IMU_SPI_CLOCK_MHZ": clk,
            "IMU_INT1_GPIO": int1,
            "IMU_WIFI_ENABLE": "y" if self.var_wifi.get() else None,
            "IMU_WIFI_SSID": '"%s"' % self.sp_ssid.get(),
            "IMU_WIFI_PASSWORD": '"%s"' % self.sp_pw.get(),
            "IMU_UDP_TARGET_IP": '"%s"' % self.sp_ip.get().strip(),
            "IMU_UDP_TARGET_PORT": tport,
            "IMU_UDP_BATCH_FRAMES": batch,
            "IMU_USB_STREAM_DEFAULT_ON": "y" if self.var_usb.get() else None,
            "IMU_STORAGE_MOUNT_POINT": '"%s"' % (self.sp_mount.get() or "/storage"),
            "IMU_STORAGE_FLUSH_BYTES": flush,
            "IMU_CHIP_LSM6DSO": "y" if chip.startswith("LSM6DSO") else None,
            "IMU_CHIP_LSM6DS3": "y" if chip.startswith("LSM6DS3") else None,
            "IMU_CHIP_LSM6DSV": "y" if chip.startswith("LSM6DSV") else None,
        }
        cfg = ImuSdkConfig(path)
        cfg.set_many(kv)
        try:
            bak = cfg.save()
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("写入失败", str(e), parent=self)
            return
        self._log("[配置] 已写入 sdkconfig（备份：%s）"
                  % (os.path.basename(bak) if bak else "无"))
        self._log("[配置] SPI 时钟=%d MHz  INT1 GPIO=%d  UDP %s:%d  每包 %d 帧"
                  % (clk, int1, self.sp_ip.get().strip(), tport, batch))
        self._update_ip_hint()
        messagebox.showinfo(
            "配置已写入",
            "已更新 sdkconfig。\n\n"
            "芯片 / SPI / INT1 / USB 是编译期配置，要在 WSL 里手动构建烧写才生效。\n\n"
            "采样率 / 量程 用「在线配置」下发，Wi-Fi 参数用 Wi-Fi 区的"
            "「下发到设备」，都不用烧写（已存入设备 NVS）。",
            parent=self)

    # ---------------- 日志 ----------------

    def _log(self, s):
        try:
            self.log_txt.insert("end", str(s).rstrip() + "\n")
            self.log_txt.see("end")
        except tk.TclError:
            pass


# ============================================================
# 4. 独立启动（双击 / 命令行）
# ============================================================

def open_viewer(parent=None, path=None):
    """打开查看窗口，返回窗口对象。"""
    if parent is None:
        root = tk.Tk()
        root.withdraw()
        win = GridViewerWindow(root, path)
        win.protocol("WM_DELETE_WINDOW",
                     lambda: (win.destroy(), root.destroy()))
        return win, root
    return GridViewerWindow(parent, path), None


def main():
    import sys
    # 支持「选中多个日志 -> 右键用本程序打开」：Windows 会把多个路径一起传进来，
    # 以前只取 sys.argv[1]，导致只算第一份（用户看到组数只有一半）。
    paths = [p for p in sys.argv[1:] if p and os.path.isfile(p)]
    path = paths[0] if len(paths) == 1 else None
    win, root = open_viewer(None, path)
    if len(paths) > 1:
        # 多份文件：走和「目录多选」同一条合并路径
        win.after(80, lambda ps=paths: win.open_files_together(ps))
    win.lift()
    root.mainloop()


if __name__ == "__main__":
    main()
