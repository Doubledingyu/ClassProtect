#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""键鼠同步提示条（学生机）。

进入键鼠同步模式时由 agent 拉起：屏幕顶部居中显示「键鼠同步中」，窗口不抢焦点、
不接收鼠标事件（学生点不到；此时物理键鼠也被 agent 锁定）；老师点停止后由 agent 结束本进程。
"""
import sys

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QLabel, QWidget


class SyncBar(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.Tool | Qt.X11BypassWindowManagerHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setStyleSheet("background-color: #1557C0; border-radius: 8px;")
        self.lb = QLabel("● 键鼠同步中 · 请跟随老师操作（键鼠已暂时锁定）", self)
        self.lb.setStyleSheet("color: #FFFFFF; font-size: 15px; font-weight: 600;"
                              " padding: 7px 16px; background: transparent;")
        self.lb.adjustSize()
        self.resize(self.lb.width() + 16, self.lb.height() + 4)
        self.lb.move(8, 2)

    def showEvent(self, e):
        super().showEvent(e)
        try:
            scr = QApplication.primaryScreen().geometry()
            self.move(scr.x() + (scr.width() - self.width()) // 2, scr.y() + 6)
        except Exception:
            pass
        try:
            self.raise_()
        except Exception:
            pass


def main():
    try:
        from PyQt5.QtCore import QCoreApplication
        QCoreApplication.setApplicationName("labprotect-syncbar")
    except Exception:
        pass
    app = QApplication(sys.argv)
    try:
        import fontsetup
        fontsetup.apply(app, "labprotect-syncbar", "课堂管理系统")
    except Exception:
        app.setApplicationName("labprotect-syncbar")
    bar = SyncBar()
    bar.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
