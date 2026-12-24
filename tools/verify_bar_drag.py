#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""学生端顶部悬浮工具条「左右可拖动」自检（离屏，无需真实显示器）：

  1. 收起后的小柄可以直接按住左右拖动，位置实时跟随并记住（写 pos 文件）；
  2. 拖动过程中/松手后不会被“悬停自动展开”打断，松手后仍保持收起；
  3. 悬停延迟：停在小柄上不会瞬间展开；点击小柄 / 悬停片刻才展开；
  4. 拖到屏幕边缘会被限制在屏幕内；
  5. 重新启动后回到上次拖动保存的位置。
"""
import json
import os
import shutil
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, CLI)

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
    tmp = tempfile.mkdtemp(prefix="lp_bardrag_")
    conf = os.path.join(tmp, "conf.json")
    tok = os.path.join(tmp, "tok")
    pos = os.path.join(tmp, "pos.json")
    with open(conf, "w", encoding="utf-8") as f:
        json.dump({"server": "http://127.0.0.1:1", "room": "机房1"}, f)
    with open(tok, "w", encoding="utf-8") as f:
        f.write("abc")
    os.environ["LABPROTECT_CONF"] = conf
    os.environ["LABPROTECT_TOKEN_FILE"] = tok
    os.environ["LABPROTECT_BAR_POS"] = pos

    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtCore import Qt, QPoint, QEvent
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtTest import QTest

    app = QApplication.instance() or QApplication(sys.argv[:1])
    import studentbar as sb

    scr = app.primaryScreen().availableGeometry()

    def mkbar():
        b = sb.StudentBar()
        b.setAttribute(Qt.WA_DontShowOnScreen, True)
        b.show()
        app.processEvents()
        b.collapse()
        app.processEvents()
        return b

    bar = None
    bar2 = None
    try:
        print("== 1. 收起小柄可直接按住左右拖动 ==")
        bar = mkbar()
        ok(bar.folded and bar.tab.isVisible() and bar.width() < 220,
           "初始为收起小柄", "x=%d w=%d" % (bar.x(), bar.width()))
        x0 = bar.x()
        w = bar.width()
        c = bar.tab.rect().center()
        g0 = bar.tab.mapToGlobal(c)

        def ev(press=True, dx=0, move=False):
            g = QPoint(g0.x() + dx, g0.y())
            if press:
                return QMouseEvent(QEvent.MouseButtonPress, c, g, Qt.LeftButton,
                                   Qt.LeftButton, Qt.NoModifier)
            if move:
                return QMouseEvent(QEvent.MouseMove, c, g, Qt.NoButton,
                                   Qt.LeftButton, Qt.NoModifier)
            return QMouseEvent(QEvent.MouseButtonRelease, c, g, Qt.LeftButton,
                               Qt.NoButton, Qt.NoModifier)

        QApplication.sendEvent(bar.tab, ev(press=True))
        app.processEvents()
        QApplication.sendEvent(bar.tab, ev(press=False, dx=40, move=True))
        app.processEvents()
        mid_x = bar.x()
        QApplication.sendEvent(bar.tab, ev(press=False, dx=120, move=True))
        app.processEvents()
        end_x = bar.x()
        ok(bar._dragging is True and mid_x == x0 + 40 and end_x == x0 + 120,
           "按住小柄左右拖动，窗口位置逐像素跟随", (x0, mid_x, end_x))
        ok(bar.folded and bar.y() == scr.top(),
           "拖动过程中保持收起且只沿顶部水平移动", (bar.folded, bar.x(), bar.y()))
        QApplication.sendEvent(bar.tab, ev(press=False, dx=120))
        app.processEvents()
        ok(bar._dragging is False and bar.folded,
           "松手后结束拖动、小柄保持收起（不会误触展开）", bar.folded)
        saved = {}
        try:
            saved = json.load(open(pos, encoding="utf-8"))
        except Exception:
            pass
        want_center = x0 + w / 2.0 + 120
        ok(abs(float(saved.get("center_x", -1)) - want_center) <= 1.5,
           "拖动后的中心位置写入 pos 文件（下次启动记住）", saved)

        print("== 2. 拖完松手后不会被悬停计时立刻弹开 ==")
        class FakeCursor:
            p = QPoint(x0 + 120 + w // 2, 8)

            @staticmethod
            def pos():
                return FakeCursor.p

        real_cursor = sb.QCursor
        sb.QCursor = FakeCursor
        try:
            bar._poll_cursor()
            app.processEvents()
            ok(bar.folded and not bar._expand_timer.isActive(),
               "松手后鼠标仍压在小柄上：保持收起，不启动悬停展开", bar.folded)
            FakeCursor.p = QPoint(20, 600)
            bar._poll_cursor()
            app.processEvents()
            ok(bar._hover_inside is False, "鼠标离开后解除悬停锁")
            bar._hover_quiet_until = 0.0      # 跳过“刚拖完 0.8 秒安静期”的等待
            FakeCursor.p = QPoint(int(bar.x() + bar.width() // 2), 8)
            bar._poll_cursor()
            app.processEvents()
            ok(bar.folded and bar._expand_timer.isActive(),
               "鼠标重新停到小柄上：先进入等待，不瞬间展开", bar.folded)
            bar._hover_expand()
            app.processEvents()
            ok(not bar.folded, "悬停片刻后正常展开工具栏")

            print("== 3. 顶部热区两侧悬停更快展开 ==")
            bar.collapse()
            app.processEvents()
            cx = bar.x() + bar.width() // 2
            FakeCursor.p = QPoint(cx + bar.width() // 2 + 40, 2)
            bar._poll_cursor()
            app.processEvents()
            ok(bar.folded and bar._expand_timer.interval() <= 300,
               "顶部热区两侧悬停计时较短", bar._expand_timer.interval())
            bar._hover_expand()
            app.processEvents()
            ok(not bar.folded, "顶部热区悬停可展开")
        finally:
            sb.QCursor = real_cursor

        print("== 4. 拖到屏幕边缘不会跑出屏幕 ==")
        bar.collapse()
        app.processEvents()
        c = bar.tab.rect().center()
        g0 = bar.tab.mapToGlobal(c)
        QApplication.sendEvent(bar.tab, QMouseEvent(
            QEvent.MouseButtonPress, c, g0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        QApplication.sendEvent(bar.tab, QMouseEvent(
            QEvent.MouseMove, c, QPoint(g0.x() - 5000, g0.y()),
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        app.processEvents()
        left_ok = bar.x() >= scr.left()
        QApplication.sendEvent(bar.tab, QMouseEvent(
            QEvent.MouseMove, c, QPoint(g0.x() + 5000, g0.y()),
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        app.processEvents()
        right_ok = bar.x() + bar.width() <= scr.right() + 1
        QApplication.sendEvent(bar.tab, QMouseEvent(
            QEvent.MouseButtonRelease, c, QPoint(g0.x() + 5000, g0.y()),
            Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        app.processEvents()
        ok(left_ok and right_ok, "左/右拖到头会被限制在屏幕范围内",
           (bar.x(), bar.width(), scr.width()))
        saved_c = None
        try:
            saved_c = float(json.load(open(pos, encoding="utf-8")).get("center_x"))
        except Exception:
            pass

        print("== 5. 点击小柄仍可立即展开 ==")
        bar.collapse()
        app.processEvents()
        QTest.mouseClick(bar.tab, Qt.LeftButton, Qt.NoModifier,
                         bar.tab.rect().center())
        app.processEvents()
        ok(not bar.folded, "单击小柄立即展开工具栏（不依赖悬停等待）")

        print("== 6. 重启后回到上次拖动保存的位置 ==")
        bar2 = sb.StudentBar()
        bar2.setAttribute(Qt.WA_DontShowOnScreen, True)
        bar2.show()
        app.processEvents()
        bar2.collapse()
        app.processEvents()
        c2 = bar2.x() + bar2.width() / 2.0
        ok(saved_c is not None and abs(c2 - saved_c) <= 2.0,
           "新实例按 pos 文件恢复上次位置", (c2, saved_c))
    finally:
        for b in (bar, bar2):
            if b is not None:
                try:
                    b.timer.stop()
                    b._cursor_timer.stop()
                    b._leave_timer.stop()
                    b._expand_timer.stop()
                    b.close()
                except Exception:
                    pass
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
