#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.104 自检：学生机卡顿/鼠标延迟——轮询狂建短连接 + 反复重建 Qt。

现场：教师端装好后学生机鼠标能动/能点但延迟大（尤其刚装好）。
本机（522-XSJ-02-pc）实查：
  - `journalctl -k` 里每分钟约 2500 行 `TCP: do_tcp_setsockopt ... python3.8`
    （pid 是 agent 的两个键鼠轮询线程）：`requests.get/post` 每次新建 Session →
    新建 TCP 连接 → 每次 setsockopt 都触发麒麟内核 printk，刷爆内核日志、拖慢整机。
  - 两个轮询线程（input_sync_loop / rc_loop）每 60ms 各请求一次（33 次/秒/台）；
  - 截图线程每 1.5 秒调 capture_screen()，而 capture_screen 里
    `QApplication.instance() or QApplication([])` 每次都会重建 Qt 应用
    （journal 里每 1.5 秒一条 `QStandardPaths: XDG_RUNTIME_DIR not set`）。

3.1.104 修复：
  1. agent 全局 `_sess()`：按线程复用 requests.Session（HTTP 长连接），
     所有 requests.get/post 改走 `_sess()`，不再每个请求新建 TCP 连接。
  2. 服务端 `/api/input_poll` 支持长轮询 `wait=秒`（≤3s）：无事件时挂起等待，
     有事件立刻返回；学生端轮询带 wait=1.5，空闲时 ~0.6 次/秒/线程（原 16.7 次/秒）。
     旧客户端不带 wait → 行为不变；新客户端连旧服务端 → 立即返回 + 原 60ms sleep 兜底。
  3. capture_screen 用 `_shot_qapp()` 全局只建一次 QApplication（不再每 1.5 秒重建）。

自检：
  [1] 静态：无裸 requests.get/post；wait 参数与 _shot_qapp 到位。
  [2] 真实服务端：/api/input_poll 长轮询 —— 无事件时 ~wait 秒才回；
      等待期间来了事件会立刻被唤醒返回（不必等满）；不带 wait 立即返回。
  [3] 实测客户端（agent._sess）复用连接：连续请求只有 1 条 TCP 连接
      （用服务端日志或连接计数验证：这里直接验证 Session 对象是同一实例）。
"""
import os
import sys
import json
import time
import shutil
import tempfile
import subprocess
import threading
import http.client
import urllib.request
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
AGENT = os.path.join(ROOT, "agent")
sys.path.insert(0, MGR)
sys.path.insert(0, os.path.join(MGR, "common"))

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
    ag = open(os.path.join(AGENT, "agent.py"), encoding="utf-8").read()
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()
    ok("def _sess" in ag and "requests.Session()" in ag,
       "agent 定义 _sess()（按线程复用 requests.Session）")
    # 排除 _sess 定义里的 requests.Session() 与注释
    naked = 0
    for i, line in enumerate(ag.splitlines(), 1):
        s = line.strip()
        if s.startswith("#"):
            continue
        if ("requests.get(" in s or "requests.post(" in s) and not s.startswith(("以前", "   以前")):
            if "def " in s or "import" in s:
                continue
            naked += 1
    ok(naked == 0, "agent 里已无裸 requests.get/post（全部走 _sess() 长连接）", "裸调用=%d" % naked)
    ok('"wait": 1.5' in ag and ag.count('"wait": 1.5') >= 2,
       "两个 input_poll 轮询都带 wait=1.5（长轮询）")
    # 仅看代码行（注释/说明里提到旧写法不算）
    code_bad = [l for l in ag.splitlines()
                if "QApplication.instance() or QApplication([])" in l
                and not l.strip().startswith("#") and "以前" not in l]
    ok("def _shot_qapp" in ag and "_app = _shot_qapp()" in ag and not code_bad,
       "capture_screen 使用全局复用的 _shot_qapp()（不再每次重建 QApplication）",
       code_bad[:1])
    ok('req.query.get("wait"' in sv and "deadline = time.time() + wait" in sv,
       "server /api/input_poll 支持 wait 长轮询")


def start_server(workdir, data, port):
    env = dict(os.environ, LABPROTECT_DATA=data, LABPROTECT_PORT=str(port), NO_PROXY="*")
    log = open(os.path.join(workdir, "srv104.log"), "w")
    p = subprocess.Popen(["/usr/bin/python3", os.path.join(workdir, "server.py")],
                         env=env, stdout=log, stderr=subprocess.STDOUT)
    return p


def api(base, method, path, body=None, token=None, timeout=8):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return -1, {"error": repr(e)}


def part_longpoll():
    print("\n[2. 真实服务端：/api/input_poll 长轮询行为]")
    workdir = tempfile.mkdtemp(prefix="lp_p104_")
    try:
        shutil.copy(os.path.join(MGR, "server.py"), os.path.join(workdir, "server.py"))
        shutil.copytree(os.path.join(MGR, "common"), os.path.join(workdir, "common"))
        data = os.path.join(workdir, "data")
        os.makedirs(data, exist_ok=True)
        port = 18662
        base = "http://127.0.0.1:%d" % port
        p = start_server(workdir, data, port)
        try:
            ok_wait = False
            for _ in range(40):
                st, d = api(base, "GET", "/api/health")
                if st == 200:
                    ok_wait = True
                    break
                time.sleep(0.25)
            ok(ok_wait, "服务端启动 /api/health 200")
            # 初始密码
            pw = ""
            for cand in (os.path.join(data, "initial-password"), "/etc/labprotect/initial-password"):
                if os.path.isfile(cand):
                    try:
                        pw = open(cand, encoding="utf-8").read().strip()
                        break
                    except Exception:
                        pass
            st, d = api(base, "POST", "/api/login", {"password": pw})
            token = (d or {}).get("token", "")
            ok(st == 200 and bool(token), "管理员登录拿到会话 token")

            tok = "t104"
            st, d = api(base, "POST", "/api/input_push",
                        {"tokens": [tok], "events": [{"t": "move", "x": 10, "y": 20}]},
                        token=token)
            ok(st == 200 and d.get("ok"), "input_push 写入一条事件")

            st, d = api(base, "GET", "/api/input_poll?token=%s&since=0&wait=0" % tok, timeout=5)
            evs = d.get("events") or []
            seq = int(d.get("seq") or 0)
            ok(st == 200 and len(evs) == 1 and evs[0].get("t") == "move",
               "不带 wait：立即返回已有事件", evs)

            # 无新事件：带 wait=0.8 应挂起约 0.8 秒才返回空
            t0 = time.time()
            st, d = api(base, "GET", "/api/input_poll?token=%s&since=%d&wait=0.8" % (tok, seq), timeout=5)
            dt = time.time() - t0
            ok(st == 200 and not (d.get("events") or []) and 0.6 <= dt <= 2.5,
               "无事件时 wait=0.8 会挂起等待（约 0.8s 才返回）", "耗时 %.2fs" % dt)

            # 长轮询等待中来了新事件 → 立刻唤醒返回（远小于 wait=3）
            box = {}

            def poll():
                t = time.time()
                st2, d2 = api(base, "GET", "/api/input_poll?token=%s&since=%d&wait=3" % (tok, seq),
                              timeout=8)
                box["dt"] = time.time() - t
                box["d"] = d2

            th = threading.Thread(target=poll)
            th.start()
            time.sleep(0.3)
            api(base, "POST", "/api/input_push",
                {"tokens": [tok], "events": [{"t": "mdown", "btn": "1", "x": 11, "y": 21}]},
                token=token)
            th.join(timeout=5)
            ok(box.get("dt", 99) < 1.2, "等待中来了事件 → 立刻被唤醒返回（没等满 wait=3）",
               "耗时 %.2fs" % box.get("dt", -1))
            evs2 = (box.get("d") or {}).get("events") or []
            ok(any(e.get("t") == "mdown" for e in evs2), "被唤醒后拿到了新事件", evs2)

            # 不带 wait 轮询立即返回（兼容旧客户端）
            t0 = time.time()
            api(base, "GET", "/api/input_poll?token=%s&since=%d" % (tok, int(box.get("d", {}).get("seq", 0))), timeout=5)
            ok(time.time() - t0 < 0.5, "不带 wait（旧客户端）仍立即返回")
        finally:
            p.terminate()
            try:
                p.wait(timeout=3)
            except Exception:
                p.kill()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def part_session_reuse():
    print("\n[3. _sess() 同一线程复用同一 Session；不同线程各自独立]")
    import requests
    # 不导入整个 agent（会依赖 protect/security 等同目录模块）——按源码片段单独验证函数
    src = open(os.path.join(AGENT, "agent.py"), encoding="utf-8").read()
    start = src.index("_HTTP_LOCAL = threading.local()")
    end = src.index("def ", src.index("def _sess()"))  # 下一个 def 之前
    # 取 _sess 定义（到 return s 之后）
    seg_end = src.index("return s", start) + len("return s")
    seg = src[start:seg_end]
    ns = {"threading": threading, "requests": requests}
    exec(seg, ns)  # noqa
    _sess = ns["_sess"]
    a1, a2 = _sess(), _sess()
    ok(a1 is a2, "同线程两次调用返回同一个 Session（长连接复用）")
    other = {}

    def tfn():
        other["s"] = _sess()
    th = threading.Thread(target=tfn)
    th.start()
    th.join()
    ok(other.get("s") is not None and other.get("s") is not a1,
       "不同线程各用各自的 Session（线程安全）")


def main():
    part_static()
    part_longpoll()
    part_session_reuse()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
