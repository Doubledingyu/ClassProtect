#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
机房还原客户端 - 图形化卸载密码验证（供 GUI 包管理器调用）
密码校验通过后写入标记文件，使 prerm 不再重复询问。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (HERE, "/usr/bin", "/opt/labprotect"):
    if p not in sys.path:
        sys.path.insert(0, p)

FLAG = os.environ.get("LABPROTECT_UNINSTALL_FLAG", "")


def _load_verify():
    """优先用同目录 adminverify.py，其次 /usr/bin/labprotect-verify"""
    import importlib.util
    for cand in (os.path.join(HERE, "adminverify.py"),
                 "/opt/labprotect/adminverify.py",
                 "/usr/bin/labprotect-verify"):
        if os.path.isfile(cand):
            spec = importlib.util.spec_from_file_location("labprotect_adminverify", cand)
            if spec and spec.loader:
                m = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(m)
                return m
    return None


def _graphics_ready():
    """确认图形会话真的可用（DISPLAY 变量存在但 X 未启动时要能识别出来）"""
    if not sys.platform.startswith("linux"):
        return True
    wayland = os.environ.get("WAYLAND_DISPLAY")
    if wayland:
        return os.path.exists(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/run/user/0"), wayland))
    disp = os.environ.get("DISPLAY", "")
    if not disp:
        return False
    host, _, num = disp.rpartition(":")
    if num.split(".")[0].isdigit():
        sock = f"/tmp/.X11-unix/X{num.split('.')[0]}"
        if host in ("", "unix"):
            return os.path.exists(sock)
    return True


def ask_gui():
    if not _graphics_ready():
        return None
    try:
        from PyQt5.QtWidgets import (QApplication, QDialog, QVBoxLayout, QLabel,
                                     QLineEdit, QDialogButtonBox, QMessageBox)
    except ImportError:
        return None      # 没有图形环境时交由调用方降级
    try:
        for p in (os.path.dirname(os.path.abspath(__file__)), "/opt/labprotect"):
            if p and p not in sys.path:
                sys.path.insert(0, p)
        try:
            from PyQt5.QtCore import QCoreApplication
            QCoreApplication.setApplicationName("labprotect-client-setup")
        except Exception:
            pass
        app = QApplication.instance() or QApplication(sys.argv)
    except Exception:
        return None
    try:
        import fontsetup
        fontsetup.apply(app, "labprotect-client-setup", "机房还原客户端卸载")
    except Exception:
        pass
    d = QDialog()
    d.setWindowTitle("卸载机房还原客户端")
    d.setMinimumWidth(420)
    v = QVBoxLayout(d)
    v.addWidget(QLabel("卸载将移除开机还原与教学管控功能。\n请输入管理密码确认："))
    le = QLineEdit()
    le.setEchoMode(QLineEdit.Password)
    le.setPlaceholderText("管理密码")
    v.addWidget(le)
    box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    box.accepted.connect(d.accept)
    box.rejected.connect(d.reject)
    v.addWidget(box)
    le.setFocus()
    if d.exec_() != QDialog.Accepted:
        return ""
    return le.text()


def main():
    av = _load_verify()
    if av is None:
        sys.stderr.write("缺少校验模块，请改用： sudo labprotect-uninstall\n")
        return 1

    pw = ask_gui()
    if pw is None:                 # 无图形环境 → 退化为标准输入/终端
        if sys.stdin.isatty():
            pw = av.read_password(False)
        else:
            pw = sys.stdin.readline().rstrip("\r\n")
        if not pw:
            sys.stderr.write("未获取到密码，卸载已取消。\n")
            return 1
    if not pw:
        return 1
    if not (av.verify(pw) or av.online_verify(pw)):
        sys.stderr.write("密码错误，卸载已被拒绝。\n")
        return 1
    if FLAG:
        try:
            with open(FLAG, "w") as f:
                f.write("ok\n")
            os.chmod(FLAG, 0o600)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
