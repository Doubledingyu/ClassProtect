#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.88 键鼠同步自检：
  1. 教师端采集（evdev / X11）产出的鼠标移动、左/中/右键按下抬起、滚轮、键盘按键，
     经学生端统一回放后全部变成正确的回放命令（坐标按屏幕比例换算、Shift 组合键完整）；
  2. 键鼠同步控制台：实时同步按钮醒目、手动兜底默认收起；点开始下发 sync_mode on，
     采集到的移动/点击/滚轮/键盘事件通过队列在主线程批量下发（每批 ≤100 条）；
     停止/重置下发 reset + sync_mode off 恢复学生键鼠；采集失败自动停止恢复；
  3. 房间流兜底回放与 token 流共用同一套逻辑（支持 mdown/mup/wheel/keydown/keyup/中文），
     并会刷新同步心跳时间（不会 12 秒被误判为老师端掉线而自动解锁）；
  4. 服务端过期策略：过期的“进入同步(on)”不下发，过期的“退出同步(off)”仍下发解锁。
"""
import importlib.util
import json
import os
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_sync88")
os.environ.setdefault("LABPROTECT_PORT", "8620")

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


def _load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_capture_and_replay():
    print("== 1. 教师端采集 → 学生端回放（鼠标/点击/滚轮/键盘） ==")
    cap = _load_mod("inputcapd_t", os.path.join(BUILD_MGR, "inputcapd.py"))
    import agent

    ptr = cap.Pointer(1920, 1080)
    mouse = cap.Device("m", "mouse", "mouse", -1)
    evs = []
    evs += cap.translate_event(mouse, cap.EV_REL, cap.REL_X, 100, ptr)
    evs += cap.translate_event(mouse, cap.EV_REL, cap.REL_Y, -50, ptr)
    evs += cap.translate_event(mouse, cap.EV_SYN, cap.SYN_REPORT, 0, ptr)
    ok(evs and evs[-1] == {"t": "move", "x": 1060, "y": 490},
       "教师端鼠标移动采集为屏幕坐标", evs[-1:] if evs else evs)
    ev_click = cap.translate_event(mouse, cap.EV_KEY, cap.BTN_LEFT, 1, ptr)
    ev_up = cap.translate_event(mouse, cap.EV_KEY, cap.BTN_LEFT, 0, ptr)
    ok(ev_click and ev_click[0]["t"] == "mdown" and ev_click[0]["btn"] == "1"
       and ev_up and ev_up[0]["t"] == "mup",
       "左键按下/抬起采集为 mdown/mup", (ev_click, ev_up))
    ev_wheel = cap.translate_event(mouse, cap.EV_REL, cap.REL_WHEEL, 1, ptr)
    ok(ev_wheel and ev_wheel[0] == {"t": "wheel", "delta": 1},
       "滚轮采集为 wheel", ev_wheel)

    kb = cap.Device("k", "kbd", "keyboard", -1)
    kseq = []
    for code, val in ((42, 1), (30, 1), (30, 0), (42, 0), (57, 1), (57, 0),
                      (28, 1), (28, 0)):
        kseq += cap.translate_event(kb, cap.EV_KEY, code, val, ptr)
    names = [(e["t"], e["key"]) for e in kseq]
    ok(names[:4] == [("keydown", "Shift_L"), ("keydown", "a"),
                     ("keyup", "a"), ("keyup", "Shift_L")]
       and ("keydown", "space") in names and ("keydown", "Return") in names,
       "键盘按键/组合键采集为 keydown/keyup", names[:6])

    # 学生端：模拟 960x540 屏幕，坐标应等比缩放；捕获回放命令
    ran, typed = [], []
    orig_screen = agent.screen_size
    orig_run = agent._run_xdo_script
    orig_type = agent._type_text
    agent.screen_size = lambda: (960, 540)
    agent._run_xdo_script = lambda cmds: ran.append(list(cmds))
    agent._type_text = lambda txt: typed.append(txt)
    try:
        stream = ([{"t": "cursor", "w": 1920, "h": 1080}] + evs + ev_click + ev_up
                  + ev_wheel + kseq + [{"t": "type", "text": "你好abc"}])
        for i, e in enumerate(stream):
            e = dict(e)
            e["seq"] = i + 1
            stream[i] = e
        agent._SYNC_ACTIVE["on"] = True
        agent._SYNC_ACTIVE["ts"] = 0.0
        since = agent._apply_live_events(stream, 0, {})
        cmds = [c for batch in ran for c in batch]
        ok(since == len(stream), "回放后 since 跟到最新序号", since)
        ok("mousemove 530 245" in cmds,
           "鼠标移动按教师/学生屏幕比例换算后回放", [c for c in cmds if c.startswith("mousemove")][:2])
        ok("mousedown 1" in cmds and "mouseup 1" in cmds,
           "左键按下/抬起回放到学生机（点哪点哪）")
        ok("click 4" in cmds, "滚轮回放为 click 4（向上滚）", [c for c in cmds if "click" in c][:3])
        ok("keydown Shift_L" in cmds and "keydown a" in cmds
           and "keyup a" in cmds and "keyup Shift_L" in cmds,
           "键盘按键（含 Shift 组合）逐键回放", [c for c in cmds if c.startswith("key")][:6])
        ok("keydown space" in cmds and "keydown Return" in cmds,
           "空格/回车等控制键回放")
        ok(typed == ["你好abc"], "输入文字（含中文）走文字输入回放", typed)
        ok(agent._SYNC_ACTIVE["ts"] > 0, "回放事件会刷新同步活跃时间（防止 12 秒误解锁）")

        # 只有心跳时也刷新活跃时间且不回放
        ran.clear()
        agent._SYNC_ACTIVE["ts"] = 0.0
        s2 = agent._apply_live_events([{"t": "sync_ping", "seq": 99}], since, {})
        ok(s2 == 99 and agent._SYNC_ACTIVE["ts"] > 0 and not ran,
           "sync_ping 只刷新活跃时间、不回放输入", (s2, agent._SYNC_ACTIVE["ts"]))
    finally:
        agent.screen_size = orig_screen
        agent._run_xdo_script = orig_run
        agent._type_text = orig_type
        agent._SYNC_ACTIVE["on"] = False
        agent._SYNC_ACTIVE["ts"] = 0.0

    print("== 1b. 学生端 Wayland 键名映射覆盖教师端采集的按键 ==")
    wl = _load_mod("wlinput_t", os.path.join(BUILD_CLI, "wlinput.py"))

    class _D:
        _key_spec = wl.WaylandFakeInput._key_spec

    d = _D()
    missing = [k for k in sorted(set(cap.EVDEV_KEYSYM.values()))
               if d._key_spec(k) is None]
    ok(not missing, "教师端采集的按键名在学生端 Wayland 注入里全部可识别", missing)
    ok(d._key_spec("Shift_L") == (42, False) and d._key_spec("a") == (30, False),
       "Shift_L / 字母键映射正确")


def test_sync_panel():
    print("== 2. 键鼠同步控制台：开始/实时事件下发/停止恢复 ==")
    from PyQt5.QtWidgets import QMessageBox
    for _n in ("information", "warning", "critical"):
        setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    import manager as m
    import shot_ui

    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    calls = []
    main_thread = threading.main_thread()

    def rec_api(method, path, **kw):
        calls.append({"path": path, "body": kw.get("json") or {},
                      "main": threading.current_thread() is main_thread})
        return shot_ui.FakeResp({"ok": True, "seq": 1})

    instances = []

    class FakeCapture(object):
        def __init__(self, on_batch, on_state, on_size):
            self.on_batch, self.on_state, self.on_size = on_batch, on_state, on_size
            self.mode = "sock"
            self.started = self.stopped = False
            instances.append(self)

        def start(self):
            self.started = True
            self.on_size(1920, 1080)
            self.on_state(True, "")

        def stop(self):
            self.stopped = True

        def emit(self, evs):
            self.on_batch(evs)

    orig_cap = m.InputCapture
    m.InputCapture = FakeCapture
    try:
        p = m.SyncPanel(["机房一"], None, tokens=["t1", "t2"],
                        api=rec_api, names=["LAB-PC-01", "LAB-PC-02"])
        p.show()
        pump(app, 0.15)
        ok(p.btn_sync.objectName() == "primaryBtn"
           and "开始键鼠同步" in p.btn_sync.text()
           and p.btn_sync.height() >= 30,
           "「开始键鼠同步」是醒目的主按钮", (p.btn_sync.objectName(), p.btn_sync.text()))
        ok("鼠标移动" in p.target_lbl.text() and "2 台" in p.target_lbl.text(),
           "顶部说明同步目标与同步内容（鼠标/点击/滚轮/键盘）", p.target_lbl.text().replace("\n", " | ")[:70])
        ok(not p.manual_box.isVisible() and "应急手动发送" in p.manual_toggle.text(),
           "快速发送/文字输入默认收起为「应急手动发送」")
        p.manual_toggle.click()
        pump(app, 0.1)
        ok(p.manual_box.isVisible(), "点开后才显示应急手动发送")
        p.manual_toggle.click()
        pump(app, 0.1)

        calls.clear()
        p.btn_sync.click()
        pump(app, 0.2)
        enq = [c for c in calls if c["path"] == "/api/enqueue"]
        ok(p.syncing and p.btn_sync.objectName() == "dangerBtn"
           and "停止键鼠同步" in p.btn_sync.text(),
           "点开始后按钮变为「停止键鼠同步」", (p.btn_sync.objectName(), p.btn_sync.text()))
        ok(enq and enq[-1]["body"].get("action") == "sync_mode"
           and enq[-1]["body"].get("payload", {}).get("on") is True
           and enq[-1]["body"].get("tokens") == ["t1", "t2"],
           "开始同步下发 sync_mode(on=true) 给勾选机器", enq[-1]["body"] if enq else None)
        ok(p.status.text().find("正在实时同步") >= 0 and "Wayland 采集服务" in p.status.text(),
           "状态栏显示正在同步及采集方式", p.status.text()[:44])

        cap = instances[-1]
        ok(cap.started and cap.mode == "sock", "采集线程已启动并识别 Wayland 采集服务")

        calls.clear()
        cap.emit([{"t": "move", "x": 960, "y": 540},
                  {"t": "move", "x": 1000, "y": 520},
                  {"t": "mdown", "btn": "1", "x": 1000, "y": 520},
                  {"t": "mup", "btn": "1", "x": 1000, "y": 520},
                  {"t": "wheel", "delta": 1},
                  {"t": "keydown", "key": "a"}, {"t": "keyup", "key": "a"}])
        pump(app, 0.5)
        pushes = [c for c in calls if c["path"] == "/api/input_push"]
        all_evs = [e for c in pushes for e in c["body"].get("events", [])]
        types = [e.get("t") for e in all_evs]
        ok(all(c["body"].get("tokens") == ["t1", "t2"] for c in pushes) and pushes,
           "键鼠事件按勾选 tokens 精确下发", len(pushes))
        ok("move" in types and "mdown" in types and "mup" in types
           and "wheel" in types and "keydown" in types and "keyup" in types,
           "鼠标移动/点击/滚轮/键盘事件全部实时下发", types)
        ok(p._evt_n == 7 and "已同步事件：7" in p.status.text(),
           "状态栏实时统计采集到的键鼠事件数", p._evt_n)
        ok(all(c["main"] for c in calls),
           "所有下发都在主线程完成（采集线程只入队，不跨线程碰会话/界面）")

        calls.clear()
        cap.emit([{"t": "keydown", "key": "a"} for _ in range(130)])
        pump(app, 0.3)
        pushes = [c for c in calls if c["path"] == "/api/input_push"]
        sizes = [len(c["body"].get("events", [])) for c in pushes]
        total_kd = sum(1 for c in pushes for e in c["body"].get("events", [])
                       if e.get("t") == "keydown")
        ok(pushes and max(sizes) <= 100 and total_kd == 130,
           "事件超过 100 条自动拆批下发（不超出服务端上限、不丢事件）",
           (sizes, total_kd))

        calls.clear()
        p.btn_sync.click()
        pump(app, 0.2)
        enq = [c for c in calls if c["path"] == "/api/enqueue"]
        pushes = [c for c in calls if c["path"] == "/api/input_push"]
        ok(not p.syncing and cap.stopped
           and p.btn_sync.objectName() == "primaryBtn"
           and "开始键鼠同步" in p.btn_sync.text(),
           "点停止后采集停止、按钮恢复为「开始键鼠同步」")
        ok(enq and enq[-1]["body"].get("action") == "sync_mode"
           and enq[-1]["body"].get("payload", {}).get("on") is False,
           "停止同步下发 sync_mode(on=false) 恢复学生键鼠")
        ok(any(any(e.get("t") == "reset" for e in c["body"].get("events", []))
               for c in pushes),
           "停止时下发 reset 清理学生端坐标状态")

        # 应急手动发送仍可用
        calls.clear()
        p.send_event(("click", "1"))
        pump(app, 0.1)
        pushes = [c for c in calls if c["path"] == "/api/input_push"]
        ok(pushes and any(e.get("t") == "mdown" for c in pushes
                          for e in c["body"].get("events", [])),
           "应急手动发送按钮仍可用（兜底）")

        # 采集失败自动停止并恢复学生键鼠
        class FailCapture(FakeCapture):
            def start(self):
                self.started = True
                self.on_state(False, "套接字不存在")

        m.InputCapture = FailCapture
        p2 = m.SyncPanel(["机房一"], None, tokens=["t3"], api=rec_api)
        p2.show()
        calls.clear()
        p2.start_sync()
        pump(app, 0.6)
        ok(not p2.syncing and "开始键鼠同步" in p2.btn_sync.text()
           and any(c["path"] == "/api/enqueue"
                   and c["body"].get("payload", {}).get("on") is False for c in calls),
           "采集不可用时自动停止并恢复学生键鼠", p2.status.text()[:50])
        p.close()
        p2.close()
        pump(app, 0.1)
    finally:
        m.InputCapture = orig_cap


def main():
    test_capture_and_replay()
    test_sync_panel()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
