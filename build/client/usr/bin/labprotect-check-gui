#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""机房还原客户端 - 图形化自检工具（双击桌面图标即可，不需要命令）。"""
import os
import shutil
import subprocess
import sys

from PyQt5.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

CHECK = "/usr/bin/labprotect-check"


def run_check():
    if os.geteuid() != 0:
        if not shutil.which("pkexec"):
            return 127, "系统缺少 pkexec，无法读取受保护配置。"
        args = ["pkexec", "/bin/bash", CHECK]
    else:
        args = ["/bin/bash", CHECK]
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return 124, "自检超时。"
    except Exception as exc:
        return 1, f"执行失败：{exc}"


class CheckWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("机房还原客户端自检")
        self.setMinimumWidth(680)
        self.setMinimumHeight(480)

        label = QLabel("点击“开始自检”查看客户端服务、配置、还原点和管理端连通性。\n需要输入开机密码授权读取受保护配置。")
        label.setWordWrap(True)

        self.out = QTextEdit()
        self.out.setReadOnly(True)

        btn = QPushButton("开始自检")
        btn.clicked.connect(self.refresh)
        quit_btn = QPushButton("退出")
        quit_btn.clicked.connect(self.close)
        row = QHBoxLayout()
        row.addWidget(btn)
        row.addStretch(1)
        row.addWidget(quit_btn)

        root = QVBoxLayout(self)
        root.addWidget(label)
        root.addLayout(row)
        root.addWidget(self.out)

        self.refresh()

    def refresh(self):
        self.out.clear()
        self.out.append("正在自检，请在弹出的授权窗口输入开机密码……")
        QApplication.processEvents()
        code, text = run_check()
        self.out.clear()
        self.out.append(text.strip() or "（无输出）")
        if code not in (0,):
            self.out.append(f"\n[自检返回码 {code}]")


def main():
    # 先设应用标识再创建 QApplication：任务栏/窗口标题栏显示统一图标而不是 python 图标
    for _p in (os.path.dirname(os.path.abspath(__file__)), "/opt/labprotect"):
        if _p and _p not in sys.path:
            sys.path.insert(0, _p)
    try:
        from PyQt5.QtCore import QCoreApplication
        QCoreApplication.setApplicationName("labprotect-check")
    except Exception:
        pass
    app = QApplication(sys.argv)
    try:
        import fontsetup
        fontsetup.apply(app, "labprotect-check", "机房还原客户端自检")
    except Exception:
        try:
            from PyQt5.QtGui import QIcon
            for _ic in ("/opt/labprotect/assets/icons/labprotect-128.png",
                        "/opt/labprotect/assets/icons/labprotect-64.png",
                        "/usr/share/icons/hicolor/128x128/apps/labprotect.png"):
                if os.path.isfile(_ic):
                    app.setWindowIcon(QIcon(_ic))
                    break
            app.setApplicationName("labprotect-check")
            if hasattr(app, "setDesktopFileName"):
                app.setDesktopFileName("labprotect-check")
        except Exception:
            pass
    w = CheckWindow()
    try:
        from PyQt5.QtGui import QIcon
        if not app.windowIcon().isNull():
            w.setWindowIcon(app.windowIcon())
    except Exception:
        pass
    w.show()
    return app.exec_()

if __name__ == "__main__":
    raise SystemExit(main())
