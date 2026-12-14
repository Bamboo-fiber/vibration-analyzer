# 波形分析器

用于查看和分析 **IMU 六轴 + 应变片** 采集日志的桌面工具，同时支持 **ESP32-S3 六轴 IMU 的实时采集**（USB 串口 / Wi-Fi UDP）。

基于 Python + Tkinter + NumPy + Matplotlib，可运行源码，也可用 PyInstaller 打包成独立 exe。

---

## 工程结构：上位机 + 下位机

跑在电脑上的叫**上位机**（`analyzer/`），跑在 ESP32 上的叫**下位机**（`firmware/esp32/`）。上位机只负责界面、算法、日志解析和下发参数；采样时序、触发、滤波这些硬实时的事全在下位机。

`analyzer` 就是产品名「波形分析器」的那一半，不借用任何第三方项目的目录命名。

```
波形分析器/                    ← 仓库根
├── analyzer/                  ← 上位机：全部 Python 代码
│   ├── main.py                ← 唯一入口（打包成 exe 的就是它）
│   ├── app.py                 ← 主窗口 AnalyzerWindow
│   ├── config.py              ← 版本号、配色、正则、协议常量
│   ├── dsp/                   ← 算法：滤波 / 频谱 / 小波 / 工频抵消 / 指标 / 网床 / 拐点 …
│   ├── data/                  ← 日志解析：解析原语、5 个日志模型、加载与批量
│   ├── imu/                   ← 设备对接：帧协议、串口 / UDP 数据源、参数下发
│   ├── pages/                 ← 界面：每个页签一个文件（下面有对照表）
│   └── ui/                    ← 窗口框架、通用控件、格式化、文案
├── firmware/                  ← 下位机
│   ├── README.md              ← 下位机说明：版本、烧写、控制台命令、协议、坑
│   └── esp32/                 ← ESP32-S3 固件源码（submodule，独立仓库）
│       ├── main/              ← 入口、控制台命令、NVS、数据管线
│       ├── components/        ← lsm6ds 驱动 / 传输 / 存储
│       └── sdkconfig.defaults ← 出厂默认值
├── scripts/                   ← 构建与发布：build.py / deploy.py
├── tests/                     ← 自检：smoke.py
├── tools/                     ← 独立小工具：bst_zoft_viewer.py
├── docs/                      ← 使用说明.html、CHANGELOG.md
├── 波形分析器.spec             ← 唯一打包配置（版本号自动读 config.py）
└── 波形分析器.ico
```

改哪一块就只开哪个文件：

| 想改的东西 | 打开 |
|---|---|
| 某个页签的界面 / 交互 | `analyzer/pages/<页签>.py` |
| 滤波、频谱、指标等算法 | `analyzer/dsp/` 对应文件 |
| 日志格式识别 | `analyzer/data/parse.py` |
| 串口 / UDP 采集、下发参数 | `analyzer/imu/` |
| 窗口框架、控件样式、文案 | `analyzer/ui/` |
| 版本号 | `analyzer/config.py` 的 `APP_VERSION`（打包名自动跟着变） |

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

前三个做成 Mixin（它们要读写主窗口的当前块、当前日志、画布、工具栏），在 `analyzer/app.py` 里混入 `AnalyzerWindow`——那个文件只有 41 行，只拼装、不含功能代码。其余九页是独立 `tk.Frame` 子类，第一次切到该页才创建。窗口公共部分（工具栏、目录栏、查看栏、打开文件、刷新、导出）不属于任何一页，在 `analyzer/ui/shell.py`。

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
- **网床** — 每次调平结束的 25 点结果平面图
- **筛选** — 末段上升斜率，剔除撞得不干脆的采集
- **偏移** — 块头 `bst_zoft=` 等数值的逐点分布
- **设备配置** — 在线下发固件参数（免烧写）
- **实时采集** — 六轴实时波形，USB 串口或 Wi-Fi UDP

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
- 设备配置页可直接下发采样率、加速度量程、陀螺量程、Wi-Fi 凭据到固件，**立即生效并存 NVS，断电不丢，无需重新烧写**
- 内置演示数据源，没接硬件也能自检
- 自动处理串口占用：停止采集时释放 COM 口，离开设备配置页自动断开连接

---

## 快速开始

### 运行源码

需要 Python 3.10+：

```bash
pip install numpy matplotlib
python analyzer/main.py                  # 空窗口
python analyzer/main.py path/to.log      # 直接打开日志（文件、文件夹都可以拖进来）
```

### 打包 exe

```bash
python scripts/build.py                # 产物 dist/波形分析器_v<版本>.exe
python scripts/build.py --clean        # 先清 build/ dist/
python scripts/deploy.py               # 复制到桌面，旧版本进回收站
```

版本号只在 `analyzer/config.py` 里改一处，exe 名会跟着变。

### 自检

```bash
python tests/smoke.py
```

造一份 probe 日志 → 开窗口 → 11 个页签逐个切换出图 → 抽查算法，最后打印页签数、图数、坐标轴数、曲线数。

### 依赖

- Python 3.10+
- `numpy`、`matplotlib`
- `tkinter`（标准库自带）
- `pyserial` — **可选**。未安装时自动回落到 ctypes 直接操作 Win32 串口

---

## 配套固件

实时采集与在线配置需要配合 [`VIBRATION_ANALYZER`](https://github.com/creality-shawn/Vibration_Analyzer) 固件（`runtime-config` 分支或更新）。它的源码就在本项目的 `firmware/esp32/`，是一个 **git submodule**。

固件侧的一切——版本号与烧写命令、`cfg` / `wifi` 控制台命令、NVS 布局、USB 批量包与 UDP 帧格式、ODR/量程合法值、usbipd 与 INT 线这些坑——见 **[`firmware/README.md`](firmware/README.md)**。

上位机只认兼容下限 `MIN_FW_VERSION = 2.3.3`：低于它才提示重烧，上位机单独升补丁版不会误报。

### 为什么下位机是 submodule 而不是直接并进来

固件有自己的 GitHub 仓库、自己的提交历史和上游改动，直接并进本仓库会丢掉这条线；用软链接又经不起 clone。submodule 两头都保住：一个目录里能看到、能一起改，但两个仓库各推各的。

代价要认：**上位机仓库里记的是固件的一个 commit 指针**，所以改了固件之后，除了在 `firmware/esp32/` 里提交，还要回根目录 `git add firmware/esp32` 再提交一次——否则别人拉到的是旧固件。clone 时也要带 `--recurse-submodules`。三条日常命令写在 [`firmware/README.md`](firmware/README.md) 末尾。

---

## 文档

- [docs/使用说明.html](docs/使用说明.html) — 界面逐项说明、在线配置流程、故障排查、版本更新记录
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — 完整版本变更历史
- [firmware/README.md](firmware/README.md) — 下位机对接说明

---

## 为什么这么分（一句话版）

- **上位机 / 下位机分开**：界面和算法改动频繁、可以随便重启；采样时序不能抖，必须留在 MCU 上。两边各自演进，只靠一份帧协议对接。
- **入口只有一个**：以前 `deepseek_python_*.py` 和 `grid_viewer.py` 各有一份启动逻辑，改一处忘一处。现在只有 `analyzer/main.py`。
- **一页一个文件**：原来 2 万行单文件，改一页要滚动几千行；现在按页签切分，Mixin 拼回同一个窗口，行为不变。
- **版本号单一来源**：`analyzer/config.py` 的 `APP_VERSION`——spec、exe 名、界面标题都从它来，避免「代码 2.3.7、exe 叫 2.3.5」。
