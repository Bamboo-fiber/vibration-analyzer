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

# ---------------- matplotlib 延迟导入（见 waveanalyzer/ui/mpl.py）----------------
# 这里只保留同名别名，下面所有 Figure(...) 用法改成 _mpl.Figure 以保持延迟加载。
from waveanalyzer.ui import mpl as _mpl              # noqa: E402
from waveanalyzer.ui.mpl import ensure_mpl, prewarm_mpl  # noqa: E402

# ============================================================
# 常量（v2.3.5 起拆分到 waveanalyzer/config.py）
# ============================================================
# 这里用显式导入保持原有名字可见，下面所有代码无需改动。
from waveanalyzer.config import (                     # noqa: E402
    BLOCK_SAMPLES, APP_VERSION, MIN_FW_VERSION, APP_TITLE, BAR_BG,
    IMU_COL0, IMU_CHANNELS, IMU_LOG_CAP, IMU_TITLES, IMU_COLORS,
    STRAIN_COLOR, SEL_BAND, PEAK_SIDE_W, PEAK_COUNT,
    _PT_RE, _HEADER_RE, _PT_MARK,
    _PROBE_RE, _PROBE_MARK, _PROBE_RUN_RE, _KV_RE,
    _POINT_HEAD_RE, _REC_HEAD_RE, _TIME_RE, _DATA_RE, _KV_PAIR_RE,
    _XY_SNAP,
)


# ---------------- 快速索引用的标记 ----------------
# 老格式（POINT 分组）建索引用 bytes.find 直接扫标记，比 "^...$" 多行正则
# 快一个数量级（50MB 文件：0.7s -> 0.06s）。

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


# 查看模式：(键, 显示名)

# ---- 应变片有效性判据（10-22 定稿；10-28 起阈值可在统计页「判据…」里调）----
# 应变片 64 点里必须出现一次「探头抬起」的离散台阶；没有台阶的那几条
# （锯齿振荡 + 缓慢爬升、末端平的）是调零失败，**整条作废，不进入任何统计**。
# 两条同时满足才算有效：
#     末端单点跳变 >= jump_min ADC         有效实测 3537–8399，失效 19–202
#     跳变 / 基线噪声 >= jr_min            有效 ≥ 11.4，失效 ≤ 0.8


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


# ============================================================
# 2.7 导出 HTML 报告：工具函数
# ============================================================

from waveanalyzer.ui.format import (                     # noqa: E402
    _esc, _fmt, _fmt_sig, _fig_png, _html_table, _agg, _fnum,
    _human_size,
)


# ---------------- 界面适配辅助 ----------------

from waveanalyzer.ui.kit import (                      # noqa: E402
    _DPI_DONE, enable_dpi_awareness, ui_scale, _work_area,
    fit_geometry, setup_ttk_style, sync_canvas_size, ToolTip,
)

# ---------------- 拆分后的模块（原在本文件内）----------------
from waveanalyzer.dsp.basic import (
    _cluster_coords, _movmean, base_sub, _fill_holes, _rms, _ac_rms, _normalize,
    _num, _stat_text,
)
from waveanalyzer.dsp.wavelet import (
    _WAV_FILTERS, WAV_BASES, WAV_KINDS, WAV_NORMS, _wav_pair, _dwt_step,
    _idwt_step, _wav_threshold, wdenoise, _cwt_power,
)
from waveanalyzer.dsp.expr import _SAFE_FUNCS, eval_expr
from waveanalyzer.dsp.linecancel import (
    CANCEL_GUARD, CANCEL_HALF, DENOISE_LINES, AUTO_MIN_RATIO, AUTO_FMIN, AUTO_MAX,
    SCAN_MERGE_HZ, _guard_points, _fit_window, _est_line_freq, cancel_line,
    auto_lines, auto_cancel,
)
from waveanalyzer.dsp.filters import (
    FILTER_KINDS, _FILTER_NAMES, _SCIPY_SIGNAL, _SCIPY_TRIED, _SIGNAL_LOCK,
    _signal, _soft_band, _fft_filter, _iir, _make_filters, _make_cancels,
    _band_edges, _parse_bands, _filter_expr, filter_chain, notch_chain,
)
from waveanalyzer.dsp.spectrum import (
    _SPEC_WINDOWS, FS_MODE_TOL, _flat_top, _get_window, _detrend,
    _fs_interval_mode, _estimate_fs, _amplitude_spectrum, _welch_psd, _stft,
    _find_peaks, _peak_share,
)
from waveanalyzer.dsp.strain import (
    SG_JUMP_MIN, SG_JR_MIN, SG_FLAT, SG_LIMITS, sg_clip, sg_recheck, strain_gate,
)
from waveanalyzer.dsp.metrics import (
    METRIC_DEFAULTS, RATIO_HEAD, RATIO_WIN, RATIO_K_MIN, RATIO_K_MAX,
    energy_envelope, block_metrics, ratio_metrics,
)
from waveanalyzer.dsp.mesh import (
    _MESH_MARK, _MESH_BLOCK_MAX, _MESH_PT_RE, _parse_mesh_block, mesh_terms, _mono,
    mesh_formula_text, mesh_fit,
)
from waveanalyzer.dsp.knee import KNEE_DEFAULTS, knee_pipeline
from waveanalyzer.dsp.probe import (
    _probe_chan_tail, scan_az_tails, tail_features, rise_width,
)
from waveanalyzer.data.parse import (
    _REC_MARK, _POINT_MARK, _POINT_LINE_RE, _PROBE_CHAN_ALIASES, _PROBE_CHAN_SCAN,
    _PROBE_STRAIN_SCAN, _CHAN_SCAN_LIMIT, _TIMELOG_RE, _TIME_KV_RE, _NUMB,
    _PROBE_REF_TICK_RE, _PROBE_REF_TIME_RE, _PROBE_IMU_RANGE_RE, _PROBE_NLOG_RE,
    _PROBE_IMU_START_RE, _PROBE_Z_START_RE, _PROBE_END_TICK_RE, _PROBE_DT_Z_IMU_RE,
    _PROBE_DT_END_Z_RE, _PROBE_T_Z_RE, _PROBE_T_IMU_RE, _PROBE_T_TRIG_RE,
    _PROBE_IAZ_RE, _PROBE_ZCT_RE, _PROBE_TICK_HZ, _TICK_WRAP, _parse_block_text,
    _num_array, _parse_probe_text, _imu_forward, _parse_point_block,
)
from waveanalyzer.data.models import (
    GridLog, ProbeLog, PointLog, TimeLog, ProbeTimingLog,
)
from waveanalyzer.data.loader import (
    BATCH_EXTS, scan_log_folder, parse_probe_timing, _empty_timing,
    merge_probe_timing, load_log, is_grid_log, FolderLog,
)
from waveanalyzer.imu.protocol import (
    IMU_FRAME_SIZE, IMU_MAGIC, IMU_FRAME_FMT, IMU_USB_MAGIC, IMU_USB_HDR_SIZE,
    IMU_USB_SAMPLE_BYTES, IMU_USB_MAX_COUNT, IMU_USB_MAX_PERIOD_US, IMU_CH_KEYS,
    IMU_AXIS_COLORS, _imu_crc_table, imu_crc16, imu_parse_frame, imu_parse_buffer,
    imu_parse_stream, _IMU_CRC_TAB,
)
from waveanalyzer.imu.net import (
    _NO_CONSOLE, _IPV4_CACHE, imu_list_ports, imu_local_ipv4, imu_to_posix,
)
from waveanalyzer.imu.sources import (
    ImuRawSerial, imu_open_serial, ImuSource, ImuUdpSource, ImuSerialSource,
    ImuDemoSource,
)
from waveanalyzer.imu.device import (
    IMU_ACCEL_LSB_MG, IMU_GYRO_LSB_MDPS, IMU_ODR_STEPS, IMU_PROJECT_DEFAULT,
    imu_usbipd_busid, imu_usbipd, ImuSdkConfig,
)

# ---------------- 各页签面板（原在本文件内）----------------
from waveanalyzer.ui.labels import (
    VIEW_ITEMS, VIEW_LABEL, VIEW_LABEL_OF, QUICK_VARS, VAR_DESC, POINT_PARAMS,
    QUICK_OPS, STAT_VIEWS,
)
from waveanalyzer.dsp.bst import (
    BST_SAMPLES_PER_POINT, BST_OK_RANGE, BST_OK_STD, BST_OK_COLORS, _BST_KV_RE,
    _BST_SKIP, _BST_SEQ_RE, _bst_fmt, _bst_xy,
)
from waveanalyzer.pages.calc import CalcPanel
from waveanalyzer.pages.knee import KneePanel
from waveanalyzer.pages.spectrum import SpectrumPanel
from waveanalyzer.pages.timeline import TimePanel
from waveanalyzer.pages.mesh import MeshPanel
from waveanalyzer.pages.filter import FilterPanel
from waveanalyzer.pages.bst import BstPanel
from waveanalyzer.pages.live import ImuLivePanel
from waveanalyzer.pages.device import ImuDevicePanel


# ============================================================
# 1. 日志解析
# ============================================================


# ============================================================
# 2. 主查看窗口
# ============================================================

from waveanalyzer.ui.pointdrop import PointDrop              # noqa: E402
from waveanalyzer.ui.shell import ShellMixin                 # noqa: E402
from waveanalyzer.pages.wave import WavePageMixin             # noqa: E402
from waveanalyzer.pages.table import TablePageMixin           # noqa: E402
from waveanalyzer.pages.stat import StatPageMixin             # noqa: E402


class GridViewerWindow(ShellMixin, WavePageMixin, TablePageMixin,
                       StatPageMixin, tk.Toplevel):
    """IMU 六轴 + 应变片 查看窗口（标签页：波形 / 数据表 / 统计 / 计算 / 频谱）。"""


# ============================================================
# 3. IMU / 应变片 计算面板（嵌在「计算」标签页里）
# ============================================================


# ============================================================
# 3.5 频谱分析（嵌在「频谱」标签页里）
# ============================================================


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


# ============================================================
# 3.5 时间查：热床图 + 每次触发明细
# ============================================================


# ============================================================
# 3b. 网床平面图（每次调平结束的 25 点结果）
# ============================================================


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


# ---------------- 偏移页（块头 bst_zoft 等数值的逐点分布） ----------------


# ============================================================
# 3.5 IMU 实时采集 + 设备配置（对接 VIBRATION_ANALYZER 固件）
# ============================================================
# 固件帧格式（components/data_pipeline/include/imu_packet.h）：
#   0 magic 2B AA55 | 2 seq 2B | 4 ts_us 8B | 12 gyro 6B | 18 accel 6B
#   24 flags 2B | 26 crc16 2B（前 26 字节）| 28 reserved 4B  → 共 32B 小端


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
