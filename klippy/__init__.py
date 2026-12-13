"""波形分析器 · 上位机（Klipper 把 PC 这一侧叫 klippy，这里沿用同样的分法）。

整个仓库分两半：

  klippy/    ← 本包：跑在电脑上的 Python（界面、算法、日志解析、下发参数）
  firmware/  ← 下位机 ESP32-S3 固件（源码在独立仓库，这里只放对接说明）

包内结构：

  klippy.py  唯一入口（python klippy/klippy.py）
  app.py     主窗口 AnalyzerWindow
  config.py  版本号、配色、正则、协议常量
  ui/        窗口框架、通用控件、格式化
  pages/     每个页签一个模块
  data/      日志数据模型、解析与加载
  dsp/       信号处理算法（滤波、频谱、小波、指标、网床、拐点）
  imu/       IMU 协议、串口 / UDP 数据源、设备参数
"""

from .config import APP_VERSION, APP_TITLE, MIN_FW_VERSION

__all__ = ["APP_VERSION", "APP_TITLE", "MIN_FW_VERSION"]
