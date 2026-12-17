# -*- coding: utf-8 -*-
"""上板实测：布局 / 通道 / 视图切换时主线程最长冻结多久，双路数据有没有丢。

用法：python tests/layout_responsive.py COM5
"""
import sys
import time
import tkinter as tk

sys.path.insert(0, ".")
from analyzer.extras.live import ImuLivePanel  # noqa: E402


def main():
    port = sys.argv[1] if len(sys.argv) > 1 else "COM5"
    r = tk.Tk()
    r.geometry("1250x820")
    p = ImuLivePanel(r)
    p.pack(fill=tk.BOTH, expand=True)
    p.transport.set("USB 串口")
    p._sync_source_widgets()
    p._refresh_ports()
    p.serial_port.set(port)

    worst = [0.0]
    last = [time.perf_counter()]
    stop = [False]

    def probe():
        now = time.perf_counter()
        worst[0] = max(worst[0], (now - last[0]) * 1000.0)
        last[0] = now
        if not stop[0]:
            r.after(5, probe)

    r.after(5, probe)
    steps = []

    def mark(name):
        steps.append((name, worst[0], p.total[0], p.total[1], p.drops))
        worst[0] = 0.0

    plan = [
        ("开始采集 · 分屏 12 格", 2500, None),
        ("切叠加 · 6 格", 2500, lambda: (p.layout_mode.set("叠加"), p._on_layout())),
        ("切单通道 · 通道一", 2000, lambda: (p.sensor_sel.set("通道一"), p._on_layout())),
        ("切频谱", 2000, lambda: p._set_view("频谱")),
        ("切回波形 + 分屏", 2000, lambda: (p._set_view("波形"),
                                       p.sensor_sel.set("全部"),
                                       p.layout_mode.set("分屏"),
                                       p._on_layout())),
    ]

    def step(i):
        if i >= len(plan):
            stop[0] = True
            p._stop(sync=True)
            r.destroy()
            return
        name, wait, act = plan[i]
        if act is not None:
            act()
        r.after(wait, lambda: (mark(name), step(i + 1)))

    def go():
        worst[0] = 0.0
        p._start()
        r.after(2500, lambda: (mark(plan[0][0]), step(1)))

    r.after(600, go)
    r.mainloop()

    for name, ms, t0, t1, d in steps:
        print("%-22s 最长冻结 %6.1f ms   通道一 %6d 帧  通道二 %6d 帧  丢帧 %d"
              % (name, ms, t0, t1, d))
    return 0


if __name__ == "__main__":
    sys.exit(main())
