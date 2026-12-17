# -*- coding: utf-8 -*-
"""IMU 协议：AA55 32 字节帧与 A55A USB 批量包解析。

拆分自原单文件主程序，函数体未改动；改算法只改这里。
"""

import struct


__all__ = ["IMU_FRAME_SIZE", "IMU_MAGIC", "IMU_FRAME_FMT", "IMU_USB_MAGIC", "IMU_USB_MAGIC2", "IMU_USB_HDR_SIZE", "IMU_USB_SAMPLE_BYTES", "IMU_USB_MAX_COUNT", "IMU_USB_MAX_PERIOD_US", "IMU_CH_KEYS", "IMU_AXIS_COLORS", "_imu_crc_table", "imu_crc16", "imu_parse_frame", "imu_parse_buffer", "imu_parse_stream", "_IMU_CRC_TAB"]


IMU_FRAME_SIZE = 32


IMU_MAGIC = b"\xAA\x55"


IMU_FRAME_FMT = "<2sHQhhh hhhHHI".replace(" ", "")


# 固件「Bulk transmission」之后，USB 实时流改成了紧凑批量包（没有 CRC）：
#   0 magic 2B A55A | 2 count u16 | 4 t0_us u64 | 12 period_us u32  → 16B 头
#   后面 count × 12B 样本，顺序 gyro xyz + accel xyz，int16 小端。
# Flash 录制和 UDP 仍是 32 字节 AA55 帧，串口流里两种都可能出现。
IMU_USB_MAGIC = b"\xA5\x5A"

# 第二颗传感器（独立 SPI 总线）用另一对 magic，16 字节包头本身不变（已经塞满，
# 加字段会同时破坏上下位机）。上位机靠 magic 把两路分流，旧固件只有 A5 5A，
# 新上位机照常能读。
IMU_USB_MAGIC2 = b"\xA6\x6A"


IMU_USB_HDR_SIZE = 16


IMU_USB_SAMPLE_BYTES = 12


IMU_USB_MAX_COUNT = (2048 - IMU_USB_HDR_SIZE) // IMU_USB_SAMPLE_BYTES


# 批量包没有 CRC，count 和 period 是唯一能用来识别假帧头的字段。
# period 对应 104 Hz(9615us) ~ 6664 Hz(150us)，放宽到 10 Hz 以下才算异常。
IMU_USB_MAX_PERIOD_US = 100000


IMU_CH_KEYS = ("ax", "ay", "az", "gx", "gy", "gz")


IMU_AXIS_COLORS = ("#d62728", "#2ca02c", "#1f77b4")     # X 红 / Y 绿 / Z 蓝




def _imu_crc_table():
    tab = []
    for i in range(256):
        c = i << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
        tab.append(c)
    return tab




_IMU_CRC_TAB = _imu_crc_table()




def imu_crc16(data):
    """CRC16-CCITT（固件里用的就是这个，多项式 0x1021，初值 0xFFFF）。"""
    crc = 0xFFFF
    for b in data:
        crc = ((crc << 8) ^ _IMU_CRC_TAB[((crc >> 8) ^ b) & 0xFF]) & 0xFFFF
    return crc




def imu_parse_frame(raw):
    """32 字节 → (seq, ts_us, accel3, gyro3, flags, sensor)；校验不过返回 None。

    `sensor` 来自帧尾的 reserved 字段：固件 2.4.0 起把它拿来放传感器编号
    （0 = 第一颗，1 = 第二颗），这样 Wi-Fi UDP 和 Flash 录制也能分清是第几颗。
    旧固件那里恒为 0，所以老录制文件解出来全部归第一颗，行为不变。
    """
    if len(raw) != IMU_FRAME_SIZE or raw[:2] != IMU_MAGIC:
        return None
    _, seq, ts, gx, gy, gz, ax, ay, az, flags, crc, res = \
        struct.unpack(IMU_FRAME_FMT, raw)
    if imu_crc16(raw[:26]) != crc:
        return None
    return seq, ts, (ax, ay, az), (gx, gy, gz), flags, (res or 0)




def imu_parse_buffer(buf):
    """从字节流里抠出所有合法帧，返回 (frames, 剩余尾部)。

    串口是字节流，帧可能被切开；UDP 一次一个数据报（内含 N×32 字节），
    两种都走这一条路径。
    """
    frames = []
    while True:
        i = buf.find(IMU_MAGIC)
        if i < 0:
            return frames, (buf[-1:] if buf[-1:] == b"\xAA" else b"")
        if i > 0:
            buf = buf[i:]
        if len(buf) < IMU_FRAME_SIZE:
            return frames, buf
        f = imu_parse_frame(bytes(buf[:IMU_FRAME_SIZE]))
        if f is not None:
            frames.append(f)
            buf = buf[IMU_FRAME_SIZE:]
        else:
            buf = buf[2:]              # 假帧头，跳过继续找




def imu_parse_stream(buf, seq, state=None):
    """USB 串口字节流 → (frames, 剩余尾部, 新 seq, 本次检出的丢帧数)。

    批量包（A55A / A66A）和旧 32 字节帧（AA55）都要能解：固件升级前后、以及
    「dump」之类命令回吐的录制数据都会走这条流。

    每个帧元组末尾多带一个元素：**传感器编号**（0 = 第一颗，1 = 第二颗）。
    旧固件和 UDP 路径没有这个字段，调用方按「没有就当 0」处理即可。

    两颗传感器的批量包交替到达，所以序号、时间轴基线都必须**按传感器分开**
    记：共用一个计数器的话，上位机按 seq 跳变数丢帧时会把另一颗的帧算进来。

    批量包不带序号，所以主机自己连续编号——这意味着 _sink 里那套「靠 seq
    跳变数丢帧」对批量包**永远是 0**，固件真丢了帧也看不出来。丢帧改用包头
    时间戳的连续性来判断：下一个包的 t0 应该等于上一个包的 t0 + count*period，
    多出来的间隔按 period 折算成丢帧数。state 是调用方持有的 dict，跨多次
    调用记住每颗传感器上一个包的结束时间；不传就不做丢帧检测。

    注意丢帧数单独返回，**不能塞进帧的 flags 字段**：旧帧和 UDP 路径的
    flags 是固件自己的位域，拿它当丢帧数会算出天文数字。
    """
    frames = []
    drops = 0
    st = state if state is not None else {}
    while buf:
        # 三种帧头里挑最靠前的那个
        cands = []
        i_old = buf.find(IMU_MAGIC)
        if i_old >= 0:
            cands.append((i_old, 0))
        i_a = buf.find(IMU_USB_MAGIC)
        if i_a >= 0:
            cands.append((i_a, 1))
        i_b = buf.find(IMU_USB_MAGIC2)
        if i_b >= 0:
            cands.append((i_b, 2))
        if not cands:
            tail = buf[-1:] if buf[-1:] in (b"\xAA", b"\xA5", b"\xA6") else b""
            return frames, tail, seq, drops
        i, kind = min(cands)
        if i:
            buf = buf[i:]

        if kind == 0:                      # 旧 32 字节帧（自带序号）
            if len(buf) < IMU_FRAME_SIZE:
                return frames, buf, seq, drops
            f = imu_parse_frame(bytes(buf[:IMU_FRAME_SIZE]))
            if f is None:
                buf = buf[2:]              # 假帧头，跳过继续找
                continue
            frames.append(f + (0,))
            seq = (f[0] + 1) & 0xFFFF      # 旧帧自带序号，跟上它
            buf = buf[IMU_FRAME_SIZE:]
            continue

        sensor = kind - 1                  # 0 = A5 5A，1 = A6 6A
        if len(buf) < IMU_USB_HDR_SIZE:
            return frames, buf, seq, drops
        count, t0, period = struct.unpack_from("<HQI", buf, 2)
        if (count == 0 or count > IMU_USB_MAX_COUNT
                or period == 0 or period > IMU_USB_MAX_PERIOD_US):
            buf = buf[2:]                  # 假帧头，跳过继续找
            continue
        need = IMU_USB_HDR_SIZE + count * IMU_USB_SAMPLE_BYTES
        if len(buf) < need:
            return frames, buf, seq, drops
        vals = struct.unpack_from("<%dh" % (count * 6), buf,
                                  IMU_USB_HDR_SIZE)
        if state is not None:
            k_end, k_per = "end_us%d" % sensor, "period%d" % sensor
            last_end = st.get(k_end)
            # 用上一个包的 period 折算，这样中途改 ODR 也不会误判。
            ref = st.get(k_per) or period
            gap = t0 - last_end if last_end is not None else 0
            # gap <= 0：设备重启时间戳归零，不算丢帧。
            if gap > 0 and ref > 0:
                n = gap // ref
                if 0 < n <= IMU_USB_MAX_COUNT:
                    drops += int(n)
            st[k_end] = t0 + count * period
            st[k_per] = period
        # 每颗传感器各自连续编号：第一颗沿用调用方传进来的 seq（旧行为），
        # 第二颗从 0 开始，之后都记在 state 里，跨调用接着走。
        k_seq = "seq%d" % sensor
        base = st.get(k_seq, seq if sensor == 0 else 0)
        for i in range(count):
            o = i * 6
            frames.append((((base + i) & 0xFFFF), t0 + i * period,
                           (vals[o + 3], vals[o + 4], vals[o + 5]),
                           (vals[o], vals[o + 1], vals[o + 2]), 0, sensor))
        base = (base + count) & 0xFFFF
        if state is not None:
            st[k_seq] = base
        if sensor == 0:
            seq = base
        buf = buf[need:]
    return frames, b"", seq, drops
