#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.102 自检：设备被其它服务独占时「自动临时停掉、断开自动恢复」——客户不用敲 sudo。

3.1.101 证实要在现场手动 `sudo systemctl stop ukui-input-gather` 才可能放开设备，
对客户来说太费事。3.1.102 由 root 采集服务自动完成：
  - 管理端「开始键鼠同步」→ 连上采集服务 → 采集服务重新探测设备 grab 状态；
  - 若 busy：按 GRAB_SUSPECT_UNITS 顺序（ukui-input-gather、com.monitorkey、ppts）
    临时 systemctl stop 正在运行的可疑服务，每停一个再探测一次；一旦设备变成不独占就停手；
  - 若全停了设备仍被独占（不是这些服务干的）→ 把刚停的重新 start 恢复原状，不瞎改系统；
  - 停掉的服务记在 self.suspended 并写 /run/labprotect/inputcapd.suspended（防采集服务
    崩溃后遗留）；管理端断开/同步结束/采集服务退出时自动 systemctl start 恢复；
  - 采集服务启动时若发现遗留文件，先把相应服务恢复再干活。

自检：
  1. 静态：suspect 列表/调用点齐全。
  2. 不忙时：不碰 systemctl。
  3. busy 且停掉 ukui-input-gather 后放开：记 suspended、写文件、日志；
     _restore_grabbers 会 start 回来并清文件。
  4. busy 但停谁都没用：尝试完把停的重新 start（恢复原状），返回 False，suspended 为空。
  5. 遗留文件恢复：启动时 start 并删文件。
  6. 端到端：FIFO 假设备握手仍正常（不误停服务）。
"""
import os
import sys
import json
import time
import socket
import tempfile
import subprocess
import types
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


def _mk_daemon(cap, tmp):
    return cap.InputCapDaemon(sock_path=os.path.join(tmp, "cap.sock"),
                              dev_dir=tmp, uidfile=os.path.join(tmp, "uid"),
                              fake_devs="", screen=(1920, 1080))


def _fake_dev(path, grab):
    return types.SimpleNamespace(path=path, name="X", kind="mouse", fd=-1, grab=grab)


def part_static():
    print("\n[1. 静态检查]")
    src = open(os.path.join(MGR, "inputcapd.py"), encoding="utf-8").read()
    ok("GRAB_SUSPECT_UNITS" in src and '"ukui-input-gather"' in src,
       "定义了 GRAB_SUSPECT_UNITS（ukui-input-gather 等可疑独占服务）")
    i = src.index("def _accept(self):")
    seg = src[i:i + 1400]
    ok("_release_grabbers" in seg, "客户端连上（开始同步）时自动 release 独占服务")
    i2 = src.index("def _drop_client")
    ok("_restore_grabbers" in src[i2:i2 + 900], "客户端断开（同步结束）时自动恢复服务")
    ok("_restore_orphan_suspensions" in src and "def _restore_orphan_suspensions" in src,
       "启动时恢复上次遗留的停服务")
    ok("_recheck_grabs" in src and "probe_grab(d.fd)" in src, "连上时重新探测设备 grab 状态")


def part_not_busy(tmp):
    print("\n[2. 设备没被独占：不碰任何系统服务]")
    cap = _load("cap102a", os.path.join(MGR, "inputcapd.py"))
    d = _mk_daemon(cap, tmp)
    d.devs = {"/dev/input/event5": _fake_dev("/dev/input/event5", "free")}
    calls = []
    d._systemctl = lambda a, u: calls.append((a, u)) or True
    d._is_active = lambda u: True
    ok(d._release_grabbers() is True, "没 busy 时直接返回 True")
    ok(calls == [], "没 busy 时不执行任何 systemctl", calls)


def part_busy_fixed(tmp):
    print("\n[3. 设备被独占：停掉 ukui-input-gather 后放开 → 断开恢复]")
    cap = _load("cap102b", os.path.join(MGR, "inputcapd.py"))
    d = _mk_daemon(cap, tmp)
    dev = _fake_dev("/dev/input/event5", "busy")
    d.devs = {"/dev/input/event5": dev}
    calls = []

    def fake_sysctl(action, unit):
        calls.append((action, unit))
        if action == "stop" and unit == "ukui-input-gather":
            dev.grab = "free"          # 模拟：停掉后设备放开
        return True
    d._systemctl = fake_sysctl
    d._is_active = lambda u: True
    d._recheck_grabs = lambda: None

    r = d._release_grabbers()
    ok(r is True and d.suspended == ["ukui-input-gather"],
       "停掉 ukui-input-gather 后放开并记 suspended", (r, d.suspended))
    ok(("stop", "ukui-input-gather") in calls, "执行了 systemctl stop ukui-input-gather", calls)
    sf = d._suspended_file()
    ok(os.path.isfile(sf) and json.load(open(sf)) == ["ukui-input-gather"],
       "遗留文件已写入（防采集服务崩溃后没恢复）", sf)

    calls.clear()
    d._restore_grabbers()
    ok(d.suspended == [] and ("start", "ukui-input-gather") in calls,
       "断开时 systemctl start 恢复被停服务", calls)
    ok(not os.path.exists(sf), "恢复后遗留文件删除")


def part_busy_unfixed(tmp):
    print("\n[4. 停谁都没放开：把停掉的服务恢复原状，不瞎改系统]")
    cap = _load("cap102c", os.path.join(MGR, "inputcapd.py"))
    d = _mk_daemon(cap, tmp)
    dev = _fake_dev("/dev/input/event5", "busy")
    d.devs = {"/dev/input/event5": dev}
    calls = []
    d._systemctl = lambda a, u: calls.append((a, u)) or True
    d._is_active = lambda u: True
    d._recheck_grabs = lambda: None     # 保持 busy：不是这些服务干的

    r = d._release_grabbers()
    stops = [u for a, u in calls if a == "stop"]
    starts = [u for a, u in calls if a == "start"]
    ok(r is False, "放了也不开时返回 False")
    ok(len(stops) == 3 and set(stops) == set(cap.GRAB_SUSPECT_UNITS),
       "依次尝试了全部可疑服务", stops)
    ok(set(starts) == set(stops), "尝试完把停掉的服务全部 start 恢复原状", starts)
    ok(d.suspended == [], "suspended 保持空（没有遗留停服务）")
    ok(not os.path.exists(d._suspended_file()), "不写遗留文件")


def part_orphan(tmp):
    print("\n[5. 遗留文件：启动时恢复上次留下的停服务]")
    cap = _load("cap102d", os.path.join(MGR, "inputcapd.py"))
    d = _mk_daemon(cap, tmp)
    sf = d._suspended_file()
    with open(sf, "w") as f:
        json.dump(["ukui-input-gather"], f)
    calls = []
    d._systemctl = lambda a, u: calls.append((a, u)) or True
    d._restore_orphan_suspensions()
    ok(("start", "ukui-input-gather") in calls, "启动时把遗留停掉的服务 start 回来", calls)
    ok(not os.path.exists(sf), "处理完删除遗留文件")


def part_e2e():
    print("\n[6. 端到端：FIFO 设备握手正常、不误停服务]")
    tmp = tempfile.mkdtemp(prefix="lp_autograb102_")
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
        ok(hs.get("t") == "size", "握手正常返回 size")
        s.close()
    finally:
        p.terminate()
        try:
            p.communicate(timeout=2)
        except Exception:
            p.kill()


def main():
    part_static()
    part_not_busy(tempfile.mkdtemp(prefix="lp_ag102_a_"))
    part_busy_fixed(tempfile.mkdtemp(prefix="lp_ag102_b_"))
    part_busy_unfixed(tempfile.mkdtemp(prefix="lp_ag102_c_"))
    part_orphan(tempfile.mkdtemp(prefix="lp_ag102_d_"))
    part_e2e()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
