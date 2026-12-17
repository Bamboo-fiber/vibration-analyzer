# -*- coding: utf-8 -*-
"""双 IMU 摇晃测试：提醒你什么时候开始摇，并核对两颗传感器都跟上了。

用法（在仓库根目录）：
    .venv\\Scripts\\python.exe tests\\dual_shake_test.py [串口=COM5] [秒数=20]

流程：
  1. 打开串口，关掉数据流，问一次 status 确认固件在线；
  2. 倒数 3 秒，提示「现在开始摇晃」，采集 N 秒；
  3. 采集期间实时显示两颗传感器的峰值和帧率，一旦断流立即报出来；
  4. 结束后给出结论：两颗是否都在出数、有没有丢帧、峰值是否随摇晃变化。

采集期间请用力摇晃两颗 IMU（最好一起摇，方便对比）。
"""
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analyzer.imu.device import IMU_ACCEL_LSB_MG, IMU_GYRO_LSB_MDPS
from analyzer.imu.protocol import imu_parse_stream
from analyzer.imu.sources import imu_open_serial

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM5"
DUR = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0

STALL_S = 0.3            # 超过这么久没收到任何字节就算断流
TICK_S = 1.0             # 每秒刷新一行

RE_SENSORS = re.compile(rb"SENSORS=(\d+)")
RE_IMU = re.compile(rb"IMU(\d)\s+Samples=(\d+)")
RE_OVR = re.compile(rb"IMU(\d).*?FIFO_OVR=(\d+)")
RE_DROP = re.compile(rb"IMU(\d).*?USB=\w+\(drop=(\d+)\)")
RE_ODR = re.compile(rb"CFG\s+odr=(\d+)\s+accfs=(\d+)\s+gyrfs=(\d+)")


def ask(link, cmd, wait=0.8, want=b"Samples="):
    """发一条命令并把回显攒回来。流开着时回显会混在二进制里，按字节收。"""
    try:
        link.write((cmd + "\r\n").encode())
    except Exception as e:                              # noqa: BLE001
        return b"WRITE_FAIL:%s" % str(e).encode()
    buf = bytearray()
    end = time.time() + wait
    while time.time() < end:
        chunk = link.read(8192)
        if chunk:
            buf.extend(chunk)
            if want in buf:
                t2 = time.time() + 0.12        # 多收一小会儿，把后续行拿全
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


def parse_status(raw):
    out = {"sensors": None, "imu": {}, "ovr": {}, "drop": {}}
    m = RE_SENSORS.search(raw)
    if m:
        out["sensors"] = int(m.group(1))
    for i, s in RE_IMU.findall(raw):
        out["imu"][int(i)] = int(s)
    for i, v in RE_OVR.findall(raw):
        out["ovr"][int(i)] = int(v)
    for i, v in RE_DROP.findall(raw):
        out["drop"][int(i)] = int(v)
    return out


def countdown(sec):
    for n in range(sec, 0, -1):
        sys.stdout.write("\r  准备…… %d " % n)
        sys.stdout.flush()
        time.sleep(1.0)
    sys.stdout.write("\r" + " " * 40 + "\r")
    sys.stdout.flush()


def main():
    print("=" * 70)
    print("  双 IMU 摇晃测试   串口 %s   时长 %.0f 秒" % (PORT, DUR))
    print("=" * 70)
    print()

    link = imu_open_serial(PORT, 921600)
    err = getattr(link, "error", None)
    if err:
        print("!! 串口打开失败：%s" % err)
        return 2

    # 先把数据流停掉，确认固件在线、读出量程
    link.write(b"stream usb off\r\n")
    time.sleep(0.3)
    drain(link)

    raw = ask(link, "status")
    st0 = parse_status(raw)
    if not st0["imu"]:
        print("!! 固件无响应（%d 字节）。确认设备已连接、没被别的程序占用。" % len(raw))
        link.close()
        return 2

    cfg = ask(link, "cfg", want=b"CFG ")
    m = RE_ODR.search(cfg)
    if m:
        odr, afs, gfs = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        odr, afs, gfs = 3332, 16, 2000
        print("  （没读到 cfg，按 ODR=%d / %dg / %ddps 估算）" % (odr, afs, gfs))
    asc = IMU_ACCEL_LSB_MG.get(afs, 0.488) / 1000.0
    gsc = IMU_GYRO_LSB_MDPS.get(gfs, 70.0) / 1000.0

    print("固件在线：SENSORS=%s，ODR=%d Hz，量程 %dg / %ddps"
          % (st0["sensors"], odr, afs, gfs))
    for i in sorted(st0["imu"]):
        print("  IMU%d 起始 Samples=%d" % (i, st0["imu"][i]))
    if st0["sensors"] != 2:
        print()
        print("  ⚠ 只有一颗传感器在线！测试仍会跑，但只能验证 IMU0。")
        print("    先在设备页或串口发 probe 看看第二颗为什么没应答。")

    print()
    print("  现在把两颗 IMU 拿在手里，准备摇晃。")
    countdown(3)
    print(">>> 开始！请用力摇晃 IMU —— 持续 %.0f 秒 <<<" % DUR)
    print()

    link.write(b"stream usb on\r\n")
    time.sleep(0.3)
    drain(link)

    seq, state = 0, {}
    buf = bytearray()
    n_frames = {0: 0, 1: 0}
    drops = 0
    peak_a = {0: 0.0, 1: 0.0}
    peak_g = {0: 0.0, 1: 0.0}
    sum_a = {0: 0.0, 1: 0.0}
    stalls = []
    bytes_rx = 0

    t0 = time.time()
    last_rx = t0
    next_tick = t0 + TICK_S
    in_stall = False
    stall_t0 = 0.0

    while True:
        now = time.time()
        el = now - t0
        if el >= DUR:
            break

        chunk = link.read(65536)
        if chunk:
            last_rx = time.time()
            bytes_rx += len(chunk)
            buf.extend(chunk)
            frames, rest, seq, dr = imu_parse_stream(buf, seq, state)
            buf = bytearray(rest)
            drops += dr
            for f in frames:
                s = f[5]
                ax, ay, az = f[2]
                gx, gy, gz = f[3]
                a = (abs(ax) + abs(ay) + abs(az)) * asc
                g = (abs(gx) + abs(gy) + abs(gz)) * gsc
                n_frames[s] = n_frames.get(s, 0) + 1
                if a > peak_a.get(s, 0.0):
                    peak_a[s] = a
                if g > peak_g.get(s, 0.0):
                    peak_g[s] = g
                sum_a[s] = sum_a.get(s, 0.0) + a

            if in_stall:
                dur = last_rx - stall_t0
                stalls.append((stall_t0 - t0, dur))
                print("  ✓ 数据恢复 @ %.1f s，断流持续 %.2f s" % (stall_t0 - t0, dur))
                in_stall = False

        if not in_stall and (time.time() - last_rx) > STALL_S:
            in_stall = True
            stall_t0 = last_rx
            print("  ⚠ 断流 @ %.1f s（已 %.2f s 没收到数据）"
                  % (stall_t0 - t0, time.time() - last_rx))

        if time.time() >= next_tick:
            next_tick += TICK_S
            rate0 = n_frames.get(0, 0) / max(el, 1e-6)
            rate1 = n_frames.get(1, 0) / max(el, 1e-6)
            mark = "  ⚠ 断流中" if in_stall else ""
            print("[%5.1fs] IMU0 %5.0f Hz 峰值 %5.2f g | IMU1 %5.0f Hz 峰值 %5.2f g | "
                  "丢帧 %d%s"
                  % (el, rate0, peak_a.get(0, 0.0), rate1, peak_a.get(1, 0.0),
                     drops, mark))

    link.write(b"stream usb off\r\n")
    time.sleep(0.3)
    drain(link)
    raw_end = ask(link, "status")
    st_end = parse_status(raw_end)
    link.close()

    el = time.time() - t0
    print()
    print("=" * 70)
    print("  测试结束 —— 结论")
    print("=" * 70)
    print("时长 %.1f s，收到 %d KB，按 t0 丢帧 %d，断流 %d 次"
          % (el, bytes_rx // 1024, drops, len(stalls)))
    print()
    print("  传感器   帧数     平均帧率   加速度峰值   角速度峰值   固件Samples增量  FIFO_OVR  usb_drop")
    for s in (0, 1):
        n = n_frames.get(s, 0)
        d_s = (st_end["imu"].get(s, 0) - st0["imu"].get(s, 0)) if s in st0["imu"] else None
        ovr = st_end["ovr"].get(s)
        drp = st_end["drop"].get(s)
        print("  IMU%d   %7d   %7.0f Hz   %8.2f g   %8.1f °/s   %-14s  %-8s  %s"
              % (s, n, n / max(el, 1e-6), peak_a.get(s, 0.0), peak_g.get(s, 0.0),
                 ("+%d" % d_s) if d_s is not None else "—",
                 ovr if ovr is not None else "—",
                 drp if drp is not None else "—"))

    print()
    problems = []
    for s in (0, 1):
        if n_frames.get(s, 0) == 0:
            if s in st0["imu"]:
                problems.append("IMU%d 一帧都没收到" % s)
            continue
        if peak_a.get(s, 0.0) < 1.2:
            problems.append("IMU%d 峰值只有 %.2f g，摇晃幅度太小或这颗没跟着摇"
                            % (s, peak_a.get(s, 0.0)))
    if drops:
        problems.append("丢了 %d 帧（固件时间戳不连续）" % drops)
    if stalls:
        problems.append("断流 %d 次，最长 %.2f s"
                        % (len(stalls), max(d for _, d in stalls)))
    for s in (0, 1):
        ovr = st_end["ovr"].get(s)
        if ovr and st0["ovr"].get(s) is not None and ovr > st0["ovr"][s]:
            problems.append("IMU%d FIFO 溢出 %d 次，采集任务跟不上"
                            % (s, ovr - st0["ovr"][s]))

    if problems:
        print("  ✗ 有问题：")
        for p in problems:
            print("      - %s" % p)
    else:
        print("  ✓ 两颗 IMU 都正常：都在出数、无丢帧、无断流，峰值随摇晃明显变化。")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
