#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""课堂互动窗口（签到 / 调查 / 抢答）。

由客户端 agent 收到管理端命令后拉起，独立进程运行，不阻塞采集与心跳。
交互约定：
  · 签到：一键签到；
  · 调查：单选 / 多选 / 判断，倒计时到点自动提交已选答案；
  · 抢答：口头抢答 / 输入答案 / 演示题（抢答按钮相同，教师端按题型处理）。

用法（agent 内部调用）：
  python3 interact.py signin "签到"             '[]'              60 server token [mode] [answer]
  python3 interact.py survey "题目"             '["A","B","C"]'   90 server token [single|multi|judge]
  python3 interact.py quiz   "题目"             '[]'              30 server token [oral|input|demo] [answer]
"""
import json
import sys
import time
import urllib.request

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (QApplication, QCheckBox, QHBoxLayout, QLabel,
                             QLineEdit, QPushButton, QVBoxLayout, QWidget)

KIND_TITLE = {"signin": "签到", "survey": "课堂调查", "quiz": "抢答竞赛"}


class InteractWindow(QWidget):
    def __init__(self, kind, title, options, seconds, server, token,
                 mode="", correct=""):
        super().__init__()
        self.kind = kind
        self.mode = mode or ""
        self.correct = correct or ""
        self.server = server.rstrip("/")
        self.token = token
        self.done = False
        self.left = max(5, int(seconds or 60))
        self._checks = []
        self._edit = None

        name = KIND_TITLE.get(kind, "课堂互动")
        if kind == "survey" and self.mode == "multi":
            name += "（多选）"
        elif kind == "survey" and self.mode == "judge":
            name += "（判断）"
        elif kind == "quiz" and self.mode == "input":
            name += "（输入答案）"
        elif kind == "quiz" and self.mode == "demo":
            name += "（演示题）"
        self.setWindowTitle("课堂管理系统 - %s" % name)
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint | Qt.CustomizeWindowHint
                            | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("""
            QWidget { background: #FFFFFF; font-family: "Noto Sans CJK SC", sans-serif; }
            #ttl { font-size: 18px; font-weight: 600; color: #1F2329; }
            #q   { font-size: 14px; color: #4E5969; }
            #tip { font-size: 12px; color: #8F959E; }
            QPushButton {
                background: #F7F8FA; border: 1px solid #DCDFE6; border-radius: 6px;
                font-size: 14px; color: #1F2329; padding: 10px 14px; text-align: left;
            }
            QPushButton:hover { background: #E8F1FE; border-color: #3D8FF5; color: #1A5FB4; }
            QPushButton#main {
                background: #3D8FF5; color: #FFFFFF; border: none;
                font-size: 16px; font-weight: 600; text-align: center;
            }
            QPushButton#main:hover { background: #2F80E8; }
            QPushButton:disabled { background: #F2F3F5; color: #A8ADB5; border-color: #E0E4EA; }
            QCheckBox { font-size: 14px; color: #1F2329; padding: 6px 4px; }
            QLineEdit { border: 1px solid #DCDFE6; border-radius: 6px; padding: 8px; font-size: 14px; }
        """)

        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 18)
        v.setSpacing(10)

        t = QLabel(name)
        t.setObjectName("ttl")
        v.addWidget(t)

        if title:
            q = QLabel(title)
            q.setObjectName("q")
            q.setWordWrap(True)
            v.addWidget(q)

        self.btn_box = QVBoxLayout()
        self.btn_box.setSpacing(8)
        v.addLayout(self.btn_box)

        self.buttons = []
        if kind == "signin":
            b = QPushButton("我 到 了（点击签到）")
            b.setObjectName("main")
            b.setMinimumHeight(44)
            b.clicked.connect(lambda: self.submit("签到"))
            v.addWidget(b)
            self.buttons.append(b)
        elif kind == "quiz":
            if self.mode == "input":
                self._edit = QLineEdit()
                self._edit.setPlaceholderText("输入你的答案，然后点提交")
                v.addWidget(self._edit)
                b = QPushButton("提 交 答 案")
                b.setObjectName("main")
                b.setMinimumHeight(44)
                b.clicked.connect(self._submit_input)
                v.addWidget(b)
                self.buttons.append(b)
            else:
                b = QPushButton("抢 答")
                b.setObjectName("main")
                b.setMinimumHeight(54)
                b.clicked.connect(lambda: self.submit("抢答"))
                v.addWidget(b)
                self.buttons.append(b)
        else:
            # 调查（单选 / 多选 / 判断）
            if self.mode == "multi":
                for opt in options:
                    cb = QCheckBox(str(opt))
                    self.btn_box.addWidget(cb)
                    self._checks.append((cb, str(opt)))
                b = QPushButton("提 交 答 案")
                b.setObjectName("main")
                b.setMinimumHeight(42)
                b.clicked.connect(self._submit_multi)
                v.addWidget(b)
                self.buttons.append(b)
            elif self.mode == "judge":
                for txt in ("对", "错"):
                    b = QPushButton(txt)
                    b.setMinimumHeight(42)
                    b.clicked.connect(lambda _c=False, x=txt: self.submit(x))
                    self.btn_box.addWidget(b)
                    self.buttons.append(b)
            else:
                for opt in options:
                    b = QPushButton(str(opt))
                    b.setMinimumHeight(38)
                    b.clicked.connect(lambda _c=False, o=opt: self.submit(str(o)))
                    self.btn_box.addWidget(b)
                    self.buttons.append(b)

        self.tip = QLabel("剩余 %d 秒" % self.left)
        self.tip.setObjectName("tip")
        self.tip.setAlignment(Qt.AlignCenter)
        v.addWidget(self.tip)

        self.resize(440, 300 if kind == "signin" else 380)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)

    def _current_answer(self):
        if self._checks:
            picked = [txt for cb, txt in self._checks if cb.isChecked()]
            return "、".join(picked)
        if self._edit is not None:
            return self._edit.text().strip()
        return ""

    def _submit_multi(self):
        picked = [txt for cb, txt in self._checks if cb.isChecked()]
        if not picked:
            self.tip.setText("请至少选择一项再提交")
            return
        self.submit("、".join(picked))

    def _submit_input(self):
        txt = self._edit.text().strip() if self._edit is not None else ""
        if not txt:
            self.tip.setText("请输入答案后再提交")
            return
        self.submit(txt)

    def tick(self):
        self.left -= 1
        if self.left <= 0:
            self.timer.stop()
            if not self.done:
                # 调查时间用完自动提交学生已选答案；未选则按空答案提交
                if self.kind == "survey":
                    self.submit(self._current_answer() or "未作答")
                else:
                    self.close()
            return
        self.tip.setText("剩余 %d 秒" % self.left)

    def submit(self, answer):
        if self.done:
            return
        self.done = True
        for b in self.buttons:
            b.setEnabled(False)
        if self._edit is not None:
            self._edit.setEnabled(False)
        self.tip.setText("已提交，等待老师…")
        try:
            body = json.dumps({"token": self.token, "kind": self.kind,
                               "answer": answer, "ts": time.time()},
                              ensure_ascii=False).encode()
            req = urllib.request.Request(
                self.server + "/api/interact_reply", data=body,
                headers={"Content-Type": "application/json"}, method="POST")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=6) as r:
                r.read()
        except Exception:
            self.tip.setText("提交失败（网络不通），请联系老师")
            self.done = False
            return
        QTimer.singleShot(1200, self.close)


def main():
    if len(sys.argv) < 7:
        sys.stderr.write("参数不足\n")
        return 2
    kind, title, opts_json, seconds, server, token = sys.argv[1:7]
    mode = sys.argv[7] if len(sys.argv) > 7 else ""
    correct = sys.argv[8] if len(sys.argv) > 8 else ""
    try:
        options = json.loads(opts_json or "[]")
    except Exception:
        options = []
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
    app = QApplication(sys.argv[:1])
    try:
        import fontsetup
        fontsetup.apply(app)
    except Exception:
        pass
    w = InteractWindow(kind, title, options, seconds, server, token, mode, correct)
    w.show()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
