#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.41 自检：文件提交实时显示 + 上传进度（教师端 / 学生端）。

A. 学生端 collect_dialog 真正上传：进度条被驱动到 100%，文件进入服务端提交列表；
B. 教师端文件提交视图：不切换页面、不点刷新，定时器自动出现新行并高亮，
   写事件提示，保留原先选中的行；上传中显示进度条面板，传完消失；
C. 不在文件提交视图时也能收到新提交事件提醒，切回来列表已是最新。

用法: /usr/bin/python3 tools/verify_submit_live.py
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
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_submit_live")
os.environ.setdefault("LABPROTECT_PORT", "8624")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
sys.path.insert(0, BUILD_CLI)
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

PY = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable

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


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def test_student_upload():
    print("== A. 学生端上传：进度条驱动 + 服务端收到 ==")
    import verify_all_funcs as v
    srv, c, data, _w = v.start_server("submit", 18870, 18871)
    v.PROCS.append(srv)
    try:
        v.login(c, data)
        tok = v.register_virtual(c, "STU-SUBMIT", "机房1", "10.99.66.8", c.secret)
        st, latest0, _ = c.admin("GET", "/api/submissions_latest")
        tmp = tempfile.mkdtemp(prefix="lp_sub_")
        try:
            with open(os.path.join(tmp, "作业1.txt"), "wb") as f:
                f.write(os.urandom(1536 * 1024))
            with open(os.path.join(tmp, "作业2.txt"), "wb") as f:
                f.write(os.urandom(512 * 1024))
            script = os.path.join(BUILD_CLI, "collect_dialog.py")
            conf = os.path.join(tmp, "conf.json")
            with open(conf, "w") as f:
                json.dump({"server": "http://127.0.0.1:18870", "room": "机房1",
                           "secret": c.secret}, f, ensure_ascii=False)
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", NO_PROXY="*",
                       DISPLAY=os.environ.get("DISPLAY", ":0"),
                       LABPROTECT_CONF=conf)
            r = subprocess.run(
                [PY, script, "--selftest", "--autorun",
                 "--server", "http://127.0.0.1:18870", "--token", tok,
                 "--path", tmp, "--exts", "txt"],
                capture_output=True, text=True, env=env, timeout=120)
            out = {}
            for ln in reversed((r.stdout or "").strip().splitlines()):
                try:
                    out = json.loads(ln)
                    break
                except Exception:
                    continue
            ok(bool(out.get("ok")) and out.get("ok") is True,
               "学生端提交弹窗上传 2 个文件成功", out.get("msg") or (r.stderr or "")[-200:])
            trace = out.get("prog_trace") or []
            ok(len(trace) > 0 and int(trace[-1]) == 100 and max(trace) == 100,
               "上传过程中进度条被驱动到 100%", trace[-12:])
            st, rows, _ = c.admin("GET", "/api/submissions")
            names = sorted(x.get("filename") for x in (rows or []))
            ok("作业1.txt" in names and "作业2.txt" in names,
               "服务端提交列表出现 2 份作业", names)
            st, latest1, _ = c.admin("GET", "/api/submissions_latest")
            ok(int(latest1.get("count", 0)) == int(latest0.get("count", 0)) + 2,
               "最新编号/数量递增（教师端据此提醒）", (latest0, latest1))
            st, ups, _ = c.admin("GET", "/api/submit_progress")
            ok(isinstance(ups, list) and len(ups) == 0, "传完后没有残留的“上传中”条目")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    finally:
        try:
            srv.terminate()
            v.PROCS.remove(srv)
        except Exception:
            pass


def test_teacher_auto_refresh():
    print("== B. 教师端文件提交视图：自动刷新 / 高亮 / 保留选中 / 进度条 ==")
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QMessageBox
    for _n in ("information", "warning", "critical"):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    import manager as m
    import shot_ui

    now = time.time()
    state = {
        "rows": [
            {"id": 2, "hostname": "LAB-PC-02", "room": "机房一",
             "filename": "第二次作业-李四.docx", "uploaded_at": now - 60, "size": 204800},
            {"id": 1, "hostname": "LAB-PC-01", "room": "机房一",
             "filename": "第一次作业-张三.docx", "uploaded_at": now - 300, "size": 184320},
        ],
        "max_id": 2,
        "uploads": [],
    }
    orig_fake = shot_ui.fake_api

    def fake_api(self, method, path, **kw):
        if path.startswith("/api/submissions_latest"):
            return shot_ui.FakeResp({"max_id": state["max_id"],
                                     "count": len(state["rows"])})
        if path.startswith("/api/submit_progress"):
            return shot_ui.FakeResp(list(state["uploads"]))
        if path.startswith("/api/submissions"):
            return shot_ui.FakeResp(list(state["rows"]))
        return orig_fake(self, method, path, **kw)

    m.MainWindow.api = fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(1440, 900)
    win.show()
    pump(app, 0.4)

    ok(win.sub_live_timer.isActive() and win.sub_live_timer.interval() <= 2000,
       "自动刷新定时器已启动", win.sub_live_timer.interval())

    idx = next(i for i in range(win.tabs.count())
               if win.tabs.tabText(i) == "文件提交视图")
    win.tabs.setCurrentIndex(idx)
    pump(app, 0.3)
    ok(win.sub_table.rowCount() == 2, "初始显示 2 份提交", win.sub_table.rowCount())

    # 选中第二行（id=1），后续自动刷新不应把选中和详情弄丢
    win.sub_table.selectRow(1)
    pump(app, 0.1)
    ok(win.sub_table.item(win.sub_table.currentRow(), 2).data(Qt.UserRole) == 1,
       "已选中 id=1 的提交")

    # 模拟：老师不点刷新，学生新传一份（id=3）
    state["rows"].insert(0, {
        "id": 3, "hostname": "LAB-PC-03", "room": "机房一",
        "filename": "第三次作业-王五.pdf", "uploaded_at": now + 5, "size": 3145728})
    state["max_id"] = 3
    pump(app, 1.6)
    ok(win.sub_table.rowCount() == 3, "不点刷新，新上传自动出现在列表", win.sub_table.rowCount())
    f0 = win.sub_table.item(0, 2).text()
    ok("【新】" in f0 and "第三次作业" in f0, "新上传的行高亮标记", f0)
    ok("新增 1 份" in win.sub_stat.text(), "列表底部提示新增数量", win.sub_stat.text())
    ev_txt = win.ev_text.toPlainText()
    ok("收到新提交" in ev_txt and "LAB-PC-03" in ev_txt and "第三次作业" in ev_txt,
       "右侧事件栏写入“收到新提交”提示", ev_txt[-60:])
    cur = win.sub_table.currentRow()
    ok(cur == 2 and win.sub_table.item(cur, 2).data(Qt.UserRole) == 1,
       "自动刷新后仍保持原选中行", (cur, win.sub_table.item(cur, 2).text()))
    ok("第一次作业" in win.sub_detail.text(), "右侧详情仍显示原选中的文件",
       win.sub_detail.text()[:30])

    # 模拟：有学生正在上传（进度 50%）
    state["uploads"] = [{
        "token": "t2", "hostname": "LAB-PC-02", "room": "机房一",
        "filename": "大文件-实验数据.zip", "done": 10485760, "total": 20971520,
        "percent": 50, "updated": now}]
    pump(app, 1.6)
    ok(win.sub_up_panel.isVisible(), "上传中进度面板自动出现")
    upw = list(win._sub_up_rows.values())
    if upw:
        ok("LAB-PC-02" in upw[0]["lb"].text() and "50%" in upw[0]["lb"].text()
           and "大文件-实验数据.zip" in upw[0]["lb"].text()
           and upw[0]["pb"].value() == 50,
           "进度面板显示主机/文件名/百分比", upw[0]["lb"].text())
    else:
        ok(False, "进度面板显示主机/文件名/百分比", "没有进度行控件")
    state["uploads"] = []
    pump(app, 1.6)
    ok(not win.sub_up_panel.isVisible() and len(win._sub_up_rows) == 0,
       "上传完成后进度面板自动隐藏")

    print("== C. 其他页面也能提醒新提交 ==")
    mon_idx = next(i for i in range(win.tabs.count())
                   if win.tabs.tabText(i) == "监控视图")
    win.tabs.setCurrentIndex(mon_idx)
    pump(app, 0.3)
    state["rows"].insert(0, {
        "id": 4, "hostname": "LAB-PC-04", "room": "机房二",
        "filename": "第四次作业-赵六.docx", "uploaded_at": now + 9, "size": 102400})
    state["max_id"] = 4
    pump(app, 3.0)
    ev_txt = win.ev_text.toPlainText()
    ok("有新的学生提交" in ev_txt, "不在提交视图时事件栏提醒新提交", ev_txt[-70:])
    win.tabs.setCurrentIndex(idx)
    pump(app, 0.5)
    ok(win.sub_table.rowCount() == 4, "切回文件提交视图直接看到最新 4 份",
       win.sub_table.rowCount())
    win.force_quit(confirm=False)
    pump(app, 0.1)


def main():
    test_student_upload()
    test_teacher_auto_refresh()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
