#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""管理端 ↔ 学生机 全功能通信验证（隔离端口，不碰现场 8600/8601）。

覆盖：
  A. 基础链路：health / discover / 登录鉴权 / 注册 / 心跳 / 机器列表
  B. 指令通道（真实 agent 进程）：入队 → 轮询 → 执行 → 回报；
     含危险命令错误口令被拒、正确口令通过（unfreeze，安全无副作用）
  C. 画面链路：真实 agent 截屏上传 / 缩略图下载 / 304 缓存 / 高清(hd) 切换与过期 /
     监控开关 / 元数据
  D. 广播与转播互斥：老师广播暂停学生上传、广播自动停转播、广播中转播被拒、
     互斥状态恢复
  E. 辅助通信：键鼠同步 push/poll/state/clear、举手、学生留言、课堂互动、
     资产上报、作业上交/下载
  F. 本机保护（不带 NO_LOCAL_GUARD 起一个服务端）：教师机上装的客户端
     不上墙、不采集、不接收广播、不能被转播；普通学生机不受影响

用法： /usr/bin/python3 tools/verify_all_funcs.py
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_SYS = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable
PY_AGENT = "/opt/labprotect/labprotect-py" if os.path.isfile("/opt/labprotect/labprotect-py") else PY_SYS
MGR_PORT, MGR_DPORT = 18800, 18801
LOC_PORT, LOC_DPORT = 18810, 18811

WORK = tempfile.mkdtemp(prefix="lp_allfunc_")
PASS = 0
FAIL = 0
NOTES = []


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail else ""))


def note(msg):
    NOTES.append(msg)
    print("  [NOTE] " + msg)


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


class Client(object):
    """极简 HTTP 客户端（只用标准库，管理端服务本身也是标准库）。"""

    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port
        self.token = ""
        self.secret = ""
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.opener = opener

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

    def admin_headers(self, method="post"):
        import secrets
        h = {"Authorization": "Bearer " + self.token}
        if method.lower() == "post":
            h["X-Nonce"] = secrets.token_hex(12)
            h["X-Ts"] = "%.3f" % time.time()
        return h

    def admin(self, method, path, body=None, raw=False):
        return self.call(method, path, body, self.admin_headers(method), raw=raw)

    def client_sig(self, token, body):
        ts = "%.3f" % time.time()
        import hmac
        msg = ("%s|%s|" % (token, ts)).encode() + body
        sig = hmac.new(self.secret.encode(), msg, hashlib.sha256).hexdigest()
        return ts, sig


def _json_or(b):
    try:
        return json.loads(b.decode("utf-8"))
    except Exception:
        return {"_raw": b[:200]}


def jpeg_dims(b):
    try:
        i, n = 2, len(b)
        while i + 9 < n:
            if b[i] != 0xFF:
                i += 1
                continue
            m = b[i + 1]
            if m in (0xC0, 0xC1, 0xC2):
                h = (b[i + 5] << 8) | b[i + 6]
                w = (b[i + 7] << 8) | b[i + 8]
                return w, h
            if m == 0xD8 or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            seg = (b[i + 2] << 8) | b[i + 3]
            if seg <= 0:
                break
            i += 2 + seg
    except Exception:
        pass
    return None


def start_server(name, port, dport, no_local_guard=True):
    w = os.path.join(WORK, name)
    mgr = os.path.join(w, "mgr")
    data = os.path.join(w, "data")
    os.makedirs(mgr, exist_ok=True)
    os.makedirs(data, exist_ok=True)
    src = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
    shutil.copy(os.path.join(src, "server.py"), mgr)
    for f in ("VERSION",):
        if os.path.isfile(os.path.join(src, f)):
            shutil.copy(os.path.join(src, f), mgr)
    shutil.copytree(os.path.join(src, "common"), os.path.join(mgr, "common"),
                    dirs_exist_ok=True)
    env = os.environ.copy()
    env.update({
        "LABPROTECT_DATA": data,
        "LABPROTECT_PORT": str(port),
        "LABPROTECT_DISCOVER_PORT": str(dport),
        "LABPROTECT_MCAST": "239.255.77.93",
        "NO_PROXY": "*", "no_proxy": "*",
    })
    if no_local_guard:
        env["LABPROTECT_NO_LOCAL_GUARD"] = "1"
    else:
        env.pop("LABPROTECT_NO_LOCAL_GUARD", None)
    log = open(os.path.join(w, "mgr.log"), "w")
    p = subprocess.Popen([PY_SYS, "-u", "server.py"], cwd=mgr, env=env,
                         stdout=log, stderr=subprocess.STDOUT)
    c = Client(port)
    for _ in range(80):
        time.sleep(0.25)
        try:
            st, d, _h = c.call("GET", "/api/health", timeout=2)
            if st == 200 and d.get("ok"):
                return p, c, data, w
        except Exception:
            pass
    p.kill()
    raise RuntimeError("服务端 %s 没起来（%d）" % (name, port))


def login(c, data_dir):
    pw = ""
    for path in ("/etc/labprotect/initial-password",
                 os.path.join(data_dir, "initial-password")):
        try:
            with open(path) as f:
                pw = f.read().strip()
            if len(pw) >= 6:
                break
        except Exception:
            pw = ""
    if not pw:
        raise RuntimeError("读不到初始密码")
    st, bad, _ = c.call("POST", "/api/login", {"password": "definitely-wrong-" + pw})
    ok(st == 200 and not bad.get("ok"), "错误口令登录被拒")
    st, d, _ = c.call("POST", "/api/login", {"password": pw})
    assert d.get("ok"), "登录失败: %s" % d
    c.token = d["token"]
    st, sec, _ = c.admin("GET", "/api/client_secret")
    c.secret = sec.get("secret", "")
    return pw


def register_virtual(c, hostname, room, ip, secret):
    st, d, _ = c.call("POST", "/api/register", {
        "secret": secret, "hostname": hostname, "room": room, "ip": ip,
        "mac": "", "os_info": "test", "serial": "",
    })
    assert st == 200 and d.get("ok"), "register 失败 %s %s" % (st, d)
    return d["token"]


def wait_machine(c, hostname, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        st, rows, _ = c.admin("GET", "/api/machines")
        if isinstance(rows, list):
            for r in rows:
                if r.get("hostname") == hostname:
                    return r
        time.sleep(0.5)
    return None


def wait_cmd(c, token, cmd_id, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            import sqlite3
            conn = sqlite3.connect(os.path.join(CUR_DATA, "manager.db"))
            row = conn.execute("SELECT status,result FROM commands WHERE id=?",
                               (cmd_id,)).fetchone()
            conn.close()
            if row and row[0] not in ("pending", "", None):
                return row[0], row[1] or ""
        except Exception:
            pass
        time.sleep(0.4)
    return None, ""


def wait_until(fn, timeout=12, step=0.4):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception:
            pass
        time.sleep(step)
    return None


PROCS = []
EXTRA_PIDS = set()


def cleanup():
    for p in PROCS:
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    # 清掉测试 agent 拉起的 studentbar 等子进程（只杀本次新出现的）
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) in EXTRA_PIDS:
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    cmd = f.read().decode("utf-8", "ignore")
            except Exception:
                continue
            if "studentbar.py" in cmd or "viewer.py" in cmd:
                os.kill(int(pid), 9)
    except Exception:
        pass
    shutil.rmtree(WORK, ignore_errors=True)


CUR_DATA = ""


def main():
    global CUR_DATA
    for pt in (MGR_PORT, MGR_DPORT, LOC_PORT, LOC_DPORT):
        if not port_free(pt):
            print("  端口 %d 被占用，请先停掉占用进程" % pt)
            return 2
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    if b"studentbar.py" in f.read() or b"viewer.py" in f.read():
                        EXTRA_PIDS.add(int(pid))
            except Exception:
                pass

    print("== A. 基础链路（管理端 + 真实客户端进程）==")
    srv, c, data, w = start_server("main", MGR_PORT, MGR_DPORT, no_local_guard=True)
    PROCS.append(srv)
    CUR_DATA = data
    # 版本单一来源
    ver_file = os.path.join(ROOT, "build.sh")
    ver = ""
    try:
        for ln in open(ver_file, encoding="utf-8"):
            if ln.startswith("VER="):
                ver = ln.strip().split("=", 1)[1].strip('"').strip("'")
                break
    except Exception:
        pass
    st, h, _ = c.call("GET", "/api/health")
    ok(h.get("service") == "labprotect-manager" and (not ver or h.get("version") == ver),
       "health 正常且版本一致", "%s / %s" % (h.get("service"), h.get("version")))
    st, d, _ = c.call("GET", "/api/discover")
    ok(st == 200 and d.get("ok"), "discover 接口可用")
    st, d, _ = c.admin("GET", "/api/machines")
    ok(st == 401, "未登录访问机器列表被拒（401）", st)
    st, d, _ = c.call("POST", "/api/enqueue", {"tokens": ["x"], "action": "set_room"})
    ok(st == 401, "未登录下发指令被拒（401）", st)

    pw = login(c, data)
    ok(bool(c.secret) and len(c.secret) >= 8, "client_secret 可取")

    # ---- 启动真实客户端进程 ----
    cli = os.path.join(w, "cli")
    os.makedirs(cli, exist_ok=True)
    csrc = os.path.join(ROOT, "build", "client", "opt", "labprotect")
    for fn in os.listdir(csrc):
        if fn.endswith(".py"):
            shutil.copy(os.path.join(csrc, fn), cli)
    for fn in ("labprotect_discover.py",):
        shutil.copy(os.path.join(csrc, fn), cli)
    conf = os.path.join(w, "conf.json")
    token_file = os.path.join(w, "data", "token")
    auth_file = os.path.join(w, "data", "auth")
    test_pw = "TestPass#2026"
    sys.path.insert(0, os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager"))
    from common.security import make_hash  # noqa: E402
    with open(auth_file, "w") as f:
        f.write(make_hash(test_pw))
    with open(conf, "w") as f:
        json.dump({"server": "http://127.0.0.1:%d" % MGR_PORT, "room": "机房1",
                   "secret": c.secret}, f, ensure_ascii=False)
    aenv = os.environ.copy()
    aenv.update({
        "LABPROTECT_CONF": conf,
        "LABPROTECT_TOKEN_FILE": token_file,
        "LABPROTECT_AUTH": auth_file,
        "LABPROTECT_DISCOVER_PORT": str(MGR_DPORT),
        "LABPROTECT_MCAST": "239.255.77.93",
        "DISPLAY": aenv.get("DISPLAY", ":0"),
        "NO_PROXY": "*", "no_proxy": "*",
    })
    alog = open(os.path.join(w, "agent.log"), "w")
    agent = subprocess.Popen([PY_AGENT, "-u", "agent.py"], cwd=cli, env=aenv,
                             stdout=alog, stderr=subprocess.STDOUT,
                             start_new_session=True)
    PROCS.append(agent)

    row = wait_machine(c, socket.gethostname(), timeout=25)
    ok(row is not None and row.get("online"), "客户端自动注册并上线",
       (row or {}).get("token", "")[:8])
    if not row:
        tail = open(os.path.join(w, "agent.log"), encoding="utf-8", errors="ignore").read()[-800:]
        print("    agent.log 尾部:\n" + tail)
        return 1
    tok = row["token"]
    ok(os.path.isfile(token_file) and open(token_file).read().strip() == tok,
       "token 已落盘")
    ok(row.get("room") == "机房1", "分组登记为 机房1", row.get("room"))

    st, d, _ = c.call("POST", "/api/heartbeat", {"token": tok, "ip": ""})
    ok(st == 200 and d.get("ok") and "commands" in d and "frozen" in d,
       "heartbeat 返回状态与待执行命令列表")

    print("== B. 指令通道（真实客户端进程执行并回报）==")
    st, d, _ = c.admin("POST", "/api/enqueue",
                       {"tokens": [tok], "action": "set_room", "payload": {"room": "机房2"}})
    ids = d.get("ids") or d.get("cmd_ids") or []
    cid = ids[0] if ids else None
    if cid is None:
        import sqlite3
        conn = sqlite3.connect(os.path.join(data, "manager.db"))
        cid = conn.execute("SELECT max(id) FROM commands WHERE token=?", (tok,)).fetchone()[0]
        conn.close()
    stt, res = wait_cmd(c, tok, cid)
    ok(stt == "done" and "机房2" in res, "指令 set_room 入队→执行→回报 done", res)
    ok(json.load(open(conf)).get("room") == "机房2", "客户端配置已改为 机房2")

    print("== B0. 资源用量上报（内存/硬盘/带宽/实时网速）==")

    def _usage_row():
        st_, rows_, _ = c.admin("GET", "/api/machines")
        for r_ in rows_ or []:
            if r_.get("token") == tok and (r_.get("mem_total_mb") or 0) > 0 \
                    and r_.get("net_kbps") is not None:
                return r_
        return None

    ur = wait_until(_usage_row, timeout=25, step=0.5)
    ok(ur is not None, "心跳上报内存/硬盘/实时网速字段并入库")
    if ur:
        ok(ur.get("mem_total_mb", 0) > 0 and 0 <= float(ur.get("mem_pct", 0)) <= 100,
           "内存总量与占比有效", "%s/%sMB %s%%" % (ur.get("mem_used_mb"),
                                                ur.get("mem_total_mb"), ur.get("mem_pct")))
        ok(ur.get("disk_total_gb", 0) > 0 and 0 <= float(ur.get("disk_pct", 0)) <= 100,
           "硬盘总量与占比有效", "%s/%sG %s%%" % (ur.get("disk_used_gb"),
                                                ur.get("disk_total_gb"), ur.get("disk_pct")))
        ok(isinstance(ur.get("net_kbps"), (int, float)) and float(ur.get("net_kbps")) >= 0,
           "实时网速字段有效（KB/s）", ur.get("net_kbps"))

    print("== B1. 命名分组（监控视图建分组 / 选组操作，服务端持久化）==")
    st_, d_, _ = c.admin("POST", "/api/groups",
                         {"groups": [{"name": "实验A组", "tokens": [tok]}]})
    st2_, gd_, _ = c.admin("GET", "/api/groups")
    gs_ = (gd_ or {}).get("groups") or []
    ok(st_ == 200 and (d_ or {}).get("ok") and len(gs_) == 1
       and gs_[0].get("name") == "实验A组" and gs_[0].get("tokens") == [tok]
       and gs_[0].get("hostnames"),
       "命名分组 POST→GET：名称/成员/主机名齐全", gs_[:1])
    c.admin("POST", "/api/groups", {"groups": [[tok]]})
    st3_, gd2_, _ = c.admin("GET", "/api/groups")
    gs2_ = (gd2_ or {}).get("groups") or []
    ok(len(gs2_) == 1 and gs2_[0].get("name") == "第 1 组" and gs2_[0].get("tokens") == [tok],
       "旧格式分组（分组讨论自动均分）仍兼容", gs2_[:1])

    print("== B2. 过期指令作废（避免离线很久后上线被旧锁屏/禁键鼠指令命中）==")
    import sqlite3 as _sq
    conn = _sq.connect(os.path.join(data, "manager.db"))
    cur = conn.execute(
        "INSERT INTO commands(token,action,payload,status,created_at) VALUES(?,?,?,?,?)",
        (tok, "input_block", "{}", "pending", time.time() - 7200))
    old_id = cur.lastrowid
    conn.commit()
    conn.close()
    st4_, hd_, _ = c.call("POST", "/api/heartbeat", {"token": tok, "ip": ""})
    cmds_now = (hd_ or {}).get("commands") or []
    ok(all(x.get("id") != old_id for x in cmds_now),
       "超过 1 小时的旧 pending 指令不再下发给学生机", len(cmds_now))
    conn = _sq.connect(os.path.join(data, "manager.db"))
    row_old = conn.execute("SELECT status, result FROM commands WHERE id=?",
                           (old_id,)).fetchone()
    conn.close()
    ok(row_old is not None and row_old[0] == "failed" and "过期" in (row_old[1] or ""),
       "旧指令被标记为过期失败（不会突然锁键鼠/关机）",
       tuple(row_old) if row_old else None)

    c.admin("POST", "/api/enqueue", {"tokens": [tok], "action": "list_baselines", "payload": {}})
    import sqlite3
    conn = sqlite3.connect(os.path.join(data, "manager.db"))
    cid = conn.execute("SELECT max(id) FROM commands WHERE token=?", (tok,)).fetchone()[0]
    conn.close()
    stt, res = wait_cmd(c, tok, cid)
    ok(stt == "done" and res.strip().startswith("["), "指令 list_baselines 回报 done", res[:40])

    # 危险命令：错误口令必须被客户端拒绝且不执行
    c.admin("POST", "/api/enqueue",
            {"tokens": [tok], "action": "restore", "payload": {"auth": "wrong-hash"}})
    conn = sqlite3.connect(os.path.join(data, "manager.db"))
    cid = conn.execute("SELECT max(id) FROM commands WHERE token=?", (tok,)).fetchone()[0]
    conn.close()
    stt, res = wait_cmd(c, tok, cid)
    ok(stt == "failed" and "密码校验失败" in res, "危险命令(还原)错误口令被客户端拒绝", res)

    # 危险命令：正确口令通过校验（用 unfreeze 验证；3.1.70 起客户端会把
    # 注册响应里带回的管理端口令哈希同步到本机，这里同样从注册响应取该哈希）
    st, hreg, _ = c.call("POST", "/api/register", {
        "secret": c.secret, "hostname": "HASH-TEST", "room": "机房1",
        "ip": "10.99.88.250", "mac": "", "os_info": "test", "serial": ""})
    good_hash = (hreg or {}).get("auth_hash") or make_hash(test_pw)
    c.admin("POST", "/api/enqueue",
            {"tokens": [tok], "action": "unfreeze", "payload": {"auth": good_hash}})
    conn = sqlite3.connect(os.path.join(data, "manager.db"))
    cid = conn.execute("SELECT max(id) FROM commands WHERE token=?", (tok,)).fetchone()[0]
    conn.close()
    stt, res = wait_cmd(c, tok, cid)
    ok(stt is not None and "密码校验失败" not in res, "危险命令(解冻)正确口令通过校验",
       "%s / %s" % (stt, res[:40]))

    # 把 room 改回 机房1（避免后续广播测试影响真实客户端）
    c.admin("POST", "/api/enqueue", {"tokens": [tok], "action": "set_room",
                                     "payload": {"room": "机房1"}})
    time.sleep(2.0)

    print("== C. 画面链路（真实客户端截屏上传 + 缩略图/高清/监控开关）==")
    def real_frame():
        st2, b, _ = c.admin("GET", "/api/monitor?token=" + tok, raw=True)
        if st2 == 200 and isinstance(b, (bytes, bytearray)) and len(b) > 1000:
            if jpeg_dims(bytes(b)) is not None:
                return bytes(b)
        return None

    f480 = wait_until(real_frame, timeout=15)
    real_capture = bool(f480)
    if f480:
        dim = jpeg_dims(f480)
        ok(f480[:2] == b"\xff\xd8" and dim is not None and dim[0] <= 480,
           "客户端自动截屏上传缩略图（<=480 宽）", "%s  %d KB" % (dim, len(f480) // 1024))
    else:
        note("客户端截屏上传失败（当前会话可能没有可用的 X 屏幕权限），"
             "真实截图相关断言跳过，其余接口逻辑照常验证")

    # 2) 超清：单台放大带 hd=1 → 客户端切原生分辨率 / JPEG 90 / 0.2s，5 秒后回落
    st, d, hd_hdr = c.admin("GET", "/api/monitor?token=" + tok + "&hd=1")
    hd_etag = hd_hdr.get("ETag") or hd_hdr.get("etag") or ""
    ok(bool(hd_etag), "画面帧带毫秒级 ETag", hd_etag[:24])
    st, fl, _ = c.call("GET", "/api/monitor_flag?token=" + tok)
    ok(fl.get("hd") is True and abs(float(fl.get("interval", 9)) - 0.10) < 0.01,
       "单台放大请求 hd=1 → 客户端切原生超清采集（约10fps）", fl)
    ok(int(fl.get("hd_width", 0)) >= 1920 and int(fl.get("hd_quality", 0)) >= 92,
       "下发的采集参数为原生分辨率 + JPEG92", fl)
    if real_capture:
        def hd_frame():
            b = real_frame()
            if b:
                dim = jpeg_dims(b)
                if dim and dim[0] >= 1920:
                    return b, dim
            return None
        got = wait_until(hd_frame, timeout=15)
        ok(bool(got), "客户端实际按原生分辨率上传（1920×1080）", got[1] if got else "未收到")
    else:
        note("未验证高清实际帧宽度（真实截图不可用）")
    time.sleep(5.4)
    st, fl2, _ = c.call("GET", "/api/monitor_flag?token=" + tok)
    ok(fl2.get("hd") is False, "关掉放大 5 秒后自动回落缩略图模式")

    # 3) 上传/下载/304/meta（用可控的合法 JPEG 字节）
    fake = (f480 if f480 else b"\xff\xd8\xff\xe0" + b"0" * 1200)
    if not f480:
        fake = b"\xff\xd8\xff\xe0" + b"0" * 1200
    st, d, _ = c.call("POST", "/api/monitor?token=" + tok, fake)
    ok(st == 200 and d.get("ok"), "monitor 上传接口接受已注册机器的帧")
    st, b, hdr = c.admin("GET", "/api/monitor?token=" + tok, raw=True)
    ok(st == 200 and b == fake, "monitor 下载返回刚上传的帧")
    lm = hdr.get("Last-Modified") or hdr.get("last-modified") or ""
    st, b2, _ = c.call("GET", "/api/monitor?token=" + tok, None,
                       dict(c.admin_headers("get"), **{"If-Modified-Since": lm}))
    ok(st == 304, "If-Modified-Since 命中返回 304", st)
    st, meta, _ = c.admin("GET", "/api/monitor_meta")
    ok(st == 200 and tok in (meta.get("ts_ms") or {}), "monitor_meta 含该机器帧时间戳")

    # 4) 监控开关
    c.admin("POST", "/api/monitor_switch", {"on": False})
    st, d, _ = c.call("GET", "/api/monitor_flag?token=" + tok)
    ok(d.get("on") is False, "monitor_switch off → 客户端停止采集")
    c.admin("POST", "/api/monitor_switch", {"on": True})

    print("== D. 屏幕广播 ↔ 学生画面转播 互斥（用虚拟机器，不弹真实窗口）==")
    secret = c.secret
    vm_a = register_virtual(c, "VM-BCAST-A", "广播室", "10.99.88.1", secret)
    vm_b = register_virtual(c, "VM-LIVE-B", "直播室", "10.99.88.2", secret)
    # 广播开始
    st, d, _ = c.admin("POST", "/api/broadcast?room=" + urllib.parse.quote("广播室"), f480)
    ok(st == 200 and d.get("ok"), "教师广播帧上传成功")
    st, fl, _ = c.call("GET", "/api/monitor_flag?token=" + vm_a)
    ok(fl.get("broadcast") is True, "广播期间：该房间学生端被告知暂停上传画面", fl)
    st, bf, _ = c.call("GET", "/api/broadcast_flag?room=%s&token=%s"
                       % (urllib.parse.quote("广播室"), vm_a))
    ok(bf.get("broadcast") is True and bf.get("source") == "teacher", "广播标志正确（teacher）")
    bc_path = "/api/broadcast?room=" + urllib.parse.quote("广播室")
    st, b, bh = c.call("GET", bc_path, raw=True)
    ok(st == 200 and b[:2] == b"\xff\xd8", "学生端可拉取教师广播帧")
    etag1 = bh.get("ETag") or bh.get("etag") or ""
    st, _, _ = c.call("GET", bc_path, None, {"If-None-Match": etag1}, raw=True)
    ok(st == 304, "广播帧 ETag 命中 304（同一帧不重复下载）", st)
    c.admin("POST", "/api/broadcast?room=" + urllib.parse.quote("广播室"), f480)
    st, _, bh2 = c.call("GET", bc_path, None, {"If-None-Match": etag1}, raw=True)
    etag2 = bh2.get("ETag") or bh2.get("etag") or ""
    ok(st == 200 and etag2 != etag1, "同一秒内新帧 ETag 变化（毫秒精度，不再卡 1fps）",
       "%s -> %s" % (etag1[:18], etag2[:18]))
    st, d, _ = c.admin("POST", "/api/live_start", {"token": vm_a, "room": "广播室"})
    ok(d.get("ok") is False and "广播" in str(d.get("error", "")),
       "广播进行中拒绝开启学生画面转播", d.get("error"))
    st, d, _ = c.admin("POST", "/api/broadcast_stop", {"rooms": ["广播室"]})
    ok(st == 200 and d.get("ok"), "停止广播成功")
    st, fl, _ = c.call("GET", "/api/monitor_flag?token=" + vm_a)
    ok(fl.get("broadcast") is False, "停播后学生端恢复上传")
    st, bf, _ = c.call("GET", "/api/broadcast_flag?room=%s&token=%s"
                       % (urllib.parse.quote("广播室"), vm_a))
    ok(bf.get("broadcast") is False, "停播后广播标志归零")

    # 转播开始 → 广播自动停转播
    st, d, _ = c.admin("POST", "/api/live_start", {"token": vm_a, "room": "直播室"})
    ok(d.get("ok") is True, "开启学生画面转播成功", d.get("hostname"))
    st, lf, _ = c.call("GET", "/api/live_flag?token=" + vm_a)
    ok(lf.get("live") is True and lf.get("room") == "直播室", "live_flag 返回转播源房间")
    st, fl, _ = c.call("GET", "/api/monitor_flag?token=" + vm_a)
    ok(fl.get("live") is True and abs(float(fl.get("interval", 0)) - 0.45) < 0.01,
       "转播源切到较高采集频率（0.45s）", fl)
    ok(int(fl.get("live_width", 0)) >= 1920 and int(fl.get("live_quality", 0)) >= 82,
       "转播源下发 1920 宽 / JPEG82 采集参数", fl)
    st, stt, _ = c.admin("GET", "/api/live_state")
    ok(any(s.get("token") == vm_a and s.get("room") == "直播室" for s in stt.get("sources", [])),
       "live_state 列出转播源")
    st, bf, _ = c.call("GET", "/api/broadcast_flag?room=%s&token=%s"
                       % (urllib.parse.quote("直播室"), vm_b))
    ok(bf.get("broadcast") is True and bf.get("source") == "student" and bf.get("live_token") == vm_a,
       "同房间学生收到转播标志（source=student）")
    # 老师直接在本房间开广播 → 服务端自动停掉转播
    st, d, _ = c.admin("POST", "/api/broadcast?room=" + urllib.parse.quote("直播室"), f480)
    ok(st == 200 and d.get("ok"), "转播中开屏幕广播成功")
    st, stt, _ = c.admin("GET", "/api/live_state")
    ok(not any(s.get("room") == "直播室" for s in stt.get("sources", [])),
       "广播开始后自动停止该房间的学生转播（互斥）")
    st, bf, _ = c.call("GET", "/api/broadcast_flag?room=%s&token=%s"
                       % (urllib.parse.quote("直播室"), vm_b))
    ok(bf.get("source") == "teacher", "互斥后学生端切回教师广播画面")
    c.admin("POST", "/api/broadcast_stop", {"rooms": ["直播室"]})
    st, d, _ = c.admin("POST", "/api/live_start", {"token": vm_a, "room": "直播室"})
    ok(d.get("ok") is True, "停播后可再次开启转播")
    c.admin("POST", "/api/live_stop", {"rooms": ["直播室"]})
    st, lf, _ = c.call("GET", "/api/live_flag?token=" + vm_a)
    ok(lf.get("live") is False, "live_stop 后转播标志归零")

    # 单机远程控制通道：按 token 下发鼠标/键盘事件，只给目标机器，不串整间教室
    print("== D2. 单机远程控制（双击实时画面后鼠标/键盘控制） ==")
    rc_tk = vm_a
    evs_in = [
        {"t": "cursor", "w": 1920, "h": 1080},
        {"t": "move", "x": 120, "y": 340},
        {"t": "mdown", "x": 120, "y": 340, "btn": "1"},
        {"t": "mup", "x": 120, "y": 340, "btn": "1"},
        {"t": "key", "key": "ctrl+c"},
        {"t": "type", "text": "hello"},
        {"t": "wheel", "delta": -2},
    ]
    st, d, _ = c.admin("POST", "/api/input_push", {"token": rc_tk, "events": evs_in})
    ok(st == 200 and d.get("ok") and int(d.get("seq", 0)) >= len(evs_in),
       "单机控制事件按 token 入队", d)
    st, d, _ = c.call("GET", "/api/input_poll?token=" + rc_tk + "&since=0")
    got = d.get("events", [])
    types = [e.get("t") for e in got]
    ok(len(got) == len(evs_in) and types[:4] == ["cursor", "move", "mdown", "mup"]
       and "key" in types and "type" in types and "wheel" in types,
       "目标学生机拉到完整鼠标/键盘事件", types)
    st, d2, _ = c.call("GET", "/api/input_poll?room=" + urllib.parse.quote("机房1") + "&since=0")
    ok(not any(e.get("t") in ("mdown", "mup", "wheel") for e in d2.get("events", [])),
       "单机控制不会串到整间教室")
    st, stt, _ = c.call("GET", "/api/input_state?token=" + rc_tk)
    ok(int(stt.get("seq", 0)) >= len(evs_in), "input_state 按 token 返回序号", stt)
    c.admin("POST", "/api/input_clear", {"token": rc_tk})
    st, d3, _ = c.call("GET", "/api/input_poll?token=" + rc_tk + "&since=0")
    _t3 = [e.get("t") for e in d3.get("events", [])]
    ok(_t3 in ([], ["reset"]),
       "input_clear 清空单机控制队列（1.0.2 起保留一条 reset 让学生端松开卡住的鼠标键）", _t3)

    print("== E. 辅助通信：键鼠同步 / 举手 / 留言 / 互动 / 资产 / 作业 ==")
    st, d, _ = c.admin("POST", "/api/input_push",
                       {"room": "机房1", "events": [{"t": "cursor", "w": 1920, "h": 1080},
                                                     {"t": "move", "x": 100, "y": 200},
                                                     {"t": "click", "btn": "1"}]})
    ok(st == 200 and d.get("ok"), "键鼠同步：教师端事件下发")
    st, d, _ = c.call("GET", "/api/input_poll?room=%s&since=0" % urllib.parse.quote("机房1"))
    evs = d.get("events") or []
    ok(d.get("seq", 0) >= 1 and any(e.get("t") == "click" for e in evs),
       "键鼠同步：学生端拉到事件", "seq=%s n=%d" % (d.get("seq"), len(evs)))
    st, d, _ = c.call("GET", "/api/input_state?room=%s" % urllib.parse.quote("机房1"))
    ok(d.get("seq", 0) >= 1, "键鼠同步：input_state 返回序号")
    st, d, _ = c.admin("POST", "/api/input_clear", {"room": "机房1"})
    ok(st == 200 and d.get("ok"), "键鼠同步：清空事件")

    st, d, _ = c.call("POST", "/api/handup", {"token": tok})
    ok(st == 200 and d.get("ok"), "学生举手上报")
    st, d, _ = c.admin("GET", "/api/handups")
    ok(any(it.get("token") == tok for it in (d.get("items") or [])), "管理端能看到举手列表")
    st, d, _ = c.admin("POST", "/api/handup_clear", {"token": tok})
    ok(st == 200 and d.get("ok"), "清除举手")

    st, d, _ = c.call("POST", "/api/student_msg",
                      {"token": tok, "text": "老师我这里有问题"})
    ok(st == 200 and d.get("ok"), "学生留言上报")
    st, d, _ = c.admin("GET", "/api/student_msgs")
    ok(any(it.get("token") == tok for it in (d.get("items") or [])), "管理端能看到学生留言")

    c.admin("POST", "/api/enqueue", {"tokens": [tok], "action": "interact",
                                     "payload": {"kind": "signin", "title": "测试签到",
                                                 "options": ["A", "B"], "seconds": 60}})
    st, d, _ = c.call("POST", "/api/interact_reply",
                      {"token": tok, "kind": "signin", "answer": "A"})
    ok(st == 200 and d.get("ok"), "课堂互动：学生提交")
    st, d, _ = c.admin("GET", "/api/interact_state")
    ok(d.get("kind") == "signin" and any(r.get("token") == tok for r in (d.get("replies") or [])),
       "课堂互动：管理端看到回复")

    st, d, _ = c.call("POST", "/api/assets",
                      {"token": tok, "data": {"cpu": "test-cpu", "mem": "8G"}})
    ok(st == 200 and d.get("ok"), "资产信息上报")
    st, d, _ = c.admin("GET", "/api/assets")
    ok(any(it.get("token") == tok for it in (d if isinstance(d, list) else d.get("items", []))),
       "管理端资产列表含该机器")

    body = "hello from student".encode()
    ts, sig = c.client_sig(tok, body)
    st, d, _ = c.call("POST", "/api/submit_upload?token=%s&name=test.txt" % tok, body,
                      {"X-Ts": ts, "X-Sig": sig})
    ok(st == 200 and d.get("ok"), "作业上交（带 HMAC 签名）成功")
    st, subs, _ = c.admin("GET", "/api/submissions")
    hit = [x for x in subs if x.get("hostname") == socket.gethostname()] if isinstance(subs, list) else []
    ok(bool(hit), "作业列表可见上交记录")
    if hit:
        st, b, _ = c.admin("GET", "/api/download_submission?id=%s" % hit[-1]["id"], raw=True)
        ok(st == 200 and b == body, "作业下载内容一致")

    print("== E2. 新增：注册日志去重 / 消息开关 / 白板图形 / 互动题型 / 多选判分 ==")
    # 重复注册不再刷事件栏（老客户端每 5 秒注册也会被服务端去重）
    reg_args = {"secret": c.secret, "hostname": "VM-LOG-TEST", "room": "机房1",
                "ip": "10.99.88.9", "mac": "", "os_info": "test", "serial": ""}
    st, r1, _ = c.call("POST", "/api/register", reg_args)
    st, logs1, _ = c.admin("GET", "/api/logs")
    n1 = sum(1 for r in (logs1 or []) if "注册: VM-LOG-TEST" in str(r.get("msg", "")))
    st, r2, _ = c.call("POST", "/api/register", dict(reg_args, token=r1.get("token", "")))
    st, logs2, _ = c.admin("GET", "/api/logs")
    n2 = sum(1 for r in (logs2 or []) if "注册: VM-LOG-TEST" in str(r.get("msg", "")))
    ok(st == 200 and r2.get("token") == r1.get("token") and n1 >= 1 and n2 == n1,
       "同一台机器重复注册不再重复写事件日志", "before=%d after=%d" % (n1, n2))
    # 学生消息开关
    st, d, _ = c.admin("POST", "/api/student_msg_switch", {"on": False})
    st, h, _ = c.call("GET", "/api/health")
    ok(d.get("ok") and h.get("msg_enabled") is False, "禁止学生消息后 health 下发 msg_enabled=false")
    st, d, _ = c.admin("POST", "/api/student_msg_switch", {"on": True})
    st, h, _ = c.call("GET", "/api/health")
    ok(d.get("ok") and h.get("msg_enabled") is True, "允许学生消息后 msg_enabled=true")

    # 白板：图形/文字字段透传
    c.admin("POST", "/api/board_push", {"clear": True})
    strokes_in = [
        {"c": "#2E7CF6", "w": 3, "n": True, "tool": "rect",
         "pts": [[0.1, 0.2], [0.4, 0.5]]},
        {"c": "#1D2129", "w": 3, "n": True, "tool": "text", "text": "例题1",
         "fs": 28, "pts": [[0.5, 0.3]]},
    ]
    st, d, _ = c.admin("POST", "/api/board_push", {"strokes": strokes_in})
    st, bg, _ = c.call("GET", "/api/board_get")
    gs = bg.get("strokes") or []
    ok(len(gs) == 2 and gs[0].get("tool") == "rect"
       and gs[1].get("tool") == "text" and gs[1].get("text") == "例题1"
       and int(gs[1].get("fs", 0)) == 28,
       "白板图形/文字笔迹字段完整同步", [x.get("tool") for x in gs])

    # 互动：题型/标准答案与抢答输入题
    c.admin("POST", "/api/enqueue", {"tokens": [vm_b], "action": "interact",
                                     "payload": {"kind": "quiz", "title": "2+2=?",
                                                 "options": [], "seconds": 30,
                                                 "mode": "input", "answer": "4"}})
    st, ist, _ = c.admin("GET", "/api/interact_state")
    ok(st == 200 and ist.get("mode") == "input" and ist.get("answer") == "4",
       "抢答输入题：题型与标准答案下发到互动状态", (ist.get("mode"), ist.get("answer")))
    st, d, _ = c.call("POST", "/api/interact_reply",
                      {"token": vm_b, "kind": "quiz", "answer": "4"})
    st, ist, _ = c.admin("GET", "/api/interact_state")
    ok(any(r.get("token") == vm_b and r.get("answer") == "4" for r in (ist.get("replies") or [])),
       "抢答输入题：学生答案入库")

    # 考试：多选题判分 + 手写题答案透传
    paper = {"title": "3.1.39 测试卷", "questions": [
        {"type": "multi", "title": "多选测试", "options": ["甲", "乙", "丙"],
         "answer": "AC", "score": 5},
        {"type": "hand", "title": "手写测试", "options": [], "answer": "", "score": 5},
    ]}
    st, pr, _ = c.admin("POST", "/api/paper_save", {"paper": paper})
    pid = pr.get("id")
    st, d, _ = c.admin("POST", "/api/exam_start", {"paper_id": pid, "seconds": 120})
    st, d, _ = c.call("POST", "/api/exam_submit",
                      {"token": vm_b, "answers": [
                          {"no": 1, "answer": "CA"},
                          {"no": 2, "answer": "data:image/png;base64,AAAA"}]})
    st, er, _ = c.admin("GET", "/api/exam_result")
    row = next((x for x in (er.get("rows") or []) if x.get("token") == vm_b), {})
    det = row.get("detail") or []
    ok(row.get("score") == 5 and len(det) == 2 and det[0].get("ok") is True
       and det[1].get("ok") is None,
       "多选题按字母集合判分（CA 与 AC 等价），手写题不自动判分",
       (row.get("score"), [d.get("ok") for d in det]))
    c.admin("POST", "/api/exam_stop", {})

    print("== E3. 上传进度：上传中实时可见，完成后自动清除 ==")
    import http.client
    st, before, _ = c.admin("GET", "/api/submissions_latest")
    ok(isinstance(before, dict) and "max_id" in before and "count" in before,
       "/api/submissions_latest 返回最新编号与总数", before)
    body = b"P" * (2 * 1024 * 1024)
    ts, sig = c.client_sig(vm_b, body)
    q = urllib.parse.urlencode({"token": vm_b, "name": "progress-test.bin"})
    conn = http.client.HTTPConnection("127.0.0.1", 18800, timeout=15)
    conn.putrequest("POST", "/api/submit_upload?" + q)
    conn.putheader("Content-Type", "application/octet-stream")
    conn.putheader("Content-Length", str(len(body)))
    conn.putheader("X-Ts", ts)
    conn.putheader("X-Sig", sig)
    conn.endheaders()
    conn.send(body[:1024 * 1024])        # 先发一半，模拟大文件上传中
    time.sleep(0.4)
    st, ups, _ = c.admin("GET", "/api/submit_progress")
    hit = None
    if isinstance(ups, list):
        hit = next((x for x in ups if x.get("filename") == "progress-test.bin"), None)
    ok(hit is not None and int(hit.get("total", 0)) == len(body)
       and 0 < int(hit.get("done", 0)) <= len(body)
       and int(hit.get("percent", 0)) >= 25
       and hit.get("hostname") == "VM-LIVE-B",
       "上传中 /api/submit_progress 返回实时字节进度（含机器名/百分比）", hit)
    conn.send(body[1024 * 1024:])        # 发完剩余
    resp = conn.getresponse()
    rb = json.loads(resp.read().decode("utf-8", "ignore") or "{}")
    conn.close()
    ok(resp.status == 200 and rb.get("ok"), "分块发完上传成功", (resp.status, rb))
    st, ups2, _ = c.admin("GET", "/api/submit_progress")
    ok(isinstance(ups2, list) and not any(x.get("filename") == "progress-test.bin"
                                          for x in ups2),
       "上传完成后进度条目自动清除（老师端进度条消失、列表出现新行）", ups2)
    st, after, _ = c.admin("GET", "/api/submissions_latest")
    ok(int(after.get("max_id", 0)) > int(before.get("max_id", 0))
       and int(after.get("count", 0)) == int(before.get("count", 0)) + 1,
       "新提交后最新编号与总数递增（供教师端跨页面提醒）", (before, after))

    srv.terminate()
    PROCS.remove(srv)

    print("== F. 本机保护（教师机上装的客户端不上墙 / 不收广播 / 不被转播）==")
    srv2, c2, data2, _w2 = start_server("local", LOC_PORT, LOC_DPORT, no_local_guard=False)
    PROCS.append(srv2)
    CUR_DATA = data2
    login(c2, data2)
    # 本机局域网地址（服务端识别"装在管理端本机上的客户端"用的就是它）
    try:
        lan_ip = socket.gethostbyname_ex(socket.gethostname())[2][0]
    except Exception:
        lan_ip = "127.0.0.1"
    tk_local = register_virtual(c2, "TEACHER-PC", "机房1", lan_ip, c2.secret)
    tk_remote = register_virtual(c2, "STU-REMOTE", "机房1", "10.99.77.5", c2.secret)
    st, rows, _ = c2.admin("GET", "/api/machines")
    by = {r["token"]: r for r in rows}
    ok(by.get(tk_local, {}).get("local") == 1 and by.get(tk_remote, {}).get("local") == 0,
       "机器列表标记本机客户端 local=1，普通学生机 local=0")
    st, fl, _ = c2.call("GET", "/api/monitor_flag?token=" + tk_local)
    ok(fl.get("local") is True and fl.get("on") is False, "本机客户端不上墙（monitor_flag on=false）")
    st, fl, _ = c2.call("GET", "/api/monitor_flag?token=" + tk_remote)
    ok(not fl.get("local") and fl.get("on") is True, "普通学生机正常采集")
    c2.admin("POST", "/api/broadcast?room=" + urllib.parse.quote("机房1"), f480)
    st, bf, _ = c2.call("GET", "/api/broadcast_flag?room=%s&token=%s"
                        % (urllib.parse.quote("机房1"), tk_local))
    ok(bf.get("local") is True and bf.get("broadcast") is False,
       "本机客户端不接收广播（不会出现教师机镜像自己）")
    st, bf, _ = c2.call("GET", "/api/broadcast_flag?room=%s&token=%s"
                        % (urllib.parse.quote("机房1"), tk_remote))
    ok(bf.get("broadcast") is True and not bf.get("local"), "普通学生机正常接收广播")
    st, fl, _ = c2.call("GET", "/api/monitor_flag?token=" + tk_remote)
    ok(fl.get("broadcast") is True, "普通学生机广播期间暂停上传缩略图")
    c2.admin("POST", "/api/broadcast_stop", {"rooms": ["机房1"]})
    st, d, _ = c2.admin("POST", "/api/live_start", {"token": tk_local, "room": "机房1"})
    ok(d.get("ok") is False, "本机客户端不能被当转播源", d.get("error"))
    st, d, _ = c2.admin("POST", "/api/live_start", {"token": tk_remote, "room": "机房1"})
    ok(d.get("ok") is True, "普通学生机可正常转播")
    # 3.1.85：管理端与学生端互斥——控制指令/键鼠事件/远程开机都排除本机
    st, d, _ = c2.admin("POST", "/api/enqueue",
                        {"tokens": [tk_local], "action": "input_block", "payload": {}})
    ok(st == 409 and "互斥" in str(d.get("error", "")),
       "控制指令拒绝下发给管理端本机（不会锁死教师机键鼠）", d.get("error"))
    st, d, _ = c2.admin("POST", "/api/enqueue",
                        {"tokens": [tk_local, tk_remote], "action": "message",
                         "payload": {"text": "hi"}})
    ok(st == 200 and len(d.get("ids") or []) == 1 and d.get("skipped_local") == 1,
       "混合勾选只下发给学生机、忽略管理端本机", d)
    st, d, _ = c2.admin("POST", "/api/input_push",
                        {"tokens": [tk_local, tk_remote],
                         "events": [{"t": "move", "x": 3, "y": 4}]})
    ok(st == 200 and d.get("streams") == 1 and d.get("skipped_local") == 1,
       "键鼠同步事件不推给管理端本机（教师机不会自己回放）", d)
    st, d, _ = c2.admin("POST", "/api/wake", {"tokens": [tk_local]})
    ok(st == 409 and "互斥" in str(d.get("error", "")),
       "远程开机也排除管理端本机", d.get("error"))
    # 3.1.85：休眠不算离线，重新心跳恢复在线
    c2.call("POST", "/api/heartbeat", {"token": tk_remote, "sleeping": True})
    st, rows, _ = c2.admin("GET", "/api/machines")
    slp = next((r for r in rows if r.get("token") == tk_remote), {})
    ok(slp.get("state") == "sleeping" and slp.get("sleeping") == 1,
       "学生机休眠时状态为 sleeping（不是离线）", slp.get("state"))
    c2.call("POST", "/api/offline", {"token": tk_remote})
    st, rows, _ = c2.admin("GET", "/api/machines")
    off = next((r for r in rows if r.get("token") == tk_remote), {})
    ok(off.get("state") == "offline" and off.get("online") == 0,
       "学生机正常关机后状态才是 offline", off.get("state"))
    srv2.terminate()
    PROCS.remove(srv2)

    print("")
    print("结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    for n in NOTES:
        print("  说明：%s" % n)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        cleanup()
    sys.exit(rc)
