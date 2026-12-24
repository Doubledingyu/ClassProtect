#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""屏幕笔：整屏透明批注层。

讲课时在整屏上批注：画圈、划线、写字提示。因为广播教学是"截教师桌面"发送，
这一层透明批注同时会被广播出去，学生端能直接看到老师圈的地方。

设计：
  · 全屏透明置顶窗口，进入后鼠标交回给画布（批注完点"退出"恢复操作）；
  · 工具栏浮在左上角，可选颜色 / 粗细 / 撤销 / 清空 / 保存 / 退出；
  · 保存 = 桌面截图 + 笔迹合成 JPEG，存到 ~/Pictures。
"""
import os
import time

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QColor, QGuiApplication, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (QApplication, QHBoxLayout, QLabel, QPushButton,
                             QVBoxLayout, QWidget)

TOOLBAR_QSS = """
#penbar { background: rgba(29, 33, 41, 238); border-radius: 10px; }
#penhint { color: #C9CDD4; font-size: 12px; padding: 0 6px 0 12px; }
QPushButton#penColor {
    border: 1px solid rgba(255,255,255,60);
    border-radius: 4px;
    min-width: 22px;
    max-width: 22px;
    min-height: 22px;
    max-height: 22px;
}
QPushButton#penColor[sel="1"] { border: 2px solid #FFFFFF; }
QPushButton#penBtn {
    background: transparent;
    color: #E5E6EB;
    border: none;
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
}
QPushButton#penBtn:hover { background: rgba(46, 124, 246, 210); color: #FFFFFF; }
QPushButton#penBtn[sel="1"] { background: rgba(46, 124, 246, 235); color: #FFFFFF; }
"""

COLORS = [("红", "#F53F3F"), ("橙", "#FF7D00"), ("绿", "#00B42A"),
          ("蓝", "#2E7CF6"), ("白", "#FFFFFF"), ("黑", "#1D2129")]
WIDTHS = [3, 5, 8]



def _real_home():
    """当前图形登录用户的真实家目录（以 root 运行时不要用 /root）。"""
    try:
        if os.geteuid() != 0:
            return os.path.expanduser("~")
    except Exception:
        pass
    for k in ("SUDO_USER", "PKEXEC_USER", "USER", "LOGNAME"):
        u = (os.environ.get(k) or "").strip()
        if u and u != "root" and os.path.isdir(os.path.join("/home", u)):
            return os.path.join("/home", u)
    try:
        import pwd
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                cmd = open("/proc/%s/cmdline" % pid, "rb").read().decode("utf-8", "ignore")
            except Exception:
                continue
            if any(k in cmd for k in ("ukui-session", "ukui-wm", "peony", "mate-session",
                                      "gnome-session", "ksmserver", "kwin_x11", "Xorg")):
                try:
                    uid = os.stat("/proc/" + pid).st_uid
                    if uid >= 1000:
                        d = pwd.getpwuid(uid).pw_dir
                        if d and os.path.isdir(d) and not d.startswith("/root"):
                            return d
                except Exception:
                    continue
    except Exception:
        pass
    try:
        cands = [os.path.join("/home", n) for n in os.listdir("/home")
                 if not n.startswith(".") and os.path.isdir(os.path.join("/home", n))]
        if cands:
            return max(cands, key=lambda x: os.path.getmtime(x))
    except Exception:
        pass
    return os.path.expanduser("~")


def _desktop_dir():
    home = _real_home()
    for n in ("桌面", "Desktop"):
        d = os.path.join(home, n)
        if os.path.isdir(d):
            return d
    for n in ("图片", "Pictures", "文档", "Documents"):
        d = os.path.join(home, n)
        if os.path.isdir(d):
            return d
    return home


def export_dir():
    """保存截图/白板等导出文件的位置：真实用户桌面/课堂管理系统（不用 /root）。"""
    d = os.path.join(_desktop_dir(), "课堂管理系统")
    # 1.0.8 改名兼容：老目录「机房还原」首次运行时自动改名为新目录，已保存文件不丢
    try:
        _old_save = os.path.join(_desktop_dir(), "机房还原")
        if not os.path.isdir(d) and os.path.isdir(_old_save):
            os.rename(_old_save, d)
    except Exception:
        pass
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        return _desktop_dir()
    return d


def _fix_owner(path):
    try:
        if os.geteuid() == 0:
            st = os.stat(_real_home())
            os.chown(path, st.st_uid, st.st_gid)
    except Exception:
        pass

class 屏幕笔(QWidget):
    """全屏批注层。"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("labprotect_screenpen")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)

        self.strokes = []          # [{"c":颜色, "w":粗细, "pts":[(x,y),...]}]
        self.cur = None
        self.color = QColor(COLORS[0][1])
        self.pen_w = WIDTHS[0]

        # ---- 浮动工具栏 ----
        self.bar = QWidget(self)
        self.bar.setObjectName("penbar")
        self.bar.setAttribute(Qt.WA_StyledBackground, True)
        self.bar.setStyleSheet(TOOLBAR_QSS)
        h = QHBoxLayout(self.bar)
        h.setContentsMargins(10, 6, 8, 6)
        h.setSpacing(6)

        tip = QLabel("屏幕笔：左键拖动批注，Esc 退出")
        tip.setObjectName("penhint")
        h.addWidget(tip)

        self._color_btns = []
        for name, val in COLORS:
            b = QPushButton()
            b.setObjectName("penColor")
            b.setToolTip(name)
            b.setStyleSheet("background:%s;" % val)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, v=val, bt=b: self.pick_color(v, bt))
            h.addWidget(b)
            self._color_btns.append(b)
        if self._color_btns:
            self._color_btns[0].setProperty("sel", "1")

        self._width_btns = []
        for w in WIDTHS:
            b = QPushButton("%d" % w)
            b.setObjectName("penBtn")
            b.setToolTip("线宽 %d 像素" % w)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, ww=w, bt=b: self.pick_width(ww, bt))
            h.addWidget(b)
            self._width_btns.append(b)
        if self._width_btns:
            self._width_btns[0].setProperty("sel", "1")

        for text, tip2, cb in (("撤销", "撤销上一笔", self.undo),
                               ("清空", "清除全部笔迹", self.clear_all),
                               ("保存", "把当前屏幕与笔迹合成图片", self.save_shot),
                               ("退出", "退出批注（Esc）", self.leave)):
            b = QPushButton(text)
            b.setObjectName("penBtn")
            b.setToolTip(tip2)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(cb)
            h.addWidget(b)

        self.bar.adjustSize()
        self.showFullScreen()
        self._place_bar()

    def _place_bar(self):
        try:
            sh = self.bar.sizeHint()
            self.bar.setGeometry(24, 24, sh.width(), sh.height())
            self.bar.raise_()
        except Exception:
            pass

    # ---- 选择 ----
    def pick_color(self, val, btn):
        self.color = QColor(val)
        for b in self._color_btns:
            b.setProperty("sel", "1" if b is btn else "0")
            b.style().unpolish(b)
            b.style().polish(b)

    def pick_width(self, w, btn):
        self.pen_w = w
        for b in self._width_btns:
            b.setProperty("sel", "1" if b is btn else "0")
            b.style().unpolish(b)
            b.style().polish(b)

    # ---- 绘制 ----
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.cur = {"c": self.color.name(), "w": self.pen_w,
                        "pts": [(e.x(), e.y())]}
            self.strokes.append(self.cur)
            self.update()
        elif e.button() == Qt.RightButton:
            self.undo()

    def mouseMoveEvent(self, e):
        if self.cur is not None and (e.buttons() & Qt.LeftButton):
            self.cur["pts"].append((e.x(), e.y()))
            self.update()

    def mouseReleaseEvent(self, e):
        self.cur = None

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        for st in self.strokes:
            pen = QPen(QColor(st["c"]))
            pen.setWidth(st["w"])
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            pts = [QPoint(x, y) for x, y in st["pts"]]
            if len(pts) == 1:
                p.drawPoint(pts[0])
            for i in range(len(pts) - 1):
                p.drawLine(pts[i], pts[i + 1])

    # ---- 操作 ----
    def undo(self):
        if self.strokes:
            self.strokes.pop()
            self.update()

    def clear_all(self):
        self.strokes = []
        self.update()

    def save_shot(self):
        """桌面截图 + 笔迹合成，存 JPEG。"""
        try:
            scr = QGuiApplication.primaryScreen()
            base = scr.grabWindow(0)
            p = QPainter(base)
            p.setRenderHint(QPainter.Antialiasing, True)
            for st in self.strokes:
                pen = QPen(QColor(st["c"]))
                pen.setWidth(st["w"])
                pen.setCapStyle(Qt.RoundCap)
                p.setPen(pen)
                pts = [QPoint(x, y) for x, y in st["pts"]]
                for i in range(len(pts) - 1):
                    p.drawLine(pts[i], pts[i + 1])
            p.end()
            d = export_dir()
            path = os.path.join(d, "屏幕批注-%s.jpg" % time.strftime("%Y%m%d-%H%M%S"))
            if base.save(path, "JPG", 90):
                _fix_owner(path)
                self._flash("已保存到桌面「课堂管理系统」：%s" % path)
            else:
                self._flash("保存失败：无法写入 %s" % path)
        except Exception as e:
            self._flash("保存失败：%s" % e)

    def _flash(self, text):
        """顶部临时提示，1.6 秒后消失。"""
        from PyQt5.QtCore import QTimer
        lab = QLabel(text, self)
        lab.setStyleSheet("background:rgba(29,33,41,235);color:#E5E6EB;"
                          "border-radius:6px;padding:6px 12px;font-size:12px;")
        lab.adjustSize()
        lab.move(max(10, (self.width() - lab.width()) // 2), 90)
        lab.show()
        QTimer.singleShot(1600, lab.deleteLater)

    def leave(self):
        self.close()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
        elif e.key() == Qt.Key_Z and (e.modifiers() & Qt.ControlModifier):
            self.undo()
        else:
            e.accept()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_bar()

    def closeEvent(self, e):
        # 正常退出（不是被"防退出"拦着——这是教师端工具，允许关）
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        super().closeEvent(e)


def open_screenpen():
    """从管理端调用：打开屏幕笔（已有实例则提到前面）。"""
    global _PEN
    try:
        if _PEN is not None and _PEN.isVisible():
            _PEN.raise_()
            return _PEN
    except Exception:
        pass
    _PEN = 屏幕笔()
    _PEN.show()
    return _PEN


_PEN = None
