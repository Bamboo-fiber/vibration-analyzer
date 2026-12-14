# -*- mode: python ; coding: utf-8 -*-
#
# 打包配置只此一份：exe 名字里的版本号从 analyzer/config.py 读，
# 升版本只改那一个常量，不用再复制 spec。

import io
import os
import re

ROOT = SPECPATH
_cfg = io.open(os.path.join(ROOT, "analyzer", "config.py"), encoding="utf-8").read()
APP_VERSION = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', _cfg, re.M).group(1)

a = Analysis(
    ["analyzer/main.py"],
    pathex=[ROOT],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="波形分析器_v%s" % APP_VERSION,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(ROOT, "波形分析器.ico"),
)
