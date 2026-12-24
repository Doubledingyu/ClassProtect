#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.1 自检：修复升级/重启后学生端悬浮栏被误判“旧版”反复杀掉、点击无反应。

根因：restart_stale_studentbar 只凭 studentbar.pid 判断版本；升级(3.1.x→1.0.0)或
重启后该文件可能是上一轮残留（pid/版本都对不上），而 ensure_studentbar 刚拉起的
新悬浮栏还在导入 PyQt5、尚未写 pid 文件，主循环每 5 秒调用一次就直接把它当旧版
杀掉再拉起，反复循环；学生点悬浮栏时进程正被替换，表现为点击没反应。

修复：
  - 记录本进程刚拉起的悬浮栏 pid+时间（_STUDENTBAR_LAUNCH），启动宽限期 60 秒内不误杀；
  - 没有悬浮栏进程时清理遗留 pid 文件；刚拉起且 pid 文件为旧残留时也先清掉；
  - ensure_studentbar 记录子进程 pid/时间；stop_studentbar 清记录；
  - studentbar.main() 开头（QApplication 之前）就写 pid 文件，并改为原子写入。
"""
import json
import os
import subprocess
import sys
import tempfile
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
PY = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable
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
    print("\n[1. 静态检查：启动宽限期 / 清理遗留 pid / 原子写入 / 尽早写 pid]")
    ag = open(os.path.join(CLI, "agent.py"), encoding="utf-8").read()
    sb = open(os.path.join(CLI, "studentbar.py"), encoding="utf-8").read()
    ok('_STUDENTBAR_LAUNCH = {"pid": 0, "ts": 0.0}' in ag
       and "_STUDENTBAR_START_GRACE = 60.0" in ag,
       "agent 记录刚拉起悬浮栏的 pid/时间并设 60 秒启动宽限期")
    seg = ag[ag.index("def restart_stale_studentbar():"):ag.index("def stop_studentbar():")]
    ok("if not pids:" in seg and "os.remove(_studentbar_pid_file())" in seg
       and "return False" in seg,
       "没有悬浮栏进程时清理上一轮残留的 studentbar.pid")
    ok("if sp_pid in pids and (now - sp_ts) < _STUDENTBAR_START_GRACE:" in seg
       and "if rec_pid not in pids:" in seg,
       "刚拉起、处于启动宽限期内的新悬浮栏不当作旧版杀掉，并清掉不匹配的旧 pid 文件")
    ok('_STUDENTBAR_LAUNCH["pid"] = int(getattr(proc, "pid", 0) or 0)' in ag
       and '_STUDENTBAR_LAUNCH["ts"] = time.time()' in ag,
       "ensure_studentbar 记录拉起的悬浮栏子进程 pid 与时间")
    sstop = ag[ag.index("def stop_studentbar():"):ag.index("def ensure_studentbar():")]
    ok('_STUDENTBAR_LAUNCH["pid"] = 0' in sstop, "stop_studentbar 清空启动记录")
    ok('tmp = p + ".tmp.%d" % os.getpid()' in sb and "os.replace(tmp, p)" in sb
       and "os.fsync(f.fileno())" in sb,
       "studentbar.write_pid_file 改为临时文件 + fsync + os.replace 原子写入")
    mseg = sb[sb.index("def main():"):]
    ok(mseg.index("write_pid_file()") < mseg.index("QApplication(sys.argv[:1])"),
       "studentbar.main() 在创建 QApplication 之前就写 pid 文件")


def part_live():
    print("\n[2. 真实进程验证：残留 pid + 新悬浮栏启动中不被误杀 / 旧版仍替换]")
    tmp = tempfile.mkdtemp(prefix="lp_stale101_")
    procs = []
    try:
        conf = os.path.join(tmp, "conf.json")
        tok = os.path.join(tmp, "tok")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump({"server": "http://127.0.0.1:1", "room": "机房1"}, f)
        with open(tok, "w", encoding="utf-8") as f:
            f.write("abc")
        os.environ["LABPROTECT_CONF"] = conf
        os.environ["LABPROTECT_TOKEN_FILE"] = tok
        sys.path.insert(0, CLI)
        import agent
        agent.TOKEN_FILE = tok
        agent.CONF = conf
        pidf = os.path.join(tmp, "studentbar.pid")
        ver = ""
        vf = os.path.join(CLI, "VERSION")
        if os.path.isfile(vf):
            ver = open(vf, encoding="utf-8").read().strip()
        ok(bool(ver), "构建树存在 VERSION", ver)

        fake_dir = os.path.join(tmp, "fake")
        os.makedirs(fake_dir, exist_ok=True)
        fake = os.path.join(fake_dir, "studentbar.py")
        with open(fake, "w", encoding="utf-8") as f:
            f.write("import time\ntime.sleep(120)\n")

        real_scan = agent._studentbar_pids

        def spawn():
            p = subprocess.Popen([PY, fake], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            procs.append(p)
            return p

        def wait_pid(pid, alive=True, timeout=3.0):
            end = time.time() + timeout
            while time.time() < end:
                if (pid in real_scan()) == alive:
                    return True
                time.sleep(0.05)
            return False

        # A. 残留 pid 文件 + 当前没有悬浮栏进程（重启/升级启动现场）→ 只清残留，不杀
        with open(pidf, "w", encoding="utf-8") as f:
            json.dump({"pid": 99999, "version": "3.1.128"}, f)
        agent._studentbar_pids = lambda: []
        ok(agent.restart_stale_studentbar() is False and not os.path.exists(pidf),
           "无悬浮栏进程时清理上一轮残留 pid 文件（不再误判）")

        # B. 新悬浮栏刚拉起（启动中、尚未写 pid），pid 文件还是旧残留 → 宽限期内不杀
        p1 = spawn()
        wait_pid(p1.pid, True)
        with open(pidf, "w", encoding="utf-8") as f:
            json.dump({"pid": 5538, "version": "3.1.128"}, f)
        agent._STUDENTBAR_LAUNCH = {"pid": p1.pid, "ts": time.time()}
        agent._studentbar_pids = lambda: [x for x in real_scan() if x == p1.pid]
        ok(agent.restart_stale_studentbar() is False and wait_pid(p1.pid, True, 0.5),
           "刚拉起、还在启动中的新悬浮栏不会被当成旧版杀掉（点击可正常响应）", p1.pid)
        ok(not os.path.exists(pidf),
           "旧残留 pid 文件已清掉，留给新悬浮栏写入自己的 pid + 版本")

        # C. 新悬浮栏已写好 pid + 当前版本 → 不杀（即使启动记录过期）
        agent._STUDENTBAR_LAUNCH = {"pid": 0, "ts": 0.0}
        with open(pidf, "w", encoding="utf-8") as f:
            json.dump({"pid": p1.pid, "version": ver, "ts": time.time()}, f)
        ok(agent.restart_stale_studentbar() is False and wait_pid(p1.pid, True, 0.5),
           "pid 文件版本一致的当前悬浮栏不会被误杀")

        # D. 旧版本进程（不是本进程刚拉起的）→ 仍会被识别并替换
        with open(pidf, "w", encoding="utf-8") as f:
            json.dump({"pid": p1.pid, "version": "3.1.128"}, f)
        killed = agent.restart_stale_studentbar()
        ok(killed is True and wait_pid(p1.pid, False),
           "pid 文件版本不一致的旧悬浮栏仍会被结束并拉起新版", p1.pid)
        ok(not os.path.exists(pidf) and agent._STUDENTBAR_LAUNCH.get("pid") == 0,
           "结束旧悬浮栏后清掉 pid 文件与启动记录")

        # E. 升级/重启场景连续多轮检查：宽限期内重复调用也不会杀新悬浮栏
        p2 = spawn()
        wait_pid(p2.pid, True)
        agent._STUDENTBAR_LAUNCH = {"pid": p2.pid, "ts": time.time()}
        agent._studentbar_pids = lambda: [x for x in real_scan() if x == p2.pid]
        r = [agent.restart_stale_studentbar() for _ in range(4)]
        ok(all(x is False for x in r) and wait_pid(p2.pid, True, 0.5),
           "主循环连续多轮检查期间新悬浮栏持续存活（不再“杀掉→重启”循环）")
        with open(pidf, "w", encoding="utf-8") as f:
            json.dump({"pid": p2.pid, "version": ver, "ts": time.time()}, f)
        ok(agent.restart_stale_studentbar() is False and wait_pid(p2.pid, True, 0.3),
           "新悬浮栏写入 pid 后转为正常当前版本")

        # F. ensure_studentbar 记录启动 pid/时间（用假 Popen，不真起界面）
        class _FakeProc:
            pid = 43210
        called = {}

        def _fake_popen(args, **kw):
            called["args"] = args
            return _FakeProc()

        agent._studentbar_pids = lambda: []
        agent.load_conf = lambda: {"server": "http://127.0.0.1:1"}
        agent.ensure_display = lambda: None
        orig_popen = agent.subprocess.Popen
        agent.subprocess.Popen = _fake_popen
        try:
            t0 = time.time()
            r = agent.ensure_studentbar()
            ok(r is True and agent._STUDENTBAR_LAUNCH.get("pid") == 43210
               and float(agent._STUDENTBAR_LAUNCH.get("ts") or 0) >= t0 - 1,
               "ensure_studentbar 拉起后记录子进程 pid 与时间", agent._STUDENTBAR_LAUNCH)
        finally:
            agent.subprocess.Popen = orig_popen
            agent._studentbar_pids = real_scan

        # G. studentbar.write_pid_file 原子写入：文件完整、版本正确、无残留 tmp
        env = dict(os.environ, LABPROTECT_CONF=conf, LABPROTECT_TOKEN_FILE=tok,
                   QT_QPA_PLATFORM="offscreen", NO_PROXY="*", PYTHONPATH=CLI)
        code = ("import sys; sys.path.insert(0, %r); import studentbar; "
                "studentbar.write_pid_file()" % CLI)
        r = subprocess.run([PY, "-c", code], capture_output=True, text=True,
                           env=env, timeout=30)
        info = {}
        try:
            info = json.load(open(pidf, encoding="utf-8"))
        except Exception:
            pass
        leftovers = [x for x in os.listdir(tmp) if ".tmp." in x]
        ok(r.returncode == 0 and int(info.get("pid") or 0) > 0
           and info.get("version") == ver and not leftovers,
           "write_pid_file 原子写入：JSON 完整、版本为当前版本、无临时文件残留",
           (info.get("version"), leftovers))
    finally:
        for p in procs:
            try:
                p.kill()
            except Exception:
                pass
        try:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass


def main():
    print("1.0.1 学生端悬浮栏升级后点击无反应（被误判旧版反复杀掉）修复自检")
    part_static()
    part_live()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
