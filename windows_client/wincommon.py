# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""Windows 教学一体机客户端 - 公共模块（路径、配置、HTTP 长连接、签名、日志）。

只用 Python 标准库，不依赖 requests，保证 Windows 上装了 Python 3 就能跑。
"""
import hashlib
import hmac
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

IS_WIN = os.name == "nt"

APP_DIR = os.path.dirname(os.path.abspath(__file__))
# 测试时可把配置/数据目录指到临时目录，不碰程序目录
DATA_DIR = os.environ.get("LABPROTECT_WIN_DATA") or os.path.join(APP_DIR, "data")
CONF_PATH = os.environ.get("LABPROTECT_WIN_CONF") or os.path.join(APP_DIR, "labprotect.conf")
TOKEN_FILE = os.path.join(DATA_DIR, "token")
AUTH_FILE = os.path.join(DATA_DIR, "auth")
LOG_FILE = os.path.join(DATA_DIR, "agent.log")
LOCK_FILE = os.path.join(DATA_DIR, "agent.pid")
LOCKER_PID_FILE = os.path.join(DATA_DIR, "locker.pid")
BROADCAST_PID_FILE = os.path.join(DATA_DIR, "broadcast.pid")
DONE_CMDS_FILE = os.path.join(DATA_DIR, "done_cmds.json")
LOCKER_SCRIPT = os.path.join(APP_DIR, "winui.py")
BROADCAST_SCRIPT = os.path.join(APP_DIR, "winbroadcast.py")
SETUP_SCRIPT = os.path.join(APP_DIR, "setup_gui.py")

SALT = "labprotect2026"
PBKDF2_ROUNDS = 120000

_LOG_LOCK = threading.Lock()


def app_version():
    """版本号：优先读取同目录 VERSION（构建/同步时写入），缺省 1.0.8。"""
    try:
        with open(os.path.join(APP_DIR, "VERSION"), "r", encoding="utf-8") as f:
            v = f.read().strip()
        if v:
            return v
    except Exception:
        pass
    return "1.0.8"


def ensure_dirs():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
    except Exception:
        pass


def log(msg):
    """写 data/agent.log（带时间），超过 2MB 自动轮转一份 .1。"""
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), str(msg).rstrip())
    try:
        ensure_dirs()
        with _LOG_LOCK:
            if os.path.isfile(LOG_FILE) and os.path.getsize(LOG_FILE) > 2 * 1024 * 1024:
                old = LOG_FILE + ".1"
                try:
                    if os.path.exists(old):
                        os.remove(old)
                    os.replace(LOG_FILE, old)
                except Exception:
                    pass
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass
    try:
        if sys.stdout is not None and getattr(sys.stdout, "isatty", lambda: False)():
            print(line, end="")
    except Exception:
        pass


def load_conf():
    try:
        with open(CONF_PATH, "r", encoding="utf-8") as f:
            d = json.load(f) or {}
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    return d


def save_conf(server, room, secret, extra=None):
    d = {"server": str(server or "").strip().rstrip("/"),
         "room": str(room or "机房1").strip() or "机房1",
         "secret": str(secret or "").strip()}
    if extra and isinstance(extra, dict):
        d.update(extra)
    try:
        tmp = CONF_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONF_PATH)
        return True
    except Exception as e:
        log("保存配置失败: %s" % e)
        return False


def conf_valid(d):
    import re
    srv = str((d or {}).get("server") or "").strip()
    return bool(re.match(r"^https?://[0-9A-Za-z._\-]+(:\d{1,5})?/?$", srv))


def get_token():
    """本机固定 token（持久化在 data/token），管理端按它认这台机器。"""
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            t = f.read().strip()
        if t:
            return t
    except Exception:
        pass
    ensure_dirs()
    t = uuid.uuid4().hex
    try:
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            f.write(t)
    except Exception:
        pass
    return t


def get_auth_hash():
    try:
        with open(AUTH_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def save_auth_hash(h):
    h = str(h or "").strip()
    if not h:
        return
    try:
        ensure_dirs()
        with open(AUTH_FILE, "w", encoding="utf-8") as f:
            f.write(h)
    except Exception:
        pass


def auth_hash(password):
    """与管理端 common/security.make_hash 一致的 PBKDF2 哈希。"""
    dk = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"),
                             SALT.encode("utf-8"), PBKDF2_ROUNDS)
    return "pbkdf2$%d$%s$%s" % (PBKDF2_ROUNDS, SALT.encode("utf-8").hex(), dk.hex())


def sign_client(secret, token, ts, body):
    """与管理端 common/security.sign_client 完全一致：
    HMAC-SHA256(secret, f"{token}|{ts}|" + body) 的 hex。
    """
    if isinstance(body, str):
        body = body.encode("utf-8")
    msg = ("%s|%s|" % (token, ts)).encode("utf-8") + body
    return hmac.new(str(secret).encode("utf-8"), msg, hashlib.sha256).hexdigest()


def sig_headers(secret, token, body):
    ts = "%.3f" % time.time()
    return {"X-Ts": ts, "X-Sig": sign_client(secret, token, ts, body)}


# ---------------- HTTP（线程内复用长连接，避免每次新建 TCP） ----------------
_TLS = threading.local()


def _split_server(server):
    u = str(server or "").strip().rstrip("/")
    if not u.startswith("http://") and not u.startswith("https://"):
        u = "http://" + u
    p = urllib.parse.urlsplit(u)
    return p.hostname or "127.0.0.1", p.port or (443 if p.scheme == "https" else 80)


def _get_conn(server, timeout):
    key = str(server or "").strip().rstrip("/")
    host, port = _split_server(key)
    c = getattr(_TLS, "conn", None)
    if c is not None and getattr(_TLS, "key", None) == (key, timeout):
        return c
    if c is not None:
        try:
            c.close()
        except Exception:
            pass
    c = http.client.HTTPConnection(host, port, timeout=timeout)
    _TLS.conn = c
    _TLS.key = (key, timeout)
    return c


def _drop_conn():
    c = getattr(_TLS, "conn", None)
    _TLS.conn = None
    _TLS.key = None
    if c is not None:
        try:
            c.close()
        except Exception:
            pass


def http_request(server, method, path, obj=None, headers=None, raw=None,
                 timeout=8.0, retry=True):
    """发请求到管理端，返回 (status, body_bytes)。失败抛异常。

    连接复用（HTTP/1.1 keep-alive）；服务端关闭连接时自动重连重试一次。
    """
    base = str(server or "").strip().rstrip("/")
    url_path = path if path.startswith("/") else "/" + path
    hdr = {"Connection": "keep-alive"}
    if headers:
        hdr.update(headers)
    body = None
    if raw is not None:
        body = raw if isinstance(raw, (bytes, bytearray)) else str(raw).encode("utf-8")
    elif obj is not None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        hdr.setdefault("Content-Type", "application/json")
    elif method.upper() == "POST":
        body = b""
    last = None
    for attempt in range(2 if retry else 1):
        try:
            conn = _get_conn(base, timeout)
            conn.request(method.upper(), url_path, body=body, headers=hdr)
            resp = conn.getresponse()
            data = resp.read()
            status = resp.status
            # 服务端返回 Connection: close 或非 keep-alive 时下次重建
            if (resp.getheader("Connection") or "").lower() == "close":
                _drop_conn()
            return status, data
        except Exception as e:
            last = e
            _drop_conn()
            if attempt == 0:
                continue
            raise
    raise last


def http_json(server, method, path, obj=None, headers=None, timeout=8.0):
    """返回 (status, dict)。解析失败时 dict 为 {"_text": ...}。"""
    st, data = http_request(server, method, path, obj=obj, headers=headers, timeout=timeout)
    try:
        return st, json.loads(data.decode("utf-8", "replace") or "{}")
    except Exception:
        return st, {"_text": data[:200].decode("utf-8", "replace")}


def signed_post(server, secret, token, path, obj, timeout=8.0):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    hdr = {"Content-Type": "application/json"}
    hdr.update(sig_headers(secret, token, body))
    return http_request(server, "POST", path, raw=body, headers=hdr, timeout=timeout)


def signed_post_json(server, secret, token, path, obj, timeout=8.0):
    st, data = signed_post(server, secret, token, path, obj, timeout=timeout)
    try:
        return st, json.loads(data.decode("utf-8", "replace") or "{}")
    except Exception:
        return st, {"_text": data[:200].decode("utf-8", "replace")}


def download_to_file(server, path, dest, timeout=600.0, progress=None):
    """流式下载到 dest（临时文件 + 替换），返回 (ok, msg)。"""
    base = str(server or "").strip().rstrip("/")
    try:
        host, port = _split_server(base)
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", path if path.startswith("/") else "/" + path)
        r = conn.getresponse()
        if r.status != 200:
            conn.close()
            return False, "HTTP %d" % r.status
        tmp = dest + ".part"
        total = int(r.getheader("Content-Length") or 0)
        got = 0
        with open(tmp, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if progress:
                    progress(got, total)
        conn.close()
        os.replace(tmp, dest)
        return True, "ok"
    except Exception as e:
        return False, str(e)


def proxy_free_opener():
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def local_ip(server=""):
    """取本机访问管理端所用网卡的 IP（与注册/心跳上报一致）。"""
    try:
        if server:
            host, port = _split_server(server)
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((host, port))
                ip = s.getsockname()[0]
                if ip and not ip.startswith("127."):
                    return ip
            finally:
                s.close()
    except Exception:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def local_mac():
    try:
        n = uuid.getnode()
        if (n >> 40) % 2 == 1:      # 随机保护位：取不到真实 MAC
            return ""
        return ":".join("%02X" % ((n >> (i * 8)) & 0xFF) for i in range(5, -1, -1))
    except Exception:
        return ""


def run_hidden(args, timeout=30, shell=False):
    """执行外部命令（Windows 不弹黑窗），返回 (rc, stdout+stderr)。"""
    kw = {}
    if IS_WIN:
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        if shell:
            r = subprocess.run(args, shell=True, capture_output=True, timeout=timeout, **kw)
        else:
            r = subprocess.run(list(args), capture_output=True, timeout=timeout, **kw)
        out = (r.stdout or b"") + (r.stderr or b"")
        try:
            txt = out.decode("gbk", "ignore") if IS_WIN else out.decode("utf-8", "ignore")
        except Exception:
            txt = out.decode("utf-8", "ignore")
        return r.returncode, txt
    except Exception as e:
        return -1, str(e)


def kill_pid(pid):
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if IS_WIN:
        rc, _ = run_hidden(["taskkill", "/PID", str(pid), "/F", "/T"], timeout=8)
        return rc == 0
    try:
        os.kill(pid, 9)
        return True
    except Exception:
        return False


def read_pid_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            s = f.read().strip().split()[0]
        return int(s)
    except Exception:
        return 0


def write_pid_file(path, pid=None):
    try:
        ensure_dirs()
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(int(pid or os.getpid())))
    except Exception:
        pass


def pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 0:
            return False
    except Exception:
        return False
    if IS_WIN:
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return bool(ok and code.value == 259)  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def spawn_detached(args):
    """后台启动子进程（Windows 不弹控制台窗口）。返回 Popen 或 None。"""
    kw = {}
    if IS_WIN:
        kw["creationflags"] = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW|DETACHED_PROCESS
    try:
        return subprocess.Popen(list(args), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    except Exception as e:
        log("启动子进程失败 %s: %s" % (args[:2], e))
        return None
