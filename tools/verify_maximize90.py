#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.90 自检：批量打开软件时学生机窗口自动最大化。

  1. 程序名关键字提取：真实程序（firefox/wps/kylin-software-center）生成匹配关键字；
     python3/sh/.py 启动器等不参与匹配；
  2. KWin 脚本内容：包含 setMaximize(true, true)、监听 clientAdded 新窗口、按程序名
     匹配已打开窗口；仅最大化 normalWindow 普通窗口；
  3. KWin D-Bus 流程：loadScript → /{id} run → 到点 unloadScript + 清理临时脚本；
  4. 无 KWin 接口时的 X11 兜底：轮询新出现的窗口并调用最大化；
  5. 管理端「打开软件 / 打开网页」提示已说明窗口自动最大化。
"""
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
sys.path.insert(0, BUILD_CLI)
sys.path.insert(0, BUILD_MGR)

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


def main():
    import agent

    print("== 1. 程序名匹配关键字 ==")
    h = agent._app_max_hints(["/usr/bin/firefox"])
    ok("firefox" in h, "浏览器可执行文件生成匹配关键字", h)
    h = agent._app_max_hints(["/opt/kingsoft/wps-office/office6/wps"])
    ok("wps" in h and "/" not in h[0], "WPS 取可执行文件名作为关键字", h)
    h = agent._app_max_hints(["/usr/bin/python3", "/tmp/lp_testwin.py"])
    ok(h == [], "python 解释器与 .py 脚本不作为关键字（避免误匹配）", h)
    h = agent._app_max_hints(["/usr/bin/env"], ["kylin-software-center", "Kylin-Software-Center"])
    ok(h == ["kylin-software-center"], "软件商店关键字去重并转小写", h)

    print("== 2. KWin 最大化脚本 ==")
    js = agent._max_script_text(["firefox", "kylin-software-center"])
    ok("setMaximize(true, true)" in js, "脚本调用 KWin 的 setMaximize(true, true)")
    ok("workspace.clientAdded.connect" in js and "normalWindow" in js,
       "脚本监听新窗口 clientAdded 且只处理普通窗口")
    ok("clientAdded.connect(function(c) { lpScan(); })" in js
       and "clientActivated.connect" in js
       and "lpHintWin(ws[i])" in js and "lpMaxWin(ws[i])" in js,
       "新窗口/激活时重新扫描，只最大化命中本次程序名的普通窗口（弹窗不受影响）")
    ok("var LP_PID = " in js and "c.pid == LP_PID" in js,
       "脚本还按本次启动进程 pid 匹配窗口（标题/类名晚就绪也能识别）")
    ok("if (!c.normalWindow) return;" in js,
       "只处理普通窗口，对话框/面板不会被最大化")
    ok('var LP_HINTS = ["firefox", "kylin-software-center"]' in js,
       "脚本带程序名匹配列表（已打开的窗口也能最大化）", js.splitlines()[0])
    ok("clientList()" in js and "resourceClass" in js and "caption" in js,
       "脚本会检查已打开窗口的类名/标题")

    print("== 3. KWin D-Bus 加载/运行/卸载脚本流程 ==")
    calls = []

    def fake_run(cmd, env, ident, timeout=4):
        calls.append(list(cmd))
        s = " ".join(str(x) for x in cmd)
        if ".loadScript" in s:
            return 0, "method return\n   int32 42\n", ""
        if "/42 " in s and ".run" in s:
            return 0, "method return\n", ""
        if ".unloadScript" in s:
            return 0, "method return\n   boolean true\n", ""
        return 0, "", ""

    orig_run = agent._run_user_cmd
    agent._run_user_cmd = fake_run
    watch = None
    try:
        watch = agent._kwin_watch_start(dict(os.environ), None, ["firefox"])
        ok(watch is not None and watch.get("sid") == 42 and watch.get("bus") == "org.ukui.KWin",
           "通过 org.ukui.KWin 加载脚本拿到脚本 id", watch and watch.get("sid"))
        ok(watch is not None and os.path.isfile(watch["path"]),
           "临时脚本文件已生成（644 可被窗管读取）",
           watch["path"] if watch else None)
        ok(watch is not None and watch.get("plugin") == "labprotect_max_%d" % os.getuid(),
           "每个用户固定脚本名（重复打开会替换旧监听，不会越积越多）",
           watch and watch.get("plugin"))
        ok(any(".loadScript" in " ".join(c) and "string:" in " ".join(c) for c in calls),
           "调用 Scripting.loadScript(path, pluginName)")
        ok(any("/42" in " ".join(c) and ".run" in " ".join(c) for c in calls),
           "调用 /{id} 的 run 启动脚本")
        # 3.1.96：延迟复扫（重新加载运行一次脚本，重新扫描现有窗口并最大化）
        calls.clear()
        ok(agent._kwin_watch_rescan(watch) is True
           and any(".unloadScript" in " ".join(c) for c in calls)
           and any(".loadScript" in " ".join(c) for c in calls)
           and any("/42" in " ".join(c) and ".run" in " ".join(c) for c in calls),
           "复扫：卸载后重新 loadScript+run（窗口标题晚就绪/启动后又改回大小都能补最大化）",
           len(calls))
        calls.clear()
        agent._kwin_watch_unload(watch)
        ok(any(".unloadScript" in " ".join(c) for c in calls)
           and not os.path.exists(watch["path"]),
           "结束后 unloadScript 并删除临时脚本")

        # 连续打开两次：第一次的清理线程不能把第二次的新监听误卸载
        w1 = agent._kwin_watch_start(dict(os.environ), None, ["firefox"])
        w2 = agent._kwin_watch_start(dict(os.environ), None, ["wps"])
        ok(w1 is not None and w2 is not None and w1["plugin"] == w2["plugin"]
           and w1["path"] != w2["path"],
           "再次打开软件替换同一脚本名的监听（关键字更新、重新计时）",
           (w1 and w1["path"], w2 and w2["path"]))
        calls.clear()
        agent._kwin_watch_unload(w1)
        ok(not any(".unloadScript" in " ".join(c) for c in calls)
           and not os.path.exists(w1["path"]),
           "旧监听清理不会误卸载新监听（只删自己的临时文件）")
        calls.clear()
        ok(agent._kwin_watch_rescan(w1) is False and not calls,
           "被新监听接管的旧监听不再复扫（不会打扰新监听）")
        calls.clear()
        agent._kwin_watch_unload(w2)
        ok(any(".unloadScript" in " ".join(c) for c in calls)
           and not os.path.exists(w2["path"]),
           "新监听结束后才真正卸载")
    finally:
        agent._run_user_cmd = orig_run
        if watch and os.path.exists(watch.get("path", "")):
            try:
                os.unlink(watch["path"])
            except Exception:
                pass

    print("== 4. 无 KWin 接口时的 X11 兜底：新窗口出现即最大化 ==")
    # 4a. libX11 EWMH 优先（学生机没装 xdotool/wmctrl 也能最大化）
    orig_cli = agent._xlib_client_windows
    orig_xmax = agent._xlib_maximize_window
    agent._xlib_client_windows = lambda env: {"11", "12"}
    got = agent._x11_visible_windows({})
    ok(got == {"11", "12"}, "窗口列表优先用 libX11 EWMH（不依赖外部命令）", got)
    hit = []
    agent._xlib_maximize_window = lambda wid, env: hit.append(str(wid)) or True
    ok(agent._x11_maximize_window("12", {}) is True and hit == ["12"],
       "最大化优先走 libX11 EWMH ClientMessage", hit)
    agent._xlib_client_windows = orig_cli
    agent._xlib_maximize_window = orig_xmax
    src_ag = open(os.path.join(BUILD_CLI, "agent.py"), encoding="utf-8").read()
    ok("libX11.so.6" in src_ag and "_NET_WM_STATE_MAXIMIZED_VERT" in src_ag
       and "_NET_CLIENT_LIST" in src_ag,
       "libX11 兜底完整实现（EWMH 窗口枚举 + 最大化消息）")

    # 4a2. 只最大化本次启动软件的窗口：进程/程序名不匹配的弹窗跳过
    orig_meta = agent._xlib_window_meta
    orig_pidm = agent._pid_matches_launch
    try:
        agent._pid_matches_launch = lambda pid, rp: False
        agent._xlib_window_meta = lambda env, wid: (9999, "python3 签到 我到了")
        ok(agent._x11_window_matches("9", {}, ["firefox"], 1234) is False,
           "签到/文件分发等其它弹窗不命中程序名与进程，不会被最大化")
        agent._pid_matches_launch = lambda pid, rp: int(pid) == int(rp)
        agent._xlib_window_meta = lambda env, wid: (1234, "python3 签到")
        ok(agent._x11_window_matches("9", {}, ["firefox"], 1234) is True,
           "本次启动进程（及其子进程/同会话）的窗口会最大化")
        agent._pid_matches_launch = lambda pid, rp: False
        agent._xlib_window_meta = lambda env, wid: (9999, "firefox 火狐浏览器")
        ok(agent._x11_window_matches("9", {}, ["firefox"], 1234) is True,
           "程序已在运行时新窗口按程序名匹配同样最大化")
        agent._xlib_window_meta = lambda env, wid: (9999, "kylin-software-center 软件商店")
        ok(agent._x11_window_matches("9", {}, ["kylin-software-center", "软件商店"], 1234) is True,
           "软件商店窗口按程序名/显示名匹配最大化")
    finally:
        agent._xlib_window_meta = orig_meta
        agent._pid_matches_launch = orig_pidm

    # 4b. 新窗口轮询
    seq = {"n": 0}
    maximized = []

    def fake_x11(env, ident=None):
        seq["n"] += 1
        if seq["n"] <= 1:
            return {"1", "2"}
        return {"1", "2", "3"}

    orig_vis = agent._x11_visible_windows
    orig_max = agent._x11_maximize_window
    agent._x11_visible_windows = fake_x11
    agent._x11_maximize_window = lambda wid, env, ident=None: maximized.append(wid) or True
    try:
        agent._x11_watch_new(dict(os.environ), None, {"1", "2"}, delay=0.35)
        time.sleep(0.55)
        ok("3" in maximized, "轮询发现新窗口并调用最大化", maximized)
    finally:
        agent._x11_visible_windows = orig_vis
        agent._x11_maximize_window = orig_max

    print("== 5. 管理端提示与入口 / 只最大化打开的软件 ==")
    ms = open(os.path.join(BUILD_MGR, "manager.py"), encoding="utf-8").read()
    ok("打开的窗口自动最大化" in ms and "窗口自动最大化" in ms,
       "管理端「打开软件/打开网页」提示已写明自动最大化")
    ok('"label": a.get("name", "")' in ms,
       "管理端下发打开软件时附带软件显示名（辅助匹配窗口标题）")
    src = open(os.path.join(BUILD_CLI, "agent.py"), encoding="utf-8").read()
    ok("watch = _kwin_watch_start(env, use_ident, mh, root_pid=p.pid)" in src
       and "_kwin_watch_finish(watch, 23.0)" in src
       and "_x11_watch_new(env, use_ident, x11_before, 10.0, hints=mh, root_pid=p.pid)" in src
       and "_spawn_desktop([path, url], hints=list(BROWSERS))" in src,
       "启动后挂 KWin 监听（带本次 pid、多次复扫），X11 兜底同时运行")
    ok("workspace.clientAdded.connect(function(c) { lpScan(); })" in src
       and "_x11_window_matches" in src
       and "for dt in rescans:" in src,
       "KWin 延迟复扫 + 只最大化本次打开软件的窗口（X11 同样按程序名/进程过滤）")

    print("== 6. 旧版学生端提示（版本上报与比较） ==")
    import manager as mgr
    ok(mgr._client_ver_ge("3.1.96", (3, 1, 96)) and mgr._client_ver_ge("3.1.100", (3, 1, 96))
       and mgr._client_ver_ge("3.2.0", (3, 1, 96)),
       "版本比较：3.1.96/3.1.100/3.2.0 均视为已升级")
    ok(not mgr._client_ver_ge("3.1.95", (3, 1, 96))
       and not mgr._client_ver_ge("3.1.89", (3, 1, 96))
       and not mgr._client_ver_ge("", (3, 1, 96))
       and not mgr._client_ver_ge("unknown", (3, 1, 96)),
       "3.1.95/3.1.89/未知版本视为旧版（打开软件时提示升级）")
    ok("学生端版本较旧" in ms and "_client_ver_ge(cv, (3, 1, 96))" in ms,
       "管理端打开软件前检查学生端版本并提示升级（避免误以为最大化作坏了）")
    ok('"client_ver": _self_version()' in src and "def _self_version()" in src,
       "学生端心跳上报客户端版本")
    sv = open(os.path.join(BUILD_MGR, "server.py"), encoding="utf-8").read()
    ok('ALTER TABLE machines ADD COLUMN client_ver TEXT' in sv
       and 'UPDATE machines SET client_ver=?' in sv,
       "管理端服务保存并返回 client_ver（机器列表 /api/machines）")

    cap = {}
    orig_sd = agent._spawn_desktop
    import tempfile
    fd, exe = tempfile.mkstemp(prefix="lp_fake_app_", dir="/tmp")
    os.close(fd)
    os.chmod(exe, 0o755)
    try:
        agent._spawn_desktop = lambda args, **kw: (cap.update({"args": args, "kw": kw}) or (True, ""))
        ok1, _m = agent.launch_app(exe, "软件商店")
    finally:
        agent._spawn_desktop = orig_sd
        try:
            os.unlink(exe)
        except Exception:
            pass
    hs = cap.get("kw", {}).get("hints") or []
    ok(ok1 and "软件商店" in hs and any("lp_fake_app" in str(h) for h in hs),
       "launch_app 把程序名与显示名一起作为窗口匹配提示", hs[:4])

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
