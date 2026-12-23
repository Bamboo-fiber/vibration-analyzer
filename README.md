# 波形分析器 / Vibration Analyzer

用于查看和分析 **IMU 六轴 + 应变片** 采集日志的桌面工具，同时支持 **ESP32-S3 六轴 IMU 的实时采集**（USB 串口 / Wi-Fi UDP）。

Python + Tkinter + NumPy + Matplotlib。**开发、运行、打包、固件编译全部在 Windows 原生环境进行**，上位机产物是 `.exe`（历史上曾在 Linux/WSL2 + WSLg 里跑，现已迁回 Windows）。

---

## 工程结构

跑在电脑上的叫**上位机**（`analyzer/`），跑在 ESP32 上的叫**下位机**（`firmware/esp32/`）。上位机只负责界面、算法、日志解析和下发参数；采样时序、触发、滤波这些硬实时的事全在下位机。



```
vibration-analyzer/                 ← 仓库根（clone 下来的目录，路径须为纯英文，盘符随意）
├── analyzer/                       ← 上位机：全部 Python 代码
│   ├── main.py                     ← 唯一入口（打包的就是它）
│   ├── app.py                      ← 主窗口 AnalyzerWindow（只拼装，41 行）
│   ├── config.py                   ← 版本号、配色、正则、协议常量
│   ├── dsp/                        ← 算法：滤波 / 频谱 / 小波 / 工频抵消 / 指标 / 网床 / 拐点 …
│   ├── data/                       ← 日志解析：解析原语、6 个日志模型、加载与批量
│   ├── imu/                        ← 设备对接：帧协议、本机网络、串口 / UDP 数据源、参数下发
│   ├── extras/                     ← 界面：每个页签一个文件（下面有对照表）
│   └── ui/                         ← 窗口框架、通用控件、格式化、文案
├── firmware/
│   └── esp32/                      ← ESP32-S3 固件源码（本仓库跟踪，历史已并入）
├── scripts/                        ← build.py 打包 · deploy.py 安装 · idf.ps1 编译烧写 · wsl-portproxy.ps1
├── tests/                          ← smoke.py 自检 · shake_test.py 甩动压测 · diag.py 无数据诊断
├── imu_datas/                      ← 实时采集自动保存的 CSV（本机数据，已被 .gitignore 忽略）
├── docs/                           ← manual.html（英文使用说明）、CHANGELOG.md
├── vibration-analyzer.spec         ← 唯一打包配置（版本号自动读 config.py）
├── vibration-analyzer.ico          ← 图标（Windows 构建时才用）
├── requirements.txt                ← 上位机运行依赖（numpy、matplotlib）
└── requirements-build.txt          ← 打包依赖（含 pyinstaller）
```

改哪一块就只开哪个文件：

| 想改的东西 | 打开 |
|---|---|
| 某个页签的界面 / 交互 | `analyzer/extras/<页签>.py` |
| 滤波、频谱、指标等算法 | `analyzer/dsp/` 对应文件 |
| 日志格式识别 | `analyzer/data/parse.py` |
| 串口 / UDP 采集、下发参数 | `analyzer/imu/` |
| 窗口框架、控件样式、文案 | `analyzer/ui/` |
| 版本号 | `analyzer/config.py` 的 `APP_VERSION`（产物名自动跟着变） |

### 页签 ↔ 文件对照（一个界面一个文件）

| 页签 | 文件 | 类 |
|---|---|---|
| 波形 | `analyzer/extras/wave.py` | `WavePageMixin` |
| 数据表 | `analyzer/extras/table.py` | `TablePageMixin` |
| 统计 | `analyzer/extras/stat.py` | `StatPageMixin` |
| 计算 | `analyzer/extras/calc.py` | `CalcPanel` |
| 拐点 | `analyzer/extras/knee.py` | `KneePanel` |
| 频谱 | `analyzer/extras/spectrum.py` | `SpectrumPanel` |
| 时间 | `analyzer/extras/timeline.py` | `TimePanel` |
| 网床 | `analyzer/extras/mesh.py` | `MeshPanel` |
| 筛选 | `analyzer/extras/filter.py` | `FilterPanel` |
| 偏移 | `analyzer/extras/bst.py` | `BstPanel` |
| 设备配置 | `analyzer/extras/device.py` | `ImuDevicePanel` |
| 实时采集（嵌在「波形」页内） | `analyzer/extras/live.py` | `ImuLivePanel` |

前三个做成 Mixin（它们要读写主窗口的当前块、当前日志、画布、工具栏），在 `analyzer/app.py` 里混入 `AnalyzerWindow`。其余九页是独立 `tk.Frame` 子类，第一次切到该页才创建。窗口公共部分在 `analyzer/ui/shell.py`。

---

## 功能特性

### 离线日志分析

打开日志文件后自动识别格式，一次性扫描文件、只记录每个数据块的字节偏移，之后按需 `seek` 读取——大文件秒级打开，内存占用极低。

支持六种日志格式：

| 格式 | 特征 | 数据内容 |
|---|---|---|
| `PRTOUCH_GRID_LOG` | `# PRTOUCH_GRID_LOG ...` + `#PT n/m ...` | 应变片 64 点 + IMU 六轴 |
| probe 块 | `=== probe at X=.., Y=.. run=N/M ===` | 应变片 64 点 + IMU 六轴 |
| POINT 分组 | `=== POINT #N X=.. Y=.. ===` | 只有 IMU az 单通道 |
| presbuf 块 | `##################` 分隔 + `imu_sensor:` / `imu_time:` / `accel_x..z` | 无坐标连续采集，IMU 加速度三轴（可带 cs1237），整份文件归为 1 个测点、按文件顺序全部显示 |
| IMU 实时采集 CSV | `seq,ts_us,ax_raw,...,gz_raw,...,sensor`（`imu_datas/imu_*.csv`） | 实时采集自动保存的连续数据；按 `sensor` 拆成「通道一 / 通道二」两个可选测点，每个通道是一整条连续波形（不分段），使用 **原始值** `*_raw`。波形 / 数据表（超长时只展示前 2000 行，完整数据用导出 CSV）/ 统计 / 计算 / 拐点 / 频谱 / 筛选可处理；时间 / 网床 / 偏移因 CSV 没有触发时间、网床坐标或块头指标，会显示对应说明 |
| 逐帧加速度 CSV | `frame,capture_id,sample,time_ms,y_raw`（如 `BED_MESH_CALIBRATE_y_raw.csv`） | 每帧一段独立采集、只有单轴加速度 `y_raw`（raw ADC，对应 `ay`，其余五轴为空）；一帧 = 一个测点 + 一块，横坐标取帧号。`time_ms` 按毫秒换算成秒，并从逐点间隔估算采样率（本格式实测 0.5 ms → 2000 Hz）；只有 `ay` 一路可选，计算页默认公式自动落到 `ay` |

> CSV 文件也可以在「打开」对话框里直接选择，或打开 `imu_datas/` 文件夹把多份采集一起合并查看；文件夹扫描会自动跳过不符合该表头的普通 CSV 导出表。

标签页：波形、数据表、统计、计算、拐点、频谱、时间、网床、筛选、偏移、设备配置，外加嵌在波形页里的实时采集。

SNR 指标与计算页共用同一套 `energy_envelope()`：

```
n      = movmean(square(diff(notch(x, f0, Q))), smooth)
噪声   = max(n 前 100-tail%)
撞击峰 = max(n 后 tail%)
SNR    = 撞击峰 / 噪声
通过   = SNR >= 阈值
```

### 筛选 · 波形评价（判据曲线来自「计算」页公式）

筛选页把每个采集块按「拐点 + 拐角 + 单调性 + 阈值计数」评成 **良好 / 一般 / 误触发 / 不好** 四类（口径同参考脚本 `Cs1237ImuDataShow_V3.py`，实现在 `analyzer/dsp/judge.py`）：

- **判据曲线默认 = 「计算」页当前公式**（下拉「计算页公式 (同步)」）：整块数据按计算页同一套表达式引擎（`_eval_formula`，支持 `notch / baseline / cancel / movmean / diff …`）求值，再取末尾 N 点（默认 64，可调）作为判据曲线；计算页的「自动频点陷波」（按块 / 按测点的公式表）与起始点 / 截断点同样生效。在计算页改完公式回到筛选页会自动重扫；和统计页用的是同一条公式。
- 下拉里另有参考脚本的预设公式（`(accel_z - halfmean)^2`、J 曲线、能量包络、两两融合…）、逐点回退链（`;` 分隔多路，第一路良好就采纳，「回退时不救误触发」可关）和自定义表达式可选。
- 拐点 = 起点到峰值弦下方垂距最大的点；拐角 = 拐点前后两段最小二乘拟合直线的夹角；单调比 = 拐点到峰值之间非下降步数的占比。良好：拐角 ≥ 良好阈值且单调比 ≥ 阈值；误触发：拐角 < 差阈值且区间内超阈值一的个数 > 设定值（默认全波形、20000、5）；不好：拐角 < 差阈值且区间内超阈值二的个数 < 设定值（默认拐点到末尾、30000、2）；误触发优先，其余为一般。
- 界面：顶部三行参数；左侧选中块的判据曲线（拐点 / 峰值 / 拟合段 / 拐角标注）+ 拐角分布直方图 + 各块拐角散点；右侧逐块结果表（按类别着色）、分类统计、不良快查、导出 CSV。双击行 / 「在波形页查看」跳到波形页对应块。
- **导出报告**：停在筛选页点「导出报告」会导出判据公式（自动与计算页同步）、四类统计、判据参数、误触发 / 不好清单、逐块结果与判据曲线图。

### 实时采集与在线配置

- **USB 串口**（ESP32-S3 原生 USB-Serial-JTAG，紧凑批量包协议）和 **Wi-Fi UDP** 两种来源
- 设备配置页可直接下发采样率、加速度量程、陀螺量程、Wi-Fi 凭据到固件，**立即生效并存 NVS，断电不丢，无需重新烧写**
- 内置演示数据源，没接硬件也能自检
- 停止采集时释放串口，离开设备配置页自动断开
- **工具栏三个按钮**：进入实时采集页不自动开串口。点「显示波形」只连接并持续刷新波形，不写文件；显示中该按钮变为「清空」，点一下清空当前画面并继续显示。点「采集数据」开始把数据写入 CSV（尚未连接时会自动连接），按钮变成红色「停止采集」，再点停止写盘（由「显示波形」进入的会继续显示，直接点「采集数据」进入的则一起停止）。点「退出实时」释放串口。CSV 自动落在仓库根的 `imu_datas/imu_年月日_时分秒.csv`，15 列：
  `seq, ts_us, ax_raw, ay_raw, az_raw, gx_raw, gy_raw, gz_raw, ax_g, ay_g, az_g, gx_dps, gy_dps, gz_dps, sensor`
  （前 8 列是原始值，中间 6 列是换算后的 g / °/s；`sensor` 是传感器编号，`0` = 第一颗，`1` = 第二颗，**接在末尾所以旧列号不变**）。`imu_datas/` 已在 `.gitignore` 里，本机数据不会上传。
- **两颗 IMU 同屏显示**：第一颗是实线，第二颗是同色虚线；标题栏的 min/max/均值同时给出两颗的统计，状态栏显示 `IMU1 n 帧 · IMU2 n 帧`。只接一颗时行为和以前完全一样。
- **实时频谱**：工具栏「视图」可在 **波形 / 频谱** 之间切换（六个子图复用，只是横轴从时间变成频率、纵轴从 ±值变成 0~幅值）。频谱用和「频谱」页同一套算法（汉宁窗、去均值、单边幅值谱），标题栏给主峰频率和幅值；「频率上限」默认自动（跟着实际采样率走），也可以手动锁 100 / 200 / 500 / 1000 / 2000 Hz。
- **上位机心跳**：只要上位机占着串口（实时采集中，或设备配置页已连接），就每秒发一行 `ping`。固件据此在屏幕上显示 `HOST LINKED` / `HOST --`（超过 2.5 秒没收到算断开）。`ping` 在固件里**不回显**，不会搅乱二进制数据流。

---

## 命令速查（在仓库根目录执行）

> 下面都用相对路径，不绑定盘符或用户名。先把终端切到你 clone 下来的仓库根目录即可：
> `cd D:\your\path\vibration-analyzer`（PowerShell）。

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

### 环境准备

需要 **Windows 10/11** 和 **Python 3.10+**（官网安装包自带 `tkinter`，无需另装）。建议用 `py -3` 或 `python` 启动器，命令里把 `py` 换成你机器上可用的 `python` 即可。

> **路径必须是纯英文**（如 `D:\work\vibration-analyzer`）。放在中文目录（包括桌面 `桌面`）或 OneDrive 同步目录下，ESP-IDF 的 `ccache` 会直接崩：
> `ccache: filesystem error: Cannot convert character sequence: Illegal byte sequence`。
> 上位机本身对中文路径没那么敏感，但 ESP-IDF 编译和整个仓库共用这个约束，统一用英文路径最省事。

### 1. 创建虚拟环境并安装依赖

`.venv/` 属于**本机环境，不进 Git**（已在 `.gitignore` 里忽略）。每台电脑 / 每次重新 clone 后都要自己建一次，不要从别的机器拷过来。

```powershell
cd D:\your\path\vibration-analyzer        # 换成你 clone 的仓库根目录
py -m venv .venv                           # 只建一次；Python 3.10+
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt        # 运行所需：numpy、matplotlib
```

需要打 exe 时再装打包依赖：

```powershell
.\.venv\Scripts\python -m pip install -r requirements-build.txt  # 额外装 pyinstaller
```

仓库根的两个清单文件：

| 文件 | 内容 | 用途 |
|---|---|---|
| `requirements.txt` | `numpy`、`matplotlib` | 运行上位机必需（数组/FFT 与绘图，matplotlib 的 `TkAgg` 后端会用到 Pillow 等子依赖，由 pip 自动装） |
| `requirements-build.txt` | `-r requirements.txt` + `pyinstaller` | 打包 `.exe` 时需要；只运行源码可以不装 |

> 装好后统一用 `.\.venv\Scripts\python ...` 执行，不要直接用系统 `python`，否则可能缺库或版本不一致。`pyserial` **不需要装**，串口直接用系统 API（见「依赖」一节）。

### 2. 运行源码

```powershell
.\.venv\Scripts\python -m analyzer.main                  # 空窗口
.\.venv\Scripts\python -m analyzer.main path\to.log      # 直接打开日志或文件夹
```

### 3. 打包（出 exe）

```powershell
.\.venv\Scripts\python scripts\build.py --clean
# 产物：dist\vibration-analyzer_v<版本>.exe
```

版本号只在 `analyzer/config.py` 改一处，产物名会跟着变。PyInstaller 只为本机平台打包：同一份 spec 在 Windows 出 `.exe`，在 Linux 出 ELF（`scripts/deploy.py` 里两条分支都保留着）。

### 4. 自检

```powershell
.\.venv\Scripts\python tests\smoke.py
```

造一份 probe 日志 → 开窗口 → 11 个页签逐个切换出图 → 抽查算法，最后打印页签数、图数、坐标轴数、曲线数。

### 依赖

| 依赖 | 版本 | 说明 |
|---|---|---|
| Python | 3.10+ | 官方 Windows 安装包已带 `tkinter`；Linux 需另装 `python3-tk` |
| `numpy` | `>=1.24` | 全部算法与实时缓冲；见 `requirements.txt` |
| `matplotlib` | `>=3.7` | 所有曲线/频谱/热力图，后端 `TkAgg`；见 `requirements.txt` |
| `pyinstaller` | `>=6.0` | 仅打包 exe 时用；见 `requirements-build.txt` |
| `tkinter` | 随 Python | 界面框架 |
| `pyserial` | — | **不用装**。串口走 `os.open()`，POSIX 用 termios，Windows 用 DCB |

---

## 下位机（ESP32-S3 固件）

跑在 MCU 上、被上位机通过串口或网络指挥的那一半。源码在 `firmware/esp32/`，编译和烧写都在 Windows 本机做。实时采集与在线配置需要板子里跑的就是这份固件。

| | |
|---|---|
| 仓库 | <https://github.com/Bamboo-fiber/vibration-analyzer>（上下位机同仓） |
| 源码目录 | 仓库内 `firmware/esp32/`（不绑定本机盘符） |
| 芯片 | ESP32-S3（原生 USB-Serial-JTAG + Wi-Fi） |
| 工具链 | ESP-IDF v5.4.5；默认激活脚本 `C:\Espressif\tools\Microsoft.v5.4.5.PowerShell_profile.ps1`（装在别处就改 `scripts/idf.ps1` 顶部的 `$idfProfile`） |
| 固件版本 | `main/main.c` 的 `FW_VERSION`，当前 **2.4.0** |

上位机只认兼容下限 `MIN_FW_VERSION`（`analyzer/config.py`，当前 `"2.3.3"`）：低于它才提示重烧，上位机单独升补丁版不会误报。

### 固件架构（软件分层与任务）

固件是一个 ESP-IDF 工程，按职责拆成 5 个本地组件 + `main`，数据单向流动：**传感器 → 采集任务 → 环形缓冲 → 三个出口任务**。慢速出口（Wi-Fi、Flash）不会卡住采样节奏。

```
 IMU1 (SPI2) ─┐
              ├─► imu_acq (Core1, 最高优先级采集任务)
 IMU2 (SPI3) ─┘        │  FIFO 批量读 + 时间轴/序号/丢帧统计 + 温度 1 Hz
                       ├──► usb ringbuf  (按可用堆动态 64–256 KB) ─► usb_stream (Core0, prio 5) ─► USB Serial/JTAG stdout
                       ├──► wifi ringbuf (16 KB)                  ─► wifi_udp   (Core0, prio 5) ─► UDP 批量包
                       └──► storage ringbuf (32 KB)               ─► flash_logger (Core0, prio 4) ─► LittleFS /storage
 上位机命令 ──► cmd_console (Core0, prio 3) ──► NVS 配置 / 流开关 / 状态查询 / probe
 状态显示   ◄── oled (Core0, prio 1，只读 volatile 状态与温度，不碰 SPI)
```

#### 目录与组件

| 路径 | 组件 | 职责 |
|---|---|---|
| `main/main.c` | 入口 | 启动顺序、NVS 配置加载、命令控制台、心跳时间戳、OLED 任务、`FW_VERSION` |
| `components/lsm6ds/` | 传感器驱动 | LSM6DSO/DS3/DSV 的 SPI 初始化、量程/ODR 配置、FIFO 批量读取、WHO_AM_I、温度、DRDY 中断（可选）、读死自恢复 |
| `components/data_pipeline/` | 采集管线 | Core1 采集任务、双传感器独立上下文、三路 ringbuffer 路由、USB/Wi-Fi 封包、序号与丢帧/溢出统计、重配时暂停采样 |
| `components/transport/` | 传输出口 | `usb_stream.c`：把 USB ringbuffer 写到 stdout；`wifi_udp.c`：STA 连接、断线重连、按批发送 UDP |
| `components/storage/` | 本地记录 | `flash_logger.c`：LittleFS 挂载 `/storage`，按阈值攒批写文件，开始/停止记录 |
| `components/oled/` | 状态屏 | SSD1306/SSD1315 I2C 驱动，显示 BOOT / IDLE / REC / 温度 / HOST LINKED，整帧缓冲后一次刷新 |
| `main/Kconfig.projbuild` | 编译期配置 | 引脚、SPI 主机、量程、ODR、Wi-Fi 默认值、OLED、Flash 刷新阈值 |
| `main/idf_component.yml` | 托管依赖 | 仅 `joltwallet/littlefs`（其余用 ESP-IDF 内置驱动） |
| `partitions.csv` | 分区表 | 应用分区 + `storage` LittleFS 数据分区 |
| `sdkconfig.defaults` | 默认配置 | 首次 build 时的默认项；`sdkconfig` 是本机生成物，不进仓库 |
| `tools/*.py` | 调试脚本 | `imu_receiver.py`（USB 收包调试）、`imu_studio.py`（简易上位机） |

#### 任务表

| 任务 | 核心 | 优先级 | 栈 | 说明 |
|---|---|---:|---:|---|
| `imu_acq` | Core 1 | `configMAX_PRIORITIES - 2` | 4096 | 唯一直接读 SPI/FIFO 的任务；轮询两颗传感器，按批次封包并投递到三路 ringbuffer；顺带 1 Hz 读温度 |
| `usb_stream` | Core 0 | 5 | 4096 | 阻塞等 USB ringbuffer，取到整包即 `fwrite` 到 stdout；`stream usb on/off` 控制开关 |
| `wifi_udp` | Core 0 | 5 | 4096 | 维持 Wi-Fi STA 连接，攒够 `batch_frames` 帧发一个 UDP 包；重配置凭据时先断开再重连 |
| `flash_logger` | Core 0 | 4 | 4096 | 按 `flush_bytes` 攒批写 LittleFS，停止记录时立即 flush |
| `cmd_console` | Core 0 | 3 | 4096 | 从 `stdin` 读命令行（USB Serial/JTAG 共享口），解析并修改运行配置 / NVS |
| `oled` | Core 0 | 1 | 3072 | 最低优先级，仅当状态变化或 1 Hz 时刷新；只读 `volatile` 数据，不占 SPI |

设计要点：

- **采集与传输解耦**：`imu_acq` 只做 FIFO 读和内存拷贝，写盘、发 Wi-Fi、发 USB 各自有独立 ringbuffer 和任务；USB 缓冲按开机可用堆动态决定大小（上限 256 KB，下限 64 KB，分配失败逐次折半），避免小堆板子开局 `ESP_ERR_NO_MEM` 重启循环。
- **双 IMU 独立总线**：IMU1 固定 `SPI2`（默认 SCLK/MOSI/MISO/CS = 12/11/13/10），IMU2 用独立 `SPI3`（39/40/41/42），各自一套上下文和 FIFO 批次，互不抢总线；两颗共用 ODR 和量程配置（NVS 一套）。第二颗初始化失败或 WHO_AM_I 不应答只会降级为单颗，不阻塞第一颗。
- **运行期重配**：`cfg set` / `wifi set` 走 NVS 持久化（命名空间 `imu_cfg`），重配期间采集任务暂停采样，避免跨配置读到半帧数据；重启后仍生效，不需要重新烧写。
- **流与日志共口**：控制台和二进制流共用 USB Serial/JTAG，所以 `ping` 故意不回显；`status` 读的是缓存的 WHO_AM_I，避免和采集任务争 SPI 总线。
- **时间轴与丢帧**：FIFO 路径用累加采样时钟生成时间戳（每次 +period），避免轮询抖动被误判成丢帧；真实丢帧/溢出单独计数。

#### 启动流程（`app_main`）

1. `nvs_flash_init()` → `esp_netif_init()` → 创建默认事件循环
2. `cfg_load_nvs()`：读 NVS 里的 ODR / 量程 / Wi-Fi，没有则用 Kconfig 默认值
3. 初始化 IMU1（SPI2）；若编译开启 `CONFIG_IMU2_ENABLE`，再初始化并探测 IMU2（SPI3），失败则释放句柄降级为单颗
4. `data_pipeline_init()` 创建三路 ringbuffer，`data_pipeline_start()` 在 Core1 启动 `imu_acq`（若接了 DRDY 再注册中断）
5. `flash_logger_init()` 挂载 LittleFS（失败自动格式化）
6. `usb_stream_start()` 启动 USB 输出
7. `wifi_apply()` 按 NVS 配置决定是否启动 Wi-Fi UDP
8. 启动 `cmd_console` 任务，最后尝试 `oled_init()` 并启动 `oled` 任务（失败只告警）

#### 两种帧格式

| 用途 | 结构 | 说明 |
|---|---|---|
| USB 实时流（紧凑批量包） | 16 B 头 `magic 2B + count 2B + t0_us 8B + period_us 4B` + `N × 12 B` 样本 | 样本顺序 `gyro xyz + accel xyz`（int16 小端）；IMU1 magic `A5 5A`，IMU2 `A6 6A` |
| Wi-Fi UDP / Flash 记录（定长帧） | 32 B：`magic AA 55 + seq 2B + ts_us 8B + gyro 6B + accel 6B + flags 2B + crc16 2B + reserved 4B` | `crc16` 覆盖前 26 字节；`reserved` 在固件 2.4.0 起用于携带传感器编号 |

### 硬件接线（双 IMU + OLED 状态屏）

固件从 2.4.0 起支持**两颗 LSM6DSO 同时采集**（各自独立 SPI 总线，读取不抢总线）和一块 **0.96" 128×64 I2C OLED 状态屏**。引脚都在 Kconfig 里（`main/Kconfig.projbuild`），下面是最新的定稿分配：

| 功能 | 信号 | GPIO | 说明 |
|---|---|---|---|
| IMU1（SPI2） | SCLK / MOSI / MISO / CS | **12 / 11 / 13 / 10** | 原有接线，不用动 |
| IMU2（SPI3） | SCLK / MOSI / MISO / CS | **39 / 40 / 41 / 42** | 独立总线，三根数据线不要和 IMU1 交叉 |
| OLED（I2C0） | SDA / SCL | **8 / 9** | 地址 `0x3C`，400 kHz |
| INT1 | 两颗都不接 | — | 走 FIFO 轮询，`IMU_INT1_GPIO` 保持 `-1` |
| 电源 | 3V3 / GND | — | **三颗器件必须共地**；屏幕只接 3.3V，不要接 5V |

接线要点：

- **CS 必须各自独立**：共用片选会让两颗同时应答，MISO 直接打架。ESP-IDF 的 SPI 驱动会自动拉高/拉低片选，不用自己加上下拉。
- **I2C 上拉**：多数四针 OLED 模块板载 4.7 kΩ。若出现「能 ACK 但画面花 / 时有时无」，多半是上拉不足，在 SDA、SCL 各补一个 4.7 kΩ 到 3.3V。
- **不要用的脚**：`0 / 3 / 45 / 46` 是启动模式（strapping）引脚，上电电平会被采样；`19 / 20` 是 USB Serial/JTAG 的 D−/D+，控制台和数据流都靠它；`26–32 / 35–37` 是 Flash/PSRAM 模组内部占用；`43 / 44` 是 UART0。
- **接之前对一遍你板子的原理图**，确认这些脚确实引出来了、没被别的外设占用。

两颗 IMU 的区分方式：

- USB 批量包的帧头，第一颗是 `A5 5A`，第二颗是 `A6 6A`；16 字节包头本身没改，所以**新上位机仍能读旧固件**（旧固件只有 `A5 5A`，全部归第一颗）。Wi-Fi / Flash 的 32 字节帧用末尾 `reserved` 字段带编号。
- 两颗**共用一套 ODR / 量程**（NVS 仍是单套），`cfg set` 一次下发两颗。
- 相位：两颗各有自己的内部时钟，上电时刻不同，所以「同一时刻的两份数据」相位差固定但未知。固件保证各自时间戳连续累加，**对齐要在上位机做一次标定**（两颗静止放同一位置，比较两路信号的相关性求偏移）。要微秒级同步才需要回头接 INT1（那时 IMU1 用 15、IMU2 用 21）。
- 第一版建议在 **416 / 833 Hz** 验证双路；3332 Hz 以上要等 SPI 突发读优化（`FIFO_BURST_WORDS` 9 → 32）做完再上。

屏幕内容（ASCII，中文字模留了接口）：

| 状态 | 显示 |
|---|---|
| 开机 | `BOOT` + 固件版本 |
| 待机 | `IDLE` + `T1` / `T2` 温度 |
| 采集中 | `REC` + `T1` / `T2` 温度（1 Hz 局部刷新） |
| 上位机 | 第 6 页 `HOST LINKED` / `HOST --`（靠心跳，见下） |

**屏幕判断不了"上位机有没有打开串口"**：ESP32-S3 的 USB Serial/JTAG 外设不暴露 DTR/RTS，`usb_serial_jtag_is_connected()` 也只能看到 USB 总线上有没有主机。所以由上位机每秒发 `ping`，固件超过 2.5 秒没收到就把这一行改成 `HOST --`。

**第二颗没接好不会让固件崩**：读不到 WHO_AM_I（0x00 / 0xFF / 读失败）的那颗不计入 pipeline，固件照常带第一颗跑（`status` 显示 `SENSORS=1`，屏幕第二行温度是 `--.-`），启动日志会点名 SPI3 的四个引脚。

刷屏任务挂在 **Core0、优先级 1**（低于 `usb_stream` 5 和 `cmd_console` 3），**温度在采集任务里 1 Hz 限频读取**后存进 `volatile`，屏幕任务一行 SPI 都不碰——否则会抢 IMU1 的 SPI2 总线，把已经吃紧的采集节奏挤掉。

### 编译与烧写

命令见上方「命令速查」：在仓库根目录跑 `.\scripts\idf.ps1 build` / `flash monitor` 即可，不用先 `cd` 进固件目录，也不用管当前是 conda 还是 .venv（脚本会自动激活 IDF 环境并带上 `-C firmware\esp32`，默认端口 COM5）。手动执行效果相同：

```powershell
# ESP-IDF 装在默认路径 C:\Espressif 时；装到别处换成你自己的 PowerShell_profile.ps1
. 'C:\Espressif\tools\Microsoft.v5.4.5.PowerShell_profile.ps1'
idf.py -C firmware\esp32 build
idf.py -C firmware\esp32 -p COM5 flash monitor
```

用 VS Code 打开仓库根目录时，`终端 → 运行任务` 里也有 `Firmware: build`、`Firmware: flash + monitor (COM5)`、`Firmware: monitor (COM5)` 三个现成任务。

上电会打印一行身份，用来确认到底烧进去没有：

```
VER fw=2.4.0 build=Dec 15 2026 18:42:10
```

上位机在「设备配置」页连上后会读这行，版本不符就在状态栏提示。

### 控制台命令

| 命令 | 作用 |
|---|---|
| `ver` | 打印固件版本与编译时间 |
| `status` | 每颗传感器一块统计（样本数、丢帧、FIFO 溢出、自恢复、WHO_AM_I、温度）+ 一行 `HOST=` 心跳状态 |
| `ping` | 上位机心跳：**静默不回显**（控制台和数据流共用一个 USB 口，回显会搅乱二进制包） |
| `stream usb on\|off` | 开关 USB 二进制流（开机默认开） |
| `cfg` | 打印当前采样率 / 量程（NVS 里的生效值） |
| `cfg set odr=416 accfs=4 gyrfs=1000` | 一次性设置并落 NVS |
| `cfg reset` | 恢复出厂默认（Kconfig 值） |
| `wifi` | 打印 Wi-Fi 配置与连接状态 |
| `wifi set ssid=... pass=... ip=... port=5005 batch=20 enable=1` | 原子设置：先断开、等 idle、再写 NVS、重连 |

`wifi set` 是**原子的**：一次改完再重连，避免连着发多条命令时在 connecting 状态改配置，触发 `ESP_ERR_WIFI_STATE` 卡死。

量程与 ODR 的合法值：

- ODR：`104 / 208 / 416 / 833 / 1666 / 3332 / 6664 Hz`（**最高 6664，不是 6667**）
- 加速度：`2 / 4 / 8 / 16 g`
- 陀螺：`250 / 500 / 1000 / 2000 °/s`

### 两条数据通道

| | USB（推荐） | Wi-Fi UDP |
|---|---|---|
| 帧头 | `A5 5A`（第一颗）/ `A6 6A`（第二颗） | `AA 55` |
| 结构 | `magic 2B + count 2B + t0 8B + period 4B + N×12B` | 32B 定长帧：`magic 2B + seq 2B + ts_us 8B + gyro 6B + accel 6B + flags 2B + crc16 2B + rsv 4B` |
| 适用 | 高采样率、低抖动 | 免线缆，但丢包与抖动明显 |

Wi-Fi 卡顿时先降负载：ODR 416 → 208、每包帧数 20 → 8。两条通道都带传感器编号：USB 靠帧头区分，Wi-Fi / Flash 的 32 字节帧靠末尾的 `reserved` 字段（旧固件那里恒为 0，所以老录制文件解出来全部归第一颗）。

### NVS 持久化

命名空间 `imu_cfg`：

- `odr` / `accfs` / `gyrfs` — 采样率与量程
- `ssid` / `pass` / `ip` / `port` / `batch` / `en` — Wi-Fi 六项

Kconfig（`sdkconfig.defaults`）只是**出厂默认值**；运行时下发过的值优先，断电不丢，因此改参数不需要重烧，只有改固件逻辑才需要。

### 已知坑

- **整个仓库换了位置后，第一次编译会报错**：`Build directory '…' configured for project '旧路径' not '新路径'. Run 'idf.py fullclean' to start again.`。原因是 `firmware/esp32/build/` 的 CMake 缓存里记着**绝对路径**（它被 `.gitignore` 忽略，不会跟着仓库走）。跑一次 `.\scripts\idf.ps1 fullclean` 再 `build` 即可，源码和 `sdkconfig` 都不受影响。
- **监视窗口全是乱码**：正常现象，不是烧录失败、也不是编码问题。控制台和 USB 实时二进制流共用同一个 USB Serial/JTAG 口，固件默认（`CONFIG_IMU_USB_STREAM_DEFAULT_ON=y`）开机就把 `A5 5A ...` 数据包发出来，监视器把它当文本解析就是乱码。在监视窗口里盲打一行 `stream usb off` 回车（或先把 `CONFIG_IMU_USB_STREAM_DEFAULT_ON` 关掉重编），二进制停掉、控制台输出就正常了，重启后恢复默认开。上位机「实时采集」需要的正是这个二进制流。
- **INT 中断线**：没有接 INT1 时要把 `IMU_INT1_GPIO` 设为 `-1` 走 FIFO 轮询；设成不存在的正 GPIO 会等 DRDY 超时，采样率掉到约 20 Hz。
- **USB 被 usbipd 抢走**：Windows 上若 `usbipd list` 显示 `Shared(forced)`，串口会变成 Unknown 号，先 `usbipd unbind --busid <id>` 再插拔。
- **同一个口只能被一个程序占用**：上位机开着「实时采集」时，串口终端连不上，反之亦然。

### 固件的目录与 git

`firmware/esp32/` 是**本仓库里的普通目录**，不是 submodule。固件原来是一个独立仓库，2.4.0 起它的提交历史用 git subtree（`read-tree --prefix`）并了进来：一条提交线里既有上位机的历史，也有固件的全部历史。

这样做的原因很简单：一个目录里同时有上下位机，clone 一次就够，不用 `--recurse-submodules`；改完固件在根目录提交一次即可，不会再出现「固件指针忘了挪、别人拉到旧固件」这种问题。

```bash
git status                     # 上位机和固件都在这一条线里
git log --oneline -5 -- firmware/esp32
```

固件的 `build/`、`sdkconfig`、`managed_components/`、`dependencies.lock` 都被**根目录**的 `.gitignore` 忽略——它们是本机编译产物，换台机器重新 `idf.py build` 即可，不进仓库。

---

## 文档

- [docs/manual.html](docs/manual.html) — 英文使用说明：界面逐项说明、在线配置流程、故障排查、版本记录
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — 英文版本变更历史

下位机对接说明已并入本 README 的「下位机（ESP32-S3 固件）」一节。中文说明保留在本 README；文档、文件名、路径一律英文。

---

## 为什么这么分（一句话版）

- **上位机 / 下位机分开**：界面和算法改动频繁、可以随便重启；采样时序不能抖，必须留在 MCU 上。两边各自演进，只靠一份帧协议对接。
- **入口只有一个**：`analyzer/main.py`。
- **一页一个文件**：原来 2 万行单文件，改一页要滚动几千行；现在按页签切分，Mixin 拼回同一个窗口，行为不变。
- **版本号单一来源**：`analyzer/config.py` 的 `APP_VERSION`——spec、产物名、界面标题都从它来。
- **一个仓库**：上位机 + 固件同仓，固件历史用 subtree 保留，不再有 submodule 指针要维护。
