# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""界面充实度回归：保证视图页不是"一句说明 + 一个表格 + 三个按钮"。

对应极域教师端 2.3 视图那一节：监控 / 详细 / 策略 / 文件提交 / 答题卡 /
抢答竞赛 / 共享白板，每页都是"顶部概览 + 多面板主体"。这里把该结构固定下来。

用法: QT_QPA_PLATFORM=offscreen python3 tools/verify_views.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_views")
os.environ.setdefault("LABPROTECT_PORT", "8613")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import manager as m  # noqa: E402
import shot_ui  # noqa: E402
from PyQt5.QtWidgets import QMessageBox, QStackedWidget  # noqa: E402

PASS = 0
FAIL = []


def ok(name, cond, detail=""):
    global PASS
    if cond:
        PASS += 1
        print("  [OK] %s%s" % (name, ("   " + str(detail)) if detail else ""))
    else:
        FAIL.append(name)
        print("  [!!] %s   %s" % (name, detail))


def main():
    for _n in ("information", "warning", "critical"):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    css = app.styleSheet()
    print("== 全局样式 ==")
    ok("主操作按钮样式存在", "QPushButton#primaryBtn" in css)
    ok("危险操作按钮样式存在", "QPushButton#dangerBtn" in css)
    ok("单选按钮有完整样式（不是只给尺寸）",
       "QRadioButton::indicator:checked" in css, "")

    print("== 视图页结构 ==")
    win = m.MainWindow()
    win.resize(1600, 950)
    win.show()
    for _ in range(8):
        app.processEvents()

    # 每页都该有概览条（KpiCard）和空态堆栈
    for attr, label in (("exam_kpi", "答题卡视图"), ("sub_kpi", "文件提交视图"),
                        ("quiz_kpi", "抢答竞赛视图")):
        kpi = getattr(win, attr, {})
        ok("%s：顶部概览有 4 张卡" % label, len(kpi) == 4, sorted(kpi.keys()))
    for attr, label in (("exam_stack", "答题卡视图"), ("sub_stack", "文件提交视图"),
                        ("quiz_stack", "抢答竞赛视图")):
        st = getattr(win, attr, None)
        ok("%s：有实体/空态切换" % label, isinstance(st, QStackedWidget) and st.count() == 2)

    print("== 批量装机入口不能丢 ==")
    # 真机反馈"批量更新和安装软件不见了"：它曾跟着运维四项被收进「更多」。
    tabs = win.tabs
    vis = [tabs.tabText(i) for i in range(tabs.count()) if tabs.isTabVisible(i)]
    ok("批量装机是常驻标签", "批量装机" in vis, vis)
    ok("批量装机不在「更多」的收起名单里",
       "批量装机" not in getattr(win, "_extra_tabs", {}),
       list(getattr(win, "_extra_tabs", {}).keys()))
    win.goto_install()
    app.processEvents()
    ok("左栏入口能切到装机页", tabs.tabText(tabs.currentIndex()) == "批量装机",
       tabs.tabText(tabs.currentIndex()))
    ok("装机页有 4 张概览卡", len(getattr(win, "inst_kpi", {})) == 4,
       sorted(getattr(win, "inst_kpi", {}).keys()))

    from PyQt5.QtWidgets import QPushButton as _PB
    side = [b.text() for b in win.findChildren(_PB) if b.objectName() == "sideBtn"]
    for nm in ("批量安装软件", "批量更新软件", "批量卸载软件"):
        ok("左栏有「%s」入口" % nm, nm in side, nm)
    win.goto_update()
    ok("更新入口打开的是装机页", tabs.tabText(tabs.currentIndex()) == "批量装机")
    win.goto_remove()
    ok("卸载入口打开的是装机页", tabs.tabText(tabs.currentIndex()) == "批量装机")
    win.refresh()
    app.processEvents()
    ok("概览卡跟着勾选变",
       "台" in win.inst_kpi["sel"].lb_value.text(), win.inst_kpi["sel"].lb_value.text())

    print("== 空态不是一片白 ==")
    for attr, label in (("exam_empty", "答题卡"), ("sub_empty", "文件提交"),
                        ("quiz_empty", "抢答竞赛")):
        e = getattr(win, attr, None)
        ok("%s页：空态有标题和引导按钮" % label,
           e is not None and bool(e.lb_title.text()) and e._btn is not None,
           getattr(e, "lb_title", None) and e.lb_title.text())

    print("== 数据驱动 ==")
    win.refresh_exam()
    ok("答题卡：KPI 填入试卷与人数",
       win.exam_kpi["count"].lb_value.text() != "0 人",
       win.exam_kpi["count"].lb_value.text())
    ok("答题卡：逐题正确率有数据", len(win.exam_bars._items) >= 3,
       len(win.exam_bars._items))
    ok("答题卡：得分榜有行", win.exam_table.rowCount() >= 3, win.exam_table.rowCount())
    ok("答题卡：倒计时在走", bool(win._exam_deadline))

    win.refresh_submissions()
    ok("文件提交：KPI 统计总数", win.sub_kpi["files"].lb_value.text() != "0 份",
       win.sub_kpi["files"].lb_value.text())
    ok("文件提交：能显示未交名单", "未交" in win.sub_miss.text())
    win.sub_table.selectRow(0)
    app.processEvents()
    ok("文件提交：选中后右侧出详情", "来源机器" in win.sub_detail.text())

    win.refresh_interact()
    ok("抢答：题面显示题干", len(win.quiz_title.text()) > 4, win.quiz_title.text()[:20])
    ok("抢答：榜单有应答记录", win.quiz_table.rowCount() >= 3, win.quiz_table.rowCount())

    print("== 对话框 ==")
    d = m.MessageDialog(selected=4, online=48)
    d.edit.setPlainText("上课了，请安静")
    ok("发消息：预览与学生端一致", d.preview.text() == "上课了，请安静")
    ok("发消息：有字数统计", "/ 200 字" in d.lb_count.text(), d.lb_count.text())
    ok("发消息：有常用短语", len(d.PHRASES) >= 5, len(d.PHRASES))
    ok("发消息：无勾选时默认发全班", m.MessageDialog(0, 10).scope() == 1)
    d.close()

    files = [{"id": 1, "filename": "a.pdf", "size": 1024, "uploaded_at": 1765600000},
             {"id": 2, "filename": "b.zip", "size": 10485760, "uploaded_at": 1765600100}]
    dd = m.DistDialog(files, 20)
    dd.table.selectRow(1)
    dd._ok()
    ok("文件分发：表格列出文件", dd.table.rowCount() == 2)
    ok("文件分发：选中行能取出文件名", dd.picked == "b.zip", dd.picked)
    dd.close()

    vids = [{"id": 3, "filename": "x.mp4", "size": 1048576, "uploaded_at": 1765600200}]
    cd = m.CinemaDialog(vids, selected=4, online=48)
    ok("网络影院：默认发勾选的机器", not cd.scope_all())
    cd.rb_all.setChecked(True)
    ok("网络影院：可切换为全班", cd.scope_all())
    cd.table.selectRow(0)
    cd._play()
    ok("网络影院：能取到影片名", cd.choice[0] == "x.mp4", cd.choice)
    cd.close()

    print("== 单向兼容 ==")
    # 不 plot 也不能崩：空数据时 RateBars 只画一行提示
    win.exam_bars.set_data([])
    pm = win.exam_bars.grab()
    ok("逐题正确率空数据不崩", not pm.isNull() and pm.width() > 0)

    try:
        win.wall.stop()
    except Exception:
        pass

    print("\n" + "-" * 55)
    print("通过 %d 项，失败 %d 项" % (PASS, len(FAIL)))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
