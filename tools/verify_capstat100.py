#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.100 自检：采集服务运行计数（capstat）——定位「已识别键鼠但 0 事件」卡在哪一环。

现场（3.1.99 截图）：采集服务握手已经报出
「键盘 HUAWEI HUAWEI USB Wired Keyboard、鼠标 PixArt HUAWEI USB Optical」，
但管理端「已同步事件」仍是 0。说明设备已被识别打开，事件却没有送到管理端。
需要知道卡在：
  a) select 从未报设备可读（读 0 次） → 事件根本没到采集服务 fd
  b) 读了（读 N 次）但字节 0 / 生成事件 0 → 数据没解析出事件
  c) 生成事件 >0 但客户端 0 → 广播无对象
  d) 生成事件 >0、客户端 1 → 管理端没收到/没统计

3.1.100 改动：
  - inputcapd：每个设备记录 [被 select 判可读次数, 读到的字节数]，记录生成事件数、
    丢弃数、当前客户端数；每 1 秒以 {"t":"capstat",...} 推给已连接的管理端。
  - inputsync：InputCapture.capstat 保存最新一条 capstat（不进入事件 batch）。
  - manager SyncPanel：0 事件提示里追加「服务读数：event5 读N次/M字节、… 生成事件 K，客户端 C」。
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


def _start_daemon(tmp):
    sock = os.path.join(tmp, "cap.sock")
    env = dict(os.environ)
    env["LABPROTECT_INPUTCAP_SOCK"] = sock
    env["LABPROTECT_INPUTCAP_DEVDIR"] = tmp
    env["LABPROTECT_INPUTCAP_DEVS"] = "event9:mouse"
    env["LABPROTECT_INPUTCAP_SCREEN"] = "1920x1080"
    p = subprocess.Popen(["/usr/bin/python3", os.path.join(MGR, "inputcapd.py")],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        if os.path.exists(sock):
            break
        time.sleep(0.1)
    time.sleep(0.2)
    return p, sock


def _lines(sock_file, seconds):
    """从 socket 文件对象按行读 seconds 秒，返回 JSON 行列表。"""
    out = []
    end = time.time() + seconds
    sock_file_set = getattr(sock_file, "settimeout", None)
    sock_file_set(0.1)
    buf = b""
    while time.time() < end:
        try:
            d = sock_file.recv(65536)
        except socket.timeout:
            continue
        except OSError:
            break
        if not d:
            break
        buf += d
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line.decode("utf-8", "ignore")))
                except Exception:
                    pass
    return out


def part_static():
    print("\n[1. 静态检查]")
    cap = open(os.path.join(MGR, "inputcapd.py"), encoding="utf-8").read()
    isy = open(os.path.join(MGR, "inputsync.py"), encoding="utf-8").read()
    mgr = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    ok('"t": "capstat"' in cap and "def _send_stat" in cap,
       "inputcapd 定义 capstat 运行计数并每秒上报")
    ok('ev.get("t") == "capstat"' in isy and "self.capstat" in isy,
       "inputsync 解析 capstat 且不当作键鼠事件")
    ok("服务读数" in mgr and "读%s次" in mgr,
       "manager 0 事件提示追加采集服务读数")


def part_daemon_capstat():
    print("\n[2. 端到端：采集服务 capstat 计数（读 0 次 → 读 N 次/有字节/有输出）]")
    tmp = tempfile.mkdtemp(prefix="lp_capstat_")
    dev = os.path.join(tmp, "event9")
    os.mkfifo(dev)
    p, sock = _start_daemon(tmp)
    wfd = None
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect(sock)
        hs = _lines(s, 0.6)
        ok(any(m.get("t") == "size" for m in hs), "先收到 size 握手")
        # 未写任何事件：等 1.3 秒应收到至少一条 capstat，读次数应为 0、out 0
        st0 = [m for m in _lines(s, 1.4) if m.get("t") == "capstat"]
        ok(bool(st0), "采集服务每秒推送 capstat", st0[-1] if st0 else "")
        if st0:
            last = st0[-1]
            ok(last.get("out") == 0 and last.get("clients") == 1 and last.get("devs") == 1,
               "未动鼠标时：out=0、客户端=1、设备=1", {k: last.get(k) for k in ("out", "clients", "devs")})
            in0 = (last.get("in") or {}).get("event9") or [0, 0]
            ok(in0[0] == 0 and in0[1] == 0, "虚设备无数据时读次数=0（select 没报可读）", in0)

        # 写移动事件：随后 capstat 应显示读次数>0、字节>0、out>0
        wfd = os.open(dev, os.O_WRONLY)
        os.write(wfd, struct.pack("@llHHi", 0, 0, 2, 0, 25))
        os.write(wfd, struct.pack("@llHHi", 0, 0, 2, 1, -10))
        os.write(wfd, struct.pack("@llHHi", 0, 0, 0, 0, 0))
        msgs = _lines(s, 2.6)
        evs = [m for m in msgs if m.get("t") == "move"]
        ok(bool(evs), "鼠标移动事件仍正常推送", evs[:1])
        st1 = [m for m in msgs if m.get("t") == "capstat"]
        if st1:
            last = st1[-1]
            in1 = (last.get("in") or {}).get("event9") or [0, 0]
            ok(in1[0] > 0 and in1[1] > 0, "有事件后 capstat 读次数>0、字节>0", in1)
            ok(last.get("out", 0) > 0, "capstat 生成事件数>0", last.get("out"))
        else:
            ok(False, "写事件后仍能收到 capstat")
        s.close()
    finally:
        if wfd is not None:
            os.close(wfd)
        p.terminate()
        try:
            p.communicate(timeout=2)
        except Exception:
            p.kill()


def part_inputcapture_capstat():
    print("\n[3. 端到端：管理端 InputCapture 收到 capstat 且不把它计入事件/下发]")
    tmp = tempfile.mkdtemp(prefix="lp_capstat2_")
    dev = os.path.join(tmp, "event9")
    os.mkfifo(dev)
    p, sock = _start_daemon(tmp)
    os.environ["LABPROTECT_INPUTCAP_SOCK"] = sock
    os.environ["XDG_SESSION_TYPE"] = "wayland"
    os.environ["WAYLAND_DISPLAY"] = "wayland-0"
    os.environ["LABPROTECT_SKIP_XPOINTER"] = "1"
    try:
        isync = _load("isync100", os.path.join(MGR, "inputsync.py"))
        got, states = [], []
        cap = isync.InputCapture(lambda evs: got.extend(evs),
                                 lambda okk, msg="": states.append((okk, msg)),
                                 lambda w, h: None)
        cap.start()
        time.sleep(2.2)
        ok(states and states[-1][0] is True and cap.mode == "sock",
           "采集线程连上采集服务", states)
        cs = getattr(cap, "capstat", None)
        ok(isinstance(cs, dict) and cs.get("t") == "capstat" and "in" in cs,
           "InputCapture.capstat 收到运行计数", {k: cs.get(k) for k in ("out", "clients", "devs")} if isinstance(cs, dict) else cs)
        ok(not any(isinstance(e, dict) and e.get("t") == "capstat" for e in got),
           "capstat 不会混进键鼠事件回调（否则会被计数/下发给学生）")
        cap.stop()
        time.sleep(0.1)
    finally:
        p.terminate()
        try:
            p.communicate(timeout=2)
        except Exception:
            p.kill()


def main():
    part_static()
    part_daemon_capstat()
    part_inputcapture_capstat()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
