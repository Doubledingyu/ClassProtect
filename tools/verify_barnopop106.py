#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.6 自检：主窗口收起到顶部悬浮条后，点悬浮条命令不再把主界面弹出来。

现场：老师点主窗口关闭（收起到屏幕顶部悬浮条）后，鼠标移到顶部悬浮条点
“文件分发 / 文件收集 / 远程命令 → 键鼠同步…”等任意命令，管理端主窗口又
整屏弹出来，挡住正在操作的界面；每点一次弹一次，很干扰。

根因：TeacherBar.on_send_file / on_collect_homework / _after_menu 在调用功能
之前都先调了 self._ensure_main()（showMaximized + raise + activateWindow），
把主窗口强行拉起；展开状态点名称/已选台数/空白处也会 _ensure_main()。

1.0.6 修复：
  - on_send_file / on_collect_homework / _after_menu 不再调用 _ensure_main()：
    主窗口收起时只执行命令、弹该命令自己的窗口；
  - 新增 _main_shown() / _present_bar_dialog(d)：主窗口隐藏时，把悬浮栏打开的
    非模态对话框从隐藏的主窗口分离（setParent(None, Qt.Window)）并重新 show
    到最前，保证看得见、可操作；
  - 展开状态点名称/已选台数/空白处不再弹主窗口（误触也不弹）；
  - 只有「返回监控视图」、顶部收起后的细黑条、右键菜单「打开主窗口」会调出主窗口；
  - 主窗口本来就显示时行为不变。
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_barnopop106")
os.environ.setdefault("LABPROTECT_PORT", "8619")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
MGR_TREE = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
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
    print("\n[1. 静态检查：命令入口不再 _ensure_main / 对话框独立呈现 / 版本同步]")
    src = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    bsrc = open(os.path.join(MGR_TREE, "manager.py"), encoding="utf-8").read()
    ok(src == bsrc, "manager/manager.py 与打包树一致")
    tb = src[src.index("class TeacherBar(QWidget):"):src.index("class MainWindow(QMainWindow):")]
    for label, name, end in (("on_send_file", "    def on_send_file(self):", "    def on_collect_homework(self):"),
                             ("on_collect_homework", "    def on_collect_homework(self):", "    def build_exam_menu(self):"),
                             ("_after_menu", "    def _after_menu(self, fn_name):", "    def _popup(self, menu, btn):")):
        seg = tb[tb.index(name):tb.index(end)]
        ok("self._ensure_main()" not in seg, "%s 不再调用 _ensure_main()" % label)
    rm = tb[tb.index("    def on_return_monitor(self):"):tb.index("    def on_send_file(self):")]
    ok("self._ensure_main()" in rm, "「返回监控视图」保留调起主窗口（唯一主动弹出入口）")
    ok("def _main_shown(self):" in tb and "def _present_bar_dialog(self, d):" in tb,
       "新增 _main_shown() / _present_bar_dialog() 辅助")
    ok("d.setParent(None, Qt.Window)" in tb and "d.setWindowFlag(Qt.Window, True)" in tb,
       "主窗口收起时非模态窗口分离成独立顶层窗口")
    ok("self._track_dialog(self._present_bar_dialog(dlg))" in tb,
       "文件分发/文件收集/发消息/打开网页的对话框都走 _present_bar_dialog")
    ev = tb[tb.index("    def eventFilter(self, obj, ev):"):tb.index("    def _apply_fold(self):")]
    ok("self._ensure_main()" not in ev, "展开状态点名称/台数/空白处不再 _ensure_main（误触不弹主窗口）")
    ok("def on_tab_clicked(self):" in tb and "self._ensure_main()" in tb[tb.index("    def on_tab_clicked(self):"):tb.index("    def _bar_menu(self):")],
       "点顶部收起后的细黑条仍可重新打开主窗口")
    ok('m.addAction("打开主窗口", self._ensure_main)' in tb, "悬浮条右键菜单保留「打开主窗口」")

    bsh = open(os.path.join(ROOT, "build.sh"), encoding="utf-8").read()
    import re as _re
    _m = _re.search(r'^VER="([^"]+)"', bsh, _re.M)
    ver = _m.group(1) if _m else ""
    ok(bool(_re.fullmatch(r"1\.0\.\d+", ver)) and ('VER="%s"' % ver) in bsh,
       "build.sh VER=%s（1.0.x 正式版本线）" % ver)
    ok("verify_barnopop106.py" in bsh, "build.sh 自检段已接入 verify_barnopop106.py")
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
    ok(("**%s**" % ver) in md and "不会再把主窗口弹出来" in md,
       "使用手册写明 1.0.6 且说明悬浮条命令不再弹主窗口")
    for hp in (os.path.join(DIST, "资料", "机房还原管理系统_使用手册.html"),
               os.path.join(ROOT, "build", "client", "opt", "labprotect", "assets", "help", "index.html"),
               os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager", "assets", "help", "index.html")):
        h = open(hp, encoding="utf-8").read() if os.path.isfile(hp) else ""
        ok(("<strong>%s</strong>" % ver) in h and "不会再把主窗口弹出来" in h,
           "帮助/手册页同步：%s" % os.path.relpath(hp, ROOT))
    note = os.path.join(DIST, "资料", "1.0.6_悬浮栏命令不再弹出主窗口.md")
    nt = open(note, encoding="utf-8").read() if os.path.isfile(note) else ""
    ok("_ensure_main" in nt and "_present_bar_dialog" in nt and "返回监控视图" in nt,
       "发布说明 1.0.6 写明根因与修复")


def part_dynamic():
    print("\n[2. 离屏真实主窗口：收起到悬浮条后逐项点命令，主窗口都不弹]")
    from PyQt5.QtWidgets import QApplication, QMessageBox, QInputDialog
    msgs = []

    def _ask(*a, **k):
        msgs.append(a)
        return QMessageBox.Yes

    def _note(*a, **k):
        msgs.append(a)
        return QMessageBox.Ok

    QMessageBox.warning = staticmethod(_note)
    QMessageBox.information = staticmethod(_note)
    QMessageBox.critical = staticmethod(_note)
    QMessageBox.question = staticmethod(_ask)
    QInputDialog.getText = staticmethod(lambda *a, **k: ("", True))
    QInputDialog.getInt = staticmethod(lambda *a, **k: (4, True))

    import manager as m
    import shot_ui

    m.MainWindow.api = shot_ui.fake_api
    m._SESSION_ENDING = False
    m._MAIN_WIN = None
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(1280, 820)
    win._checked = {"t1"}
    win.show()

    def pump(sec=0.1):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    pump(0.8)
    win.refresh()
    pump(0.2)
    ok(win.isVisible(), "准备：主窗口正常显示")
    ok(getattr(win, "teacher_bar", None) is not None and win.teacher_bar.isVisible(),
       "准备：顶部悬浮条已启动")

    # 点窗口关闭 → 收起到悬浮条
    win.close()
    pump(0.3)
    ok(not win.isVisible(), "点关闭后主窗口收起（隐藏）")
    ok(win.teacher_bar is not None and win.teacher_bar.isVisible(), "悬浮条保留在桌面上")
    tb = win.teacher_bar
    tb._closing = False
    tb.show()
    tb.folded = False
    tb._apply_fold()
    pump(0.1)
    ok(tb.isVisible() and not tb.folded, "准备：悬浮条展开可点命令")

    # 1) 点「文件分发」
    tb.b_dist.click()
    pump(0.15)
    d1 = (tb._bar_dlgs or [None])[-1]
    ok(not win.isVisible(), "点「文件分发」：主窗口保持收起（不再弹主界面）")
    ok(d1 is not None and d1.isVisible(), "文件分发窗口正常打开")
    ok(d1 is not None and d1.parent() is None,
       "主窗口收起时文件分发窗口独立成顶层窗口（不挂在隐藏的主窗口下）", d1.parent() if d1 else None)
    if d1 is not None:
        d1.reject()
    pump(0.15)

    # 2) 点「文件收集」
    tb.b_coll.click()
    pump(0.15)
    d2 = (tb._bar_dlgs or [None])[-1]
    ok(not win.isVisible(), "点「文件收集」：主窗口保持收起")
    ok(d2 is not None and d2.isVisible() and d2.windowTitle() == "收取学生作业",
       "文件收集窗口正常打开", d2.windowTitle() if d2 else None)
    ok(d2 is not None and d2.parent() is None, "文件收集窗口独立成顶层窗口")
    if d2 is not None:
        d2.reject()
    pump(0.15)

    # 3) 远程命令 → 发送消息…
    tb._after_menu("send_msg")
    pump(0.15)
    d3 = (tb._bar_dlgs or [None])[-1]
    ok(not win.isVisible(), "远程命令→发送消息：主窗口保持收起")
    ok(d3 is not None and d3.isVisible() and type(d3).__name__ == "MessageDialog",
       "消息编辑窗口正常打开", type(d3).__name__ if d3 else None)
    ok(d3 is not None and d3.parent() is None, "消息窗口独立成顶层窗口")

    # 4) 远程命令 → 批量打开网页…（同时关掉上一个悬浮栏窗口）
    tb._after_menu("open_url")
    pump(0.15)
    d4 = (tb._bar_dlgs or [None])[-1]
    ok(not win.isVisible(), "远程命令→批量打开网页：主窗口保持收起")
    ok(d4 is not None and d4.isVisible() and type(d4).__name__ == "UrlLibraryDialog",
       "网址收藏窗口正常打开", type(d4).__name__ if d4 else None)
    ok(d3 is not None and not d3.isVisible(), "切到打开网页时上一个消息窗口已关闭")
    if d4 is not None:
        d4.reject()
    pump(0.15)

    # 5) 无弹窗的纯命令：结束键鼠同步 / 锁屏 / 批量关机
    for fn_name, label in (("end_key_sync", "结束键鼠同步"),
                           ("lock_sel", "锁屏"),
                           ("do_shutdown", "批量关机")):
        n_msgs = len(msgs)
        tb._after_menu(fn_name)
        pump(0.15)
        ok(not win.isVisible(), "远程命令→%s：主窗口保持收起" % label)
    ok(not win.isVisible(), "连续执行多项命令后主窗口仍未弹出")

    # 6) 展开状态下点悬浮条名称/已选台数/空白：不再误弹主窗口
    from PyQt5.QtCore import Qt, QPoint, QEvent
    from PyQt5.QtGui import QMouseEvent

    def raw_click(w, pos):
        QApplication.sendEvent(w, QMouseEvent(QEvent.MouseButtonPress, QPoint(pos),
                                              Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        QApplication.sendEvent(w, QMouseEvent(QEvent.MouseButtonRelease, QPoint(pos),
                                              Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        pump(0.08)

    raw_click(tb.name, tb.name.rect().center())
    ok(not win.isVisible(), "点悬浮条机器名/标题：不弹主窗口（1.0.6）")
    raw_click(tb.sel_lb, tb.sel_lb.rect().center())
    ok(not win.isVisible(), "点“已选 N 台”：不弹主窗口")
    raw_click(tb.body, QPoint(1, tb.body.height() // 2))
    ok(not win.isVisible(), "点悬浮条空白处：不弹主窗口")

    # 7) 只有明确入口才打开主窗口：返回监控视图 / 细黑条 / 右键菜单打开主窗口
    tb.on_return_monitor()
    pump(0.3)
    ok(win.isVisible() and win.isMaximized(), "「返回监控视图」：打开主窗口并最大化铺满")
    ok(tb.folded, "悬浮条同时自动收起成细黑条")

    win.close()
    pump(0.3)
    ok(not win.isVisible(), "再次关闭：主窗口收起")
    tb2 = win.teacher_bar
    tb2._closing = False
    tb2.collapse()
    pump(0.1)
    ok(tb2.folded and tb2.tab.isVisible(), "悬浮条收起成顶部细黑条")
    tb2.tab.click()
    pump(0.3)
    ok(win.isVisible() and win.isMaximized(), "点顶部细黑条：重新打开主窗口")

    win.close()
    pump(0.3)
    if win.teacher_bar is not None:
        win.teacher_bar._ensure_main()
        pump(0.25)
        ok(win.isVisible() and win.isMaximized(), "右键菜单「打开主窗口」（_ensure_main）：仍可调起主窗口")
    else:
        ok(False, "关闭后未找到 teacher_bar")

    # 8) 主窗口本来就显示时：点命令照常（不回归）
    if not win.isVisible():
        win.show()
        pump(0.2)
    tb3 = win.teacher_bar
    if tb3 is not None:
        tb3._closing = False
        tb3.show()
        tb3.folded = False
        tb3._apply_fold()
        pump(0.1)
        tb3._after_menu("send_msg")
        pump(0.15)
        d5 = (tb3._bar_dlgs or [None])[-1]
        ok(win.isVisible() and d5 is not None and d5.isVisible(),
           "主窗口显示时点「发送消息…」照常打开窗口（行为不变）")
        if d5 is not None:
            d5.reject()
        pump(0.15)
    try:
        win.force_quit(confirm=False)
        pump(0.2)
    except Exception:
        pass


def main():
    print("1.0.6 悬浮栏命令不再弹出主窗口 自检", flush=True)
    part_static()
    part_dynamic()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
