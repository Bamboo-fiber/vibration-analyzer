# -*- coding: utf-8 -*-
"""数据源：串口原始读取、串口 / UDP / 演示三种采集线程。

拆分自原 grid_viewer.py，函数体未改动；改算法只改这里。
"""

import os
import socket
import threading
import time
import numpy as np

from waveanalyzer.imu.protocol import imu_parse_buffer, imu_parse_stream

__all__ = ["ImuRawSerial", "imu_open_serial", "ImuSource", "ImuUdpSource", "ImuSerialSource", "ImuDemoSource"]


class ImuRawSerial:
    """不依赖 pyserial 的串口（本工程 USB 是 ESP32-S3 原生 USB-CDC，
    波特率对吞吐没影响，所以没装 pyserial 也能收 416 Hz 数据流）。"""

    def __init__(self, port, baud=921600):
        self.port = port
        self.baud = int(baud)
        if os.name == "nt":
            p = port if port.startswith("\\\\") else "\\\\.\\" + port
            self.fd = os.open(p, os.O_RDWR | getattr(os, "O_BINARY", 0))
            self._setup_win_comm()
        else:
            self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY)
            self._set_termios()

    def _setup_win_comm(self):
        """os.open 打开 COM 口**不会设波特率**，DCB 停在默认 9600——416 Hz
        × 33 B ≈ 13.7 KB/s 会被压到 700 B/s 左右。这里显式写 DCB，并把读
        超时改成「有多少读多少」，否则 os.read 会阻塞到读满缓冲区。"""
        try:
            import ctypes
            import msvcrt
            from ctypes import byref, windll
            from ctypes import wintypes

            class DCB(ctypes.Structure):
                _fields_ = [
                    ("DCBlength", wintypes.DWORD),
                    ("BaudRate", wintypes.DWORD),
                    ("flags", wintypes.DWORD),
                    ("wReserved", wintypes.WORD),
                    ("XonLim", wintypes.WORD),
                    ("XoffLim", wintypes.WORD),
                    ("ByteSize", wintypes.BYTE),
                    ("Parity", wintypes.BYTE),
                    ("StopBits", wintypes.BYTE),
                    ("XonChar", ctypes.c_char),
                    ("XoffChar", ctypes.c_char),
                    ("ErrorChar", ctypes.c_char),
                    ("EofChar", ctypes.c_char),
                    ("EvtChar", ctypes.c_char),
                    ("wReserved1", wintypes.WORD),
                ]

            class COMMTIMEOUTS(ctypes.Structure):
                _fields_ = [
                    ("ReadIntervalTimeout", wintypes.DWORD),
                    ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
                    ("ReadTotalTimeoutConstant", wintypes.DWORD),
                    ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
                    ("WriteTotalTimeoutConstant", wintypes.DWORD),
                ]

            k32 = windll.kernel32
            h = msvcrt.get_osfhandle(self.fd)
            k32.SetupComm(h, 1 << 16, 1 << 16)
            dcb = DCB()
            dcb.DCBlength = ctypes.sizeof(DCB)
            if k32.GetCommState(h, byref(dcb)):
                dcb.BaudRate = self.baud
                dcb.ByteSize = 8
                dcb.Parity = 0                       # NOPARITY
                dcb.StopBits = 0                     # ONESTOPBIT
                dcb.flags = 0x1011                   # fBinary | DTR_EN | RTS_EN
                k32.SetCommState(h, byref(dcb))
            # 立即返回已到达的数据，不等到读满
            k32.SetCommTimeouts(h, byref(COMMTIMEOUTS(0xFFFFFFFF, 0, 0, 0, 0)))
        except Exception:                            # noqa: BLE001
            pass

    def _set_termios(self):
        try:
            import termios
            speed = getattr(termios, "B%d" % self.baud, termios.B115200)
            attr = termios.tcgetattr(self.fd)
            attr[0] = 0
            attr[1] = 0
            attr[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attr[3] = 0
            attr[4] = speed
            attr[5] = speed
            attr[6][termios.VMIN] = 0
            attr[6][termios.VTIME] = 1
            termios.tcsetattr(self.fd, termios.TCSANOW, attr)
        except Exception:                               # noqa: BLE001
            pass

    def read(self, n=1024):
        try:
            return os.read(self.fd, n)
        except OSError:
            return b""

    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        os.write(self.fd, data)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass




def imu_open_serial(port, baud):
    try:
        import serial                                   # pyserial 优先
        return serial.Serial(port, int(baud), timeout=0.2)
    except ImportError:
        return ImuRawSerial(port, baud)




class ImuSource(threading.Thread):
    """采集线程基类：把帧交给 sink，把文本交给 text_out。"""

    daemon = True

    def __init__(self, sink, text_out=None):
        super().__init__(daemon=True)
        self.sink = sink
        self.text_out = text_out
        self._stop_evt = threading.Event()
        self.error = None

    def stop(self):
        self._stop_evt.set()

    @property
    def stopped(self):
        return self._stop_evt.is_set()

    def deliver(self, frames, drops=0):
        if frames or drops:
            self.sink(frames, drops)




class ImuUdpSource(ImuSource):
    def __init__(self, port, sink, text_out=None):
        super().__init__(sink, text_out)
        self.port = int(port)

    def run(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", self.port))
            sock.settimeout(0.3)
        except OSError as e:
            self.error = "无法监听 UDP %d：%s" % (self.port, e)
            sock.close()
            return
        while not self.stopped:
            try:
                data, _addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError as e:
                self.error = "UDP 接收出错：%s" % e
                break
            frames, _rest = imu_parse_buffer(bytearray(data))
            self.deliver(frames)
        sock.close()




class ImuSerialSource(ImuSource):
    def __init__(self, link, sink, text_out=None):
        super().__init__(sink, text_out)
        self.link = link
        self._seq = 0
        self._pstate = {}

    def run(self):
        # 固件里 CONFIG_IMU_USB_STREAM_DEFAULT_ON 默认是 n，上电不会往 USB 推
        # 二进制流——此时串口能打开、能读，但一帧数据都没有。这里主动发一次
        # 控制台命令把它打开（重复发是幂等的，回显文本由解析器自动跳过）。
        try:
            self.link.write(b"stream usb on\r\n")
            time.sleep(0.1)
        except Exception:                               # noqa: BLE001
            pass
        buf = bytearray()
        txt = ""
        try:
            while not self.stopped:
                chunk = self.link.read(8192)
                if not chunk:
                    time.sleep(0.005)      # COM 句柄无超时，空读不能忙等
                    continue
                buf.extend(chunk)
                frames, rest, self._seq, drops = imu_parse_stream(
                    buf, self._seq, self._pstate)
                buf = bytearray(rest)
                self.deliver(frames, drops)
                # 二进制采样里偶尔会出现可打印字节，只有大半是文本才当控制台
                # 输出，否则会把固件回显搅成一堆乱码。
                textish = sum(1 for b in chunk
                              if b in (9, 10, 13) or 32 <= b < 127)
                if textish * 4 < len(chunk) * 3:
                    continue
                s = "".join(ch for ch in chunk.decode("utf-8", "ignore")
                            if ch in "\r\n\t" or 32 <= ord(ch) < 127)
                if s.strip():
                    txt += s
                    if "\n" in txt and self.text_out:
                        self.text_out(txt)
                        txt = ""
        except Exception as e:                          # noqa: BLE001
            # 原来这里只有 finally：COM 口被抢、设备复位、读超时都会让线程
            # 静默退出，界面却还显示「采集中」，帧率就一直卡在 0 不报错。
            # 现在把原因记下来，_tick 会弹窗并自动停止。
            if not self.stopped:
                self.error = "串口采集中断：%s" % e
        finally:
            # 必须关掉句柄：否则停止采集后 COM 口仍被本进程占着，
            # usbipd attach 会失败（而烧写需要串口在 WSL 侧）。
            try:
                self.link.close()
            except Exception:                           # noqa: BLE001
                pass




class ImuDemoSource(ImuSource):
    """没接硬件时自检用：按设定帧率生成六轴正弦 + 噪声。"""

    def __init__(self, rate_hz, sink):
        super().__init__(sink)
        self.rate = max(1, int(rate_hz))

    def run(self):
        period = 1.0 / self.rate
        t0 = time.time()
        n = 0
        rng = np.random.default_rng(7)
        while not self.stopped:
            now = time.time() - t0
            want = int(now * self.rate)
            produce = min(max(0, want - n), max(8, self.rate // 5))
            if produce <= 0:
                time.sleep(0.01)
                continue
            idx = np.arange(n, n + produce)
            tt = idx * period
            acc = np.stack([600 * np.sin(2 * np.pi * 0.4 * tt + i)
                            for i in range(3)], axis=1)
            gyr = np.stack([400 * np.sin(2 * np.pi * 0.2 * tt + i)
                            for i in range(3)], axis=1)
            acc += rng.normal(0, 12, acc.shape)
            gyr += rng.normal(0, 8, gyr.shape)
            ts = (idx * period * 1e6).astype(np.int64)
            self.deliver([((n + i) & 0xFFFF, int(ts[i]),
                           tuple(int(v) for v in acc[i]),
                           tuple(int(v) for v in gyr[i]), 1)
                          for i in range(produce)])
            n += produce
