#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.117 自检：单机远程控制鼠标坐标换算 / 拖动窗口 / 标题栏按钮。

现场：单独远程控制一台学生机时：
  - 学生机文本框窗口的关闭/最大化/最小化按钮点不动；
  - 按住任意弹出窗口标题栏拖动，窗口不动。
原因：
  1. 画面 QLabel 显示缩放后的学生机截图时，默认是「水平靠左、垂直居中」，
     而 _map_pos() 按「居中留黑边」换算坐标；
  2. 学生机与教师机屏幕比例不同（如学生 1024x768 4:3 / 教师 1920x1080 16:9）时，
     画面实际贴在左边，坐标却多减了黑边宽度 ox，鼠标落点整体偏左上百像素——
     标题栏右上角的关闭/最大化/最小化按钮全部点空，按住标题栏按到别处也拖不动；
  3. 鼠标拖到黑边/窗口外松开时 _map_pos 返回 None，mup 丢失 → 学生机鼠标键一直按住，
     之后点不动、拖不动；拖动期间采样率也偏低、按下后的第一下移动会被节流吞掉。
修复：
  - 画面 QLabel 显式 setAlignment(Qt.AlignCenter)，与 _map_pos 的居中换算一致；
  - _map_pos 支持 clamp：拖动/松手时夹到画面边缘，mup 必发（最近坐标兜底）；
  - 按住拖动时提高移动采样到 10ms，按下重置节流，拖动轨迹更连续。
"""
import json
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
_TMP = tempfile.mkdtemp(prefix="lp_rc117_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
sys.path.insert(0, os.path.join(MGR, "common"))
sys.path.insert(0, MGR)

from PyQt5.QtCore import Qt, QPointF, QEvent
from PyQt5.QtGui import QPixmap, QColor, QMouseEvent
from PyQt5.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv[:1])
import manager as m

PASS = 0
FAIL = 0


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail else ""))


def part_static():
    print("\n[1. 静态检查]")
    src = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    seg = src[src.index("class SingleViewDialog"):src.index("class MonitorWall")]
    ok("self.pic.setAlignment(Qt.AlignCenter)" in seg,
       "单机远控画面 QLabel 显式居中（与坐标换算的居中黑边一致，不再默认靠左）")
    ok("def _map_pos(self, pos, clamp=False)" in seg and "ox + dw - 0.01" in seg,
       "_map_pos 支持 clamp：拖到黑边/窗口外夹到画面边缘")
    ok("self._last_mapped" in seg and "clamp=True) or self._last_mapped" in seg,
       "鼠标松开兜底用最近画面坐标，mup 必发不再把学生机鼠标键卡住")
    ok("gap = 0.01 if getattr(self, \"_btn_down\", 0) > 0 else 0.02" in seg
       and "self._last_move = 0.0" in seg,
       "按住拖动时采样提高到 10ms，按下后第一下移动不被节流吞掉")


def part_mapping():
    print("\n[2. 画面居中 + 4:3 学生机 / 16:9 教师窗口坐标换算（标题栏按钮不再点空）")
    m.SESSION["token"] = "x"
    m.BASE = "http://127.0.0.1:1"
    dlg = m.SingleViewDialog("tk117", "TEST")
    dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
    dlg.resize(1000, 650)
    dlg.show()
    app.processEvents()
    evs = []
    dlg._rc.push = lambda e: evs.append(e)
    pm = QPixmap(1024, 768)          # 学生机 4:3
    pm.fill(QColor("#FFFFFF"))
    dlg._raw = pm
    dlg._sync_canvas_size()
    dlg._apply()
    app.processEvents()

    lw, lh = dlg.pic.width(), dlg.pic.height()
    scale = min(lw / 1024.0, lh / 768.0)
    dw, dh = 1024 * scale, 768 * scale
    ox, oy = (lw - dw) / 2.0, (lh - dh) / 2.0
    ok(ox > 30 and abs(oy) < 2,
       "4:3 画面缩放进 16:9 窗口：左右各留约 %.0fpx 黑边（判定缩放计算正确）" % ox, ox)

    # 抓图看实际画面是不是居中（白色画面左边应约等于 ox，而不是 0）
    img = dlg.pic.grab().toImage()
    found_left = None
    y = int(oy + dh / 2)
    for x in range(lw):
        c = img.pixelColor(x, y)
        if c.red() > 230 and c.green() > 230 and c.blue() > 230:
            found_left = x
            break
    ok(found_left is not None and abs(found_left - ox) <= 3.0,
       "画面实际绘制位置居中（左边白像素≈黑边宽 ox）",
       "left=%s ox=%.1f" % (found_left, ox))

    # 模拟点学生机窗口右上角“关闭”按钮（学生机坐标约 (1000, 28)）
    sx, sy = 1000, 28
    wx, wy = ox + sx * scale + 1, oy + sy * scale + 1
    dlg.eventFilter(dlg.pic, QMouseEvent(QEvent.MouseButtonPress, QPointF(wx, wy),
                                         Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    app.processEvents()
    dlg.eventFilter(dlg.pic, QMouseEvent(QEvent.MouseButtonRelease, QPointF(wx, wy),
                                         Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    app.processEvents()
    md = [e for e in evs if e.get("t") == "mdown"]
    mu = [e for e in evs if e.get("t") == "mup"]
    ok(len(md) == 1 and md[0].get("btn") == "1",
       "按下标题栏关闭按钮：发出 mdown（左键）", md)
    ok(md and abs(md[0]["x"] - sx) <= 4 and abs(md[0]["y"] - sy) <= 4,
       "点击落到学生机 (1000,28) 关闭按钮附近（修复前偏左约 %.0f 像素点空）" % (ox / scale),
       "got=(%s,%s)" % (md[0]["x"], md[0]["y"]) if md else None)
    ok(mu and abs(mu[0]["x"] - sx) <= 4 and abs(mu[0]["y"] - sy) <= 4,
       "松开同样落在正确坐标（mup 正常发出）", mu[:1])


def part_drag():
    print("\n[3. 按住标题栏拖动窗口：连续 move + 拖出画面松开仍发 mup")
    evs = []
    dlg = m.SingleViewDialog("tk117", "TEST")
    dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
    dlg.resize(1000, 650)
    dlg.show()
    app.processEvents()
    dlg._rc.push = lambda e: evs.append(e)
    pm = QPixmap(1024, 768)
    pm.fill(QColor("#FFFFFF"))
    dlg._raw = pm
    dlg._sync_canvas_size()
    dlg._apply()
    app.processEvents()
    lw, lh = dlg.pic.width(), dlg.pic.height()
    scale = min(lw / 1024.0, lh / 768.0)
    dw, dh = 1024 * scale, 768 * scale
    ox, oy = (lw - dw) / 2.0, (lh - dh) / 2.0

    # 按在标题栏 (400, 20)，拖到 (700, 200)
    x0, y0 = ox + 400 * scale, oy + 20 * scale
    dlg.eventFilter(dlg.pic, QMouseEvent(QEvent.MouseButtonPress, QPointF(x0, y0),
                                         Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    n_move = 0
    for i in range(1, 25):
        wx = x0 + (ox + 700 * scale - x0) * i / 24.0
        wy = y0 + (oy + 200 * scale - y0) * i / 24.0
        dlg.eventFilter(dlg.pic, QMouseEvent(QEvent.MouseMove, QPointF(wx, wy),
                                             Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        n_move += 1
        time.sleep(0.011)
    # 拖到左侧黑边里松开（未 clamp 的旧代码这里会丢 mup，学生机鼠标键卡住）
    dlg.eventFilter(dlg.pic, QMouseEvent(QEvent.MouseButtonRelease, QPointF(3, 3),
                                         Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
    app.processEvents()
    kinds = [e.get("t") for e in evs]
    mv = [e for e in evs if e.get("t") == "move"]
    mds = [e for e in evs if e.get("t") == "mdown"]
    ok(len(mds) == 1 and abs(mds[0]["x"] - 400) <= 4 and abs(mds[0]["y"] - 20) <= 4,
       "按在标题栏 (400,20) 正确发出 mdown", mds[:1])
    ok(len(mv) >= 15,
       "拖动过程中持续发出 move 轨迹（按下后第一下不被节流、按住采样约 10ms）",
       "%d 个 / 24 次移动" % len(mv))
    ok(all(0 <= e["x"] <= 1023 and 0 <= e["y"] <= 767 for e in mv),
       "拖动轨迹坐标都在学生机画面范围内")
    ok(kinds and kinds[-1] == "mup",
       "拖到画面外/黑边松开：仍然发出 mup（旧版这里丢 mup，之后点击拖动全卡住）",
       kinds[-1] if kinds else None)
    ok("mup" in kinds and "mdown" in kinds and mv,
       "完整事件序列 mdown → move×N → mup（窗口管理器可识别为拖动窗口）",
       "mdown=%d move=%d mup=%d" % (kinds.count("mdown"), len(mv), kinds.count("mup")))
    try:
        dlg._cleanup_remote()
    except Exception:
        pass


def main():
    part_static()
    part_mapping()
    part_drag()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    rc = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(rc)
