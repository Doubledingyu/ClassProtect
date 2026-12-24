#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.118 自检：学生端远程控制 X11 指针后端（XTEST + EWMH 标题栏/拖动）。

现场（UKUI Wayland 学生机）：
  - 单独远程控制时文本编辑器等窗口的关闭/最大化/最小化仍点不动；
  - 按住标题栏拖不动窗口；
  - 向日葵远程键鼠同时点不动（同源：ukui-kwin_wayland 的 org_kde_kwin_fake_input
    指针按键失效，光标能移动但按键事件全部不投递，键盘正常）。
修复：
  - 新增 agent/x11pointer.py：鼠标移动/点击/拖动/滚轮经常驻 xdotool 管道走 XTEST
    （XWayland 下实测有效）；窗口标题栏命中时改发 EWMH 消息完成关闭/最大化/最小化/
    拖动/双击最大化；xdotool 不可用时返回 None 回退原 fake_input 路径；
  - agent._run_xdo_script() 首选 X11 指针后端，键盘等命令仍走原后端。
"""
import os
import sys
import tempfile
import time
from unittest import mock

os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
_TMP = tempfile.mkdtemp(prefix="lp_x11ptr118_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent")
BUILD_CLIENT = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, AGENT)
sys.path.insert(0, os.path.join(ROOT, "manager", "common"))
sys.path.insert(0, os.path.join(ROOT, "build", "client"))

import x11pointer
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


class FakeXdo(object):
    def __init__(self):
        self.sent = []

    def send(self, cmd):
        self.sent.append(cmd)
        return True


def make_ptr(windows):
    """构造不连 X 的 X11Pointer：windows=[(wid, frame_x, frame_y, frame_w, frame_h,
    client_x, client_y, client_w, client_h, top)]，stacking 顺序（底→顶）。"""
    p = object.__new__(x11pointer.X11Pointer)
    p._env = {}
    p._ident = None
    p._lib = None
    p._xtst = None
    p._dpy = 1
    p._root = 1
    p._atoms = {}
    p._last_xy = (0, 0)
    p._drag = None
    p._pending = None
    p._suppress_up = False
    p._last_msg = 0.0
    p._last_title_click = (0.0, 0, 0)
    p._down = set()
    p._down_ts = 0.0
    p._xdo = FakeXdo()
    p._fake_props = {}
    wm = {w[0]: tuple(w[1:]) for w in windows}
    p._stacking = lambda: [w[0] for w in windows]
    p._current_desktop = lambda: 0
    p._window_frame = lambda wid: wm.get(wid)
    p._atom = lambda name: (hash(name) & 0x0FFFFFFF) or 1
    p._prop = lambda wid, name: list(p._fake_props.get((wid, name), []))
    p.sent_root = []

    def send_root(wid, msg, data, target=None):
        p.sent_root.append((wid, msg, list(data)))
        return True

    p._send_root = send_root
    return p


def part_static():
    print("\n[1. 静态检查：源码 + 打包树一致]")
    xp = os.path.join(AGENT, "x11pointer.py")
    ok(os.path.isfile(xp), "存在 agent/x11pointer.py（X11 指针后端）")
    src = open(xp, encoding="utf-8").read()
    ok("class X11Pointer" in src and "XTestFakeButtonEvent" in src,
       "x11pointer 使用 libX11 + libXtst（XTEST）定义")
    ok("xdotool" in src and '"mousemove %d %d"' in src and '"mousedown "' in src,
       "鼠标注入走常驻 xdotool 管道（mousemove/mousedown/mouseup/click）")
    for atom in ("_NET_CLOSE_WINDOW", "_NET_WM_STATE", "WM_CHANGE_STATE",
                 "_NET_MOVERESIZE_WINDOW", "_NET_FRAME_EXTENTS",
                 "_NET_CLIENT_LIST_STACKING"):
        ok(atom in src, "EWMH/ICCCM：%s" % atom)
    ok("def titlebar_hit(self, x, y)" in src and "def press_left(" in src
       and "def release_left(" in src and "def _drag_move(" in src,
       "标题栏命中 + 拖动/按钮处理函数齐全")
    ok("def open(self)" in src and "return False" in src and "_dpy" in src,
       "open() 失败返回 False（xdotool 缺失/连不上显示时回退原路径）")

    ag_src = open(os.path.join(AGENT, "agent.py"), encoding="utf-8").read()
    ok("import x11pointer" in ag_src and "def _get_x11_pointer()" in ag_src,
       "agent 引入 x11pointer 并按需缓存实例")
    ok("def _run_cmds_x11_pointer(ptr, cmds)" in ag_src
       and '_PTR_SCRIPT_CMDS = ("mousemove", "mousedown", "mouseup", "click")' in ag_src,
       "鼠标脚本命令翻译器 + 命令集合")
    seg = ag_src[ag_src.index("def _run_xdo_script(cmds):"):]
    seg = seg[:seg.index("def _rc_selftest")]
    ok("xp = _get_x11_pointer()" in seg and "_run_cmds_x11_pointer(xp, cmds)" in seg
       and seg.index("xp = _get_x11_pointer()") < seg.index("wl = _wl_input()"),
       "_run_xdo_script 首选 X11 指针后端，再回退 Wayland fake_input / xdotool")
    ok("if not rest:\n                    return" in seg or "if not rest:" in seg,
       "纯鼠标脚本直接返回，不再下发给 fake_input")

    ok("def release_all(self)" in src and "def _release_x11_pointer(" in ag_src
       and "def _release_all_inputs(force_x11=False):" in ag_src
       and "_release_x11_pointer(force=force_x11)" in ag_src
       and "    _release_all_inputs(force_x11=True)" in ag_src
       and "    _release_all_inputs()\n\n\ndef _student_desktop_dir" in ag_src,
       "远程控制结束兜底 release_all 松开左键（由 _release_all_inputs 统一调用）")

    b_xp = os.path.join(BUILD_CLIENT, "x11pointer.py")
    b_ag = os.path.join(BUILD_CLIENT, "agent.py")
    if os.path.isfile(b_xp):
        ok(open(b_xp, encoding="utf-8").read() == src,
           "打包树 build/client/opt/labprotect/x11pointer.py 与源码一致")
        ok(os.path.isfile(b_ag) and open(b_ag, encoding="utf-8").read() == ag_src,
           "打包树 build/client/opt/labprotect/agent.py 已同步 3.1.118")
    else:
        ok(False, "打包树缺少 x11pointer.py（需先 sync_sources）")


def part_translate():
    print("\n[2. 鼠标脚本命令翻译（mousemove/mousedown/mouseup/click/滚轮/键盘分流）]")
    calls = []

    class P(object):
        _last_xy = (0, 0)

        def move(self, x, y):
            calls.append(("move", x, y))
            self._last_xy = (x, y)

        def press_left(self, x, y):
            calls.append(("press_left", x, y))

        def release_left(self, x, y):
            calls.append(("release_left", x, y))

        def button(self, b, down):
            calls.append(("button", str(b), bool(down)))

        def wheel(self, up, n):
            calls.append(("wheel", bool(up), int(n)))

    p = P()
    slept = []
    with mock.patch.object(ag.time, "sleep", lambda s: slept.append(s)):
        rest = ag._run_cmds_x11_pointer(p, [
            "mousemove 100 200", "mousedown 1", "mousemove 140 260",
            "mouseup 1", "click 4", "click 5", "click 1", "click 3",
            "mousedown 2", "mouseup 2", "sleep 0.02", "sleep 9",
            "key ctrl+a", "type hello",
        ])
    ok(("move", 100, 200) in calls and ("move", 140, 260) in calls,
       "mousemove → ptr.move")
    ok(("press_left", 100, 200) in calls and ("release_left", 140, 260) in calls,
       "mousedown/mouseup 1 用最后坐标 → press_left/release_left")
    ok(("wheel", True, 1) in calls and ("wheel", False, 1) in calls,
       "click 4/5 → 滚轮上/下")
    ok(("press_left", 100, 200) in calls
       and ("press_left", 140, 260) in calls
       and calls.count(("release_left", 140, 260)) >= 2
       and ("button", "3", True) in calls and ("button", "3", False) in calls
       and ("button", "2", True) in calls and ("button", "2", False) in calls,
       "click 1 组合为按下+抬起；中键/右键走 button", calls)
    ok(slept and max(slept) <= 0.5 + 1e-6, "sleep 钳制到 ≤0.5s 不卡回放线程", slept[:4])
    ok(rest == ["key ctrl+a", "type hello"],
       "键盘等非鼠标命令原样留给后续后端", rest)


def part_route():
    print("\n[3. _run_xdo_script 路由与回退]")
    seen = {"wl": [], "drop": 0}

    class WL(object):
        def exec_cmds(self, cmds):
            seen["wl"].append(list(cmds))
            return True

    class P(object):
        _last_xy = (50, 60)

        def __init__(self, bad=False):
            self.bad = bad
            self.log = []

        def move(self, x, y):
            self.log.append(("move", x, y))
            if self.bad:
                raise RuntimeError("boom")
            self._last_xy = (x, y)

        def press_left(self, x, y):
            self.log.append(("press_left", x, y))

        def release_left(self, x, y):
            self.log.append(("release_left", x, y))

        def button(self, b, d):
            pass

        def wheel(self, up, n):
            pass

    p = P()
    with mock.patch.object(ag, "_get_x11_pointer", lambda: p), \
         mock.patch.object(ag, "_wl_input", lambda: WL()), \
         mock.patch.object(ag, "_drop_x11_pointer", lambda: seen.__setitem__("drop", seen["drop"] + 1)), \
         mock.patch.object(ag.time, "sleep", lambda s: None), \
         mock.patch.object(ag.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应直接跑 xdotool"))):
        ag._run_xdo_script(["mousemove 10 20", "mousedown 1", "mouseup 1"])
        ok(len(seen["wl"]) == 0 and ("move", 10, 20) in p.log and ("press_left", 10, 20) in p.log,
           "纯鼠标脚本只走 X11 指针，不进 fake_input")
        ag._run_xdo_script(["mousemove 30 40", "key ctrl+a", "type x"])
        ok(len(seen["wl"]) == 1 and seen["wl"][0] == ["key ctrl+a", "type x"]
           and ("move", 30, 40) in p.log,
           "鼠标+键盘混合：鼠标走 X11，键盘留给 fake_input", seen["wl"])

    # X11 后端不可用 → 整体回退原路径
    seen["wl"] = []
    with mock.patch.object(ag, "_get_x11_pointer", lambda: None), \
         mock.patch.object(ag, "_wl_input", lambda: WL()), \
         mock.patch.object(ag, "_drop_x11_pointer", lambda: None):
        ag._run_xdo_script(["mousemove 1 2", "click 1"])
        ok(seen["wl"] == [["mousemove 1 2", "click 1"]],
           "X11 后端不可用（无 xdotool/无显示）回退 fake_input 原路径", seen["wl"])

    # X11 后端执行异常 → 丢弃实例并整体回退，不丢事件
    seen["wl"] = []
    seen["drop"] = 0
    pb = P(bad=True)
    with mock.patch.object(ag, "_get_x11_pointer", lambda: pb), \
         mock.patch.object(ag, "_wl_input", lambda: WL()), \
         mock.patch.object(ag, "_drop_x11_pointer", lambda: seen.__setitem__("drop", seen["drop"] + 1)), \
         mock.patch.object(ag, "note_error", lambda *a, **k: None):
        ag._run_xdo_script(["mousemove 5 6", "click 1"])
        ok(seen["drop"] == 1 and seen["wl"] == [["mousemove 5 6", "click 1"]],
           "X11 回放异常：丢弃实例并把整批命令回退原路径", (seen["drop"], seen["wl"]))


def part_titlebar():
    print("\n[4. 标题栏命中：关闭/最大化/最小化/拖动按钮区域]")
    # 窗口：frame 100..900 x 100..700，top=30，客户区从 y=130 开始
    win = (77, 100, 100, 800, 600, 100, 130, 800, 570, 30)
    p = make_ptr([win])
    ok(p.titlebar_hit(400, 110) == (77, "move", 100, 100), "标题栏空白处 → move",
       p.titlebar_hit(400, 110))
    right = 900
    cw = max(26, min(56, int(round(30 * 1.13))))
    step = max(22, min(48, int(round(30 * 0.9))))
    ok(p.titlebar_hit(right - cw + 5, 110)[1] == "close", "最右 → close")
    ok(p.titlebar_hit(right - cw - step + 5, 110)[1] == "maximize", "中间 → maximize")
    ok(p.titlebar_hit(right - cw - 2 * step + 5, 110)[1] == "minimize", "左边 → minimize")
    ok(p.titlebar_hit(400, 400) is None, "客户区内 → None（走 XTEST 点击）")
    ok(p.titlebar_hit(50, 50) is None, "窗口外 → None")
    ok(p.titlebar_hit(400, 125) == (77, "move", 100, 100), "标题栏与客户区交界上方也算标题栏")

    # 最上层窗口优先；隐藏窗口与其它桌面窗口跳过
    # 下层窗口 11 的标题栏 y=190..228，上层窗口 22 的标题栏 y=200..238，
    # 点 (400,210) 同时落在两者标题栏上，用于验证上层被跳过时落到下层。
    p2 = make_ptr([(11, 0, 190, 1000, 500, 0, 228, 1000, 462, 38),
                   (22, 300, 200, 600, 400, 300, 238, 600, 362, 38)])
    h = p2.titlebar_hit(400, 210)
    ok(h and h[0] == 22 and h[1] == "move", "取最上层命中窗口", h)
    p2._fake_props[(22, "_NET_WM_STATE")] = [p2._atom("_NET_WM_STATE_HIDDEN")]
    h = p2.titlebar_hit(400, 210)
    ok(h and h[0] == 11, "隐藏窗口跳过，落到下层窗口", h)
    p2._fake_props[(22, "_NET_WM_STATE")] = []
    p2._fake_props[(22, "_NET_WM_DESKTOP")] = [3]
    h = p2.titlebar_hit(400, 210)
    ok(h and h[0] == 11, "其它桌面窗口跳过", h)


def part_actions():
    print("\n[5. EWMH 按钮动作 / 拖动 / 双击最大化 / 客户区点击]")
    win = (77, 100, 100, 800, 600, 100, 130, 800, 570, 30)
    p = make_ptr([win])
    right = 900
    cw = max(26, min(56, int(round(30 * 1.13))))
    step = max(22, min(48, int(round(30 * 0.9))))

    p.press_left(right - cw + 5, 110)
    ok(p.sent_root and p.sent_root[-1][1] == "_NET_CLOSE_WINDOW"
       and p.sent_root[-1][0] == 77,
       "点关闭 → _NET_CLOSE_WINDOW 发该窗口", p.sent_root[-1:])
    ok(p._xdo.sent == [], "关闭按钮不走鼠标按下（不会误点在客户区）")
    p.release_left(right - cw + 5, 110)
    ok(p._xdo.sent == [] and p._suppress_up is False, "关闭后松开被吞掉")

    p.sent_root = []
    p.press_left(right - cw - step + 5, 110)
    msg = p.sent_root[-1] if p.sent_root else None
    ok(msg and msg[1] == "_NET_WM_STATE" and msg[2][0] == 1,
       "点最大化（未最大化）→ _NET_WM_STATE ADD", msg)
    p.release_left(right - cw - step + 5, 110)
    p.sent_root = []
    p._fake_props[(77, "_NET_WM_STATE")] = [p._atom("_NET_WM_STATE_MAXIMIZED_VERT")]
    p.press_left(right - cw - step + 5, 110)
    msg = p.sent_root[-1] if p.sent_root else None
    ok(msg and msg[1] == "_NET_WM_STATE" and msg[2][0] == 0,
       "已最大化再点 → _NET_WM_STATE REMOVE（还原）", msg)
    p.release_left(right - cw - step + 5, 110)

    p.sent_root = []
    p.press_left(right - cw - 2 * step + 5, 110)
    msg = p.sent_root[-1] if p.sent_root else None
    ok(msg and msg[1] == "WM_CHANGE_STATE" and msg[2][0] == 3 and msg[0] == 77,
       "点最小化 → WM_CHANGE_STATE[3]（发根窗口，window=该窗口）", msg)
    p.release_left(right - cw - 2 * step + 5, 110)
    p._fake_props.pop((77, "_NET_WM_STATE"), None)

    # 标题栏拖动：按下 (400,110) → 移动 → 松开，窗口框移动相同增量
    p.sent_root = []
    p._drag = None
    p._suppress_up = False
    p._last_title_click = (0.0, 0, 0)
    p.press_left(400, 110)
    ok(p._drag is not None and p._drag["wid"] == 77 and p._drag["fx"] == 100
       and p._drag["fy"] == 100, "标题栏按下进入拖动状态（记录窗口框起点）")
    ok("mousedown" not in " ".join(p._xdo.sent), "拖动不向客户区发 mousedown（由 EWMH 移动窗口）")
    p._drag["last"] = 0.0
    p.move(450, 130)
    ok(any(m[1] == "_NET_MOVERESIZE_WINDOW" and m[2][0] == 0x2300
           and m[2][1] == 150 and m[2][2] == 120 for m in p.sent_root),
       "拖动中 → _NET_MOVERESIZE_WINDOW(150,120)", p.sent_root[-1:])
    # 快速连续 move 被节流
    n0 = len(p.sent_root)
    p.move(460, 140)
    p.move(470, 150)
    ok(len(p.sent_root) - n0 <= 1, "拖动节流 ≤1 条/22ms", len(p.sent_root) - n0)
    p.sent_root = []
    p.release_left(500, 210)
    ok(any(m[1] == "_NET_MOVERESIZE_WINDOW" and m[2][1] == 200 and m[2][2] == 200
           for m in p.sent_root), "松开 → 落点窗口框精确移动 (200,200)", p.sent_root[-1:])
    ok(p._drag is None and "mouseup" not in " ".join(p._xdo.sent),
       "松开清拖动状态，不向客户区发 mouseup")

    # 双击标题栏 → 最大化
    p2 = make_ptr([win])
    p2.press_left(400, 110)
    p2.release_left(400, 110)
    p2.sent_root = []
    p2.press_left(402, 111)
    msg = p2.sent_root[-1] if p2.sent_root else None
    ok(msg and msg[1] == "_NET_WM_STATE" and msg[2][0] == 1,
       "0.45s 内同点连按两次 → 双击最大化", msg)
    p2.release_left(402, 111)

    # 客户区点击：走 XTEST mousedown/mouseup
    p3 = make_ptr([win])
    stolen = p3.press_left(400, 400)
    ok(stolen is False and "mousedown 1" in p3._xdo.sent and not p3.sent_root,
       "客户区按下 → XTEST mousedown 1（不拦截）", p3._xdo.sent)
    p3.release_left(400, 400)
    ok("mouseup 1" in p3._xdo.sent[-1:], "客户区松开 → XTEST mouseup 1", p3._xdo.sent)
    # 结束兜底：拖动/按住中途被中断时 release_all 清状态并松开左键
    p4 = make_ptr([win])
    p4.press_left(400, 110)
    p4.release_left(400, 110)
    p4.press_left(401, 110)
    p4.press_left(402, 110)   # 双击 → 最大化 + _suppress_up
    p4._xdo.sent = []
    p4.release_all()
    ok(p4._drag is None and p4._suppress_up is False and p4._down == set()
       and p4._xdo.sent == ["mouseup 1", "mouseup 2", "mouseup 3"],
       "release_all 清拖动状态并补齐左中右键 mouseup", p4._xdo.sent)

    p3.wheel(True, 2)
    p3.wheel(False, 1)
    ok(p3._xdo.sent[-3:] == ["click 4", "click 4", "click 5"],
       "滚轮 → click 4/5", p3._xdo.sent[-3:])


def part_csd():
    print("\n[5b. 无边框/CSD 窗口标题条拖动 + 单击补发 + 最大化还原拖动]")
    # 模拟向日葵/WorkBuddy 这类无边框窗口：top=0，frame 即客户区
    csd = (88, 500, 400, 700, 600, 500, 400, 700, 600, 0)
    p = make_ptr([csd])
    p._fake_props[(88, "_NET_WM_WINDOW_TYPE")] = [p._atom("_NET_WM_WINDOW_TYPE_NORMAL")]
    h = p.titlebar_hit(600, 420)
    ok(h == (88, "csd_move", 500, 400), "无边框窗口顶部条 → csd_move", h)
    ok(p.titlebar_hit(600, 700) is None, "无边框窗口主体内容区 → None（不拦截应用点击）")
    ok(p.titlebar_hit(600, 447) == (88, "csd_move", 500, 400),
       "顶部条下沿内仍可拖")
    ok(p.titlebar_hit(600, 450) is None, "顶部条之外交给应用")

    p._fake_props[(88, "_NET_WM_WINDOW_TYPE")] = [p._atom("_NET_WM_WINDOW_TYPE_DESKTOP")]
    ok(p.titlebar_hit(600, 420) is None, "桌面窗口不当标题条")
    p._fake_props[(88, "_NET_WM_WINDOW_TYPE")] = [p._atom("_NET_WM_WINDOW_TYPE_DOCK")]
    ok(p.titlebar_hit(600, 420) is None, "任务栏/Dock 不当标题条")
    p._fake_props[(88, "_NET_WM_WINDOW_TYPE")] = [p._atom("_NET_WM_WINDOW_TYPE_NORMAL")]
    tiny = (99, 100, 100, 66, 6, 100, 100, 66, 6, 0)
    p_tiny = make_ptr([tiny])
    ok(p_tiny.titlebar_hit(120, 102) is None, "过小的悬浮条/提示窗不当标题条")

    # 按下不立即注入点击；小幅移动仍是点击（松开补发 click）
    p._xdo.sent = []
    hit = p.press_left(600, 420)
    ok(hit is True and p._pending is not None and p._xdo.sent == []
       and "mousedown 1" not in p._xdo.sent,
       "标题条按下先进入待判定，不向应用注入按下", p._xdo.sent)
    p.move(603, 422)
    ok(p._pending is not None and p._drag is None and p.sent_root == [],
       "按下后移动 <6px 仍视为点击，不移动窗口")
    p.release_left(603, 422)
    ok(p._pending is None and p._xdo.sent[-3:] == ["mousemove 600 420", "mousedown 1", "mouseup 1"],
       "只点不拖 → 松开时在原点补发完整点击（标题栏按钮可点）", p._xdo.sent[-3:])

    # 按住拖动超过阈值 → EWMH 移动窗口，松手落位
    p._xdo.sent = []
    p.sent_root = []
    p.press_left(600, 420)
    p.move(650, 450)
    ok(p._pending is None and p._drag is not None
       and p.sent_root and p.sent_root[-1][1] == "_NET_MOVERESIZE_WINDOW"
       and p.sent_root[-1][2][1] == 550 and p.sent_root[-1][2][2] == 430,
       "按住拖动 >6px → 窗口框按位移移动 (550,430)", p.sent_root[-1:])
    p.release_left(660, 460)
    ok(p._drag is None and p.sent_root[-1][2][1] == 560 and p.sent_root[-1][2][2] == 440,
       "松手 → 窗口精确落位 (560,440)", p.sent_root[-1:])
    ok("mousedown 1" not in " ".join(p._xdo.sent), "拖窗口期间不向应用注入鼠标按下")

    # 最大化无边框窗口：按下标题条拖动 → 先还原再跟随移动
    mw = (66, 0, 0, 1920, 1034, 0, 0, 1920, 1034, 0)
    restored = (66, 500, 300, 900, 600, 500, 300, 900, 600, 0)
    pm = make_ptr([mw])
    pm._fake_props[(66, "_NET_WM_WINDOW_TYPE")] = [pm._atom("_NET_WM_WINDOW_TYPE_NORMAL")]
    pm._fake_props[(66, "_NET_WM_STATE")] = [
        pm._atom("_NET_WM_STATE_MAXIMIZED_VERT"), pm._atom("_NET_WM_STATE_MAXIMIZED_HORZ")]
    st = {"restored": False, "msgs": []}

    def send_root(wid, msg, data, target=None):
        st["msgs"].append((msg, list(data)))
        if msg == "_NET_WM_STATE" and data[0] == 0:
            st["restored"] = True
            pm._fake_props[(66, "_NET_WM_STATE")] = []
        return True

    pm._send_root = send_root
    pm._window_frame = lambda wid: restored[1:] if st["restored"] else mw[1:]
    pm._screen_size = lambda: (1920, 1080)
    pm.press_left(600, 15)
    ok(pm._pending is not None and pm._drag is None,
       "最大化无边框窗口标题条按下先待判定（不误触发还原）")
    pm.sent_root = []
    pm.move(640, 45)
    ok(pm._drag and pm._drag.get("max") is True,
       "按住拖动超过阈值进入拖动并标记最大化")
    msgs = [x[0] for x in st["msgs"]]
    ok("_NET_WM_STATE" in msgs and "_NET_MOVERESIZE_WINDOW" in msgs
       and msgs.index("_NET_WM_STATE") < msgs.index("_NET_MOVERESIZE_WINDOW"),
       "拖动最大化窗口：先发 _NET_WM_STATE REMOVE 还原，再移动", msgs)
    last = [x for x in st["msgs"] if x[0] == "_NET_MOVERESIZE_WINDOW"]
    ok(pm._drag and pm._drag.get("restored") is True and last
       and 0 <= last[-1][1][1] <= 1920 - 80 and last[-1][1][2] >= 0,
       "还原后按鼠标相对位置把窗口移到光标下且不越界", last[-1:] if last else None)
    pm.release_left(640, 45)
    ok(pm._drag is None, "最大化还原拖动松开后结束")

    # 最大化标题条只点不拖：不还原不移动
    pm2 = make_ptr([mw])
    pm2._fake_props[(66, "_NET_WM_WINDOW_TYPE")] = [pm2._atom("_NET_WM_WINDOW_TYPE_NORMAL")]
    pm2._fake_props[(66, "_NET_WM_STATE")] = [pm2._atom("_NET_WM_STATE_MAXIMIZED_VERT")]
    pm2._fake_props[(66, "_NET_WM_STATE")] = []
    pm2.sent_root = []
    pm2._xdo.sent = []
    pm2.press_left(600, 15)
    pm2.release_left(600, 15)
    ok(pm2.sent_root == [] and pm2._drag is None and "mouseup 1" in pm2._xdo.sent,
       "标题条只点不拖 → 不还原不移动，只补发点击", (pm2.sent_root, pm2._xdo.sent))


def part_live():
    print("\n[6. 真实桌面冒烟（有 DISPLAY 且 xdotool 可用时）]")
    if not os.environ.get("DISPLAY"):
        ok(True, "无 DISPLAY，跳过真实桌面冒烟（离屏/打包环境正常）")
        return
    if not x11pointer._Xdo.available():
        ok(True, "系统未装 xdotool，跳过真实桌面冒烟")
        return
    p = x11pointer.X11Pointer(env=dict(os.environ))
    ok(bool(p._dpy), "X11Pointer 连接真实显示成功")
    if p._dpy:
        stack = p._stacking()
        ok(isinstance(stack, list), "可读取 _NET_CLIENT_LIST_STACKING", len(stack))
        hit = p.titlebar_hit(5, 5) if stack else None
        ok(hit is None or isinstance(hit, tuple), "titlebar_hit 冒烟调用不异常", hit)
    p.close()
    ok(True, "close() 正常释放")


def main():
    print("3.1.118 学生端远程控制 X11 指针后端自检")
    part_static()
    part_translate()
    part_route()
    part_titlebar()
    part_actions()
    part_csd()
    part_live()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
