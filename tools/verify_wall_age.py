#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""画面墙卡片“实时 / N 秒前 / N 分前”时间显示回归测试：

  现场故障：卡片上显示 “65351970 分前” 而且数字每秒还在涨。
  根因：帧时间戳是 13 位毫秒值（约 1.8e12），FrameFetcher.got 信号把它声明成
  pyqtSignal(..., int)，Qt 按 32 位有符号整数截断成负数；_ago 用
  time.time() - 负数 算出天文数字分钟数并随时间增长。
  修复：信号第三参改为 object（完整保留 Python int）；_ago/set_frame 增加非法
  时间戳防护（负数、2001 年以前、未来时间都不显示离谱数字）。
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
sys.path.insert(0, BUILD_MGR)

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


def main():
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtGui import QColor, QImage
    app = QApplication.instance() or QApplication(sys.argv[:1])
    import manager

    now_ms = int(time.time() * 1000)
    now_s = int(time.time())

    print("== 1. _ago 时间差显示 ==")
    ok(manager._ago(now_ms) == "实时", "刚取到的毫秒帧显示“实时”", manager._ago(now_ms))
    ok(manager._ago(now_ms - 5000) == "5 秒前", "5 秒前显示正确",
       manager._ago(now_ms - 5000))
    ok(manager._ago(now_ms - 125000) == "2 分前", "2 分钟前显示正确",
       manager._ago(now_ms - 125000))
    ok(manager._ago(now_s) == "实时", "兼容秒级时间戳", manager._ago(now_s))
    bad = manager._ago(-2124091024)      # 32 位截断后的毫秒时间戳
    ok(bad == "", "32 位溢出产生的负数时间戳不再显示“分前”天文数字", repr(bad))
    ok(manager._ago(2170876272) == "", "被截成正数的 1970 年时间戳判为无效",
       repr(manager._ago(2170876272)))
    ok(manager._ago(now_ms + 2 * 86400 * 1000) == "", "明显未来的异常时间戳判为无效")
    ok(manager._ago(0) == "", "空时间戳不显示")

    print("== 2. Qt 信号能完整传递 13 位毫秒时间戳 ==")
    got = []
    ft = manager.FrameFetcher()
    ft.got.connect(lambda tk, img, ts: got.append((tk, ts)))
    ts_big = int(time.time() * 1000)
    ft.got.emit("tok-1", None, ts_big)
    app.processEvents()
    ok(len(got) == 1 and got[0][1] == ts_big and got[0][1] > 2 ** 31,
       "FrameFetcher.got 传递毫秒时间戳不被截断/变负", got)
    ok(manager._ago(got[0][1]) == "实时" if got else False,
       "通过信号收到的帧时间显示正常", manager._ago(got[0][1]) if got else "")

    print("== 3. 画面墙格子时间标签 ==")
    tile = manager.LiveTile("tok-2", "LAB-PC-02", "机房1")
    img = QImage(160, 90, QImage.Format_RGB32)
    img.fill(QColor("#223344"))
    tile.set_frame(img, ts_big)
    tile.update_age()
    ok(tile.age.text() == "实时", "卡片收到新帧后显示“实时”", tile.age.text())
    tile.ts = -2124091024
    tile.update_age()
    ok(tile.age.text() == "", "卡片时间戳损坏时不显示“65351970 分前”",
       repr(tile.age.text()))
    tile.set_frame(img, -2124091024)
    tile.update_age()
    ok(tile.age.text() == "实时",
       "收到异常负数时间戳的新帧时按当前时间兜底（不显示天文数字）",
       tile.age.text())

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
