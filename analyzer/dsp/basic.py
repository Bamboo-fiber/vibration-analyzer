# -*- coding: utf-8 -*-
"""基础处理：滑动平均、基线扣除、补缺、RMS、归一化、聚类、数字格式化。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import numpy as np

from analyzer.config import _XY_SNAP

__all__ = ["_cluster_coords", "_movmean", "base_sub", "_fill_holes", "_rms", "_ac_rms", "_normalize", "_num", "_stat_text"]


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




def base_sub(x, win=32, span=None):
    """把「win 点滑动均值」当基线，逐点减掉 —— 去掉直流 / 慢漂移，撞击尖峰留着。

    默认窗口取「**以这个点结尾**的 win 个点」（和 MATLAB 的 movmean 末端对齐方式一致）：

        base[i] = mean(x[i-win+1 .. i])
        y[i]    = x[i] - base[i]

    ``span``（第三参数，默认等于 win）用来对齐固件 PRTouch 的 64/32 口径：
    维护 span 点滑窗（x[i-span+1 .. i]），基线只取**窗前半 win 点**的均值
    （即更早的那半段），当前点减它：

        base[i] = mean(x[i-span+1 .. i-span+win])
        y[i]    = x[i] - base[i]

    例如 ``baseline(x, 32, 64)`` 就是 MF079 固件 `pres_tri_check` 的
    「64 点滑窗 → 减前 32 点均值」，输出从第 span 个点起有效（更早为 NaN）。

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
    try:
        sp = int(round(float(span))) if span is not None else w
    except (TypeError, ValueError):
        sp = w
    sp = max(w, min(sp, n))
    fin = np.isfinite(arr)
    if not fin.any():
        return arr.copy()
    y = np.full(n, np.nan)
    if n < sp:
        return y
    v = np.where(fin, arr, 0.0)
    cs = np.concatenate(([0.0], np.cumsum(v)))
    cn = np.concatenate(([0.0], np.cumsum(fin.astype(float))))
    # s[k] = 窗口 [k, k+w) 的和。默认（span==w）记到末尾 k+w-1；
    # span>w 时该均值是滑窗 [i-sp+1, i] 的前半段，记到 i=k+sp-1。
    s = cs[w:] - cs[:-w]
    m = cn[w:] - cn[:-w]
    with np.errstate(invalid="ignore", divide="ignore"):
        base = np.divide(s, m, out=np.full(s.size, np.nan), where=m > 0)
    k_end = n - sp + 1                    # 能完整放下 span 窗的点数
    y[sp - 1:] = arr[sp - 1:] - base[:k_end]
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




def _num(v):
    """把频率/阶数格式化成紧凑字符串，避免表达式里出现 120.00000000001。"""
    return f"{float(v):.6g}"
