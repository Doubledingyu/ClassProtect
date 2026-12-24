#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""答题卡（学生端作答窗口）。

由 agent 收到 exam_paper 命令后拉起：先向管理端取试卷，学生逐题作答，交卷后回传。
题型：
  · choice 单选（点选项选中，再点一次取消）
  · multi  多选（可勾选多个，答案形如 AB）
  · judge  判断（对/错，可取消）
  · text   填空 / 论述
  · hand   手写（小画板，提交 PNG 图片）
客观题（choice/multi/judge）由管理端自动判分；text/hand 留给老师人工看。

用法：python3 exam.py <paper_id> <server> <token> [seconds]
"""
import base64
import json
import os
import sys
import time
import urllib.request

from PyQt5.QtCore import QBuffer, QByteArray, QPoint, Qt, QTimer
from PyQt5.QtGui import QColor, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (QApplication, QCheckBox, QHBoxLayout, QLabel,
                             QLineEdit, QMessageBox, QPushButton, QScrollArea,
                             QVBoxLayout, QWidget)


def http_json(url, data=None, timeout=8):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"},
                                 method="POST" if body else "GET")
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


class HandPad(QWidget):
    """手写题小画板：鼠标写画，提交时导出 PNG data URL。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(150)
        self.setStyleSheet("background:#FFFFFF;border:1px solid #DCDFE6;border-radius:6px;")
        self.strokes = []
        self._cur = None
        self.setCursor(Qt.CrossCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._cur = [[e.x(), e.y()]]
            self.strokes.append(self._cur)
            self.update()

    def mouseMoveEvent(self, e):
        if self._cur is not None and (e.buttons() & Qt.LeftButton):
            self._cur.append([e.x(), e.y()])
            self.update()

    def mouseReleaseEvent(self, e):
        self._cur = None

    def clear(self):
        self.strokes = []
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#FFFFFF"))
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor("#1D2129"))
        pen.setWidth(3)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        for st in self.strokes:
            if not st:
                continue
            if len(st) == 1:
                p.drawPoint(QPoint(int(st[0][0]), int(st[0][1])))
            for i in range(len(st) - 1):
                p.drawLine(QPoint(int(st[i][0]), int(st[i][1])),
                           QPoint(int(st[i + 1][0]), int(st[i + 1][1])))
        p.setPen(QPen(QColor("#E5E6EB")))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))

    def to_data_url(self):
        if not self.strokes:
            return ""
        pm = QPixmap(max(1, self.width()), max(1, self.height()))
        pm.fill(QColor("#FFFFFF"))
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor("#1D2129"))
        pen.setWidth(3)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        for st in self.strokes:
            for i in range(len(st) - 1):
                p.drawLine(QPoint(int(st[i][0]), int(st[i][1])),
                           QPoint(int(st[i + 1][0]), int(st[i + 1][1])))
        p.end()
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QBuffer.WriteOnly)
        pm.save(buf, "PNG")
        buf.close()
        return "data:image/png;base64," + base64.b64encode(bytes(ba)).decode("ascii")


class ExamWindow(QWidget):
    def __init__(self, paper, server, token, seconds=600):
        super().__init__()
        self.paper = paper
        self.server = server.rstrip("/")
        self.token = token
        self.inputs = []
        self.left = max(10, int(seconds or 600))
        self.done = False

        self.setWindowTitle("课堂管理系统 - 答题卡：%s" % paper.get("title", "考试"))
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint)
        self.setStyleSheet("""
            QWidget { background:#FFFFFF; font-family:"Noto Sans CJK SC",sans-serif; }
            #h { font-size:17px; font-weight:600; color:#1F2329; }
            #q { font-size:14px; color:#1F2329; }
            #n { font-size:12px; color:#8F959E; }
            QPushButton#sub { background:#3D8FF5; color:#fff; border:none;
                              border-radius:6px; font-size:15px; font-weight:600; }
            QPushButton#sub:hover { background:#2F80E8; }
            QLineEdit { border:1px solid #DCDFE6; border-radius:6px; padding:7px 10px; font-size:14px; }
            QRadioButton, QCheckBox { font-size:14px; color:#1F2329; padding:3px; }
        """)

        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(8)

        h = QLabel(paper.get("title", "考试"))
        h.setObjectName("h")
        v.addWidget(h)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        body = QWidget()
        bv = QVBoxLayout(body)
        bv.setContentsMargins(0, 0, 6, 0)
        bv.setSpacing(12)

        for q in paper.get("questions") or []:
            t = q.get("type", "choice")
            lab = QLabel("%d. %s%s" % (q.get("no", 0), q.get("title", ""),
                                       "（多选）" if t == "multi" else ""))
            lab.setObjectName("q")
            lab.setWordWrap(True)
            bv.addWidget(lab)
            item = {"no": q.get("no", 0), "type": t, "widget": None,
                    "group": None, "checks": [], "hand": None}
            if t in ("choice", "multi"):
                checks = []
                for i, opt in enumerate(q.get("options") or []):
                    cb = QCheckBox("%s. %s" % (chr(65 + i), opt))
                    cb._letter = chr(65 + i)
                    bv.addWidget(cb)
                    checks.append(cb)
                if t == "choice":
                    # 单选：选中一个自动取消其他；再点已选中的可取消
                    for cb in checks:
                        cb.toggled.connect(
                            lambda on, me=cb, arr=checks: self._single_toggle(on, me, arr))
                item["checks"] = checks
            elif t == "judge":
                checks = []
                for txt in ("对", "错"):
                    cb = QCheckBox(txt)
                    cb._letter = txt
                    bv.addWidget(cb)
                    checks.append(cb)
                    cb.toggled.connect(
                        lambda on, me=cb, arr=checks: self._single_toggle(on, me, arr))
                item["checks"] = checks
            elif t == "hand":
                pad = HandPad()
                bv.addWidget(pad)
                row = QHBoxLayout()
                clr = QPushButton("重写")
                clr.setMaximumWidth(80)
                clr.clicked.connect(pad.clear)
                row.addWidget(clr)
                row.addStretch()
                bv.addLayout(row)
                item["hand"] = pad
            else:
                le = QLineEdit()
                le.setPlaceholderText("请作答（填空 / 论述）")
                bv.addWidget(le)
                item["widget"] = le
            self.inputs.append(item)
            note = QLabel("%d 分" % q.get("score", 5))
            note.setObjectName("n")
            bv.addWidget(note)

        bv.addStretch()
        scroll.setWidget(body)
        v.addWidget(scroll, 1)

        self.tip = QLabel("剩余 %d 秒" % self.left)
        self.tip.setObjectName("n")
        self.tip.setAlignment(Qt.AlignCenter)
        v.addWidget(self.tip)

        sub = QPushButton("交 卷")
        sub.setObjectName("sub")
        sub.setMinimumHeight(42)
        sub.clicked.connect(self.submit)
        v.addWidget(sub)

        self.resize(680, 640)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)

    @staticmethod
    def _single_toggle(on, me, arr):
        if on:
            for other in arr:
                if other is not me and other.isChecked():
                    other.blockSignals(True)
                    other.setChecked(False)
                    other.blockSignals(False)

    def tick(self):
        self.left -= 1
        if self.left <= 0:
            self.timer.stop()
            if not self.done:
                self.submit()
            return
        self.tip.setText("剩余 %d 秒" % self.left)

    def collect(self):
        out = []
        for it in self.inputs:
            t = it["type"]
            ans = ""
            if t in ("choice", "multi"):
                picked = [cb._letter for cb in it["checks"] if cb.isChecked()]
                ans = "".join(sorted(picked))
            elif t == "judge":
                picked = [cb._letter for cb in it["checks"] if cb.isChecked()]
                ans = picked[0] if picked else ""
            elif t == "hand":
                ans = it["hand"].to_data_url() if it["hand"] is not None else ""
            else:
                w = it["widget"]
                ans = w.text().strip() if w is not None else ""
            out.append({"no": it["no"], "answer": ans})
        return out

    def submit(self):
        if self.done:
            return
        self.done = True
        self.timer.stop()
        try:
            http_json(self.server + "/api/exam_submit",
                      {"token": self.token, "answers": self.collect()})
        except Exception as e:
            self.tip.setText("交卷失败：%s" % e)
            self.done = False
            self.timer.start(1000)
            return
        self.tip.setText("已交卷，感谢作答")
        QTimer.singleShot(1500, self.close)


def main():
    if len(sys.argv) < 4:
        return 2
    pid, server, token = sys.argv[1:4]
    seconds = int(sys.argv[4]) if len(sys.argv) > 4 else 600
    try:
        d = http_json("%s/api/paper_get?id=%s" % (server.rstrip("/"), pid))
        paper = d.get("paper") or {}
    except Exception as e:
        sys.stderr.write("取试卷失败：%s\n" % e)
        return 3
    if not paper.get("questions"):
        sys.stderr.write("试卷没有题目\n")
        return 4
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
    app = QApplication(sys.argv[:1])
    try:
        import fontsetup
        fontsetup.apply(app)
    except Exception:
        pass
    w = ExamWindow(paper, server, token, seconds)
    w.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
