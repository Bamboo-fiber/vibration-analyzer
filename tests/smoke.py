# -*- coding: utf-8 -*-
"""冒烟测试：导入 → 造日志 → 开窗口 → 逐页签切换并出图 → 算法抽查。

    python tests/smoke.py

退出码 0 = 全过；非 0 = 有失败项（细节打印在上面）。
必须在仓库根目录运行（脚本会自己把根目录加进 sys.path）。
"""
import gc
import os
import sys
import tempfile
import time
import tkinter as tk
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np                                    # noqa: E402

FAILS = []


def check(name, fn, *args, **kw):
    try:
        val = fn(*args, **kw)
        print("  OK   %-28s %s" % (name, val if val is not None else ""))
        return val
    except Exception:                                  # noqa: BLE001
        FAILS.append(name)
        print("  FAIL %s" % name)
        traceback.print_exc()
        return None


def make_probe_log(path, blocks=3, n_strain=64, n_imu=200):
    """造一份 probe 格式日志（最常用的一种：应变片 + IMU 六轴）。"""
    rng = np.random.default_rng(20261213)
    out = []
    for b in range(blocks):
        t = np.arange(n_strain) / 1000.0
        base = 2100 + rng.standard_normal(n_strain) * 12
        base[-2:] += 1400                                  # 末端抬起台阶
        ti = np.arange(n_imu) / 416.0
        ax = rng.standard_normal(n_imu) * 40
        ay = rng.standard_normal(n_imu) * 40
        az = rng.standard_normal(n_imu) * 40
        az[-3:] += 900                                     # 撞击峰
        gx = rng.standard_normal(n_imu) * 3
        gy = rng.standard_normal(n_imu) * 3
        gz = rng.standard_normal(n_imu) * 3
        out.append("=== probe at X=%0.3f, Y=145.000 run=%d/%d ===" %
                   (5.0 + b * 35, b + 1, blocks))
        out.append("#" * 18)
        out.append("cs1237_time: [%s]" % ",".join("%.6f" % v for v in t))
        out.append("cs1237: [%s]" % ",".join("%d" % v for v in base))
        out.append("imu_time: [%s]" % ",".join("%.6f" % v for v in ti))
        out.append("accel_x: [%s]" % ",".join("%d" % v for v in ax))
        out.append("accel_y: [%s]" % ",".join("%d" % v for v in ay))
        out.append("accel_z: [%s]" % ",".join("%d" % v for v in az))
        out.append("gyro_x: [%s]" % ",".join("%d" % v for v in gx))
        out.append("gyro_y: [%s]" % ",".join("%d" % v for v in gy))
        out.append("gyro_z: [%s]" % ",".join("%d" % v for v in gz))
        out.append("imu_samples_logged: %d" % n_imu)
        out.append("notch_freq_hz: %.3f, %.3f, %.3f" % (
            40.0 + 10.0 * b, 80.0 + 15.0 * b, 120.0 + 5.0 * b))
        out.append("notch_noise: %d" % (1200 + 300 * b))
        out.append("notch_k: 4.500")
        out.append("notch_threshold: %d" % ((1200 + 300 * b) * 4.5))
        out.append("#" * 18)
        out.append("")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out))
    return path


def make_presbuf_log(path, blocks=2, n=64):
    """造一份无坐标 presbuf 格式日志（#### 分隔块，只有加速度三轴）。"""
    rng = np.random.default_rng(20261217)
    out = []
    for _b in range(blocks):
        t = np.arange(n) / 2000.0
        ax = rng.standard_normal(n) * 20 - 80
        ay = rng.standard_normal(n) * 20 + 20
        az = rng.standard_normal(n) * 20 + 2030
        out += [
            "##################",
            "ref_time: 2617.118326",
            "imu_sensor: mc3419",
            "imu_units: raw_adc",
            "imu_data_rate: 2000",
            "imu_range_g: 16",
            "imu_time: [%s]" % ",".join("%.4f" % v for v in t),
            "accel_x: [%s]" % ",".join("%d" % v for v in ax),
            "accel_y: [%s]" % ",".join("%d" % v for v in ay),
            "accel_z: [%s]" % ",".join("%d" % v for v in az),
            "imu_samples_logged: %d" % n,
            "##################",
        ]
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out) + "\n")
    return path


def make_yraw_csv(path, frames=3, n=400, fs=2000.0, seed=20261223):
    """造一份逐帧单轴加速度 CSV（frame,capture_id,sample,time_ms,y_raw）。

    时间列是毫秒、且像现场导出那样以触发时刻为 0 往回数（全为负），
    间隔 = 1/fs 秒 → 用来验证「time_ms 换算成秒 + 采样率估算」。
    """
    rng = np.random.default_rng(seed)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("frame,capture_id,sample,time_ms,y_raw\n")
        for fr in range(1, frames + 1):
            cap = "%032x" % (0xabc000 + fr)
            t0 = -n / fs
            vals = 2000.0 + rng.standard_normal(n) * 8.0
            vals[-3:] += 1500.0                 # 撞击峰
            for i in range(n):
                tm = (t0 + i / fs) * 1000.0
                f.write("%d,%s,%d,%.4f,%d\n"
                        % (fr, cap, i, tm, int(round(vals[i]))))
    return path


def make_imu_csv(path, per_sensor=600):
    """造一份实时采集格式的 IMU CSV（两颗传感器交错，15 列，含原始值+换算值）。"""
    head = ("seq,ts_us,ax_raw,ay_raw,az_raw,gx_raw,gy_raw,gz_raw,"
            "ax_g,ay_g,az_g,gx_dps,gy_dps,gz_dps,sensor\n")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(head)
        for i in range(per_sensor):
            for s in (0, 1):
                ax = 1000 + s * 100 + i
                ay = 2000 + s * 100 + i
                az = 3000 + s * 100 + i
                gx = 10 + s * 10 + i
                gy = 20 + s * 10 + i
                gz = 30 + s * 10 + i
                ts = 1_000_000 + i * 300
                f.write("%d,%d,%d,%d,%d,%d,%d,%d,0.1,0.2,0.3,0.4,0.5,0.6,%d\n"
                        % (10 + i, ts, ax, ay, az, gx, gy, gz, s))
    return path


def count_widgets(w):
    n = 1
    for c in w.winfo_children():
        n += count_widgets(c)
    return n


def main():
    print("[1] 导入上位机模块")
    from analyzer import app as app_mod
    from analyzer import main as entry
    from analyzer.config import APP_VERSION
    from analyzer.dsp.filters import filter_chain
    from analyzer.dsp.metrics import energy_envelope
    from analyzer.dsp.strain import strain_gate
    from analyzer.data.loader import load_log
    check("入口 main 可调用", lambda: callable(entry.main) and "main")
    check("主窗口类", lambda: app_mod.AnalyzerWindow.__name__)
    check("版本号", lambda: APP_VERSION)

    print("[2] 日志解析")
    tmp = tempfile.mkdtemp(prefix="va_smoke_")
    log_path = make_probe_log(os.path.join(tmp, "smoke.log"))
    log = check("load_log", load_log, log_path)
    check("块数 = 3", lambda: len(log.blocks) == 3 and "%d 块" % len(log.blocks))

    # 无坐标 presbuf：全部块归到测点 1，按顺序可翻到第 N 块
    pb_path = make_presbuf_log(os.path.join(tmp, "presbuf.log"), blocks=4)
    pb = check("presbuf load_log", load_log, pb_path)
    check("presbuf 格式", lambda: getattr(pb, "fmt", "") == "presbuf")
    check("presbuf 块数 = 4", lambda: pb.n_blocks == 4)
    check("presbuf 单测点 4 采样",
          lambda: pb.point_total() == 1 and pb.sample_total(1) == 4)
    check("presbuf 通道 = ax/ay/az", lambda: pb.imu_channels == ["ax", "ay", "az"])
    s_pb, i_pb = pb.load_block(3)
    check("presbuf 第 4 块 64 点",
          lambda: len(s_pb) == 0 and len(i_pb) == 64
          and int(pb.find_block(1, 4)) == 3)

    # 实时采集 IMU CSV：按 sensor 拆成 通道一 / 通道二，原始值，整条连续（不分段）
    csv_dir = os.path.join(tmp, "csv")
    os.makedirs(csv_dir, exist_ok=True)
    csv_path = make_imu_csv(os.path.join(csv_dir, "imu_test.csv"), 600)
    from analyzer.data.loader import FolderLog, scan_log_folder
    cg = check("IMU CSV load_log", load_log, csv_path)
    check("IMU CSV 格式", lambda: getattr(cg, "fmt", "") == "imu_csv")
    check("IMU CSV 两通道各 1 块（不分段）",
          lambda: len(cg.points) == 2 and cg.n_blocks == 2
          and [p.get("label") for p in cg.points] == ["通道一", "通道二"]
          and cg.sample_total(1) == 1 and cg.sample_total(2) == 1)
    s_c, i_c = cg.load_block(0)
    check("IMU CSV 用原始值 + 时间归零",
          lambda: len(s_c) == 0 and len(i_c) == 600
          and [int(v) for v in i_c[0, 2:8]] == [1000, 2000, 3000, 10, 20, 30]
          and abs(float(i_c[0, 1])) < 1e-9)
    _s, i_c2 = cg.load_block(1)
    check("IMU CSV 通道二整条 600 点",
          lambda: len(i_c2) == 600 and int(i_c2[0, 2]) == 1100)
    _s, i_all, sm_all = cg.load_point_all(2)
    check("IMU CSV 通道二全量",
          lambda: len(i_all) == 600 and len(sm_all) == 1
          and int(i_all[0, 2]) == 1100)
    check("IMU CSV 扫描文件夹",
          lambda: [os.path.basename(x["path"]) for x in scan_log_folder(csv_dir)] ==
          ["imu_test.csv"])
    fg = FolderLog(csv_dir, [csv_path])
    check("IMU CSV 文件夹索引", lambda: fg.build() and fg.n_blocks == 2
          and fg.load_block(0)[1].shape == (600, 8))

    # 逐帧单轴加速度 CSV：只有 ay，一帧 = 一个测点/块，采样率按 time_ms 算
    from analyzer.data.loader import is_grid_log, is_imu_csv, is_yraw_csv
    yraw_dir = os.path.join(tmp, "yraw")
    os.makedirs(yraw_dir, exist_ok=True)
    yraw_path = make_yraw_csv(os.path.join(yraw_dir, "yraw_test.csv"),
                              frames=3, n=400, fs=2000.0)
    with open(yraw_path, "rb") as fh:
        yraw_head = fh.read(512)
    check("逐帧加速度 CSV 文件头识别",
          lambda: is_yraw_csv(yraw_head) and is_grid_log(yraw_path)
          and not is_imu_csv(yraw_head))
    yr = check("逐帧加速度 CSV load_log", load_log, yraw_path)
    check("逐帧加速度 CSV 格式", lambda: getattr(yr, "fmt", "") == "yraw_csv")
    check("逐帧 CSV 帧→测点/块",
          lambda: yr.n_blocks == 3 and yr.point_total() == 3
          and yr.sample_total(1) == 1 and yr.points[0]["x"] == 1.0
          and yr.points[2]["label"] == "帧 3")
    check("逐帧 CSV 只 ay 一路（无应变片）",
          lambda: yr.imu_channels == ["ay"] and not yr.has_strain
          and yr.n_rows == 1200 and yr.bad_rows == 0)

    def _yraw_block():
        s0, im0 = yr.load_block(1)
        assert len(s0) == 0 and len(im0) == 400, (s0.shape, im0.shape)
        assert np.isfinite(im0[:, 3]).all()
        assert not np.isfinite(im0[:, 2]).any()
        assert not np.isfinite(im0[:, 4:]).any()
        d = np.diff(im0[:, 1])
        assert abs(float(d.mean()) - 0.0005) < 1e-9, float(d.mean())
        assert abs(float(yr.blocks[1]["fs"]) - 2000.0) < 1e-6
        assert abs(float(yr.fs) - 2000.0) < 1e-6
        assert abs(float(im0[-1, 1]) + 0.0005) < 1e-6, float(im0[-1, 1])
        return "dt = %.3f ms → fs = %.0f Hz" % (float(d.mean()) * 1000,
                                                float(yr.blocks[1]["fs"]))

    check("逐帧 CSV 时间/通道/采样率", _yraw_block)
    check("逐帧 CSV 扫描文件夹",
          lambda: [os.path.basename(x["path"])
                   for x in scan_log_folder(yraw_dir)] == ["yraw_test.csv"])
    yfg = FolderLog(yraw_dir, [yraw_path])
    check("逐帧 CSV 文件夹索引",
          lambda: yfg.build() and yfg.n_blocks == 3
          and yfg.load_block(0)[1].shape == (400, 8)
          and abs(float(yfg.blocks[0]["src_idx"]) - 0.0) < 1e-9)

    # 超长波形（几十万点）：按 min/max 包络压缩显示，尖峰不丢，放大回原始点
    from analyzer.extras.wave import WavePageMixin
    big = np.sin(np.arange(400_000, dtype=float) / 500.0) * 1000.0
    big[123_456] = 50_000.0
    bx, by, bds = WavePageMixin._wave_xy(big)
    check("超长波形压缩显示",
          lambda: bds and 0 < len(bx) <= WavePageMixin.PLOT_BUCKETS * 2
          and np.all(np.diff(bx) > 0) and float(by.max()) == 50_000.0
          and "%d 点 -> %d 点" % (len(big), len(bx)))
    zx, zy, zds = WavePageMixin._wave_xy(big, 123_400, 123_500)
    check("放大局部回原始点",
          lambda: (not zds) and len(zx) == 100 and float(zx[0]) == 123_401
          and float(zy.max()) == 50_000.0)

    print("[3] 算法抽查")
    x = np.cumsum(np.random.default_rng(1).standard_normal(4000)) * 0.1
    out = check("energy_envelope", energy_envelope, x, fs=416.0, smooth=25.0)
    check("返回 (波形, 包络, 是否滤波)", lambda: len(out) == 3 and "3 元组")
    check("包络长度 = 点数-smooth",
          lambda: len(out[1]) == len(x) - 25 and "%d" % len(out[1]))
    chain = check("filter_chain", filter_chain,
                  "notch(cancel(notch(x,125,20.8),62.5),250,41.7)")
    check("轴名 x", lambda: chain[0] == "x" and "x")
    check("三步链", lambda: [o[0] for o in chain[1]] ==
          ["notch", "cancel", "notch"] and 3)
    proc = check("按链滤波", energy_envelope, x, fs=416.0, smooth=25.0,
                 chain=chain[1])
    check("滤波后长度不变", lambda: len(proc[0]) == len(x) and "ok")
    sg = check("应变判据", strain_gate,
               np.concatenate([np.full(62, 2100.0), [2101.0, 3500.0]]))
    check("识别出台阶", lambda: bool(sg["ok"]) and "ok")

    def _base_then_notch():
        """先去基线再陷波：baseline 开头留的空位不能把整条结果撒成 NaN。"""
        from analyzer.dsp.expr import eval_expr
        from analyzer.dsp.filters import _make_filters
        fs = 2000.0
        tt = np.arange(2000) / fs
        rng = np.random.default_rng(7)
        sig = (1234.5 + 2.0 * np.sin(2 * np.pi * 125 * tt)
               + rng.standard_normal(2000) * 0.5)
        env = {"az": sig, "fs": fs}
        env.update(_make_filters(fs))
        y = np.asarray(eval_expr("notch(baseline(az, 32), 125, 20.8333)",
                                 env), float)
        assert np.isfinite(y[31:]).all(), "后段被 NaN 污染"
        assert not np.isfinite(y[:31]).any(), "开头 31 点应保留 baseline 空位"
        w0 = 32
        w1 = w0 + 1600                    # 整 100 个 125 Hz 周期
        a0 = 2 * abs(np.mean(sig[w0:w1] * np.exp(-2j * np.pi * 125 * tt[w0:w1])))
        a1 = 2 * abs(np.mean(y[w0:w1] * np.exp(-2j * np.pi * 125 * tt[w0:w1])))
        assert a1 < a0 * 0.2, (a0, a1)
        return "有效 %d/%d，125Hz %.2f→%.2f" % (np.isfinite(y).sum(), y.size,
                                              a0, a1)

    check("先去基线再陷波", _base_then_notch)

    def _seg_bands():
        """选中段频段：只用选中点做谱、补零对齐整段网格，找 125/250 Hz 两段。"""
        from analyzer.dsp.spectrum import _segment_bands
        fs, n_full, m = 3332.0, 650, 120
        tt = np.arange(n_full) / fs
        sig = (5.0 + 2.0 * np.sin(2 * np.pi * 125 * tt)
               + 1.0 * np.sin(2 * np.pi * 250 * tt + 0.6))
        bs = _segment_bands(sig[100:100 + m], fs, n_full, "汉宁", "mean")
        assert len(bs) == 2, bs
        assert abs(bs[0]["f"] - 125) < 6 and abs(bs[1]["f"] - 250) < 6, bs
        assert bs[0]["share"] > 70 and bs[1]["share"] > 15, bs
        # 只有 125 Hz：不能再冒出 0 Hz 附近的假频带（窗加权去均值）
        one = _segment_bands(2.0 * np.sin(2 * np.pi * 125 * tt)[100:100 + m],
                             fs, n_full, "汉宁", "mean")
        assert len(one) == 1, one
        return "%.0f Hz %.0f%%, %.0f Hz %.0f%%" % (
            bs[0]["f"], bs[0]["share"], bs[1]["f"], bs[1]["share"])

    check("选中段频段识别", _seg_bands)

    def _formula_metrics():
        """统计新口径：只认计算页公式结果 y，前 95% / 后 5% 取幅值最大当噪声/信号。"""
        from analyzer.dsp.metrics import formula_metrics
        fs = 1000.0
        tt = np.arange(600) / fs
        rng = np.random.default_rng(3)
        sig = 2000.0 + rng.standard_normal(600) * 2.0
        sig[-30:] += 1000.0
        # 1) 恒等公式：没有任何额外差分/平方，直接是 |x| 的前 95% / 后 5%
        m = formula_metrics(sig, tt, fs, expr="az", axis="az")
        a = np.abs(sig)
        k = int(round(0.95 * a.size))
        assert abs(m["noise"] - a[:k].max()) < 1e-9, (m["noise"], a[:k].max())
        assert abs(m["peak"] - a[k:].max()) < 1e-9, (m["peak"], a[k:].max())
        assert abs(m["snr"] - a[k:].max() / a[:k].max()) < 1e-9
        # 2) 长度会变短的公式（diff）也按结果长度切
        m2 = formula_metrics(sig, tt, fs, expr="abs(diff(az))", axis="az")
        d = np.abs(np.diff(sig))
        k2 = int(round(0.95 * d.size))
        assert abs(m2["noise"] - d[:k2].max()) < 1e-9
        assert abs(m2["peak"] - d[k2:].max()) < 1e-9
        # 3) 带 NaN 的公式（baseline 开头空位）只用有值的点取最大
        m3 = formula_metrics(sig, tt, fs, expr="baseline(az, 32)", axis="az")
        assert np.isfinite(m3["noise"]) and np.isfinite(m3["snr"]), m3["noise"]
        # 4) 不给公式：默认只做陷波，不做差分平方（峰值不会冲到 1e5 量级）
        m4 = formula_metrics(sig, tt, fs, f0=125, q=20)
        assert np.isfinite(m4["snr"]) and m4["snr"] < 5, m4["snr"]
        # 5) 给了文件噪声（notch_noise）就只拿它当分母，信号仍是后 5% 最大值
        m5 = formula_metrics(sig, tt, fs, expr="az", axis="az",
                             noise_fixed=777.0)
        assert abs(m5["noise"] - 777.0) < 1e-9, m5["noise"]
        assert abs(m5["peak"] - a[k:].max()) < 1e-9
        assert abs(m5["snr"] - a[k:].max() / 777.0) < 1e-9
        return "恒等 %.0f / %.0f SNR %.2f" % (m["noise"], m["peak"], m["snr"])

    check("统计口径｜公式前95后5", _formula_metrics)

    cb = check("filter_chain 嵌套基线", filter_chain,
               "notch(baseline(az, 32), 125, 20.8333)")
    check("先 base 后 notch", lambda: cb[0] == "az"
          and [o[0] for o in cb[1]] == ["base", "notch"])

    def _auto_notch_scan():
        """自动频点陷波：按测点扫 3 个最强峰，各点生成自己的陷波公式。"""
        from analyzer.config import IMU_COL0, IMU_CHANNELS
        from analyzer.dsp.spectrum import (_amplitude_spectrum,
                                           _auto_notch_expr,
                                           _auto_notch_freqs)
        from analyzer.extras.calc import _scan_auto_notch
        fs, n = 1000.0, 650
        tt = np.arange(n) / fs
        x1 = (100.0 * np.sin(2 * np.pi * 40.0 * tt)
              + 60.0 * np.sin(2 * np.pi * 80.0 * tt)
              + 30.0 * np.sin(2 * np.pi * 120.0 * tt))
        x2 = (100.0 * np.sin(2 * np.pi * 60.0 * tt)
              + 60.0 * np.sin(2 * np.pi * 100.0 * tt)
              + 30.0 * np.sin(2 * np.pi * 140.0 * tt))
        f, amp = _amplitude_spectrum(x1, fs, "汉宁", "mean")
        fr = _auto_notch_freqs(f, amp, k=3)
        assert len(fr) == 3, fr
        for got, want in zip(fr, (40.0, 80.0, 120.0)):
            assert abs(got - want) < 2.1, fr

        class _StubLog:
            n_blocks = 4
            points = [{"point": 1, "x": 5.0, "y": 5.0},
                      {"point": 2, "x": 40.0, "y": 5.0}]
            meta = [dict(point=1), dict(point=1),
                    dict(point=2), dict(point=2)]
            def block_meta(self, i):
                return self.meta[i]
            def load_block(self, i):
                xx = x1 if self.meta[i]["point"] == 1 else x2
                imu = np.zeros((n, 8))
                imu[:, 1] = tt
                imu[:, IMU_COL0 + IMU_CHANNELS.index("az")] = xx
                return np.zeros((0, 3)), imu

        res = _scan_auto_notch(_StubLog(), "az", k=3)
        assert set(res) == {1, 2}, res.keys()
        assert len(res[1]["freqs"]) == 3, res[1]["freqs"]
        assert abs(res[2]["freqs"][0] - 60.0) < 2.1, res[2]["freqs"]
        e1 = _auto_notch_expr("az", res[1]["freqs"])
        e2 = _auto_notch_expr("az", res[2]["freqs"])
        assert e1 != e2, (e1, e2)
        assert e1.startswith("diff(square(baseline(notch(") \
            and e1.endswith(", 32, 64)))"), e1
        assert ", 1)" in e1, e1          # 因果固件同款陷波
        c, ops = filter_chain(e1)
        assert c == "az" and [o[0] for o in ops] == \
            ["notch", "notch", "notch", "base"], ops
        # 陷波带宽固定 8 Hz（±4 Hz）→ 每个频点的 Q = f / 8，不是统一的 5
        for kind, fq, par in ops:
            if kind == "notch":
                assert abs(par - fq / 8.0) < 1e-4, (fq, par)
        return "测点1 %s / 测点2 %s" % (
            ["%.1f" % v for v in res[1]["freqs"]],
            ["%.1f" % v for v in res[2]["freqs"]])

    check("自动频点陷波扫描", _auto_notch_scan)

    print("[3b] 双 IMU 流解析")
    import struct
    from analyzer.imu.protocol import (imu_parse_stream, IMU_USB_MAGIC,
                                       IMU_USB_MAGIC2)

    def _pkt(magic, count, t0, period, seed):
        b = bytearray(magic) + struct.pack("<HQI", count, t0, period)
        for i in range(count):
            b += struct.pack("<6h", seed + i, 0, 0, 10 + i, 0, 0)
        return bytes(b)

    def _dual_stream():
        """两颗交替发包 + 一个被切断的包，验证分流、独立序号和尾部保留。"""
        buf = bytearray()
        buf += _pkt(IMU_USB_MAGIC, 5, 1000000, 2403, 100)
        buf += _pkt(IMU_USB_MAGIC2, 4, 1000000, 2403, 900)
        buf += _pkt(IMU_USB_MAGIC, 5, 1000000 + 5 * 2403, 2403, 200)
        buf += _pkt(IMU_USB_MAGIC2, 4, 1000000 + 4 * 2403, 2403, 950)
        buf += _pkt(IMU_USB_MAGIC2, 4, 1000000 + 8 * 2403, 2403, 990)[:20]
        state = {}
        frames, rest, seq, drops = imu_parse_stream(buf, 0, state)
        s0 = [f for f in frames if f[5] == 0]
        s1 = [f for f in frames if f[5] == 1]
        assert len(s0) == 10 and len(s1) == 8, (len(s0), len(s1))
        assert [f[0] for f in s0] == list(range(10))        # 各自连续编号
        assert [f[0] for f in s1] == list(range(8))
        assert drops == 0 and len(rest) == 20               # 半个包留在尾部
        # 补全后接着解：第二颗序号必须从 8 接着走，不能重编
        rest = bytearray(rest) + _pkt(IMU_USB_MAGIC2, 4,
                                      1000000 + 8 * 2403, 2403, 990)[20:]
        f2, rest2, seq, d2 = imu_parse_stream(rest, seq, state)
        assert [f[0] for f in f2 if f[5] == 1] == [8, 9, 10, 11]
        assert d2 == 0 and not rest2
        return "IMU1 10 帧 / IMU2 8+4 帧，序号各自连续"

    def _legacy_stream():
        """只有 A5 5A 的旧固件：必须照常解析，且全部归到第一颗。"""
        frames, _r, _s, _d = imu_parse_stream(
            _pkt(IMU_USB_MAGIC, 3, 0, 2403, 1), 7, {})
        assert len(frames) == 3 and all(f[5] == 0 for f in frames)
        assert [f[0] for f in frames] == [7, 8, 9]
        return "旧固件单颗兼容"

    def _gap_drops():
        """第二颗时间戳断档：丢帧只算在第二颗头上。"""
        state, seq = {}, 0
        imu_parse_stream(_pkt(IMU_USB_MAGIC2, 4, 0, 2403, 1), seq, state)
        _f, _r, seq, drops = imu_parse_stream(
            _pkt(IMU_USB_MAGIC2, 4, 20 * 2403, 2403, 2), seq, state)
        assert drops == 16, drops     # 20 - 4 = 16 个周期的断档
        return "断档丢帧 %d" % drops

    check("双路分流 + 独立序号", _dual_stream)
    check("旧固件兼容", _legacy_stream)
    check("丢帧按颗统计", _gap_drops)

    print("[4] 开窗口并逐页签出图")
    root = tk.Tk()
    root.withdraw()
    win = check("AnalyzerWindow", app_mod.AnalyzerWindow, root, log_path)
    if win is None:
        print("\n窗口没起来，后续跳过")
        return 1

    errors = []
    root.report_callback_exception = lambda *a: errors.append(a)
    nb = win.nb
    tabs = [nb.tab(t, "text").strip() for t in nb.tabs()]
    counts = []
    for i, name in enumerate(tabs):
        t0 = time.time()
        nb.select(i)
        root.update()
        root.update_idletasks()
        n = count_widgets(win)
        counts.append((name, n, time.time() - t0))
        print("  %-6s 控件 %4d  %.2fs" % (name, n, time.time() - t0))

    def _stat_dblclick():
        """统计页分布表双击一行：跳到波形页看这一块，计算页也跟到同一条。"""
        by_name = {nb.tab(t, "text").strip(): t for t in nb.tabs()}
        nb.select(by_name["计算"])
        root.update()
        cp = getattr(win, "calc_panel", None)
        assert cp is not None, "计算页没建起来"
        cp.follow_var.set(False)            # 关掉自动刷新也必须跟着跳
        nb.select(by_name["统计"])
        root.update()
        win._stat_go(force=True)
        t_start = time.time()
        while getattr(win, "_stat_busy", False) and time.time() - t_start < 30:
            root.update()
            time.sleep(0.02)
        assert not win._stat_busy, "统计没算完"
        win._goto_point_pos(0)              # 先停在第一块，双击才看得出跳走
        root.update()
        win._stat_pick = (75.0, 145.0)      # 第三块（x=75）那个测点
        win._stat_pick_log = win.log
        # 这份合成日志的应变片台阶不满足判据，会整批被剔；切「全部记录」才能看表
        win.stat_scope_var.set("全部记录")
        win._stat_render()
        root.update()
        kids = win.stat_tree.get_children()
        assert kids, "分布表没有行"
        win.stat_tree.selection_set(kids[-1])
        win._stat_tree_activate()
        root.update()
        assert win.cur_idx == 2, "没跳到第三块：cur_idx=%s" % win.cur_idx
        assert str(nb.select()) == str(win.page_wave), "没切到波形页"
        assert "第 3/3 条" in win.pos_var.get(), win.pos_var.get()
        title = cp.ax.get_title()
        assert "测点 3/3" in title, "计算页没跟过去：" + title
        return "块 %d → %s" % (win.cur_idx + 1,
                               title.split("——")[-1].strip())

    check("统计表双击定位", _stat_dblclick)

    def _filt_after_baseline():
        """计算页：先 baseline 再点「应用滤波」，要套在基线外面而不是另起一行。"""
        by_name = {nb.tab(t, "text").strip(): t for t in nb.tabs()}
        nb.select(by_name["计算"])
        root.update()
        cp = getattr(win, "calc_panel", None)
        assert cp is not None, "计算页没建起来"
        cp.follow_var.set(False)
        cp.expr_text.delete("1.0", "end")
        cp.expr_text.insert("1.0", "baseline(az, 32)")
        cp.plot()
        root.update()
        for c, v in cp._filt_chans.items():
            v.set(c == "az")
        cp.filt_kind_var.set("陷波")
        cp.freq_var.set("125")
        cp._apply_filter()
        root.update()
        txt = cp.expr_text.get("1.0", "end").strip()
        assert txt == "notch(baseline(az, 32), 125, 20.8333)", txt
        y = cp._res[txt]
        assert np.isfinite(y).sum() == len(y) - 31, np.isfinite(y).sum()
        prm = win._parse_calc_expr()
        assert prm and prm["chain"] == [("base", 32.0, None),
                                        ("notch", 125.0, 20.8333)], prm
        cp.freq_var.set("62.5")            # 再加一路：不能把基线丢掉
        cp._apply_filter()
        root.update()
        txt2 = cp.expr_text.get("1.0", "end").strip()
        assert txt2.startswith(
            "notch(notch(baseline(az, 32), 125, 20.8333), 62.5,"), txt2
        cp._clear_filter()                 # 清除滤波：还原用户原来的基线行
        root.update()
        assert cp.expr_text.get("1.0", "end").strip() == "baseline(az, 32)"
        return txt2[:48]

    check("基线后应用滤波", _filt_after_baseline)

    def _stat_formula_sync():
        """计算页公式变了 → 统计页按新公式（结果 y 的 |前95%| / |后5%|）重算。"""
        from analyzer.config import IMU_CHANNELS, IMU_COL0
        from analyzer.dsp.metrics import formula_metrics
        from analyzer.dsp.spectrum import _estimate_fs
        by_name = {nb.tab(t, "text").strip(): t for t in nb.tabs()}
        nb.select(by_name["计算"])
        root.update()
        cp = win.calc_panel
        cp.expr_text.delete("1.0", "end")
        cp.expr_text.insert("1.0", "notch(az, 125, 20)")
        cp.plot()
        root.update()
        prm = win._parse_calc_expr()
        assert prm and prm["expr"] == "notch(az, 125, 20)" \
            and prm["ch"] == "az", prm
        nb.select(by_name["统计"])
        root.update()
        win._stat_go(force=True)
        t0 = time.time()
        while getattr(win, "_stat_busy", False) and time.time() - t0 < 30:
            root.update()
            time.sleep(0.02)
        assert not win._stat_busy, "统计没算完"
        assert win._stat_rows, "统计没结果"
        row = win._stat_rows[0]
        _s, imu = win.log.load_block(row["idx"])
        tt = imu[:, 1].astype(float)
        az = imu[:, IMU_COL0 + IMU_CHANNELS.index("az")].astype(float)
        mm = formula_metrics(az, tt, _estimate_fs(tt),
                             expr="notch(az, 125, 20)", axis="az",
                             noise_fixed=win.log.block_meta(row["idx"]).get("notch_noise"))
        got = row["m"]["az"]
        assert abs(got["noise"] - mm["noise"]) < 1e-6 * max(1.0, abs(mm["noise"])), (
            got["noise"], mm["noise"])
        assert abs(got["peak"] - mm["peak"]) < 1e-6 * max(1.0, abs(mm["peak"])), (
            got["peak"], mm["peak"])
        return "块 0 噪声 %.1f 峰 %.1f SNR %.2f" % (
            got["noise"], got["peak"], got["snr"])

    check("统计按计算页公式重算", _stat_formula_sync)

    def _auto_notch_gui():
        """自动频点陷波按钮：优先用文件记录的 3 个频点；统计按块计算。"""
        from analyzer.config import IMU_CHANNELS, IMU_COL0
        from analyzer.dsp.metrics import formula_metrics
        from analyzer.dsp.spectrum import _estimate_fs
        by_name = {nb.tab(t, "text").strip(): t for t in nb.tabs()}
        nb.select(by_name["计算"])
        root.update()
        cp = win.calc_panel
        cp.expr_text.delete("1.0", "end")
        cp.expr_text.insert("1.0", "diff(square(baseline(notch(az, 50, 5), 32)))")
        cp.plot()
        root.update()
        cp._auto_notch_click()
        root.update()
        st = cp._auto_notch
        assert st and st.get("log_id") == id(win.log), "没读出文件频点"
        assert st.get("src") == "file", st.get("src")
        exprs = st["exprs"]
        assert set(exprs) == {0, 1, 2}, exprs.keys()
        # 第 1 块的文件频点是 40/80/120 → Q = f/8 = 5/10/15；
        # 第 4 个参数 1 = 固件同款因果二阶陷波，baseline(..., 32, 64) = 64 窗取前 32 均值
        assert "notch(notch(notch(az, 40.0000, 5, 1), 80.0000, 10, 1), 120.0000, 15, 1)" \
            in exprs[0], exprs[0]
        assert "baseline(" in exprs[0] and ", 32, 64)))" in exprs[0], exprs[0]
        assert exprs[0] != exprs[1] != exprs[2], exprs
        cur_idx = win.cur_idx
        assert cp.expr_text.get("1.0", "end-1c").strip() == exprs[cur_idx], \
            cp.expr_text.get("1.0", "end")
        assert win._calc_prm.get("by_block") == exprs, "by_block 没同步"
        assert not (win._calc_prm or {}).get("by_point")
        # 文件带 notch_k=4.5 → 统计页 SNR 阈值自动切到 4.5
        assert win._log_notch_k() == 4.5, win._log_notch_k()
        assert abs(win._stat_threshold() - 4.5) < 1e-9, win._stat_threshold()
        # 切到另一块：表达式框跟着换成那一块的公式，状态还在
        win.cur_idx = 1
        cp.plot()
        root.update()
        assert cp._auto_notch is not None, "切块不该退出自适应"
        assert cp.expr_text.get("1.0", "end-1c").strip() == exprs[1]
        # 统计页：每块按自己文件记录频点的公式算
        nb.select(by_name["统计"])
        root.update()
        win._stat_go(force=True)
        t0 = time.time()
        while getattr(win, "_stat_busy", False) and time.time() - t0 < 30:
            root.update()
            time.sleep(0.02)
        assert not win._stat_busy and win._stat_rows, "统计没算完"
        row = next((r for r in win._stat_rows if r["idx"] == 1), None)
        assert row is not None
        _s, imu = win.log.load_block(row["idx"])
        tt = imu[:, 1].astype(float)
        az = imu[:, IMU_COL0 + IMU_CHANNELS.index("az")].astype(float)
        mm = formula_metrics(az, tt, _estimate_fs(tt),
                             expr=exprs[1], axis="az",
                             noise_fixed=win.log.block_meta(row["idx"]).get("notch_noise"))
        got = row["m"]["az"]
        assert abs(got["noise"] - mm["noise"]) < 1e-6 * max(1.0, abs(mm["noise"])), \
            (got["noise"], mm["noise"])
        # 噪声必须是文件记录的 notch_noise（不是前 95% 算出来的）
        assert got["noise"] == win.log.block_meta(row["idx"]).get("notch_noise")
        assert abs(got["peak"] - mm["peak"]) < 1e-6 * max(1.0, abs(mm["peak"]))
        ftxt = win.stat_formula.cget("text")
        assert "自动频点陷波" in ftxt and "文件记录" in ftxt, ftxt
        # 状态丢了（同一个文件重新打开 → 日志对象换了）也要能按文件频点重建，
        # 继续按块算，而不是悄悄退回「所有块共用这一条公式」
        cp._auto_notch["log_key"] = ("/other/file.log", 999)
        cp._auto_notch["log_id"] = 1
        assert cp.get_auto_notch() is not None, "状态失效后应按表达式框重建"
        assert set(cp._auto_notch["exprs"]) == {0, 1, 2}
        assert win._stat_params().get("by_block") == cp._auto_notch["exprs"], \
            "统计口径没恢复到按块"
        # 手动改表达式框 → 退出自适应，by_block 清掉
        win.cur_idx = 0
        cp.expr_text.delete("1.0", "end")
        cp.expr_text.insert("1.0", "notch(az, 50, 5)")
        cp.plot()
        root.update()
        assert cp._auto_notch is None, "手改表达式应退出自适应"
        assert not (win._calc_prm or {}).get("by_block")
        assert not (win._stat_params() or {}).get("by_block")
        t0 = time.time()                   # 退回单一公式口径后的重算也等它跑完
        while getattr(win, "_stat_busy", False) and time.time() - t0 < 30:
            root.update()
            time.sleep(0.02)
        assert not win._stat_busy
        # 退回单一公式时公式栏必须明说，不能让成功率悄悄掉几格
        assert "⚠" in win.stat_formula.cget("text"), \
            win.stat_formula.cget("text")
        return "块 2 公式 %s" % (exprs[1][:44] + "…")

    check("自动频点陷波（文件频点）", _auto_notch_gui)

    def _filter_calc_sync():
        """筛选页：默认用「计算」页公式当判据曲线，改公式自动重扫，报告同步。"""
        from analyzer.config import IMU_CHANNELS, IMU_COL0
        from analyzer.dsp.judge import (
            CALC_CHANNEL_NAME, CALC_SYNC_LABEL, CalcFormula, JudgeConfig,
            JudgeError, RouteCurve, analyze_curve, classify_blocks,
            classify_curve, eval_curve, evaluate_blocks_calc, expr_axes,
        )
        from analyzer.dsp.metrics import _eval_formula
        from analyzer.dsp.spectrum import _estimate_fs
        by_name = {nb.tab(t, "text").strip(): t for t in nb.tabs()}

        # ---- 判据：拐点 / 拐角 / 单调比 / 三区间计数 / 分类优先级 ----
        good = np.array([0.0] * 60 + [0.1, 0.3, 0.6, 1.0])
        mg = analyze_curve(good, 0.2, 5.0, "knee", 8)
        assert mg.ok and mg.peak_idx == 63 and mg.mono == 1.0, (mg.peak_idx, mg.mono)
        assert mg.angle >= 75.0, mg.angle
        assert mg.count("all", 1) == int((good > 0.2).sum())
        assert mg.count("all", 2) == int((good > 5.0).sum())
        assert mg.count("knee", 1) == int((good[mg.knee:] > 0.2).sum())
        assert mg.count("tail", 2) == int((good[-8:] > 5.0).sum())
        cfg = JudgeConfig(threshold20=0.2, threshold30=5.0,
                          count20_min=5, count30_min=2)
        assert classify_curve(mg, cfg) == "良好"
        ramp = np.linspace(0, 1, 64)
        mr = analyze_curve(ramp, 0.2, 0.8, "all", 8)
        assert mr.ok and mr.angle < 1.0, mr.angle
        assert classify_curve(mr, cfg) == "误触发", classify_curve(mr, cfg)
        # 阈值一 5（超 0 个）→ 不算误触发；阈值二 5（超 0 个 < 2）→ 不好
        cfg_bad = JudgeConfig(threshold20=5.0, threshold30=5.0,
                              count20_min=5, count30_min=2)
        mrb = analyze_curve(ramp, 5.0, 5.0, "knee", 8)
        assert classify_curve(mrb, cfg_bad) == "不好", classify_curve(mrb, cfg_bad)
        # 两个条件同时成立（超阈值一 >5 个、超阈值二 <2 个）→ 误触发优先
        mb = analyze_curve(ramp, 0.2, 2.0, "knee", 8)
        cfg_pre = JudgeConfig(threshold20=0.2, threshold30=2.0,
                              count20_min=5, count30_min=2)
        assert classify_curve(mb, cfg_pre) == "误触发"
        # 回退链：第一路误触发，锁住不救（默认）；不锁就退到第二路良好
        r1 = RouteCurve(name="r1", expr="ramp", curve=ramp)
        r2 = RouteCurve(name="r2", expr="good", curve=good)
        res_l, _u = classify_blocks([[r1, r2]], cfg, True)
        assert res_l[0].label == "误触发" and res_l[0].channel == "r1"
        res_u, _u = classify_blocks([[r1, r2]], cfg, False)
        assert res_u[0].label == "良好" and res_u[0].channel == "r2"

        # ---- 表达式引擎（参考脚本口径）：^ 乘方 / 简写 / j_raw / 空表达式 ----
        assert expr_axes("sma(diff(az)^2, 2)") == {"accel_z"}
        assert expr_axes("j_raw(accel_y)") == {"accel_y"}
        z = np.round(np.linspace(-500, 1500, 200))     # j_raw 要 16 位整数计数
        chans = {"accel_z": z, "az": z, "gyro_z": np.zeros(200),
                 "accel_x": z, "ax": z, "accel_y": -z, "ay": -z}
        a = eval_curve("(accel_z - halfmean(accel_z))^2", chans, tail=64)
        b = eval_curve("(az - halfmean(az))**2", chans, tail=64)
        assert a.size == 64 and np.allclose(a, b)
        assert np.all(np.isfinite(eval_curve("j_raw(az)", chans, tail=64)))
        assert np.all(np.isfinite(eval_curve("envelope(ax, ay, az)", chans, tail=64)))
        try:
            eval_curve("   ", chans, tail=64)
            raise AssertionError("空表达式应报 JudgeError")
        except JudgeError:
            pass

        # ---- 计算页公式求值：整块求值取末尾 tail 点；按块公式表 ----
        _st, imu = win.log.load_block(0)
        t = imu[:, 1].astype(float)
        fs = _estimate_fs(t)
        data = {ch: imu[:, IMU_COL0 + k] for k, ch in enumerate(IMU_CHANNELS)}
        spec0 = CalcFormula(expr="square(az)", ch="az")
        rr0 = evaluate_blocks_calc(win.log, spec0, 32)
        az0 = data["az"]
        assert len(rr0) == win.log.n_blocks
        assert np.allclose(rr0[0][0].curve, (az0 ** 2)[-32:]), "和整块公式结果不一致"
        spec_b = CalcFormula(expr="abs(diff(az))", ch="az", by_block={0: "square(az)"})
        rrb = evaluate_blocks_calc(win.log, spec_b, 32)
        assert rrb[0][0].expr == "square(az)" and rrb[1][0].expr == "abs(diff(az))"
        assert rrb[0][0].curve.size == 32 and rrb[1][0].curve.size == 32

        # 计算页自动频点公式 diff(square(baseline(az, 32, 64)))：baseline 开头
        # 63 点是 NaN（计算页正常现象，统计按有限点取、图跳过），不能整条判死；
        # 判据只看末尾 tail 点，窗口里有有限值就插值补齐照常评。
        spec_nan = CalcFormula(expr="diff(square(baseline(az, 32, 64)))", ch="az")
        rrn = evaluate_blocks_calc(win.log, spec_nan, 64)
        assert all(not rc[0].error for rc in rrn), [rc[0].error for rc in rrn]
        assert all(rc[0].curve.size == 64 and np.all(np.isfinite(rc[0].curve))
                   for rc in rrn), [rc[0].curve.size for rc in rrn]
        # 末尾窗口里有限点不足 8 个才判不了（整条结果都是 inf/nan）
        spec_bad = CalcFormula(expr="az / (idx - idx)", ch="az")
        rrb2 = evaluate_blocks_calc(win.log, spec_bad, 64)
        assert "末尾 64 点" in rrb2[0][0].error and "inf/nan" in rrb2[0][0].error, \
            rrb2[0][0].error
        assert rrb2[0][0].error and rrb2[0][0].curve.size == 0

        # ---- 界面：默认「计算页公式 (同步)」= 计算页当前公式 ----
        nb.select(by_name["计算"])
        root.update()
        cp = win.calc_panel
        assert cp is not None
        cp.expr_text.delete("1.0", "end")
        cp.expr_text.insert("1.0", "notch(az, 125, 20)")
        cp.plot()
        root.update()
        nb.select(by_name["筛选"])
        root.update()
        fp = getattr(win, "filter_panel", None)
        assert fp is not None, "筛选页没建起来"
        assert fp.curve_var.get() == CALC_SYNC_LABEL, fp.curve_var.get()
        assert fp.expr_var.get() == "notch(az, 125, 20)", fp.expr_var.get()
        assert len(fp.results) == win.log.n_blocks == 3, len(fp.results)
        assert all(r.channel == CALC_CHANNEL_NAME for r in fp.results)
        assert all(r.curve.size == 64 for r in fp.results)
        y = np.atleast_1d(np.asarray(_eval_formula(
            "notch(az, 125, 20)", x=data["az"], axis="az", data=data,
            t=t, fs=fs), dtype=float)).ravel()
        assert np.allclose(fp._routes[0][0].curve, y[-64:]), \
            "判据曲线不是计算页公式在整块上求值的末尾 64 点"
        assert "计算页公式" in fp.sum_var.get(), fp.sum_var.get()
        assert fp.tree.item(fp.tree.get_children()[0], "values")[4] == "计算页公式"

        # 尾段点数改了要重扫（等价于 180ms 后的 _scan_now）
        fp.tail_var.set("32")
        fp._on_scan_param()
        if fp._job_scan is not None:
            fp.after_cancel(fp._job_scan)
            fp._job_scan = None
        fp.scan(force=False)
        assert all(rc[0].curve.size == 32 for rc in fp._routes), \
            [rc[0].curve.size for rc in fp._routes]

        # ---- 计算页改公式 → 回到筛选页自动重扫 ----
        nb.select(by_name["计算"])
        root.update()
        cp.expr_text.delete("1.0", "end")
        cp.expr_text.insert("1.0", "square(diff(az))")
        root.update()
        nb.select(by_name["筛选"])
        root.update()
        assert fp.curve_var.get() == CALC_SYNC_LABEL
        assert fp.expr_var.get() == "square(diff(az))", fp.expr_var.get()
        assert fp.results and all(r.expr == "square(diff(az))" for r in fp.results)

        # ---- 预设公式仍可选（参考脚本口径），再切回计算页公式 ----
        fp.curve_var.set("accel_z 平方 (默认)")
        fp._on_curve_selected()
        root.update()
        assert fp.expr_var.get() == "(accel_z - halfmean(accel_z))^2"
        assert all(r.expr == "(accel_z - halfmean(accel_z))^2" for r in fp.results)
        fp.curve_var.set(CALC_SYNC_LABEL)
        fp._on_curve_selected()
        root.update()
        assert fp.expr_var.get() == "square(diff(az))", fp.expr_var.get()
        assert all(r.expr == "square(diff(az))" for r in fp.results)

        # ---- 报告：report_data 与筛选页同一口径；导出 HTML 含公式 / 分类 / 作者 ----
        dat = fp.report_data()
        assert dat and dat["n"] == 3 and dat["formula"] == "square(diff(az))", dat
        assert dat["calc_mode"] and len(dat["classes"]) == 4
        assert len(dat["rows"]) == 3 and len(dat["params"]) >= 6
        import analyzer.extras.stat as _stat_mod
        out = os.path.join(tmp, "filter_report.html")
        saved = (_stat_mod.filedialog.asksaveasfilename,
                 _stat_mod.messagebox.askyesno,
                 _stat_mod.messagebox.showinfo)
        _stat_mod.filedialog.asksaveasfilename = lambda **kw: out
        _stat_mod.messagebox.askyesno = lambda *a, **k: False
        _stat_mod.messagebox.showinfo = lambda *a, **k: None
        try:
            win._export_report()
        finally:
            (_stat_mod.filedialog.asksaveasfilename,
             _stat_mod.messagebox.askyesno,
             _stat_mod.messagebox.showinfo) = saved
        assert os.path.exists(out), "筛选页报告没生成"
        html_txt = open(out, encoding="utf-8").read()
        assert "筛选 · 波形评价" in html_txt and "square(diff(az))" in html_txt, \
            "报告没同步计算页公式"
        assert "作者：周晓伟" in html_txt, "报告缺作者署名"
        assert "分类统计" in html_txt and "逐块结果" in html_txt
        return "计算页公式 %s · 3 块 · 报告 %d KB" % (
            "square(diff(az))", len(html_txt) // 1024)

    check("筛选页·计算页公式同步", _filter_calc_sync)

    def _spec_bands():
        """频谱页：框选不改 N/df，只多出色带标出选中段频段。"""
        by_name = {nb.tab(t, "text").strip(): t for t in nb.tabs()}
        nb.select(by_name["频谱"])
        root.update()
        sp = getattr(win, "spec_panel", None)
        assert sp is not None, "频谱页没建起来"
        for k, _lab, v in sp._chans:
            v.set(k == "az")
        win.sel_time = None
        sp.sel_only_var.set(False)
        sp.plot()
        root.update()
        n0, df0 = sp._res.get("_n"), sp._res.get("_df")
        assert n0 == 200, n0
        imu = win.log.load_block(win.cur_idx)[1]
        win.sel_time = (float(imu[50, 1]), float(imu[99, 1]))
        sp.sel_only_var.set(True)
        sp.plot()
        root.update()
        assert sp._res.get("_n") == n0 and sp._res.get("_df") == df0, (
            sp._res.get("_n"), sp._res.get("_df"))
        assert list(sp._sel_segs.values())[0][0].size == 50, sp._sel_segs
        assert list(sp._sel_segs.values())[0][1] == n0
        bands_n = sum(len(v) for v in sp._sel_bands.values())
        spans = len(sp.fig.axes[0].patches)
        assert bands_n >= 1 and spans == bands_n, (bands_n, spans)
        assert "选中段频段" in sp.info_text.get("1.0", "end")
        win.sel_time = None
        sp.sel_only_var.set(False)
        sp.plot()
        root.update()
        assert not sp._sel_bands and sp._res.get("_n") == n0
        return "%d 点/df %.2f 不变，标出 %d 段" % (n0, df0, bands_n)

    check("频谱选中段频段", _spec_bands)

    def _yraw_gui():
        """打开逐帧加速度 CSV：只有 ay 通道、一帧一块、采样率 2000 Hz 贯通各页。"""
        from analyzer.dsp.metrics import formula_metrics
        from analyzer.dsp.spectrum import _estimate_fs
        by_name = {nb.tab(t, "text").strip(): t for t in nb.tabs()}
        win.open_path(yraw_path)
        root.update()
        assert getattr(win.log, "fmt", "") == "yraw_csv", win.log
        assert list(win._avail_imu) == ["ay"], win._avail_imu
        assert not win._has_strain
        assert abs(float(win.log.fs) - 2000.0) < 1e-6, win.log.fs
        assert "2000.0 Hz" in win.file_var.get(), win.file_var.get()
        assert "帧" in win.pos_var.get(), win.pos_var.get()
        # 计算页：缺 az 时默认表达式自动退回本文件唯一有的 ay，fs 自动估成 2000
        nb.select(by_name["计算"])
        root.update()
        cp = win.calc_panel
        txt = cp.expr_text.get("1.0", "end-1c").strip()
        assert txt == "ay", txt
        assert abs(float(cp.fs_var.get()) - 2000.0) < 0.01, cp.fs_var.get()
        cp.plot()
        root.update()
        # 统计页：按当前公式算，每帧 fs = 2000，信号/噪声与公式结果一致
        nb.select(by_name["统计"])
        root.update()
        win._stat_go(force=True)
        t0 = time.time()
        while getattr(win, "_stat_busy", False) and time.time() - t0 < 30:
            root.update()
            time.sleep(0.02)
        assert not win._stat_busy and win._stat_rows, "统计没算完"
        row = win._stat_rows[0]
        assert abs(float(row["fs"]) - 2000.0) < 1e-6, row["fs"]
        _s, imu = win.log.load_block(row["idx"])
        tt = imu[:, 1].astype(float)
        ay = imu[:, 3].astype(float)
        mm = formula_metrics(ay, tt, _estimate_fs(tt), expr="ay", axis="ay")
        got = row["m"]["ay"]
        assert abs(got["noise"] - mm["noise"]) < 1e-6 * max(1.0, abs(mm["noise"]))
        assert abs(got["peak"] - mm["peak"]) < 1e-6 * max(1.0, abs(mm["peak"]))
        return "3 帧 × 400 点 · ay 一路 · fs %.0f Hz · SNR %.2f" % (
            row["fs"], got["snr"])

    check("逐帧加速度 CSV 界面贯通", _yraw_gui)

    print("[5] 汇总")
    figs = [o for o in gc.get_objects()
            if o.__class__.__name__ == "Figure"]
    axes = sum(len(f.axes) for f in figs)
    lines = sum(len(ax.lines) for f in figs for ax in f.axes)
    print("  页签 %d 个，Figure %d 个，Axes %d 个，曲线 %d 条" %
          (len(tabs), len(figs), axes, lines))
    if errors:
        FAILS.append("回调异常")
        print("  FAIL 回调异常 %d 次" % len(errors))
        for e in errors[:3]:
            traceback.print_exception(*e)
    if len(tabs) != 11:
        FAILS.append("页签数")
        print("  FAIL 页签数应为 11，实际 %d" % len(tabs))
    if figs == 0:
        FAILS.append("出图")
        print("  FAIL 一张图都没画出来")

    win.destroy()
    root.destroy()

    print("[6] 实时页：频谱视图 + 心跳")
    from analyzer.extras.live import ImuLivePanel
    from analyzer.imu.sources import ImuHeartbeat

    def _spectrum_view():
        """灌一段 50 Hz 正弦，切到频谱视图：主峰必须落在 50 Hz 附近。"""
        r = tk.Tk()
        r.withdraw()
        try:
            p = ImuLivePanel(r)
            p.collecting = True
            rate, n = 416.0, 4096
            ts = (np.arange(n) / rate * 1e6).astype(np.int64)
            acc = [(int(1000 * np.sin(2 * np.pi * 50 * i / rate)), 0, 0)
                   for i in range(n)]
            p._sink([(i & 0xFFFF, int(ts[i]), acc[i], (0, 0, 0), 0, 0)
                     for i in range(n)], 0)
            p._redraw()
            assert p.axes[("ax", 0)].get_xlim()[1] == 0.0   # 波形：横轴到 0
            p._set_view("频谱")
            p._redraw()
            x, y = p.lines[("ax", 0)].get_data()
            assert x.size, "频谱没画出曲线"
            j = int(np.argmax(y))
            assert abs(float(x[j]) - 50.0) < 2.0, float(x[j])
            assert p.axes[("ax", 0)].get_ylim()[0] == 0.0   # 幅值从 0 起
            p._set_view("波形")
            p._redraw()
            assert p.axes[("ax", 0)].get_xlim()[1] == 0.0   # 切回来要恢复
            p.shutdown()
            return "主峰 %.1f Hz，幅值 %.3f g" % (float(x[j]), float(y[j]))
        finally:
            r.destroy()

    def _dual_layout():
        """双 IMU 布局：分屏 12 格 / 叠加 6 格，切换后曲线和标题都得跟着换。"""
        r = tk.Tk()
        r.withdraw()
        try:
            p = ImuLivePanel(r)
            p.collecting = True
            rate, n = 416.0, 2048
            ts = (np.arange(n) / rate * 1e6).astype(np.int64)
            frames = []
            for i in range(n):
                frames.append((i & 0xFFFF, int(ts[i]),
                               (int(1000 * np.sin(2 * np.pi * 50 * i / rate)), 0, 0),
                               (0, 0, 0), 0, 0))
                frames.append((i & 0xFFFF, int(ts[i]),
                               (int(500 * np.sin(2 * np.pi * 120 * i / rate)), 0, 0),
                               (0, 0, 0), 0, 1))
            p._sink(frames, 0)
            p._redraw()

            # 分屏：6 通道 × 2 颗 = 12 格，同通道两格左右相邻
            assert len(p._slots) == 12, len(p._slots)
            assert len(p.cells) == 12, len(p.cells)
            a0 = p.axes[("ax", 0)].get_position()
            a1 = p.axes[("ax", 1)].get_position()
            assert abs(a0.y0 - a1.y0) < 1e-6, "同通道两格没排在同一行"
            assert a1.x0 > a0.x0, "通道一没在左、通道二没在右"
            t0 = p._title_lbls[("ax", 0)].cget("text")
            t1 = p._title_lbls[("ax", 1)].cget("text")
            assert "通道一" in t0 and "通道二" not in t0, t0
            assert "通道二" in t1 and "通道一" not in t1, t1

            # 叠加：6 格，每格两条线，标题两行
            p.layout_mode.set("叠加")
            p._on_layout()
            assert len(p._slots) == 6, len(p._slots)
            assert len(p.cells) == 12, len(p.cells)
            p._redraw()
            assert p.axes[("ax", 0)] is p.axes[("ax", 1)], "叠加时两颗没共用一格"
            tt = p._title_lbls[("ax", (0, 1))].cget("text")
            assert "通道一" in tt and "通道二" in tt and "\n" in tt, tt
            # 两颗的线色必须不同（颜色表示「哪颗」）
            assert (p.lines[("ax", 0)].get_color()
                    != p.lines[("ax", 1)].get_color())

            p.layout_mode.set("分屏")
            p._on_layout()
            assert len(p._slots) == 12, len(p._slots)
            p.shutdown()
            return "分屏 12 格 / 叠加 6 格，标题与配色都对"
        finally:
            r.destroy()

    def _filters():
        """通道 / 轴过滤：格子数要跟着变，全不勾按全选处理。"""
        r = tk.Tk()
        r.withdraw()
        try:
            p = ImuLivePanel(r)
            p.collecting = True
            rate, n = 416.0, 1024
            ts = (np.arange(n) / rate * 1e6).astype(np.int64)
            p._sink([(i & 0xFFFF, int(ts[i]), (100, 0, 0), (0, 0, 0), 0, 0)
                     for i in range(n)], 0)
            p._redraw()

            p.sensor_sel.set("通道一")
            p._on_layout()
            assert len(p.cells) == 6, len(p.cells)
            assert all(k[1] == 0 for k in p.cells), p.cells
            p._redraw()

            p.sensor_sel.set("全部")
            for ch in ("ay", "az", "gx", "gy", "gz"):
                p.axis_vars[ch].set(False)
            p._on_axis_menu()
            assert [k[0] for k in p.cells] == ["ax", "ax"], p.cells
            assert "AX" in p._axis_btn_text(), p._axis_btn_text()
            p._redraw()                          # 单轴也要能画出来

            for v in p.axis_vars.values():
                v.set(False)                      # 一个都不勾
            p._on_axis_menu()
            assert len(p.cells) == 12, len(p.cells)   # 退回全选，不留空图
            p._axes_all()
            assert len(p.cells) == 12, len(p.cells)
            p.shutdown()
            return "单通道 6 格 / 单轴 2 格 / 全不勾退回 12 格"
        finally:
            r.destroy()

    def _single_sensor_fallback():
        """只接了一颗：通道二的格子要留着，标题标「（未接）」，不能让布局跳变。"""
        r = tk.Tk()
        r.withdraw()
        try:
            p = ImuLivePanel(r)
            p.collecting = True
            rate, n = 416.0, 1024
            ts = (np.arange(n) / rate * 1e6).astype(np.int64)
            p._sink([(i & 0xFFFF, int(ts[i]), (100, 0, 0), (0, 0, 0), 0, 0)
                     for i in range(n)], 0)
            p._redraw()
            assert len(p._slots) == 12, len(p._slots)
            t1 = p._title_lbls[("ax", 1)].cget("text")
            assert "未接" in t1, t1
            x, y = p.lines[("ax", 1)].get_data()
            assert x.size == 0, "没接的传感器不该有曲线"
            p.shutdown()
            return "通道二标「未接」，格子保留"
        finally:
            r.destroy()

    def _heartbeat():
        """心跳线程：按间隔写 ping，stop 后必须退出。"""
        class _Link:
            def __init__(self):
                self.writes = []

            def write(self, data):
                self.writes.append(data)

        link = _Link()
        hb = ImuHeartbeat(link, interval=0.2)
        hb.start()
        time.sleep(0.7)
        hb.stop()
        hb.join(1.0)
        assert not hb.is_alive(), "心跳线程没退出"
        assert link.writes and all(w == b"ping\r\n" for w in link.writes)
        assert 2 <= len(link.writes) <= 5, len(link.writes)
        return "%.1f s 内发了 %d 次 ping" % (0.7, len(link.writes))

    def _heartbeat_no_deadlock():
        """心跳不能和 link 自带的写锁死锁。

        真串口（ImuRawSerial / imu_open_serial）的 write 内部就会拿 _wb_lock。
        心跳要是自己再套一层同一把锁，threading.Lock 不可重入 → 第一次发送就
        死锁，写锁被永久占住，主线程所有命令都发不出去（界面「一连接就卡死」）。
        """
        import threading

        class _SelfLockingLink:
            def __init__(self):
                self.writes = []
                self._wb_lock = threading.Lock()

            def write(self, data):
                with self._wb_lock:          # 和真串口一样：write 自己加锁
                    self.writes.append(data)

        link = _SelfLockingLink()
        hb = ImuHeartbeat(link, interval=0.2)
        hb.start()
        time.sleep(0.7)
        hb.stop()
        hb.join(1.0)
        assert not hb.is_alive(), "心跳线程死锁了（没退出）"
        assert 2 <= len(link.writes) <= 5, len(link.writes)
        # 主线程现在还能拿到写锁发命令
        got = link._wb_lock.acquire(timeout=1.0)
        assert got, "写锁被心跳线程占死，主线程发不出命令"
        link._wb_lock.release()
        return "心跳 %d 次，主线程仍能拿到写锁" % len(link.writes)

    check("频谱视图", _spectrum_view)
    check("双 IMU 布局", _dual_layout)
    check("通道/轴过滤", _filters)
    check("单颗降级", _single_sensor_fallback)
    check("上位机心跳", _heartbeat)
    check("心跳不死锁", _heartbeat_no_deadlock)

    print()
    if FAILS:
        print("失败 %d 项：%s" % (len(FAILS), "、".join(FAILS)))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
