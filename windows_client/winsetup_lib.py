# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""Windows 客户端配置 / 自动发现 / 快捷方式 / 开机自启 辅助库（供 setup_gui.py 与自检用）。"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse

import wincommon as wc
from wincommon import log

MAGIC = b"LABPROTECT_DISCOVER"
UDP_PORT = int(os.environ.get("LABPROTECT_DISCOVER_PORT", "8601"))
MCAST_GROUP = os.environ.get("LABPROTECT_MCAST", "239.255.77.88")
HTTP_PORTS = [8600, UDP_PORT]
SERVICE = "labprotect-manager"


def normalize_server(s):
    s = str(s or "").strip().rstrip("/")
    if not s:
        return ""
    if not s.startswith("http://") and not s.startswith("https://"):
        s = "http://" + s
    return s


def check_health(server, timeout=3.0):
    """探测是否为课堂管理端，返回 (ok, dict)。"""
    server = normalize_server(server)
    if not server:
        return False, {"error": "请填写管理端地址"}
    try:
        st, d = wc.http_json(server, "GET", "/api/health", timeout=timeout)
    except Exception as e:
        return False, {"error": "连不上管理端：%s" % e}
    if st != 200 or d.get("service") != SERVICE:
        return False, {"error": "该地址不是课堂管理端（HTTP %s）" % st}
    return True, d


def fetch_secret(server, password=None, timeout=8.0):
    """用管理员密码登录管理端并换取客户端安装密钥。

    返回 (ok, secret, auth_hash, msg)。密码为空时提示。
    """
    server = normalize_server(server)
    ok, d = check_health(server, timeout=min(timeout, 4.0))
    if not ok:
        return False, "", "", d.get("error") or "连接失败"
    if not password:
        return False, "", "", "请填写管理员密码（或填写安装密钥）"
    try:
        st, r = wc.http_json(server, "POST", "/api/login", {"password": password},
                             timeout=timeout)
    except Exception as e:
        return False, "", "", "登录请求失败：%s" % e
    if st != 200 or not r.get("token"):
        return False, "", "", (r.get("error") or "管理员密码不正确")
    tok = r["token"]
    try:
        st2, s = wc.http_json(server, "GET", "/api/client_secret",
                              headers={"Authorization": "Bearer " + tok},
                              timeout=timeout)
    except Exception as e:
        return False, "", "", "获取安装密钥失败：%s" % e
    secret = str((s or {}).get("secret") or "")
    if st2 != 200 or not secret:
        return False, "", "", (s.get("error") or "获取安装密钥失败")
    return True, secret, wc.auth_hash(password), "ok"


def probe_discover(host, port=8600, timeout=1.5):
    """向某个地址的 /api/discover 查询管理端信息。"""
    try:
        st, d = wc.http_json("http://%s:%d" % (host, int(port)), "GET",
                             "/api/discover", timeout=timeout)
    except Exception:
        return None
    if st != 200 or not isinstance(d, dict) or d.get("service") != SERVICE:
        return None
    d = dict(d)
    d["server"] = normalize_server("http://%s:%d" % (d.get("host") or host,
                                                    int(d.get("port") or port)))
    d["via"] = "http:%s" % host
    return d


def udp_discover(timeout=1.8):
    """UDP 广播 + 组播寻找管理端，返回候选列表。"""
    out = []
    seen = set()
    try:
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sk.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        except Exception:
            pass
        sk.settimeout(0.3)
        targets = [("255.255.255.255", UDP_PORT), (MCAST_GROUP, UDP_PORT)]
        end = time.time() + timeout
        sent = 0.0
        while time.time() < end:
            if time.time() - sent > 0.45:
                sent = time.time()
                for t in targets:
                    try:
                        sk.sendto(MAGIC + b" v1", t)
                    except Exception:
                        pass
            try:
                data, addr = sk.recvfrom(2048)
            except socket.timeout:
                continue
            except Exception:
                break
            try:
                d = json.loads(data.decode("utf-8", "replace"))
            except Exception:
                continue
            if not isinstance(d, dict) or d.get("service") != SERVICE:
                continue
            info = dict(d)
            info["server"] = normalize_server("http://%s:%d" % (
                d.get("host") or addr[0], int(d.get("port") or 8600)))
            info.setdefault("via", "udp:%s" % addr[0])
            if info["server"] not in seen:
                seen.add(info["server"])
                out.append(info)
        sk.close()
    except Exception:
        pass
    return out


def _scan_subnet(timeout=0.4):
    """扫描本机 /24 的 8600/8601 端口（UDP 被交换机挡住时兜底），并发执行。"""
    import concurrent.futures
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            base = ".".join(ip.split(".")[:3])
            ips = ["%s.%d" % (base, i) for i in range(1, 255)]
    except Exception:
        return []
    cands = [ip for ip in ips if not ip.endswith(".0")]
    if not cands:
        return []
    # 只探 8600/8601：TCP 连接一下快速过滤，再对开放端口查 /api/discover
    found = []

    def _probe(ip):
        for port in (8600, 8601):
            try:
                sk = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sk.settimeout(timeout)
                if sk.connect_ex((ip, port)) == 0:
                    sk.close()
                    d = probe_discover(ip, port, timeout=1.0)
                    if d:
                        return d
                    # 8601 是发现门牌：回答 /api/discover 里带 port
                    return None
                sk.close()
            except Exception:
                pass
        return None

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
            for r in ex.map(_probe, cands):
                if r:
                    found.append(r)
    except Exception:
        pass
    return found


def discover_servers(timeout=1.8, scan=True):
    """综合发现：本机 + UDP/组播 + 同网段扫描，返回管理端候选列表。"""
    out = []
    seen = set()

    def add(d):
        if not d:
            return
        srv = d.get("server")
        if srv and srv not in seen:
            seen.add(srv)
            out.append(d)

    local = probe_discover("127.0.0.1", 8600, timeout=1.0)
    if local:
        add(local)
    for d in udp_discover(timeout=timeout):
        add(d)
    if scan and not out:
        for d in _scan_subnet():
            add(d)
    return out


# ---------------- Windows 快捷方式 / 开机自启 ----------------
def _pythonw():
    exe = sys.executable or ""
    if wc.IS_WIN and exe.lower().endswith("python.exe"):
        cand = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.isfile(cand):
            return cand
    return exe


def _ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def _run_ps(script, timeout=20):
    if not wc.IS_WIN:
        return False, "非 Windows 环境跳过"
    try:
        import base64
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-EncodedCommand", enc],
                           capture_output=True, timeout=timeout,
                           creationflags=0x08000000)
        return r.returncode == 0, (r.stdout or b"").decode("gbk", "ignore") + \
            (r.stderr or b"").decode("gbk", "ignore")
    except Exception as e:
        return False, str(e)


def shortcut_paths():
    """返回 (桌面广播快捷方式, 桌面配置快捷方式, 启动文件夹自启快捷方式) 路径（Windows）。"""
    if not wc.IS_WIN:
        return ("", "", "")
    home = os.path.expanduser("~")
    desk = os.path.join(home, "Desktop")
    # 中文系统“桌面”可能是重定向目录，优先用注册表 Shell Folders 或回退
    if not os.path.isdir(desk):
        desk = os.path.join(home, "桌面")
    startup = os.path.join(os.environ.get("APPDATA", ""),
                           r"Microsoft\Windows\Start Menu\Programs\Startup")
    return (os.path.join(desk, "ClassProtect-Broadcast.lnk"),
            os.path.join(desk, "ClassProtect-Setup.lnk"),
            os.path.join(startup, "ClassProtect-Auto.lnk"))


def create_shortcuts():
    """在桌面建 ClassProtect-Broadcast / ClassProtect-Setup 快捷方式，并设置开机自启。"""
    if not wc.IS_WIN:
        return False, "非 Windows 环境跳过"
    pyw = _pythonw()
    args_b = '"%s"' % os.path.join(wc.APP_DIR, "winbroadcast.py")
    args_s = '"%s"' % os.path.join(wc.APP_DIR, "setup_gui.py")
    args_a = '"%s" --silent' % os.path.join(wc.APP_DIR, "agent_win.py")
    script = r'''
$ws = New-Object -ComObject WScript.Shell
$desk = [Environment]::GetFolderPath('Desktop')
$startup = [Environment]::GetFolderPath('Startup')
function Make-Lnk($path, $target, $arguments, $wd, $desc) {
  $s = $ws.CreateShortcut($path)
  $s.TargetPath = $target
  $s.Arguments = $arguments
  $s.WorkingDirectory = $wd
  $s.Description = $desc
  $s.Save()
}
Make-Lnk (Join-Path $desk 'ClassProtect-Broadcast.lnk') %s %s %s '屏幕广播（课堂管理系统）'
Make-Lnk (Join-Path $desk 'ClassProtect-Setup.lnk') %s %s %s '课堂客户端配置'
Make-Lnk (Join-Path $startup 'ClassProtect-Auto.lnk') %s %s %s '课堂客户端开机自启'
Write-Output 'OK'
''' % (_ps_quote(pyw), _ps_quote(args_b), _ps_quote(wc.APP_DIR),
       _ps_quote(pyw), _ps_quote(args_s), _ps_quote(wc.APP_DIR),
       _ps_quote(pyw), _ps_quote(args_a), _ps_quote(wc.APP_DIR))
    ok, out = _run_ps(script)
    if ok and "OK" in out:
        return True, "已创建桌面快捷方式并设置开机自启"
    return False, "创建快捷方式失败：%s" % (out.strip()[:160] or "PowerShell 不可用")


def remove_autostart():
    """取消开机自启（删除启动文件夹里的自启快捷方式）。"""
    if not wc.IS_WIN:
        return True, "非 Windows 环境跳过"
    try:
        _d, _s, auto = shortcut_paths()
        if auto and os.path.isfile(auto):
            os.remove(auto)
        return True, "已取消开机自启"
    except Exception as e:
        return False, "取消开机自启失败：%s" % e


def autostart_enabled():
    if not wc.IS_WIN:
        return False
    try:
        _d, _s, auto = shortcut_paths()
        return bool(auto and os.path.isfile(auto))
    except Exception:
        return False


def kill_running_agent():
    """结束正在运行的后台 agent（配置窗口“取消自启并退出系统”用）。"""
    pid = wc.read_pid_file(wc.LOCK_FILE)
    kill = False
    if pid and wc.pid_alive(pid):
        kill = wc.kill_pid(pid)
    # 兜底：按命令行匹配同目录的 agent_win.py
    if wc.IS_WIN:
        try:
            target = os.path.join(wc.APP_DIR, "agent_win.py").replace("'", "''")
            ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "
                  "'*%s*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
                  % target)
            _run_ps(ps, timeout=12)
            kill = True
        except Exception:
            pass
    return kill


def start_agent():
    """后台启动 agent_win.py（pythonw，无黑窗）。"""
    if not wc.IS_WIN:
        return None
    pid = wc.read_pid_file(wc.LOCK_FILE)
    if pid and wc.pid_alive(pid):
        return None
    return wc.spawn_detached([_pythonw(), os.path.join(wc.APP_DIR, "agent_win.py"), "--silent"])
