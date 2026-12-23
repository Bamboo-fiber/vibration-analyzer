# -*- coding: utf-8 -*-
"""设备配置页：ODR / 量程 / Wi-Fi 配置下发、usbipd 挂载。

拆分自原单文件主程序，逻辑未改动。
"""

import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from analyzer.config import APP_VERSION, MIN_FW_VERSION
from analyzer.ui.kit import flowify
from analyzer.imu.device import (
    IMU_ODR_STEPS, IMU_PROJECT_DEFAULT, ImuSdkConfig, imu_usbipd, imu_usbipd_busid,
)
from analyzer.imu.net import imu_list_ports, imu_local_ipv4_async
from analyzer.imu.sources import ImuHeartbeat, imu_open_serial

__all__ = ["ImuDevicePanel"]


# 固件回显的匹配式：命中就提前收工，不用每条命令都白等满超时。
_CFG_RE = re.compile(rb"CFG\s+odr=(\d+)\s+accfs=(\d+)\s+gyrfs=(\d+)")
_WIFI_RE = re.compile(rb"WIFI\s+en=(\d+)\s+ssid=(\S*)\s+ip=(\S*)\s+"
                      rb"port=(\d+)\s+batch=(\d+)\s+conn=(\d+)")


class ImuDevicePanel(tk.Frame):
    """「设备配置」页：读写工程 sdkconfig + 在线读写设备参数。"""

    def __init__(self, master, viewer=None):
        super().__init__(master, bg="#f5f5f5")
        self.viewer = viewer
        self.project = tk.StringVar(value=IMU_PROJECT_DEFAULT)
        self.link = None
        self.hb = None          # 心跳线程：连着设备时每秒 ping 一次
        # 后台任务队列：usbipd 子进程、枚举串口、读串口回显都可能阻塞几百毫秒
        # 到十几秒，放在 tkinter 主线程里界面就是「未响应」。统一丢给工作线程，
        # 结果回队列，由 _poll_bg 在主线程里取出来再动控件。
        self._bgq = queue.Queue()
        self._busy = 0          # 还没回来的后台任务数
        self._build()
        self._load_config(silent=True)
        self._scan_ports()
        self._poll_job = self.after(30, self._poll_bg)

    def _build(self):
        top = ttk.Frame(self, padding=(10, 8, 10, 2))
        top.pack(fill=tk.X)
        ttk.Label(top, text="工程目录").pack(side=tk.LEFT)
        ttk.Entry(top, textvariable=self.project, width=70).pack(
            side=tk.LEFT, padx=6)
        ttk.Button(top, text="读取配置", command=self._load_config).pack(side=tk.LEFT)
        ttk.Button(top, text="打开目录", command=self._open_project).pack(
            side=tk.LEFT, padx=4)
        flowify(top)

        # 内容区可纵向滚动：窄窗口表单会自动改成单列，高度超出时拖右侧滚动条
        outer = ttk.Frame(self)
        outer.pack(fill=tk.BOTH, expand=True)
        cv = tk.Canvas(outer, highlightthickness=0, bg="#f5f5f5")
        vsb = ttk.Scrollbar(outer, orient="vertical", command=cv.yview)
        cv.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        cv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        wrap = ttk.Frame(cv, padding=10)
        _win = cv.create_window((0, 0), window=wrap, anchor="nw")

        def _sync_scroll(_e=None):
            try:
                cv.configure(scrollregion=(0, 0, wrap.winfo_reqwidth(),
                                           wrap.winfo_reqheight()))
                cv.itemconfigure(_win, width=cv.winfo_width())
            except tk.TclError:
                pass

        def _on_wheel(event):
            try:
                cv.yview_scroll(int(-event.delta / 120), "units")
            except tk.TclError:
                pass
            return "break"

        cv.bind("<MouseWheel>", _on_wheel)
        wrap.bind("<Configure>", _sync_scroll, add="+")

        box0 = ttk.LabelFrame(
            wrap, text=" 在线配置（免烧写：改完立即生效并存入设备 NVS） ", padding=10)
        box0.grid(row=0, column=0, columnspan=2, sticky="nsew", pady=(0, 8))

        r0 = ttk.Frame(box0)
        r0.pack(fill=tk.X)
        ttk.Label(r0, text="串口").pack(side=tk.LEFT)
        self.cb_port = ttk.Combobox(r0, width=16, state="readonly")
        self.cb_port.pack(side=tk.LEFT, padx=6)
        ttk.Button(r0, text="刷新", command=self._scan_ports).pack(side=tk.LEFT)
        self.btn_conn = ttk.Button(r0, text="连接设备", command=self._connect)
        self.btn_conn.pack(side=tk.LEFT, padx=6)
        self.btn_disc = ttk.Button(r0, text="断开", command=self._disconnect,
                                   state="disabled")
        self.btn_disc.pack(side=tk.LEFT)
        self.lbl_dev = ttk.Label(r0, text="未连接", foreground="#666")
        self.lbl_dev.pack(side=tk.LEFT, padx=12)
        self.lbl_fw = ttk.Label(r0, text="", foreground="#666")
        self.lbl_fw.pack(side=tk.LEFT, padx=6)
        flowify(r0)

        r1 = ttk.Frame(box0)
        r1.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(r1, text="采样率 ODR (Hz)").pack(side=tk.LEFT)
        self.cb_odr_live = ttk.Combobox(r1, width=9, state="readonly",
                                        values=IMU_ODR_STEPS)
        self.cb_odr_live.pack(side=tk.LEFT, padx=6)
        ttk.Label(r1, text="加速度量程 (g)").pack(side=tk.LEFT, padx=(10, 0))
        self.cb_afs_live = ttk.Combobox(r1, width=7, state="readonly",
                                        values=(2, 4, 8, 16))
        self.cb_afs_live.pack(side=tk.LEFT, padx=6)
        ttk.Label(r1, text="陀螺量程 (°/s)").pack(side=tk.LEFT, padx=(10, 0))
        self.cb_gfs_live = ttk.Combobox(r1, width=8, state="readonly",
                                        values=(250, 500, 1000, 2000))
        self.cb_gfs_live.pack(side=tk.LEFT, padx=6)
        ttk.Button(r1, text="读取设备配置",
                   command=self._query_cfg).pack(side=tk.LEFT, padx=(12, 4))
        self.btn_push_all = ttk.Button(r1, text="下发到设备（免烧写）",
                                       command=self._push_all)
        self.btn_push_all.pack(side=tk.LEFT)
        flowify(r1)

        self.lbl_live = ttk.Label(box0, text="", foreground="#1a6b2f")
        self.lbl_live.pack(anchor="w", pady=(6, 0))

        # 采样率和量程已挪到上面的「在线配置」：它们现在存在设备 NVS 里，
        # 在这里改 sdkconfig 是不会生效的，只会误导人。真正只能编译期改的是
        # 芯片型号和 SPI / INT1 这几个硬件项。
        box1 = ttk.LabelFrame(wrap, text=" 硬件（编译期：改完需重新编译烧录） ",
                              padding=10)
        box1.grid(row=1, column=0, sticky="nsew", padx=(0, 10), pady=(0, 8))
        self.cb_chip = ttk.Combobox(box1, width=20, state="readonly",
                                    values=("LSM6DSO (0x6C)", "LSM6DS3 (0x69)",
                                            "LSM6DSV (0x70)"))
        self.sp_clk = ttk.Spinbox(box1, from_=1, to=10, width=10)
        self.sp_int1 = ttk.Spinbox(box1, from_=-1, to=48, width=10)
        for r, (lab, w) in enumerate([
                ("芯片型号", self.cb_chip),
                ("SPI 时钟 (MHz)", self.sp_clk), ("INT1 (DRDY) GPIO", self.sp_int1)]):
            ttk.Label(box1, text=lab).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, sticky="w", padx=8, pady=3)
        ttk.Label(box1, text="采样率 / 量程请用上面的「在线配置」下发，\n"
                             "改了这里不会生效（固件开机优先读 NVS）。",
                  foreground="#8a5a00", justify="left").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))

        box2 = ttk.LabelFrame(wrap, text=" Wi-Fi / UDP 实时传输 ", padding=10)
        box2.grid(row=1, column=1, sticky="nsew", pady=(0, 8))
        self.var_wifi = tk.BooleanVar(value=True)
        self.sp_ssid = ttk.Entry(box2, width=26)
        self.sp_pw = ttk.Entry(box2, width=26, show="*")
        self.sp_ip = ttk.Entry(box2, width=26)
        self.sp_tport = ttk.Spinbox(box2, from_=1, to=65535, width=12)
        self.sp_batch = ttk.Spinbox(box2, from_=1, to=40, width=12)
        ttk.Checkbutton(box2, text="启用 Wi-Fi UDP 推流",
                        variable=self.var_wifi).grid(row=0, column=0, columnspan=2,
                                                     sticky="w", pady=(0, 6))
        for r, (lab, w) in enumerate([
                ("SSID", self.sp_ssid), ("密码", self.sp_pw),
                ("目标主机 IP", self.sp_ip), ("目标端口", self.sp_tport),
                ("每包帧数", self.sp_batch)], start=1):
            ttk.Label(box2, text=lab).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, sticky="w", padx=8, pady=3)
        ttk.Button(box2, text="用本机 IP", width=9,
                   command=self._fill_local_ip).grid(row=3, column=2, sticky="w",
                                                     padx=(0, 4))
        self.lbl_local_ip = ttk.Label(box2, text="", foreground="#666")
        self.lbl_local_ip.grid(row=6, column=0, columnspan=3, sticky="w",
                               pady=(4, 0))
        ttk.Label(box2, text="填好后点左上角「在线配置」的「下发到设备（免烧写）」，"
                             "采样率/量程和 Wi-Fi 一起下发；回读值自动填回表单。",
                  foreground="#666", wraplength=400, justify="left").grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(8, 0))

        box3 = ttk.LabelFrame(wrap, text=" USB 与本地存储 ", padding=10)
        box3.grid(row=2, column=0, sticky="nsew", padx=(0, 10))
        self.var_usb = tk.BooleanVar(value=False)
        self.sp_mount = ttk.Entry(box3, width=20)
        self.sp_flush = ttk.Spinbox(box3, from_=512, to=16384, increment=512,
                                    width=12)
        ttk.Checkbutton(box3, text="上电默认开 USB 数据流",
                        variable=self.var_usb).grid(row=0, column=0, columnspan=2,
                                                    sticky="w", pady=(0, 6))
        for r, (lab, w) in enumerate([("挂载点", self.sp_mount),
                                      ("刷盘阈值 (B)", self.sp_flush)], start=1):
            ttk.Label(box3, text=lab).grid(row=r, column=0, sticky="w", pady=3)
            w.grid(row=r, column=1, sticky="w", padx=8, pady=3)

        box4 = ttk.LabelFrame(wrap, text=" 写入 sdkconfig（编译期默认值） ", padding=10)
        box4.grid(row=2, column=1, sticky="nsew")
        ttk.Label(box4, text="芯片 / SPI / INT1 / USB 是编译期配置，写入后要手动烧写。\n"
                             "采样率 / 量程 / Wi-Fi 参数都在「在线配置」里，\n"
                             "连上设备后点「下发到设备（免烧写）」一次全部下发。\n"
                             "这里的 sdkconfig 只是编译默认值，写入前自动备份。",
                  foreground="#444", justify="left").pack(anchor="w")
        rowb = ttk.Frame(box4)
        rowb.pack(anchor="w", pady=8)
        ttk.Button(rowb, text="读取当前配置",
                   command=self._load_config).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(rowb, text="写入 sdkconfig",
                   command=self._apply_config).pack(side=tk.LEFT)

        # 烧写按钮已移除：它要占着串口、还要在 WSL 和 Windows 之间来回搬，
        # 日常调参根本用不上。这里只留一块日志，看在线配置的读写结果。
        box5 = ttk.LabelFrame(wrap, text=" 设备日志 ", padding=10)
        box5.grid(row=3, column=0, columnspan=2, sticky="nsew")
        ttk.Label(box5, text="在线配置的读取 / 下发结果会显示在这里。",
                  foreground="#444").pack(anchor="w")
        self.log_txt = tk.Text(box5, height=7, bg="#111417", fg="#d6deeb",
                               insertbackground="#d6deeb", font=("Consolas", 9),
                               wrap="none")
        self.log_txt.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
        # 宽窗口两列并排；窄窗口自动叠成单列并靠滚动条纵向滚动
        _boxes = (box0, box1, box2, box3, box4, box5)
        _wide_pos = ((0, 0, 2, 0, 0), (1, 0, 1, 0, 10), (1, 1, 1, 0, 0),
                     (2, 0, 1, 0, 10), (2, 1, 1, 0, 0), (3, 0, 2, 0, 0))

        def _layout_boxes(_e=None):
            try:
                if not self.winfo_exists():
                    return
                cw = cv.winfo_width()
            except tk.TclError:
                return
            narrow = cw < 900
            for bx in _boxes:
                try:
                    bx.grid_forget()
                except tk.TclError:
                    pass
            if narrow:
                for r, bx in enumerate(_boxes):
                    bx.grid(row=r, column=0, columnspan=1, sticky="nsew",
                            padx=0, pady=(0, 8))
            else:
                for bx, (r, c, sp, pl, pr) in zip(_boxes, _wide_pos):
                    bx.grid(row=r, column=c, columnspan=sp, sticky="nsew",
                            padx=(pl, pr), pady=(0, 8))
            wrap.columnconfigure(0, weight=1)
            wrap.columnconfigure(1, weight=0 if narrow else 1)
            for r in range(len(_boxes)):
                wrap.rowconfigure(r, weight=1 if (not narrow and r == 3) else 0)
            _sync_scroll()

        cv.bind("<Configure>", lambda e: _layout_boxes(), add="+")
        wrap.bind("<Configure>", lambda e: _sync_scroll(), add="+")
        _layout_boxes()

    # ---------------- 在线配置（免烧写） ----------------

    # ---------------- 后台任务（别让界面卡在子进程 / 串口上） ----------------

    def _bg(self, work, done=None):
        """在后台线程跑 work()（允许阻塞），结果回主线程交给 done(result, error)。

        work 里**绝对不能碰 tkinter 控件**；done 在主线程跑，可以放心改界面。
        """
        self._busy += 1

        def runner():
            try:
                res, err = work(), None
            except Exception as e:                      # noqa: BLE001
                res, err = None, e
            try:
                self._bgq.put((done, res, err))
            except Exception:                           # noqa: BLE001
                pass

        threading.Thread(target=runner, daemon=True).start()

    def _poll_bg(self):
        """把后台结果搬回主线程。30 ms 一趟，空闲时几乎不占 CPU。"""
        try:
            while True:
                item = self._bgq.get_nowait()
                if item[0] == "log":
                    self._write_log(item[1])
                    continue
                done, res, err = item
                self._busy = max(0, self._busy - 1)
                if done is None:
                    continue
                try:
                    done(res, err)
                except Exception as e:                  # noqa: BLE001
                    self._write_log("[后台任务] %s" % e)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            self._poll_job = self.after(30, self._poll_bg)
        except tk.TclError:
            pass

    def _scan_ports(self):
        def work():
            return imu_list_ports()

        def done(ports, err):
            if err is not None or not ports:
                return
            self.cb_port.configure(values=tuple(ports))
            if not self.cb_port.get():
                self.cb_port.set(ports[0])

        self._bg(work, done)

    def _live_busy(self):
        """实时采集页是否正占着串口（含正在连接 / 正在收尾）。"""
        live = getattr(self.viewer, "imu_live", None)
        if live is None:
            return False
        busy = getattr(live, "busy", None)
        if busy is not None:
            return bool(busy)
        return bool(live.collecting and live.transport.get() == "USB 串口")

    @staticmethod
    def _drain(link, budget=0.4):
        """把驱动缓冲里积压的二进制流读空（最多 budget 秒）。

        原来只 read(65536) 一次就认为干净了，但驱动缓冲有 1 MB，双 IMU 全速时
        里面能堆几十 KB——接着读文本回显时会把这些二进制当文本扫一遍。
        """
        end = time.time() + budget
        while time.time() < end:
            try:
                if not link.read(65536):
                    return
            except Exception:                           # noqa: BLE001
                return

    @staticmethod
    def _read_text(link, timeout=1.2, until=None, grace=0.15):
        """攒一段回显。串口是流，可能混着二进制，直接按字节收。

        until 给了正则就在命中后提前收工（再多读 grace 秒等后续行），省得每条
        命令都白等满 timeout。可以在后台线程里调用。
        """
        if link is None:
            return b""
        buf = bytearray()
        end = time.time() + timeout
        hit = False
        while time.time() < end:
            chunk = link.read(4096)
            if not chunk:
                time.sleep(0.02)
                continue
            buf.extend(chunk)
            if until is not None and not hit and until.search(bytes(buf)):
                hit = True
                end = min(end, time.time() + grace)
        return bytes(buf)

    def _run_cmd(self, send, done, timeout=1.2, until=None, grace=0.15):
        """发命令 → 等回显 → 回主线程交给 done(data, error)。

        send 是 bytes（单条）或 bytes 列表（顺序下发，命令间留 0.15 s）。
        整段在后台线程里跑，主线程只负责最后的界面更新。
        """
        link = self.link
        if link is None:
            messagebox.showwarning("在线配置", "请先点「连接设备」", parent=self)
            return
        if self._busy:
            self._log("[在线] 上一条命令还没返回，先等一下")
            return
        parts = [send] if isinstance(send, (bytes, str)) else list(send)

        def work():
            for i, part in enumerate(parts):
                if i:
                    time.sleep(0.15)
                link.write(part)
            return self._read_text(link, timeout, until, grace)

        def wrapped(data, err):
            if self.link is not link:      # 等回显期间断开过，结果作废
                return
            done(data, err)

        self._bg(work, wrapped)

    @staticmethod
    def _parse_cfg_line(data):
        m = _CFG_RE.search(data)
        if not m:
            return None
        return int(m.group(1)), int(m.group(2)), int(m.group(3))

    def _connect(self):
        port = self.cb_port.get().strip()
        if not port:
            messagebox.showwarning("在线配置",
                                   "请先选择串口（点「刷新」重新枚举）",
                                   parent=self)
            return
        if self._live_busy():
            messagebox.showwarning(
                "在线配置",
                "「实时采集」页正在用串口采集。\n"
                "请先回那一页点「停止采集」，再回来连接。", parent=self)
            return
        if self._busy:
            self._log("[在线] 上一条命令还没返回，先等一下")
            return
        self.btn_conn.configure(state="disabled")
        self.lbl_dev.configure(text="正在连接 %s …" % port, foreground="#666")

        def work():
            # 板子若被 WSL 占用，Windows 侧打不开 COM 口，先还回来
            busid = imu_usbipd_busid() if os.name == "nt" else None
            if busid:
                imu_usbipd("detach", busid, log=self._log, timeout=8)
                time.sleep(0.4)
            link = imu_open_serial(port, 921600)
            # 配置期间要读纯文本回显，先把二进制流停掉并把积压读空
            try:
                link.write(b"stream usb off\r\n")
                time.sleep(0.2)
                self._drain(link)
            except Exception:                           # noqa: BLE001
                pass
            return link

        def done(link, err):
            if err is not None or link is None:
                self.btn_conn.configure(state="normal")
                self.lbl_dev.configure(text="未连接", foreground="#666")
                messagebox.showerror(
                    "连接失败",
                    "打不开 %s：%s\n\n若板子被 WSL 占用，先在命令行执行\n"
                    "usbipd detach --busid <BUSID>" % (port, err), parent=self)
                return
            self.link = link
            # 连上就开始报活：固件屏幕上的 HOST LINKED 靠这个心跳（见 ImuHeartbeat）
            self._start_heartbeat()
            self.btn_disc.configure(state="normal")
            self.cb_port.configure(state="disabled")
            self.lbl_dev.configure(text="已连接 %s" % port, foreground="#1a6b2f")
            self._query_cfg()

        self._bg(work, done)

    def _start_heartbeat(self):
        if self.link is None:
            return
        self._stop_heartbeat()
        try:
            self.hb = ImuHeartbeat(self.link)
            self.hb.start()
        except Exception as e:                          # noqa: BLE001
            self.hb = None
            self._log("[心跳] 启动失败：%s" % e)

    def _stop_heartbeat(self):
        hb = self.hb
        self.hb = None
        if hb is not None:
            hb.stop()
            try:
                hb.join(0.6)
            except Exception:                           # noqa: BLE001
                pass

    def _disconnect(self):
        link, hb = self.link, self.hb
        self.link = None
        self.hb = None
        # 界面立刻回位；停心跳要 join、还数据流要等 0.15 s，都丢后台
        self.btn_conn.configure(state="normal")
        self.btn_disc.configure(state="disabled")
        self.cb_port.configure(state="readonly")
        self.lbl_dev.configure(text="未连接", foreground="#666")
        self.lbl_fw.configure(text="")
        self.lbl_live.configure(text="")

        def work():
            # 先停心跳再关口：否则线程会往已经关掉的句柄上写
            if hb is not None:
                hb.stop()
                try:
                    hb.join(0.6)
                except Exception:                       # noqa: BLE001
                    pass
            if link is not None:
                try:
                    link.write(b"stream usb on\r\n")     # 把数据流还回去
                    time.sleep(0.15)
                except Exception:                       # noqa: BLE001
                    pass
                try:
                    link.close()
                except Exception:                       # noqa: BLE001
                    pass

        self._bg(work, None)

    @staticmethod
    def _parse_ver_line(data):
        """解析固件的 VER 回显行，返回 (版本, 构建时间) 或 None。"""
        m = re.search(rb"VER fw=(\S+) build=(.+)", data)
        if not m:
            return None
        build = m.group(2).decode("utf-8", "replace").strip()
        return m.group(1).decode("utf-8", "replace"), build

    def _show_fw_version(self, data):
        ver = self._parse_ver_line(data)
        if ver is None:
            self.lbl_fw.configure(
                text="固件版本：未知（旧版固件无版本号，需烧写新版）",
                foreground="#b3261e")
            return
        fw, build = ver

        def vt(s):
            try:
                return tuple(int(x) for x in str(s).split("."))
            except ValueError:
                return (0,)

        if vt(fw) < vt(MIN_FW_VERSION):
            self.lbl_fw.configure(
                text="设备固件 v%s（构建 %s）过旧，低于兼容版本 v%s，建议烧写"
                     % (fw, build, MIN_FW_VERSION), foreground="#b3261e")
        else:
            self.lbl_fw.configure(
                text="设备固件 v%s（构建 %s）✓ 兼容（上位机 v%s）"
                     % (fw, build, APP_VERSION), foreground="#1a6b2f")
        self._log("[在线] 设备固件 v%s 构建 %s" % (fw, build))

    def _query_cfg(self):
        def done(data, err):
            if err is not None:
                messagebox.showerror("读取失败", str(err), parent=self)
                return
            self._apply_cfg(data)

        # cfg 回显后面还紧跟一行 WIFI，命中 CFG 后再多等一会儿
        self._run_cmd(b"cfg\r\n", done, 1.2, until=_CFG_RE, grace=0.35)

    def _apply_cfg(self, data):
        self._show_fw_version(data)     # 顺带回读固件版本并显示
        parsed = self._parse_cfg_line(data)
        if parsed is None:
            self.lbl_live.configure(
                text="没读到设备配置——固件可能还是旧版（没有 cfg 命令）",
                foreground="#b3261e")
            self._log("[在线] cfg 无响应：%r" % data[-200:])
            return
        odr, afs, gfs = parsed
        for cb, v in ((self.cb_odr_live, odr), (self.cb_afs_live, afs),
                      (self.cb_gfs_live, gfs)):
            vals = [str(x) for x in cb.cget("values")]
            if str(v) not in vals:
                vals.append(str(v))
                cb.configure(values=tuple(vals))
            cb.set(str(v))
        self.lbl_live.configure(
            text="设备当前配置：ODR %d Hz · 加速度 ±%d g · 陀螺 ±%d °/s"
                 % (odr, afs, gfs), foreground="#1a6b2f")
        self._log("[在线] 设备配置 ODR=%d accfs=%d gyrfs=%d" % (odr, afs, gfs))
        # 新版固件的 cfg 回显会紧跟一行 WIFI，用它回填 Wi-Fi 表单
        wc = self._parse_wifi_line(data)
        if wc is not None:
            self.var_wifi.set(bool(wc["en"]))
            for w, val in ((self.sp_ssid, wc["ssid"]), (self.sp_ip, wc["ip"])):
                w.delete(0, "end")
                w.insert(0, val)
            for w, val in ((self.sp_tport, wc["port"]), (self.sp_batch, wc["batch"])):
                w.delete(0, "end")
                w.insert(0, str(val))
            self._update_ip_hint()

    def _push_cfg(self):
        if self.link is None:
            messagebox.showwarning("在线配置", "请先点「连接设备」", parent=self)
            return
        try:
            odr = int(self.cb_odr_live.get())
            afs = int(self.cb_afs_live.get())
            gfs = int(self.cb_gfs_live.get())
        except ValueError:
            messagebox.showerror("在线配置", "有数值项不是整数", parent=self)
            return
        if odr not in IMU_ODR_STEPS:
            messagebox.showerror(
                "在线配置",
                "ODR 只支持这几个档位（LSM6DSO 的硬件步进）：\n"
                "104 / 208 / 416 / 833 / 1666 / 3332 / 6664 Hz", parent=self)
            return
        cmd = "cfg set %d %d %d\r\n" % (odr, afs, gfs)

        def done(data, err):
            if err is not None:
                messagebox.showerror("下发失败", str(err), parent=self)
                return
            if b"ERR" in data:
                self.lbl_live.configure(text="设备拒绝了这组参数",
                                        foreground="#b3261e")
                self._log("[在线] 下发被拒：%r" % data[-300:])
                return
            self._log("[在线] 已下发 %s" % cmd.strip())
            self._query_cfg()          # 以设备回读为准，不信本地状态

        self._run_cmd(cmd.encode("ascii"), done, 1.5, until=_CFG_RE, grace=0.35)

    def _push_all(self):
        """一个按钮下发全部：采样率/量程 + Wi-Fi 六项，全程免烧写。"""
        if self.link is None:
            messagebox.showwarning("在线配置", "请先点「连接设备」", parent=self)
            return

        # --- 采样率 / 量程 ---
        try:
            odr = int(self.cb_odr_live.get())
            afs = int(self.cb_afs_live.get())
            gfs = int(self.cb_gfs_live.get())
        except ValueError:
            messagebox.showerror("在线配置", "有数值项不是整数", parent=self)
            return
        if odr not in IMU_ODR_STEPS:
            messagebox.showerror(
                "在线配置",
                "ODR 只支持这几个档位（LSM6DSO 的硬件步进）：\n"
                "104 / 208 / 416 / 833 / 1666 / 3332 / 6664 Hz", parent=self)
            return

        # --- Wi-Fi 六项 ---
        ssid = self.sp_ssid.get()
        pw = self.sp_pw.get()
        ip = self.sp_ip.get().strip()
        try:
            tport = int(self.sp_tport.get())
            batch = int(self.sp_batch.get())
        except ValueError:
            messagebox.showerror("在线配置", "目标端口 / 每包帧数不是整数", parent=self)
            return
        if not (1 <= tport <= 65535 and 1 <= batch <= 40):
            messagebox.showerror("在线配置", "端口 1-65535，每包帧数 1-40", parent=self)
            return
        if not ssid:
            messagebox.showerror("在线配置", "SSID 不能为空", parent=self)
            return
        if any("|" in v for v in (ssid, pw, ip)):
            messagebox.showerror("在线配置",
                                 "SSID / 密码 / IP 不能包含 '|' 字符", parent=self)
            return
        en = 1 if self.var_wifi.get() else 0

        # cfg 先下发（纯参数，不碰 Wi-Fi 驱动）；wifi set 一次原子下发，
        # 避免逐条改凭据触发 ESP_ERR_WIFI_STATE。两条命令间留足处理时间。
        cfg_cmd = "cfg set %d %d %d" % (odr, afs, gfs)
        wifi_cmd = "wifi set %s|%s|%s|%d|%d|%d" % (
            ssid, pw, ip, tport, batch, en)

        def done(data, err):
            if err is not None:
                messagebox.showerror("下发失败", str(err), parent=self)
                return
            if b"ERR" in data:
                messagebox.showerror(
                    "下发失败",
                    "设备拒绝了参数（固件可能还是旧版，需先烧写新版）：\n%s"
                    % data[-400:].decode("utf-8", "replace"), parent=self)
                self._log("[在线] 下发被拒：%r" % data[-400:])
                return
            self._log("[在线] 已一次下发 ODR=%d accfs=%d gyrfs=%d + Wi-Fi 六项"
                      % (odr, afs, gfs))
            self._query_cfg()          # 以设备回读为准，并回填 Wi-Fi 表单

        self._run_cmd([(cfg_cmd + "\r\n").encode("ascii"),
                       (wifi_cmd + "\r\n").encode("utf-8")],
                      done, 2.0, until=_WIFI_RE, grace=0.2)

    # ---------------- Wi-Fi 在线配置（免烧写） ----------------

    @staticmethod
    def _parse_wifi_line(data):
        """解析固件的 WIFI 回显行，返回 dict 或 None。"""
        m = _WIFI_RE.search(data)
        if not m:
            return None
        return {
            "en": int(m.group(1)),
            "ssid": m.group(2).decode("utf-8", "replace"),
            "ip": m.group(3).decode("utf-8", "replace"),
            "port": int(m.group(4)),
            "batch": int(m.group(5)),
            "conn": int(m.group(6)),
        }

    def _query_wifi(self):
        if self.link is None:
            messagebox.showwarning("Wi-Fi 在线配置", "请先在「在线配置」区点「连接设备」",
                                   parent=self)
            return

        def done(data, err):
            if err is not None:
                messagebox.showerror("读取失败", str(err), parent=self)
                return
            cfg = self._parse_wifi_line(data)
            if cfg is None:
                messagebox.showwarning(
                    "Wi-Fi 在线配置",
                    "没读到 Wi-Fi 配置——固件可能还是旧版（没有 wifi 命令）。\n"
                    "需要先重新编译烧录一次新版固件（根目录运行 .\\scripts\\idf.ps1 flash）。",
                    parent=self)
                self._log("[Wi-Fi] wifi 无响应：%r" % data[-200:])
                return
            self._apply_wifi(cfg)

        self._run_cmd(b"wifi\r\n", done, 1.2, until=_WIFI_RE, grace=0.1)

    def _apply_wifi(self, cfg):
        self.var_wifi.set(bool(cfg["en"]))
        for w, val in ((self.sp_ssid, cfg["ssid"]), (self.sp_ip, cfg["ip"])):
            w.delete(0, "end")
            w.insert(0, val)
        for w, val in ((self.sp_tport, cfg["port"]), (self.sp_batch, cfg["batch"])):
            w.delete(0, "end")
            w.insert(0, str(val))
        self._update_ip_hint()
        conn_txt = "已连上" if cfg["conn"] else "未连接"
        self._log("[Wi-Fi] 设备配置：en=%d ssid=%s -> %s:%d batch=%d（Wi-Fi %s）"
                  % (cfg["en"], cfg["ssid"], cfg["ip"], cfg["port"],
                     cfg["batch"], conn_txt))

    def _push_wifi(self):
        if self.link is None:
            messagebox.showwarning("Wi-Fi 在线配置", "请先在「在线配置」区点「连接设备」",
                                   parent=self)
            return
        ip = self.sp_ip.get().strip()
        ssid = self.sp_ssid.get()
        try:
            tport = int(self.sp_tport.get())
            batch = int(self.sp_batch.get())
        except ValueError:
            messagebox.showerror("Wi-Fi 在线配置", "目标端口 / 每包帧数不是整数", parent=self)
            return
        if not (1 <= tport <= 65535 and 1 <= batch <= 40):
            messagebox.showerror("Wi-Fi 在线配置", "端口 1-65535，每包帧数 1-40", parent=self)
            return
        if not ssid:
            messagebox.showerror("Wi-Fi 在线配置", "SSID 不能为空", parent=self)
            return
        pw = self.sp_pw.get()
        if "|" in ssid or "|" in pw or "|" in ip:
            messagebox.showerror("Wi-Fi 在线配置",
                                 "SSID / 密码 / IP 不能包含 '|' 字符", parent=self)
            return
        en = 1 if self.var_wifi.get() else 0
        # 一条原子命令下发全部 6 项：固件一次收齐再应用，避免逐条下发时
        # Wi-Fi 处于 connecting 反复 set_config 触发 ESP_ERR_WIFI_STATE。
        payload = "%s|%s|%s|%d|%d|%d" % (ssid, pw, ip, tport, batch, en)
        cmd = "wifi set " + payload

        def done(data, err):
            if err is not None:
                messagebox.showerror("下发失败", str(err), parent=self)
                return
            if b"ERR" in data:
                messagebox.showerror(
                    "Wi-Fi 下发失败", "设备拒绝了参数：\n%s"
                    % data[-300:].decode("utf-8", "replace"), parent=self)
                self._log("[Wi-Fi] 下发被拒：%r" % data[-300:])
                return
            self._log("[Wi-Fi] 已一次下发 6 项参数（立即生效并存入 NVS）")
            self._query_wifi()          # 以设备回读为准

        self._run_cmd((cmd + "\r\n").encode("utf-8"), done, 1.5,
                      until=_WIFI_RE, grace=0.1)

    # ---------------- 配置读写 ----------------

    def _project_dir(self):
        return self.project.get().strip().rstrip("\\/")

    def _sdk_path(self):
        return os.path.join(self._project_dir(), "sdkconfig")

    def _open_project(self):
        p = self._project_dir()
        try:
            if os.name == "nt":
                os.startfile(p)                         # noqa: S606
            else:
                subprocess.Popen(["xdg-open", p])
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("打开目录", str(e), parent=self)

    def _fill_local_ip(self):
        # 用户主动点「用本机 IP」：强制刷新，但同样走后台线程，别卡按钮 2 秒
        def done(ips):
            def apply():
                if not ips:
                    messagebox.showinfo("本机 IP", "没取到本机 IPv4，请手动填写",
                                        parent=self)
                    return
                self.sp_ip.delete(0, "end")
                self.sp_ip.insert(0, ips[0])
                self._update_ip_hint()
            try:
                self.after(0, apply)
            except Exception:                           # noqa: BLE001
                pass
        imu_local_ipv4_async(done, force=True,
                             pending=lambda: self._update_ip_hint())

    def _update_ip_hint(self):
        """本机 IP 提示：缓存命中直接填，缓存过期走后台线程，绝不卡 UI。

        原来这里同步调 imu_local_ipv4()，Windows 上首次要起 PowerShell 跑
        Get-NetIPAddress，实测 2.35 s——「设备配置」页打开慢就是它。现在
        页面先显示「检测中…」，查完再用 after 搬回主线程回填。
        """
        def paint(ips):
            try:
                self.lbl_local_ip.configure(
                    text="本机 IP：%s　（设备的「目标主机 IP」要填这里）"
                         % ("、".join(ips) if ips else "未取到"))
            except Exception:                           # noqa: BLE001
                pass

        def pending():
            try:
                self.lbl_local_ip.configure(text="本机 IP：检测中…")
            except Exception:                           # noqa: BLE001
                pass

        def done(ips):
            # callback 在后台线程里被调用，控件操作必须回主线程
            try:
                self.after(0, lambda: paint(ips))
            except Exception:                           # noqa: BLE001
                pass

        imu_local_ipv4_async(done, pending=pending)

    def _load_config(self, silent=False):
        path = self._sdk_path()
        if not os.path.isfile(path):
            if not silent:
                messagebox.showwarning("配置", "找不到 sdkconfig：\n%s" % path,
                                       parent=self)
            return
        cfg = ImuSdkConfig(path)
        self.cb_chip.set("LSM6DS3 (0x69)" if cfg.get_bool("IMU_CHIP_LSM6DS3")
                         else "LSM6DSV (0x70)" if cfg.get_bool("IMU_CHIP_LSM6DSV")
                         else "LSM6DSO (0x6C)")
        # ODR / 量程不再从 sdkconfig 读：设备上以 NVS 为准，只看「在线配置」。
        self.sp_clk.delete(0, "end")
        self.sp_clk.insert(0, str(cfg.get_int("IMU_SPI_CLOCK_MHZ", 10)))
        self.sp_int1.delete(0, "end")
        self.sp_int1.insert(0, str(cfg.get_int("IMU_INT1_GPIO", 14)))

        self.var_wifi.set(cfg.get_bool("IMU_WIFI_ENABLE"))
        for w, val in ((self.sp_ssid, cfg.get("IMU_WIFI_SSID") or ""),
                       (self.sp_pw, cfg.get("IMU_WIFI_PASSWORD") or ""),
                       (self.sp_ip, cfg.get("IMU_UDP_TARGET_IP") or "")):
            w.delete(0, "end")
            w.insert(0, val)
        for w, val in ((self.sp_tport, cfg.get_int("IMU_UDP_TARGET_PORT", 5005)),
                       (self.sp_batch, cfg.get_int("IMU_UDP_BATCH_FRAMES", 20))):
            w.delete(0, "end")
            w.insert(0, str(val))

        self.var_usb.set(cfg.get_bool("IMU_USB_STREAM_DEFAULT_ON"))
        self.sp_mount.delete(0, "end")
        self.sp_mount.insert(0, cfg.get("IMU_STORAGE_MOUNT_POINT") or "/storage")
        self.sp_flush.delete(0, "end")
        self.sp_flush.insert(0, str(cfg.get_int("IMU_STORAGE_FLUSH_BYTES", 4096)))
        self._update_ip_hint()
        self._log("[配置] 已读取 %s（UDP %s:%s）"
                  % (path, cfg.get("IMU_UDP_TARGET_IP"),
                     cfg.get("IMU_UDP_TARGET_PORT")))

    def _apply_config(self):
        path = self._sdk_path()
        if not os.path.isfile(path):
            messagebox.showwarning("配置", "找不到 sdkconfig：\n%s" % path, parent=self)
            return
        try:
            clk = int(self.sp_clk.get())
            int1 = int(self.sp_int1.get())
            tport = int(self.sp_tport.get())
            batch = int(self.sp_batch.get())
            flush = int(self.sp_flush.get())
        except ValueError:
            messagebox.showerror("配置", "有数值项不是整数，请检查", parent=self)
            return
        if not (1 <= tport <= 65535 and 1 <= batch <= 40 and 1 <= clk <= 10
                and -1 <= int1 <= 48 and 512 <= flush <= 16384):
            messagebox.showerror("配置",
                                 "端口 / 每包帧数 / SPI 时钟 / GPIO 超出范围",
                                 parent=self)
            return

        chip = self.cb_chip.get()
        # 故意不写 IMU_ODR_HZ / IMU_ACCEL_FS_G / IMU_GYRO_FS_DPS：
        # 这三项归「在线配置」管，写进 sdkconfig 也不会生效（固件开机优先读
        # NVS），只会让人以为改过了。保持文件里的原值不动。
        kv = {
            "IMU_SPI_CLOCK_MHZ": clk,
            "IMU_INT1_GPIO": int1,
            "IMU_WIFI_ENABLE": "y" if self.var_wifi.get() else None,
            "IMU_WIFI_SSID": '"%s"' % self.sp_ssid.get(),
            "IMU_WIFI_PASSWORD": '"%s"' % self.sp_pw.get(),
            "IMU_UDP_TARGET_IP": '"%s"' % self.sp_ip.get().strip(),
            "IMU_UDP_TARGET_PORT": tport,
            "IMU_UDP_BATCH_FRAMES": batch,
            "IMU_USB_STREAM_DEFAULT_ON": "y" if self.var_usb.get() else None,
            "IMU_STORAGE_MOUNT_POINT": '"%s"' % (self.sp_mount.get() or "/storage"),
            "IMU_STORAGE_FLUSH_BYTES": flush,
            "IMU_CHIP_LSM6DSO": "y" if chip.startswith("LSM6DSO") else None,
            "IMU_CHIP_LSM6DS3": "y" if chip.startswith("LSM6DS3") else None,
            "IMU_CHIP_LSM6DSV": "y" if chip.startswith("LSM6DSV") else None,
        }
        cfg = ImuSdkConfig(path)
        cfg.set_many(kv)
        try:
            bak = cfg.save()
        except Exception as e:                          # noqa: BLE001
            messagebox.showerror("写入失败", str(e), parent=self)
            return
        self._log("[配置] 已写入 sdkconfig（备份：%s）"
                  % (os.path.basename(bak) if bak else "无"))
        self._log("[配置] SPI 时钟=%d MHz  INT1 GPIO=%d  UDP %s:%d  每包 %d 帧"
                  % (clk, int1, self.sp_ip.get().strip(), tport, batch))
        self._update_ip_hint()
        messagebox.showinfo(
            "配置已写入",
            "已更新 sdkconfig。\n\n"
            "芯片 / SPI / INT1 / USB 是编译期配置，要在电脑上重新编译烧录才生效"
            "（仓库根目录运行 .\\scripts\\idf.ps1 flash monitor）。\n\n"
            "采样率 / 量程 用「在线配置」下发，Wi-Fi 参数用 Wi-Fi 区的"
            "「下发到设备」，都不用烧写（已存入设备 NVS）。",
            parent=self)

    # ---------------- 日志 ----------------

    def _log(self, s):
        """写日志。usbipd 的 log 回调是在后台线程里被调用的，所以统一走队列，
        由 _poll_bg 搬回主线程再插进 Text 控件。"""
        try:
            self._bgq.put(("log", str(s).rstrip()))
        except Exception:                               # noqa: BLE001
            pass

    def _write_log(self, s):
        try:
            self.log_txt.insert("end", str(s).rstrip() + "\n")
            self.log_txt.see("end")
        except tk.TclError:
            pass
