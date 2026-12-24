#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.7 自检：键鼠同步的“同步目标”跟随当前勾选实时更新。

现场：先在监控视图只勾了 1 台（522-XSJ-07-pc）并打开「键鼠同步」窗口，之后在
画面墙点“全选”把 45 台都勾上，回到键鼠同步窗口仍显示“同步目标：1 台 522-XSJ-07-pc”，
点「开始键鼠同步」也只同步那一台。

根因：SyncPanel 的 tokens/names 只在 open_sync() 打开窗口那一瞬间取一次；
窗口开着期间主窗口勾选再变化（全选、改选、取消）它不更新，start_sync() 也不重新读，
一直按旧名单下发 sync_mode / 键鼠事件。

1.0.7 修复：
  - MainWindow 新增 _sync_current_targets()：返回当前勾选 (tokens, names)；
    open_sync() 用它并返回控制台窗口；
  - SyncPanel 记 _owner（主窗口引用，窗口分离后 parent() 会变），新增
    _selection_provider() / _pull_selection()：
      · 显示中且未开始同步时，_refresh_stat 每拍（300ms）自动跟随当前勾选；
      · 点「开始键鼠同步」前 start_sync() 再拉一次；勾选为空则拒绝并提示，
        绝不退回“整功能室同步”；
      · 已开始同步后目标固定，不会同步到一半被改掉；
      · 取消全部勾选时显示“未选择（请先在监控视图勾选要同步的学生机）”；
  - 顶部悬浮栏「远程命令 → 键鼠同步…」打开的控制台在主窗口收起时同样独立呈现，
    不弹主窗口；窗口重新打开（open_sync 复用旧面板）仍会先刷新目标。
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_synctarget107")
os.environ.setdefault("LABPROTECT_PORT", "8620")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
MGR_TREE = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
DIST = os.path.join(ROOT, "dist")
WIN = os.path.join(ROOT, "windows_client")
sys.path.insert(0, MGR_TREE)
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "manager"))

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


def part_static():
    print("\n[1. 静态检查：同步目标跟随勾选 / 开始前再刷新 / 版本同步]")
    src = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    bsrc = open(os.path.join(MGR_TREE, "manager.py"), encoding="utf-8").read()
    ok(src == bsrc, "manager/manager.py 与打包树一致")
    sp = src[src.index("class SyncPanel(QDialog):"):src.index("class MainWindow(QMainWindow):")]
    ok("self._owner = parent" in sp, "SyncPanel 保存主窗口引用 _owner（分离成顶层窗口后仍可用）")
    ok("def _selection_provider(self):" in sp and "def _pull_selection(self):" in sp,
       "SyncPanel 新增 _selection_provider() / _pull_selection()")
    ok("getattr(w, \"_sync_current_targets\", None)" in sp,
       "_selection_provider 从主窗口读取 _sync_current_targets")
    ref = sp[sp.index("    def _refresh_stat(self):"):sp.index("    def _refresh_stat(self):") + 600]
    ok("self._pull_selection()" in ref and "not self.syncing" in ref,
       "_refresh_stat：显示中且未同步时每拍自动跟随当前勾选")
    st = sp[sp.index("    def start_sync(self):"):sp.index("    def start_sync(self):") + 1100]
    ok("self._pull_selection()" in st and "未选择同步目标：请先在监控视图勾选要同步的学生机" in st,
       "start_sync：开始前再刷新一次，未勾选则拒绝")
    rt = sp[sp.index("    def _refresh_target(self):"):sp.index("    def _room(self):")]
    ok("_selection_provider() is not None" in rt and "请先在监控视图勾选要同步的学生机" in rt,
       "勾选清空时提示未选择（不退回整功能室）")
    ok("w = getattr(self, \"_owner\", None) or self.parent()" in sp,
       "_notify_win_ops 用 _owner，窗口分离后仍能通知主窗口刷新状态")
    ok("if not self.syncing:" in ref or "if not self.syncing:" in sp, "同步中不改目标")

    mw = src[src.index("class MainWindow(QMainWindow):"):]
    ok("def _sync_current_targets(self):" in mw, "MainWindow 新增 _sync_current_targets()")
    os_fn = src[src.index("    def open_sync(self):"):src.index("    def end_key_sync(self):")]
    ok("toks, names = self._sync_current_targets()" in os_fn,
       "open_sync 用 _sync_current_targets 取当前勾选")
    ok("return self._sync" in os_fn and "return sp0" in os_fn,
       "open_sync 返回控制台窗口（供悬浮栏独立呈现）")
    tb = src[src.index("class TeacherBar(QWidget):"):src.index("class MainWindow(QMainWindow):")]
    ok('elif fn_name == "open_sync":' in tb and "self._present_bar_dialog(d)" in tb,
       "悬浮栏「键鼠同步…」也走 _present_bar_dialog（主窗口收起时独立呈现）")

    bsh = open(os.path.join(ROOT, "build.sh"), encoding="utf-8").read()
    import re as _re
    _m = _re.search(r'^VER="([^"]+)"', bsh, _re.M)
    ver = _m.group(1) if _m else ""
    ok(bool(_re.fullmatch(r"1\.0\.\d+", ver)) and ('VER="%s"' % ver) in bsh,
       "build.sh VER=%s（1.0.x 正式版本线）" % ver)
    ok("verify_synctarget107.py" in bsh, "build.sh 自检段已接入 verify_synctarget107.py")
    ok(('def _read_app_ver(default="%s"):' % ver) in src
       and ('def _read_version(default="%s"):' % ver) in open(os.path.join(MGR, "server.py"), encoding="utf-8").read(),
       "manager/server 默认版本=%s" % ver)
    for tree, sub in (("client", "labprotect"), ("manager", "labprotect-manager")):
        vf = os.path.join(ROOT, "build", tree, "opt", sub, "VERSION")
        vv = open(vf, encoding="utf-8").read().strip() if os.path.isfile(vf) else ""
        ok(vv == ver, "打包树 %s VERSION=%s" % (tree, ver), vv)
        cc = open(os.path.join(ROOT, "build", tree, "DEBIAN", "control"), encoding="utf-8").read()
        ok(("Version: %s" % ver) in cc, "build/%s/DEBIAN/control Version=%s" % (tree, ver))
    if os.path.isfile(os.path.join(WIN, "VERSION")):
        wv = open(os.path.join(WIN, "VERSION"), encoding="utf-8").read().strip()
        ok(wv == ver, "Windows 客户端 VERSION 同步=%s" % ver, wv)
    md = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.md"), encoding="utf-8").read()
    ok(("**%s**" % ver) in md and "同步目标会跟随当前勾选" in md,
       "使用手册写明 1.0.7 且说明键鼠同步目标跟随当前勾选")
    for hp in (os.path.join(DIST, "资料", "机房还原管理系统_使用手册.html"),
               os.path.join(ROOT, "build", "client", "opt", "labprotect", "assets", "help", "index.html"),
               os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager", "assets", "help", "index.html")):
        h = open(hp, encoding="utf-8").read() if os.path.isfile(hp) else ""
        ok(("<strong>%s</strong>" % ver) in h and "同步目标会跟随当前勾选" in h,
           "帮助/手册页同步：%s" % os.path.relpath(hp, ROOT))
    note = os.path.join(DIST, "资料", "1.0.7_键鼠同步目标跟随勾选.md")
    nt = open(note, encoding="utf-8").read() if os.path.isfile(note) else ""
    ok("_pull_selection" in nt and "_sync_current_targets" in nt and "全选" in nt,
       "发布说明 1.0.7 写明根因与修复")


def part_dynamic():
    print("\n[2. 离屏真实主窗口：面板开着时全选/改选，目标实时跟随；开始前再刷新]")
    from PyQt5.QtWidgets import QApplication, QMessageBox, QInputDialog
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.critical = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)
    QInputDialog.getText = staticmethod(lambda *a, **k: ("", True))
    QInputDialog.getInt = staticmethod(lambda *a, **k: (4, True))

    import manager as m
    import shot_ui

    class _Resp(object):
        def __init__(self, d=None):
            self._d = d or {"ok": True}

        def json(self):
            return self._d

    calls = []

    def rec_api(method, path, **kw):
        if method == "post" and path in ("/api/enqueue", "/api/input_push"):
            calls.append({"path": path, "body": kw.get("json") or {}})
            return _Resp()
        return shot_ui.fake_api(win, method, path, **kw)

    m.MainWindow.api = shot_ui.fake_api
    m._SESSION_ENDING = False
    m._MAIN_WIN = None
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(1280, 820)
    win.api = rec_api
    win.show()

    def pump(sec=0.1):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    pump(0.8)
    win.refresh()
    pump(0.2)
    wall = win.wall
    tiles = list(wall.tiles.values())
    ok(len(tiles) == 12, "准备：画面墙 12 台", len(tiles))

    # --- 场景重演：先只勾 1 台 → 打开键鼠同步 → 再全选 ---
    wall.set_selection([tiles[4].token])
    pump(0.15)
    ok(win.selected_tokens() == [tiles[4].token], "先只勾 1 台（模拟 522-XSJ-07-pc）")
    panel = win.open_sync()
    pump(0.2)
    ok(panel is not None and panel.isVisible(), "打开键鼠同步窗口")
    ok(len(panel.tokens) == 1 and "1 台" in panel.target_lbl.text(),
       "打开时目标=1 台", panel.target_lbl.text().split("\n")[0])

    wall.select_all(True)
    pump(0.6)     # 300ms 刷新拍 + 余量
    all_n = len(win.selected_tokens())
    ok(all_n == 12, "画面墙点全选：已勾 12 台", all_n)
    ok(len(panel.tokens) == all_n and panel.tokens == win.selected_tokens(),
       "全选后：键鼠同步面板目标自动变为 12 台（1.0.7 核心）", len(panel.tokens))
    ok(("12 台" in panel.target_lbl.text()) and ("1 台" not in panel.target_lbl.text()),
       "目标文案实时更新为 12 台", panel.target_lbl.text().split("\n")[0])

    # --- 改选后不经过定时器，直接点开始：start_sync 先再拉一次 ---
    wall.set_selection([tiles[0].token, tiles[1].token, tiles[2].token])
    app.processEvents()
    panel.set_targets([tiles[5].token], ["LAB-PC-06"], api=win.api)   # 人为设回旧目标
    ok(len(panel.tokens) == 1 and "1 台" in panel.target_lbl.text(),
       "（构造）面板里暂时还是旧目标 1 台（模拟刷新拍还没到）")
    orig_cap = m.InputCapture
    m.InputCapture = None
    calls[:] = []
    try:
        panel.start_sync()
        pump(0.15)
        enq = [c for c in calls if c["path"] == "/api/enqueue"]
        ok(len(panel.tokens) == 3, "点「开始键鼠同步」前再刷新：目标已变为当前勾选的 3 台",
           len(panel.tokens))
        ok(enq and enq[0]["body"].get("action") == "sync_mode"
           and enq[0]["body"].get("payload", {}).get("on") is True
           and enq[0]["body"].get("tokens") == [tiles[0].token, tiles[1].token, tiles[2].token],
           "sync_mode(锁定键鼠)只发给当前勾选的 3 台（不再发旧的 12 台/1 台）",
           enq[0]["body"].get("tokens") if enq else None)
        ok("3 台" in panel.target_lbl.text(), "开始后目标文案为 3 台",
           panel.target_lbl.text().split("\n")[0])

        # --- 同步进行中：再改勾选，目标固定不变（不能中途换目标） ---
        wall.select_all(True)
        pump(0.6)
        ok(len(panel.tokens) == 3, "同步进行中改勾选：目标保持 3 台不变（不会中途变）",
           len(panel.tokens))
        calls[:] = []
        panel.stop_sync()
        pump(0.2)
        offs = [c for c in calls if c["path"] == "/api/enqueue"]
        ok(offs and offs[-1]["body"].get("payload", {}).get("on") is False
           and offs[-1]["body"].get("tokens") == [tiles[0].token, tiles[1].token, tiles[2].token],
           "停止同步：sync_mode(off) 发给同步时的那 3 台", offs[-1]["body"].get("tokens") if offs else None)

        # --- 取消全部勾选：面板提示未选择，点开始拒绝且不下发 ---
        wall.set_selection([])
        pump(0.6)
        ok(panel.tokens == [] and "未选择" in panel.target_lbl.text()
           and "挂功能室" not in panel.target_lbl.text() and "内全部学生机" not in panel.target_lbl.text(),
           "取消全部勾选：目标显示未选择（不退回整功能室广播）", panel.target_lbl.text().split("\n")[0])
        calls[:] = []
        panel.start_sync()
        pump(0.15)
        ok(panel.syncing is False and not calls
           and "未选择同步目标" in panel._state_msg,
           "未勾选任何机器时点开始：拒绝同步且不下发锁定", panel._state_msg)
    finally:
        try:
            if panel.syncing:
                panel.stop_sync()
        except Exception:
            pass
        m.InputCapture = orig_cap
        try:
            panel.hide()
        except Exception:
            pass

    # --- 关闭后重新打开（复用旧面板）：目标按当前勾选刷新 ---
    wall.set_selection([tiles[7].token, tiles[8].token])
    pump(0.15)
    panel2 = win.open_sync()
    pump(0.2)
    ok(panel2 is panel and panel2 is not None and panel2.isVisible(), "再次打开复用同一控制台窗口")
    ok(panel2.tokens == win.selected_tokens() and len(panel2.tokens) == 2
       and "2 台" in panel2.target_lbl.text(),
       "重新打开：目标刷新为当前勾选的 2 台", panel2.target_lbl.text().split("\n")[0])
    panel2.hide()
    pump(0.1)

    # --- 主窗口收起到悬浮条：从悬浮栏「键鼠同步…」打开，面板独立显示且跟随勾选 ---
    wall.set_selection([tiles[1].token])
    pump(0.1)
    win.close()
    pump(0.3)
    ok(not win.isVisible(), "主窗口收起到顶部悬浮条")
    tb = win.teacher_bar
    tb._closing = False
    tb.show()
    tb.folded = False
    tb._apply_fold()
    pump(0.1)
    tb._after_menu("open_sync")
    pump(0.25)
    ok(not win.isVisible(), "悬浮栏「键鼠同步…」：主窗口保持收起（不弹主界面）")
    ok(panel2.isVisible() and panel2.parent() is None,
       "主窗口收起时键鼠同步控制台独立成顶层窗口可见", panel2.parent() if panel2 else None)
    ok(len(panel2.tokens) == 1 and "1 台" in panel2.target_lbl.text(),
       "被收起时打开：按当前勾选 1 台", panel2.target_lbl.text().split("\n")[0])
    wall.set_selection([tiles[1].token, tiles[2].token, tiles[3].token])
    pump(0.6)
    ok(len(panel2.tokens) == 3 and "3 台" in panel2.target_lbl.text(),
       "主窗口仍收起时在画面墙改选 3 台：面板目标自动跟随为 3 台", panel2.target_lbl.text().split("\n")[0])
    try:
        panel2.hide()
    except Exception:
        pass
    try:
        win.force_quit(confirm=False)
        pump(0.2)
    except Exception:
        pass


def main():
    print("1.0.7 键鼠同步目标跟随当前勾选 自检", flush=True)
    part_static()
    part_dynamic()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
