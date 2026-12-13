"""波形分析器（Waveform Analyzer）包。

按「界面页」拆分后的结构：

  ui/     窗口框架、通用控件、格式化工具
  pages/  每个页签一个模块（波形/数据表/统计/计算/拐点/频谱/时间/网床/筛选/偏移/实时/设备）
  data/   日志数据模型与解析加载
  dsp/    信号处理算法（滤波、频谱、小波、指标）
  imu/    IMU 协议、串口与 UDP 数据源、WSL / sdkconfig 工具

入口仍是根目录的 grid_viewer.py（兼容层），启动器 deepseek_python_*.py 不用改。
"""

from .config import APP_VERSION, APP_TITLE, MIN_FW_VERSION

__all__ = ["APP_VERSION", "APP_TITLE", "MIN_FW_VERSION"]
