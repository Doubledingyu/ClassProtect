#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.3 自检：修复教师端「关闭软件」误关学生机桌面会话组件，导致点关机/注销/重启无反应。

现场：银河麒麟 V10（UKUI Wayland）。教师端点过一次“关闭软件”后，学生机开始菜单里
点“关机”毫无反应（没有确认框、也不关机），注销/重启同样无效，只能 `sudo poweroff`。

根因链（已在本机日志中核实）：
  1. agent.close_software 的“可关闭应用”名单只保护 `ukui-` 前缀，漏了
     `/usr/bin/ukuismserver`（进程名 ukuismserver，没有连字符）和任务栏
     `/opt/apps/com.cpis/bin/cpis-panel-service`、`panel-daemon`、`panel-remote`；
  2. 关闭软件下发时 ukuismserver 被 SIGTERM，会话会话总线上的
     org.ukui.ukuismserver 消失（会话日志 ukuismserver.log 在 09:11:32 戛然而止）；
  3. 再点关机：ukui-session 的 powerOff() 先把全局 isShutingDown 置 true，随后新建
     QDBusInterface(org.ukui.ukuismserver, /UKUISMServer) 检查失败，只打一行
     "ukuisminterface not valid" 就 return —— 标志没有回滚；
  4. 之后每次点关机都被 `already performing poweroff` 挡掉，直到注销/重启会话。

1.0.3 修复：
  - _CLOSE_PROTECTED_NAMES 增加 ukuismserver / panel-daemon / panel-remote；
  - _CLOSE_PROTECTED_PREFIXES 增加 ukuism、cpis-；
  - _CLOSE_PROTECTED_PATH_HINTS 增加 /opt/apps/com.cpis；
  - 普通学生软件（浏览器/WPS/IM 等）仍可被“关闭软件”正常关闭。
"""
import os
import shutil
import subprocess
import sys
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
WIN = os.path.join(ROOT, "windows_client")
DIST = os.path.join(ROOT, "dist")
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


def _blk(src, start, end):
    i = src.index(start)
    return src[i:src.index(end, i)]


def part_static():
    print("\n[1. 静态检查：保护名单 / 版本同步 / 手册与资料]")
    src = open(os.path.join(AGENT, "agent.py"), encoding="utf-8").read()
    bsrc = open(os.path.join(CLI, "agent.py"), encoding="utf-8").read()
    ok(src == bsrc, "agent/agent.py 与打包树 build/client/opt/labprotect/agent.py 一致")

    names = _blk(src, "_CLOSE_PROTECTED_NAMES = {", "_CLOSE_PROTECTED_PREFIXES = (")
    prefs = _blk(src, "_CLOSE_PROTECTED_PREFIXES = (", "_CLOSE_PROTECTED_PATH_HINTS = (")
    hints = _blk(src, "_CLOSE_PROTECTED_PATH_HINTS = (", "\n)\n")
    for n in ("ukuismserver", "panel-daemon", "panel-remote"):
        ok('"%s"' % n in names, "保护名单包含 %s（桌面会话/面板守护进程）" % n)
    for p in ("ukuism", "cpis-"):
        ok('"%s"' % p in prefs, "保护前缀包含 %s" % p)
    ok("/opt/apps/com.cpis" in hints, "保护路径包含 /opt/apps/com.cpis（任务栏程序）")
    # 原有保护不能丢
    for keep in ('"ukui-kwin_wayland"', '"peony"', '"kwin_wayland"'):
        ok(keep in names, "原有保护项仍在：%s" % keep)
    ok('"labprotect"' in prefs and '"ukui-"' in prefs, "原有前缀保护仍在：labprotect / ukui-")

    bsh = open(os.path.join(ROOT, "build.sh"), encoding="utf-8").read()
    import re as _re
    _m = _re.search(r'^VER="([^"]+)"', bsh, _re.M)
    ver = _m.group(1) if _m else ""
    ok(bool(_re.fullmatch(r"1\.0\.\d+", ver)) and (('VER="%s"' % ver) in bsh),
       "build.sh VER=%s（1.0.x 正式版本线，版本检查跟随当前版本）" % ver)
    ok("verify_closeukui103.py" in bsh, "build.sh 自检段已接入 verify_closeukui103.py")
    mgr = open(os.path.join(ROOT, "manager", "manager.py"), encoding="utf-8").read()
    srv = open(os.path.join(ROOT, "manager", "server.py"), encoding="utf-8").read()
    ok('_read_app_ver(default="%s")' % ver in mgr, "manager.py 默认版本=%s" % ver)
    ok('_read_version(default="%s")' % ver in srv, "server.py 默认版本=%s" % ver)
    for tree in ("client", "manager"):
        vf = os.path.join(ROOT, "build", tree, "opt",
                          "labprotect" if tree == "client" else "labprotect-manager", "VERSION")
        vv = open(vf, encoding="utf-8").read().strip() if os.path.isfile(vf) else ""
        ok(vv == ver, "打包树 %s/VERSION=%s" % (tree, ver), vv)
        cf = os.path.join(ROOT, "build", tree, "DEBIAN", "control")
        cc = open(cf, encoding="utf-8").read() if os.path.isfile(cf) else ""
        ok(("Version: %s" % ver) in cc, "build/%s/DEBIAN/control Version=%s" % (tree, ver))
    ok(os.path.isfile(os.path.join(WIN, "VERSION"))
       and open(os.path.join(WIN, "VERSION"), encoding="utf-8").read().strip() == ver,
       "Windows 客户端 VERSION 与主版本同步=%s" % ver)
    man = open(os.path.join(WIN, "使用说明.txt"), encoding="utf-8-sig").read()
    ok(("版本 %s" % ver) in man, "Windows 使用说明版本=%s" % ver)

    md = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.md"), encoding="utf-8").read()
    ok(("**%s**" % ver) in md and "关闭软件" in md and "无反应" in md,
       "使用手册版本行已更新为 %s 并写明本次修复" % ver)
    for hp in (os.path.join(ROOT, "dist", "资料", "机房还原管理系统_使用手册.html"),
               os.path.join(ROOT, "build", "client", "opt", "labprotect", "assets", "help", "index.html"),
               os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager", "assets", "help", "index.html")):
        h = open(hp, encoding="utf-8").read() if os.path.isfile(hp) else ""
        ok(("<strong>%s</strong>" % ver) in h, "帮助/手册页版本=%s：%s" % (ver, os.path.relpath(hp, ROOT)))
    note = os.path.join(DIST, "资料", "1.0.3_修复学生机点关机无反应.md")
    nt = open(note, encoding="utf-8").read() if os.path.isfile(note) else ""
    ok("ukuismserver" in nt and "already performing poweroff" in nt and "close_software" in nt,
       "发布说明 1.0.3_修复学生机点关机无反应.md 写明根因链")
    ok("sudo poweroff" in nt or "长按电源键" in nt, "发布说明给出卡死时的现场关机办法")
    return src


def part_unit():
    print("\n[2. 单元行为：桌面会话组件不可被“关闭软件”误关]")
    if "/opt/labprotect" not in sys.path:
        sys.path.insert(0, "/opt/labprotect")
    sys.path.insert(0, CLI)
    import agent

    def fake(comm, exe, argv, pid=99999):
        return {"pid": pid, "uid": 1000, "comm": comm, "cmdline": argv, "exe": exe,
                "ppid": 1, "pgrp": 1, "session": 1, "starttime": "1", "state": "S"}

    ukuism = fake("ukuismserver", "/usr/bin/ukuismserver", ["/usr/bin/ukuismserver"])
    ok(agent._is_closeable_app(ukuism, desktop_uid=1000) is False,
       "ukuismserver（无连字符）不再被判为可关闭")
    # 内核 comm 截断为 15 字符：cpis-panel-service → cpis-panel-serv（靠 argv0/exe 全名或前缀命中）
    cpis = fake("cpis-panel-serv", "/opt/apps/com.cpis/bin/cpis-panel-service",
                ["/opt/apps/com.cpis/bin/cpis-panel-service"])
    ok(agent._is_closeable_app(cpis, desktop_uid=1000) is False,
       "cpis-panel-service（任务栏）不再被判为可关闭")
    ok(agent._is_closeable_app(fake("panel-daemon", "/usr/bin/panel-daemon",
                                    ["/usr/bin/panel-daemon"]), desktop_uid=1000) is False,
       "panel-daemon 受保护")
    ok(agent._is_closeable_app(fake("panel-remote", "/usr/bin/panel-remote",
                                    ["/usr/bin/panel-remote"]), desktop_uid=1000) is False,
       "panel-remote 受保护")
    # 即便有人把可执行文件拷走改名，cmdline 里带 /opt/apps/com.cpis 也受保护
    renamed = fake("python3", "/usr/bin/python3",
                   ["python3", "/opt/apps/com.cpis/bin/cpis-panel-service"])
    ok(agent._is_closeable_app(renamed, desktop_uid=1000) is False,
       "路径守护：cmdline 含 /opt/apps/com.cpis 一律不关")
    # 原有桌面组件保护回归
    for comm, exe in (("ukui-menu", "/usr/bin/ukui-menu"), ("ukui-panel", "/usr/bin/ukui-panel"),
                      ("ukui-kwin_wayland", "/usr/bin/ukui-kwin"),
                      ("peony-qt-desktop", "/usr/bin/peony"), ("ukui-session", "/usr/bin/ukui-session")):
        ok(agent._is_closeable_app(fake(comm, exe, [exe]), desktop_uid=1000) is False,
           "桌面组件仍受保护：%s" % comm)
    # 正常学生软件仍然可关
    for comm, exe, argv in (
            ("firefox", "/usr/lib/firefox/firefox", ["/usr/lib/firefox/firefox"]),
            ("wps", "/opt/kingsoft/wps-office/office6/wps", ["/opt/kingsoft/wps-office/office6/wps", "作业.docx"]),
            ("chrome", "/opt/google/chrome/chrome", ["/opt/google/chrome/chrome"]),
            ("qaxbrowser", "/opt/qianxin.com/qaxbrowser/qaxbrowser", ["/opt/qianxin.com/qaxbrowser/qaxbrowser"])):
        ok(agent._is_closeable_app(fake(comm, exe, argv), desktop_uid=1000) is True,
           "普通学生软件仍可被关闭：%s" % comm)
    # 本软件自身永远不关
    ok(agent._is_closeable_app(fake("python3.8", "/opt/labprotect/vendor/bin/python3.8",
                                    ["/opt/labprotect/vendor/bin/python3.8", "/opt/labprotect/studentbar.py"]),
                               desktop_uid=1000) is False,
       "本软件（悬浮栏等）仍受保护")


def _spawn_named(name):
    # 注意传 bytes：Python3 的 str 会被 ctypes 当 wchar_t*（UTF-32），comm 只剩首字符
    code = ("import ctypes,time;"
            "ctypes.CDLL('libc.so.6').prctl(15, %r, 0, 0, 0);"
            "time.sleep(30)" % name.encode("ascii"))
    return subprocess.Popen(["/usr/bin/python3", "-c", code],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)


def part_real():
    print("\n[3. 真实进程演练：关闭软件不杀“ukuismserver / cpis-panel-service”，普通软件照常关闭]")
    sys.path.insert(0, CLI)
    if "/opt/labprotect" not in sys.path:
        sys.path.insert(0, "/opt/labprotect")
    import agent

    uid = os.getuid()
    procs = []
    try:
        p_ukuism = _spawn_named("ukuismserver")
        p_cpis = _spawn_named("cpis-panel-serv")
        p_app = _spawn_named("demoapp")
        procs = [p_ukuism, p_cpis, p_app]
        time.sleep(0.6)
        # 确认真实 /proc 里 comm 符合预期
        def comm_of(p):
            try:
                return open("/proc/%d/comm" % p.pid, encoding="utf-8").read().strip()
            except Exception:
                return ""
        ok(comm_of(p_ukuism) == "ukuismserver", "演练进程 comm=ukuismserver", comm_of(p_ukuism))
        ok(comm_of(p_cpis) == "cpis-panel-serv", "演练进程 comm=cpis-panel-serv", comm_of(p_cpis))
        ok(comm_of(p_app) == "demoapp", "演练进程 comm=demoapp", comm_of(p_app))

        targets = agent._list_closeable_apps(desktop_uid=uid,
                                             only_pids=[p_ukuism.pid, p_cpis.pid, p_app.pid])
        tpid = [t["pid"] for t in targets]
        ok(p_ukuism.pid not in tpid, "_list_closeable_apps 不选中 ukuismserver")
        ok(p_cpis.pid not in tpid, "_list_closeable_apps 不选中 cpis-panel-service")
        ok(p_app.pid in tpid, "_list_closeable_apps 选中普通学生软件")

        res_ok, msg = agent.close_software(desktop_uid=uid,
                                           only_pids=[p_ukuism.pid, p_cpis.pid, p_app.pid])
        ok(res_ok is True, "close_software 返回成功", msg)
        time.sleep(0.4)
        ok(p_ukuism.poll() is None, "关闭软件后 ukuismserver 仍在运行（不会被误杀）")
        ok(p_cpis.poll() is None, "关闭软件后 cpis-panel-service（任务栏）仍在运行")
        ok(p_app.poll() is not None, "普通学生软件已被关闭", p_app.poll())
        ok("已关闭 1 个" in msg and "ukuismserver" not in msg and "cpis-panel-serv" not in msg,
           "回报数量为 1（只关普通软件，不含桌面组件）", msg)
    finally:
        for p in procs:
            if p.poll() is None:
                try:
                    p.kill()
                    p.wait(timeout=2)
                except Exception:
                    pass


def main():
    print("1.0.3“关闭软件误关桌面会话组件导致点关机无反应”修复自检")
    part_static()
    part_unit()
    part_real()
    print("\n总计：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
