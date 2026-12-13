"""每个页签一个模块。

  wave.py      波形页（Mixin，挂在主窗口上）
  table.py     数据表页（Mixin）
  stat.py      统计页（Mixin，最大的一页）
  calc.py      计算页
  knee.py      拐点页
  spectrum.py  频谱页
  timeline.py  时间页
  mesh.py      网床页
  filter.py    筛选页
  bst.py       偏移页
  live.py      实时采集页
  device.py    设备配置页

波形 / 数据表 / 统计三页做成 Mixin（方法体原样搬自主窗口，靠 self 共享
状态），其余九页是独立的 tk.Frame 子类。主窗口在 ui/shell.py 里创建它们。
"""
