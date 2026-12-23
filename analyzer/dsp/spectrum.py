# -*- coding: utf-8 -*-
"""频谱：幅值谱 / Welch / STFT、采样率估计、主峰搜索。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import numpy as np


__all__ = ["_SPEC_WINDOWS", "FS_MODE_TOL", "_flat_top", "_get_window", "_detrend", "_fs_interval_mode", "_estimate_fs", "_amplitude_spectrum", "_welch_psd", "_stft", "_find_peaks", "_peak_share", "_segment_bands", "_auto_notch_freqs", "_auto_notch_expr"]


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


def _auto_notch_freqs(f, amp, k=3, df=None):
    """自动频点陷波：从（平均）幅值谱里取最强的 k 个峰，返回频率（Hz）。

    和主峰栏同一套找峰规则（`_find_peaks`）：局部极大、按幅值排序、
    相邻峰至少隔 3 个分辨率单元。取不到的（谱太平）就给几个算几个。
    """
    f = np.asarray(f, dtype=float)
    amp = np.asarray(amp, dtype=float)
    if f.size < 3 or amp.size != f.size:
        return []
    dfm = df or max(float(f[1] - f[0]) if f.size > 1 else 1.0, 1e-9)
    out = []
    for j in _find_peaks(f, amp, k=int(k), df=dfm):
        fr = float(f[j])
        if np.isfinite(fr) and fr > 0:
            out.append(round(fr, 4))
    return out


AUTO_NOTCH_BW = 8.0         # 自动频点陷波的陷波总带宽（Hz，±4 Hz）
AUTO_NOTCH_SPAN = 64        # 固件基线滑窗总长（前 32 点均值，pres_tri_check）


def _auto_notch_expr(ch, freqs, bw=AUTO_NOTCH_BW, win=32,
                     span=AUTO_NOTCH_SPAN):
    """按频点表拼「多级陷波 → 去基线 → 平方 → 差分」的统计口径：

        diff(square(baseline(notch(notch(notch(az, f1, Q1, 1), f2, Q2, 1),
                                    f3, Q3, 1), win, span)))

    和计算页「自动频点陷波」按钮写进表达式框的完全一样；统计页按测点
    各用一份。freqs 可以是空表（该测点没有明显峰 → 只做基线）。

    顺序/口径与 MF079 固件 `pres_notch_enable` 完全一致：
    - 三级陷波：每一级写 ``notch(..., 1)`` → 固件同款因果 RBJ biquad
      （Q=f0/8，单遍逐点、int16 限幅取整；不是默认 filtfilt/FFT 零相位）；
    - 去基线：``baseline(x, 32, 64)`` → 固件 64 点滑窗取前 32 点均值
      （``mean(x[n-63..n-32])``，当前点减它；不是末尾 32 点含当前点）；
    - 平方 → 差分：``sq = (x-baseline)^2``，``adiff = |sq[n]-sq[n-1]|``
      （对应 prtouch_v3_wrapper.py `_notch_diff_noise` 与 src/prtouch_v3.c
      `pres_tri_check`）。固件 notch_threshold = notch_k × notch_noise 就是
      这个平方能量域差分，写反顺序或换通用陷波/基线都会对不上阈值。

    陷波带宽固定为 ``bw`` Hz（默认 8 Hz，即 ±4 Hz），所以每个频点的
    Q 不同：``Q = f / bw``（和 notch 里 ``带宽 = f / Q`` 互逆）。
    """
    try:
        bw = float(bw)
    except (TypeError, ValueError):
        bw = AUTO_NOTCH_BW
    if not (np.isfinite(bw) and bw > 0):
        bw = AUTO_NOTCH_BW
    inner = str(ch)
    for fq in (freqs or []):
        fq = float(fq)
        q = fq / bw
        # 第 4 个参数 causal=1：走固件同款因果 RBJ 二阶陷波（单遍、逐点限幅取整），
        # 不是软件默认的 filtfilt / FFT 零相位陷波
        inner = "notch(%s, %.4f, %s, 1)" % (inner, fq, "%.6g" % q)
    return "diff(square(baseline(%s, %d, %d)))" % (
        inner, int(win), int(span))


def _segment_bands(x, fs, n_full, win_name, detrend_mode, rel=0.1,
                   max_bands=5):
    """选中时段单独做谱，找出有明显能量的频段（供整段频谱上标注用）。

    频谱**主体**仍是整段数据算的（N、df 不变）；这里只用选中段的点算出
    「这段时间里有哪些频率成分」，补零到整段长度让频率网格与整段谱对齐。
    补零只把谱线画密，真正的分辨率仍由选中点数 m 决定。

    做法：去趋势 + 加窗 → 补零 rfft → 取幅值 >= rel×最大值的频点 →
    相邻（间隔不超过选中段自己的一个频点）的合并成一段 → 按能量占比
    取前 max_bands 段，按频率从低到高返回。

    返回 [{lo, hi, f, amp, share}, ...]；lo/hi 是频段边界（Hz），
    f/amp 是段内峰值，share 是该段占选中段交流能量的百分比。
    """
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    m = int(x.size)
    try:
        n_full = int(n_full)
    except (TypeError, ValueError):
        n_full = m
    if m < 8 or fs <= 0 or n_full <= 0:
        return []
    n_fft = max(n_full, m)
    w = _get_window(win_name, m)
    ws = float(w.sum())
    if ws <= 0:
        return []
    # 去趋势用「窗加权」版本：先在加窗后的意义下减掉均值/直线再乘窗。
    # 若照搬按点数平均去均值，短段（非整数个周期）减掉的常数经汉宁窗
    # 会在 0 Hz 附近鼓出一个假频带（实测 120 点 125 Hz 纯正弦会多出
    # 5~15 Hz「频带」），窗加权去均值保证加窗序列的直流严格为 0。
    i = np.arange(m, dtype=float)
    if detrend_mode == "mean":
        c = float(np.sum(x * w)) / ws
        xs = (x - c) * w
    elif detrend_mode == "linear" and m >= 3:
        swi = float(np.sum(w * i))
        swii = float(np.sum(w * i * i))
        swx = float(np.sum(w * x))
        swix = float(np.sum(w * i * x))
        det = ws * swii - swi * swi
        if abs(det) > 1e-12:
            a = (ws * swix - swi * swx) / det
            b = (swx - a * swi) / ws
            xs = (x - (a * i + b)) * w
        else:
            xs = (x - float(np.sum(x * w)) / ws) * w
    else:
        xs = x * w
    spec = np.fft.rfft(xs, n=n_fft)
    amp = 2.0 * np.abs(spec) / ws
    f = np.fft.rfftfreq(n_fft, d=1.0 / fs)
    k0 = 1                                  # 跳过直流，只看交流频段
    if amp.size <= k0:
        return []
    top = float(amp[k0:].max())
    if not np.isfinite(top) or top <= 0:
        return []
    on = np.where(amp[k0:] >= rel * top)[0] + k0
    if on.size == 0:
        return []

    gap = max(1, int(round(n_fft / float(m))))   # 1 个选中段频点的宽度
    runs = []
    s = p = int(on[0])
    for k in on[1:]:
        k = int(k)
        if k - p <= gap:
            p = k
        else:
            runs.append((s, p))
            s = p = k
    runs.append((s, p))

    pw = amp ** 2
    tot = float(pw[k0:].sum()) or 1.0
    out = []
    for s, p in runs:
        j = s + int(np.argmax(amp[s:p + 1]))
        out.append(dict(lo=float(f[s]), hi=float(f[p]),
                        f=float(f[j]), amp=float(amp[j]),
                        share=float(pw[s:p + 1].sum()) / tot * 100.0))
    out.sort(key=lambda b: b["share"], reverse=True)
    out = out[:max(1, int(max_bands))]
    out.sort(key=lambda b: b["lo"])
    return out
