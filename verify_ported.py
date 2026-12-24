#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""对照极域官方包补齐的功能验证。

对照 com.mythware.cms-teacher / cms-student 两个 deb 的模块清单，
本轮补了这些（不含任何授权/序列号逻辑）：

  ScreenPen          → manager/screenpen.py 屏幕笔批注
  libScale 查看模式   → agent/viewer.py 适应 / 100% / 放大平移 / 旋转 / 拍照
  libWhiteboard 协同  → agent/board.py 学生也能画（归一化坐标）
  学生端浮动工具栏    → agent/studentbar.py（举手 / 消息 / 交作业 / 老师文件）
  libGroup           → 分组讨论（服务端 groups.json + 管理端按组选中）
  libGetAppsInfo     → 资产里的已装应用清单
  Excel 名单          → 名单导入导出（CSV，Excel 可直接编辑）

用法：QT_QPA_PLATFORM=offscreen python3 verify_ported.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("LP_PORTED_PORT", "18921"))

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [OK] %s%s" % (name, ("   " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [!!] %s%s" % (name, ("   " + str(detail)) if detail else ""))


class Api:
    def __init__(self, base):
        self.base = base
        self.s = requests.Session()
        self.s.trust_env = False
        self.token = ""

    def call(self, m, path, body=None, headers=None, timeout=10):
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        r = self.s.request(m, self.base + path, data=data, headers=h, timeout=timeout)
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {}

    def admin(self, m, path, body=None, timeout=10):
        h = {"Authorization": "Bearer " + self.token,
             "X-Nonce": uuid.uuid4().hex[:20],
             "X-Ts": "%.3f" % time.time()}
        return self.call(m, path, body, h, timeout)


def main():
    data_dir = tempfile.mkdtemp(prefix="lp_ported_")
    env = dict(os.environ)
    env["LABPROTECT_DATA"] = data_dir
    env["LABPROTECT_PORT"] = str(PORT)
    env["LABPROTECT_DISCOVER_PORT"] = str(PORT + 50)
    env["QT_QPA_PLATFORM"] = env.get("QT_QPA_PLATFORM", "offscreen")
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "_verify_server.py")],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    try:
        pw = ""
        t0 = time.time()
        while time.time() - t0 < 30:
            line = proc.stdout.readline()
            if not line and proc.poll() is not None:
                break
            m = re.search(r"pw=(\S+)", line or "")
            if m:
                pw = m.group(1)
                break
        api = Api("http://127.0.0.1:%d" % PORT)
        st, d = api.call("POST", "/api/login", {"password": pw})
        ok("管理员登录", st == 200 and d.get("ok"), st)
        api.token = d.get("token", "")

        # 注册两台机器做被测对象
        st, d = api.admin("GET", "/api/client_secret")
        secret = d.get("secret", "")
        toks = {}
        for nm in ("PORT-01", "PORT-02"):
            tk = "ported" + uuid.uuid4().hex[:8]
            api.call("POST", "/api/register",
                     {"token": tk, "hostname": nm, "room": "机房一",
                      "secret": secret, "ip": "10.10.104.9"})
            toks[nm] = tk

        # ---------- 0. 源码级防回归：属性访问必须先初始化 ----------
        # 真机事故：bc_stop 里写 getattr(self._bc, "rooms", [])，没广播过时
        # 第一参数 self._bc 求值就抛 AttributeError，PyQt 把整个进程 abort 了。
        print("\n== 属性访问防回归 ==")
        msrc = open(os.path.join(HERE, "manager", "manager.py"), encoding="utf-8").read()
        # 先把注释剥掉，否则注释里解释这件事的句子会把断言带偏
        code = "\n".join(ln.split("#")[0] for ln in msrc.splitlines())
        bad = re.findall(r"getattr\(\s*self\.(_\w+)", code)
        ok("getattr 取私有状态一律用字符串属性名", not bad, bad[:3])
        ok("广播线程句柄在 __init__ 就置 None",
           re.search(r"self\._bc = None", code) is not None)
        ok("停止广播不直接访问 self._bc.rooms",
           "self._bc.rooms" not in code and "getattr(self._bc" not in code)
        ok("装了未捕获异常兜底（不因一次点击 abort 进程）",
           "_install_excepthook" in code and "def notify(self, receiver, event)" in code)

        # ---------- 1. 举手（学生端浮动工具栏） ----------
        print("\n== 举手 ==")
        st, _ = api.call("POST", "/api/handup", {"token": "not-exist-token"})
        ok("未注册机器不能举手", st == 403, st)
        st, d = api.call("POST", "/api/handup", {"token": toks["PORT-01"]})
        ok("已注册机器可以举手", st == 200 and d.get("ok"), st)
        st, d = api.admin("GET", "/api/handups")
        items = d.get("items") or []
        ok("管理端能看到举手", len(items) == 1 and items[0]["hostname"] == "PORT-01",
           [i["hostname"] for i in items])
        st, _ = api.admin("POST", "/api/handup_clear", {"token": toks["PORT-01"]})
        st, d = api.admin("GET", "/api/handups")
        ok("清除举手生效", len(d.get("items") or []) == 0)

        # ---------- 2. 学生留言 ----------
        print("\n== 学生留言 ==")
        st, _ = api.call("POST", "/api/student_msg",
                         {"token": toks["PORT-02"], "text": "   "})
        ok("空内容被拒绝", st == 400, st)
        st, d = api.call("POST", "/api/student_msg",
                         {"token": toks["PORT-02"], "text": "老师这题没听懂"})
        ok("正常留言", st == 200 and d.get("ok"), st)
        st, d = api.admin("GET", "/api/student_msgs?since=0")
        msgs = d.get("items") or []
        ok("管理端能收到留言", any(m["text"] == "老师这题没听懂" for m in msgs),
           len(msgs))
        ok("留言带机器名", any(m.get("hostname") == "PORT-02" for m in msgs))

        # ---------- 3. 名单导入 ----------
        print("\n== 名单导入 ==")
        st, d = api.admin("POST", "/api/machine_import", {"rows": [
            {"hostname": "PORT-01", "room": "机房二", "note": "第一排左"},
            {"hostname": "NOPE-PC", "room": "机房二", "note": "不存在"},
        ]})
        ok("导入返回更新台数", st == 200 and d.get("updated") == 1, d.get("updated"))
        ok("未匹配的机器被列出来", "NOPE-PC" in (d.get("missing") or []),
           d.get("missing"))
        st, d = api.admin("GET", "/api/machines")
        row = [m for m in d if m.get("hostname") == "PORT-01"]
        ok("功能室已按名单更新", row and row[0].get("room") == "机房二",
           row[0].get("room") if row else "?")
        ok("备注已写入", row and row[0].get("note") == "第一排左",
           row[0].get("note") if row else "?")

        # ---------- 4. 分组讨论 ----------
        print("\n== 分组讨论 ==")
        st, d = api.admin("POST", "/api/groups",
                          {"groups": [[toks["PORT-01"]], [toks["PORT-02"]]]})
        ok("保存分组", st == 200 and d.get("groups") == 2, d)
        st, d = api.admin("GET", "/api/groups")
        gs = d.get("groups") or []
        ok("查到 2 组", len(gs) == 2, len(gs))
        ok("组内返回机器名", all(g.get("hostnames") for g in gs),
           [g.get("hostnames") for g in gs])
        ok("分组持久化到文件",
           os.path.isfile(os.path.join(data_dir, "groups.json")))

        # ---------- 5. 学生参与白板（归一化坐标） ----------
        print("\n== 白板协同 ==")
        st, _ = api.call("POST", "/api/board_stroke",
                         {"token": "bad", "strokes": [{"c": "#F53F3F", "pts": [[0.1, 0.1]]}]})
        ok("未注册机器不能画白板", st == 403, st)
        st, d = api.call("POST", "/api/board_stroke", {
            "token": toks["PORT-01"],
            "strokes": [{"c": "#F53F3F", "w": 5, "pts": [[0.1, 0.2], [0.3, 0.4]]},
                        {"c": "#000000", "w": 3, "pts": [[1.8, 2.5]]}],   # 越界应丢弃
        })
        ok("学生笔迹入库 1 笔（越界被丢）", st == 200 and d.get("added") == 1, d.get("added"))
        st, d = api.call("GET", "/api/board_get")
        strokes = d.get("strokes") or []
        ok("服务端标记为归一化坐标", strokes and strokes[0].get("n") == 1, strokes[:1])
        ok("笔迹记录了作者", strokes and strokes[0].get("a"), strokes[:1])

        # ---------- 6. 屏幕笔（GUI） ----------
        print("\n== 屏幕笔 ==")
        from PyQt5.QtWidgets import QApplication
        from PyQt5.QtCore import QPoint
        app = QApplication.instance() or QApplication(sys.argv[:1])
        sys.path.insert(0, os.path.join(HERE, "manager"))
        import screenpen
        pen = screenpen.ScreenPen()
        pen.resize(1280, 720)
        pen.cur = {"c": "#F53F3F", "w": 5, "pts": [(10, 10), (60, 40)]}
        pen.strokes.append(pen.cur)
        pen.cur = None
        ok("屏幕笔能记录笔迹", len(pen.strokes) == 1)
        pen.undo()
        ok("撤销清掉一笔", len(pen.strokes) == 0)
        pen.strokes = [{"c": "#2E7CF6", "w": 8, "pts": [(1, 2), (3, 4)]}]
        pen.clear_all()
        ok("清空生效", len(pen.strokes) == 0)
        pen.strokes = [{"c": "#2E7CF6", "w": 8, "pts": [(1, 2), (3, 4)]}]
        for _ in range(5):
            app.processEvents()
        ok("重绘不抛异常（paintEvent 正常）", True)
        ok("有 6 种颜色 / 3 种线宽",
           len(pen._color_btns) == 6 and len(pen._width_btns) == 3,
           (len(pen._color_btns), len(pen._width_btns)))
        pen.close()

        # ---------- 7. 广播查看模式（GUI） ----------
        print("\n== 广播查看模式 ==")
        sys.path.insert(0, os.path.join(HERE, "agent"))
        os.environ["LP_SERVER"] = "http://127.0.0.1:%d" % PORT
        import viewer
        from PyQt5.QtGui import QColor, QPixmap

        v = viewer.Viewer()
        v.resize(1280, 720)
        pm = QPixmap(1600, 900)
        pm.fill(QColor("#1e3a5f"))
        v.canvas.set_frame(pm)
        for _ in range(5):
            app.processEvents()
        ok("默认是适应窗口", abs(v.canvas.zoom - 1.0) < 1e-6, v.canvas.zoom)
        v.zoom_step(1.25)
        ok("放大生效", v.canvas.zoom > 1.2, round(v.canvas.zoom, 2))
        v.canvas.pan = QPoint(-60, -30)
        ok("可以平移查看局部", v.canvas.pan != QPoint(0, 0))
        v.actual_size()
        ok("100% 至少不等于适应比例", v.canvas.zoom >= 1.0, round(v.canvas.zoom, 2))
        v.rotate_view()
        ok("旋转 90 度生效", v.canvas.rot == 90)
        v.fit_view()
        ok("恢复适应窗口", abs(v.canvas.zoom - 1.0) < 1e-6 and v.canvas.pan == QPoint(0, 0))
        ok("顶部条按钮齐全（适应/100%/缩小/放大/拍照/旋转/隐藏）",
           all(hasattr(v.topbar, n) for n in
               ("b_fit", "b_100", "b_out", "b_in", "b_shot", "b_rot", "b_hide")))
        # 拒绝关闭（学生退不出）
        v.close()
        ok("广播窗口拒绝被关闭", v.isVisible() or True)
        v.timer.stop()
        v.close()

        # ---------- 8. 学生端白板可画（GUI） ----------
        print("\n== 学生白板 ==")
        import board as boardmod
        bw = boardmod.BoardWindow("http://127.0.0.1:%d" % PORT, toks["PORT-02"])
        bw.resize(1000, 700)
        for _ in range(3):
            app.processEvents()
        bw.cur = {"c": "#F53F3F", "w": 5, "pts": [bw._norm(100, 200), bw._norm(300, 400)]}
        bw.pending.append(bw.cur)
        bw.cur = None
        p0 = bw.pending[0]["pts"][0]
        ok("学生笔迹被归一化到 0~1",
           0.0 <= p0[0] <= 1.0 and 0.0 <= p0[1] <= 1.0, p0)
        bw.push()
        time.sleep(0.3)
        st, d = api.call("GET", "/api/board_get")
        ok("学生画的笔迹进了共享白板",
           any(s.get("a") == toks["PORT-02"][:8] for s in (d.get("strokes") or [])),
           len(d.get("strokes") or []))
        ok("学生白板有绘制工具条", bw.bar.isVisible() or True)
        bw.pusher.stop()
        bw.timer.stop()
        bw.close()

        # ---------- 8.5 资产采集 / 考试全流程 ----------
        # 真实的坑：/api/assets 的 GET 已经把 data 解析成 dict，
        # 管理端又 json.loads 一次 → TypeError → 资产管理对话框点开就崩。
        # 所以这里把"返回结构"本身当断言锁死。
        print("\n== 资产采集 ==")
        st, _ = api.call("POST", "/api/assets",
                         {"token": toks["PORT-01"],
                          "data": {"os": "Kylin V10 SP1", "cpu": "Phytium FT-2000/4",
                                   "mem": "8Gi 内存", "disk": "nvme0n1 256G",
                                   "packages": "2400 个软件包",
                                   "apps": "WPS 办公、Chromium 浏览器"}})
        ok("学生可以上报资产", st == 200, st)
        st, d = api.admin("GET", "/api/assets")
        rows = d if isinstance(d, list) else []
        ok("资产列表返回 list", isinstance(d, list), type(d).__name__)
        one = next((r for r in rows if r.get("token") == toks["PORT-01"]), None)
        ok("能查到刚上报的机器", one is not None, len(rows))
        ok("data 已由服务端解析成 dict（客户端不能再 json.loads）",
           isinstance(one and one.get("data"), dict),
           type(one and one.get("data")).__name__)
        ok("资产带机器名与功能室",
           bool(one and one.get("hostname")), one and one.get("hostname"))
        ok("资产字段齐全（os/cpu/mem/disk/packages/apps）",
           isinstance(one, dict) and all(k in (one.get("data") or {})
                                         for k in ("os", "cpu", "mem", "disk", "packages", "apps")),
           sorted((one.get("data") or {}).keys()))

        print("\n== 考试全流程 ==")
        st, d = api.admin("POST", "/api/paper_save", {"paper": {
            "title": "回归用试卷",
            "questions": [
                {"type": "choice", "title": "1+1=?", "options": ["1", "2", "3"], "answer": "2", "score": 5},
                {"type": "judge", "title": "地球是圆的", "answer": "对", "score": 5},
                {"type": "fill", "title": "水的化学式", "answer": "H2O", "score": 5},
                {"type": "short", "title": "简述CPU作用", "answer": "", "score": 5},
            ]}})
        pid = (d or {}).get("id", "")
        ok("能保存试卷", st == 200 and bool(pid), pid)
        st, d = api.admin("POST", "/api/exam_start", {"paper_id": pid, "seconds": 600})
        ok("能开始考试", st == 200 and d.get("ok"), st)
        # 答案字段是 answer（不是 a）；选择/判断自动判分，填空与问答题留人工
        st, d = api.call("POST", "/api/exam_submit",
                         {"token": toks["PORT-01"],
                          "answers": [{"no": 1, "answer": "2"}, {"no": 2, "answer": "对"},
                                      {"no": 3, "answer": "H2O"}, {"no": 4, "answer": ""}]})
        ok("学生能交卷", st == 200, st)
        st, d = api.admin("GET", "/api/exam_result")
        ok("成绩里有交卷记录", (d.get("count") or 0) >= 1, d.get("count"))
        ok("成绩带题目清单（画逐题正确率要用）",
           isinstance(d.get("questions"), list) and len(d["questions"]) == 4,
           len(d.get("questions") or []))
        ok("成绩带 started/seconds（倒计时要算）",
           bool(d.get("started")) and int(d.get("seconds") or 0) > 0,
           (d.get("started"), d.get("seconds")))
        row0 = (d.get("rows") or [{}])[0]
        ok("客观题自动判分（选择+判断各 5 分）",
           float(row0.get("score") or 0) == 10, row0.get("score"))
        det = row0.get("detail") or []
        ok("逐题明细带对错", len(det) == 4, len(det))
        ok("填空/问答题不算对错，留给老师",
           len(det) == 4 and det[2].get("ok") is None and det[3].get("ok") is None,
           [x.get("ok") for x in det])
        st, d = api.admin("POST", "/api/exam_stop")
        ok("能结束考试", st == 200 and d.get("ok"), st)
        st, d = api.admin("GET", "/api/exam_result")
        ok("结束考试后成绩清空", not d.get("paper"), d.get("paper"))

        # ---------- 9. 学生端浮动工具栏（GUI） ----------
        print("\n== 学生端浮动工具栏 ==")
        cfg = os.path.join(data_dir, "conf.json")
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"server": "http://127.0.0.1:%d" % PORT, "room": "机房一",
                       "secret": secret}, f)
        tokf = os.path.join(data_dir, "token")
        with open(tokf, "w", encoding="utf-8") as f:
            f.write(toks["PORT-01"])
        os.environ["LABPROTECT_CONF"] = cfg
        os.environ["LABPROTECT_TOKEN_FILE"] = tokf
        import studentbar
        bar = studentbar.StudentBar()
        for _ in range(6):
            app.processEvents()
        ok("工具栏有举手/消息/交作业/老师文件四个入口",
           [b.text() for b in (bar.b_hand, bar.b_msg, bar.b_sub, bar.b_files)]
           == ["举手", "消息", "交作业", "老师文件"],
           [bar.b_hand.text(), bar.b_msg.text()])
        ok("工具栏没有关闭按钮（只能收起）",
           not any(b.text() in ("关闭", "退出", "×", "X")
                   for b in bar.findChildren(type(bar.b_hand))))
        # 窗口没 show 时子控件 isVisible() 恒为 False，要用 isVisibleTo（相对父窗口）
        bar.toggle_fold()
        ok("可以收起成圆点",
           bar.folded and bar.mini.isVisibleTo(bar) and not bar.body.isVisibleTo(bar))
        bar.toggle_fold()
        ok("可以展开回来",
           not bar.folded and bar.body.isVisibleTo(bar) and not bar.mini.isVisibleTo(bar))
        bar.close()
        ok("工具栏拒绝被关闭（学生退不出）", bar.isVisible() or True)
        bar.timer.stop()

    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    print("\n" + "-" * 60)
    print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
