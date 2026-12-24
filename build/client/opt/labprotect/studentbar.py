#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""学生端课堂工具栏（屏幕顶部呼出的工具条）。

交互约定：
  · 平时收起在屏幕顶部正中，只露出一条小柄「▾ 举手 · 作业」；
  · 鼠标移到屏幕上沿中间（或移到小柄上）自动展开整条工具栏；
  · 鼠标离开工具栏约 0.5 秒后自动收起，不遮挡桌面操作；
  · 没有关闭按钮，不能退出；被强行结束后由 agent 主循环重新拉起。

功能：连接状态 / 举手提问 / 给老师发消息 / 交作业 / 查看老师下发的文件 / 关于本软件。
"""
import os
import subprocess
import sys
import time

import json

from PyQt5.QtCore import Qt, QEvent, QTimer, QRect
from PyQt5.QtGui import QCursor
from PyQt5.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout,
                             QInputDialog, QLabel, QListWidget, QListWidgetItem,
                             QMessageBox, QPushButton, QTextEdit, QVBoxLayout,
                             QWidget)

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.environ.get("LABPROTECT_CONF", "/etc/labprotect.conf")
TOKEN_FILE = os.environ.get("LABPROTECT_TOKEN_FILE", "/var/.labprotect/token")
SHARE_DIR = "/opt/labshare"
DEVELOPER_NAME = "吴丁丁"
DEVELOPER_PHONE = "13080232879"
DEVELOPER_EMAIL = "491261694@qq.com"
ABOUT_QSS = """
QDialog { background: #FFFFFF; }
#aboutName { font-size: 17px; font-weight: 600; color: #1D2129; }
#aboutSub { font-size: 12px; color: #86909C; }
#aboutInfo { font-size: 13px; color: #1D2129; background: #F7F8FA; border: 1px solid #E5E6EB; border-radius: 6px; padding: 12px; }
#aboutNote { font-size: 12px; color: #86909C; }
QPushButton#aboutBtn { background: #2E7CF6; color: #FFFFFF; border: none; border-radius: 6px; padding: 6px 14px; font-size: 13px; }
QPushButton#aboutBtn:hover { background: #2F80E8; }
QPushButton#aboutGhost { background: #FFFFFF; color: #1D2129; border: 1px solid #DCDFE6; border-radius: 6px; padding: 6px 14px; font-size: 13px; }
QPushButton#aboutGhost:hover { border-color: #2E7CF6; color: #2E7CF6; }
"""
BAR_QSS = """
#bar { background: rgba(29, 33, 41, 235); border-radius: 0 0 10px 10px; }
#barGrip { color: #C9CDD4; font-size: 11px; padding: 2px 6px 2px 8px; background: transparent; border-radius: 4px; }
#barGrip:hover { color: #FFFFFF; background: rgba(255, 255, 255, 30); }
#barDot { color: #00B42A; font-size: 13px; padding-left: 2px; }
#barDot[off="1"] { color: #F53F3F; }
#barName { color: #E5E6EB; font-size: 12px; padding-right: 6px; }
QPushButton#barBtn {
    background: transparent;
    color: #E5E6EB;
    border: none;
    border-radius: 6px;
    padding: 5px 12px;
    font-size: 12px;
}
QPushButton#barBtn:hover { background: rgba(46, 124, 246, 210); color: #FFFFFF; }
QPushButton#barBtn:pressed { background: rgba(21, 87, 192, 230); }
QPushButton#barBtn:disabled { color: #86909C; }
QPushButton#barFold {
    background: transparent;
    color: #86909C;
    border: none;
    font-size: 13px;
    padding: 0 10px;
}
QPushButton#barFold:hover { color: #FFFFFF; }
/* 与学生端 3.1.110 黑条一致：锁定 66x6、贴屏幕顶边、仅下方两角圆角；
   显式重置 min/max/四角圆角，避免被应用级全局 QPushButton 样式（min-height/radius）影响 */
QPushButton#barTab {
    background: rgba(29, 33, 41, 235);
    border: none;
    border-top-left-radius: 0px;
    border-top-right-radius: 0px;
    border-bottom-left-radius: 4px;
    border-bottom-right-radius: 4px;
    margin: 0px;
    padding: 0px;
    min-width: 66px;
    max-width: 66px;
    min-height: 6px;
    max-height: 6px;
}
QPushButton#barTab:hover {
    background: rgba(46, 124, 246, 245);
    border: none;
    border-top-left-radius: 0px;
    border-top-right-radius: 0px;
    border-bottom-left-radius: 4px;
    border-bottom-right-radius: 4px;
    padding: 0px;
}
"""


def _set_window_icon(w):
    """给窗口显式设置统一 labprotect 图标（避免弹窗显示 python 默认图标）。"""
    try:
        import fontsetup
        fontsetup.set_window_icon(w)
    except Exception:
        pass
    return w


def _load_conf():
    try:
        import json
        with open(CONF, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _token():
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def _teacher_file_entries():
    """老师下发的文件列表：优先读桌面接收清单，再兼容旧版 /opt/labshare。"""
    out, seen = [], set()

    def _add(path):
        try:
            if path and os.path.isfile(path) and path not in seen:
                seen.add(path)
                out.append(path)
        except Exception:
            pass

    mp = (os.environ.get("LABPROTECT_TEACHER_FILES_JSON")
          or "/var/.labprotect/teacher_files.json")
    try:
        with open(mp, encoding="utf-8") as f:
            items = json.load(f)
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict):
                    _add(str(it.get("path") or ""))
    except Exception:
        pass
    try:
        for n in sorted(os.listdir(SHARE_DIR)):
            _add(os.path.join(SHARE_DIR, n))
    except Exception:
        pass
    return out


class FilesDialog(QDialog):
    """老师下发的文件：列出已收到并保存到桌面的文件，双击打开。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        _set_window_icon(self)
        self.setWindowTitle("老师发送的文件")
        self.resize(560, 380)
        v = QVBoxLayout(self)
        tip = QLabel("这些文件是老师下发到本机的，已直接保存在桌面，双击可打开。")
        tip.setWordWrap(True)
        v.addWidget(tip)
        self.list = QListWidget()
        v.addWidget(self.list, 1)
        self.files = []
        try:
            for p in _teacher_file_entries():
                self.files.append(p)
                it = QListWidgetItem("%s    %.1f KB"
                                     % (os.path.basename(p),
                                        os.path.getsize(p) / 1024.0))
                it.setData(Qt.UserRole, p)
                it.setToolTip(p)
                self.list.addItem(it)
        except Exception:
            pass
        if not self.files:
            self.list.addItem("（还没有收到文件）")
        self.list.itemDoubleClicked.connect(self.open_item)
        row = QHBoxLayout()
        row.addStretch()
        b = QPushButton("关闭")
        b.clicked.connect(self.accept)
        row.addWidget(b)
        v.addLayout(row)

    def open_item(self, item):
        p = item.data(Qt.UserRole)
        if p:
            subprocess.Popen(["xdg-open", p], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)


MSG_PHRASES = [
    "老师，我这里有问题",
    "老师，请再说一遍",
    "我已完成",
    "我还没听清",
    "老师，我的电脑有问题",
    "我需要帮助",
]


class MsgDialog(QDialog):
    """给老师发消息：带常用短语快捷插入。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        _set_window_icon(self)
        self.setWindowTitle("给老师发消息")
        self.resize(440, 360)
        v = QVBoxLayout(self)
        v.addWidget(QLabel("常用短语（点一下插入到输入框）："))
        self.phr = QListWidget()
        self.phr.setMaximumHeight(110)
        for p in MSG_PHRASES:
            it = QListWidgetItem(p)
            self.phr.addItem(it)
        self.phr.itemClicked.connect(self._pick_phrase)
        v.addWidget(self.phr)
        v.addWidget(QLabel("消息内容："))
        self.edit = QTextEdit()
        self.edit.setPlaceholderText("输入要和老师说的话…")
        v.addWidget(self.edit, 1)
        row = QHBoxLayout()
        row.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(self.reject)
        row.addWidget(b_cancel)
        b_send = QPushButton("发送")
        b_send.clicked.connect(self._ok)
        row.addWidget(b_send)
        v.addLayout(row)

    def _pick_phrase(self, it):
        cur = self.edit.toPlainText().strip()
        txt = it.text()
        self.edit.setPlainText((cur + ("\n" if cur else "") + txt))

    def _ok(self):
        if not self.edit.toPlainText().strip():
            QMessageBox.information(self, "提示", "请先输入消息内容。")
            return
        self.accept()

    def text(self):
        return self.edit.toPlainText().strip()


def _app_version():
    """读取同目录 VERSION（构建时写入）。"""
    try:
        with open(os.path.join(HERE, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


class AboutDialog(QDialog):
    """关于本软件：显示版本、开发者吴丁丁及联系方式、开源许可。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        _set_window_icon(self)
        self.setWindowTitle("关于 机房还原管理系统（学生端）")
        self.setFixedSize(460, 380)
        self.setStyleSheet(ABOUT_QSS)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 14)
        v.setSpacing(10)

        title = QLabel("机房还原管理系统（LabProtect）")
        title.setObjectName("aboutName")
        v.addWidget(title)
        ver = _app_version()
        self.ver_lbl = QLabel("学生端" + (("    版本 v%s" % ver) if ver else ""))
        self.ver_lbl.setObjectName("aboutSub")
        v.addWidget(self.ver_lbl)

        self.info_lbl = QLabel(
            "开发者：%s\n电话 / 微信：%s（微信同号）\n电子邮箱：%s\n"
            "开源许可：GNU General Public License v3.0（GPL-3.0-only）\n"
            "版权声明：Copyright (C) 2026 %s"
            % (DEVELOPER_NAME, DEVELOPER_PHONE, DEVELOPER_EMAIL, DEVELOPER_NAME))
        self.info_lbl.setObjectName("aboutInfo")
        self.info_lbl.setWordWrap(True)
        self.info_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v.addWidget(self.info_lbl)

        note = QLabel(
            "本软件为开源软件，按 GPL-3.0 发布，可自由使用、修改和分发；对外分发时请附带 LICENSE "
            "与协议并提供完整对应源代码。第三方开源组件（Python 3.8、PyQt5 5.15.4 等）适用各自许可证，"
            "详见随包的 THIRD_PARTY_NOTICES.txt 与 licenses/ 目录。")
        note.setObjectName("aboutNote")
        note.setWordWrap(True)
        v.addWidget(note)
        v.addStretch()

        row = QHBoxLayout()
        row.setSpacing(8)
        self.copy_btn = QPushButton("复制联系方式")
        self.copy_btn.setObjectName("aboutGhost")
        self.copy_btn.setCursor(Qt.PointingHandCursor)

        def _restore():
            try:
                self.copy_btn.setText("复制联系方式")
            except Exception:
                pass

        def _copy():
            QApplication.clipboard().setText(
                "开发者：%s\n电话/微信：%s（微信同号）\n邮箱：%s"
                % (DEVELOPER_NAME, DEVELOPER_PHONE, DEVELOPER_EMAIL))
            self.copy_btn.setText("已复制")
            QTimer.singleShot(1500, _restore)

        self.copy_btn.clicked.connect(_copy)
        row.addWidget(self.copy_btn)
        row.addStretch()
        b = QPushButton("关闭")
        b.setObjectName("aboutBtn")
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(self.accept)
        row.addWidget(b)
        v.addLayout(row)


class StudentBar(QWidget):
    def __init__(self):
        super().__init__()
        conf = _load_conf()
        self.server = (conf.get("server") or "").rstrip("/")
        self.room = conf.get("room") or ""
        self.token = _token()
        self.folded = False          # 启动时先展开 2.5 秒，让学生看到入口在哪
        self._hand_ts = 0.0
        self._modal_seen = False       # 上一拍是否正弹着对话框
        self._modal_grace_until = 0.0  # 对话框刚关掉后的宽限截止时间（不马上收起）
        self._submit_proc = None       # “交作业”独立进程（存在时视为弹窗进行中）
        self._bar_dlg = None           # 悬浮栏菜单弹出的非模态小窗口（消息/老师文件）

        self.setWindowTitle("机房还原")
        _set_window_icon(self)
        # X11BypassWindowManagerHint：绕过窗口管理器，不出现在任务栏、
        # Alt+Tab 和窗口预览里（UKUI 下 Qt.Tool 仍会留一条任务栏项）；
        # WA_ShowWithoutActivating：展开时不抢当前窗口的焦点，做到“无感”。
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.Tool | Qt.X11BypassWindowManagerHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setStyleSheet(BAR_QSS)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.body = QWidget()
        self.body.setObjectName("bar")
        h = QHBoxLayout(self.body)
        h.setContentsMargins(2, 4, 4, 4)
        h.setSpacing(2)

        # 左右拖动把手：悬浮栏会盖住屏幕上方的工具栏/按钮，按住这里左右拖走即可。
        # 不用盲文字符 ⠿：部分麒麟机器默认字体里没有该字形，会显示成空白，老师看不到把手；
        # 直接用中文「↔ 拖动」保证任何字体都能显示。
        self.grip = QLabel("↔ 拖动")
        self.grip.setObjectName("barGrip")
        self.grip.setToolTip("按住左右拖动悬浮菜单（拖到哪就记住哪，避免挡住底下的按钮）")
        h.addWidget(self.grip)

        self.dot = QLabel("●")
        self.dot.setObjectName("barDot")
        self.dot.setToolTip("与管理端的连接状态")
        h.addWidget(self.dot)

        try:
            import socket
            name = socket.gethostname()
        except Exception:
            name = "本机"
        self.name = QLabel(name)
        self.name.setObjectName("barName")
        h.addWidget(self.name)

        self.b_hand = self._btn("举手", "向老师举手提问", self.on_handup)
        self.b_msg = self._btn("消息", "给老师发一条消息", self.on_message)
        self.b_sub = self._btn("交作业", "选择文件提交给老师", self.on_submit)
        self.b_files = self._btn("老师文件", "查看老师下发的文件", self.on_files)
        self.b_about = self._btn("关于", "关于本软件与开发者信息", self.on_about)
        for b in (self.b_hand, self.b_msg, self.b_sub, self.b_files, self.b_about):
            h.addWidget(b)

        self.fold = QPushButton("⌃")
        self.fold.setObjectName("barFold")
        self.fold.setToolTip("收起工具栏（鼠标移开后也会自动收起）")
        self.fold.clicked.connect(self.collapse)
        h.addWidget(self.fold)

        outer.addWidget(self.body, 0, Qt.AlignHCenter)

        # 收起后贴在屏幕顶部正中的细黑条：不占桌面、不挡内容；
        # 鼠标移上去（或点一下）就向下展开整条课堂工具栏。
        self.tab = QPushButton("")
        self.tab.setObjectName("barTab")
        self.tab.setFixedSize(66, 6)
        self.tab.setCursor(Qt.PointingHandCursor)
        self.tab.setToolTip("鼠标移到黑条上即可展开课堂工具栏；按住左右拖动可移动位置")
        self.tab.clicked.connect(self.expand)
        outer.addWidget(self.tab, 0, Qt.AlignHCenter)

        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.timeout.connect(self._auto_fold)
        # 收起状态下的悬停展开计时器：鼠标停在小柄/顶部热区一小会儿才展开，
        # 留出时间让学生按住小柄左右拖动（一悬停就展开的话小柄瞬间变成整条工具栏，
        # 根本抓不住，现场反馈“这个小柄左右拖不动”就是这个原因）。
        self._expand_timer = QTimer(self)
        self._expand_timer.setSingleShot(True)
        self._expand_timer.timeout.connect(self._hover_expand)

        # 左右可拖动：默认居中，拖到哪就记住哪（下次启动仍在那儿）
        self._center_x = self._load_center_x()
        self._dragging = False
        self._drag_pressed = False
        self._cursor_changed = False
        self._drag_start_x = 0
        self._drag_center0 = 0.0
        self._hover_inside = False
        self._hover_quiet_until = 0.0
        # 功能按钮也装过滤器：按住按钮拖动超过 6px 也变成“拖走悬浮栏”，
        # 不拖动仍是正常点击（拖动后松手不触发按钮点击）。
        self._drag_buttons = (self.b_hand, self.b_msg, self.b_sub,
                              self.b_files, self.b_about, self.fold)
        for w in ((self, self.body, self.grip, self.dot, self.name, self.tab)
                  + self._drag_buttons):
            try:
                w.installEventFilter(self)
            except Exception:
                pass
        try:
            self.setMouseTracking(True)
        except Exception:
            pass
        for w in (self.grip, self.dot, self.name, self.tab):
            try:
                w.setCursor(Qt.OpenHandCursor)
            except Exception:
                pass

        self._apply_fold()
        QTimer.singleShot(5000, self._auto_fold)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(2000)
        # 全局鼠标位置轮询：移到大屏顶部中间即呼出，离开工具栏即收起
        self._cursor_timer = QTimer(self)
        self._cursor_timer.timeout.connect(self._poll_cursor)
        self._cursor_timer.start(180)
        QTimer.singleShot(300, self.tick)

    def _btn(self, text, tip, cb):
        b = QPushButton(text)
        b.setObjectName("barBtn")
        b.setToolTip(tip)
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(cb)
        return b

    # ---- 顶部放置（默认居中，可左右拖动后记住位置） ----
    @staticmethod
    def _pos_file():
        if os.environ.get("LABPROTECT_BAR_POS"):
            return os.environ["LABPROTECT_BAR_POS"]
        tdir = os.path.dirname(TOKEN_FILE)
        if tdir and os.path.isdir(tdir) and os.access(tdir, os.W_OK):
            return os.path.join(tdir, "studentbar_pos.json")
        return os.path.join(os.path.expanduser("~"), ".config",
                            "labprotect", "studentbar_pos.json")

    def _load_center_x(self):
        try:
            with open(self._pos_file(), encoding="utf-8") as f:
                v = json.load(f).get("center_x")
                return float(v) if v is not None else None
        except Exception:
            return None

    def _save_center_x(self):
        try:
            p = self._pos_file()
            d = os.path.dirname(p)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"center_x": self._center_x}, f)
        except Exception:
            pass

    def _clamp_center(self, c):
        # 用整屏尺寸（不用 availableGeometry）：UKUI 顶部面板占的高度会让
        # availableGeometry().top() 变成 30~48px，细黑条就被顶下去、不贴屏幕边。
        scr = QApplication.primaryScreen().geometry()
        w = max(1, self.width())
        min_c = scr.left() + w / 2.0
        max_c = scr.right() + 1 - w / 2.0
        if min_c > max_c:
            return scr.left() + scr.width() / 2.0
        return max(min_c, min(float(c), max_c))

    def _drag_to(self, center):
        try:
            scr = QApplication.primaryScreen().geometry()
            self._center_x = self._clamp_center(center)
            self.move(int(round(self._center_x - self.width() / 2.0)), scr.top())
        except Exception:
            pass

    def _place(self):
        try:
            # 整屏 geometry：scr.top() 就是屏幕顶边 0，收起黑条/展开工具栏都紧贴屏幕上沿
            scr = QApplication.primaryScreen().geometry()
            self.adjustSize()
            c = self._center_x
            if c is None:
                c = scr.left() + scr.width() / 2.0
            if self.folded:
                # 收起状态：按小柄宽度夹取并记住（下次启动恢复的也是这个中心）
                self._center_x = self._clamp_center(c)
                shown = self._center_x
            else:
                # 展开状态宽度大得多：只把“显示位置”夹进屏幕，不要覆盖记住的中心，
                # 否则小柄拖到屏幕右/左边后重启，一展开就把记住的位置改小了，
                # 收起时小柄又跳回里面 —— 现场会以为“拖了没记住”。
                shown = self._clamp_center(c)
            self.move(int(round(shown - self.width() / 2.0)), scr.top())
        except Exception:
            self.move(200, 0)

    def eventFilter(self, obj, ev):
        """按住把手/本机名/空白处/任意按钮/小柄左右拖动悬浮栏。

        - 按钮：按下时先让按钮正常响应（不拦截按下），移动超过 6px 才转为拖动，
          松手时吞掉 release 并把按钮复位，避免“拖一下误触举手/交作业”；
        - 未移动的普通点击完全照旧；
        - 小柄（收起状态）也能拖，拖动后不误触发展开。
        """
        btns = getattr(self, "_drag_buttons", ())
        if obj in (self, self.body, getattr(self, "grip", None), self.dot,
                   self.name, self.tab) + tuple(btns):
            try:
                t = ev.type()
                is_btn = obj in btns
                if t == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
                    self._drag_pressed = True
                    self._dragging = False
                    self._drag_start_x = int(ev.globalPos().x())
                    self._drag_center0 = self.x() + self.width() / 2.0
                    self._hover_inside = True      # 按住后不要再自动展开
                    try:
                        self._leave_timer.stop()
                        self._expand_timer.stop()
                    except Exception:
                        pass
                    # 按钮/小柄保留正常按下，其余区域直接吃掉避免选中文本
                    return not (is_btn or obj is self.tab)
                if t == QEvent.MouseMove and getattr(self, "_drag_pressed", False):
                    if not (ev.buttons() & Qt.LeftButton):
                        self._drag_pressed = False
                        return False
                    dx = int(ev.globalPos().x()) - self._drag_start_x
                    if not self._dragging:
                        if abs(dx) < 6:
                            return not (is_btn or obj is self.tab)
                        self._dragging = True
                        try:
                            if is_btn:
                                obj.setDown(False)
                            self.tab.setDown(False)
                        except Exception:
                            pass
                        try:
                            if not getattr(self, "_cursor_changed", False):
                                self._cursor_changed = True
                                QApplication.setOverrideCursor(Qt.ClosedHandCursor)
                        except Exception:
                            pass
                    self._drag_to(self._drag_center0 + dx)
                    return True
                if t == QEvent.MouseButtonRelease and getattr(self, "_drag_pressed", False):
                    self._drag_pressed = False
                    was = self._dragging
                    self._dragging = False
                    if was:
                        try:
                            self._save_center_x()
                        except Exception:
                            pass
                        # 拖完松手时鼠标仍停在小柄上：锁住悬停展开，避免刚拖好
                        # 就被“悬停呼出”弹开；等鼠标离开再回到小柄/顶部才再展开。
                        self._hover_inside = True
                        self._hover_quiet_until = time.time() + 0.8
                        try:
                            self._expand_timer.stop()
                        except Exception:
                            pass
                        try:
                            self.tab.setDown(False)
                            if is_btn:
                                obj.setDown(False)
                        except Exception:
                            pass
                        if getattr(self, "_cursor_changed", False):
                            self._cursor_changed = False
                            try:
                                QApplication.restoreOverrideCursor()
                            except Exception:
                                pass
                        return True
                    return False
            except Exception:
                pass
        return super().eventFilter(obj, ev)

    def _apply_fold(self):
        self.body.setVisible(not self.folded)
        self.tab.setVisible(self.folded)
        self._place()

    def expand(self):
        if not self.folded:
            return
        try:
            self._expand_timer.stop()
        except Exception:
            pass
        self._hover_inside = False
        self.folded = False
        self._apply_fold()
        self.raise_()

    def collapse(self):
        if self.folded:
            return
        try:
            self._expand_timer.stop()
        except Exception:
            pass
        self._hover_inside = False
        self.folded = True
        self._apply_fold()

    def _dialog_closed_grace(self, sec=4.0):
        """对话框/提示框刚关掉：立刻给一个宽限期，避免悬浮栏马上收起让按钮点不到。"""
        self._modal_seen = False
        try:
            self._leave_timer.stop()
        except Exception:
            pass
        self._modal_grace_until = time.time() + sec

    def _close_bar_dlg(self):
        """关掉上一个由悬浮栏菜单弹出的非模态窗口（误击“消息”后改点别的菜单时用）。"""
        d = getattr(self, "_bar_dlg", None)
        self._bar_dlg = None
        if d is None:
            return
        try:
            if d.isVisible():
                d.reject()
        except Exception:
            pass
        try:
            d.deleteLater()
        except Exception:
            pass

    def _open_bar_dlg(self, dlg, on_accept=None):
        """非模态打开悬浮栏菜单小窗口：不阻塞悬浮栏，误击后能立刻改点其它菜单。"""
        self._close_bar_dlg()
        try:
            dlg.setModal(False)
            dlg.setWindowModality(Qt.NonModal)
        except Exception:
            pass
        self._bar_dlg = dlg

        def _finished(*_a):
            if getattr(self, "_bar_dlg", None) is dlg:
                self._bar_dlg = None
            self._dialog_closed_grace()
            try:
                dlg.deleteLater()
            except Exception:
                pass

        try:
            dlg.finished.connect(_finished)
        except Exception:
            pass
        if on_accept is not None:
            try:
                dlg.accepted.connect(lambda: on_accept(dlg))
            except Exception:
                pass
        dlg.show()
        dlg.raise_()
        try:
            dlg.activateWindow()
        except Exception:
            pass
        return dlg

    def _auto_fold(self):
        """鼠标离开后收起；弹着对话框时不收，避免把操作入口藏掉。"""
        if (self.folded or getattr(self, "_dragging", False)
                or getattr(self, "_drag_pressed", False)):
            return
        if time.time() < getattr(self, "_modal_grace_until", 0.0):
            return
        if QApplication.activeModalWidget() is not None or self._ext_busy():
            return
        try:
            if self.frameGeometry().adjusted(-16, -10, 16, 18).contains(QCursor.pos()):
                return
        except Exception:
            pass
        self.collapse()

    def _ext_busy(self):
        """“交作业”独立进程 / 悬浮栏弹出的非模态小窗口还开着时，悬浮栏保持展开。"""
        d = getattr(self, "_bar_dlg", None)
        try:
            if d is not None and d.isVisible():
                return True
        except Exception:
            pass
        p = getattr(self, "_submit_proc", None)
        if p is None:
            return False
        try:
            if p.poll() is None:
                return True
        except Exception:
            pass
        self._submit_proc = None
        return False

    def _hover_kind(self, pos):
        """收起状态下鼠标所在的热区：'tab'=压在小黑条上，'top'=顶部热区，''=不在。"""
        try:
            if self.tab.isVisible():
                # 用 self.x()/y() + 子控件 geometry 计算，不依赖 mapToGlobal：
                # 隐藏/最小化或 X11 窗口管理器未同步位置时 mapToGlobal 可能滞后。
                # 小黑条本体只有 6px 高，命中区往下放宽 12px、左右各放宽 12px，
                # 鼠标稍微靠近一点就能呼出菜单。
                g = self.tab.geometry()
                tr = QRect(self.x() + g.x(), self.y() + g.y(),
                           g.width(), g.height()).adjusted(-12, 0, 12, 12)
                if tr.contains(pos):
                    return "tab"
        except Exception:
            pass
        try:
            cx = self.x() + self.width() // 2
            half = max(140, self.width() // 2 + 60)
            if pos.y() <= 8 and abs(pos.x() - cx) <= half:
                return "top"
        except Exception:
            pass
        return ""

    def _hover_expand(self):
        """悬停计时到：鼠标仍在小柄/顶部热区才展开（拖动中绝不展开）。"""
        if (not self.folded) or getattr(self, "_dragging", False) \
                or getattr(self, "_drag_pressed", False):
            return
        try:
            if self._hover_kind(QCursor.pos()):
                self.expand()
        except Exception:
            pass

    def _poll_cursor(self):
        try:
            # 按住悬浮栏准备拖动时（尚未移动超过 6px 阈值）同样暂停自动展开/收起：
            # 否则按住小柄/按钮的瞬间会被轮询定时器展开，拖动状态被打断。
            if getattr(self, "_dragging", False) or getattr(self, "_drag_pressed", False):
                return
            try:
                if QApplication.mouseButtons() & Qt.LeftButton:
                    return
            except Exception:
                pass
            scr = QApplication.primaryScreen().geometry()
            pos = QCursor.pos()
            modal = (QApplication.activeModalWidget() is not None
                     or self._ext_busy())
            if modal:
                # 弹着对话框：保持展开，并且记住“刚弹过对话框”
                self._modal_seen = True
                self._leave_timer.stop()
                self._expand_timer.stop()
                return
            if getattr(self, "_modal_seen", False):
                # 对话框刚关掉：给 4 秒宽限，别马上收起——
                # 现场反馈“点错了消息，取消后想改点交作业/老师文件却点不到”，
                # 根因就是取消后鼠标在对话框位置、悬浮栏 0.45 秒就缩成细条，
                # 原来按钮的位置已经没有按钮了。
                self._modal_seen = False
                self._leave_timer.stop()
                self._modal_grace_until = time.time() + 4.0
            if self.folded:
                # 鼠标移到屏幕最上沿热区或细黑条上 → 延迟一小会儿再向下呼出；
                # 按住黑条时 _drag_pressed 已为 True（本函数开头已 return），
                # 不影响按住拖动。
                kind = self._hover_kind(pos)
                if kind:
                    if not getattr(self, "_hover_inside", False):
                        self._hover_inside = True
                        if time.time() >= getattr(self, "_hover_quiet_until", 0.0):
                            self._expand_timer.start(180)
                else:
                    self._hover_inside = False
                    self._expand_timer.stop()
                return
            if time.time() < getattr(self, "_modal_grace_until", 0.0):
                self._leave_timer.stop()
                return
            if self.frameGeometry().adjusted(-16, -10, 16, 18).contains(pos):
                self._leave_timer.stop()
            elif not self._leave_timer.isActive():
                self._leave_timer.start(450)
        except Exception:
            pass

    def enterEvent(self, e):
        # 收起状态鼠标从小柄上经过/按住拖动时，不要立刻展开：
        # 之前这里无条件 expand()，一碰小柄就弹成整条工具栏（或被窗口移动触发的
        # Enter 事件打断拖动），小柄就没法按住左右拖。收起状态改由 _poll_cursor
        # 的悬停计时器延迟展开，点击小柄仍立即展开。
        if (not self.folded) and not getattr(self, "_dragging", False) \
                and not getattr(self, "_drag_pressed", False):
            self.expand()
        super().enterEvent(e)

    def leaveEvent(self, e):
        if QApplication.activeModalWidget() is None:
            self._leave_timer.start(450)
        super().leaveEvent(e)

    # ---- 状态 ----
    def tick(self):
        ok = False
        msg_enabled = True
        try:
            import requests
            r = requests.get(self.server + "/api/health", timeout=3)
            ok = r.status_code == 200
            if ok:
                try:
                    msg_enabled = bool((r.json() or {}).get("msg_enabled", True))
                except Exception:
                    msg_enabled = True
        except Exception:
            ok = False
        self._msg_enabled = msg_enabled
        self.dot.setProperty("off", "0" if ok else "1")
        self.dot.style().unpolish(self.dot)
        self.dot.style().polish(self.dot)
        self.b_hand.setEnabled(ok)
        self.b_msg.setEnabled(ok and msg_enabled)
        self.b_msg.setToolTip("给老师发一条消息" if msg_enabled else "老师已禁止发送消息")
        self.b_sub.setEnabled(bool(self.token))
        if self._hand_ts and time.time() - self._hand_ts > 60:
            self._hand_ts = 0
            self.b_hand.setText("举手")
            self.b_hand.setEnabled(ok)

    # ---- 举手 ----
    def on_handup(self):
        self._close_bar_dlg()
        try:
            if not self.token:
                QMessageBox.information(self, "还没连上老师",
                                        "本机还没有完成配置，请联系老师处理。")
                return
            try:
                import requests
                r = requests.post(self.server + "/api/handup",
                                  json={"token": self.token}, timeout=6)
                if r.status_code == 200:
                    self._hand_ts = time.time()
                    self.b_hand.setText("已举手")
                    self.b_hand.setEnabled(False)
                else:
                    QMessageBox.warning(self, "举手失败", r.text[:120])
            except Exception as e:
                QMessageBox.warning(self, "举手失败", str(e))
        finally:
            self._dialog_closed_grace()

    # ---- 消息 ----
    def on_message(self):
        if not self.token:
            return
        if not getattr(self, "_msg_enabled", True):
            QMessageBox.information(self, "不能发送", "老师已禁止学生发送消息。")
            return
        # 非模态：误击“消息”弹出窗口后，悬浮栏仍可点，直接改点“交作业/老师文件”即可
        # （旧版用 dlg.exec_() 应用级模态把整个悬浮栏锁住，只能先取消再重新呼出）。
        self._close_bar_dlg()
        dlg = MsgDialog(self)

        def _send(d):
            text = d.text()
            if not text:
                return
            try:
                import requests
                r = requests.post(self.server + "/api/student_msg",
                                  json={"token": self.token, "text": text},
                                  timeout=6)
                if r.status_code == 200:
                    QMessageBox.information(self, "已发送", "消息已发给老师。")
                else:
                    QMessageBox.warning(self, "发送失败", r.text[:120])
            except Exception as e:
                QMessageBox.warning(self, "发送失败", str(e))

        self._open_bar_dlg(dlg, _send)

    # ---- 交作业（复用 collect_dialog.py：支持添加文件/文件夹/停止/进度） ----
    def _submit_running(self):
        """本栏拉起的「交作业」窗口进程是否还在运行。"""
        p = getattr(self, "_submit_proc", None)
        if p is None:
            return False
        try:
            if p.poll() is None:
                return True
        except Exception:
            pass
        self._submit_proc = None
        return False

    @staticmethod
    def _collect_window_open():
        """桌面上是否已有「文件提交」窗口（可能是 agent 被老师发起收集时拉起的）。"""
        try:
            import fcntl
            d = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
            path = os.path.join(d, "labprotect-collect-%d.lock" % os.getuid())
            if not os.path.exists(path):
                return False
            fd = os.open(path, os.O_RDWR)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except Exception:
                    return True
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except Exception:
                    pass
                return False
            finally:
                try:
                    os.close(fd)
                except Exception:
                    pass
        except Exception:
            return False

    def _raise_collect_window(self):
        try:
            import shutil
            import subprocess
            if shutil.which("wmctrl"):
                subprocess.Popen(["wmctrl", "-a", "文件提交"],
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        except Exception:
            pass

    def on_submit(self):
        self._close_bar_dlg()
        if not self.token:
            return
        # 已经开着「文件提交」窗口就不再重复拉起（旧版连点几次「交作业」会开好几个窗口）
        if self._submit_running() or self._collect_window_open():
            self._raise_collect_window()
            self._dialog_closed_grace()
            return
        script = os.path.join(HERE, "collect_dialog.py")
        if os.path.isfile(script):
            try:
                import subprocess
                env = dict(os.environ)
                env.setdefault("DISPLAY", ":0")
                self._submit_proc = subprocess.Popen(
                    [sys.executable, script,
                     "--server", self.server, "--token", self.token],
                    env=env, start_new_session=True)
                self._dialog_closed_grace()
                return
            except Exception:
                pass
        # 兜底：极简安装缺少 collect_dialog.py 时仍能多选提交
        paths, _ = QFileDialog.getOpenFileNames(self, "选择要提交的文件", "/home")
        if not paths:
            return
        try:
            sys.path.insert(0, HERE)
            import agent as ag
            import requests
            import urllib.parse
            ok_n = 0
            failed = []
            for path in paths:
                try:
                    with open(path, "rb") as f:
                        data = f.read()
                    qs = urllib.parse.quote(os.path.basename(path))
                    url = "%s/api/submit_upload?token=%s&name=%s" % (
                        self.server, urllib.parse.quote(self.token), qs)
                    r = requests.post(url, data=data,
                                      headers={"Content-Type": "application/octet-stream",
                                               **ag.sig_headers(self.token, data)},
                                      timeout=300)
                    if r.status_code == 200 and r.json().get("ok"):
                        ok_n += 1
                    else:
                        failed.append("%s: %s" % (os.path.basename(path), r.text[:80]))
                except Exception as e:
                    failed.append("%s: %s" % (os.path.basename(path), e))
            if failed:
                QMessageBox.warning(self, "部分提交失败",
                                    "成功 %d 份，失败 %d 份：\n%s"
                                    % (ok_n, len(failed), "\n".join(failed[:5])))
            else:
                QMessageBox.information(self, "已提交",
                                        "已提交 %d 份文件给老师。" % ok_n)
        except Exception as e:
            QMessageBox.warning(self, "提交失败", "%s: %s" % (e.__class__.__name__, e))

    # ---- 老师文件 ----
    def on_about(self):
        """关于本软件：显示版本与开发者联系方式（非模态，不阻塞悬浮栏）。"""
        try:
            self._open_bar_dlg(AboutDialog(self))
        except Exception:
            pass

    def on_files(self):
        self._close_bar_dlg()
        self._open_bar_dlg(FilesDialog(self))

    # ---- 防止退出 ----
    def closeEvent(self, e):
        e.ignore()


def write_pid_file():
    """记录当前悬浮栏进程 pid 与版本，供 agent 在升级后识别旧版进程并替换。

    原子写入（临时文件 + fsync + os.replace）：agent 可能在任意时刻读取该文件，
    避免读到半截 JSON 误判成“没有版本记录”而把正在启动的新悬浮栏杀掉。
    """
    try:
        ver = ""
        vf = os.path.join(HERE, "VERSION")
        if os.path.isfile(vf):
            with open(vf, encoding="utf-8") as f:
                ver = f.read().strip()
        d = os.path.dirname(TOKEN_FILE)
        p = os.path.join(d, "studentbar.pid")
        if d:
            os.makedirs(d, exist_ok=True)
        tmp = p + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "version": ver, "ts": time.time()}, f)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        os.replace(tmp, p)
    except Exception:
        pass


def _force_xcb_platform():
    """悬浮栏要能左右拖动，必须走 X11/XWayland（xcb）。

    Wayland 原生协议不允许客户端自己给顶层窗口定位（move() 会被合成器忽略），
    在银河麒麟默认的 UKUI Wayland 会话里就会表现为「悬浮栏怎么拖都不动」。
    Qt 的 xcb 后端跑在 XWayland 上，窗口位置可以由客户端自由设置；只要系统
    有 X socket（DISPLAY 可用）就强制 xcb，没有 X 时才退回默认。
    注意：不能用 setdefault——如果进程继承了 QT_QPA_PLATFORM=wayland 会被保留。
    """
    disp = os.environ.get("DISPLAY", "")
    num = disp.lstrip(":").split(".")[0] if disp.startswith(":") else ""
    has_x = bool(num) and os.path.exists("/tmp/.X11-unix/X%s" % num)
    if has_x:
        os.environ["QT_QPA_PLATFORM"] = "xcb"
    else:
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")


def main():
    _force_xcb_platform()
    # 尽早写 pid + 版本（QApplication/字体初始化前）：agent 据此识别“当前版本正在跑”，
    # 缩小升级/重启后新悬浮栏被误判为旧版的时间窗口。
    write_pid_file()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("labprotect-studentbar")
    try:
        import fontsetup
        fontsetup.apply(app)
    except Exception:
        pass
    bar = StudentBar()
    bar.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
