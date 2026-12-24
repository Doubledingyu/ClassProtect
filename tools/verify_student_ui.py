#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""学生端界面自检：顶部呼出工具条 + 文件收集弹窗。

不需要真管理端：只验证
  1. collect_dialog.py 能按目录/扩展名扫描出应提交的文件；
  2. 提交弹窗创建后默认勾选这些文件、提示文案正确；
  3. studentbar.py 默认位于屏幕顶部正中，能收起/展开，
     鼠标移到屏幕顶部中间自动呼出，离开后自动收起。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "build", "client", "opt", "labprotect")
PY = "/usr/bin/python3"
if not os.path.isfile(PY):
    PY = sys.executable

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
    tmp = tempfile.mkdtemp(prefix="lp_ui_")
    try:
        for n in ("作业1.docx", "作业2.pdf", "忽略.txt"):
            with open(os.path.join(tmp, n), "w", encoding="utf-8") as f:
                f.write("x")
        script = os.path.join(APP, "collect_dialog.py")
        env = dict(os.environ)
        env.setdefault("DISPLAY", ":0")
        env["QT_QPA_PLATFORM"] = env.get("QT_QPA_PLATFORM", "xcb")

        print("== 文件收集弹窗 ==")
        r = subprocess.run([PY, script, "--scan-only", "--path", tmp,
                            "--exts", "docx,pdf"],
                           capture_output=True, text=True, env=env, timeout=20)
        try:
            d = json.loads((r.stdout or "").strip().splitlines()[-1])
        except Exception:
            d = {}
        ok(r.returncode == 0 and len(d.get("files") or []) == 2,
           "按扩展名筛选出 2 个待提交文件", d.get("files"))

        r = subprocess.run([PY, script, "--selftest", "--server", "http://127.0.0.1:1",
                            "--token", "tk", "--path", tmp, "--exts", "docx,pdf"],
                           capture_output=True, text=True, env=env, timeout=30)
        try:
            d = json.loads((r.stdout or "").strip().splitlines()[-1])
        except Exception:
            d = {}
        ok(r.returncode == 0 and d.get("count") == 2 and d.get("checked") == 2,
           "弹窗自动列出并默认勾选文件", "%s / %s" % (d.get("count"), d.get("checked")))
        ok("2" in str(d.get("tip", "")), "弹窗提示已勾选数量", d.get("tip"))

        print("== 顶部呼出工具条 ==")
        conf = os.path.join(tmp, "conf.json")
        tok = os.path.join(tmp, "tok")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump({"server": "http://127.0.0.1:1", "room": "机房1"}, f)
        with open(tok, "w", encoding="utf-8") as f:
            f.write("abc")
        env2 = dict(env, LABPROTECT_CONF=conf, LABPROTECT_TOKEN_FILE=tok)
        code = r'''
import sys
sys.path.insert(0, %r)
from PyQt5.QtWidgets import QApplication
from PyQt5.QtCore import QPoint, Qt
import studentbar as sb
app = QApplication(sys.argv[:1])
bar = sb.StudentBar()
bar.setAttribute(Qt.WA_DontShowOnScreen, True)
bar.show()
for _ in range(5):
    app.processEvents()
scr = QApplication.primaryScreen().availableGeometry()
res = {}
res["initial_expanded"] = (not bar.folded) and bar.body.isVisible() and (not bar.tab.isVisible())
res["top_center"] = abs((bar.x() + bar.width() // 2) - scr.center().x()) <= 2 and bar.y() == scr.top()
res["tab_text"] = bar.tab.text()
res["tab_h"] = bar.tab.height()
res["tab_w"] = bar.tab.width()
bar.collapse(); app.processEvents()
res["collapsed"] = bar.folded and bar.tab.isVisible() and (not bar.body.isVisible())
class FakeCursor:
    p = QPoint(scr.center().x(), 0)
    @staticmethod
    def pos():
        return FakeCursor.p
sb.QCursor = FakeCursor
bar._poll_cursor(); app.processEvents()
bar._hover_expand(); app.processEvents()
res["hover_top_expand"] = not bar.folded
FakeCursor.p = QPoint(10, 500)
bar._poll_cursor(); app.processEvents()
res["leave_timer"] = bar._leave_timer.isActive()
bar._auto_fold(); app.processEvents()
res["auto_collapse"] = bar.folded
import json
print("UIJSON:" + json.dumps(res, ensure_ascii=False))
''' % APP
        r = subprocess.run([PY, "-c", code], capture_output=True, text=True,
                           env=env2, timeout=30)
        line = ""
        for ln in (r.stdout or "").splitlines():
            if ln.startswith("UIJSON:"):
                line = ln[len("UIJSON:"):]
        try:
            u = json.loads(line)
        except Exception:
            u = {}
        ok(bool(u.get("initial_expanded")), "启动时展开显示入口")
        ok(bool(u.get("top_center")), "工具条贴在屏幕顶部正中")
        ok(str(u.get("tab_text", "x")) == "" and int(u.get("tab_h", 99)) <= 8,
           "收起后是一条很窄的细黑条（无文字、高度 ≤8px）",
           "%sx%s %r" % (u.get("tab_w"), u.get("tab_h"), u.get("tab_text")))
        ok(bool(u.get("collapsed")), "可收起为顶部细黑条")
        ok(bool(u.get("hover_top_expand")), "鼠标移到屏幕顶部中间自动呼出")
        ok(bool(u.get("leave_timer")), "鼠标离开后启动收起计时")
        ok(bool(u.get("auto_collapse")), "离开后自动收起")
        if r.returncode != 0 and FAIL:
            print(r.stderr[-400:])

        print("== 指令去重（防止文件搜集弹窗重复弹出） ==")
        code2 = r'''
import sys, time, threading
sys.path.insert(0, %r)
import agent
calls = []
ev = threading.Event()
def fake_execute(server, token, cmd):
    calls.append(cmd.get("id"))
    ev.set()
    time.sleep(0.4)
agent.execute = fake_execute
cmd = {"id": 99001, "action": "collect_file", "payload": {}}
r1 = agent.run_cmd_once("http://127.0.0.1:1", "tk", cmd)
r2 = agent.run_cmd_once("http://127.0.0.1:1", "tk", cmd)
r3 = agent.run_cmd_once("http://127.0.0.1:1", "tk", cmd)
ev.wait(2)
time.sleep(0.5)
r4 = agent.run_cmd_once("http://127.0.0.1:1", "tk", cmd)
time.sleep(0.2)
import json
print("DEDUP:" + json.dumps({"r1": r1, "r2": r2, "r3": r3, "calls_while_running": len(calls) - (1 if r4 else 0), "r4": r4, "total": len(calls), "bar_running": agent.studentbar_running()}))
''' % APP
        r = subprocess.run([PY, "-c", code2], capture_output=True, text=True,
                           env=env2, timeout=30)
        dd = {}
        for ln in (r.stdout or "").splitlines():
            if ln.startswith("DEDUP:"):
                dd = json.loads(ln[len("DEDUP:"):])
        ok(dd.get("r1") is True and dd.get("r2") is False and dd.get("r3") is False,
           "执行中的同一指令被跳过", dd)
        ok(dd.get("calls_while_running") == 1, "心跳重复下发只执行一次", dd)
        ok(dd.get("r4") is True and dd.get("total") == 2, "执行完成后可重新执行（重试语义）", dd)
        ok(dd.get("bar_running") is False,
           "空闲时 studentbar_running 返回 False（不再 pgrep 自匹配）", dd.get("bar_running"))

        print("== 双击进入的远程控制窗口 ==")
        code3 = r'''
import sys, json
sys.path.insert(0, %r)
sys.path.insert(0, %r)
from PyQt5.QtWidgets import QApplication
from PyQt5.QtGui import QPixmap, QColor, QMouseEvent, QKeyEvent, QPalette
from PyQt5.QtCore import Qt, QPointF, QEvent
app = QApplication(sys.argv[:1])
import manager
manager.SESSION["token"] = "x"
manager.BASE = "http://127.0.0.1:1"
dlg = manager.SingleViewDialog("tk123", "TEST")
dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
dlg.resize(1000, 650)
dlg.show()
app.processEvents()
evs = []
dlg._rc.push = lambda e: evs.append(e)
pm = QPixmap(1920, 1080)
pm.fill(QColor("#fff"))
dlg._raw = pm
dlg._sync_canvas_size()
dlg._apply()
app.processEvents()
cx, cy = dlg.pic.width() // 2, dlg.pic.height() // 2
dlg.eventFilter(dlg.pic, QMouseEvent(QEvent.MouseMove, QPointF(cx, cy),
                                     Qt.NoButton, Qt.NoButton, Qt.NoModifier))
dlg.eventFilter(dlg.pic, QMouseEvent(QEvent.MouseButtonPress, QPointF(cx, cy),
                                     Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
dlg.eventFilter(dlg.pic, QMouseEvent(QEvent.MouseButtonRelease, QPointF(cx, cy),
                                     Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
dlg.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_C, Qt.ControlModifier, "c"))
dlg.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier, ""))
dlg.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.ShiftModifier, "A"))
res = {"events": evs, "has_send_btn": hasattr(dlg, "_send"),
       "dims": list(dlg._rc_dims),
       "title": dlg.windowTitle(),
       "full": bool(dlg.isFullScreen()),
       "opaque": not bool(dlg.testAttribute(Qt.WA_TranslucentBackground)),
       "bg": dlg.palette().color(QPalette.Window).name(),
       "has_bar": hasattr(dlg, "bar")}
dlg.timer.stop()
dlg._rc.stop()
dlg._rc.wait(500)
dlg.close()
print("RCJSON:" + json.dumps(res, ensure_ascii=False))
''' % (os.path.join(ROOT, "manager"), os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager"))
        r = subprocess.run([PY, "-c", code3], capture_output=True, text=True,
                           env=env2, timeout=40)
        rc = {}
        for ln in (r.stdout or "").splitlines():
            if ln.startswith("RCJSON:"):
                rc = json.loads(ln[len("RCJSON:"):])
        evs = rc.get("events") or []
        kinds = [e.get("t") for e in evs]
        ok(kinds[:4] == ["cursor", "move", "mdown", "mup"] and "key" in kinds and "type" in kinds,
           "鼠标移动/点击/键盘/组合键/文字均转成控制事件", kinds)
        mv = next((e for e in evs if e.get("t") == "move"), {})
        ok(abs(mv.get("x", -1) - 960) <= 2 and abs(mv.get("y", -1) - 540) <= 2,
           "窗口坐标按比例映射到学生机 1920×1080", mv)
        keys = [e.get("key") for e in evs if e.get("t") == "key"]
        ok("ctrl+c" in keys and "Delete" in keys, "快捷键与功能键映射正确", keys)
        ok(not rc.get("has_send_btn") and "远程控制" in str(rc.get("title", "")),
           "窗口改为远程控制（不再堆关机/重启按钮）", rc.get("title"))
        ok(bool(rc.get("full")), "双击进入默认全屏显示")
        ok(bool(rc.get("opaque")) and str(rc.get("bg", "")).lower() == "#000000",
           "窗口背景纯黑不透明（外圈不透桌面）", (rc.get("opaque"), rc.get("bg")))
        ok(not rc.get("has_bar"), "远程控制窗口不再有底部控制条（不遮挡学生画面，Esc 退出）")
        if r.returncode != 0:
            print((r.stderr or "")[-300:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("")
    print("结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
