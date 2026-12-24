#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.114 自检：学生机共享白板动画延迟优化。

现场：学生机收到共享白板笔迹/动画延迟大——老师画完要顿一下才出现、画的过程一卡一卡。
根因（延迟叠加）：
  - 教师端每 300ms 才推一拍（/api/board_push）；
  - 学生端 QTimer 每 600ms 才用 urllib 新建连接整份拉一次 /api/board_get（含全部历史笔迹）；
  - 学生端每次重绘都重画全部笔迹（笔迹越多越慢）。
3.1.114：
  - 教师端推送间隔 300ms→80ms，松手立即再推一次（on_stroke_end）；
  - 服务端 /api/board_get 支持 ?since=&gen=&wait= 长轮询 + 增量 updates（按 id 原位覆盖），
    不带 since 的旧调用完全不变；
  - 学生端独立后台线程用 HTTP/1.1 长连接长轮询，收到即通过 Qt 信号应用；旧服务端自动降级；
    画布已完成笔迹位图缓存，只实时重画最后一条正在画的笔迹。
"""
import http.client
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, os.path.join(MGR, "common"))
sys.path.insert(0, MGR)
sys.path.insert(0, CLI)

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

_app = QApplication.instance() or QApplication(sys.argv[:1])
import manager as m
import board as bd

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


class Ev(object):
    def __init__(self, x, y, btn=Qt.LeftButton, buttons=Qt.LeftButton):
        self._x, self._y, self._b, self._bs = x, y, btn, buttons
    def button(self):
        return self._b
    def buttons(self):
        return self._bs
    def x(self):
        return self._x
    def y(self):
        return self._y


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
    print("\n[1. 静态检查]")
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()
    bsrc = open(os.path.join(CLI, "board.py"), encoding="utf-8").read()
    ok("self.timer.start(80)" in mg and "self._board_timer.start(80)" in mg,
       "教师端白板推送间隔 300ms→80ms（两处：共享白板视图 + 旧白板对话框）")
    ok("self.canvas.on_stroke_end = self.push" in mg
       and "self.board_canvas.on_stroke_end = self._board_push" in mg
       and "on_stroke_end" in mg.split("class BoardCanvas")[1].split("class WhiteBoardDialog")[0],
       "松手立即再推一次（on_stroke_end），笔迹收尾不用等定时器")
    ok("def _board_record" in sv and "updates" in sv and "since" in sv and "wait" in sv,
       "服务端 /api/board_get 支持 since/gen/wait 长轮询与增量 updates")
    ok("self.timer.start(600)" not in bsrc and "POLL_WAIT" in bsrc
       and "threading.Thread" in bsrc and "pyqtSignal" in bsrc,
       "学生端不再 600ms 定时轮询；改为后台线程长轮询 + 信号回 GUI 线程")
    ok("http.client.HTTPConnection" in bsrc and "Connection" in bsrc
       and "keep-alive" in bsrc,
       "学生端使用 HTTP/1.1 长连接复用（不再每次新建 TCP）")
    ok("QPixmap" in bsrc and "_cache_n" in bsrc and "self._cache = None" in bsrc,
       "学生端画布缓存已完成笔迹位图，只实时重画最后一条笔迹")


def part_logic():
    print("\n[2. 学生端 BoardWindow：增量应用 / 原位覆盖 / 清空 / 结束 / 缓存绘制]")
    w = bd.BoardWindow("http://127.0.0.1:1", "")
    try:
        st = lambda i, pts: {"id": "s%d" % i, "c": "#2E7CF6", "w": 3, "n": True,
                             "tool": "pen", "pts": pts}
        ok(not w.apply_payload({"ok": True, "seq": 1, "gen": 1, "full": True,
                                "active": True, "strokes": [st(1, [[0.1, 0.1], [0.2, 0.2]])]}),
           "整份快照（full）正常应用")
        ok(len(w.strokes) == 1 and w.seq == 1 and w.gen == 1, "初始 1 条笔迹、seq/gen 同步")
        w.apply_payload({"ok": True, "seq": 2, "gen": 1, "full": False, "active": True,
                         "updates": [{"seq": 2, "clear": False,
                                      "items": [st(1, [[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]])]}]})
        ok(len(w.strokes) == 1 and len(w.strokes[0]["pts"]) == 3,
           "同 id 增量更新：原位覆盖（不新增笔迹），点数增长", len(w.strokes[0]["pts"]))
        w.apply_payload({"ok": True, "seq": 3, "gen": 1, "full": False, "active": True,
                         "updates": [{"seq": 3, "clear": False,
                                      "items": [st(2, [[0.5, 0.5], [0.6, 0.6]])]}]})
        w.apply_payload({"ok": True, "seq": 4, "gen": 1, "full": False, "active": True,
                         "updates": [{"seq": 4, "clear": False,
                                      "items": [st(1, [[0.1, 0.1], [0.25, 0.25]])]}]})
        ids = [s.get("id") for s in w.strokes]
        ok(ids == ["s1", "s2"] and len(w.strokes[0]["pts"]) == 2,
           "新增 s2 后再改 s1：保持原绘制顺序，s1 原位更新", ids)
        ok(w.apply_payload({"ok": True, "seq": 4, "gen": 1, "same": True,
                            "active": True}) is False,
           "same 心跳（无变化）不触发重绘/不报错")
        # 绘制不走异常，并实际生成位图缓存
        w.resize(640, 400)
        pm = w.grab()
        ok(not pm.isNull() and w._cache is not None and w._cache_n == 1,
           "paintEvent 正常：已完成笔迹进缓存，最后一条实时画", w._cache_n)
        w.apply_payload({"ok": True, "seq": 5, "gen": 1, "full": False, "active": True,
                         "updates": [{"seq": 5, "clear": True, "items": []}]})
        ok(w.strokes == [] and w._cache is None, "clear 增量清空并重置缓存")
        ended = w.apply_payload({"ok": True, "seq": 6, "gen": 1, "full": False,
                                 "active": False, "updates": []})
        ok(ended is True and w._ended is True, "active=false 正常结束")
    finally:
        try:
            w.stop_polling()
            w.close()
        except Exception:
            pass

    # 旧服务端兼容：不带 gen/updates 的整份返回按 full 处理
    w2 = bd.BoardWindow("http://127.0.0.1:1", "")
    try:
        w2.apply_payload({"ok": True, "seq": 7, "strokes": [st(1, [[0.1, 0.1]])]})
        ok(len(w2.strokes) == 1 and w2.seq == 7,
           "旧服务端（无 gen/updates）整份返回照常兼容")
    finally:
        try:
            w2.stop_polling()
            w2.close()
        except Exception:
            pass


def part_server():
    print("\n[3. 真实服务端：长轮询即时返回 + 增量只发变化笔迹 + 端到端延迟]")
    workdir = tempfile.mkdtemp(prefix="lp_b114_srv_")
    srv = None
    win = None
    try:
        shutil.copy(os.path.join(MGR, "server.py"), os.path.join(workdir, "server.py"))
        shutil.copytree(os.path.join(MGR, "common"), os.path.join(workdir, "common"))
        data = os.path.join(workdir, "data")
        os.makedirs(data, exist_ok=True)
        port = 18668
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
        ok(up, "服务端启动 /api/health 200")
        pw = ""
        cand = os.path.join(data, "initial-password")
        if os.path.isfile(cand):
            pw = open(cand, encoding="utf-8").read().strip()
        st, d = api(base, "POST", "/api/login", {"password": pw})
        token = (d or {}).get("token", "")
        ok(st == 200 and bool(token), "管理员登录成功")

        api(base, "POST", "/api/board_push", {"clear": True}, token=token)
        s1a = {"id": "s1", "c": "#2E7CF6", "w": 3, "n": True, "tool": "pen",
               "pts": [[0.1, 0.1], [0.2, 0.2]]}
        api(base, "POST", "/api/board_push", {"strokes": [s1a]}, token=token)
        st, g = api(base, "GET", "/api/board_get?since=-1&wait=0")
        ok(st == 200 and g.get("full") is True and g.get("gen") and len(g.get("strokes") or []) == 1,
           "首次 since=-1：整份返回并带 gen/full 标记", g.get("seq"))
        cur, gen = g["seq"], g["gen"]

        st, gs = api(base, "GET", "/api/board_get?since=%d&gen=%d&wait=0" % (cur, gen))
        ok(gs.get("same") is True and "strokes" not in gs,
           "since==seq：返回 same 心跳（不下发整份笔迹）")

        # 长轮询：先挂起，随后推一条更新 → 应该 0.8 秒内立刻返回，且只带增量 updates
        res = {}

        def waiter():
            t0 = time.time()
            res["t0"] = t0
            res["st"], res["d"] = api(base, "GET",
                                      "/api/board_get?since=%d&gen=%d&wait=1.5" % (cur, gen))
            res["dt"] = time.time() - t0

        th = threading.Thread(target=waiter, daemon=True)
        th.start()
        time.sleep(0.12)
        s1b = dict(s1a, pts=[[0.1, 0.1], [0.2, 0.2], [0.25, 0.3]])
        api(base, "POST", "/api/board_push", {"strokes": [s1b]}, token=token)
        th.join(timeout=2.0)
        dd = res.get("d") or {}
        ok(res.get("st") == 200 and dd.get("full") is False and "updates" in dd
           and "strokes" not in dd,
           "长轮询被新笔迹立刻唤醒，只返回增量 updates（不带整份 strokes）",
           "%.0fms" % (res.get("dt", 9) * 1000))
        ok(res.get("dt", 9) < 0.8,
           "有变化时长轮询不用等满 1.5s（服务端推送唤醒）", "%.0fms" % (res.get("dt", 9) * 1000))
        its = (dd.get("updates") or [{}])[0].get("items") or []
        ok(len(its) == 1 and its[0].get("id") == "s1" and len(its[0].get("pts") or []) == 3,
           "增量里就是刚更新的那条笔迹（带 id 与最新完整点集）", len(its))
        cur = dd.get("seq", cur)

        # 空等：since==seq 时 wait=0.35 应挂满约 0.35s 才返回 same
        t0 = time.time()
        st, gs2 = api(base, "GET", "/api/board_get?since=%d&gen=%d&wait=0.4" % (cur, gen))
        dt = time.time() - t0
        ok(gs2.get("same") is True and 0.30 <= dt <= 0.9,
           "没有变化时长轮询按 wait 挂起后返回 same", "%.2fs" % dt)

        # active 变化也推进 seq，让挂起的长轮询立刻返回
        res2 = {}

        def waiter2():
            t0 = time.time()
            res2["st"], res2["d"] = api(base, "GET",
                                        "/api/board_get?since=%d&gen=%d&wait=1.5" % (cur, gen))
            res2["dt"] = time.time() - t0

        th2 = threading.Thread(target=waiter2, daemon=True)
        th2.start()
        time.sleep(0.12)
        api(base, "POST", "/api/board_active", {"on": False}, token=token)
        th2.join(timeout=2.0)
        ok((res2.get("d") or {}).get("active") is False and res2.get("dt", 9) < 0.8,
           "老师结束共享：挂起的长轮询立刻返回 active=false（学生端及时关窗）",
           "%.0fms" % (res2.get("dt", 9) * 1000))
        api(base, "POST", "/api/board_active", {"on": True}, token=token)

        # gen 不一致 / since 超前 → 整份重拉
        st, gg = api(base, "GET", "/api/board_get?since=0&gen=999&wait=0")
        ok(gg.get("full") is True, "客户端 gen 陈旧：强制整份重拉（服务端裁剪过旧笔迹后自动自愈）")

        # ---- 端到端延迟：学生端 BoardWindow 真实长轮询 + 教师端画布松手即时推送 ----
        api(base, "POST", "/api/board_push", {"clear": True}, token=token)
        win = bd.BoardWindow(base, "")
        t_start = time.time()
        while time.time() - t_start < 1.5:
            _app.processEvents()
            time.sleep(0.01)
        ok(win.seq >= 0 and win.strokes == [], "学生端连上真实服务端并拿到空画布")

        c = m.BoardCanvas()
        c.resize(1000, 600)
        pushed = {"n": 0}

        def push_now():
            pend = c.pending()
            if pend:
                pushed["n"] += 1
                api(base, "POST", "/api/board_push", {"strokes": pend}, token=token)

        c.on_stroke_end = push_now
        c.mousePressEvent(Ev(100, 100))
        c.mouseMoveEvent(Ev(160, 140))
        c.mouseMoveEvent(Ev(220, 180))
        # 模拟松手：on_stroke_end 立即推送
        c.mouseReleaseEvent(Ev(220, 180))
        t0 = time.time()
        got = False
        while time.time() - t0 < 1.0:
            _app.processEvents()
            if win.strokes and len(win.strokes[-1].get("pts") or []) >= 3:
                got = True
                break
            time.sleep(0.005)
        lat = time.time() - t0
        ok(pushed["n"] == 1 and got,
           "端到端：老师松手即推送，学生端长轮询即时收到并显示完整笔迹",
           "%.0fms" % (lat * 1000))
        ok(lat < 0.35,
           "端到端延迟 < 350ms（旧方案老师推 300ms + 学生拉 600ms 最坏近 1 秒）",
           "%.0fms" % (lat * 1000))
        pm = win.grab()
        ok(not pm.isNull() and win._cache_n == 0 and len(win.strokes) == 1,
           "学生端收到首条笔迹可正常绘制")

        # 再画一条：只增量化更新，不重复/不丢
        c.mousePressEvent(Ev(300, 200))
        c.mouseMoveEvent(Ev(360, 260))
        c.mouseReleaseEvent(Ev(360, 260))
        t0 = time.time()
        while time.time() - t0 < 1.0:
            _app.processEvents()
            if len(win.strokes) == 2:
                break
            time.sleep(0.005)
        ok(len(win.strokes) == 2 and [s.get("id") for s in win.strokes] ==
           [s.get("_id") for s in c.strokes],
           "第二条笔迹按增量到达，id 与老师画布一致、顺序一致",
           [s.get("id") for s in win.strokes])
        pm = win.grab()
        ok(not pm.isNull() and win._cache_n == 1,
           "第二条开始后第一条进入位图缓存（后续每帧只重画最后一条）")
    finally:
        for obj in (win,):
            if obj is not None:
                try:
                    obj.stop_polling()
                    obj.close()
                except Exception:
                    pass
        if srv is not None:
            srv.terminate()
            try:
                srv.wait(timeout=3)
            except Exception:
                srv.kill()
        try:
            log.close()
        except Exception:
            pass
        shutil.rmtree(workdir, ignore_errors=True)


def main():
    part_static()
    part_logic()
    part_server()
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
