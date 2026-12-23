# -*- coding: utf-8 -*-
"""日志数据模型：GridLog / ProbeLog / PointLog / TimeLog / ProbeTimingLog。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import csv
import re
import threading
import numpy as np

from analyzer.data.parse import _CHAN_SCAN_LIMIT, _PRESBUF_SEP_RE, _POINT_LINE_RE, _POINT_MARK, _PROBE_CHAN_ALIASES, _PROBE_CHAN_SCAN, _PROBE_DT_END_Z_RE, _PROBE_DT_Z_IMU_RE, _PROBE_END_TICK_RE, _PROBE_IAZ_RE, _PROBE_IMU_RANGE_RE, _PROBE_IMU_START_RE, _PROBE_NLOG_RE, _PROBE_REF_TICK_RE, _PROBE_REF_TIME_RE, _PROBE_STRAIN_SCAN, _PROBE_TICK_HZ, _PROBE_T_IMU_RE, _PROBE_T_TRIG_RE, _PROBE_T_Z_RE, _PROBE_ZCT_RE, _PROBE_Z_START_RE, _REC_MARK, _TICK_WRAP, _TIME_KV_RE, _imu_forward, _parse_block_text, _parse_point_block, _parse_probe_text
from analyzer.dsp.basic import _cluster_coords
from analyzer.dsp.mesh import _MESH_BLOCK_MAX, _MESH_MARK, _parse_mesh_block
from analyzer.dsp.spectrum import _estimate_fs
from analyzer.config import IMU_CHANNELS, IMU_COL0, IMU_SENSOR_NAMES, _HEADER_RE, _KV_PAIR_RE, _PROBE_MARK, _PROBE_RE, _PROBE_RUN_RE, _PT_MARK, _PT_RE

__all__ = ["GridLog", "ProbeLog", "PresbufLog", "PointLog", "TimeLog", "ProbeTimingLog", "ImuCsvLog", "YRawCsvLog"]


_PROBE_NOTCH_RE = re.compile(rb"(?m)^notch_freq_hz:[ \t]*([^\r\n]*)")
_PROBE_NOISE_RE = re.compile(rb"(?m)^notch_noise:[ \t]*([^\r\n]*)")
_PROBE_NOTCH_K_RE = re.compile(rb"(?m)^notch_k:[ \t]*([^\r\n]*)")
_PROBE_NOTCH_TH_RE = re.compile(rb"(?m)^notch_threshold:[ \t]*([^\r\n]*)")


def _parse_notch_noise(raw):
    """把 ``notch_noise: 47627`` 解析成 float；没有/非法返回 None。

    固件在每个块里记录的噪声底（统计页直接拿它当「噪声」，不再用公式
    结果前 95% 的最大值代替）。
    """
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("ascii", "ignore")
    if isinstance(raw, str):
        raw = raw.split(",")[0].strip()
    elif raw is not None:
        raw = str(raw).strip()
    else:
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if (np.isfinite(v) and v > 0) else None


_parse_notch_k = _parse_notch_noise
_parse_notch_threshold = _parse_notch_noise


def _parse_notch_freqs(raw):
    """把 ``notch_freq_hz: 84.635, 175.781, 61.849`` 解析成 (f1, f2, f3)。

    固件在每个块里记录的「自动扫出来的 3 个陷波频点」。没有/解析不了返回 ()。
    """
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("ascii", "ignore")
    if isinstance(raw, str):
        parts = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        parts = raw
    else:
        return ()
    out = []
    for v in parts:
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if np.isfinite(f) and f > 0:
            out.append(f)
    return tuple(out)


class GridLog:
    """网格日志：索引 + 按需加载。"""

    fmt = "grid"
    strain_name = "应变片"        # 「数值」通道的显示名（PointLog 里是 IMU az）

    def __init__(self, path):
        self.path = path
        self.header = {}          # PRTOUCH_GRID_LOG 头里的键值对
        self.blocks = []          # 每个 #PT 块的元数据（含字节偏移）
        self._by_ps = {}          # (point, sample) -> 块下标
        self._points = []         # [(point, x, y, sample_count), ...]
        self._cache_idx = None
        self._cache_data = None
        # 块缓存是「界面线程 + 统计后台线程」共用的，读写都要加锁（见 load_block）
        self._cache_lock = threading.Lock()
        # 本格式固定六轴齐全
        self.imu_channels = list(IMU_CHANNELS)
        self.has_strain = True
        # 网格日志是单点重复测试，没有 run（第几次调平）概念
        self.runs = []
        self._run_first = {}
        # 也没有网床结果段（那是 probe 日志调平结束才追加的）
        self.mesh_blocks = []
        self._build_index()

    def first_block_of_run(self, run):
        return self._run_first.get(run)

    # ---------------- 索引 ----------------

    def _build_index(self):
        with open(self.path, "rb") as f:
            data = f.read()

        hm = _HEADER_RE.search(data[:4096])
        if hm:
            for tok in hm.group(1).decode("utf-8", "ignore").split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    self.header[k] = v

        # 先用 bytes.find 定位块头标记，再在命中处就地正则解析。
        # 直接 finditer 全扫 100MB 要 1s 以上，这样能压到几十毫秒。
        pos = 0
        while True:
            i = data.find(_PT_MARK, pos)
            if i < 0:
                break
            m = _PT_RE.match(data, i)   # 带 ^MULTILINE，非行首会自动不匹配
            if m is None:
                pos = i + len(_PT_MARK)
                continue
            self.blocks.append({
                "point": int(m.group(1)),
                "point_total": int(m.group(2)),
                "sample": int(m.group(3)),
                "x": float(m.group(4)),
                "y": float(m.group(5)),
                "z": float(m.group(6)),
                "trigger_tick": int(m.group(7)),
                "offset": m.start(),
            })
            pos = m.end()
        # 老网格日志理论上都带应变片，但实际也有只采 IMU、没有 STRAIN 段的文件：
        # 只有文件中真的出现 STRAIN, 段才当作有应变片通道，否则界面不显示它。
        self.has_strain = re.search(rb"(?m)^STRAIN,", data) is not None
        del data

        self.dropped = 0

        # (point, sample) -> 下标；同时汇总测点坐标
        pt_xy = {}
        pt_cnt = {}
        for i, b in enumerate(self.blocks):
            self._by_ps[(b["point"], b["sample"])] = i
            pt_xy.setdefault(b["point"], (b["x"], b["y"]))
            pt_cnt[b["point"]] = pt_cnt.get(b["point"], 0) + 1
        self._points = [
            {"point": p, "x": xy[0], "y": xy[1], "count": pt_cnt[p]}
            for p, xy in sorted(pt_xy.items())
        ]

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self.blocks)

    @property
    def points(self):
        return self._points

    def point_total(self):
        # 用过滤之后实际剩下的测点数，不用文件头里写的值
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        return self.blocks[idx]

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        """返回 (strain, imu)。strain: (N,3) [tick,t_s,raw]；imu: (N,8)。

        缓存是**两个线程共用**的（界面画波形 + 统计页后台算指标），所以
        查缓存 / 写缓存都要加锁：不然后台线程刚判完 `_cache_idx == idx`，
        界面那边就把缓存换成别的块，后台会拿到**别的块的数据**——每块点数
        都一样，长度不报错，指标却全错（10-31 实测：同一公式两次算出的
        SNR 中位 131.5 / 146.1）。解析本身在锁外做，不影响并发速度。
        """
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self.blocks[idx]
        end = self.blocks[idx + 1]["offset"] if idx + 1 < len(self.blocks) else None
        with open(self.path, "rb") as f:
            f.seek(blk["offset"])
            size = (end - blk["offset"]) if end else 65536
            chunk = f.read(max(size, 1024))
        strain, imu = _parse_block_text(chunk.decode("utf-8", "ignore"))
        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        """把某个测点下所有采样的块按顺序拼起来，返回 (strain, imu, samples)。"""
        idxs = [i for i, b in enumerate(self.blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)), np.empty((0,), dtype=int))
        start = self.blocks[idxs[0]]["offset"]
        last = idxs[-1]
        end = (self.blocks[last + 1]["offset"]
               if last + 1 < len(self.blocks) else None)
        with open(self.path, "rb") as f:
            f.seek(start)
            chunk = f.read((end - start) if end else (1 << 30))

        text = chunk.decode("utf-8", "ignore")
        strain_parts, imu_parts, sample_parts = [], [], []
        for line in text.splitlines():
            if line.startswith("#PT"):
                m = _PT_RE.match(line.encode("utf-8", "ignore"))
                sample_parts.append(int(m.group(3)) if m else 0)

        # 按 #PT 切块后逐块解析（保证块间不串行）
        chunks = re.split(r"(?m)^(?=#PT\s)", text)
        for c in chunks:
            if not c.startswith("#PT"):
                continue
            s, im = _parse_block_text(c)
            if s is not None and len(s):
                strain_parts.append(s)
            if im is not None and len(im):
                imu_parts.append(im)
        strain = (np.vstack(strain_parts) if strain_parts
                  else np.empty((0, 3)))
        imu = (np.vstack(imu_parts) if imu_parts else np.empty((0, 8)))
        return strain, imu, np.asarray(sample_parts, dtype=int)

    def close(self):
        self._cache_idx = None
        self._cache_data = None




class ProbeLog:
    """新固件 probe 日志：索引 + 按需加载。

    对外接口与 `GridLog` 完全一致（points / sample_total / find_block /
    block_meta / load_block / load_point_all），查看器不需要区分格式。
    """

    fmt = "probe"
    strain_name = "应变片"

    def __init__(self, path):
        self.path = path
        self.header = {}
        self.blocks = []
        self._by_ps = {}
        self._points = []
        self._cache_idx = None
        self._cache_data = None
        self._cache_lock = threading.Lock()
        # probe 块里可能只有部分通道（比如只采到 az），打开时扫一遍确定
        self.imu_channels = []
        self.has_strain = False
        self._build_index()

    # ---------------- 索引 ----------------

    def _build_index(self):
        with open(self.path, "rb") as f:
            data = f.read()

        # 用 bytes.find 定位块头，再就地正则解析（比 finditer 全扫快很多）
        starts = []
        pos = 0
        while True:
            i = data.find(_PROBE_MARK, pos)
            if i < 0:
                break
            # 回到行首，保证 _PROBE_RE 的 ^MULTILINE 能命中
            ls = data.rfind(b"\n", 0, i) + 1
            m = _PROBE_RE.match(data, ls)
            if m is None:
                pos = i + len(_PROBE_MARK)
                continue
            rm = _PROBE_RUN_RE.search(m.group(0))
            run = int(rm.group(1)) if rm else 0
            run_total = int(rm.group(2)) if rm else 0
            starts.append((m.start(), m.group(1), m.group(2), run, run_total))
            pos = m.end()

        for i, (s, gx, gy, run, run_total) in enumerate(starts):
            end = starts[i + 1][0] if i + 1 < len(starts) else len(data)
            # 固件扫出的 3 个陷波频点（notch_freq_hz）直接留在块元数据里，
            # 计算页「自动频点陷波」优先用它，不再自己重扫频谱。
            nm = _PROBE_NOTCH_RE.search(data, s, end)
            notch = _parse_notch_freqs(nm.group(1)) if nm else ()
            nn = _PROBE_NOISE_RE.search(data, s, end)
            noise_rec = _parse_notch_noise(nn.group(1)) if nn else None
            nk = _PROBE_NOTCH_K_RE.search(data, s, end)
            k_rec = _parse_notch_k(nk.group(1)) if nk else None
            nt = _PROBE_NOTCH_TH_RE.search(data, s, end)
            th_rec = _parse_notch_threshold(nt.group(1)) if nt else None
            self.blocks.append({
                "point": 0,
                "point_total": 0,
                "sample": 0,
                "x": float(gx),
                "y": float(gy),
                "z": 0.0,
                "trigger_tick": 0,
                "run": run,
                "run_total": run_total,
                "offset": s,
                "end": end,
                "notch_freq_hz": notch,
                "notch_noise": noise_rec,
                "notch_k": k_rec,
                "notch_threshold": th_rec,
            })

        # 这份文件里究竟有哪些通道有数据（有的固件只采 az）。
        # 只扫前 32MB：同一份文件的通道集合基本一致，避免超大文件多花时间。
        head = data[:_CHAN_SCAN_LIMIT]
        have = {m.group(1).decode() for m in _PROBE_CHAN_SCAN.finditer(head)}
        self.imu_channels = [
            ch for ch, aliases in _PROBE_CHAN_ALIASES.items()
            if any(a in have for a in aliases)
        ]
        self.has_strain = bool(_PROBE_STRAIN_SCAN.search(head))

        # ---- 网床块：每次调平结束追加的一段 X,Y,SOURCE,MESH_Z,FIT_Z,ERROR ----
        # 段很小（25 行 ≈ 1.2KB），顺手在这里解析掉，不进按需加载那一套。
        self.mesh_blocks = []
        pos = 0
        while True:
            i = data.find(_MESH_MARK, pos)
            if i < 0:
                break
            ls = data.rfind(b"\n", 0, i) + 1
            # 段头还有 time= / z_offset= 两行（在 mesh_fit_points 上面），
            # 一起切进来，否则 state 栏没有时间可显示
            st = data.rfind(b"\ntime=", 0, i)
            if st >= 0 and i - st < 512:
                ls = st + 1
            # 段尾：下一个 "#####" 分隔行或下一个 probe 块头，都没有就按上限截
            ends = [x for x in (data.find(b"\n#####", i),
                               data.find(_PROBE_MARK, i)) if x > 0]
            end = min(ends) if ends else len(data)
            end = min(max(end, i), i + _MESH_BLOCK_MAX)
            blk = _parse_mesh_block(data[ls:end].decode("utf-8", "ignore"))
            if blk["rows"]:
                self.mesh_blocks.append(blk)
            pos = max(end, i + len(_MESH_MARK))
        del data

        self.dropped = 0

        # 同一坐标 (X,Y) 的多次 run 归为同一个测点
        point_of_xy = {}
        for b in self.blocks:
            key = (round(b["x"], 3), round(b["y"], 3))
            if key not in point_of_xy:
                point_of_xy[key] = len(point_of_xy) + 1
            b["point"] = point_of_xy[key]

        seen = {}
        for b in self.blocks:
            seen[b["point"]] = seen.get(b["point"], 0) + 1
            b["sample"] = seen[b["point"]]
            b["point_total"] = len(point_of_xy)

        # ---- 按测点重排：同一个点的各次采集连续排在一起 ----
        # 文件是「按调平次数」写的：第 1 次调平走遍 25 个点，再写第 2 次……
        # 照文件顺序翻页的话，想看 (5,5) 的第 2 次，得先翻过第一轮的全部点。
        # 按 (测点, 第几次) 排序后，滚轮就变成「一个点一个点地走」：
        # 5,5 的第 1、2、3… 次连着看，看完再进下一个点。
        # 每块的 offset / end 都在建索引时存好了，重排不影响按需读文件。
        self.blocks.sort(key=lambda b: (b["point"], b["sample"]))
        for i, b in enumerate(self.blocks):
            self._by_ps[(b["point"], b["sample"])] = i

        self.runs = sorted({b["run"] for b in self.blocks if b.get("run")})
        self._run_first = {}
        for i, b in enumerate(self.blocks):
            self._run_first.setdefault(b["run"], i)

        pt_xy = {}
        for b in self.blocks:
            pt_xy.setdefault(b["point"], (b["x"], b["y"]))
        self._points = [
            {"point": p, "x": xy[0], "y": xy[1],
             "count": seen.get(p, 0)}
            for p, xy in sorted(pt_xy.items())
        ]

    def first_block_of_run(self, run):
        """该次调平的第一块下标（找不到返回 None）。"""
        return self._run_first.get(run)

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self.blocks)

    @property
    def points(self):
        return self._points

    def point_total(self):
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        return self.blocks[idx]

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        """返回 (strain, imu)，形状与 GridLog 一致（缓存加锁，见 GridLog）。"""
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self.blocks[idx]
        with open(self.path, "rb") as f:
            f.seek(blk["offset"])
            raw = f.read(blk["end"] - blk["offset"])
        strain, imu, _kv = _parse_probe_text(raw.decode("utf-8", "ignore"))
        imu = _imu_forward(imu)
        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        """把某个测点下所有采集块拼起来，返回 (strain, imu, samples)。

        **逐块按各自的 offset/end 读**：文件是按「调平次数」写的，
        同一个测点的块在文件里并不连续（中间夹着别的点），
        从第一块一路读到最后一个字节会把别人的数据也算进来。
        """
        idxs = [i for i, b in enumerate(self.blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)),
                    np.empty((0,), dtype=int))

        strain_parts, imu_parts, samples = [], [], []
        with open(self.path, "rb") as f:
            for i in idxs:
                blk = self.blocks[i]
                off = int(blk["offset"])
                end = int(blk["end"]) if blk.get("end") else None
                f.seek(off)
                raw = f.read((end - off) if end else (1 << 20))
                s, im, _kv = _parse_probe_text(
                    raw.decode("utf-8", "ignore"))
                if s.size:
                    strain_parts.append(s)
                if im.size:
                    imu_parts.append(_imu_forward(im))
                samples.append(int(blk.get("sample") or (len(samples) + 1)))

        strain = (np.vstack(strain_parts) if strain_parts
                  else np.empty((0, 3)))
        imu = (np.vstack(imu_parts) if imu_parts else np.empty((0, 8)))
        return strain, imu, np.asarray(samples, dtype=int)

    def close(self):
        self._cache_idx = None
        self._cache_data = None




class PresbufLog(ProbeLog):
    """无坐标的 presbuf 连续采集日志（MC3419：#### 分隔块，每块一段连续采集）。

    块间只有一行 #### 分隔，没有 `=== probe at X=..` 块头、也没有 X/Y，
    所以不按坐标分测点：整份文件的所有块都归到测点 1，按文件顺序编成
    第 1..N 次采样——界面上「测点 × 采样」就是 1 × N，全部块都能按序翻到。
    块内数据格式和 probe 一样（imu_time / accel_x..z / 可能带的 cs1237），
    解析和按需读取直接沿用 ProbeLog。
    """

    fmt = "presbuf"

    def _build_index(self):
        with open(self.path, "rb") as f:
            data = f.read()

        # 用 #### 分隔线切块。文件首尾各有一行 ####，相邻块之间是连续两行，
        # 按分隔线切会切出空段，只保留带数据键的段。
        spans = []
        pos = 0
        for m in _PRESBUF_SEP_RE.finditer(data):
            seg = data[pos:m.start()]
            start = pos
            pos = m.end()
            if b"imu_time:" in seg or b"accel_" in seg or b"cs1237:" in seg:
                spans.append((start, m.start()))
        tail = data[pos:]
        if b"imu_time:" in tail or b"accel_" in tail or b"cs1237:" in tail:
            spans.append((pos, len(data)))

        n = len(spans)
        self.blocks = []
        for i, (s, e) in enumerate(spans):
            nm = _PROBE_NOTCH_RE.search(data, s, e)
            notch = _parse_notch_freqs(nm.group(1)) if nm else ()
            nn = _PROBE_NOISE_RE.search(data, s, e)
            noise_rec = _parse_notch_noise(nn.group(1)) if nn else None
            nk = _PROBE_NOTCH_K_RE.search(data, s, e)
            k_rec = _parse_notch_k(nk.group(1)) if nk else None
            nt = _PROBE_NOTCH_TH_RE.search(data, s, e)
            th_rec = _parse_notch_threshold(nt.group(1)) if nt else None
            self.blocks.append({
                "point": 1,
                "point_total": 1,
                "sample": i + 1,
                "x": None,
                "y": None,
                "z": None,
                "trigger_tick": None,
                "run": 0,
                "run_total": 0,
                "offset": s,
                "end": e,
                "notch_freq_hz": notch,
                "notch_noise": noise_rec,
                "notch_k": k_rec,
                "notch_threshold": th_rec,
            })
            self._by_ps[(1, i + 1)] = i
        self._points = ([{"point": 1, "x": None, "y": None, "count": n}]
                        if n else [])

        # 通道集合看第一块就够：同一份文件的每块字段一致
        head = data[spans[0][0]:spans[0][1]] if spans else data[:_CHAN_SCAN_LIMIT]
        have = {m.group(1).decode() for m in _PROBE_CHAN_SCAN.finditer(head)}
        self.imu_channels = [
            ch for ch, aliases in _PROBE_CHAN_ALIASES.items()
            if any(a in have for a in aliases)
        ]
        # 应变片看整份文件前 4MB（有的块有、有的块没有；别只盯第一块）
        self.has_strain = bool(
            _PROBE_STRAIN_SCAN.search(data[:_CHAN_SCAN_LIMIT]))
        self.mesh_blocks = []
        self.dropped = 0
        self.runs = []
        self._run_first = {0: 0} if n else {}
        del data


class PointLog:
    """老格式日志（POINT 分组 + PRES_DATA_CH0_SRC）：索引 + 按需加载。

    对外接口与 `GridLog` / `ProbeLog` 完全一致。这种格式每条记录只有
    64 点数据、**没有 IMU 六轴**——这一通道其实是 IMU 的 az（界面上
    显示为「IMU az」而不是应变片），所以 `load_block` 返回的 imu 恒为
    空数组 (0, 8)，查看器只显示单通道相关的视图。
    """

    fmt = "point"
    strain_name = "IMU az"

    def __init__(self, path):
        self.path = path
        self.header = {}
        self.blocks = []
        self._by_ps = {}
        self._points = []
        self._cache_idx = None
        self._cache_data = None
        self._cache_lock = threading.Lock()
        # 本格式没有 IMU 六轴，只有一路单通道数据（其实是 IMU az）
        self.imu_channels = []
        self.has_strain = True
        # 采集记录是单点重复测试，没有 run（第几次调平）概念
        self.runs = []
        self._run_first = {}
        self.mesh_blocks = []
        self._build_index()

    def first_block_of_run(self, run):
        return self._run_first.get(run)

    # ---------------- 索引 ----------------

    def _build_index(self):
        with open(self.path, "rb") as f:
            data = f.read()

        # 记录头/分组头的位置全部用 bytes.find 扫（find 走 memchr，比
        # "^...$" 多行正则快一个数量级：50MB / 23000 条 从 0.7s 降到 0.06s）
        rec_pos = []
        i = data.find(_REC_MARK)
        while i >= 0:
            if i == 0 or data[i - 1:i] == b"\n":
                eol = data.find(b"\n", i)
                if eol < 0:
                    eol = len(data)
                rec_pos.append((i, eol))
                i = data.find(_REC_MARK, eol)
            else:
                i = data.find(_REC_MARK, i + len(_REC_MARK))

        heads = []          # [(行首偏移, point, x, y), ...]
        i = data.find(_POINT_MARK)
        while i >= 0:
            ls = data.rfind(b"\n", 0, i) + 1
            m = _POINT_LINE_RE.match(data, ls)
            if m:
                heads.append((ls, int(m.group(1)),
                              float(m.group(2)), float(m.group(3))))
            i = data.find(_POINT_MARK, i + len(_POINT_MARK))

        cur_point, cur_x, cur_y = 1, None, None
        hi = 0
        cnt = {}
        for start, eol in rec_pos:
            while hi < len(heads) and heads[hi][0] < start:
                cur_point, cur_x, cur_y = heads[hi][1], heads[hi][2], heads[hi][3]
                hi += 1
            cnt[cur_point] = cnt.get(cur_point, 0) + 1
            seg = data[start:eol]
            inner = seg[len(_REC_MARK):].rstrip()
            if inner.endswith(_REC_MARK):
                inner = inner[:-len(_REC_MARK)]
            self.blocks.append({
                "point": cur_point,
                "point_total": 0,
                "sample": cnt[cur_point],
                "x": cur_x,
                "y": cur_y,
                "z": None,
                "trigger_tick": None,
                "offset": start,
                "end": None,
                "head": inner.decode("utf-8", "ignore").strip(),
            })
        del data

        self.dropped = 0

        # 每块的结束偏移 = 下一块的起点（最后一块读到文件尾）。
        # 必须在按测点重排之前算：end 跟的是文件里的物理顺序。
        for i, b in enumerate(self.blocks):
            b["end"] = (self.blocks[i + 1]["offset"]
                        if i + 1 < len(self.blocks) else None)

        # ---- 坐标以**记录头自己的 X=/Y=** 为准，分组头只作兜底 ----
        # 以前只认 `=== POINT #N X=.. Y=.. ===` 分组头，于是文件末尾追加的
        # 重测记录（块头写成 `--- 2026-11-30_13-46-19 X=145.000 Y=40.000 ---`，
        # 没有自己的分组头）全部被算成最后一个点的坐标——Y=40 那一整排就
        # 这样并进了 (145,145)，偏移页只看到 16 个点。
        own = []
        for b in self.blocks:
            kv = dict(_KV_PAIR_RE.findall(b.get("head", "")))
            try:
                ox = float(kv["X"]) if "X" in kv else None
                oy = float(kv["Y"]) if "Y" in kv else None
            except (TypeError, ValueError):
                ox = oy = None
            own.append((ox if ox is not None else b.get("x"),
                        oy if oy is not None else b.get("y")))

        kx = _cluster_coords([p[0] for p in own if p[0] is not None])
        ky = _cluster_coords([p[1] for p in own if p[1] is not None])
        for b, (ox, oy) in zip(self.blocks, own):
            b["x_raw"], b["y_raw"] = ox, oy
            if ox is None or oy is None:
                continue
            b["x"] = kx.get(round(float(ox), 3), float(ox))
            b["y"] = ky.get(round(float(oy), 3), float(oy))

        # ---- 测点号：同坐标 = 同一点，按首次出现顺序编号 ----
        pt_of = {}
        cnt2 = {}
        for b in self.blocks:
            x, y = b.get("x"), b.get("y")
            if x is None or y is None:
                # 没有坐标的老日志：沿用分组头给的点号，别把不同点并成一块
                g = b.get("point") or 1
            else:
                key = (round(float(x), 3), round(float(y), 3))
                if key not in pt_of:
                    pt_of[key] = len(pt_of) + 1
                g = pt_of[key]
            b["point"] = g
            cnt2[g] = cnt2.get(g, 0) + 1
            b["sample"] = cnt2[g]

        # ---- 按测点重排：同一点的各次探测连续排在一起 ----
        # 文件是「先把 P1..P16 各跑 500 次，再在末尾追加各点重测记录」，
        # 重排后逐点看、逐点统计才是连续的，`load_point_all` 也才能按块读。
        self.blocks.sort(key=lambda b: (b["point"], b["sample"]))
        for i, b in enumerate(self.blocks):
            self._by_ps[(b["point"], b["sample"])] = i

        pt_xy = {}
        for b in self.blocks:
            pt_xy.setdefault(b["point"], (b["x"], b["y"]))
        total = len(pt_xy)
        for b in self.blocks:
            b["point_total"] = total
        self._points = [
            {"point": p, "x": xy[0] or 0.0, "y": xy[1] or 0.0,
             "count": cnt2.get(p, 0)}
            for p, xy in sorted(pt_xy.items())
        ]

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self.blocks)

    @property
    def points(self):
        return self._points

    def point_total(self):
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        b = self.blocks[idx]
        if "kv" not in b:
            # 记录头里的 trigger_z / bst_pose 等，第一次用到时再解析
            b["kv"] = dict(_KV_PAIR_RE.findall(b.get("head", "")))
            z = b["kv"].get("trigger_z")
            try:
                b["z"] = float(z) if z is not None else None
            except (TypeError, ValueError):
                b["z"] = None
        return b

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        """返回 (strain, imu)；本格式没有 IMU 六轴，imu 恒为空 (0, 8)。
        strain 列里装的其实是 IMU az（见类 docstring）。缓存加锁，见 GridLog。"""
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self.blocks[idx]
        end = blk["end"] if blk["end"] is not None else blk["offset"] + 65536
        with open(self.path, "rb") as f:
            f.seek(blk["offset"])
            raw = f.read(max(1024, end - blk["offset"]))
        strain = _parse_point_block(raw)
        imu = np.empty((0, 8))
        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        """把某个测点下所有记录拼起来，返回 (strain, imu, samples)。

        逐块按 (offset, end) 读，不再「从第一块读到最后一字节」：建索引时
        已按测点重排，同一点的块在数组里连续、在文件里却可能隔开（重测
        记录追加在文件末尾），读一大段会把别的点也读进来。
        """
        idxs = [i for i, b in enumerate(self.blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)),
                    np.empty((0,), dtype=int))
        parts = []
        with open(self.path, "rb") as f:
            for i in idxs:
                b = self.blocks[i]
                end = b["end"]
                if end is None:
                    f.seek(b["offset"])
                    raw = f.read(1 << 20)
                else:
                    f.seek(b["offset"])
                    raw = f.read(max(1024, end - b["offset"]))
                s = _parse_point_block(raw)
                if len(s):
                    parts.append(s)

        strain = np.vstack(parts) if parts else np.empty((0, 3))
        samples = np.asarray([self.blocks[i]["sample"] for i in idxs], dtype=int)
        return strain, np.empty((0, 8)), samples

    def close(self):
        self._cache_idx = None
        self._cache_data = None




class TimeLog:
    """时间查日志：每次触发一行，只有时间戳和固件已经算好的两个差值。

    字段含义（时间单位：秒，同一次采集的 t_z < t_imu < t_trig）：

      t_z      Z 轴收到运动指令的时刻
      t_imu    IMU 收到采集请求的时刻
      t_trig   传感器真正触发的时刻
      imu_after_z_s       = t_imu  - t_z   （指令 → IMU，约 0.10 s，很稳）
      z_cmd_to_trigger_s  = t_trig - t_z   （指令 → 触发，约 0.65 s，含机械行程）

    没有波形，所以 blocks 恒为空；时间页直接读 self.rows，
    不走 GridLog / ProbeLog 那套按块加载的流程。
    """

    fmt = "time"
    strain_name = "时间"

    def __init__(self, path):
        self.path = path
        self.rows = []          # 每行一次触发
        self.points = []        # 按 (x, y) 去重，point 从 1 开始编号
        self.blocks = []
        self.imu_channels = []
        self.has_strain = False
        self.runs = []
        self._parse()

    def _parse(self):
        seen = {}
        try:
            fh = open(self.path, "r", encoding="utf-8", errors="ignore")
        except OSError:
            return
        with fh:
            for line in fh:
                if "t_z=" not in line:
                    continue
                d = dict(_TIME_KV_RE.findall(line))
                try:
                    x = float(d["x"])
                    y = float(d["y"])
                    tz = float(d["t_z"])
                except (KeyError, ValueError):
                    continue
                # 差值优先用文件里写好的；缺了就自己减，保证两列总有值
                try:
                    d_imu = float(d["imu_after_z_s"])
                except (KeyError, ValueError):
                    try:
                        d_imu = float(d["t_imu"]) - tz
                    except (KeyError, ValueError):
                        d_imu = float("nan")
                try:
                    d_trig = float(d["z_cmd_to_trigger_s"])
                except (KeyError, ValueError):
                    try:
                        d_trig = float(d["t_trig"]) - tz
                    except (KeyError, ValueError):
                        d_trig = float("nan")
                key = (x, y)
                if key not in seen:
                    seen[key] = len(seen) + 1
                self.rows.append(dict(
                    run=d.get("run", ""), sample=d.get("sample", ""),
                    x=x, y=y, point=seen[key],
                    t_z=tz,
                    t_imu=float(d.get("t_imu", "nan")),
                    t_trig=float(d.get("t_trig", "nan")),
                    d_imu=d_imu, d_trig=d_trig))
        cnt = {}
        for r in self.rows:
            cnt[(r["x"], r["y"])] = cnt.get((r["x"], r["y"]), 0) + 1
        self.points = [dict(point=p, x=xy[0], y=xy[1], sample_count=cnt[xy])
                       for xy, p in seen.items()]
        self.runs = sorted({r["run"] for r in self.rows if r["run"]})

    def close(self):
        pass




class ProbeTimingLog:
    """把 probe 日志的每块时间戳抽成「时间查」行，给时间页用。

    一个块 = 一次采集。要的是两个「以 Z 轴电机开始动那一刻为起点」的时间差。
    固件有两支，字段不同，这里都认：

    **A. 有绝对时刻的（一号机 / 二号机那批）**
        d_imu  = imu_after_z_s        = t_imu  - t_z
        d_trig = z_cmd_to_trigger_s   = t_trig - t_z

    **B. 只有 tick 的（测试机 / 1号机那批）**
        d_imu  = imu_start_tick - z_start_tick
        d_trig = end_tick       - z_start_tick

    两套口径统一成同一个符号：**正值 = 比 Z 电机开始晚**，所以 IMU 正常
    （电机先动、IMU 后开）是正数，约 0.10~0.13 s。

    另外还留了几个原始量，别的页要用：
        ref_tick            撞击时刻的计数器（cs1237_time 的 0 点）
        ref_time            = ref_tick / 120e6
        d_gap               采集间隔，距上一次采集（回绕安全）
        d_win               IMU 窗口长度，本块实际采了多久

    **注意**：B 支固件的 `z_start_tick` / `end_tick` 现在全写 0（11-5 三份日志
    118/176/58 块全 0），这时两列会是空的 —— 界面上会直接说清楚缺什么，
    别让用户以为算错了。

    行按**文件顺序**排 —— 也就是采集顺序，明细表从上到下就是时间顺序。
    """

    fmt = "probe_time"
    strain_name = "时间"
    time_labels = "probe_time"      # 时间页按这张表换标题（见 TimePanel.LABELS）

    def __init__(self, path, probe=None):
        self.path = path
        self.rows = []
        self.points = []
        self.blocks = []
        self.imu_channels = []
        self.has_strain = False
        self.runs = []
        self.tick_hz = _PROBE_TICK_HZ
        self.wrap_s = _TICK_WRAP / _PROBE_TICK_HZ
        self.missing = []           # 缺哪些块头字段（给界面提示用）
        self._parse(probe)

    def _parse(self, probe=None):
        # 主窗口已经建过索引时直接复用，别为了一张时间表再扫一遍整个文件
        probe = probe if probe is not None else ProbeLog(self.path)
        order = sorted(range(probe.n_blocks),
                       key=lambda i: probe.block_meta(i)["offset"])
        info = []
        with open(self.path, "rb") as f:
            for i in order:
                b = probe.block_meta(i)
                f.seek(int(b["offset"]))
                raw = f.read(max(0, int(b["end"]) - int(b["offset"])))
                tk_ = _PROBE_REF_TICK_RE.search(raw)
                rt = _PROBE_REF_TIME_RE.search(raw)
                ir = _PROBE_IMU_RANGE_RE.search(raw)
                nl = _PROBE_NLOG_RE.search(raw)
                isx = _PROBE_IMU_START_RE.search(raw)
                zs = _PROBE_Z_START_RE.search(raw)
                en = _PROBE_END_TICK_RE.search(raw)
                d1 = _PROBE_DT_Z_IMU_RE.search(raw)
                d2 = _PROBE_DT_END_Z_RE.search(raw)
                tz = _PROBE_T_Z_RE.search(raw)
                ti = _PROBE_T_IMU_RE.search(raw)
                tt = _PROBE_T_TRIG_RE.search(raw)
                ia = _PROBE_IAZ_RE.search(raw)
                zc = _PROBE_ZCT_RE.search(raw)
                info.append(dict(
                    x=b["x"], y=b["y"], point=b.get("point", 0),
                    sample=b.get("sample", 0), run=b.get("run", 0),
                    run_total=b.get("run_total", 0),
                    tick=int(tk_.group(1)) if tk_ else None,
                    ref=float(rt.group(1)) if rt else float("nan"),
                    win=((float(ir.group(2)) - float(ir.group(1)))
                         if ir else float("nan")),
                    n=int(nl.group(1)) if nl else 0,
                    imu_start=int(isx.group(1)) if isx else 0,
                    z_start=int(zs.group(1)) if zs else 0,
                    end=int(en.group(1)) if en else 0,
                    dt_zi=float(d1.group(1)) if d1 else float("nan"),
                    dt_ez=float(d2.group(1)) if d2 else float("nan"),
                    t_z=float(tz.group(1)) if tz else float("nan"),
                    t_imu=float(ti.group(1)) if ti else float("nan"),
                    t_trig=float(tt.group(1)) if tt else float("nan"),
                    iaz=float(ia.group(1)) if ia else float("nan"),
                    zct=float(zc.group(1)) if zc else float("nan"),
                ))

        rate = self._guess_rate(info)
        self.tick_hz = rate
        self.wrap_s = _TICK_WRAP / rate

        prev = None
        t_rel = 0.0
        for it in info:
            if prev is None:
                gap = float("nan")
            elif prev["tick"] is not None and it["tick"] is not None:
                # 按 tick 差算：32 位计数器回绕自动绕回来
                gap = ((it["tick"] - prev["tick"]) % _TICK_WRAP) / rate
            else:
                gap = it["ref"] - prev["ref"]
                if np.isfinite(gap) and gap < 0:
                    gap += self.wrap_s
            if np.isfinite(gap):
                t_rel += gap
            run = it["run"]
            if it["run_total"]:
                run = "%d/%d" % (it["run"], it["run_total"])
            self.rows.append(dict(
                run=run, sample=it["sample"], x=it["x"], y=it["y"],
                point=it["point"],
                # IMU 开始 − Z 电机开始（正 = IMU 比电机晚开）
                d_imu=self._first(
                    self._nz(it["iaz"]),                # 固件算好的
                    self._sub(it["t_imu"], it["t_z"]),  # 两个绝对时刻
                    self._span(it["imu_start"], it["z_start"],
                               it["dt_zi"], rate)),
                # 撞击段 = 撞击停止 − Z 电机开始
                d_trig=self._first(
                    self._nz(it["zct"]),
                    self._sub(it["t_trig"], it["t_z"]),
                    self._span(it["end"], it["z_start"],
                               it["dt_ez"], rate)),
                d_gap=gap, d_win=it["win"],
                t_rel=t_rel, ref=it["ref"], n=it["n"],
                t_z=it["t_z"], t_imu=it["t_imu"], t_trig=it["t_trig"]))
            prev = it

        # 缺字段统计：整份文件一个数都算不出来才提示（个别块缺不吵）
        if not any(np.isfinite(r["d_imu"]) for r in self.rows):
            self.missing.append("imu_start_tick / t_imu")
        if not any(np.isfinite(r["d_trig"]) for r in self.rows):
            self.missing.append("end_tick / t_trig")

        seen = {}
        for r in self.rows:
            seen.setdefault((r["x"], r["y"]), r["point"])
        cnt = {}
        for r in self.rows:
            cnt[(r["x"], r["y"])] = cnt.get((r["x"], r["y"]), 0) + 1
        self.points = [dict(point=p, x=xy[0], y=xy[1], count=cnt[xy])
                       for xy, p in seen.items()]
        self.runs = sorted({r["run"] for r in self.rows if r["run"]})

    @staticmethod
    def _first(*vals):
        """按顺序取第一个「有数的」候选值，全没有就 NaN。"""
        for v in vals:
            try:
                if v is not None and np.isfinite(v):
                    return float(v)
            except (TypeError, ValueError):
                pass
        return float("nan")

    @staticmethod
    def _nz(v):
        """固件写的「算好的秒数」：0 一律当没采到（0.0 是占位，不是真值）。"""
        try:
            if v is not None and np.isfinite(v) and abs(v) > 1e-12:
                return float(v)
        except (TypeError, ValueError):
            pass
        return float("nan")

    @staticmethod
    def _sub(a, b):
        """a − b；任一不是数就 NaN（别让 NaN 参与运算后变成 0）。"""
        try:
            if np.isfinite(a) and np.isfinite(b):
                return float(a) - float(b)
        except (TypeError, ValueError):
            pass
        return float("nan")

    @staticmethod
    def _span(a, b, secs, rate):
        """a − b（秒）。优先用 tick 差自己算，tick 为 0 才退回固件的 `dt_*_s`。

        **为什么 tick 优先**：`dt_*_s` 本来就是固件拿 tick 算出来的，精度一样；
        而两支固件对 `dt_z_imu_s` 的符号定义不一致（一支是 z − imu、一支是
        imu − z），自己算才保证全程序一个口径。ticks 是 32 位、120 MHz，
        差值可能跨回绕，所以先取模再按「超过半圈就是负数」折回来。
        任一时刻是 0（固件没写）就给 NaN —— 0 在这里表示「没采到」，
        不是「第 0 个 tick」。
        """
        try:
            ai = int(a or 0)
            bi = int(b or 0)
        except (TypeError, ValueError):
            ai = bi = 0
        if ai and bi:
            d = (ai - bi) % _TICK_WRAP
            if d > (_TICK_WRAP >> 1):
                d -= _TICK_WRAP
            return d / float(rate or _PROBE_TICK_HZ)
        try:
            if secs is not None and np.isfinite(secs) and abs(secs) > 1e-12:
                return float(secs)
        except (TypeError, ValueError):
            pass
        return float("nan")

    @staticmethod
    def _guess_rate(info):
        """用「tick 差 / ref_time 差」反推 tick 频率；反推不出来就用 120 MHz。

        只取 ref_time 确实变大了的相邻对（变小说明跨过回绕，比值不可信）。
        """
        rs = []
        for a, b in zip(info, info[1:]):
            if a["tick"] is None or b["tick"] is None:
                continue
            dr = b["ref"] - a["ref"]
            if not (0.2 < dr < 30.0):
                continue
            dt = (b["tick"] - a["tick"]) % _TICK_WRAP
            if dt <= 0:
                continue
            r = dt / dr
            if 1e5 < r < 1e9:
                rs.append(r)
        if not rs:
            return _PROBE_TICK_HZ
        return float(np.median(rs))

    def close(self):
        pass


class ImuCsvLog:
    """实时采集自动保存的 IMU CSV（`imu_datas/imu_*.csv`）。

    文件固定为 15 列：seq, ts_us, 六轴原始值 ax_raw..gz_raw,
    六轴换算值 ax_g..gz_dps, sensor。两颗传感器交错写入同一个文件，
    打开时按 sensor 拆成两个独立的「通道 / 测点」；每个通道作为**一整条
    连续波形**（一个块），不再按点数切成多段——用户 2026-12-20 明确要求
    连续看完整段数据，分段翻页反而碍事。

    六轴数据统一用 **原始值列**（用户 2026-12-18 确认），每个块返回
    (strain=(0,3), imu=(N,8))，列序与其余日志一致：
        [序号, 相对秒, ax, ay, az, gx, gy, gz]
    没有应变片、没有坐标点、没有调平轮次；统计页按测点/块照常算。
    """

    fmt = "imu_csv"
    strain_name = "应变片"


    _REQUIRED = ("seq", "ts_us", "ax_raw", "ay_raw", "az_raw",
                 "gx_raw", "gy_raw", "gz_raw", "sensor")
    _RAW_COLS = ("ax_raw", "ay_raw", "az_raw", "gx_raw", "gy_raw", "gz_raw")

    def __init__(self, path):
        self.path = path
        self.fmt = "imu_csv"
        self.strain_name = "应变片"
        self.imu_channels = list(IMU_CHANNELS)
        self.has_strain = False
        self.runs = []
        self._run_first = {}
        self.mesh_blocks = []
        self.dropped = 0
        self.bad_rows = 0
        self.n_rows = 0
        self._cache_idx = None
        self._cache_data = None
        self._cache_lock = threading.Lock()
        self._blocks = []
        self._pts = []
        self._by_ps = {}
        self._series = {}          # sensor -> (seq, t, raw6)
        self._build_index()

    def _build_index(self):
        with open(self.path, "r", encoding="utf-8-sig", newline="") as f:
            rd = csv.reader(f)
            try:
                header = next(rd)
            except StopIteration:
                header = []
            header = [h.strip() for h in header]
            idx = {name: i for i, name in enumerate(header)}
            if any(name not in idx for name in self._REQUIRED):
                raise ValueError("不是 IMU 实时采集 CSV（缺少必要列）")
            seq_i = idx["seq"]
            ts_i = idx["ts_us"]
            raw_i = [idx[c] for c in self._RAW_COLS]
            sen_i = idx["sensor"]
            by_s = {}
            width = max(idx.values(), default=-1)
            for row in rd:
                if len(row) < width + 1:
                    self.bad_rows += 1
                    continue
                try:
                    s = int(float(row[sen_i]))
                    seq = float(row[seq_i])
                    ts = int(float(row[ts_i]))
                    vals = [float(row[j]) for j in raw_i]
                except (ValueError, IndexError):
                    self.bad_rows += 1
                    continue
                d = by_s.setdefault(s, ([], [], []))
                d[0].append(seq)
                d[1].append(ts)
                d[2].append(vals)

        if not by_s:
            raise ValueError("CSV 里没有可用的 IMU 数据行")

        self._points = []
        counter = 0
        for s in sorted(by_s):
            seq_l, ts_l, vals_l = by_s[s]
            seq = np.asarray(seq_l, dtype=float)
            ts = np.asarray(ts_l, dtype=np.int64)
            raw = np.asarray(vals_l, dtype=float)
            if len(ts):
                t = (ts - ts[0]) / 1e6
            else:
                t = np.empty(0, dtype=float)
            self._series[s] = (seq, t, raw)
            counter += 1
            pt = {"point": counter, "x": float(s), "y": 0.0,
                  "count": 0, "sensor": s,
                  "label": IMU_SENSOR_NAMES[s] if 0 <= s < len(IMU_SENSOR_NAMES)
                  else "IMU%d" % s}
            self._points.append(pt)

        # 一个通道 = 一条连续波形（1 个块），不分段
        self._blocks = []
        self._by_ps = {}
        npts = len(self._points)
        total_rows = 0
        for p in self._points:
            s = p["sensor"]
            n = len(self._series[s][0])
            total_rows += n
            p["count"] = 1
            p["rows"] = n
            blk = {
                "point": p["point"], "point_total": npts,
                "sample": 1, "x": float(s), "y": 0.0, "z": 0.0,
                "sensor": s, "label": p["label"],
                "offset": 0, "rows": n,
            }
            self._blocks.append(blk)
            self._by_ps[(p["point"], 1)] = len(self._blocks) - 1
        self.n_rows = total_rows

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self._blocks)

    @property
    def blocks(self):
        return self._blocks

    @property
    def points(self):
        return self._points

    def point_total(self):
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        return self._blocks[idx]

    def first_block_of_run(self, run):
        return None

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self._blocks[idx]
        s = int(blk["sensor"])
        seq, t, raw = self._series[s]
        a = int(blk["offset"])
        b = min(a + int(blk["rows"]), len(seq))
        n = max(0, b - a)
        imu = np.empty((n, 8), dtype=float)
        if n:
            imu[:, 0] = seq[a:b]
            imu[:, 1] = t[a:b]
            imu[:, 2:8] = raw[a:b]
        strain = np.empty((0, 3), dtype=float)
        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        idxs = [i for i, b in enumerate(self._blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)),
                    np.empty((0,), dtype=int))
        imu_parts, samples = [], []
        for i in idxs:
            _strain, imu = self.load_block(i)
            if len(imu):
                imu_parts.append(imu)
            samples.append(self._blocks[i]["sample"])
        imu = (np.vstack(imu_parts) if imu_parts
               else np.empty((0, 8), dtype=float))
        return (np.empty((0, 3)), imu, np.asarray(samples, dtype=int))

    def close(self):
        self._cache_idx = None
        self._cache_data = None


class YRawCsvLog:
    """逐帧加速度原始值 CSV：`frame,capture_id,sample,time_ms,y_raw`。

    一份文件里有若干帧（`frame` 编号，每帧一个 `capture_id`），每帧是一段
    独立采集，只有**一路加速度** `y_raw`（raw ADC，就是 presbuf 日志里的
    `accel_y`；已逐点核对过：同一帧尾部 64 点与 presbuf 的 `accel_y` 一致）。

    口径约定：
      · 一帧 = 一个测点 + 一块（`sample` 恒为 1）。CSV 没有 X/Y 坐标，
        横坐标就用帧号（`x = frame, y = 0`），统计页热点图按 1×N 排开。
      · 时间列 `time_ms`（毫秒，可为由触发时刻倒推的负值）统一换算成秒：
        `t_s = time_ms / 1000`，保留原时间基准不平移。
      · 只有 `ay` 有数据，其余五轴填 NaN（`imu_channels = ["ay"]`）。
      · 采样率**从 time_ms 逐帧估算**（`_estimate_fs`，按点间隔众数定基准）：
        0.5 ms 一点 → 2000 Hz。`self.fs` 是各帧中位数，块元信息里的 `fs`
        是该帧自己的值；没有可用时间列时为 NaN。
    """

    fmt = "yraw_csv"
    strain_name = "应变片"

    _REQUIRED = ("frame", "capture_id", "sample", "time_ms", "y_raw")
    # imu 列序 [序号, t_s, ax, ay, az, gx, gy, gz]
    _AY_COL = IMU_COL0 + IMU_CHANNELS.index("ay")

    def __init__(self, path):
        self.path = path
        self.fmt = "yraw_csv"
        self.strain_name = "应变片"
        self.imu_channels = ["ay"]
        self.has_strain = False
        self.runs = []
        self._run_first = {}
        self.mesh_blocks = []
        self.dropped = 0
        self.bad_rows = 0
        self.n_rows = 0
        self.fs = float("nan")     # 全文件采样率（各帧中位数，Hz）
        self._cache_idx = None
        self._cache_data = None
        self._cache_lock = threading.Lock()
        self._blocks = []
        self._points = []
        self._by_ps = {}
        self._series = {}          # point -> (seq, t_s, y)
        self._build_index()

    def _build_index(self):
        with open(self.path, "r", encoding="utf-8-sig", newline="") as f:
            rd = csv.reader(f)
            try:
                header = next(rd)
            except StopIteration:
                header = []
            header = [h.strip() for h in header]
            idx = {name: i for i, name in enumerate(header)}
            if any(name not in idx for name in self._REQUIRED):
                raise ValueError("不是逐帧加速度 CSV（缺少必要列）")
            fi, ci = idx["frame"], idx["capture_id"]
            si, ti, yi = idx["sample"], idx["time_ms"], idx["y_raw"]
            width = max(idx.values(), default=-1)
            order = []
            frames = {}
            capture = {}
            for row in rd:
                if len(row) < width + 1:
                    self.bad_rows += 1
                    continue
                try:
                    fr = row[fi].strip()
                    cap = row[ci].strip()
                    sv = float(row[si])
                    tv = float(row[ti])
                    yv = float(row[yi])
                except (ValueError, IndexError):
                    self.bad_rows += 1
                    continue
                if not fr or not (np.isfinite(tv) and np.isfinite(yv)):
                    self.bad_rows += 1
                    continue
                if fr not in frames:
                    frames[fr] = []
                    capture[fr] = cap
                    order.append(fr)
                frames[fr].append((sv, tv, yv))

        if not order:
            raise ValueError("CSV 里没有可用的加速度数据行")

        def _sort_key(fr):
            try:
                return (0, float(fr), fr)
            except ValueError:
                return (1, 0.0, fr)

        def _frame_num(fr):
            try:
                return float(fr)
            except ValueError:
                return None

        self._points = []
        self._blocks = []
        self._by_ps = {}
        self._series = {}
        fs_vals = []
        total_rows = 0
        ordered = sorted(order, key=_sort_key)
        for k, fr in enumerate(ordered, 1):
            rows = frames[fr]
            rows.sort(key=lambda r: r[0])
            arr = np.asarray(rows, dtype=float)
            n = len(arr)
            if not n:
                continue
            total_rows += n
            seq = arr[:, 0] + 1.0          # sample 从 0 起 → 显示成 1..N
            t = arr[:, 1] / 1000.0         # time_ms → 秒
            y = arr[:, 2]
            fs = _estimate_fs(t) if n >= 3 else None
            if fs is not None and np.isfinite(fs) and fs > 0:
                fs_vals.append(float(fs))
            else:
                fs = float("nan")
            num = _frame_num(fr)
            x = num if num is not None else float(k)
            label = f"帧 {fr}"
            self._series[k] = (seq, t, y)
            self._points.append({
                "point": k, "x": x, "y": 0.0, "count": 1,
                "frame": fr, "capture_id": capture[fr],
                "label": label, "rows": n,
            })
            self._blocks.append({
                "point": k, "point_total": len(ordered), "sample": 1,
                "x": x, "y": 0.0, "z": 0.0, "frame": fr,
                "capture_id": capture[fr], "label": label,
                "fs": fs, "rows": n, "offset": 0,
            })
            self._by_ps[(k, 1)] = len(self._blocks) - 1
        self.n_rows = total_rows
        if fs_vals:
            self.fs = float(np.median(fs_vals))

    # ---------------- 查询 ----------------

    @property
    def n_blocks(self):
        return len(self._blocks)

    @property
    def blocks(self):
        return self._blocks

    @property
    def points(self):
        return self._points

    def point_total(self):
        return len(self._points)

    def sample_total(self, point):
        for p in self._points:
            if p["point"] == point:
                return p["count"]
        return 0

    def find_block(self, point, sample):
        return self._by_ps.get((point, sample))

    def block_meta(self, idx):
        return self._blocks[idx]

    def first_block_of_run(self, run):
        return None

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self._blocks[idx]
        seq, t, y = self._series[int(blk["point"])]
        n = len(y)
        imu = np.full((n, 8), np.nan, dtype=float)
        if n:
            imu[:, 0] = seq
            imu[:, 1] = t
            imu[:, self._AY_COL] = y
        strain = np.empty((0, 3), dtype=float)
        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        idxs = [i for i, b in enumerate(self._blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)),
                    np.empty((0,), dtype=int))
        imu_parts, samples = [], []
        for i in idxs:
            _strain, imu = self.load_block(i)
            if len(imu):
                imu_parts.append(imu)
            samples.append(self._blocks[i]["sample"])
        imu = (np.vstack(imu_parts) if imu_parts
               else np.empty((0, 8), dtype=float))
        return (np.empty((0, 3)), imu, np.asarray(samples, dtype=int))

    def close(self):
        self._cache_idx = None
        self._cache_data = None
