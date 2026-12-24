#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.92 键鼠同步定位修复自检：
  1. 教师端采集服务在模拟指针到达屏幕边缘/任意位置时仍继续发 move 信号；
  2. 管理端采集器用 XQueryPointer 读取教师机真实光标坐标覆盖鼠标事件
     （Wayland 下不再用屏幕中心+相对位移的模拟坐标，学生机光标/点击位置与教师机一致）；
  3. 真实 X 显示可用时验证 XPointer 能读到合法屏幕尺寸与坐标（无显示环境自动跳过）。
"""
import importlib.util
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
sys.path.insert(0, BUILD_MGR)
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


def main():
    import inputsync as ins
    cap = _load("inputcapd_t92", os.path.join(BUILD_MGR, "inputcapd.py"))

    print("== 1. 采集服务：模拟指针在边缘也持续发移动信号 ==")
    ptr = cap.Pointer(100, 100)
    ptr.x, ptr.y = 99, 50
    m = cap.Device("m", "mouse", "mouse", -1)
    evs = []
    evs += cap.translate_event(m, cap.EV_REL, cap.REL_X, 8, ptr)
    evs += cap.translate_event(m, cap.EV_REL, cap.REL_Y, 0, ptr)
    evs += cap.translate_event(m, cap.EV_SYN, cap.SYN_REPORT, 0, ptr)
    ok(any(e.get("t") == "move" for e in evs),
       "模拟指针到右边缘后继续发 move（不再丢移动事件）", evs)

    print("== 2. 管理端：用教师机真实光标坐标覆盖鼠标事件 ==")
    class FakeXP(object):
        def __init__(self, xy):
            self.xy = xy
            self.calls = 0

        def pos(self):
            self.calls += 1
            return self.xy

    ic = ins.InputCapture(lambda batch: None)
    ic.xptr = FakeXP((1500, 900))
    ev = ic._apply_real_pointer({"t": "move", "x": 960, "y": 540})
    ok((ev["x"], ev["y"]) == (1500, 900),
       "move 事件坐标被真实光标位置覆盖（不再从屏幕中心推算）", (ev["x"], ev["y"]))
    ev2 = ic._apply_real_pointer({"t": "mdown", "btn": "1", "x": 10, "y": 10})
    ok((ev2["x"], ev2["y"]) == (1500, 900),
       "点击按下位置与真实光标一致（点哪点哪）", (ev2["x"], ev2["y"]))
    ev3 = ic._apply_real_pointer({"t": "mup", "btn": "1", "x": 10, "y": 10})
    ok((ev3["x"], ev3["y"]) == (1500, 900), "抬起事件同样带真实坐标")
    evk = ic._apply_real_pointer({"t": "keydown", "key": "a"})
    ok("x" not in evk, "键盘事件不受光标逻辑影响", evk)
    ic.xptr = FakeXP(None)
    ev4 = ic._apply_real_pointer({"t": "move", "x": 321, "y": 123})
    ok((ev4["x"], ev4["y"]) == (321, 123),
       "XQueryPointer 暂时不可用时保留原坐标（不崩、不丢事件）", (ev4["x"], ev4["y"]))

    print("== 3. 真实 X 显示可用时：XPointer 读到合法屏幕/坐标 ==")
    if os.environ.get("DISPLAY"):
        xp = ins._XPointer()
        try:
            opened = xp.open()
            pos = xp.pos() if opened else None
            if opened and pos is not None:
                ok(xp.w > 0 and xp.h > 0 and 0 <= pos[0] <= xp.w and 0 <= pos[1] <= xp.h,
                   "XPointer 打开 X 显示并读到合法屏幕尺寸与当前光标坐标",
                   (xp.w, xp.h, pos))
            else:
                print("  [SKIP] 当前 DISPLAY=%s 无法连接 X 服务器（离屏环境）" % os.environ.get("DISPLAY"))
        finally:
            xp.close()
    else:
        print("  [SKIP] 无 DISPLAY 环境（离屏环境）")

    src = open(os.path.join(BUILD_MGR, "inputsync.py"), encoding="utf-8").read()
    ok("XQueryPointer" in src and "_apply_real_pointer" in src
       and "self.xptr.pos()" in src,
       "采集器已接入 XQueryPointer 真实坐标读取")
    src_cap = open(os.path.join(BUILD_MGR, "inputcapd.py"), encoding="utf-8").read()
    ok("pointer.move_by(dev.rel_dx, dev.rel_dy)\n                out.append" in src_cap,
       "采集服务不再因模拟坐标没变化而丢弃 move")

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
