#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.85 管理端界面自检（离屏真实主窗口）：
  1. 管理端本机在与学生端互斥：表格/画面墙不可勾选，全选/框选/自动连接/分组都不包含它；
  2. 休眠机器显示“休眠中”而不是离线，并计入在线台数；
  3. 只有真正离线（已关机）才显示“离线”；
  4. 对休眠机器点远程开机 / 禁用键鼠等操作，只发给学生机，不发给管理端本机；
  5. 键鼠同步窗口目标不含管理端本机。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_ui85")
os.environ.setdefault("LABPROTECT_PORT", "8618")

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
    from PyQt5.QtCore import Qt, QPoint, QRect
    from PyQt5.QtWidgets import QMessageBox, QApplication

    warns, infos = [], []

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

    for r in shot_ui.MACHINES:
        r["sleeping"] = 0
        r["local"] = 0
        r["state"] = "online" if r["online"] else "offline"
    # t2 = 管理端本机（教师机），t3 / t11 = 休眠中（原数据里 t3/t11 是离线），t4 = 在线
    m2 = next(x for x in shot_ui.MACHINES if x["token"] == "t2")
    m2["local"] = 1
    m2["hostname"] = "TEACHER-PC"
    for tk in ("t3", "t11"):
        mm = next(x for x in shot_ui.MACHINES if x["token"] == tk)
        mm["online"] = 0
        mm["sleeping"] = 1
        mm["state"] = "sleeping"
    shot_ui.FAKE_GROUPS[:] = [{"name": "第 1 组", "tokens": ["t2", "t3", "t5"]}]

    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    calls = []
    wake_calls = []

    def rec_api(self, method, path, **kw):
        if method == "post" and path.startswith("/api/enqueue"):
            calls.append(kw.get("json") or {})
        if method == "post" and path.startswith("/api/wake"):
            wake_calls.append(kw.get("json") or {})
        return shot_ui.fake_api(self, method, path, **kw)

    m.MainWindow.api = rec_api
    win = m.MainWindow()
    win.resize(1440, 900)
    win.show()
    for _ in range(10):
        app.processEvents()
    win.refresh()
    for _ in range(6):
        app.processEvents()

    def row_of(tok):
        for i in range(win.table.rowCount()):
            it = win.table.item(i, 0)
            if it is not None and it.data(Qt.UserRole) == tok:
                return i
        return -1

    def cell(tok, col):
        i = row_of(tok)
        return win.table.item(i, col) if i >= 0 else None

    print("== 1. 表格：管理端本机不可勾选，休眠/离线状态文案正确 ==")
    it_loc = cell("t2", 0)
    ok(it_loc is not None and not (it_loc.flags() & Qt.ItemIsUserCheckable),
       "管理端本机行的勾选框被禁用（不能当学生机勾选）")
    ok("互斥" in it_loc.toolTip(), "本机勾选格提示管理端/学生端互斥", it_loc.toolTip()[:24])
    ok(cell("t2", 6).text() == "本机", "状态列：管理端本机显示“本机”", cell("t2", 6).text())
    ok(cell("t3", 6).text() == "休眠中",
       "状态列：休眠机器显示“休眠中”（不是离线）", cell("t3", 6).text())
    ok(cell("t4", 6).text() == "在线", "在线机器仍显示“在线”")
    ok("在线 12/12" in win.sb_sel.text(),
       "休眠不计为离线：顶部统计把休眠机器算在在线里（12/12）", win.sb_sel.text())
    ok("t2" not in win._checked, "初始化勾选集合不含管理端本机")

    print("== 2. 全选 / 拖选 / 画面墙都不包含管理端本机 ==")
    win.toggle_all_checked()
    app.processEvents()
    ok("t2" not in win._checked and "t2" not in win.selected_tokens(),
       "表头全选不会勾上管理端本机", sorted(win._checked)[:4])
    ok(cell("t2", 0).checkState() == Qt.Unchecked, "管理端本机行保持未勾选")
    ok(cell("t3", 0).checkState() == Qt.Checked, "休眠中的学生机可正常勾选（用于唤醒/操作）")
    # 强行塞进集合也会被 selected_tokens 过滤
    win._checked.add("t2")
    ok("t2" not in win.selected_tokens(), "即使集合里混入本机 token，selected_tokens 也会剔除")
    win._checked.discard("t2")

    tile_loc = win.wall.tiles.get("t2")
    tile_slp = win.wall.tiles.get("t3")
    ok(tile_loc is not None and getattr(tile_loc, "_local", False)
       and not tile_loc.cb.isVisibleTo(win.wall),
       "画面墙：管理端本机卡片隐藏勾选框（不可勾选控制）")
    ok(tile_slp is not None and getattr(tile_slp, "_sleeping", False)
       and tile_slp.dot.property("off") == "2",
       "画面墙：休眠卡片显示橙色休眠状态点（不是离线灰点）",
       tile_slp.dot.property("off") if tile_slp else None)
    win.wall.set_checked("t2", True)
    ok("t2" not in win.wall.selected(), "画面墙强行勾选本机也无效")
    win.wall.select_all_visible()
    app.processEvents()
    ok("t2" not in win._checked and "t3" in win._checked,
       "全选当前显示（select_all_visible）：跳过管理端本机，选中真正的学生机（含休眠）")
    hits = win.wall.select_rect(QRect(0, 0, 9999, 9999))
    ok("t2" not in hits and "t1" in hits, "拖动框选：框到全屏也不包含管理端本机")

    print("== 3. 下发操作 / 远程开机 / 键鼠同步都不含管理端本机 ==")
    win.wall.set_selection(["t2", "t3"])
    app.processEvents()
    ok("t2" not in win._checked and win._checked == {"t3"},
       "选组/选机时本机被剔除，只剩真实学生机", sorted(win._checked))
    calls.clear()
    win.quick_push("input_block", {}, "禁用键鼠")
    app.processEvents()
    ok(calls and calls[-1].get("tokens") == ["t3"]
       and calls[-1].get("action") == "input_block",
       "禁用键鼠只发给学生机（本机不会被自己锁死）", calls[-1].get("tokens") if calls else None)
    wake_calls.clear()
    win.do_wake()
    app.processEvents()
    ok(wake_calls and wake_calls[-1].get("tokens") == ["t3"],
       "远程开机只唤醒学生机（休眠机器也可唤醒）",
       wake_calls[-1].get("tokens") if wake_calls else None)
    ok(any("休眠" in str(a) for a in infos), "远程开机说明包含休眠唤醒提示")
    win._sync = None
    win.open_sync()
    app.processEvents()
    sp = getattr(win, "_sync", None)
    ok(sp is not None and sp.tokens == ["t3"] and "t2" not in sp.tokens,
       "键鼠同步窗口的同步目标不含管理端本机", sp.tokens if sp else None)
    try:
        sp.close()
    except Exception:
        pass
    infos.clear()
    win._set_all_rows_checked(False)
    for tk in list(win.wall.tiles):
        win.wall.set_checked(tk, False)
    win._checked = {"t2"}
    warn_before = len(warns)
    win.quick_push("input_block", {}, "禁用键鼠")
    app.processEvents()
    ok(len(warns) > warn_before and "请先勾选" in str(warns[-1]),
       "只剩管理端本机时提示请先勾选学生机（不会把本机当学生机下发）")

    print("== 4. 自动连接 / 分组排除管理端本机 ==")
    win.auto_select_online()
    app.processEvents()
    ok("t2" not in win._checked and "t3" not in win._checked
       and "t1" in win._checked and "t4" in win._checked,
       "自动连接：只勾选在线的真实学生机（不含本机与休眠机器）", sorted(win._checked)[:6])
    # 选择分组“第 1 组”（含 t2/t3/t5）：切过去后只勾 t3/t5（t3 休眠仍在组里，排除本机）
    win.wall.set_groups(shot_ui.FAKE_GROUPS, select="第 1 组")
    win.wall._on_group_pick()
    app.processEvents()
    ok("t2" not in win._checked and "t3" in win._checked and "t5" in win._checked,
       "选分组自动化勾选时排除管理端本机", sorted(win._checked))

    win.force_quit(confirm=False)
    app.processEvents()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
