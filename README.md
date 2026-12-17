# 波形分析器 / Vibration Analyzer

用于查看和分析 **IMU 六轴 + 应变片** 采集日志的桌面工具，同时支持 **ESP32-S3 六轴 IMU 的实时采集**（USB 串口 / Wi-Fi UDP）。

Python + Tkinter + NumPy + Matplotlib。**开发、运行、打包、固件编译全部在 Windows 原生环境进行**，上位机产物是 `.exe`（历史上曾在 Linux/WSL2 + WSLg 里跑，现已迁回 Windows）。

---

## 工程结构

跑在电脑上的叫**上位机**（`analyzer/`），跑在 ESP32 上的叫**下位机**（`firmware/esp32/`）。上位机只负责界面、算法、日志解析和下发参数；采样时序、触发、滤波这些硬实时的事全在下位机。



```
vibration-analyzer/                 ← 仓库根（本机 E:\MY_LAB\VIBRATION_ANALYZER，须为纯英文路径）
├── analyzer/                       ← 上位机：全部 Python 代码
│   ├── main.py                     ← 唯一入口（打包的就是它）
│   ├── app.py                      ← 主窗口 AnalyzerWindow（只拼装，41 行）
│   ├── config.py                   ← 版本号、配色、正则、协议常量
│   ├── dsp/                        ← 算法：滤波 / 频谱 / 小波 / 工频抵消 / 指标 / 网床 / 拐点 …
│   ├── data/                       ← 日志解析：解析原语、5 个日志模型、加载与批量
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
└── vibration-analyzer.ico          ← 图标（Windows 构建时才用）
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

支持四种日志格式：

| 格式 | 特征 | 数据内容 |
|---|---|---|
| `PRTOUCH_GRID_LOG` | `# PRTOUCH_GRID_LOG ...` + `#PT n/m ...` | 应变片 64 点 + IMU 六轴 |
| probe 块 | `=== probe at X=.., Y=.. run=N/M ===` | 应变片 64 点 + IMU 六轴 |
| POINT 分组 | `=== POINT #N X=.. Y=.. ===` | 只有 IMU az 单通道 |
| presbuf 块 | `##################` 分隔 + `imu_sensor:` / `imu_time:` / `accel_x..z` | 无坐标连续采集，IMU 加速度三轴（可带 cs1237），整份文件归为 1 个测点、按文件顺序全部显示 |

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
- **点「开始采集」即自动存 CSV**：文件落在仓库根的 `imu_datas/imu_年月日_时分秒.csv`，停止采集时自动收尾。15 列：
  `seq, ts_us, ax_raw, ay_raw, az_raw, gx_raw, gy_raw, gz_raw, ax_g, ay_g, az_g, gx_dps, gy_dps, gz_dps, sensor`
  （前 8 列是原始值，中间 6 列是换算后的 g / °/s；`sensor` 是传感器编号，`0` = 第一颗，`1` = 第二颗，**接在末尾所以旧列号不变**）。`imu_datas/` 已在 `.gitignore` 里，本机数据不会上传。
- **两颗 IMU 同屏显示**：第一颗是实线，第二颗是同色虚线；标题栏的 min/max/均值同时给出两颗的统计，状态栏显示 `IMU1 n 帧 · IMU2 n 帧`。只接一颗时行为和以前完全一样。
- **实时频谱**：工具栏「视图」可在 **波形 / 频谱** 之间切换（六个子图复用，只是横轴从时间变成频率、纵轴从 ±值变成 0~幅值）。频谱用和「频谱」页同一套算法（汉宁窗、去均值、单边幅值谱），标题栏给主峰频率和幅值；「频率上限」默认自动（跟着实际采样率走），也可以手动锁 100 / 200 / 500 / 1000 / 2000 Hz。
- **上位机心跳**：只要上位机占着串口（实时采集中，或设备配置页已连接），就每秒发一行 `ping`。固件据此在屏幕上显示 `HOST LINKED` / `HOST --`（超过 2.5 秒没收到算断开）。`ping` 在固件里**不回显**，不会搅乱二进制数据流。

---

## 命令速查（都在仓库根目录 `E:\MY_LAB\VIBRATION_ANALYZER` 执行）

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

> **路径必须是纯英文**（如 `E:\MY_LAB\VIBRATION_ANALYZER`）。放在中文目录（包括桌面 `桌面`）或 OneDrive 同步目录下，ESP-IDF 的 `ccache` 会直接崩：
> `ccache: filesystem error: Cannot convert character sequence: Illegal byte sequence`。

运行源码：

```powershell
cd E:\MY_LAB\VIBRATION_ANALYZER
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

## 下位机（ESP32-S3 固件）

跑在 MCU 上、被上位机通过串口或网络指挥的那一半。源码在 `firmware/esp32/`，编译和烧写都在 Windows 本机做。实时采集与在线配置需要板子里跑的就是这份固件。

| | |
|---|---|
| 仓库 | <https://github.com/Bamboo-fiber/vibration-analyzer>（上下位机同仓） |
| 本地路径 | `E:\MY_LAB\VIBRATION_ANALYZER\firmware\esp32` |
| 芯片 | ESP32-S3（原生 USB-Serial-JTAG + Wi-Fi） |
| 工具链 | ESP-IDF v5.4.5，激活脚本 `C:\Espressif\tools\Microsoft.v5.4.5.PowerShell_profile.ps1` |
| 固件版本 | `main/main.c` 的 `FW_VERSION`，当前 **2.4.0** |

上位机只认兼容下限 `MIN_FW_VERSION`（`analyzer/config.py`，当前 `"2.3.3"`）：低于它才提示重烧，上位机单独升补丁版不会误报。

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
