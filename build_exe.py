# -*- coding: utf-8 -*-
"""
本地打包脚本：生成单文件、带自定义图标与版本信息的 exe，并同步生成分发包 zip。

用法：python build_exe.py        （或双击 build_exe.bat）
产物：
  dist/离线证件照制作工具.exe
  dist/启动证件照工具.bat
  dist/离线证件照制作工具_v1.1_offline_win64.zip
"""

import os
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_NAME = "离线证件照制作工具"
ZIP_NAME = "离线证件照制作工具_v1.1_offline_win64.zip"
LAUNCHER_NAME = "启动证件照工具.bat"
LAUNCHER_TEXT = (
    "@echo off\r\n"
    'for %%F in ("%~dp0*.exe") do start "" "%%~fF" %*\r\n'
)


def main():
    os.chdir(HERE)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", APP_NAME,
        "--icon", os.path.join("assets", "app.ico"),
        "--version-file", os.path.join("assets", "version_info.txt"),
        "--add-data", "assets/app.ico;assets",
        "--collect-data", "cv2",
        "main.py",
    ]
    print(">", " ".join(cmd))
    rc = subprocess.call(cmd)
    if rc != 0:
        print("PyInstaller 打包失败，退出码：", rc)
        return rc

    dist = os.path.join(HERE, "dist")
    exe_path = os.path.join(dist, APP_NAME + ".exe")
    if not os.path.isfile(exe_path):
        print("未找到打包产物：", exe_path)
        return 1

    # 启动脚本（内容为纯 ASCII，避免 cmd 编码问题；自动启动同目录下的 exe）
    bat_path = os.path.join(dist, LAUNCHER_NAME)
    with open(bat_path, "w", encoding="ascii", newline="") as f:
        f.write(LAUNCHER_TEXT)

    # 同步生成分发包
    zip_path = os.path.join(dist, ZIP_NAME)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.write(exe_path, APP_NAME + ".exe")
        z.write(bat_path, LAUNCHER_NAME)

    print("打包完成：%s（%.1f MB）" % (exe_path, os.path.getsize(exe_path) / 1048576.0))
    print("分发包  ：%s（%.1f MB）" % (zip_path, os.path.getsize(zip_path) / 1048576.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
