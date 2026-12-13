# -*- coding: utf-8 -*-
"""实时采集页：串口 / UDP / 演示数据源与实时波形。

拆分自原 grid_viewer.py，逻辑未改动。
"""

import collections
import csv
import os
import queue
import re
import threading
import time
import numpy as np
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from waveanalyzer.ui import mpl as _mpl

from waveanalyzer.config import BAR_BG, IMU_COLORS, IMU_TITLES
from waveanalyzer.imu.device import (
    IMU_ACCEL_LSB_MG, IMU_GYRO_LSB_MDPS, IMU_PROJECT_DEFAULT, ImuSdkConfig,
)
from waveanalyzer.imu.net import imu_list_ports, imu_local_ipv4
from waveanalyzer.imu.protocol import IMU_CH_KEYS
from waveanalyzer.imu.sources import (
    ImuDemoSource, ImuSerialSource, ImuUdpSource, imu_open_serial,
)
from waveanalyzer.ui.kit import sync_canvas_size

__all__ = ["ImuLivePanel"]


class ImuLivePanel(tk.Frame):
    """「IMU 实时」页：UDP / 串口 / 模拟数据 → 六轴滚动波形。"""

    REDRAW_MS = 40
    CAP = 60000          # 每通道环形缓冲点数
    MAX_PLOT = 4000      # 单次最多画多少点（超出抽稀）

    def __init__(self, master, viewer=None, on_exit=None):
        super().__init__(master, bg="#f5f5f5")
        _mpl.ensure_mpl()
        self.viewer = viewer
        self.on_exit = on_exit
        self.lock = threading.Lock()
        self.t_buf = collections.deque(maxlen=self.CAP)
        self.v_buf = {k: collections.deque(maxlen=self.CAP) for k in IMU_CH_KEYS}
        self._t0 = None
        self._t_last = 0.0
        self._last_seq = None
        self.total = 0
        self.drops = 0
        self.bad_crc = 0
        self.collecting = False
        self.source = None
        self.serial_link = None
        self.serial_worker = None
        self.recording = False
        self._csv_fh = None
        self._csv_w = None
        self._last_rate_t = time.time()
        self._last_rate_n = 0
        self.rate_hz = 0.0
        self.console_q = queue.Queue()

        self.project = tk.StringVar(value=IMU_PROJECT_DEFAULT)
        self.udp_port = tk.StringVar(value="5005")
        self.transport = tk.StringVar(value="Wi-Fi UDP")
        self.serial_port = tk.StringVar(value="")
        self.baud = tk.StringVar(value="921600")
        self.window_s = tk.StringVar(value="5")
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
                         font=("Microsoft YaHei", 9))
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
        lab(rng, "", fg="#0969da")
        self._ip_lbl = rng.winfo_children()[-1]
        self._ip_lbl.configure(textvariable=self.ip_hint)

        # ---- 当前值 + 统计（先贴底，免得被图框的 expand 挤成 0 高）----
        bar = tk.Frame(self, bg=BAR_BG)
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        for var, pad in ((self.stat_run, (8, 16)), (self.stat_pkt, (0, 16)),
                         (self.stat_err, (0, 8))):
            w = tk.Label(bar, textvariable=var, background=BAR_BG,
                         foreground="#444", font=("Microsoft YaHei", 9))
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
        for i, ch in enumerate(IMU_CH_KEYS):
            r, c = divmod(i, 2)
            ax = self.fig.add_subplot(gs[r, c])
            self.lines[ch], = ax.plot([], [], color=IMU_COLORS[ch],
                                      linewidth=1.3)
            ax.set_title(IMU_TITLES[ch], fontsize=9.5, fontweight="bold")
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

    def _on_resize(self, event):
        """画布尺寸变了，让 Figure / 位图跟着对齐（和波形页同一套处理）。"""
        if event.width < 200 or event.height < 150:
            return
        if (event.width, event.height) == self._cv_size:
            return
        self._cv_size = (event.width, event.height)
        try:
            sync_canvas_size(self.canvas)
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
            ips = imu_local_ipv4()
            self.ip_hint.set("设备 → %s:%d　本机 %s"
                             % (cfg.get("IMU_UDP_TARGET_IP") or "?", port,
                                ips[0] if ips else "?"))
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
        with self.lock:
            # 批量包没有序号，seq 是主机自己连着编的，靠它数不出丢帧；
            # 解析器按包头时间戳的断档算好丢帧数单独传进来。
            if drops:
                self.drops += int(drops)
            for seq, ts, acc, gyr, _flags in frames:
                t = ts / 1e6
                if self._t0 is None:
                    self._t0 = t
                t -= self._t0
                if t < self._t_last - 0.5:          # 设备重启，时间戳归零
                    self._t0 = ts / 1e6
                    t = 0.0
                self._t_last = t
                self.t_buf.append(t)
                for i, k in enumerate(("ax", "ay", "az")):
                    self.v_buf[k].append(acc[i] * asc)
                for i, k in enumerate(("gx", "gy", "gz")):
                    self.v_buf[k].append(gyr[i] * gsc)
                if self._last_seq is not None:
                    d = (seq - self._last_seq - 1) & 0xFFFF
                    if 0 < d < 2000:
                        self.drops += d
                self._last_seq = seq
                self.total += 1
                if self.recording and self._csv_w is not None:
                    self._csv_w.writerow(
                        [seq, ts, acc[0], acc[1], acc[2],
                         gyr[0], gyr[1], gyr[2],
                         round(acc[0] * asc, 5), round(acc[1] * asc, 5),
                         round(acc[2] * asc, 5), round(gyr[0] * gsc, 4),
                         round(gyr[1] * gsc, 4), round(gyr[2] * gsc, 4)])

    def _tick(self):
        try:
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
        self._tick_job = self.after(self.REDRAW_MS, self._tick)

    def _redraw(self):
        with self.lock:
            if not self.t_buf:
                return
            t = np.fromiter(self.t_buf, float, len(self.t_buf))
            data = {k: np.fromiter(self.v_buf[k], float, len(self.v_buf[k]))
                    for k in IMU_CH_KEYS}
            last = {k: (self.v_buf[k][-1] if self.v_buf[k] else 0.0)
                    for k in IMU_CH_KEYS}
        try:
            win = max(1.0, float(self.window_s.get()))
        except ValueError:
            win = 5.0
        mask = t >= (t[-1] - win)
        tt = t[mask]
        if tt.size > self.MAX_PLOT:
            step = int(np.ceil(tt.size / self.MAX_PLOT))
            tt = tt[::step]
            sl = slice(None, None, step)
        else:
            sl = slice(None)
        for k in IMU_CH_KEYS:
            y = data[k][mask][sl]
            self.lines[k].set_data(tt, y)
            ax = self.axes[k]
            if y.size:
                lo, hi = float(np.min(y)), float(np.max(y))
                mu = float(np.mean(y))
                unit = "g" if k[0] == "a" else "°/s"
                fmt = "%.3f" if k[0] == "a" else "%.1f"
                ax.set_title(
                    "%s    min=%s  max=%s  均值=%s  （%s）"
                    % (IMU_TITLES[k], fmt % lo, fmt % hi, fmt % mu, unit),
                    fontsize=9.5, fontweight="bold")
                pad = (hi - lo) * 0.08 or (0.01 if k[0] == "a" else 0.5)
                ax.set_ylim(lo - pad, hi + pad)
            ax.set_xlim(float(tt[0]), float(max(tt[-1], tt[0] + 1e-3)))
        self.canvas.draw_idle()
        for k in IMU_CH_KEYS:
            unit = "g" if k[0] == "a" else "°/s"
            self.readout[k].set("%+.3f %s" % (last[k], unit))

    def _update_stats(self):
        now = time.time()
        dt = now - self._last_rate_t
        if dt >= 1.0:
            self.rate_hz = (self.total - self._last_rate_n) / dt
            self._last_rate_t, self._last_rate_n = now, self.total
        self.stat_run.set("帧率 %.1f Hz（设定 ODR %d Hz）"
                          % (self.rate_hz, self.odr.get()))
        self.stat_pkt.set("累计 %d 帧 · 丢帧 %d" % (self.total, self.drops))
        self.stat_err.set("CRC 错 %d%s" % (self.bad_crc,
                                           " · 正在存 CSV" if self.recording else ""))

    def _sync_from_device(self, link):
        """问固件要它当前真正生效的 ODR / 量程。

        sdkconfig 只是编译期默认值，设备上以 NVS 里存的为准。在线改过量程却
        不同步的话，波形会拿旧系数去换算，数值看着就不对。
        """
        try:
            link.write(b"stream usb off\r\n")
            time.sleep(0.15)
            link.read(65536)              # 丢掉停流前已经进缓冲的数据
            link.write(b"cfg\r\n")
            buf = bytearray()
            end = time.time() + 1.0
            while time.time() < end:
                chunk = link.read(4096)
                if not chunk:
                    time.sleep(0.02)
                    continue
                buf.extend(chunk)
            m = re.search(rb"CFG\s+odr=(\d+)\s+accfs=(\d+)\s+gyrfs=(\d+)",
                          bytes(buf))
            if not m:
                return False
            odr, afs, gfs = (int(m.group(i)) for i in (1, 2, 3))
            self.odr.set(odr)
            if afs in IMU_ACCEL_LSB_MG:
                self.accel_fs.set(afs)
            if gfs in IMU_GYRO_LSB_MDPS:
                self.gyro_fs.set(gfs)
            self._asc = IMU_ACCEL_LSB_MG.get(self.accel_fs.get(), 0.244) / 1000.0
            self._gsc = IMU_GYRO_LSB_MDPS.get(self.gyro_fs.get(), 70.0) / 1000.0
            return True
        except Exception:                               # noqa: BLE001
            return False

    def _start(self):
        mode = self.transport.get()
        self._refresh_scales()
        self._clear()
        self.collecting = True
        self._last_rate_t = time.time()
        self._last_rate_n = 0
        try:
            if mode == "Wi-Fi UDP":
                self.source = ImuUdpSource(self.udp_port.get(), self._sink)
            elif mode == "USB 串口":
                port = self.serial_port.get().strip()
                if not port:
                    raise RuntimeError("请先选择串口（点「刷新」可重新枚举）")
                if self.serial_link is None:
                    self.serial_link = imu_open_serial(port, self.baud.get())
                if self.serial_worker is None or not self.serial_worker.is_alive():
                    # 先跟固件核对量程，再开始收数据
                    self._sync_from_device(self.serial_link)
                    self.serial_worker = ImuSerialSource(self.serial_link,
                                                         self._sink)
                    self.serial_worker.start()
                self.source = None
            else:
                self.source = ImuDemoSource(self.odr.get(), self._sink)
            if self.source is not None:
                self.source.start()
        except Exception as e:                          # noqa: BLE001
            self.collecting = False
            messagebox.showerror("无法开始采集", str(e), parent=self)
            return
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")

    def _stop(self):
        self.collecting = False
        src = self.source
        self.source = None
        if src is not None:
            src.stop()
            src.join(1.2)      # 等线程跑到 finally 关掉串口句柄
        # 串口 worker 不挂在 source 上（它自己常驻），这里必须一并收掉：
        # 否则停止后 COM 口还被本进程占着，「设备配置」页连不上、
        # usbipd attach 也会失败。
        w = self.serial_worker
        self.serial_worker = None
        if w is not None and w.is_alive():
            w.stop()
            w.join(1.2)
        self.serial_link = None
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")

    def _clear(self):
        with self.lock:
            self.t_buf.clear()
            for k in IMU_CH_KEYS:
                self.v_buf[k].clear()
            self._t0 = None
            self._t_last = 0.0
            self._last_seq = None
            self.total = 0
            self.drops = 0
            self.bad_crc = 0
        for k in IMU_CH_KEYS:
            self.lines[k].set_data([], [])
            self.readout[k].set("--")
            self.axes[k].set_title(IMU_TITLES[k], fontsize=9.5,
                                   fontweight="bold")
        self.canvas.draw_idle()

    def _toggle_record(self):
        if self.recording:
            self.recording = False
            with self.lock:
                if self._csv_fh:
                    try:
                        self._csv_fh.close()
                    except Exception:                   # noqa: BLE001
                        pass
                self._csv_fh = None
                self._csv_w = None
            self.btn_rec.configure(text="存 CSV…")
            return
        path = filedialog.asksaveasfilename(
            parent=self, title="保存 IMU 采集数据", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
            initialfile="imu_%s.csv" % time.strftime("%Y%m%d_%H%M%S"))
        if not path:
            return
        with self.lock:
            self._csv_fh = open(path, "w", newline="", encoding="utf-8")
            self._csv_w = csv.writer(self._csv_fh)
            self._csv_w.writerow(["seq", "ts_us", "ax_raw", "ay_raw", "az_raw",
                                  "gx_raw", "gy_raw", "gz_raw",
                                  "ax_g", "ay_g", "az_g",
                                  "gx_dps", "gy_dps", "gz_dps"])
        self.recording = True
        self.btn_rec.configure(text="停止保存")

    def shutdown(self):
        try:
            self.after_cancel(self._tick_job)
        except Exception:                               # noqa: BLE001
            pass
        try:
            self._stop()
        except Exception:                               # noqa: BLE001
            pass
        if self.serial_worker is not None:
            self.serial_worker.stop()
            self.serial_worker = None
        if self.serial_link is not None:
            try:
                self.serial_link.close()
            except Exception:                           # noqa: BLE001
                pass
            self.serial_link = None
        with self.lock:
            if self._csv_fh:
                try:
                    self._csv_fh.close()
                except Exception:                       # noqa: BLE001
                    pass
                self._csv_fh = None
                self._csv_w = None
