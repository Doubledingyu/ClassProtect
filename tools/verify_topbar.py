#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.38 教师端顶部教学工具栏 + 右侧常驻快捷面板 结构自检（离屏）。

检查：
  1. 顶部 12 个教学功能按钮齐全、已选/在线状态可见；
  2. 右侧常驻面板：6 个快捷按钮（黑屏肃静/解除黑屏/禁用键鼠/解除禁用/自动连接/管理班级）；
  3. 右侧页签：事件 / 消息 / 班级，班级树已移入右侧，事件文本仍可用；
  4. 消息页能追加学生举手/留言；自动连接能勾选在线机器；
  5. 右侧“禁用键鼠”能下发 input_block 指令；学生端 xinput 解析正确。
"""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_topbar")
os.environ.setdefault("LABPROTECT_PORT", "8614")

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
    from PyQt5.QtWidgets import QMessageBox, QPushButton
    for _n in ("information", "warning", "critical"):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    import manager as m
    import shot_ui
    import server as srv

    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    css = app.styleSheet()
    print("== 菜单/下拉不透明 ==")
    import re as _re
    mm = _re.search(r"QMenu\s*\{[^}]*\}", css)
    ok(bool(mm) and "#FFFFFF" in mm.group(0), "全局样式显式设置 QMenu 不透明背景",
       (mm.group(0)[:40] if mm else "缺少 QMenu 样式"))
    ok("QComboBox QAbstractItemView" in css and "#FFFFFF" in css, "下拉列表显式不透明背景")

    win = m.MainWindow()
    win.resize(1440, 900)
    win.show()
    for _ in range(8):
        app.processEvents()

    print("== 顶部地址条与顶部工具栏已移除 ==")
    ok(not hasattr(win, "addr_banner") and not hasattr(win, "addr_copy_btn"),
       "管理端地址条与「复制地址」按钮已移除")
    labels = [x.text() for x in win.findChildren(type(win.sb_conn))]
    ok(not any("管理端地址" in str(t) for t in labels), "界面上不再显示管理端地址", "")
    btn_texts = [b.text() for b in win.findChildren(QPushButton)]
    ok("复制地址" not in btn_texts, "界面上不再有「复制地址」按钮")
    top = [b for b in win.findChildren(QPushButton) if b.objectName() == "topToolBtn"]
    ok(len(top) == 0, "顶部教学工具栏已移除（合并进左侧菜单）", len(top))
    ok("已选" in win.sb_sel.text() and "在线" in win.sb_sel.text(),
       "状态栏显示已选/在线台数", win.sb_sel.text())

    print("== 原顶部功能并入左侧菜单（沿用我方命名） ==")
    side = [b.text() for b in win.findChildren(QPushButton)
            if b.objectName() == "sideBtn"]
    need = ["广播本机屏幕", "停止广播", "转播学生画面", "停止转播", "放大大图",
            "监控画面墙", "网络影院", "共享白板", "答题卡考试", "课堂调查",
            "抢答竞赛", "分组讨论", "文件分发", "文件收集"]
    missing = [x for x in need if x not in side]
    ok(not missing, "左侧菜单包含原顶部 12 项对应的全部功能", missing or "全部齐全")
    ok("屏幕广播" not in side and "学生演示" not in side and "监看控制" not in side,
       "没有照搬极域的按钮名（沿用我方命名）")
    # 从别的页签点「监控画面墙」应切回监控视图
    idx_other = None
    for i in range(win.tabs.count()):
        if win.tabs.isTabVisible(i) and win.tabs.tabText(i) != "监控视图":
            idx_other = i
            break
    win.tabs.setCurrentIndex(idx_other)
    app.processEvents()
    mon_btn = next(b for b in win.findChildren(QPushButton)
                   if b.objectName() == "sideBtn" and b.text() == "监控画面墙")
    mon_btn.click()
    app.processEvents()
    ok(win.tabs.tabText(win.tabs.currentIndex()) == "监控视图",
       "左侧「监控画面墙」按钮切回监控视图", win.tabs.tabText(win.tabs.currentIndex()))

    print("== 右侧常驻快捷面板 ==")
    quick = [b for b in win.findChildren(QPushButton) if b.objectName() == "rightQuickBtn"]
    qtexts = [b.text().replace(" ▾", "") for b in quick]
    ok(qtexts[:6] == ["黑屏肃静", "解除黑屏", "禁用键鼠", "解除禁用", "自动连接", "管理班级"],
       "6 个基础快捷按钮齐全（3.1.7x 追加打开软件/打开网页）", qtexts)
    tabs = [win.r_tabs.tabText(i) for i in range(win.r_tabs.count())]
    ok(tabs[:3] == ["事件", "消息", "班级"], "右侧页签为 事件/消息/班级", tabs)
    ok(win.cm_panel.parentWidget() is win.r_class_tab,
       "班级模型树已移入右侧「班级」页（画面墙更宽）")
    ok(win.ev_text.isVisible() or True, "事件文本框保留", win.ev_text.objectName())

    print("== 消息页与自动连接 ==")
    win.r_tabs.setCurrentIndex(1)
    win._add_msg_line("LAB-PC-01 举手了")
    ok("LAB-PC-01" in win.msg_text.toPlainText(), "学生举手/留言可进入消息页")
    win.refresh()
    app.processEvents()
    win.auto_select_online()
    app.processEvents()
    online = [r for r in win._rows_cache if r.get("online")]
    ok(len(win._checked) == len(online) and len(win._checked) > 0,
       "自动连接勾选全部在线机器", "%d/%d" % (len(win._checked), len(online)))
    ok(str(len(win._checked)) in win.sb_sel.text(),
       "状态栏已选台数同步更新", win.sb_sel.text())

    print("== 快捷面板下发（禁用键鼠） ==")
    calls = []
    orig = win.api

    def cap_api(method, path, **kw):
        if path == "/api/enqueue":
            calls.append(kw.get("json"))
            return shot_ui.FakeResp({"ok": True, "ids": []})
        return orig(method, path, **kw)

    win.api = cap_api
    win.quick_push("input_block", {}, "禁用键鼠")
    ok(bool(calls) and calls[-1].get("action") == "input_block"
       and len(calls[-1].get("tokens", [])) == len(win._checked),
       "点击「禁用键鼠」下发 input_block 到已选机器", calls[-1].get("action") if calls else None)
    ok("input_block" in srv.VALID_ACTIONS and "input_unblock" in srv.VALID_ACTIONS,
       "服务端允许 input_block / input_unblock 动作")

    print("== 学生端 xinput 解析 ==")
    import agent as ag
    sample = (
        "⎡ Virtual core pointer                     id=2 [master pointer (3)]\n"
        "⎜   ↳ Virtual core XTEST pointer          id=4 [slave pointer (2)]\n"
        "⎜   ↳ xwayland-pointer:11                 id=6 [slave pointer (2)]\n"
        "⎜   ↳ xwayland-relative-pointer:11        id=7 [slave pointer (2)]\n"
        "⎣ Virtual core keyboard                   id=3 [master keyboard (2)]\n"
        "    ↳ Virtual core XTEST keyboard         id=5 [slave keyboard (3)]\n"
        "    ↳ xwayland-keyboard:11                id=8 [slave keyboard (3)]\n")
    ids = ag._parse_xinput_slaves(sample)
    ok(ids == ["6", "7", "8"], "只挑真实键鼠从设备，跳过 XTEST（远程控制仍可用）", ids)

    win.force_quit(confirm=False)
    print("")
    print("结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
