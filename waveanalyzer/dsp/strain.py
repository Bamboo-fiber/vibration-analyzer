# -*- coding: utf-8 -*-
"""应变片：跳变 / 跳变率 / 平台判据与有效率复核。

拆分自原 grid_viewer.py，函数体未改动；改算法只改这里。
"""

import numpy as np


__all__ = ["SG_JUMP_MIN", "SG_JR_MIN", "SG_FLAT", "SG_LIMITS", "sg_clip", "sg_recheck", "strain_gate"]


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
