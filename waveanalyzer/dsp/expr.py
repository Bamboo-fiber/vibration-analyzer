# -*- coding: utf-8 -*-
"""表达式求值：计算页 / 拐点页的受限 eval 白名单。

拆分自原 grid_viewer.py，函数体未改动；改算法只改这里。
"""

import numpy as np

from waveanalyzer.dsp.basic import _movmean, _normalize, _rms, base_sub
from waveanalyzer.dsp.wavelet import wdenoise

__all__ = ["_SAFE_FUNCS", "eval_expr", "_SAFE_FUNCS"]


_SAFE_FUNCS = {
    "abs": np.abs, "sqrt": np.sqrt, "square": np.square, "power": np.power,
    "sin": np.sin, "cos": np.cos, "tan": np.tan,
    "arcsin": np.arcsin, "arccos": np.arccos, "arctan": np.arctan,
    "exp": np.exp, "log": np.log, "log10": np.log10,
    "mean": np.mean, "std": np.std, "var": np.var, "median": np.median,
    "max": np.max, "min": np.min, "ptp": np.ptp,
    "sum": np.sum, "clip": np.clip, "where": np.where,
    "floor": np.floor, "ceil": np.ceil, "round": np.round,
    "deg2rad": np.deg2rad, "rad2deg": np.rad2deg,
    "diff": np.diff, "cumsum": np.cumsum, "gradient": np.gradient,
    "movmean": _movmean, "rms": _rms, "normalize": _normalize,
    "baseline": base_sub,
    "pi": np.pi, "e": np.e,
}




def eval_expr(expr, env):
    """在受限命名空间中求值表达式，返回标量或 ndarray。"""
    g = {"__builtins__": {}}
    g.update(_SAFE_FUNCS)
    g.update(env)
    return eval(expr, g, g)          # noqa: S307 - 已用白名单限制




_SAFE_FUNCS["wdenoise"] = wdenoise      # 计算页表达式里可直接写 wdenoise(az, 3)
