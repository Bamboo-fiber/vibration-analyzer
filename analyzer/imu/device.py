# -*- coding: utf-8 -*-
"""设备参数：ODR/量程/换算表、sdkconfig 读写、usbipd 挂载。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import os
import re
import shutil
import subprocess
import sys
import time

from analyzer.imu.net import _NO_CONSOLE

__all__ = ["IMU_ACCEL_LSB_MG", "IMU_GYRO_LSB_MDPS", "IMU_ODR_STEPS", "IMU_PROJECT_DEFAULT", "imu_usbipd_busid", "imu_usbipd", "ImuSdkConfig"]


IMU_ACCEL_LSB_MG = {2: 0.061, 4: 0.122, 8: 0.244, 16: 0.488}


IMU_GYRO_LSB_MDPS = {250: 8.75, 500: 17.5, 1000: 35.0, 2000: 70.0}


# LSM6DSO 的 ODR 档位（CTRL1_XL / CTRL2_G 的 ODR[3:0] 编码 0x04~0x0A）。
# 注意最高档是 6.66 kHz，固件里认的整数是 6664（不是 6667）——驱动 encode_odr()
# 只接受这几个值，别的会在初始化时报 "unsupported ODR"。
IMU_ODR_STEPS = (104, 208, 416, 833, 1666, 3332, 6664)


def _default_project():
    """固件工程默认目录：仓库里的 firmware/esp32。

    源码运行时就在仓库根下；PyInstaller 打包后 __file__ 指向临时解包目录，
    所以要额外按 exe 所在位置找（exe 在 dist/ 时上一级就是仓库根，也兼容
    直接把 exe 放在仓库根的情况）。都找不到时返回旧路径兜底，用户可在界面
    的「工程目录」里手动指定。
    """
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    candidates = [
        os.path.join(here, "firmware", "esp32"),
        os.path.join(os.getcwd(), "firmware", "esp32"),
    ]
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.insert(0, os.path.join(os.path.dirname(exe_dir), "firmware", "esp32"))
        candidates.insert(1, os.path.join(exe_dir, "firmware", "esp32"))
    for cand in candidates:
        if os.path.isdir(cand):
            return cand
    return os.path.expanduser(os.path.join("~", "projects", "vibration-analyzer",
                                           "firmware", "esp32"))


IMU_PROJECT_DEFAULT = _default_project()




def imu_usbipd_busid(timeout=5):
    """找到 ESP32-S3（303a:1001 / USB JTAG）在 usbipd 里的 BUSID。

    timeout 是硬上限：usbipd 没装、WSL 挂着或服务卡住时，subprocess 会一直等，
    而这个函数是在 UI 线程里被调用的——等 15 秒界面就是「未响应」。
    """
    if os.name != "nt":
        return None
    try:
        out = subprocess.run(["usbipd", "list"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, creationflags=_NO_CONSOLE).stdout
    except Exception:                                   # noqa: BLE001
        return None
    for line in out.splitlines():
        low = line.lower()
        if "303a:1001" in low or "usb jtag" in low or "jtag/serial" in low:
            parts = line.split()
            if parts and parts[0].count("-") == 1 and parts[0][0].isdigit():
                return parts[0]
    return None




def imu_usbipd(state, busid, log=None, timeout=10):
    """把串口在 Windows ↔ WSL 之间搬。

    烧写走 WSL 里的 idf.py，必须有 /dev/ttyACM0；实时采集走 Windows 的 COMx，
    两边互斥。state 取 "attach"（→WSL）/ "detach"（→Windows）。

    timeout 是硬上限：原来给的是 90 秒，usbipd 一卡住 UI 就冻死了。
    """
    if os.name != "nt" or not busid:
        return False
    cmd = ["usbipd", state]
    if state == "attach":
        cmd += ["--wsl"]
    cmd += ["--busid", busid]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=_NO_CONSOLE)
        if r.returncode != 0 and log:
            msg = ((r.stderr or r.stdout) or "").strip().splitlines()
            log("[usbipd] %s 失败：%s"
                % (state, msg[-1][:180] if msg else "未知错误"))
        return r.returncode == 0
    except Exception as e:                              # noqa: BLE001
        if log:
            log("[usbipd] %s 异常：%s" % (state, e))
        return False




class ImuSdkConfig:
    """工程 sdkconfig 的读写：按 key 原位替换，写入前自动备份。"""

    def __init__(self, path):
        self.path = path
        self.text = ""
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                self.text = f.read()
        self.norm = self.text.replace("\r\n", "\n")

    def get(self, key):
        m = re.search(r"^CONFIG_%s=(.*)$" % re.escape(key), self.norm, re.M)
        if m:
            v = m.group(1).strip()
            if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
                v = v[1:-1]
            return v
        return None

    def get_int(self, key, default=0):
        try:
            return int(self.get(key))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key):
        return self.get(key) == "y"

    @staticmethod
    def _line(k, v):
        if v is None:
            return "# CONFIG_%s is not set" % k
        if v is True or v == "y":
            return "CONFIG_%s=y" % k
        return "CONFIG_%s=%s" % (k, v)

    def set_many(self, kv):
        out, used = [], set()
        for line in self.norm.split("\n"):
            m = re.match(r"^CONFIG_([A-Za-z0-9_]+)=|^# CONFIG_([A-Za-z0-9_]+) is not set",
                         line)
            k = (m.group(1) or m.group(2)) if m else None
            if k and k in kv:
                out.append(self._line(k, kv[k]))
                used.add(k)
            else:
                out.append(line)
        for k, v in kv.items():
            if k not in used:
                out.append(self._line(k, v))
        self.norm = "\n".join(out)

    def save(self, backup=True):
        if not self.norm.endswith("\n"):
            self.norm += "\n"
        bak = None
        if backup and os.path.isfile(self.path):
            bak = self.path + ".bak_" + time.strftime("%Y%m%d_%H%M%S")
            shutil.copy2(self.path, bak)
        data = self.norm.replace("\n", "\r\n") if "\r\n" in self.text else self.norm
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(data)
        os.replace(tmp, self.path)
        return bak
