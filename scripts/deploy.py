# -*- coding: utf-8 -*-
"""Install the built binary so it can be launched by name.

Linux  : copies dist/vibration-analyzer_v<ver> to ~/.local/bin/vibration-analyzer
         and writes a .desktop entry, so `vibration-analyzer` works from any
         terminal and the app appears in the WSLg application list.
Windows: copies the exe to the Desktop and sends previous versions to the
         Recycle Bin (undoable, not deleted).

Usage: python3 scripts/deploy.py
"""
import glob
import os
import re
import shutil
import stat
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE_SUFFIX = ".exe" if sys.platform == "win32" else ""
NAME = "vibration-analyzer"


def app_version():
    src = open(os.path.join(ROOT, "analyzer", "config.py"), encoding="utf-8").read()
    return re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', src, re.M).group(1)


def artifact(ver):
    return os.path.join(ROOT, "dist", "%s_v%s%s" % (NAME, ver, EXE_SUFFIX))


def deploy_linux(src):
    bin_dir = os.path.join(os.path.expanduser("~"), ".local", "bin")
    os.makedirs(bin_dir, exist_ok=True)
    dst = os.path.join(bin_dir, NAME)
    shutil.copyfile(src, dst)
    os.chmod(dst, os.stat(dst).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print("installed: %s (%.1f MB)" % (dst, os.path.getsize(dst) / 1048576))

    app_dir = os.path.join(os.path.expanduser("~"), ".local", "share", "applications")
    os.makedirs(app_dir, exist_ok=True)
    entry = os.path.join(app_dir, NAME + ".desktop")
    with open(entry, "w", encoding="utf-8", newline="\n") as f:
        f.write(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Vibration Analyzer\n"
            "Comment=Waveform analysis for IMU vibration logs\n"
            "Exec=%s %%f\n"
            "Terminal=false\n"
            "Categories=Science;Engineering;\n" % dst
        )
    print("desktop entry: %s" % entry)
    print("launch with: %s [log-file-or-folder]" % NAME)


def to_recycle(paths):
    """Win32 SHFileOperationW: same as Explorer's delete, lands in Recycle Bin."""
    import ctypes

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
        print("recycle bin failed (%d), files kept" % rc)


def deploy_windows(src):
    desktop = os.path.join(os.path.expanduser("~"), "Desktop")
    dst = os.path.join(desktop, os.path.basename(src))
    shutil.copyfile(src, dst)
    print("desktop updated: %s (%.1f MB)" % (dst, os.path.getsize(dst) / 1048576))

    olds = [p for p in glob.glob(os.path.join(desktop, NAME + "_v*" + EXE_SUFFIX))
            if os.path.normcase(p) != os.path.normcase(dst)]
    if olds:
        to_recycle(olds)
        print("previous versions moved to Recycle Bin: %s"
              % ", ".join(os.path.basename(p) for p in olds))
    else:
        print("no older version on the Desktop")


def main():
    ver = app_version()
    src = artifact(ver)
    if not os.path.exists(src):
        print("nothing to deploy, run scripts/build.py first:", src)
        return 1
    if sys.platform == "win32":
        deploy_windows(src)
    else:
        deploy_linux(src)
    return 0


if __name__ == "__main__":
    sys.exit(main())
