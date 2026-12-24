# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""对话框体检：逐个真正建出来、渲染一遍，检查有没有"点开是空的"。

和 verify_pages.py 互补：那个查视图页，这个查弹窗。
判据同样是"可见控件数 + 内容像素占比"，因为空白的 QDialog
在代码上完全看不出问题。

用法: QT_QPA_PLATFORM=offscreen python3 tools/verify_dialogs.py
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_dlgs")
os.environ.setdefault("LABPROTECT_PORT", "8615")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import manager as m  # noqa: E402
import shot_ui  # noqa: E402
from PyQt5.QtWidgets import QMessageBox, QWidget  # noqa: E402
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


def ink_ratio(pm):
    img = pm.toImage()
    w, h = img.width(), img.height()
    if not w or not h:
        return 0.0
    bg = QColor(img.pixel(2, h - 2))
    total = ink = 0
    step = 4
    for y in range(0, h, step):
        for x in range(0, w, step):
            c = QColor(img.pixel(x, y))
            total += 1
            if (abs(c.red() - bg.red()) + abs(c.green() - bg.green())
                    + abs(c.blue() - bg.blue())) > 24:
                ink += 1
    return ink / float(total or 1)


def visible_widgets(dlg):
    n = 0
    for w in dlg.findChildren(QWidget):
        try:
            if w.isVisibleTo(dlg) and w.width() > 4 and w.height() > 4:
                n += 1
        except Exception:
            pass
    return n


def check(app, name, factory, min_widgets=6, min_ink=0.03):
    """建一个对话框、渲染、统计。factory 返回对话框对象。"""
    try:
        dlg = factory()
    except Exception as e:
        ok("%s 能构造" % name, False, repr(e))
        return
    try:
        dlg.show()
        for _ in range(6):
            app.processEvents()
            time.sleep(0.01)
        nw = visible_widgets(dlg)
        ratio = ink_ratio(dlg.grab())
        ok("%s 不是空窗" % name, nw >= min_widgets and ratio >= min_ink,
           "可见控件 %d · 内容像素 %.1f%%" % (nw, ratio * 100))
    finally:
        try:
            dlg.close()
            dlg.deleteLater()
        except Exception:
            pass


def main():
    for _n in ("information", "warning", "critical"):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    win = m.MainWindow()
    win.resize(1600, 1000)
    win.show()
    for _ in range(8):
        app.processEvents()

    print("== 对话框逐个渲染 ==")
    check(app, "登录窗口", lambda: m.LoginDialog())
    check(app, "资产管理", lambda: m.AssetsDialog(win))
    check(app, "远程 IP 配置", lambda: m.IPDialog(win))
    check(app, "键鼠同步控制台", lambda: m.SyncPanel(["机房一"], win))
    check(app, "还原点", lambda: m.BaselinesDialog(win), min_widgets=5)
    check(app, "共享白板", lambda: m.WhiteBoardDialog(win, win.api), min_ink=0.05)
    check(app, "试卷编辑器", lambda: m.PaperDialog(win, win.api))
    check(app, "修改密码", lambda: m.PwDialog("重启学生机", win), min_widgets=3)

    print("\n== 全局对话框都没有塌成空窗 ==")
    # 万一有对话框自己没布局，尺寸会缩成 0
    ok("主窗口构造正常", win.width() > 800 and win.height() > 600,
       "%dx%d" % (win.width(), win.height()))

    try:
        win.wall.stop()
    except Exception:
        pass

    print("\n" + "-" * 58)
    print("通过 %d 项，失败 %d 项" % (PASS, len(FAIL)))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
