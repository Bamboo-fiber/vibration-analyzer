# -*- coding: utf-8 -*-
"""指标：陷波 → 能量包络 → 噪声 / 撞击峰 / SNR（统计页与计算页共用）。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import re
from functools import lru_cache

import numpy as np

from analyzer.dsp.basic import _fill_holes, _movmean, base_sub
from analyzer.dsp.filters import _make_cancels, _make_filters
from analyzer.dsp.linecancel import auto_cancel, cancel_line
from analyzer.dsp.spectrum import _estimate_fs

__all__ = ["METRIC_DEFAULTS", "RATIO_HEAD", "RATIO_WIN", "RATIO_K_MIN", "RATIO_K_MAX", "energy_envelope", "block_metrics", "ratio_metrics", "formula_metrics"]


METRIC_DEFAULTS = {
    "f0": 250.0,        # 陷波中心（Hz）
    "q": 6.0,           # 陷波 Q（带宽 = f0/Q ≈ 41.7 Hz）
    "tail": 5.0,        # 窗口最后百分之几算撞击段
    "smooth": 2,        # 能量包络的滑动平均点数
    "snr": 5.0,         # SNR 通过线
    "cap": 480,         # 能量包络最多存多少点（只用于画对齐叠加，省内存）
    "capb": 0,           # 每个测点最多算多少块（0 = 全部）；默认全部算完，需要限流时再手动调
}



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
    if arr.size < 4:
        return arr.copy(), np.zeros(0, dtype=float), False
    if filt is None:
        filt = _make_filters(fs)
    ops = _ops_from_args(f0, q, notches, chain, cancels)
    xf, ok = _apply_ops(arr, fs, ops, filt=filt, fit_idx=fit_idx)
    smooth = METRIC_DEFAULTS["smooth"] if smooth is None else int(smooth)
    env = _movmean(np.square(np.diff(xf)), max(1, smooth))
    return xf, env, ok


def _ops_from_args(f0=None, q=None, notches=None, chain=None, cancels=None):
    """把 chain / notches / (f0, q) 归一成有序的 ops 列表（内层在前）。"""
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
    return ops


def _apply_ops(arr, fs, ops, filt=None, fit_idx=None):
    """按 ops 顺序作用：陷波 / 对消 / 自动对消 / 均值基线。

    只做这些处理，不做差分平方；返回 (处理后数组, 是否全部成功)。
    """
    xf = np.asarray(arr, dtype=float).copy()
    ok = True
    if filt is None:
        filt = _make_filters(fs)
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
                # ("base", 均值点数, span)：均值基线。span 给了就按固件
                # 64 窗取前 32 点均值（baseline(x, 32, 64)）。长度不变，
                # 开头凑不满窗口的点是 NaN —— 后面取最大值按有值的点算。
                xf = base_sub(xf, int(f_), int(p_) if p_ else None)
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
    return xf, ok


# 表达式里会被当作「通道变量」的标识符（与计算页 env 的键一致）
_FORMULA_CHANS = frozenset(("ax", "ay", "az", "gx", "gy", "gz", "raw"))


@lru_cache(maxsize=48)
def _compiled_formula(text):
    """预编译计算页表达式；统计页可能要跑几万块，不能每次重新 compile。"""
    return compile(text, "<calc-formula>", "eval")


def _eval_formula(expr, x=None, axis=None, data=None, t=None, fs=None,
                  fit_win=None):
    """在「计算页同款环境」里求值一条表达式（受限的 eval 白名单）。

    环境：通道轴变量（data 里的各轴）+ t / idx / fs + 滤波函数（notch 等）
    + 对消函数（cancel / denoise / autocancel）。

    单轴公式（表达式里只引用了一个通道，例如 notch(az, 125, 20)）会把
    该轴绑定成传入的 x —— 这样统计页把同一公式套到每个通道时，各算各的；
    多轴公式（az - ax）直接用 data 里的真值，不覆盖。
    """
    from analyzer.dsp.expr import _SAFE_FUNCS

    g = {"__builtins__": {}}
    g.update(_SAFE_FUNCS)
    if data:
        for k, v in data.items():
            if k in _FORMULA_CHANS:
                g[k] = np.asarray(v, dtype=float)
    toks = set(re.findall(r"[A-Za-z_]\w*", expr or "")) & _FORMULA_CHANS
    if x is not None and len(toks) <= 1:
        key = next(iter(toks)) if toks else axis
        if key:
            g[key] = np.asarray(x, dtype=float)
    n = int(np.asarray(x).size) if x is not None else 0
    g["t"] = t
    g["idx"] = np.arange(1, n + 1, dtype=float)
    g["fs"] = fs
    g.update(_make_filters(fs))
    g.update(_make_cancels(fs, fit_win=fit_win))
    with np.errstate(all="ignore"):
        return eval(_compiled_formula(expr), g, g)      # noqa: S307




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



def formula_metrics(x, t=None, fs=None, expr=None, axis=None, data=None,
                    tail=None, snr_th=None, cap=None, filt=None,
                    chain=None, notches=None, f0=None, q=None,
                    fit_win=None, cancels=None, noise_fixed=None):
    """单块指标（统计页当前口径）：按「计算」页的公式算出的数据切 95/5。

    不再内置 ``movmean(square(diff(xf)))`` 那套能量包络。口径只有一条：

        y     = 计算页公式作用在本块数据上的结果
        噪声  = 文件记录的 notch_noise（固件写进日志的噪声底）；没有该
                字段时才退回 max(|y| 的前 (100-tail)%)
        信号  = max(|y| 的后 tail%)          （撞击峰）
        SNR   = 信号 / 噪声                  （通过判据 SNR >= 阈值）

    expr：计算页公式原文（整行）。给了就按它 eval —— 任意白名单表达式
          （notch / baseline / movmean / abs / wdenoise …都行）。
    axis：公式里那个通道变量名（如 ``az``）。单轴公式按统计页每个通道
          各代一遍（``notch(ay, …)`` 在 ax 列上算的就是 notch(ax, …)）；
          多轴公式（``az - ax``）用 data 里的真值，不去改。
    data：本块所有通道的数据（跨轴公式用）。
    fit_win：(start, end) —— 对消类函数（cancel / autocancel）的拟合段，
             （计算页「起始点 / 截断点」）。None = 默认前 75%。
    noise_fixed：文件里该块记录的噪声（如 ``notch_noise``）。给了就用它
             当分母；None / 非正时退回前 (100-tail)% 的最大值。
    不给 expr 时退回 chain / notches：只做链上的处理（陷波 / 对消 / 均值
    基线），同样不做差分平方 —— 对应「计算页还没设公式」时的默认 notch。

    返回 dict 的字段与 block_metrics 相同（n / fs / dur_ms / noise / peak /
    snr / peak_pos / filt / env / t_ms / peak_i / ok）；env 是画图用的
    ``|y|``（非负），t_ms 是与它对应的时间轴（ms，从窗口起点算）。
    """
    arr = np.asarray(x, dtype=float)
    n = int(arr.size)
    out = dict(n=n, fs=float("nan"), dur_ms=float("nan"),
               noise=float("nan"), peak=float("nan"), snr=float("nan"),
               peak_pos=float("nan"), filt=False,
               env=np.zeros(0, dtype=np.float32),
               t_ms=np.zeros(0, dtype=np.float32),
               peak_i=0, ok=False)
    if n < 4:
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

    t0 = None
    if t is not None:
        cand = np.asarray(t, dtype=float)
        if cand.size == n and np.isfinite(cand).any():
            t0 = cand - cand[0]
            out["dur_ms"] = float(t0[-1] * 1000.0)
    if t0 is None and fs:
        out["dur_ms"] = float((n - 1) / float(fs) * 1000.0)

    # ---- 1. 算出「计算页公式的结果」 y ----
    ok = True
    if expr:
        try:
            val = _eval_formula(expr, x=arr, axis=axis, data=data,
                                t=t, fs=fs, fit_win=fit_win)
            y = np.atleast_1d(np.asarray(val, dtype=float)).ravel()
        except Exception:                # noqa: BLE001 - 公式算不出来 / 变量不存在
            return out
    else:
        if filt is None:
            filt = _make_filters(fs)
        ops = _ops_from_args(f0, q, notches, chain, cancels)
        y, ok = _apply_ops(arr, fs, ops, filt=filt, fit_idx=None)
        y = np.asarray(y, dtype=float).ravel()
    if y.size < 4:
        return out
    out["filt"] = bool(ok)

    # ---- 2. 噪声优先用文件记录的 notch_noise；没有时退回前 95% 最大值 ----
    # 信号始终取后 tail% 的最大值（撞击峰）。
    # 绝对值 = 幅值：公式结果有正有负（比如直接陷波后的波形），不取绝对值
    # 直接 max 会偏向正半波。
    a = np.abs(y)
    m = int(a.size)
    k = int(round((1.0 - tail / 100.0) * m))
    k = max(1, min(k, m - 1))
    noise = float("nan")
    if noise_fixed is not None:
        try:
            nf = float(noise_fixed)
        except (TypeError, ValueError):
            nf = float("nan")
        if np.isfinite(nf) and nf > 0:
            noise = nf
    if not np.isfinite(noise):
        head = a[:k]
        head_fin = head[np.isfinite(head)]
        noise = float(np.max(head_fin)) if head_fin.size else float("nan")
    tail_seg = a[k:]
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
        out["snr"] = float("inf") if peak > 0 else float("nan")
    peak_i = int(k + j)
    out["peak_pos"] = 100.0 * peak_i / max(m - 1, 1)

    # ---- 3. 画对齐叠加用的时间轴与幅值曲线 ----
    if t0 is not None and t0.size == m:
        tt = t0
    elif fs:
        tt = np.arange(m, dtype=float) / float(fs)
    else:
        tt = np.arange(m, dtype=float)

    cap = METRIC_DEFAULTS["cap"] if cap is None else int(cap)
    e = a.astype(np.float32)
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
