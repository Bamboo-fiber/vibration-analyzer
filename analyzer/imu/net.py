# -*- coding: utf-8 -*-
"""本机网络：串口枚举、本机 IPv4 挑选（过滤虚拟网卡）、路径转换。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import glob
import os
import re
import socket
import subprocess
import threading
import time


__all__ = ["_NO_CONSOLE", "_IPV4_CACHE", "imu_list_ports", "imu_local_ipv4",
           "imu_local_ipv4_async", "imu_to_posix"]


def imu_list_ports():
    """可用串口列表（pyserial 优先，没有就读注册表 / /dev）。"""
    try:
        import serial.tools.list_ports as lp
        return [p.device for p in lp.comports()]
    except Exception:                                   # noqa: BLE001
        pass
    if os.name == "nt":
        import winreg
        out = []
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                 r"HARDWARE\DEVICEMAP\SERIALCOMM")
            i = 0
            while True:
                try:
                    _n, val, _t = winreg.EnumValue(key, i)
                except OSError:
                    break
                out.append(str(val))
                i += 1
        except OSError:
            pass
        return sorted(set(out))
    return sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))




# 子进程一律不弹控制台窗口（Windows）。v2.3.4 漏了这个标志，导致每切一次
# 设备配置页就闪一个 PowerShell 窗口，还会同步阻塞 UI 线程让波形卡顿。
_NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0



# 本机 IP 缓存：切页会调 imu_local_ipv4()，不能每次都同步启一个 PowerShell
# （进程启动约 0.3~1s，卡 UI）。IP 很少变，缓存 60 秒；点「用本机 IP」时
# 走 force=True 强制刷新，保证拿到刚切换网络后的地址。
_IPV4_CACHE = {"ts": 0.0, "ips": []}




def _is_wsl():
    """是否跑在 WSL 里（内核串里带 microsoft）。"""
    try:
        with open("/proc/sys/kernel/osrelease", "r", encoding="utf-8") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


def _posix_iface_pairs():
    """Linux: [(ip, iface)]，取自 `ip -4 -o addr`；拿不到就退回 socket。"""
    pairs = []
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                             capture_output=True, text=True, timeout=4)
        # 2: eth0    inet 172.23.56.195/20 brd ... scope global eth0
        for line in out.stdout.splitlines():
            m = re.search(r"^\s*\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)", line)
            if m:
                pairs.append((m.group(2), m.group(1)))
    except Exception:                                   # noqa: BLE001
        pass
    if not pairs:
        ips = set()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
            s.close()
        except OSError:
            pass
        pairs = [(ip, "") for ip in ips]
    return pairs


def _wsl_host_ipv4():
    """WSL: 拿 Windows 主机的 IPv4——板子只能发到主机，再由 portproxy 转进 WSL。

    WSL2 默认 NAT，局域网设备访问不到 172.x 的 WSL 地址，所以「目标主机 IP」
    必须填 Windows 主机的地址（配合 scripts/wsl-portproxy.ps1 转发 5005）。
    """
    for exe in ("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
                "powershell.exe"):
        try:
            ps = (
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                "Get-NetIPAddress -AddressFamily IPv4 | "
                "Where-Object { $_.IPAddress -ne '127.0.0.1' } | "
                "ForEach-Object { \"$($_.IPAddress)|$($_.InterfaceAlias)\" }"
            )
            out = subprocess.run([exe, "-NoProfile", "-Command", ps],
                                 capture_output=True, text=True, timeout=6,
                                 encoding="utf-8", errors="replace")
            pairs = []
            for line in out.stdout.splitlines():
                if "|" in line:
                    ip, _, name = line.partition("|")
                    pairs.append((ip.strip(), (name.strip() + " (windows host)").strip()))
            if pairs:
                return pairs
        except Exception:                               # noqa: BLE001
            continue
    return []


def imu_local_ipv4(force=False):
    """本机 IPv4 候选（真实物理网卡优先）。

    VMware / WSL / Docker / 蓝牙 / APIPA 这些虚拟网卡的地址不能当目标主机 IP——
    它们排到前面时，板子的 UDP 会发到一个没人监听的地址，表现就是"0 帧"。
    Windows 用 PowerShell 取「网卡名 → IP」；Linux 用 `ip -4 -o addr`；
    在 WSL 里额外把 Windows 主机地址排在最前（板子只到得了主机）。
    结果缓存 60 秒且不弹控制台窗口；force=True 跳过缓存。
    """
    _now = time.monotonic()
    if not force and _IPV4_CACHE["ips"] and _now - _IPV4_CACHE["ts"] < 60.0:
        return list(_IPV4_CACHE["ips"])

    virt_marks = ("vmware", "virtual", "vethernet", "wsl", "docker",
                  "hyper-v", "loopback", "bluetooth", "蓝牙", "tunnel",
                  "vpn", "tap", "虚拟")

    def is_virtual(name):
        low = (name or "").lower()
        return any(m in low for m in virt_marks)

    def rank_name(name, ip):
        low = (name or "").lower()
        # WSL 里 Windows 主机的地址排最前：板子只到得了主机，再由 portproxy 转进来
        if "windows host" in low:
            return -1
        # 真实无线网卡排第一（板子连 Wi-Fi 时和它在同一网段）
        if ("wlan" in low or "wl" == low[:2] or "wi-fi" in low or "无线" in name
                or "wireless" in low):
            return 0
        if "ethernet" in low or "以太" in name or "本地连接" in name or low[:3] in ("eth", "eno", "enp"):
            return 1
        return 2

    pairs = []          # [(ip, iface_name)]
    if os.name == "nt":
        try:
            import subprocess
            ps = (
                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
                "Get-NetIPAddress -AddressFamily IPv4 | "
                "Where-Object { $_.IPAddress -ne '127.0.0.1' } | "
                "ForEach-Object { \"$($_.IPAddress)|$($_.InterfaceAlias)\" }"
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=6,
                encoding="utf-8", errors="replace",
                creationflags=_NO_CONSOLE)
            for line in out.stdout.splitlines():
                if "|" in line:
                    ip, _, name = line.partition("|")
                    pairs.append((ip.strip(), name.strip()))
        except Exception:                               # noqa: BLE001
            pass
    else:
        pairs = _posix_iface_pairs()
        if _is_wsl():
            # NAT 模式下 172.x 的 WSL 地址外网不可达，主机地址才是板子能发的
            pairs = _wsl_host_ipv4() + pairs

    if not pairs:
        # 兜底：socket 方式拿地址，但没有网卡名，只能靠地址段粗筛
        ips = set()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ips.add(s.getsockname()[0])
            s.close()
        except OSError:
            pass
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ips.add(info[4][0])
        except OSError:
            pass
        pairs = [(ip, "") for ip in ips]

    # 过滤：回环、APIPA、虚拟网卡
    real = [(ip, name) for ip, name in pairs
            if not ip.startswith("127.")
            and not ip.startswith("169.254.")
            and not is_virtual(name)]

    real.sort(key=lambda p: (rank_name(p[1], p[0]), p[0]))
    _IPV4_CACHE["ips"] = [ip for ip, _ in real]
    _IPV4_CACHE["ts"] = time.monotonic()
    return list(_IPV4_CACHE["ips"])




def imu_to_posix(p):
    """Windows 侧路径 → WSL 里的路径（构建命令要用）。"""
    p = p.replace("\\", "/")
    low = p.lower()
    if low.startswith("//wsl.localhost/") or low.startswith("//wsl$/"):
        parts = p.split("/", 4)
        return "/" + parts[4] if len(parts) > 4 else p
    m = re.match(r"^([A-Za-z]):/(.*)$", p)
    if m:
        return "/mnt/%s/%s" % (m.group(1).lower(), m.group(2))
    return p


def imu_local_ipv4_async(callback, force=False, pending=None):
    """不阻塞地取本机 IPv4，结果交给 callback(ips)。

    imu_local_ipv4() 在 Windows 上要同步起一个 PowerShell 跑 Get-NetIPAddress，
    实测首次 2.35 s。页面构造时直接调它会把 UI 线程卡住（切到「设备配置」
    页要等两秒）。这里缓存命中就立刻回调，缓存过期就丢到后台线程查；
    调用方负责把 callback 里的控件操作用 widget.after() 搬回主线程。
    """
    if not force and _IPV4_CACHE["ips"] and \
            time.monotonic() - _IPV4_CACHE["ts"] < 60.0:
        callback(list(_IPV4_CACHE["ips"]))
        return

    if pending is not None:
        try:
            pending()                 # 让界面先显示「检测中…」
        except Exception:              # noqa: BLE001
            pass

    def worker():
        try:
            ips = imu_local_ipv4(force=force)
        except Exception:                               # noqa: BLE001
            ips = []
        try:
            callback(ips)
        except Exception:                               # noqa: BLE001
            pass

    threading.Thread(target=worker, daemon=True, name="imu-ipv4").start()
