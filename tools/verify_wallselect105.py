#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.5 自检：监控视图画面墙勾选交互优化（单击单选 / Ctrl 加选 / Shift 连选 / 点空白取消）。

现象：监控视图点一下卡片之间的空白就把全部机器勾上了（select_all_visible），
想只勾一台得先点“全不选”再找 18px 小方框，不好操作。

1.0.5 改为对齐常见机房软件 / Windows 资源管理器的操作逻辑：
  - 单击卡片任意处（画面 / 机器名 / 卡片空白）：只选这一台，其它自动取消；
    当前已“仅选了它”时再点一次 = 取消选中；
  - Ctrl+单击：切换这一台（加选 / 减选），不影响其它；
  - Shift+单击：从上次单击的卡片到当前卡片，按网格顺序连续选中；
  - 点空白：取消全部勾选（不再全选）；空白拖动仍是框选，按住 Ctrl 拖动 = 追加；
  - 小方框（勾选框）仍是独立开关；全选 / 全不选 / 反选按钮不变；
  - 双击画面仍是放大单台大图。
"""
import os
import re
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_wall105")
os.environ.setdefault("LABPROTECT_PORT", "8618")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
MGR_TREE = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
CLI_TREE = os.path.join(ROOT, "build", "client", "opt", "labprotect")
DIST = os.path.join(ROOT, "dist")
WIN = os.path.join(ROOT, "windows_client")
sys.path.insert(0, MGR_TREE)
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "manager"))

PASS = 0
FAIL = 0


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))


def part_static():
    print("\n[1. 静态检查：信号携带修饰键 / 选择逻辑 / 版本与手册]")
    src = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    bsrc = open(os.path.join(MGR_TREE, "manager.py"), encoding="utf-8").read()
    ok(src == bsrc, "manager/manager.py 与打包树一致")

    n1 = src[src.index("class _NameLabel(QLabel):"):src.index("class _PicLabel(QLabel):")]
    n2 = src[src.index("class _PicLabel(QLabel):"):src.index("class LiveTile(QFrame):")]
    ok("clicked = pyqtSignal(int)" in n1 and "int(e.modifiers())" in n1,
       "_NameLabel 单击信号携带修饰键（Ctrl/Shift）")
    ok("clicked = pyqtSignal(int)" in n2 and "int(e.modifiers())" in n2 and "dbl = pyqtSignal()" in n2,
       "_PicLabel 单击也带修饰键，双击放大保留")
    ok("tile_clicked = pyqtSignal(str, int)" in src, "LiveTile 新增 tile_clicked(token, modifiers) 信号")
    ok("self.pic.clicked.connect(" in src and "self.title.clicked.connect(" in src
       and "def mousePressEvent(self, e):" in src[src.index("class LiveTile(QFrame):"):src.index("class MonitorWall")],
       "画面 / 机器名 / 卡片空白三种单击都接入 tile_clicked")
    ok("def _on_tile_clicked(self, token, modifiers):" in src, "MonitorWall 新增 _on_tile_clicked 选择逻辑")
    fn = src[src.index("def _on_tile_clicked(self, token, modifiers):"):src.index("def selected(self):", src.index("def _on_tile_clicked"))]
    ok("modifiers & Qt.ControlModifier" in fn and "modifiers & Qt.ShiftModifier" in fn,
       "_on_tile_clicked 区分 Ctrl 与 Shift")
    ok("if self.selected() == [token]:" in fn and "self.set_selection([])" in fn
       and "self.set_selection([token])" in fn,
       "普通单击：仅选了它就取消，否则只选这一台")
    ok("order[min(a, b):max(a, b) + 1]" in fn, "Shift+单击：按网格顺序连选区间")
    ef = src[src.index("# ---- 空白点击取消勾选 / 鼠标拖动框选 ----"):src.index("# ---- 暂停 ----")]
    ok("self.set_selection([])" in ef and "self.select_all_visible()" not in ef,
       "eventFilter：点空白改为取消全部（不再调用 select_all_visible）")
    ok("self._band_add = bool(ev.modifiers() & Qt.ControlModifier)" in ef
       and "additive=additive" in ef,
       "空白拖动框选保留，Ctrl+拖动为追加")
    ok("def select_rect(self, rect, additive=False):" in src, "select_rect 支持 additive 追加参数")
    ok("单击只选这台（再点取消）；Ctrl+单击加选/减选；Shift+单击连选" in src,
       "卡片/机器名悬停提示写明新操作方式")
    ok("def select_all_visible(self):" in src and "def select_all(self, on=True):" in src
       and "def wall_invert(" in src,
       "全选/全不选/反选原有接口全部保留")

    bsh = open(os.path.join(ROOT, "build.sh"), encoding="utf-8").read()
    m = re.search(r'^VER="([^"]+)"', bsh, re.M)
    ver = m.group(1) if m else ""
    ok(bool(re.fullmatch(r"1\.0\.\d+", ver)) and ('VER="%s"' % ver) in bsh,
       "build.sh VER=%s（1.0.x 正式版本线，版本检查跟随当前版本）" % ver, ver)
    ok("verify_wallselect105.py" in bsh, "build.sh 自检段已接入 verify_wallselect105.py")
    ok(('def _read_app_ver(default="%s"):' % ver) in src
       and ('def _read_version(default="%s"):' % ver) in open(os.path.join(MGR, "server.py"), encoding="utf-8").read(),
       "manager/server 默认版本=%s" % ver)
    for tree, sub in (("client", "labprotect"), ("manager", "labprotect-manager")):
        vf = os.path.join(ROOT, "build", tree, "opt", sub, "VERSION")
        vv = open(vf, encoding="utf-8").read().strip() if os.path.isfile(vf) else ""
        ok(vv == ver, "打包树 %s VERSION=%s" % (tree, ver), vv)
        cc = open(os.path.join(ROOT, "build", tree, "DEBIAN", "control"), encoding="utf-8").read()
        ok(("Version: %s" % ver) in cc, "build/%s/DEBIAN/control Version=%s" % (tree, ver))
    if os.path.isfile(os.path.join(WIN, "VERSION")):
        wv = open(os.path.join(WIN, "VERSION"), encoding="utf-8").read().strip()
        ok(wv == ver, "Windows 客户端 VERSION 同步=%s" % ver, wv)
    md = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.md"), encoding="utf-8").read()
    ok(("**%s**" % ver) in md and "单击任意卡片" in md and "Ctrl+单击" in md and "取消全部勾选" in md,
       "使用手册已写明 1.0.5 新勾选操作方式")
    for hp in (os.path.join(DIST, "资料", "机房还原管理系统_使用手册.html"),
               os.path.join(ROOT, "build", "client", "opt", "labprotect", "assets", "help", "index.html"),
               os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager", "assets", "help", "index.html")):
        h = open(hp, encoding="utf-8").read() if os.path.isfile(hp) else ""
        ok(("<strong>%s</strong>" % ver) in h and "单击任意卡片" in h,
           "帮助/手册页同步：%s" % os.path.relpath(hp, ROOT))
    note = os.path.join(DIST, "资料", "1.0.5_监控视图勾选更顺手.md")
    nt = open(note, encoding="utf-8").read() if os.path.isfile(note) else ""
    ok("Ctrl + 单击" in nt and "Shift + 单击" in nt and "_on_tile_clicked" in nt,
       "发布说明 1.0.5 写明新交互清单与实现")


def part_dynamic():
    print("\n[2. 离屏真实主窗口：逐项演练新手势]")
    from PyQt5.QtCore import Qt, QPoint, QRect, QEvent
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QMessageBox, QInputDialog, QApplication
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.critical = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    QInputDialog.getText = staticmethod(lambda *a, **k: ("实验组", True))
    QInputDialog.getInt = staticmethod(lambda *a, **k: (4, True))

    import manager as m
    import shot_ui
    shot_ui.FAKE_GROUPS[:] = []
    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(1440, 900)
    win.show()
    for _ in range(8):
        app.processEvents()

    wall = win.wall
    holder = wall.holder
    tiles = list(wall.tiles.values())
    ok(len(tiles) == 12, "画面墙显示 12 台机器", len(tiles))

    def mclick(widget, typ, pos, button=Qt.LeftButton, buttons=None, modifiers=Qt.NoModifier):
        if buttons is None:
            buttons = Qt.LeftButton if typ == QEvent.MouseButtonPress else Qt.NoButton
        return QMouseEvent(typ, QPoint(pos), button, buttons, modifiers)

    def click_widget(w, pos, modifiers=Qt.NoModifier):
        QApplication.sendEvent(w, mclick(w, QEvent.MouseButtonPress, pos, Qt.LeftButton,
                                         Qt.LeftButton, modifiers))
        QApplication.sendEvent(w, mclick(w, QEvent.MouseButtonRelease, pos, Qt.LeftButton,
                                         Qt.NoButton, modifiers))
        app.processEvents()

    def click_pic(tile, modifiers=Qt.NoModifier):
        click_widget(tile.pic, tile.pic.rect().center(), modifiers)

    def blank_point():
        a, b = tiles[0].geometry(), tiles[1].geometry()
        if b.left() - a.right() >= 2:
            p = QPoint(a.right() + max(1, (b.left() - a.right()) // 2), a.center().y())
            if holder.childAt(p) is None:
                return p
        y = holder.height() - 6
        if y > 0 and holder.childAt(QPoint(6, y)) is None:
            return QPoint(6, y)
        return None

    wall.set_selection([])
    app.processEvents()
    ok(wall.selected() == [] and not win._checked, "初始：清空勾选")

    # 1) 单击卡片 = 只选这一台
    click_pic(tiles[2])
    ok(wall.selected() == [tiles[2].token] and win._checked == {tiles[2].token},
       "单击卡片：只选中这一台（不用先全不选）", sorted(wall.selected()))
    ok(win.selected_tokens() == [tiles[2].token], "selected_tokens 同步为这一台")

    # 2) 再点一次 = 取消
    click_pic(tiles[2])
    ok(wall.selected() == [] and not win._checked, "再次单击同一台：取消选中")

    # 3) 已有选中时单击另一台 = 只选新这台
    click_pic(tiles[2])
    click_pic(tiles[7])
    ok(wall.selected() == [tiles[7].token] and win._checked == {tiles[7].token},
       "已选一台后单击另一台：只选新这台（原选自动取消）", sorted(wall.selected()))

    # 4) Ctrl+单击 = 加选 / 减选
    click_pic(tiles[7], Qt.ControlModifier)
    ok(wall.selected() == [], "Ctrl+单击已选中的机器：减选")
    click_pic(tiles[2])
    click_pic(tiles[5], Qt.ControlModifier)
    click_pic(tiles[9], Qt.ControlModifier)
    want3 = {tiles[2].token, tiles[5].token, tiles[9].token}
    ok(set(wall.selected()) == want3 and win._checked == want3,
       "Ctrl+单击：连续加选到 3 台（不影响其它）", sorted(wall.selected()))

    # 5) Shift+单击 = 连选
    click_pic(tiles[1])
    click_pic(tiles[4], Qt.ShiftModifier)
    want_shift = {tiles[i].token for i in (1, 2, 3, 4)}
    ok(set(wall.selected()) == want_shift, "Shift+单击：从上次单击到当前连选 4 台",
       sorted(wall.selected()))
    ok(win._checked == want_shift, "Shift 连选同步到全局勾选集合")
    click_pic(tiles[0])
    click_pic(tiles[6], Qt.ShiftModifier)
    want_shift2 = {tiles[i].token for i in range(0, 7)}
    ok(set(wall.selected()) == want_shift2, "Shift+单击：反向连选同样支持（0~6 共 7 台）",
       len(wall.selected()))

    # 6) 单击机器名 = 只选这一台
    wall.set_selection([tiles[0].token, tiles[1].token])
    app.processEvents()
    click_widget(tiles[3].title, QPoint(2, 2))
    ok(wall.selected() == [tiles[3].token] and win._checked == {tiles[3].token},
       "单击机器名：只选这一台（其它取消）", sorted(wall.selected()))

    # 7) 单击卡片空白（底边）也生效
    wall.set_selection([tiles[0].token, tiles[1].token])
    app.processEvents()
    t = tiles[6]
    pt = QPoint(t.width() // 2, t.height() - 2)
    if t.childAt(pt) is None:
        click_widget(t, pt)
        ok(wall.selected() == [t.token] and win._checked == {t.token},
           "单击卡片边缘空白：同样只选这一台", sorted(wall.selected()))
    else:
        ok(False, "卡片底边未取到空白点")

    # 8) 小方框仍是独立开关
    wall.set_selection([tiles[0].token])
    app.processEvents()
    tiles[3].cb.setChecked(True)
    app.processEvents()
    ok(set(wall.selected()) == {tiles[0].token, tiles[3].token},
       "小方框：独立加选，不影响其它已选", sorted(wall.selected()))
    tiles[3].cb.setChecked(False)
    app.processEvents()
    ok(wall.selected() == [tiles[0].token], "小方框：独立减选")

    # 9) 点空白 = 取消全部勾选（不再是全选）
    wall.set_selection([tiles[0].token, tiles[1].token, tiles[2].token])
    app.processEvents()
    bp = blank_point()
    ok(bp is not None, "画面墙找到空白区域", bp)
    if bp is not None:
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonPress, bp))
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonRelease, bp))
        app.processEvents()
        ok(wall.selected() == [] and not win._checked,
           "点击空白处：取消全部勾选（不再误全选）", len(wall.selected()))

    # 10) 全选 / 全不选 / 反选按钮接口仍可用
    wall.select_all(True)
    app.processEvents()
    all_sel = set(wall._selectable_tiles().keys())
    ok(set(wall.selected()) == all_sel and len(all_sel) == 12,
       "全选：一次选中全部可勾选机器", len(wall.selected()))
    win.wall_invert()
    app.processEvents()
    ok(wall.selected() == [] and not win._checked, "反选：已全选时反选 → 全不选")
    wall.select_all(True)
    app.processEvents()
    wall.select_all(False)
    app.processEvents()
    ok(wall.selected() == [] and not win._checked, "全不选：清空")

    # 11) 空白拖动框选（替换）+ Ctrl 拖动追加
    a, b = tiles[1].geometry(), tiles[2].geometry()
    gap_x = a.right() + max(1, (b.left() - a.right()) // 2)
    start = QPoint(gap_x, a.center().y())
    end = QPoint(b.center().x(), b.center().y() + 10)
    if holder.childAt(start) is None:
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonPress, start))
        mid = QPoint(start.x() + (end.x() - start.x()) // 2, start.y())
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseMove, mid,
                                              Qt.NoButton, Qt.LeftButton))
        ok(wall._band is not None and wall._band.isVisible(), "拖动框选：蓝色矩形出现")
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseMove, end,
                                              Qt.NoButton, Qt.LeftButton))
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonRelease, end))
        app.processEvents()
        rect = QRect(start, end).normalized()
        exp = {tk for tk, tt in wall.tiles.items()
               if not tt.geometry().isEmpty() and tt.geometry().intersects(rect)}
        ok(set(wall.selected()) == exp and len(exp) >= 1,
           "拖动框选：只选中框内机器", (sorted(wall.selected()), sorted(exp)))
        ok(not wall._band.isVisible(), "松开后框选矩形隐藏")

        # Ctrl+拖动追加
        wall.set_selection([tiles[6].token])
        app.processEvents()
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonPress, start,
                                              Qt.LeftButton, Qt.LeftButton, Qt.ControlModifier))
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseMove, end,
                                              Qt.NoButton, Qt.LeftButton, Qt.ControlModifier))
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonRelease, end,
                                              Qt.LeftButton, Qt.NoButton, Qt.ControlModifier))
        app.processEvents()
        ok(set(wall.selected()) == (exp | {tiles[6].token}),
           "Ctrl+拖动框选：追加到已有勾选", sorted(wall.selected()))
    else:
        ok(False, "框选起点不在空白处", start)

    try:
        win.force_quit(confirm=False)
        app.processEvents()
    except Exception:
        pass


def main():
    print("1.0.5 监控视图勾选交互优化 自检", flush=True)
    part_static()
    part_dynamic()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
