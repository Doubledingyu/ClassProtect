#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.101 自检：探测「键鼠设备被其它程序独占（EVIOCGRAB）」并直接提示。

背景：3.1.99 截图里采集服务已经识别到键盘/鼠标（设备打开成功、名字正常），
「已同步事件」却一直是 0。Linux evdev 允许很多进程同时打开同一设备读事件，
**除非某个进程用 EVIOCGRAB 把设备独占（grab）了** —— 这时其它读者（包括我们
的采集服务）的 fd 永远 select 不到数据，表现为 0 事件，而桌面本身照常能用
（ukui-input-gather / monitorkeybus / ptsmain 等都是 root 常驻服务，谁做了独占
从外部看不出来，fuser 只能看到“打开了”）。

判别方法（不需要 root、不需要猜）：自己尝试 EVIOCGRAB 一下——
  - 成功：说明当前没有独占 → 立刻放开（EVIOCGRAB 0）；
  - EBUSY：说明别的程序正独占它（共用的那种情况是能抓到的）。

3.1.101 改动：
  - inputcapd.probe_grab(fd)：打开设备时探测，结果记在 dev.grab（free/busy/err:…），
    随握手 devs 列表的 "g" 字段和管理端提示展示；journal 日志标「（被其它程序独占Grab）」。
  - manager SyncPanel：0 事件时若发现设备 grab=busy，直接提示
    「⚠ 键鼠设备被其它程序独占（Grab）：…——采集服务读不到事件。请用 sudo fuser -v … 查占用者
     并停掉它（可先试 sudo systemctl stop ukui-input-gather）」
"""
import os
import sys
import json
import time
import socket
import errno
import tempfile
import subprocess
import importlib.util

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
sys.path.insert(0, MGR)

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


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def part_static():
    print("\n[1. 静态检查]")
    cap = open(os.path.join(MGR, "inputcapd.py"), encoding="utf-8").read()
    mgr = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    ok("_EVIOCGRAB" in cap and "def probe_grab" in cap,
       "inputcapd 定义 EVIOCGRAB 与 probe_grab 探测函数")
    ok('"g": getattr(d, "grab"' in cap, "握手 devs 列表带上 g（grab 探测结果）")
    ok("probe_grab(fd)" in cap, "打开设备时执行 grab 探测")
    ok("独占（Grab）" in mgr and "ukui-input-gather" in mgr,
       "manager 0 事件提示含「被其它程序独占（Grab）」及排查建议")


def part_probe_unit():
    print("\n[2. probe_grab 单元：EBUSY→busy，成功→free 并放开，非 evdev→err]")
    cap = _load("cap101", os.path.join(MGR, "inputcapd.py"))
    orig = cap.fcntl.ioctl
    calls = []
    try:
        # EBUSY
        def _busy(fd, req, arg=0, *a, **k):
            calls.append((req, arg))
            raise OSError(errno.EBUSY, "Device or resource busy")
        cap.fcntl.ioctl = _busy
        ok(cap.probe_grab(0) == "busy", "EVIOCGRAB 返回 EBUSY → busy（有程序独占）")

        # free
        calls.clear()
        def _free(fd, req, arg=0, *a, **k):
            calls.append((req, arg))
            return 0
        cap.fcntl.ioctl = _free
        r = cap.probe_grab(0)
        ok(r == "free" and len(calls) == 2 and calls[0][1] == 1 and calls[1][1] == 0,
           "grab 成功后立刻 ungrab（两次调用 1→0）", (r, calls))
        ok(calls[0][0] == 0x40044590, "请求码是 EVIOCGRAB(0x40044590)", hex(calls[0][0]))

        # 其它错误
        def _enotty(fd, req, arg=0, *a, **k):
            raise OSError(errno.ENOTTY, "Inappropriate ioctl for device")
        cap.fcntl.ioctl = _enotty
        r = cap.probe_grab(0)
        ok(r.startswith("err:"), "非 evdev 设备返回 err:… 不抛异常", r)

        # 抓到了但 ungrab 失败：必须报 err:ungrab（调用方会 close fd，内核随 fd 关闭释放 grab）
        def _ungrab_fail(fd, req, arg=0, *a, **k):
            if arg == 1:
                return 0
            raise OSError(errno.EINVAL, "Invalid argument")
        cap.fcntl.ioctl = _ungrab_fail
        r = cap.probe_grab(0)
        ok(r.startswith("err:ungrab:"), "grab 后 ungrab 失败 → err:ungrab（不会默默留着独占）", r)
    finally:
        cap.fcntl.ioctl = orig

    # 真实 /dev/null 上调用不应崩
    try:
        fd = os.open("/dev/null", os.O_RDONLY)
        try:
            r = cap.probe_grab(fd)
        finally:
            os.close(fd)
        ok(isinstance(r, str) and r != "", "真实文件描述符上 probe_grab 不抛异常", r)
    except Exception as e:
        ok(False, "真实文件描述符上 probe_grab 不抛异常", e)


def part_daemon_handshake(tmp):
    print("\n[3. 端到端：握手 devs 带 g 字段]")
    dev = os.path.join(tmp, "event9")
    os.mkfifo(dev)
    sock = os.path.join(tmp, "cap.sock")
    env = dict(os.environ, LABPROTECT_INPUTCAP_SOCK=sock, LABPROTECT_INPUTCAP_DEVDIR=tmp,
               LABPROTECT_INPUTCAP_DEVS="event9:mouse", LABPROTECT_INPUTCAP_SCREEN="1920x1080")
    p = subprocess.Popen(["/usr/bin/python3", os.path.join(MGR, "inputcapd.py")],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(30):
            if os.path.exists(sock):
                break
            time.sleep(0.1)
        time.sleep(0.2)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect(sock)
        buf = b""
        while b"\n" not in buf:
            buf += s.recv(4096)
        hs = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
        devs = hs.get("devs") or []
        ok(len(devs) == 1 and "g" in devs[0],
           "握手 devs 里每台设备带 g（grab 探测结果）", devs[:1])
        ok(devs and devs[0].get("g") != "busy",
           "FIFO 模拟设备不是 busy（不是 evdev → g 为 err/free）", devs[0].get("g") if devs else None)
        s.close()
    finally:
        p.terminate()
        try:
            p.communicate(timeout=2)
        except Exception:
            p.kill()


def main():
    part_static()
    part_probe_unit()
    part_daemon_handshake(tempfile.mkdtemp(prefix="lp_grab101_"))
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
