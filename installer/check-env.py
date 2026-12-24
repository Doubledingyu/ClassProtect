#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""ClassProtect 运行环境自检：银河麒麟 ARM64/x86_64 兼容检查"""
import os
import platform
import shutil
import socket
import sys

REQUIRED = [
    ("python3", lambda: sys.version_info >= (3, 8)),
    ("requests", lambda: __import__("requests")),
    ("PyQt5", lambda: __import__("PyQt5.QtWidgets")),
    ("rsync", lambda: shutil.which("rsync")),
    ("截图工具", lambda: shutil.which("scrot") or shutil.which("import")),
]


def main():
    print("== ClassProtect 环境自检 ==")
    print("系统 :", platform.platform())
    print("架构 :", platform.machine())
    ok = True
    for name, fn in REQUIRED:
        try:
            value = fn()
            status = "OK" if value else "缺失"
            ok = ok and bool(value)
        except Exception as exc:
            status = f"缺失 ({exc})"
            ok = False
        print(f"{name:8}: {status}")
    for port in (8600,):
        sock = socket.socket()
        sock.settimeout(0.3)
        used = sock.connect_ex(("127.0.0.1", port)) == 0
        sock.close()
        print(f"端口 {port}: {'已被占用' if used else '可用'}")
    if platform.machine().lower() in ("aarch64", "arm64"):
        print("提示 : 当前为 ARM64，请使用 Architecture: all/arm64 的安装包，不要安装 amd64 离线包。")
    print("结果 :", "通过" if ok else "存在缺失项")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
