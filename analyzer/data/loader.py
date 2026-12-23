# -*- coding: utf-8 -*-
"""加载与批量：load_log、目录扫描、多文件时序合并、FolderLog。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import os
import threading
import numpy as np

from analyzer.data.models import GridLog, ImuCsvLog, PointLog, PresbufLog, ProbeLog, ProbeTimingLog, TimeLog, YRawCsvLog
from analyzer.data.parse import _PROBE_TICK_HZ, _TICK_WRAP, _TIMELOG_RE, _imu_forward, _is_presbuf_head, _parse_block_text, _parse_point_block, _parse_probe_text
from analyzer.config import IMU_CHANNELS, IMU_COL0, _POINT_HEAD_RE, _PROBE_RE, _PT_RE

__all__ = ["BATCH_EXTS", "scan_log_folder", "parse_probe_timing", "_empty_timing", "merge_probe_timing", "load_log", "is_grid_log", "FolderLog", "is_imu_csv", "is_yraw_csv"]


_IMU_CSV_HEAD = (b"seq,ts_us,ax_raw,ay_raw,az_raw,"
                 b"gx_raw,gy_raw,gz_raw,")
# 逐帧单轴加速度 CSV：frame,capture_id,sample,time_ms,y_raw
_YRAW_CSV_COLS = ("frame", "capture_id", "sample", "time_ms", "y_raw")


def is_imu_csv(head):
    """文件头是不是实时采集自动保存的 IMU CSV。"""
    h = head.lstrip(b"\xef\xbb\xbf").lstrip()
    return h.startswith(_IMU_CSV_HEAD)


def is_yraw_csv(head):
    """文件头是不是逐帧单轴加速度 CSV（frame,capture_id,sample,time_ms,y_raw）。"""
    h = head.lstrip(b"\xef\xbb\xbf").lstrip()
    line = h.split(b"\n", 1)[0].split(b"\r", 1)[0]
    try:
        cols = tuple(c.strip().lower() for c in line.decode("ascii").split(","))
    except UnicodeDecodeError:
        return False
    return cols == _YRAW_CSV_COLS


def is_grid_log(path, probe=8192):
    """快速判断文件是不是本查看器能读的日志（只读文件头）。

    支持三种：老格式 `# PRTOUCH_GRID_LOG` / `#PT`，新固件 `=== probe at X=.. ===`，
    以及 `=== POINT #N ===` + `PRES_DATA_CH0_SRC=` 的采集记录格式。
    """
    try:
        with open(path, "rb") as f:
            head = f.read(probe)
    except OSError:
        return False
    if is_imu_csv(head):
        return True
    if is_yraw_csv(head):
        return True
    if b"PRTOUCH_GRID_LOG" in head:
        return True
    if _PT_RE.search(head) is not None:
        return True
    if _PROBE_RE.search(head) is not None:
        return True
    if _is_presbuf_head(head):
        return True
    if _POINT_HEAD_RE.search(head) is not None:
        return True
    if b"PRES_DATA_CH0_SRC=" in head:
        return True
    # 块头可能不在前 8KB（比如带很长的前置信息），再扫一遍前 1MB
    if probe < (1 << 20):
        try:
            with open(path, "rb") as f:
                head2 = f.read(1 << 20)
        except OSError:
            return False
        return (_PROBE_RE.search(head2) is not None
                or _is_presbuf_head(head2)
                or _POINT_HEAD_RE.search(head2) is not None)
    return False




def parse_probe_timing(src):
    """把 probe 日志（路径或 ProbeLog）转成时间页能用的 ProbeTimingLog。

    解析失败（文件读不动 / 不是 probe 格式）就返回一个空表，
    时间页会显示「没有时间戳」的提示，不会抛异常。
    """
    try:
        if isinstance(src, ProbeLog):
            return ProbeTimingLog(src.path, probe=src)
        return ProbeTimingLog(src)
    except (OSError, ValueError, AttributeError):
        return _empty_timing(src)




def _empty_timing(src):
    obj = ProbeTimingLog.__new__(ProbeTimingLog)
    obj.path = src.path if isinstance(src, ProbeLog) else str(src)
    obj.rows, obj.points, obj.blocks = [], [], []
    obj.imu_channels, obj.has_strain, obj.runs = [], False, []
    obj.tick_hz, obj.wrap_s = _PROBE_TICK_HZ, _TICK_WRAP / _PROBE_TICK_HZ
    obj.missing = []
    return obj




def merge_probe_timing(paths, limit=80):
    """把多个 probe 文件的时序拼成一张表（间隔只在各自文件内部算）。

    文件夹模式（FolderLog）用：它对外是一张合并索引，但块级时间戳得回每个
    文件里读，所以这里逐个文件抽一遍再按文件顺序接起来。
    文件太多只取前 limit 个 —— 时间页是看趋势的，不是做全量统计的。
    """
    paths = [p for p in (paths or [])][:limit]
    out = _empty_timing(paths[0] if paths else "")
    rows = []
    miss = set()
    for p in paths:
        try:
            tl = ProbeTimingLog(p)
        except (OSError, ValueError):
            continue
        rows.extend(tl.rows)
        miss.update(getattr(tl, "missing", None) or ())
    if not rows:
        return out
    out.rows = rows
    out.missing = [k for k in ("imu_start_tick / t_imu", "end_tick / t_trig")
                   if k in miss]
    seen = {}
    for r in rows:
        seen.setdefault((r["x"], r["y"]), len(seen) + 1)
    cnt = {}
    for r in rows:
        cnt[(r["x"], r["y"])] = cnt.get((r["x"], r["y"]), 0) + 1
    out.points = [dict(point=p, x=xy[0], y=xy[1], count=cnt[xy])
                  for xy, p in seen.items()]
    out.runs = sorted({r["run"] for r in rows if r["run"]})
    return out




def load_log(path, probe=65536):
    """按文件头自动选解析器：时间查日志 -> TimeLog，probe 日志 -> ProbeLog，
    POINT/PRES_DATA 老格式 -> PointLog，其余 -> GridLog。"""
    try:
        with open(path, "rb") as f:
            head = f.read(probe)
    except OSError:
        head = b""
    if is_imu_csv(head):
        return ImuCsvLog(path)
    if is_yraw_csv(head):
        return YRawCsvLog(path)
    if _TIMELOG_RE.search(head) is not None:
        return TimeLog(path)
    if _PROBE_RE.search(head) is not None or b"probe at X=" in head:
        return ProbeLog(path)
    if _is_presbuf_head(head):
        return PresbufLog(path)
    if _POINT_HEAD_RE.search(head) is not None or b"PRES_DATA_CH0_SRC=" in head:
        return PointLog(path)
    return GridLog(path)




# ============================================================
# 2.8 文件夹模式（多个文件一起算，但不合并成一个文件）
# ============================================================
# 实际用法：桌面上一个 data 文件夹，里面按工况分了十几层子目录
# （1#1 / 1#2 / 静止冷调 / 振动热调 …），每个子目录几十上百个
# BED_MESH_CALIBRATE_*_presbuf.log，采的是同一块网格（5×5 或 9×9，含小数坐标），
# 只是分文件存的。一个个打开看 SNR 显然不现实。
#
# 这里做的**不是**把文件拼成一个新日志：数据仍然留在各自的 .log 里，
# 内存里只有一张索引表。只是把「同一个测点」的块排到一起，
# 于是统计页一次就能算出整批的 SNR / 成功率（所有文件的同一测点合在一起），
# 波形页 / 数据表 / 计算 / 频谱 照旧按「当前这一块」显示，
# 标题上会写清楚这一块来自哪个文件。

BATCH_EXTS = (".log", ".txt", ".csv")




def scan_log_folder(root, exts=BATCH_EXTS):
    """递归扫描文件夹里的日志，返回 [{path, name, group, rel, size}]。

    `group`（工况名）= 相对 root 的父目录路径；直接放在 root 下的文件
    归到「(根目录)」。子目录里还有子目录时用 `a/b` 这种相对路径当工况名，
    不会把不同层的同名目录混到一起。
    """
    root = os.path.abspath(root)
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            if not fn.lower().endswith(exts):
                continue
            full = os.path.join(dirpath, fn)
            if fn.lower().endswith(".csv"):
                try:
                    with open(full, "rb") as fh:
                        head = fh.read(512)
                except OSError:
                    continue
                if not (is_imu_csv(head) or is_yraw_csv(head)):
                    continue          # 其他 CSV（导出表等）不混进日志批处理
            try:
                size = os.path.getsize(full)
            except OSError:
                size = 0
            rel = os.path.relpath(full, root)
            parent = os.path.dirname(rel)
            group = parent.replace("\\", "/") if parent else "(根目录)"
            out.append(dict(path=full, name=fn, group=group,
                            rel=rel, size=size))
    out.sort(key=lambda x: (x["group"], x["name"]))
    return out




class FolderLog:
    """一个文件夹里的所有日志 → 一张统一的块索引（**不合并文件、不落盘**）。

    对外接口与 `GridLog` / `ProbeLog` / `PointLog` 完全一致，所以波形页、
    数据表、统计页、计算页、频谱页都不用改就能用。差别只有两点：

      1. **测点按 (X, Y) 归并**：不同文件里坐标相同的就是同一个测点，
         于是「所有相同的点」自然排在一起，统计页的热点图 / 成功率
         就是整批的结论，而不是一个文件的结论；
      2. **每块都记着来源**：`block_meta(i)["src_name"]` 是它来自哪个
         .log，界面照常显示，不会变成一个说不清出处的合并体。

    数据本身仍然在各文件里：`load_block()` 按 (path, offset, end) 直接
    seek 读那一块，不会把整份文件读进内存，也不生成任何中间文件。
    """

    fmt = "merge"
    strain_name = "应变片"
    src_label = "文件夹"

    def __init__(self, folder, paths):
        self.folder = os.path.abspath(folder)
        self.path = self.folder           # 导出报告等地方按 path 取名字
        self.paths = list(paths)
        self.blocks = []
        self._by_ps = {}
        self._points = []
        self._cache_idx = None
        self._cache_data = None
        self._cache_lock = threading.Lock()
        self.imu_channels = []
        self.has_strain = False
        self.strain_name = "应变片"
        self.runs = []
        self._run_first = {}
        self.dropped = 0
        self.n_files = 0                  # 成功索引的文件数
        self.n_failed = 0
        self.failed = []                  # [(path, 原因)]
        self.formats = {}                 # {'probe': 104, ...}
        self._point_as_imu = False        # 混格式文件夹：point 块并进 IMU 的 az 列
        self.total_bytes = 0
        self._csv_logs = {}               # path -> ImuCsvLog（load_block 按需重读）

    # ---------------- 建索引 ----------------

    def build(self, progress=None, should_stop=None):
        """逐个文件建索引，返回是否正常结束（被取消时返回 False）。

        只读文件头 + 扫块标记，不解析波形；`load_block` 才是真正读数据。
        """
        raw = []
        chans = []
        fmts = {}
        strain_names = set()
        has_point = False

        for fi, p in enumerate(self.paths):
            if should_stop is not None and should_stop():
                return False
            if progress is not None:
                progress(fi, os.path.basename(p))
            try:
                log = load_log(p)
            except Exception as e:                      # noqa: BLE001
                self.n_failed += 1
                self.failed.append((p, f"{type(e).__name__}: {e}"))
                continue
            try:
                n = log.n_blocks
                if not n:
                    self.n_failed += 1
                    self.failed.append((p, "没有数据块"))
                    continue
                fmt = getattr(log, "fmt", "grid")
                fmts[fmt] = fmts.get(fmt, 0) + 1
                for c in (getattr(log, "imu_channels", None) or []):
                    if c not in chans:
                        chans.append(c)
                # point（采集记录）那一路其实是 IMU az，不是应变片；只有
                # 整个文件夹都是 point 时才沿用「单通道 IMU az」的显示方式。
                if fmt == "point":
                    has_point = True
                elif getattr(log, "has_strain", False):
                    self.has_strain = True
                    strain_names.add(str(getattr(log, "strain_name", "应变片")))
                self.dropped += int(getattr(log, "dropped", 0) or 0)
                try:
                    size = os.path.getsize(p)
                except OSError:
                    size = 0
                self.total_bytes += size

                blks = log.blocks
                name = os.path.basename(p)
                self.n_files += 1
                for i in range(n):
                    b = blks[i]          # 直接用原始块表，跳过 block_meta 的懒解析
                    off = int(b.get("offset") or 0)
                    end = b.get("end")
                    if end is None:
                        end = (int(blks[i + 1].get("offset") or 0)
                               if i + 1 < n else size)
                    # 注意 raw 追加必须每个块只做一次（不能在上面循环里重复）
                    raw.append(dict(
                        point=b.get("point"), x=b.get("x"), y=b.get("y"),
                        z=b.get("z"), sample=b.get("sample"),
                        notch_freq_hz=b.get("notch_freq_hz"),
                        notch_noise=b.get("notch_noise"),
                        notch_k=b.get("notch_k"),
                        notch_threshold=b.get("notch_threshold"),
                        path=p, offset=off, end=int(end), fmt=fmt,
                        src=fi, src_name=name,
                        src_idx=i, label=b.get("label")))
            finally:
                try:
                    log.close()
                except Exception:                       # noqa: BLE001
                    pass

        if progress is not None:
            progress(len(self.paths), "汇总测点…")
        if not raw:
            return True

        # ---- 按 (X, Y) 归并测点：不同文件里坐标相同 = 同一个测点 ----
        pt_no = {}
        order = []          # [(key, x, y)]
        pt_labels = {}
        for b in raw:
            x, y = b.get("x"), b.get("y")
            if x is None or y is None:
                # 没有坐标的老日志：只能按「文件 + 原测点号」分开，避免误并
                key = ("noxy", b["src"], b.get("point"))
            else:
                key = (round(float(x), 1), round(float(y), 1))
            no = pt_no.get(key)
            if no is None:
                no = len(order) + 1
                pt_no[key] = no
                order.append((key, x, y))
            if b.get("label") and key not in pt_labels:
                pt_labels[key] = b["label"]
            b["mpoint"] = no

        # ---- 排序：测点优先，同测点内按文件顺序 / 原采样号 ----
        # 这样「所有相同的点」是连续的，翻页、抽样、逐次叠加都自然按测点走
        raw.sort(key=lambda b: (b["mpoint"], b["src"],
                                int(b.get("sample") or 0)))

        cnt = {}
        total_pt = len(order)
        for b in raw:
            p = b["mpoint"]
            cnt[p] = cnt.get(p, 0) + 1
            b["sample"] = cnt[p]
            b["point"] = p
            b["point_total"] = total_pt

        self.blocks = raw
        for i, b in enumerate(raw):
            self._by_ps[(b["point"], b["sample"])] = i

        xy = {}
        for key, x, y in order:
            xy[key] = (x, y)
        self._points = [
            dict({"point": no,
                  "x": float(xy[k][0]) if xy[k][0] is not None else None,
                  "y": float(xy[k][1]) if xy[k][1] is not None else None,
                  "count": cnt.get(no, 0)},
                 **({"label": pt_labels[k]} if k in pt_labels else {}))
            for k, no in sorted(pt_no.items(), key=lambda kv: kv[1])
        ]

        # 混合格式（probe/presbuf/grid 与 point 同在一个文件夹）：point 块
        # 的 64 点单通道并到 IMU 的 az 列，不再冒充「应变片」，也不占单通道位。
        self._point_as_imu = bool(has_point
                                  and any(f != "point" for f in fmts))
        if self._point_as_imu and "az" not in chans:
            chans.append("az")
        self.imu_channels = [c for c in IMU_CHANNELS if c in chans]
        self.formats = fmts
        if self._point_as_imu:
            self.has_strain = bool(strain_names)
            self.strain_name = ("应变片" if "应变片" in strain_names
                                else (sorted(strain_names)[0]
                                      if strain_names else "IMU az"))
        elif has_point:
            # 只有 point：唯一一路就是 IMU az
            self.has_strain = True
            self.strain_name = "IMU az"
        elif strain_names:
            self.strain_name = ("应变片" if "应变片" in strain_names
                                else sorted(strain_names)[0])
        # 调平（run）是每个文件自己的概念，合并后没有意义，这里不提供
        return True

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

    def first_block_of_run(self, run):
        return None

    # ---------------- 加载 ----------------

    def load_block(self, idx):
        """按索引里的 (文件, 偏移, 长度) 读一块并解析，返回 (strain, imu)。
        缓存加锁，见 GridLog：统计页后台线程和界面会同时读。"""
        with self._cache_lock:
            if self._cache_idx == idx and self._cache_data is not None:
                return self._cache_data
        blk = self.blocks[idx]
        fmt = blk.get("fmt")
        if fmt in ("imu_csv", "yraw_csv"):
            src = blk.get("path")
            with self._cache_lock:
                clog = self._csv_logs.get(src)
            if clog is None:
                newlog = (YRawCsvLog(src) if fmt == "yraw_csv"
                          else ImuCsvLog(src))
                with self._cache_lock:
                    clog = self._csv_logs.setdefault(src, newlog)
            try:
                strain, imu = clog.load_block(int(blk.get("src_idx", 0)))
            except Exception:                       # noqa: BLE001
                strain, imu = (np.empty((0, 3)), np.empty((0, 8)))
            with self._cache_lock:
                self._cache_idx = idx
                self._cache_data = (strain, imu)
            return strain, imu
        size = max(int(blk["end"]) - int(blk["offset"]), 1024)
        with open(blk["path"], "rb") as f:
            f.seek(int(blk["offset"]))
            raw = f.read(size)

        if fmt in ("probe", "presbuf"):
            strain, imu, _kv = _parse_probe_text(raw.decode("utf-8", "ignore"))
            imu = _imu_forward(imu)
        elif fmt == "point":
            s = _parse_point_block(raw)
            if self._point_as_imu:
                # 混格式文件夹里的 point 块：az 放进 IMU 的 az 列，别当应变片
                strain = np.empty((0, 3))
                imu = np.full((len(s), 8), np.nan)
                if len(s):
                    imu[:, 0] = s[:, 0]
                    imu[:, 1] = s[:, 1]
                    imu[:, IMU_COL0 + IMU_CHANNELS.index("az")] = s[:, 2]
            else:
                strain, imu = s, np.empty((0, 8))
        else:
            strain, imu = _parse_block_text(raw.decode("utf-8", "ignore"))

        with self._cache_lock:
            self._cache_idx = idx
            self._cache_data = (strain, imu)
        return strain, imu

    def load_point_all(self, point):
        """把某个测点下**所有文件**的块拼起来，返回 (strain, imu, samples)。"""
        idxs = [i for i, b in enumerate(self.blocks) if b["point"] == point]
        if not idxs:
            return (np.empty((0, 3)), np.empty((0, 8)),
                    np.empty((0,), dtype=int))
        strain_parts, imu_parts, samples = [], [], []
        for i in idxs:
            s, im = self.load_block(i)
            if len(s):
                strain_parts.append(s)
            if len(im):
                imu_parts.append(im)
            samples.append(self.blocks[i]["sample"])
        strain = (np.vstack(strain_parts) if strain_parts
                  else np.empty((0, 3)))
        imu = (np.vstack(imu_parts) if imu_parts else np.empty((0, 8)))
        return strain, imu, np.asarray(samples, dtype=int)

    def close(self):
        for log in self._csv_logs.values():
            try:
                log.close()
            except Exception:                       # noqa: BLE001
                pass
        self._csv_logs.clear()
        self._cache_idx = None
        self._cache_data = None
