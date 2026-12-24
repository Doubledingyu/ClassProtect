# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""广播教学接收窗口：全屏显示"来源画面"——教师机屏幕，或被老师转播的某台同学屏幕。

画面来源由服务端决定：房间正在转播学生机时，/api/broadcast 返回该学生机的实时帧；
否则返回教师机广播帧。接收端不需要知道是谁在播。

学生端「屏幕广播」窗口的查看能力：
  · 三种查看：适应窗口（默认）/ 100% 实际大小 / 放大缩小（滚轮）
  · 平移：放大后按住左键拖动查看局部
  · 拍照：保存当前画面为 JPEG
  · 旋转：90 度一档
学生无法退出（吞按键 + 拒绝关闭），关掉后由 agent 主循环重新拉起。
"""
import io
import os
import sys

import requests
from PyQt5.QtCore import QPoint, QRect, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QTransform
from PyQt5.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMessageBox,
                             QPushButton, QVBoxLayout, QWidget)

SERVER = os.environ.get("LP_SERVER", "")
ROOM = os.environ.get("LP_BROADCAST_ROOM", "*")
INTERVAL_MS = 200          # 0.2 秒一帧（服务端毫秒 ETag，每帧都能识别）

TOPBAR_QSS = """
#topbar { background: rgba(29, 33, 41, 232); border-radius: 10px; }
#barHint { color: #E5E6EB; font-size: 13px; padding: 0 6px 0 8px; }
#barDot { color: #F53F3F; font-size: 13px; padding-left: 11px; }
#barZoom { color: #86909C; font-size: 12px; padding: 0 4px; }
QPushButton#tbBtn {
    background: transparent;
    color: #E5E6EB;
    border: none;
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 12px;
}
QPushButton#tbBtn:hover { background: rgba(46, 124, 246, 210); color: #FFFFFF; }
QPushButton#tbBtn:pressed { background: rgba(21, 87, 192, 235); color: #FFFFFF; }
QPushButton#tbBtn[sel="1"] { background: rgba(46, 124, 246, 235); color: #FFFFFF; }
"""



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

class Canvas(QWidget):
    """画面画布：支持缩放、平移、旋转，没有画面时显示提示文字。

    用自绘而不是 QLabel.setPixmap，因为"放大后拖动查看局部"必须自己算目标矩形。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pm = None
        self.zoom = 1.0          # 1.0 = 适应窗口
        self.pan = QPoint(0, 0)
        self.rot = 0
        self.hint = "正在接收画面…"
        self.auto_focus = False   # 自动对焦：画布跟随鼠标位置平移
        self.show_bird = False    # 放大/自动对焦时显示右上角鸟瞰图
        self.setMouseTracking(True)

    def set_frame(self, pm):
        self.pm = pm
        self.update()

    def set_hint(self, text):
        self.pm = None
        self.hint = text
        self.update()

    def _rotated(self):
        if self.pm is None:
            return None
        if self.rot:
            return self.pm.transformed(QTransform().rotate(self.rot), Qt.SmoothTransformation)
        return self.pm

    def base_rect(self):
        """适应窗口时的目标矩形（居中、保持比例）。"""
        pm = self._rotated()
        if pm is None:
            return QRect()
        sc = pm.scaled(self.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        return QRect((self.width() - sc.width()) // 2,
                     (self.height() - sc.height()) // 2,
                     sc.width(), sc.height())

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        pm = self._rotated()
        if pm is None:
            p.setPen(QColor("#D8D8D8"))
            f = QFont()
            f.setPointSize(18)
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignCenter, self.hint)
            return
        r = self.base_rect()
        if self.zoom != 1.0:
            nw = int(r.width() * self.zoom)
            nh = int(r.height() * self.zoom)
            r = QRect(r.center().x() - nw // 2, r.center().y() - nh // 2, nw, nh)
            r.translate(self.pan)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.drawPixmap(r, pm)
        # 鸟瞰图：显示整张画面 + 当前窗口正在看的那一块红框
        if self.zoom > 1.0 or self.show_bird:
            bw = max(120, min(200, self.width() // 6))
            bh = max(60, int(bw * pm.height() / float(max(1, pm.width()))))
            bx, by = self.width() - bw - 14, 14
            p.fillRect(QRect(bx - 3, by - 3, bw + 6, bh + 6), QColor(20, 20, 24, 210))
            p.drawPixmap(QRect(bx, by, bw, bh), pm)
            vx0 = max(0.0, -r.x() / float(max(1, r.width())))
            vy0 = max(0.0, -r.y() / float(max(1, r.height())))
            vx1 = min(1.0, (self.width() - r.x()) / float(max(1, r.width())))
            vy1 = min(1.0, (self.height() - r.y()) / float(max(1, r.height())))
            p.setPen(QPen(QColor("#F53F3F"), 2))
            p.drawRect(QRect(bx + int(vx0 * bw), by + int(vy0 * bh),
                             max(2, int((vx1 - vx0) * bw)),
                             max(2, int((vy1 - vy0) * bh))))

    def reset_view(self):
        self.zoom = 1.0
        self.pan = QPoint(0, 0)
        self.auto_focus = False
        self.show_bird = False
        self.update()

    def focus_at(self, pos):
        """自动对焦：让鼠标所指的画面点尽量落在鼠标位置（并限制不拖出太多）。"""
        if self.pm is None:
            return
        r0 = self.base_rect()
        if r0.width() <= 0 or r0.height() <= 0:
            return
        fx = max(0.0, min(1.0, (pos.x() - r0.x()) / float(r0.width())))
        fy = max(0.0, min(1.0, (pos.y() - r0.y()) / float(r0.height())))
        nw, nh = r0.width() * self.zoom, r0.height() * self.zoom
        cx0 = r0.center().x() - nw / 2.0
        cy0 = r0.center().y() - nh / 2.0
        px = pos.x() - fx * nw - cx0
        py = pos.y() - fy * nh - cy0
        limx = max(0.0, (nw - self.width()) / 2.0 + nw * 0.15)
        limy = max(0.0, (nh - self.height()) / 2.0 + nh * 0.15)
        px = max(-limx, min(limx, px))
        py = max(-limy, min(limy, py))
        self.pan = QPoint(int(px), int(py))
        self.update()


class TopBar(QWidget):
    """广播时屏幕上方的浮动条。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("topbar")
        # 自定义 QWidget 必须打开 WA_StyledBackground，否则 QSS 的
        # background / border-radius 不生效，渲染出来是个黑方块
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(TOPBAR_QSS)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 2, 4, 2)
        h.setSpacing(2)

        dot = QLabel("●")
        dot.setObjectName("barDot")
        h.addWidget(dot)
        self.hint = QLabel("正在接收教师演示")
        self.hint.setObjectName("barHint")
        h.addWidget(self.hint)
        self.zoom_lb = QLabel("适应窗口")
        self.zoom_lb.setObjectName("barZoom")
        h.addWidget(self.zoom_lb)

        self.b_fit = QPushButton("适应")
        self.b_auto = QPushButton("自动对焦")
        self.b_100 = QPushButton("100%")
        self.b_out = QPushButton("缩小")
        self.b_in = QPushButton("放大")
        self.b_shot = QPushButton("拍照")
        self.b_rot = QPushButton("旋转")
        self.b_hide = QPushButton("隐藏")
        for b, tip in ((self.b_fit, "整个教师画面缩放到窗口（默认）"),
                       (self.b_auto, "自动对焦：放大到 2 倍并跟随鼠标移动查看局部（右上角显示鸟瞰图）"),
                       (self.b_100, "按原始像素显示，可拖动查看局部"),
                       (self.b_out, "缩小一档"),
                       (self.b_in, "放大一档；放大后按住左键拖动可平移"),
                       (self.b_shot, "把当前画面保存成图片（JPEG）"),
                       (self.b_rot, "旋转 90 度显示"),
                       (self.b_hide, "隐藏这条工具栏（鼠标移到屏幕上边缘可再显示）")):
            b.setObjectName("tbBtn")
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumWidth(48)
            h.addWidget(b)

        self.adjustSize()
        self.setMinimumWidth(self.sizeHint().width())
        self.hide()


class Viewer(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("课堂管理系统")
        # 绕过窗口管理器：接收广播/演示时不进任务栏、不被 Alt+Tab 切走
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.X11BypassWindowManagerHint)
        self.setObjectName("viewerRoot")
        # 只给根窗口上黑底：裸 "background:#000" 会连顶部条一起盖成黑方块
        self.setStyleSheet("#viewerRoot{background:#000;}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        self.canvas = Canvas(self)
        lay.addWidget(self.canvas)

        self.fail = 0
        self.got = False
        self.last_mod = ""
        self.last_etag = ""
        self._drag_from = None
        self._pan_from = None

        self.topbar = TopBar(self)
        self.topbar.b_fit.clicked.connect(self.fit_view)
        self.topbar.b_auto.clicked.connect(self.toggle_auto_focus)
        self.topbar.b_100.clicked.connect(self.actual_size)
        self.topbar.b_out.clicked.connect(lambda: self.zoom_step(1 / 1.25))
        self.topbar.b_in.clicked.connect(lambda: self.zoom_step(1.25))
        self.topbar.b_shot.clicked.connect(self.save_photo)
        self.topbar.b_rot.clicked.connect(self.rotate_view)
        self.topbar.b_hide.clicked.connect(self.topbar.hide)

        self._bar_timer = QTimer(self)
        self._bar_timer.setSingleShot(True)
        self._bar_timer.timeout.connect(self.topbar.hide)
        self.setMouseTracking(True)

        try:
            self.setGeometry(QApplication.primaryScreen().geometry())
        except Exception:
            pass
        self.show()
        self._place_bar()

        self.timer = QTimer()
        self.timer.timeout.connect(self.fetch)
        self.timer.start(INTERVAL_MS)
        self.fetch()

    # ---------- 画面 ----------
    def fetch(self):
        try:
            headers = {}
            if self.last_etag:
                headers["If-None-Match"] = self.last_etag
            elif self.last_mod:
                headers["If-Modified-Since"] = self.last_mod
            r = requests.get(f"{SERVER}/api/broadcast", params={"room": ROOM},
                             headers=headers, timeout=4)
            if r.status_code == 304:
                self.fail = 0
                return
            if r.status_code == 200 and len(r.content) > 100:
                pm = QPixmap()
                pm.loadFromData(io.BytesIO(r.content).read(), "JPG")
                if not pm.isNull():
                    self.canvas.set_frame(pm)
                    self.last_mod = r.headers.get("Last-Modified", "")
                    self.last_etag = r.headers.get("ETag", "")
                    if not self.got:
                        self.got = True
                        self.show_bar(5000)     # 第一帧到了，把工具条亮出来
                    self.fail = 0
                    return
            self.fail += 1
        except Exception:
            self.fail += 1
        if not self.got:
            self.canvas.set_hint("正在接收画面…" if self.fail < 12
                                 else "老师暂未发送画面，请稍候")
        elif self.fail >= 12:
            self.canvas.set_hint("画面中断，正在重新连接…")

    # ---------- 查看模式：适应 / 100% / 放大平移 ----------
    def _update_zoom_label(self):
        z = self.canvas.zoom
        if getattr(self.canvas, "auto_focus", False):
            txt = "自动对焦 %d%%" % int(z * 100)
        else:
            txt = "适应窗口" if abs(z - 1.0) < 1e-6 else "%d%%" % int(z * 100)
        self.topbar.zoom_lb.setText(txt)
        af = bool(getattr(self.canvas, "auto_focus", False))
        for b, on in ((self.topbar.b_fit, abs(z - 1.0) < 1e-6 and not af),
                      (self.topbar.b_auto, af),
                      (self.topbar.b_100, z > 1.0 and not af)):
            b.setProperty("sel", "1" if on else "0")
            b.style().unpolish(b)
            b.style().polish(b)

    def toggle_auto_focus(self):
        """自动对焦：放大到 2 倍，鼠标移到哪里就自动平移到哪里。"""
        on = not bool(getattr(self.canvas, "auto_focus", False))
        self.canvas.auto_focus = on
        self.canvas.show_bird = on
        if on:
            self.canvas.zoom = max(2.0, self.canvas.zoom)
            self.canvas.pan = QPoint(0, 0)
        else:
            self.canvas.show_bird = self.canvas.zoom > 1.0
        self.canvas.update()
        self._update_zoom_label()
        self.show_bar(2500)

    def fit_view(self):
        self.canvas.reset_view()
        self.canvas.show_bird = False
        self._update_zoom_label()
        self.show_bar(2000)

    def actual_size(self):
        """100%：按原始像素显示（配合拖动查看局部）。"""
        pm = self.canvas._rotated()
        if pm is not None:
            r = self.canvas.base_rect()
            if r.width() > 0:
                self.canvas.auto_focus = False
                self.canvas.zoom = max(1.0, self.canvas.width() / float(r.width()))
                self.canvas.pan = QPoint(0, 0)
                self.canvas.show_bird = self.canvas.zoom > 1.0
                self.canvas.update()
        self._update_zoom_label()
        self.show_bar(2000)

    def zoom_step(self, factor):
        self.canvas.zoom = min(4.0, max(1.0, self.canvas.zoom * factor))
        if self.canvas.zoom <= 1.0001:
            self.canvas.zoom = 1.0
            self.canvas.pan = QPoint(0, 0)
            self.canvas.auto_focus = False
        self.canvas.show_bird = self.canvas.zoom > 1.0 or self.canvas.auto_focus
        self.canvas.update()
        self._update_zoom_label()
        self.show_bar(2000)

    def rotate_view(self):
        self.canvas.rot = (self.canvas.rot + 90) % 360
        self.canvas.update()
        self.show_bar(2000)

    def save_photo(self):
        if self.canvas.pm is None:
            QMessageBox.information(self, "拍照", "还没有接收到画面。")
            return
        import time
        d = export_dir()
        path = os.path.join(d, "教师演示-%s.jpg" % time.strftime("%Y%m%d-%H%M%S"))
        out = self.canvas._rotated()
        if out is not None and out.save(path, "JPG", 88):
            _fix_owner(path)
            QMessageBox.information(self, "已保存",
                                    "截图已保存到桌面「课堂管理系统」：\n%s" % path)
        else:
            QMessageBox.warning(self, "保存失败", "无法写入：%s" % path)

    # ---------- 顶部工具条 ----------
    def _place_bar(self):
        try:
            sh = self.topbar.sizeHint()
            self.topbar.setGeometry(max(0, (self.width() - sh.width()) // 2), 10,
                                    sh.width(), sh.height())
        except Exception:
            pass

    def show_bar(self, auto_hide_ms=3000):
        self._place_bar()
        self.topbar.show()
        self.topbar.raise_()
        if auto_hide_ms:
            self._bar_timer.start(auto_hide_ms)

    # ---------- 事件 ----------
    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_bar()

    def wheelEvent(self, e):
        # 滚轮缩放：向上放大、向下缩小
        self.zoom_step(1.15 if e.angleDelta().y() > 0 else 1 / 1.15)
        e.accept()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.canvas.zoom > 1.0:
            self._drag_from = e.pos()
            self._pan_from = QPoint(self.canvas.pan)
        e.accept()

    def mouseMoveEvent(self, e):
        # 放大后按住左键拖动 = 平移查看局部
        if self._drag_from is not None and (e.buttons() & Qt.LeftButton):
            self.canvas.pan = self._pan_from + (e.pos() - self._drag_from)
            self.canvas.update()
        elif getattr(self.canvas, "auto_focus", False):
            self.canvas.focus_at(e.pos())
        if e.y() <= 60:
            self.show_bar()      # 鼠标靠近屏幕上边缘时把工具栏叫回来
        e.accept()

    def mouseReleaseEvent(self, e):
        self._drag_from = None
        self._pan_from = None

    def keyPressEvent(self, e):
        e.accept()          # 吞掉按键，防止学生退出

    def closeEvent(self, e):
        e.ignore()


def main():
    if not SERVER:
        return
    app = QApplication(sys.argv)
    try:
        import fontsetup
        fontsetup.apply(app)
    except Exception:
        pass
    v = Viewer()
    v.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
