# 下位机（ESP32-S3 固件）

跑在 MCU 上、被上位机通过串口或网络指挥的那一半。
源码就在 `firmware/esp32/`，编译和烧写都在 Windows 本机做；本文件是它的使用说明。

## 在哪里

| | |
|---|---|
| 仓库 | <https://github.com/creality-shawn/vibration-analyzer>（上位机 + 固件同仓） |
| 本地路径（Windows） | `D:\dev\vibration-analyzer\firmware\esp32` |
| git 形态 | 普通目录：固件的提交历史用 subtree 并入了本仓库（见文末） |
| 芯片 | ESP32-S3（原生 USB-Serial-JTAG + Wi-Fi） |
| 工具链 | ESP-IDF v5.4.5，激活脚本 `C:\Espressif\tools\Microsoft.v5.4.5.PowerShell_profile.ps1` |
| 固件版本 | `main/main.c` 的 `FW_VERSION`，当前 **2.3.4** |

上位机只认兼容下限（`analyzer/config.py` 的 `MIN_FW_VERSION = "2.3.3"`）：
低于它才提示重烧，上位机单独升补丁版不会误报。

## 编译与烧写

在仓库根目录跑（脚本自动激活 IDF 环境并切到固件工程，默认端口 COM5）：

```powershell
.\scripts\idf.ps1 build
.\scripts\idf.ps1 flash monitor
.\scripts\idf.ps1 -Port COM7 flash monitor    # 端口按实际值改
```

等同于手动：

```powershell
. 'C:\Espressif\tools\Microsoft.v5.4.5.PowerShell_profile.ps1'
idf.py -C firmware\esp32 build
idf.py -C firmware\esp32 -p COM5 flash monitor
```

上电会打印一行身份，用来确认到底烧进去没有：

```
VER fw=2.3.4 build=Dec 13 2026 18:42:10
```

上位机在「设备配置」页连上后会读这行，版本不符就在状态栏提示。

## 控制台命令

| 命令 | 作用 |
|---|---|
| `ver` | 打印固件版本与编译时间 |
| `stream usb on\|off` | 开关 USB 二进制流（开机默认开） |
| `cfg` | 打印当前采样率 / 量程（NVS 里的生效值） |
| `cfg set odr=416 accfs=4 gyrfs=1000` | 一次性设置并落 NVS |
| `cfg reset` | 恢复出厂默认（Kconfig 值） |
| `wifi` | 打印 Wi-Fi 配置与连接状态 |
| `wifi set ssid=... pass=... ip=... port=5005 batch=20 enable=1` | 原子设置：先断开、等 idle、再写 NVS、重连 |

`wifi set` 是**原子的**：一次改完再重连，避免连着发多条命令时在 connecting
状态改配置，触发 `ESP_ERR_WIFI_STATE` 卡死。

量程与 ODR 的合法值：

- ODR：`104 / 208 / 416 / 833 / 1666 / 3332 / 6664 Hz`（**最高 6664，不是 6667**）
- 加速度：`2 / 4 / 8 / 16 g`
- 陀螺：`250 / 500 / 1000 / 2000 °/s`

## 两条数据通道

| | USB（推荐） | Wi-Fi UDP |
|---|---|---|
| 帧头 | `A5 5A` | `AA 55` |
| 结构 | `magic 2B + count 2B + t0 8B + period 4B + N×12B` | 32B 定长帧：`magic 2B + seq 2B + ts_us 8B + gyro 6B + accel 6B + flags 2B + crc16 2B + rsv 4B` |
| 适用 | 高采样率、低抖动 | 免线缆，但丢包与抖动明显 |

Wi-Fi 卡顿时先降负载：ODR 416 → 208、每包帧数 20 → 8。

## NVS 持久化

命名空间 `imu_cfg`：

- `odr` / `accfs` / `gyrfs` — 采样率与量程
- `ssid` / `pass` / `ip` / `port` / `batch` / `en` — Wi-Fi 六项

Kconfig（`sdkconfig.defaults`）只是**出厂默认值**；运行时下发过的值优先，
断电不丢，因此改参数不需要重烧，只有改固件逻辑才需要。

## 已知坑

- **INT 中断线**：没有接 INT1 时要把 `IMU_INT1_GPIO` 设为 `-1` 走 FIFO 轮询；
  设成不存在的正 GPIO 会等 DRDY 超时，采样率掉到约 20 Hz。
- **USB 被 usbipd 抢走**：Windows 上若 `usbipd list` 显示 `Shared(forced)`，
  串口会变成 Unknown 号，先 `usbipd unbind --busid <id>` 再插拔。
- **同一个口只能被一个程序占用**：上位机开着「实时采集」时，串口终端连不上，
  反之亦然。
- **串口监视器全是乱码**：正常现象。控制台和 USB 实时二进制流共用同一个
  USB Serial/JTAG 口，固件默认开机就发 `A5 5A ...` 数据包，监视器把它当文本
  解析就是乱码。烧录本身是成功的。想读控制台日志：在监视窗口盲打
  `stream usb off` 回车（或先把 `CONFIG_IMU_USB_STREAM_DEFAULT_ON` 关掉重编），
  重启后恢复默认开。

## 目录与 git

`firmware/esp32/` 是**本仓库里的普通目录**，不是 submodule。固件原来是一个独立仓库，
2.4.0 起它的提交历史用 git subtree（`read-tree --prefix`）并了进来：一条提交线里既有
上位机的历史，也有固件的全部历史，`git log -- firmware/esp32` 就能看到。

这样做的原因很简单：一个目录里同时有上下位机，clone 一次就够，不用
`--recurse-submodules`；改完固件在根目录提交一次即可，不会再出现「固件指针忘了挪、
别人拉到旧固件」这种问题。

```bash
git status                     # 上位机和固件都在这一条线里
git log --oneline -5 -- firmware/esp32
```

固件的 `build/`、`sdkconfig`、`managed_components/` 都被固件自己的 `.gitignore`
忽略——它们是本机编译产物，换台机器重新 `idf.py build` 即可，不进仓库。

