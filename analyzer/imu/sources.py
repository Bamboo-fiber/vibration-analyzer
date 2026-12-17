# -*- coding: utf-8 -*-
"""数据源：串口原始读取、串口 / UDP / 演示三种采集线程。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import os
import socket
import threading
import time
import numpy as np

from analyzer.imu.protocol import imu_parse_buffer, imu_parse_stream

__all__ = ["ImuRawSerial", "imu_open_serial", "ImuSource", "ImuUdpSource", "ImuSerialSource", "ImuDemoSource", "ImuHeartbeat"]


class ImuRawSerial:
    """不依赖 pyserial 的串口（本工程 USB 是 ESP32-S3 原生 USB-CDC，
    波特率对吞吐没影响，所以没装 pyserial 也能收 416 Hz 数据流）。"""

    # DCB.flags 是一个**位域**，不是随便拼的整数。按 Windows 定义：
    #   fBinary 0x0001 | fParity 0x0002 | fOutxCtsFlow 0x0004 | fOutxDsrFlow 0x0008
    #   fInX 0x0010 | fOutX 0x0020 | fNull 0x0040
    #   fRtsControl 0x0180（RTS_CONTROL_ENABLE = 0x0080）
    #   fAbortOnError 0x0200 | fDummy2 0x07FFFC00
    #   fDtrControl 0x18000000（DTR_CONTROL_ENABLE = 0x08000000）
    # 这里必须把 fInX / fOutX / fOutxCtsFlow / fOutxDsrFlow 全部清掉：IMU 推的是
    # 原始 int16 二进制，字节值 0x11/0x13 在数据里随时会出现。开着 fInX 时驱动
    # 会把收到的 0x13 当成 XOFF 而**暂停接收**，直到等到一个 0x11 才恢复——表现
    # 就是「安静时好好的，一甩 IMU 就丢帧甚至彻底停流」。
    _DCB_F_BINARY = 0x00000001
    _DCB_F_RTS_ENABLE = 0x00000080
    _DCB_F_DTR_ENABLE = 0x08000000

    def __init__(self, port, baud=921600):
        self.port = port
        self.baud = int(baud)
        self.error = None
        self._err_streak = 0
        # 写锁：心跳线程和主线程发命令会同时写同一个句柄，不加锁两条命令的
        # 字节可能交叉（"cfg\r\n" 变成 "cpinng"）。
        self._wb_lock = threading.Lock()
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
            # 驱动层缓冲：3332 Hz × 12 B ≈ 40 KB/s，64 KB 只够顶 1.6 秒；
            # 主线程偶尔卡一下就会溢出丢字节。给到 1 MB（约 26 秒余量）。
            k32.SetupComm(h, 1 << 20, 1 << 16)
            dcb = DCB()
            dcb.DCBlength = ctypes.sizeof(DCB)
            k32.GetCommState(h, byref(dcb))     # 取回当前值兜底，下面逐项覆盖
            dcb.BaudRate = self.baud
            dcb.ByteSize = 8
            dcb.Parity = 0                       # NOPARITY
            dcb.StopBits = 0                     # ONESTOPBIT
            # 只留 fBinary + RTS/DTR 使能；**所有流控位一律清零**。
            # 原来写的 0x1011 里含 0x0010 = fInX，等于打开 XON/XOFF 输入流控，
            # 驱动会把 IMU 二进制里的 0x13 当 XOFF 而暂停接收——甩 IMU 就丢帧/
            # 停流的根因就在这里。
            dcb.flags = (self._DCB_F_BINARY | self._DCB_F_RTS_ENABLE
                         | self._DCB_F_DTR_ENABLE)
            dcb.XonLim = 0
            dcb.XoffLim = 0
            dcb.XonChar = b"\x00"
            dcb.XoffChar = b"\x00"
            dcb.ErrorChar = b"\x00"
            dcb.EofChar = b"\x00"
            dcb.EvtChar = b"\x00"
            k32.SetCommState(h, byref(dcb))
            # 立即返回已到达的数据，不等到读满
            # 写超时给 500 ms：原来写超时也是 0（= 永不超时），设备不收或
            # 缓冲满时 os.write 会一直挂着，而写锁是在 os.write 外面拿的——
            # 一挂住，心跳线程就把写锁永久占了，主线程所有命令都发不出去。
            k32.SetCommTimeouts(h, byref(COMMTIMEOUTS(0xFFFFFFFF, 0, 0, 0, 500)))
            # 清掉打开前积压的旧数据和错误状态，避免开流瞬间解析到半截包
            k32.PurgeComm(h, 0x000C)             # PURGE_RXCLEAR | PURGE_TXCLEAR
        except Exception as e:                   # noqa: BLE001
            # 以前这里静默 pass：DCB 没设上就退回默认 9600 + 流控，表现为
            # 「能连上但数据断断续续」，很难查。记下来让上层能报出来。
            self.error = "串口参数设置失败：%s" % e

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
            data = os.read(self.fd, n)
        except OSError as e:
            # 以前这里无条件吞掉异常返回 b""：句柄失效（设备复位/被别的进程抢走）
            # 时采集线程会一直「空读 + sleep」死循环，界面显示采集中但帧率恒为 0，
            # 看着就像上位机卡死。连续失败若干次就抛出去，让线程报错收尾。
            self._err_streak += 1
            if self._err_streak > 50:
                raise OSError("串口读取连续失败：%s" % e) from e
            return b""
        self._err_streak = 0
        return data

    def write(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        with self._wb_lock:
            os.write(self.fd, data)

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass




def imu_open_serial(port, baud):
    try:
        import serial                                   # pyserial 优先
        link = serial.Serial(port, int(baud), timeout=0.2, write_timeout=0.5)
    except ImportError:
        return ImuRawSerial(port, baud)
    # 给 pyserial 也补一把写锁：心跳线程和主线程共用同一个句柄写命令。
    # write_timeout 同样不能是 None——写阻塞时会把写锁一直占着。
    lock = threading.Lock()
    raw_write = link.write

    def _locked_write(data):
        with lock:
            return raw_write(data)

    try:
        link.write = _locked_write
        link._wb_lock = lock
    except Exception:                                   # noqa: BLE001
        pass
    return link




class ImuHeartbeat(threading.Thread):
    """上位机心跳：连着串口时每秒发一行 ``ping``。

    ESP32-S3 的 USB Serial/JTAG 外设不暴露 DTR/RTS，固件没法自己判断上位机
    有没有打开串口，所以由这边主动报活：固件超过 2.5 秒没收到 ping 就在屏幕上
    显示 HOST --，收到就显示 HOST LINKED。

    ping 在固件里是**静默**的（不回显），所以它不会搅乱二进制数据流；旧固件
    不认识这条命令，会回一行 "Unknown command"，解析器会当文本跳过。

    写串口由 ``link.write`` 自己加锁（见 ImuRawSerial / imu_open_serial），这里
    **绝不能再套一层**：threading.Lock 不可重入，同一把锁连拿两次会死锁——心跳
    线程会永久占住写锁，之后主线程任何一条命令都发不出去，界面表现就是
    「一连接设备就卡死」。
    """

    daemon = True

    def __init__(self, link, interval=1.0):
        super().__init__(daemon=True)
        self.link = link
        self.interval = float(interval)
        self._stop_evt = threading.Event()
        self.error = None
        if getattr(link, "_wb_lock", None) is None:
            # link 自己不带写锁（比如测试里的假串口）：给它补一把，
            # 保证心跳和主线程发的命令字节不会交叉成 "cpinng"。
            lock = threading.Lock()
            raw = link.write

            def locked(data, _raw=raw, _lock=lock):
                with _lock:
                    return _raw(data)

            try:
                link.write = locked
                link._wb_lock = lock
            except Exception:                           # noqa: BLE001
                pass

    def stop(self):
        self._stop_evt.set()

    @property
    def stopped(self):
        return self._stop_evt.is_set()

    def _send(self):
        self.link.write(b"ping\r\n")

    def run(self):
        while not self.stopped:
            try:
                self._send()
            except Exception as e:                      # noqa: BLE001
                # 句柄已关 / 设备被拔走：静默退出，采集线程自己会报错。
                if not self.stopped:
                    self.error = "心跳发送失败：%s" % e
                return
            self._stop_evt.wait(self.interval)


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
