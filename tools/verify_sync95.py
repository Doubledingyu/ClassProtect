#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.95 自检：键鼠同步可用性加固 + 开始后窗口自动收回 + 远程命令「结束键鼠同步」。"""
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_sync95")
os.environ.setdefault("LABPROTECT_PORT", "8622")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, BUILD_CLI)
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
        time.sleep(0.01)


class FakeResp:
    def __init__(self, data):
        self._d = data
        self.status_code = 200

    def json(self):
        return self._d


def main():
    import manager as m
    from PyQt5.QtWidgets import QMessageBox

    msgbox_calls = []
    QMessageBox.information = staticmethod(
        lambda *a, **k: (msgbox_calls.append(("info", a[-1] if a else "")),
                         QMessageBox.Ok)[1])
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.critical = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    calls = []

    def rec_api(method, path, **kw):
        calls.append({"path": path, "body": kw.get("json") or {}})
        return FakeResp({"ok": True, "seq": 1})

    instances = []

    class FakeCapture(object):
        def __init__(self, on_batch, on_state, on_size):
            self.on_batch, self.on_state, self.on_size = on_batch, on_state, on_size
            self.mode = "sock"
            self.stopped = False
            instances.append(self)

        def start(self):
            self.on_size(1920, 1080)
            self.on_state(True, "")

        def stop(self):
            self.stopped = True

    class SilentCapture(FakeCapture):
        """模拟采集线程启动后卡住：既不报可用也不报错。"""

        def start(self):
            pass

    orig_cap = m.InputCapture
    m.InputCapture = FakeCapture
    try:
        print("== 1. 点开始后窗口自动收回（不遮挡教师操作） ==")
        p = m.SyncPanel(["机房一"], None, tokens=["t1"], api=rec_api, names=["522-XSJ-02-pc"])
        p.show()
        pump(app, 0.1)
        ok(p.isVisible(), "点开始前控制台窗口可见")
        calls.clear()
        p.btn_sync.click()
        pump(app, 0.6)
        ok(p.syncing and instances and instances[-1].mode == "sock",
           "开始同步后采集线程已启动")
        ok("正在实时同步" in p.status.text() and "Wayland 采集服务" in p.status.text(),
           "状态文字已更新为正在实时同步", p.status.text()[:40])
        ok(not p.isVisible(),
           "采集就绪后窗口自动收回（教师端操作不再被挡住）")

        print("== 2. 远程命令「结束键鼠同步」/ 再次打开「键鼠同步…」 ==")
        src = open(os.path.join(BUILD_MGR, "manager.py"), encoding="utf-8").read()
        ok('m.addAction("结束键鼠同步", lambda: self._after_menu("end_key_sync"))' in src
           and "def end_key_sync(self):" in src,
           "远程命令菜单已加入「结束键鼠同步」项")
        ok("同步窗口自动收回，结束请用「远程命令 → 结束键鼠同步」" in src,
           "左侧栏按钮提示写明窗口收回与结束入口")

        # 2a. 同步中再点「键鼠同步…」：重新调出窗口（不要求重新勾选机器）
        class StubWin(object):
            _sync = None

            def __init__(self):
                self.log = []
                self.msgs = []

            def selected_tokens(self):
                raise AssertionError("同步中重开窗口不应再要求勾选机器")

            def log_event(self, text):
                self.log.append(text)

            def statusBar(self):
                st = self

                class _SB(object):
                    def showMessage(self, txt, ms=0):
                        st.msgs.append(txt)
                return _SB()

        stub = StubWin()
        stub._sync = p
        m.MainWindow.open_sync(stub)
        pump(app, 0.2)
        ok(p.isVisible() and p.syncing,
           "同步中再次点「键鼠同步…」把收回的控制台调出来（仍保持同步）")
        ok(p._auto_hide is False, "手动调出的控制台不会马上又被自动收回")

        # 2b. 远程命令结束同步
        calls.clear()
        m.MainWindow.end_key_sync(stub)
        pump(app, 0.3)
        enq = [c for c in calls if c["path"] == "/api/enqueue"]
        ok(not p.syncing and instances[-1].stopped,
           "「结束键鼠同步」停止采集并退出同步状态")
        ok(enq and enq[-1]["body"].get("action") == "sync_mode"
           and enq[-1]["body"].get("payload", {}).get("on") is False,
           "结束同步下发 sync_mode(on=false) 恢复学生键鼠")
        ok(stub.log and "结束键鼠同步" in stub.log[-1]
           and stub.msgs and "恢复" in stub.msgs[-1],
           "结束同步写操作记录并在状态栏轻提示", (stub.log[-1:], stub.msgs[-1:]))

        # 2c. 没有同步时点结束：友好提示不做事
        msgbox_calls.clear()
        stub2 = StubWin()
        stub2._sync = m.SyncPanel(["机房一"], None, tokens=["t1"], api=rec_api)
        m.MainWindow.end_key_sync(stub2)
        ok(msgbox_calls and "没有进行中的键鼠同步" in str(msgbox_calls[-1][1]),
           "没有同步时点「结束键鼠同步」只提示，不误操作")

        print("== 3. 采集启动看门狗与异常兜底（不再永远卡在“正在启动键鼠采集…”） ==")
        m.InputCapture = SilentCapture
        p3 = m.SyncPanel(["机房一"], None, tokens=["t9"], api=rec_api)
        p3.show()
        calls.clear()
        p3.start_sync()
        pump(app, 0.4)
        ok(p3.syncing and p3.isVisible() and "正在启动键鼠采集" in p3.status.text(),
           "采集线程卡住时先显示正在启动（不误判）")
        # 模拟 2.5 秒看门狗到点
        p3._cap_start_ts = time.time() - 3.0
        p3._refresh_stat()
        pump(app, 0.2)
        enq = [c for c in calls if c["path"] == "/api/enqueue"]
        ok(not p3.syncing and "采集启动超时" in p3.status.text(),
           "2.5 秒无响应 → 判启动超时并自动停止", p3.status.text()[:48])
        ok(enq and enq[-1]["body"].get("action") == "sync_mode"
           and enq[-1]["body"].get("payload", {}).get("on") is False,
           "看门狗触发后立刻解锁学生键鼠（不会白锁 12 秒）")
        ok(p3.isVisible() and p3.btn_fix_svc.isVisible(),
           "失败时窗口显示出来并给出「重启采集服务」按钮")
        ok("labprotect-inputcap" in p3.status.text(),
           "失败提示给出采集服务排查命令", p3.status.text()[-40:])

        # 3b. 采集线程内抛异常也必须回报失败（不能静默退出）
        m.InputCapture = orig_cap
        import inputsync as isync
        orig_setup = isync.InputCapture._setup
        got = []
        try:
            isync.InputCapture._setup = lambda self: (_ for _ in ()).throw(RuntimeError("boom"))
            c = isync.InputCapture(lambda e: None, lambda okk, msg="": got.append((okk, msg)),
                                   lambda w, h: None)
            c._on = False
            c.run()
        finally:
            isync.InputCapture._setup = orig_setup
        ok(got and got[-1][0] is False and "键鼠采集启动失败" in got[-1][1],
           "采集线程异常会回报 on_state(False)（界面不会停在启动中）", got)

        print("== 4. 采集服务允许活动会话用户连接（解决安装用户 uid 对不上） ==")
        tmp = tempfile.mkdtemp(prefix="lp_cap95_")
        try:
            os.makedirs(os.path.join(tmp, "run_user", "1001"), exist_ok=True)
            uf = os.path.join(tmp, "uid")
            with open(uf, "w") as f:
                f.write("1000\n")
            d = isync.InputCapture  # noqa
            import importlib.util as _iu
            spec = _iu.spec_from_file_location("cap95", os.path.join(ROOT, "manager", "inputcapd.py"))
            cap = _iu.module_from_spec(spec)
            spec.loader.exec_module(cap)
            daemon = cap.InputCapDaemon(sock_path=os.path.join(tmp, "x.sock"),
                                        dev_dir=os.path.join(tmp, "dev"),
                                        uidfile=uf, screen=(800, 600))
            os.environ["LABPROTECT_RUN_USER_DIR"] = os.path.join(tmp, "run_user")
            daemon.run_user_dir = os.path.join(tmp, "run_user")
            ok(daemon._uid_allowed(0), "允许 root 连接采集服务")
            ok(daemon._uid_allowed(1000), "允许安装时记录的管理用户连接")
            ok(daemon._uid_allowed(1001), "允许当前有登录会话的本机用户连接（uid 记错也能用）")
            ok(not daemon._uid_allowed(4242), "无会话的无关 uid 仍被拒绝")
        finally:
            os.environ.pop("LABPROTECT_RUN_USER_DIR", None)

        print("== 5. 已按用户要求移除「开机自动打开网页/设浏览器首页」功能 ==")
        ag = open(os.path.join(BUILD_CLI, "agent.py"), encoding="utf-8").read()
        sv = open(os.path.join(BUILD_MGR, "server.py"), encoding="utf-8").read()
        mg = open(os.path.join(BUILD_MGR, "manager.py"), encoding="utf-8").read()
        ok("browserhome" not in ag and "set_startup_page" not in ag
           and not os.path.exists(os.path.join(BUILD_CLI, "browserhome.py")),
           "学生端移除 browserhome 与 set_startup_page 动作/启动应用")
        ok('"set_startup_page"' not in sv, "服务端动作白名单移除 set_startup_page")
        ok("BrowserPageDialog" not in mg and "set_startup_page" not in mg
           and "UrlLibraryDialog" in mg and "UrlLibraryDialog(self)" in mg,
           "管理端「打开网页」已升级为网址收藏对话框（可保存多条、远程/本地打开）")
        ok("改为浏览器首页" not in mg and "开机自动打开" not in mg,
           "管理端提示文案不再出现首页/开机自动打开")

        for w in (p, p3, stub2._sync):
            try:
                w.close()
            except Exception:
                pass
        pump(app, 0.1)
    finally:
        m.InputCapture = orig_cap

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
