#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""共享白板（学生端）——只读同步显示老师写的板书。

老师在自己白板上画，学生机全屏同步显示；学生端不能书写、也没有画笔/工具条，
避免学生自己涂鸦。老师结束共享（board_hide 指令，或服务端 /api/board_get
返回 active=false）后窗口自动关闭退出。

坐标用 0~1 比例存储，教师机 1920 与学生机 1366 混用时笔迹位置不会错位。

3.1.114 实时优化：
  · 独立后台线程用 HTTP 长连接 + 长轮询（/api/board_get?since=&gen=&wait=1.2）拉取，
    服务端一有新笔迹立即返回，不再每 600ms 新建连接整份重拉；
  · 服务端只回增量（updates 按 id 原位覆盖），旧服务端返回整份时自动兼容；
  · 画布把已完成的笔迹缓存成位图，只在最后一条正在画的笔迹上做增量重绘，
    笔迹多时也不会每帧重画全部内容。

用法：python3 board.py <server> <token>
"""
import http.client
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

from PyQt5.QtCore import QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (QApplication, QHBoxLayout, QLabel, QVBoxLayout,
                             QWidget)

COLORS = [("#F53F3F", "红"), ("#2E7CF6", "蓝"), ("#1D2129", "黑"), ("#00B42A", "绿")]
WIDTHS = [3, 5, 8]
POLL_WAIT = 1.2          # 长轮询挂起秒数（服务端有新笔迹立刻返回）
LEGACY_POLL_S = 0.25     # 旧服务端不支持长轮询/增量时的整份轮询间隔

BAR_QSS = """
#boardbar { background: rgba(29, 33, 41, 232); border-radius: 10px; }
#bhint { color: #C9CDD4; font-size: 12px; padding: 0 6px 0 10px; }
QPushButton#bColor {
    border: 1px solid rgba(255,255,255,60);
    border-radius: 4px;
    min-width: 20px; max-width: 20px;
    min-height: 20px; max-height: 20px;
}
QPushButton#bColor[sel="1"] { border: 2px solid #FFFFFF; }
QPushButton#bBtn {
    background: transparent;
    color: #E5E6EB;
    border: none;
    border-radius: 6px;
    padding: 4px 9px;
    font-size: 12px;
}
QPushButton#bBtn:hover { background: rgba(46, 124, 246, 210); color: #FFFFFF; }
QPushButton#bBtn[sel="1"] { background: rgba(46, 124, 246, 235); color: #FFFFFF; }
"""


def draw_board_stroke(p, st, w, h):
    """统一绘制一条白板笔迹（笔/线/矩形/椭圆/箭头/文字/橡皮）。"""
    pts = st.get("pts") or []
    if not pts:
        return
    tool = st.get("tool") or "pen"
    norm = bool(st.get("n")) or all(0.0 <= float(pt[0]) <= 1.0 and 0.0 <= float(pt[1]) <= 1.0
                                    for pt in pts)

    def conv(pt):
        x, y = pt[0], pt[1]
        return QPoint(int(x * w), int(y * h)) if norm else QPoint(int(x), int(y))

    color = QColor(st.get("c") or "#D93A3A")
    pen = QPen(color)
    pen.setWidth(max(1, int(st.get("w") or 3)))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    if tool == "text":
        f = QFont()
        f.setPixelSize(max(10, int(int(st.get("fs") or 24) * (h / 900.0 if h else 1.0))))
        p.setFont(f)
        p.setPen(pen)
        p.drawText(conv(pts[0]), str(st.get("text") or ""))
        return
    if tool in ("line", "rect", "ellipse", "arrow") and len(pts) >= 2:
        a, b = conv(pts[0]), conv(pts[1])
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        if tool == "line":
            p.drawLine(a, b)
        elif tool == "rect":
            p.drawRect(QRect(a, b).normalized())
        elif tool == "ellipse":
            p.drawEllipse(QRect(a, b).normalized())
        else:
            import math
            p.drawLine(a, b)
            ang = math.atan2(b.y() - a.y(), b.x() - a.x())
            L = 12 + pen.width() * 2
            for da in (2.6, -2.6):
                p.drawLine(b, QPoint(int(b.x() + L * math.cos(ang + da)),
                                     int(b.y() + L * math.sin(ang + da))))
        return
    poly = [conv(pt) for pt in pts]
    p.setPen(pen)
    if len(poly) == 1:
        p.drawPoint(poly[0])
    for i in range(len(poly) - 1):
        p.drawLine(poly[i], poly[i + 1])


class BoardWindow(QWidget):
    """学生端白板窗口：只读同步显示老师的笔迹，学生不能写画。"""

    payload_sig = pyqtSignal(object)   # 后台轮询线程 → GUI 线程

    def __init__(self, server, token=""):
        super().__init__()
        self.server = server.rstrip("/")
        self.token = token            # 保留参数兼容旧调用，只读模式不上报
        self.strokes = []             # 服务端下发的全部笔迹（仅老师写入）
        self._id_pos = {}             # 笔迹 id -> 列表下标（增量按 id 原位覆盖）
        self.seq = -1
        self.gen = -1
        self._ended = False
        self._legacy = False
        self._stop = threading.Event()
        self._conn = None
        self._conn_lock = threading.Lock()
        self._cache = None            # 已完成笔迹的位图缓存
        self._cache_n = 0

        self.setWindowTitle("课堂管理系统 - 共享白板（观看）")
        self.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint)
        self.setObjectName("boardRoot")
        self.setStyleSheet("#boardRoot{background:#FFFFFF;}")
        self.setMouseTracking(True)

        # 只读提示条（没有画笔/颜色/文字/橡皮/隐藏等任何可操作控件）
        self.bar = QWidget(self)
        self.bar.setObjectName("boardbar")
        self.bar.setAttribute(Qt.WA_StyledBackground, True)
        self.bar.setStyleSheet(BAR_QSS)
        h = QHBoxLayout(self.bar)
        h.setContentsMargins(10, 5, 6, 5)
        h.setSpacing(5)
        tip = QLabel("老师正在共享白板 · 学生仅可观看（老师结束共享后自动关闭）")
        tip.setObjectName("bhint")
        h.addWidget(tip)
        self.bar.adjustSize()

        # 后台长轮询：不阻塞界面线程；收到数据用信号切回 GUI 线程应用
        self.payload_sig.connect(self.apply_payload)
        self._thread = threading.Thread(target=self._poll_loop, name="board-poll",
                                        daemon=True)
        self._thread.start()

    def place_bar(self):
        sh = self.bar.sizeHint()
        self.bar.setGeometry(24, 16, sh.width(), sh.height())
        self.bar.raise_()

    # ---- 只读：不响应写画 ----
    def mousePressEvent(self, e):
        e.ignore()

    def mouseReleaseEvent(self, e):
        e.ignore()

    def mouseMoveEvent(self, e):
        # 鼠标靠近顶部时把提示条叫出来；不产生任何笔迹
        if e.y() <= 46:
            self.bar.show()
            self.bar.raise_()

    # ---- 后台长轮询 ----
    def _close_conn(self, conn=None):
        """关闭当前(或指定)长连接。不在阻塞读期间抢锁，关窗时不会卡界面线程。"""
        if conn is None:
            conn = self._conn
            self._conn = None
        try:
            sock = getattr(conn, "sock", None)
            if sock is not None:
                sock.close()
        except Exception:
            pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _fetch(self, wait):
        """用同一个 HTTP/1.1 长连接请求 /api/board_get，返回 (数据, 是否旧服务端)。"""
        q = "since=%d&gen=%d&wait=%.2f" % (self.seq, self.gen, wait)
        conn = self._conn
        if conn is None:
            u = urllib.parse.urlparse(self.server)
            host = u.hostname or "127.0.0.1"
            port = u.port or (443 if u.scheme == "https" else 80)
            if u.scheme == "https":
                conn = http.client.HTTPSConnection(host, port, timeout=wait + 2.5)
            else:
                conn = http.client.HTTPConnection(host, port, timeout=wait + 2.5)
            self._conn = conn
        try:
            conn.request("GET", "/api/board_get?" + q,
                         headers={"Connection": "keep-alive"})
            resp = conn.getresponse()
            raw = resp.read()
            if resp.status != 200:
                raise RuntimeError("HTTP %s" % resp.status)
            if resp.will_close:
                self._close_conn(conn)
        except Exception:
            self._close_conn(conn)
            raise
        d = json.loads(raw.decode("utf-8", "replace"))
        legacy = isinstance(d, dict) and ("gen" not in d and "updates" not in d
                                          and not d.get("same"))
        return d, legacy

    def _poll_loop(self):
        while not self._stop.is_set() and not self._ended:
            try:
                d, legacy = self._fetch(POLL_WAIT)
            except Exception:
                self._close_conn()
                if self._stop.wait(0.25):
                    break
                continue
            self._legacy = legacy
            if isinstance(d, dict):
                self.payload_sig.emit(d)
            # 旧服务端不支持长轮询：返回是整份，稍作停顿避免空转
            if (legacy or not isinstance(d, dict)) and self._stop.wait(LEGACY_POLL_S):
                break

    def stop_polling(self):
        self._stop.set()
        self._close_conn()

    def closeEvent(self, e):
        self.stop_polling()
        super().closeEvent(e)

    # ---- 同步（只拉取老师的笔迹，不上报） ----
    def _set_full(self, strokes):
        self.strokes = [s for s in (strokes or []) if isinstance(s, dict)]
        self._id_pos = {}
        for i, s in enumerate(self.strokes):
            sid = s.get("id")
            if sid:
                self._id_pos[str(sid)] = i
        self._cache = None
        self._cache_n = 0

    def _upsert(self, item):
        if not isinstance(item, dict):
            return
        sid = item.get("id")
        if sid:
            sid = str(sid)
            k = self._id_pos.get(sid)
            if k is not None and 0 <= k < len(self.strokes) \
                    and str(self.strokes[k].get("id") or "") == sid:
                # 同一条笔迹的新快照：原位覆盖，保持画出顺序
                self.strokes[k] = item
                if k < len(self.strokes) - 1:
                    self._cache = None       # 改了非最后一条：缓存重建
                return
            self.strokes.append(item)
            self._id_pos[sid] = len(self.strokes) - 1
            return
        self.strokes.append(item)

    def apply_payload(self, d):
        """应用服务端返回的白板数据；返回 True 表示老师已结束共享（应退出）。"""
        if not isinstance(d, dict):
            return False
        if d.get("active") is False:
            self._ended = True
            self._finish()
            return True
        if "gen" in d:
            try:
                self.gen = int(d.get("gen") or 0)
            except Exception:
                pass
        if d.get("same"):
            return False
        if d.get("full") or ("strokes" in d and "updates" not in d):
            self._set_full(d.get("strokes") or [])
            try:
                self.seq = int(d.get("seq", self.seq))
            except Exception:
                pass
            self.update()
            return False
        updates = d.get("updates")
        if updates is not None:
            dirty = False
            for up in updates or []:
                if not isinstance(up, dict):
                    continue
                if up.get("clear"):
                    self.strokes = []
                    self._id_pos = {}
                    self._cache = None
                    self._cache_n = 0
                    dirty = True
                items = up.get("items") or []
                if items:
                    dirty = True
                    for item in items:
                        self._upsert(item)
            try:
                self.seq = int(d.get("seq", self.seq))
            except Exception:
                pass
            if dirty:
                self.update()
        return False

    def _finish(self):
        """老师已结束共享：停止轮询并关闭窗口。"""
        self._ended = True
        try:
            self.timer.stop()
        except Exception:
            pass
        self.stop_polling()
        self.close()

    def poll(self):
        """同步拉一次（兼容旧调用/自检；正常实时同步走后台长轮询线程）。"""
        try:
            d, legacy = self._fetch(0.0)
        except Exception:
            self._close_conn()
            return
        self._legacy = legacy
        self.apply_payload(d)

    # ---- 绘制 ----
    def paintEvent(self, e):
        p = QPainter(self)
        try:
            p.fillRect(self.rect(), QColor("#FFFFFF"))
            p.setRenderHint(QPainter.Antialiasing, True)
            w, h = self.width(), self.height()
            n = len(self.strokes)
            if n == 0:
                p.setPen(QPen(QColor("#86909C")))
                f = QFont()
                f.setPixelSize(20)
                p.setFont(f)
                p.drawText(self.rect(), Qt.AlignCenter, "老师还没有开始书写…")
                return
            # 最后一条可能是老师正在画的笔迹：每帧实时画；更早的已完成笔迹缓存成位图，
            # 只在新增/清空/尺寸变化时增量补画，避免笔迹越多每帧越卡。
            live_n = n - 1
            if (self._cache is None or self._cache.width() != w
                    or self._cache.height() != h or self._cache_n > live_n):
                pm = QPixmap(max(1, w), max(1, h))
                pm.fill(QColor("#FFFFFF"))
                self._cache = pm
                self._cache_n = 0
            if self._cache_n < live_n:
                cp = QPainter(self._cache)
                try:
                    cp.setRenderHint(QPainter.Antialiasing, True)
                    for i in range(self._cache_n, live_n):
                        try:
                            draw_board_stroke(cp, self.strokes[i], w, h)
                        except Exception:
                            continue
                finally:
                    cp.end()
                self._cache_n = live_n
            p.drawPixmap(0, 0, self._cache)
            try:
                draw_board_stroke(p, self.strokes[-1], w, h)
            except Exception:
                pass
        except Exception:
            pass
        finally:
            p.end()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._cache = None
        self._cache_n = 0
        self.place_bar()


def main():
    if len(sys.argv) < 2:
        return 2
    server = sys.argv[1]
    token = sys.argv[2] if len(sys.argv) > 2 else ""
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
    app = QApplication(sys.argv[:1])
    try:
        import fontsetup
        fontsetup.apply(app)
    except Exception:
        pass
    w = BoardWindow(server, token)
    w.showFullScreen()
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
