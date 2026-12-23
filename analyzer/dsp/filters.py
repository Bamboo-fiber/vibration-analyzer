# -*- coding: utf-8 -*-
"""滤波器：低通/高通/带通/带阻/陷波，FFT 与 IIR 两条路线，滤波链解析。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import math
import re
import threading
import numpy as np

from analyzer.dsp.basic import _fill_holes, _num
from analyzer.dsp.linecancel import AUTO_FMIN, AUTO_MAX, DENOISE_LINES, auto_cancel, cancel_line

__all__ = ["FILTER_KINDS", "_FILTER_NAMES", "_SCIPY_SIGNAL", "_SCIPY_TRIED", "_SIGNAL_LOCK", "_signal", "_soft_band", "_fft_filter", "_iir", "_make_filters", "_make_cancels", "_band_edges", "_parse_bands", "_filter_expr", "filter_chain", "notch_chain"]


FILTER_KINDS = ["低通", "高通", "带通", "带阻", "陷波"]


_FILTER_NAMES = ("lowpass", "highpass", "bandpass", "bandstop", "notch")



# scipy 的 butter/filtfilt 时域特性最好；没装 scipy 就退回 FFT 频域滤波，
# 结果可用（只是过渡带稍宽）。惰性导入：不滤波就不加载，也不拖慢启动
# （和 matplotlib 一个思路）。
_SCIPY_SIGNAL = None


_SCIPY_TRIED = False


_SIGNAL_LOCK = threading.Lock()     # 见 _signal()：导入要在锁里做完再置 TRIED




def _signal():
    """惰性导入 scipy.signal；拿不到返回 None（改走 FFT 滤波）。

    **必须加锁，而且 `_SCIPY_TRIED` 要等导入真做完才置位**：
    统计页在后台线程里算指标，界面线程同时在画计算页，两边会同时调这里。
    原来先把 `_SCIPY_TRIED = True` 再 import，后台线程会看到「已试过」但
    `_SCIPY_SIGNAL` 还是 None，于是退回 FFT 滤波 —— 同一个公式、同一块数据，
    自动算和重算出来的噪声差 20%（10-31 实测 SNR 中位 131.5 / 146.1）。
    """
    global _SCIPY_SIGNAL, _SCIPY_TRIED
    if _SCIPY_TRIED:
        return _SCIPY_SIGNAL
    with _SIGNAL_LOCK:
        if not _SCIPY_TRIED:
            try:
                from scipy import signal as _sg
                _SCIPY_SIGNAL = _sg
            except Exception:                   # 没装 / 装坏了都不算致命
                _SCIPY_SIGNAL = None
            _SCIPY_TRIED = True                 # 导入彻底结束（成功或失败）才置位
    return _SCIPY_SIGNAL




def _soft_band(f, lo, hi, tw):
    """频率增益：lo~hi 之间为 1，两侧各 tw 宽度内余弦过渡，之外为 0。"""
    g = np.clip((f - (lo - tw)) / tw, 0.0, 1.0)
    return np.minimum(g, np.clip(((hi + tw) - f) / tw, 0.0, 1.0))




def _fft_filter(x, fs, lo, hi, stop=False):
    """FFT 频域滤波（零相移）。

    stop=True 表示**抑制** lo~hi 这一段（带阻 / 陷波），否则只保留这一段。
    过渡带用余弦斜坡而不是砖墙，抑制Gibbs振铃。
    """
    x = np.asarray(x, dtype=float)
    n = x.size
    if n < 16 or fs <= 0:
        return x.copy()
    f = np.fft.rfftfreq(n, d=1.0 / fs)
    tw = max(2.0 * fs / n, 0.25)              # 过渡带至少 2 个频率分辨率
    g = _soft_band(f, lo, hi, tw)
    if stop:
        g = 1.0 - g
    return np.fft.irfft(np.fft.rfft(x) * g, n=n)




def _iir(x, b, a, fallback, causal=False):
    """IIR 滤波，两种跑法。

    causal=False（默认，离线）：``filtfilt`` 正反各滤一遍 → **零相位**，
        峰位一点不动。代价是它要**整段数据**（末端还得靠未来点算初值），
        实时链路里物理上做不到。
    causal=True（单遍，实时）：``lfilter`` 顺着跑一遍 → 一个点进来出一个点，
        **可以逐采样实时跑**。代价是带群延迟、相位有移动，波形和离线不一样。

    单遍这条路**必须先把滤波器状态预置成「第一个采样点的稳态」**（``lfilter_zi``），
    否则状态从 0 起步，信号本身却在 -2050，头几十毫秒是一段纯假的衰减振荡 ——
    11_3 的应变数据上，这段假振荡比真撞击还大，直接把噪声项顶高 1.6 倍
    （实测 81.4k → 133.3k）。固件里对应的做法就是：**先拿第一个 ADC 读数把
    递推寄存器灌满，再开始输出**（或者上电后丢掉前 ~10 个时间常数的点）。

    数据太短或滤波器不稳时退回 fallback()（FFT 频域，只有零相位一种）。
    """
    x = np.asarray(x, dtype=float)
    sg = _signal()
    if sg is not None:
        try:
            if causal:
                zi = None
                if x.size and np.isfinite(x[0]):
                    try:
                        zi = sg.lfilter_zi(b, a) * x[0]
                    except Exception:            # noqa: BLE001 - 老 scipy 没有
                        zi = None
                return sg.lfilter(b, a, x, zi=zi)[0] if zi is not None \
                    else sg.lfilter(b, a, x)
            return sg.filtfilt(b, a, x)
        except Exception:                       # noqa: BLE001
            if causal:
                raise
    if causal:
        raise ValueError("单遍因果滤波（第 4 个参数填 1）需要 scipy；"
                         "当前环境没有 scipy，只能用零相位版本")
    return fallback()




def _wrap_nan(fn):
    """让整段滤波对 NaN 洞友好：滤前按邻近值填洞，滤完把原来的空位还原成 NaN。

    ``baseline(az, 32)`` 开头 31 个点故意留空（见 ``base_sub``）。直接把它丢给
    filtfilt / FFT 滤波，一个 NaN 会把整条输出撒成 NaN —— 以前
    ``notch(baseline(az, 32), 125, 20.8)`` 整条全是 NaN 就是这个原因。
    现在只把洞中间填上再滤，输出仍然只在原空位是 NaN，长度和点号不变。

    全段都无效 / 没有洞时原样返回（不额外复制）。
    """
    def wrapped(x, *args, **kwargs):
        arr = np.asarray(x, dtype=float)
        fin = np.isfinite(arr)
        if fin.all():
            return fn(arr, *args, **kwargs)
        if not fin.any():
            return arr.copy()
        y = np.asarray(fn(_fill_holes(arr), *args, **kwargs), dtype=float)
        if y.shape == arr.shape:
            y = np.where(fin, y, np.nan)
        return y
    wrapped.__name__ = getattr(fn, "__name__", "filter")
    wrapped.__doc__ = getattr(fn, "__doc__", None)
    return wrapped




def _make_filters(fs):
    """按采样率造一组滤波函数，注入计算页表达式环境。

    计算页的表达式里可以直接写::

        lowpass(ax, 120)            四阶巴特沃斯低通，截至 120 Hz
        highpass(az, 5, 2)          高通，截至 5 Hz，2 阶
        bandpass(gx, 100, 130)      只留 100~130 Hz
        bandstop(ax, 118, 132)      抑制 118~132 Hz
        notch(ax, 125, 30)          陷波：125 Hz、Q=30（-3dB 带宽约 4 Hz）

    默认都是**零相位**（filtfilt，正反各一遍，峰位不动），要整段数据才算得出来。
    最后一个参数填 1 = **单遍因果**（lfilter，顺着跑一遍）::

        lowpass(ay, 74, 4, 1)       单遍四阶低通，能逐采样实时跑
        notch(ay, 250, 30, 1)       单遍陷波，同上

    单遍的代价是群延迟 + 相位移动，波形和零相位版不一样；它存在的意义是
    「离线模拟实时链路」—— 看设备上会输出成什么样、峰晚多少毫秒。

    fs 未知时返回的函数会抛错，提示回「轴噪声滤波」栏手工填采样率。
    """
    try:
        fs = float(fs)
    except (TypeError, ValueError):
        fs = 0.0
    if not np.isfinite(fs) or fs <= 0:
        def _no_fs(*_a, **_k):
            raise ValueError("采样率未知：请在「轴噪声滤波」栏的 fs 里手工填一个，"
                             "或换一个有正常时间列的数据块")
        return {n: _no_fs for n in _FILTER_NAMES}

    nyq = fs / 2.0

    def _chk(*freqs):
        for v in freqs:
            if v <= 0 or v >= nyq:
                raise ValueError(
                    f"频率 {_num(v)} Hz 超出范围：要 > 0 且 < 奈奎斯特频率 "
                    f"{nyq:.2f} Hz")

    def lowpass(x, fc, order=4, causal=0):
        _chk(fc)
        sg = _signal()
        if sg is not None:
            b, a = sg.butter(int(order), fc / nyq, btype="low")
            return _iir(x, b, a, lambda: _fft_filter(x, fs, 0.0, fc),
                        causal=bool(causal))
        return _fft_filter(x, fs, 0.0, fc)

    def highpass(x, fc, order=4, causal=0):
        _chk(fc)
        sg = _signal()
        if sg is not None:
            b, a = sg.butter(int(order), fc / nyq, btype="high")
            return _iir(x, b, a, lambda: _fft_filter(x, fs, fc, nyq),
                        causal=bool(causal))
        return _fft_filter(x, fs, fc, nyq)

    def bandpass(x, f1, f2, order=4, causal=0):
        lo, hi = min(f1, f2), max(f1, f2)
        _chk(lo, hi)
        sg = _signal()
        if sg is not None:
            b, a = sg.butter(int(order), [lo / nyq, hi / nyq], btype="bandpass")
            return _iir(x, b, a, lambda: _fft_filter(x, fs, lo, hi),
                        causal=bool(causal))
        return _fft_filter(x, fs, lo, hi)

    def bandstop(x, f1, f2, order=4, causal=0):
        lo, hi = min(f1, f2), max(f1, f2)
        _chk(lo, hi)
        sg = _signal()
        if sg is not None:
            b, a = sg.butter(int(order), [lo / nyq, hi / nyq], btype="bandstop")
            return _iir(x, b, a, lambda: _fft_filter(x, fs, lo, hi, stop=True),
                        causal=bool(causal))
        return _fft_filter(x, fs, lo, hi, stop=True)

    def _prtouch_notch(x, f0, q):
        """MF079 固件同款因果二阶陷波：RBJ notch，逐点递推、int16 限幅取整。

        对应 prtouch_v3_wrapper.py `_notch_filter` / src/prtouch_v3.c
        `notch_apply`：Q = f0/bw、w0=2πf0/fs、alpha=sin(w0)/(2Q)；
        y[n]=b0x[n]+b1x[n-1]+b2x[n-2]-a1y[n-1]-a2y[n-2]，
        每级输出限幅 [-32768, 32767] 并四舍五入（固件每级都做）。
        状态从 0 开始、单遍因果，不做 filtfilt（那是离线零相位口径）。
        """
        if f0 <= 0 or f0 >= nyq:
            return np.asarray(x, dtype=float)
        w0 = 2.0 * math.pi * f0 / fs
        c, s_ = math.cos(w0), math.sin(w0)
        alpha = s_ / (2.0 * q)
        a0 = 1.0 + alpha
        b0, b1, b2 = 1.0 / a0, -2.0 * c / a0, 1.0 / a0
        a1, a2 = -2.0 * c / a0, (1.0 - alpha) / a0
        x1 = x2 = y1 = y2 = 0.0
        out = [0.0] * len(x)
        for i, v in enumerate(np.asarray(x, dtype=float).tolist()):
            yv = b0 * v + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            x2, x1 = x1, v
            y2, y1 = y1, yv          # 递推状态用未限幅的浮点 y（同固件/wrapper）
            yc = yv
            if yc > 32767.0:
                yc = 32767.0
            elif yc < -32768.0:
                yc = -32768.0
            out[i] = float(int(yc + 0.5) if yc >= 0.0 else int(yc - 0.5))
        return np.asarray(out, dtype=float)

    def notch(x, f0, q=30.0, causal=0):
        _chk(f0)
        q = max(float(q), 0.5)
        if causal:
            return _prtouch_notch(x, f0, q)
        bw = f0 / q                                  # -3 dB 带宽
        lo = max(f0 - bw / 2.0, 1e-9)
        hi = min(f0 + bw / 2.0, nyq * 0.999)
        sg = _signal()
        if sg is not None:
            try:
                b, a = sg.iirnotch(f0 / nyq, q)
                return _iir(x, b, a, lambda: _fft_filter(x, fs, lo, hi,
                                                        stop=True),
                            causal=bool(causal))
            except Exception:                        # noqa: BLE001
                pass
        return _fft_filter(x, fs, lo, hi, stop=True)

    return {k: _wrap_nan(v) for k, v in {
        "lowpass": lowpass, "highpass": highpass, "bandpass": bandpass,
        "bandstop": bandstop, "notch": notch}.items()}




def _make_cancels(fs, fit_win=None):
    """按采样率造一组**单频对消**函数，注入计算页表达式环境。

    表达式里可以直接写::

        cancel(ay, 125)            减掉 125 Hz 那根干扰（基线取前 75%）
        cancel(ay, 125, 500)       基线用前 500 个点
        cancel(ay, 125, 0.5)       基线用前 50%（0~1 之间按比例）
        denoise(ay)                依次对消 62.5 / 125 / 250 Hz
        denoise(ay, 60, 120, 240)  换一组频率
        autocancel(ay)             不用报频率：在基线区频谱里自动找最多 10 根线
        autocancel(ay, 5)          最多找 5 根
        autocancel(ay, 3, 40)      最多 3 根，且忽略 40 Hz 以下的

    和 notch 的区别：notch 在频域挖坑，坑里的撞击成分一起没了；cancel 只减
    这一根正弦，邻近频率不动。代价是它假设每段开头是「没撞击」的静置段。

    fit_win（V36）：``(start, end)`` —— **拟合段**。在这段里找线、拟合幅相，
    减的时候减整条数据（「用安静的尾巴估出干扰线，再减到全数据上」）。
    None = 老口径（每段开头 75%）。
    """
    try:
        fs = float(fs)
    except (TypeError, ValueError):
        fs = 0.0
    if not np.isfinite(fs) or fs <= 0:
        def _no_fs(*_a, **_k):
            raise ValueError("采样率未知：单频对消要按时间换算相位，"
                             "请在「轴噪声滤波」栏的 fs 里手工填一个")
        return {"cancel": _no_fs, "denoise": _no_fs, "autocancel": _no_fs}

    def _fit(x):
        """把拟合段换算成当前数组的下标（数组长度变了也不会越界）。"""
        if not fit_win:
            return None
        try:
            n = int(np.asarray(x).size)
        except Exception:           # noqa: BLE001
            return None
        s = max(0, min(int(fit_win[0]), n))
        e = max(s, min(int(fit_win[1]), n))
        if e - s < 8:
            return None
        return np.arange(s, e)

    def cancel(x, f0, guard=None):
        return cancel_line(x, f0, fs, guard, fit_idx=_fit(x))

    def denoise(x, *freqs):
        y = np.asarray(x, dtype=float)
        for f0 in (freqs or DENOISE_LINES):
            y = cancel_line(y, f0, fs, fit_idx=_fit(y))
        return y

    def autocancel(x, n_max=None, fmin=None):
        return auto_cancel(x, fs, n_max=n_max, fmin=fmin, fit_idx=_fit(x))

    return {"cancel": cancel, "denoise": denoise, "autocancel": autocancel}




def _band_edges(txt, nyq, kind, pad=3.0):
    """把频率框里的文字解析成 (lo, hi)。

    接受 "120" 或 "118,132" / "118 132" / "118-132"。
    低通/高通只要一个截止频率；带通/带阻/陷波只给一个数时按 ±pad 展开成频带
    （pad 一般取 3 个频率分辨率，随峰表一起变）。
    """
    s = str(txt or "").replace("，", ",").replace("~", "-").strip()
    if not s:
        raise ValueError("截止频率是空的")
    parts = [p for p in re.split(r"[,\s\-]+", s) if p]
    if not parts:
        raise ValueError("截止频率是空的")
    try:
        vals = [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"看不懂的频率 {s!r}，只认数字，例如 120 或 118,132")
    if len(vals) > 2:
        raise ValueError("最多只能填两个频率（频带的上下边）")
    for v in vals:
        if v <= 0:
            raise ValueError(f"频率 {_num(v)} Hz 必须大于 0")
        if v >= nyq:
            raise ValueError(f"频率 {_num(v)} Hz 超过奈奎斯特频率 {nyq:.2f} Hz")

    if kind in ("低通", "高通"):
        if len(vals) == 2:
            raise ValueError("低通/高通只需要一个截止频率")
        return (0.0, vals[0]) if kind == "低通" else (vals[0], nyq)

    if len(vals) == 2:
        lo, hi = min(vals), max(vals)
    else:
        f0 = vals[0]
        lo, hi = f0 - pad, f0 + pad
        if lo <= 0:                      # 别让负频率把频带中心拉偏
            lo, hi = 1e-9, min(2.0 * pad, nyq * 0.999)
        if hi >= nyq:
            hi = nyq * 0.999
            lo = max(hi - 2.0 * pad, 1e-9)
    if hi - lo < 1e-6:                   # 两个数填成一样了，稍微撑开一点
        hi = min(lo + 1.0, nyq * 0.999)
    return (lo, hi)




def _parse_bands(txt, nyq, kind, pad=3.0, maxn=8):
    """把频率框里的文字解析成**一组**频带 ``[(lo, hi), ...]``。

    多段频率用分号隔开，一次应用就能同时挖掉好几处：

        125                 一个数：低通/高通截止频率，或陷波中心
        118,132             一个频带（也可写 118-132）
        125;250             陷波：125 Hz 和 250 Hz 各挖一刀
        118,132;245,255     带阻：挖两段
        40;125;250          三个陷波， cascaded

    低通/高通只允许一组一个数（多个截止频率没有意义）。
    """
    s = str(txt or "").replace("，", ";").replace("；", ";").strip()
    if not s:
        raise ValueError("截止频率是空的")
    groups = [g for g in s.split(";") if g.strip()]
    if len(groups) > maxn:
        raise ValueError(f"最多 {maxn} 组频率（分号隔开），收到 {len(groups)} 组")
    if kind in ("低通", "高通") and len(groups) > 1:
        raise ValueError(f"{kind}只需要一组截止频率，不用分号")
    return [_band_edges(g, nyq, kind, pad) for g in groups]




def _filter_expr(kind, ch, lo, hi, order):
    """按滤波器类型生成计算页表达式文本，如 lowpass(ax, 120, 4)。"""
    order = int(order)
    if kind == "低通":
        return f"lowpass({ch}, {_num(hi)}, {order})"
    if kind == "高通":
        return f"highpass({ch}, {_num(lo)}, {order})"
    if kind == "带通":
        return f"bandpass({ch}, {_num(lo)}, {_num(hi)}, {order})"
    if kind == "带阻":
        return f"bandstop({ch}, {_num(lo)}, {_num(hi)}, {order})"
    f0 = (lo + hi) / 2.0
    q = f0 / max(hi - lo, 1e-9)
    return f"notch({ch}, {_num(f0)}, {_num(q)})"




def filter_chain(expr):
    """按**作用顺序**拆出表达式里全部 ``notch`` / ``cancel`` / ``baseline`` 调用。

    ``notch(cancel(notch(ay, 125, 20.8), 62.5), 250, 41.7)``
        → ``('ay', [('notch', 125.0, 20.8), ('cancel', 62.5, None),
                    ('notch', 250.0, 41.7)])``

    返回 ``(axis, ops)``。ops 每条是 ``(kind, f0, param)``：
    notch 的 param 是 Q；cancel 的 param 是基线点数（None = 用默认比例）；
    baseline 的 f0 是**窗口点数**（``("base", 32.0, None)``，减均值基线）。
    ``denoise(x, a, b)`` 展开成若干条 cancel；不带频率就用 DENOISE_LINES。

    嵌套时内层先作用，所以按括号起点**倒序**收集；轴名取最内层那个调用的
    第一个参数（真正被处理的那一列）。参数不是数字（比如 ``notch(x, f0, q)``
    里的变量）就跳过。用括号配平而不是正则：正则匹配不到外层调用（它的
    第一个参数是嵌套调用，不是标识符），只认一个陷波正是 10-31 修的 bug。
    """
    num = re.compile(r"^[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?$")
    calls = []
    for name in ("notch", "cancel", "denoise", "autocancel", "baseline"):
        key = name + "("
        i = 0
        while True:
            i = expr.find(key, i)
            if i < 0:
                break
            # `autocancel(` 里也含 `cancel(`：前面紧跟标识符字符的要跳过，
            # 否则同一处会被拆成 cancel + autocancel 两条
            if i > 0 and (expr[i - 1].isalnum() or expr[i - 1] == "_"):
                i += 1
                continue
            j = i + len(key)
            depth = 1
            while j < len(expr) and depth:
                if expr[j] == "(":
                    depth += 1
                elif expr[j] == ")":
                    depth -= 1
                j += 1
            if depth:                    # 括号没配平：这一条放弃
                break
            args, cur, d = [], "", 0
            for c in expr[i + len(key):j - 1]:
                if c == "(":
                    d += 1
                elif c == ")":
                    d -= 1
                if c == "," and d == 0:
                    args.append(cur.strip())
                    cur = ""
                else:
                    cur += c
            args.append(cur.strip())
            calls.append((i, name, args))
            i += 1
    if not calls:
        return None, []
    calls.sort(key=lambda c: c[0], reverse=True)    # 起点大的在前 = 内层先作用
    axis = calls[0][2][0] if calls[0][2] else None
    if not re.fullmatch(r"[A-Za-z_]\w*", axis or ""):
        axis = None

    ops = []
    for _i, name, args in calls:
        if name == "notch":
            if len(args) >= 3 and num.match(args[1]) and num.match(args[2]):
                f0, q = float(args[1]), float(args[2])
                if f0 > 0 and q > 0:
                    ops.append(("notch", f0, q))
        elif name == "cancel":
            if len(args) >= 2 and num.match(args[1]):
                f0 = float(args[1])
                guard = None
                if len(args) >= 3 and num.match(args[2]):
                    guard = float(args[2])
                if f0 > 0:
                    ops.append(("cancel", f0, guard))
        elif name == "autocancel":
            # 频率留空 = 每段自己找。op 里存的是「最多几根」和「忽略多少 Hz 以下」
            nmax, fmin = AUTO_MAX, AUTO_FMIN
            if len(args) >= 2 and num.match(args[1]):
                nmax = max(1, int(round(float(args[1]))))
            if len(args) >= 3 and num.match(args[2]):
                fmin = float(args[2])
            ops.append(("auto", float(nmax), float(fmin)))
        elif name == "baseline":
            # 均值基线：第一个数字是均值点数（默认 32），可选第二个是滑窗总长
            # span（固件 64/32 口径写 baseline(x, 32, 64)）
            w = 32
            sp = None
            if len(args) >= 2 and num.match(args[1]):
                w = max(2, int(round(float(args[1]))))
            if len(args) >= 3 and num.match(args[2]):
                sp = max(2, int(round(float(args[2]))))
            ops.append(("base", float(w), float(sp) if sp else None))
        else:                            # denoise：展开成几级 cancel
            freqs = [float(a) for a in args[1:] if num.match(a)]
            for f0 in (freqs or list(DENOISE_LINES)):
                if f0 > 0:
                    ops.append(("cancel", f0, None))
    return axis, ops



def notch_chain(expr):
    """兼容旧接口：只要陷波那几级 ``[(f0, Q), ...]``（内层在前）。"""
    axis, ops = filter_chain(expr)
    return axis, [(f, q) for k, f, q in ops if k == "notch"]
