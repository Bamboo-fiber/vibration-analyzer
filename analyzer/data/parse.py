# -*- coding: utf-8 -*-
"""日志解析原语：块头 / probe 块 / POINT 记录的正则与提取函数。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import re
import numpy as np

from analyzer.config import BLOCK_SAMPLES, IMU_CHANNELS, _DATA_RE, _KV_RE, _TIME_RE

__all__ = ["_REC_MARK", "_POINT_MARK", "_POINT_LINE_RE", "_PROBE_CHAN_ALIASES", "_PROBE_CHAN_SCAN", "_PROBE_STRAIN_SCAN", "_CHAN_SCAN_LIMIT", "_TIMELOG_RE", "_TIME_KV_RE", "_NUMB", "_PROBE_REF_TICK_RE", "_PROBE_REF_TIME_RE", "_PROBE_IMU_RANGE_RE", "_PROBE_NLOG_RE", "_PROBE_IMU_START_RE", "_PROBE_Z_START_RE", "_PROBE_END_TICK_RE", "_PROBE_DT_Z_IMU_RE", "_PROBE_DT_END_Z_RE", "_PROBE_T_Z_RE", "_PROBE_T_IMU_RE", "_PROBE_T_TRIG_RE", "_PROBE_IAZ_RE", "_PROBE_ZCT_RE", "_PROBE_TICK_HZ", "_TICK_WRAP", "_parse_block_text", "_num_array", "_parse_probe_text", "_imu_forward", "_parse_point_block", "_PRESBUF_SEP_RE", "_is_presbuf_head"]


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




# ---------------- presbuf 连续采集日志（无坐标格式） ----------------
# 块与块之间只用一行 #### 分隔（首尾各一行，相邻两块之间是连续两行）：
#   ##################
#   ref_time: 2617.118326
#   imu_sensor: mc3419
#   imu_units: raw_adc
#   imu_time: [0.0, 0.0005, ...]
#   accel_x: [-675, -243, ...]
#   accel_y: [...]
#   accel_z: [...]
#   imu_samples_logged: 4024
#   ##################
_PRESBUF_SEP_RE = re.compile(rb"(?m)^[ \t]*#{6,}[ \t]*\r?$")


def _is_presbuf_head(head):
    """文件头判定 presbuf 格式：有块分隔线 + imu_time，且不是 probe 块头。"""
    return (b"probe at" not in head
            and b"imu_time:" in head
            and _PRESBUF_SEP_RE.search(head) is not None)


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




# ---------------- 时间查日志（只有时间戳，没有波形） ----------------

# 一行一次触发，形如：
#   run=1/1 sample=1 x=5.000 y=145.000 t_z=138.201076 t_imu=138.326434
#   t_trig=138.827201 imu_after_z_s=0.125358 z_cmd_to_trigger_s=0.626125
_TIMELOG_RE = re.compile(rb"(?m)^[ \t]*run=\S+[ \t]+sample=\d+.*?t_z=")


_TIME_KV_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([^\s]+)")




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
