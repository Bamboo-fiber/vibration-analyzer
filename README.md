# 波形分析器 / Vibration Analyzer

用于查看和分析 **IMU 六轴 + 应变片** 采集日志的桌面工具，同时支持 **ESP32-S3 六轴 IMU 的实时采集**（USB 串口 / Wi-Fi UDP）。

Python + Tkinter + NumPy + Matplotlib。**开发、运行、打包、固件编译全部在 Windows 原生环境进行**，上位机产物是 `.exe`（历史上曾在 Linux/WSL2 + WSLg 里跑，现已迁回 Windows）。

---

## 工程结构

跑在电脑上的叫**上位机**（`analyzer/`），跑在 ESP32 上的叫**下位机**（`firmware/esp32/`）。上位机只负责界面、算法、日志解析和下发参数；采样时序、触发、滤波这些硬实时的事全在下位机。



```
vibration-analyzer/                 ← 仓库根（本机 D:\dev\vibration-analyzer，须为纯英文路径）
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

## 命令速查（都在仓库根目录 `D:\dev\vibration-analyzer` 执行）

| 要做的事 | 命令 | 作用对象 |
|---|---|---|
| 运行上位机源码 | `.\.venv\Scripts\python -m analyzer.main` | 电脑 |
| 打包上位机 exe | `.\.venv\Scripts\python scripts\build.py --clean` | 电脑，产物 `dist\vibration-analyzer_v<版本>.exe` |
| 上位机自检 | `.\.venv\Scripts\python tests\smoke.py` | 电脑 |
| 下位机编译 | `.\scripts\idf.ps1 build` | 板子固件，产物 `firmware\esp32\build\esp32s3_imu_daq.bin` |
| 下位机烧录 + 监视 | `.\scripts\idf.ps1 flash monitor` | 板子（默认 COM5） |
| 下位机只监视 | `.\scripts\idf.ps1 monitor` | 板子（默认 COM5） |
| 下位机换端口 | `.\scripts\idf.ps1 -Port COM7 flash monitor` | 板子 |

- **上位机只有运行 / 打包，没有“烧写”**；pyinstaller 只为本机出 exe，不会碰电脑上的源码。
- **只有下位机需要烧写**：`scripts\idf.ps1` 自动激活 ESP-IDF v5.4.5 并带 `-C firmware\esp32`，不用先 `cd`，也不用管当前 conda / .venv。默认端口 `COM5`（ESP32-S3 原生 USB Serial/JTAG）。
- 用 VS Code 打开仓库根目录后，`终端 → 运行任务` 里也有 `Firmware: build`、`Firmware: flash + monitor (COM5)`、`Firmware: monitor (COM5)`。

---

## 快速开始（Windows）

> **路径必须是纯英文**（如 `D:\dev\vibration-analyzer`）。放在中文目录（包括桌面 `桌面`）或 OneDrive 同步目录下，ESP-IDF 的 `ccache` 会直接崩：
> `ccache: filesystem error: Cannot convert character sequence: Illegal byte sequence`。

运行源码：

```powershell
cd D:\dev\vibration-analyzer
py -m venv .venv
.\.venv\Scripts\pip install numpy matplotlib
.\.venv\Scripts\python -m analyzer.main                  # 空窗口
.\.venv\Scripts\python -m analyzer.main path\to.log      # 直接打开日志或文件夹
```

打包（出 exe）：

```powershell
.\.venv\Scripts\pip install pyinstaller
.\.venv\Scripts\python scripts\build.py --clean
# 产物：dist\vibration-analyzer_v<版本>.exe
```

版本号只在 `analyzer/config.py` 改一处，产物名会跟着变。PyInstaller 只为本机平台打包：同一份 spec 在 Windows 出 `.exe`，在 Linux 出 ELF（`scripts/deploy.py` 里两条分支都保留着）。

自检：

```powershell
.\.venv\Scripts\python tests\smoke.py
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

不用 `cd` 进固件目录，在仓库根目录就能烧（`scripts\idf.ps1` 会自动激活 IDF 环境并带上 `-C firmware\esp32`）：

```powershell
.\scripts\idf.ps1 build                    # 只编译 → firmware\esp32\build\esp32s3_imu_daq.bin
.\scripts\idf.ps1 flash monitor            # 烧录 + 串口监视，默认端口 COM5
.\scripts\idf.ps1 -Port COM7 flash monitor # 端口不是 COM5 时显式指定
```

也可以手动执行（效果相同）：

```powershell
. 'C:\Espressif\tools\Microsoft.v5.4.5.PowerShell_profile.ps1'
idf.py -C firmware\esp32 build
idf.py -C firmware\esp32 -p COM5 flash monitor
```

VS Code 用仓库根目录打开时，`终端 → 运行任务` 里也有 `Firmware: build`、`Firmware: flash + monitor (COM5)`、`Firmware: monitor (COM5)` 三个现成任务。

> **监视窗口全是乱码？** 不是烧录失败、也不是编码问题：固件默认（`CONFIG_IMU_USB_STREAM_DEFAULT_ON=y`）开机就把 IMU 二进制帧写到同一个 USB Serial/JTAG 口，串口监视器把 `A5 5A ...` 二进制当文本显示当然乱码。在监视窗口里盲打一行 `stream usb off` 回车，二进制停掉，控制台输出就正常了；重启后恢复默认开启。上位机「实时采集」需要的正是这个二进制流，开着上位机时它已经占用串口，监视器也连不上。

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
