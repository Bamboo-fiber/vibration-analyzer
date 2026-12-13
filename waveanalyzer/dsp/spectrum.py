# -*- coding: utf-8 -*-
"""频谱：幅值谱 / Welch / STFT、采样率估计、主峰搜索。

拆分自原 grid_viewer.py，函数体未改动；改算法只改这里。
"""

import numpy as np


__all__ = ["_SPEC_WINDOWS", "FS_MODE_TOL", "_flat_top", "_get_window", "_detrend", "_fs_interval_mode", "_estimate_fs", "_amplitude_spectrum", "_welch_psd", "_stft", "_find_peaks", "_peak_share"]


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
