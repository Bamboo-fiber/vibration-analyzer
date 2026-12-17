# -*- coding: utf-8 -*-
"""定位异常：IMU1 的 11.86 g 尖峰是真实冲击还是坏样本？丢帧丢在哪一环？

用法：
    .venv\\Scripts\\python.exe tests\\spike_diag.py [串口=COM5] [秒数=12]

做的事：
  1. 采集时记录每个包头（t0 / count / period）和固件 status；
  2. 找出偏离均值最远的样本，打印它前后的原始值，判断是孤立坏点还是真实冲击；
  3. 把丢帧定位到具体是哪个包、哪颗传感器、当时固件计数是多少。
"""
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from analyzer.imu.device import IMU_ACCEL_LSB_MG, IMU_GYRO_LSB_MDPS
from analyzer.imu.protocol import IMU_USB_HDR_SIZE, imu_parse_stream
from analyzer.imu.sources import imu_open_serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM5"
DUR = float(sys.argv[2]) if len(sys.argv) > 2 else 12.0

RE_ODR = re.compile(rb"CFG\s+odr=(\d+)\s+accfs=(\d+)\s+gyrfs=(\d+)")
RE_IMU = re.compile(rb"IMU(\d)\s+Samples=(\d+)")
RE_DROP = re.compile(rb"IMU(\d).*?USB=\w+\(drop=(\d+)\)")
RE_OVR = re.compile(rb"IMU(\d).*?FIFO_OVR=(\d+)")


def ask(link, cmd, wait=0.8, want=b"Samples="):
    link.write((cmd + "\r\n").encode())
    buf = bytearray()
    end = time.time() + wait
    while time.time() < end:
        c = link.read(8192)
        if c:
            buf.extend(c)
            if want in buf:
                t2 = time.time() + 0.12
                while time.time() < t2:
                    c2 = link.read(8192)
                    if c2:
                        buf.extend(c2)
                break
        else:
            time.sleep(0.01)
    return bytes(buf)


def drain(link):
    try:
        while link.read(1 << 20):
            pass
    except Exception:                                   # noqa: BLE001
        pass


def main():
    link = imu_open_serial(PORT, 921600)
    if getattr(link, "error", None):
        print("!! 串口打开失败：%s" % link.error)
        return 2

    link.write(b"stream usb off\r\n")
    time.sleep(0.3)
    drain(link)

    cfg = ask(link, "cfg", want=b"CFG ")
    m = RE_ODR.search(cfg)
    odr, afs, gfs = (int(m.group(i)) for i in (1, 2, 3)) if m else (3332, 16, 2000)
    asc = IMU_ACCEL_LSB_MG.get(afs, 0.488) / 1000.0
    gsc = IMU_GYRO_LSB_MDPS.get(gfs, 70.0) / 1000.0
    print("ODR=%d Hz，量程 %dg / %ddps（加速度 %.3f mg/LSB，陀螺 %.2f mdps/LSB）"
          % (odr, afs, gfs, IMU_ACCEL_LSB_MG.get(afs, 0.488),
             IMU_GYRO_LSB_MDPS.get(gfs, 70.0)))
    print("  满量程原始值：加速度 ±32767 → ±%.1f g，陀螺 ±32767 → ±%.0f °/s"
          % (32767 * asc, 32767 * gsc))
    print()

    print(">>> 采集 %.0f 秒，请照常摇晃 <<<" % DUR)
    link.write(b"stream usb on\r\n")
    time.sleep(0.3)
    drain(link)

    seq, state = 0, {}
    buf = bytearray()
    # 每颗传感器保留全部原始样本（12 秒 × 3332 Hz ≈ 4 万点，内存足够）
    raw = {0: [], 1: []}
    drops_total = 0
    t0 = time.time()
    last_rx = t0

    while time.time() - t0 < DUR:
        c = link.read(65536)
        if not c:
            time.sleep(0.005)
            continue
        last_rx = time.time()
        buf.extend(c)
        frames, rest, seq, dr = imu_parse_stream(buf, seq, state)
        buf = bytearray(rest)
        drops_total += dr
        for f in frames:
            raw[f[5]].append((f[0], f[1], f[2], f[3]))

    link.write(b"stream usb off\r\n")
    time.sleep(0.3)
    drain(link)
    st = ask(link, "status")
    link.close()

    print()
    print("=" * 70)
    print("  分析")
    print("=" * 70)
    print("按 t0 丢帧总数：%d" % drops_total)
    for i, v in RE_IMU.findall(st):
        print("  固件 IMU%s Samples=%s" % (i.decode(), v.decode()))
    for i, v in RE_DROP.findall(st):
        print("  固件 IMU%s usb_drop=%s" % (i.decode(), v.decode()))
    for i, v in RE_OVR.findall(st):
        print("  固件 IMU%s FIFO_OVR=%s" % (i.decode(), v.decode()))

    for s in (0, 1):
        rows = raw[s]
        print()
        print("-" * 70)
        print("IMU%d：%d 帧" % (s, len(rows)))
        if not rows:
            continue
        seqs = np.array([r[0] for r in rows])
        ts = np.array([r[1] for r in rows])
        acc = np.array([r[2] for r in rows], dtype=np.float64) * asc
        gyr = np.array([r[3] for r in rows], dtype=np.float64) * gsc
        amag = np.abs(acc).sum(axis=1)
        gmag = np.abs(gyr).sum(axis=1)

        print("  加速度 |x|+|y|+|z|：均值 %.2f g，99.9%% 分位 %.2f g，最大 %.2f g"
              % (amag.mean(), np.percentile(amag, 99.9), amag.max()))
        print("  角速度 |x|+|y|+|z|：均值 %.1f °/s，99.9%% 分位 %.1f °/s，最大 %.1f °/s"
              % (gmag.mean(), np.percentile(gmag, 99.9), gmag.max()))

        # 最大值处的前后样本：孤立坏点的前后是平静的，真实冲击前后也在动
        k = int(np.argmax(amag))
        lo, hi = max(0, k - 3), min(len(rows), k + 4)
        print("  最大加速度出现在第 %d 帧（总 %d），前后 7 个样本的 |a|（g）："
              % (k, len(rows)))
        print("    " + "  ".join("%.2f" % v for v in amag[lo:hi]))
        print("  同一位置的 |g|（°/s）：")
        print("    " + "  ".join("%.0f" % v for v in gmag[lo:hi]))
        print("  原始 int16（ax ay az / gx gy gz）：")
        for j in range(lo, hi):
            a = rows[j][2]
            g = rows[j][3]
            mark = "  <-- 最大" if j == k else ""
            print("    #%d  a=(%6d %6d %6d)  g=(%6d %6d %6d)%s"
                  % (j, a[0], a[1], a[2], g[0], g[1], g[2], mark))

        # 是否贴着满量程：贴着就是削顶，真实冲击也可能，但坏样本更容易顶格
        print("  该帧各轴占满量程比例：a=(%.0f%% %.0f%% %.0f%%)  g=(%.0f%% %.0f%% %.0f%%)"
              % tuple(100.0 * abs(v) / 32767.0 for v in rows[k][2] + rows[k][3]))

        # 序号连续性
        d = (np.diff(seqs) - 1) & 0xFFFF
        bad = np.nonzero((d > 0) & (d < 2000))[0]
        if bad.size:
            print("  主机侧序号断档 %d 处：" % bad.size)
            for b in bad[:8]:
                print("    第 %d 帧后跳了 %d" % (b, int(d[b])))
        else:
            print("  主机侧序号连续，无断档")

        # 时间戳连续性
        dt = np.diff(ts)
        med = float(np.median(dt)) if dt.size else 0.0
        if med > 0:
            jump = np.nonzero(dt > med * 1.5)[0]
            if jump.size:
                print("  时间戳断档 %d 处（中位间隔 %.0f us）：" % (jump.size, med))
                for b in jump[:8]:
                    print("    第 %d 帧后间隔 %.0f us ≈ 丢 %.0f 帧"
                          % (b, dt[b], dt[b] / med - 1))
            else:
                print("  时间戳连续，无断档")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
