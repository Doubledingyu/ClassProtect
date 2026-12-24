#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.112 自检：共享白板笔迹同步修复（长笔画只推前 300ms、后面全丢）。

现场（2026-12-18 共享白板）：
  - 教师机上画的长笔画（图3 满屏蓝/红大圈），学生机只显示短短的几段（图4）；
  - 根因：BoardCanvas.pending() 用 `self.strokes[self.pushed:]` 记录“已推送条数”，
    正在画的当前笔画在第一个 300ms 推送时被算作“已推送”，之后 mouseMove 继续追加的
    点再也不会被推送（每 300ms 推送时 out=[]）→ 学生端永远只有笔画最早 300ms 的一小段；
  - 另外服务端把每笔 `pts[:400]` 直接截断，超过 400 点的长笔画尾巴也丢；
  - 右侧「系统事件」只是操作日志（/api/events），和白板笔迹同步无关（笔迹走
    /api/board_push + /api/board_get）。

3.1.112：
  - BoardCanvas：每条笔迹分配稳定 `_id` 并记录 `_dirty`；mousePress/Move/Release 标脏；
    pending() 返回所有脏笔迹的“完整当前快照”（带 id），由服务端按 id 覆盖更新；
    点数 > 600 时等距抽稀（保留首尾）。
  - server /api/board_push：带 id 的笔迹按 id 原位替换（不追加/保持顺序、保留作者），
    无 id 的旧客户端笔迹照旧追加；点数上限从直接截断 400 改为 → ≤600 等距抽稀。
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
sys.path.insert(0, os.path.join(MGR, "common"))
sys.path.insert(0, MGR)

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

_app = QApplication.instance() or QApplication(sys.argv[:1])
import manager as m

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


def part_static():
    print("\n[1. 静态检查]")
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()
    ok("def _decimate_pts" in mg and "_decimate_pts(pts, 600)" in mg,
       "教师端 BoardCanvas 有长笔迹等距抽稀（≤600 点，保留首尾）")
    pend = mg[mg.index("    def pending(self):"):mg.index("    def paintEvent(self, e):")]
    ok("self.strokes[self.pushed:]" not in pend, "pending() 不再用 pushed 切片（旧 bug 已移除）")
    ok("_dirty" in pend and '"id": sid' in pend,
       "pending() 推送所有变化笔迹并带稳定 id（允许同一笔画反复覆盖更新）")
    ok("def _add_stroke" in mg and 'st["_id"]' in mg and "self._dirty.add" in mg,
       "按下/移动/松手都标脏（长笔画每个 300ms 周期都能推最新完整快照）")
    ok('st["pts"][:400]' not in sv and "len(pts) > 600" in sv and "id_pos" in sv,
       "服务端不再 pts[:400] 截断；改为 ≤600 抽稀 + 按 id 覆盖")
    ok('item["id"] = sid' in sv and "id_pos.get(sid)" in sv,
       "服务端按 id 原位替换同一条笔迹（不重复追加、保持绘制顺序）")


def part_canvas():
    print("\n[2. 教师端 BoardCanvas：长笔画跨多个推送周期不再丢后半截]")
    c = m.BoardCanvas()
    c.resize(800, 600)

    # 模拟慢慢画一条 2 秒的长笔画，每 300ms 调一次 pending()（与真实定时器一致）
    c.mousePressEvent(Ev(100, 100))
    c.mouseMoveEvent(Ev(140, 140))
    p1 = c.pending()
    ok(len(p1) == 1 and p1[0].get("id") and len(p1[0]["pts"]) >= 2,
       "第一个 300ms 周期：推送该笔画（带 id）", p1[0].get("id") if p1 else "空")
    sid = p1[0]["id"]
    for i in range(3, 40):
        c.mouseMoveEvent(Ev(100 + i * 10, 100 + i * 5))
    p2 = c.pending()
    ok(len(p2) == 1 and p2[0].get("id") == sid
       and len(p2[0]["pts"]) > len(p1[0]["pts"]),
       "继续画后再推送：仍是同一 id 的更新且点数变多（旧版这里返回 0 条）",
       "pts %d → %d" % (len(p1[0]["pts"]), len(p2[0]["pts"]) if p2 else 0))
    c.mouseReleaseEvent(Ev(490, 295))
    p3 = c.pending()
    ok(len(p3) == 1 and p3[0].get("id") == sid,
       "松手时再推一次该笔画最终形态")
    final_pts = p3[0]["pts"] if p3 else []
    ok(len(final_pts) == len(c.strokes[0]["pts"]),
       "学生端拿到的点数 == 老师画布完整点数（旧版只有 2 个点）",
       "%d / %d" % (len(final_pts), len(c.strokes[0]["pts"])))
    ok(abs(final_pts[-1][0] - round(490 / 800.0, 4)) < 1e-6
       and abs(final_pts[-1][1] - round(295 / 600.0, 4)) < 1e-6,
       "最后一点坐标与老师落笔终点一致（0~1 归一化）", final_pts[-1])

    # 画第二条笔画：只推脏的（第一条不重发）
    c.mousePressEvent(Ev(600, 500))
    c.mouseMoveEvent(Ev(650, 520))
    p4 = c.pending()
    ok(len(p4) == 1 and p4[0]["id"] != sid and len(c.strokes) == 2,
       "新画第二条只推送第二条（已完成的旧笔画不重发）")
    c.mouseReleaseEvent(Ev(650, 520))
    c.pending()

    # 超长笔画（1200 点）：抽稀到 600 点，首尾保留
    c.clear()
    ok(c.pending() == [] and not c.strokes, "清空白板后未推送列表为空")
    c.mousePressEvent(Ev(0, 0))
    for i in range(1, 1200):
        c.mouseMoveEvent(Ev(i * 600 // 1200, i * 300 // 1200))
    c.mouseReleaseEvent(Ev(600, 300))
    p = c.pending()
    pts = p[0]["pts"] if p else []
    ok(len(pts) == 600, "超长笔画（1200 点）等距抽稀到 600 点", len(pts))
    ok(pts and pts[0] == [0.0, 0.0]
       and abs(pts[-1][0] - 0.75) < 0.01 and abs(pts[-1][1] - 0.5) < 0.01,
       "抽稀后首尾两点保留（笔画尾巴不丢）",
       "%s ... %s" % (pts[0] if pts else None, pts[-1] if pts else None))


def api(base, method, path, body=None, token=None, timeout=8):
    import urllib.request
    import urllib.error
    import secrets as _secrets
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
        if method.upper() == "POST":
            h["X-Nonce"] = _secrets.token_hex(12)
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


def part_server():
    print("\n[3. 真实服务端：按 id 覆盖更新 + 长笔画不截断 + 端到端]")
    workdir = tempfile.mkdtemp(prefix="lp_b112_srv_")
    try:
        shutil.copy(os.path.join(MGR, "server.py"), os.path.join(workdir, "server.py"))
        shutil.copytree(os.path.join(MGR, "common"), os.path.join(workdir, "common"))
        data = os.path.join(workdir, "data")
        os.makedirs(data, exist_ok=True)
        port = 18667
        base = "http://127.0.0.1:%d" % port
        env = dict(os.environ, LABPROTECT_DATA=data, LABPROTECT_PORT=str(port), NO_PROXY="*")
        log = open(os.path.join(workdir, "srv.log"), "w")
        p = subprocess.Popen(["/usr/bin/python3", os.path.join(workdir, "server.py")],
                             env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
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

            st, _d = api(base, "POST", "/api/board_push", {"strokes": [{"id": "x", "pts": [[0.1, 0.1]]}]})
            ok(st == 401, "未登录推送白板笔迹被拒绝（401）", st)

            st, _d = api(base, "POST", "/api/board_push", {"clear": True}, token=token)
            ok(st == 200, "清空白板成功")

            # 同一 id 连续推 3 次（模拟一条长笔画每 300ms 更新）→ 服务端只有 1 条，后推覆盖前推
            api(base, "POST", "/api/board_push",
                {"strokes": [{"id": "s1", "c": "#2E7CF6", "w": 3, "n": True, "tool": "pen",
                              "pts": [[0.1, 0.1], [0.2, 0.2]]}]}, token=token)
            st, g1 = api(base, "GET", "/api/board_get")
            seq1 = g1.get("seq")
            st, _d = api(base, "POST", "/api/board_push",
                {"strokes": [{"id": "s1", "c": "#2E7CF6", "w": 3, "n": True, "tool": "pen",
                              "pts": [[0.1, 0.1], [0.2, 0.2], [0.3, 0.25], [0.4, 0.3]]}]}, token=token)
            st, g2 = api(base, "GET", "/api/board_get")
            ss = g2.get("strokes") or []
            ok(len(ss) == 1 and ss[0].get("id") == "s1" and len(ss[0].get("pts") or []) == 4,
               "同 id 再次推送：原位覆盖更新，不重复追加笔迹", "strokes=%d pts=%d" % (len(ss), len(ss[0].get("pts") or [])))
            ok(g2.get("seq") != seq1, "覆盖更新也会使 seq 前进（学生端轮询能感知变化）")

            # 长笔画 1500 点：不截断成 400，而是抽稀到 600 且首尾保留
            big = [[round(i / 1499.0, 4), round(i / 1499.0 * 0.5, 4)] for i in range(1500)]
            api(base, "POST", "/api/board_push",
                {"strokes": [{"id": "s1", "n": True, "tool": "pen", "c": "#F53F3F",
                              "w": 3, "pts": big}]}, token=token)
            st, g3 = api(base, "GET", "/api/board_get")
            ss = g3.get("strokes") or []
            pts = ss[0].get("pts") or []
            ok(len(ss) == 1 and len(pts) == 600,
               "1500 点长笔画：抽稀到 600 点（旧版会截成 400 点丢尾巴）", len(pts))
            ok(pts and pts[0] == [0.0, 0.0] and abs(pts[-1][0] - 1.0) < 1e-6,
               "抽稀后首尾点保留（笔画终点不丢）", "%s ... %s" % (pts[0], pts[-1]))

            # 旧客户端（不带 id）照旧追加；新 id 笔画按顺序留在原位
            api(base, "POST", "/api/board_push",
                {"strokes": [{"n": True, "tool": "pen", "pts": [[0.5, 0.5], [0.6, 0.6]]}]}, token=token)
            api(base, "POST", "/api/board_push",
                {"strokes": [{"id": "s2", "n": True, "tool": "pen", "pts": [[0.7, 0.7], [0.8, 0.8]]}]}, token=token)
            st, g4 = api(base, "GET", "/api/board_get")
            ids = [(x.get("id") or "-") for x in (g4.get("strokes") or [])]
            ok(ids == ["s1", "-", "s2"], "旧客户端无 id 笔迹照旧追加；新 id 笔迹按绘制顺序排列", ids)

            # 端到端：教师端画一条长笔画（跨 3 个周期）→ 推送 → 学生端点开看到完整点数
            c = m.BoardCanvas()
            c.resize(1000, 600)
            c.mousePressEvent(Ev(100, 100))
            c.mouseMoveEvent(Ev(150, 130))
            for _ in range(3):
                for i in range(8):
                    c.mouseMoveEvent(Ev(150 + i * 30, 130 + i * 10))
                pend = c.pending()
                api(base, "POST", "/api/board_push", {"strokes": pend}, token=token)
            c.mouseReleaseEvent(Ev(360, 200))
            pend = c.pending()
            if pend:
                api(base, "POST", "/api/board_push", {"strokes": pend}, token=token)
            st, g5 = api(base, "GET", "/api/board_get")
            last = (g5.get("strokes") or [])[-1]
            teacher_n = len(c.strokes[-1]["pts"])
            ok(last.get("id") == c.strokes[-1].get("_id") and len(last.get("pts") or []) == teacher_n,
               "端到端：学生端 GET 到的最新快照与老师画布点数完全一致（画面不再缺笔画）",
               "%d / %d" % (len(last.get("pts") or []), teacher_n))
            ok(abs(last["pts"][-1][0] - round(360 / 1000.0, 4)) < 1e-6
               and abs(last["pts"][-1][1] - round(200 / 600.0, 4)) < 1e-6,
               "端到端：笔画终点位置一致（老师最后落笔处）", last["pts"][-1])

            api(base, "POST", "/api/board_push", {"clear": True}, token=token)
            st, g6 = api(base, "GET", "/api/board_get")
            ok((g6.get("strokes") or []) == [], "清空白板后服务端无残留笔迹")
        finally:
            p.terminate()
            try:
                p.wait(timeout=3)
            except Exception:
                p.kill()
            try:
                log.close()
            except Exception:
                pass
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def main():
    part_static()
    part_canvas()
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
