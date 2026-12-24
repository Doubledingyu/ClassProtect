#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""勾选保持自检（3.1.78）：解决“明明勾选了机器，点解冻/冻结却提示请先勾选机器”。

覆盖：
  1. 勾选后机器短暂离线（冻结/解冻后学生机重启、网络抖动），3 秒一次的刷新
     不再清掉勾选；表格仍显示勾选、状态栏仍显示已选台数；
  2. 切换功能室过滤（勾选行不在表格里）时 selected_tokens 仍返回已勾机器；
  3. 在画面墙勾选同样生效；
  4. 取消勾选后立即从选中集合移除；
  5. 点“解冻”确认后真正下发到已选机器，不再弹“请先勾选机器”；
  6. 机器被清理（记录删除）后不残留幽灵勾选，才提示未勾选；
  7. 广播房间列表按已勾机器（缓存）取功能室，不因过滤丢房间。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_selkeep")
os.environ.setdefault("LABPROTECT_PORT", "8615")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, BUILD_CLI)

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


def main():
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QMessageBox

    warns = []
    infos = []

    def _warn(*a, **k):
        warns.append(a)
        return QMessageBox.Ok

    def _info(*a, **k):
        infos.append(a)
        return QMessageBox.Ok

    QMessageBox.warning = staticmethod(_warn)
    QMessageBox.information = staticmethod(_info)
    QMessageBox.critical = staticmethod(_info)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    import manager as m
    import shot_ui

    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    win = m.MainWindow()
    win.resize(1440, 900)
    win.show()
    for _ in range(8):
        app.processEvents()

    def row_of(tok):
        for i in range(win.table.rowCount()):
            it = win.table.item(i, 0)
            if it is not None and it.data(Qt.UserRole) == tok:
                return i
        return -1

    def row_checked(tok):
        i = row_of(tok)
        return i >= 0 and win.table.item(i, 0).checkState() == Qt.Checked

    # 清空默认勾选，单独从 t1 开始验证
    win.auto_select_online()
    win._checked = set()
    for tk in list(win.wall.tiles):
        win.wall.set_checked(tk, False)
    win.refresh()
    for _ in range(4):
        app.processEvents()
    ok(win.selected_tokens() == [] and len(win._checked) == 0, "初始：未勾选任何机器")

    print("== 1. 勾选后机器短暂离线，刷新不清勾选 ==")
    i1 = row_of("t1")
    ok(i1 >= 0, "列表中找到 t1")
    win.table.item(i1, 0).setCheckState(Qt.Checked)
    app.processEvents()
    ok("t1" in win._checked and win.selected_tokens() == ["t1"],
       "勾选 t1 后进入选中集合", win.selected_tokens())
    # 模拟冻结/解冻后学生机重启：刷新数据里 t1 变成离线
    m1 = next(x for x in shot_ui.MACHINES if x["token"] == "t1")
    m1["online"] = 0
    win.refresh()
    for _ in range(4):
        app.processEvents()
    ok("t1" in win._checked, "机器离线后仍保留勾选（不再被 3 秒刷新冲掉）")
    ok(row_checked("t1"), "刷新后表格该行仍显示为勾选")
    ok(win.selected_tokens() == ["t1"], "selected_tokens 仍返回 t1（点操作不再提示未勾选）",
       win.selected_tokens())
    ok("已选 1 台" in win.sb_sel.text(), "状态栏显示 已选 1 台", win.sb_sel.text())

    print("== 2. 切换功能室过滤（勾选行不在表格里）仍算已选 ==")
    win.room_filter.setCurrentText("机房二")
    for _ in range(4):
        app.processEvents()
    ok(row_of("t1") < 0, "当前过滤下 t1 不在表格里")
    ok(win.selected_tokens() == ["t1"],
       "过滤后 selected_tokens 仍返回 t1（以全局勾选集合为准）", win.selected_tokens())
    ok(win._sel_rooms() == ["机房一"], "广播功能室按已勾机器取到 机房一（不因过滤丢失）",
       win._sel_rooms())
    win.room_filter.setCurrentText("全部")
    m1["online"] = 1
    win.refresh()
    for _ in range(4):
        app.processEvents()

    print("== 3. 画面墙勾选同样生效 ==")
    win._wall_toggled("t2", True)
    for _ in range(4):
        app.processEvents()
    ok("t2" in win._checked and row_checked("t2"), "画面墙勾选 t2 → 列表同步勾选")
    ok(set(win.selected_tokens()) == {"t1", "t2"}, "选中集合包含 t1、t2", win.selected_tokens())

    print("== 4. 点解冻确认后真正下发，不弹“请先勾选机器” ==")
    sent = []
    orig_api = win.api

    def cap_api(method, path, **kw):
        if path == "/api/enqueue":
            sent.append(kw.get("json"))
            return shot_ui.FakeResp({"ok": True, "ids": []})
        return orig_api(method, path, **kw)

    win.api = cap_api
    win.confirm_dangerous = lambda action=None: "Admin@123"
    warns.clear()
    win.do_unfreeze()
    for _ in range(4):
        app.processEvents()
    ok(not any("请先勾选" in str(a) for a in warns), "没有弹“请先勾选机器”警告", warns[:1])
    ok(len(sent) == 1 and sent[0].get("action") == "unfreeze"
       and set(sent[0].get("tokens", [])) == {"t1", "t2"},
       "解冻指令下发到已勾选的 2 台机器", sent[0].get("tokens") if sent else None)
    win.api = orig_api
    win.confirm_dangerous = m.MainWindow.confirm_dangerous

    print("== 5. 取消勾选后立即移出选中集合 ==")
    i1 = row_of("t1")
    win.table.item(i1, 0).setCheckState(Qt.Unchecked)
    for _ in range(4):
        app.processEvents()
    ok("t1" not in win._checked and win.selected_tokens() == ["t2"],
       "取消勾选 t1 后只剩 t2", win.selected_tokens())

    print("== 6. 机器记录被清理后不残留幽灵勾选；空选才提示 ==")
    shot_ui.MACHINES[:] = [x for x in shot_ui.MACHINES if x["token"] != "t2"]
    win.refresh()
    for _ in range(4):
        app.processEvents()
    ok("t2" not in win._checked and win.selected_tokens() == [],
       "已清理的机器从勾选集合移除", win.selected_tokens())
    warns.clear()
    sent.clear()
    win.api = cap_api
    win.push("unfreeze", {}, action_name="解除冻结")
    for _ in range(4):
        app.processEvents()
    ok(any("请先勾选" in str(a) for a in warns) and not sent,
       "确实没有可操作机器时才提示“请先勾选机器”")
    win.api = orig_api

    try:
        win.force_quit(confirm=False)
        app.processEvents()
    except Exception:
        pass
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
