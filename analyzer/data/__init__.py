"""日志数据：解析原语、数据模型、加载与批量。

  parse.py   块头 / probe 块 / POINT 记录的正则与提取函数
  models.py  GridLog / ProbeLog / PointLog / TimeLog / ProbeTimingLog
  loader.py  load_log、目录扫描、多文件时序合并、FolderLog

三种格式的说明见根目录 analyzer/app.py 顶部的文档字符串。
"""
