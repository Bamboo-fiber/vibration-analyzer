"""IMU 设备侧：协议、本机网络、数据源、设备参数。

  protocol.py  AA55 32 字节帧与 A55A USB 批量包解析、CRC16
  net.py       串口枚举、本机 IPv4 挑选（过滤虚拟网卡）、路径转换
  sources.py   串口原始读取、串口 / UDP / 演示三种采集线程
  device.py    ODR / 量程 / 换算表、sdkconfig 读写、usbipd 挂载
"""
