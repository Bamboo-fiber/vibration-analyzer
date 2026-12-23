"""信号处理算法（纯 numpy，不依赖界面）。

  basic.py       滑动平均 / 基线扣除 / 补缺 / RMS / 归一化 / 聚类
  filters.py     低通 高通 带通 带阻 陷波（FFT 与 IIR）、滤波链解析
  linecancel.py  工频与干扰线抵消：精确陷波、自动找线、自适应抵消
  wavelet.py     小波降噪（haar/db2/db4/db6）、连续小波功率谱
  spectrum.py    幅值谱 / Welch / STFT / 采样率估计 / 主峰搜索
  strain.py      应变片跳变判据与有效率复核
  metrics.py     计算页公式求值 → 噪声(文件 notch_noise) / 信号(后 5% 最大) / SNR
  mesh.py        网床 25 点解析与二阶曲面拟合
  knee.py        压入位移曲线拐点检测
  probe.py       探针尾部特征（az 尾段、峰值、上升宽度）
  bst.py         块头 bst_zoft 的键值提取与格式化
  expr.py        计算页表达式白名单与求值
"""
