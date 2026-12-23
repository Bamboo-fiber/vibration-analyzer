"""全局常量与解析模式。

拆分自原单文件主程序 的「常量」区。界面页、DSP、数据解析都从这里取值，
集中一处便于改版本号、配色和日志格式。
"""

import re
import sys

# ---------------- 数据规模 ----------------
BLOCK_SAMPLES = 64                      # 每个数据块内应变/IMU 的点数

# ---------------- 版本 ----------------
# 语义化版本 MAJOR.MINOR.PATCH（规则见同目录 CHANGELOG.md）
#   MAJOR  大功能 / 不兼容改动（文件格式、界面大改）→ +1，后两位置 0
#   MINOR  新增小功能（多一个开关、多一列、多一张图）→ +1，补丁位置 0
#   PATCH  只修 bug、不改行为 → +1
APP_VERSION = "2.6.10"
# 固件兼容下限：低于这个版本才提示烧写。上位机单独升补丁版时，已烧的固件
# 不必跟着重烧，版本不一致不应误报（v2.3.5 起改为按兼容下限判断）。
MIN_FW_VERSION = "2.3.3"

# ---------------- 外观 ----------------
APP_TITLE = "波形分析器"
BAR_BG = "#eaeaea"                      # 工具栏底色（统一，别处也用这个）
# 界面中文。Windows 用微软雅黑；Linux / WSL 没有这款字体，回退到
# 系统里的思源黑体（fonts-noto-cjk），否则中文会显示成方块。
UI_FONT = "Microsoft YaHei" if sys.platform == "win32" else "Noto Sans CJK SC"

# ---------------- IMU 通道 ----------------
# 数据行列序：tick, t_s, ax, ay, az, gx, gy, gz  ->  ax 从第 2 列开始
IMU_COL0 = 2
IMU_CHANNELS = ["ax", "ay", "az", "gx", "gy", "gz"]
# 固件 IMU 日志缓冲上限（prtouch_v3_wrapper: pres_log_count, default=650,
# maxval=650）。正常块 imu_time / az / gy 都 ≤650；超了就是固件 FIFO 没停在
# 上限上（实测 2 号机 单次调平_失败_5_5.log 有 142 块超，最多 2601 点）。
IMU_LOG_CAP = 650
IMU_TITLES = {
    "ax": "加速度 ax", "ay": "加速度 ay", "az": "加速度 az",
    "gx": "角速度 gx", "gy": "角速度 gy", "gz": "角速度 gz",
}
IMU_COLORS = {
    "ax": "#d62728", "ay": "#2ca02c", "az": "#1f77b4",
    "gx": "#ff7f0e", "gy": "#9467bd", "gz": "#17becf",
}
# 两颗传感器在界面上的称呼（标题 / 图例 / 读数条统一用这个；CSV 末列仍写 0/1）。
IMU_SENSOR_NAMES = ("通道一", "通道二")
# 第二颗的线色固定深灰：**颜色永远表示「哪颗」，位置和标题表示「哪个轴」**。
# 分屏时通道二那 6 格都是灰线（略单调），换来的是切换布局时不用重新学配色。
IMU_SENSOR2_COLOR = "#555555"
STRAIN_COLOR = "#8c564b"
SEL_BAND = "#f0b429"                     # 波形上「选中时段」的底色（琥珀色）
PEAK_SIDE_W = 236                        # 计算页右侧「主峰」栏宽度（固定，不跟图抢）
PEAK_COUNT = 5                           # 主峰栏列几个峰（用户 10-29 指定 5 个）

# ---------------- 日志格式：正则 ----------------
# 块头：#PT 1/25 sample=1 x=5.000 y=5.000 z=1.9110 trigger_tick=2887167669
_PT_RE = re.compile(
    rb"^#PT\s+(\d+)\s*/\s*(\d+)\s+sample=(\d+)\s+"
    rb"x=([-\d.eE+]+)\s+y=([-\d.eE+]+)\s+z=([-\d.eE+]+)\s+"
    rb"trigger_tick=(\d+)",
    re.MULTILINE,
)
_HEADER_RE = re.compile(rb"^#\s*PRTOUCH_GRID_LOG\s*(.*)$", re.MULTILINE)
_PT_MARK = b"#PT"        # 建索引时先用 bytes.find 定位，再就地正则解析

# 新采集固件（李工）probe 块头：
#   === probe at X=5.000, Y=145.000 ===
#   === probe at X=5.000, Y=145.000 run=1/1 ===
_PROBE_RE = re.compile(
    rb"^[ \t]*=+[ \t]*probe[ \t]+at[ \t]*X=([-\d.]+)[ \t]*,[ \t]*Y=([-\d.]+)"
    rb".*?=+[ \t]*\r?$",
    re.MULTILINE,
)
_PROBE_MARK = b"probe at"                 # 建索引用 bytes.find 定位
_PROBE_RUN_RE = re.compile(rb"run=(\d+)\s*/\s*(\d+)")
# 块内 "键: 值" 行
_KV_RE = re.compile(r"^[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*:[ \t]*(.*?)[ \t]*\r?$",
                    re.MULTILINE)

# 老格式（格式 A）：
#   === POINT #1 X=40.000 Y=5.000 ===
#   --- #1 pres_bst_indx=60 ... trigger_z=3.2810 ... bst_pose=3.2660 ---
#   PRES_TIME_CH0_SRC=-0.0189,...,0.0000      # 64 个时间
#   PRES_DATA_CH0_SRC=2916,4489,...           # 64 个 IMU az 值
# 分组头 / 记录头（建索引时改用 bytes.find 扫，见 _REC_MARK / _POINT_MARK）
_POINT_HEAD_RE = re.compile(
    rb"^[ \t]*=+[ \t]*POINT[ \t]*#\d+[ \t]*X=[-\d.]+[ \t]*Y=[-\d.]+", re.MULTILINE)
_REC_HEAD_RE = re.compile(rb"(?m)^[ \t]*---[ \t]*([^\r\n]*?)[ \t]*---[ \t]*\r?$")
_TIME_RE = re.compile(rb"^[ \t]*PRES_TIME_CH0_SRC=([^\r\n]*)", re.MULTILINE)
_DATA_RE = re.compile(rb"^[ \t]*PRES_DATA_CH0_SRC=([^\r\n]*)", re.MULTILINE)
# 记录头里的 key=value（trigger_z=3.2810 这类）
_KV_PAIR_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=([-\d.eE+]+)")

# 同一点反复探测时探针会漂零点几毫米（实测同一格出现过 75.000 / 75.488 /
# 75.500 / 75.513 / 76.000），热床点位间距 35mm，用 1mm 容差归并既能把
# 漂移收回原位，也不会把相邻点误并成一个。
_XY_SNAP = 1.0
