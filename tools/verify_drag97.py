#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.97 键鼠同步「点住拖动窗口」修复自检：

问题：老师点住鼠标拖动学生机窗口不生效。根因是回放时把 mdown..mup 之间的
move 合并成一条，并在几毫秒内一次性发完 press/motion/release，X/KWin 只当成单击。

参考 Windows 机房 Input Director（软件 KVM，逐事件流式下发）的做法，本版：
  1. 采集端 compress_events / compress_moves：拖动期间（按住鼠标）保留每个 move 轨迹点；
  2. 管理端 SyncPanel._flush_events：跨批次跟踪按住状态，拖动期间不压缩；
  3. 学生端 _apply_live_events：拖动 move 不合并、并在 press/motion 之间插入真实 sleep 间隔；
  4. Wayland wlinput.exec_cmds：支持 sleep 命令（先 flush 再等待），拖动间隔在 Wayland 同样生效；
  5. 空闲移动仍压缩（不牺牲性能），单击/滚轮/键盘行为不变。
"""
import importlib.util
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_drag97")
os.environ.setdefault("LABPROTECT_PORT", "8627")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, BUILD_CLI)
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


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def drag_stream():
    """一段典型的拖窗口事件：按下 → 多个轨迹点 → 抬起。"""
    return [
        {"t": "mdown", "btn": "1", "x": 100, "y": 100},
        {"t": "move", "x": 120, "y": 110},
        {"t": "move", "x": 150, "y": 130},
        {"t": "move", "x": 190, "y": 160},
        {"t": "move", "x": 240, "y": 200},
        {"t": "mup", "btn": "1", "x": 240, "y": 200},
    ]


def test_compress():
    print("== 1. 采集端压缩：拖动保留轨迹 / 空闲仍压缩 ==")
    ins = _load("inputsync_t97", os.path.join(BUILD_MGR, "inputsync.py"))
    cap = _load("inputcapd_t97", os.path.join(BUILD_MGR, "inputcapd.py"))

    for name, fn in (("inputsync.compress_events", ins.compress_events),
                     ("inputcapd.compress_moves", cap.compress_moves)):
        out = fn(drag_stream())
        moves = [e for e in out if e.get("t") == "move"]
        ok(len(moves) == 4, "%s 拖动期间保留全部 4 个 move 轨迹点" % name,
           "得到 %d 个" % len(moves))
        idle = fn([{"t": "move", "x": 1, "y": 1},
                   {"t": "move", "x": 2, "y": 2},
                   {"t": "move", "x": 3, "y": 3}])
        ok(len(idle) == 1 and idle[0]["x"] == 3,
           "%s 空闲移动仍合并为最后一条（不牺牲性能）" % name, idle)
        # 拖动结束后回到空闲应继续压缩
        mixed = fn(drag_stream() + [{"t": "move", "x": 300, "y": 300},
                                    {"t": "move", "x": 320, "y": 320}])
        tail = [e for e in mixed[-2:] if e.get("t") == "move"]
        ok(len(tail) == 1 and tail[0]["x"] == 320,
           "%s 抬起后恢复空闲压缩" % name, mixed[-3:])


def test_replay():
    print("== 2. 学生端回放：轨迹不丢 + press/motion 之间有真实间隔 ==")
    import agent

    ran = []
    orig_run = agent._run_xdo_script
    orig_screen = agent.screen_size
    agent.screen_size = lambda: (1920, 1080)
    agent._run_xdo_script = lambda cmds: ran.append(list(cmds))
    try:
        stream = [dict(e, seq=i + 1) for i, e in enumerate(drag_stream())]
        last_pos = {}
        agent._apply_live_events(stream, 0, last_pos)
        cmds = [c for b in ran for c in b]
        moves = [c for c in cmds if c.startswith("mousemove")]
        ok(len(moves) == 5, "拖动回放保留完整轨迹（含 mousedown 定位共 5 次 mousemove）", moves)
        ok(cmds.count("mousedown 1") == 1 and cmds.count("mouseup 1") == 1,
           "按下/抬起各一次")
        sleeps = [c for c in cmds if c.startswith("sleep")]
        ok(len(sleeps) >= 5, "press 与每个 motion 之间插入真实 sleep 间隔", sleeps)
        # mousedown 之后紧跟 sleep（给窗口管理器抓取窗口的时间）
        di = cmds.index("mousedown 1")
        ok(cmds[di + 1].startswith("sleep"), "mousedown 后立即插入 sleep（先抓取窗口再移动）",
           cmds[di:di + 3])
        # 顺序正确：mousedown 在 move 之前、mouseup 在最后
        mi = [i for i, c in enumerate(cmds) if c.startswith("mousemove")]
        ui = cmds.index("mouseup 1")
        ok(mi[0] < di < mi[-1] < ui, "事件顺序：移动起点 → 按下 → 拖动 → 抬起",
           [(i, c) for i, c in enumerate(cmds)][:4])

        # 拖动状态跨批次保持
        last_pos = {}
        b1 = [dict(drag_stream()[0], seq=1)]
        agent._apply_live_events(b1, 1, last_pos)
        ok(bool(last_pos.get("pressed")), "按下状态跨批次保存在 last_pos（拖动可跨轮询批次）",
           last_pos.get("pressed"))
        b2 = [{"t": "move", "x": 130, "y": 120, "seq": 2}]
        ran.clear()
        agent._apply_live_events(b2, 2, last_pos)
        joined = [c for batch in ran for c in batch]
        ok(any(c.startswith("sleep") for c in joined),
           "跨批次的拖动 move 仍插入间隔（拖动横跨多个轮询批次也生效）", joined)
        agent._apply_live_events([{"t": "mup", "btn": "1", "x": 130, "y": 120, "seq": 3}], 3, last_pos)
        ok(not last_pos.get("pressed"), "抬起后清空按住状态")
    finally:
        pass


def test_wayland_sleep():
    print("== 3. Wayland 注入：exec_cmds 支持 sleep（flush 后等待）==")
    wl = _load("wlinput_t97", os.path.join(BUILD_CLI, "wlinput.py"))

    class FakeWL(wl.WaylandFakeInput):
        def __init__(self):
            self.ops = []
            self._lock = __import__("threading").RLock()
            self.flushed = 0

        def _flush(self):
            self.flushed += 1
            self.ops.append("flush")
            return True

        def move_abs(self, x, y):
            self.ops.append(("move", x, y))

        def button(self, code, pressed):
            self._send = getattr(self, "_send", lambda *a: None)
            self.ops.append(("button", code, pressed))

        def _send(self, *a):
            self._marshal_noop(*a)

        def _marshal(self, *a):
            pass

    obj = FakeWL()
    # 直接调用 exec_cmds 的 sleep 分支（其余命令因无 lib 会走异常，单独断言 sleep）
    calls = []
    orig_sleep = __import__("time").sleep
    __import__("time").sleep = lambda s: calls.append(s)
    try:
        # 构造最小对象，仅覆盖 sleep 分支：mousemove 会调 move_abs，这里也 stub
        obj.move_abs = lambda x, y: obj.ops.append(("move", x, y))
        obj.button = lambda code, pressed: obj.ops.append(("button", code, pressed))
        obj._flush = lambda: obj.ops.append("flush") or True
        obj.exec_cmds(["mousemove 10 10", "mousedown 1", "sleep 0.03",
                       "mousemove 12 11", "sleep 0.015", "mouseup 1"])
    finally:
        __import__("time").sleep = orig_sleep

    ok(0.03 in calls and 0.015 in calls,
       "exec_cmds 识别 sleep 并按指定秒数等待（拖动间隔在 Wayland 生效）", calls)
    ok("flush" in obj.ops and obj.ops.index("flush") < obj.ops.index(("button", 272, True)),
       "sleep 前先 flush，保证拖动位移先送到合成器", obj.ops[:8])


def main():
    test_compress()
    test_replay()
    test_wayland_sleep()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
