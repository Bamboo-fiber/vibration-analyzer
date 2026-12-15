# -*- coding: utf-8 -*-
"""甩动压力测试：定位「数据中断」发生在哪一环。

用法：
    .venv\\Scripts\\python.exe tests\\shake_test.py [秒数=60] [串口=COM5]

脚本运行期间请用力甩动 IMU。脚本会实时监控数据流，一旦出现中断（超过
300 ms 没收到任何字节），立刻向固件发 status 命令，用固件自己的计数器
判断中断发生在哪一环：

  * status 无响应            → USB 传输断了（线缆接触不良 / 重枚举）
  * status 有响应但 Samples 不涨 → 固件采集任务卡死
  * Samples 在涨、usb_drops 涨   → 固件发送链路阻塞（ringbuffer 满）
  * Samples 在涨、丢包为 0       → 传输层丢字节（驱动缓冲溢出）
"""
import re
import sys
import time

sys.path.insert(0, r"D:\dev\vibration-analyzer")

from analyzer.imu.sources import ImuRawSerial
from analyzer.imu.protocol import imu_parse_stream

PORT = sys.argv[2] if len(sys.argv) > 2 else "COM5"
DUR = float(sys.argv[1]) if len(sys.argv) > 1 else 60.0

STALL_S = 0.3          # 正常包间隔约 20 ms，超过 300 ms 视为中断
STATUS_EVERY = 4.0     # 平时每隔多久采一次固件状态
STATUS_WAIT = 0.6      # 等 status 响应的上限

RE_SAMPLES = re.compile(rb"Samples=(\d+)")
RE_USBDROP = re.compile(rb"USB=\w+\(drop=(\d+)\)")
RE_OVR = re.compile(rb"FIFO_OVR=(\d+)")
RE_LVL = re.compile(rb"lvl_max=(\d+)")
RE_WORDS = re.compile(rb"FIFO words=(\d+)")
RE_GYRO = re.compile(rb"tag_GYRO=(\d+)")
RE_XL = re.compile(rb"tag_XL=(\d+)")
RE_OTHER = re.compile(rb"tag_other=(\d+)")
RE_STUCK = re.compile(rb"stuck=(\d+)")
RE_INVALID = re.compile(rb"invalid_tag=(\d+)")
RE_RESETS = re.compile(rb"sensor_resets=(\d+)")


def grab_int(pat, raw):
    m = pat.search(raw)
    return int(m.group(1)) if m else None


def parse_status(raw):
    return {
        "samples": grab_int(RE_SAMPLES, raw),
        "usb_drop": grab_int(RE_USBDROP, raw),
        "fifo_ovr": grab_int(RE_OVR, raw),
        "lvl_max": grab_int(RE_LVL, raw),
        "words": grab_int(RE_WORDS, raw),
        "gyro": grab_int(RE_GYRO, raw),
        "xl": grab_int(RE_XL, raw),
        "other": grab_int(RE_OTHER, raw),
        "stuck": grab_int(RE_STUCK, raw) or 0,
        "invalid": grab_int(RE_INVALID, raw) or 0,
        "resets": grab_int(RE_RESETS, raw) or 0,
    }


def ask_status(link, wait=STATUS_WAIT):
    """发 status 并收集响应。流是开着的，响应会混在二进制数据里，
    所以这里把读到的所有字节都攒起来用正则捞。返回 (dict 或 None, 原始字节)。"""
    try:
        link.write(b"status\r\n")
    except Exception as exc:                       # noqa: BLE001
        return None, b"WRITE_FAIL:%s" % str(exc).encode()
    buf = bytearray()
    end = time.time() + wait
    while time.time() < end:
        chunk = link.read(8192)
        if chunk:
            buf.extend(chunk)
            if b"FIFO words=" in buf or b"Samples=" in buf:
                # 多读一小会儿，把 tag 行收全
                t2 = time.time() + 0.08
                while time.time() < t2:
                    c2 = link.read(8192)
                    if c2:
                        buf.extend(c2)
                break
        else:
            time.sleep(0.01)
    raw = bytes(buf)
    st = parse_status(raw)
    if st["samples"] is None:
        return None, raw
    return st, raw


def main():
    link = ImuRawSerial(PORT, 921600)
    if getattr(link, "error", None):
        print("!! 串口打开失败：", link.error)
        return 2

    link.write(b"stream usb off\r\n")
    time.sleep(0.3)
    while link.read(1 << 20):
        pass

    st0, _ = ask_status(link)
    if not st0:
        print("!! 固件无响应，先确认设备已连接且没被别的程序占用")
        return 2
    print("固件初始状态：", st0)

    link.write(b"stream usb on\r\n")
    time.sleep(0.3)
    while link.read(1 << 20):          # 丢掉开流瞬间的积压
        pass

    print()
    print("=" * 68)
    print("  测试开始，时长 %.0f 秒 —— 现在请用力甩动 IMU！" % DUR)
    print("  每隔 %.0f 秒打印一次状态；一旦中断会立即打印诊断。" % STATUS_EVERY)
    print("=" * 68)
    print()

    state = {}
    seq = 0
    buf = b""
    frames = 0
    drops = 0
    bytes_rx = 0
    stalls = []              # 中断事件
    t_start = time.time()
    last_rx = time.time()
    last_status = st0
    next_status = t_start + STATUS_EVERY
    in_stall = False
    stall_t0 = 0.0
    stall_pre = None
    mark_a = None            # 窗口对齐用的一对 (时刻, 固件 Samples, 主机帧数)
    mark_b = None
    n_prints = 0

    while True:
        now = time.time()
        el = now - t_start
        if el >= DUR:
            break

        chunk = link.read(65536)
        if chunk:
            last_rx = time.time()
            bytes_rx += len(chunk)
            buf += chunk
            fr, buf2, seq, dr = imu_parse_stream(buf, seq, state)
            if fr:
                frames += len(fr)
                drops += dr
            buf = buf2

            if in_stall:
                # 数据恢复了：结算这次中断
                dur = last_rx - stall_t0
                st_now, _ = ask_status(link)
                ev = {
                    "at": stall_t0 - t_start,
                    "dur": dur,
                    "pre": stall_pre,
                    "post": st_now,
                    "bytes_during": bytes_rx,
                }
                stalls.append(ev)
                _report_stall(ev)
                in_stall = False
                last_status = st_now or last_status
                next_status = time.time() + STATUS_EVERY

        if not in_stall and (time.time() - last_rx) > STALL_S:
            in_stall = True
            stall_t0 = last_rx
            stall_pre = last_status
            print("  ⚠ 中断开始 @ %.1f s（距上次收数 %.2f s）"
                  % (stall_t0 - t_start, time.time() - last_rx))

        if in_stall:
            # 中断中：尝试问固件，看它还活着没有
            time.sleep(0.15)
            st_mid, raw_mid = ask_status(link, wait=0.5)
            if st_mid:
                ds = st_mid["samples"] - stall_pre["samples"] if stall_pre else None
                print("    固件仍响应：Samples +%s，FIFO_OVR=%s，usb_drop=%s"
                      % (ds, st_mid["fifo_ovr"], st_mid["usb_drop"]))
                # 若 Samples 明显在涨，说明固件在采样，是传输环节断的
                if ds is not None and ds > 0:
                    print("    → 固件仍在采样，**传输链路**断了（USB 线缆/驱动）")
            else:
                print("    固件 status 无响应（%d 字节）→ **USB 传输层断开**"
                      % len(raw_mid))

        if not in_stall and time.time() >= next_status:
            st, _ = ask_status(link)
            if st:
                last_status = st
            n_prints += 1
            rate = frames / max(el, 1e-6)
            print("[%5.1fs] 帧 %6d · %.0f Hz · 丢帧 %d · 收 %d KB · "
                  "Samples %s · OVR %s · lvl %s"
                  % (el, frames, rate, drops, bytes_rx // 1024,
                     last_status["samples"], last_status["fifo_ovr"],
                     last_status["lvl_max"]))
            # 窗口对齐的速率核对：固件计数器和主机帧数都取同一对时间点，
            # 否则 status 查询的等待时间会让两边窗口不等，算出来的差值是假的。
            snap = (time.time(), last_status["samples"], frames)
            if mark_a is None:
                mark_a = snap
            mark_b = snap
            next_status = time.time() + STATUS_EVERY

    link.write(b"stream usb off\r\n")
    time.sleep(0.2)
    while link.read(1 << 20):
        pass
    st_end, _ = ask_status(link)
    link.close()

    el = time.time() - t_start
    print()
    print("=" * 68)
    print("  测试结束")
    print("=" * 68)
    print("时长        : %.1f s" % el)
    print("实收帧数    : %d  (%.0f Hz)" % (frames, frames / el))
    print("按 t0 丢帧  : %d" % drops)
    print("收到字节    : %d KB" % (bytes_rx // 1024))
    print("中断次数    : %d" % len(stalls))
    if stalls:
        print("中断明细    :")
        for i, ev in enumerate(stalls, 1):
            pre, post = ev["pre"], ev["post"]
            ds = (post["samples"] - pre["samples"]) if (pre and post) else None
            print("  %d) @%.1fs  持续 %.2f s  期间 Samples +%s"
                  % (i, ev["at"], ev["dur"], ds))
    if st_end and st0:
        print()
        print("固件侧累计（全程）:")
        print("  Samples 增量 : %d" % (st_end["samples"] - st0["samples"]))
        print("  usb_drops    : %d" % (st_end["usb_drop"] - st0["usb_drop"]))
        print("  FIFO_OVR     : %d" % (st_end["fifo_ovr"] - st0["fifo_ovr"]))
        print("  FIFO words   : %d" % (st_end["words"] - st0["words"]))
        print("  tag GYRO/XL  : %d / %d" % (st_end["gyro"] - st0["gyro"],
                                             st_end["xl"] - st0["xl"]))
        print("  tag_other    : %d" % (st_end["other"] - st0["other"]))
        if st_end["other"] - st0["other"] > 0:
            print("  sensor_resets: %d  ← 固件自动重置过传感器"
                  % st_end.get("resets", 0))
        # 速率核对：两边取同一对时间点，窗口严格对齐
        if mark_a and mark_b and mark_b[0] > mark_a[0]:
            dt = mark_b[0] - mark_a[0]
            fw_rate = (mark_b[1] - mark_a[1]) / dt
            host_rate = (mark_b[2] - mark_a[2]) / dt
            print()
            print("速率核对    : 固件 %.0f Hz，上位机 %.0f Hz（窗口 %.1f s）"
                  % (fw_rate, host_rate, dt))
            gap = fw_rate - host_rate
            # 每次发 status 都会吞掉约 0.1 s 的二进制流（那段数据进了文本解析
            # 而不是帧解析），所以几个百分点的差值是测量方法自身的损耗。
            if gap > fw_rate * 0.05:
                print("              → 主机少收 %.0f Hz，**传输层丢字节**" % gap)
            elif gap > fw_rate * 0.005:
                print("              → 少收 %.0f Hz，在 status 查询的测量损耗内"
                      "（每次查询吞掉约 0.1 s 二进制流），传输无丢失" % gap)
            else:
                print("              → 传输无丢失")
        else:
            print()
            print("速率核对    : 采样点不足（测试太短或一直中断），跳过")
    return 0


def _report_stall(ev):
    pre, post = ev["pre"], ev["post"]
    ds = (post["samples"] - pre["samples"]) if (pre and post) else None
    print("  ✓ 数据恢复 @ %.1f s，中断持续 %.2f s" % (ev["at"], ev["dur"]))
    if ds is not None:
        print("    整个中断期间固件 Samples +%d" % ds)
        if ds > 0:
            print("    → 固件采样没停，样本是**传输时丢的**，不是固件不产数据")
        else:
            print("    → 固件 Samples 没涨，**采集任务卡死**了")
    print()


if __name__ == "__main__":
    sys.exit(main())
