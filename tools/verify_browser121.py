#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.121 自检：教师机本地打开网页/奇安信可信浏览器打不开的防护。

现场：教师机（管理端 3.1.119）桌面直接双击和“批量打开网页→本地打开”都打不开
  奇安信可信浏览器（Chromium 内核）。
包内相关隐患：
  1. start-manager.sh 把包内 Python 3.8 的 PYTHONHOME/PYTHONPATH 导成进程环境，
     管理端启动的浏览器/xdg-open/系统 python 辅助脚本会继承到错误运行时；
  2. 管理端“本地打开”把选中的多条网址在极短时间内连续调多次 openUrl/xdg-open，
     Chromium 多实例同时冷启动抢同一 profile 的 SingletonLock，容易卡成无窗口后台进程，
     之后桌面点浏览器也只转给这个卡住的实例；
  3. 用 sudo 启动管理端时降权分支把 XAUTHORITY 指到 /root/.Xauthority，且丢失
     XDG_RUNTIME_DIR / DBUS_SESSION_BUS_ADDRESS / WAYLAND_DISPLAY。
修复：
  - manager.py 启动即清掉自身环境里的 PYTHONHOME/PYTHONPATH；补全桌面会话环境
    （_ensure_desktop_env）；本地打开改为逐条错开（第一条 1.2s 冷启动，后续 450ms），
    QDesktopServices 失败时用干净环境 + 用户主目录作为 cwd 调 xdg-open 兜底；
  - start-manager.sh 降权时按目标用户 HOME 传 XAUTHORITY/XDG_RUNTIME_DIR/DBUS/WAYLAND。
"""
import os
import sys
import tempfile
import time
import types
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
# 故意先塞入包内 venv 风格的 Python 环境变量，导入管理端后应被清掉
os.environ["PYTHONHOME"] = "/tmp/lp_fake_venv"
os.environ["PYTHONPATH"] = "/tmp/lp_fake_venv/lib/python3.8/site-packages"
_TMP = tempfile.mkdtemp(prefix="lp_browser121_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
sys.path.insert(0, os.path.join(MGR, "common"))
sys.path.insert(0, MGR)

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


def part_import_and_static():
    print("\n[1. 静态检查 + 启动清掉 Python 包内环境]")
    import manager as m
    ok("PYTHONHOME" not in os.environ and "PYTHONPATH" not in os.environ,
       "管理端启动后清掉 PYTHONHOME/PYTHONPATH（子进程不再继承包内 Python 环境）",
       (os.environ.get("PYTHONHOME"), os.environ.get("PYTHONPATH")))
    src = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    ok('os.environ.pop("PYTHONHOME", None)' in src and 'os.environ.pop("PYTHONPATH", None)' in src,
       "代码显式清理两个环境变量")
    ok("def _ensure_desktop_env(env=None, uid=None)" in src
       and "DBUS_SESSION_BUS_ADDRESS" in src and "WAYLAND_DISPLAY" in src,
       "提供 _ensure_desktop_env 补全会话环境")
    ok("LOCAL_OPEN_GAP_MS = 1200" in src and "def _spawn_open_url(url)" in src
       and "QTimer.singleShot(int(gap), self._local_step)" in src,
       "本地打开逐条错开（QTimer 间隔），并有干净环境 xdg-open 兜底")
    ok("_ensure_desktop_env()" in src[src.index("def main():"):],
       "main() 启动时补全会话环境")

    sm = open(os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager",
                           "start-manager.sh"), encoding="utf-8").read()
    seg = sm[sm.index("# ---------- 以 root 运行时自动降回真实登录用户"):sm.index("选择解释器")]
    ok("_THOME=" in seg and "XAUTHORITY='$_XA'" in seg and "XDG_RUNTIME_DIR='$_RT'" in seg
       and "DBUS_SESSION_BUS_ADDRESS='$_DBA'" in seg and "WAYLAND_DISPLAY='$_WL'" in seg,
       "启动器 sudo 降权时按目标用户 HOME/会话传递 DISPLAY/XAUTHORITY/XDG/DBUS/WAYLAND")
    ok("${HOME}/.Xauthority" not in seg, "不再把 XAUTHORITY 指向 root 的 /root/.Xauthority")

    fx = os.path.join(ROOT, "dist", "资料", "教师机_奇安信浏览器打不开_修复.sh")
    ok(os.path.isfile(fx) and "qaxbrowser" in open(fx, encoding="utf-8").read(),
       "附带教师机浏览器修复脚本（先备份配置再重置）")
    return m


def part_desktop_env(m):
    print("\n[2. 桌面会话环境补全]")
    env = {}
    m._ensure_desktop_env(env, uid=os.getuid())
    rt = "/run/user/%d" % os.getuid()
    if os.path.isdir(rt):
        ok(env.get("XDG_RUNTIME_DIR") == rt, "缺 XDG_RUNTIME_DIR 时补成 /run/user/<uid>", env)
        if os.path.exists(os.path.join(rt, "bus")):
            ok(env.get("DBUS_SESSION_BUS_ADDRESS") == "unix:path=%s/bus" % rt,
               "缺 DBUS_SESSION_BUS_ADDRESS 时补上会话总线", env.get("DBUS_SESSION_BUS_ADDRESS"))
        ok(env.get("DISPLAY") == ":0", "缺 DISPLAY 时兜底 :0", env.get("DISPLAY"))
    else:
        ok(env.get("DISPLAY") == ":0", "无 /run/user 时仍兜底 DISPLAY", env)
    _rt_ok = tempfile.mkdtemp(prefix="lp_rt121_")
    keep = {"XDG_RUNTIME_DIR": _rt_ok, "DBUS_SESSION_BUS_ADDRESS": "unix:path=/my/bus",
            "WAYLAND_DISPLAY": "wayland-9", "DISPLAY": ":7"}
    e2 = dict(keep)
    m._ensure_desktop_env(e2, uid=os.getuid())
    ok(all(e2.get(k) == v for k, v in keep.items()), "已有环境变量不被覆盖", e2)


def part_spawn(m):
    print("\n[3. xdg-open 兜底：干净环境 + 用户主目录 cwd]")
    captured = {}

    class FakePopen(object):
        def __init__(self, args, **kw):
            captured["args"] = args
            captured["kw"] = kw

    os.environ["PYTHONHOME"] = "/tmp/lp_fake_venv2"
    os.environ["PYTHONPATH"] = "/tmp/lp_fake_bypass"
    try:
        with mock.patch("subprocess.Popen", FakePopen):
            ok(m._spawn_open_url("https://www.example.com/x") is True,
               "_spawn_open_url 返回成功")
    finally:
        os.environ.pop("PYTHONHOME", None)
        os.environ.pop("PYTHONPATH", None)
    args = captured.get("args") or []
    kw = captured.get("kw") or {}
    env = kw.get("env") or {}
    ok(args and str(args[0]).endswith("xdg-open") and args[-1] == "https://www.example.com/x",
       "调用 xdg-open + 目标网址", args)
    ok("PYTHONHOME" not in env and "PYTHONPATH" not in env,
       "子进程环境不带包内 PYTHONHOME/PYTHONPATH", list(env)[:3])
    ok(kw.get("cwd") == os.path.expanduser("~") and kw.get("start_new_session") is True,
       "浏览器子进程 cwd=用户主目录、独立会话", (kw.get("cwd"), kw.get("start_new_session")))
    ok(env.get("DISPLAY") and env.get("XDG_RUNTIME_DIR"),
       "子进程环境带 DISPLAY/XDG_RUNTIME_DIR", (env.get("DISPLAY"), env.get("XDG_RUNTIME_DIR")))

    with mock.patch("subprocess.Popen", side_effect=OSError("boom")):
        ok(m._spawn_open_url("https://x.example") is False, "启动异常时返回 False 不崩溃")


def part_sequential(m):
    print("\n[4. 多条网址逐条错开打开（不同时冷启动抢 profile 锁）]")
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
    opened, spawned = [], []

    class FakeDTS(object):
        @staticmethod
        def openUrl(u):
            opened.append(u.toString())
            return True

    class FakeWin(object):
        def log_event(self, *a):
            pass

    class FakeDlg(object):
        def __init__(self, urls):
            self._urls = urls
            self.status_text = ""
            self.win = FakeWin()
            self.status = types.SimpleNamespace(setText=self._set)
            self._local_queue = []
            self._local_opened = []
            self._local_failed = []
            self._local_first = True

        def _set(self, t):
            self.status_text = t

        def _selected_urls(self):
            return list(self._urls)

        def _open_local(self):
            return m.UrlLibraryDialog._open_local(self)

        def _local_step(self):
            return m.UrlLibraryDialog._local_step(self)

        def _finish_local_open(self):
            return m.UrlLibraryDialog._finish_local_open(self)

    orig_dts, orig_spawn, orig_gap = m.QDesktopServices, m._spawn_open_url, m.LOCAL_OPEN_GAP_MS
    m.QDesktopServices, m.LOCAL_OPEN_GAP_MS = FakeDTS, 20
    m._spawn_open_url = lambda u: spawned.append(u) or True
    try:
        dlg = FakeDlg(["https://a.example", "https://b.example", "https://c.example"])
        dlg._open_local()
        ok(opened == ["https://a.example"],
           "调用本地打开：只立即打开第一条（不再同时拉起全部）", opened)
        t0 = time.time()
        while len(opened) < 3 and time.time() - t0 < 1.5:
            app.processEvents()
            time.sleep(0.01)
        ok(opened == ["https://a.example", "https://b.example", "https://c.example"],
           "后续网址按间隔依次打开，顺序不变", opened)
        ok("已在本教师机打开 3 个网页" in dlg.status_text, "全部完成后状态栏汇总", dlg.status_text)

        # QDesktopServices 返回 False 时走 xdg-open 兜底
        opened.clear()
        spawned.clear()

        class BadDTS(object):
            @staticmethod
            def openUrl(u):
                return False

        m.QDesktopServices = BadDTS
        dlg2 = FakeDlg(["https://d.example"])
        dlg2._open_local()
        ok(spawned == ["https://d.example"] and "已在本教师机打开 1 个网页" in dlg2.status_text,
           "openUrl 失败自动用 xdg-open 兜底并计入已打开", (spawned, dlg2.status_text))
    finally:
        m.QDesktopServices, m._spawn_open_url, m.LOCAL_OPEN_GAP_MS = orig_dts, orig_spawn, orig_gap


def main():
    print("3.1.121 教师机本地打开浏览器/奇安信可信浏览器修复自检")
    m = part_import_and_static()
    part_desktop_env(m)
    part_spawn(m)
    part_sequential(m)
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
