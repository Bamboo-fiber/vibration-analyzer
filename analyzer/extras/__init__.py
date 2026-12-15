"""每个页签一个模块 —— 界面上一个页 = 这里一个文件。

页签（界面上从左到右）             文件                     类              行数
  波形                             wave.py                  WavePageMixin     ~570
  数据表                           table.py                 TablePageMixin    ~200
  统计                             stat.py                  StatPageMixin    ~4330
  计算                             calc.py                  CalcPanel        ~2175
  拐点                             knee.py                  KneePanel         ~540
  频谱                             spectrum.py              SpectrumPanel     ~765
  时间                             timeline.py              TimePanel         ~750
  网床                             mesh.py                  MeshPanel         ~540
  筛选                             filter.py                FilterPanel       ~860
  偏移                             bst.py                   BstPanel         ~1215
  设备配置                         device.py                ImuDevicePanel    ~690
  实时采集（嵌在「波形」页里）       live.py                  ImuLivePanel      ~550

前三个（波形 / 数据表 / 统计）是 Mixin：它们要读写主窗口的状态（当前块、
当前日志、画布、工具栏），所以直接混入 AnalyzerWindow（见 analyzer/app.py）。
其余九页是独立的 tk.Frame 子类，由 ui/shell.py 在**第一次切到该页时**创建，
没打开过的页也就不占内存。

窗口公共部分（工具栏、目录栏、查看栏、打开文件、刷新、导出）不属于任何一页，
在 ui/shell.py 的 ShellMixin 里。
"""
