# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""逐页体检：把每个视图真的渲染出来，检查"进去啥也没有"。

静态扫代码查不出"页面渲染出来是空的"——之前运行日志页建了个文本框却从没
往里写过东西，代码上看不出毛病，截图一看全白。所以这里用真实渲染来判：
  · 可见控件太少 → 页面空
  · 内容像素占比过低（几乎全是底色）→ 页面空

用法: QT_QPA_PLATFORM=offscreen python3 tools/verify_pages.py [宽] [高]
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_pages")
os.environ.setdefault("LABPROTECT_PORT", "8614")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import manager as m  # noqa: E402
import shot_ui  # noqa: E402
from PyQt5.QtWidgets import QMessageBox, QWidget, QPushButton, QLabel  # noqa: E402
from PyQt5.QtGui import QColor  # noqa: E402

PASS = 0
FAIL = []


def ok(name, cond, detail=""):
    global PASS
    if cond:
        PASS += 1
        print("  [OK] %s%s" % (name, ("   " + str(detail)) if detail else ""))
    else:
        FAIL.append(name)
        print("  [!!] %s   %s" % (name, detail))


def ink_ratio(pm, bg=None):
    """内容像素占比：与页面底色差得够远的像素算"有内容"。"""
    img = pm.toImage()
    w, h = img.width(), img.height()
    if not w or not h:
        return 0.0
    if bg is None:
        bg = QColor(img.pixel(2, h - 2))
    total = 0
    ink = 0
    step = 4
    for y in range(0, h, step):
        for x in range(0, w, step):
            c = QColor(img.pixel(x, y))
            total += 1
            if (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                    + abs(c.blue() - bg.blue())) > 24:
                ink += 1
    return ink / float(total or 1)


def visible_widgets(page):
    n = 0
    for w in page.findChildren(QWidget):
        try:
            if w.isVisibleTo(page) and w.width() > 4 and w.height() > 4:
                n += 1
        except Exception:
            pass
    return n


def main():
    w = int(sys.argv[1]) if len(sys.argv) > 1 else 1600
    h = int(sys.argv[2]) if len(sys.argv) > 2 else 1000
    for _n in ("information", "warning", "critical"):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(w, h)
    win.show()
    for _ in range(10):
        app.processEvents()

    tabs = win.tabs
    print("== 逐页渲染检查（%dx%d）==" % (w, h))
    # 只查可见标签；运维页单独打开也算
    pages = []
    for i in range(tabs.count()):
        if tabs.isTabVisible(i):
            pages.append((tabs.tabText(i), i, False))
    for nm in ("定时还原", "运行日志", "安全审计"):
        if nm in getattr(win, "_extra_tabs", {}):
            pages.append((nm, win._extra_tabs[nm], True))

    for name, idx, extra in pages:
        if extra:
            win._goto_extra(name)
        else:
            tabs.setCurrentIndex(idx)
        for _ in range(6):
            app.processEvents()
        page = tabs.widget(idx)
        nw = visible_widgets(page)
        pm = page.grab()
        ratio = ink_ratio(pm)
        # 阈值按经验：正常页内容像素 5% 以上；纯白页通常 < 1%
        good = nw >= 6 and ratio >= 0.02
        ok("%s 不是空页" % name, good,
           "可见控件 %d 个 · 内容像素 %.1f%%" % (nw, ratio * 100))

    print("\n== 关键页必须有实质内容 ==")
    # 运行日志：必须真的填了数据（之前是空壳）
    win._goto_extra("运行日志")
    for _ in range(6):
        app.processEvents()
    win.refresh_logs()
    app.processEvents()
    ok("运行日志有数据行", win.log_table.rowCount() > 0, win.log_table.rowCount())
    ok("运行日志概览显示条数", win.log_kpi["total"].lb_value.text() not in ("", "0"),
       win.log_kpi["total"].lb_value.text())
    # 切页时应自动刷新（不再需要老师手点）
    win.log_table.setRowCount(0)
    win.tabs.setCurrentIndex(0)
    app.processEvents()
    win._goto_extra("运行日志")
    # 自动刷新走的是 QTimer.singleShot(30)，得真的等一会儿，
    # 光 processEvents 不会让定时器到期
    import time as _t
    for _ in range(12):
        app.processEvents()
        _t.sleep(0.03)
    ok("切进日志页自动加载", win.log_table.rowCount() > 0, win.log_table.rowCount())

    # 策略视图：网页限制/程序限制两个输入区必须真的在页面上
    pol = None
    for i in range(tabs.count()):
        if tabs.tabText(i) == "策略视图":
            pol = i
            break
    ok("能找到策略视图标签", pol is not None, pol)
    if pol is not None:
        tabs.setCurrentIndex(pol)
        for _ in range(6):
            app.processEvents()
        ok("策略页有网页限制输入区", win.pol_sites.isVisibleTo(tabs.widget(pol)), "")
        ok("策略页有程序限制输入区", win.pol_apps.isVisibleTo(tabs.widget(pol)), "")

    try:
        win.wall.stop()
    except Exception:
        pass

    print("\n" + "-" * 58)
    print("通过 %d 项，失败 %d 项" % (PASS, len(FAIL)))
    if FAIL:
        print("空页/异常: " + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
