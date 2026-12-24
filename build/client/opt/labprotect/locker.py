# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
锁屏程序：全屏黑窗口覆盖学生桌面，无法用鼠标/键盘关闭。
仅教师端下发 unlock_screen（pkill labprotect_locker）可解除。
"""
import sys
from PyQt5.QtWidgets import QApplication, QWidget
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont


class Locker(QWidget):
    def __init__(self, black=False, text=""):
        super().__init__()
        self.black = black
        if not text:
            text = ("老师正在讲授\n\n请抬头看屏幕或黑板"
                    if black else "🔒 本机已被教师锁定\n\n请等待教师解除锁定")
        self.text = text
        self.setWindowTitle("课堂管理系统")
        # 绕过窗口管理器：锁屏/黑屏不出现任务栏/概览，也不能被切换器切走
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.X11BypassWindowManagerHint)
        try:
            from PyQt5.QtWidgets import QApplication
            self.setGeometry(QApplication.primaryScreen().geometry())
        except Exception:
            pass
        self.show()
        self.setCursor(Qt.BlankCursor)

    def paintEvent(self, event):
        from PyQt5.QtGui import QPainter, QColor
        p = QPainter(self)
        # 锁屏用近黑（让人看得出是"被锁"），黑屏用纯黑（讲课时不刺眼、也不暴露桌面）
        p.fillRect(self.rect(), QColor(0, 0, 0) if self.black else QColor(10, 10, 14))
        p.setPen(QColor(120, 130, 150))
        p.setFont(QFont("Noto Sans CJK SC", 22, QFont.Bold))
        p.drawText(self.rect(), Qt.AlignCenter, self.text)

    def keyPressEvent(self, e):
        # 吞掉所有按键（包括 Alt+F4 / Ctrl+Alt+T）
        e.accept()

    def closeEvent(self, e):
        e.ignore()  # 拒绝一切关闭请求


def main():
    args = sys.argv[1:]
    black = "--black" in args
    text = ""
    if "--text" in args:
        i = args.index("--text")
        if i + 1 < len(args):
            text = args[i + 1]
    app = QApplication(sys.argv)
    # 随包中文字体：缺字体的机器上否则会显示成方块
    try:
        import fontsetup
        fontsetup.apply(app)
    except Exception:
        pass
    app.setOverrideCursor(Qt.BlankCursor)
    w = Locker(black=black, text=text)
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
