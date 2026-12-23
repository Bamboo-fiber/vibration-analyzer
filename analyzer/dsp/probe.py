# -*- coding: utf-8 -*-
"""探针尾部特征：通道尾部抽取、az 尾段扫描、峰值/上升宽度。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import numpy as np

from analyzer.data.parse import _PROBE_CHAN_ALIASES
from analyzer.dsp.basic import base_sub

__all__ = ["_probe_chan_tail", "scan_az_tails", "tail_features", "rise_width"]


def _probe_chan_tail(raw, ch, need):
    """从一块原始字节里只取某通道的**最后 need 个**采样值。

    整块解析（_parse_probe_text）要把六路几千个数都过一遍，1.3 万块要几十秒；
    这里只找 `az: [...]` 那一行、从尾部截一段再拆，够用且快两个数量级。
    返回 None 表示这块没有该通道。
    """
    for alias in _PROBE_CHAN_ALIASES.get(ch, (ch,)):
        key = b"\n" + alias.encode() + b": ["
        i = raw.find(key)
        if i < 0:
            continue
        i += len(key)
        j = raw.find(b"]", i)
        if j < 0:
            continue
        seg = raw[i:j]
        # 每个数最多占 9 个字符（负号 + 数字 + 逗号 + 空格），从尾部多切一截，
        # 切点可能落在数字中间，所以取 cut 之后的完整字段
        cut = seg.rfind(b",", 0, max(0, len(seg) - need * 9))
        if cut > 0:
            seg = seg[cut + 1:]
        try:
            return np.array(seg.replace(b",", b" ").split(), dtype=float)
        except ValueError:
            return None
    return None




def scan_az_tails(log, ch="az", base=32, tail=64):
    """扫一遍日志的所有块，返回 (Y[n_block, tail], 有效掩码)。

    每行是 square(baseline(az, base)) 的最后 tail 个点。
    尾窗均值需要往前多看 base-1 个点，所以实际取的是最后 tail+base-1 个原始值
    ——这与「先对整段做 baseline 再截尾」逐位相同（已验证最大差 0）。
    """
    base = max(2, int(base))
    tail = max(4, int(tail))
    need = tail + base - 1
    n = int(getattr(log, "n_blocks", 0) or 0)
    Y = np.full((n, tail), np.nan)
    ok = np.zeros(n, dtype=bool)
    if not n:
        return Y, ok
    if getattr(log, "fmt", "") in ("imu_csv", "yraw_csv"):
        from analyzer.config import IMU_CHANNELS, IMU_COL0
        if ch not in IMU_CHANNELS:
            return Y, ok
        ci = IMU_COL0 + IMU_CHANNELS.index(ch)
        for i in range(n):
            try:
                _strain, imu = log.load_block(i)
            except Exception:                       # noqa: BLE001
                continue
            if len(imu) < need:
                continue
            v = np.asarray(imu[:, ci], dtype=float)
            if not np.isfinite(v).all():
                continue
            y = np.square(base_sub(v, base))[-tail:]
            if y.size != tail or not np.isfinite(y).all():
                continue
            Y[i] = y
            ok[i] = True
        return Y, ok
    with open(log.path, "rb") as f:
        for i, b in enumerate(log.blocks):
            off = int(b["offset"])
            end = int(b["end"]) if b.get("end") else off + (1 << 20)
            f.seek(off)
            raw = f.read(end - off)
            v = _probe_chan_tail(raw, ch, need)
            if v is None or v.size < need:
                continue
            y = np.square(base_sub(v, base))[-tail:]
            if y.size != tail or not np.isfinite(y).all():
                continue
            Y[i] = y
            ok[i] = True
    return Y, ok




def tail_features(Y, k=4):
    """一次算完几条判据需要的量。

    返回 (斜率, 峰值, 前段/峰值, 末位/峰值, 角度, 激增倍数, 肩高, 上升沿宽度)：
      斜率       最后 k 点的最小二乘斜率（每点增量）
      前段/峰值  前 L-k 点的最大值 ÷ 峰值 —— **主判据**：越小说明撞之前越平
      末位/峰值  最后一点 ÷ 峰值 —— 峰值不在末位说明撞击已经过去了
      角度       atan(斜率 ÷ 峰值) 的度数 —— 归一化到本块峰值的上升角（默认不参与）
      激增倍数   末点 ÷ 前 L-k 点的最大值
      肩高       倒数第 6~3 点里的最大值 ÷ 峰值
      上升沿宽度 从末点往回连续高于起跳线的采样点数 —— **主判据**（见 rise_width）

    为什么加「前段/峰值」（V56）：用户给的那批「不要」里，有一类前段有几十毫伏
    的鼓包（块 61 前段最大 3717、占峰值 31.5%；块 4546 占 15.7%），但它们最后
    一点确实是直接冲顶的，只看激增倍数会放过。这条直接量「撞之前那段有多脏」。

    为什么还要「肩高」：光看激增倍数会把「台阶式」的块放过去 —— 前面几十点确实
    很平（激增能到 9 倍），但最后是「先抬到半山腰停一两个点、再冲顶」的两三级
    台阶（实测块 566/586/601：肩高 0.63 / 0.64 / 0.52）。真正的干净撞击在最后一
    跳之前一直贴着 0（好块肩高 0.03~0.04），所以「最后一跳的起点有多高」直接量
    到了这个差别：两台机 95% 的块肩高都在 0.17 以下，0.3 之后就是台阶式那一群。

    为什么「激增倍数」最好用：正常撞击的形状是「前面几十个点几乎贴着 0，最后一个点
    猛地冲上去」，所以「末点比前面的最大值高多少倍」直接量到的就是这个形状，而且
    分子分母都是本块自己的值，跟通道量纲、整机增益、峰值大小全都无关：
      二号机 P5 4.5× / 中位 38×，测试机 P5 3.1× / 中位 12×，取 ≥3× 时两机通过率
      96.3% 与 95.2% —— 是几条候选判据里跨机一致性最好的。
    而斜率绝对值两台机差 4 倍，角度又会随「斜率点数」漂（同一个好块 k=2 是 44°、
    k=5 只剩 11.5°），所以角度只当辅助。
    """
    n, L = Y.shape
    k = max(2, min(int(k), L))
    t = np.arange(k, dtype=float)
    t -= t.mean()
    slope = (Y[:, -k:] * t).sum(axis=1) / float((t * t).sum())
    peak = Y.max(axis=1)
    end = Y[:, -1]
    pre = Y[:, :max(1, L - k)].max(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        prer = np.where(peak > 0, pre / peak, 1.0)
        endr = np.where(peak > 0, end / peak, 0.0)
        # 峰值为 0（全零块）时分母兜底为 1，角度自然算成 0
        ang = np.degrees(np.arctan(slope / np.where(peak > 0, peak, 1.0)))
        # 前段几乎全零时倍数是无穷大，用峰值的千分之一兜底，封顶 1000 倍
        floor = np.maximum(peak * 1e-3, 1e-9)
        boost = end / np.maximum(pre, floor)
        # 肩高：最后一跳的起跳高度。窗口取 -6~-3，避开末点本身和「末两点等高」
        # 的饱和顶（那种块 -2 点就等于峰值，但不该算台阶）
        seg = Y[:, max(0, L - 6):max(1, L - 2)]
        sh = np.where(peak > 0, seg.max(axis=1) / np.where(peak > 0, peak, 1.0), 1.0)
    width = rise_width(Y, peak)
    return slope, peak, prer, endr, ang, boost, sh, width




def rise_width(Y, peak=None, frac=0.05, mad_k=3.0):
    """上升沿宽度：从末点往回数，连续高于「起跳线」的采样点数。

    起跳线 = max(峰值×5%, 前段 MAD×3, 1)。取这个上限是为了弱峰块：峰值只有
    几百时「5% 峰值」可能落到噪声里，一往回走就断，宽度会乱跳。

    为什么要这条（V56）：用户指出的「不要」里有一类是**末段斜着爬上去**的
    —— 块 70 是 `967→1868→2678→8783→34075` 跨 4 个采样点，块 77 跨 5 个。
    它们的激增倍数并不低（12.6× / 5.4×）、前段也很干净，只有「抬了几个点」
    这个量能抓住。真要的块 4532 是 `1→6104→50667`，只跨 2 点。
    """
    n, L = Y.shape
    if peak is None:
        peak = Y.max(axis=1)
    seg = Y[:, :max(1, L - 4)]
    med = np.median(seg, axis=1, keepdims=True)
    mad = np.median(np.abs(seg - med), axis=1)
    thr = np.maximum(peak * frac, np.maximum(mad * mad_k, 1.0))
    # 倒着看：每行开头连续 >= 起跳线的个数就是宽度
    above = Y[:, ::-1] >= thr[:, None]
    w = np.argmin(above, axis=1)          # 第一个 False 的下标
    w = np.where(above.all(axis=1), L, w)
    return np.maximum(w, 1).astype(int)
