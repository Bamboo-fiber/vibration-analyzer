# -*- coding: utf-8 -*-
"""实时采集页：串口 / UDP / 演示数据源与实时波形。

拆分自原单文件主程序，逻辑未改动。
"""

import csv
import os
import queue
import re
import sys
import threading
import time
import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from analyzer.ui import mpl as _mpl

from analyzer.config import BAR_BG, IMU_COLORS, IMU_TITLES, UI_FONT
from analyzer.dsp.spectrum import _amplitude_spectrum
from analyzer.imu.device import (
    IMU_ACCEL_LSB_MG, IMU_GYRO_LSB_MDPS, IMU_PROJECT_DEFAULT, ImuSdkConfig,
)
from analyzer.imu.net import imu_list_ports, imu_local_ipv4_async
from analyzer.imu.protocol import IMU_CH_KEYS
from analyzer.imu.sources import (
    ImuDemoSource, ImuHeartbeat, ImuSerialSource, ImuUdpSource, imu_open_serial,
)
from analyzer.ui.kit import sync_canvas_size

__all__ = ["ImuLivePanel"]

CSV_HEADER = ["seq", "ts_us", "ax_raw", "ay_raw", "az_raw",
              "gx_raw", "gy_raw", "gz_raw",
              "ax_g", "ay_g", "az_g",
              "gx_dps", "gy_dps", "gz_dps",
              "sensor"]      # 0 = 第一颗，1 = 第二颗；接在末尾，旧列号不变


class _Ring:
    """一颗传感器的环形缓冲。

    用 numpy 数组而不是 deque：deque 每帧要 append 7 次，读取时
    np.fromiter(islice(reversed(...))) 又是纯 Python 迭代，主线程每次要占着锁
    跑十几毫秒，采集线程的 _sink 抢不到锁就被饿住（表现为帧率掉、丢帧）。
    numpy 环形数组写是整块赋值、读是切片 memcpy，持锁时间降到微秒级。
    """

    def __init__(self, cap):
        self.cap = cap
        self.t = np.zeros(cap, dtype=np.float64)
        self.v = np.zeros((cap, 6), dtype=np.float64)
        self.head = 0          # 下一个写入位置
        self.n = 0             # 已写入样本数（不封顶）

    def reset(self):
        self.head = 0
        self.n = 0

    def write(self, t, vals):
        """把一批样本写进环形数组（调用方必须已持锁）。vals 形状 (m, 6)。"""
        m = t.size
        if not m:
            return
        cap = self.cap
        if m >= cap:                       # 一批就顶满整个缓冲：只留最后 cap 个
            t = t[-cap:]
            vals = vals[-cap:]
            m = cap
        head = self.head
        first = min(m, cap - head)
        self.t[head:head + first] = t[:first]
        self.v[head:head + first] = vals[:first]
        rest = m - first
        if rest:                           # 绕回开头
            self.t[:rest] = t[first:]
            self.v[:rest] = vals[first:]
        self.head = (head + m) % cap
        self.n += m

    def read(self, take):
        """取最近 take 个样本（按时间升序），返回 (t, vals)。调用方必须已持锁。"""
        n = min(take, self.n, self.cap)
        if n <= 0:
            return np.empty(0), np.empty((0, 6))
        head = self.head
        if n <= head:
            return self.t[head - n:head].copy(), self.v[head - n:head].copy()
        r = n - head
        t = np.concatenate((self.t[self.cap - r:], self.t[:head]))
        v = np.concatenate((self.v[self.cap - r:], self.v[:head]))
        return t, v

    def rate(self, k=128):
        """按最近 k 个时间戳现估采样率；界面上的 ODR 可能和 NVS 里的不同。"""
        k = min(self.n, k)
        if k < 2:
            return 0.0
        span = float(self.t[(self.head - 1) % self.cap]
                     - self.t[(self.head - k) % self.cap])
        return (k - 1) / span if span > 0 else 0.0


def imu_data_dir():
    """自动保存目录：仓库根下的 imu_datas。

    源码运行时就在仓库根里；PyInstaller 打包后 __file__ 指向临时解包目录，
    所以再按 exe 所在位置找（exe 在 dist/ 时上一级就是仓库根）。都找不到时
    退到当前工作目录，保证任何情况下都能写出文件。
    """
    here = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    cands = []
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        cands.append(os.path.dirname(exe_dir))
        cands.append(exe_dir)
    cands.append(here)
    cands.append(os.getcwd())
    for root in cands:
        if os.path.isdir(os.path.join(root, "firmware", "esp32")) or \
                os.path.isdir(os.path.join(root, "analyzer")):
            return os.path.join(root, "imu_datas")
    return os.path.join(os.getcwd(), "imu_datas")



class ImuLivePanel(tk.Frame):
    """「IMU 实时」页：UDP / 串口 / 模拟数据 → 六轴滚动波形。

    实时刷新走「静态底图 + 局部 blit」而不是每帧全量重画整张 Figure：
    matplotlib 画 6 个子图 + 全部坐标轴文字一次要 200~350 ms（本机实测），
    实时页原来每 40 ms 调一次 draw_idle，主线程几乎 100% 被占满；猛甩 IMU
    时曲线变成全幅剧烈折线，路径简化失效，单帧更慢，界面就会像卡死一样。
    现在：坐标范围只在需要时重建一次底图（固定 x 轴 -时间窗~0、y 轴按档位
    自适应），每帧只重画 6 条曲线并 blit，一次 ~20-40 ms；曲线的 min/max
    统计标题改成叠在画布上的 Tk Label，更新几乎不花时间。"""

    REDRAW_MS = 50        # 刷新周期（ms）≈20 fps
    CAP = 60000           # 每通道环形缓冲点数
    MAX_PLOT = 4000       # 兼容旧名：单次最多参与统计/绘制的原始点数
    PLOT_BUCKETS = 320    # 每通道按像素桶做 min/max 包络（每桶两点≈像素密）
    LABEL_MS = 200        # 标题/读数文字刷新间隔（ms）：文字排版不必每帧做
    STAT_MS = 250         # 状态栏刷新间隔（ms）
    # y 轴自适应档位（对称 ±）：提升档位立即生效（只在峰值超出当前档时才
    # 重建底图），降档要等数据持续回落 DOWNGRADE_HOLD 秒，避免甩动时在
    # 两档之间每帧来回跳、每帧都整图重画。
    DOWNGRADE_HOLD = 2.0  # 秒；数据持续低于当前档 35% 这么久才降档
    Y_STEPS = {
        "a": (0.05, 0.1, 0.2, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 20.0),
        "g": (1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0, 500.0,
              1000.0, 2000.0, 2500.0),
    }
    Y_INIT = {"a": 1.0, "g": 20.0}
    # ---- 频谱视图 ----
    SPEC_MAX_N = 8192      # 一次 FFT 最多用多少点（2 的幂，rfft 更快）
    SPEC_INIT = 0.05       # 频谱 y 轴初始上限（幅值，单位和通道一致）
    SPEC_STEPS = tuple(m * (10.0 ** k) for k in range(-5, 4) for m in (1.0, 2.0, 5.0))
    # 「自动」频率上限时用的档位：取刚好盖住奈奎斯特频率的那一档，
    # 带滞回（超出 5% 才升、低于 60% 才降），否则采样率估算的微小抖动
    # 会让底图每帧重建。
    SPEC_FMAX_STEPS = (50.0, 100.0, 200.0, 500.0, 1000.0, 2000.0, 5000.0)
    # 换 y 轴档位时只重画那一个子图：子图区域四周留出的像素（放刻度文字）。
    PAD_L, PAD_R, PAD_T, PAD_B = 70, 8, 6, 30
    AX_CACHE_MAX = 48     # 子图底图缓存条数上限（每条约 0.5 MB）

    def __init__(self, master, viewer=None, on_exit=None):
        super().__init__(master, bg="#f5f5f5")
        _mpl.ensure_mpl()
        self.viewer = viewer
        self.on_exit = on_exit
        self.lock = threading.Lock()
        # 两颗传感器各一个环形缓冲（第二颗没接时一直是空的，行为和单颗一样）。
        self._rings = [_Ring(self.CAP), _Ring(self.CAP)]
        self._t0 = [None, None]        # 每颗各自的时间零点
        self._t_last = [0.0, 0.0]
        self._last_seq = [None, None]
        self.total = [0, 0]            # 每颗累计帧数
        self._rev = 0                  # 每次写入 +1，重画靠它判断有没有新数据
        self.drops = 0
        self.bad_crc = 0
        self._last_rx = 0.0        # 最近一次收到数据的墙钟时间（看门狗用）
        self.collecting = False
        self.source = None
        self.serial_link = None
        self.serial_worker = None
        self.hb = None              # 心跳线程（串口采集时每秒 ping 一次）
        # 开串口 + 停流问量程要一秒多，停采集要 join 三个线程——都放后台，
        # 主线程只等队列。_starting / _closing 期间串口仍被占着，
        # 「设备配置」页靠 busy 属性判断能不能连。
        self._startq = queue.Queue()
        self._starting = False
        self._closing = False
        self._start_gen = 0         # 连接请求代号：停止时 +1，过期的后台结果直接作废
        self.recording = False
        self._csv_fh = None
        self._csv_w = None
        self._csv_path = None
        self._csv_lock = threading.Lock()   # 只保护文件句柄，不和数据锁抢
        self._csv_rows = 0
        self._last_rate_t = time.time()
        self._last_rate_n = 0
        self.rate_hz = 0.0
        self.rate_est = 0.0
        self.console_q = queue.Queue()
        self._bg = None             # 缓存的整图底图（copy_from_bbox）
        self._bg_key = None         # 底图对应的 x 轴设定 ("wave", 时间窗) / ("spec", 频率上限)
        self._ylim = {}             # 各通道当前 y 轴档位（波形，对称 ±）
        self._sylim = {}            # 各通道当前 y 轴档位（频谱，0~上限）
        self._spec_fmax_cur = None  # 「自动」频率上限当前落在哪一档
        self._low_since = {}        # 各通道数据开始持续低于当前档的时间
        self._drawn_rev = -1        # 上次真正重画时的写入计数
        self._title_lbls = {}
        self._lbl_t = 0.0           # 上次刷新标题/读数文字的时间
        self._stat_t = 0.0          # 上次刷新状态栏文字的时间
        self._ax_cache = {}         # (通道, y 档, 时间窗, 画布尺寸) → 子图底图
        self._full_rebuilds = 0     # 整图重画次数（诊断用）
        self._draw_ms = 0.0         # 最近一帧重画耗时（诊断用）

        self.project = tk.StringVar(value=IMU_PROJECT_DEFAULT)
        self.udp_port = tk.StringVar(value="5005")
        self.transport = tk.StringVar(value="Wi-Fi UDP")
        self.serial_port = tk.StringVar(value="")
        self.baud = tk.StringVar(value="921600")
        self.window_s = tk.StringVar(value="5")
        self.view_mode = tk.StringVar(value="波形")     # 波形 / 频谱
        self.fmax = tk.StringVar(value="自动")          # 频谱横轴上限（Hz）
        self.accel_fs = tk.IntVar(value=8)
        self.gyro_fs = tk.IntVar(value=2000)
        self.odr = tk.IntVar(value=416)
        self._asc = 0.244 / 1000.0      # 采集线程只读这两个 float
        self._gsc = 70.0 / 1000.0
        self.ip_hint = tk.StringVar(value="")
        self.stat_run = tk.StringVar(value="—")
        self.stat_pkt = tk.StringVar(value="—")
        self.stat_err = tk.StringVar(value="—")
        self.readout = {k: tk.StringVar(value="--") for k in IMU_CH_KEYS}

        self._build()
        self._preset_from_project()
        self._tick_job = self.after(self.REDRAW_MS, self._tick)

    # ---------------- 界面 ----------------

    def _build(self):
        # 外观跟波形页一致：灰底工具栏 + 雅黑 9 号 + 六个独立图框 + 底部缩放栏
        def lab(parent, text, pad=(8, 0), fg="#333"):
            w = tk.Label(parent, text=text, background=BAR_BG, foreground=fg,
                         font=(UI_FONT, 9))
            w.pack(side=tk.LEFT, padx=pad, pady=4)
            return w

        ctl = tk.Frame(self, bg=BAR_BG)
        ctl.pack(side=tk.TOP, fill=tk.X)

        lab(ctl, "实时来源：")
        cb = ttk.Combobox(ctl, textvariable=self.transport, width=11,
                          state="readonly",
                          values=("Wi-Fi UDP", "USB 串口", "模拟数据"))
        cb.pack(side=tk.LEFT, padx=4, pady=4)
        cb.bind("<<ComboboxSelected>>", lambda e: self._sync_source_widgets())

        self.tail = tk.Frame(ctl, bg=BAR_BG)
        self.udp_box = tk.Frame(ctl, bg=BAR_BG)
        lab(self.udp_box, "UDP 端口", pad=(0, 0))
        ttk.Spinbox(self.udp_box, from_=1, to=65535, width=7,
                    textvariable=self.udp_port).pack(side=tk.LEFT, padx=(4, 12))

        self.ser_box = tk.Frame(ctl, bg=BAR_BG)
        lab(self.ser_box, "串口", pad=(0, 0))
        self.cb_dev = ttk.Combobox(self.ser_box, textvariable=self.serial_port,
                                   width=9, values=imu_list_ports())
        self.cb_dev.pack(side=tk.LEFT, padx=(4, 4))
        ttk.Button(self.ser_box, text="刷新", width=5,
                   command=self._refresh_ports).pack(side=tk.LEFT, padx=(0, 10))
        lab(self.ser_box, "波特率", pad=(0, 0))
        ttk.Combobox(self.ser_box, textvariable=self.baud, width=8,
                     values=("115200", "460800", "921600", "1500000")).pack(
            side=tk.LEFT, padx=(4, 12))

        lab(self.tail, "时间窗", pad=(0, 0))
        ttk.Spinbox(self.tail, from_=1, to=120, width=5,
                    textvariable=self.window_s).pack(side=tk.LEFT, padx=(4, 12))
        self.btn_start = ttk.Button(self.tail, text="开始采集", command=self._start)
        self.btn_start.pack(side=tk.LEFT, padx=(4, 4))
        self.btn_stop = ttk.Button(self.tail, text="停止", command=self._stop,
                                   state="disabled")
        self.btn_stop.pack(side=tk.LEFT, padx=4)
        ttk.Button(self.tail, text="清空", command=self._clear).pack(
            side=tk.LEFT, padx=4)
        self.btn_rec = ttk.Button(self.tail, text="存 CSV…",
                                  command=self._toggle_record)
        self.btn_rec.pack(side=tk.LEFT, padx=4)
        if self.on_exit is not None:
            ttk.Button(self.tail, text="退出实时", command=self.on_exit).pack(
                side=tk.LEFT, padx=(10, 4))
        self.tail.pack(side=tk.LEFT)
        self.udp_box.pack(side=tk.LEFT, before=self.tail)

        rng = tk.Frame(self, bg=BAR_BG)
        rng.pack(side=tk.TOP, fill=tk.X)
        lab(rng, "加速度量程")
        ttk.Combobox(rng, textvariable=self.accel_fs, width=5, state="readonly",
                     values=(2, 4, 8, 16)).pack(side=tk.LEFT, padx=(2, 2), pady=4)
        lab(rng, "g", pad=(0, 14))
        lab(rng, "陀螺量程", pad=(0, 0))
        ttk.Combobox(rng, textvariable=self.gyro_fs, width=6, state="readonly",
                     values=(250, 500, 1000, 2000)).pack(side=tk.LEFT, padx=(2, 2),
                                                          pady=4)
        lab(rng, "°/s", pad=(0, 14))
        # 波形 / 频谱切换：频谱用同一批子图，只是换横轴和纵轴含义，
        # 底图缓存机制完全复用。
        lab(rng, "视图", pad=(0, 0))
        for _mode in ("波形", "频谱"):
            ttk.Radiobutton(rng, text=_mode, value=_mode,
                            variable=self.view_mode,
                            command=self._set_view).pack(side=tk.LEFT,
                                                         padx=(2, 2), pady=3)
        lab(rng, "频率上限", pad=(8, 0))
        self.cb_fmax = ttk.Combobox(
            rng, textvariable=self.fmax, width=6, state="readonly",
            values=("自动", "100", "200", "500", "1000", "2000"))
        self.cb_fmax.pack(side=tk.LEFT, padx=(2, 2), pady=4)
        self.cb_fmax.bind("<<ComboboxSelected>>", lambda e: self._on_fmax())
        lab(rng, "", fg="#0969da")
        self._ip_lbl = rng.winfo_children()[-1]
        self._ip_lbl.configure(textvariable=self.ip_hint)

        # ---- 当前值 + 统计（先贴底，免得被图框的 expand 挤成 0 高）----
        bar = tk.Frame(self, bg=BAR_BG)
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        for var, pad in ((self.stat_run, (8, 16)), (self.stat_pkt, (0, 16)),
                         (self.stat_err, (0, 8))):
            w = tk.Label(bar, textvariable=var, background=BAR_BG,
                         foreground="#444", font=(UI_FONT, 9))
            w.pack(side=tk.LEFT, padx=pad, pady=(0, 4))

        vals = tk.Frame(self, bg=BAR_BG)
        vals.pack(side=tk.BOTTOM, fill=tk.X)
        for i, k in enumerate(IMU_CH_KEYS):
            lab(vals, k.upper(), pad=(8 if i == 0 else 14, 0), fg=IMU_COLORS[k])
            w = tk.Label(vals, textvariable=self.readout[k], width=11,
                         background=BAR_BG, foreground="#111",
                         font=("Consolas", 10))
            w.pack(side=tk.LEFT, padx=(2, 0), pady=4)

        # ---- 六个轴各一个图框（2 列 × 3 行，和波形页「六轴全览」同款排版）----
        # 最后再 pack，让 expand 只吃剩下的空间
        chart = tk.Frame(self, bg="#ffffff")
        chart.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        tb_frame = tk.Frame(chart)
        tb_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.fig = _mpl.Figure(figsize=(12.5, 8.2), dpi=100)
        gs = _mpl.GridSpec(3, 2, figure=self.fig, left=0.055, right=0.985,
                      top=0.90, bottom=0.085, hspace=0.62, wspace=0.24)
        self.axes = {}
        self.lines = {}
        self.lines2 = {}          # 第二颗传感器：同色虚线
        for i, ch in enumerate(IMU_CH_KEYS):
            r, c = divmod(i, 2)
            ax = self.fig.add_subplot(gs[r, c])
            self.lines[ch], = ax.plot([], [], color=IMU_COLORS[ch],
                                      linewidth=1.3)
            self.lines2[ch], = ax.plot([], [], color=IMU_COLORS[ch],
                                       linewidth=1.0, linestyle="--",
                                       alpha=0.8)
            kind = "a" if ch[0] == "a" else "g"
            init = self.Y_INIT[kind]
            ax.set_ylim(-init, init)
            ax.set_xlim(-5.0, 0.0)
            ax.grid(True, alpha=0.3)
            ax.tick_params(labelsize=8)
            self.axes[ch] = ax
        self.canvas = _mpl.FigureCanvasTkAgg(self.fig, master=chart)
        self.canvas.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        self.mpl_toolbar = _mpl.NavigationToolbar2Tk(self.canvas, tb_frame)
        self.mpl_toolbar.update()
        cv = self.canvas.get_tk_widget()
        cv.bind("<Configure>", self._on_resize, add="+")
        self._cv_size = None
        # 标题（min/max/均值）用叠在画布上的 Tk Label，刷新几乎零开销；
        # matplotlib 自己的 set_title 每帧重排 6 段中文要 ~60 ms。
        for ch in IMU_CH_KEYS:
            lb = tk.Label(cv, text=IMU_TITLES[ch], bg="#ffffff", fg="#111111",
                          font=(UI_FONT, 9, "bold"), bd=0, padx=0, pady=0)
            self._title_lbls[ch] = lb
        self._bg = None
        self.after_idle(self._place_titles)

    def _place_titles(self):
        """把六个标题 Label 摆到各自子图正上方（随窗口缩放重新摆）。"""
        try:
            W = self.canvas.get_tk_widget().winfo_width()
            H = self.canvas.get_tk_widget().winfo_height()
        except tk.TclError:
            return
        if W < 120 or H < 100:
            return
        for ch, lb in self._title_lbls.items():
            try:
                pos = self.axes[ch].get_position()
                cx = int((pos.x0 + pos.x1) * 0.5 * W)
                top = int((1.0 - pos.y1) * H) - 2
                lb.place(x=cx, y=max(0, top), anchor="s")
            except Exception:                           # noqa: BLE001
                pass

    def _on_resize(self, event):
        """画布尺寸变了，让 Figure / 位图跟着对齐（和波形页同一套处理）。"""
        if event.width < 200 or event.height < 150:
            return
        if (event.width, event.height) == self._cv_size:
            return
        self._cv_size = (event.width, event.height)
        changed = False
        try:
            changed = sync_canvas_size(self.canvas)
        except Exception:                               # noqa: BLE001
            pass
        if changed:
            self._bg = None                     # 尺寸变了，底图作废
            self._ax_cache.clear()
            self._drawn_rev = -1
        self.after_idle(self._place_titles)
        if not self.collecting and (changed or self._bg is None):
            self.after_idle(self._static_redraw)

    def _static_redraw(self):
        """非采集状态下（清空/缩放后）重画一次整图并缓存底图。"""
        try:
            self.canvas.draw()
            self._bg = self.canvas.copy_from_bbox(self.fig.bbox)
            self._bg_key = self._x_key(self._win())
            self._place_titles()
        except Exception:                               # noqa: BLE001
            pass

    def _preset_from_project(self):
        """从工程 sdkconfig 带出端口 / 采样率 / 量程，省得手填。"""
        try:
            cfg = ImuSdkConfig(os.path.join(self.project.get(), "sdkconfig"))
            port = cfg.get_int("IMU_UDP_TARGET_PORT", 5005)
            self.udp_port.set(str(port))
            odr = cfg.get_int("IMU_ODR_HZ", 416)
            self.odr.set(odr)
            afs = cfg.get_int("IMU_ACCEL_FS_G", 8)
            if afs in IMU_ACCEL_LSB_MG:
                self.accel_fs.set(afs)
            gfs = cfg.get_int("IMU_GYRO_FS_DPS", 2000)
            if gfs in IMU_GYRO_LSB_MDPS:
                self.gyro_fs.set(gfs)
            # 换算系数也一起更新：采集线程只读这两个 float，不跟着改的话
            # 会拿旧量程去算新数据（_start() 里虽然也会重算，但这里保持一致
            # 更稳妥，界面上显示的系数也不会滞后）。
            self._asc = IMU_ACCEL_LSB_MG.get(self.accel_fs.get(), 0.244) / 1000.0
            self._gsc = IMU_GYRO_LSB_MDPS.get(self.gyro_fs.get(), 70.0) / 1000.0
            target = cfg.get("IMU_UDP_TARGET_IP") or "?"
            self.ip_hint.set("设备 → %s:%d　本机 检测中…" % (target, port))

            def on_ip(ips, _target=target, _port=port):
                def apply():
                    self.ip_hint.set("设备 → %s:%d　本机 %s"
                                     % (_target, _port, ips[0] if ips else "?"))
                try:
                    self.after(0, apply)
                except Exception:                       # noqa: BLE001
                    pass
            imu_local_ipv4_async(on_ip)
        except Exception:                               # noqa: BLE001
            pass

    def _sync_source_widgets(self):
        for w in (self.udp_box, self.ser_box):
            w.pack_forget()
        if self.transport.get() == "Wi-Fi UDP":
            self.udp_box.pack(side=tk.LEFT, before=self.tail)
        elif self.transport.get() == "USB 串口":
            vals = imu_list_ports()
            if vals:
                self.cb_dev["values"] = vals
                if not self.serial_port.get():
                    self.serial_port.set(vals[0])
            self.ser_box.pack(side=tk.LEFT, before=self.tail)

    def _refresh_ports(self):
        ports = imu_list_ports()
        self.cb_dev["values"] = ports
        if ports and not self.serial_port.get():
            self.serial_port.set(ports[0])

    # ---------------- 采集 ----------------

    def _refresh_scales(self):
        """在主线程把量程换算成系数存成普通 float。

        采集线程不能碰 tkinter 变量（跨线程读 IntVar 会抛
        "main thread is not in main loop"），所以统一在这里取。
        """
        self._asc = IMU_ACCEL_LSB_MG.get(self.accel_fs.get(), 0.244) / 1000.0
        self._gsc = IMU_GYRO_LSB_MDPS.get(self.gyro_fs.get(), 70.0) / 1000.0

    def _sink(self, frames, drops=0):
        if not self.collecting:
            return
        asc = self._asc
        gsc = self._gsc
        m = len(frames)
        if m:
            # 整批转 numpy：这一步在采集线程里做，不持锁，不会卡住主线程。
            # 帧元组第 6 个元素是传感器编号（UDP / 旧固件没有，按 0 算）。
            sid = np.fromiter((f[5] if len(f) > 5 else 0 for f in frames),
                              np.int64, m)
            seq_all = np.fromiter((f[0] for f in frames), np.int64, m)
            ts_all = np.fromiter((f[1] for f in frames), np.float64, m)
            if drops:
                self.drops += int(drops)
            rows = []
            for s in (0, 1):
                sel = np.nonzero(sid == s)[0]
                if not sel.size:
                    continue
                sub = [frames[i] for i in sel]
                k = sel.size
                seq = seq_all[sel]
                ts = ts_all[sel]
                acc = np.fromiter((v for f in sub for v in f[2]),
                                  np.float64, k * 3).reshape(k, 3)
                gyr = np.fromiter((v for f in sub for v in f[3]),
                                  np.float64, k * 3).reshape(k, 3)
                t = ts / 1e6
                if self._t0[s] is None:
                    self._t0[s] = t[0]
                t = t - self._t0[s]
                # 设备重启时间戳归零：整批回退（批内再出现跳变极罕见，按批处理足够）
                if t[0] < self._t_last[s] - 0.5:
                    self._t0[s] = ts[0] / 1e6
                    t = ts / 1e6 - self._t0[s]
                self._t_last[s] = float(t[-1])
                vals = np.empty((k, 6), dtype=np.float64)
                vals[:, 0:3] = acc * asc
                vals[:, 3:6] = gyr * gsc
                # 批量包没有序号，seq 是主机自己连着编的，靠它数不出丢帧；
                # 解析器按包头时间戳的断档算好丢帧数单独传进来（上面已累加）。
                # 旧 32 字节帧自带序号，seq 跳变才是真的丢帧（批量包这里恒为 0）。
                if k > 1:
                    d = (np.diff(seq) - 1) & 0xFFFF
                    self.drops += int(np.count_nonzero((d > 0) & (d < 2000)))
                if self._last_seq[s] is not None:
                    d = int((seq[0] - self._last_seq[s] - 1) & 0xFFFF)
                    if 0 < d < 2000:
                        self.drops += d
                self._last_seq[s] = int(seq[-1])
                if self.recording:
                    # 写盘只跟 _csv_lock 抢，不碰数据锁；主线程关文件时也拿这把锁，
                    # 所以不会写到一半被关掉。整批一次 writerows 比逐行快得多。
                    rows.extend([[f[0], f[1], a[0], a[1], a[2], g[0], g[1], g[2],
                                  round(a[0] * asc, 5), round(a[1] * asc, 5),
                                  round(a[2] * asc, 5), round(g[0] * gsc, 4),
                                  round(g[1] * gsc, 4), round(g[2] * gsc, 4), s]
                                 for f in sub for a, g in ((f[2], f[3]),)])
                with self.lock:
                    self._rings[s].write(t, vals)
                    self.total[s] += k
                    self._rev += 1
                    self._last_rx = time.time()
            if self.recording and rows:
                try:
                    with self._csv_lock:
                        if self._csv_w is not None:
                            self._csv_w.writerows(rows)
                            self._csv_rows += len(rows)
                except Exception:                       # noqa: BLE001
                    # 主线程刚好在收尾关文件：这一批丢掉，别把采集线程带崩。
                    pass
        elif drops:
            with self.lock:
                self.drops += int(drops)

    def _tick(self):
        t0 = time.perf_counter()
        try:
            self._poll_start()           # 后台连接串口的结果搬回主线程
            if self.collecting:
                self._refresh_scales()      # 主线程取量程，供采集线程用
                self._redraw()
                self._update_stats()
            err = None
            if self.source is not None and self.source.error:
                err = self.source.error
                self.source.error = None
            # 串口 worker 不挂在 source 上，线程静默死掉时界面会一直显示
            # 「采集中」而帧率恒为 0，所以这里单独查它的错误。
            w = self.serial_worker
            if w is not None and w.error:
                err = w.error
                w.error = None
            if err:
                self._stop()
                messagebox.showerror("采集出错", err, parent=self)
        except tk.TclError:
            return
        # 按固定节拍排下一次：after(周期) 写在末尾会让周期变成「周期+绘制耗时」，
        # 实际只有 12~13 fps。这里扣掉本帧耗时，保持 ~20 fps 稳定。
        spent_ms = (time.perf_counter() - t0) * 1000.0
        delay = int(self.REDRAW_MS - spent_ms)
        self._tick_job = self.after(max(1, delay), self._tick)

    @staticmethod
    def _envelope(tt, y, buckets):
        """把一条曲线压成每桶 min/max 包络（最多 2×buckets 个点）。

        实时图画布宽约 600 px，原始 5 秒最多 1.6 万个点；直接画满幅抖动的
        折线既慢又没有更多可见信息。min/max 包络保证峰值不丢，点数只剩
        几百个，Agg 光栅化快一个数量级。
        """
        n = y.size
        if n <= buckets * 2:
            return tt, y
        edges = np.linspace(0, n, buckets + 1).astype(np.int64)
        starts = edges[:-1]
        mins = np.minimum.reduceat(y, starts)
        maxs = np.maximum.reduceat(y, starts)
        xm = (tt[starts] + tt[edges[1:] - 1]) * 0.5
        xx = np.empty(buckets * 2)
        yy = np.empty(buckets * 2)
        xx[0::2] = xm
        xx[1::2] = xm
        yy[0::2] = mins
        yy[1::2] = maxs
        return xx, yy

    def _axes_region(self, ch, rend):
        """子图连同四周刻度文字的像素区域（裁到 Figure 范围内）。"""
        from matplotlib.transforms import Bbox
        bb = self.axes[ch].get_window_extent(rend)
        fb = self.fig.bbox
        x0 = max(fb.x0, bb.x0 - self.PAD_L)
        y0 = max(fb.y0, bb.y0 - self.PAD_B)
        x1 = min(fb.x1, bb.x1 + self.PAD_R)
        y1 = min(fb.y1, bb.y1 + self.PAD_T)
        return Bbox([[x0, y0], [x1, y1]])

    def _capture_axes_bg(self, ch):
        """按当前 y 档重画单个子图的坐标轴，返回这块区域的底图。

        比整图 draw() 便宜一个量级（实测 ~23 ms vs ~150 ms），而且结果可以
        按 (通道, 档位, 时间窗, 画布尺寸) 缓存：来回换档时直接贴缓存。
        """
        from matplotlib.path import Path
        from matplotlib.transforms import IdentityTransform
        rend = self.canvas.get_renderer()
        ax = self.axes[ch]
        ln = self.lines[ch]
        ln2 = self.lines2[ch]
        keep = ln.get_data()
        keep2 = ln2.get_data()
        ln.set_data([], [])            # 底图里不能带曲线，否则会留残影
        ln2.set_data([], [])
        bb = self._axes_region(ch, rend)
        gc = rend.new_gc()
        gc.set_linewidth(0)
        gc.set_foreground("white", isRGBA=False)
        quad = Path([(bb.x0, bb.y0), (bb.x1, bb.y0), (bb.x1, bb.y1),
                     (bb.x0, bb.y1), (bb.x0, bb.y0)])
        rend.draw_path(gc, quad, IdentityTransform(), (1.0, 1.0, 1.0, 1.0))
        ax.draw(rend)
        reg = self.canvas.copy_from_bbox(bb)
        ln.set_data(*keep)
        ln2.set_data(*keep2)
        return reg

    def _pick_step(self, key, need, now, steps, store):
        """按档位选 y 轴上限；只有真换档才要求重建底图。

        升档：数据峰值超出当前档就立刻升到刚好覆盖它的档位（绝不因为
            某一帧安静而马上降回去）。
        降档：数据持续落在当前档 35% 以下达 DOWNGRADE_HOLD 秒才降到刚好
            覆盖数据的档位。这样甩动时峰值忽大忽小不会让底图每帧重建。
        返回 (档位, 是否需要重建底图)。store 是 {通道: 当前档位}，
        波形和频谱各用各的（波形对称 ±，频谱是 0~上限）。
        """
        cur = store.get(key)
        if cur is None or need > cur:
            step = steps[-1]
            for s in steps:
                if s >= need:
                    step = s
                    break
            store[key] = step
            self._low_since.pop(key, None)
            return step, True
        # 数据在当前档里：判断是否持续安静到可以降档
        if need > cur * 0.35:
            self._low_since.pop(key, None)
            return cur, False
        t0 = self._low_since.get(key)
        if t0 is None:
            self._low_since[key] = now
            return cur, False
        if now - t0 < self.DOWNGRADE_HOLD:
            return cur, False
        step = steps[-1]
        for s in steps:
            if s >= need:
                step = s
                break
        store[key] = step
        self._low_since.pop(key, None)
        return step, True

    def _pick_bound(self, ch, lo, hi, now):
        """波形视图的 y 轴半径（对称 ±）。"""
        steps = self.Y_STEPS["a" if ch[0] == "a" else "g"]
        need = max(abs(lo), abs(hi)) * 1.08
        return self._pick_step(ch, need, now, steps, self._ylim)

    def _spectrum_of(self, y, rate):
        """最近一段的单边幅值谱：返回 (频率 Hz, 幅值)，峰值处读数≈该分量幅值。

        只取 2 的幂个点（rfft 对 2 的幂最快），并把点数压在 SPEC_MAX_N 以内，
        12 个通道每帧算一遍也只要一两毫秒。窗口用汉宁、去均值，和「频谱」页
        同一套算法（analyzer.dsp.spectrum._amplitude_spectrum）。
        """
        n = y.size
        if n < 64 or rate <= 0:
            return np.empty(0), np.empty(0)
        nfft = 1 << int(np.floor(np.log2(n)))
        nfft = min(nfft, self.SPEC_MAX_N)
        return _amplitude_spectrum(y[-nfft:], rate, "汉宁", "mean")

    def _spec_fmax(self, rate):
        """频谱横轴上限：手动选了就是那个值；「自动」取盖住奈奎斯特频率的档位。"""
        sel = self.fmax.get()
        if sel != "自动":
            try:
                return float(sel)
            except ValueError:
                pass
        nyq = max(1.0, rate / 2.0)
        cur = self._spec_fmax_cur
        if cur is not None and nyq <= cur * 1.05 and nyq >= cur * 0.6:
            return cur                       # 滞回：估算抖动不该让横轴来回跳
        fmax = self.SPEC_FMAX_STEPS[-1]
        for s in self.SPEC_FMAX_STEPS:
            if s >= nyq:
                fmax = s
                break
        if fmax > nyq * 1.3:                 # 档位比奈奎斯特大太多：右半张图会是空的
            fmax = float(np.ceil(nyq / 10.0) * 10.0)
        self._spec_fmax_cur = fmax
        return fmax

    def _x_key(self, win):
        """当前横轴设定：波形是时间窗，频谱是频率上限。底图按它缓存。"""
        if self.view_mode.get() == "频谱":
            return ("spec", self._spec_fmax_cur)
        return ("wave", win)

    def _win(self):
        try:
            return max(1.0, float(self.window_s.get()))
        except (ValueError, tk.TclError):
            return 5.0

    def _set_view(self, mode=None):
        """波形 / 频谱切换：换横轴含义、纵轴含义，作废所有底图缓存。"""
        if mode is not None and mode != self.view_mode.get():
            self.view_mode.set(mode)
        self._reset_axes()

    def _on_fmax(self):
        """改了频率上限：只换横轴，不动 y 轴档位。"""
        self._spec_fmax_cur = None
        if self.view_mode.get() == "频谱":
            fmax = self._spec_fmax(self.rate_est or float(self.odr.get()))
            for ch in IMU_CH_KEYS:
                self.axes[ch].set_xlim(0.0, fmax)
        self._bg = None
        self._bg_key = None
        self._ax_cache.clear()
        self._drawn_rev = -1
        self._static_redraw()

    def _reset_axes(self):
        """按当前视图（波形 / 频谱）重置坐标轴，并作废所有底图缓存。"""
        spec = self.view_mode.get() == "频谱"
        win = self._win()
        if spec and self._spec_fmax_cur is None:
            self._spec_fmax(self.rate_est or float(self.odr.get()))
        for ch in IMU_CH_KEYS:
            self.lines[ch].set_data([], [])
            self.lines2[ch].set_data([], [])
            ax = self.axes[ch]
            if spec:
                ax.set_xlim(0.0, self._spec_fmax_cur or 100.0)
                ax.set_ylim(0.0, self.SPEC_INIT)
                ax.set_xlabel("频率 (Hz)", fontsize=8)
            else:
                init = self.Y_INIT["a" if ch[0] == "a" else "g"]
                ax.set_ylim(-init, init)
                ax.set_xlim(-win, 0.0)
                ax.set_xlabel("", fontsize=8)
        self._ylim = {}
        self._sylim = {}
        self._low_since = {}
        self._ax_cache.clear()
        self._bg = None
        self._bg_key = None
        self._drawn_rev = -1
        self._static_redraw()

    def _redraw(self):
        t_start = time.perf_counter()
        win = self._win()
        spec = self.view_mode.get() == "频谱"
        with self.lock:
            if not (self._rings[0].n or self._rings[1].n):
                return
            if (self._bg is not None and self._bg_key == self._x_key(win)
                    and self._rev == self._drawn_rev):
                return                       # 没有新数据，别空转重画
            # 采样率从最近 128 个时间戳现估，不依赖界面上的 ODR（NVS 里的实际
            # ODR 可能和 sdkconfig 不同）。只取时间窗附近的数据（留 25% 余量），
            # 不要把 6 万个历史点每帧都转成 ndarray。
            rate = self._rings[0].rate() or self._rings[1].rate()
            if rate <= 0:
                rate = max(self.rate_est, float(self.odr.get()), 100.0)
            take = min(self.CAP, int(win * rate * 1.25) + 128)
            if spec:
                take = min(take, self.SPEC_MAX_N)
            segs = []
            for ring in self._rings:                 # 持锁只做这两次数组拷贝
                t, vals = ring.read(take)
                if t.size:
                    mask = t >= (t[-1] - win)
                    segs.append((t[mask] - t[-1], vals[mask]))
                else:
                    segs.append((t, vals))
        self.rate_est = rate if rate > 0 else self.rate_est
        now = time.time()
        if spec:
            fmax = self._spec_fmax(rate)
            xkey = ("spec", fmax)
            pairs, pairs2, titles, last, changed = self._prep_spectrum(
                segs, rate, fmax, now)
        else:
            xkey = ("wave", win)
            pairs, pairs2, titles, last, changed = self._prep_wave(segs, now)
        self._paint(pairs, pairs2, titles, last, changed, xkey, now, t_start)

    def _prep_wave(self, segs, now):
        """波形视图：每通道一条 min/max 包络曲线 + min/max/均值标题。"""
        pairs = {}        # 第一颗
        pairs2 = {}       # 第二颗
        titles = {}
        last = {}
        changed_chs = []
        for i, ch in enumerate(IMU_CH_KEYS):
            unit = "g" if ch[0] == "a" else "°/s"
            fmt = "%.3f" if ch[0] == "a" else "%.1f"
            ys = [seg[1][:, i] if seg[1].size else np.empty(0) for seg in segs]
            stats = []
            for y in ys:
                if y.size:
                    stats.append((float(np.min(y)), float(np.max(y)),
                                  float(np.mean(y))))
                else:
                    stats.append(None)
            # y 轴档位看两颗的并集：任何一颗超档都要抬档，否则另一颗会被削顶
            have = [s for s in stats if s is not None]
            if have:
                lo = min(s[0] for s in have)
                hi = max(s[1] for s in have)
                bound, changed = self._pick_bound(ch, lo, hi, now)
                if changed:
                    changed_chs.append(ch)
                    self.axes[ch].set_ylim(-bound, bound)
            title = IMU_TITLES[ch]
            if stats[0] is not None:
                lo, hi, mu = stats[0]
                title = ("%s    min=%s  max=%s  均值=%s  （%s）"
                         % (IMU_TITLES[ch], fmt % lo, fmt % hi, fmt % mu, unit))
            if stats[1] is not None:
                lo, hi, _mu = stats[1]
                title += "  |  IMU2 min=%s max=%s" % (fmt % lo, fmt % hi)
            titles[ch] = title
            last[ch] = float(ys[0][-1]) if ys[0].size else None
            pairs[ch] = self._envelope(segs[0][0], ys[0], self.PLOT_BUCKETS)
            pairs2[ch] = self._envelope(segs[1][0], ys[1], self.PLOT_BUCKETS)
        return pairs, pairs2, titles, last, changed_chs

    def _prep_spectrum(self, segs, rate, fmax, now):
        """频谱视图：每通道一条幅值谱 + 主峰频率/幅值标题。"""
        pairs = {}
        pairs2 = {}
        titles = {}
        last = {}
        changed_chs = []
        for i, ch in enumerate(IMU_CH_KEYS):
            unit = "g" if ch[0] == "a" else "°/s"
            fmt = "%.4f" if ch[0] == "a" else "%.2f"
            ys = [seg[1][:, i] if seg[1].size else np.empty(0) for seg in segs]
            peaks = []
            curves = []
            for y in ys:
                f, a = self._spectrum_of(y, rate)
                if f.size:
                    m = f <= fmax
                    f, a = f[m], a[m]
                    if a.size:
                        j = int(np.argmax(a))
                        peaks.append((float(f[j]), float(a[j])))
                        curves.append(self._envelope(f, a, self.PLOT_BUCKETS))
                        continue
                peaks.append(None)
                curves.append((f, a))
            have = [p for p in peaks if p is not None]
            if have:
                need = max(p[1] for p in have) * 1.15
                bound, changed = self._pick_step(ch, need, now,
                                                 self.SPEC_STEPS, self._sylim)
                if changed:
                    changed_chs.append(ch)
                    self.axes[ch].set_ylim(0.0, bound)
            title = "%s 频谱" % IMU_TITLES[ch]
            if peaks[0] is not None:
                title = ("%s 频谱    主峰 %.1f Hz  幅值 %s %s"
                         % (IMU_TITLES[ch], peaks[0][0], fmt % peaks[0][1], unit))
            if peaks[1] is not None:
                title += "  |  IMU2 主峰 %.1f Hz %s" % (peaks[1][0],
                                                       fmt % peaks[1][1])
            titles[ch] = title
            last[ch] = float(ys[0][-1]) if ys[0].size else None
            pairs[ch], pairs2[ch] = curves
        return pairs, pairs2, titles, last, changed_chs

    def _paint(self, pairs, pairs2, titles, last, changed_chs, xkey, now,
               t_start):
        """底图 + 局部 blit：两种视图共用，只是传进来的曲线和横轴设定不同。"""
        need_full = (self._bg is None or self._bg_key != xkey)
        if self._bg_key != xkey:
            kind, val = xkey
            for ch in IMU_CH_KEYS:
                if kind == "spec":
                    self.axes[ch].set_xlim(0.0, val)
                else:
                    self.axes[ch].set_xlim(-val, 0.0)
            self._bg_key = xkey
        if need_full:
            # 整图重建（窗口缩放 / 改时间窗 / 切换视图 / 首次）：必须先把曲线
            # 清空再 draw，否则旧曲线会被烧进底图，之后每帧都在旧波形上叠新
            # 波形（残影）。
            for ch in IMU_CH_KEYS:
                self.lines[ch].set_data([], [])
                self.lines2[ch].set_data([], [])
            self.canvas.draw()
            self._bg = self.canvas.copy_from_bbox(self.fig.bbox)
            self._full_rebuilds += 1
        else:
            self.canvas.restore_region(self._bg)
            if changed_chs:
                # 换 y 轴档：只重画受影响的那几个子图（~23 ms/个），并且按
                # (通道, 视图, 档位, 横轴设定, 画布尺寸) 缓存，档位来回跳时直接贴图。
                cv = self.canvas.get_tk_widget()
                size = (cv.winfo_width(), cv.winfo_height())
                store = self._sylim if xkey[0] == "spec" else self._ylim
                for ch in changed_chs:
                    key = (ch, xkey[0], store.get(ch), xkey, size)
                    reg = self._ax_cache.get(key)
                    if reg is None:
                        reg = self._capture_axes_bg(ch)
                        if len(self._ax_cache) >= self.AX_CACHE_MAX:
                            self._ax_cache.pop(next(iter(self._ax_cache)))
                        self._ax_cache[key] = reg
                    self.canvas.restore_region(reg)
                self._bg = self.canvas.copy_from_bbox(self.fig.bbox)
        for ch in IMU_CH_KEYS:
            xx, yy = pairs[ch]
            self.lines[ch].set_data(xx, yy)
            self.axes[ch].draw_artist(self.lines[ch])
            xx, yy = pairs2[ch]
            self.lines2[ch].set_data(xx, yy)
            self.axes[ch].draw_artist(self.lines2[ch])
        self.canvas.blit(self.fig.bbox)
        # 文字（标题 / 读数）按固定间隔刷新：每帧改 12 个 Tk Label 会额外花
        # 7 ms 左右，而且人眼也不需要 20 fps 的 min/max 数字。
        if now - self._lbl_t >= self.LABEL_MS / 1000.0:
            self._lbl_t = now
            for ch in IMU_CH_KEYS:
                self._title_lbls[ch].config(text=titles[ch])
            for ch in IMU_CH_KEYS:
                unit = "g" if ch[0] == "a" else "°/s"
                if last[ch] is not None:
                    self.readout[ch].set("%+.3f %s" % (last[ch], unit))
        self._drawn_rev = self._rev
        self._draw_ms = (time.perf_counter() - t_start) * 1000.0

    def _update_stats(self):
        now = time.time()
        dt = now - self._last_rate_t
        if dt >= 1.0:
            self.rate_hz = (self.total[0] - self._last_rate_n) / dt
            self._last_rate_t, self._last_rate_n = now, self.total[0]
        if now - self._stat_t < self.STAT_MS / 1000.0:
            return
        self._stat_t = now
        # 看门狗：线程活着但一个字节都没收到（串口被流控挂起、设备停流）时，
        # 以前界面只会一直显示「采集中 / 帧率 0.0」，看着像上位机卡死。
        # 这里直接点名，1.5 秒没数据就提示。
        with self.lock:
            last_rx = self._last_rx
        stalled = bool(last_rx) and (now - last_rx) > 1.5
        if stalled:
            self.stat_run.set("⚠ 数据中断 %.1f s（设定 ODR %d Hz）"
                              % (now - last_rx, self.odr.get()))
        else:
            self.stat_run.set("帧率 %.1f Hz（设定 ODR %d Hz）"
                              % (self.rate_hz, self.odr.get()))
        if self.total[1]:
            self.stat_pkt.set("IMU1 %d 帧 · IMU2 %d 帧 · 丢帧 %d"
                              % (self.total[0], self.total[1], self.drops))
        else:
            self.stat_pkt.set("累计 %d 帧 · 丢帧 %d" % (self.total[0], self.drops))
        if self.recording and self._csv_path:
            saved = " · 存 %s（%d 行）" % (os.path.basename(self._csv_path),
                                          self._csv_rows)
        else:
            saved = ""
        self.stat_err.set("CRC 错 %d%s · 重绘 %.0f ms · 整图重画 %d 次"
                          % (self.bad_crc, saved,
                             self._draw_ms, self._full_rebuilds))

    @property
    def busy(self):
        """串口是否正被本页占用（含后台连接中 / 收尾中）。"""
        return bool(self.collecting or self._starting or self._closing)

    @staticmethod
    def _ask_cfg(link):
        """停流 → 问固件要它当前真正生效的 ODR / 量程。

        sdkconfig 只是编译期默认值，设备上以 NVS 里存的为准。在线改过量程却
        不同步的话，波形会拿旧系数去换算，数值看着就不对。

        全程只碰串口、不碰 tkinter，所以能在后台线程里跑。返回 (odr, afs, gfs)
        或 None。
        """
        try:
            link.write(b"stream usb off\r\n")
            time.sleep(0.15)
            # 驱动缓冲有 1 MB，双 IMU 全速时能堆几十 KB；只 read 一次不够，
            # 剩下的二进制会被下面当成文本回显扫一遍，既慢又解析不出 CFG 行。
            end = time.time() + 0.4
            while time.time() < end and link.read(65536):
                pass
            link.write(b"cfg\r\n")
            buf = bytearray()
            end = time.time() + 1.0
            while time.time() < end:
                chunk = link.read(4096)
                if not chunk:
                    time.sleep(0.02)
                    continue
                buf.extend(chunk)
                m = re.search(
                    rb"CFG\s+odr=(\d+)\s+accfs=(\d+)\s+gyrfs=(\d+)",
                    bytes(buf))
                if m:
                    return tuple(int(m.group(i)) for i in (1, 2, 3))
        except Exception:                               # noqa: BLE001
            return None
        return None

    def _start(self):
        mode = self.transport.get()
        self._refresh_scales()
        self._clear()
        self._last_rate_t = time.time()
        self._last_rate_n = 0
        if mode == "USB 串口":
            if self._closing:
                messagebox.showwarning("请稍候", "上一次采集还在收尾（串口正在释放），"
                                       "马上再点一次即可。", parent=self)
                return
            # 已经在采（没点过停止）：直接复用，别重新开串口
            if (self.serial_worker is not None and self.serial_worker.is_alive()
                    and self.serial_link is not None):
                self._begin(mode)
                return
            port = self.serial_port.get().strip()
            if not port:
                messagebox.showwarning("无法开始采集",
                                       "请先选择串口（点「刷新」可重新枚举）",
                                       parent=self)
                return
            # 开串口 + 停流问量程最多一秒多，放后台线程，界面不能冻住
            self.btn_start.configure(state="disabled")
            self.btn_stop.configure(state="normal")
            self.stat_run.set("正在连接 %s …" % port)
            self._starting = True
            self._start_gen += 1
            threading.Thread(target=self._start_serial_bg,
                             args=(port, self._start_gen), daemon=True).start()
            return
        self._begin(mode)

    def _start_serial_bg(self, port, gen):
        """后台：开串口 → 跟固件核对量程 → 把结果丢回主线程。"""
        link, cfg, err = None, None, None
        try:
            link = imu_open_serial(port, self.baud.get())
            cfg = self._ask_cfg(link)
        except Exception as e:                          # noqa: BLE001
            err = e
        self._startq.put((gen, link, cfg, err))

    def _poll_start(self):
        """主线程取回后台连接结果，把剩下的活干完。"""
        try:
            gen, link, cfg, err = self._startq.get_nowait()
        except queue.Empty:
            return
        if gen != self._start_gen:
            # 等待期间用户点了停止：结果作废，句柄在这里关掉别泄漏
            if link is not None:
                try:
                    link.close()
                except Exception:                       # noqa: BLE001
                    pass
            return
        self._starting = False
        if err is not None or link is None:
            if link is not None:
                try:
                    link.close()
                except Exception:                       # noqa: BLE001
                    pass
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.stat_run.set("—")
            messagebox.showerror("无法开始采集", str(err), parent=self)
            return
        self.serial_link = link
        if cfg is not None:
            odr, afs, gfs = cfg
            self.odr.set(odr)
            if afs in IMU_ACCEL_LSB_MG:
                self.accel_fs.set(afs)
            if gfs in IMU_GYRO_LSB_MDPS:
                self.gyro_fs.set(gfs)
            self._refresh_scales()
        self._begin("USB 串口")

    def _begin(self, mode):
        """数据源已就绪（串口句柄已开、量程已核对），在主线程里真正开跑。"""
        self.collecting = True
        try:
            if mode == "Wi-Fi UDP":
                self.source = ImuUdpSource(self.udp_port.get(), self._sink)
                self.source.start()
            elif mode == "USB 串口":
                if self.serial_worker is None or not self.serial_worker.is_alive():
                    self.serial_worker = ImuSerialSource(self.serial_link,
                                                         self._sink)
                    self.serial_worker.start()
                # 采集期间持续报活：固件屏幕上的 HOST LINKED 靠这个心跳。
                if self.hb is None or not self.hb.is_alive():
                    self.hb = ImuHeartbeat(self.serial_link)
                    self.hb.start()
                self.source = None
            else:
                self.source = ImuDemoSource(self.odr.get(), self._sink)
                self.source.start()
        except Exception as e:                          # noqa: BLE001
            self.collecting = False
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            messagebox.showerror("无法开始采集", str(e), parent=self)
            return
        # 点「开始采集」就同步落盘：自动在 imu_datas/ 里建一个带时间戳的
        # CSV，停止时自动收尾。手动先点过「存 CSV…」的话保留手动选的那个。
        if not self.recording:
            self._open_csv(os.path.join(
                imu_data_dir(), "imu_%s.csv" % time.strftime("%Y%m%d_%H%M%S")))
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")

    def _stop(self, sync=False):
        self.collecting = False
        self._starting = False
        self._start_gen += 1      # 让还在路上的后台连接结果作废
        hb, src = self.hb, self.source
        w, link = self.serial_worker, self.serial_link
        self.hb = self.source = None
        self.serial_worker = self.serial_link = None
        # 界面立刻回位：join 三个线程最多能等 3 秒，不能让按钮卡在那儿
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        # 停止采集 = 停止保存，文件在这里收尾（close 会把缓冲刷进磁盘）
        if self.recording:
            self._close_csv()

        def work():
            # 心跳要先停：下面会关掉串口句柄，线程再往里写就报错了
            if hb is not None:
                hb.stop()
                try:
                    hb.join(0.6)
                except Exception:                       # noqa: BLE001
                    pass
            if src is not None:
                src.stop()
                src.join(1.2)      # 等线程跑到 finally 关掉串口句柄
            # 串口 worker 不挂在 source 上（它自己常驻），这里必须一并收掉：
            # 否则停止后 COM 口还被本进程占着，「设备配置」页连不上、
            # usbipd attach 也会失败。
            if w is not None and w.is_alive():
                w.stop()
                w.join(1.2)
            if link is not None and (w is None or not w.is_alive()):
                try:
                    link.close()
                except Exception:                       # noqa: BLE001
                    pass
            self._closing = False

        if sync:
            work()
            return
        self._closing = True
        threading.Thread(target=work, daemon=True).start()

    def _clear(self):
        with self.lock:
            for ring in self._rings:
                ring.reset()
            self._t0 = [None, None]
            self._t_last = [0.0, 0.0]
            self._last_seq = [None, None]
            self.total = [0, 0]
            self._rev += 1              # 强制下一次重画
            self.drops = 0
            self.bad_crc = 0
            self._last_rx = 0.0
        for k in IMU_CH_KEYS:
            self.readout[k].set("--")
            self._title_lbls[k].config(text=IMU_TITLES[k])
        self._lbl_t = 0.0
        self._reset_axes()              # 按当前视图重置坐标轴 + 作废底图

    def _open_csv(self, path):
        """打开 CSV 并写表头。返回是否成功。"""
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fh = open(path, "w", newline="", encoding="utf-8")
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("无法保存数据", "%s\n\n%s" % (path, e),
                                 parent=self)
            return False
        with self._csv_lock:
            self._csv_fh = fh
            self._csv_w = csv.writer(fh)
            self._csv_w.writerow(CSV_HEADER)
            self._csv_path = path
            self._csv_rows = 0
        self.recording = True
        self.btn_rec.configure(text="停止保存")
        return True

    def _close_csv(self):
        self.recording = False
        with self._csv_lock:
            if self._csv_fh:
                try:
                    self._csv_fh.close()
                except Exception:                       # noqa: BLE001
                    pass
            self._csv_fh = None
            self._csv_w = None
        self.btn_rec.configure(text="存 CSV…")

    def _toggle_record(self):
        if self.recording:
            self._close_csv()
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="保存 IMU 采集数据", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
            initialfile="imu_%s.csv" % time.strftime("%Y%m%d_%H%M%S"))
        if not path:
            return
        self._open_csv(path)

    def shutdown(self):
        try:
            self.after_cancel(self._tick_job)
        except Exception:                               # noqa: BLE001
            pass
        try:
            self._stop(sync=True)       # 关窗必须同步收干净，不能留后台线程抢串口
        except Exception:                               # noqa: BLE001
            pass
        self._close_csv()
