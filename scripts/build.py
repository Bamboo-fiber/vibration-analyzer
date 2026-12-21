# -*- coding: utf-8 -*-
"""Build the standalone binary: python3 scripts/build.py [--clean]

The version comes from APP_VERSION in analyzer/config.py; the output is
dist/vibration-analyzer_v<version> on Linux and ..._v<version>.exe on
Windows. PyInstaller only ever builds for the host platform, so this
script needs no platform switch.
"""
import importlib.util
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "vibration-analyzer.spec")
EXE_SUFFIX = ".exe" if sys.platform == "win32" else ""
# Used when the running interpreter has no PyInstaller: the venv that
# releases are built with (same name on Windows and Linux).
FALLBACKS = [
    os.path.expanduser("~/.venvs/wave/bin/pyinstaller"),
    os.path.expanduser("~/.venvs/wave/Scripts/pyinstaller.exe"),
]


def app_version():
    src = open(os.path.join(ROOT, "analyzer", "config.py"), encoding="utf-8").read()
    return re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', src, re.M).group(1)


def pyinstaller():
    if importlib.util.find_spec("PyInstaller"):
        return [sys.executable, "-m", "PyInstaller"]
    for p in FALLBACKS:
        if os.path.exists(p):
            return [p]
    raise SystemExit("PyInstaller not found: pip install pyinstaller")


def build_env():
    """Windows: let PyInstaller find Tcl/Tk DLLs in this interpreter's own env.

    A conda root's Library\\bin often sits earlier in PATH and can carry a
    different Tcl version (e.g. 8.6.14) than the venv's Tcl scripts (8.6.15).
    PyInstaller then bundles init.tcl and tcl86t.dll from two versions and the
    exe fails at startup with "version conflict for package Tcl".
    """
    env = os.environ.copy()
    if sys.platform == "win32":
        prefix = sys.base_prefix
        own = [os.path.join(prefix, "Library", "bin"), prefix,
               os.path.join(prefix, "Scripts")]
        old = env.get("PATH", "")
        env["PATH"] = os.pathsep.join(own + ([old] if old else []))
    return env


def main(argv):
    ver = app_version()
    out = os.path.join(ROOT, "dist", "vibration-analyzer_v%s%s" % (ver, EXE_SUFFIX))
    if os.path.exists(out):
        print("removing previous artifact:", out)
        os.remove(out)

    extra = ["--clean"] if "--clean" in argv else []
    cmd = pyinstaller() + extra + ["--noconfirm", SPEC]
    print("version %s\nrunning: %s" % (ver, " ".join(cmd)))
    rc = subprocess.call(cmd, cwd=ROOT, env=build_env())
    if rc != 0:
        print("build failed, exit code %d" % rc)
        return rc
    if not os.path.exists(out):
        print("artifact missing:", out)
        return 1
    print("done: %s (%.1f MB)" % (out, os.path.getsize(out) / 1048576))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
