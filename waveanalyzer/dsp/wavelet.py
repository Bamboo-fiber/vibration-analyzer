# -*- coding: utf-8 -*-
"""小波：离散小波降噪（db2/db4/db6/haar）与复 Morlet / 墨西哥帽连续变换。

拆分自原 grid_viewer.py，函数体未改动；改算法只改这里。
"""

import numpy as np


__all__ = ["_WAV_FILTERS", "WAV_BASES", "WAV_KINDS", "WAV_NORMS", "_wav_pair", "_dwt_step", "_idwt_step", "_wav_threshold", "wdenoise", "_cwt_power"]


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
