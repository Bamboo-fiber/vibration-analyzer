# -*- coding: utf-8 -*-
"""实测界面响应：点「连接设备」/「开始采集」时主线程最长被卡多久。

做法：起一个 5 ms 的心跳定时器记录相邻两次回调的最大间隔（= 界面冻结时长），
然后在主线程里触发真实操作，看这个间隔会不会飙上去。
"""

import os
import sys
import time
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analyzer.extras.device import ImuDevicePanel
from analyzer.extras.live import ImuLivePanel

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM5"

root = tk.Tk()
root.geometry("900x600")
live = ImuLivePanel(root)
live.pack(fill=tk.BOTH, expand=True)
dev = ImuDevicePanel(root, viewer=type("V", (), {"imu_live": live})())
dev.pack(fill=tk.BOTH, expand=True)

worst = [0.0]
last = [time.perf_counter()]
phase = ["idle"]


def probe():
    now = time.perf_counter()
    gap = (now - last[0]) * 1000.0
    last[0] = now
    if gap > worst[0]:
        worst[0] = gap
    root.after(5, probe)


root.after(5, probe)


def report(tag):
    print("  %-28s 主线程最长冻结 %6.1f ms" % (tag, worst[0]))
    worst[0] = 0.0
    last[0] = time.perf_counter()


def step1():
    print("[1] 设备页：点「连接设备」")
    dev.cb_port.set(PORT)
    last[0] = time.perf_counter()
    worst[0] = 0.0
    dev._connect()
    root.after(2500, step2)


def step2():
    report("连接设备（含 usbipd + cfg）")
    print("    link=%r  busy=%d  固件标签=%r"
          % (dev.link is not None, dev._busy, dev.lbl_fw.cget("text")[:40]))
    dev._disconnect()
    root.after(1200, step3)


def step3():
    report("断开设备")
    print("[2] 实时页：点「开始采集」")
    live.transport.set("USB 串口")
    live.serial_port.set(PORT)
    last[0] = time.perf_counter()
    worst[0] = 0.0
    live._start()
    root.after(4000, step4)


def step4():
    report("开始采集（开串口 + 问量程）")
    print("    collecting=%s  帧数 IMU1=%d IMU2=%d  丢帧=%d"
          % (live.collecting, live.total[0], live.total[1], live.drops))
    last[0] = time.perf_counter()
    worst[0] = 0.0
    live._stop()
    root.after(4000, step5)


def step5():
    report("停止采集（join 三个线程）")
    print("    collecting=%s  closing=%s" % (live.collecting, live._closing))
    root.destroy()


root.after(600, step1)
root.mainloop()
print("完成")
