# -*- coding: utf-8 -*-
"""「没有数据回传」定位：固件产数据 → 固件发流 → 主机收流，三段分别判定。

用法：
    .venv\\Scripts\\python.exe tests\\diag.py [串口=COM5]

不做任何会打断设备的操作；只发 status / stream on|off，测完恢复原状。
"""
import re
import struct
import sys
import time

sys.path.insert(0, r"D:\dev\vibration-analyzer")

from analyzer.imu.sources import ImuRawSerial
from analyzer.imu.protocol import (IMU_USB_MAGIC, IMU_USB_HDR_SIZE,
                                   IMU_USB_SAMPLE_BYTES, IMU_USB_MAX_COUNT)

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM5"
STREAM_S = 6.0
RATE_S = 3.0


def ask_status(link, wait=1.5):
    link.write(b"status\r\n")
    buf = bytearray()
    end = time.time() + wait
    while time.time() < end:
        c = link.read(8192)
        if c:
            buf.extend(c)
            if b"RECOVERY" in buf or b"sensor_resets" in buf:
                break
        else:
            time.sleep(0.01)
    return bytes(buf).replace(b"\x00", b"")


def field(raw, pat):
    m = re.search(pat, raw)
    return int(m.group(1)) if m else None


def dump_status(raw, tag):
    print("  [%s]" % tag)
    for line in raw.split(b"\n"):
        t = line.decode("utf-8", "ignore").strip()
        if t.startswith(("Samples=", "FIFO words=", "RECOVERY")):
            print("    " + t)
    return {
        "samples": field(raw, rb"Samples=(\d+)"),
        "usb_on": b"USB=ON" in raw,
        "usb_drop": field(raw, rb"USB=\w+\(drop=(\d+)\)"),
        "fifo_ovr": field(raw, rb"FIFO_OVR=(\d+)"),
        "lvl_max": field(raw, rb"lvl_max=(\d+)"),
        "words": field(raw, rb"FIFO words=(\d+)"),
        "gyro": field(raw, rb"tag_GYRO=(\d+)"),
        "xl": field(raw, rb"tag_XL=(\d+)"),
        "other": field(raw, rb"tag_other=(\d+)"),
        "stuck": field(raw, rb"stuck=(\d+)"),
        "invalid": field(raw, rb"invalid_tag=(\d+)"),
        "resets": field(raw, rb"sensor_resets=(\d+)"),
    }


def main():
    link = ImuRawSerial(PORT, 921600)
    if getattr(link, "error", None):
        print("!! 串口打开失败：", link.error)
        return 2

    print("=" * 66)
    print("  第 1 段：固件在不在产数据")
    print("=" * 66)
    raw0 = ask_status(link)
    st0 = dump_status(raw0, "初始")
    if st0["samples"] is None:
        print("  !! 固件 status 无响应 —— 设备没在跑，或 USB 传输有问题")
        return 2

    # 关流后纯测采样计数器速率，排除传输干扰
    link.write(b"stream usb off\r\n")
    time.sleep(0.3)
    while link.read(1 << 20):
        pass
    a = ask_status(link)
    sa, ta = field(a, rb"Samples=(\d+)"), time.time()
    time.sleep(RATE_S)
    b = ask_status(link)
    sb, tb = field(b, rb"Samples=(\d+)"), time.time()
    fw_rate = (sb - sa) / (tb - ta) if sa and sb else 0.0
    print("  采样速率（流关闭，%.1f s 窗口）：%.0f Hz" % (tb - ta, fw_rate))
    if fw_rate < 100:
        print("  ✗ 固件基本没在产样本 —— 采集任务没跑或传感器没响应")
        print("    自恢复计数 stuck=%s invalid_tag=%s sensor_resets=%s"
              % (st0["stuck"], st0["invalid"], st0["resets"]))
    else:
        print("  ✓ 固件在正常产样本")

    print()
    print("=" * 66)
    print("  第 2 段：固件发不发流")
    print("=" * 66)
    link.write(b"stream usb on\r\n")
    time.sleep(0.3)
    while link.read(1 << 20):
        pass

    buf = bytearray()
    frames = 0
    pkts = 0
    drops = 0
    nbytes = 0
    last_end = None
    last_period = None
    gaps = []               # 相邻两包到达的墙钟间隔，用来发现卡顿
    t0 = time.time()
    last_rx = time.time()
    while time.time() - t0 < STREAM_S:
        chunk = link.read(65536)
        if not chunk:
            if time.time() - last_rx > 0.3:
                gaps.append(time.time() - last_rx)
            time.sleep(0.001)
            continue
        now = time.time()
        last_rx = now
        nbytes += len(chunk)
        buf.extend(chunk)
        while True:
            i = buf.find(IMU_USB_MAGIC)
            if i < 0:
                buf = buf[-1:] if buf[-1:] == b"\xA5" else bytearray()
                break
            if i > 0:
                buf = buf[i:]
            if len(buf) < IMU_USB_HDR_SIZE:
                break
            count, t0_us, period = struct.unpack_from("<HQI", buf, 2)
            if (count == 0 or count > IMU_USB_MAX_COUNT
                    or period == 0 or period > 100000):
                buf = buf[2:]
                continue
            need = IMU_USB_HDR_SIZE + count * IMU_USB_SAMPLE_BYTES
            if len(buf) < need:
                break
            if last_end is not None:
                gap = t0_us - last_end
                ref = last_period or period
                if gap > 0 and ref > 0:
                    n = gap // ref
                    if 0 < n <= IMU_USB_MAX_COUNT:
                        drops += int(n)
            pkts += 1
            frames += count
            last_end = t0_us + count * period
            last_period = period
            buf = buf[need:]
    el = time.time() - t0
    host_rate = frames / el

    print("  开流 %.1f s：%d 包 / %d 帧 = %.0f Hz（%.0f KB/s）"
          % (el, pkts, frames, host_rate, nbytes / 1024 / el))
    print("  按时间戳断档丢帧：%d" % drops)
    print("  收数中断（>0.3 s 无数据）：%d 次" % len(gaps))
    if gaps:
        print("    最长中断 %.2f s" % max(gaps))
    if frames == 0:
        print("  ✗ 固件没有发任何流数据")
    elif host_rate < fw_rate * 0.5:
        print("  ✗ 主机收到 %.0f Hz，固件产出 %.0f Hz，传输严重丢数"
              % (host_rate, fw_rate))
    else:
        print("  ✓ 固件在发流，主机收得到")

    print()
    print("=" * 66)
    print("  第 3 段：测完后固件状态")
    print("=" * 66)
    link.write(b"stream usb off\r\n")
    time.sleep(0.3)
    while link.read(1 << 20):
        pass
    st1 = dump_status(ask_status(link), "结束")
    link.close()

    print()
    print("=" * 66)
    print("  结论")
    print("=" * 66)
    d_ovr = (st1["fifo_ovr"] or 0) - (st0["fifo_ovr"] or 0)
    d_other = (st1["other"] or 0) - (st0["other"] or 0)
    d_resets = (st1["resets"] or 0) - (st0["resets"] or 0)
    d_stuck = (st1["stuck"] or 0) - (st0["stuck"] or 0)
    print("  本次期间：FIFO_OVR +%d · 无效 tag +%d · stuck +%d · 传感器重置 +%d"
          % (d_ovr, d_other, d_stuck, d_resets))
    if fw_rate >= 100 and host_rate >= fw_rate * 0.5:
        print("  → 固件和传输都正常。问题在上位机：没点采集、串口选错，")
        print("    或界面没收到 _sink 的数据（看状态栏的「累计帧数」涨不涨）。")
    elif fw_rate < 100:
        print("  → 固件没在采样。累计 sensor_resets=%s，若它很大说明传感器"
              % (st1["resets"] or 0))
        print("    反复失联——重点查传感器排线 / 供电在甩动时是否接触不良。")
    else:
        print("  → 固件在产数据但主机收不到，传输环节有问题（USB 线缆/驱动）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
