#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.105 界面与交互修复自检（离屏 Qt，真实控件/事件）。

覆盖四件事：
  1. 学生悬浮栏：收起为 200×6 细黑条、鼠标移上去向下展开；
  2. 弹窗关闭后的宽限期：取消“消息”后 4 秒内悬浮栏不收起，能继续点“交作业/老师文件”；
     教师端顶部工具栏同样处理（文件收集/文件分发取消后可继续点）；
  3. 教师机关机/重启/注销不受阻：XSMP 会话结束（commitDataRequest / isSavingSession）
     时主窗口和悬浮栏都放行关闭，不再“收回到悬浮条”取消系统操作；
  4. 图标不再是 python 默认图标：统一使用 ≤128px 的 PNG（256/512 在 Qt xcb 下
     _NET_WM_ICON 会写空），所有客户端窗口/弹窗与教师端窗口都设置了图标。
"""
import json
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
_TMP = tempfile.mkdtemp(prefix="lp_uifix105_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_PORT"] = "8617"
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")
os.environ["LABPROTECT_BAR_POS"] = os.path.join(_TMP, "bar_pos.json")
with open(os.environ["LABPROTECT_CONF"], "w", encoding="utf-8") as _f:
    json.dump({"server": "http://127.0.0.1:1", "room": "测试"}, _f)
with open(os.environ["LABPROTECT_TOKEN_FILE"], "w", encoding="utf-8") as _f:
    _f.write("tok105")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, BUILD_CLI)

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
    from PyQt5.QtCore import QPoint, QRect, Qt
    from PyQt5.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

    # 避免测试时弹真实消息框
    for _n in ("information", "warning", "critical"):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    import manager as m
    import shot_ui
    import fontsetup
    import studentbar as sb

    # 学生悬浮栏的周期 tick 会请求测试端口 1，测试里不需要
    sb.StudentBar.tick = lambda self: None

    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")

    # ---------- 4. 图标 ----------
    print("== 4. 窗口图标（不再是 python 默认图标） ==")
    mg_src = open(os.path.join(ROOT, "manager", "manager.py"), encoding="utf-8").read()
    ip = fontsetup.icon_path()
    ok(bool(ip) and os.path.isfile(ip), "fontsetup.icon_path 找到图标文件", ip)
    ok(os.path.basename(ip) in ("labprotect-128.png", "labprotect-64.png",
                                "labprotect-48.png", "labprotect-32.png",
                                "labprotect-16.png"),
       "优先选用 ≤128px 图标（256/512 在 Qt xcb 下 _NET_WM_ICON 会写空）",
       os.path.basename(ip))
    src = open(os.path.join(BUILD_CLI, "fontsetup.py"), encoding="utf-8").read()
    ok(src.index("labprotect-128.png") < src.index("labprotect-256.png"),
       "fontsetup 候选顺序：128 在 256 之前")
    ic = fontsetup.app_icon()
    ok((not ic.isNull()) and all(s.width() <= 128 for s in ic.availableSizes()),
       "fontsetup.app_icon 非空且尺寸 ≤128",
       [(s.width(), s.height()) for s in ic.availableSizes()])

    # 管理端窗口图标（128，而非 512 的 labprotect.png）
    mp = m._window_icon_path()
    from PyQt5.QtGui import QIcon
    mic = QIcon(mp)
    ok(os.path.isfile(mp) and (not mic.isNull())
       and all(s.width() <= 128 for s in mic.availableSizes())
       and "128" in mp,
       "管理端窗口图标选用 128 尺寸（不是 512 大图）", mp)
    ok('os.path.join(APP_DIR, "assets", "icons", "labprotect-128.png")' in mg_src,
       "管理端窗口图标优先用 /opt/labprotect-manager/assets/icons/labprotect-128.png")

    # 所有会建 Qt 窗口的客户端脚本都调用了 fontsetup.apply（统一图标/字体）
    missing_icon = []
    for fn in sorted(os.listdir(BUILD_CLI)):
        if not fn.endswith(".py"):
            continue
        p = os.path.join(BUILD_CLI, fn)
        try:
            t = open(p, encoding="utf-8").read()
        except Exception:
            continue
        if "QApplication(" not in t or fn == "agent.py":
            continue
        if "fontsetup.apply" not in t:
            missing_icon.append(fn)
    ok(not missing_icon, "所有客户端 Qt 窗口入口都调用 fontsetup.apply", missing_icon or "全部覆盖")

    # 学生端弹窗显式设置图标（不依赖继承）
    sb_src = open(os.path.join(BUILD_CLI, "studentbar.py"), encoding="utf-8").read()
    ok("_set_window_icon(self)" in sb_src and sb_src.count("_set_window_icon(self)") >= 3,
       "studentbar 主栏 + MsgDialog + FilesDialog 都显式设置窗口图标")
    ok("app.setWindowIcon(QIcon(_icp))" in mg_src and "_icp = _window_icon_path()" in mg_src,
       "管理端启动时用 ≤128 图标设置应用图标")
    ok("QIcon(_ip)" in mg_src and "_ip = _window_icon_path()" in mg_src,
       "教师端顶部悬浮栏也用 ≤128 图标")

    # ---------- 1. 细黑条 + 悬停展开 ----------
    print("== 1. 学生悬浮栏：细黑条 + 悬停展开 ==")
    bar = sb.StudentBar()
    bar.resume_from = None
    bar.show()
    app.processEvents()
    tab = bar.tab
    ok(tab.text() == "", "收起状态的小柄不再显示文字", repr(tab.text()))
    ok(tab.height() <= 8 and tab.width() == 66,
       "收起状态是一条很窄的黑条（宽 66px ≈ 原来 200 的 1/3）", "%dx%d" % (tab.width(), tab.height()))
    ok('self.tab.setFixedSize(66, 6)' in sb_src,
       "学生端黑条固定尺寸为 66×6（约原来 1/3 宽）")
    ok("整屏 geometry" in sb_src
       and "scr = QApplication.primaryScreen().availableGeometry()\n            self.adjustSize()" not in sb_src,
       "学生端黑条/工具栏按整屏 geometry 定位（屏幕顶边 y=0，紧贴屏幕边缘不被面板顶下去）")
    ok("font-size" not in sb.BAR_QSS.split("QPushButton#barTab")[1].split("}")[0],
       "黑条样式不再带大字号/大内边距")
    _sb_tab_qss = sb.BAR_QSS.split("QPushButton#barTab")[1].split("}")[0]
    ok(all(x in _sb_tab_qss for x in ("min-width: 66px", "max-width: 66px",
                                      "min-height: 6px", "max-height: 6px",
                                      "border-top-left-radius: 0px",
                                      "border-top-right-radius: 0px")),
       "学生端黑条样式显式锁定 66×6、上角直角、仅下方圆角（3.1.110 样式）")
    ok((not bar.windowIcon().isNull()) and
       all(s.width() <= 128 for s in bar.windowIcon().availableSizes()),
       "悬浮栏窗口本身带 labprotect 图标",
       [(s.width(), s.height()) for s in bar.windowIcon().availableSizes()])

    # 用可控的“鼠标位置”驱动真实 _poll_cursor / _hover_expand
    class _FakeCursor(object):
        p = QPoint(960, 500)
        @staticmethod
        def pos():
            return _FakeCursor.p
    _orig_cursor = sb.QCursor
    sb.QCursor = _FakeCursor
    try:
        bar.folded = True
        bar._apply_fold()
        app.processEvents()
        g = tab.geometry()
        # 黑条本体中心
        _FakeCursor.p = QPoint(bar.x() + g.x() + g.width() // 2,
                               bar.y() + g.y() + 3)
        ok(bar._hover_kind(_FakeCursor.pos()) == "tab", "鼠标压在黑条上识别为呼出热区")
        ok(bar._hover_kind(QPoint(bar.x() + g.x() + g.width() // 2,
                                   bar.y() + g.y() + g.height() + 9)) == "tab",
           "黑条下方 12px 内仍算呼出热区（更好点中）")
        ok(bar._hover_kind(QPoint(bar.x() + g.x() + g.width() // 2, 300)) == "",
           "远离黑条不误触发")
        bar._hover_inside = False
        bar._hover_quiet_until = 0.0
        bar._poll_cursor()
        ok(bar._expand_timer.isActive() and bar._expand_timer.interval() <= 250,
           "悬停黑条后启动短延迟展开", "%dms" % bar._expand_timer.interval())
        bar._hover_expand()
        ok(bar.folded is False, "悬停延迟到后向下展开整条工具栏")

        # 移开后自动收起
        bar.folded = False
        _FakeCursor.p = QPoint(30, 600)
        bar._leave_timer.stop()
        bar._poll_cursor()
        ok(bar._leave_timer.isActive(), "鼠标离开悬浮栏后启动收起计时")
        bar._auto_fold()
        ok(bar.folded is True and tab.height() <= 8, "鼠标不在悬浮栏上时向上收成细黑条")

        # ---------- 2. 弹窗取消后的宽限期 ----------
        print("== 2. 弹窗关闭后宽限期（可继续点其它按钮） ==")
        bar.folded = False
        bar._apply_fold()
        bar.move(0, 0)
        bar._modal_seen = False
        bar._modal_grace_until = 0.0
        bar._leave_timer.stop()
        _FakeCursor.p = QPoint(30, 600)   # 鼠标在对话框原来所在的位置，不在悬浮栏上

        # 模拟弹出一个真正的模态对话框
        dlg = QDialog(bar)
        dlg.setModal(True)
        dlg.show()
        app.processEvents()
        ok(QApplication.activeModalWidget() is dlg, "模态对话框已弹出")
        bar._poll_cursor()
        ok(bar._modal_seen is True and not bar._leave_timer.isActive(),
           "弹窗期间标记弹窗中、停止收起计时")
        # 关闭对话框（相当于点“取消”）
        dlg.reject()
        app.processEvents()
        ok(QApplication.activeModalWidget() is None, "对话框已关闭")
        bar._poll_cursor()
        ok(bar._modal_seen is False
           and bar._modal_grace_until - time.time() > 3.0,
           "取消弹窗后进入约 4 秒宽限期", "%.2fs" % (bar._modal_grace_until - time.time()))
        bar._auto_fold()
        ok(bar.folded is False, "宽限期内即使鼠标不在悬浮栏上也不会收起（可继续点交作业/其它按钮）")
        ok(bar.b_sub.isEnabled() or bool(bar.token),
           "取消消息后「交作业」按钮仍可点")
        # 宽限期过后才恢复自动收起
        bar._modal_grace_until = time.time() - 0.1
        bar._auto_fold()
        ok(bar.folded is True, "宽限期结束后鼠标仍不在栏上才自动收起")

        # “交作业”独立进程窗口打开期间也不能收起
        class _FakeProc(object):
            def __init__(self, rc=None):
                self.rc = rc
            def poll(self):
                return self.rc
        bar.folded = False
        bar._apply_fold()
        bar._modal_grace_until = time.time() - 1
        bar._submit_proc = _FakeProc(None)
        ok(bar._ext_busy() is True, "「交作业」对话框进程运行中视为弹窗进行中")
        bar._auto_fold()
        ok(bar.folded is False, "交作业窗口开着时不收起悬浮栏")
        bar._submit_proc = _FakeProc(0)
        ok(bar._ext_busy() is False, "交作业窗口关闭后解除占用")
        bar._modal_seen = True
        bar._poll_cursor()
        ok(bar._modal_grace_until > time.time() + 3.0,
           "交作业窗口关闭后同样进入宽限期")
    finally:
        sb.QCursor = _orig_cursor

    # 真实弹一次 MsgDialog，确认图标已设置、非模态不锁悬浮栏、取消后给宽限
    print("== 4b. 给老师发消息弹窗图标与取消 ==")
    bar.on_message()
    _app_ev = QApplication.processEvents
    _app_ev()
    md = getattr(bar, "_bar_dlg", None)
    ok(md is not None and type(md).__name__ == "MsgDialog" and md.isVisible(),
       "「给老师发消息」弹窗能正常打开（非模态，不锁悬浮栏）", type(md).__name__ if md else None)
    ok(QApplication.activeModalWidget() is None,
       "消息弹窗不再用应用级模态（悬浮栏按钮仍可点击）")
    ok(md is not None and (not md.windowIcon().isNull())
       and all(s.width() <= 128 for s in md.windowIcon().availableSizes()),
       "「给老师发消息」弹窗带 labprotect 图标（非 python 默认图标）",
       [(s.width(), s.height()) for s in md.windowIcon().availableSizes()] if md else [])
    if md is not None:
        md.reject()
        app.processEvents()
    ok(bar._submit_proc is None and getattr(bar, "_bar_dlg", None) is None,
       "取消弹窗后没有卡在模态状态")
    ok(bar._modal_grace_until - time.time() > 3.0,
       "「给老师发消息」取消后立即进入 4 秒宽限（不用等下一次轮询）",
       "%.2fs" % (bar._modal_grace_until - time.time()))
    _msg_body = sb_src.split("def on_message")[1].split("def on_submit")[0]
    ok("def _open_bar_dlg" in sb_src and "_open_bar_dlg(dlg, _send)" in _msg_body
       and "if dlg.exec_()" not in _msg_body
       and "_open_bar_dlg(FilesDialog(self))" in sb_src,
       "on_message/on_files 走非模态 _open_bar_dlg，不再 exec_() 卡住悬浮栏")

    # ---------- 3. 教师端：关机/重启/注销不被 manager.py 取消 ----------
    print("== 3. 教师机关机/重启/注销不被阻断 ==")
    m.MainWindow.api = shot_ui.fake_api
    m._SESSION_ENDING = False
    m._MAIN_WIN = None
    win = m.MainWindow()
    win.show()
    for _ in range(5):
        app.processEvents()

    # 普通点关闭：仍然收回到顶部悬浮条（保留原有功能）
    win._allow_close = False
    ok(win.close() is False or not win.isVisible() or getattr(win, "teacher_bar", None) is not None,
       "普通关闭仍然走“收起到悬浮条”")
    ok(getattr(win, "teacher_bar", None) is not None,
       "普通关闭后顶部悬浮条已创建")
    tb = win.teacher_bar
    ok(tb is not None and not tb.windowIcon().isNull(),
       "教师端顶部悬浮条带 labprotect 图标")

    # 普通情况下 TeacherBar 仍防误关
    if not tb.isVisible():
        tb.show()
        app.processEvents()
    tb._closing = False
    m._SESSION_ENDING = False
    tb.close()
    app.processEvents()
    ok(tb.isVisible(), "普通点关闭：教师端悬浮条仍防误关")

    # 系统关机/注销（XSMP）：_session_ending() 为真，主窗口放行关闭
    win.show()
    app.processEvents()
    win._allow_close = False
    m._SESSION_ENDING = True
    ok(m._session_ending() is True, "会话结束标志生效")
    win.close()
    app.processEvents()
    ok(win._allow_close is True, "关机/注销时主窗口放行关闭（不再收回悬浮条）")
    ok(not win.isVisible(), "关机/注销时主窗口确实关闭")
    tb.close()
    app.processEvents()
    ok(not tb.isVisible(), "关机/注销时教师端悬浮条也放行关闭")

    # XSMP saveStateRequest（SaveYourself：启动注册时 UKUI 也会发）绝不能退出程序！
    # 3.1.105~109 曾在这里调 _shutdown_for_session() → 管理端启动 0.1s 后自我退出，
    # 登录窗口不出来、退出码 0，桌面表现为“双击图标没反应”。
    m._SESSION_ENDING = False
    closed_save = {"main": False, "bar": False}

    class _FakeWinSave(object):
        _allow_close = False
        def _close_teacher_bar(self):
            closed_save["bar"] = True
        def close(self):
            closed_save["main"] = True

    fw_save = _FakeWinSave()
    m._MAIN_WIN = fw_save
    m._on_session_save(None)
    ok(m._SESSION_ENDING is False and not closed_save["main"] and not closed_save["bar"],
       "saveStateRequest 不退出管理端、不关窗口（启动注册时也会触发）")
    save_src = mg_src[mg_src.index("def _on_session_save"):mg_src.index("def _on_session_save") + 1100]
    save_body = save_src.split('"""')[2] if save_src.count('"""') >= 2 else save_src
    ok("_shutdown_for_session" not in save_body and "app.quit" not in save_body,
       "_on_session_save 函数体不再调用 _shutdown_for_session()/app.quit()")

    # 模拟 UKUI 会话管理器 XSMP 请求：commitDataRequest → _on_session_commit（真正注销/关机）
    m._SESSION_ENDING = False
    closed = {"main": False, "bar": False}

    class _FakeWin(object):
        _allow_close = False
        def _close_teacher_bar(self):
            closed["bar"] = True
        def close(self):
            closed["main"] = True

    fw = _FakeWin()
    m._MAIN_WIN = fw
    m._on_session_commit(None)
    ok(m._SESSION_ENDING is True and fw._allow_close is True,
       "commitDataRequest 处理：标记会话结束并允许主窗口关闭")
    ok(closed["main"] and closed["bar"],
       "commitDataRequest 处理：关闭主窗口与悬浮条")

    # 源码层：信号已连接、isSavingSession 兜底、主窗口/悬浮栏放行
    ok("app.commitDataRequest.connect(_on_session_commit)" in mg_src
       and "app.saveStateRequest.connect(_on_session_save)" in mg_src,
       "main() 已连接 XSMP commitDataRequest / saveStateRequest 信号")
    ok("isSavingSession" in mg_src, "closeEvent 兜底检查 QGuiApplication.isSavingSession()")
    ok("PrepareForShutdown" in mg_src, "同时监听 logind PrepareForShutdown（关机/重启）")
    ok("and not _session_ending()" in mg_src,
       "TeacherBar.closeEvent 在会话结束时放行关闭")
    ok("def _dialog_closed_grace" in mg_src
       and "self._dialog_closed_grace()" in mg_src.split("def on_send_file")[1][:700]
       and "self._dialog_closed_grace()" in mg_src.split("def on_collect_homework")[1][:700],
       "教师端 文件分发/文件收集 对话框关闭后立即进入 4 秒宽限")
    ok("_session_ending()" in mg_src.split("def closeEvent(self, e):")[-1][:200]
       or "if _session_ending():" in mg_src,
       "MainWindow.closeEvent 检测会话结束并放行")

    # 教师端悬浮栏弹窗宽限期（文件收集/分发取消后可继续点）
    tb._closing = False
    tb.show()
    tb.folded = False
    tb._apply_fold()
    tb.move(0, 0)
    tb._modal_seen = False
    tb._modal_grace_until = 0.0
    tb._leave_timer.stop()
    _orig_cursor2 = m.QCursor
    try:
        class _FakeCursor2(object):
            @staticmethod
            def pos():
                return QPoint(30, 600)
        m.QCursor = _FakeCursor2
        dlg2 = QDialog(tb)
        dlg2.setModal(True)
        dlg2.show()
        app.processEvents()
        tb._poll_cursor()
        ok(tb._modal_seen is True and not tb._leave_timer.isActive(),
           "教师端：弹窗期间暂停自动收起")
        dlg2.reject()
        app.processEvents()
        tb._poll_cursor()
        ok(tb._modal_grace_until - time.time() > 3.0,
           "教师端：文件收集/分发对话框取消后进入约 4 秒宽限期",
           "%.2fs" % (tb._modal_grace_until - time.time()))
        tb._auto_fold()
        ok(tb.folded is False,
           "教师端：宽限期内悬浮栏不收起（可继续点文件分发/文件收集等）")
        tb._modal_grace_until = time.time() - 0.1
        tb._auto_fold()
        ok(tb.folded is True, "教师端：宽限期结束后才收起")
    finally:
        m.QCursor = _orig_cursor2

    # 教师端顶部悬浮栏同样收成细黑条 + 悬停展开（3.1.107）
    print("== 5. 教师端顶部悬浮栏也收成细黑条 + 悬停展开 ==")
    ok(tb.tab.text() == "" and tb.tab.height() <= 8 and tb.tab.width() == 66,
       "教师端收起状态是一条细黑条（无文字、66×6，约原来 1/3 宽）",
       "%dx%d %r" % (tb.tab.width(), tb.tab.height(), tb.tab.text()))
    ok('self.tab.setFixedSize(66, 6)' in mg_src and "整屏 geometry" in mg_src
       and "scr = QApplication.primaryScreen().availableGeometry()\n            self.adjustSize()" not in mg_src,
       "教师端黑条/工具栏同样按整屏 geometry 定位到屏幕顶边 y=0")
    ok("font-size" not in mg_src.split("QPushButton#tBarTab")[1].split("}")[0],
       "教师端细黑条样式不再带文字字号/大内边距")
    _tb_tab_qss = mg_src.split("QPushButton#tBarTab")[1].split("}")[0]
    ok(all(x in _tb_tab_qss for x in ("min-width: 66px", "max-width: 66px",
                                      "min-height: 6px", "max-height: 6px",
                                      "border-top-left-radius: 0px",
                                      "border-top-right-radius: 0px")),
       "教师端细黑条样式显式锁定 66×6、上角直角、仅下方圆角（与学生端一致）")
    tb._closing = False
    tb._modal_seen = False
    tb._modal_grace_until = 0.0
    tb.show()
    tb.folded = True
    tb._apply_fold()
    app.processEvents()
    # 3.1.113 回归：主窗口全局样式表里有通用 QPushButton { min-height:20px; border-radius:6px }，
    # 曾把独立顶层窗口 TeacherBar 的黑条撑成 66×20 并顶到标题栏下面；加载全局样式后必须仍是 66×6 贴顶。
    _old_qss = app.styleSheet()
    try:
        app.setStyleSheet(m.STYLE)
        tb.folded = True
        tb._apply_fold()
        app.processEvents()
        ok(tb.width() == 66 and tb.height() == 6 and tb.y() == 0
           and tb.tab.geometry() == QRect(0, 0, 66, 6),
           "加载管理端全局样式表后教师端黑条仍是 66×6、贴屏幕顶边 y=0（不被全局 QPushButton 撑高/顶下去）",
           "win=%dx%d y=%d tab=%s" % (tb.width(), tb.height(), tb.y(),
                                      tb.tab.geometry()))
    finally:
        app.setStyleSheet(_old_qss)
    _orig_cursor3 = m.QCursor
    try:
        class _FakeCursor3(object):
            p = QPoint(0, 0)
            @staticmethod
            def pos():
                return _FakeCursor3.p
        m.QCursor = _FakeCursor3
        g = tb.tab.geometry()
        _FakeCursor3.p = QPoint(tb.x() + g.x() + g.width() // 2, tb.y() + 3)
        tb._poll_cursor()
        app.processEvents()
        ok(tb.folded is False, "鼠标移到教师端细黑条上自动向下展开整条工具栏")
        # 鼠标离开 → 自动收起
        tb._leave_timer.stop()
        _FakeCursor3.p = QPoint(30, 600)
        tb._poll_cursor()
        ok(tb._leave_timer.isActive(), "鼠标离开教师端悬浮栏后启动收起计时")
        tb._auto_fold()
        ok(tb.folded is True and tb.tab.height() <= 8,
           "鼠标不在悬浮框位置时教师端也向上收起成细黑条")
    finally:
        m.QCursor = _orig_cursor3

    # 清理窗口，避免退出时 QApplication 还有顶层窗口阻塞
    try:
        bar.close()
    except Exception:
        pass
    try:
        tb._closing = True
        tb.close()
    except Exception:
        pass
    try:
        win._allow_close = True
        win.close()
    except Exception:
        pass
    app.processEvents()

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
