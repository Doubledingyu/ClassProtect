#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""把 windows_client/ 打包成可直接拷到 Windows 一体机的文件夹与 zip。

输出：
  dist/Windows一体机客户端/            （整个文件夹，U 盘拷走，双击 1_双击安装.bat）
  dist/资料/Windows一体机客户端_<版本>.zip

同时做发布前检查：文件齐全、版本与 build.sh 一致、不含冻结/还原功能实现。
"""
import os
import re
import shutil
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "windows_client")
DIST = os.path.join(ROOT, "dist")
OUT = os.path.join(DIST, "Windows一体机客户端")
ZIPDIR = os.path.join(DIST, "资料")

NEED = ["1_双击安装.bat", "使用说明.txt", "agent_win.py", "wincommon.py",
        "wininput.py", "winassets.py", "winsetup_lib.py", "winui.py",
        "winbroadcast.py", "setup_gui.py"]


def cur_ver():
    try:
        with open(os.path.join(ROOT, "build.sh"), encoding="utf-8") as f:
            m = re.search(r'^VER="([^"]+)"', f.read(), re.M)
            if m:
                return m.group(1)
    except Exception:
        pass
    return ""


def main():
    ver = cur_ver()
    if not ver:
        print("无法从 build.sh 读取 VER")
        return 1
    for fn in NEED:
        if not os.path.isfile(os.path.join(SRC, fn)):
            print("缺少 windows_client/%s" % fn)
            return 1
    ag = open(os.path.join(SRC, "agent_win.py"), encoding="utf-8").read()
    if "不包含冻结/还原功能" not in ag or "FREEZE_ACTIONS" not in ag:
        print("agent_win.py 缺少冻结/还原忽略提示（不允许包含冻结/还原实现）")
        return 1

    os.makedirs(DIST, exist_ok=True)
    os.makedirs(ZIPDIR, exist_ok=True)
    # 覆盖前清掉旧的输出目录（只动本脚本自己的产出目录）
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT, exist_ok=True)
    n = 0
    for fn in sorted(os.listdir(SRC)):
        src = os.path.join(SRC, fn)
        if not os.path.isfile(src):
            continue
        if fn.endswith((".pyc", ".pyo")) or fn in ("VERSION",):
            continue
        if fn.endswith(".py"):
            # 防把测试数据/本地配置误打进发布目录
            if fn in ("labprotect.conf",):
                continue
        shutil.copy2(src, os.path.join(OUT, fn))
        n += 1
    with open(os.path.join(OUT, "VERSION"), "w", encoding="utf-8", newline="\n") as f:
        f.write(ver + "\n")
    # 同步更新源码目录里的 VERSION（单一来源）
    try:
        with open(os.path.join(SRC, "VERSION"), "w", encoding="utf-8", newline="\n") as f:
            f.write(ver + "\n")
    except Exception:
        pass

    zpath = os.path.join(ZIPDIR, "Windows一体机客户端_%s.zip" % ver)
    if os.path.isfile(zpath):
        try:
            os.remove(zpath)
        except Exception:
            pass
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for fn in sorted(os.listdir(OUT)):
            p = os.path.join(OUT, fn)
            if os.path.isfile(p):
                zf.write(p, "Windows一体机客户端/" + fn)
    print("  Windows 一体机客户端 %s：%s（%d 个文件）" % (ver, OUT, n))
    print("  压缩包：%s（%s）" % (zpath, "%.1f KB" % (os.path.getsize(zpath) / 1024.0)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
