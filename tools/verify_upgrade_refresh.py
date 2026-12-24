#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""升级后新代码立即生效自检（旧悬浮栏进程替换）：

  背景：旧版学生端悬浮栏是旧 agent 用 start_new_session 拉起的独立进程，
  升级/重启 agent 时不会退出；新 agent 若看到"已有 studentbar 在跑"就不再
  启动新版，导致装完新包界面仍是旧的（现场"没更新成功/悬浮条还是拖不动"）。

验证：
  1. 当前版本悬浮栏启动会写 studentbar.pid（含 pid + VERSION）；
  2. agent 能识别出没有 pid 文件 / 版本不一致的旧悬浮栏进程并结束它；
  3. 版本一致的当前悬浮栏进程不会被误杀；
  4. 安装脚本升级后会停止旧 agent、清理旧悬浮栏等辅助进程再启动新 agent；
  5. agent 启动时就会清理旧悬浮栏并立即拉起新版，不等网络也不等整机重启。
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
POSTINST = os.path.join(ROOT, "build", "client", "DEBIAN", "postinst")
PY = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable
sys.path.insert(0, CLI)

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
    tmp = tempfile.mkdtemp(prefix="lp_upgrade_")
    procs = []
    try:
        ver = ""
        vf = os.path.join(CLI, "VERSION")
        if os.path.isfile(vf):
            ver = open(vf, encoding="utf-8").read().strip()
        ok(bool(ver), "构建树存在 VERSION", ver)

        # ---- 1. 悬浮栏写 pid 文件 ----
        print("== 1. 悬浮栏启动写 pid 文件（含 pid + 版本） ==")
        conf = os.path.join(tmp, "conf.json")
        tok = os.path.join(tmp, "tok")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump({"server": "http://127.0.0.1:1", "room": "机房1"}, f)
        with open(tok, "w", encoding="utf-8") as f:
            f.write("abc")
        env = dict(os.environ, LABPROTECT_CONF=conf, LABPROTECT_TOKEN_FILE=tok,
                   QT_QPA_PLATFORM="offscreen", NO_PROXY="*",
                   PYTHONPATH=CLI)
        code = ("import sys; sys.path.insert(0, %r); import studentbar; "
                "studentbar.write_pid_file()" % CLI)
        r = subprocess.run([PY, "-c", code], capture_output=True, text=True,
                           env=env, timeout=30)
        pidf = os.path.join(tmp, "studentbar.pid")
        info = {}
        try:
            info = json.load(open(pidf, encoding="utf-8"))
        except Exception:
            pass
        ok(r.returncode == 0 and int(info.get("pid") or 0) > 0
           and info.get("version") == ver,
           "write_pid_file 写入 pid 与当前 VERSION", info)

        # ---- 2/3. agent 识别并替换旧版悬浮栏 ----
        print("== 2. agent 识别旧版悬浮栏并结束它 / 不误杀当前版本 ==")
        import agent
        agent.TOKEN_FILE = tok
        fake_dir = os.path.join(tmp, "fake")
        os.makedirs(fake_dir, exist_ok=True)
        fake = os.path.join(fake_dir, "studentbar.py")
        with open(fake, "w", encoding="utf-8") as f:
            f.write("import time\ntime.sleep(120)\n")

        def spawn_fake():
            p = subprocess.Popen([PY, fake], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            procs.append(p)
            return p

        real_scan = agent._studentbar_pids

        def wait_pid(pid, alive=True, timeout=3.0):
            end = time.time() + timeout
            while time.time() < end:
                is_alive = pid in real_scan()
                if is_alive == alive:
                    return True
                time.sleep(0.05)
            return False

        # 旧版：没有 pid 文件
        try:
            os.remove(pidf)
        except Exception:
            pass
        p1 = spawn_fake()
        ok(wait_pid(p1.pid, True), "模拟旧版悬浮栏进程已启动", p1.pid)
        # 只允许操作测试自己拉起的进程，避免误伤机器上其它进程
        agent._studentbar_pids = lambda: [x for x in real_scan() if x == p1.pid]
        killed = agent.restart_stale_studentbar()
        ok(killed is True and wait_pid(p1.pid, False),
           "无 pid 文件（旧版）的悬浮栏进程被识别并结束")

        # 当前版本：pid 文件版本一致 → 不杀
        p2 = spawn_fake()
        ok(wait_pid(p2.pid, True), "第二个模拟进程已启动", p2.pid)
        agent._studentbar_pids = lambda: [x for x in real_scan() if x == p2.pid]
        with open(pidf, "w", encoding="utf-8") as f:
            json.dump({"pid": p2.pid, "version": ver}, f)
        killed2 = agent.restart_stale_studentbar()
        ok(killed2 is False and wait_pid(p2.pid, True, 0.4),
           "版本一致的当前悬浮栏不会被误杀")

        # 版本不一致 → 杀
        with open(pidf, "w", encoding="utf-8") as f:
            json.dump({"pid": p2.pid, "version": "0.0.0-old"}, f)
        killed3 = agent.restart_stale_studentbar()
        ok(killed3 is True and wait_pid(p2.pid, False),
           "版本号不一致的悬浮栏进程被结束（等待拉起新版）")
        agent._studentbar_pids = real_scan

        # ---- 4. postinst 升级刷新 ----
        print("== 3. 安装脚本升级后停止旧服务、清理旧辅助进程再启动 ==")
        s_post = open(POSTINST, encoding="utf-8").read()
        ok("timeout 8 systemctl stop labprotect-agent.service" in s_post,
           "postinst 先停止旧 agent 服务")
        ok("systemctl start labprotect-agent.service" in s_post,
           "postinst 再启动新的 agent 服务（不再只是 start 空操作）")
        ok("/opt/labprotect/studentbar\\.py" in s_post
           and "pkill -f" in s_post,
           "postinst 清理旧悬浮栏等辅助进程（防止旧界面继续跑）")
        idx_stop = s_post.index("timeout 8 systemctl stop labprotect-agent.service")
        idx_start = s_post.index("systemctl start labprotect-agent.service", idx_stop)
        idx_kill = s_post.index("pkill -f")
        ok(idx_stop < idx_kill < idx_start, "停止 → 清旧进程 → 启动 顺序正确")

        # ---- 5. agent 启动即替换并拉起 ----
        print("== 4. agent 启动即替换旧悬浮栏并拉起新版 ==")
        src = open(os.path.join(CLI, "agent.py"), encoding="utf-8").read()
        ok(src.count("restart_stale_studentbar()") >= 3,
           "agent 定义并在启动/主循环中调用 restart_stale_studentbar")
        ml = src[src.index("def main_loop():"):]
        head = ml[:ml.index("while True:")]
        ok("restart_stale_studentbar()" in head and "ensure_studentbar()" in head,
           "main_loop 进入网络循环前就替换旧悬浮栏并立刻拉起新版")
    finally:
        for p in procs:
            try:
                if p.poll() is None:
                    p.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
