#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.119 自检：修复“只按下没松开”把 KWin 指针按键卡死（整机鼠标点不动、拖不动）。

根因：学生端旧版远程控制/键鼠同步通过 wlinput（org_kde_kwin_fake_input）发鼠标按键，
  只发按下不发抬起时（老版本拖到黑边丢 mup、中途关窗/断网/重置/进程重启），
  ukui-kwin 的 m_buttons 会一直记为 Pressed → focusUpdatesBlocked() 为真 →
  指针焦点冻结，之后所有点击（含向日葵）失效、光标能移动、键盘正常。
修复：
  - wlinput.py：跟踪 _pressed；同键重复按下先补发抬起；release_all() 松开所有
    按住的键；close() 断开前先松开；connect() 先补发左中右键抬起自愈历史卡键；
  - agent.py：_release_all_inputs() 同时松开 X11/XTEST 与 fake_input 两个后端；
    _wl_drop()/reset/rc_loop/input_sync_loop 结束时调用；
  - manager.py：SingleViewDialog 记录 _held_btns，_cleanup_remote 补发 mup；
    SyncPanel 记录 _sync_held，stop_sync/reset 先补发 mup 再 reset；
  - labprotect-fix-input：重启服务前补发一次左中右键抬起，现场不注销即可恢复。
"""
import os
import sys
import tempfile
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
_TMP = tempfile.mkdtemp(prefix="lp_btn119_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
CLIENT = os.path.join(ROOT, "build", "client", "opt", "labprotect")
MGR = os.path.join(ROOT, "manager")
sys.path.insert(0, AGENT)
sys.path.insert(0, CLIENT)
sys.path.insert(0, os.path.join(MGR, "common"))
sys.path.insert(0, MGR)

import wlinput as wl
import agent as ag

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


def part_static():
    print("\n[1. 静态检查：源码 + 打包树]")
    ws = open(os.path.join(CLIENT, "wlinput.py"), encoding="utf-8").read()
    ok("self._pressed = set()" in ws and "def release_all(self, extra=False, flush=True)" in ws,
       "wlinput 跟踪 _pressed 并提供 release_all()")
    ok("if pressed and code in self._pressed:" in ws and "先补发一次抬起再按下" in ws,
       "同键重复按下时先补发抬起再按下（不再被 KWin 当重复按下丢弃）")
    cseg = ws[ws.index("    def close(self):"):ws.index("    # ---------------- 底层请求")]
    ok("self.release_all()" in cseg, "close() 断开前先松开按下中的键")
    seg = ws[ws.index("    def connect(self):"):ws.index("    def _bind(self, lib, disp):")]
    ok("BTN_LEFT, BTN_MIDDLE, BTN_RIGHT" in seg and "release_all" not in seg
       and "self.button(_c, False)" in seg and "自愈" in seg,
       "connect() 自愈：补发左中右键抬起清掉历史卡键")

    a = open(os.path.join(AGENT, "agent.py"), encoding="utf-8").read()
    ok("def _release_all_inputs(force_x11=False):" in a and "wl.release_all()" in a
       and "_release_x11_pointer(force=force_x11)" in a,
       "agent._release_all_inputs 同时松开 X11/XTEST 与 fake_input 两个后端")
    dseg = a[a.index("def _wl_drop():"):a.index("def _type_text(")]
    ok("obj.release_all()" in dseg and dseg.index("release_all") < dseg.index("obj.close()"),
       "_wl_drop 丢弃连接前先 release_all()")
    rseg = a[a.index('def _replay_rc_event'):a.index('def _apply_live_events')]
    ok('    if t == "reset":' in rseg and "_release_all_inputs()" in rseg,
       "单机远控收到 reset 时补发抬起")
    rseg2 = a[a.index('def _replay_event'):a.index('def input_sync_loop')]
    ok("_release_all_inputs()" in rseg2, "键鼠同步收到 reset 时也补发抬起")
    ok("    _release_all_inputs()\n\n\n# ---------------- 键鼠同步模式" in a,
       "input_sync_loop 结束时补发抬起")
    ok("    _release_all_inputs()\n\n\ndef _student_desktop_dir" in a,
       "rc_loop 结束时补发抬起")
    ok(open(os.path.join(CLIENT, "agent.py"), encoding="utf-8").read() == a,
       "打包树 agent.py 与源码一致")

    m = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    ok("self._held_btns = set()" in m and "self._held_btns.add(" in m
       and "self._held_btns.discard(" in m,
       "SingleViewDialog 记录当前按下的按键 _held_btns")
    cseg = m[m.index("    def _cleanup_remote(self):"):m.index("    def reject(self):")]
    ok('self._rc.push({"t": "mup"' in cseg and "self._held_btns.clear()" in cseg
       and cseg.index('"mup"') < cseg.index("self._rc.stop()"),
       "关闭/退出单机远控前补发 mup 再停发送线程")
    ok("self._sync_held = set()" in m and "def _release_held_sync_buttons(self):" in m,
       "SyncPanel 记录 _sync_held 并提供补发抬起方法")
    sseg = m[m.index("    def stop_sync(self):"):m.index("    def _notify_win_ops(self):")]
    ok("_release_held_sync_buttons()" in sseg and sseg.index("_release_held_sync_buttons")
       < sseg.index('"reset"'),
       "stop_sync 先补发 mup 再发 reset")
    rseg = m[m.index("    def reset(self):"):m.index("    def closeEvent(self, e):",
                                                     m.index("    def reset(self):"))]
    ok("_release_held_sync_buttons()" in rseg and rseg.index("_release_held_sync_buttons")
       < rseg.index('{"t": "reset"}'),
       "reset 先补发 mup 再发 reset")

    fx = open(os.path.join(ROOT, "build", "client", "usr", "bin",
                           "labprotect-fix-input"), encoding="utf-8").read()
    ok("release_all(extra=True)" in fx and "wlinput" in fx,
       "labprotect-fix-input 现场修复时补发左中右键抬起")


def make_fake_wl():
    """不连 Wayland 的 WaylandFakeInput：记录按钮请求。"""
    p = object.__new__(wl.WaylandFakeInput)
    p._lock = wl.threading.RLock()
    p._log = lambda *a: None
    p._pressed = set()
    p._proxy = object()
    p.rec = []
    p.flushed = 0

    def send(opcode, *args):
        p.rec.append((opcode, args[0][1], args[1][1]))

    def flush():
        p.flushed += 1
        return True

    p._send = send
    p._flush = flush
    p.move_abs = lambda x, y: p.rec.append(("move", x, y))
    p.axis = lambda a, v: p.rec.append(("axis", a, v))
    p.key_code = lambda c, pr, xkb=False: p.rec.append(("key", c, 1 if pr else 0))
    return p


def part_wlinput():
    print("\n[2. wlinput 按键配对 / 重复按下修复 / 补发抬起]")
    p = make_fake_wl()
    p.exec_cmds(["mousedown 1"])
    ok(p.rec == [(wl._REQ_BUTTON, 272, 1)] and p._pressed == {272},
       "mousedown 1 → 按钮 272 按下并记录", p.rec)

    p.rec = []
    p.exec_cmds(["mousedown 1"])
    ok(p.rec == [(wl._REQ_BUTTON, 272, 0), (wl._REQ_BUTTON, 272, 1)],
       "重复 mousedown 1（上次抬起丢失）→ 先补发抬起再按下", p.rec)

    p.rec = []
    p.exec_cmds(["mouseup 1"])
    ok(p.rec == [(wl._REQ_BUTTON, 272, 0)] and p._pressed == set(),
       "mouseup 1 → 抬起并清除记录", p.rec)

    p.rec = []
    p.exec_cmds(["click 1"])
    ok(p.rec == [(wl._REQ_BUTTON, 272, 1), (wl._REQ_BUTTON, 272, 0)]
       and p._pressed == set(),
       "click 1 → 按下+抬起，不残留按下状态", p.rec)

    p.rec = []
    p.exec_cmds(["mousedown 1", "mouseup 3"])
    ok(272 in p._pressed and 273 not in p._pressed and p.rec[-1] == (wl._REQ_BUTTON, 273, 0),
       "多键独立跟踪（左键仍按下、右键抬起）", p.rec)

    p.rec = []
    got = p.release_all()
    ok(got == [272] and p.rec == [(wl._REQ_BUTTON, 272, 0)] and p._pressed == set(),
       "release_all() 松开仍按下的键", got)
    p.rec = []
    ok(p.release_all() == [] and p.rec == [], "release_all() 幂等：无按键时不发请求")

    p.rec = []
    got = p.release_all(extra=True)
    ok(got == [272, 273, 274] and [r[1] for r in p.rec] == [272, 273, 274]
       and all(r[2] == 0 for r in p.rec),
       "release_all(extra=True) 补发左中右键抬起（现场修复）", p.rec)

    # close(): 先松开按住的键再断开连接
    p = make_fake_wl()
    order = []

    def send2(opcode, *args):
        order.append(("btn", args[0][1], args[1][1]))

    p._send = send2
    p._flush = lambda: True
    p._pressed = {272}
    p._display = 1234
    p._lib = types.SimpleNamespace(wl_display_disconnect=lambda d: order.append(("disc", d)))
    p._proxy = 1
    p._seat_proxy = p._ddm_proxy = p._dcm_proxy = p._data_device = None
    p._clip_source = None
    p._clip_cbs = []
    p._dd_cbs = None
    p._offer_obs = []
    p._xdo = None
    p.close()
    ok(order == [("btn", 272, 0), ("disc", 1234)],
       "close() 先补发按下键的抬起再断开 Wayland 连接", order)
    ok(p._display is None and p._pressed == set(), "close() 后连接与按键状态清空")


def part_agent():
    print("\n[3. agent 结束/reset/断开时补发抬起]")

    class FW(object):
        def __init__(self, log):
            self.log = log

        def release_all(self):
            self.log.append("wl.release")

        def close(self):
            self.log.append("wl.close")

    class FX(object):
        def __init__(self, log):
            self.log = log

        def release_all(self):
            self.log.append("x11.release")

    log = []
    old_wl, old_x = ag._WL_STATE.get("obj"), ag._X11_PTR.get("obj")
    try:
        ag._WL_STATE["obj"] = FW(log)
        ag._X11_PTR["obj"] = FX(log)
        ag._release_all_inputs()
        ok("wl.release" in log and "x11.release" in log,
           "_release_all_inputs 松开两个后端", log)

        log[:] = []
        ag._WL_STATE["obj"] = FW(log)
        ag._wl_drop()
        ok(log == ["wl.release", "wl.close"] and ag._WL_STATE.get("obj") is None,
           "_wl_drop 先松开再关闭连接", log)

        log[:] = []
        ag._WL_STATE["obj"] = FW(log)
        ag._X11_PTR["obj"] = FX(log)
        cmds = []
        ag._replay_rc_event({"t": "reset"}, {}, cmds)
        ok("wl.release" in log and "x11.release" in log,
           "reset 事件触发补发抬起", log)
    finally:
        ag._WL_STATE["obj"] = old_wl
        ag._X11_PTR["obj"] = old_x


def part_manager():
    print("\n[4. manager 关闭单机远控/结束同步时补发 mup]")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
    import manager as m  # noqa: F401

    # SingleViewDialog._cleanup_remote：按住的按键先补发 mup，再停 RcSender
    class FakeRc(object):
        def __init__(self):
            self.log = []

        def push(self, ev):
            self.log.append(("push", dict(ev)))

        def stop(self):
            self.log.append(("stop",))

        def wait(self, ms):
            self.log.append(("wait", ms))

    fake = types.SimpleNamespace(
        _remote_closed=False,
        timer=types.SimpleNamespace(stop=lambda: None),
        _rc=FakeRc(), _last_mapped=(11, 22), _held_btns={"1", "2"}, _btn_down=2,
        token="tok-1")
    old_post = m.requests.post
    m.requests.post = lambda *a, **k: types.SimpleNamespace(status_code=200, json=lambda: {"ok": True})
    try:
        m.SingleViewDialog._cleanup_remote(fake)
    finally:
        m.requests.post = old_post
    pushes = [x[1] for x in fake._rc.log
              if x[0] == "push" and isinstance(x[1], dict) and x[1].get("t") == "mup"]
    ok(sorted(p["btn"] for p in pushes) == ["1", "2"]
       and all(p["x"] == 11 and p["y"] == 22 for p in pushes),
       "关闭单机远控时按住的两个键都补发 mup（用最近画面坐标）", pushes)
    idx_push = max(i for i, x in enumerate(fake._rc.log)
                   if x[0] == "push" and isinstance(x[1], dict) and x[1].get("t") == "mup")
    idx_stop = [i for i, x in enumerate(fake._rc.log) if x[0] == "stop"][0]
    ok(idx_push < idx_stop, "mup 在停 RcSender 之前入队（能被发出）", fake._rc.log)
    ok(fake._held_btns == set() and fake._btn_down == 0, "清理后按键状态归零")

    # 没有按住键时不补发
    fake2 = types.SimpleNamespace(
        _remote_closed=False,
        timer=types.SimpleNamespace(stop=lambda: None),
        _rc=FakeRc(), _last_mapped=(1, 2), _held_btns=set(), _btn_down=0,
        token="tok-2")
    m.requests.post = lambda *a, **k: types.SimpleNamespace(status_code=200, json=lambda: {"ok": True})
    try:
        m.SingleViewDialog._cleanup_remote(fake2)
    finally:
        m.requests.post = old_post
    ok(not any(x[0] == "push" for x in fake2._rc.log),
       "未按住按键时不发多余 mup", fake2._rc.log)

    # SyncPanel.stop_sync：先补发 mup，再 reset
    class FakeSP(object):
        def __init__(self):
            self.capture = None
            self.syncing = True
            self.tokens = ["t1"]
            self._cap_ready = True
            self._cap_start_ts = 1.0
            self._auto_hide = True
            self._drag_held = 1
            self._sync_held = {"1"}
            self.pushes = []

        def _drain_pending(self):
            pass

        def _push(self, events):
            self.pushes.append(list(events))
            return True

        def _enqueue_sync_mode(self, on):
            self.pushes.append(("sync_mode", on))

        def _sync_btn(self, on):
            pass

        def _refresh_stat(self):
            pass

        def _notify_win_ops(self):
            pass

        _release_held_sync_buttons = m.SyncPanel._release_held_sync_buttons

    sp = FakeSP()
    m.SyncPanel.stop_sync(sp)
    flat = [e for p in sp.pushes if isinstance(p, list) for e in p]
    ok({"t": "mup", "btn": "1"} in flat and {"t": "reset"} in flat,
       "结束同步补发按住键的 mup 并发 reset", sp.pushes)
    ok(flat.index({"t": "mup", "btn": "1"}) < flat.index({"t": "reset"}),
       "mup 排在 reset 之前（学生端不会先清缓存丢抬起）")
    ok(sp._sync_held == set() and sp._drag_held == 0, "同步按键状态清空")

    # _release_held_sync_buttons 独立调用
    sp = FakeSP()
    sp._push = lambda evs: sp.pushes.append(list(evs)) or True
    m.SyncPanel._release_held_sync_buttons(sp)
    ok(sp.pushes == [[{"t": "mup", "btn": "1"}]] and sp._sync_held == set(),
       "_release_held_sync_buttons 只发补发抬起", sp.pushes)


def part_live():
    print("\n[5. 真实桌面冒烟（可选）]")
    if not os.environ.get("DISPLAY") or not os.environ.get("WAYLAND_DISPLAY"):
        ok(True, "无桌面/无 Wayland，跳过真实连接冒烟")
        return
    try:
        w = wl.WaylandFakeInput()
        ok(bool(w.connect()), "连接 UKUI 合成器成功（连接时自动清理历史卡键）")
        w.close()
        ok(True, "close() 正常（无按键时不发多余抬起）")
    except Exception as e:
        ok(False, "Wayland 冒烟异常", e)


def main():
    print("3.1.119 鼠标按键卡死（只按下没松开）修复自检")
    part_static()
    part_wlinput()
    part_agent()
    part_manager()
    part_live()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
