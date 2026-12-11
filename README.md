# 波形分析器

用于查看和分析 **IMU 六轴 + 应变片** 采集日志的桌面工具，同时支持 **ESP32-S3 六轴 IMU 的实时采集**（USB 串口 / Wi-Fi UDP）。

基于 Python + Tkinter + NumPy + Matplotlib，可运行源码，也可用 PyInstaller 打包成独立 exe。

---

## 功能特性

### 离线日志分析

打开日志文件后自动识别格式，一次性扫描文件、只记录每个数据块的字节偏移，之后按需 `seek` 读取——大文件秒级打开，内存占用极低。

支持三种日志格式：

| 格式 | 特征 | 数据内容 |
|---|---|---|
| `PRTOUCH_GRID_LOG` | `# PRTOUCH_GRID_LOG ...` + `#PT n/m ...` | 应变片 64 点 + IMU 六轴 |
| probe 块 | `=== probe at X=.., Y=.. run=N/M ===` | 应变片 64 点 + IMU 六轴，长短键名都认，缺轴补 NaN |
| POINT 分组 | `=== POINT #N X=.. Y=.. ===` | 只有 IMU az 单通道 |

标签页：

- **波形** — 六轴全览 / 应变片 / 单轴大图；支持倒序、时间窗缩放、拖动框选时段
- **数据表** — 逐块明细，含块数、样本范围、采样率、窗口时长、峰位置
- **统计** — 全数据点的 SNR / 成功率热点图，或当前测点的多次采集叠加对比；阈值滑块实时改判据
- **计算** — 对六通道做自由表达式运算；可一键生成 lowpass / highpass / bandpass / bandstop / notch 滤波表达式，支持分号填多个频率、串成滤波链，并叠加原始曲线、报出滤波前后 RMS
- **拐点** — 计算页表达式的拐点分析
- **频谱** — FFT 幅值谱 / 幅值谱 dB / Welch 功率谱 / 时频图，带能量累计曲线和主峰表；可只分析波形页框选的时段
- **时间** — 时间域分析
- **实时采集** — 六轴实时波形，USB 串口或 Wi-Fi UDP
- **设备配置** — 在线下发固件参数（免烧写）

SNR 指标与计算页共用同一套 `energy_envelope()`：

```
n      = movmean(square(diff(notch(x, f0, Q))), smooth)
噪声   = max(n 前 100-tail%)
撞击峰 = max(n 后 tail%)
SNR    = 撞击峰 / 噪声
通过   = SNR >= 阈值
```

### 实时采集与在线配置

- 支持 **USB 串口**（ESP32-S3 原生 USB-Serial-JTAG，紧凑批量包协议）和 **Wi-Fi UDP** 两种来源
- 设备配置页可直接下发采样率、加速度量程、陀螺量程到固件，**立即生效并存 NVS，断电不丢，无需重新烧写**
- 内置演示数据源，没接硬件也能自检
- 自动处理串口占用：停止采集时释放 COM 口，离开设备配置页自动断开连接

---

## 文件结构

| 文件 | 说明 |
|---|---|
| `grid_viewer.py` | 主程序，约 1.9 万行；包含日志解析、全部标签页、实时采集 |
| `deepseek_python_20260921_909b14.py` | PyInstaller 启动器，`import grid_viewer` 后打开窗口 |
| `bst_zoft_viewer.py` | 独立小工具：读日志块头 `bst_zoft=` 字段，画逐点曲线与取值分布 |
| `使用说明.html` | 完整界面使用说明（单文件，含版本记录、故障排查） |
| `CHANGELOG.md` | 版本更新记录 |
| `波形分析器_v2.2.1.spec` | PyInstaller 打包配置 |

---

## 快速开始

### 运行源码

需要 Python 3.10+（依赖见下）：

```bash
pip install numpy matplotlib
python deepseek_python_20260921_909b14.py
```

也可以直接拖入 `.log` 文件或文件夹打开。

### 打包 exe

```bash
pip install pyinstaller
pyinstaller 波形分析器_v2.2.1.spec --noconfirm --distpath <输出目录>
```

产物名 `波形分析器_v2.2.1.exe`。如需换版本号，复制 spec 并修改其中的 `name=` 即可。

### 依赖

- Python 3.10+
- `numpy`
- `matplotlib`
- `tkinter`（Python 标准库自带）
- `pyserial` — **可选**。未安装时自动回落到 ctypes 直接操作 Win32 串口

---

## 配套固件

实时采集与在线配置需要配合 [`VIBRATION_ANALYZER`](https://github.com/creality-shawn/VIBRATION_ANALYZER) 固件（`runtime-config` 分支或更新），它提供：

- `cfg` 控制台命令：`cfg` / `cfg odr N` / `cfg accfs N` / `cfg gyrfs N` / `cfg set ...` / `cfg reset`
- NVS 持久化，Kconfig 仅作为出厂默认值
- 紧凑批量包协议：`A5 5A` 头 + count + t0 + period + N × 12 字节样本

量程与 ODR 的合法值：

- ODR：`104 / 208 / 416 / 833 / 1666 / 3332 / 6664 Hz`（**最高 6664，不是 6667**）
- 加速度：`2 / 4 / 8 / 16 g`
- 陀螺：`250 / 500 / 1000 / 2000 °/s`

> 若没有 INT 中断线，需把 `IMU_INT1_GPIO` 设为 `-1` 走 FIFO 轮询。设为不存在的正 GPIO 会导致固件等 DRDY 超时，采样率掉到约 20 Hz。

---

## 文档

- [使用说明.html](使用说明.html) — 界面逐项说明、在线配置流程、故障排查、版本更新记录
- [CHANGELOG.md](CHANGELOG.md) — 完整的版本变更历史
