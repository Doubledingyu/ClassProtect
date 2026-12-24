#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.99 自检：键鼠采集服务「已连上但 0 事件」自诊断 + 触摸屏坐标修复。

现场问题：Wayland 教师机点「开始键鼠同步」后界面显示
「正在实时同步（Wayland 采集服务） 已同步事件：0」——
说明管理端连上了 labprotect-inputcap 服务（收到了 size 握手），
但服务没有推送任何键鼠事件（多半是一个键鼠设备都没识别到，或全部被跳过）。
此前管理端只能干巴巴提示“请确认键鼠采集正常”，看不到服务到底扫到了什么。

3.1.99 改动：
  - inputcapd.scan() 记录每个 event 设备的识别结果（已识别 鼠标/键盘/触摸；
    被跳过的给出原因：名称被忽略 / 不是键鼠 / 打开失败），并在变化时打印到
    journal 日志；客户端连接时的 size 握手附带 devs/skip 两个诊断字段。
  - inputsync.InputCapture 接收并保存 devs/skipped。
  - manager SyncPanel 在「0 事件」提示里直接显示：
      识别到设备 → “采集服务已识别：鼠标 xxx、键盘 yyy，但还没收到键鼠事件…”
      没识别到   → “采集服务已连上，但没有识别到鼠标/键盘设备（xxx（原因））…”
  - 修复 _get_abs_range：Python 3.8 的 fcntl.ioctl(bytearray, True) 返回 int，
    旧写法 bytes(res if res else buf) 在 res 非 0 时得到 bytes(整数)=全 0，
    触摸屏 abs 范围恒为 (0,0)，触摸坐标按原始值（0~4095）乱跑。
"""
import os
import sys
import json
import time
import socket
import struct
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


def _start_daemon(tmp, devs_env=""):
    sock = os.path.join(tmp, "cap.sock")
    env = dict(os.environ)
    env["LABPROTECT_INPUTCAP_SOCK"] = sock
    env["LABPROTECT_INPUTCAP_DEVDIR"] = tmp
    env["LABPROTECT_INPUTCAP_DEVS"] = devs_env
    env["LABPROTECT_INPUTCAP_SCREEN"] = "1920x1080"
    p = subprocess.Popen(["/usr/bin/python3", os.path.join(MGR, "inputcapd.py")],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    for _ in range(30):
        if os.path.exists(sock):
            break
        time.sleep(0.1)
    time.sleep(0.2)
    return p, sock


def _connect(sock):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(3)
    s.connect(sock)
    buf = b""
    while b"\n" not in buf:
        d = s.recv(4096)
        if not d:
            break
        buf += d
    line, rest = buf.split(b"\n", 1) if b"\n" in buf else (buf, b"")
    return s, json.loads(line.decode("utf-8")), rest


def _stop(p):
    p.terminate()
    try:
        _o, e = p.communicate(timeout=2)
    except Exception:
        p.kill()
        _o, e = p.communicate()
    return (e or b"").decode("utf-8", "ignore")


def part_static():
    print("\n[1. 静态检查：诊断字段与管理端提示文案]")
    cap = open(os.path.join(MGR, "inputcapd.py"), encoding="utf-8").read()
    isy = open(os.path.join(MGR, "inputsync.py"), encoding="utf-8").read()
    mgr = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    ok("def skip_reason" in cap, "inputcapd 定义了 skip_reason（给出被跳过设备的原因）")
    ok('msg["devs"]' in cap and 'msg["skip"]' in cap,
       "inputcapd 握手的 size 消息附带 devs/skip 诊断字段")
    ok("_publish_diag" in cap and "已识别键鼠" in cap,
       "inputcapd 设备识别结果变化时写日志（journalctl 可见）")
    ok("bytes(raw)[:24]" in cap and "raw = res if isinstance(res, (bytes, bytearray)) else buf" in cap,
       "_get_abs_range 修复 Python 3.8 ioctl 返回 int 的问题（触摸屏范围不再恒 0）")
    ok("self.devs" in isy and "info.get(\"devs\")" in isy,
       "inputsync 解析并保存握手里的 devs/skip")
    ok("采集服务已识别" in mgr and "没有识别到鼠标/键盘设备" in mgr,
       "manager 0 事件提示区分「已识别设备/未识别到设备」两种情况")


def part_handshake_with_dev(tmp):
    print("\n[2. 端到端：模拟鼠标设备 → 采集服务握手带 devs，事件能收到]")
    dev = os.path.join(tmp, "event9")
    os.mkfifo(dev)
    p, sock = _start_daemon(tmp, devs_env="event9:mouse")
    wfd = None
    try:
        s, hs, _rest = _connect(sock)
        ok(hs.get("t") == "size" and hs.get("w") == 1920 and hs.get("h") == 1080,
           "握手返回 size 1920x1080", hs)
        devs = hs.get("devs") or []
        ok(len(devs) == 1 and devs[0].get("k") == "mouse" and devs[0].get("p") == "event9",
           "握手 devs 携带已识别鼠标 event9", devs)
        ok("skip" in hs and isinstance(hs.get("skip"), list),
           "握手包含 skip 列表（可能为空）", hs.get("skip"))
        wfd = os.open(dev, os.O_WRONLY)
        os.write(wfd, struct.pack("@llHHi", 0, 0, 2, 0, 25))
        os.write(wfd, struct.pack("@llHHi", 0, 0, 0, 0, 0))
        time.sleep(0.25)
        data = s.recv(4096)
        ok(b'"t":"move"' in data, "设备事件仍能正常推送到客户端", data[:120])
        s.close()
    finally:
        if wfd is not None:
            os.close(wfd)
        err = _stop(p)
    ok("已识别键鼠" in err and "mouse" in err, "journal 日志打印识别到的键鼠设备", err.strip()[:160])


def part_handshake_no_dev(tmp):
    print("\n[3. 端到端：没有可用键鼠设备 → 握手 devs 空、skip 带原因]")
    # 放一个普通文件（模拟无法识别的 event 设备）
    open(os.path.join(tmp, "event7"), "wb").close()
    p, sock = _start_daemon(tmp, devs_env="")
    try:
        s, hs, _rest = _connect(sock)
        ok(hs.get("devs") == [], "没识别到设备时 devs 为空列表", hs.get("devs"))
        skip = hs.get("skip") or []
        ok(any(x.get("p") == "event7" and x.get("why") for x in skip),
           "skip 里列出了 event7 及未识别原因", skip)
        s.close()
    finally:
        err = _stop(p)
    ok("跳过" in err and "event7" in err, "journal 日志打印被跳过的设备", err.strip()[:160])


def part_inputcapture(tmp):
    print("\n[4. 端到端：管理端采集线程读取握手 devs 并在 0 事件时可用于提示]")
    dev = os.path.join(tmp, "event9")
    os.mkfifo(dev)
    p, sock = _start_daemon(tmp, devs_env="event9:mouse")
    os.environ["LABPROTECT_INPUTCAP_SOCK"] = sock
    os.environ["XDG_SESSION_TYPE"] = "wayland"
    os.environ["WAYLAND_DISPLAY"] = "wayland-0"
    os.environ["LABPROTECT_SKIP_XPOINTER"] = "1"
    wfd = None
    try:
        isync = _load("isync99", os.path.join(MGR, "inputsync.py"))
        got, states = [], []
        cap = isync.InputCapture(lambda evs: got.extend(evs),
                                 lambda okk, msg="": states.append((okk, msg)),
                                 lambda w, h: None)
        cap.start()
        time.sleep(0.6)
        ok(states and states[-1][0] is True and cap.mode == "sock",
           "采集线程连上采集服务（sock 模式）", states)
        ok(isinstance(cap.devs, list) and len(cap.devs) == 1
           and cap.devs[0].get("k") == "mouse",
           "InputCapture.devs 拿到握手里的设备清单", cap.devs)
        wfd = os.open(dev, os.O_WRONLY)
        os.write(wfd, struct.pack("@llHHi", 0, 0, 1, 272, 1))
        os.write(wfd, struct.pack("@llHHi", 0, 0, 1, 272, 0))
        time.sleep(0.5)
        ok(len(got) >= 1 and any(e.get("t") == "mdown" for e in got),
           "点击事件照常到达 on_batch", [e.get("t") for e in got][:4])
        cap.stop()
        time.sleep(0.1)
    finally:
        if wfd is not None:
            os.close(wfd)
        _stop(p)


def part_virtual_and_composite():
    print("\n[5. 虚拟键鼠设备不再被按名字跳过；键盘+鼠标二合一设备的移动也能出事件]")
    cap = _load("cap99v", os.path.join(MGR, "inputcapd.py"))
    ok("virtual" not in cap._SKIP_NAME_WORDS,
       "跳过词不含 virtual（CPIS Virtual Keyboard / 虚拟机 Virtual USB Mouse 不再被忽略）",
       cap._SKIP_NAME_WORDS)
    kb = bytearray(96)
    for c in (30, 44, 57):                     # KEY_A / KEY_Z / KEY_SPACE
        kb[c // 8] |= 1 << (c % 8)
    ok(cap.classify("CPIS Virtual Keyboard", b"\x03", bytes(kb), b"", b"") == "keyboard",
       "CPIS Virtual Keyboard 可被 classify 判为 keyboard（不再因名字含 virtual 被跳过）")
    # 模拟一个被 classify 成 keyboard、但也会发 REL 的复合虚拟设备
    ptr = cap.Pointer(1920, 1080)
    dev = cap.Device("v", "CPIS Virtual Keyboard", "keyboard", -1)
    evs = []
    evs += cap.translate_event(dev, cap.EV_REL, cap.REL_X, 20, ptr)
    evs += cap.translate_event(dev, cap.EV_REL, cap.REL_Y, -5, ptr)
    evs += cap.translate_event(dev, cap.EV_SYN, cap.SYN_REPORT, 0, ptr)
    ok(any(e.get("t") == "move" for e in evs),
       "kind=keyboard 的复合设备带 REL 位移时也生成 move 事件", evs)


def main():
    part_static()

    t1 = tempfile.mkdtemp(prefix="lp_capdiag99_a_")
    part_handshake_with_dev(t1)
    t2 = tempfile.mkdtemp(prefix="lp_capdiag99_b_")
    part_handshake_no_dev(t2)
    t3 = tempfile.mkdtemp(prefix="lp_capdiag99_c_")
    part_inputcapture(t3)
    part_virtual_and_composite()

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
