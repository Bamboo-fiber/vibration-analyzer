# -*- mode: python ; coding: utf-8 -*-
#
# The only build spec. The version in the binary name is read from
# analyzer/config.py, so a release bumps one constant and nothing else.
# PyInstaller always builds for the host platform: Linux here, .exe on
# Windows (the icon only applies there).

import io
import os
import re
import sys

ROOT = SPECPATH
_cfg = io.open(os.path.join(ROOT, "analyzer", "config.py"), encoding="utf-8").read()
APP_VERSION = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', _cfg, re.M).group(1)

NAME = "vibration-analyzer_v%s" % APP_VERSION
ICON = os.path.join(ROOT, "vibration-analyzer.ico")

a = Analysis(
    ["analyzer/main.py"],
    pathex=[ROOT],
    binaries=[],
    datas=[],
    # matplotlib's Tk toolbar draws its buttons with Pillow, which loads
    # PIL._tkinter_finder at runtime; PyInstaller does not see that import.
    hiddenimports=["PIL._tkinter_finder"],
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
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=ICON if sys.platform == "win32" else None,
)
