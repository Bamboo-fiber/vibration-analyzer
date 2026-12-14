# -*- coding: utf-8 -*-
"""打包 exe：python scripts/build.py [--clean]

版本号取自 analyzer/config.py 的 APP_VERSION，产物是 dist/波形分析器_v<版本>.exe。
不再需要为每个版本复制一份 .spec。
"""
import importlib.util
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "波形分析器.spec")
FALLBACK = r"C:/Users/122929/.venvs/wave/Scripts/pyinstaller.exe"


def app_version():
    src = open(os.path.join(ROOT, "analyzer", "config.py"), encoding="utf-8").read()
    return re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', src, re.M).group(1)


def pyinstaller():
    if importlib.util.find_spec("PyInstaller"):
        return [sys.executable, "-m", "PyInstaller"]
    if os.path.exists(FALLBACK):
        return [FALLBACK]
    raise SystemExit("找不到 PyInstaller：pip install pyinstaller")


def main(argv):
    ver = app_version()
    out = os.path.join(ROOT, "dist", "波形分析器_v%s.exe" % ver)
    if os.path.exists(out):
        print("先删旧产物：", out)
        os.remove(out)

    cmd = pyinstaller() + ["--noconfirm", SPEC]
    if "--clean" in argv:
        # 交给 PyInstaller 自己的缓存清理，别整目录递归删
        cmd.insert(2, "--clean")
    print("版本 %s\n执行：%s" % (ver, " ".join(cmd)))
    rc = subprocess.call(cmd, cwd=ROOT)
    if rc != 0:
        print("打包失败，退出码 %d" % rc)
        return rc
    if not os.path.exists(out):
        print("没找到产物：", out)
        return 1
    print("完成：%s（%.1f MB）" % (out, os.path.getsize(out) / 1048576))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
