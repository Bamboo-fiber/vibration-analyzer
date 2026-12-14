# -*- coding: utf-8 -*-
"""发布 exe 到桌面：python scripts/deploy.py

把 dist/ 里当前版本的 exe 复制到桌面，旧版本的 波形分析器_v*.exe 移入回收站
（不是直接删，留着可还原）。
"""
import ctypes
import glob
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DESKTOP = os.path.join(os.path.expanduser("~"), "Desktop")


def app_version():
    src = open(os.path.join(ROOT, "analyzer", "config.py"), encoding="utf-8").read()
    return re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', src, re.M).group(1)


def to_recycle(paths):
    """走 Win32 SHFileOperationW，和资源管理器「删除」一样进回收站。"""
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", ctypes.c_void_p),
                    ("wFunc", ctypes.c_uint),
                    ("pFrom", ctypes.c_wchar_p),
                    ("pTo", ctypes.c_wchar_p),
                    ("fFlags", ctypes.c_ushort),
                    ("fAnyOperationsAborted", ctypes.c_int),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", ctypes.c_wchar_p)]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x40
    FOF_NOCONFIRMATION = 0x10
    FOF_SILENT = 0x4
    src = "\0".join(paths) + "\0\0"
    op = SHFILEOPSTRUCTW(None, FO_DELETE, src, None,
                         FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT,
                         0, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0:
        print("移入回收站失败（%d），保留原文件" % rc)


def main():
    ver = app_version()
    src = os.path.join(ROOT, "dist", "波形分析器_v%s.exe" % ver)
    if not os.path.exists(src):
        print("没有产物，先跑 python scripts/build.py：", src)
        return 1

    dst = os.path.join(DESKTOP, os.path.basename(src))
    shutil.copyfile(src, dst)
    print("已更新桌面：%s（%.1f MB）" % (dst, os.path.getsize(dst) / 1048576))

    olds = [p for p in glob.glob(os.path.join(DESKTOP, "波形分析器_v*.exe"))
            if os.path.normcase(p) != os.path.normcase(dst)]
    if olds:
        to_recycle(olds)
        print("旧版本已移入回收站：%s" % "、".join(os.path.basename(p) for p in olds))
    else:
        print("桌面上没有其它旧版本")
    return 0


if __name__ == "__main__":
    sys.exit(main())
