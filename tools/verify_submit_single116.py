#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.116 自检：学生端「交作业」窗口单实例（连点多次只开一个）。

现场：学生连点几次「交作业」，弹出好几个一模一样的文件提交窗口。
修复：
  - collect_dialog.py 增加进程级单实例锁（XDG_RUNTIME_DIR/labprotect-collect-<uid>.lock，
    flock 非阻塞），窗口已开着时第二个进程直接退出并尽量把已有窗口提到最前；
  - studentbar.on_submit：本栏拉起的提交窗口进程还活着（_submit_running），或桌面上已有
    提交窗口（_collect_window_open，含 agent 被老师发起收集时拉起的）就直接返回，不重复拉起；
  - agent.collect_file：发现提交窗口已开着也不再重复弹第二个。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
_TMP = tempfile.mkdtemp(prefix="lp_submit116_")
_RTD = os.path.join(_TMP, "run")
os.makedirs(_RTD, exist_ok=True)
os.environ["XDG_RUNTIME_DIR"] = _RTD
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")
os.environ["LABPROTECT_BAR_POS"] = os.path.join(_TMP, "bar_pos.json")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
with open(os.environ["LABPROTECT_CONF"], "w", encoding="utf-8") as _f:
    json.dump({"server": "http://127.0.0.1:1", "room": "测试"}, _f)
with open(os.environ["LABPROTECT_TOKEN_FILE"], "w", encoding="utf-8") as _f:
    _f.write("tok116")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, CLI)
sys.path.insert(0, os.path.join(ROOT, "tools"))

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


def part_static():
    print("\n[1. 静态检查]")
    sb = open(os.path.join(CLI, "studentbar.py"), encoding="utf-8").read()
    cd = open(os.path.join(CLI, "collect_dialog.py"), encoding="utf-8").read()
    ag = open(os.path.join(ROOT, "agent", "agent.py"), encoding="utf-8").read()
    ok("def acquire_single_instance" in cd and "LOCK_EX | fcntl.LOCK_NB" in cd
       and "labprotect-collect-" in cd,
       "collect_dialog.py 有进程级单实例锁（flock 非阻塞）")
    ok('"reused": True' in cd and "activate_existing_window" in cd,
       "第二个提交窗口进程直接退出并尝试把已有窗口提到最前")
    ok("def _submit_running" in sb and "def _collect_window_open" in sb
       and "if self._submit_running() or self._collect_window_open():" in sb,
       "studentbar 点「交作业」前检查已有窗口，已开着不重复拉起")
    ok("labprotect-collect-%d.lock" in ag and "未重复弹出" in ag,
       "agent.collect_file 发现提交窗口已开着也不再弹第二个")


def part_real_lock():
    print("\n[2. 真实进程：提交窗口单实例锁")
    script = os.path.join(CLI, "collect_dialog.py")
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", LP_COLLECT_NOBOX="1",
               XDG_RUNTIME_DIR=_RTD)
    p1 = subprocess.Popen(["/usr/bin/python3", script, "--server", "http://127.0.0.1:1",
                           "--token", "t"], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p2 = None
    p3 = None
    try:
        time.sleep(1.6)
        ok(p1.poll() is None, "第一个提交窗口正常驻留打开")
        t0 = time.time()
        p2 = subprocess.run(["/usr/bin/python3", script, "--server", "http://127.0.0.1:1",
                             "--token", "t"], env=env, capture_output=True, timeout=10)
        dt = time.time() - t0
        out = (p2.stdout or b"").decode("utf-8", "ignore")
        ok(p2.returncode == 0 and '"reused": true' in out.replace(": true", ": true")
           and "已经打开" in out,
           "窗口已开着时再启动第二个实例：立即退出并回报“未重复打开”",
           "rc=%s %.2fs %s" % (p2.returncode, dt, out.strip()[:80]))
        ok(dt < 2.0 and p1.poll() is None,
           "第二个实例不与第一个抢窗口，原窗口继续保留", "%.2fs" % dt)
    finally:
        try:
            p1.terminate()
            p1.wait(timeout=3)
        except Exception:
            try:
                p1.kill()
            except Exception:
                pass
    time.sleep(0.4)
    try:
        p3 = subprocess.Popen(["/usr/bin/python3", script, "--server", "http://127.0.0.1:1",
                               "--token", "t"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        time.sleep(1.6)
        ok(p3.poll() is None,
           "旧窗口关闭后锁自动释放，之后可以重新打开提交窗口")
    finally:
        if p3 is not None:
            try:
                p3.terminate()
                p3.wait(timeout=3)
            except Exception:
                try:
                    p3.kill()
                except Exception:
                    pass


def part_bar_guard():
    print("\n[3. 学生端连点「交作业」按钮：只拉起一个窗口")
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
    import studentbar as sb
    sb.StudentBar.tick = lambda self: None
    bar = sb.StudentBar()
    bar.folded = True
    bar.show()
    bar.expand()
    for _ in range(3):
        app.processEvents()

    calls = []

    class _FakeProc(object):
        def __init__(self, rc=None):
            self.rc = rc
        def poll(self):
            return self.rc

    orig_popen = subprocess.Popen

    def fake_popen(args, **kw):
        calls.append(list(args))
        return _FakeProc(None)

    def n_collect():
        return sum(1 for a in calls if any("collect_dialog.py" in str(x) for x in a))

    subprocess.Popen = fake_popen
    try:
        # 连续点 3 次「交作业」按钮
        for _ in range(3):
            bar.b_sub.click()
            app.processEvents()
        ok(n_collect() == 1,
           "连点 3 次「交作业」只拉起 1 个提交窗口进程（旧版会开 3 个）", n_collect())
        ok(bar._submit_running() is True, "提交窗口打开期间标记为占用，悬浮栏不收起")
        # 提交窗口关掉后再点：可以重新打开
        bar._submit_proc.rc = 0
        bar.b_sub.click()
        app.processEvents()
        ok(n_collect() == 2,
           "上一个提交窗口关闭后，再点「交作业」可正常重新打开", n_collect())

        # 桌面上已有 agent 拉起的提交窗口（锁被占用）：点「交作业」不再拉起新进程
        calls.clear()
        bar._submit_proc = None
        lockp = os.path.join(_RTD, "labprotect-collect-%d.lock" % os.getuid())
        holder = orig_popen(["/usr/bin/python3", "-c",
                                   "import fcntl,sys,time;"
                                   "fd=open(%r,'a+');"
                                   "fcntl.flock(fd, fcntl.LOCK_EX);"
                                   "print('locked', flush=True); time.sleep(8)" % lockp],
                                  stdout=subprocess.PIPE, text=True)
        try:
            holder.stdout.readline()
            ok(bar._collect_window_open() is True,
               "能检测到桌面上已存在「文件提交」窗口（flock 被占用）")
            bar.b_sub.click()
            app.processEvents()
            ok(n_collect() == 0,
               "已有提交窗口时点「交作业」不再拉起第二个进程", n_collect())
        finally:
            holder.terminate()
            try:
                holder.wait(timeout=3)
            except Exception:
                holder.kill()
        time.sleep(0.3)
        ok(bar._collect_window_open() is False,
           "已有提交窗口关闭后检测恢复为空闲")
        bar.b_sub.click()
        app.processEvents()
        ok(n_collect() == 1, "窗口关闭后点「交作业」恢复可打开", n_collect())
    finally:
        subprocess.Popen = orig_popen
        try:
            bar.close()
        except Exception:
            pass


def main():
    try:
        part_static()
        part_real_lock()
        part_bar_guard()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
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
