# -*- coding: utf-8 -*-
"""工频与干扰线抵消：单频精确陷波、自动找线、自适应抵消。

拆分自原 grid_viewer.py，函数体未改动；改算法只改这里。
"""

import numpy as np


__all__ = ["CANCEL_GUARD", "CANCEL_HALF", "DENOISE_LINES", "AUTO_MIN_RATIO", "AUTO_FMIN", "AUTO_MAX", "SCAN_MERGE_HZ", "_guard_points", "_fit_window", "_est_line_freq", "cancel_line", "auto_lines", "auto_cancel"]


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
