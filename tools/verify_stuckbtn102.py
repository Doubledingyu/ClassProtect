#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.2 自检：修复“学生机鼠标左键点不动、键盘也不能用，右键点一下才恢复”。

现象（现场）：学生机本地左键点击/拖动没反应，键盘输入也到不了窗口；右键单击
一下或补发一次抬起就恢复正常。

根因：远程控制/键鼠同步通过 XTEST（xdotool 常驻管道）注入按下/抬起；升级重启、
老师端/管理端崩溃或断网时若正好按着鼠标，“mousedown 1” 已经发出但“mouseup 1”
再也发不过来。XWayland 的 XTEST 按键状态不随客户端退出清零，KWin 一直认为
左键按着（focusUpdatesBlocked）→ 指针焦点冻结：左键点不动、键盘焦点也不更新
（键盘打了字没反应）。补发抬起（右键点一下/点一次 xdotool 松开）即恢复。

1.0.2 修复：
  - x11pointer：新连接/新进程启动时先补发左中右键抬起（清上一进程遗留卡键）；
    release_all 补发左中右键抬起并清状态；记录按下的键，按下超过 25 秒未抬起可发现；
  - agent：启动 release_stale_input_state 无条件补发 XTEST 抬起；
    退出/SIGTERM 前先补发抬起；管理端心跳连续失败 2 次补发抬起；
    rc_loop / input_sync_loop 轮询失败超过 3 秒补发抬起（断网/崩溃时 mup 丢失）；
    主循环兜底 _heal_stale_pointer（按下超 25 秒自动松开）；丢弃指针前先松开；
  - 服务端 /api/input_clear 清空事件时补一条 reset 事件，学生端收到后松开鼠标键
    （打开/关闭远程控制窗口时自动清理）。
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
MGR = os.path.join(ROOT, "manager")
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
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


def api(base, method, path, obj=None, token="", timeout=6.0):
    data = None if obj is None else json.dumps(obj).encode("utf-8")
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
        if method.upper() == "POST":
            h["X-Nonce"] = secrets.token_hex(12)
            h["X-Ts"] = "%.3f" % time.time()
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


def part_static():
    print("\n[1. 静态检查：X11 启动自愈 / 退出与断线松键 / 服务端 reset]")
    xp = open(os.path.join(AGENT, "x11pointer.py"), encoding="utf-8").read()
    ag = open(os.path.join(AGENT, "agent.py"), encoding="utf-8").read()
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()

    ok('for _b in (1, 2, 3):\n                self._xdo.send("mouseup %d" % _b)' in xp
       and "残留的按下会让" in xp,
       "x11pointer.open() 连接后先补发左中右键抬起（清上一进程遗留卡键）")
    rel = xp[xp.index("def release_all(self):"):xp.index("def pressed_stale(")]
    ok("self._down = set()" in rel and "for _b in (1, 2, 3):" in rel
       and "self._xdo.send(\"mouseup %d\" % _b)" in rel,
       "release_all 补齐左中右键抬起并清按下状态")
    ok("def pressed_stale(self, limit=25.0)" in xp
       and "down_set.add(n)" in xp and "down_set.discard(n)" in xp,
       "按下的键有跟踪，按下超过 25 秒未抬起可被发现")

    ok("def _release_x11_pointer(force=False):" in ag
       and "if obj is None and force:" in ag
       and "def _release_all_inputs(force_x11=False):" in ag,
       "agent 支持强制补发抬起（进程刚启动/上次被强杀也能清掉 XTEST 卡键）")
    seg = ag[ag.index("def release_stale_input_state():"):ag.index("def sync_watchdog():" )]
    ok("_release_all_inputs(force_x11=True)" in seg and "无条件清掉" in seg,
       "agent 启动清理键鼠状态时无条件补发 XTEST 抬起")
    dseg = ag[ag.index("def _drop_x11_pointer():"):ag.index("def _release_x11_pointer(")]
    ok("obj.release_all()" in dseg and dseg.index("release_all") < dseg.index("obj.close"),
       "丢弃指针前先补发抬起再关闭")
    ok("def _heal_stale_pointer():" in ag and "obj.pressed_stale(25.0)" in ag
       and "_heal_stale_pointer()" in ag[ag.index("def main_loop():"):],
       "主循环兜底自愈：mup 丢失导致按下超过 25 秒自动松开")

    onterm = ag[ag.index("    def _on_term("):ag.index("        signal.signal(signal.SIGTERM, _on_term)")]
    ok("_release_all_inputs()" in onterm
       and onterm.index("_release_all_inputs()") < onterm.index("os._exit(0)"),
       "服务停止/SIGTERM 退出前先补发鼠标抬起")

    rcl = ag[ag.index("def rc_loop("):ag.index("def _student_desktop_dir():")]
    ok("poll_ok" in rcl and "released_on_fail" in rcl and "_release_all_inputs()" in rcl
       and "> 3.0" in rcl,
       "单机远控轮询失败超过 3 秒补发抬起（管理端崩溃/断网时 mup 丢失）")
    isl = ag[ag.index("def input_sync_loop("):ag.index("_SYNC_ACTIVE = ")]
    ok("poll_ok" in isl and "released_on_fail" in isl and "_release_all_inputs()" in isl
       and "> 3.0" in isl,
       "键鼠同步轮询失败超过 3 秒补发抬起")
    ml = ag[ag.index("def main_loop():"):]
    ok("_rel_on_fail" in ml and "if fails >= 2 and not getattr(main_loop, \"_rel_on_fail\", False):" in ml
       and "_release_all_inputs()" in ml,
       "管理端心跳连续失败补发抬起（每次断线一次）")

    ic = sv[sv.index('path == "/api/input_clear"'):sv.index('path == "/api/apps_report"')]
    ok('st["events"] = [{"t": "reset", "seq": st["seq"]}]' in ic
       and 'st["seq"] += 1' in ic and 'if st["seq"] < base:' in ic,
       "服务端 input_clear 清空事件后补一条 reset 事件（seq 仍单调递增）")


def part_unit():
    print("\n[2. 单元行为：按键跟踪 / release_all / 强制松键 / 兜底自愈]")
    sys.path.insert(0, AGENT)
    import x11pointer

    class FakeXdo(object):
        def __init__(self):
            self.sent = []

        def send(self, cmd):
            self.sent.append(cmd)
            return True

    def make_ptr():
        p = object.__new__(x11pointer.X11Pointer)
        p._env = {}
        p._ident = None
        p._lib = None
        p._xtst = None
        p._dpy = 1
        p._root = 1
        p._atoms = {}
        p._last_xy = (0, 0)
        p._drag = None
        p._pending = None
        p._suppress_up = False
        p._last_msg = 0.0
        p._last_title_click = (0.0, 0, 0)
        p._down = set()
        p._down_ts = 0.0
        p._xdo = FakeXdo()
        p._fake_props = {}
        p._stacking = lambda: []
        p._current_desktop = lambda: 0
        p._atom = lambda name: 1
        p._prop = lambda wid, name: []
        p._window_frame = lambda wid: None
        return p

    p = make_ptr()
    p.button("1", True)
    ok(p._down == {1} and p._down_ts > 0, "按下左键被记录", p._down)
    p.button("3", True)
    ok(p._down == {1, 3}, "按下右键也记录", p._down)
    p.button("1", False)
    ok(p._down == {3} and p._down_ts > 0, "抬起左键只移除左键，右键仍按住", p._down)
    p.button("3", False)
    ok(p._down == set() and p._down_ts == 0.0, "全部抬起后时间清零")

    # 长时间按住 → 可被 pressed_stale 发现；release_all 清掉并补发 1/2/3
    p.button("1", True)
    p._down_ts = time.time() - 30.0
    ok(p.pressed_stale(25.0) is True, "按下 30 秒未抬起 → pressed_stale 为真")
    p._xdo.sent = []
    p.release_all()
    ok(p._down == set() and p._down_ts == 0.0
       and p._xdo.sent == ["mouseup 1", "mouseup 2", "mouseup 3"],
       "release_all 补发左中右键并清状态", p._xdo.sent)
    ok(p.pressed_stale(25.0) is False, "release_all 后不再是卡键")
    p.button("1", True)
    ok(p.pressed_stale(25.0) is False, "刚按下不到 25 秒不误判为卡键")

    # agent._release_all_inputs(force_x11=True) 在当前无指针对象时也创建并松开
    sys.path.insert(0, CLI)
    import agent
    class Dummy(object):
        def __init__(self):
            self.n = 0
        def release_all(self):
            self.n += 1
    d = Dummy()
    orig = (agent._X11_PTR.get("obj"), agent._get_x11_pointer,
            agent._release_all_inputs, agent._heal_stale_pointer)
    agent._X11_PTR["obj"] = None
    agent._get_x11_pointer = lambda: d
    agent._release_all_inputs(force_x11=True)
    ok(d.n == 1, "force_x11=True：没有指针对象时临时建连接补发抬起", d.n)

    # 兜底自愈 _heal_stale_pointer
    class StalePtr(object):
        def __init__(self):
            self.released = 0
        def pressed_stale(self, limit):
            return True
        def release_all(self):
            self.released += 1
    sp = StalePtr()
    agent._X11_PTR["obj"] = sp
    ok(agent._heal_stale_pointer() is True and sp.released == 1,
       "_heal_stale_pointer：按下超时自动松开")
    agent._X11_PTR["obj"], agent._get_x11_pointer, agent._release_all_inputs, agent._heal_stale_pointer = orig


def part_loops():
    print("\n[3. 轮询断开：rc_loop / input_sync_loop 3 秒无响应后补发抬起（只一次）]")
    sys.path.insert(0, CLI)
    import agent

    class DeadSess(object):
        def get(self, *a, **k):
            raise RuntimeError("connection refused")

    calls = []
    orig = (agent._sess, agent.ensure_display, agent._rc_selftest,
            agent.is_local_mode, agent._release_all_inputs)
    agent._sess = lambda: DeadSess()
    agent.ensure_display = lambda: None
    agent._rc_selftest = lambda: None
    agent.is_local_mode = lambda: False
    agent._release_all_inputs = lambda *a, **k: calls.append(time.time())
    try:
        stop = {"on": True}
        th = threading.Thread(target=agent.rc_loop, args=("http://127.0.0.1:1", "tok", stop),
                              daemon=True)
        th.start()
        time.sleep(3.9)
        n1 = len(calls)
        stop["on"] = False
        th.join(3.0)
        ok(n1 == 1, "单机远控轮询失败 3 秒后补发抬起且断线期间只发一次", n1)

        calls.clear()
        stop2 = {"on": True}
        th2 = threading.Thread(target=agent.input_sync_loop,
                               args=("http://127.0.0.1:1", "tok", "room1", stop2),
                               daemon=True)
        th2.start()
        time.sleep(3.9)
        n2 = len(calls)
        stop2["on"] = False
        th2.join(3.0)
        ok(n2 == 1, "键鼠同步轮询失败 3 秒后补发抬起且断线期间只发一次", n2)
    finally:
        (agent._sess, agent.ensure_display, agent._rc_selftest,
         agent.is_local_mode, agent._release_all_inputs) = orig


def part_server():
    print("\n[4. 真实服务端：input_clear 后学生端轮询到 reset 事件]")
    workdir = tempfile.mkdtemp(prefix="lp_sb102_srv_")
    srv = None
    log = None
    try:
        shutil.copy(os.path.join(MGR, "server.py"), os.path.join(workdir, "server.py"))
        shutil.copytree(os.path.join(MGR, "common"), os.path.join(workdir, "common"))
        data = os.path.join(workdir, "data")
        os.makedirs(data, exist_ok=True)
        port = 18669
        base = "http://127.0.0.1:%d" % port
        env = dict(os.environ, LABPROTECT_DATA=data, LABPROTECT_PORT=str(port), NO_PROXY="*")
        log = open(os.path.join(workdir, "srv.log"), "w")
        srv = subprocess.Popen(["/usr/bin/python3", os.path.join(workdir, "server.py")],
                               env=env, stdout=log, stderr=subprocess.STDOUT)
        up = False
        for _ in range(40):
            st, _d = api(base, "GET", "/api/health")
            if st == 200:
                up = True
                break
            time.sleep(0.25)
        ok(up, "临时服务端启动成功")
        if not up:
            return
        pw = ""
        cand = os.path.join(data, "initial-password")
        if os.path.isfile(cand):
            pw = open(cand, encoding="utf-8").read().strip()
        st, d = api(base, "POST", "/api/login", {"password": pw})
        token = (d or {}).get("token", "")
        ok(st == 200 and bool(token), "管理员登录成功")

        tk = "tokstuck102"
        st, d = api(base, "POST", "/api/input_push",
                    {"token": tk, "events": [{"t": "mdown", "x": 10, "y": 20, "btn": "1"}]},
                    token=token)
        ok(st == 200 and int(d.get("seq") or 0) > 0, "推送 mdown 成功", d.get("seq"))
        st, d = api(base, "GET", "/api/input_poll?token=%s&since=0&wait=0" % tk)
        evs = d.get("events") or []
        ok(st == 200 and len(evs) == 1 and evs[0].get("t") == "mdown",
           "学生端轮询到 mdown", evs)
        seq1 = int(d.get("seq") or 0)

        st, d = api(base, "POST", "/api/input_clear", {"token": tk}, token=token)
        ok(st == 200 and d.get("ok") is True, "input_clear 成功")
        st, d = api(base, "GET", "/api/input_poll?token=%s&since=%d&wait=0" % (tk, seq1))
        evs = d.get("events") or []
        ok(st == 200 and len(evs) == 1 and evs[0].get("t") == "reset"
           and int(evs[0].get("seq") or 0) > seq1,
           "清空后轮询到一条 reset 事件（seq 仍递增，学生端据此补发抬起）", evs)

        # 后续事件 seq 继续递增正常
        st, d = api(base, "POST", "/api/input_push",
                    {"token": tk, "events": [{"t": "mup", "x": 10, "y": 20, "btn": "1"}]},
                    token=token)
        seq2 = int(d.get("seq") or 0)
        ok(st == 200 and seq2 > int(evs[0]["seq"]), "reset 后新事件 seq 继续递增", seq2)
    finally:
        try:
            if srv is not None:
                srv.terminate()
                srv.wait(timeout=3)
        except Exception:
            try:
                srv.kill()
            except Exception:
                pass
        try:
            if log is not None:
                log.close()
        except Exception:
            pass
        shutil.rmtree(workdir, ignore_errors=True)


def part_live_xtest():
    print("\n[5. 真实桌面：XTEST 卡键（只按下没抬起）→ 新建指针/启动自愈自动清掉]")
    env = dict(os.environ, DISPLAY=os.environ.get("DISPLAY") or ":0",
               PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    try:
        r = subprocess.run(["xdotool", "getdisplaygeometry"], env=env,
                           capture_output=True, text=True, timeout=5)
        q = subprocess.run(["xinput", "version"], env=env,
                           capture_output=True, text=True, timeout=5)
        if r.returncode != 0 or q.returncode != 0:
            print("  [SKIP] 当前环境无法访问 X 显示或无 xinput，跳过真实桌面验证")
            return
    except Exception:
        print("  [SKIP] 缺少 xdotool/xinput，跳过真实桌面验证")
        return

    def btn_state():
        out = subprocess.run(["xinput", "query-state", "4"], env=env,
                             capture_output=True, text=True, timeout=5).stdout
        return [ln.strip() for ln in out.splitlines() if "button[" in ln][:3]

    def xdo(*args):
        subprocess.run(["xdotool"] + list(args), env=env, timeout=5)

    sys.path.insert(0, AGENT)
    import x11pointer
    p = None
    try:
        xdo("mousedown", "1")
        xdo("mousedown", "3")
        time.sleep(0.25)
        st = btn_state()
        ok(any("button[1]=down" in x for x in st) and any("button[3]=down" in x for x in st),
           "人为制造 XTEST 左/右键只按下没抬起（模拟 mup 丢失）", st)
        p = x11pointer.X11Pointer()
        time.sleep(0.3)
        st = btn_state()
        ok(all(("=down" not in x) for x in st),
           "新建 X11Pointer（启动/新会话自愈）后按键全部抬起", st)
        # 正常按下/松开能跟踪；release_all 也能清掉
        p.button("1", True)
        time.sleep(0.2)
        ok("button[1]=down" in " ".join(btn_state()) and p._down == {1},
           "通过 xdotool 按下后 XTEST 状态与跟踪一致", p._down)
        p.release_all()
        time.sleep(0.25)
        ok("=down" not in " ".join(btn_state()) and p._down == set(),
           "release_all 后 XTEST 按键全部抬起", btn_state())
    finally:
        try:
            xdo("mouseup", "1")
            xdo("mouseup", "3")
        except Exception:
            pass
        if p is not None:
            try:
                p.close()
            except Exception:
                pass


def main():
    print("1.0.2 学生机鼠标卡键（左键点不动/键盘不能用）修复自检")
    part_static()
    part_unit()
    part_loops()
    part_server()
    part_live_xtest()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
