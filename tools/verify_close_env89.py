#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.89 自检：
  1. 远程打开应用（软件商店等）时继承桌面会话环境变量：
     WAYLAND_DISPLAY / XDG_SESSION_TYPE / XDG_CURRENT_DESKTOP / DESKTOP_SESSION /
     QT_QPA_PLATFORMTHEME / DBUS_SESSION_BUS_ADDRESS / LANG（修复标题栏按钮、logo、搜索框丢失）；
     X11 会话不残留 Wayland 变量；
  2. 管理端点关闭不退出：主窗口隐藏、顶部悬浮条保留，点悬浮条小柄可重新打开主窗口；
     设置页有「退出管理端」，悬浮条右键菜单有打开主窗口/退出管理端；真正退出才关闭并停悬浮条。
"""
import json
import os
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_close89")
os.environ.setdefault("LABPROTECT_PORT", "8621")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, BUILD_CLI)
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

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


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def test_desktop_env():
    print("== 1. 远程打开应用继承桌面会话环境（软件商店标题栏/logo/搜索框） ==")
    import agent
    uid = os.getuid()
    tmp = tempfile.mkdtemp(prefix="lp_proc89_")

    def mk(pid, env):
        d = os.path.join(tmp, str(pid))
        os.makedirs(d, exist_ok=True)
        raw = b"".join(("%s=%s" % (k, v)).encode("utf-8") + b"\0" for k, v in env.items())
        with open(os.path.join(d, "environ"), "wb") as f:
            f.write(raw)

    mk(1001, {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0",
              "XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "UKUI",
              "XDG_SESSION_DESKTOP": "ukui", "DESKTOP_SESSION": "ukui",
              "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
              "QT_QPA_PLATFORMTHEME": "ukui", "LANG": "zh_CN.UTF-8",
              "SECRET_SHOULD_NOT_LEAK": "x"})
    mk(1002, {"DISPLAY": ":0"})
    old_proc = os.environ.get("LABPROTECT_PROC_ROOT")
    os.environ["LABPROTECT_PROC_ROOT"] = tmp
    try:
        env = agent._build_desktop_env(
            uid, "student", "/home/student",
            base_env={"PATH": "/usr/bin", "WAYLAND_DISPLAY": "stale",
                      "QT_QPA_PLATFORM": "xcb", "DISPLAY": ":0"})
        ok(env.get("WAYLAND_DISPLAY") == "wayland-0"
           and env.get("XDG_SESSION_TYPE") == "wayland",
           "Wayland 桌面变量被继承（不再退化到 XWayland）",
           (env.get("WAYLAND_DISPLAY"), env.get("XDG_SESSION_TYPE")))
        ok(env.get("XDG_CURRENT_DESKTOP") == "UKUI" and env.get("DESKTOP_SESSION") == "ukui",
           "桌面标识 XDG_CURRENT_DESKTOP/DESKTOP_SESSION 正确",
           (env.get("XDG_CURRENT_DESKTOP"), env.get("DESKTOP_SESSION")))
        ok(env.get("QT_QPA_PLATFORMTHEME") == "ukui",
           "Qt 平台主题继承（UKUI 标题栏/窗口按钮样式正常）", env.get("QT_QPA_PLATFORMTHEME"))
        ok(env.get("DBUS_SESSION_BUS_ADDRESS", "").endswith("/run/user/1000/bus")
           and env.get("LANG") == "zh_CN.UTF-8",
           "DBUS 会话总线与语言环境正确", (env.get("DBUS_SESSION_BUS_ADDRESS"), env.get("LANG")))
        ok("QT_QPA_PLATFORM" not in env,
           "不强制 QT_QPA_PLATFORM=xcb（让 Qt 按会话走原生 Wayland）", env.get("QT_QPA_PLATFORM"))
        ok(env.get("HOME") == "/home/student" and env.get("USER") == "student"
           and env.get("XDG_RUNTIME_DIR") == "/run/user/%d" % uid,
           "HOME/USER/XDG_RUNTIME_DIR 为桌面用户",
           (env.get("HOME"), env.get("USER"), env.get("XDG_RUNTIME_DIR")))
        ok("SECRET_SHOULD_NOT_LEAK" not in env, "只继承白名单变量，不泄漏其它环境")

        # X11 会话：不残留 Wayland 变量
        tmp2 = tempfile.mkdtemp(prefix="lp_proc89x_")
        os.environ["LABPROTECT_PROC_ROOT"] = tmp2
        d = os.path.join(tmp2, "2001")
        os.makedirs(d, exist_ok=True)
        raw = b"DISPLAY=:0\0XDG_SESSION_TYPE=x11\0XDG_CURRENT_DESKTOP=UKUI\0"
        with open(os.path.join(d, "environ"), "wb") as f:
            f.write(raw)
        env2 = agent._build_desktop_env(
            uid, "student", "/home/student",
            base_env={"WAYLAND_DISPLAY": "stale", "DISPLAY": ":0"})
        ok("WAYLAND_DISPLAY" not in env2 and env2.get("XDG_SESSION_TYPE") == "x11",
           "X11 会话不残留 WAYLAND_DISPLAY（按 X11 正常启动）",
           (env2.get("WAYLAND_DISPLAY"), env2.get("XDG_SESSION_TYPE")))

        # 拿不到会话进程时仍有兜底
        tmp3 = tempfile.mkdtemp(prefix="lp_proc89e_")
        os.environ["LABPROTECT_PROC_ROOT"] = tmp3
        env3 = agent._build_desktop_env(uid, "student", "/home/student", base_env={"PATH": "/usr/bin"})
        ok(env3.get("HOME") == "/home/student" and env3.get("DISPLAY") == ":0",
           "读不到会话环境时仍带 HOME 与默认 DISPLAY", (env3.get("HOME"), env3.get("DISPLAY")))
    finally:
        if old_proc is None:
            os.environ.pop("LABPROTECT_PROC_ROOT", None)
        else:
            os.environ["LABPROTECT_PROC_ROOT"] = old_proc

    src = open(os.path.join(BUILD_CLI, "agent.py"), encoding="utf-8").read()
    ok("env = _build_desktop_env(uid, name, home" in src
       and "def _desktop_session_env" in src,
       "远程打开应用（launch_app/open_url）实际使用新的桌面会话环境")


def test_close_to_bar():
    print("== 2. 管理端点关闭收回顶部悬浮条，点悬浮条可重新打开 ==")
    from PyQt5.QtWidgets import QMessageBox, QPushButton

    for _n in ("information", "warning", "critical"):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
    ans = {"v": QMessageBox.Yes}

    def _q(*a, **k):
        return ans["v"]

    QMessageBox.question = staticmethod(_q)

    import manager as m
    import shot_ui

    for r in shot_ui.MACHINES:
        r["sleeping"] = 0
        r["local"] = 0
        r["state"] = "online" if r["online"] else "offline"
    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(1280, 820)
    win.show()
    pump(app, 0.9)
    win.refresh()
    pump(app, 0.2)
    ok(win.teacher_bar is not None and win.teacher_bar.isVisible(),
       "顶部悬浮条已启动", win.teacher_bar is not None)

    print("-- 点窗口关闭：不退出，主窗口隐藏、悬浮条保留 --")
    win.close()
    pump(app, 0.25)
    ok(not win.isVisible(), "点关闭后主窗口隐藏（没有真正关闭）")
    ok(win.teacher_bar is not None and win.teacher_bar.isVisible(),
       "顶部悬浮条仍保留在桌面上")
    ok(not getattr(win, "_closing_win", False) and not getattr(win, "_allow_close", False),
       "程序未进入关闭/退出状态（管理服务继续运行）",
       (getattr(win, "_closing_win", None), getattr(win, "_allow_close", None)))
    ok("收回到顶部悬浮条" in win.ev_text.toPlainText(),
       "事件栏提示已收回到悬浮条")

    print("-- 点悬浮条小柄：重新打开主窗口 --")
    tb = win.teacher_bar
    tb.collapse()
    pump(app, 0.1)
    ok(tb.folded and tb.tab.isVisible(), "悬浮条收起为顶部小柄")
    tb.tab.click()
    pump(app, 0.25)
    ok(win.isVisible() and not win.isMinimized(),
       "点悬浮条小柄后主窗口重新打开")
    ok(win.isMaximized(),
       "从悬浮条调起的主窗口最大化铺满桌面（顶部不留空）",
       win.windowState())
    ok(not tb.folded, "悬浮条同时展开工具栏")

    print("-- 主窗口隐藏后，工具栏动作/悬浮条本身也能唤起主窗口 --")
    win.close()
    pump(app, 0.2)
    ok(not win.isVisible(), "再次点关闭仍是收回悬浮条")
    tb2 = win.teacher_bar
    tb2._ensure_main()
    pump(app, 0.2)
    ok(win.isVisible() and win.isMaximized(),
       "悬浮条点击/工具栏动作可再次唤起主窗口并最大化")

    print("-- 退出入口：设置页按钮 + 悬浮条右键菜单 --")
    btn_texts = [b.text() for b in win.findChildren(QPushButton)]
    ok("退出管理端" in btn_texts, "设置页有「退出管理端」按钮")
    menu = tb2._bar_menu()
    acts = [a.text() for a in menu.actions() if a.text()]
    ok("打开主窗口" in acts and any("退出管理端" in a for a in acts),
       "悬浮条右键菜单有打开主窗口 / 退出管理端", acts)
    menu.deleteLater()

    print("-- 真正退出：取消不退出；确认才关闭并停悬浮条 --")
    ans["v"] = QMessageBox.No
    r = win.force_quit(confirm=True)
    pump(app, 0.15)
    ok(r is False and win.isVisible(),
       "确认框点取消不退出（主窗口仍在）")
    ans["v"] = QMessageBox.Yes
    r = win.force_quit(confirm=True)
    pump(app, 0.2)
    ok(r is True and win.isVisible() is False and win._allow_close,
       "确认「退出管理端」才真正关闭主窗口")
    ok(win.teacher_bar is None, "真正退出时悬浮条一并关闭")

    src = open(os.path.join(BUILD_MGR, "manager.py"), encoding="utf-8").read()
    ok("app.setQuitOnLastWindowClosed(False)" in src
       and "def force_quit" in src and "_fold_to_bar" in src
       and "self.force_quit(confirm=False)" in src,
       "入口关闭“最后窗口自动退出”，会话失效/改密走真正退出")
    ok("win.showMaximized()" in src and "def _ensure_main" in src
       and "从悬浮条唤起的页面必须全屏/最大化" in src,
       "主窗口启动及从悬浮条调起时均用 showMaximized 铺满桌面")


def main():
    test_desktop_env()
    test_close_to_bar()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
