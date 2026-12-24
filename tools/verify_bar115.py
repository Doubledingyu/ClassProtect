#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.115 自检：呼出菜单误击后能立刻改点其它菜单（学生端 + 教师端）。

现场：
  - 学生端：误点“消息”弹出给老师发消息窗口后，悬浮栏被应用级模态锁住，“交作业/老师文件”
    怎么点都没反应，只能先取消再重新呼出；
  - 教师端：点“文件收集”后同样被模态对话框锁住，“文件分发”等其它菜单点不了。
原因：悬浮栏菜单里的对话框用 exec_() 打开（默认应用级模态），阻塞同一进程的所有窗口输入。
修复：悬浮栏菜单打开的窗口统一改为非模态（show() + Qt.NonModal），悬浮栏保持展开可点；
      点另一个菜单时自动关掉上一个误开的窗口并打开新窗口；窗口关掉后给 4 秒宽限再自动收起。
"""
import json
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
_TMP = tempfile.mkdtemp(prefix="lp_bar115_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_PORT"] = "8618"
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")
os.environ["LABPROTECT_BAR_POS"] = os.path.join(_TMP, "bar_pos.json")
with open(os.environ["LABPROTECT_CONF"], "w", encoding="utf-8") as _f:
    json.dump({"server": "http://127.0.0.1:1", "room": "测试"}, _f)
with open(os.environ["LABPROTECT_TOKEN_FILE"], "w", encoding="utf-8") as _f:
    _f.write("tok115")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, BUILD_CLI)

import requests
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QApplication, QDialog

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


def pump(app, n=4):
    for _ in range(n):
        app.processEvents()
        time.sleep(0.01)


def part_static():
    print("\n[1. 静态检查]")
    sb_src = open(os.path.join(BUILD_CLI, "studentbar.py"), encoding="utf-8").read()
    mg_src = open(os.path.join(ROOT, "manager", "manager.py"), encoding="utf-8").read()
    ok("def _open_bar_dlg" in sb_src and "Qt.NonModal" in sb_src
       and "setModal(False)" in sb_src,
       "学生端悬浮栏窗口改非模态（_open_bar_dlg / Qt.NonModal / setModal(False)）")
    ok("def _close_bar_dlg" in sb_src and "_open_bar_dlg(FilesDialog(self))" in sb_src,
       "学生端点另一个菜单会关掉上一个误开的窗口（消息/老师文件可互切）")
    ok("if dlg.exec_()" not in sb_src.split("def on_message")[1].split("def on_submit")[0]
       and "FilesDialog(self).exec_()" not in sb_src,
       "学生端消息/老师文件不再用 exec_() 应用级模态阻塞")
    ok("def _track_dialog" in mg_src and "def _close_bar_dlgs" in mg_src
       and "def _dialog_busy" in mg_src,
       "教师端悬浮栏登记非模态窗口、切菜单时先关旧窗口、窗口开着时不收起")
    ok("def send_file(self, nonmodal=False)" in mg_src
       and "def collect_homework(self, nonmodal=False)" in mg_src
       and "def send_msg(self, nonmodal=False)" in mg_src
       and "def open_url(self, nonmodal=False)" in mg_src,
       "教师端 文件分发/文件收集/发消息/批量打开网页 支持 nonmodal=True 非模态打开")
    ok("self.win.collect_homework(nonmodal=True)" in mg_src
       and "self.win.send_file(nonmodal=True)" in mg_src
       and 'fn(nonmodal=True)' in mg_src,
       "教师端悬浮栏菜单调用都走 nonmodal=True")


def part_student(app):
    print("\n[2. 学生端：误击“消息”后不锁悬浮栏，立即可点“老师文件/举手”")
    import studentbar as sb
    sb.StudentBar.tick = lambda self: None
    bar = sb.StudentBar()
    bar.resume_from = None
    bar._msg_enabled = True
    bar.folded = True
    bar.show()
    bar.expand()
    pump(app)
    ok(bar.isVisible() and not bar.folded, "学生悬浮栏展开显示")

    # 误击“消息”按钮：真实按钮 click
    bar.b_msg.click()
    pump(app)
    d1 = getattr(bar, "_bar_dlg", None)
    ok(d1 is not None and type(d1).__name__ == "MsgDialog" and d1.isVisible(),
       "点「消息」弹出消息窗口", type(d1).__name__ if d1 else None)
    ok(QApplication.activeModalWidget() is None and d1.windowModality() == Qt.NonModal,
       "消息窗口是非模态（activeModalWidget 为空），不再锁住悬浮栏")
    ok(bar.isVisible() and not bar.folded and bar._ext_busy() is True,
       "消息窗口开着时悬浮栏保持展开且视为占用中（不会自动收起）")

    # 误击后直接点“老师文件”按钮（消息窗口仍开着）
    bar.b_files.click()
    pump(app)
    d2 = getattr(bar, "_bar_dlg", None)
    ok(d1 is not None and not d1.isVisible(),
       "点「老师文件」时自动关掉误开的「消息」窗口")
    ok(d2 is not None and type(d2).__name__ == "FilesDialog" and d2.isVisible(),
       "消息窗口未关也能立刻打开「老师文件」窗口", type(d2).__name__ if d2 else None)
    ok(QApplication.activeModalWidget() is None and d2.windowModality() == Qt.NonModal,
       "「老师文件」窗口同样非模态，悬浮栏仍可操作")

    # 窗口开着时鼠标移走也不会自动收起（按钮一直可点）
    bar._modal_grace_until = 0.0
    orig_cursor = sb.QCursor
    try:
        class _FC(object):
            @staticmethod
            def pos():
                return QPoint(40, 700)
        sb.QCursor = _FC
        bar._leave_timer.stop()
        bar._auto_fold()
        pump(app)
        ok(not bar.folded, "老师文件窗口开着时鼠标移走，悬浮栏不收起（其它菜单一直可点）")

        # 再点“举手”：会关掉老师文件窗口，立即正常举手（用假接口，不走真网络）
        orig_post = requests.post
        sent = {}

        class _Resp(object):
            status_code = 200
            text = '{"ok": true}'

        def fake_post(url, **kw):
            sent["url"] = url
            sent["json"] = kw.get("json")
            return _Resp()

        requests.post = fake_post
        try:
            bar.b_files.click()  # 先确保有一个打开的窗口
            pump(app)
            d3 = getattr(bar, "_bar_dlg", None)
            bar.b_hand.click()
            pump(app)
        finally:
            requests.post = orig_post
        ok(d3 is not None and not d3.isVisible() and getattr(bar, "_bar_dlg", None) is None,
           "点「举手」时关掉误开的窗口，不再卡住")
        ok("/api/handup" in sent.get("url", "") and bar.b_hand.text() == "已举手",
           "误击窗口开着时点「举手」照常生效", bar.b_hand.text())
        ok(bar._modal_grace_until - time.time() > 3.0,
           "窗口关掉后进入约 4 秒宽限（可继续改点其它菜单）",
           "%.2fs" % (bar._modal_grace_until - time.time()))

        # 再开一次老师文件并正常关闭：清引用 + 4 秒宽限
        bar.on_files()
        pump(app)
        d4 = getattr(bar, "_bar_dlg", None)
        ok(d4 is not None and d4.isVisible(), "重新打开「老师文件」正常")
        d4.reject()
        pump(app)
        ok(getattr(bar, "_bar_dlg", None) is None and not bar._ext_busy()
           and bar._modal_grace_until - time.time() > 3.0,
           "关闭老师文件窗口后解除占用并给 4 秒宽限")
        bar._modal_grace_until = time.time() - 0.1
        bar._auto_fold()
        ok(bar.folded is True, "宽限期结束且鼠标不在栏上才自动收起")
    finally:
        sb.QCursor = orig_cursor
        try:
            bar._close_bar_dlg()
            bar.close()
        except Exception:
            pass


def part_teacher(app):
    print("\n[3. 教师端：点「文件收集」后可立刻改点「文件分发/发送消息/批量打开网页」")
    import manager as m
    import shot_ui
    m.MainWindow.api = shot_ui.fake_api
    m._SESSION_ENDING = False
    m._MAIN_WIN = None
    win = m.MainWindow()
    win._checked = {"t1"}
    win.show()
    pump(app, 6)
    tb = getattr(win, "teacher_bar", None)
    if tb is None:
        tb = m.TeacherBar(win)
        win.teacher_bar = tb
    tb._closing = False
    tb.show()
    tb.folded = False
    tb._apply_fold()
    pump(app)
    ok(tb.isVisible() and not tb.folded, "教师悬浮栏展开显示")

    # 真实按钮：点「文件收集」
    t0 = time.time()
    tb.b_coll.click()
    dt = time.time() - t0
    pump(app)
    ok(dt < 1.0, "点「文件收集」立即返回（非阻塞，不再进入 exec_ 模态循环）",
       "%.0fms" % (dt * 1000))
    d1 = (tb._bar_dlgs or [None])[-1]
    ok(d1 is not None and d1.isVisible() and d1.windowTitle() == "收取学生作业",
       "文件收集窗口正常打开", d1.windowTitle() if d1 else None)
    ok(QApplication.activeModalWidget() is None and d1.windowModality() == Qt.NonModal,
       "文件收集窗口为非模态（activeModalWidget 为空），悬浮栏不被锁")
    ok(tb._dialog_busy() is True and not tb.folded,
       "文件收集窗口开着时悬浮栏保持展开、仍可点其它菜单")

    # 鼠标移走也不收起
    tb._modal_grace_until = 0.0
    orig_cursor = m.QCursor
    try:
        class _FC(object):
            @staticmethod
            def pos():
                return QPoint(30, 600)
        m.QCursor = _FC
        tb._leave_timer.stop()
        tb._auto_fold()
        pump(app)
        ok(not tb.folded, "文件收集窗口开着时鼠标移走，教师悬浮栏不收起")

        # 直接点「文件分发」：关闭文件收集窗口 + 打开分发/上传窗口
        tb.b_dist.click()
        pump(app)
        ok(not d1.isVisible(), "点「文件分发」时自动关掉误开的「文件收集」窗口")
        d2 = (tb._bar_dlgs or [None])[-1]
        ok(d2 is not None and d2.isVisible()
           and d2.windowTitle() in ("文件分发", "上传分发文件"),
           "文件收集窗口未关也能立刻打开「文件分发」", d2.windowTitle() if d2 else None)
        ok(QApplication.activeModalWidget() is None,
           "文件分发窗口同样非模态，activeModalWidget 为空")

        # 远程菜单里的「发送消息…」→「批量打开网页…」互切
        tb._after_menu("send_msg")
        pump(app)
        d3 = (tb._bar_dlgs or [None])[-1]
        ok(d2 is not None and not d2.isVisible()
           and d3 is not None and d3.isVisible()
           and type(d3).__name__ == "MessageDialog",
           "点「发送消息…」关掉上一个窗口并打开消息编辑窗（非模态）",
           type(d3).__name__ if d3 else None)
        ok(QApplication.activeModalWidget() is None,
           "发送消息窗口非模态，悬浮栏仍可点")
        tb._after_menu("open_url")
        pump(app)
        d4 = (tb._bar_dlgs or [None])[-1]
        ok(d3 is not None and not d3.isVisible()
           and d4 is not None and d4.isVisible()
           and type(d4).__name__ == "UrlLibraryDialog",
           "消息窗口开着时直接改点「批量打开网页…」：旧窗关闭、新窗打开",
           type(d4).__name__ if d4 else None)
        ok(QApplication.activeModalWidget() is None,
           "网址收藏窗口非模态，悬浮栏仍可点")

        # 关闭全部窗口后：解除占用 + 4 秒宽限，之后才自动收起
        tb._close_bar_dlgs()
        pump(app)
        ok(not tb._dialog_busy() and tb._modal_grace_until - time.time() > 3.0,
           "关掉悬浮栏窗口后解除占用并进入约 4 秒宽限",
           "%.2fs" % (tb._modal_grace_until - time.time()))
        tb._auto_fold()
        ok(not tb.folded, "宽限期内教师悬浮栏不收起（能继续改点其它菜单）")
        tb._modal_grace_until = time.time() - 0.1
        tb._auto_fold()
        ok(tb.folded is True, "宽限期结束且鼠标不在栏上才自动收起")
    finally:
        m.QCursor = orig_cursor
        try:
            tb._close_bar_dlgs()
            tb._closing = True
            tb.close()
        except Exception:
            pass
        try:
            win._allow_close = True
            win.close()
        except Exception:
            pass
        pump(app)


def main():
    app = QApplication.instance() or QApplication(sys.argv[:1])
    try:
        part_static()
        part_student(app)
        part_teacher(app)
    finally:
        try:
            app.processEvents()
        except Exception:
            pass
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
