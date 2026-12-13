# -*- coding: utf-8 -*-
"""拐点：压入位移曲线拐点检测流水线。

拆分自原 grid_viewer.py，函数体未改动；改算法只改这里。
"""

import numpy as np


__all__ = ["KNEE_DEFAULTS", "knee_pipeline"]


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
