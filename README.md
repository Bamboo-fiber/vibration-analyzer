# 波形分析器 / Vibration Analyzer

用于查看和分析 **IMU 六轴 + 应变片** 采集日志的桌面工具，同时支持 **ESP32-S3 六轴 IMU 的实时采集**（USB 串口 / Wi-Fi UDP）。

Python + Tkinter + NumPy + Matplotlib。**开发、运行、打包全部在 Linux（WSL2 + WSLg）里进行**，产物是 Linux 可执行文件。

---

## 工程结构

跑在电脑上的叫**上位机**（`analyzer/`），跑在 ESP32 上的叫**下位机**（`firmware/esp32/`）。上位机只负责界面、算法、日志解析和下发参数；采样时序、触发、滤波这些硬实时的事全在下位机。

**两边在同一个仓库里**：固件的提交历史用 subtree 方式并了进来（`read-tree --prefix`），不是 submodule，clone 一次就有全部代码和历史。

```
vibration-analyzer/                 ← 仓库根（~/projects/vibration-analyzer）
├── analyzer/                       ← 上位机：全部 Python 代码
│   ├── main.py                     ← 唯一入口（打包的就是它）
│   ├── app.py                      ← 主窗口 AnalyzerWindow（只拼装，41 行）
│   ├── config.py                   ← 版本号、配色、正则、协议常量
│   ├── dsp/                        ← 算法：滤波 / 频谱 / 小波 / 工频抵消 / 指标 / 网床 / 拐点 …
│   ├── data/                       ← 日志解析：解析原语、5 个日志模型、加载与批量
│   ├── imu/                        ← 设备对接：帧协议、本机网络、串口 / UDP 数据源、参数下发
│   ├── pages/                      ← 界面：每个页签一个文件（下面有对照表）
│   └── ui/                         ← 窗口框架、通用控件、格式化、文案
├── firmware/
│   ├── README.md                   ← 下位机说明：版本、烧写、控制台命令、协议、坑
│   └── esp32/                      ← ESP32-S3 固件源码（本仓库跟踪，历史已并入）
├── scripts/                        ← build.py 打包 · deploy.py 安装 · wsl-portproxy.ps1
├── tests/smoke.py                  ← 自检：造日志 → 开窗 → 11 页签出图 → 算法抽查
├── tools/bst_zoft_viewer.py        ← 独立小工具
├── docs/                           ← manual.html（英文使用说明）、CHANGELOG.md
├── vibration-analyzer.spec         ← 唯一打包配置（版本号自动读 config.py）
└── vibration-analyzer.ico          ← 图标（Windows 构建时才用）
```

改哪一块就只开哪个文件：

| 想改的东西 | 打开 |
|---|---|
| 某个页签的界面 / 交互 | `analyzer/pages/<页签>.py` |
| 滤波、频谱、指标等算法 | `analyzer/dsp/` 对应文件 |
| 日志格式识别 | `analyzer/data/parse.py` |
| 串口 / UDP 采集、下发参数 | `analyzer/imu/` |
| 窗口框架、控件样式、文案 | `analyzer/ui/` |
| 版本号 | `analyzer/config.py` 的 `APP_VERSION`（产物名自动跟着变） |

### 页签 ↔ 文件对照（一个界面一个文件）

| 页签 | 文件 | 类 |
|---|---|---|
| 波形 | `analyzer/pages/wave.py` | `WavePageMixin` |
| 数据表 | `analyzer/pages/table.py` | `TablePageMixin` |
| 统计 | `analyzer/pages/stat.py` | `StatPageMixin` |
| 计算 | `analyzer/pages/calc.py` | `CalcPanel` |
| 拐点 | `analyzer/pages/knee.py` | `KneePanel` |
| 频谱 | `analyzer/pages/spectrum.py` | `SpectrumPanel` |
| 时间 | `analyzer/pages/timeline.py` | `TimePanel` |
| 网床 | `analyzer/pages/mesh.py` | `MeshPanel` |
| 筛选 | `analyzer/pages/filter.py` | `FilterPanel` |
| 偏移 | `analyzer/pages/bst.py` | `BstPanel` |
| 设备配置 | `analyzer/pages/device.py` | `ImuDevicePanel` |
| 实时采集（嵌在「波形」页内） | `analyzer/pages/live.py` | `ImuLivePanel` |

前三个做成 Mixin（它们要读写主窗口的当前块、当前日志、画布、工具栏），在 `analyzer/app.py` 里混入 `AnalyzerWindow`。其余九页是独立 `tk.Frame` 子类，第一次切到该页才创建。窗口公共部分在 `analyzer/ui/shell.py`。

---

## 功能特性

### 离线日志分析

打开日志文件后自动识别格式，一次性扫描文件、只记录每个数据块的字节偏移，之后按需 `seek` 读取——大文件秒级打开，内存占用极低。

支持三种日志格式：

| 格式 | 特征 | 数据内容 |
|---|---|---|
| `PRTOUCH_GRID_LOG` | `# PRTOUCH_GRID_LOG ...` + `#PT n/m ...` | 应变片 64 点 + IMU 六轴 |
| probe 块 | `=== probe at X=.., Y=.. run=N/M ===` | 应变片 64 点 + IMU 六轴 |
| POINT 分组 | `=== POINT #N X=.. Y=.. ===` | 只有 IMU az 单通道 |

标签页：波形、数据表、统计、计算、拐点、频谱、时间、网床、筛选、偏移、设备配置，外加嵌在波形页里的实时采集。

SNR 指标与计算页共用同一套 `energy_envelope()`：

```
n      = movmean(square(diff(notch(x, f0, Q))), smooth)
噪声   = max(n 前 100-tail%)
撞击峰 = max(n 后 tail%)
SNR    = 撞击峰 / 噪声
通过   = SNR >= 阈值
```

### 实时采集与在线配置

- **USB 串口**（ESP32-S3 原生 USB-Serial-JTAG，紧凑批量包协议）和 **Wi-Fi UDP** 两种来源
- 设备配置页可直接下发采样率、加速度量程、陀螺量程、Wi-Fi 凭据到固件，**立即生效并存 NVS，断电不丢，无需重新烧写**
- 内置演示数据源，没接硬件也能自检
- 停止采集时释放串口，离开设备配置页自动断开

---

## 快速开始（Linux / WSL）

系统依赖只有 tkinter（WSL 里装一次）：

```bash
sudo apt install -y python3-tk
```

运行源码：

```bash
python3 -m venv ~/.venvs/wave
~/.venvs/wave/bin/pip install numpy matplotlib
~/.venvs/wave/bin/python analyzer/main.py                  # 空窗口
~/.venvs/wave/bin/python analyzer/main.py path/to.log      # 直接打开日志或文件夹
```

打包并安装：

```bash
~/.venvs/wave/bin/pip install pyinstaller
source venv/bin/activate            # 激活环境
# python3 scripts/build.py            # 产物 dist/vibration-analyzer_v<版本>（Linux 可执行文件）
python3 scripts/build.py --clean    # 清 PyInstaller 缓存后重打
python3 scripts/deploy.py           # 装到 ~/.local/bin/vibration-analyzer + 桌面项
vibration-analyzer                  # 之后任意目录直接运行
```

版本号只在 `analyzer/config.py` 改一处，产物名会跟着变。PyInstaller 只为本机平台打包：同一份 spec 在 Linux 出 ELF，在 Windows 出 `.exe`（`scripts/deploy.py` 里两条分支都保留着）。

自检：

```bash
~/.venvs/wave/bin/python tests/smoke.py
```

造一份 probe 日志 → 开窗口 → 11 个页签逐个切换出图 → 抽查算法，最后打印页签数、图数、坐标轴数、曲线数。

### 依赖

- Python 3.10+
- `numpy`、`matplotlib`
- `tkinter`（Linux 需 `python3-tk`）
- `pyserial` — **不用装**。串口走 `os.open()`，POSIX 用 termios，Windows 用 DCB

---

## 和固件的关系

实时采集与在线配置需要板子里跑本仓库 `firmware/esp32/` 的固件。

固件侧的一切——版本号与烧写命令、`cfg` / `wifi` 控制台命令、NVS 布局、USB 批量包与 UDP 帧格式、ODR/量程合法值、usbipd 与 INT 线这些坑——见 **[`firmware/README.md`](firmware/README.md)**。

上位机只认兼容下限 `MIN_FW_VERSION`：低于它才提示重烧，上位机单独升补丁版不会误报。

```bash
. ~/.espressif/tools/activate_idf_v5.4.5.sh
cd firmware/esp32 && idf.py -p /dev/ttyACM0 flash monitor
```

### 为什么固件不再用 submodule

一个仓库里同时有上位机和下位机，clone 一次就够，不用 `--recurse-submodules`；改固件只需在根目录提交一次，不会再出现「固件指针忘了挪、别人拉到旧固件」这种问题。固件原有的提交历史用 subtree 合并保留，`git log` 里仍然看得到。

### Wi-Fi UDP 跑在 WSL 里的前提

WSL2 是 NAT，板子在局域网里 <b>发不到</b> WSL 的 `172.x` 地址。所以：

1. 上位机「用本机 IP」会自动把 **Windows 主机**的地址排第一（标注 `windows host`），目标 IP 填它；
2. 在 Windows 上用管理员 PowerShell 跑一次 `scripts/wsl-portproxy.ps1`，把 UDP 5005 转发到 WSL，并放行防火墙。

`wsl --shutdown` 之后 WSL 地址会变，重跑一次脚本即可。USB 串口采集不受这个影响。

---

## 文档

- [docs/manual.html](docs/manual.html) — 英文使用说明：界面逐项说明、在线配置流程、故障排查、版本记录
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — 英文版本变更历史
- [firmware/README.md](firmware/README.md) — 下位机对接说明

中文说明保留在本 README；文档、文件名、路径一律英文。

---

## 为什么这么分（一句话版）

- **上位机 / 下位机分开**：界面和算法改动频繁、可以随便重启；采样时序不能抖，必须留在 MCU 上。两边各自演进，只靠一份帧协议对接。
- **入口只有一个**：`analyzer/main.py`。
- **一页一个文件**：原来 2 万行单文件，改一页要滚动几千行；现在按页签切分，Mixin 拼回同一个窗口，行为不变。
- **版本号单一来源**：`analyzer/config.py` 的 `APP_VERSION`——spec、产物名、界面标题都从它来。
- **一个仓库**：上位机 + 固件同仓，固件历史用 subtree 保留，不再有 submodule 指针要维护。
