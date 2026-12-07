#!/usr/bin/env python3
"""在 Windows 上把 ucopy_server 打包成单文件 exe。

产物：dist\\UCopy-Server-windows-x64.exe
用法：python build_windows.py

说明：
    - 纯标准库，不需要 pywin32
    - HTTPS 需要 openssl；没有时服务器会自动以 HTTP 启动（日志里有提示）
"""

import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
OUTPUT = "UCopy-Server-windows-x64.exe"


def main() -> int:
    if sys.platform != "win32":
        print("build_windows.py 只能在 Windows 上运行；macOS 用 build_macos.sh",
              file=sys.stderr)
        return 1
    os.chdir(ROOT)
    py = os.environ.get("PYTHON") or sys.executable

    try:
        subprocess.run([py, "-m", "PyInstaller", "--version"], check=True)
    except (OSError, subprocess.CalledProcessError):
        print(f"{py} 没有安装 pyinstaller，先运行：{py} -m pip install pyinstaller",
              file=sys.stderr)
        return 1

    for name in ("build", "dist"):
        shutil.rmtree(os.path.join(ROOT, name), ignore_errors=True)

    cmd = [
        py, "-m", "PyInstaller",
        "--onefile",
        "--name", "ucopy-server",
        "--console",
        "--add-data", "ucopy_server/static" + os.pathsep + "ucopy_server/static",
        "--collect-submodules", "ucopy_server",
        "--noconfirm",
        "ucopy_server/server.py",
    ]
    print("[build] " + " ".join(cmd))
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(f"PyInstaller 退出码 {result.returncode}", file=sys.stderr)
        return result.returncode

    src = os.path.join(ROOT, "dist", "ucopy-server.exe")
    if not os.path.isfile(src):
        print(f"构建失败：{src} 不存在", file=sys.stderr)
        for name in sorted(os.listdir(os.path.join(ROOT, "dist"))):
            print("  dist/ " + name)
        return 1
    dst = os.path.join(ROOT, "dist", OUTPUT)
    shutil.move(src, dst)
    print(f"[done] dist\\{OUTPUT}  ({os.path.getsize(dst) / 1048576:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
