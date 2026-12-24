#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.83 界面交互自检（离屏真实主窗口）。

覆盖本轮 7 项需求：
  1. 批量关机/重启不再要管理密码（危险操作集合里已移除；其它高危仍需密码）；
  2. 监控视图勾选交互：单击单选/再点取消、Ctrl 加选减选、Shift 连选、点空白取消全部、拖动框选（1.0.5）；
  3. 监控视图机器分组：建分组、下拉选组过滤+自动勾选、对整组操作、切回全部；
  4. 报告视图表头全选复选框（全选/取消/半选），点击切换；
  5. “选择”列表头不再有“选择”文字、列宽收窄（复选框右侧不再有一块空白）；
  6. 下拉框样式修复（弹窗容器不透明、列表项高度/悬浮高亮、右侧给箭头留白）；
  7. 报告视图新增 内存 / 硬盘 / 带宽·实时网速 列并能正确格式化；
  附加：报告表格在“选择”列按住鼠标拖动可快速批量勾选/取消。
"""
import os
import re
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_ui83")
os.environ.setdefault("LABPROTECT_PORT", "8617")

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
    from PyQt5.QtCore import Qt, QPoint, QRect, QEvent
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QMessageBox, QInputDialog, QApplication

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
    input_box = {"text": "实验A组", "ok": True}
    QInputDialog.getText = staticmethod(lambda *a, **k: (input_box["text"], input_box["ok"]))
    QInputDialog.getInt = staticmethod(lambda *a, **k: (4, True))

    import manager as m
    import shot_ui

    shot_ui.FAKE_GROUPS[:] = [{"name": "第 1 组", "tokens": ["t1", "t2", "t5", "t6"]}]
    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(1440, 900)
    win.show()
    for _ in range(8):
        app.processEvents()

    calls = []

    def rec_api(method, path, **kw):
        if method == "post" and path.startswith("/api/enqueue"):
            calls.append(kw.get("json") or {})
        return shot_ui.fake_api(win, method, path, **kw)

    win.api = rec_api
    pw_calls = []

    def fake_confirm(action=None):
        pw_calls.append(action)
        return None

    win.confirm_dangerous = fake_confirm

    def mclick(widget, typ, pos, button=Qt.LeftButton, buttons=None, modifiers=Qt.NoModifier):
        if buttons is None:
            buttons = Qt.LeftButton if typ == QEvent.MouseButtonPress else Qt.NoButton
        return QMouseEvent(typ, QPoint(pos), button, buttons, modifiers)

    # ============================================================
    print("== 1. 批量关机/重启不需要管理密码 ==")
    ok("shutdown" not in m.DANGEROUS and "reboot" not in m.DANGEROUS,
       "关机/重启已从需要密码的危险操作集合移除")
    ok("unfreeze" in m.DANGEROUS and "restore" in m.DANGEROUS and "uninstall" in m.DANGEROUS,
       "解冻/还原/卸载等高危操作仍需管理密码")
    win._checked = {"t1"}
    win._sync_table_checks()
    win.wall.apply_checks(win._checked)
    win._update_top_sel()
    calls.clear()
    pw_calls.clear()
    win.do_shutdown()
    ok(len(calls) == 1 and calls[0].get("action") == "shutdown"
       and calls[0].get("tokens") == ["t1"],
       "批量关机直接下发（不弹密码）", calls[-1] if calls else "")
    ok(len(pw_calls) == 0, "批量关机未调用密码确认框")
    calls.clear()
    win.do_reboot()
    ok(len(calls) == 1 and calls[0].get("action") == "reboot" and len(pw_calls) == 0,
       "批量重启直接下发（不弹密码）")
    calls.clear()
    win.do_unfreeze()
    ok(len(calls) == 0 and pw_calls == ["一键解冻"],
       "解冻仍走密码确认（取消密码时不会下发）")

    # ============================================================
    print("== 2. 报告视图：表头全选复选框 ==")
    table = win.table
    hh = table.horizontalHeader()
    ok(win.check_header is hh and type(hh).__name__ == "CheckHeaderView",
       "报告表格使用自定义表头（自绘全选复选框）")
    ok(hh.model().headerData(0, Qt.Horizontal) in ("", None),
       "表头第 0 列不再显示“选择”文字，仅保留复选框")
    ok(table.columnWidth(m.COL_CHECK) <= 36, "“选择”列宽收窄（去掉复选框右侧空白块）",
       table.columnWidth(m.COL_CHECK))

    win._set_all_rows_checked(False)
    ok(hh.all_state() == Qt.Unchecked, "全部未勾选：表头复选框为未选")
    win.toggle_all_checked()
    n_rows = table.rowCount()
    checked_rows = [i for i in range(n_rows)
                    if table.item(i, m.COL_CHECK).checkState() == Qt.Checked]
    ok(len(checked_rows) == n_rows and n_rows > 0, "toggle_all_checked 勾选全部行", len(checked_rows))
    ok(hh.all_state() == Qt.Checked, "全部勾选：表头复选框为已选")
    ok(len(win._checked) == n_rows, "全选同步到全局勾选集合", len(win._checked))

    # 取消一行 → 半选
    table.item(0, m.COL_CHECK).setCheckState(Qt.Unchecked)
    app.processEvents()
    ok(hh.all_state() == Qt.PartiallyChecked, "部分勾选：表头复选框显示半选")
    # 点击表头第 0 列（半选 → 全选）
    hh.mousePressEvent(mclick(hh.viewport(), QEvent.MouseButtonPress, QPoint(10, 10)))
    ok(hh.all_state() == Qt.Checked and all(
        table.item(i, m.COL_CHECK).checkState() == Qt.Checked for i in range(n_rows)),
       "鼠标点击表头全选框：半选→全选")
    # 再点一次（全选 → 全不选）
    hh.mousePressEvent(mclick(hh.viewport(), QEvent.MouseButtonPress, QPoint(10, 10)))
    ok(hh.all_state() == Qt.Unchecked and all(
        table.item(i, m.COL_CHECK).checkState() == Qt.Unchecked for i in range(n_rows)),
       "再点一次表头全选框：全选→全不选")

    # ============================================================
    print("== 3. 报告视图：选择列鼠标拖动批量勾选 ==")
    table.scrollToTop()
    app.processEvents()

    def row_center(r):
        return table.visualItemRect(table.item(r, m.COL_CHECK)).center()

    win._set_all_rows_checked(False)
    table.mousePressEvent(mclick(table.viewport(), QEvent.MouseButtonPress, row_center(0)))
    table.mouseMoveEvent(mclick(table.viewport(), QEvent.MouseMove, row_center(2),
                                Qt.NoButton, Qt.LeftButton))
    table.mouseReleaseEvent(mclick(table.viewport(), QEvent.MouseButtonRelease, row_center(2)))
    app.processEvents()
    drafted = [i for i in range(n_rows)
               if table.item(i, m.COL_CHECK).checkState() == Qt.Checked]
    ok(drafted == [0, 1, 2], "在“选择”列按住拖动：0~2 行批量勾选", drafted)
    ok(set(win._checked) == {"t1", "t2", "t3"}, "拖动勾选同步到全局勾选集合", sorted(win._checked))
    # 从已勾选行开始拖 → 取消
    table.mousePressEvent(mclick(table.viewport(), QEvent.MouseButtonPress, row_center(0)))
    table.mouseMoveEvent(mclick(table.viewport(), QEvent.MouseMove, row_center(1),
                                Qt.NoButton, Qt.LeftButton))
    table.mouseReleaseEvent(mclick(table.viewport(), QEvent.MouseButtonRelease, row_center(1)))
    app.processEvents()
    drafted = [i for i in range(n_rows)
               if table.item(i, m.COL_CHECK).checkState() == Qt.Checked]
    ok(drafted == [2], "从已勾选行拖动：批量取消 0~1 行", drafted)
    ok(set(win._checked) == {"t3"}, "拖动取消同步到全局勾选集合", sorted(win._checked))

    # ============================================================
    print("== 4. 监控视图勾选交互：单击单选 / Ctrl 加选 / Shift 连选 / 点空白取消 / 拖动框选 ==")
    wall = win.wall
    holder = wall.holder
    tiles = list(wall.tiles.values())
    ok(len(tiles) == 12, "画面墙显示 12 台机器", len(tiles))

    def click_widget(w, pos, modifiers=Qt.NoModifier):
        QApplication.sendEvent(w, mclick(w, QEvent.MouseButtonPress, pos, Qt.LeftButton,
                                         Qt.LeftButton, modifiers))
        QApplication.sendEvent(w, mclick(w, QEvent.MouseButtonRelease, pos, Qt.LeftButton,
                                         Qt.NoButton, modifiers))
        app.processEvents()

    def click_pic(tile, modifiers=Qt.NoModifier):
        click_widget(tile.pic, tile.pic.rect().center(), modifiers)

    # 找一个卡片之间的空白点
    blank = None
    a0, b0 = tiles[0].geometry(), tiles[1].geometry()
    if b0.left() - a0.right() >= 2:
        p = QPoint(a0.right() + max(1, (b0.left() - a0.right()) // 2), a0.center().y())
        if holder.childAt(p) is None:
            blank = p
    if blank is None:
        y = holder.height() - 6
        if y > 0 and holder.childAt(QPoint(6, y)) is None:
            blank = QPoint(6, y)
    ok(blank is not None, "画面墙找到空白区域", blank)

    wall.set_selection([])
    ok(wall.selected() == [] and not win._checked, "清空画面墙勾选")

    # 1) 单击画面：只选这一台（1.0.5 新交互：不用再先点全不选）
    click_pic(tiles[2])
    ok(wall.selected() == [tiles[2].token] and win._checked == {tiles[2].token},
       "单击一张卡片：只选中这一台（其它自动取消）", sorted(wall.selected()))
    ok(win.selected_tokens() == [tiles[2].token], "selected_tokens 同步为这一台")

    # 2) 再点同一台：取消选中
    click_pic(tiles[2])
    ok(wall.selected() == [] and not win._checked, "再次单击同一台：取消选中")

    # 3) Ctrl+单击：加选 / 减选，不影响其它
    click_pic(tiles[2])
    click_pic(tiles[4], Qt.ControlModifier)
    ok(set(wall.selected()) == {tiles[2].token, tiles[4].token}
       and win._checked == {tiles[2].token, tiles[4].token},
       "Ctrl+单击另一台：加选（保留原选）", sorted(wall.selected()))
    click_pic(tiles[4], Qt.ControlModifier)
    ok(wall.selected() == [tiles[2].token], "Ctrl+单击已选中的机器：减选", wall.selected())

    # 4) 已有选中时普通单击另一台：切为只选新这台
    click_pic(tiles[1])
    ok(wall.selected() == [tiles[1].token] and win._checked == {tiles[1].token},
       "已有选中时单击另一台：切换为只选新这台", sorted(wall.selected()))

    # 5) Shift+单击：从上次单击到当前连续连选
    click_pic(tiles[0])
    click_pic(tiles[3], Qt.ShiftModifier)
    ok(set(wall.selected()) == {tiles[i].token for i in (0, 1, 2, 3)},
       "Shift+单击：连续选中 4 台", sorted(wall.selected()))
    ok_set = set(win._checked) == {tiles[i].token for i in (0, 1, 2, 3)}
    ok(ok_set, "Shift 连选同步到全局勾选")

    # 6) 单击机器名：同样只选这一台（不再只是 toggle）
    wall.set_selection([tiles[0].token, tiles[1].token])
    app.processEvents()
    click_widget(tiles[2].title, QPoint(2, 2))
    ok(wall.selected() == [tiles[2].token] and win._checked == {tiles[2].token},
       "单击机器名：只选这一台（其它取消）", sorted(wall.selected()))

    # 7) 小方框仍是独立开关（方便多选）
    wall.set_selection([tiles[0].token])
    app.processEvents()
    tiles[3].cb.setChecked(True)
    app.processEvents()
    ok(set(wall.selected()) == {tiles[0].token, tiles[3].token},
       "勾选小方框：独立加选（不影响其它）", sorted(wall.selected()))

    # 8) 点空白：取消全部勾选（以前是“全选”，误点一下全选了）
    wall.set_selection([tiles[0].token, tiles[1].token])
    app.processEvents()
    if blank is not None:
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonPress, blank))
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonRelease, blank))
        app.processEvents()
        ok(wall.selected() == [] and not win._checked,
           "点击画面墙空白：取消全部勾选（不再误全选）", len(wall.selected()))

    # 9) 全选按钮/接口仍然可用（全选/全不选按钮走 select_all）
    wall.select_all(True)
    app.processEvents()
    ok(set(wall.selected()) == set(wall._selectable_tiles().keys()),
       "“全选”按钮/select_all 仍可一次选中全部（不含管理端本机）", len(wall.selected()))
    wall.select_all(False)
    app.processEvents()
    ok(wall.selected() == [] and not win._checked, "“全不选”按钮/select_all(False) 清空")

    # 10) 空白拖动框选（仍替换当前勾选）
    a, b = tiles[1].geometry(), tiles[2].geometry()
    gap_x = a.right() + max(1, (b.left() - a.right()) // 2)
    start = QPoint(gap_x, a.center().y())
    end = QPoint(b.center().x(), b.center().y() + 10)
    if holder.childAt(start) is None:
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonPress, start))
        mid = QPoint(start.x() + (end.x() - start.x()) // 2, start.y())
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseMove, mid,
                                              Qt.NoButton, Qt.LeftButton))
        ok(wall._band is not None and wall._band.isVisible(),
           "按住拖动时出现蓝色框选矩形")
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseMove, end,
                                              Qt.NoButton, Qt.LeftButton))
        QApplication.sendEvent(holder, mclick(holder, QEvent.MouseButtonRelease, end))
        app.processEvents()
        rect = QRect(start, end).normalized()
        exp = {tk for tk, t in wall.tiles.items()
               if not t.geometry().isEmpty() and t.geometry().intersects(rect)}
        ok(set(wall.selected()) == exp and len(exp) >= 1,
           "鼠标拉动区域框选：只选中框内机器", (sorted(wall.selected()), sorted(exp)))
        ok(not wall._band.isVisible(), "松开鼠标后框选矩形隐藏")
    else:
        ok(False, "框选起点不在空白处", start)

    # 直接对 select_rect 做精确断言（框住第 0、1 两张卡片）
    r2 = tiles[0].geometry().united(tiles[1].geometry())
    hits = set(wall.select_rect(r2))
    ok(hits == {tiles[0].token, tiles[1].token}, "框选矩形精确命中两张卡片", sorted(hits))
    wall.set_selection([tiles[5].token])
    app.processEvents()
    wall.select_rect(r2, additive=True)
    ok(set(wall.selected()) == {tiles[0].token, tiles[1].token, tiles[5].token},
       "Ctrl+拖动框选（additive）：追加到已有勾选", sorted(wall.selected()))

    # ============================================================
    print("== 5. 监控视图：机器分组（建组 / 选组过滤+自动勾选 / 对整组操作） ==")
    ok(wall.group_cb.findText("第 1 组") >= 0, "分组下拉包含已有分组")
    # 造一个“全部”视图下的新分组
    wall.group_cb.setCurrentText("全部")
    app.processEvents()
    win._checked = {"t1", "t2"}
    win._sync_table_checks()
    wall.apply_checks(win._checked)
    win._update_top_sel()
    input_box["text"] = "实验A组"
    input_box["ok"] = True
    win.create_group()
    app.processEvents()
    ok(any(g["name"] == "实验A组" and g["tokens"] == ["t1", "t2"]
           for g in shot_ui.FAKE_GROUPS),
       "建分组：把当前勾选的机器保存为命名分组（持久化到服务端）")
    ok(wall.group_cb.currentText() == "实验A组", "建完自动选中新分组")
    ok(set(wall.tiles.keys()) == {"t1", "t2"}, "画面墙只显示该分组成员",
       sorted(wall.tiles.keys()))
    ok(set(win._checked) == {"t1", "t2"} and set(win.selected_tokens()) == {"t1", "t2"},
       "选择分组自动勾选组员")
    calls.clear()
    win.do_shutdown()
    ok(len(calls) == 1 and set(calls[0].get("tokens") or []) == {"t1", "t2"},
       "对整组下发操作：只作用于该组成员", calls[-1].get("tokens") if calls else "")
    # 切换已有分组
    ok(wall.group_cb.findText("第 1 组") >= 0, "下拉可选其它分组")
    wall.group_cb.setCurrentText("第 1 组")
    app.processEvents()
    ok(set(wall.tiles.keys()) == {"t1", "t2", "t5", "t6"},
       "切换分组：画面墙只显示新分组组员", sorted(wall.tiles.keys()))
    ok(set(win._checked) == {"t1", "t2", "t5", "t6"},
       "切换分组后自动勾选新组员", sorted(win._checked))
    wall.group_cb.setCurrentText("全部")
    app.processEvents()
    ok(len(wall.tiles) == 12, "切回“全部”：显示全部机器", len(wall.tiles))

    # ============================================================
    print("== 6. 下拉框样式优化 ==")
    css = app.styleSheet()
    ok("QComboBoxPrivateContainer" in css,
       "下拉弹窗容器显式不透明白底（修复麒麟合成器下透明/透字）")
    ok("QComboBox QAbstractItemView::item" in css and "min-height: 30px" in css,
       "下拉项统一 30px 行高（避免上下被切）")
    ok("QComboBox QAbstractItemView::item:selected" in css
       and "QComboBox QAbstractItemView::item:hover" in css,
       "下拉项悬浮/选中高亮")
    ok("combobox-popup: 0" in css and "padding: 6px 32px 6px 10px" in css,
       "下拉框右侧给箭头留白、弹出列表按内容自适应宽度")

    # ============================================================
    print("== 7. 报告视图：内存 / 硬盘 / 带宽·实时网速 ==")
    headers = [hh.model().headerData(i, Qt.Horizontal) for i in range(table.columnCount())]
    ok("内存" in headers and "硬盘" in headers and "带宽/网速" in headers,
       "报告表格新增 内存 / 硬盘 / 带宽·网速 列", headers)

    def row_of(tok):
        for i in range(table.rowCount()):
            it = table.item(i, m.COL_CHECK)
            if it is not None and it.data(Qt.UserRole) == tok:
                return i
        return -1

    r0 = row_of("t1")
    ok(r0 >= 0, "找到 t1 行")
    mem_txt = table.item(r0, m.COL_MEM).text()
    disk_txt = table.item(r0, m.COL_DISK).text()
    net_txt = table.item(r0, m.COL_NET).text()
    ok(bool(re.match(r"^\d+\.\d/\d+\.\dG \d+%$", mem_txt)), "内存用量格式 已用/总量 百分比", mem_txt)
    ok(bool(re.match(r"^\d+/\d+G \d+%$", disk_txt)), "硬盘用量格式 已用/总量 百分比", disk_txt)
    ok("1000M" in net_txt and "/s" in net_txt, "带宽/实时网速格式 1000M · xxK/s", net_txt)
    ok(m._fmt_mem({}) == "—" and m._fmt_disk({}) == "—" and m._fmt_net({}) == "—",
       "旧版客户端未上报资源时显示 —")
    ok("内存" in table.item(r0, m.COL_MEM).toolTip()
       and "硬盘" in table.item(r0, m.COL_DISK).toolTip(),
       "资源单元格带详细说明提示")

    # 高占用标色
    old = dict(shot_ui.MACHINES[0])
    shot_ui.MACHINES[0]["mem_pct"] = 92
    shot_ui.MACHINES[0]["disk_pct"] = 75
    win.refresh()
    app.processEvents()
    r0 = row_of("t1")
    ok(table.item(r0, m.COL_MEM).foreground().color().name().lower() == "#d93026",
       "内存占用 ≥85% 标红")
    ok(table.item(r0, m.COL_DISK).foreground().color().name().lower() == "#ff7d00",
       "硬盘占用 ≥70% 标橙")
    shot_ui.MACHINES[0].clear()
    shot_ui.MACHINES[0].update(old)
    win.refresh()

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    try:
        win.force_quit(confirm=False)
        app.processEvents()
    except Exception:
        pass
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
