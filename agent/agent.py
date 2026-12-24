# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
机房系统还原系统 - 客户端 Agent 服务 v3
新增：锁屏/解锁、消息弹窗、远程关机/重启、USB存储管控、文件分发、分组、
      危险命令密码校验、监控截图、广播教学接收、上网控制、考试模式、
      IP配置、资产管理、多点还原、一步到位批量软件运维（装/更新/卸载自动保存还原点）、
      批量启动软件、键鼠同步（鼠标跟随/同步点击/按键/同输文字）
配置: /etc/labprotect.conf  {"server":"http://IP:8600","room":"机房1"}
鉴权: /var/.labprotect/auth  (管理密码哈希，安装时写入，仅 root 可读)
"""
import os
import glob
import re
import sys
import shlex
import json
import time
import shutil
import socket
import tempfile
import threading
import subprocess
import platform
import signal

import requests

# 学生机与管理端在同一局域网，禁用系统代理避免注册/心跳被误路由。
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
requests.Session.trust_env = False

_HTTP_LOCAL = threading.local()


def _sess():
    """按线程复用同一个 requests.Session（HTTP 长连接）。

    以前每个 requests.get/post 都会新建 Session + 新建 TCP 连接：
    两个键鼠轮询线程(60ms) 每秒新开 30+ 条连接，麒麟内核每次 setsockopt 都会
    printk 一行 `TCP: do_tcp_setsockopt`（见 journalctl -k），几分钟刷出上万行
    内核日志，还伴随 journald 磁盘写与连接建立开销 —— 学生机整机发卡、鼠标/点击
    延迟明显（尤其教师端一装好、学生端连上服务开始轮询后）。
    复用长连接后每个线程只在开始建连一次。
    """
    s = getattr(_HTTP_LOCAL, "sess", None)
    if s is None:
        s = requests.Session()
        try:
            s.trust_env = False
        except Exception:
            pass
        _HTTP_LOCAL.sess = s
    return s

import protect
from security import sign_client  # 与 common/security.py 同文件，安装时拷入本目录
try:
    import wlinput as _wlinput        # Wayland（KWin fake_input）输入注入后端
except Exception:
    _wlinput = None
try:
    import evdevlock as _evdevlock    # evdev EVIOCGRAB 物理键鼠锁定（Wayland 通用）
except Exception:
    _evdevlock = None

# 路径允许用环境变量覆盖：安装后就是这几个固定位置，
# 但自动化测试要能在不碰系统目录的前提下把整条链路跑通
# （"只在开发机上测过、换台机器就不能用"就是这么来的）。
CONF = os.environ.get("LABPROTECT_CONF", "/etc/labprotect.conf")
TOKEN_FILE = os.environ.get("LABPROTECT_TOKEN_FILE", "/var/.labprotect/token")
AUTH_FILE = os.environ.get("LABPROTECT_AUTH", "/var/.labprotect/auth")
LOCKER_DIR = "/opt/labprotect"
# 系统挂起前的标记（systemd 休眠钩子写入；恢复后删除）。心跳带上它，
# 管理端据此显示“休眠中（可唤醒）”而不是离线。
SLEEP_FLAG_FILE = os.environ.get("LABPROTECT_SLEEP_FLAG", "/run/labprotect/sleeping")
# 管理端本机模式：心跳响应 local=true 时打开（管理端所在电脑上的客户端与学生端互斥）
_LOCAL_MODE = [False]

# 启动任何子程序（viewer/locker/studentbar/消息框/aux）都必须用包内自带运行时。
# 麒麟最小安装的系统 python3 往往连 requests 都没有、更没有 PyQt5，子进程一启动
# 就 ImportError；以前 stderr 又被重定向到 /dev/null，所以完全无声。这正是
# 「屏幕广播学生接不到画面」的根因：viewer.py 从来没有真正起来过。
# （agent 主服务由 systemd 用 labprotect-py 启动，所以注册/心跳都正常，
#   只有这些另起的子进程全挂了，问题才显得这么隐蔽。）
_PY_SELF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "labprotect-py")
PY_BIN = (_PY_SELF if os.path.isfile(_PY_SELF)
          else ("/opt/labprotect/labprotect-py"
                if os.path.isfile("/opt/labprotect/labprotect-py") else "python3"))


USB_BLACKLIST = "/etc/modprobe.d/labprotect-usb-blacklist.conf"
HOSTS_FILE = "/etc/hosts"
WEB_BEGIN = "# >>> labprotect 网页限制（管理端下发，请勿手改）>>>"
WEB_END = "# <<< labprotect 网页限制 <<<"
APP_BLOCK_FILE = "/var/.labprotect/blocked_apps"
APP_DIR = "/opt/labshare"
NET_BLOCK_RULE = "iptables -C OUTPUT ! -d 192.168.0.0/16 -j REJECT 2>/dev/null"
NET_ALLOW_MARK = "-m comment --comment labprotect-net"
# 断外网时放通的地址：管理端所在 /24 + 本机所在 /24（不再假定 192.168 网段）
NET_ALLOW = ["127.0.0.0/8"]


def client_secret():
    """安装密钥：安装时由管理端下发写入配置，缺失则退回空串（老版本兼容）。

    这里额外挡一下"配置被写坏"的情况：如果密钥是 --auto / --server 这种
    命令行参数（历史故障），当成空串处理，让注册明确失败并留下失败记录，
    而不是拿着垃圾值反复重试、让人看不出问题。
    """
    s = load_conf().get("secret", "") or ""
    if s.startswith("--"):
        note_error("配置里的安装密钥是无效值（%s），配置可能被写坏了，"
                   "请重新运行配置向导" % s[:16])
        return ""
    return s


def sig_headers(token, body: bytes):
    ts = f"{time.time():.3f}"
    return {"X-Ts": ts, "X-Sig": sign_client(client_secret(), token, ts, body)}


def signed_post(server, token, path, obj, timeout=5):
    """带客户端签名的 JSON POST（学生端心跳/关机/休眠通知用）。"""
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return _sess().post(f"{server}{path}", data=body,
                         headers={"Content-Type": "application/json",
                                  **sig_headers(token, body)},
                         timeout=timeout)


def is_local_mode():
    """本机是否被管理端标记为“管理端所在电脑”（与学生端互斥）。"""
    if os.environ.get("LABPROTECT_FORCE_LOCAL", "") == "1":
        return True
    return bool(_LOCAL_MODE[0])


def sleeping_flag():
    try:
        return os.path.exists(SLEEP_FLAG_FILE)
    except Exception:
        return False


def notify_offline(server=None, token=None):
    """关机/重启前主动告诉管理端：本机要关机了（真正关机才显示离线）。"""
    try:
        if not server:
            server = (load_conf() or {}).get("server") or ""
        if not token:
            token = get_token()
        if not server:
            return False
        signed_post(server, token, "/api/offline", {"token": token}, timeout=2)
        return True
    except Exception:
        return False


def _default_route_iface():
    """默认路由网卡名（用于开启网卡 Wake-on-LAN）。"""
    p = os.environ.get("LABPROTECT_NET_ROUTE_FILE", "/proc/net/route")
    try:
        with open(p, encoding="utf-8", errors="ignore") as f:
            next(f, None)
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[1] == "00000000":
                    return parts[0]
    except Exception:
        pass
    return ""


def enable_wake_sources():
    """让休眠中的机器能被鼠标/键盘或网络唤醒（电源管理层面的兜底）。

    1) 把 USB 键鼠（HID）的 /sys/.../power/wakeup 设为 enabled——否则系统挂起后
       动鼠标/敲键盘唤不醒，只能按电源键或靠远程网络唤醒；
    2) 对默认路由网卡执行 `ethtool -s <if> wol g`，让网卡在休眠/关机时也能接收
       Wake-on-LAN 魔术包（配合管理端「远程开机」）。
    全部是尽力而为，失败不影响正常使用。测试可用 LABPROTECT_SYSFS_ROOT 指向假 sysfs。
    """
    changed = []

    def _enable(path):
        """把某个 sysfs 节点的 power/wakeup 设为 enabled（幂等）。"""
        wf = os.path.join(path, "power", "wakeup")
        if not os.path.isfile(wf):
            return False
        try:
            if open(wf, encoding="utf-8", errors="ignore").read().strip() == "enabled":
                return False
        except Exception:
            return False
        try:
            with open(wf, "w", encoding="utf-8") as f:
                f.write("enabled")
            return True
        except Exception:
            return False

    root = os.environ.get("LABPROTECT_SYSFS_ROOT", "").strip()
    base = (os.path.join(root, "sys", "bus", "usb", "devices") if root
            else "/sys/bus/usb/devices")
    for d in sorted(glob.glob(os.path.join(base, "*"))):
        wf = os.path.join(d, "power", "wakeup")
        if not os.path.isfile(wf):
            continue
        ident = ""
        for fn in ("product", "interface"):
            try:
                ident += " " + open(os.path.join(d, fn), encoding="utf-8",
                                    errors="ignore").read().strip()
            except Exception:
                pass
        low = ident.lower()
        if not any(w in low for w in ("mouse", "keyboard", "key", "hid", "鼠", "键")):
            continue
        # 光设键鼠自身不够：Linux USB 唤醒要求从键鼠一路到父 HUB、根 HUB、
        # 乃至控制器（PCI）的 wakeup 都 enabled，否则休眠后动鼠标/键盘唤不醒。
        cur = os.path.realpath(d)
        for _ in range(8):
            if cur and _enable(cur):
                changed.append(os.path.basename(cur))
            nxt = os.path.dirname(cur)
            if not nxt or nxt == cur or nxt.rstrip("/") in ("", "/sys", "/sys/devices",
                                                             os.path.join(root, "sys").rstrip("/"),
                                                             root.rstrip("/")):
                break
            cur = nxt
    try:
        iface = _default_route_iface()
        if iface:
            etc = (os.environ.get("LABPROTECT_ETHTOOL")
                   or shutil.which("ethtool") or "/usr/sbin/ethtool")
            if os.path.isfile(etc):
                subprocess.run([etc, "-s", iface, "wol", "g"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=4)
    except Exception:
        pass
    return changed


def notify_power_event(phase, action="suspend"):
    """systemd 休眠钩子调用：挂起前标记休眠，恢复后立即恢复在线。

    - pre：打开 USB 键鼠唤醒 / 网卡 WoL，写休眠标记，给管理端发 sleeping=true 心跳；
    - post：清除休眠标记，立即发 sleeping=false 心跳（管理端瞬间变回在线，
      不用等下一次 5 秒心跳）。
    返回 (ok, msg)。
    """
    phase = str(phase or "").lower()
    action = str(action or "suspend")[:24]
    conf = load_conf() or {}
    server = conf.get("server") or ""
    token = get_token()
    if phase == "pre":
        try:
            enable_wake_sources()
        except Exception:
            pass
        try:
            d = os.path.dirname(SLEEP_FLAG_FILE)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(SLEEP_FLAG_FILE, "w", encoding="utf-8") as f:
                f.write(action)
        except Exception:
            pass
        if server:
            try:
                body = {"token": token, "sleeping": True, "ip": local_ip()}
                try:
                    body["frozen"] = local_frozen()
                except Exception:
                    pass
                signed_post(server, token, "/api/heartbeat", body, timeout=2)
            except Exception:
                pass
        return True, "已标记休眠（%s）" % action
    # post（以及任何非 pre）
    try:
        if os.path.exists(SLEEP_FLAG_FILE):
            os.remove(SLEEP_FLAG_FILE)
    except Exception:
        pass
    if server:
        try:
            body = {"token": token, "sleeping": False, "ip": local_ip()}
            try:
                body["frozen"] = local_frozen()
            except Exception:
                pass
            signed_post(server, token, "/api/heartbeat", body, timeout=3)
        except Exception:
            pass
    return True, "已恢复在线"


def load_conf():
    try:
        with open(CONF) as f:
            return json.load(f)
    except Exception:
        return {"server": "", "room": "未分组"}


def get_token():
    if os.path.exists(TOKEN_FILE):
        return open(TOKEN_FILE).read().strip()
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    t = os.urandom(16).hex()
    open(TOKEN_FILE, "w").write(t)
    return t


def check_auth(payload):
    """危险命令校验：payload['auth'] 必须与管理密码哈希一致"""
    try:
        want = open(AUTH_FILE).read().strip()
    except Exception:
        return False
    return payload.get("auth") == want


def sync_auth_hash(auth_hash):
    """把管理端当前管理员口令哈希同步到本机 AUTH_FILE。

    老师改过管理密码后，学生机上旧的解冻口令哈希就对不上了（解冻/还原/关机
    等危险命令会报“密码校验失败”）。注册响应会带回最新哈希（注册本身要求
    安装密钥校验），这里只做格式校验、仅在与本地不同时覆盖，权限 600。
    """
    h = str(auth_hash or "").strip()
    if not h:
        return False
    is_pbkdf2 = h.startswith("pbkdf2$") and h.count("$") == 3
    is_sha256 = (len(h) == 64 and all(c in "0123456789abcdef" for c in h))
    if not (is_pbkdf2 or is_sha256):
        return False
    try:
        old = open(AUTH_FILE, encoding="utf-8").read().strip() if os.path.exists(AUTH_FILE) else ""
    except Exception:
        old = ""
    if old == h:
        return False
    try:
        os.makedirs(os.path.dirname(AUTH_FILE), exist_ok=True)
        with open(AUTH_FILE, "w", encoding="utf-8") as f:
            f.write(h)
        os.chmod(AUTH_FILE, 0o600)
        return True
    except Exception:
        return False


def local_frozen():
    """本机实际生效的冻结状态（心跳上报用，管理端据此显示真实状态）。

    只有 frozen=true 且确实存在活动还原点才算“已冻结”——旧版曾经把
    baseline 字段覆盖丢，那种“冻结”重启后并不会还原，不能当成功。
    """
    try:
        st = protect.load_state()
        if not st.get("frozen"):
            return False
        if protect.active_baseline():
            return True
        # 首次冻结：还原点正在后台建立（秒级重启后还没复制完），也按已冻结上报；
        # 后台失败会把 initializing 置回 False 并记录 init_error，此时才显示未冻结。
        return bool(st.get("initializing"))
    except Exception:
        return False


def run(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


FW_TOOL = "/usr/bin/labprotect-openfw"


def ensure_firewall(verbose=False):
    """出站被「按端口白名单」拦着时，在主链头部补放行规则。

    麒麟安全中心（ksc-defender）留下的 KSC_PUBLIC_OUTPUT / KSC_PUBLIC_INPUT
    链默认只放 80/443/53，其余端口末条 DROP。实测同一台网关：80/443/53 通、
    8080/3389/8443 全超时，证明它按端口拦、不区分软件——所以浏览器能用，
    我们的 8600/8601 一律被丢，现象就是"配置正确、密钥正确，但一直连不上"。

    这条链路必须在客户端自己兜住：现场装完没人会去翻 iptables。
    规则插在 OUTPUT/INPUT 第 1 条，安全中心重建自己的链也影响不到。
    """
    try:
        if os.geteuid() != 0:
            return False
        if not os.path.isfile(FW_TOOL):
            return False
        r = run("%s open --quiet 2>&1" % FW_TOOL)
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        if r.returncode != 0:
            note_error("防火墙放行失败（rc=%s）：%s" % (r.returncode, out[:200]))
            return False
        if verbose:
            note_error("已在系统主链放行 8600/8601（绕过麒麟安全中心端口白名单）")
        return True
    except Exception as e:
        note_error("防火墙放行异常：%s" % e)
        return False


def _firewall_looks_blocked(server):
    """快速判断到管理端的 TCP 是不是被丢了（而不是对端没开服务）。

    超时 = 包被丢弃；ConnectionRefused = 包到了对端但端口没监听。
    这两种要在日志里分清楚，否则又变成"看不出问题在哪"。
    """
    if not server:
        return False
    # 不引入 urllib：配置格式固定是 http://IP:PORT，手工切更省事也更稳
    hp = server.split("//")[-1].split("/")[0]
    host, _, pstr = hp.partition(":")
    if not host or "--" in host:
        return False
    port = int(pstr) if pstr.isdigit() else 8600
    s = socket.socket()
    s.settimeout(2.0)
    try:
        s.connect((host, port))
        return False
    except ConnectionRefusedError:
        return False
    except Exception:
        return True
    finally:
        s.close()


def os_info():
    """系统名称：优先 /etc/os-release 的 PRETTY_NAME（兼容 Python 3.8，没有 freedesktop_os_release）。"""
    try:
        with open("/etc/os-release", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    v = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if v:
                        return v
    except Exception:
        pass
    try:
        d = platform.freedesktop_os_release()
        if d.get("PRETTY_NAME"):
            return d.get("PRETTY_NAME")
    except Exception:
        pass
    return platform.platform()


CONF_RE = re.compile(r"^https?://[0-9A-Za-z._\-]+(:\d{1,5})?/?$")


def conf_is_valid(d):
    """配置能不能用。历史故障：参数被当成值写进了配置。

    坏配置长这样：{"server": "http://--auto", "room": "--room", "secret": "--server"}
    这是 `labprotect-setup --auto --room 机房1` 被旧版脚本按"地址 功能室 密码"
    三个位置参数解析的产物。写入口早已修好，但**已经写坏的机器不会自己好**，
    装新版照样连不上，所以必须能自愈。
    """
    if not isinstance(d, dict):
        return False
    s = str(d.get("server") or "").strip()
    if not s or "--" in s or not CONF_RE.match(s):
        return False
    for k in ("room", "secret"):
        if str(d.get(k) or "").startswith("--"):
            return False
    return True


def _save_conf(d):
    try:
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        with open(CONF, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.chmod(CONF, 0o600)
        return True
    except Exception as e:
        note_error("写配置失败：%s" % e)
        return False


def selfheal_conf(verbose=True):
    """配置无效时自动重新发现管理端并重写，返回可用的配置。

    学生机现场最常见的"装完了但管理端看不到"，根因就是配置文件里躺着一个
    假地址；客户端拿着它请求，永远 404/超时，界面上什么都看不出来。
    """
    d = load_conf()
    if conf_is_valid(d):
        return d
    if verbose:
        note_error("客户端配置无效（server=%r），开始自动修复…"
                   % str(d.get("server"))[:48])
    # 留个坏配置副本，事后排查用
    try:
        if os.path.isfile(CONF):
            with open(CONF, "rb") as f:
                bad = f.read()
            with open(CONF + ".bad", "wb") as f:
                f.write(bad)
    except Exception:
        pass

    cand = None
    try:
        sys.path.insert(0, LOCKER_DIR)
        import labprotect_discover as disc
        cands = disc.discover()
        # 优先选带安装凭据的，否则退而求其次用第一个可达地址
        for x in cands:
            if x.get("secret"):
                cand = x
                break
        if cand is None and cands:
            cand = cands[0]
    except Exception as e:
        note_error("自动发现管理端失败：%s" % e)

    if not cand:
        note_error("自动修复失败：局域网内没找到管理端。"
                   "先在学生机执行 sudo labprotect-diag 看第 4 节，"
                   "若是麒麟安全中心链把出站拦了，执行 "
                   "sudo labprotect-openfw open --persist；"
                   "也可以直接指定：sudo labprotect-setup --auto --server <管理端IP>:8600")
        return d

    room = d.get("room")
    if not room or str(room).startswith("--"):
        room = cand.get("room_default") or "机房1"
    new = {"server": str(cand["server"]).rstrip("/"), "room": room,
           "secret": cand.get("secret") or ""}
    if cand.get("auth_hash"):
        try:
            os.makedirs(os.path.dirname(AUTH_FILE), exist_ok=True)
            with open(AUTH_FILE, "w", encoding="utf-8") as f:
                f.write(str(cand["auth_hash"]))
            os.chmod(AUTH_FILE, 0o600)
        except Exception:
            pass
    if _save_conf(new):
        note_error("已自动修复配置：server=%s room=%s（原配置备份在 %s.bad）"
                   % (new["server"], new["room"], CONF))
        if verbose:
            print("[agent] 配置已自动修复 -> %s" % new["server"], flush=True)
        return new
    return d


def refetch_credentials():
    """地址是对的、但安装凭据对不上（管理端重装过 / 当初没拿到）时，重新要一次。

    和 selfheal_conf 的分工：那个管"地址坏了"，这个管"凭据坏了"。
    """
    d = load_conf()
    if not conf_is_valid(d):
        return selfheal_conf()
    try:
        sys.path.insert(0, LOCKER_DIR)
        import labprotect_discover as disc
        cands = disc.discover()
    except Exception as e:
        note_error("重新获取安装凭据失败：%s" % e)
        return d
    if not cands:
        note_error("重新获取凭据失败：局域网内没找到管理端")
        return d

    same = None
    other = None
    for x in cands:
        if not x.get("secret"):
            continue
        if str(x.get("server", "")).rstrip("/") == str(d.get("server", "")).rstrip("/"):
            same = x
            break
        other = other or x

    pick = same or other
    if not pick:
        note_error("管理端没有下发安装凭据（可能关闭了自动接入，"
                   "请用 sudo labprotect-setup --auto --password <管理员密码>）")
        return d

    room = d.get("room")
    if not room or str(room).startswith("--"):
        room = pick.get("room_default") or "机房1"
    new = {"server": str(pick["server"]).rstrip("/"), "room": room,
           "secret": pick.get("secret") or ""}
    if pick.get("auth_hash"):
        try:
            os.makedirs(os.path.dirname(AUTH_FILE), exist_ok=True)
            with open(AUTH_FILE, "w", encoding="utf-8") as f:
                f.write(str(pick["auth_hash"]))
            os.chmod(AUTH_FILE, 0o600)
        except Exception:
            pass
    if _save_conf(new):
        note_error("已重新获取安装凭据（server=%s）" % new["server"])
        return new
    return d


def note_error(msg):
    """把最近一次失败原因写到本地，供 labprotect-doctor 与人工排障查看。

    学生机"配好了但管理端看不到"，以前客户端一声不响地重试，老师在两边
    都没有任何线索。现在至少留下一条带时间的记录。
    同时打到 stdout —— 服务模式下即 journalctl，这样普通用户不 sudo 也能查。
    """
    try:
        print("[agent] " + str(msg), flush=True)
    except Exception:
        pass
    try:
        d = os.path.dirname(TOKEN_FILE)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "last_error"), "w", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def clear_error():
    try:
        os.remove(os.path.join(os.path.dirname(TOKEN_FILE), "last_error"))
    except Exception:
        pass


def local_ip():
    """本机主网卡 IPv4（断外网规则用它判断该放通哪个网段）。

    上报给管理端时也用这个值：管理端只认 TCP 源地址，但学生机与管理端装在
    同一台机器上时源地址是回环，那时就靠这里给的局域网 IP 兜底。
    """
    try:
        out = run("hostname -I 2>/dev/null").stdout.split()
        for ip in out:
            if ip and not ip.startswith("127."):
                return ip
    except Exception:
        pass
    try:
        route = run("ip route 2>/dev/null | awk '/default/{for(i=1;i<=NF;i++) if($i==\"src\") print $(i+1); exit}'").stdout.strip()
        if route:
            return route
    except Exception:
        pass
    # 命令都拿不到（精简系统没装 iproute2）：用 UDP connect 让内核选出口网卡，
    # 不发实际数据包，断外网也能拿到正确地址
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 53))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            s.close()
    except Exception:
        pass
    return ""


def local_mac():
    """采集本机主网卡 MAC（用于教师机批量唤醒/WoL）。"""
    # 优先默认路由网卡，其次第一个非 lo 的有线/无线网卡
    try:
        route = run("ip route 2>/dev/null | awk '/default/{print $5; exit}'").stdout.strip()
    except Exception:
        route = ""
    candidates = [route] if route else []
    try:
        import glob
        candidates += [os.path.basename(p) for p in sorted(glob.glob("/sys/class/net/*"))
                       if os.path.basename(p) != "lo"]
    except Exception:
        pass
    for iface in candidates:
        if not iface:
            continue
        try:
            p = f"/sys/class/net/{iface}/address"
            if os.path.isfile(p):
                mac = open(p).read().strip().upper()
                if mac and mac != "00:00:00:00:00:00":
                    return mac
        except Exception:
            pass
    return ""


# ---------------- 各命令实现 ----------------
def lock_screen():
    """锁屏：全屏黑窗口，学生无法关闭（解锁需教师端下发）"""
    env = dict(os.environ)
    if "DISPLAY" not in env:
        env["DISPLAY"] = ":0"
    # 结束旧锁屏：按真实脚本路径找进程（原来 pkill -f labprotect_locker 匹配不到）
    close_aux("labprotect/locker.py", "")
    subprocess.Popen([PY_BIN, os.path.join(LOCKER_DIR, "locker.py")],
                     env=env, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # 顺手锁屏保：禁用切换控制台
    return True, "已锁屏"


def unlock_screen():
    close_aux("labprotect/locker.py", "")
    return True, "已解锁"


def black_screen(text=""):
    """黑屏静默：学生机全黑但键鼠可用（讲课时让学生抬头，不影响操作）。

    与锁屏共用同一个覆盖层进程（进程名都是 labprotect_locker），
    所以下发黑屏会替换掉锁屏、解除也用同一条路，不会互相打架。
    """
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    close_aux("labprotect/locker.py", "")
    cmd = [PY_BIN, os.path.join(LOCKER_DIR, "locker.py"), "--black"]
    if text:
        cmd += ["--text", text]
    subprocess.Popen(cmd, env=env, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, "已黑屏"


def message_box(text):
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    icon = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "assets", "icons", "labprotect-64.png")
    subprocess.Popen([PY_BIN, "-c",
        "import sys;from PyQt5.QtGui import QIcon;from PyQt5.QtWidgets import *;"
        "app=QApplication(sys.argv);_ic=QIcon(%r);app.setWindowIcon(_ic);"
        "m=QMessageBox();m.setWindowIcon(_ic);"
        "m.setWindowTitle('教师消息');m.setText(%r);m.show();sys.exit(app.exec_())" % (icon, text)],
        env=env, start_new_session=True)
    return True, "消息已发送"


def usb_control(block: bool):
    if block:
        with open(USB_BLACKLIST, "w") as f:
            f.write("blacklist usb-storage\nblacklist uas\n")
        run("rmmod usb-storage uas 2>/dev/null")
    else:
        run(f"rm -f {USB_BLACKLIST}")
        run("modprobe usb-storage 2>/dev/null")
    run("update-initramfs -u 2>/dev/null &")
    return True, "USB存储已禁用" if block else "USB存储已启用"


def mute_control(mute=True):
    """禁止发声 / 恢复声音。

    课堂上最常见的小动作就是戴耳机放音乐，静音比断网更轻、更对症。
    依次尝试 PulseAudio（pactl）、PulseAudio 的 amixer 接口、ALSA 直连，
    哪一种在这台机器上可用就用哪一种；全都不行说明没装音频栈，如实回报。
    """
    if mute:
        cands = [
            "pactl set-sink-mute @DEFAULT_SINK@ 1",
            "amixer -q -D pulse sset Master mute",
            "amixer -q sset Master mute",
        ]
        good, bad = "已禁止发声", "禁止发声失败"
    else:
        cands = [
            "pactl set-sink-mute @DEFAULT_SINK@ 0",
            "amixer -q -D pulse sset Master unmute",
            "amixer -q sset Master unmute",
        ]
        good, bad = "已恢复声音", "恢复声音失败"
    for c in cands:
        r = run(c + " 2>/dev/null")
        if r.returncode == 0:
            return True, good
    return False, bad + "（本机没有可用的音量控制）"


# ---------------- 网页限制 ----------------
def _strip_web_block(text):
    """去掉 hosts 里上一次写的限制块，返回干净内容。"""
    out, skip = [], False
    for line in text.splitlines():
        # 标记行形如 "# >>> labprotect 网页限制（...）>>>"，不能只用 startswith(">>>") 判断，
        # 否则块识别不出来，重复下发会一层层叠加（hosts 越写越长、解除也清不掉）
        if "labprotect 网页限制" in line and ">>>" in line:
            skip = True
            continue
        if "labprotect 网页限制" in line and "<<<" in line:
            skip = False
            continue
        if not skip:
            out.append(line)
    return "\n".join(out)


def web_block(sites):
    """网页限制：把指定域名指向 0.0.0.0（写 /etc/hosts）。

    不用防火墙、不动路由，所以不会像之前的"断开外网"那样把整机搞失联；
    学生机的其它网络功能照常，只是这些网站打不开。
    """
    names = []
    for raw in (sites or []):
        n = str(raw).strip().lower()
        if not n:
            continue
        n = n.replace("http://", "").replace("https://", "").strip("/")
        for pre in ("www.",):
            if n.startswith(pre) and n.count(".") > 1:
                n = n[len(pre):]
        if not re.match(r"^[a-z0-9][a-z0-9.\-]{2,80}$", n):
            continue
        if n not in names:
            names.append(n)
    if not names:
        return False, "没有合法的域名（示例：game.com，不要带 http:// 或通配符）"
    if len(names) > 200:
        names = names[:200]

    try:
        cur = open(HOSTS_FILE, encoding="utf-8", errors="ignore").read()
    except Exception:
        cur = ""
    base = _strip_web_block(cur).rstrip()
    lines = []
    for n in names:
        lines.append("0.0.0.0 %s" % n)
        if not n.startswith("www."):
            lines.append("0.0.0.0 www.%s" % n)      # 顺手挡掉 www 前缀
    new = base + "\n\n" + WEB_BEGIN + "\n" + "\n".join(lines) + "\n" + WEB_END + "\n"
    try:
        with open(HOSTS_FILE, "w", encoding="utf-8") as f:
            f.write(new)
    except Exception as e:
        return False, "写入 hosts 失败：%s" % e
    run("resolvectl flush-caches 2>/dev/null; systemd-resolve --flush-caches 2>/dev/null")
    return True, "已限制 %d 个网站（%s）" % (len(names), "、".join(names[:3]) +
                                          ("…" if len(names) > 3 else ""))


def web_unblock():
    try:
        cur = open(HOSTS_FILE, encoding="utf-8", errors="ignore").read()
        with open(HOSTS_FILE, "w", encoding="utf-8") as f:
            f.write(_strip_web_block(cur).rstrip() + "\n")
    except Exception as e:
        return False, "恢复失败：%s" % e
    run("resolvectl flush-caches 2>/dev/null; systemd-resolve --flush-caches 2>/dev/null")
    return True, "网页限制已解除"


# ---------------- 程序限制 ----------------
def app_block(names):
    """禁止运行指定程序：写名单，由守护线程每 3 秒清理一次已运行的进程。"""
    clean = []
    for raw in (names or []):
        n = str(raw).strip()
        if not n:
            continue
        n = os.path.basename(n)
        if not re.match(r"^[A-Za-z0-9._\-]{1,60}$", n):
            continue
        if n not in clean:
            clean.append(n)
    if not clean:
        return False, "没有合法的程序名（填进程名，如 qq、wechat、game.exe）"
    try:
        os.makedirs(os.path.dirname(APP_BLOCK_FILE), exist_ok=True)
        with open(APP_BLOCK_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(clean) + "\n")
    except Exception as e:
        return False, "写入名单失败：%s" % e
    start_app_guard()
    killed = _kill_blocked_apps()
    return True, "已禁止 %d 个程序%s" % (len(clean), ("，已结束 %d 个运行中的进程" % killed)
                                        if killed else "")


def app_unblock():
    try:
        os.remove(APP_BLOCK_FILE)
    except Exception:
        pass
    return True, "程序限制已解除（已运行的进程不再被结束）"


def _blocked_apps():
    try:
        return [x.strip() for x in open(APP_BLOCK_FILE, encoding="utf-8").read().splitlines()
                if x.strip()]
    except Exception:
        return []


def _kill_blocked_apps():
    """结束名单里正在运行的进程。返回结束的数量。"""
    names = _blocked_apps()
    if not names:
        return 0
    want = {n.lower() for n in names}
    killed = 0
    me = str(os.getpid())
    try:
        pids = [d for d in os.listdir("/proc") if d.isdigit()]
    except Exception:
        return 0
    for pid in pids:
        if pid == me:
            continue
        try:
            comm = open("/proc/%s/comm" % pid, encoding="utf-8", errors="ignore").read().strip().lower()
        except Exception:
            continue
        if comm not in want:
            continue
        try:
            os.kill(int(pid), 15)
            killed += 1
        except Exception:
            pass
    return killed


# ---------------- 远程关闭软件（关闭学生机正在运行的软件，不伤系统/自身） ----------------
_CLOSE_PROTECTED_NAMES = {
    "systemd", "init", "kthreadd", "rcu_sched", "rcu_preempt", "migration", "watchdog",
    "dbus-daemon", "dbus-broker", "dbus-broker-launch", "dbus-launch",
    "at-spi-bus-launcher", "at-spi2-registryd", "dconf-service", "xsettingsd",
    "gvfsd", "gvfsd-fuse", "gvfsd-metadata", "gvfsd-trash", "gvfs-udisks2-volume-monitor",
    "gnome-keyring-daemon", "gnome-session-binary", "gnome-shell", "mutter", "marco",
    "compiz", "xorg", "xwayland", "xfwm4", "xfce4-session", "xfce4-panel", "xfdesktop",
    "startdde", "dde-desktop", "dde-dock", "dde-launcher", "dde-session-daemon", "deepin-wm",
    "peony", "ksmserver", "kded5", "kded6", "klauncher", "kglobalaccel5", "kglobalaccel6",
    "plasmashell", "klipper", "kaccess", "kactivitymanagerd", "kscreen_backend_launcher",
    "kwin_x11", "kwin_wayland", "ukui-kwin_x11", "ukui-kwin_wayland",
    # 麒麟 UKUI 会话管理器：ukuismserver 负责 XSM 会话交互，ukui-session 关机/重启/注销
    # 都要先经 org.ukui.ukuismserver 弹确认框。它不是 "ukui-" 前缀，漏掉会被关闭软件
    # 一起 SIGTERM → 之后点关机只报 ukuisminterface not valid 并永久卡在
    # "already performing poweroff"（1.0.3 修复）。
    "ukuismserver", "panel-daemon", "panel-remote",
    "pulseaudio", "pipewire", "wireplumber", "rtkit-daemon", "upowerd", "udisksd",
    "networkmanager", "nm-applet", "wpa_supplicant", "modemmanager", "bluetoothd", "obexd",
    "lightdm", "sddm", "gdm3", "sshd", "crond", "cron", "rsyslogd", "chronyd", "ntpd",
    "dpkg", "apt", "apt-get", "aptitude", "synaptic", "packagekitd", "rsync",
    "ssh-agent", "gpg-agent",
}
_CLOSE_PROTECTED_PREFIXES = (
    "ukui-", "kwin", "kded", "kglobal", "plasma", "kactivity", "kscreen", "kwallet",
    "gnome-", "gvfs", "dde-", "deepin-", "startdde", "xfce", "xfdesktop",
    "peony", "ukuism", "cpis-",
    "kylin-nm", "kylin-volume", "kylin-power", "kylin-update",
    "kylin-screensaver", "kylin-session", "kylin-greeter", "kylin-polkit",
    "kylin-tray", "kylin-indicator",
    "at-spi", "ibus", "fcitx", "sogou", "pulseaudio", "pipewire", "wireplumber",
    "polkit", "udisks", "upower", "packagekit", "xwayland",
    "systemd-", "dbus-", "dconf", "xdg-", "labprotect",
)
_CLOSE_PROTECTED_PATH_HINTS = (
    "/usr/share/ukui", "/usr/lib/ukui", "/usr/libexec/ukui",
    "/usr/share/kwin", "/usr/lib/kwin", "/usr/share/gnome-shell",
    "/usr/libexec/gnome", "/usr/libexec/at-spi", "/usr/libexec/gvfs",
    "/usr/share/fcitx", "/usr/share/ibus", "/usr/lib/ibus", "/usr/lib/fcitx",
    "/opt/apps/com.cpis",
)


def _read_proc_info(pid):
    """读取 /proc/<pid> 基础信息；进程不存在/内核线程返回 None 或 cmdline 为空。"""
    pid = int(pid)
    base = "/proc/%d" % pid
    try:
        with open(base + "/stat", "r", encoding="utf-8", errors="ignore") as f:
            raw = f.read()
    except Exception:
        return None
    lp, rp = raw.find("("), raw.rfind(")")
    if lp < 0 or rp <= lp:
        return None
    comm = raw[lp + 1:rp]
    try:
        rest = raw[rp + 2:].split()
        state = rest[0]
        ppid = int(rest[1])
        pgrp = int(rest[2])
        session = int(rest[3])
        starttime = rest[19]
    except Exception:
        return None
    try:
        uid = os.stat(base).st_uid
    except Exception:
        return None
    parts = []
    try:
        with open(base + "/cmdline", "rb") as f:
            parts = [x.decode("utf-8", "ignore") for x in f.read().split(b"\x00") if x]
    except Exception:
        parts = []
    try:
        exe = os.readlink(base + "/exe")
    except Exception:
        exe = ""
    return {"pid": pid, "uid": uid, "comm": comm, "cmdline": parts, "exe": exe,
            "ppid": ppid, "pgrp": pgrp, "session": session,
            "starttime": starttime, "state": state}


def _is_closeable_app(info, desktop_uid=None, protected_pids=None,
                      protected_groups=None, protected_sessions=None):
    """判断一个进程是否属于“学生正在运行的软件”（关闭软件目标）。

    必须保护：
      - 本软件自身（agent 及其辅助窗口）：命令行/可执行路径含 labprotect 或脚本名；
      - 自身进程、祖先进程、同进程组/同会话进程（agent 拉起的后台/工具栏）；
      - 系统与桌面必需组件：ukui-*/ukuismserver/cpis-*/kwin/peony/Xwayland/systemd/dbus/输入法/音频/包管理等；
      - 非桌面用户的进程（root 等系统服务）。
    """
    if not info:
        return False
    pid = info.get("pid")
    if not pid or pid <= 1:
        return False
    if protected_pids and pid in protected_pids:
        return False
    if protected_groups and info.get("pgrp") in protected_groups:
        return False
    if protected_sessions and info.get("session") in protected_sessions:
        return False
    uid = info.get("uid")
    if desktop_uid is not None:
        if uid != desktop_uid:
            return False
    else:
        if uid is None or uid < 1000 or uid >= 65000:
            return False
    if info.get("state") == "Z":
        return False
    parts = info.get("cmdline") or []
    if not parts:
        return False  # 内核线程 / 僵尸
    cmd = " ".join(parts)
    cmd_l = cmd.lower()
    exe = (info.get("exe") or "").lower()
    comm = (info.get("comm") or "").strip().lower()
    argv0 = os.path.basename(parts[0]).lower()
    exe_base = os.path.basename(exe)
    # 绝不杀本软件及其辅助窗口
    if "labprotect" in cmd_l or "labprotect" in exe or comm.startswith("labprotect"):
        return False
    for script in ("studentbar.py", "syncbar.py", "board.py", "exam.py",
                   "interact.py", "msgbox.py"):
        if script in cmd_l:
            return False
    names = [comm, argv0, exe_base]
    for n in names:
        if not n:
            continue
        if n in _CLOSE_PROTECTED_NAMES:
            return False
        for pre in _CLOSE_PROTECTED_PREFIXES:
            if n.startswith(pre):
                return False
    for hint in _CLOSE_PROTECTED_PATH_HINTS:
        if hint in cmd_l or hint in exe:
            return False
    return True


def _list_closeable_apps(desktop_uid=None, only_pids=None):
    me = os.getpid()
    protected_pids = {1, me}
    try:
        protected_pids.add(os.getppid())
    except Exception:
        pass
    cur = me
    for _ in range(64):
        info = _read_proc_info(cur)
        if not info:
            break
        protected_pids.add(info["pid"])
        if info["ppid"] <= 1:
            break
        cur = info["ppid"]
    try:
        protected_groups = {os.getpgrp()}
    except Exception:
        protected_groups = set()
    try:
        protected_sessions = {os.getsid(0)}
    except Exception:
        protected_sessions = set()
    if only_pids:
        pids = list(only_pids)
    else:
        try:
            pids = [int(d) for d in os.listdir("/proc") if d.isdigit()]
        except Exception:
            pids = []
    out = []
    for pid in pids:
        info = _read_proc_info(pid)
        if _is_closeable_app(info, desktop_uid, protected_pids,
                             protected_groups, protected_sessions):
            out.append(info)
    return out


def _proc_still_same(t):
    info = _read_proc_info(t["pid"])
    if not info:
        return False
    if info.get("state") == "Z":
        return False
    return (info.get("starttime") == t.get("starttime")
            and info.get("uid") == t.get("uid"))


_AUTO_UID = object()


def close_software(desktop_uid=_AUTO_UID, only_pids=None):
    """远程关闭学生机上正在运行的软件（先 SIGTERM，1.5 秒未退出再 SIGKILL）。

    只处理桌面登录用户的应用进程；本软件自身/辅助窗口、系统桌面组件与
    系统服务一律不碰（详见 _is_closeable_app）。
    desktop_uid / only_pids 仅供自动化测试隔离使用，下发指令只调用无参形式。
    """
    if desktop_uid is _AUTO_UID:
        uid = None
        try:
            ident = _desktop_identity()
            if ident:
                uid = ident[0]
        except Exception:
            uid = None
    else:
        uid = desktop_uid
    targets = _list_closeable_apps(uid, only_pids=only_pids)
    empty_msg = "没有发现需要关闭的软件（系统桌面和本软件不受影响）"
    if not targets:
        return True, empty_msg
    signaled = []
    for t in targets:
        if not _proc_still_same(t):
            continue
        try:
            os.kill(t["pid"], signal.SIGTERM)
            signaled.append(t)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    if not signaled:
        return True, empty_msg
    deadline = time.time() + 1.5
    remaining = list(signaled)
    while remaining and time.time() < deadline:
        time.sleep(0.1)
        remaining = [t for t in remaining if _proc_still_same(t)]
    forced = 0
    for t in remaining:
        if _proc_still_same(t):
            try:
                os.kill(t["pid"], signal.SIGKILL)
                forced += 1
            except OSError:
                pass
    names = []
    for t in signaled:
        nm = (t.get("comm") or "").strip() or os.path.basename(
            (t.get("cmdline") or [""])[0])
        if nm and nm not in names:
            names.append(nm)
    show = "、".join(names[:4]) + ("…" if len(names) > 4 else "")
    msg = "已关闭 %d 个正在运行的软件" % len(signaled)
    if show:
        msg += "（%s）" % show
    if forced:
        msg += "，其中 %d 个已强制结束" % forced
    msg += "；系统桌面与本软件不受影响"
    return True, msg


def start_app_guard():
    """常驻线程：名单存在时每 3 秒清理一次。只启动一次。"""
    if getattr(start_app_guard, "_on", False):
        return
    start_app_guard._on = True

    def loop():
        while True:
            try:
                if _blocked_apps():
                    _kill_blocked_apps()
            except Exception:
                pass
            time.sleep(3)

    threading.Thread(target=loop, daemon=True, name="labprotect-appguard").start()


# ---------------- 网络影院 ----------------
def _aux_python(script, args):
    """起一个辅助图形窗口（答题卡 / 白板），失败时返回原因。"""
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, script)
    if not os.path.isfile(path):
        return None, "缺少 %s" % script
    ensure_display()
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    return subprocess.Popen([PY_BIN, path] + list(args), env=env,
                            start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL), ""


def _aux_pids(pat):
    """找出命令行里带指定脚本路径的 python 辅助窗口进程。

    不用 `pkill -f`：通过 shell 执行时 `sh -c "pkill -f xxx"` 自己的命令行
    也含这个串，容易自匹配或被误杀；只读 /proc 判断解释器 + 脚本参数最稳。
    """
    out = []
    me = os.getpid()
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or int(pid) == me:
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    raw = f.read()
            except Exception:
                continue
            parts = [x.decode("utf-8", "ignore") for x in raw.split(b"\x00") if x]
            if len(parts) < 2:
                continue
            exe = os.path.basename(parts[0]).lower()
            if not exe.startswith("python"):
                continue
            if any(pat in a for a in parts[1:]):
                out.append(int(pid))
    except Exception:
        pass
    return out


def close_aux(pat, msg):
    """关闭本程序拉起的辅助窗口进程（白板 / 答题卡，按脚本路径匹配）。"""
    for pid in _aux_pids(pat):
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    return True, msg


def exam_window(paper_id, seconds, server, token):
    if not paper_id:
        return False, "没有指定试卷"
    p, why = _aux_python("exam.py", [paper_id, server, token, str(int(seconds or 600))])
    return (True, "答题卡已弹出") if p else (False, why)


def board_window(server, token=""):
    # 关闭旧白板窗口：实际进程命令行是 ".../labprotect/board.py ..."，
    # 以前 pkill 匹配 "labprotect_board"（不存在），旧的结束指令根本关不掉窗口。
    close_aux("labprotect/board.py", "")
    # 学生端白板为只读（只能看老师写画），token 仍传入保持参数兼容
    p, why = _aux_python("board.py", [server, token])
    return (True, "共享白板已打开") if p else (False, why)


def interact_window(kind, title, options, seconds, server, token,
                    mode="", correct=""):
    """课堂互动：签到 / 调查（单选/多选/判断）/ 抢答（口头/输入/演示）。

    独立进程起一个置顶小窗，学生作答后直接回传给管理端；
    不用线程是因为 Qt 窗口必须独占主线程，混在采集线程里会互相拖住。
    """
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "interact.py")
    if not os.path.isfile(script):
        return False, "缺少 interact.py"
    ensure_display()
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    cmd = [PY_BIN, script, kind, title or "",
           json.dumps(options or [], ensure_ascii=False),
           str(int(seconds or 60)), server, token,
           str(mode or ""), str(correct or "")]
    subprocess.Popen(cmd, env=env, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, "已弹出%s窗口" % {"signin": "签到", "survey": "调查",
                                  "quiz": "抢答"}.get(kind, "互动")


def cinema_play(name, server):
    """播放教师机推送的视频（全屏）。文件没在本机就先下载。"""
    name = os.path.basename(str(name or "").strip())
    if not name:
        return False, "未指定文件名"
    path = os.path.join(APP_DIR, name)
    if not os.path.isfile(path):
        try:
            receive_file(name, server)
        except Exception as e:
            return False, "下载影片失败：%s" % e
    if not os.path.isfile(path):
        return False, "本机找不到影片文件"

    players = [("mpv", ["mpv", "--fs", "--no-border", "--really-quiet", path]),
               ("vlc", ["vlc", "--fullscreen", "--play-and-exit", path]),
               ("ffplay", ["ffplay", "-fs", "-autoexit", "-loglevel", "quiet", path])]
    import shutil as _sh
    for exe, argv in players:
        if _sh.which(exe):
            env = dict(os.environ)
            env.setdefault("DISPLAY", ":0")
            subprocess.Popen(argv, env=env, start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "正在用 %s 全屏播放：%s" % (exe, name)
    # 没有专门的播放器，交给桌面默认程序
    run("xdg-open %s 2>/dev/null &" % shlex.quote(path))
    return True, "已用默认播放器打开：%s" % name


def cinema_stop(name=""):
    """停止播放：只杀播放这个影片的进程，别误伤学生自己开的播放器。

    播放时的命令行里带着完整文件路径，所以按文件名匹配 pkill -f 够精确；
    没给文件名（老师直接从管理端点"全部停止"）时才退化成按播放器名杀。
    """
    import shlex as _sh
    target = os.path.basename(str(name or "").strip())
    if target:
        run("pkill -f %s 2>/dev/null" % _sh.quote(target))
    else:
        for exe in ("mpv", "vlc", "ffplay"):
            run("pkill -f %s 2>/dev/null" % exe)
    return True, "已停止播放"


# ---- 输入白名单（防命令注入） ----
PKG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9+._:-]{0,120}$")
IP_RE = re.compile(r"^[0-9a-fA-F.:]{2,45}$")
IFACE_RE = re.compile(r"^[^\x00-\x1f'\"`$;|&<>()\\]{1,60}$")


def check_pkgs(pkgs):
    """校验软件包名列表，拒绝任何 shell 元字符"""
    if not isinstance(pkgs, list) or not pkgs:
        return None, "包名列表为空"
    if len(pkgs) > 30:
        return None, "单次安装包过多"
    for p in pkgs:
        if not isinstance(p, str) or not PKG_RE.match(p):
            return None, f"非法包名: {str(p)[:40]}"
    return pkgs, ""


def install_pkg(name, server):
    if not PKG_RE.match(name or "") or not name.endswith(".deb"):
        return False, f"非法包名: {str(name)[:40]}"
    url = f"{server}/api/download_pkg?name={name}"
    dest = f"/tmp/{name}"
    with _sess().get(url, stream=True, timeout=1800) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    res = run(f"apt-get install -y --allow-downgrades {dest} || dpkg -i {dest} || apt-get -f install -y")
    os.remove(dest)
    ok = res.returncode == 0
    return ok, ("安装成功: " + name) if ok else "安装失败: " + res.stderr[-300:]


def install_apt(pkgs):
    pkgs, err = check_pkgs(pkgs)
    if pkgs is None:
        return False, err
    res = run("apt-get update -qq && apt-get install -y " + " ".join(pkgs))
    ok = res.returncode == 0
    return ok, ("安装成功: " + " ".join(pkgs)) if ok else "安装失败: " + res.stderr[-300:]


def upgrade_pkgs(pkgs):
    """只升级指定软件到软件源最新版（不动其他包）"""
    pkgs, err = check_pkgs(pkgs)
    if pkgs is None:
        return False, err
    res = run("apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y --only-upgrade "
              + " ".join(pkgs))
    ok = res.returncode == 0
    return ok, ("更新成功: " + " ".join(pkgs)) if ok else "更新失败: " + res.stderr[-300:]


def _do_soft_op(op, payload, server):
    """执行单个软件动作，返回 (ok, msg)"""
    if op == "install_pkg":
        return install_pkg(payload.get("name", ""), server)
    if op == "install_apt":
        return install_apt(payload.get("packages", []))
    if op == "upgrade":
        return upgrade_pkgs(payload.get("packages", []))
    if op == "uninstall":
        return uninstall(payload.get("packages", []))
    return False, f"未知软件操作: {op}"


def software_deploy(payload, server):
    """一步到位软件维护：解冻 → 装/更新/卸载 → 重建还原点 → 恢复冻结。

    整条流程在单个命令线程内串行完成，避免多条命令并发导致顺序错乱；
    重建还原点后，本次改动成为新的开机基线，重启不会被还原清掉 —— 解决
    “冻结状态下装软件重启就没了”的机房还原特有问题。
    """
    op = payload.get("op", "")
    steps = []
    st = protect.load_state()
    was_frozen = bool(st.get("frozen"))
    def restore_freeze():
        if was_frozen:
            try:
                protect.set_frozen(True)
                steps.append("已恢复冻结")
            except Exception:
                steps.append("警告：恢复冻结失败，请手动冻结")
    try:
        # 1) 解冻：让本次写入成为可保留的基线，并避免执行中开机还原干扰
        if was_frozen:
            ok, msg = protect.set_frozen(False)
            steps.append("已临时解冻" if ok else f"解冻失败: {msg}")
            if not ok:
                restore_freeze()
                return False, "；".join(steps)
        # 2) 执行安装/更新/卸载
        ok, msg = _do_soft_op(op, payload, server)
        steps.append(msg)
        # 3) 固化本次改动：原来是冻结状态时，set_frozen(True) 会以当前系统新建
        #    还原点并立即重启生效（不再额外 make_baseline 重复拍一份快照）；
        #    原来未冻结时仍按老做法保存一个还原点。
        if was_frozen:
            bok, bmsg = protect.set_frozen(True)
            steps.append(("已把本次改动保存为新还原点并恢复冻结" if bok
                          else ("警告：" + str(bmsg))))
        else:
            bok = protect.make_baseline()
            steps.append("新还原点已保存（重启后仍保留）" if bok
                         else "警告：还原点保存失败，改动重启后可能丢失")
        return (ok and bok), "；".join(steps)
    except Exception as e:
        restore_freeze()
        return False, f"软件维护异常: {e}；" + "；".join(steps)


def self_uninstall():
    """远程卸载本客户端：密码已由 execute() 校验通过，这里置标记后调用 apt purge"""
    flag = "/run/labprotect-uninstall.flag"
    auth = "/run/labprotect-uninstall.auth"
    try:
        with open(flag, "w") as f:
            f.write("ok\n")
        os.chmod(flag, 0o600)
        # prerm 防卸载检查认这个固定授权文件（已由管理端密码校验通过才会走到这里）
        with open(auth, "w") as f:
            f.write("ok %d\n" % int(time.time()))
        os.chmod(auth, 0o600)
    except Exception as e:
        return False, f"创建卸载标记失败: {e}"
    # 用独立的 transient 单元执行，避免被 agent 服务重启打断
    script = (
        "sleep 5; "
        "export DEBIAN_FRONTEND=noninteractive; "
        f"export LABPROTECT_UNINSTALL_FLAG={flag}; "
        "apt-get purge -y labprotect-client >/var/log/labprotect-uninstall.log 2>&1; "
        f"rm -f {flag} {auth}"
    )
    if os.path.isdir("/run/systemd/system"):
        r = subprocess.run(["systemd-run", "--unit=labprotect-uninstall",
                            "--no-block", "/bin/bash", "-c", script],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return True, "已通过密码校验，正在卸载客户端（约 15 秒后断开连接）"
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive",
               LABPROTECT_UNINSTALL_FLAG=flag)
    subprocess.Popen(script, shell=True, env=env, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, "已通过密码校验，正在卸载客户端（约 15 秒后断开连接）"


def uninstall(pkgs):
    pkgs, err = check_pkgs(pkgs)
    if pkgs is None:
        return False, err
    res = run("apt-get purge -y " + " ".join(pkgs) + " && apt-get autoremove -y")
    ok = res.returncode == 0
    return ok, ("卸载成功: " + " ".join(pkgs)) if ok else "卸载失败: " + res.stderr[-300:]


def system_update(dist_upgrade=False):
    """系统更新：apt update + upgrade（可选 dist-upgrade），完成后重启"""
    cmd = "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get -y " \
          "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold " \
          + ("dist-upgrade" if dist_upgrade else "upgrade")
    res = run(cmd)
    ok = res.returncode == 0
    msg = ("系统更新完成，即将重启" if ok else "系统更新失败: " + res.stderr[-300:])
    return ok, msg


XDOTOOL = ("/usr/bin/xdotool" if os.path.isfile("/usr/bin/xdotool")
           else (shutil.which("xdotool") or "/usr/bin/xdotool"))
APP_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9 ._+/\-]{0,120}$")
APP_PATH_RE = re.compile(r"^/[a-zA-Z0-9 ._+/\-]{0,200}$")


_BAD_PROG_CHARS = re.compile(r"[;&|`$<>\\\n\r\x00]")


def _prog_ok(x):
    """程序名/命令/绝对路径是否合法。

    来自系统 .desktop 的 Exec 参数可能带引号、等号、冒号、@ 等（如
    `env` 已剥离、`--name=xxx`），不能用很窄的白名单误伤；这里用黑名单：
    禁止 .. 路径穿越与 shell 元字符（分号、&、|、反引号、$、<、>、反斜杠、换行），首个 token 必须以
    字母数字或 / 开头。启动时 shell=False，不经过 shell 解析，无注入面。
    """
    if not x or ".." in x or _BAD_PROG_CHARS.search(x):
        return False
    first = x.strip().split(None, 1)[0].strip("\"'") if x.strip() else ""
    return bool(re.match(r"^[a-zA-Z0-9/]", first))


# 常用软件别名 → 可执行文件（多个候选用 | 分隔，按顺序取学生机上装了的那个）
# 避免老师记不清程序名；麒麟不同版本预装浏览器/终端/WPS 名字不一样，所以给多候选
APP_ALIAS = {
    "浏览器": "firefox|google-chrome|chromium|chromium-browser|browser360-cn-stable|browser360|ukui-browser|falkon|epiphany",
    "火狐": "firefox",
    "firefox": "firefox",
    "chrome": "google-chrome|chromium|chromium-browser",
    "办公": "wps|libreoffice",
    "wps": "wps|libreoffice",
    "wps文字": "wps|libreoffice --writer",
    "word": "wps|libreoffice --writer",
    "wps表格": "et|libreoffice --calc",
    "excel": "et|libreoffice --calc",
    "wps演示": "wpp|libreoffice --impress",
    "ppt": "wpp|libreoffice --impress",
    "libreoffice writer": "libreoffice --writer",
    "libreoffice calc": "libreoffice --calc",
    "libreoffice impress": "libreoffice --impress",
    "文件管理器": "peony|dde-file-manager|nautilus|thunar",
    "终端": "ukui-terminal|gnome-terminal|mate-terminal|xfce4-terminal|xterm",
    "画图": "gimp|kolourpaint",
    "截图": "scrot",
}
# 常见浏览器可执行文件（open_url 用）
BROWSERS = ("firefox", "google-chrome", "chromium", "chromium-browser",
            "browser360-cn-stable", "browser360", "ukui-browser",
            "qaxbrowser-safe", "falkon", "epiphany", "microsoft-edge")
# 同步按键白名单（xdotool 键名），禁止任意字符串注入
SYNC_KEYS = {
    "Return", "Enter", "Tab", "Escape", "BackSpace", "Delete", "space",
    "Up", "Down", "Left", "Right", "Home", "End", "Page_Up", "Page_Down",
    "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
    "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+a", "ctrl+z", "ctrl+s",
    "alt+Tab", "ctrl+alt+Delete",
}


def _desktop_identity():
    """找当前图形桌面登录用户 (uid, gid, name, home)，找不到返回 None。

    agent 以 root 运行：直接以 root 起浏览器/LibreOffice，配置会写到 /root，
    还会弹“不能以 root 运行”的提示；所以启动学生桌面程序要降权到桌面用户。
    """
    import pwd
    import glob
    ensure_display()
    cands = []
    xa = os.environ.get("XAUTHORITY", "")
    if xa.startswith("/home/"):
        cands.append(xa.split("/")[2])
    # 正在跑的桌面会话进程所属用户最准（从 /proc 的 owner 拿 uid）
    for pat in ("gnome-session", "startdde", "ukui-session", "mate-session",
                "xfce4-session", "kwin_x11", "marco", "dde-desktop"):
        try:
            for pid in os.listdir("/proc"):
                if not pid.isdigit():
                    continue
                try:
                    with open("/proc/%s/comm" % pid) as f:
                        comm = f.read().strip()
                except Exception:
                    continue
                if comm == pat or comm.startswith(pat):
                    uid = os.stat("/proc/%s" % pid).st_uid
                    if uid >= 1000:
                        cands.append(pwd.getpwuid(uid).pw_name)
        except Exception:
            pass
    try:
        hs = sorted(glob.glob("/home/*"))
        if len(hs) == 1:
            cands.append(os.path.basename(hs[0]))
    except Exception:
        pass
    seen = set()
    for name in cands:
        if not name or name in seen or name == "root":
            continue
        seen.add(name)
        try:
            pw = pwd.getpwnam(name)
        except Exception:
            continue
        if pw.pw_uid >= 1000 and os.path.isdir(pw.pw_dir):
            return pw.pw_uid, pw.pw_gid, pw.pw_name, pw.pw_dir
    return None


# 从桌面会话进程继承的关键环境变量：管理端/学生端 agent 是 systemd 系统服务，
# 自身环境里没有会话变量；启动带自定义标题栏/主题的 Qt 应用（如麒麟软件商店）时，
# 缺少 WAYLAND_DISPLAY/XDG_SESSION_TYPE/XDG_CURRENT_DESKTOP/QT_QPA_PLATFORMTHEME
# 会退化到 XWayland 且加载不到 UKUI 主题，表现为窗口标题栏按钮、logo、搜索框丢失。
_DESKTOP_ENV_KEYS = (
    "DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "XDG_SESSION_DESKTOP",
    "XDG_CURRENT_DESKTOP", "DESKTOP_SESSION", "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY", "QT_QPA_PLATFORMTHEME",
    "QT_QPA_PLATFORM", "QT_AUTO_SCREEN_SCALE_FACTOR", "QT_SCALE_FACTOR",
    "QT_SCREEN_SCALE_FACTORS", "GDK_BACKEND", "LANG", "LC_ALL", "LC_CTYPE",
    "QT_IM_MODULE", "GTK_IM_MODULE", "XMODIFIERS", "XDG_SESSION_ID",
)


def _desktop_session_env(uid, proc_root=None):
    """从该用户正在运行的图形会话进程读取真实桌面环境变量（root 可读 /proc）。"""
    root = proc_root or os.environ.get("LABPROTECT_PROC_ROOT") or "/proc"
    best, best_score = {}, -1
    try:
        names = os.listdir(root)
    except Exception:
        return best
    for pid in names:
        if not pid.isdigit():
            continue
        pdir = os.path.join(root, pid)
        try:
            if os.stat(pdir).st_uid != int(uid):
                continue
            with open(os.path.join(pdir, "environ"), "rb") as f:
                raw = f.read(131072)
        except Exception:
            continue
        env = {}
        for kv in raw.split(b"\0"):
            if b"=" in kv:
                k, v = kv.split(b"=", 1)
                k = k.decode("utf-8", "ignore")
                if k in _DESKTOP_ENV_KEYS:
                    env[k] = v.decode("utf-8", "ignore")
        if not (env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")):
            continue
        score = 0
        if env.get("WAYLAND_DISPLAY"):
            score += 4
        if env.get("XDG_SESSION_TYPE"):
            score += 2
        if env.get("XDG_CURRENT_DESKTOP"):
            score += 2
        if env.get("DBUS_SESSION_BUS_ADDRESS"):
            score += 1
        if env.get("QT_QPA_PLATFORMTHEME"):
            score += 1
        if score > best_score:
            best, best_score = env, score
    return best


def _build_desktop_env(uid, name, home, base_env=None):
    """构造以桌面用户启动 GUI 程序的环境：用户身份 + 桌面会话显示/主题变量。"""
    env = dict(os.environ if base_env is None else base_env)
    env["HOME"] = home
    env["USER"] = name
    env["LOGNAME"] = name
    env["XDG_RUNTIME_DIR"] = "/run/user/%d" % int(uid)
    bus = "/run/user/%d/bus" % int(uid)
    if os.path.exists(bus):
        env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=%s" % bus
    xa2 = os.path.join(home, ".Xauthority")
    if os.path.isfile(xa2):
        env["XAUTHORITY"] = xa2
    # 清掉 root 环境里可能残留的会话变量，再用桌面会话进程里的真实值覆盖
    for k in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP",
              "XDG_SESSION_DESKTOP", "DESKTOP_SESSION", "QT_QPA_PLATFORMTHEME",
              "QT_QPA_PLATFORM"):
        env.pop(k, None)
    senv = _desktop_session_env(uid)
    for k in _DESKTOP_ENV_KEYS:
        v = senv.get(k)
        if v:
            env[k] = v
    # DBUS / XAUTHORITY 以用户实际会话为准，缺失时再用上面的兜底
    if senv.get("DBUS_SESSION_BUS_ADDRESS"):
        env["DBUS_SESSION_BUS_ADDRESS"] = senv["DBUS_SESSION_BUS_ADDRESS"]
    elif os.path.exists(bus):
        env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=%s" % bus
    if senv.get("XAUTHORITY") and os.path.isfile(senv["XAUTHORITY"]):
        env["XAUTHORITY"] = senv["XAUTHORITY"]
    elif os.path.isfile(xa2):
        env["XAUTHORITY"] = xa2
    env.setdefault("DISPLAY", ":0")
    return env


# ---------------- 远程打开的软件窗口自动最大化 ----------------
_MAX_HINT_BAD = {"python", "python3", "python2", "sh", "bash", "dash", "env", "xdg-open",
                 "gio", "dbus-send", "gdbus", "perl", "ruby", "java", "node", "flatpak",
                 "snap", "gtk-launch"}


def _app_max_hints(args, extra=None):
    """推测启动的程序会出现在窗口 resourceClass/caption 里的关键字（用于最大化已开窗口）。"""
    out = []

    def _add(x):
        x = str(x or "").strip().lower()
        if not x:
            return
        x = os.path.basename(x)
        if len(x) > 40:
            x = x[:40]
        if len(x) < 2 or x in _MAX_HINT_BAD:
            return
        if x.endswith(".py") or x.endswith(".sh"):
            return
        if x.startswith("%") or x.startswith("-"):
            return
        if any(ord(ch) < 32 for ch in x):
            return
        if x not in out:
            out.append(x)
        # 带后缀的可执行名再取首段（如 browser360-cn-stable → browser360），
        # 窗口类名/标题常是短名，避免关键字太长匹配不上
        if "-" in x:
            head = x.split("-", 1)[0]
            if (len(head) >= 5 and head not in out
                    and head not in ("kylin", "office", "google", "microsoft",
                                     "ukui", "gnome", "libre", "chromium")):
                out.append(head)

    for x in (extra or []):
        _add(x)
    for a in (args or [])[:2]:
        if str(a).startswith("-"):
            continue
        _add(a)
    return out[:8]


def _run_user_cmd(cmd, env, ident, timeout=4):
    """以桌面用户身份执行短命令（D-Bus/xdotool/WM 控制需要用户会话权限）。"""
    pre = None
    if ident and os.geteuid() == 0:
        _uid, _gid, _name, _home = ident[0], ident[1], ident[2], ident[3]

        def pre():
            try:
                os.setgroups([])
            except Exception:
                pass
            try:
                os.setgid(_gid)
                os.setuid(_uid)
            except Exception:
                pass
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, text=True,
                           timeout=timeout, preexec_fn=pre)
        return r.returncode, (r.stdout or ""), (r.stderr or "")
    except Exception as e:
        return -1, "", str(e)


def _max_script_text(hints, root_pid=0):
    """KWin 脚本：把本次打开软件的窗口（普通窗口）最大化铺满桌面。

    - 启动时扫描已打开窗口（软件本来就在跑的情况）；
    - 监听 clientAdded / clientActivated，新窗口命中程序名或本次启动进程即最大化；
    - 只处理 normalWindow，签到/文件分发等其它弹窗保持原样；
    - 兼容 UKUI KWin：该版本 Client.maximized 为 undefined、setMaximize 为函数，
      因此以 setMaximize(true, true) 为主，属性赋值仅作兜底。
    """
    hs = json.dumps([str(h) for h in (hints or [])], ensure_ascii=False)
    return """var LP_HINTS = %s;
var LP_PID = %d;
function lpStr(v) {
  try { return (v === undefined || v === null) ? "" : ("" + v); } catch (e) { return ""; }
}
function lpMaxWin(c) {
  try {
    if (!c || c.deleted) return;
    if (!c.normalWindow) return;
    if (typeof c.setMaximize === "function") {
      c.setMaximize(true, true);
    } else {
      try { c.maximized = true; } catch (e) {}
    }
  } catch (e) {}
}
function lpHintWin(c) {
  try {
    if (LP_PID > 0 && c.pid !== undefined && c.pid !== null && c.pid > 0) {
      if (c.pid == LP_PID) return true;
    }
    var s = (lpStr(c.resourceClass) + " " + lpStr(c.resourceName) + " " +
             lpStr(c.caption) + " " + lpStr(c.desktopFileName)).toLowerCase();
    if (s.replace(/ /g, "") === "") return false;
    for (var i = 0; i < LP_HINTS.length; i++) {
      var h = LP_HINTS[i];
      if (h && s.indexOf(h) >= 0) return true;
    }
  } catch (e) {}
  return false;
}
function lpScan() {
  try {
    var ws = workspace.clientList();
    for (var i = 0; i < ws.length; i++) {
      if (lpHintWin(ws[i])) lpMaxWin(ws[i]);
    }
  } catch (e) {}
}
lpScan();
try {
  workspace.clientAdded.connect(function(c) { lpScan(); });
  workspace.clientActivated.connect(function(c) { if (lpHintWin(c)) lpMaxWin(c); });
} catch (e) {}
""" % (hs, int(root_pid or 0))


_KWIN_WATCH_LOCK = threading.Lock()
_KWIN_WATCH_CUR = {}          # uid -> 当前生效监听的 token（避免旧清理线程卸载新脚本）


def _kwin_watch_start(env, ident, hints, root_pid=0):
    """通过 KWin D-Bus 脚本接口挂一个“新窗口自动最大化”监听（UKUI Wayland/X11 通用）。

    每个桌面用户固定使用一个脚本名 labprotect_max_<uid>：再次打开软件时先卸载旧监听
    再加载新监听（监听时间重新计算、匹配关键字更新），即使上次进程异常退出残留了
    监听，也会被这次启动替换掉，不会越积越多。
    """
    dbus_send = shutil.which("dbus-send") or "/usr/bin/dbus-send"
    if not os.path.exists(dbus_send):
        return None
    uid = ident[0] if ident else os.getuid()
    ts = int(time.time() * 1000)
    plugin = "labprotect_max_%d" % int(uid)
    path = "/tmp/%s_%d.js" % (plugin, ts)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(_max_script_text(hints, root_pid))
        os.chmod(path, 0o644)
    except Exception:
        return None
    base = [dbus_send, "--session", "--print-reply"]
    for bus, iface in (("org.ukui.KWin", "org.ukui.kwin.Scripting"),
                       ("org.kde.KWin", "org.kde.kwin.Scripting")):
        # 先卸掉同一用户可能残留的旧监听（上次打开软件留下的或异常退出遗留）
        _run_user_cmd(base + ["--dest=" + bus, "/Scripting",
                              iface + ".unloadScript", "string:" + plugin],
                      env, ident, timeout=3)
        rc, out, _err = _run_user_cmd(
            base + ["--dest=" + bus, "/Scripting", iface + ".loadScript",
                    "string:" + path, "string:" + plugin], env, ident, timeout=4)
        m = re.search(r"int32\s+(\d+)", out or "")
        if rc != 0 or not m:
            continue
        sid = int(m.group(1))
        ran = False
        for run_iface in (iface, "org.kde.kwin.Script",
                          "org.kde.ukui-kwin.KWin.AbstractScript"):
            rc2, out2, _e2 = _run_user_cmd(
                base + ["--dest=" + bus, "/%d" % sid, run_iface + ".run"],
                env, ident, timeout=4)
            if rc2 == 0 and "method return" in (out2 or ""):
                ran = True
                break
        if not ran:
            _run_user_cmd(base + ["--dest=" + bus, "/Scripting",
                                  iface + ".unloadScript", "string:" + plugin],
                          env, ident, timeout=4)
            continue
        with _KWIN_WATCH_LOCK:
            _KWIN_WATCH_CUR[int(uid)] = path
        return {"bus": bus, "iface": iface, "plugin": plugin, "path": path,
                "sid": sid, "env": env, "ident": ident, "uid": int(uid),
                "hints": list(hints or []), "root_pid": int(root_pid or 0)}
    try:
        os.unlink(path)
    except Exception:
        pass
    return None


def _kwin_watch_unload(watch, force=False):
    if not watch:
        return
    uid = watch.get("uid")
    unload_ok = True
    if not force and uid is not None:
        with _KWIN_WATCH_LOCK:
            # 已经被更新的一次“打开软件”接管：不要误卸载新监听（只删自己的临时文件）
            unload_ok = (_KWIN_WATCH_CUR.get(int(uid)) == watch.get("path"))
    if unload_ok:
        try:
            dbus_send = shutil.which("dbus-send") or "/usr/bin/dbus-send"
            _run_user_cmd([dbus_send, "--session", "--print-reply",
                           "--dest=" + watch["bus"], "/Scripting",
                           watch["iface"] + ".unloadScript",
                           "string:" + watch["plugin"]],
                          watch.get("env") or os.environ, watch.get("ident"), timeout=4)
        except Exception:
            pass
        if uid is not None:
            with _KWIN_WATCH_LOCK:
                if _KWIN_WATCH_CUR.get(int(uid)) == watch.get("path"):
                    _KWIN_WATCH_CUR.pop(int(uid), None)
    try:
        os.unlink(watch["path"])
    except Exception:
        pass


def _kwin_watch_rescan(watch):
    """重新加载并运行同一监听脚本：重新扫描现有窗口并最大化。

    用于程序窗口标题/类名晚就绪（clientAdded 时匹配不到）、或软件启动完成后
    自己把窗口改回默认大小等场景；每次都是全新的脚本实例，保证顶层 lpScan 执行。
    """
    if not watch:
        return False
    uid = watch.get("uid")
    if uid is not None:
        with _KWIN_WATCH_LOCK:
            # 已被更新的一次“打开软件”接管：不要动新监听
            if _KWIN_WATCH_CUR.get(int(uid)) != watch.get("path"):
                return False
    try:
        dbus_send = shutil.which("dbus-send") or "/usr/bin/dbus-send"
        base = [dbus_send, "--session", "--print-reply"]
        bus, iface = watch["bus"], watch["iface"]
        env = watch.get("env") or os.environ
        ident = watch.get("ident")
        _run_user_cmd(base + ["--dest=" + bus, "/Scripting",
                              iface + ".unloadScript", "string:" + watch["plugin"]],
                      env, ident, timeout=3)
        rc, out, _err = _run_user_cmd(
            base + ["--dest=" + bus, "/Scripting", iface + ".loadScript",
                    "string:" + watch["path"], "string:" + watch["plugin"]],
            env, ident, timeout=4)
        m = re.search(r"int32\s+(\d+)", out or "")
        if rc != 0 or not m:
            return False
        sid = int(m.group(1))
        watch["sid"] = sid
        for run_iface in (iface, "org.kde.kwin.Script",
                          "org.kde.ukui-kwin.KWin.AbstractScript"):
            rc2, out2, _e2 = _run_user_cmd(
                base + ["--dest=" + bus, "/%d" % sid, run_iface + ".run"],
                env, ident, timeout=4)
            if rc2 == 0 and "method return" in (out2 or ""):
                return True
    except Exception:
        pass
    return False


def _kwin_watch_finish(watch, delay=23.0, rescans=(0.7, 1.8, 3.2, 5.0, 7.5, 10.5, 14.0, 18.0)):
    """监听期间多次重新扫描（覆盖程序启动慢/元数据晚就绪/启动后改回窗口大小），到点卸载。"""
    if not watch:
        return

    def _clean():
        t0 = time.time()
        for dt in rescans:
            wait = t0 + float(dt) - time.time()
            if wait > 0:
                time.sleep(wait)
            _kwin_watch_rescan(watch)
        wait = t0 + max(0.0, float(delay)) - time.time()
        if wait > 0:
            time.sleep(wait)
        _kwin_watch_unload(watch)
    threading.Thread(target=_clean, daemon=True, name="lp-max-clean").start()


_X11_CTYPES_LOCK = threading.Lock()


def _xlib_open(env):
    """用 ctypes 直连 libX11（不依赖 xdotool/wmctrl，学生机没装这些命令也能最大化）。"""
    import ctypes
    lib = None
    for nm in ("libX11.so.6", "libX11.so"):
        try:
            lib = ctypes.CDLL(nm)
            break
        except Exception:
            lib = None
    if lib is None:
        return None, None
    try:
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        lib.XDefaultRootWindow.restype = ctypes.c_ulong
        lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.XInternAtom.restype = ctypes.c_ulong
        lib.XGetWindowProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long,
            ctypes.c_long, ctypes.c_int, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_void_p)]
        lib.XGetWindowProperty.restype = ctypes.c_int
        lib.XFree.argtypes = [ctypes.c_void_p]
        lib.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                   ctypes.c_long, ctypes.c_void_p]
        lib.XSendEvent.restype = ctypes.c_int
        lib.XFlush.argtypes = [ctypes.c_void_p]
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    except Exception:
        return None, None
    dpy = None
    with _X11_CTYPES_LOCK:
        old_xa = os.environ.get("XAUTHORITY")
        changed = False
        try:
            xa = (env or {}).get("XAUTHORITY")
            if xa:
                os.environ["XAUTHORITY"] = xa
                changed = True
            disp_name = (env or {}).get("DISPLAY") or os.environ.get("DISPLAY") or ":0"
            dpy = lib.XOpenDisplay(disp_name.encode("utf-8", "ignore"))
        except Exception:
            dpy = None
        finally:
            if changed:
                if old_xa is None:
                    os.environ.pop("XAUTHORITY", None)
                else:
                    os.environ["XAUTHORITY"] = old_xa
    if not dpy:
        return None, None
    return lib, dpy


def _xlib_client_windows(env):
    """读 EWMH _NET_CLIENT_LIST 拿到窗口管理器管理的窗口 id 集合。"""
    import ctypes
    lib, dpy = _xlib_open(env)
    if not dpy:
        return None
    try:
        root = lib.XDefaultRootWindow(dpy)
        atom = lib.XInternAtom(dpy, b"_NET_CLIENT_LIST", 0)
        atype = ctypes.c_ulong()
        afmt = ctypes.c_int()
        nitems = ctypes.c_ulong()
        after = ctypes.c_ulong()
        prop = ctypes.c_void_p()
        rc = lib.XGetWindowProperty(dpy, root, atom, 0, 4096, 0, 33,
                                    ctypes.byref(atype), ctypes.byref(afmt),
                                    ctypes.byref(nitems), ctypes.byref(after),
                                    ctypes.byref(prop))
        if rc != 0 or not prop.value or afmt.value != 32:
            return None
        arr = ctypes.cast(prop.value, ctypes.POINTER(ctypes.c_ulong))
        out = {str(int(arr[i])) for i in range(int(nitems.value or 0))}
        lib.XFree(prop)
        return out
    except Exception:
        return None
    finally:
        try:
            lib.XCloseDisplay(dpy)
        except Exception:
            pass


def _xlib_maximize_window(wid, env):
    """通过 EWMH ClientMessage 请求窗口管理器最大化（垂直+水平）。"""
    import ctypes
    lib, dpy = _xlib_open(env)
    if not dpy:
        return False
    try:
        class _XClientMessageEvent(ctypes.Structure):
            _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                        ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                        ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                        ("format", ctypes.c_int), ("data", ctypes.c_long * 5)]

        class _XEvent(ctypes.Union):
            _fields_ = [("type", ctypes.c_int), ("xclient", _XClientMessageEvent),
                        ("pad", ctypes.c_long * 24)]

        try:
            wid_i = int(str(wid), 0)
        except Exception:
            return False
        root = lib.XDefaultRootWindow(dpy)
        a_state = lib.XInternAtom(dpy, b"_NET_WM_STATE", 0)
        a_vert = lib.XInternAtom(dpy, b"_NET_WM_STATE_MAXIMIZED_VERT", 0)
        a_horz = lib.XInternAtom(dpy, b"_NET_WM_STATE_MAXIMIZED_HORZ", 0)
        ev = _XEvent()
        ev.xclient.type = 33          # ClientMessage
        ev.xclient.serial = 0
        ev.xclient.send_event = 1
        ev.xclient.display = dpy
        ev.xclient.window = wid_i
        ev.xclient.message_type = a_state
        ev.xclient.format = 32
        ev.xclient.data[0] = 1        # _NET_WM_STATE_ADD
        ev.xclient.data[1] = a_vert
        ev.xclient.data[2] = a_horz
        ev.xclient.data[3] = 2
        ev.xclient.data[4] = 0
        mask = (1 << 19) | (1 << 20)  # SubstructureNotifyMask | SubstructureRedirectMask
        lib.XSendEvent(dpy, root, 0, mask, ctypes.byref(ev))
        lib.XFlush(dpy)
        return True
    except Exception:
        return False
    finally:
        try:
            lib.XCloseDisplay(dpy)
        except Exception:
            pass


def _pid_matches_launch(pid, root_pid):
    """窗口进程是否属于本次启动的程序（同进程/子进程/同会话）。"""
    try:
        pid = int(pid)
        root_pid = int(root_pid)
    except Exception:
        return False
    if pid <= 0 or root_pid <= 0:
        return False
    cur = pid
    for _ in range(16):
        if cur == root_pid:
            return True
        try:
            with open("/proc/%d/stat" % cur, "rb") as f:
                raw = f.read().decode("utf-8", "ignore")
            rp = raw.rfind(")")
            if rp < 0:
                break
            rest = raw[rp + 2:].split()
            # rest: state ppid pgrp session ...
            if len(rest) >= 4 and int(rest[3]) == root_pid:
                return True
            ppid = int(rest[1]) if len(rest) > 1 else 0
        except Exception:
            break
        if ppid <= 1 or ppid == cur:
            break
        cur = ppid
    return False


def _xlib_window_meta(env, wid):
    """读取 X11 窗口的 _NET_WM_PID 与 WM_CLASS/_NET_WM_NAME/WM_NAME（用于只最大化本次打开的软件）。"""
    import ctypes
    lib, dpy = _xlib_open(env)
    if not dpy:
        return None, ""
    try:
        try:
            wid_i = int(str(wid), 0)
        except Exception:
            return None, ""

        def _get(atom_name, want_long=True):
            atom = lib.XInternAtom(dpy, atom_name, 0)
            atype = ctypes.c_ulong()
            afmt = ctypes.c_int()
            nitems = ctypes.c_ulong()
            after = ctypes.c_ulong()
            prop = ctypes.c_void_p()
            rc = lib.XGetWindowProperty(
                dpy, wid_i, atom, 0, 1024, 0, 0,
                ctypes.byref(atype), ctypes.byref(afmt),
                ctypes.byref(nitems), ctypes.byref(after), ctypes.byref(prop))
            if rc != 0 or not prop.value:
                return None
            try:
                n = int(nitems.value or 0)
                if afmt.value == 32:
                    arr = ctypes.cast(prop.value, ctypes.POINTER(ctypes.c_ulong))
                    return [int(arr[i]) for i in range(min(n, 32))]
                arr = ctypes.cast(prop.value, ctypes.POINTER(ctypes.c_ubyte))
                return bytes(arr[i] for i in range(min(n, 512)))
            finally:
                lib.XFree(prop)

        pid = None
        p = _get(b"_NET_WM_PID")
        if isinstance(p, list) and p:
            pid = int(p[0])
        parts = []
        for an in (b"WM_CLASS", b"_NET_WM_NAME", b"WM_NAME"):
            raw = _get(an)
            if isinstance(raw, (bytes, bytearray)) and raw:
                parts.append(bytes(raw).replace(b"\x00", b" ").decode("utf-8", "ignore"))
        return pid, " ".join(parts).lower()
    except Exception:
        return None, ""
    finally:
        try:
            lib.XCloseDisplay(dpy)
        except Exception:
            pass


def _x11_window_matches(wid, env, hints, root_pid):
    if not hints and not root_pid:
        return True
    pid, text = _xlib_window_meta(env, wid)
    if root_pid and pid and _pid_matches_launch(pid, root_pid):
        return True
    if hints and text:
        for h in hints:
            if h and str(h).lower() in text:
                return True
    return False


def _x11_visible_windows(env, ident=None):
    """列出当前 X11/XWayland 窗口 id 集合：优先 libX11 EWMH，其次 xdotool。"""
    out = _xlib_client_windows(env)
    if out is not None:
        return out
    xdotool = shutil.which("xdotool") or ("/usr/bin/xdotool" if os.path.isfile("/usr/bin/xdotool") else "")
    if not xdotool:
        return None
    rc, out, _err = _run_user_cmd([xdotool, "search", "--onlyvisible", "--name", ".*"],
                                  env, ident, timeout=3)
    if rc != 0:
        return None
    return {ln.strip() for ln in (out or "").splitlines() if ln.strip().isdigit()}


def _x11_maximize_window(wid, env, ident=None):
    """X11 兜底最大化：libX11 EWMH 优先，其次 wmctrl / xdotool。"""
    if _xlib_maximize_window(wid, env):
        return True
    wmctrl = shutil.which("wmctrl") or ("/usr/bin/wmctrl" if os.path.isfile("/usr/bin/wmctrl") else "")
    if wmctrl:
        rc, _o, _e = _run_user_cmd(
            [wmctrl, "-i", "-r", str(wid), "-b", "add,maximized_vert,maximized_horz"],
            env, ident, timeout=3)
        if rc == 0:
            return True
    xdotool = shutil.which("xdotool") or ("/usr/bin/xdotool" if os.path.isfile("/usr/bin/xdotool") else "")
    if xdotool:
        _run_user_cmd([xdotool, "windowsize", str(wid), "100%", "100%"], env, ident, timeout=3)
        _run_user_cmd([xdotool, "windowmove", str(wid), "0", "0"], env, ident, timeout=3)
        _run_user_cmd([xdotool, "windowraise", str(wid)], env, ident, timeout=3)
        return True
    return False


def _x11_watch_new(env, ident, before, delay=10.0, hints=None, root_pid=None):
    """无 KWin 接口时的兜底：轮询 X11 窗口，只最大化本次启动软件的窗口。

    新窗口出现立即尝试；命中程序名/进程的窗口每 2 秒重试一次（软件启动后可能
    又把自己改回默认大小）。签到、文件分发等其它弹窗不命中提示/进程，不受影响。
    """
    if before is None:
        return

    def _watch():
        tried = {}
        end = time.time() + max(0.0, float(delay))
        while time.time() < end:
            cur = _x11_visible_windows(env, ident)
            if cur:
                now = time.time()
                for wid in sorted(cur):
                    last = tried.get(wid)
                    if last is not None and now - last < 2.0:
                        continue
                    tried[wid] = now
                    try:
                        if _x11_window_matches(wid, env, hints, root_pid):
                            _x11_maximize_window(wid, env, ident)
                    except Exception:
                        pass
            time.sleep(0.2)
    threading.Thread(target=_watch, daemon=True, name="lp-x11-max").start()


def _spawn_desktop(args, probe=1.0, maximize=True, hints=None):
    """以桌面登录用户身份、带正确的显示环境启动 GUI 程序。

    返回 (ok, err_text)。启动后先观察 probe 秒：进程立即异常退出就算失败并把
    stderr 带回来，避免"回报已启动、学生机屏幕上啥也没有"的假成功。
    maximize=True（默认）：启动前挂 KWin 脚本监听，新窗口出现后自动最大化；
    无 KWin 接口的桌面退回 X11 轮询新窗口用 wmctrl/xdotool 最大化。
    """
    ensure_display()
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    ident = _desktop_identity()
    pre = None
    use_ident = None
    if ident and os.geteuid() == 0:
        uid, gid, name, home = ident
        env = _build_desktop_env(uid, name, home, dict(os.environ))
        use_ident = ident

        def pre():
            try:
                os.setgroups([])
            except Exception:
                pass
            os.setgid(gid)
            os.setuid(uid)

    x11_before = None
    mh = []
    if maximize:
        try:
            mh = _app_max_hints(args, hints)
            x11_before = _x11_visible_windows(env, use_ident)
        except Exception:
            x11_before = None

    errf = tempfile.TemporaryFile()
    try:
        p = subprocess.Popen(args, env=env, start_new_session=True,
                             stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=errf,
                             preexec_fn=pre)
    except FileNotFoundError:
        errf.close()
        return False, "找不到程序: %s" % args[0]
    except Exception as e:
        errf.close()
        return False, "启动失败: %s" % e
    # 启动后再挂监听：拿得到本次进程 pid，用于识别“进程名/标题还没就绪”的新窗口；
    # 已在这之前出现的窗口由脚本顶层 lpScan 立即补最大化。
    watch = None
    if maximize:
        try:
            watch = _kwin_watch_start(env, use_ident, mh, root_pid=p.pid)
        except Exception:
            watch = None
    if watch is not None:
        _kwin_watch_finish(watch, 23.0)
    if x11_before is not None:
        # KWin 脚本与 X11 EWMH 兜底同时跑（XWayland 窗口两条路都能最大化，互不冲突）
        _x11_watch_new(env, use_ident, x11_before, 10.0, hints=mh, root_pid=p.pid)
    if probe:
        time.sleep(probe)
    rc = p.poll()
    if rc is None or rc == 0:
        try:
            errf.close()
        except Exception:
            pass
        return True, ""
    try:
        errf.seek(0)
        tail = errf.read()[-300:].decode("utf-8", "ignore").strip()
    except Exception:
        tail = ""
    finally:
        try:
            errf.close()
        except Exception:
            pass
    return False, tail or ("进程退出码 %s" % rc)


def launch_app(name, label=""):
    """在学生机桌面启动指定软件（离线本地程序）。

    支持：别名（浏览器/WPS文字/终端…）、可执行文件名、绝对路径（可带参数）。
    以桌面登录用户身份启动，避免 root 启动浏览器/办公软件的各种问题。
    label 是管理端软件清单里的显示名（可辅助匹配窗口标题/类名，让只有该软件的
    窗口被最大化，签到/文件分发等其它弹窗保持原样）。
    """
    name = (name or "").strip()
    if not name:
        return False, "程序名为空"
    if name in APP_ALIAS:
        raw = APP_ALIAS[name]
    elif name.lower() in APP_ALIAS:
        raw = APP_ALIAS[name.lower()]
    else:
        if not _prog_ok(name):
            return False, f"非法程序名: {name[:40]}"
        raw = name
    cands = [c.strip() for c in raw.split("|") if c.strip()]
    if not cands:
        return False, "程序名为空"
    for c in cands:
        if not _prog_ok(c):
            return False, f"非法程序名: {c[:40]}"
    args, tried = None, []
    for c in cands:
        try:
            parts = shlex.split(c) or [c]
        except Exception:
            continue
        exe = parts[0]
        if "/" in exe:
            # 绝对/相对路径：必须真实存在且可执行
            if os.path.isfile(exe) and os.access(exe, os.X_OK):
                args = parts
                break
            tried.append(exe)
            continue
        w = shutil.which(exe)
        if w:
            args = [w] + parts[1:]
            break
        tried.append(exe)
    if not args:
        return False, "学生机上找不到程序：%s（请换用程序列表里的名称或填可执行文件路径）" % " / ".join(tried[:4])
    ok, err = _spawn_desktop(args, hints=list(cands) + [name, label])
    if not ok:
        return False, "启动失败：%s" % (err[:200] if err else args[0])
    return True, "已启动: " + name


def open_url(url):
    """批量打开网页：安全校验后以桌面用户身份调用浏览器。
    只允许 http/https，禁止 javascript:/file:/data: 等危险协议，防止诱导执行。
    """
    from urllib.parse import urlparse
    url = (url or "").strip()
    if not url:
        return False, "网址为空"
    # 先在补协议前拦截危险伪协议，避免 javascript: 被补成 https://javascript:... 绕过
    if re.match(r"^(javascript|data|vbscript|about|file|blob|chrome):", url, re.I):
        return False, "不允许的网址协议"
    # 用户常输入不带协议的网址，自动补 https://
    if "://" not in url:
        url = "https://" + url
    try:
        p = urlparse(url)
    except Exception:
        return False, "网址格式错误"
    if p.scheme.lower() not in ("http", "https") or not p.netloc:
        return False, "只允许 http/https 网址"
    if len(url) > 2000:
        return False, "网址过长"
    # 1) 优先直接找已安装浏览器（最稳，不依赖桌面环境的默认关联）
    for b in BROWSERS:
        path = shutil.which(b)
        if not path:
            continue
        ok, err = _spawn_desktop([path, url], hints=list(BROWSERS))
        if ok:
            return True, "已打开网页: " + url
    # 2) 兜底交给系统默认打开方式（xdg-open / gio）
    for opener in (["xdg-open", url], ["gio", "open", url]):
        if not shutil.which(opener[0]):
            continue
        ok, err = _spawn_desktop(opener, probe=1.2, hints=list(BROWSERS))
        if ok:
            return True, "已打开网页: " + url
    return False, "学生机上找不到可用浏览器（已查 firefox/chrome/chromium 等）"


# ---------------- 已安装桌面软件清单（给教师端“打开软件”选，不捏造软件名） ----------------
# .desktop 所在目录；环境变量可覆盖（自动化测试用）
APPS_DIRS = [d for d in os.environ.get(
    "LABPROTECT_APPS_DIRS",
    "/usr/share/applications:/usr/local/share/applications:/var/lib/snapd/desktop/applications"
).split(":") if d]
_APPS_CACHE = {"ts": 0.0, "sig": None, "apps": None}
_APPS_SYNC = {"ts": 0.0, "sig": None}


def _apps_dirs():
    """要扫描的 .desktop 目录（系统级 + 当前桌面用户的 ~/.local/share/applications）。

    环境变量 LABPROTECT_APPS_DIRS 显式指定时只用这些目录（自动化测试隔离用）。
    """
    if os.environ.get("LABPROTECT_APPS_DIRS"):
        return list(APPS_DIRS)
    dirs = list(APPS_DIRS)
    try:
        ident = _desktop_identity()
        if ident:
            p = os.path.join(ident[3], ".local", "share", "applications")
            if os.path.isdir(p) and p not in dirs:
                dirs.append(p)
    except Exception:
        pass
    return dirs


def _clean_exec(exec_line):
    """把 .desktop 的 Exec 清成可直接执行的命令。

    去掉字段码（%U %F %f %u %i %c %k 等）、去掉 `env VAR=VAL` 包装前缀；
    首 token 必须是系统里真实存在且可执行的程序（绝对路径存在 / PATH 能找到），
    否则返回空（这条 .desktop 指向的程序没装/已坏，不列给学生端选）。
    """
    try:
        toks = shlex.split(exec_line or "")
    except Exception:
        return ""
    if not toks:
        return ""
    if os.path.basename(toks[0]) == "env":
        toks = toks[1:]
        while toks and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", toks[0]):
            toks = toks[1:]
    out = []
    for t in toks:
        if re.fullmatch(r"%[fFuUdDnNickvm]", t):
            continue
        t2 = re.sub(r"%[fFuUdDnNickvm]", "", t)
        if t2:
            out.append(t2)
    if not out:
        return ""
    exe = out[0]
    if "/" in exe:
        if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
            return ""
    elif not shutil.which(exe):
        return ""
    cmd = " ".join(shlex.quote(x) for x in out)
    if len(cmd) > 240 or not _prog_ok(cmd):
        return ""
    return cmd


def _parse_desktop(path):
    """解析一个 .desktop 文件：[Desktop Entry] 段里取中文名与 Exec，不是可启动应用返回 None。"""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            lines = f.read(65536).splitlines()
    except Exception:
        return None
    in_main = False
    vals = {}
    want = ("Name", "Name[zh_CN]", "Name[zh]", "Exec", "Type", "NoDisplay",
            "Hidden", "Terminal", "TryExec")
    for ln in lines:
        st = ln.strip()
        if st.startswith("[") and st.endswith("]"):
            in_main = (st == "[Desktop Entry]")
            continue
        if not in_main or "=" not in st or st.startswith("#"):
            continue
        k, v = st.split("=", 1)
        k = k.strip()
        if k in want:
            vals[k] = v.strip()
    if (vals.get("Type") or "") != "Application":
        return None
    if ((vals.get("NoDisplay") or "").lower() == "true"
            or (vals.get("Hidden") or "").lower() == "true"
            or (vals.get("Terminal") or "").lower() == "true"):
        return None
    te = vals.get("TryExec") or ""
    if te and not (os.path.isfile(te) or shutil.which(te)):
        return None
    zh = bool(vals.get("Name[zh_CN]") or vals.get("Name[zh]"))
    name = (vals.get("Name[zh_CN]") or vals.get("Name[zh]") or vals.get("Name") or "").strip()
    if not name:
        return None
    ex = _clean_exec(vals.get("Exec", ""))
    if not ex:
        return None
    # _zh 仅用于同程序多条 .desktop 时优先取带中文名的那条，上报前删掉
    return {"name": name[:60], "exec": ex, "_zh": zh}


def installed_apps(force=False):
    """扫描系统 .desktop，返回本机已安装的桌面软件清单 [{"name","exec"}]（带缓存）。

    目录 mtime/文件数变化（装了/卸了软件）或超过 120 秒才重新扫描。
    """
    dirs = _apps_dirs()
    parts = []
    for d in dirs:
        try:
            st = os.stat(d)
            n = len([x for x in os.listdir(d) if x.endswith(".desktop")])
            parts.append("%s:%d:%d" % (d, int(st.st_mtime), n))
        except Exception:
            continue
    sig = "|".join(parts)
    now = time.time()
    if (not force) and _APPS_CACHE["apps"] is not None and sig == _APPS_CACHE["sig"] \
            and now - _APPS_CACHE["ts"] < 120:
        return list(_APPS_CACHE["apps"])
    cand = []
    for d in dirs:
        try:
            names = sorted(x for x in os.listdir(d) if x.endswith(".desktop"))
        except Exception:
            continue
        for fn in names:
            a = _parse_desktop(os.path.join(d, fn))
            if a:
                cand.append((os.path.join(d, fn), a))
    # 同一个程序（Exec 相同）可能有多条 .desktop（系统 + 用户覆盖、不同语言）：
    # 优先带 Name[zh_CN] 的，其次按路径；只保留第一条
    cand.sort(key=lambda x: (0 if x[1].get("_zh") else 1, x[0]))
    apps, seen = [], set()
    for _path, a in cand:
        if a["exec"] in seen:
            continue
        seen.add(a["exec"])
        apps.append({"name": a["name"], "exec": a["exec"]})
    apps.sort(key=lambda x: x["name"])
    _APPS_CACHE.update({"ts": now, "sig": sig, "apps": apps})
    return list(apps)


def report_apps(server, token, force=False):
    """把本机已安装的桌面软件清单上报管理端（教师端“打开软件”的选项来源）。"""
    apps = installed_apps(force=force)
    try:
        body = json.dumps({"token": token, "apps": apps}, ensure_ascii=False).encode()
        _sess().post(f"{server}/api/apps_report", data=body,
                      headers={"Content-Type": "application/json",
                               **sig_headers(token, body)}, timeout=10)
        _APPS_SYNC["sig"] = _APPS_CACHE.get("sig")
        return True, "已上报 %d 个已安装软件" % len(apps)
    except Exception as e:
        return False, "上报软件清单失败: %s" % e


def _xdool(args, timeout=6):
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    return subprocess.run([XDOTOOL] + args, env=env, capture_output=True,
                          text=True, timeout=timeout)


_SCREEN_CACHE = {"ts": 0.0, "size": (1920, 1080)}


def screen_size():
    """学生机屏幕分辨率；缓存 5 秒，远程控制回放时不必每个事件都起 xdotool。"""
    now = time.time()
    if now - _SCREEN_CACHE["ts"] < 5:
        return _SCREEN_CACHE["size"]
    try:
        r = _xdool(["getdisplaygeometry"])
        parts = r.stdout.strip().split()
        if len(parts) == 2:
            sz = (int(parts[0]), int(parts[1]))
            _SCREEN_CACHE["size"] = sz
            _SCREEN_CACHE["ts"] = now
            return sz
    except Exception:
        pass
    return _SCREEN_CACHE["size"]


def _replay_event(e, last_pos):
    """回放单条输入事件；鼠标坐标按教师/学生屏幕比例换算。"""
    t = e.get("t")
    if t == "cursor":
        # 教师端发来的画布尺寸，用于后续坐标换算
        w, h = e.get("w", 0), e.get("h", 0)
        if w > 0 and h > 0:
            last_pos["src"] = (w, h)
        return True
    if t in ("move", "click"):
        x, y = e.get("x"), e.get("y")
        if x is None or y is None:
            return False
        src = last_pos.get("src")
        if src and src[0] > 0 and src[1] > 0:
            sw, sh = src
            dw, dh = screen_size()
            x = int(x * dw / sw)
            y = int(y * dh / sh)
        x = max(0, min(x, 10000))
        y = max(0, min(y, 10000))
        if t == "move":
            _run_xdo_script(["mousemove %d %d" % (x, y)])
            last_pos["cur"] = (x, y)
        else:
            # click 事件自带坐标：无条件先定位到目标点再点击，
            # 与 Windows 端一致，避免无前置 move 时在错误位置点击。
            btn = e.get("btn", "1")
            if btn not in ("1", "2", "3"):
                btn = "1"
            _run_xdo_script(["mousemove %d %d" % (x, y), "click " + btn])
            last_pos["cur"] = (x, y)
        return True
    if t == "key":
        key = e.get("key", "")
        if key in SYNC_KEYS:
            _run_xdo_script(["key --clearmodifiers " + key])
            return True
        return False
    if t == "type":
        text = (e.get("text") or "")[:500]
        if not text:
            return False
        _type_text(text)
        return True
    if t == "reset":
        last_pos.clear()
        # 会话结束/重置时把还按着的鼠标键补发抬起，避免学生机鼠标键卡住
        _release_all_inputs()
        return True
    return False


def input_sync_loop(server, token, room, stop_flag):
    """学生端：高频轮询教师键鼠事件并回放。stop_flag 为空心的 dict，含 'on' 键。"""
    since = 0
    last_pos = {}
    conf = load_conf()
    # 首次对齐到最新序号，避免回放历史堆积事件
    try:
        st = _sess().get(f"{server}/api/input_state",
                          params={"room": room}, timeout=5).json()
        since = int(st.get("seq", 0))
    except Exception:
        pass
    last_ok = time.time()
    released_on_fail = False
    while stop_flag.get("on"):
        if is_local_mode():
            # 管理端本机：绝不回放教师键鼠（否则教师机会自己重复输入/乱点）
            time.sleep(1.0)
            continue
        got_evs = False
        poll_ok = False
        try:
            # wait=1.5：长轮询——没事件时服务端挂起最多 1.5 秒再回，有事件立刻回，
            # 学生端不用每 60ms 空转一次（50 台会打爆服务端）。旧服务端不支持 wait
            # 会立刻返回空，下面的 sleep 兜底保持原节奏。
            d = _sess().get(f"{server}/api/input_poll",
                             params={"room": room, "since": since, "wait": 1.5},
                             timeout=6).json()
            poll_ok = True
            # 服务端重启/清理过流后 seq 可能比本地 since 小：回到 0 重新对齐，
            # 否则 e["seq"] > since 永远过滤掉新事件
            if int(d.get("seq", 0) or 0) < since:
                since = 0
                continue
            evs = d.get("events") or []
            if evs:
                # 与按 token 的单机控制/键鼠同步共用同一套回放：
                # 移动/按下/抬起/滚轮/键盘 keydown/keyup/中文文字都支持
                got_evs = True
                since = _apply_live_events(evs, since, last_pos)
        except Exception:
            pass
        if poll_ok:
            last_ok = time.time()
            released_on_fail = False
        elif not released_on_fail and (time.time() - last_ok) > 3.0:
            # 键鼠同步期间老师端/管理端断开：补发抬起，避免学生机鼠标键卡住
            released_on_fail = True
            try:
                last_pos.get("pressed", set()).clear()
            except Exception:
                pass
            _release_all_inputs()
        if not got_evs:
            time.sleep(0.06)
    _release_all_inputs()


# ---------------- 键鼠同步模式（老师操作同步期间锁住学生物理键鼠） ----------------
_SYNC_ACTIVE = {"on": False, "ts": 0.0, "prev_blocked": False}
SYNC_STATE_FILE = os.path.join(os.path.dirname(TOKEN_FILE), "sync_state.json")


def _sync_banner(on):
    """显示/关闭学生机屏幕顶部的“键鼠同步中”提示条。"""
    try:
        if on:
            _aux_python("syncbar.py", [])
        else:
            close_aux("labprotect/syncbar.py", "")
    except Exception:
        pass


def sync_mode(on):
    """进入/退出键鼠同步模式。

    on : 锁定学生物理键鼠（xinput disable；老师用 XTEST 回放照常有效）、显示提示条、
         记录活跃时间；若进入前本来就被老师“禁用键鼠”，退出时保持禁用状态。
    off: 关闭提示条并恢复键鼠（原来是禁用状态的则保持禁用）。
    """
    on = bool(on)
    if on and is_local_mode():
        return False, "管理端本机与学生端互斥，禁止锁定本机键鼠"
    prev = bool(_SYNC_ACTIVE.get("prev_blocked", False))
    try:
        if os.path.isfile(SYNC_STATE_FILE):
            with open(SYNC_STATE_FILE, encoding="utf-8") as f:
                prev = bool(json.load(f).get("prev_blocked", prev))
    except Exception:
        pass
    if on:
        if not _SYNC_ACTIVE.get("on"):
            _SYNC_ACTIVE["prev_blocked"] = bool(os.path.exists(INPUT_BLOCK_FILE))
        ok, msg = input_control(True)
        _SYNC_ACTIVE["on"] = True
        _SYNC_ACTIVE["ts"] = time.time()
        try:
            os.makedirs(os.path.dirname(SYNC_STATE_FILE), exist_ok=True)
            with open(SYNC_STATE_FILE, "w", encoding="utf-8") as f:
                json.dump({"on": True, "ts": time.time(),
                           "prev_blocked": bool(_SYNC_ACTIVE.get("prev_blocked"))}, f)
        except Exception:
            pass
        _sync_banner(True)
        if ok:
            return True, "键鼠同步已开始（已锁定学生键鼠）"
        return True, "键鼠同步已开始（未能禁用物理键鼠：%s）" % (msg or "未知原因")
    keep = prev
    _SYNC_ACTIVE["on"] = False
    _SYNC_ACTIVE["ts"] = 0.0
    _sync_banner(False)
    try:
        input_control(False)
    except Exception:
        pass
    if keep:
        # 进入同步前本来就被“禁用键鼠”：先解锁再重新锁一次，确保是真实的锁定状态
        try:
            input_control(True)
        except Exception:
            pass
    try:
        os.remove(SYNC_STATE_FILE)
    except Exception:
        pass
    return True, ("键鼠同步已结束（仍保持禁用键鼠）" if keep
                  else "键鼠同步已结束，键鼠已恢复")


def release_stale_input_state():
    """启动时清理上次遗留的键鼠锁定状态，保证客户端一启动鼠标键盘就能用。

    上次运行若下发过“禁用键鼠 / 键鼠同步 / 锁屏黑屏”，状态文件在
    /var/.labprotect 下（不随冻结还原消失），旧逻辑启动时从不清理：xinput
    禁用状态或残留记录会让现场看起来“学生机客户端一启动，鼠标就控制不了电脑了”。
    新进程启动时物理抓取（EVIOCGRAB）本就随旧进程退出而释放，这里再统一
    释放一次并清掉旧状态文件；老师需要锁定时重新点“禁用键鼠 / 键鼠同步”。

    注意：状态文件可能因掉电/写满丢失，而 X 输入设备（xinput disable）的
    禁用状态不会跟着消失——所以无论有没有状态文件，都无条件把 X 从设备
    重新启用一遍（幂等），并收掉可能残留的锁屏遮罩进程。
    """
    try:
        had = os.path.exists(INPUT_BLOCK_FILE) or os.path.exists(SYNC_STATE_FILE)
        # 新进程里 evdev 抓取应为空；调用一次 unlock 防异常残留（幂等）
        try:
            locker = _evdev_locker()
            if locker is not None:
                locker.unlock()
        except Exception:
            pass
        if had:
            try:
                input_control(False)
            except Exception:
                pass
        # 状态文件丢了但 X11 从设备仍被 disabled 的兜底恢复（幂等、不影响已启用设备）
        try:
            recover_xinput()
        except Exception:
            pass
        for _p in (SYNC_STATE_FILE, INPUT_BLOCK_FILE):
            try:
                if os.path.exists(_p):
                    os.remove(_p)
            except Exception:
                pass
        _SYNC_ACTIVE["on"] = False
        _SYNC_ACTIVE["ts"] = 0.0
        _SYNC_ACTIVE["prev_blocked"] = False
        # 上次若停在“键鼠同步”提示条，也一并收掉
        try:
            close_aux("labprotect/syncbar.py", "")
        except Exception:
            pass
        # 上次残留的锁屏/黑屏遮罩（locker.py 是独立进程，不会随 agent 退出）
        if _locker_running():
            try:
                unlock_screen()
            except Exception:
                pass
        # 无条件清掉 XWayland/XTEST 里可能残留的“鼠标键按下未抬起”：升级/强杀/
        # 断网时如果正好按着鼠标，XWayland 的 XTEST 按键状态不会随旧进程退出释放，
        # KWin 会冻结指针焦点 → 左键点不动、键盘也打不了字（右键点一下/补抬起才恢复）。
        try:
            _release_all_inputs(force_x11=True)
        except Exception:
            pass
        if had:
            note_error("启动时发现遗留的键鼠锁定状态，已自动解除（鼠标键盘可正常使用）")
    except Exception as e:
        try:
            note_error("启动清理键鼠锁定状态失败: %s" % e)
        except Exception:
            pass


def sync_watchdog():
    """同步超时保护：老师端异常断开（崩溃/断网）超过 12 秒没有任何同步信号时自动解锁。"""
    if not _SYNC_ACTIVE.get("on"):
        return False
    if time.time() - float(_SYNC_ACTIVE.get("ts", 0.0)) > 12:
        sync_mode(False)
        note_error("键鼠同步超过 12 秒无老师端信号（可能断网/老师端退出），已自动恢复学生键鼠")
        return True
    return False


def _locker_running():
    """是否还有锁屏/黑屏遮罩进程（locker.py，独立进程，不随 agent 退出）。"""
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit() or pid == str(os.getpid()):
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    a = f.read().replace(b"\0", b" ").decode("utf-8", "ignore")
            except Exception:
                continue
            if "labprotect" in a and "locker.py" in a:
                return True
    except Exception:
        pass
    return False


def _disconnect_unlock_after():
    """管理端失联多少秒后自动解除键鼠锁定/锁屏（默认 60 秒，可用环境变量覆盖）。"""
    try:
        v = float(os.environ.get("LABPROTECT_INPUT_UNLOCK_AFTER", "60") or 60)
        return max(10.0, v)
    except Exception:
        return 60.0


def disconnect_watchdog(elapsed):
    """管理端失联过久：自动解除“禁用键鼠 / 键鼠同步 / 锁屏黑屏”，防止永久锁死。

    现场故障链：老师点“禁用键鼠”（evdev EVIOCGRAB 独占物理键鼠）或“锁屏”后，
    管理端被关闭/换 IP/断网，学生机再也收不到解除指令，键鼠就永久失灵，
    除了重启没有出路。这里在心跳连续失败超过阈值（默认 60 秒）时自动恢复。
    网络只是短暂抖动（几秒）不会触发；管理端正常在线时始终由老师控制。
    """
    try:
        limit = _disconnect_unlock_after()
    except Exception:
        limit = 60.0
    if elapsed < limit:
        return False
    did = False
    locked = (os.path.exists(INPUT_BLOCK_FILE) or os.path.exists(SYNC_STATE_FILE)
              or bool(_SYNC_ACTIVE.get("on")))
    if locked:
        try:
            _SYNC_ACTIVE["on"] = False
            _SYNC_ACTIVE["ts"] = 0.0
            _SYNC_ACTIVE["prev_blocked"] = False
            try:
                _sync_banner(False)
            except Exception:
                pass
            input_control(False)
            for _p in (INPUT_BLOCK_FILE, SYNC_STATE_FILE):
                try:
                    if os.path.exists(_p):
                        os.remove(_p)
                except Exception:
                    pass
            did = True
            note_error("管理端失联超过 %d 秒，已自动恢复学生机键鼠（避免被永久锁死）" % int(limit))
            print("[agent] 管理端失联过久，已自动解除键鼠锁定", flush=True)
        except Exception as e:
            try:
                note_error("失联自动解锁键鼠失败: %s" % e)
            except Exception:
                pass
    if _locker_running():
        try:
            unlock_screen()
            did = True
            note_error("管理端失联超过 %d 秒，已自动解除锁屏/黑屏" % int(limit))
            print("[agent] 管理端失联过久，已自动解除锁屏/黑屏", flush=True)
        except Exception:
            pass
    return did


# ---------------- 禁用 / 恢复学生机键鼠 ----------------
INPUT_BLOCK_FILE = os.path.join(os.path.dirname(TOKEN_FILE), "input_blocked")
XINPUT = "/usr/bin/xinput"


def _parse_xinput_slaves(text):
    """从 `xinput list` 输出里挑出真实键鼠从设备（跳过 XTEST 虚拟设备）。

    xdotool 的远程控制走 XTEST，所以禁用从设备后学生自己不能操作，
    但老师远程控制仍然有效——这就是禁用键鼠要达到的效果。
    """
    ids = []
    for line in (text or "").splitlines():
        if "[slave" not in line:
            continue
        if "XTEST" in line:
            continue
        m = re.search(r"id=(\d+)", line)
        if m:
            ids.append(m.group(1))
    return ids


def recover_xinput():
    """兜底恢复：把当前所有 X11（XWayland）键鼠从设备启用一遍（幂等）。

    解锁/启动时都调一次：即使出现“状态文件丢失”“XWayland 重启后设备 id 变了”
    等异常，也不会留下被 xinput disable 锁死的设备。失败无妨（Wayland 原生
    会话本就由 evdev 控制）。
    """
    try:
        env = dict(os.environ)
        env.setdefault("DISPLAY", ":0")
        exe = XINPUT if os.path.isfile(XINPUT) else "xinput"
        r = subprocess.run([exe, "list"], env=env, capture_output=True,
                           text=True, timeout=5)
        ids = _parse_xinput_slaves(r.stdout)
    except Exception:
        return False
    for i in ids:
        try:
            subprocess.run([exe, "enable", str(i)], env=env, capture_output=True,
                           text=True, timeout=5)
        except Exception:
            pass
    return True


_EVDEV_LOCKER = None


def _evdev_locker():
    global _EVDEV_LOCKER
    if _evdevlock is None:
        return None
    if _EVDEV_LOCKER is None:
        _EVDEV_LOCKER = _evdevlock.EvdevLocker()
    return _EVDEV_LOCKER


def input_control(block):
    """禁用/恢复学生机物理鼠标键盘。

    优先 evdev EVIOCGRAB：Wayland 会话下 xinput disable 只作用于 XWayland 从设备，
    合成器仍直接收物理键鼠事件，锁不住；EVIOCGRAB 独占 /dev/input/event* 后合成器
    收不到物理输入，而老师远程控制走 fake_input/XTEST 注入照常有效。需要 root；
    不可用时退回 X11 的 xinput disable（保持旧行为）。
    """
    if block and is_local_mode():
        return False, "管理端本机与学生端互斥，禁止锁定本机键鼠"
    ensure_display()
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    exe = XINPUT if os.path.isfile(XINPUT) else "xinput"
    locker = _evdev_locker()
    if block:
        ev_names = []
        ev_ok = False
        if locker is not None:
            try:
                ev_ok, ev_names = locker.lock()
            except Exception as e:
                note_error("锁定物理键鼠(evdev)异常: %s" % e)
                ev_ok = False
        if ev_ok:
            # 顺手把 XWayland 从设备也禁用（兼容 X11 桌面/旧检测逻辑，失败无妨）
            xids = []
            try:
                r = subprocess.run([exe, "list"], env=env, capture_output=True,
                                   text=True, timeout=5)
                xids = _parse_xinput_slaves(r.stdout)
                for i in xids:
                    try:
                        subprocess.run([exe, "disable", i], env=env,
                                       capture_output=True, text=True, timeout=5)
                    except Exception:
                        pass
            except Exception:
                pass
            try:
                os.makedirs(os.path.dirname(INPUT_BLOCK_FILE), exist_ok=True)
                with open(INPUT_BLOCK_FILE, "w") as f:
                    json.dump({"mode": "evdev", "evdev": ev_names,
                               "xinput": xids}, f)
            except Exception:
                pass
            return True, "已禁用键鼠（%d 个设备，老师远程控制仍可用）" % len(ev_names)
        try:
            r = subprocess.run([exe, "list"], env=env, capture_output=True,
                               text=True, timeout=5)
        except Exception as e:
            return False, ("禁用键鼠失败：无法读 /dev/input 且缺少 xinput（%s）"
                           % e)
        ids = _parse_xinput_slaves(r.stdout)
        if not ids:
            return False, "禁用键鼠失败：无法锁定物理键鼠（需 root 读取 /dev/input，或 X11 会话的 xinput）"
        done = []
        for i in ids:
            try:
                rr = subprocess.run([exe, "disable", i], env=env, capture_output=True,
                                    text=True, timeout=5)
                if rr.returncode == 0:
                    done.append(i)
            except Exception:
                pass
        if not done:
            return False, "禁用键鼠失败：xinput 无法操作当前显示器"
        try:
            os.makedirs(os.path.dirname(INPUT_BLOCK_FILE), exist_ok=True)
            with open(INPUT_BLOCK_FILE, "w") as f:
                json.dump(done, f)
        except Exception:
            pass
        return True, "已禁用键鼠（%d 个设备，老师远程控制仍可用）" % len(done)
    ev_names = []
    if locker is not None:
        try:
            _ok, ev_names = locker.unlock()
        except Exception as e:
            note_error("恢复物理键鼠(evdev)异常: %s" % e)
    ids = []
    try:
        with open(INPUT_BLOCK_FILE) as f:
            saved = json.load(f) or []
        if isinstance(saved, list):
            ids = saved
        elif isinstance(saved, dict):
            ids = saved.get("xinput") or []
    except Exception:
        ids = []
    if not ids:
        try:
            r = subprocess.run([exe, "list"], env=env, capture_output=True,
                               text=True, timeout=5)
            ids = _parse_xinput_slaves(r.stdout)
        except Exception:
            ids = []
    for i in ids:
        try:
            subprocess.run([exe, "enable", str(i)], env=env, capture_output=True,
                           text=True, timeout=5)
        except Exception:
            pass
    # 保存的 id 可能与当前 XWayland 设备 id 不一致（Xwayland 重启/重登）：
    # 再按当前设备列表全量 enable 一遍兜底，保证 X11 应用也能恢复输入。
    try:
        recover_xinput()
    except Exception:
        pass
    try:
        os.remove(INPUT_BLOCK_FILE)
    except Exception:
        pass
    n = len(ev_names) or len(ids)
    return True, "已解除键鼠禁用（%d 个设备）" % n


# ---------------- 单机远程控制（老师实时画面窗口里的鼠标/键盘） ----------------
_RC_KEY_RE = re.compile(r"^[A-Za-z0-9_+.,-]{1,48}$")


def _rc_coord(e, last_pos):
    """把老师画面坐标换算成学生机屏幕坐标（老师发过 cursor 画布尺寸）。"""
    x, y = e.get("x"), e.get("y")
    if x is None or y is None:
        return None
    try:
        x, y = int(x), int(y)
    except Exception:
        return None
    src = last_pos.get("src")
    if src and src[0] > 0 and src[1] > 0:
        sw, sh = src
        dw, dh = screen_size()
        x = int(x * dw / sw)
        y = int(y * dh / sh)
    return max(0, min(x, 10000)), max(0, min(y, 10000))


def _replay_rc_event(e, last_pos, cmds):
    """把远程控制事件翻译成 xdotool 批量脚本行。"""
    t = e.get("t")
    if t == "cursor":
        w, h = e.get("w", 0), e.get("h", 0)
        if w > 0 and h > 0:
            last_pos["src"] = (int(w), int(h))
        return True
    if t == "reset":
        last_pos.clear()
        # 会话结束/重置时把还按着的鼠标键补发抬起，避免学生机鼠标键卡住
        _release_all_inputs()
        return True
    if t in ("move", "mdown", "mup", "click", "wheel"):
        btn = str(e.get("btn", "1"))
        if btn not in ("1", "2", "3"):
            btn = "1"
        if t == "mup":
            cmds.append("mouseup " + btn)
            return True
        if t == "wheel":
            d = int(e.get("delta") or 0)
            b = "4" if d > 0 else "5"
            for _ in range(min(abs(d) or 1, 10)):
                cmds.append("click " + b)
            return True
        xy = _rc_coord(e, last_pos)
        if not xy:
            return False
        x, y = xy
        cmds.append("mousemove %d %d" % (x, y))
        last_pos["cur"] = (x, y)
        if t == "mdown":
            cmds.append("mousedown " + btn)
        elif t == "click":
            cmds.append("click " + btn)
        return True
    if t == "key":
        key = str(e.get("key", ""))
        if _RC_KEY_RE.match(key):
            cmds.append("key --clearmodifiers " + key)
            return True
        return False
    if t in ("keydown", "keyup"):
        key = str(e.get("key", ""))
        if _RC_KEY_RE.match(key):
            cmds.append(t + " " + key)
            return True
        return False
    return False


# 拖动（按住鼠标移动窗口）回放必须留出的真实时间间隔。
# X11/KWin 靠"按下 → 若干 motion → 抬起"的事件流识别窗口拖动；若 press/motion/release
# 在同一瞬间发完，窗口管理器只会当成一次单击，表现为"点住拖动窗口不动"。
# Input Director（软件 KVM）正是逐事件、带间隔下发，这里对齐它的做法。
_DRAG_PRESS_GAP = 0.03     # mousedown 落地后到第一个 motion 的间隔（给合成器抓取窗口的时间）
_DRAG_MOVE_GAP = 0.010     # 拖动过程中相邻 motion 的间隔（≈100Hz，跟得上教师端采样不积压）


def _apply_live_events(evs, since, last_pos):
    """回放一批键鼠同步/单机控制事件（token 流与房间流共用）。

    - 空闲移动：连续 move 合并成最后一条，减少无效移动；
    - 拖动移动（按住鼠标期间）：**不合并**每个 move，并在 press/motion 之间插入
      真实时间间隔（xdotool/Wayland 均支持 sleep 命令），否则窗口管理器识别不出
      拖动，"点住拖动窗口"会失效；
    - sync_ping 只刷新同步活跃时间、不回放（学生端 12 秒收不到心跳会自动解锁）；
    - type 走文字输入（支持中文）；其余事件交给 _replay_rc_event 翻译成
      xdotool/Wayland fake_input 命令后一次性执行。
    返回更新后的 since（服务端事件序号）。
    """
    if not evs:
        return since
    if _SYNC_ACTIVE.get("on"):
        _SYNC_ACTIVE["ts"] = time.time()
    # 跨批次跟踪鼠标按下状态：拖动可能横跨多个轮询批次，必须记住是否仍按住。
    pressed = last_pos.get("pressed") or set()
    merged = []
    for e in evs:
        t = e.get("t")
        if t == "mdown":
            pressed.add(str(e.get("btn", "1")))
        elif t == "mup":
            pressed.discard(str(e.get("btn", "1")))
        dragging = bool(pressed)
        if (t == "move" and merged and merged[-1].get("t") == "move"
                and not dragging and not merged[-1].get("_drag")):
            merged[-1] = e
        else:
            item = dict(e)
            if t == "move" and dragging:
                item["_drag"] = True       # 标记为拖动轨迹点：不合并、回放时加间隔
            merged.append(item)
    last_pos["pressed"] = pressed
    cmds = []
    for e in merged:
        try:
            since = max(since, int(e.get("seq", since)))
        except Exception:
            pass
        t = e.get("t")
        if t == "sync_ping":
            continue          # 老师端心跳：只更新活跃时间，不回放
        if t == "type":
            if cmds:
                _run_xdo_script(cmds)
                cmds = []
            txt = (e.get("text") or "")[:500]
            if txt:
                _type_text(txt)
            continue
        _replay_rc_event(e, last_pos, cmds)
        if t == "mdown":
            cmds.append("sleep %.3f" % _DRAG_PRESS_GAP)
        elif e.get("_drag"):
            cmds.append("sleep %.3f" % _DRAG_MOVE_GAP)
    if cmds:
        _run_xdo_script(cmds)
    return since


_XDO_ERR_TS = [0.0]
_WL_STATE = {"obj": None, "last_try": 0.0, "logged": False}


def _wl_input(force=False):
    """取 Wayland 输入注入对象（ukui-kwin 的 org_kde_kwin_fake_input）。

    Wayland 会话里 xdotool(XTEST) 动不了真实指针/焦点，必须走合成器的
    fake_input 协议；合成器不支持或连接失败时返回 None，调用方退回 xdotool。
    """
    if _wlinput is None:
        return None
    if os.environ.get("LABPROTECT_INPUT_BACKEND", "").lower() == "xdotool":
        return None
    obj = _WL_STATE.get("obj")
    if obj is not None:
        try:
            if obj.alive():
                return obj
        except Exception:
            pass
        _wl_drop()
    now = time.time()
    if not force and now - float(_WL_STATE.get("last_try", 0.0)) < 15:
        return None
    _WL_STATE["last_try"] = now
    try:
        uid = None
        try:
            ident = _desktop_identity()
            if ident:
                uid = ident[0]
        except Exception:
            uid = None
        disp = os.environ.get("LABPROTECT_WAYLAND_DISPLAY", "") or None
        obj = _wlinput.WaylandFakeInput(uid=uid, display_name=disp, log=note_error)
        if obj.connect():
            _WL_STATE["obj"] = obj
            return obj
    except Exception as e:
        if not _WL_STATE.get("logged"):
            _WL_STATE["logged"] = True
            note_error("Wayland 输入注入不可用（将退回 xdotool）: %s" % e)
    return None


def _wl_drop():
    obj = _WL_STATE.get("obj")
    _WL_STATE["obj"] = None
    _WL_STATE["last_try"] = time.time()
    if obj is not None:
        try:
            obj.release_all()
        except Exception:
            pass
        try:
            obj.close()
        except Exception:
            pass


def _type_text(text):
    """把一段文字输入到学生机当前焦点（Wayland 走 fake_input，否则 xdotool）。"""
    text = (text or "")[:500]
    if not text:
        return
    wl = _wl_input()
    if wl is not None:
        try:
            if wl.type_text(text):
                return
            # 返回 False = ASCII 可直接打，但含中文且剪贴板协议不可用：
            # 不丢弃连接，直接退回 xdotool（X11 下 xdotool type 可输入中文）
        except Exception as e:
            note_error("Wayland 文字输入异常，改走 xdotool: %s" % e)
            _wl_drop()
    ensure_display()
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    try:
        subprocess.run([XDOTOOL, "type", "--clearmodifiers", "--delay", "4", "--", text],
                       env=env, capture_output=True, timeout=10)
    except Exception:
        pass


# ---------------- X11 指针后端（XTEST + EWMH 标题栏） ----------------
# 银河麒麟 UKUI Wayland 上 org_kde_kwin_fake_input 的鼠标按键可能失效（光标能移动、
# 悬停高亮正常，但点不动/拖不动窗口；向日葵远程鼠标同样失效）。桌面默认
# QT_QPA_PLATFORM=xcb / GDK_BACKEND=x11，应用都在 XWayland 上：指针事件改走
# 常驻 xdotool(XTEST) 注入，窗口标题栏按钮/拖动用 EWMH 消息完成。
_X11_PTR = {"obj": None, "tried": 0.0, "err_ts": 0.0}


def _pointer_env():
    """构造 X11 指针/窗口管理所需的桌面显示环境与身份。"""
    ensure_display()
    env = dict(os.environ)
    if not env.get("DISPLAY"):
        env["DISPLAY"] = ":0"
    ident = None
    try:
        ident = _desktop_identity()
    except Exception:
        ident = None
    if ident and os.geteuid() == 0:
        try:
            uid, gid, name, home = ident
            env = _build_desktop_env(uid, name, home, dict(os.environ))
            if not env.get("DISPLAY"):
                env["DISPLAY"] = ":0"
        except Exception:
            pass
    return env, ident


def _get_x11_pointer():
    obj = _X11_PTR.get("obj")
    if obj is not None:
        return obj
    now = time.time()
    if now - float(_X11_PTR.get("tried", 0.0)) < 8.0:
        return None
    _X11_PTR["tried"] = now
    try:
        import x11pointer
        env, ident = _pointer_env()
        p = x11pointer.X11Pointer(env=env, ident=ident)
        if not p._dpy:
            p.close()
            return None
        _X11_PTR["obj"] = p
        return p
    except Exception as e:
        if now - float(_X11_PTR.get("err_ts", 0.0)) > 60:
            _X11_PTR["err_ts"] = now
            note_error("X11 指针后端不可用（回退 Wayland fake_input）: %s" % e)
        return None


def _drop_x11_pointer():
    obj = _X11_PTR.get("obj")
    _X11_PTR["obj"] = None
    if obj is not None:
        try:
            obj.release_all()
        except Exception:
            pass
        try:
            obj.close()
        except Exception:
            pass


def _release_x11_pointer(force=False):
    """远程控制结束时兜底松开鼠标键（防止异常中断把学生机鼠标键卡在按下状态）。

    force=True 时即使当前进程还没建过指针对象（例如刚启动/升级后，或上次
    被强杀没走到清理），也临时建一个 X11 连接补发左中右键抬起，清掉
    XWayland 里上一进程遗留的“只按下没抬起”。
    """
    obj = _X11_PTR.get("obj")
    if obj is None and force:
        try:
            obj = _get_x11_pointer()
        except Exception:
            obj = None
    if obj is not None:
        try:
            obj.release_all()
        except Exception:
            pass


def _release_all_inputs(force_x11=False):
    """松开两个指针后端（X11 XTEST / Wayland fake_input）可能仍按住的鼠标键。

    XTEST 或 Wayland fake_input 只发按下不发抬起时，KWin 的指针按键状态会一直
    卡在按下，指针焦点被冻结：光标能动但左键点不动、键盘输入也不到窗口，必须
    补发抬起才恢复。会话结束、reset、连接断开、进程退出/启动时统一补发抬起。
    """
    _release_x11_pointer(force=force_x11)
    wl = _WL_STATE.get("obj")
    if wl is not None:
        try:
            wl.release_all()
        except Exception:
            pass


def _heal_stale_pointer():
    """兜底自愈：远程控制/同步中途 mup 丢失，鼠标键按下超过 25 秒仍没抬起时补发抬起。"""
    obj = _X11_PTR.get("obj")
    if obj is None:
        return False
    try:
        if obj.pressed_stale(25.0):
            obj.release_all()
            note_error("检测到远程控制遗留的鼠标按下未抬起，已自动松开（避免点击/键盘失效）")
            return True
    except Exception:
        pass
    return False


def _run_cmds_x11_pointer(ptr, cmds):
    """用 X11 指针后端执行鼠标命令，返回剩余的非鼠标命令（键盘等走原路径）。

    注意：这里不吞鼠标注入异常——一旦 X11 后端出错（显示断开/xdotool 退出），
    异常交给 _run_xdo_script 捕获并丢弃实例、整批回退原路径，避免事件静默丢失。
    """
    other = []
    for c in cmds:
        s = str(c).strip()
        if not s:
            continue
        toks = s.split()
        cmd = toks[0]
        if cmd == "mousemove" and len(toks) >= 3:
            try:
                mx, my = int(float(toks[1])), int(float(toks[2]))
            except Exception:
                continue
            ptr.move(mx, my)
        elif cmd == "mousedown" and len(toks) >= 2:
            b = str(toks[1])
            if b == "1":
                x, y = ptr._last_xy
                ptr.press_left(x, y)
            else:
                ptr.button(b, True)
        elif cmd == "mouseup" and len(toks) >= 2:
            b = str(toks[1])
            if b == "1":
                x, y = ptr._last_xy
                ptr.release_left(x, y)
            else:
                ptr.button(b, False)
        elif cmd == "click" and len(toks) >= 2:
            b = str(toks[1])
            if b in ("4", "5"):
                ptr.wheel(b == "4", 1)
            elif b == "1":
                x, y = ptr._last_xy
                ptr.press_left(x, y)
                time.sleep(0.02)
                ptr.release_left(x, y)
            else:
                ptr.button(b, True)
                time.sleep(0.02)
                ptr.button(b, False)
        elif cmd == "sleep":
            try:
                sec = float(toks[1])
            except Exception:
                sec = 0.0
            sec = max(0.0, min(sec, 0.5))
            if sec > 0:
                time.sleep(sec)
        elif cmd in _PTR_SCRIPT_CMDS:
            continue
        else:
            other.append(c)
    return other


_PTR_SCRIPT_CMDS = ("mousemove", "mousedown", "mouseup", "click")


def _run_xdo_script(cmds):
    if not cmds:
        return
    # 1) 首选 X11 指针后端（XTEST 常驻 xdotool + EWMH 标题栏/拖动）
    try:
        want_ptr = False
        for c in cmds:
            t = str(c).strip().split()
            if t and t[0] in _PTR_SCRIPT_CMDS:
                want_ptr = True
                break
        if want_ptr:
            xp = _get_x11_pointer()
            if xp is not None:
                try:
                    rest = _run_cmds_x11_pointer(xp, cmds)
                except Exception as e:
                    now = time.time()
                    if now - float(_X11_PTR.get("err_ts", 0.0)) > 60:
                        _X11_PTR["err_ts"] = now
                        note_error("X11 指针回放异常，回退 Wayland/xdotool: %s" % e)
                    _drop_x11_pointer()
                    rest = list(cmds)
                else:
                    if not rest:
                        return
                    cmds = rest
    except Exception:
        pass
    wl = _wl_input()
    if wl is not None:
        try:
            if wl.exec_cmds(cmds):
                return
        except Exception as e:
            note_error("Wayland 输入注入执行异常，改走 xdotool: %s" % e)
        _wl_drop()
    ensure_display()
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    try:
        r = subprocess.run([XDOTOOL, "-"], input="\n".join(cmds) + "\n", env=env,
                           capture_output=True, text=True, timeout=6)
        if r.returncode != 0 and time.time() - _XDO_ERR_TS[0] > 60:
            _XDO_ERR_TS[0] = time.time()
            note_error("远程控制回放失败（xdotool rc=%s）：%s"
                       % (r.returncode, (r.stderr or "").strip()[:160]))
    except Exception as e:
        if time.time() - _XDO_ERR_TS[0] > 60:
            _XDO_ERR_TS[0] = time.time()
            note_error("远程控制回放异常：%s" % e)


def _rc_selftest():
    """远程控制前置自检：Wayland fake_input 或 xdotool 至少一个可用。"""
    try:
        ensure_display()
        wl = _wl_input(force=True)
        if wl is not None:
            return
        if not (os.path.isfile(XDOTOOL) or shutil.which("xdotool")):
            note_error("学生机缺少 xdotool，远程控制/键鼠同步无法生效；请安装："
                       "sudo apt install -y xdotool")
            return
        env = dict(os.environ)
        env.setdefault("DISPLAY", ":0")
        r = subprocess.run([XDOTOOL, "getdisplaygeometry"], env=env,
                           capture_output=True, text=True, timeout=5)
        if r.returncode != 0:
            note_error("xdotool 连不上学生机桌面（DISPLAY=%s）：%s"
                       % (env.get("DISPLAY", ""), (r.stderr or "").strip()[:160]))
    except Exception as e:
        note_error("远程控制回放自检异常：%s" % e)


def rc_loop(server, token, stop_flag):
    """学生端：轮询自己专属的远程控制事件流（按 token，不影响同房间其他机器）。"""
    ensure_display()
    _rc_selftest()
    since = 0
    try:
        st = _sess().get(f"{server}/api/input_state",
                          params={"token": token}, timeout=5).json()
        since = int(st.get("seq", 0))
    except Exception:
        pass
    last_pos = {}
    last_ok = time.time()
    released_on_fail = False
    while stop_flag.get("on"):
        if is_local_mode():
            time.sleep(1.0)
            continue
        got_evs = False
        poll_ok = False
        try:
            d = _sess().get(f"{server}/api/input_poll",
                             params={"token": token, "since": since, "wait": 1.5},
                             timeout=6).json()
            poll_ok = True
            # 服务端流被清过（旧版 input_clear 会把 seq 归零）或服务端重启后，
            # 服务端当前最大 seq 会小于本地 since；此时必须把 since 归零重新对齐，
            # 不然学生端会永远认为“没有新事件”，单机远程控制/键鼠同步都失效。
            if int(d.get("seq", 0) or 0) < since:
                since = 0
                continue
            evs = d.get("events", []) or []
            if evs:
                got_evs = True
                since = _apply_live_events(evs, since, last_pos)
        except Exception:
            pass
        if poll_ok:
            last_ok = time.time()
            released_on_fail = False
        elif not released_on_fail and (time.time() - last_ok) > 3.0:
            # 管理端断开/崩溃/断网：老师那边按着的鼠标不会再发 mup 过来，
            # 必须在这里补发抬起，否则学生机左键卡住、键盘焦点也被冻结。
            released_on_fail = True
            try:
                last_pos.get("pressed", set()).clear()
            except Exception:
                pass
            _release_all_inputs()
        if not got_evs:
            time.sleep(0.06)
    _release_all_inputs()


def _student_desktop_dir():
    """学生机当前桌面登录用户的桌面目录（中文「桌面」优先），返回 (目录, 身份)。"""
    ov = (os.environ.get("LABPROTECT_DESKTOP_DIR") or "").strip()
    if ov:
        return ov, _desktop_identity()
    ident = _desktop_identity()
    home = ident[3] if ident else os.path.expanduser("~")
    for n in ("桌面", "Desktop"):
        d = os.path.join(home, n)
        if os.path.isdir(d):
            return d, ident
    return home, ident


def _teacher_files_manifest():
    return (os.environ.get("LABPROTECT_TEACHER_FILES_JSON")
            or "/var/.labprotect/teacher_files.json")


def _record_teacher_file(name, path):
    """记录老师下发的文件（供学生端「老师文件」窗口列出桌面上的这些文件）。"""
    mp = _teacher_files_manifest()
    try:
        os.makedirs(os.path.dirname(mp), exist_ok=True)
        items = []
        try:
            with open(mp, encoding="utf-8") as f:
                old = json.load(f)
            if isinstance(old, list):
                items = [x for x in old if isinstance(x, dict)]
        except Exception:
            items = []
        items = [x for x in items if x.get("path") != path]
        items.append({"name": name, "path": path, "ts": time.time()})
        items = items[-200:]
        tmp = mp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
        os.replace(tmp, mp)
        try:
            os.chmod(mp, 0o644)
        except Exception:
            pass
    except Exception:
        pass


def receive_file(name, server):
    """老师文件分发：直接保存到学生机桌面（不覆盖学生已有同名不同内容文件）。

    同名且内容完全一致 → 覆盖更新；同名但内容不同 → 自动改名为「名字 (1).扩展名」。
    写完后把属主改回桌面登录用户，并记入老师文件清单，供「老师文件」窗口查看。
    """
    import filecmp
    import tempfile
    import urllib.parse
    safe = os.path.basename(str(name or "").strip())
    if not safe or safe in (".", ".."):
        return False, "非法文件名"
    desk, ident = _student_desktop_dir()
    try:
        os.makedirs(desk, exist_ok=True)
    except Exception as e:
        return False, "无法创建桌面目录: %s" % e
    url = f"{server}/api/download_file?name={urllib.parse.quote(safe)}"
    fd, tmp = tempfile.mkstemp(prefix=".lp_recv_", dir=desk)
    os.close(fd)
    try:
        with _sess().get(url, stream=True, timeout=1800) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        dest = os.path.join(desk, safe)
        if os.path.exists(dest):
            try:
                same = filecmp.cmp(tmp, dest, shallow=False)
            except Exception:
                same = False
            if not same:
                stem, ext = os.path.splitext(safe)
                i = 1
                while True:
                    cand = os.path.join(desk, "%s (%d)%s" % (stem, i, ext))
                    if not os.path.exists(cand):
                        dest = cand
                        break
                    i += 1
        os.replace(tmp, dest)
        tmp = ""
        try:
            if ident and os.geteuid() == 0:
                os.chown(dest, ident[0], ident[1])
        except Exception:
            pass
        try:
            os.chmod(dest, 0o644)
        except Exception:
            pass
        _record_teacher_file(os.path.basename(dest), dest)
        return True, "文件已保存到学生机桌面：%s" % os.path.basename(dest)
    except Exception as e:
        return False, "接收老师文件失败: %s" % e
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except Exception:
                pass


def _collect_file_auto(path, server, token, exts=None, latest_only=False):
    """旧版静默收集（图形提交窗口不可用时兜底）；扫描目录中符合条件的文件逐个上传。

    path       : 要搜集的目录（默认 /opt/labshare/homework）
    exts       : 逗号分隔的扩展名白名单，如 "doc,docx,pdf"；为空表示全部
    latest_only: 只交每个文件的最新一份（默认全交）
    """
    import urllib.parse
    folder = (path or "/opt/labshare/homework").strip()
    if not os.path.isdir(folder):
        # 尝试几个常见作业目录兜底
        for cand in ("/opt/labshare/作业", "/opt/labshare/homework",
                     os.path.expanduser("~/桌面/作业"), os.path.expanduser("~/作业")):
            if os.path.isdir(cand):
                folder = cand
                break
    if not os.path.isdir(folder):
        return False, f"目录不存在: {folder}"
    allow = None
    if exts:
        allow = set(e.strip().lower().lstrip(".") for e in str(exts).split(",") if e.strip())
    files = []
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for n in names:
            if n.startswith("."):
                continue
            if allow and os.path.splitext(n)[1].lower().lstrip(".") not in allow:
                continue
            fp = os.path.join(root, n)
            try:
                if os.path.isfile(fp):
                    files.append(fp)
            except Exception:
                pass
    if not files:
        return False, f"目录里没有符合条件的文件: {folder}"
    ok_n = fail_n = 0
    msgs = []
    for fp in files[:200]:  # 单次最多 200 个，避免误传整盘
        try:
            name = os.path.basename(fp)
            with open(fp, "rb") as fh:
                data = fh.read()
            qs = urllib.parse.quote(name)
            url = (f"{server}/api/submit_upload?token={urllib.parse.quote(token)}&name={qs}")
            r = _sess().post(url, data=data,
                              headers={"Content-Type": "application/octet-stream",
                                       **sig_headers(token, data)}, timeout=1800)
            if r.status_code == 200 and r.json().get("ok"):
                ok_n += 1
            else:
                fail_n += 1
                msgs.append(f"{name}:{r.status_code}")
        except Exception as e:
            fail_n += 1
            msgs.append(f"{os.path.basename(fp)}:{e.__class__.__name__}")
    msg = f"上交 {ok_n} 份成功"
    if fail_n:
        msg += f"，{fail_n} 份失败({'; '.join(msgs[:5])})"
    return fail_n == 0, msg


def collect_file(path, server, token, exts=None, latest_only=False,
                 max_count=0, max_mb=0.0):
    """老师发起“文件收集”：在学生桌面弹出提交窗口，学生勾选后上传。

    旧版是静默扫目录直接传，学生端既没有入口也没有任何提示，老师在教师机
    点了“开始收取”后学生根本不知道（反馈“没看见弹出窗口”就是这个问题）。
    现在改为弹窗：列出老师指定目录/类型的文件并默认勾选，学生可
    添加/取消勾选后提交；agent 等窗口结束并解析结果回报给管理端。
    图形组件缺失时退回旧的静默上传，保证老环境还能收作业。
    """
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "collect_dialog.py")
    if not os.path.isfile(script):
        return _collect_file_auto(path, server, token, exts, latest_only)
    # 学生自己已经点开「交作业」窗口时不再重复拉起第二个提交窗口
    try:
        import fcntl as _fcntl
        _d = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        _lp = os.path.join(_d, "labprotect-collect-%d.lock" % os.getuid())
        if os.path.exists(_lp):
            _fd = os.open(_lp, os.O_RDWR)
            try:
                try:
                    _fcntl.flock(_fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                except Exception:
                    return True, "文件提交窗口已经打开，未重复弹出（学生在窗口里提交后会回报）"
                try:
                    _fcntl.flock(_fd, _fcntl.LOCK_UN)
                except Exception:
                    pass
            finally:
                try:
                    os.close(_fd)
                except Exception:
                    pass
    except Exception:
        pass
    ensure_display()
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    cmd = [PY_BIN, script, "--server", server, "--token", token,
           "--path", str(path or ""), "--exts", str(exts or ""),
           "--max-count", str(int(max_count or 0)),
           "--max-mb", str(float(max_mb or 0))]
    try:
        p = subprocess.Popen(cmd, env=env, start_new_session=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            out, err = p.communicate(timeout=600)
        except subprocess.TimeoutExpired:
            p.kill()
            try:
                p.communicate(timeout=5)
            except Exception:
                pass
            return False, "等待学生选择文件超时（10 分钟），已关闭提交窗口"
    except Exception:
        return _collect_file_auto(path, server, token, exts, latest_only)
    text = (out or b"").decode("utf-8", "ignore")
    res = None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                res = json.loads(line)
                break
            except Exception:
                pass
    if not isinstance(res, dict):
        detail = (err or b"").decode("utf-8", "ignore").strip().splitlines()
        tail = detail[-1][:100] if detail else ""
        # 窗口起不来（例如没有 X 会话）时兜底自动扫描，不让老师这一单白收
        ok, msg = _collect_file_auto(path, server, token, exts, latest_only)
        if ok:
            return True, msg + "（提交窗口未能弹出，已自动收集）"
        return False, "提交窗口异常退出" + (("：" + tail) if tail else "")
    return bool(res.get("ok")), str(res.get("msg") or ("提交完成" if res.get("ok") else "未提交"))


# ---------------- 监控/广播/网络/资产 ----------------
_DISPLAY_READY = [False]


def ensure_display():
    """让以 root 跑的服务能连到当前登录用户的 X 桌面。

    systemd 系统服务启动时没有 DISPLAY / XAUTHORITY，而且服务通常在开机时
    就先跑过一次（那时用户还没登录，X socket / 认证文件都不存在）。旧实现
    只查一次并永久缓存，等用户登录后也不会再找 XAUTHORITY，于是之后拉起的
    学生端浮动工具栏/广播窗口连不上 X，表现为"工具栏没出现"。
    现在每次调用都确认 socket 与 XAUTHORITY，并优先选最新的认证文件。
    """
    import glob

    def sock_ok(d):
        if not d or not d.startswith(":"):
            return False
        num = d.lstrip(":").split(".")[0]
        return os.path.exists("/tmp/.X11-unix/X%s" % num)

    disp = os.environ.get("DISPLAY", "")
    if not sock_ok(disp):
        found = False
        for i in range(10):
            if os.path.exists("/tmp/.X11-unix/X%d" % i):
                os.environ["DISPLAY"] = ":%d" % i
                disp = ":%d" % i
                found = True
                break
        if not found:
            if not disp:
                os.environ["DISPLAY"] = ":0"
            return os.environ.get("DISPLAY", "")

    xa = os.environ.get("XAUTHORITY", "")
    if xa and os.path.isfile(xa):
        return disp
    cands = []
    cands += glob.glob("/home/*/.Xauthority")
    cands += glob.glob("/run/user/*/gdm/Xauthority")
    cands += glob.glob("/run/user/*/.mutter-Xwaylandauth*")
    cands += glob.glob("/run/user/*/Xauthority")
    cands += glob.glob("/run/lightdm/root/:0")
    cands += glob.glob("/var/run/lightdm/root/:0")
    cands += glob.glob("/tmp/xauth_*")
    cands += glob.glob("/root/.Xauthority")
    best, best_m = "", 0.0
    for c in cands:
        try:
            if os.path.isfile(c):
                m = os.path.getmtime(c)
                if m > best_m:
                    best, best_m = c, m
        except Exception:
            continue
    if best:
        os.environ["XAUTHORITY"] = best
    return disp


_SHOT_APP = [None]


def _shot_qapp():
    """截屏用的 QApplication：全局只建一次，之后一直复用。

    以前每次截屏都 `QApplication.instance() or QApplication([])`，局部引用一丢
    QApplication 就被销毁，下一拍（监控 1.5 秒一次）又重建一个：每次重建 Qt 都
    重新初始化（几毫秒~上百毫秒 + 一堆 'QStandardPaths: XDG_RUNTIME_DIR not set'
    告警写进 journal），还反复建立/断开 X 连接，学生机周期性卡顿、鼠标延迟。
    """
    from PyQt5.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        _SHOT_APP[0] = QApplication([])
        app = _SHOT_APP[0]
    return app


def capture_screen(path="/tmp/.lp_shot.jpg", max_width=0, quality=60):
    """截屏（多方案兜底）。

    先用 Qt 直接抓屏：毫秒级，且不依赖 imagemagick/scrot 是否装好；
    Qt 抓不到（Wayland 会话、没装 PyQt5）时再退回 import / scrot 等命令。
    max_width 用于"学生画面转播"这类连续传输：缩到 1280 宽后一帧只有几十 KB，
    一个机房几十台同时接收也不至于把交换机打满。
    """
    ensure_display()
    try:
        from PyQt5.QtCore import QBuffer, QByteArray, Qt
        from PyQt5.QtGui import QGuiApplication
        _app = _shot_qapp()
        scr = QGuiApplication.primaryScreen()
        if scr:
            pm = scr.grabWindow(0)
            if not pm.isNull():
                if max_width and pm.width() > max_width:
                    pm = pm.scaledToWidth(max_width, Qt.SmoothTransformation)
                ba = QByteArray()
                buf = QBuffer(ba)
                buf.open(QBuffer.WriteOnly)
                pm.save(buf, "JPG", quality)
                buf.close()
                if len(ba) > 1000:
                    with open(path, "wb") as f:
                        f.write(bytes(ba))
                    return path
    except Exception:
        pass
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    for cmd in [f"import -window root {path}",
                f"scrot -o -z {path}",
                f"gnome-screenshot -f {path}",
                f"deepin-screen-recorder -- area 0 0 0 0 -f {path}"]:
        r = subprocess.run(cmd, shell=True, env=env, capture_output=True)
        if r.returncode == 0 and os.path.isfile(path) and os.path.getsize(path) > 1000:
            if max_width:
                try:                      # 命令行截出来的是原图，统一缩一遍
                    from PyQt5.QtGui import QPixmap
                    pm = QPixmap(path)
                    if not pm.isNull() and pm.width() > max_width:
                        pm.scaledToWidth(max_width, Qt.SmoothTransformation).save(path, "JPG", quality)
                except Exception:
                    pass
            return path
    note_error("截屏失败：Qt 与 import/scrot 都取不到屏幕"
               "（DISPLAY=%s XAUTHORITY=%s）。若系统是 Wayland 会话，"
               "需要在登录会话里运行客户端，或改用 X11 会话。"
               % (os.environ.get("DISPLAY", "?"),
                  os.environ.get("XAUTHORITY", "未设置")))
    return None


def monitor_upload(server, token):
    f = capture_screen()
    if not f:
        return False, "截屏失败（请安装 imagemagick 或 scrot）"
    with open(f, "rb") as fp:
        _sess().post(f"{server}/api/monitor", params={"token": token},
                      data=fp, timeout=30)
    os.remove(f)
    return True, "截图已上传"


STUDENTBAR_PATTERN = "labprotect.*studentbar.py"


def _studentbar_pids():
    """在跑的学生端浮动工具栏进程 pid 列表（只认解释器是 python* 且参数里有
    studentbar.py 的真实进程，避免 pgrep -f 自匹配，见 studentbar_running 说明）。"""
    pids = []
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    raw = f.read()
            except Exception:
                continue
            parts = [x.decode("utf-8", "ignore") for x in raw.split(b"\x00") if x]
            if len(parts) < 2:
                continue
            if not os.path.basename(parts[0]).lower().startswith("python"):
                continue
            for a in parts[1:]:
                if os.path.basename(a) == "studentbar.py":
                    pids.append(int(pid))
                    break
    except Exception:
        pass
    return pids


def studentbar_running():
    """学生端浮动工具栏是否在跑。

    ⚠ 绝不能用 `pgrep -f 'labprotect.*studentbar.py'`：run() 走 shell=True，
    会先起 `/bin/sh -c "pgrep -f 'labprotect.*studentbar.py'"`，这个 sh 自己的
    命令行里就含 labprotect 和 studentbar.py，正则匹配到自己 → 永远返回 True
    → ensure_studentbar 永远不启动工具栏（现场"学生端客户端没见浮动工具栏"
    就是这么来的）。这里直接读 /proc/cmdline，只认「解释器是 python* 且参数
    里有 studentbar.py」的真实进程。
    """
    return bool(_studentbar_pids())


def _self_version():
    """学生端客户端版本（安装目录 VERSION 文件，由打包写入）。"""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION"),
                  "r", encoding="utf-8") as f:
            return (f.read().strip() or "")[:32]
    except Exception:
        return ""


def _studentbar_version():
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "VERSION")) as f:
            return f.read().strip()
    except Exception:
        return ""


def _studentbar_pid_file():
    return os.path.join(os.path.dirname(TOKEN_FILE), "studentbar.pid")


# 本进程刚拉起的悬浮栏：{"pid": 子进程 pid, "ts": 拉起时间}。
# 悬浮栏（PyQt5）从启动到写 studentbar.pid 需要几秒；这期间如果被
# restart_stale_studentbar 当成“旧版进程”杀掉，会出现反复“杀掉→拉起”，
# 学生点悬浮栏时进程正在被替换，表现为点击没反应（升级/重启后尤其常见）。
_STUDENTBAR_LAUNCH = {"pid": 0, "ts": 0.0}
_STUDENTBAR_START_GRACE = 60.0


def restart_stale_studentbar():
    """升级后结束仍在运行的旧版悬浮栏进程，让 ensure_studentbar 拉起新版。

    为什么需要：旧版悬浮栏是旧 agent 用 start_new_session 拉起的独立进程，
    升级时停掉/重启 agent 它不会跟着退出；新 agent 一看到"已有 studentbar
    在跑"就直接返回，于是新装的界面代码（可左右拖动的悬浮条、拖拽提交等）
    根本没被用上，现场表现就是"装了新包但没变化/进度条还是拖不动"。
    新版启动时会在 studentbar.pid 写入 pid + VERSION；发现 pid 文件缺失或
    版本号与当前 VERSION 不一致（旧版不会写这个文件），就结束旧进程。
    """
    pids = _studentbar_pids()
    if not pids:
        # 没有悬浮栏在跑：顺手清掉上一轮/上次开机遗留的 pid 文件。
        # 否则 ensure_studentbar 刚拉起的新悬浮栏还没写自己的 pid 文件时，
        # 下一轮会把这份旧记录当成“当前跑的是旧版”而误杀。
        try:
            os.remove(_studentbar_pid_file())
        except Exception:
            pass
        return False
    cur = _studentbar_version()
    info = {}
    try:
        with open(_studentbar_pid_file(), encoding="utf-8") as f:
            info = json.load(f) or {}
    except Exception:
        info = {}
    try:
        rec_pid = int(info.get("pid") or -1)
    except Exception:
        rec_pid = -1
    rec_ver = str(info.get("version") or "")
    if cur and rec_ver == cur and rec_pid in pids:
        return False                      # 正在跑的就是当前版本
    # 本进程刚拉起、还在启动阶段（导入 PyQt5/创建界面，尚未写 pid 文件）的新悬浮栏：
    # 给足启动宽限期，不要当成旧版杀掉。若 pid 文件是上一轮残留（指向已不在运行的
    # 进程），先把它删掉，让新悬浮栏启动完成后写入自己的 pid + 版本。
    now = time.time()
    sp_pid = int(_STUDENTBAR_LAUNCH.get("pid") or 0)
    sp_ts = float(_STUDENTBAR_LAUNCH.get("ts") or 0.0)
    if sp_pid in pids and (now - sp_ts) < _STUDENTBAR_START_GRACE:
        if rec_pid not in pids:
            try:
                os.remove(_studentbar_pid_file())
            except Exception:
                pass
        return False
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
    try:
        time.sleep(0.5)
    except Exception:
        pass
    for pid in _studentbar_pids():
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
    try:
        os.remove(_studentbar_pid_file())
    except Exception:
        pass
    try:
        _STUDENTBAR_LAUNCH["pid"] = 0
        _STUDENTBAR_LAUNCH["ts"] = 0.0
    except Exception:
        pass
    try:
        note_error("检测到旧版悬浮工具栏进程（%s），已结束并重新启动当前版本"
                   % ",".join(str(x) for x in pids))
    except Exception:
        pass
    return True


def stop_studentbar():
    """结束学生端浮动工具栏（管理端本机模式：教师机不显示学生端 UI）。"""
    try:
        for pid in _studentbar_pids():
            try:
                os.kill(int(pid), 15)
            except Exception:
                try:
                    os.kill(int(pid), 9)
                except Exception:
                    pass
        try:
            os.remove(_studentbar_pid_file())
        except Exception:
            pass
        try:
            _STUDENTBAR_LAUNCH["pid"] = 0
            _STUDENTBAR_LAUNCH["ts"] = 0.0
        except Exception:
            pass
    except Exception:
        pass


def ensure_studentbar():
    """确保浮动工具栏常驻。

    现场要求"学生不能退出"：学生用任务管理器结束掉工具条后，
    agent 会在下一轮（≤5 秒）把它重新拉起来，表现为关不掉。
    """
    if studentbar_running():
        return False
    conf = load_conf()
    if not (conf.get("server") and os.path.isfile(TOKEN_FILE)):
        return False              # 还没配置好，别弹一个连不上老师的空壳
    ensure_display()
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    # 悬浮栏要能左右拖动：Wayland 原生客户端不能自己定位顶层窗口（move 无效），
    # 必须走 XWayland(xcb)，与教师端管理窗口的可拖动行为一致。
    _d = env.get("DISPLAY", "")
    _n = _d.lstrip(":").split(".")[0] if _d.startswith(":") else ""
    if _n and os.path.exists("/tmp/.X11-unix/X%s" % _n):
        env["QT_QPA_PLATFORM"] = "xcb"
    # stderr 必须留痕：工具栏起不来时现场能直接看原因，而不是只看到"没出现"
    errlog = os.path.join(os.path.dirname(TOKEN_FILE), "studentbar.log")
    fh = subprocess.DEVNULL
    try:
        os.makedirs(os.path.dirname(errlog), exist_ok=True)
        fh = open(errlog, "ab")
    except Exception:
        fh = subprocess.DEVNULL
    try:
        proc = subprocess.Popen([PY_BIN, os.path.join(LOCKER_DIR, "studentbar.py")],
                                env=env, start_new_session=True,
                                stdout=fh, stderr=fh)
        try:
            _STUDENTBAR_LAUNCH["pid"] = int(getattr(proc, "pid", 0) or 0)
            _STUDENTBAR_LAUNCH["ts"] = time.time()
        except Exception:
            pass
        return True
    except Exception as e:
        note_error("启动学生端浮动工具栏失败：%s" % e)
        return False
    finally:
        if fh is not subprocess.DEVNULL:
            try:
                fh.close()
            except Exception:
                pass


def _viewer_pids():
    """在跑的广播接收窗口 pid 列表（精确判定，绝不自匹配）。

    这里有一段被坑过的历史，必须记住：
      1) 最早用 `pgrep -f labprotect_broadcast`，命令行里根本没有这个串，
         每轮都判"没在跑"，于是反复重启 → 画面每 5 秒黑一下；
      2) 后来改成 `pgrep -f 'labprotect.*viewer.py'`，看着对，实则更糟：
         shell=True 会先起 `/bin/sh -c "pgrep -f 'labprotect.*viewer.py'"`，
         这个 sh 自己的命令行就含 labprotect 和 viewer.py —— 正则匹配到自己，
         broadcast_running() 永远为 True → broadcast_flag_poll 永远认为窗口
         已在运行 → 从来不去启动 viewer。现场表现就是"学生端没反应、
         接不到画面"，而且一条报错都没有。
    现在直接读 /proc/cmdline，只认「解释器是 python* 且参数里有 viewer.py」
    这种真进程，既不自匹配，也不依赖 pgrep 是否存在。
    """
    pids = []
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    raw = f.read()
            except Exception:
                continue
            parts = [x.decode("utf-8", "ignore") for x in raw.split(b"\x00") if x]
            if len(parts) < 2:
                continue
            if not os.path.basename(parts[0]).lower().startswith("python"):
                continue
            for a in parts[1:]:
                if os.path.basename(a) == "viewer.py":
                    pids.append(int(pid))
                    break
    except Exception:
        pass
    return pids


def broadcast_running():
    """接收窗口是否在跑。"""
    return bool(_viewer_pids())


def broadcast_control(on, room, server):
    """广播教学：启动/停止全屏接收窗口"""
    # 只杀真正的 viewer 进程，不用 pkill -f：那条命令同样会匹配到自己的
    # `sh -c` 父进程（命令行里带正则原文），把执行它的 shell 一起干掉。
    for _pid in _viewer_pids():
        try:
            os.kill(_pid, 15)
        except Exception:
            pass
    if on:
        try:
            ensure_display()
        except Exception:
            pass
        env = dict(os.environ)
        env.setdefault("DISPLAY", ":0")
        env["LP_BROADCAST_ROOM"] = room
        env["LP_SERVER"] = server
        # stderr 必须留痕：以前全丢 /dev/null，viewer 因缺 PyQt5 一启动就死，
        # 学生端只是"没画面"，日志里一个字都没有，根本无从查起。
        errlog = os.path.join(os.path.dirname(TOKEN_FILE), "viewer.log")
        fh = subprocess.DEVNULL
        try:
            os.makedirs(os.path.dirname(errlog), exist_ok=True)
            fh = open(errlog, "ab")
        except Exception:
            fh = subprocess.DEVNULL
        try:
            subprocess.Popen([PY_BIN, os.path.join(LOCKER_DIR, "viewer.py")],
                             env=env, start_new_session=True,
                             stdout=fh, stderr=fh)
        except Exception as e:
            note_error("启动广播接收窗口失败：%s" % e)
        finally:
            if fh is not subprocess.DEVNULL:
                try:
                    fh.close()      # 子进程有自己的副本，父进程别占着
                except Exception:
                    pass
    return True, "广播已开启" if on else "广播已停止"


def _lan_cidrs_for_allow():
    """断外网时仍要放通的网段：管理端 /24、本机 /24、本机所在 /16（宽松保证内网互通）。"""
    import ipaddress
    nets = ["127.0.0.0/8"]
    srv = (load_conf().get("server") or "").split("//", 1)[-1].split(":")[0].split("/")[0]
    for ip in (srv, local_ip()):
        try:
            addr = ipaddress.ip_address(ip)
            if addr.is_loopback or addr.is_unspecified:
                continue
            nets.append(str(ipaddress.ip_network("%s/24" % ip, strict=False)))
            nets.append(str(ipaddress.ip_network("%s/16" % ip, strict=False)))
        except Exception:
            continue
    return list(dict.fromkeys(nets))


def _net_block_cmds(action):
    """生成放通内网 + 阻断出网的 iptables 命令序列。

    ⚠ 顺序极其重要。iptables 是"第一条匹配即生效"，而 -I OUTPUT 每次都插到最前。
    旧写法先插 ACCEPT 再插 REJECT，结果 REJECT 落在第 1 条 → 连管理端都被拒，
    学生机开一次"断开外网"就彻底失联（现场故障：设备全部离线、向日葵掉线）。
    现在先插 REJECT，再把 ACCEPT 逐个插到它前面，最终顺序一定是：
        ACCEPT 管理端/本网段 ... → REJECT 其余
    """
    cmds = []
    if action == "-I":
        cmds.append("iptables -I OUTPUT 1 -j REJECT %s" % NET_ALLOW_MARK)
        for net in _lan_cidrs_for_allow():
            cmds.append("iptables -I OUTPUT 1 -d %s -j ACCEPT %s" % (net, NET_ALLOW_MARK))
    else:
        cmds.append("iptables -D OUTPUT -j REJECT %s" % NET_ALLOW_MARK)
    return cmds


def net_control(block: bool):
    """上网控制：只放通内网（管理端 / 本网段），其余出网全部阻断。

    不再假定机房是 192.168 网段——校园网常见 10.x / 172.x，
    旧规则会把管理端一起挡掉，导致断网后连心跳都上不来。
    """
    if block:
        # 先清掉可能残留的旧规则，避免多套规则叠在一起（顺序错乱时更难查）
        _net_unblock_all()
        for cmd in _net_block_cmds("-I"):
            run(cmd + " 2>/dev/null")
        return True, "已断外网（管理端与本网段不受影响）"
    _net_unblock_all()
    return True, "已恢复外网"


def _net_rule_present():
    """本机现在是否被本程序断着网。"""
    r = run("iptables -L OUTPUT -n 2>/dev/null | grep -c labprotect-net")
    try:
        return int((r.stdout or "0").strip() or 0) > 0
    except Exception:
        return False


def _net_unblock_all():
    """删除本程序加过的所有 OUTPUT 规则（按 comment 标记 + 行号倒序删）。

    不能只删"当前配置算出来的网段"：管理端 IP 换过、本机换过网段之后，
    旧规则删不掉会一直残留，表现为"点了恢复外网还是上不了网"。
    """
    for _ in range(30):                    # 最多清理 30 条，防止死循环
        r = run("iptables -L OUTPUT --line-numbers -n 2>/dev/null | "
                "grep labprotect-net | awk '{print $1}' | head -1")
        ln = (r.stdout or "").strip()
        if not ln or not ln.isdigit():
            break
        if run("iptables -D OUTPUT %s 2>/dev/null" % ln).returncode != 0:
            break
    # 再兜底删一次明确规则的写法（老版本装过的）
    while run("iptables -D OUTPUT -j REJECT %s 2>/dev/null" % NET_ALLOW_MARK).returncode == 0:
        pass


def exam_mode(on: bool):
    """考试模式 = 锁屏 + 禁USB。

    不再包含"断外网"：那个功能靠 iptables 实现，曾因规则顺序写反把管理端
    一起挡住，导致学生机整机失联、连远控都进不来。考试只需要锁屏+禁U盘。
    """
    if on:
        lock_screen(); usb_control(True)
        return True, "考试模式已开启（锁屏+禁USB）"
    unlock_screen(); usb_control(False)
    return True, "考试模式已退出"


def _nmcli_active_conn(default_only=True):
    """查询当前活动的 nmcli 连接名：优先默认路由对应网卡（自动识别，不用老师手填）。"""
    dev = _default_route_iface()
    out = _cmd_out("nmcli -t -f NAME,DEVICE,TYPE con show --active 2>/dev/null", timeout=4)
    candidates = []
    for line in (out or "").splitlines():
        parts = line.split(":")
        if len(parts) < 2:
            continue
        name, device = parts[0], parts[1]
        ctype = parts[2] if len(parts) > 2 else ""
        if dev and device == dev:
            return name
        if "ethernet" in ctype or "802-3" in ctype or not ctype:
            candidates.append(name)
    if dev:
        # 有些系统的连接名就是网卡名
        if any(line.split(":")[1:2] == [dev] for line in (out or "").splitlines() if ":" in line):
            return dev
    if candidates and not default_only:
        return candidates[0]
    return candidates[0] if candidates else (dev or "")


def set_ip(cfg):
    """远程 IP 配置（nmcli）。

    支持 iface 留空 / auto：自动识别当前默认路由对应的活动连接名（麒麟上常叫
    「有线连接 1」，不同机器名字不一样，以前写死会配置失败）。
    """
    iface = str(cfg.get("iface", "") or "").strip()
    if not iface or iface.lower() in ("auto", "自动", "自动识别"):
        iface = _nmcli_active_conn() or ""
        if not iface:
            return False, "未找到当前活动的有线网络连接（请确认网线已连接，或手动填写连接名）"
    if not IFACE_RE.match(iface):
        return False, "连接名含非法字符"
    dhcp = bool(cfg.get("dhcp", True))
    mask = str(cfg.get("mask", "24") or "24").strip()
    try:
        mask_i = int(mask)
        if mask_i < 8 or mask_i > 32:
            return False, "掩码位数应为 8~32"
    except Exception:
        return False, "掩码位数不是数字"
    import ipaddress as _ipaddr
    for k in ("ip", "gw"):
        v = str(cfg.get(k, "") or "").strip()
        if v:
            try:
                _ipaddr.ip_address(v)
            except Exception:
                return False, f"非法 {k}: {v[:30]}"
    dns_v = str(cfg.get("dns", "") or "").strip()
    if dns_v:
        for _d in dns_v.split():
            try:
                _ipaddr.ip_address(_d)
            except Exception:
                return False, f"非法 dns: {_d[:30]}"
    q = shlex.quote
    if dhcp:
        cmd = (f"nmcli con mod {q(iface)} ipv4.method auto && "
               f"nmcli con up {q(iface)}")
    else:
        ip = str(cfg.get("ip", "") or "").strip()
        if not ip:
            return False, "静态 IP 模式必须填写 IP 地址"
        parts = [f"nmcli con mod {q(iface)} ipv4.method manual",
                 f"ipv4.addresses {q(ip + '/' + mask_i.__str__())}"]
        gw = str(cfg.get("gw", "") or "").strip()
        dns = str(cfg.get("dns", "") or "").strip()
        if gw:
            parts.append(f"ipv4.gateway {q(gw)}")
        if dns:
            parts.append(f"ipv4.dns {q(dns)}")
        cmd = " ".join(parts) + f" && nmcli con up {q(iface)}"
    r = run(cmd)
    ok = r.returncode == 0
    return ok, (("IP 配置完成（%s）" % iface) if ok
                else "配置失败: " + ((r.stderr or r.stdout or "")[-300:]))


_NET_PREV = {"t": 0.0, "rx": 0, "tx": 0}
USAGE_FIELDS = ("mem_used_mb", "mem_total_mb", "mem_pct",
                "disk_used_gb", "disk_total_gb", "disk_pct",
                "net_kbps", "net_mbps")


def _iface_bytes():
    """累计收发字节（/proc/net/dev，排除 loopback）。"""
    rx = tx = 0
    try:
        with open("/proc/net/dev", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if ":" not in line:
                    continue
                name, data = line.split(":", 1)
                if name.strip() in ("lo", ""):
                    continue
                parts = data.split()
                if len(parts) >= 9:
                    rx += int(parts[0])
                    tx += int(parts[8])
    except Exception:
        pass
    return rx, tx


def resource_usage():
    """内存/硬盘用量 + 实时网速(KB/s) + 网卡链路带宽(Mbps)。

    心跳（约 5 秒）时上报给管理端，报告视图直接显示，老师不用逐台登机器看。
    全部读 /proc /sys / statvfs，纯轻量，无外部依赖。
    """
    out = {}
    try:
        mi = {}
        with open("/proc/meminfo", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                if k in ("MemTotal", "MemAvailable", "MemFree", "Buffers", "Cached"):
                    try:
                        mi[k] = int(v.strip().split()[0])
                    except Exception:
                        pass
        total = mi.get("MemTotal", 0)
        avail = mi.get("MemAvailable")
        if avail is None:
            avail = mi.get("MemFree", 0) + mi.get("Buffers", 0) + mi.get("Cached", 0)
        used = max(0, total - avail)
        if total > 0:
            out["mem_used_mb"] = round(used / 1024.0, 1)
            out["mem_total_mb"] = round(total / 1024.0, 1)
            out["mem_pct"] = int(round(used * 100.0 / total))
    except Exception:
        pass
    try:
        st = os.statvfs("/")
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        used = max(0, total - free)
        if total > 0:
            out["disk_used_gb"] = round(used / 1024.0 ** 3, 1)
            out["disk_total_gb"] = round(total / 1024.0 ** 3, 1)
            out["disk_pct"] = int(round(used * 100.0 / total))
    except Exception:
        pass
    try:
        rx, tx = _iface_bytes()
        now = time.time()
        prev = _NET_PREV
        if prev["t"] and now > prev["t"]:
            dt = max(0.5, now - prev["t"])
            kbps = ((rx - prev["rx"]) + (tx - prev["tx"])) / 1024.0 / dt
            out["net_kbps"] = round(max(0.0, kbps), 1)
        prev.update(t=now, rx=rx, tx=tx)
    except Exception:
        pass
    try:
        best = 0
        for nic in os.listdir("/sys/class/net"):
            if nic == "lo":
                continue
            try:
                with open("/sys/class/net/%s/speed" % nic, encoding="utf-8") as f:
                    sp = int((f.read() or "0").strip())
                if 0 < sp <= 100000 and sp > best:
                    best = sp
            except Exception:
                continue
        if best > 0:
            out["net_mbps"] = best
    except Exception:
        pass
    return out


def _read_trim(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except Exception:
        return ""


def _cmd_out(cmd, timeout=5):
    """短超时执行命令取输出（资产采集不能因为某条命令卡住整个心跳/指令线程）。"""
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=timeout)
        return (r.stdout or "").strip()
    except Exception:
        return ""


def _root_disk_names():
    """根分区 / 所在的物理磁盘名（如 nvme0n1 / sda），用于给磁盘列表标“挂载 /”。"""
    out = set()
    try:
        src = ""
        for ln in _read_trim("/proc/mounts").splitlines():
            parts = ln.split()
            if len(parts) >= 2 and parts[1] == "/":
                src = parts[0]
                break
        # 分区设备 /dev/sda2 → 物理盘 sda；/dev/nvme0n1p2 → nvme0n1
        base = os.path.basename(src)
        if base:
            base = re.sub(r"p?\d+$", "", base) if base.startswith(("nvme", "mmcblk")) else re.sub(r"\d+$", "", base)
            out.add(base)
        # 通过 lsblk 找 PKNAME
        pk = _cmd_out("lsblk -no PKNAME %s 2>/dev/null | head -1" % src, timeout=3)
        if pk:
            out.add(pk.strip())
    except Exception:
        pass
    return out


def _fmt_size_bytes(n):
    try:
        n = float(n)
    except Exception:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0 or unit == "TB":
            return ("%.1f%s" % (n, unit)) if unit not in ("B", "KB") else ("%d%s" % (int(n), unit))
        n /= 1024.0
    return ""


def _human_uptime(sec):
    try:
        sec = int(float(sec))
    except Exception:
        return ""
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    parts = []
    if d:
        parts.append("%d 天" % d)
    if h:
        parts.append("%d 小时" % h)
    parts.append("%d 分钟" % m)
    return " ".join(parts)


def collect_assets():
    """完整资产采集：把系统能提供的硬件/系统/网络/存储/软件信息都采集上来。

    全部来自 /proc、/sys、/etc/os-release 与轻量命令（短超时），不依赖 dmidecode
    等可能卡住或缺失的工具；旧字段（cpu/mem/disk/packages/key_soft/apps/os）
    保持兼容，新增字段供资产管理详情页分组展示。
    """
    a = {}
    # ---- 系统 ----
    os_pretty = os_info()
    a["os"] = os_pretty
    try:
        rel = platform.freedesktop_os_release()
        a["os_name"] = rel.get("PRETTY_NAME") or os_pretty
        a["os_id"] = rel.get("ID") or ""
        a["os_version"] = rel.get("VERSION_ID") or rel.get("VERSION") or ""
    except Exception:
        a["os_name"] = os_pretty
    a["kernel"] = platform.release()
    a["arch"] = platform.machine()
    a["hostname"] = socket.gethostname()
    a["ip"] = local_ip()
    a["mac"] = local_mac()
    a["default_iface"] = _default_route_iface()
    # 运行时间 / 时间
    try:
        up = float(_read_trim("/proc/uptime").split()[0])
        a["uptime_sec"] = int(up)
        a["uptime"] = _human_uptime(up)
    except Exception:
        pass
    try:
        a["timezone"] = time.strftime("%Z (UTC%z)")
    except Exception:
        pass
    a["boot_mode"] = "UEFI" if os.path.isdir("/sys/firmware/efi") else "Legacy BIOS"
    # DMI / 主板 / BIOS（sysfs 直接读，无需 dmidecode）
    dmi = "/sys/class/dmi/id"
    a["vendor"] = _read_trim(dmi + "/sys_vendor")
    a["product"] = _read_trim(dmi + "/product_name")
    prod_ver = _read_trim(dmi + "/product_version")
    if prod_ver and prod_ver.lower() not in ("none", "not specified", "system version"):
        a["product"] = (a["product"] + " " + prod_ver).strip()
    a["serial"] = _read_trim(dmi + "/product_serial")
    if not a["serial"] or a["serial"].lower() in ("none", "not specified", "to be filled by o.e.m."):
        a["serial"] = _read_trim(dmi + "/board_serial")
    board_v = _read_trim(dmi + "/board_vendor")
    board_n = _read_trim(dmi + "/board_name")
    a["board"] = " ".join(x for x in (board_v, board_n) if x)
    a["bios"] = _read_trim(dmi + "/bios_version")
    a["bios_date"] = _read_trim(dmi + "/bios_date")
    # ---- CPU ----
    cpu_model = ""
    try:
        cpuinfo = _read_trim("/proc/cpuinfo")
        for line in cpuinfo.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                k = k.strip().lower()
                if k in ("model name", "hardware", "processor", "cpu model"):
                    if k == "processor" and not v.strip().isdigit():
                        cpu_model = v.strip()
                        break
                    if k != "processor":
                        cpu_model = v.strip()
                        break
        a["cpu_threads"] = sum(1 for ln in cpuinfo.splitlines()
                               if ln.lower().startswith("processor"))
        # physical cores
        phys = set()
        cur_id, cur_core = None, None
        for ln in cpuinfo.splitlines():
            if ":" not in ln:
                continue
            k, v = ln.split(":", 1)
            k = k.strip().lower()
            if k == "processor":
                if cur_id is not None and cur_core is not None:
                    phys.add((cur_id, cur_core))
                cur_id, cur_core = v.strip(), None
            elif k == "core id":
                cur_core = v.strip()
        if cur_id is not None and cur_core is not None:
            phys.add((cur_id, cur_core))
        if phys:
            a["cpu_cores"] = len(phys)
    except Exception:
        pass
    lscpu = _cmd_out("lscpu 2>/dev/null", timeout=4)
    for ln in lscpu.splitlines():
        if ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        k, v = k.strip(), v.strip()
        if k in ("型号名称", "Model name") and v and not cpu_model:
            cpu_model = v
        elif k in ("CPU(s)",) and v.isdigit():
            a["cpu_threads"] = int(v)
        elif k in ("Core(s) per socket", "每个座的核数") and v.isdigit():
            try:
                m = _cmd_out("lscpu 2>/dev/null | grep -iE '^Socket|^插槽' | head -1", timeout=3)
                socks = 1
                if ":" in m and m.split(":", 1)[1].strip().isdigit():
                    socks = int(m.split(":", 1)[1].strip())
                a["cpu_cores"] = int(v) * socks
            except Exception:
                pass
        elif k in ("CPU max MHz", "CPU 最大 MHz") and v:
            try:
                a["cpu_max_mhz"] = int(float(v))
            except Exception:
                pass
        elif k in ("Architecture", "架构") and v:
            a["arch"] = a.get("arch") or v
    a["cpu"] = cpu_model or a.get("arch") or "未知处理器"
    if not a.get("cpu_threads"):
        try:
            a["cpu_threads"] = os.cpu_count() or 0
        except Exception:
            a["cpu_threads"] = 0
    if not a.get("cpu_cores") and a.get("cpu_threads"):
        a["cpu_cores"] = a["cpu_threads"]
    # ---- 内存 / 交换分区 ----
    try:
        mi = {}
        for ln in _read_trim("/proc/meminfo").splitlines():
            if ":" in ln:
                k, v = ln.split(":", 1)
                try:
                    mi[k.strip()] = int(v.strip().split()[0])
                except Exception:
                    pass
        total = mi.get("MemTotal", 0)
        avail = mi.get("MemAvailable")
        if avail is None:
            avail = mi.get("MemFree", 0) + mi.get("Buffers", 0) + mi.get("Cached", 0)
        if total:
            a["mem"] = "%.1f GB" % (total / 1024.0 / 1024.0) + " 内存"
            a["mem_detail"] = "已用 %.1f GB / 可用 %.1f GB" % (
                (total - avail) / 1024.0 / 1024.0, avail / 1024.0 / 1024.0)
        st_tot = mi.get("SwapTotal", 0)
        st_free = mi.get("SwapFree", 0)
        if st_tot:
            a["swap"] = "%.1f GB（已用 %.1f GB）" % (
                st_tot / 1024.0 / 1024.0, (st_tot - st_free) / 1024.0 / 1024.0)
        else:
            a["swap"] = "无"
    except Exception:
        a["mem"] = a.get("mem") or "—"
    # ---- 磁盘 ----
    disks = []
    try:
        js = _cmd_out("lsblk -J -b -d -o NAME,SIZE,MODEL,SERIAL,ROTA,TRAN 2>/dev/null", timeout=4)
        import json as _json
        obj = _json.loads(js) if js else {}
        for it in (obj.get("blockdevices") or []):
            if not isinstance(it, dict):
                continue
            name = it.get("name") or ""
            if name.startswith(("loop", "ram", "zram", "sr")):
                continue
            disks.append({
                "name": name,
                "size": _fmt_size_bytes(it.get("size") or 0),
                "model": str(it.get("model") or "").strip(),
                "serial": str(it.get("serial") or "").strip(),
                "rota": str(it.get("rota") if it.get("rota") is not None else ""),
                "tran": str(it.get("tran") or "").strip(),
                "mount": "/" if name in _root_disk_names() else "",
            })
    except Exception:
        pass
    try:
        old = _cmd_out("lsblk -d -o NAME,SIZE,MODEL 2>/dev/null | tail -n +2 | head -3", timeout=4)
    except Exception:
        old = ""
    if disks:
        a["disks"] = disks[:12]
        a["disk"] = "\n".join(
            " · ".join(x for x in (
                "%s %s" % (d["name"], d["size"]), d["model"],
                ("序列号 " + d["serial"]) if d["serial"] else "",
                "机械盘" if d["rota"] == "1" else ("固态盘" if d["rota"] == "0" else ""),
                d["tran"]) if x) for d in disks[:8]) or old or "—"
    else:
        a["disk"] = old or "—"
    try:
        st = os.statvfs("/")
        tot = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        used = max(0, tot - free)
        if tot:
            a["root_disk"] = "%.1f GB 已用 / %.1f GB 总量（%d%%）" % (
                used / 1024.0 ** 3, tot / 1024.0 ** 3, int(round(used * 100.0 / tot)))
    except Exception:
        pass
    # ---- 显卡 / 显示 ----
    gpu = _cmd_out("lspci 2>/dev/null | grep -iE 'vga|3d|display' | head -3", timeout=4)
    if not gpu:
        parts = []
        for p in sorted(glob.glob("/sys/class/drm/card*/device/uevent")):
            for ln in _read_trim(p).splitlines():
                if ln.startswith("DRIVER="):
                    parts.append("显卡驱动 " + ln.split("=", 1)[1])
        gpu = "、".join(parts)
    a["gpu"] = gpu or "—"
    modes = []
    for p in sorted(glob.glob("/sys/class/drm/card*-*/modes")):
        first = _read_trim(p).splitlines()
        if first:
            modes.append(first[0].strip())
    if modes:
        a["display"] = "、".join(sorted(set(modes))[:4])
    # ---- 网络接口 ----
    ips = {}
    try:
        out = _cmd_out("ip -4 -o addr show 2>/dev/null", timeout=4)
        for ln in out.splitlines():
            parts = ln.split()
            if len(parts) >= 4 and parts[2] == "inet":
                dev = parts[1].split("@")[0]
                addr = parts[3].split("/")[0]
                if dev == "lo":
                    continue
                ips.setdefault(dev, []).append(addr)
    except Exception:
        pass
    nets = []
    try:
        for name in sorted(os.listdir("/sys/class/net")):
            if name == "lo":
                continue
            nd = "/sys/class/net/" + name
            mac = _read_trim(nd + "/address")
            state = _read_trim(nd + "/operstate")
            try:
                speed = int(_read_trim(nd + "/speed"))
                if speed <= 0:
                    speed = 0
            except Exception:
                speed = 0
            nets.append({
                "name": name,
                "mac": mac,
                "state": state,
                "speed": speed,
                "ip": "、".join(ips.get(name, [])),
            })
    except Exception:
        pass
    a["net"] = nets
    a["net_ifaces"] = "\n".join(
        "%s：%s %s" % (n["name"], n["ip"] or "无IP", n["mac"]) for n in nets) or "—"
    # ---- 软件 ----
    soft = _cmd_out("dpkg-query -W -f='${Status}\\n' 2>/dev/null | grep -c '^install ok installed'", timeout=6)
    if not soft.strip().isdigit():
        soft = _cmd_out("dpkg -l 2>/dev/null | grep -c '^ii'", timeout=6)
    soft_n = soft.strip() if soft.strip().isdigit() else "0"
    a["packages"] = soft_n + " 个软件包"
    a["packages_count"] = int(soft_n or 0)
    key_lines = []
    try:
        allp = _cmd_out("dpkg-query -W -f='${Package} ${Version}\\n' 2>/dev/null", timeout=6)
        pat = re.compile(
            r"^(wps|kingsoft|chromium|chrome|firefox|vlc|libreoffice|pycharm|"
            r"code|vscode|python3|openssh|mysql|mariadb|nginx|docker|qemu|"
            r"virtualbox|vmware|ukui|kylin|labprotect|nodejs|git|gimp|inkscape|"
            r"krita|obs|ffmpeg|audacity|geogebra|openscad|freecad)", re.I)
        for ln in allp.splitlines():
            if pat.match(ln.strip()):
                key_lines.append(ln.strip())
                if len(key_lines) >= 40:
                    break
    except Exception:
        pass
    a["key_soft"] = "\n".join(key_lines) or "—"
    # 用户视角的"装了什么软件"：读桌面菜单项
    apps = ""
    try:
        names = []
        for d in ("/usr/share/applications", "/usr/local/share/applications"):
            if not os.path.isdir(d):
                continue
            for fn in sorted(os.listdir(d)):
                if not fn.endswith(".desktop"):
                    continue
                try:
                    with open(os.path.join(d, fn), encoding="utf-8", errors="ignore") as f:
                        for line in f:
                            if line.startswith("Name=") and "Name[zh" not in line:
                                nm = line.split("=", 1)[1].strip()
                                if nm and nm not in names:
                                    names.append(nm)
                                break
                except Exception:
                    continue
            if len(names) >= 80:
                break
        apps = "、".join(names[:80])
    except Exception:
        pass
    a["apps"] = apps
    a["apps_count"] = len([x for x in apps.split("、") if x.strip()])
    # 电池（笔记本/一体机有则采集）
    try:
        bat = []
        for b in sorted(glob.glob("/sys/class/power_supply/BAT*")):
            cap = _read_trim(b + "/capacity")
            stat = _read_trim(b + "/status")
            if cap or stat:
                bat.append(("%s%% %s" % (cap, stat)).strip())
        if bat:
            a["battery"] = "；".join(bat)
    except Exception:
        pass
    return a


def broadcast_flag_poll(server, token, room):
    """随主循环调用：根据服务器广播标志启停 viewer。

    被老师选为"画面源"的那台机器不启动接收窗口，否则会把自己的画面
    再播给自己看（学生只会看到无限镜像），改为由 live_capture_loop 上传画面。
    """
    try:
        r = _sess().get(f"{server}/api/broadcast_flag",
                         params={"room": room, "token": token}, timeout=5)
        d = r.json()
        on = d.get("broadcast", False)
        src = d.get("live_token", "")
        running = broadcast_running()
        # 本机就是管理端（教师机为验证装过客户端）：永不打开广播接收窗口，
        # 否则教师机全屏显示自己的屏幕 → 无限镜像，老师也没法操作。
        if d.get("local"):
            if running:
                broadcast_control(False, room, server)
            return
        # 状态变化时留一行日志：以前广播相关的所有失败都静默，出问题只能靠猜
        if _BC_LAST[0] != (on, bool(src), running):
            _BC_LAST[0] = (on, bool(src), running)
            print("[agent] 广播状态 on=%s source=%s viewer=%s"
                  % (on, "student" if src else "teacher", "running" if running else "stopped"),
                  flush=True)
        if on and src and src == token:
            if running:
                broadcast_control(False, room, server)
            return
        if on and not running:
            broadcast_control(True, room, server)
        elif not on and running:
            broadcast_control(False, room, server)
    except Exception as e:
        # 以前这里 pass：拉不到标志等于"永远不触发广播"，现场完全无迹可循
        note_error("广播标志查询失败：%s" % e)


_BC_LAST = [None]


def capture_loop(server, token):
    """常驻线程：按服务器的要求持续上报本机屏幕（一条链路管两件事）。

    - 被老师选为「转播源」：最高 1920 宽、JPEG 82、约 0.45 秒一帧；
    - 老师单台放大查看：接近原生分辨率（最高 2560 宽）、JPEG 90、
      约 0.15 秒一帧（约 7fps），1920×1080 屏幕就是原生分辨率；
    - 老师开着「实时监控」：480 宽、约 1.5 秒一帧，给画面墙当缩略图，省带宽；
    - 两样都没开（没装管理端 / 老师关了监控）：只每 1.5 秒问一次标志，不截屏。

    只用一个线程截屏，避免转播与监控同时抓屏互相抢 X 会话。

    两个针对"一个机房 50 台"的细节：
    1. 开机时 50 台几乎同时被拉起来，启动先随机错开一个周期，否则 50 个请求
       会在同一瞬间涌到管理端，其余时间又全闲着；
    2. 等下一次采集用"睡到点"而不是每 0.1 秒问一次服务端 —— 老写法在 50 台
       规模下等于每秒几百个空转请求，会把服务端的连接数全吃掉。
    """
    import random
    import time as _t
    last_shot = 0.0
    _t.sleep(random.uniform(0.1, 1.6))      # 启动错峰：50 台打散到 1.5 秒内
    while True:
        try:
            r = _sess().get(f"{server}/api/monitor_flag",
                             params={"token": token}, timeout=4)
            d = r.json()
        except Exception:
            _t.sleep(1.5)
            continue
        live = bool(d.get("live"))
        on = bool(d.get("on", True))
        hd = bool(d.get("hd"))            # 老师正在单台放大看这台机器
        bcast = bool(d.get("broadcast"))  # 老师正在给这个房间做屏幕广播
        if live:
            width = int(d.get("live_width") or 1920)
            quality = int(d.get("live_quality") or 82)
            interval = float(d.get("interval") or 0.45)
        elif bcast:
            # 广播期间暂停上传自己的画面：学生端正全屏显示老师屏幕，再截回来
            # 上墙就会和广播互相嵌套成无限镜像（现场"镜中镜"就是这么来的）。
            last_shot = 0.0
            _t.sleep(1.0)
            continue
        elif on and hd:
            # 超清：单台放大按原生分辨率（上限 2560）+ JPEG 90、约 5 帧/秒。
            # 1920×1080 屏幕不再缩到 1600，桌面小字能看清。
            width = int(d.get("hd_width") or 2560)
            quality = int(d.get("hd_quality") or 90)
            interval = float(d.get("interval") or 0.15)
        elif on:
            width, quality, interval = 480, 45, float(d.get("interval") or 1.5)
        else:
            last_shot = 0.0
            _t.sleep(1.5)
            continue
        # 睡到下一拍再采，中间不空转。±10% 的抖动让 50 台不会一直锁在同一相位上。
        due = last_shot + interval * random.uniform(0.92, 1.10)
        wait = due - _t.time()
        if wait > 0:
            _t.sleep(min(wait, interval + 0.3))
            if _t.time() < due:
                continue                    # 被信号打断之类，下一圈再等
        last_shot = _t.time()
        f = capture_screen(max_width=width, quality=quality)
        if not f:
            _t.sleep(1.0)
            continue
        try:
            with open(f, "rb") as fp:
                _sess().post(f"{server}/api/monitor", params={"token": token},
                              data=fp, timeout=6)
        except Exception:
            pass
        finally:
            try:
                os.remove(f)
            except Exception:
                pass


# 兼容旧名（旧客户端/测试可能还按这个名字找）
live_capture_loop = capture_loop


_CMDS_LOCK = threading.Lock()
_CMDS_RUNNING = set()


DONE_CMDS_FILE = os.path.join(os.path.dirname(TOKEN_FILE), "done_cmds.json")
_DONE_CMDS = {}


def _load_done_cmds():
    """已执行完的指令结果（id → {status,result,ts}），持久化防重启后重放旧指令。

    典型事故：老师下发“禁用键鼠”，学生机执行后回报超时，管理端这条指令仍是
    pending；学生机重启后 agent 心跳又拿到它并再次执行，于是“客户端一启动
    键鼠先被锁上”。这里把每条指令的处理结果落盘，重启后遇到同 id 只补回报，
    绝不再执行第二次（shutdown / lock_screen / input_block 这类都受保护）。
    """
    if _DONE_CMDS:
        return _DONE_CMDS
    try:
        with open(DONE_CMDS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            _DONE_CMDS.update(d)
    except Exception:
        pass
    return _DONE_CMDS


def _mark_cmd_done(cmd_id, status, result):
    if cmd_id is None:
        return
    try:
        d = _load_done_cmds()
        d[str(cmd_id)] = {"status": str(status or "done")[:20],
                          "result": str(result or "")[:400],
                          "ts": time.time()}
        if len(d) > 400:
            for k in sorted(d, key=lambda x: float((d.get(x) or {}).get("ts", 0))
                            )[:len(d) - 400]:
                d.pop(k, None)
        os.makedirs(os.path.dirname(DONE_CMDS_FILE), exist_ok=True)
        tmp = DONE_CMDS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, DONE_CMDS_FILE)
    except Exception:
        pass


def run_cmd_once(server, token, cmd):
    """同一条指令只执行一次（跨进程重启也生效）。

    文件搜集 / 答题卡这类指令要等学生操作完才回报，期间管理端心跳仍会
    把这条 pending 指令反复带下来；旧写法每轮都新开线程执行，结果学生端
    文件提交窗口被重复弹出几十个。这里按指令 id 去重：执行中的直接跳过；
    已执行过的 id（落盘记录）只补回报，不再重复执行。
    """
    cid = cmd.get("id")
    with _CMDS_LOCK:
        if cid in _CMDS_RUNNING:
            return False
        done = _load_done_cmds().get(str(cid)) if cid is not None else None
        if done is None:
            _CMDS_RUNNING.add(cid)
    if done is not None:
        # 上次已执行但回报可能失败（服务端仍 pending）：只补回报，不重放动作。
        # 尤其 input_block / lock_screen / shutdown 重复执行会造成“重启后又锁上/又关机”。
        try:
            body = json.dumps({"token": token, "cmd_id": cid,
                               "status": done.get("status", "done"),
                               "result": done.get("result", "")},
                              ensure_ascii=False).encode()
            _sess().post(f"{server}/api/report", data=body,
                          headers={"Content-Type": "application/json",
                                   **sig_headers(token, body)}, timeout=10)
        except Exception:
            pass
        return False

    def _go():
        try:
            execute(server, token, cmd)
        except Exception as e:
            try:
                report(server, token, cid, "failed", "执行异常: %s" % e)
            except Exception:
                pass
        finally:
            with _CMDS_LOCK:
                _CMDS_RUNNING.discard(cid)

    threading.Thread(target=_go, daemon=True).start()
    return True


def report(server, token, cmd_id, status, result):
    # 先落盘“已执行结果”：即使下面的 HTTP 回报失败/超时，重启后也不会再执行一次
    try:
        _mark_cmd_done(cmd_id, status, result)
    except Exception:
        pass
    try:
        body = json.dumps({"token": token, "cmd_id": cmd_id, "status": status,
                           "result": result}, ensure_ascii=False).encode()
        _sess().post(f"{server}/api/report", data=body,
                      headers={"Content-Type": "application/json",
                               **sig_headers(token, body)}, timeout=10)
    except Exception:
        pass


def execute(server, token, cmd):
    action, payload = cmd["action"], cmd.get("payload", {})
    # 管理端本机与学生端互斥：教师机上的客户端不执行任何学生端控制指令
    # （尤其是禁用键鼠/键鼠同步/锁屏/关机，否则会把教师机自己锁死/关掉）。
    if is_local_mode():
        report(server, token, cmd.get("id"), "failed",
               "管理端本机与学生端互斥，已忽略学生端控制指令：%s" % action)
        return
    # 键鼠控制必须由教师端“当前”发起：过期补发的旧锁定/锁屏指令直接拒绝，
    # 防止机器休眠/重启上线后被很久以前点过的“禁用键鼠/键鼠同步”锁住。
    if action in ("input_block", "lock_screen", "black_screen") or (
            action == "sync_mode" and bool((payload or {}).get("on"))):
        try:
            ca = float(cmd.get("created_at") or 0)
        except Exception:
            ca = 0.0
        if ca and (time.time() - ca > 120):
            report(server, token, cmd.get("id"), "failed",
                   "指令已过期（非教师当前发起），未执行")
            return
    # 危险命令统一密码校验。
    # 批量关机/重启（shutdown/reboot）是课堂高频动作，管理端已不要求密码，
    # 客户端也不再校验——否则旧版管理端下发的关机没有 auth 会被拒绝。
    if action in ("unfreeze", "restore", "usb_off", "usb_on",
                  "uninstall", "system_update", "net_off", "use_baseline",
                  "reset_baseline", "software_deploy"):
        if not check_auth(payload):
            report(server, token, cmd["id"], "failed", "密码校验失败，命令被拒绝")
            return
    need_reboot = False
    try:
        if action == "freeze":
            ok, msg = protect.set_frozen(True)
            if ok:
                # 建好还原点 / 切到冻结后立即重启，让冻结马上生效
                report(server, token, cmd["id"], "done",
                       msg + "；正在重启使冻结生效…")
                time.sleep(0.8)
                run("reboot")
                return
        elif action == "unfreeze":
            ok, msg = protect.set_frozen(False)
            if ok:
                # 解冻后同样立即重启，重启后不再还原，便于装软件/维护
                report(server, token, cmd["id"], "done",
                       "已解冻（还原点保留）；正在重启使解冻生效…")
                time.sleep(0.8)
                run("reboot")
                return
        elif action == "restore":
            report(server, token, cmd["id"], "done", "开始还原并重启")
            ok, msg = protect.restore_now(payload.get("bid"))
            if not ok:
                report(server, token, cmd["id"], "failed", msg)
            return
        elif action == "shutdown":
            report(server, token, cmd["id"], "done", "关机指令已下发")
            run("shutdown -h now")
            return
        elif action == "reboot":
            report(server, token, cmd["id"], "done", "重启指令已下发")
            run("reboot")
            return
        elif action == "lock_screen":
            ok, msg = lock_screen()
        elif action == "unlock_screen":
            ok, msg = unlock_screen()
        elif action == "input_block":
            ok, msg = input_control(True)
        elif action == "input_unblock":
            ok, msg = input_control(False)
        elif action == "black_screen":
            ok, msg = black_screen(payload.get("text", ""))
        elif action == "unblack_screen":
            ok, msg = unlock_screen()
        elif action == "message":
            ok, msg = message_box(payload.get("text", ""))
        elif action == "usb_off":
            ok, msg = usb_control(True)
        elif action == "usb_on":
            ok, msg = usb_control(False)
        elif action == "mute_off":
            ok, msg = mute_control(True)
        elif action == "mute_on":
            ok, msg = mute_control(False)
        elif action == "web_block":
            ok, msg = web_block(payload.get("sites") or [])
        elif action == "web_unblock":
            ok, msg = web_unblock()
        elif action == "app_block":
            ok, msg = app_block(payload.get("apps") or [])
        elif action == "app_unblock":
            ok, msg = app_unblock()
        elif action == "cinema_play":
            ok, msg = cinema_play(payload.get("file", ""), server)
        elif action == "cinema_stop":
            ok, msg = cinema_stop(payload.get("file", ""))
        elif action == "exam_paper":
            ok, msg = exam_window(payload.get("paper_id", ""),
                                  payload.get("seconds", 600), server, token)
        elif action == "exam_close":
            ok, msg = close_aux("labprotect/exam.py", "已关闭答题卡")
        elif action == "board_show":
            ok, msg = board_window(server, token)
        elif action == "board_hide":
            ok, msg = close_aux("labprotect/board.py", "已结束共享白板")
        elif action == "interact":
            ok, msg = interact_window(payload.get("kind", "signin"),
                                      payload.get("title", ""),
                                      payload.get("options") or [],
                                      payload.get("seconds", 60), server, token,
                                      payload.get("mode", ""), payload.get("answer", ""))
        elif action == "install_pkg":
            ok, msg = install_pkg(payload["name"], server)
        elif action == "install_apt":
            ok, msg = install_apt(payload["packages"])
        elif action == "launch_app":
            ok, msg = launch_app(payload.get("name", ""), payload.get("label", ""))
        elif action == "open_url":
            ok, msg = open_url(payload.get("url", ""))
        elif action == "close_software":
            ok, msg = close_software()
        elif action == "software_deploy":
            ok, msg = software_deploy(payload, server)
            # 软件维护完成且当前处于冻结状态（已把改动保存为新还原点）→
            # 回报后立即重启，和冻结/解冻一样马上生效；也避免“已冻结但系统
            # 一直运行到下次关机”期间改了东西被旧跳过标记漏还原。
            try:
                if ok and protect.load_state().get("frozen"):
                    need_reboot = True
            except Exception:
                pass
        elif action == "uninstall":
            if payload.get("self"):
                ok, msg = self_uninstall()
                report(server, token, cmd["id"], "done" if ok else "failed", msg)
                return
            ok, msg = uninstall(payload.get("packages", []))
        elif action == "system_update":
            ok, msg = system_update(payload.get("dist_upgrade", False))
            report(server, token, cmd["id"], "done" if ok else "failed", msg)
            if ok:
                time.sleep(3)
                run("reboot")
            return
        elif action == "receive_file":
            ok, msg = receive_file(payload["name"], server)
        elif action == "collect_file":
            ok, msg = collect_file(payload.get("path", ""), server, token,
                                   payload.get("exts", ""), payload.get("latest_only", False),
                                   payload.get("max_count", 0), payload.get("max_mb", 0))
        elif action == "set_room":
            conf = load_conf()
            conf["room"] = payload.get("room", "未分组")
            with open(CONF, "w") as f:
                json.dump(conf, f, ensure_ascii=False)
            ok, msg = True, "分组已更新: " + conf["room"]
        elif action == "report_apps":
            ok, msg = report_apps(server, token, force=True)
        elif action == "sync_mode":
            ok, msg = sync_mode(bool(payload.get("on")))
        elif action == "make_baseline":
            ok = protect.make_baseline()
            msg = ("还原点创建完成" if ok else
                   "还原点创建失败：" + (getattr(protect, "LAST_ERROR", "") or "未知原因"))
        elif action == "list_baselines":
            pts = protect.list_baselines()
            ok, msg = True, json.dumps(pts, ensure_ascii=False)
        elif action == "use_baseline":
            ok, msg = protect.use_baseline(payload["id"])
        elif action == "reset_baseline":
            ok, msg = protect.reset_baselines()
        elif action == "monitor_once":
            ok, msg = monitor_upload(server, token)
        elif action == "net_off":
            ok, msg = net_control(True)
        elif action == "net_on":
            ok, msg = net_control(False)
        elif action == "exam_mode":
            ok, msg = exam_mode(True)
        elif action == "exam_off":
            ok, msg = exam_mode(False)
        elif action == "set_ip":
            ok, msg = set_ip(payload)
        elif action == "report_assets":
            a = collect_assets()
            try:
                _sess().post(f"{server}/api/assets", json={"token": token, "data": a},
                              timeout=15)
                ok, msg = True, "资产信息已上报"
            except Exception as e:
                ok, msg = False, f"上报失败: {e}"
        else:
            ok, msg = False, f"未知命令: {action}"
        report(server, token, cmd["id"], "done" if ok else "failed", msg)
        if need_reboot:
            time.sleep(1.5)
            run("reboot")
    except Exception as e:
        report(server, token, cmd["id"], "failed", f"异常: {e}")


def main_loop():
    # 先自愈：配置被写坏时（server=http://--auto 这类），
    # 客户端会一直请求一个不存在的地址，管理端永远看不到这台机器。
    conf = selfheal_conf()
    server = conf.get("server") or ""
    token = get_token()
    room = conf.get("room", "未分组")
    print(f"[agent] 机房还原客户端已启动  server={server}  room={room}", flush=True)
    # 清理上次遗留的键鼠锁定（禁用键鼠/键鼠同步），避免“客户端一启动鼠标就用不了”
    release_stale_input_state()
    # 进程启动说明系统是醒着的：清掉可能残留的休眠标记（/run 正常开机也会清空）
    try:
        if os.path.exists(SLEEP_FLAG_FILE):
            os.remove(SLEEP_FLAG_FILE)
    except Exception:
        pass
    # 让休眠中的机器能被鼠标/键盘与网络唤醒（USB HID wakeup + 网卡 WoL）
    try:
        enable_wake_sources()
    except Exception:
        pass
    # 空闲后台预建初始还原点（全新机器）：这样老师第一次点“冻结”时还原点已经就绪，
    # 只需把变更文件增量合并进还原点（秒级）；冻结后的后台同步任务被重启打断也会续上。
    if not getattr(main_loop, "_prebuild_started", False):
        main_loop._prebuild_started = True

        def _prebuild():
            try:
                # 先把被重启打断的后台任务立刻续上（首次冻结后台建还原点/后台同步），
                # 再把旧版（3.1.81）范围的还原点后台重同步成新范围（补 /home、清旧数据盘副本）
                st = protect.load_state()
                if st.get("pending_merge") or st.get("initializing"):
                    protect.ensure_initial_baseline_async(force=False)
                try:
                    protect.ensure_scope_upgrade_async()
                except Exception:
                    pass
                time.sleep(25)
                st = protect.load_state()
                if st.get("pending_merge") or st.get("initializing"):
                    protect.ensure_initial_baseline_async(force=False)
                    return
                if st.get("frozen") or protect.active_baseline():
                    return
                ok, msg = protect.ensure_initial_baseline_async(force=False)
                if ok:
                    print("[agent] 后台预建恢复点：%s" % msg, flush=True)
            except Exception:
                pass
        threading.Thread(target=_prebuild, daemon=True, name="lp-prebuild").start()
    # 升级换新：结束仍在跑的旧版悬浮栏并立刻拉起当前版本（不依赖等网络/重启整机）
    try:
        restart_stale_studentbar()
        ensure_studentbar()
    except Exception:
        pass
    # 启动即体检：连不上且表现为丢包，先把防火墙放行补上再谈别的。
    # 现场九成"装完连不上"是这一步，别让人去翻 iptables。
    try:
        if _firewall_looks_blocked(server) and ensure_firewall(verbose=True):
            print("[agent] 检测到出站被丢弃，已在系统主链放行 8600/8601", flush=True)
    except Exception:
        pass
    # 键鼠同步：常驻轮询线程，教师端有事件时自动回放（一次性启动）
    if not getattr(main_loop, "_input_sync_started", False):
        main_loop._input_sync_stop = {"on": True}
        threading.Thread(target=input_sync_loop,
                         args=(server, token, room, main_loop._input_sync_stop),
                         daemon=True).start()
        main_loop._input_sync_started = True
    # 单机远程控制：老师双击实时画面后，鼠标/键盘事件按本机 token 单独回放
    if not getattr(main_loop, "_rc_started", False):
        main_loop._rc_stop = {"on": True}
        threading.Thread(target=rc_loop,
                         args=(server, token, main_loop._rc_stop),
                         daemon=True).start()
        main_loop._rc_started = True
    # 程序限制守护：上次下发的名单在重启后继续生效
    if _blocked_apps():
        start_app_guard()
    # 画面采集：转播用高清、实时监控用缩略图，一条线程按服务器要求切换
    if not getattr(main_loop, "_live_started", False):
        threading.Thread(target=capture_loop, args=(server, token),
                         daemon=True).start()
        main_loop._live_started = True
    # 关机/服务停止前主动告知管理端“我关机了”：只有真正关机才显示离线；
    # 休眠走 sleep hook 的 sleeping 标记，不会误报离线。
    def _on_term(_signum=None, _frame=None):
        # 退出/升级重启前先松开可能按着的鼠标键（防止留给下一个进程/系统卡键）
        try:
            _release_all_inputs()
        except Exception:
            pass
        try:
            notify_offline(server, token)
        except Exception:
            pass
        try:
            os._exit(0)
        except Exception:
            pass
    try:
        signal.signal(signal.SIGTERM, _on_term)
        signal.signal(signal.SIGINT, _on_term)
    except Exception:
        pass
    _heal_mark = [0.0]
    _last_ok = [time.time()]   # 最近一次心跳成功的时间（失联自动解锁用）
    _last_tick = time.time()   # 上轮循环时间：休眠恢复后时间跳变据此识别
    _local_prev = [None]
    registered = False       # 启动注册一次即可；不必每 5 秒都注册（会刷爆管理端事件栏）
    last_reg = 0.0
    while True:
        # 休眠恢复：循环停住期间时间跳变 >20 秒 → 清掉休眠标记，下一行心跳立刻上报
        # sleeping=false，管理端马上显示在线（不必等 post 钩子，双保险）。
        try:
            _now0 = time.time()
            if _now0 - _last_tick > 20:
                try:
                    if os.path.exists(SLEEP_FLAG_FILE):
                        os.remove(SLEEP_FLAG_FILE)
                except Exception:
                    pass
            _last_tick = _now0
        except Exception:
            pass
        # 每 60 秒检查一次：地址无效就再试一轮发现，管理端晚开机也能接上
        if not conf_is_valid(conf) and time.time() - _heal_mark[0] > 60:
            _heal_mark[0] = time.time()
            conf = selfheal_conf()
            server = conf.get("server") or ""
            room = conf.get("room", "未分组")
        try:
            # 只有首次启动 / 心跳 404（管理端丢了记录）/ 5 分钟例行刷新时才重新注册；
            # 旧逻辑每 5 秒注册一次，管理端事件栏全是“注册: xxx”，根本没法看。
            if (not registered) or time.time() - last_reg > 300:
                reg_body = json.dumps({
                    "token": token,
                    "hostname": socket.gethostname(),
                    "serial": run("dmidecode -s system-serial-number 2>/dev/null || true").stdout.strip() or "N/A",
                    "mac": local_mac(),
                    # 管理端优先用 TCP 源地址；同机部署时源地址是回环，就用这个值
                    "ip": local_ip(),
                    "os_info": os_info(),
                    "room": room,
                    "secret": client_secret(),
                    # 本机已安装的桌面软件清单：教师端“打开软件”从清单里选，不再硬编码
                    "apps": installed_apps(),
                }, ensure_ascii=False).encode()
                rr = _sess().post(f"{server}/api/register", data=reg_body,
                                   headers={"Content-Type": "application/json"},
                                   timeout=8)
                if rr.status_code != 200:
                    # 403 通常是安装密钥对不上（管理端重装过）；4xx/5xx 都要留痕
                    try:
                        detail = (rr.json() or {}).get("error") or rr.text[:120]
                    except Exception:
                        detail = rr.text[:120]
                    note_error("注册失败 HTTP %d：%s" % (rr.status_code, detail))
                    # 403 = 安装密钥对不上（管理端重装过 / 配置里是空的 / 是坏值）。
                    # 这时候光重试没用，得重新向管理端要一次凭据。
                    if rr.status_code == 403 and time.time() - _heal_mark[0] > 45:
                        _heal_mark[0] = time.time()
                        note_error("注册被拒 403，尝试重新获取安装凭据…")
                        _c = refetch_credentials()
                        if _c.get("secret") and _c.get("server"):
                            conf, server = _c, _c.get("server") or server
                            room = _c.get("room", room)
                    if not getattr(main_loop, "_reg_warned", False):
                        print("[agent] 注册被拒绝 HTTP %d：%s（将持续重试）"
                              % (rr.status_code, detail), flush=True)
                        main_loop._reg_warned = True
                else:
                    clear_error()
                    main_loop._reg_warned = False
                if rr.status_code == 200:
                    registered = True
                    last_reg = time.time()
                    try:
                        sync_auth_hash((rr.json() or {}).get("auth_hash"))
                    except Exception:
                        pass
                    _APPS_SYNC["sig"] = _APPS_CACHE.get("sig")
            hb = {"token": token, "ip": local_ip(), "frozen": local_frozen(),
                  "sleeping": sleeping_flag(), "client_ver": _self_version()}
            try:
                hb.update(resource_usage())
            except Exception:
                pass
            hb_body = json.dumps(hb).encode()
            r = _sess().post(f"{server}/api/heartbeat", data=hb_body,
                              headers={"Content-Type": "application/json",
                                       **sig_headers(token, hb_body)}, timeout=8)
            d = r.json() if r.content else {}
            try:
                sync_auth_hash(d.get("auth_hash"))
            except Exception:
                pass
            if r.status_code == 404:
                registered = False       # 下一轮重新注册
                note_error("心跳返回 404（管理端没有这台机器的记录）：%s"
                           % (d.get("error") or ""))
            # 管理端本机互斥：教师机上装的这份客户端不作为学生机使用
            # （不显示学生悬浮栏、不回放键鼠、不执行任何控制指令）。
            try:
                loc = bool(d.get("local"))
                if loc != _local_prev[0]:
                    _local_prev[0] = loc
                    _LOCAL_MODE[0] = loc
                    if loc:
                        print("[agent] 本机是管理端所在电脑：学生端功能停用（管理端与学生端互斥）",
                              flush=True)
                        # 万一之前被锁过键鼠，立刻恢复，绝不让教师机键鼠失灵
                        try:
                            if (os.path.exists(INPUT_BLOCK_FILE)
                                    or os.path.exists(SYNC_STATE_FILE)
                                    or bool(_SYNC_ACTIVE.get("on")) or _locker_running()):
                                release_stale_input_state()
                        except Exception:
                            pass
                        try:
                            stop_studentbar()
                        except Exception:
                            pass
                        try:
                            close_aux("labprotect/syncbar.py", "")
                        except Exception:
                            pass
                    else:
                        print("[agent] 本机是学生机：已恢复正常学生端功能", flush=True)
                        try:
                            ensure_studentbar()
                        except Exception:
                            pass
                else:
                    _LOCAL_MODE[0] = loc
            except Exception:
                pass
            if not getattr(main_loop, "_logged", False):
                print(f"[agent] 已连接 {server}，注册成功 token={token[:8]}…", flush=True)
                main_loop._logged = True
            broadcast_flag_poll(server, token, room)
            # 浮动工具栏常驻：被结束掉就重新拉起（学生无法真正退出）；
            # 若发现是旧版本进程（升级后）先结束再拉起新版。
            # 管理端本机（与学生端互斥）不显示学生悬浮栏。
            if is_local_mode():
                if studentbar_running():
                    try:
                        stop_studentbar()
                    except Exception:
                        pass
            else:
                try:
                    restart_stale_studentbar()
                except Exception:
                    pass
                ensure_studentbar()
            # 装了/卸了软件（.desktop 目录有变化）自动把新清单上报管理端
            try:
                if time.time() - _APPS_SYNC["ts"] > 60:
                    _APPS_SYNC["ts"] = time.time()
                    installed_apps()
                    sig_now = _APPS_CACHE.get("sig")
                    if sig_now and sig_now != _APPS_SYNC.get("sig"):
                        report_apps(server, token)
            except Exception:
                pass
            # 键鼠同步看门狗：老师端异常断开时自动解锁学生键鼠
            try:
                sync_watchdog()
            except Exception:
                pass
            # 兜底自愈：远程控制/同步中 mup 丢失导致鼠标键长时间按下未抬起
            try:
                _heal_stale_pointer()
            except Exception:
                pass
            _last_ok[0] = time.time()
            for cmd in d.get("commands", []):
                run_cmd_once(server, token, cmd)
        except Exception as e:
            # 失联自愈：断网状态下如果连续 5 分钟连不上管理端，说明规则不对或
            # 教师机已经关了，继续挡着只会让这台机器彻底失联（连远控都进不去）。
            fails = getattr(main_loop, "_net_fails", 0) + 1
            main_loop._net_fails = fails
            # 出站被端口白名单拦（麒麟安全中心典型行为）：包根本发不出去，
            # 配置和密钥都没问题，界面只显示"连不上"。第 2 次失败就先探一次
            # 是不是丢包，是就在主链补放行；之后每 2 分钟复查一次，防止
            # 安全中心被点开后重建规则。
            if fails == 2 or fails % 24 == 0:
                if _firewall_looks_blocked(server):
                    if ensure_firewall(verbose=(fails == 2)):
                        print("[agent] 到管理端的流量被防火墙丢弃，已在主链放行 "
                              "8600/8601", flush=True)
                        main_loop._net_fails = 0
            if fails >= 60 and _net_rule_present():
                _net_unblock_all()
                note_error("连续 5 分钟连不上管理端，已自动恢复网络"
                           "（避免整机失联，请检查管理端是否在运行）")
                print("[agent] 连续 5 分钟连不上管理端，已自动恢复网络", flush=True)
                main_loop._net_fails = 0
            if not getattr(main_loop, "_warned", False):
                print(f"[agent] 暂时无法连接管理端（{e.__class__.__name__}），将持续重试", flush=True)
                main_loop._warned = True
            # 管理端失联过久（关机/断网/换 IP）：自动解除键鼠锁定/同步/锁屏，
            # 避免学生机被永久锁死（只有管理端长时间不在线才触发，短抖动不误触）
            try:
                disconnect_watchdog(time.time() - _last_ok[0])
            except Exception:
                pass
            # 管理端失联：老师端的按下事件/抬起事件都收不到了，补发抬起避免
            # 学生机鼠标键卡在按下（左键点不动、键盘也没反应）。每次断线只做一次。
            if fails >= 2 and not getattr(main_loop, "_rel_on_fail", False):
                main_loop._rel_on_fail = True
                try:
                    _release_all_inputs()
                except Exception:
                    pass
        else:
            main_loop._net_fails = 0
            main_loop._rel_on_fail = False
            _last_ok[0] = time.time()
        try:
            _last_tick = time.time()
        except Exception:
            pass
        time.sleep(5)


def _enable_file_log(path):
    """把 stdout/stderr 同时写入日志文件，并记录未捕获异常（排障用）。"""
    import sys as _sys
    import datetime as _dt
    import traceback as _tb
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fh = open(path, "a", buffering=1, encoding="utf-8")

        class Tee(object):
            def __init__(self, a, b):
                self.a, self.b = a, b

            def write(self, s):
                try:
                    self.a.write(s)
                finally:
                    try:
                        self.b.write(s)
                    except Exception:
                        pass

            def flush(self):
                try:
                    self.a.flush()
                finally:
                    try:
                        self.b.flush()
                    except Exception:
                        pass

        _sys.stdout = Tee(_sys.stdout, fh)
        _sys.stderr = Tee(_sys.stderr, fh)

        def hook(exc_type, exc, tb):
            fh.write("\n===== 未捕获异常 %s =====\n" % _dt.datetime.now().isoformat())
            _tb.print_exception(exc_type, exc, tb, file=fh)
            fh.flush()
        _sys.excepthook = hook
    except Exception:
        pass


if __name__ == "__main__":
    _enable_file_log("/var/log/labprotect-agent.log")
    main_loop()
