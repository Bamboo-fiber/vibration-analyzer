# -*- coding: utf-8 -*-
"""波形评价判据（移植自 Cs1237ImuDataShow_V3.py，纯 numpy）。

口径与参考脚本一致：

  判据曲线 c = 表达式在每块末尾 N 个采样点上的结果
               （j_raw / j_norm / envelope 先在整段上算，再取末尾 N 点）
  拐点 k     : 从曲线起点到峰值连一条弦，取弦下方垂距最大的点
  拐角 θ     : x 归一化 [0,1]、y 归一化 [基线, 峰值] 后，拐点前后两段
               最小二乘拟合直线与水平轴夹角之差
  单调比     : 拐点到峰值之间上升步数占比（允许 2% 幅度的抖动）

  良好   : θ >= good_angle 且 单调比 >= mono_min
  误触发 : θ < bad_angle 且 设定区间内 > 阈值一 的个数 > count20_min
  不好   : θ < bad_angle 且 设定区间内 > 阈值二 的个数 < count30_min（误触发优先）
  一般   : 其余

表达式引擎：把参考脚本的标量/序列函数表（halfmean / sma / diff / j_raw /
j_norm / envelope …）原样搬过来，通道变量同时接受 accel_x… 和简写 ax…
（与参考脚本一样，`^` 表示乘方）。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from analyzer.config import IMU_CHANNELS, IMU_COL0
from analyzer.dsp.probe import _probe_chan_tail

__all__ = [
    "CLASS_GOOD", "CLASS_MID", "CLASS_MISFIRE", "CLASS_BAD", "CLASS_ORDER",
    "CLASS_COLORS", "CLASS_TEXT_COLORS",
    "REGION_KNEE", "REGION_ALL", "REGION_TAIL", "REGION_LABELS",
    "CurveMetrics", "analyze_curve", "JudgeConfig", "classify_curve",
    "PRESET_FORMULAS", "FALLBACK_PRESETS", "CUSTOM_LABEL", "CUSTOM_CHAIN_LABEL",
    "ENVELOPE_LABEL", "ENVELOPE_EXPR", "J_HEAD_N", "ENVELOPE_FS",
    "AXIS_VARS", "SHORT_TO_CANON", "CANON_TO_SHORT",
    "JudgeError", "expr_axes", "expr_needs_full", "eval_curve",
    "estimate_axis_noise", "energy_envelope_arrays",
    "RouteCurve", "BlockResult", "BlockSource", "evaluate_blocks",
    "classify_blocks",
    # 计算页公式 → 判据曲线（默认口径，和「计算」页 / 统计页同一条公式）
    "CALC_SYNC_LABEL", "CALC_CHANNEL_NAME", "CalcFormula",
    "evaluate_blocks_calc",
]


# ============================================================================
# 类别与颜色（与参考脚本一字不差）
# ============================================================================
CLASS_GOOD = "良好"
CLASS_MID = "一般"
CLASS_MISFIRE = "误触发"
CLASS_BAD = "不好"
CLASS_ORDER = (CLASS_GOOD, CLASS_MID, CLASS_MISFIRE, CLASS_BAD)

CLASS_COLORS = {
    CLASS_GOOD: "#e6f7ea",
    CLASS_MID: "#f2f2f2",
    CLASS_MISFIRE: "#fff2df",
    CLASS_BAD: "#fde8e8",
}
CLASS_TEXT_COLORS = {
    CLASS_GOOD: "#1e7a36",
    CLASS_MID: "#555555",
    CLASS_MISFIRE: "#b06a00",
    CLASS_BAD: "#b03030",
}

REGION_KNEE = "knee"
REGION_ALL = "all"
REGION_TAIL = "tail"
REGION_LABELS = (
    ("拐点到末尾整段", REGION_KNEE),
    ("全波形", REGION_ALL),
    ("末尾固定 N 点", REGION_TAIL),
)


# ============================================================================
# 判据：拐点、拐角、单调性、阈值计数
# ============================================================================
@dataclass
class CurveMetrics:
    ok: bool = False
    note: str = ""
    angle: float = 0.0
    knee: int = 0
    peak_idx: int = 0
    peak: float = 0.0
    mono: float = 0.0
    peak_count: int = 0
    # 区间名 -> (超过阈值一的个数, 超过阈值二的个数)
    counts: Dict[str, Tuple[int, int]] = field(default_factory=dict)
    # 归一化坐标系下的拟合信息，供绘图把「拐角」画出来复核
    baseline: float = 0.0
    span: float = 0.0
    fit_in: Tuple[float, float] = (0.0, 0.0)   # (斜率, 截距)
    fit_out: Tuple[float, float] = (0.0, 0.0)
    seg_in: Tuple[int, int] = (0, 0)
    seg_out: Tuple[int, int] = (0, 0)

    def count(self, region: str, threshold_index: int) -> int:
        pair = self.counts.get(region) or self.counts.get("knee") or (0, 0)
        return int(pair[1] if threshold_index == 2 else pair[0])


def analyze_curve(
    curve: np.ndarray,
    threshold20: float = 20000.0,
    threshold30: float = 30000.0,
    region: str = "knee",
    tail_window: int = 8,
) -> CurveMetrics:
    """计算一条曲线的形态指标。

    region 只用于给 counts 挑一个默认值；counts 始终把三种区间都算好，
    这样「误触发」和「不好」可以用各自不同的计数区间。
    """
    m = CurveMetrics()
    c = np.asarray(curve, dtype=float).ravel()
    n = c.size
    if n < 8:
        m.note = "点数不足 8，无法判据"
        return m
    if not np.all(np.isfinite(c)):
        m.note = "曲线上存在非有限值"
        return m

    peak_idx = int(np.argmax(c))
    peak = float(c[peak_idx])
    baseline = float(np.min(c[: peak_idx + 1])) if peak_idx > 0 else float(c[0])
    span = peak - baseline
    if span <= 0:
        m.note = "曲线为常数，无波形"
        m.peak = peak
        m.peak_idx = peak_idx
        return m

    yn = (c - baseline) / span
    xn = np.arange(n, dtype=float) / (n - 1)

    # --- 拐点：弦下方最大垂距 ---
    if xn[peak_idx] > 1e-9:
        chord = yn[peak_idx] * (xn / xn[peak_idx])
        dist = chord - yn
        dist[:1] = -1e9
        knee = int(np.argmax(dist))
    else:
        knee = 0
    knee = int(max(0, min(knee, max(0, peak_idx - 1))))

    # --- 拐角：拐点前后两段拟合直线的夹角 ---
    w = int(max(3, min(15, knee)))
    ks, ke = max(0, knee - w), knee
    if ke - ks >= 2:
        slope_in, icept_in = (float(v) for v in np.polyfit(xn[ks: ke + 1], yn[ks: ke + 1], 1))
    else:
        slope_in, icept_in = 0.0, float(yn[knee])
    if peak_idx - knee >= 2:
        slope_out, icept_out = (
            float(v) for v in np.polyfit(xn[knee: peak_idx + 1], yn[knee: peak_idx + 1], 1)
        )
    else:
        slope_out, icept_out = 1e6, float(yn[knee])
    phi_in = math.degrees(math.atan(slope_in))
    phi_out = math.degrees(math.atan(max(min(slope_out, 1e6), -1e6)))
    angle = float(max(0.0, min(180.0, phi_out - phi_in)))

    # --- 上升段单调比 ---
    seg = c[knee: peak_idx + 1]
    if seg.size >= 2:
        diff = np.diff(seg)
        mono = float(np.mean(diff >= -0.02 * span))
    else:
        mono = 1.0

    # --- 阈值计数：三种区间都算出来，供不同判据各取所需 ---
    win = max(1, min(int(tail_window), n))
    zones = {
        REGION_KNEE: c[knee:],
        REGION_ALL: c,
        REGION_TAIL: c[-win:],
    }
    counts = {
        key: (int(np.sum(zone > threshold20)), int(np.sum(zone > threshold30)))
        for key, zone in zones.items()
    }

    # --- 显著峰个数（>=30% 峰值） ---
    thr = 0.3 * peak
    peak_count = 0
    for i in range(1, n - 1):
        if c[i] >= thr and c[i] >= c[i - 1] and c[i] > c[i + 1]:
            peak_count += 1
    if peak_count == 0 and peak >= thr:
        peak_count = 1

    m.ok = True
    m.angle = angle
    m.knee = knee
    m.peak_idx = peak_idx
    m.peak = peak
    m.mono = mono
    m.counts = counts
    m.peak_count = peak_count
    m.baseline = baseline
    m.span = span
    m.fit_in = (slope_in, icept_in)
    m.fit_out = (slope_out, icept_out)
    m.seg_in = (ks, ke)
    m.seg_out = (knee, peak_idx)
    return m


@dataclass
class JudgeConfig:
    good_angle: float = 75.0
    bad_angle: float = 60.0
    mono_min: float = 0.90
    threshold20: float = 20000.0
    threshold30: float = 30000.0
    count20_min: int = 5
    count30_min: int = 2
    # 误触发默认看全波形，不好默认看拐点到末尾整段（与参考脚本一致）
    region_mis: str = REGION_ALL
    region_bad: str = REGION_KNEE
    tail_window: int = 8


def classify_curve(m: CurveMetrics, cfg: JudgeConfig) -> str:
    """误触发优先于不好判定（两者判据可能同时成立）。"""
    if not m.ok:
        return CLASS_MID
    if m.angle >= cfg.good_angle and m.mono >= cfg.mono_min:
        return CLASS_GOOD
    if m.angle < cfg.bad_angle:
        if m.count(cfg.region_mis, 1) > cfg.count20_min:
            return CLASS_MISFIRE
        if m.count(cfg.region_bad, 2) < cfg.count30_min:
            return CLASS_BAD
    return CLASS_MID


# ============================================================================
# 预设公式（判据曲线下拉 / 逐点回退链）
# ============================================================================
ENVELOPE_FS = 2000.0
ENVELOPE_EXPR = "envelope(accel_x, accel_y, accel_z)"
ENVELOPE_LABEL = "当前能量包络 (150~300Hz / 20ms)"
J_HEAD_N = 32

PAIR_FUSION_AXES: Tuple[Tuple[str, str, str], ...] = (
    ("z+x", "accel_z", "accel_x"),
    ("z+y", "accel_z", "accel_y"),
    ("x+y", "accel_x", "accel_y"),
    ("x+x", "accel_x", "accel_x"),
    ("y+y", "accel_y", "accel_y"),
    ("z+z", "accel_z", "accel_z"),
)
PAIR_FUSION_MODES: Tuple[Tuple[str, str], ...] = (
    ("能量和", "({a} - halfmean({a}))^2 + ({b} - halfmean({b}))^2"),
    ("差分能量和 sma2", "sma(diff({a})^2 + diff({b})^2, 2)"),
    ("差分能量和 sma3", "sma(diff({a})^2 + diff({b})^2, 3)"),
    ("差分取大 sma2", "sma(maxof(diff({a})^2, diff({b})^2), 2)"),
    ("差分取大 sma3", "sma(maxof(diff({a})^2, diff({b})^2), 3)"),
)
_PAIR_FUSION_NAME_OVERRIDES = {
    ("z+x", "差分能量和 sma2"): "融合 z+x 差分能量和 sma2 (碰撞检测)",
}


def _pair_fusion_presets() -> Tuple[Tuple[str, str], ...]:
    items: List[Tuple[str, str]] = []
    for pair_label, axis_a, axis_b in PAIR_FUSION_AXES:
        for mode_label, template in PAIR_FUSION_MODES:
            name = _PAIR_FUSION_NAME_OVERRIDES.get(
                (pair_label, mode_label),
                "融合 {} {}".format(pair_label, mode_label),
            )
            items.append((name, template.format(a=axis_a, b=axis_b)))
    return tuple(items)


# J 与旧的 sma(diff(...), 2) 预设分开。每条轴只参与一次，保留原来的配对顺序。
J_CURVE_AXES = (
    ("Y", ("accel_y",)),
    ("Z", ("accel_z",)),
    ("X", ("accel_x",)),
) + tuple((pair.upper(), (a, b)) for pair, a, b in PAIR_FUSION_AXES if a != b)
J_PRESETS = tuple(
    (f"{label} · {axes}", f"{func}({', '.join(keys)})")
    for label, func in (("J 曲线", "j_raw"), ("归一化 J", "j_norm"))
    for axes, keys in J_CURVE_AXES
)

PRESET_FORMULAS: Tuple[Tuple[str, str], ...] = (
    ("accel_z 平方 (默认)", "(accel_z - halfmean(accel_z))^2"),
    *J_PRESETS,
    ("accel_z 差分平方 sma2 (推荐·最准)", "sma(diff(accel_z)^2, 2)"),
    ("accel_z 差分平方 sma3 (查全高)", "sma(diff(accel_z)^2, 3)"),
    ("accel_x 平方", "(accel_x - halfmean(accel_x))^2"),
    ("accel_x 差分平方 sma2", "sma(diff(accel_x)^2, 2)"),
    ("gyro_y 平方", "(gyro_y - halfmean(gyro_y))^2"),
    *_pair_fusion_presets(),
    ("融合 z+x+gyro_y 差分能量和 sma2", "sma(diff(accel_z)^2 + diff(accel_x)^2 + diff(gyro_y)^2, 2)"),
    (ENVELOPE_LABEL, ENVELOPE_EXPR),
)

# 逐点回退链：对每一个采集点，按顺序试各路公式；
# 第一路判「良好」就采纳并停，否则继续看下一路；全都不是良好时保留拐角最大的那一路。
FALLBACK_PRESETS: Dict[str, Tuple[Tuple[str, str], ...]] = {
    "自动回退 z平方→x平方": (
        ("z平方", "(accel_z - halfmean(accel_z))^2"),
        ("x平方", "(accel_x - halfmean(accel_x))^2"),
    ),
    "自动回退 z平方→x平方→gyro_y平方": (
        ("z平方", "(accel_z - halfmean(accel_z))^2"),
        ("x平方", "(accel_x - halfmean(accel_x))^2"),
        ("gyro_y平方", "(gyro_y - halfmean(gyro_y))^2"),
    ),
    "自动回退 z差分→x差分": (
        ("z差分", "sma(diff(accel_z)^2, 2)"),
        ("x差分", "sma(diff(accel_x)^2, 2)"),
    ),
    "自动回退 z差分→x差分→gyro_y差分": (
        ("z差分", "sma(diff(accel_z)^2, 2)"),
        ("x差分", "sma(diff(accel_x)^2, 2)"),
        ("gyro_y差分", "sma(diff(gyro_y)^2, 2)"),
    ),
}
CUSTOM_CHAIN_LABEL = "自动回退·自定义链"
CUSTOM_LABEL = "自定义表达式"

# ============================================================================
# 通道命名：参考脚本用 accel_x…，本工程日志用 ax…
# ============================================================================
AXIS_VARS: Tuple[str, ...] = ("accel_x", "accel_y", "accel_z", "gyro_x", "gyro_y", "gyro_z")
SHORT_TO_CANON = {
    "ax": "accel_x", "ay": "accel_y", "az": "accel_z",
    "gx": "gyro_x", "gy": "gyro_y", "gz": "gyro_z",
}
CANON_TO_SHORT = {v: k for k, v in SHORT_TO_CANON.items()}
_AXIS_RE = re.compile(r"\b(accel_x|accel_y|accel_z|gyro_x|gyro_y|gyro_z|ax|ay|az|gx|gy|gz)\b")
_FULL_RE = re.compile(r"\b(?:j_raw|j_norm|envelope)\s*\(")


class JudgeError(Exception):
    """表达式 / 数据问题（界面上直接显示原因）。"""


def expr_axes(expr: str) -> set:
    """表达式引用到的通道（统一换成 accel_x… 全名）。"""
    out = set()
    for m in _AXIS_RE.finditer(expr or ""):
        tok = m.group(1)
        out.add(SHORT_TO_CANON.get(tok, tok))
    return out


def expr_needs_full(expr: str) -> bool:
    """j_raw / j_norm / envelope 要先用整段数据算，再取末尾 N 点。"""
    return bool(_FULL_RE.search(expr or ""))


# ============================================================================
# 表达式函数表（参考脚本的 _f_* 原样搬过来）
# ============================================================================
def _f_halfmean(x: np.ndarray, frac: float = 0.5) -> float:
    x = np.asarray(x, dtype=float).ravel()
    if x.size == 0:
        return 0.0
    frac = min(max(float(frac), 0.01), 1.0)
    k = max(1, int(round(x.size * frac)))
    return float(np.mean(x[:k]))


def _f_sma(x: np.ndarray, w) -> np.ndarray:
    x = np.asarray(x, dtype=float).ravel()
    w = int(round(float(w)))
    if w <= 1 or x.size == 0:
        return x
    w = min(w, x.size)
    kernel = np.ones(w) / w
    padded = np.concatenate([np.full(w - 1, x[0]), x])
    return np.convolve(padded, kernel, mode="valid")


def _f_shift(x: np.ndarray, k) -> np.ndarray:
    x = np.asarray(x, dtype=float).ravel()
    k = int(round(float(k)))
    if x.size == 0 or k == 0:
        return x
    if abs(k) >= x.size:
        return np.full(x.size, x[0] if k > 0 else x[-1])
    if k > 0:
        return np.concatenate([np.full(k, x[0]), x[:-k]])
    return np.concatenate([x[-k:], np.full(-k, x[-1])])


def _f_step(x: np.ndarray, thr=0.0) -> np.ndarray:
    return (np.asarray(x, dtype=float) > float(thr)).astype(float)


def _f_diff(x: np.ndarray, n=1) -> np.ndarray:
    arr = np.asarray(x, dtype=float)
    n = int(round(float(n)))
    if arr.size > n:
        return np.diff(arr, n=n)
    return np.zeros_like(arr)


def _f_where(cond, a, b):
    return np.where(np.asarray(cond, dtype=float) != 0, a, b)


def estimate_axis_noise(a: np.ndarray, head_n: int = 200) -> float:
    """用采集开始的 head_n 个点估计一轴的 diff 噪声（MAD 法）。

    陀螺仪量化到 4 个 LSB，diff 的 MAD 常常是 0，所以对量化轴改用
    99 分位 / 2.5 折算，并保底 2.0，避免阈值为零。
    """
    a = np.asarray(a, dtype=float)
    if a.size < 8:
        return 2.0
    seg = a[: min(head_n, a.size)]
    d = np.diff(seg)
    if d.size == 0:
        return 2.0
    med = np.median(d)
    mad = float(np.median(np.abs(d - med)) * 1.4826)
    if mad < 1e-9:
        q = float(np.percentile(np.abs(d), 99))
        mad = max(q / 2.5, 2.0)
    return mad


def _j_curve(*axes, normalized: bool = False, head_n: int = J_HEAD_N) -> np.ndarray:
    """以开头 head_n 点标定各轴噪声，按同一尺度回算整段归一化 J（或原始 J）。"""
    cols = [np.asarray(a, dtype=float).ravel() for a in axes]
    n = cols[0].size if cols else 0
    if not n or any(c.size != n for c in cols):
        raise JudgeError("J 曲线需要非空且长度一致的轴数据")
    if normalized and n < head_n:
        raise JudgeError(
            f"当前只有 {n} 个采样点，少于归一化 J 的标定点数 {head_n} 点。"
            "请改用原始 J 曲线。"
        )

    curve = np.zeros(n, dtype=float)
    energy = np.zeros(n - 1, dtype=np.int64)
    for c in cols:
        if (not np.all(np.isfinite(c)) or np.any(c < -32768) or np.any(c > 32767)
                or np.any(c != np.trunc(c))):
            raise JudgeError("J 曲线需要有符号 16 位的原始加速度计数")
        d = np.diff(c.astype(np.int64))
        squared = d * d
        if normalized:
            sigma = int(estimate_axis_noise(c, head_n) * 1000 + 0.5)
            den = sigma * sigma
            squared = np.minimum((squared * 1000000000 + den // 2) // den, 0x7fffffff)
        energy += squared
    if energy.size:
        curve[1] = energy[0]
        curve[2:] = (energy[:-1] + energy[1:]) // 2
    return curve


def _medfilt(x: np.ndarray, k: int = 5) -> np.ndarray:
    """中值滤波（零填充，与 scipy.signal.medfilt 同口径）。"""
    x = np.asarray(x, dtype=float)
    if k <= 1 or x.size < k:
        return x
    half = k // 2
    xp = np.pad(x, half, mode="constant", constant_values=0.0)
    win = np.lib.stride_tricks.sliding_window_view(xp, k)
    return np.median(win, axis=1)


def energy_envelope_arrays(cols: Sequence[np.ndarray], *, fs: float = ENVELOPE_FS,
                           lo: float = 150.0, hi: float = 300.0, order: int = 4,
                           smooth: int = 40, median_k: int = 5) -> np.ndarray:
    """N 轴原始 ADC -> 平滑能量包络（与输入等长）。

    中值去孤立尖峰 -> 减中位数去直流 -> 零相位带通 -> 各轴平方和开方
    -> smooth 点居中滑动平均。带通复用 analyzer.dsp.filters（无 scipy 时走 FFT）。
    """
    cols = [np.asarray(a, dtype=float).ravel() for a in cols if np.asarray(a).size]
    if not cols:
        raise JudgeError("envelope() 至少需要一个轴的数据")
    n = min(c.size for c in cols)
    if n < 8:
        raise JudgeError("能量包络至少需要 8 个采样点（当前 {}）".format(n))
    cols = [c[:n] for c in cols]

    if median_k > 1 and n >= median_k:
        cols = [_medfilt(c, median_k) for c in cols]
    cols = [c - np.median(c) for c in cols]

    from analyzer.dsp.filters import _make_filters
    try:
        bp = _make_filters(float(fs))["bandpass"]
        filt = [np.asarray(bp(c, lo, hi, order), dtype=float) for c in cols]
    except ValueError as exc:
        raise JudgeError(str(exc))
    env = np.sqrt(sum(y * y for y in filt))

    w = max(1, min(int(smooth), n))
    return np.convolve(env, np.ones(w) / w, mode="same")


def _make_funcs(j_head_n: int) -> Dict[str, object]:
    return {
        "sqrt": np.sqrt,
        "log": np.log,
        "log10": np.log10,
        "exp": np.exp,
        "abs": lambda x: np.abs(x),
        "sin": np.sin, "cos": np.cos, "tan": np.tan,
        "sign": np.sign,
        "square": lambda x: np.asarray(x, dtype=float) ** 2,
        "floor": np.floor, "round": np.round,
        "mean": lambda x: float(np.mean(x)),
        "halfmean": _f_halfmean,
        "sum": lambda x: float(np.sum(x)),
        "median": lambda x: float(np.median(x)),
        "std": lambda x: float(np.std(x)),
        "min": lambda x: float(np.min(x)),
        "max": lambda x: float(np.max(x)),
        "ptp": lambda x: float(np.ptp(x)),
        "cumsum": lambda x: np.cumsum(np.asarray(x, dtype=float)),
        "cummax": lambda x: np.maximum.accumulate(np.asarray(x, dtype=float)),
        "diff": _f_diff,
        "sma": _f_sma,
        "smooth": _f_sma,
        "clip": lambda x, lo, hi=None: np.clip(
            np.asarray(x, dtype=float),
            float(lo),
            float(hi) if hi is not None else np.inf,
        ),
        "norm": lambda *args: np.sqrt(sum(np.asarray(a, dtype=float) ** 2 for a in args)),
        "maxof": lambda a, b: np.maximum(a, b),
        "minof": lambda a, b: np.minimum(a, b),
        "pow": lambda x, p: np.asarray(x, dtype=float) ** float(p),
        "shift": _f_shift,
        "where": _f_where,
        "step": _f_step,
        "j_raw": lambda *args: _j_curve(*args, head_n=j_head_n),
        "j_norm": lambda *args: _j_curve(*args, normalized=True, head_n=j_head_n),
        "envelope": lambda *args: energy_envelope_arrays(list(args)),
    }


def eval_curve(expr: str, channels: Dict[str, np.ndarray], tail: int = 64,
               *, j_head_n: int = J_HEAD_N) -> np.ndarray:
    """在「参考脚本同款环境」里求值一条判据表达式，返回曲线数组。

    channels: {全名 accel_x/… : 该通道数组}（尾段还是整段由调用方决定）。
    普通表达式只用末尾 tail 点；j_raw / j_norm / envelope 用传进来的整段算，
    结果再取末尾 tail 点 —— 与参考脚本 compute_curve 一致。
    """
    expr = (expr or "").strip()
    if not expr:
        raise JudgeError("表达式不能为空")
    if "__" in expr:
        raise JudgeError("表达式不支持双下划线")
    axes = expr_axes(expr)
    if not axes:
        raise JudgeError(
            "表达式里没有通道变量（可用 accel_x / accel_y / accel_z / gyro_x / gyro_y / gyro_z，"
            "或简写 ax / ay / az / gx / gy / gz）"
        )
    full = expr_needs_full(expr)

    data: Dict[str, np.ndarray] = {}
    for axis in axes:
        arr = channels.get(axis)
        if arr is None:
            raise JudgeError("该块缺少通道 " + CANON_TO_SHORT[axis])
        arr = np.asarray(arr, dtype=float).ravel()
        if arr.size == 0:
            raise JudgeError("该块缺少通道 " + CANON_TO_SHORT[axis])
        if not full and tail and arr.size > tail:
            arr = arr[-int(tail):]
        data[axis] = arr
    n = min(a.size for a in data.values())

    env: Dict[str, object] = {"__builtins__": {}}
    env.update(_make_funcs(int(j_head_n)))
    for axis, arr in data.items():
        env[axis] = arr[:n]
        env[CANON_TO_SHORT[axis]] = arr[:n]
    env["idx"] = np.arange(n, dtype=float)
    env["n"] = float(n)
    env["pi"] = math.pi
    env["e"] = math.e

    try:
        code = compile(expr.replace("^", "**"), "<judge-curve>", "eval")
        with np.errstate(all="ignore"):
            val = eval(code, env, env)      # noqa: S307 - 白名单命名空间
    except JudgeError:
        raise
    except Exception as exc:                # noqa: BLE001
        raise JudgeError("表达式错误：{}".format(exc))

    arr = np.asarray(val, dtype=float)
    if arr.ndim == 0:
        arr = np.full(n, float(arr), dtype=float)
    arr = arr.ravel()
    if arr.size == 0:
        raise JudgeError("表达式结果为空序列")
    if not np.all(np.isfinite(arr)):
        bad = int(np.sum(~np.isfinite(arr)))
        raise JudgeError(
            "表达式中出现 {} 个 inf/nan（常见原因：开负数平方根、除以零、0 的对数）".format(bad)
        )
    if full and tail and arr.size > int(tail):
        arr = arr[-int(tail):]
    return arr


# ============================================================================
# 逐块读数 / 批量求值 / 分类
# ============================================================================
_RAW_FMTS = ("probe", "presbuf")


class BlockSource:
    """按块提供六轴原始数据（末尾 tail 点或整段），只读用到的块/通道。"""

    def __init__(self, log, tail: int):
        self.log = log
        self.tail = max(int(tail), 8)
        self.fmt = getattr(log, "fmt", "") or ""
        self.channels = [c for c in (getattr(log, "imu_channels", None) or [])
                         if c in IMU_CHANNELS]
        self._raw = self.fmt in _RAW_FMTS and hasattr(log, "path")
        self._f = open(log.path, "rb") if self._raw else None
        self._ci = None
        self._craw = b""
        self._bi = None
        self._bimu = None

    def has(self, axis: str) -> bool:
        return CANON_TO_SHORT.get(axis) in self.channels

    def close(self):
        if self._f is not None:
            try:
                self._f.close()
            except OSError:
                pass
            self._f = None

    def _read_raw(self, i: int) -> bytes:
        if self._ci == i:
            return self._craw
        blk = self.log.blocks[i]
        off = int(blk["offset"])
        end = int(blk["end"]) if blk.get("end") else off + (1 << 20)
        self._f.seek(off)
        self._craw = self._f.read(max(end - off, 1024))
        self._ci = i
        return self._craw

    def _load_imu(self, i: int):
        if self._bi == i:
            return self._bimu
        try:
            _strain, imu = self.log.load_block(i)
        except Exception:                   # noqa: BLE001
            imu = None
        self._bimu = np.asarray(imu, dtype=float) if imu is not None else np.empty((0, 8))
        self._bi = i
        return self._bimu

    def channel(self, i: int, short: str, full: bool = False) -> Optional[np.ndarray]:
        """第 i 块 short 通道的数组（末尾 tail 点 / 整段）；没有返回 None。"""
        if short not in self.channels:
            return None
        if self._raw:
            raw = self._read_raw(i)
            v = _probe_chan_tail(raw, short, 10 ** 9 if full else self.tail)
            if v is None or v.size == 0:
                return None
            v = np.asarray(v, dtype=float)
            if not full and v.size > self.tail:
                v = v[-self.tail:]
            return v
        imu = self._load_imu(i)
        col = IMU_COL0 + IMU_CHANNELS.index(short)
        if imu.ndim != 2 or imu.shape[0] == 0 or imu.shape[1] <= col:
            return None
        v = np.asarray(imu[:, col], dtype=float)
        fin = np.isfinite(v)
        if not fin.any():
            return None
        v = v[: int(np.flatnonzero(fin)[-1]) + 1]     # 去掉尾部 NaN 填充
        if not full and v.size > self.tail:
            v = v[-self.tail:]
        return v if v.size else None

    def full_data(self, i: int) -> Tuple[Dict[str, np.ndarray], Optional[np.ndarray]]:
        """整块数据 ({短名: 整段数组}, 时间列 t) —— 给「计算页公式」求值用。

        方向与 ``log.load_block`` 一致（`_imu_forward` 会把旧固件的倒序块翻正）。
        原始日志走字节直读（比整块文本解析快一个量级）；其它格式复用 load_block。
        """
        out: Dict[str, np.ndarray] = {}
        t: Optional[np.ndarray] = None
        if self._raw:
            for short in self.channels:
                v = self.channel(i, short, full=True)
                if v is not None and v.size:
                    out[short] = np.asarray(v, dtype=float)
            t = self._raw_time(i)
            if t is not None and t.size >= 2:
                fin = t[np.isfinite(t)]
                if fin.size >= 2 and fin[-1] < fin[0]:
                    # 旧固件倒着导出的块：与 load_block 一样整段翻正
                    t = t[::-1].copy()
                    out = {k: v[::-1].copy() for k, v in out.items()}
            if t is not None and t.size and not np.isfinite(t[0]):
                fin = t[np.isfinite(t)]
                if fin.size:
                    t = t - float(fin.min())
            return out, t
        imu = self._load_imu(i)
        if imu.ndim != 2 or imu.shape[0] == 0:
            return out, t
        for short in self.channels:
            col = IMU_COL0 + IMU_CHANNELS.index(short)
            if imu.shape[1] <= col:
                continue
            v = np.asarray(imu[:, col], dtype=float)
            fin = np.isfinite(v)
            if not fin.any():
                continue
            v = v[: int(np.flatnonzero(fin)[-1]) + 1]
            if v.size:
                out[short] = v
        if imu.shape[1] > 1:
            tv = np.asarray(imu[:, 1], dtype=float)
            fin = np.isfinite(tv)
            if fin.any():
                t = tv[: int(np.flatnonzero(fin)[-1]) + 1]
        return out, t

    def _raw_time(self, i: int) -> Optional[np.ndarray]:
        """从原始块字节里取 ``imu_time: [...]``（秒），没有返回 None。"""
        raw = self._read_raw(i)
        key = b"imu_time: ["
        k = raw.find(key)
        if k < 0:
            return None
        k += len(key)
        j = raw.find(b"]", k)
        if j < 0:
            return None
        try:
            arr = np.array(raw[k:j].replace(b",", b" ").split(), dtype=float)
        except ValueError:
            return None
        return arr if arr.size else None


# ============================================================================
# 计算页公式 → 判据曲线（「筛选」页默认口径）
# ============================================================================
CALC_SYNC_LABEL = "计算页公式 (同步)"
CALC_CHANNEL_NAME = "计算页公式"


@dataclass
class CalcFormula:
    """计算页当前生效的公式（和统计页同一口径）。

    expr      : 当前公式原文（单行；与统计页 `_parse_calc_expr` 选中的是同一行）
    ch        : 单轴公式默认代哪一列（ax..gz / raw；统计页 `calc_ch`）
    by_block  : 「自动频点陷波」按块下标的公式表（文件记录了 notch_freq_hz 时）
    by_point  : 旧日志按测点扫谱得到的公式表
    trim/cut/metric_win : 计算页「起始点 / 截断点 / 指标也只算这段」（对消拟合段）
    """

    expr: str = ""
    ch: str = ""
    by_block: Dict[int, str] = field(default_factory=dict)
    by_point: Dict[str, str] = field(default_factory=dict)
    trim: int = 0
    cut: int = 0
    metric_win: bool = False
    error: str = ""

    def expr_for(self, i: int, blk: Optional[dict] = None) -> str:
        e = self.by_block.get(int(i)) if self.by_block else None
        if not e and self.by_point:
            pt = (blk or {}).get("point")
            e = self.by_point.get(pt)
            if not e:
                e = self.by_point.get(str(pt))
            if not e:
                try:
                    e = self.by_point.get(int(pt))
                except (TypeError, ValueError):
                    e = None
        if not e:
            e = self.expr
        return (e or "").strip()

    def key(self) -> tuple:
        return (self.expr or "", self.ch or "",
                tuple(sorted((int(k), str(v)) for k, v in self.by_block.items())),
                tuple(sorted((str(k), str(v)) for k, v in self.by_point.items())),
                int(self.trim), int(self.cut), int(bool(self.metric_win)),
                self.error or "")

    def describe(self) -> str:
        """给报告 / 提示用的一句来源说明。"""
        if self.error:
            return self.error
        if self.by_block:
            return "自动频点陷波（按块用文件记录的频点）：%d 块，共 %d 种公式" % (
                len(self.by_block), len(set(self.by_block.values())))
        if self.by_point:
            return "自动频点陷波（按测点）：%d 个测点，共 %d 种公式" % (
                len(self.by_point), len(set(self.by_point.values())))
        return self.expr


@dataclass
class RouteCurve:
    name: str = ""
    expr: str = ""
    curve: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=float))
    error: str = ""


@dataclass
class BlockResult:
    index: int
    label: str = CLASS_MID
    channel: str = ""
    expr: str = ""
    metrics: Optional[CurveMetrics] = None
    curve: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=float))
    error: str = ""


def _block_curve(src: BlockSource, i: int, expr: str, tail: int) -> np.ndarray:
    if not (expr or "").strip():
        raise JudgeError("表达式不能为空")
    axes = expr_axes(expr)
    if not axes:
        raise JudgeError(
            "表达式里没有通道变量（可用 accel_x / accel_y / accel_z / gyro_x / gyro_y / gyro_z，"
            "或简写 ax / ay / az / gx / gy / gz）"
        )
    missing = [CANON_TO_SHORT[a] for a in sorted(axes) if not src.has(a)]
    if missing:
        raise JudgeError("该块缺少通道 " + "、".join(missing))
    full = expr_needs_full(expr)
    chans: Dict[str, np.ndarray] = {}
    for axis in axes:
        short = CANON_TO_SHORT[axis]
        arr = src.channel(i, short, full=full)
        if arr is None or arr.size == 0:
            raise JudgeError("该块缺少通道 " + short)
        chans[axis] = arr
    return eval_curve(expr, chans, tail)


def evaluate_blocks(log, chain: Sequence[Tuple[str, str]], tail: int = 64,
                    progress=None) -> List[List[RouteCurve]]:
    """逐块按回退链逐路算判据曲线。返回 [[RouteCurve, …] 每块]（链顺序）。

    progress(i, n) 每 100 块回调一次（界面刷新状态文字用）。
    """
    n = int(getattr(log, "n_blocks", 0) or 0)
    out: List[List[RouteCurve]] = []
    src = BlockSource(log, tail)
    try:
        for i in range(n):
            routes: List[RouteCurve] = []
            for name, expr in chain:
                rc = RouteCurve(name=name, expr=expr)
                try:
                    rc.curve = _block_curve(src, i, expr, tail)
                except JudgeError as exc:
                    rc.error = str(exc)
                except Exception as exc:        # noqa: BLE001 - 数值异常别炸界面
                    rc.error = "表达式错误：{}".format(exc)
                routes.append(rc)
            out.append(routes)
            if progress is not None and i % 100 == 0:
                progress(i, n)
    finally:
        src.close()
    return out


def _calc_block_curve(src: BlockSource, i: int, expr: str,
                      spec: CalcFormula, tail: int) -> np.ndarray:
    """用「计算」页同款引擎（_eval_formula，整块数据）算一条判据曲线。

    结果整段算完再取末尾 tail 点作为判据窗口 —— 与计算页的图、统计页的
    y 是同一个数，只是筛选页只看最后 tail 点。
    """
    from analyzer.dsp.linecancel import _fit_window
    from analyzer.dsp.metrics import _eval_formula, _FORMULA_CHANS
    from analyzer.dsp.spectrum import _estimate_fs

    expr = (expr or "").strip()
    if not expr:
        raise JudgeError(spec.error or "计算页还没有可用的公式")
    channels, t = src.full_data(i)
    if not channels:
        raise JudgeError("该块没有 IMU 数据")
    series = dict(channels)
    fs = _estimate_fs(t) if t is not None else None
    if fs is None or not np.isfinite(fs) or fs <= 0:
        try:
            f_log = float(getattr(src.log, "fs", None))
            fs = f_log if np.isfinite(f_log) and f_log > 0 else float("nan")
        except (TypeError, ValueError):
            fs = float("nan")

    # 「指标也只算这段」（计算页老口径 V36）：数据先砍前 trim、再只留末尾 cut
    if spec.metric_win:
        n0 = (t.size if t is not None
              else (next(iter(series.values())).size if series else 0))
        if spec.trim > 0 and n0 > spec.trim:
            if t is not None:
                t = t[spec.trim:] - float(t[spec.trim])
            series = {k: v[spec.trim:] for k, v in series.items()}
        n1 = (t.size if t is not None
              else (next(iter(series.values())).size if series else 0))
        if spec.cut > 0 and n1 > spec.cut:
            if t is not None:
                t = t[-spec.cut:] - float(t[-spec.cut])
            series = {k: v[-spec.cut:] for k, v in series.items()}

    # 用哪一列当 x / axis：计算页公式的底轴；没有就退到公式里引用的第一个通道
    axis = (spec.ch or "").strip()
    if axis not in series:
        refs = [tok for tok in re.findall(r"[A-Za-z_]\w*", expr)
                if tok in _FORMULA_CHANS and tok in series]
        axis = refs[0] if refs else (next(iter(series)) if series else "")
    if axis not in series:
        raise JudgeError("该块缺少计算页公式要用的通道")
    x = np.asarray(series[axis], dtype=float)
    fit_win = None
    if not spec.metric_win and (spec.trim > 0 or spec.cut > 0):
        w = _fit_window(x.size, spec.trim, spec.cut)
        if w is not None:
            fit_win = (int(w[0]), int(w[1]))
    try:
        val = _eval_formula(expr, x=x, axis=axis, data=series, t=t, fs=fs,
                            fit_win=fit_win)
    except Exception as exc:            # noqa: BLE001 - 公式写错 / 缺函数都给清楚原因
        raise JudgeError("计算页公式算不出来：{}".format(exc))

    y = np.atleast_1d(np.asarray(val, dtype=float)).ravel()
    if y.size == 0:
        raise JudgeError("计算页公式结果为空序列")
    if tail and y.size > int(tail):
        y = y[-int(tail):].astype(float, copy=True)
    else:
        y = y.astype(float, copy=True)
    if y.size < 8:
        raise JudgeError("判据曲线只有 %d 点，少于 8 点判不了" % y.size)
    fin = np.isfinite(y)
    if not fin.all():
        # 计算页口径本来就容忍局部 inf/nan：``baseline(…, 32, 64)`` 这类
        # 均值基线开头凑不满窗口的 63 点是 NaN（公式正常现象），计算页的
        # 统计按有限点取最大、画图跳过，不当作失败。判据只看末尾 tail 点：
        # 窗口里有限点够 8 个就把 inf/nan 线性插值补上，不够才判不了。
        n_fin = int(fin.sum())
        if n_fin < 8:
            raise JudgeError(
                "计算页公式结果末尾 %d 点里有 %d 个 inf/nan，只有 %d 个有限值，判不了"
                "（常见原因：开负数平方根、除以零、0 的对数）" % (y.size, y.size - n_fin, n_fin))
        xp = np.flatnonzero(fin).astype(float)
        y = np.interp(np.arange(y.size, dtype=float), xp, y[fin])
    return np.ascontiguousarray(y, dtype=float)


def evaluate_blocks_calc(log, spec: CalcFormula, tail: int = 64,
                         progress=None) -> List[List[RouteCurve]]:
    """逐块用「计算」页的公式求值（每块一条曲线；自动频点陷波按块换公式）。

    返回形状与 ``evaluate_blocks`` 相同（[[RouteCurve, …], …]），
    这样 ``classify_blocks`` 不用区分曲线来自哪个引擎。
    """
    n = int(getattr(log, "n_blocks", 0) or 0)
    out: List[List[RouteCurve]] = []
    src = BlockSource(log, tail)
    try:
        for i in range(n):
            try:
                blk = log.block_meta(i)
            except Exception:          # noqa: BLE001
                blk = None
            rc = RouteCurve(name=CALC_CHANNEL_NAME)
            rc.expr = spec.expr_for(i, blk)
            try:
                rc.curve = _calc_block_curve(src, i, rc.expr, spec, tail)
            except JudgeError as exc:
                rc.error = str(exc)
            except Exception as exc:   # noqa: BLE001 - 数值异常别炸界面
                rc.error = "计算页公式算不出来：{}".format(exc)
            out.append([rc])
            if progress is not None and i % 100 == 0:
                progress(i, n)
    finally:
        src.close()
    return out


def classify_blocks(routes: Sequence[Sequence[RouteCurve]], cfg: JudgeConfig,
                    lock_misfire: bool = True):
    """把每块的各路曲线按当前判据参数分类；返回 (results, used 通道计数)。

    回退规则同参考脚本：
      第一路判「良好」就采纳并停；「回退时不救误触发」勾着时，第一路判
      「误触发」也直接停；否则继续试下一路，全都不良好时保留拐角最大的那一路。
    """
    results: List[BlockResult] = []
    used: Dict[str, int] = {}
    for i, block_routes in enumerate(routes):
        best: Optional[BlockResult] = None
        for rc in block_routes:
            res = BlockResult(index=i, channel=rc.name, expr=rc.expr)
            if rc.error or rc.curve.size == 0:
                res.error = rc.error or "没有曲线"
                if best is None:
                    best = res
                continue
            res.curve = rc.curve
            m = analyze_curve(rc.curve, cfg.threshold20, cfg.threshold30,
                              cfg.region_bad, cfg.tail_window)
            res.metrics = m
            res.label = classify_curve(m, cfg)
            if res.label == CLASS_GOOD:
                best = res
                break
            if lock_misfire and res.label == CLASS_MISFIRE:
                best = res
                break
            if (best is None or best.metrics is None
                    or (m.ok and m.angle > best.metrics.angle)):
                best = res
        chosen = best if best is not None else BlockResult(index=i)
        used[chosen.channel] = used.get(chosen.channel, 0) + 1
        results.append(chosen)
    return results, used
