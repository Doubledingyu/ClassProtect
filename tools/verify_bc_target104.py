#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.4 自检：监控视图勾选部分学生机后“广播本机屏幕”，只让勾选的机器收到。

现场：监控视图只勾了最后一台机器，点“广播本机屏幕”，结果同功能室所有学生机
都进入全屏广播（工具栏提示写的却是“把老师屏幕投给勾选的学生机”）。

根因：教师屏幕广播是按“功能室”播的——bc_start 只把勾选机器所在的 room 传给
BroadcastThread，服务端 /api/broadcast_flag 对同房间所有学生机一律返回
broadcast=true。勾选只影响“播哪个房间”，不影响“哪些学生收”。

1.0.4 修复：
  - 管理端 bc_start：取 selected_tokens()，先 POST /api/broadcast_begin
    {"rooms":[...],"tokens":[...]} 登记接收名单，再启动 BroadcastThread(rooms, tokens=...)；
    bc_stop 一并上报 tokens；状态条/画面墙横幅显示“N 台”，未勾选格标“未选入广播”。
  - 服务端：新增 broadcast_targets 设置（空=旧版按房间广播，兼容老管理端/老测试）；
    /api/broadcast_flag、/api/monitor_flag、心跳 broadcast 字段统一走 _bcast_on_for(token, room)：
    名单非空时只按 token 放行；停止广播清空名单；本机（教师机）永远排除。
  - 学生端/Windows 端无需改动：它们本来就带 token 轮询广播标志。
"""
import hashlib
import hmac
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
MGR_TREE = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
DIST = os.path.join(ROOT, "dist")
WIN = os.path.join(ROOT, "windows_client")
PY_SYS = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable
PORT, DPORT = 18104, 18105
WORK = tempfile.mkdtemp(prefix="lp_bct104_")
PASS = 0
FAIL = 0
PROC = None

F480 = b"\xff\xd8\xff\xe0" + b"\x00" * 476


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))


def _blk(src, start, end):
    i = src.index(start)
    return src[i:src.index(end, i)]


class Client(object):
    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port
        self.token = ""
        self.secret = ""
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method, path, body=None, headers=None, raw=False, timeout=10):
        url = self.base + path
        data = None
        hd = dict(headers or {})
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data = bytes(body)
            else:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                hd.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, method=method, headers=hd)
        try:
            with self.opener.open(req, timeout=timeout) as r:
                b = r.read()
                return r.status, b if raw else _json_or(b), dict(r.headers)
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, b if raw else _json_or(b), dict(e.headers)

    def admin(self, method, path, body=None, raw=False):
        h = {"Authorization": "Bearer " + self.token}
        if method.lower() == "post":
            h["X-Nonce"] = secrets.token_hex(12)
            h["X-Ts"] = "%.3f" % time.time()
        return self.call(method, path, body, h, raw=raw)


def _json_or(b):
    try:
        return json.loads(b.decode("utf-8"))
    except Exception:
        return {"_raw": b[:200]}


def port_free(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", port))
        return True
    except Exception:
        return False
    finally:
        s.close()


def start_server():
    global PROC
    w = os.path.join(WORK, "srv")
    mgr = os.path.join(w, "mgr")
    data = os.path.join(w, "data")
    os.makedirs(mgr, exist_ok=True)
    os.makedirs(data, exist_ok=True)
    src = MGR_TREE
    shutil.copy(os.path.join(src, "server.py"), mgr)
    for f in ("VERSION",):
        if os.path.isfile(os.path.join(src, f)):
            shutil.copy(os.path.join(src, f), mgr)
    shutil.copytree(os.path.join(src, "common"), os.path.join(mgr, "common"),
                    dirs_exist_ok=True)
    env = os.environ.copy()
    env.update({
        "LABPROTECT_DATA": data,
        "LABPROTECT_PORT": str(PORT),
        "LABPROTECT_DISCOVER_PORT": str(DPORT),
        "LABPROTECT_MCAST": "239.255.77.94",
        "NO_PROXY": "*", "no_proxy": "*",
    })
    env.pop("LABPROTECT_NO_LOCAL_GUARD", None)   # 开启本机判定：127.0.0.1 注册的机器视为教师机
    log = open(os.path.join(w, "mgr.log"), "w")
    PROC = subprocess.Popen([PY_SYS, "-u", "server.py"], cwd=mgr, env=env,
                            stdout=log, stderr=subprocess.STDOUT)
    c = Client(PORT)
    for _ in range(80):
        time.sleep(0.25)
        try:
            st, d, _h = c.call("GET", "/api/health", timeout=2)
            if st == 200 and d.get("ok"):
                return c, data
        except Exception:
            pass
    raise RuntimeError("临时服务端没起来")


def login(c, data_dir):
    pw = ""
    try:
        with open(os.path.join(data_dir, "initial-password")) as f:
            pw = f.read().strip()
    except Exception:
        pw = ""
    assert len(pw) >= 6, "读不到初始密码"
    st, d, _ = c.call("POST", "/api/login", {"password": pw})
    assert d.get("ok"), "登录失败: %s" % d
    c.token = d["token"]
    st, sec, _ = c.admin("GET", "/api/client_secret")
    c.secret = sec.get("secret", "")


def reg(c, hostname, room, ip):
    st, d, _ = c.call("POST", "/api/register", {
        "secret": c.secret, "hostname": hostname, "room": room, "ip": ip,
        "mac": "", "os_info": "test", "serial": "",
    })
    assert st == 200 and d.get("ok"), "register 失败 %s %s" % (st, d)
    return d["token"]


def flag(c, room, token):
    st, d, _ = c.call("GET", "/api/broadcast_flag?room=%s&token=%s"
                      % (urllib.parse.quote(room), urllib.parse.quote(token)))
    return d


def mflag(c, token):
    st, d, _ = c.call("GET", "/api/monitor_flag?token=" + urllib.parse.quote(token))
    return d


def begin(c, rooms, tokens):
    return c.admin("POST", "/api/broadcast_begin", {"rooms": rooms, "tokens": tokens})


def frame(c, room):
    return c.admin("POST", "/api/broadcast?room=" + urllib.parse.quote(room), F480)


def stop(c, rooms, tokens=None):
    j = {"rooms": rooms}
    if tokens is not None:
        j["tokens"] = tokens
    return c.admin("POST", "/api/broadcast_stop", j)


def part_static():
    print("\n[1. 静态检查：服务端名单放行 / 管理端按勾选下发 / 版本同步]")
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    bsv = open(os.path.join(MGR_TREE, "server.py"), encoding="utf-8").read()
    bmg = open(os.path.join(MGR_TREE, "manager.py"), encoding="utf-8").read()
    ok(sv == bsv and mg == bmg, "manager/server 源码与打包树一致")

    ok("def _broadcast_targets():" in sv and "def _bcast_on_for(token, room):" in sv,
       "服务端新增 _broadcast_targets / _bcast_on_for")
    ok('if path == "/api/broadcast_begin" and method == "POST":' in sv,
       "服务端新增 /api/broadcast_begin 接口")
    bf = _blk(sv, 'if path == "/api/broadcast_flag" and method == "GET":',
              "# ---- 学生画面转播")
    ok("on = _bcast_on_for(token, room)" in bf and "room in rooms or \"*\"" not in bf,
       "broadcast_flag 改按名单放行（不再整房放行）")
    ok("teacher_busy = _bcast_on_for(token, room)" in sv,
       "monitor_flag 的广播暂停判定同样按名单")
    ok('"broadcast": _bcast_on_for(token, row["room"])' in sv,
       "心跳响应 broadcast 字段同样按名单")
    bs = _blk(sv, 'if path == "/api/broadcast_stop" and method == "POST":',
              'if path == "/api/broadcast" and method == "GET":')
    ok("_set_broadcast_targets([])" in bs, "停播即清空接收名单")
    ok('"broadcast_targets": _broadcast_targets()' in sv, "live_state 返回当前接收名单（排障用）")

    st = _blk(mg, "    def bc_start(self):", "    def bc_stop(self):")
    ok("toks = self.selected_tokens()" in st and "if not toks:" in st,
       "bc_start：先取勾选学生机 token，未勾选不发广播")
    ok('"/api/broadcast_begin"' in st and '"tokens": toks' in st,
       "bc_start：先登记接收名单（tokens）再推帧")
    ok("BroadcastThread(rooms, tokens=toks)" in st,
       "BroadcastThread 携带 tokens，停止/状态条可回溯")
    ok("set_broadcast_paused(True, targets=toks)" in st,
       "画面墙冻结时传入勾选名单")
    ok("只有勾选的学生机会收到" in st and "正在向勾选的 %d 台学生机" in st,
       "广播开始提示写明清“只向勾选的 N 台”")
    sp = _blk(mg, "    def bc_stop(self):", "    # ---------- 学生画面转播 ----------")
    ok('"tokens": tokens' in sp, "bc_stop：停止广播时一并上报 tokens")
    ok("def __init__(self, rooms, tokens=None):" in mg and "self.tokens = list(tokens or [])" in mg,
       "BroadcastThread 保存 tokens")
    ok("%d 台 / %s" in mg, "顶部状态条显示“N 台 / 房间”")
    ok("只向勾选的 %d 台学生机播放" in mg, "画面墙横幅写明清只向勾选的 N 台")
    ok("def show_broadcast_cover(self, on, targeted=True):" in mg
       and "画面已暂停 · 未选入广播" in mg,
       "未勾选的格子标“未选入广播”，与“广播中”区分")
    ok("tile.show_broadcast_cover(self._bc_paused,\n                                      targeted=" in mg,
       "rebuild 时按勾选名单决定格子遮罩文案")

    bsh = open(os.path.join(ROOT, "build.sh"), encoding="utf-8").read()
    import re as _re
    _m = _re.search(r'^VER="([^"]+)"', bsh, _re.M)
    ver = _m.group(1) if _m else ""
    ok(bool(_re.fullmatch(r"1\.0\.\d+", ver)) and (('VER="%s"' % ver) in bsh),
       "build.sh VER=%s（1.0.x，版本检查跟随当前版本）" % ver)
    ok("verify_bc_target104.py" in bsh, "build.sh 自检段已接入 verify_bc_target104.py")
    ok(('def _read_app_ver(default="%s"):' % ver) in mg
       and ('def _read_version(default="%s"):' % ver) in sv,
       "manager/server 默认版本=当前版本 %s" % ver)
    for tree in ("client", "manager"):
        sub = "labprotect" if tree == "client" else "labprotect-manager"
        vf = os.path.join(ROOT, "build", tree, "opt", sub, "VERSION")
        vv = open(vf, encoding="utf-8").read().strip() if os.path.isfile(vf) else ""
        ok(vv == ver, "打包树 %s VERSION=%s" % (tree, ver), vv)
        cc = open(os.path.join(ROOT, "build", tree, "DEBIAN", "control"), encoding="utf-8").read()
        ok(("Version: %s" % ver) in cc, "build/%s/DEBIAN/control Version=%s" % (tree, ver))
    md = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.md"), encoding="utf-8").read()
    ok(("**%s**" % ver) in md and "只向勾选的学生机广播" in md,
       "使用手册写明当前版本 %s 且保留“只向勾选的学生机广播”说明" % ver)
    for hp in (os.path.join(DIST, "资料", "机房还原管理系统_使用手册.html"),
               os.path.join(ROOT, "build", "client", "opt", "labprotect", "assets", "help", "index.html"),
               os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager", "assets", "help", "index.html")):
        h = open(hp, encoding="utf-8").read() if os.path.isfile(hp) else ""
        ok(("<strong>%s</strong>" % ver) in h and "只向勾选的学生机广播" in h,
           "帮助/手册页同步当前版本与定向广播说明：%s" % os.path.relpath(hp, ROOT))
    note = os.path.join(DIST, "资料", "1.0.4_广播只发给勾选的学生机.md")
    nt = open(note, encoding="utf-8").read() if os.path.isfile(note) else ""
    ok("broadcast_begin" in nt and "broadcast_flag" in nt and "selected_tokens" in nt,
       "发布说明 1.0.4 写明根因与修复点")
    if os.path.isfile(os.path.join(WIN, "VERSION")):
        wv = open(os.path.join(WIN, "VERSION"), encoding="utf-8").read().strip()
        ok(wv == ver, "Windows 客户端 VERSION 同步=%s" % ver, wv)


def part_server():
    print("\n[2. 真实服务端：只给勾选的学生机广播（同房间未勾选不收）]")
    if not port_free(PORT):
        print("  端口 %d 被占用，跳过" % PORT)
        return
    c, data = start_server()
    login(c, data)
    tok_a = reg(c, "BC-A", "机房1", "10.99.61.1")
    tok_b = reg(c, "BC-B", "机房1", "10.99.61.2")
    tok_c = reg(c, "BC-C", "机房1", "10.99.61.3")
    tok_d = reg(c, "BC-D", "机房2", "10.99.61.4")
    tok_loc = reg(c, "BC-LOCAL", "机房1", "127.0.0.1")
    tok_old = reg(c, "BC-OLD", "广播室", "10.99.61.6")

    # --- 单台定向广播：A 收，同房间 B/C 和别房间 D 都不收 ---
    st, d, _ = begin(c, ["机房1"], [tok_a])
    ok(st == 200 and d.get("ok") and d.get("tokens") == 1, "broadcast_begin 登记 1 台接收机", d)
    st, d, _ = frame(c, "机房1")
    ok(st == 200 and d.get("ok"), "广播帧上传成功")
    fa = flag(c, "机房1", tok_a)
    fb = flag(c, "机房1", tok_b)
    fc = flag(c, "机房1", tok_c)
    fd = flag(c, "机房2", tok_d)
    ok(fa.get("broadcast") is True and fa.get("source") == "teacher",
       "勾选的 A 收到教师广播", fa)
    ok(fb.get("broadcast") is False, "同房间未勾选的 B 收不到广播（1.0.4 核心）", fb)
    ok(fc.get("broadcast") is False, "同房间未勾选的 C 收不到广播", fc)
    ok(fd.get("broadcast") is False, "别房间未勾选的 D 收不到广播", fd)
    ok(mflag(c, tok_a).get("broadcast") is True, "接收机 A 暂停上传缩略图（防镜中镜）")
    ok(mflag(c, tok_b).get("broadcast") is False, "未勾选的 B 照常上传缩略图（不被暂停）")
    st, b, _h = c.call("GET", "/api/broadcast?room=" + urllib.parse.quote("机房1"), raw=True)
    ok(st == 200 and isinstance(b, bytes) and b[:2] == b"\xff\xd8", "接收机 A 能拉到广播帧（JPEG）")
    st, ls, _ = c.admin("GET", "/api/live_state")
    ok(tok_a in (ls.get("broadcast_targets") or []) and tok_b not in (ls.get("broadcast_targets") or []),
       "live_state 显示接收名单仅含 A", ls.get("broadcast_targets"))
    st, d, _ = stop(c, ["机房1"], [tok_a])
    ok(st == 200 and d.get("ok"), "停止广播成功")
    ok(flag(c, "机房1", tok_a).get("broadcast") is False
       and mflag(c, tok_a).get("broadcast") is False,
       "停播后 A 的广播/暂停标志归零")
    st, ls, _ = c.admin("GET", "/api/live_state")
    ok((ls.get("broadcast_targets") or []) == [], "停播后接收名单清空")

    # --- 跨房间多选：A + D 收，B/C 不收 ---
    st, d, _ = begin(c, ["机房1", "机房2"], [tok_a, tok_d])
    ok(d.get("ok") and d.get("tokens") == 2, "跨房间勾选 2 台登记成功", d)
    frame(c, "机房1")
    frame(c, "机房2")
    ok(flag(c, "机房1", tok_a).get("broadcast") is True
       and flag(c, "机房2", tok_d).get("broadcast") is True,
       "跨房间勾选的 A、D 都收到广播")
    ok(flag(c, "机房1", tok_b).get("broadcast") is False
       and flag(c, "机房1", tok_c).get("broadcast") is False,
       "跨房间广播时同房间未勾选的 B、C 仍不收")
    stop(c, ["机房1", "机房2"], [tok_a, tok_d])

    # --- 本机（教师机）永远排除；空名单拒绝 ---
    st, d, _ = begin(c, ["机房1"], [])
    ok(st == 400 and d.get("ok") is False, "空名单拒绝开始广播", d)
    st, d, _ = begin(c, ["机房1"], [tok_loc])
    ok(st == 400 and d.get("ok") is False, "只勾到本机（教师机）时拒绝开始广播", d)
    st, d, _ = begin(c, ["机房1"], [tok_a, tok_loc, tok_b])
    ok(st == 200 and d.get("tokens") == 2, "本机 token 被自动剔除（A+B 两台）", d)
    frame(c, "机房1")
    fl = flag(c, "机房1", tok_loc)
    ok(fl.get("local") is True and fl.get("broadcast") is False,
       "本机（教师机）即使被传进名单也不接收广播", fl)
    ok(flag(c, "机房1", tok_a).get("broadcast") is True
       and flag(c, "机房1", tok_b).get("broadcast") is True,
       "剔除本机后勾选的 A、B 正常收到")
    stop(c, ["机房1"], [tok_a, tok_b])

    # --- 名单热切换：不经 stop，直接再 begin 新名单，旧名单立即失效 ---
    begin(c, ["机房1"], [tok_a])
    frame(c, "机房1")
    ok(flag(c, "机房1", tok_a).get("broadcast") is True, "切名单前 A 在收")
    st, d, _ = begin(c, ["机房1"], [tok_b])
    frame(c, "机房1")
    ok(flag(c, "机房1", tok_a).get("broadcast") is False
       and flag(c, "机房1", tok_b).get("broadcast") is True,
       "重新登记名单后：旧对象 A 立即停播、新对象 B 开播")
    stop(c, ["机房1"], [tok_b])

    # --- 旧协议兼容：不调 broadcast_begin，只 POST 帧仍按房间广播（老管理端/老自检不断） ---
    st, d, _ = frame(c, "广播室")
    ok(d.get("ok") is True, "旧流程（只上传帧）广播帧成功")
    fo = flag(c, "广播室", tok_old)
    ok(fo.get("broadcast") is True and mflag(c, tok_old).get("broadcast") is True,
       "旧流程兼容：未登记名单时按房间放行（老管理端仍可用）", fo)
    stop(c, ["广播室"])
    ok(flag(c, "广播室", tok_old).get("broadcast") is False, "旧流程停播后标志归零")


def part_tile():
    print("\n[3. 单元格遮罩：勾选的显示“广播中”，未勾选的显示“未选入广播”]")
    sys.path.insert(0, MGR)
    import manager as mgr
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    t = mgr.LiveTile("tk-demo", "演示机", "机房1")
    t.show_broadcast_cover(True)
    ok(t.pic.text() == "广播中 · 画面已暂停", "旧调用（不传 targeted）仍显示“广播中 · 画面已暂停”",
       t.pic.text())
    t.show_broadcast_cover(True, targeted=False)
    ok(t.pic.text() == "画面已暂停 · 未选入广播", "未勾选的格子显示“画面已暂停 · 未选入广播”",
       t.pic.text())
    t.show_broadcast_cover(False)
    ok(t.pic.text() == "暂无画面", "停播后恢复原样（暂无画面）", t.pic.text())


def main():
    print("1.0.4 屏幕广播只发给勾选的学生机 自检")
    try:
        part_static()
        part_server()
        part_tile()
    finally:
        if PROC is not None:
            try:
                PROC.terminate()
                PROC.wait(timeout=5)
            except Exception:
                try:
                    PROC.kill()
                except Exception:
                    pass
        try:
            shutil.rmtree(WORK, ignore_errors=True)
        except Exception:
            pass
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
