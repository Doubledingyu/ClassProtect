#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.87 管理端自检（离屏真实主窗口）：
  1. 左侧栏「系统操作」：一键还原挪走，原位替换为「一键解冻」；一键还原仍在报告视图/还原点弹窗保留；
  2. 抢答竞赛视图：发了题立即刷新（不用切页）；学生抢答后自动刷新，保留原选中行；
  3. 答题卡视图：学生交卷后自动刷新；发卷/结束考试后立即刷新；数据没变不重建表格；
  4. 「查看结果」/「成绩」弹窗打开期间自动刷新；
  5. 策略视图（类似页面）操作记录自动刷新。
"""
import copy
import json
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_live87")
os.environ.setdefault("LABPROTECT_PORT", "8619")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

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


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def main():
    from PyQt5.QtCore import Qt, QTimer
    from PyQt5.QtWidgets import (QMessageBox, QInputDialog, QDialog, QApplication,
                                 QPushButton, QTableWidget)

    infos, warns = [], []

    def _info(*a, **k):
        infos.append(a)
        return QMessageBox.Ok

    def _warn(*a, **k):
        warns.append(a)
        return QMessageBox.Ok

    QMessageBox.information = staticmethod(_info)
    QMessageBox.warning = staticmethod(_warn)
    QMessageBox.critical = staticmethod(_info)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    import manager as m
    import shot_ui

    for r in shot_ui.MACHINES:
        r["sleeping"] = 0
        r["local"] = 0
        r["state"] = "online" if r["online"] else "offline"

    now = time.time()
    state = {
        "calls": [],
        "interact": {
            "ok": True, "kind": "quiz", "title": "第一题：水的沸点是多少？",
            "options": [], "seconds": 60, "started": now - 5, "mode": "oral",
            "answer": "", "replies": [
                {"token": "t1", "hostname": "LAB-PC-01", "answer": "抢答",
                 "ts": now - 3, "seq": 1},
            ],
        },
        "exam": {
            "ok": True, "paper": "p1", "title": "随堂测验", "count": 2, "total": 20,
            "started": now - 20, "seconds": 600,
            "questions": [
                {"no": 1, "type": "choice", "title": "第一题", "score": 10},
                {"no": 2, "type": "judge", "title": "第二题", "score": 10},
            ],
            "rows": [
                {"token": "t1", "hostname": "LAB-PC-01", "score": 20, "total": 20,
                 "submit": now - 10,
                 "detail": [{"no": 1, "ok": True}, {"no": 2, "ok": True}]},
                {"token": "t2", "hostname": "LAB-PC-02", "score": 10, "total": 20,
                 "submit": now - 5,
                 "detail": [{"no": 1, "ok": True}, {"no": 2, "ok": False}]},
            ],
        },
        "audit": [
            {"ts": now - 30, "ip": "10.0.0.5", "event": "下发网页限制",
             "detail": "game.qq.com", "level": "info"},
        ],
    }

    def fake_api(self, method, path, **kw):
        if path.startswith("/api/interact_state"):
            d = copy.deepcopy(state["interact"])
            d.setdefault("ok", True)
            return shot_ui.FakeResp(d)
        if path.startswith("/api/exam_result"):
            d = copy.deepcopy(state["exam"])
            d["count"] = len(d.get("rows") or [])
            d.setdefault("ok", True)
            return shot_ui.FakeResp(d)
        if path.startswith("/api/audit"):
            return shot_ui.FakeResp(copy.deepcopy(state["audit"]))
        if path == "/api/enqueue":
            body = kw.get("json") or {}
            state["calls"].append(body)
            act = body.get("action")
            if act == "interact":
                pl = body.get("payload") or {}
                state["interact"] = {
                    "ok": True, "kind": pl.get("kind") or "signin",
                    "title": pl.get("title") or "",
                    "options": list(pl.get("options") or []),
                    "seconds": int(pl.get("seconds") or 60),
                    "started": time.time(),
                    "mode": pl.get("mode") or "",
                    "answer": pl.get("answer") or "",
                    "replies": [],
                }
            elif act == "exam_start":
                pl = body.get("payload") or {}
                state["exam"] = {
                    "ok": True, "paper": pl.get("paper_id") or "p1",
                    "title": "随堂小测", "count": 0, "total": 20,
                    "started": time.time(), "seconds": int(pl.get("seconds") or 600),
                    "questions": [
                        {"no": 1, "type": "choice", "title": "第一题", "score": 20},
                    ],
                    "rows": [],
                }
            elif act == "exam_stop":
                state["exam"] = {
                    "ok": True, "paper": "", "title": "", "count": 0, "total": 0,
                    "started": 0, "seconds": 0, "questions": [], "rows": [],
                }
            return shot_ui.FakeResp({"ok": True, "ids": []})
        if path == "/api/exam_stop":
            state["exam"] = {
                "ok": True, "paper": "", "title": "", "count": 0, "total": 0,
                "started": 0, "seconds": 0, "questions": [], "rows": [],
            }
            return shot_ui.FakeResp({"ok": True, "title": "随堂测验"})
        if path == "/api/exam_start":
            state["exam"] = {
                "ok": True, "paper": "p1", "title": "随堂小测", "count": 0, "total": 20,
                "started": time.time(), "seconds": 600,
                "questions": [{"no": 1, "type": "choice", "title": "第一题", "score": 20}],
                "rows": [],
            }
            return shot_ui.FakeResp({"ok": True})
        return shot_ui.fake_api(self, method, path, **kw)

    m.MainWindow.api = fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(1440, 900)
    win.show()
    pump(app, 0.4)
    win.refresh()
    pump(app, 0.2)
    win.confirm_dangerous = lambda *a, **k: "pw"

    def tab_index(title):
        return next(i for i in range(win.tabs.count())
                    if win.tabs.tabText(i) == title)

    # ============================================================
    print("== 1. 左侧栏：一键还原挪走，替换为一键解冻 ==")
    side_labels = [b.text() for b in win.findChildren(QPushButton)
                   if b.objectName() == "sideBtn"]
    ok("一键解冻" in side_labels and "一键冻结" in side_labels,
       "左侧栏「系统操作」有「一键解冻」和「一键冻结」",
       [x for x in side_labels if "冻" in x or "还原" in x])
    ok("一键还原" not in side_labels, "左侧栏不再有「一键还原」")
    b_unfreeze = win._side_btns.get("一键解冻")
    ok(b_unfreeze is not None and "解冻" in b_unfreeze.toolTip(),
       "「一键解冻」按钮已登记并带说明提示")

    win._checked = {"t1"}
    win._sync_table_checks()
    win._update_top_sel()
    state["calls"] = []
    if b_unfreeze is not None:
        b_unfreeze.click()
        pump(app, 0.1)
    sent = [c for c in state["calls"] if c.get("action") == "unfreeze"]
    ok(len(sent) == 1 and sent[0].get("tokens") == ["t1"],
       "点「一键解冻」下发 unfreeze 到勾选机器", sent[:1])

    all_btns = [b.text() for b in win.findChildren(QPushButton)]
    ok("一键还原" in all_btns, "一键还原仍保留在报告视图操作栏等位置")
    try:
        dlg_b = m.BaselinesDialog(win)
        texts = [b.text() for b in dlg_b.findChildren(QPushButton)]
        ok(any("一键还原" in t for t in texts),
           "还原点管理弹窗里也有一键还原入口", [t for t in texts if "还原" in t])
        dlg_b.close()
        pump(app, 0.05)
    except Exception as e:
        ok(False, "还原点管理弹窗里也有一键还原入口", e)

    # ============================================================
    print("== 2. 抢答竞赛视图：发题即刷新 + 抢答自动刷新 ==")
    idx_q = tab_index("抢答竞赛视图")
    win.tabs.setCurrentIndex(idx_q)
    pump(app, 0.15)
    ok(win.quiz_table.rowCount() == 1, "进入抢答视图显示 1 条应答", win.quiz_table.rowCount())
    win.quiz_table.selectRow(0)
    pump(app, 0.05)

    # 学生又抢答一台：不切页、不点刷新
    state["interact"]["replies"].append(
        {"token": "t2", "hostname": "LAB-PC-02", "answer": "抢答",
         "ts": time.time(), "seq": 2})
    pump(app, 1.6)
    ok(win.quiz_table.rowCount() == 2, "学生抢答后榜单自动出现第 2 条", win.quiz_table.rowCount())
    ok("2 台" in win.quiz_kpi["joined"].lb_value.text(),
       "概览条已应答台数自动更新", win.quiz_kpi["joined"].lb_value.text())
    ok(win.quiz_table.currentRow() == 0,
       "自动刷新后保留原来选中的行", win.quiz_table.currentRow())
    ok(win.view_live_timer.isActive() and win.view_live_timer.interval() <= 1500,
       "停留视图自动刷新定时器已启动", win.view_live_timer.interval())

    # 结束上一轮 → 空态；然后直接“发题”，不切页看是否立即显示题面
    state["interact"] = {"ok": True, "kind": "", "title": "", "options": [],
                         "seconds": 0, "started": 0, "mode": "", "answer": "",
                         "replies": []}
    win.refresh_interact()
    pump(app, 0.1)
    ok(win.quiz_stack.currentIndex() == 0, "无互动时显示空态")
    QInputDialog.getText = staticmethod(lambda *a, **k: ("新题：浮力方向？", True))
    QInputDialog.getItem = staticmethod(lambda *a, **k: ("口头抢答（先抢到先答）", True))
    QInputDialog.getInt = staticmethod(lambda *a, **k: (30, True))
    win.do_quiz()
    pump(app, 0.15)
    ok(win.quiz_stack.currentIndex() == 1 and "浮力方向" in win.quiz_title.text(),
       "发了题后当前页立即显示题面（不用切走再切回来）",
       (win.quiz_stack.currentIndex(), win.quiz_title.text()))
    ok(win.quiz_table.rowCount() == 0, "新题榜单清空", win.quiz_table.rowCount())
    state["interact"]["replies"].append(
        {"token": "t3", "hostname": "LAB-PC-03", "answer": "抢答",
         "ts": time.time(), "seq": 1})
    pump(app, 1.6)
    ok(win.quiz_table.rowCount() == 1 and "LAB-PC-03" in win.quiz_table.item(0, 1).text(),
       "新题有学生抢答后自动出现榜单", win.quiz_table.rowCount())

    # ============================================================
    print("== 3. 答题卡视图：交卷自动刷新 + 发卷/结束立即刷新 ==")
    idx_e = tab_index("答题卡视图")
    win.tabs.setCurrentIndex(idx_e)
    pump(app, 0.15)
    ok(win.exam_table.rowCount() == 2, "进入答题卡视图显示 2 人交卷", win.exam_table.rowCount())
    it0 = win.exam_table.item(0, 1)
    pump(app, 1.4)
    ok(win.exam_table.item(0, 1) is it0, "数据没变时自动刷新不重建表格（不闪、不丢选中）")

    state["exam"]["rows"].append({
        "token": "t5", "hostname": "LAB-PC-05", "score": 15, "total": 20,
        "submit": time.time(),
        "detail": [{"no": 1, "ok": True}, {"no": 2, "ok": False}]})
    pump(app, 1.6)
    ok(win.exam_table.rowCount() == 3, "学生交卷后得分榜自动多一行", win.exam_table.rowCount())
    ok("3 人" in win.exam_kpi["count"].lb_value.text(),
       "概览条已交卷人数自动更新", win.exam_kpi["count"].lb_value.text())

    # 结束考试 → 立即回到空态（不切页）
    win.exam_stop()
    pump(app, 0.15)
    ok(win.exam_stack.currentIndex() == 0, "结束考试后当前页立即回到未开始空态")
    ok(win.exam_table.rowCount() == 0, "结束考试后得分榜清空", win.exam_table.rowCount())

    # 发卷 → 立即显示考试（不切页）
    class _FakePaper:
        def __init__(self, *a, **k):
            self.paper_id = "p1"

        def exec_(self):
            return QDialog.Accepted

    old_paper = m.PaperDialog
    m.PaperDialog = _FakePaper
    QInputDialog.getInt = staticmethod(lambda *a, **k: (10, True))
    try:
        win.exam_paper()
    finally:
        m.PaperDialog = old_paper
    pump(app, 0.15)
    ok(win.exam_stack.currentIndex() == 1 and "随堂小测" in win.exam_stat.text(),
       "发卷后当前页立即显示考试（不用切走再切回来）", win.exam_stat.text())

    # ============================================================
    print("== 4. 「查看结果」与「成绩」弹窗打开期间自动刷新 ==")
    state["interact"]["replies"] = [
        {"token": "t1", "hostname": "LAB-PC-01", "answer": "抢答",
         "ts": time.time(), "seq": 1}]
    got = {}

    def _add_reply():
        state["interact"]["replies"].append(
            {"token": "t2", "hostname": "LAB-PC-02", "answer": "抢答",
             "ts": time.time(), "seq": 2})

    def _inspect_close(key):
        def _f():
            d = QApplication.activeModalWidget()
            tb = d.findChild(QTableWidget) if d is not None else None
            got[key] = (tb.rowCount() if tb is not None else -1,
                        d.windowTitle() if d is not None else "")
            if d is not None:
                d.accept()
        return _f

    QTimer.singleShot(300, _add_reply)
    QTimer.singleShot(2300, _inspect_close("dialog"))
    win.show_interact_result()
    ok(got.get("dialog", (-1,))[0] == 2 and "已应答 2 台" in got.get("dialog", ("", ""))[1],
       "抢答结果弹窗不关闭自动刷新出新抢答", got.get("dialog"))

    state["exam"]["rows"] = [
        {"token": "t1", "hostname": "LAB-PC-01", "score": 20, "total": 20,
         "submit": time.time(), "detail": [{"no": 1, "ok": True}]}]

    def _add_exam_row():
        state["exam"]["rows"].append(
            {"token": "t6", "hostname": "LAB-PC-06", "score": 12, "total": 20,
             "submit": time.time(), "detail": [{"no": 1, "ok": False}]})

    QTimer.singleShot(300, _add_exam_row)
    QTimer.singleShot(2300, _inspect_close("exam_dialog"))
    win.exam_result()
    ok(got.get("exam_dialog", (-1,))[0] == 2
       and "2 人交卷" in got.get("exam_dialog", ("", ""))[1],
       "成绩弹窗不关闭自动刷新出新交卷", got.get("exam_dialog"))

    # ============================================================
    print("== 5. 策略视图（同类页面）操作记录自动刷新 ==")
    idx_p = tab_index("策略视图")
    win.tabs.setCurrentIndex(idx_p)
    pump(app, 0.2)
    ok(win.pol_table.rowCount() == 1, "进入策略视图显示 1 条策略记录", win.pol_table.rowCount())
    state["audit"].insert(0, {"ts": time.time(), "ip": "10.0.0.9",
                              "event": "下发程序限制", "detail": "qq", "level": "info"})
    pump(app, 2.6)
    ok(win.pol_table.rowCount() == 2, "新策略操作记录自动出现在表格", win.pol_table.rowCount())

    win.force_quit(confirm=False)
    pump(app, 0.1)
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
