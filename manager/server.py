# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
课堂管理服务 v1.0
兼容银河麒麟 V10 / ARM64 / x86_64，仅依赖 Python 标准库 + common.security。
替换原 FastAPI/uvicorn 实现，解决麒麟系统源缺少 FastAPI 导致管理端无法启动的问题。
"""
import os
import re
import sys
import json
import time
import uuid
import sqlite3
import threading
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common.security import (  # noqa: E402
    make_hash, verify_hash, is_legacy_hash, password_strength,
    SessionStore, RateLimiter, new_key, verify_client,
    safe_name, clean_text,
)

_HERE = os.path.dirname(os.path.abspath(__file__))


def _writable(d):
    """目录可创建且真的能写文件（有些环境权限看着对，实际不可写）。"""
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, ".write_probe_%d" % os.getpid())
        with open(probe, "w") as _f:
            _f.write("ok")
        os.unlink(probe)
        return True
    except Exception:
        return False


def _pick_data_dir():
    """数据目录：优先环境变量，其次系统级目录，最后回退到用户目录。

    历史版本把数据目录硬编码为程序安装目录（/opt/...），普通用户没有写权限时
    import 阶段就会抛 PermissionError，管理端双击后直接退出、毫无提示。
    """
    cands = []
    env = os.environ.get("LABPROTECT_DATA", "").strip()
    if env:
        cands.append(env)
    cands.append("/var/lib/labprotect")
    cands.append(_HERE)
    home = os.path.expanduser("~")
    if home and home not in ("/", "/root"):
        cands.append(os.path.join(home, ".local", "share", "labprotect"))
    cands.append(os.path.join("/tmp", "labprotect-data-%d" % (getattr(os, "getuid", lambda: 0)())))
    for d in cands:
        if _writable(d):
            return d
    raise RuntimeError("找不到可写的数据目录，请检查 %s 的权限" % "/var/lib/labprotect")


def _read_version(default="1.0.8"):
    """版本号只由打包写入一次（程序目录下的 VERSION 文件）。

    以前 version 字面量散落在 server.py / manager.py / 界面提示里，
    升版只改了 control，健康检查仍报旧版本——现场排障时根本分不清
    装的是哪一版。现在统一从文件读，缺文件才用默认值。
    """
    try:
        with open(os.path.join(_HERE, "VERSION"), "r", encoding="utf-8") as f:
            v = f.read().strip()
        return v or default
    except Exception:
        return default


VERSION = _read_version()

DATA_DIR = _pick_data_dir()
DB_PATH = os.path.join(DATA_DIR, "manager.db")
PKG_DIR = os.path.join(DATA_DIR, "packages")
FILE_DIR = os.path.join(DATA_DIR, "filedist")


def _teacher_desktop_dir():
    """教师机当前图形用户桌面目录（中文「桌面」优先）；找不到返回空串。

    文件收集的作业不能放在 /var/lib/labprotect/submissions（老师根本找不到），
    要放到老师一眼能看到的用户目录里。Linux 版同类软件默认也都在教师用户
    家目录下（桌面/文档），而不是系统数据目录。
    """
    home = os.path.expanduser("~")
    if os.geteuid() == 0:
        # 极端情况被 root 启动：优先找真正的 /home 用户
        for k in ("SUDO_USER", "PKEXEC_USER", "USER", "LOGNAME"):
            u = (os.environ.get(k) or "").strip()
            if u and u != "root" and os.path.isdir(os.path.join("/home", u)):
                home = os.path.join("/home", u)
                break
        else:
            try:
                cands = [os.path.join("/home", n) for n in os.listdir("/home")
                         if not n.startswith(".") and os.path.isdir(os.path.join("/home", n))]
                if cands:
                    home = max(cands, key=lambda x: os.path.getmtime(x))
            except Exception:
                pass
    for n in ("桌面", "Desktop"):
        d = os.path.join(home, n)
        if os.path.isdir(d):
            return d
    return ""


def _pick_submit_dir():
    """学生上交文件的存放根目录：教师机桌面「课堂管理系统/学生提交」。

    可用 LABPROTECT_SUBMIT_DIR 覆盖（自动化测试用临时目录）；桌面目录不存在时
    退回数据目录 submissions，保证任何环境都能收作业。
    """
    env = (os.environ.get("LABPROTECT_SUBMIT_DIR") or "").strip()
    if env:
        return env
    desk = _teacher_desktop_dir()
    if desk:
        _new_root = os.path.join(desk, "课堂管理系统")
        # 1.0.8 改名兼容：老版本在桌面「机房还原/学生提交」，自动改名为新目录，已收的作业不丢
        try:
            _old_root = os.path.join(desk, "机房还原")
            if not os.path.isdir(_new_root) and os.path.isdir(_old_root):
                os.rename(_old_root, _new_root)
        except Exception:
            pass
        return os.path.join(_new_root, "学生提交")
    return os.path.join(DATA_DIR, "submissions")


SUBMIT_DIR = _pick_submit_dir()
MON_DIR = os.path.join(DATA_DIR, "monitor")
BC_DIR = os.path.join(DATA_DIR, "broadcast")
APPS_FILE = os.path.join(DATA_DIR, "apps.json")
# 各学生机已安装桌面软件清单（来源：学生机扫描 /usr/share/applications/*.desktop）
# token -> {"ts": 上报时间, "apps": [{"name","exec"}]}
_APPS = {}
_APPS_LOADED = [False]

MAX_UPLOAD = 512 * 1024 * 1024
MAX_JSON = 1024 * 1024
_lock = threading.RLock()
SESSIONS = SessionStore(ttl=8 * 3600)
LOGIN_LIMITER = RateLimiter()

# 正在上传的文件进度（学生端提交作业时一边收一边记，老师端轮询显示进度条）
# token -> {"token","filename","done","total","started","updated"}
UPLOAD_PROGRESS = {}
UPLOAD_PROGRESS_TTL = 20.0      # 20 秒没有更新视为断线/失败，自动丢弃

# 键鼠同步：每个房间一个事件流（内存态，进程重启即失效，符合实时控制语义）。
# 结构: room -> {"seq": 最新序号, "events": [ {seq,t,...}, ... ]}
INPUT_STREAMS = {}
INPUT_MAX = 300  # 每房间保留最近事件数，防止无界增长

VALID_ACTIONS = {
    "freeze", "unfreeze", "restore", "shutdown", "reboot",
    "lock_screen", "unlock_screen", "black_screen", "unblack_screen",
    "message", "usb_off", "usb_on", "mute_off", "mute_on",
    "input_block", "input_unblock",
    "web_block", "web_unblock", "app_block", "app_unblock", "cinema_play",
    "interact", "board_show", "board_hide", "exam_paper", "exam_close",
    "install_pkg", "install_apt", "uninstall", "system_update", "software_deploy",
    "receive_file", "collect_file", "set_room", "make_baseline", "list_baselines",
    "use_baseline", "reset_baseline", "monitor_once", "net_off", "net_on",
    "exam_mode", "exam_off", "set_ip", "report_assets", "launch_app", "open_url",
    "close_software", "report_apps", "sync_mode",
}

# 待执行指令最长有效期（秒）：学生机离线超过这么久后上线，不再执行旧指令。
# 防止几天前下发的“锁屏 / 禁用键鼠 / 关机 / 还原”在学生机开机时突然生效。
CMD_PENDING_MAX_AGE = 3600
# 键鼠锁定/锁屏类指令的“新鲜度”上限：只有教师刚刚发起的才会执行。
# 学生机休眠/关机/离线几小时后上线时，绝不能把旧的电教控制指令翻出来执行
# （现场：开机一会键鼠就动不了，其实是很久前点过一次“禁用键鼠/键鼠同步”）。
CMD_LOCK_MAX_AGE = 60
LOCK_ACTIONS = ("input_block", "lock_screen", "black_screen")
LOCK_CMD_TIP = "已过期（教师未在有效时间内发起，未执行）"
LOCAL_GUARD_TIP = "管理端本机与学生端互斥，不执行控制指令"


def _command_locks_input(action, payload):
    """该指令会不会锁学生键鼠/屏幕（需要教师当前发起，过期不补执行）。"""
    act = str(action or "")
    if act in LOCK_ACTIONS:
        return True
    if act == "sync_mode":
        # 只有“进入同步（on=true）”会锁学生键鼠，过期不补执行；
        # “退出同步（on=false）”是解锁指令，延迟到达也必须下发，避免学生机一直锁着。
        try:
            pl = payload
            if isinstance(pl, str):
                pl = json.loads(pl or "{}")
            if isinstance(pl, dict) and "on" in pl:
                return bool(pl.get("on"))
        except Exception:
            pass
        return True
    return False

# 机器分组：在监控视图里按组选机器、按组操作。
# 每项 {"name": "第 1 组", "tokens": [token, ...]}；兼容旧版只存 token 列表的格式。
_GROUPS = []


def _groups_path():
    return os.path.join(DATA_DIR, "groups.json")


def _load_groups():
    try:
        with open(_groups_path(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, list):
            out = []
            for i, g in enumerate(d[:50]):
                if isinstance(g, dict):
                    nm = clean_text(g.get("name") or "", 30) or ("第 %d 组" % (i + 1))
                    tk = [str(t) for t in (g.get("tokens") or []) if t][:200]
                elif isinstance(g, list):
                    nm = "第 %d 组" % (i + 1)
                    tk = [str(t) for t in g if t][:200]
                else:
                    continue
                out.append({"name": nm, "tokens": tk})
            _GROUPS[:] = out
    except Exception:
        pass


def _save_groups():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = _groups_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_GROUPS, f, ensure_ascii=False)
        os.replace(tmp, _groups_path())
    except Exception:
        pass


_APP_EXEC_RE = re.compile(r"^[A-Za-z0-9/][A-Za-z0-9 ._+/:=@,\-\"']{0,240}$")


def _load_apps():
    if _APPS_LOADED[0]:
        return
    _APPS_LOADED[0] = True
    try:
        with open(APPS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            for k, v in d.items():
                if isinstance(v, dict) and isinstance(v.get("apps"), list):
                    _APPS[str(k)] = v
    except Exception:
        pass


def _save_apps():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = APPS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_APPS, f, ensure_ascii=False)
        os.replace(tmp, APPS_FILE)
    except Exception:
        pass


def _clean_apps(raw):
    """清洗学生机上报的软件清单：[{"name","exec"}]，限制条数与长度，去重。"""
    out, seen = [], set()
    if not isinstance(raw, list):
        return out
    for a in raw[:400]:
        if not isinstance(a, dict):
            continue
        nm = clean_text(a.get("name", ""), 60).strip()
        ex = clean_text(a.get("exec", ""), 240).strip()
        if not nm or not ex or ".." in ex or not _APP_EXEC_RE.match(ex):
            continue
        if ex in seen:
            continue
        seen.add(ex)
        out.append({"name": nm, "exec": ex})
        if len(out) >= 300:
            break
    return out


# 学生端浮动工具栏：举手与留言
_HANDUP = {}        # token -> {"ts": 时间戳}
_STU_MSGS = []      # 最近 300 条 {"ts","token","text"}，先进先出

# 答题卡（试卷）持久化在 DATA_DIR/papers.json；考试与白板是运行时状态
_PAPERS = {}
_EXAM = {"paper": "", "title": "", "started": 0.0, "seconds": 600, "answers": {}}
# active: None=还没被老师端设置过（兼容旧教师端）；True=正在共享；False=已结束
# gen: 数据代次（裁剪/重置时 +1，客户端 gen 不一致就整份重拉）
# hist: 增量历史 [{"seq","clear","items":[...]}]，供学生端 ?since=&wait= 长轮询只取变化笔迹
_BOARD = {"seq": 0, "gen": 1, "strokes": [], "cleared_at": 0.0, "active": None, "hist": []}
_BOARD_HIST_MAX = 1500


def _board_record(entry):
    """追加一条白板增量历史（调用方必须持有 _lock）。"""
    hist = _BOARD.setdefault("hist", [])
    hist.append(entry)
    if len(hist) > _BOARD_HIST_MAX:
        del hist[:len(hist) - _BOARD_HIST_MAX]


def _grade(paper, answers):
    """客观题自动判分。

    多选题允许答案写成 "AB"；判断题写 对/错 或 A/B 都认。
    填空、问答题不自动判分（right 为空时 ok=None），留给老师人工看。
    """
    if not paper:
        return 0, []
    amap = {}
    for a in answers or []:
        if isinstance(a, dict):
            try:
                amap[int(a.get("no", 0))] = str(a.get("answer", ""))
            except Exception:
                continue
    score, detail = 0, []
    for q in paper.get("questions") or []:
        mine = amap.get(q["no"], "").strip()
        right = (q.get("answer") or "").strip()
        t = q.get("type", "choice")
        if t in ("choice", "judge", "multi") and right:
            if t == "judge":
                norm = {"对": "A", "错": "B", "正确": "A", "错误": "B"}
                good = norm.get(mine, mine.upper()) == norm.get(right, right.upper())
            else:
                good = "".join(sorted(mine.upper().replace(",", "").replace(" ", ""))) == \
                       "".join(sorted(right.upper().replace(",", "").replace(" ", "")))
            if good:
                score += int(q.get("score") or 5)
            detail.append({"no": q["no"], "ok": bool(good), "mine": mine, "right": right})
        else:
            detail.append({"no": q["no"], "ok": None, "mine": mine, "right": right})
    return score, detail


def _papers_path():
    return os.path.join(DATA_DIR, "papers.json")


def _load_papers():
    try:
        with open(_papers_path(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            _PAPERS.update(d)
    except Exception:
        pass


def _save_papers():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = _papers_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_PAPERS, f, ensure_ascii=False)
        os.replace(tmp, _papers_path())
    except Exception:
        pass


# 课堂互动（签到 / 调查 / 抢答）：一次只进行一项
_INTERACT = {"kind": "", "title": "", "options": [], "seconds": 60,
             "started": 0.0, "replies": {}, "mode": "", "answer": ""}

for _d in (PKG_DIR, FILE_DIR, SUBMIT_DIR, MON_DIR, BC_DIR):
    os.makedirs(_d, exist_ok=True)


def db():
    """每次请求开一个连接。

    一屋子 60 台机器同时上报时，默认的 DELETE 日志 + FULL 同步会让每次 commit
    都 fsync 一次（本机实测 6ms/次），所有写操作在 _lock 上排队，压测里心跳/上传
    p95 被拖到 1~3 秒。改成 WAL + synchronous=NORMAL 后 commit 降到几十微秒级，
    读写互不阻塞；busy_timeout 兜底避免偶发 database is locked。
    """
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        pass
    return conn


def init_db():
    with _lock:
        conn = db()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except Exception:
            pass
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS machines(
                token TEXT PRIMARY KEY,
                hostname TEXT, serial TEXT, ip TEXT, mac TEXT DEFAULT '',
                os_info TEXT, room TEXT DEFAULT '未分组',
                status TEXT DEFAULT 'offline',
                frozen INTEGER DEFAULT 0, locked INTEGER DEFAULT 0,
                usb_blocked INTEGER DEFAULT 0,
                last_seen REAL DEFAULT 0, note TEXT DEFAULT '',
                last_sig_fail REAL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS commands(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token TEXT, action TEXT, payload TEXT,
                status TEXT DEFAULT 'pending',
                result TEXT DEFAULT '',
                created_at REAL, finished_at REAL
            );
            CREATE TABLE IF NOT EXISTS packages(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT, path TEXT, uploaded_at REAL
            );
            CREATE TABLE IF NOT EXISTS files(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT, path TEXT, uploaded_at REAL
            );
            CREATE TABLE IF NOT EXISTS submissions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token TEXT, hostname TEXT, room TEXT,
                filename TEXT, path TEXT, uploaded_at REAL, size INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS schedules(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                time TEXT, weekdays TEXT, room TEXT, action TEXT, enabled INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS assets(
                token TEXT PRIMARY KEY, data TEXT, ts REAL
            );
            CREATE TABLE IF NOT EXISTS audit(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL, ip TEXT, event TEXT, detail TEXT, level TEXT DEFAULT 'info'
            );
            CREATE TABLE IF NOT EXISTS logs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL, msg TEXT
            );
        """)
        if not conn.execute("SELECT value FROM settings WHERE key='admin_pw'").fetchone():
            init_pw = _initial_password()
            conn.execute("INSERT INTO settings VALUES('admin_pw',?)", (make_hash(init_pw),))
            # 标记"仍是初始密码"，管理端登录后据此提醒改密
            conn.execute("INSERT OR REPLACE INTO settings VALUES('pw_initial','1')")
            # 3.1.123：新装首次打开管理端进入初始化向导（软件使用许可及免责协议 → 管理员账号密码 → 创建班级 → 部署）
            conn.execute("INSERT OR REPLACE INTO settings VALUES('setup_done','0')")
        if not conn.execute("SELECT value FROM settings WHERE key='admin_user'").fetchone():
            conn.execute("INSERT OR REPLACE INTO settings VALUES('admin_user','admin')")
        if not conn.execute("SELECT value FROM settings WHERE key='client_secret'").fetchone():
            conn.execute("INSERT INTO settings VALUES('client_secret',?)", (new_key(24),))
        # 老库迁移：v3.1 之前无 mac 列
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(machines)").fetchall()}
        if "mac" not in cols:
            conn.execute("ALTER TABLE machines ADD COLUMN mac TEXT DEFAULT ''")
        # 3.1.83：资源用量（内存/硬盘/实时网速/链路带宽），客户端心跳上报
        for _col, _typ in (("mem_used_mb", "REAL"), ("mem_total_mb", "REAL"),
                           ("mem_pct", "REAL"), ("disk_used_gb", "REAL"),
                           ("disk_total_gb", "REAL"), ("disk_pct", "REAL"),
                           ("net_kbps", "REAL"), ("net_mbps", "REAL")):
            if _col not in cols:
                conn.execute("ALTER TABLE machines ADD COLUMN %s %s" % (_col, _typ))
        # 3.1.85：休眠/关机状态（只有真正关机才显示离线；休眠显示“休眠中”可唤醒）
        for _col, _typ in (("sleeping", "INTEGER DEFAULT 0"),
                           ("sleep_at", "REAL DEFAULT 0"),
                           ("offline_at", "REAL DEFAULT 0")):
            if _col not in cols:
                conn.execute("ALTER TABLE machines ADD COLUMN %s %s" % (_col, _typ))
        # 3.1.96：学生端客户端版本（心跳上报；用于提示旧客户端“打开软件不自动最大化”）
        if "client_ver" not in cols:
            conn.execute("ALTER TABLE machines ADD COLUMN client_ver TEXT DEFAULT ''")
        conn.commit()
        conn.close()


def _initial_password():
    """首次建库时的管理员密码。

    优先用安装脚本生成的一次性随机密码（/etc/labprotect/initial-password，仅 root 可读），
    这样每台教师机的初始密码都不同，也不会在任何界面/文档里出现统一默认值。
    文件不存在时才退回内置默认值（源码直接运行/测试场景）。
    """
    for p in ("/etc/labprotect/initial-password",
              os.path.join(DATA_DIR, "initial-password")):
        try:
            with open(p) as f:
                pw = f.read().strip()
            if len(pw) >= 6:
                return pw
        except Exception:
            continue
    # 没有安装脚本生成的口令时随机生成一个并存到数据目录：
    # 绝不再回落到固定默认口令（旧版 admin123 之类属于重大安全隐患）。
    import secrets as _secrets
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    pw = "".join(_secrets.choice(alphabet) for _ in range(10))
    path = os.path.join(DATA_DIR, "initial-password")
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(pw + "\n")
        _log(f"未找到安装时生成的口令，已随机生成初始密码：{path}（首次登录后请立即修改）")
    except Exception as e:
        _log(f"随机初始密码写入失败（{e}），本次进程内临时口令生效，重启后会变化")
    return pw


def _get_setting(key, default=""):
    conn = db()
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def _set_setting(key, val):
    with _lock:
        conn = db()
        conn.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, val))
        conn.commit()
        conn.close()


def _setup_needed():
    """是否还需要走首次使用向导（初始化向导）。

    新装：建库时写入 setup_done=0、pw_initial=1 → 需要向导；
    老版本升级：库里没有 setup_done 键，默认视为已经初始化（不打扰现有用户），
    但如果管理员仍在使用安装时的初始密码（pw_initial=1），仍会引导改密建班；
    在终端执行 `sudo labprotect-manager --reset-password` 后 pw_initial 重新置 1，
    下次打开管理端会再次进入向导设置新密码。
    """
    if _get_setting("pw_initial", "0") == "1":
        return True
    return _get_setting("setup_done", "1") == "0"


def _clean_classes(raw):
    """清洗初始化向导提交的班级/功能室名称列表：去重、去空、限长、最多 20 个。"""
    if not isinstance(raw, list):
        return []
    out = []
    for x in raw:
        nm = clean_text(str(x or ""), 20)
        if nm and nm not in out:
            out.append(nm)
        if len(out) >= 20:
            break
    return out


def _normalize_url_items(raw):
    """清洗「教师端保存的网址收藏」列表：只保留 http/https，缺协议自动补 https://。

    返回 (clean_list, err_msg)；有非法条目时 clean_list 为 None。
    """
    if not isinstance(raw, list):
        return [], ""
    out, seen = [], set()
    for it in raw[:2000]:
        if not isinstance(it, dict):
            continue
        url = str(it.get("url") or "").strip()
        if not url:
            continue
        if re.match(r"^(javascript|data|vbscript|about|file|blob|chrome):", url, re.I):
            return None, "第 %d 条网址协议不允许（只支持 http/https）" % (len(out) + 1)
        if "://" not in url:
            url = "https://" + url
        try:
            u = urlparse(url)
        except Exception:
            return None, "第 %d 条网址格式不正确" % (len(out) + 1)
        if u.scheme.lower() not in ("http", "https") or not u.netloc:
            return None, "第 %d 条网址格式不正确（只支持 http/https）" % (len(out) + 1)
        if len(url) > 2000:
            return None, "第 %d 条网址过长（最多 2000 字符）" % (len(out) + 1)
        if url in seen:
            continue
        seen.add(url)
        out.append({"name": str(it.get("name") or "").strip()[:100], "url": url})
    return out, ""


# ---- 学生画面转播：源机器 token ←→ 房间 ----
LIVE_INTERVAL = 0.45     # 被转播的学生机每隔多少秒采一帧（2026-12-15 提到 2fps 以上）
LIVE_FRESH = 6           # 帧超过这么多秒没更新就视为断流，回落到教师广播帧

# ---- 实时监控（画面墙）：学生机按需上报缩略图 ----
MON_INTERVAL = 1.5       # 监控缩略图的采集间隔（秒）
MON_ALIVE = 30           # 管理端多久没动作就不再让学生机截屏（省得老师关掉管理端后全班还在耗电）
_ADMIN_SEEN = [0.0]      # 最近一次管理员请求时间

# 每台机器最后一次写帧的毫秒时间戳。
# 用 mtime 只能精确到秒：50 台按 1.5 秒一帧刷新时，同一秒内落两帧的情况下
# 管理端会以为"没更新"而漏掉一帧，画面看起来一卡一卡。内存里记毫秒最准。
_MON_TS = {}

# ---- 实时画面高清 / 广播互斥 / 本机客户端识别 ----
# 画面墙用 480 宽缩略图省带宽；老师双击单台放大时前端带 hd=1 请求，
# 这里记下该 token 的"要看高清"时间（TTL 5 秒），/api/monitor_flag 告诉
# 学生机按接近原生分辨率（最高 2560 宽）、JPEG 90、5 次/秒采集；
# 1920×1080 屏幕就是原生 1920×1080，桌面文字不再被 1600 宽压糊。
# 关掉放大窗口后 5 秒自动回落。
MON_HD_INTERVAL = 0.10
HD_MAX_WIDTH = 2560
HD_QUALITY = 92
LIVE_MAX_WIDTH = 1920
LIVE_QUALITY = 82
_MON_HD = {}
_LOCAL_IPS_CACHE = [0.0, set()]


def _local_ip_set():
    """本机所有网卡 IPv4 地址（缓存 30 秒）。用于识别"装在教师机上的客户端"。"""
    now = time.time()
    if _LOCAL_IPS_CACHE[1] and now - _LOCAL_IPS_CACHE[0] < 30:
        return _LOCAL_IPS_CACHE[1]
    ips = set(["127.0.0.1"])
    try:
        import socket as _socket
        try:
            import fcntl as _fcntl
            import struct as _struct
            for _idx, name in _socket.if_nameindex():
                sk = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
                try:
                    req = _struct.pack("256s", name[:15].encode("utf-8", "ignore"))
                    ip = _socket.inet_ntoa(_fcntl.ioctl(sk.fileno(), 0x8915, req)[20:24])
                    if ip:
                        ips.add(ip)
                except Exception:
                    pass
                finally:
                    sk.close()
        except Exception:
            pass
        try:
            for ip in _socket.gethostbyname_ex(_socket.gethostname())[2]:
                ips.add(ip)
        except Exception:
            pass
    except Exception:
        pass
    _LOCAL_IPS_CACHE[0] = now
    _LOCAL_IPS_CACHE[1] = ips
    return ips


def _local_guard_enabled():
    # 同机自测（管理端+客户端跑在一个网络栈里）可用环境变量关闭；
    # 现场部署不设置：教师机上装的那份客户端就是"本机"，不该收广播/上墙。
    return os.environ.get("LABPROTECT_NO_LOCAL_GUARD", "") != "1"


def _is_local_machine(token):
    if not token or not _local_guard_enabled():
        return False
    try:
        conn = db()
        row = conn.execute("SELECT ip FROM machines WHERE token=?", (token,)).fetchone()
        conn.close()
    except Exception:
        return False
    if not row:
        return False
    return str(row["ip"] or "") in _local_ip_set()


def _broadcast_rooms():
    try:
        v = json.loads(_get_setting("broadcast_rooms", "[]"))
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _broadcast_targets():
    """本次教师屏幕广播的接收学生机 token 列表（1.0.4）。

    空列表 = 旧版按功能室广播（只传 room 的兼容路径，老管理端/老测试仍可用）；
    非空 = 只给勾选的学生机广播，同功能室未勾选的机器不收。
    """
    try:
        v = json.loads(_get_setting("broadcast_targets", "[]"))
        if not isinstance(v, list):
            return []
        out = []
        for x in v:
            t = safe_name(str(x or ""))
            if t and t not in out:
                out.append(t)
        return out
    except Exception:
        return []


def _set_broadcast_targets(tokens):
    clean = []
    for x in (tokens or []):
        t = safe_name(str(x or ""))
        if t and t not in clean:
            clean.append(t)
    _set_setting("broadcast_targets", json.dumps(clean))


def _bcast_on_for(token, room):
    """这台学生机此刻是否应进入教师屏幕广播（按勾选名单，否则退回按房间）。"""
    targets = _broadcast_targets()
    if targets:
        return bool(token) and safe_name(str(token)) in targets
    rooms = _broadcast_rooms()
    return (room in rooms) or ("*" in rooms)


def _teacher_rooms():
    try:
        v = json.loads(_get_setting("teacher_rooms", "[]"))
        return v if isinstance(v, list) else []
    except Exception:
        return []


def _set_teacher_rooms(rooms):
    _set_setting("teacher_rooms", json.dumps(rooms or []))


def _mon_hd_active(token):
    return (time.time() - _MON_HD.get(token, 0.0)) < 5.0
_MON_TS_LOCK = threading.Lock()


def _mon_stamp(token, ms=None):
    """记/取某台机器最新帧的毫秒时间戳（进程重启后从文件 mtime 兜底恢复）。"""
    with _MON_TS_LOCK:
        if ms is not None:
            _MON_TS[token] = int(ms)
            return int(ms)
        v = _MON_TS.get(token)
        if v:
            return v
    try:
        p = os.path.join(MON_DIR, f"{token}.jpg")
        v = int(os.path.getmtime(p) * 1000)
    except Exception:
        return 0
    with _MON_TS_LOCK:
        _MON_TS[token] = v
    return v


def _mon_write(token, body):
    """原子写帧：先写临时文件再 rename，管理端永远读不到半张 JPEG。

    50 台机器同时上报时，"打开文件正在写"和"管理端正在读"很容易撞上，
    读到半截的 JPEG 解码会失败，画面上就是格子闪一下黑。
    """
    final = os.path.join(MON_DIR, f"{token}.jpg")
    tmp = os.path.join(MON_DIR, f".{token}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, final)      # 同目录 rename 是原子的
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass
    _mon_stamp(token, int(time.time() * 1000))
    return final


def _monitor_on():
    """实时监控总开关：老师在界面上关掉，或管理端已经很久没连，都不采。"""
    if _get_setting("monitor_on", "1") == "0":
        return False
    return (time.time() - _ADMIN_SEEN[0]) < MON_ALIVE


def _live_sources():
    """{"房间": "被转播机器的 token"}"""
    try:
        d = json.loads(_get_setting("live_map", "{}"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _set_live_sources(m):
    _set_setting("live_map", json.dumps(m or {}))


def _wol_magic_packet(mac):
    """构造 Wake-on-LAN 魔术包：6 字节 0xFF + 目标 MAC 重复 16 次。"""
    import re as _re
    m = _re.sub(r"[^0-9a-fA-F]", "", mac or "")
    if len(m) != 12:
        return None
    try:
        mac_bytes = bytes.fromhex(m)
    except ValueError:
        return None
    return b"\xff" * 6 + mac_bytes * 16


def _subnet_broadcast(ip):
    """由客户端 IP 推导常见 /24 子网广播地址（机房一般同段）。"""
    import re as _re
    if not ip or not _re.match(r"^\d+\.\d+\.\d+\.\d+$", ip):
        return None
    parts = ip.split(".")
    return ".".join(parts[:3] + ["255"])


def _send_wol(macs, client_ips=None):
    """广播发送 WoL 魔术包。返回 (成功数, 明细列表)。

    对每个 MAC 同时向：255.255.255.255:9、对应客户端子网广播:9、:7 发送，
    尽量覆盖不同交换机/路由配置。需要目标机器网卡开启 WoL 且未完全断电。
    """
    import socket
    sent, details = 0, []
    client_ips = client_ips or []
    targets = set(["255.255.255.255"])
    for ip in client_ips:
        b = _subnet_broadcast(ip)
        if b:
            targets.add(b)
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    except Exception as e:
        return 0, [f"创建套接字失败: {e}"]
    for mac in macs:
        pkt = _wol_magic_packet(mac)
        if not pkt:
            details.append(f"{mac}: MAC 格式非法")
            continue
        ok_one = False
        for port in (9, 7):
            for addr in targets:
                try:
                    sock.sendto(pkt, (addr, port))
                    ok_one = True
                except Exception:
                    pass
        if ok_one:
            sent += 1
            details.append(f"{mac}: 已广播")
        else:
            details.append(f"{mac}: 发送失败")
    sock.close()
    return sent, details


def _audit(ip, event, detail="", level="info"):
    try:
        with _lock:
            conn = db()
            conn.execute(
                "INSERT INTO audit(ts,ip,event,detail,level) VALUES(?,?,?,?,?)",
                (time.time(), ip, event, clean_text(detail, 300), level),
            )
            conn.commit()
            conn.close()
    except Exception:
        pass


def _log(msg):
    with _lock:
        conn = db()
        conn.execute("INSERT INTO logs(ts,msg) VALUES(?,?)", (time.time(), msg))
        conn.commit()
        conn.close()


class Req:
    def __init__(self, handler, body=b""):
        self.handler = handler
        self.method = handler.command
        parsed = urlparse(handler.path)
        self.path = parsed.path
        self.query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.headers = handler.headers
        self.body = body
        self.ip = handler._client_ip()
        self.state = {}

    def json(self):
        if len(self.body) > MAX_JSON:
            raise ValueError("请求体过大")
        return json.loads(self.body or b"{}")


class ApiHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ClassProtect/3.1"

    def log_message(self, fmt, *args):
        pass

    def _client_ip(self):
        """连接的对端 IP，只认 TCP 源地址。

        以前回环时会读 X-Forwarded-For，但这个头是客户端随便写的，
        谁都能声称自己是 10.x.x.x，列表里的 IP 就失去意义了。
        回环场景（学生机与管理端同机）由 _resolve_ip() 用客户端上报的
        局域网 IP 兜底，比信任请求头安全得多。
        """
        return self.client_address[0] if self.client_address else "0.0.0.0"

    def _send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, path, download_name=None):
        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(size))
        if download_name:
            # HTTP 头只能是 latin-1；中文文件名用 RFC 5987 filename*，并给 ASCII 兜底
            try:
                download_name.encode("latin-1")
                ascii_name = download_name
            except UnicodeEncodeError:
                ascii_name = "download"
            safe_dl = str(download_name).replace('"', "").replace("\r", "").replace("\n", "")
            disp = f'attachment; filename="{ascii_name}"'
            if ascii_name != safe_dl:
                disp += "; filename*=UTF-8''" + quote(safe_dl)
            self.send_header("Content-Disposition", disp)
        self.end_headers()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(64 * 1024)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _send_file_cached(self, path, tag=None):
        """带毫秒级 ETag / 304 的图片下发。

        以前只用 Last-Modified（HTTP 日期只能精确到秒），而广播帧 0.25 秒一帧、
        接收端 0.2 秒拉一次：同一秒内的 3~4 帧会被误判成"没更新"，
        实际只刷 1fps。改成毫秒 ETag 后，每帧都能被接收端识别到。
        Last-Modified 保留，兼容还没升级的接收端。
        """
        try:
            lm = int(os.path.getmtime(path))
        except Exception:
            return self._send_json({"error": "no signal"}, 404)
        if tag is None:
            tag = int(lm * 1000)
        etag = '"%d"' % int(tag)
        inm = self.headers.get("If-None-Match", "").strip()
        if inm and inm == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", self.date_time_string(lm))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        ims = self.headers.get("If-Modified-Since", "")
        if ims:
            try:
                from email.utils import parsedate_to_datetime
                if int(parsedate_to_datetime(ims).timestamp()) >= lm:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Last-Modified", self.date_time_string(lm))
                    self.send_header("Cache-Control", "no-cache")
                    self.end_headers()
                    return
            except Exception:
                pass
        try:
            with open(path, "rb") as f:
                body = f.read()
        except Exception:
            return self._send_json({"error": "no signal"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Last-Modified", self.date_time_string(lm))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_UPLOAD:
            raise ValueError("请求体过大")
        if not length:
            return b""
        # 学生上传作业时一边收一边记进度：老师端轮询 /api/submit_progress
        # 就能看到“某某正在上传 作业.docx 45%”，不用等传完才看到列表多一行。
        if (self.path or "").startswith("/api/submit_upload"):
            return self._read_upload_body(length)
        return self.rfile.read(length)

    def _read_upload_body(self, length):
        q = parse_qs(urlparse(self.path).query)
        token = safe_name((q.get("token") or [""])[0])
        fname = safe_name((q.get("name") or [""])[0])
        now = time.time()
        if token:
            with _lock:
                UPLOAD_PROGRESS[token] = {
                    "token": token, "filename": fname, "done": 0, "total": length,
                    "started": now, "updated": now,
                }
        buf = bytearray()
        done = 0
        try:
            while done < length:
                chunk = self.rfile.read(min(262144, length - done))
                if not chunk:
                    break
                buf.extend(chunk)
                done += len(chunk)
                if token:
                    with _lock:
                        st = UPLOAD_PROGRESS.get(token)
                        if st is not None:
                            st["done"] = done
                            st["updated"] = time.time()
        except Exception:
            with _lock:
                UPLOAD_PROGRESS.pop(token, None)
            raise
        if token:
            with _lock:
                st = UPLOAD_PROGRESS.get(token)
                if st is not None:
                    st["done"] = done
                    st["updated"] = time.time()
                    if done < length:
                        st["error"] = "连接中断"
        return bytes(buf)

    def _upload_progress_done(self, token):
        with _lock:
            UPLOAD_PROGRESS.pop(token, None)

    def _admin_auth(self, req, need_nonce=True):
        auth = req.headers.get("authorization", "")
        tok = auth[7:] if auth.lower().startswith("bearer ") else ""
        if not tok or not SESSIONS.check(tok, req.ip):
            _audit(req.ip, "鉴权失败", "令牌无效/过期/来源不符", "warn")
            return {"ok": False, "error": "会话已失效，请重新登录"}, 401
        if need_nonce:
            if not SESSIONS.check_nonce(tok, req.headers.get("x-nonce", ""), req.headers.get("x-ts", "0")):
                _audit(req.ip, "重放拦截", "nonce 重复或时间戳异常", "warn")
                return {"ok": False, "error": "请求已过期或被重放，请重试"}, 400
        req.state["token"] = tok
        _ADMIN_SEEN[0] = time.time()      # 记录"老师在看着"，实时监控据此决定要不要采集
        return None

    def _dispatch(self):
        try:
            body = self._read_body()
        except Exception as exc:
            return self._send_json({"ok": False, "error": str(exc)}, 413)
        req = Req(self, body)
        try:
            return self._route(req)
        except Exception as exc:
            return self._send_json({"ok": False, "error": f"服务异常: {exc}"}, 500)

    def do_GET(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def _route(self, req):
        path, method = req.path, req.method
        if path == "/api/health" and method == "GET":
            return self._send_json({
                "ok": True, "service": "labprotect-manager", "version": VERSION,
                # 学生端顶部工具栏据此把“消息”按钮置灰
                "msg_enabled": _get_setting("student_msg_enabled", "1") != "0",
            })

        # 客户端自动发现：学生机装完 deb 后自己找到管理端，无需手填地址/密码。
        # 仅响应内网来源；是否下发安装凭据由「客户端自动接入」开关控制。
        if path == "/api/discover" and method == "GET":
            if not _is_lan(req.ip):
                return self._send_json({"ok": False, "error": "仅限校园内网"}, 403)
            # 客户端连的是哪个地址，就回哪个地址（多网卡时最可靠）
            try:
                local_ip = self.connection.getsockname()[0]
            except Exception:
                local_ip = ""
            return self._send_json(_discover_payload(req.ip, local_ip))


        # ---- 3.1.123 首次安装初始化向导 ----
        if path == "/api/setup_state" and method == "GET":
            try:
                classes = json.loads(_get_setting("class_list", "[]"))
            except Exception:
                classes = []
            if not isinstance(classes, list):
                classes = []
            return self._send_json({
                "ok": True,
                "need_setup": _setup_needed(),
                "account_done": _get_setting("pw_initial", "0") != "1",
                "admin_user": _get_setting("admin_user", "admin"),
                "classes": classes,
                "default_room": _get_setting("default_room", "机房1"),
                "version": VERSION,
            })

        if path == "/api/setup_account" and method == "POST":
            # 仅首次初始化（仍使用安装初始密码）允许设置管理员账号与新密码；
            # 必须提供正确的初始密码，避免没看到初始密码的人抢先“初始化”。
            if _get_setting("pw_initial", "0") != "1":
                return self._send_json({"ok": False, "error": "管理员密码已经设置过，请直接登录"}, 403)
            left = LOGIN_LIMITER.blocked(req.ip)
            if left:
                _audit(req.ip, "初始化被限流", f"剩余锁定 {left}s", "warn")
                return self._send_json({"ok": False, "error": f"失败次数过多，请 {left} 秒后重试"}, 429)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            old = str(d.get("old_password", "") or "")
            if not verify_hash(old, _get_setting("admin_pw")):
                LOGIN_LIMITER.fail(req.ip)
                _audit(req.ip, "初始化失败", "初始密码错误", "warn")
                return self._send_json({"ok": False, "error": "初始密码不正确"})
            user = str(d.get("username", "") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fa5]{2,20}", user):
                return self._send_json({"ok": False, "error": "管理员账号需为 2~20 位中文、字母、数字或下划线"}, 400)
            new_pw = str(d.get("new_password", "") or "")
            ok_pw, msg = password_strength(new_pw)
            if not ok_pw:
                return self._send_json({"ok": False, "error": msg}, 400)
            if new_pw == old:
                return self._send_json({"ok": False, "error": "新密码不能与初始密码相同"}, 400)
            LOGIN_LIMITER.reset(req.ip)
            _set_setting("admin_user", user)
            _set_setting("admin_pw", make_hash(new_pw))
            _set_setting("pw_initial", "0")
            tok = SESSIONS.issue(req.ip)
            _audit(req.ip, "首次初始化：设置管理员账号密码", f"账号={user}")
            _log(f"首次初始化：管理员账号 {user} 已设置，初始密码已修改")
            return self._send_json({"ok": True, "token": tok, "admin_user": user,
                                    "expires_in": SESSIONS.ttl})

        if path == "/api/setup_finish" and method == "POST":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            if not d.get("agree"):
                return self._send_json({"ok": False,
                                        "error": "请先阅读并同意《软件使用许可及免责协议》"}, 400)
            classes = _clean_classes(d.get("classes"))
            if not classes:
                return self._send_json({"ok": False, "error": "请至少创建一个班级（功能室）"}, 400)
            default_room = clean_text(str(d.get("default_room", "") or ""), 20)
            if default_room not in classes:
                default_room = classes[0]
            _set_setting("class_list", json.dumps(classes, ensure_ascii=False))
            _set_setting("default_room", default_room)
            if "auto_install" in d:
                _set_setting("auto_install", "1" if d.get("auto_install") else "0")
            _set_setting("setup_done", "1")
            _set_setting("disclaimer_version", "5")
            _set_setting("disclaimer_agreed_at", str(int(time.time())))
            _audit(req.ip, "首次初始化完成",
                   "班级=%s 默认=%s" % ("、".join(classes), default_room))
            _log("首次初始化完成：班级 %s，默认班级 %s" % ("、".join(classes), default_room))
            return self._send_json({"ok": True, "classes": classes,
                                    "default_room": default_room})

        if path == "/api/login" and method == "POST":
            left = LOGIN_LIMITER.blocked(req.ip)
            if left:
                _audit(req.ip, "登录被限流", f"剩余锁定 {left}s", "warn")
                return self._send_json({"ok": False, "error": f"失败次数过多，请 {left} 秒后重试"}, 429)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            stored = _get_setting("admin_pw")
            want_user = _get_setting("admin_user", "admin")
            given_user = d.get("username")
            # 账号可选（老客户端/脚本只传密码仍可用）；传了就必须匹配
            if given_user is not None and str(given_user).strip() != want_user:
                LOGIN_LIMITER.fail(req.ip)
                _audit(req.ip, "登录失败", "账号或密码错误", "warn")
                return self._send_json({"ok": False, "error": "账号或密码错误"})
            if not verify_hash(d.get("password", ""), stored):
                LOGIN_LIMITER.fail(req.ip)
                _audit(req.ip, "登录失败", "密码错误", "warn")
                return self._send_json({"ok": False,
                                        "error": "账号或密码错误" if given_user is not None else "密码错误"})
            LOGIN_LIMITER.reset(req.ip)
            if is_legacy_hash(stored):
                _set_setting("admin_pw", make_hash(d["password"]))
                _audit(req.ip, "密码哈希已升级", "sha256 → PBKDF2")
            tok = SESSIONS.issue(req.ip)
            _audit(req.ip, "登录成功", "")
            SESSIONS.gc()
            using_default = (_get_setting("pw_initial", "0") == "1")
            if using_default:
                _audit(req.ip, "仍在使用初始密码", "建议立即在设置页修改", "warn")
            return self._send_json({"ok": True, "token": tok, "expires_in": SESSIONS.ttl,
                                    "admin_user": want_user,
                                    "using_default_pw": using_default})

        if path == "/api/logout" and method == "POST":
            auth = req.headers.get("authorization", "")
            tok = auth[7:] if auth.lower().startswith("bearer ") else ""
            SESSIONS.revoke(tok)
            return self._send_json({"ok": True})

        if path == "/api/register" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            if d.get("secret", "") != _get_setting("client_secret"):
                _audit(req.ip, "非法注册尝试", f"主机名={safe_name(d.get('hostname', ''))}", "warn")
                return self._send_json({"ok": False, "error": "安装密钥错误，请联系管理员"}, 403)
            token = d.get("token") or uuid.uuid4().hex
            hostname = safe_name(d.get("hostname", "")) or "unknown"
            room = clean_text(d.get("room", "未分组"), 40) or "未分组"
            ip_final = _resolve_ip(req.ip, d.get("ip", ""))
            serial = clean_text(d.get("serial", ""), 64)
            mac = clean_text(d.get("mac", ""), 32)
            os_info = clean_text(d.get("os_info", ""), 120)
            log_me = False
            with _lock:
                conn = db()
                old = conn.execute(
                    "SELECT hostname,serial,ip,mac,os_info,room FROM machines WHERE token=?",
                    (token,)).fetchone()
                if old is None:
                    log_me = True
                else:
                    old_d = dict(old)
                    new_d = {"hostname": hostname, "serial": serial, "ip": ip_final,
                             "mac": mac, "os_info": os_info, "room": room}
                    # 只有首次登记或信息变化才写“注册”事件；老客户端每 5 秒重复注册
                    # 不再把事件栏刷满（现场事件栏全是“注册: PC [机房1]”）
                    log_me = any(str(old_d.get(k) or "") != str(new_d.get(k) or "")
                                 for k in new_d)
                conn.execute("""
                    INSERT INTO machines(token,hostname,serial,ip,mac,os_info,room,status,last_seen,sleeping)
                    VALUES(?,?,?,?,?,?,?,'online',?,0)
                    ON CONFLICT(token) DO UPDATE SET hostname=excluded.hostname,
                      serial=excluded.serial, ip=excluded.ip, mac=excluded.mac,
                      os_info=excluded.os_info, room=excluded.room,
                      status='online', last_seen=excluded.last_seen, sleeping=0
                """, (token, hostname, serial, ip_final, mac, os_info, room, time.time()))
                conn.commit()
                conn.close()
            if "apps" in d:
                apps_reg = _clean_apps(d.get("apps"))
                if apps_reg:
                    with _lock:
                        _load_apps()
                        _APPS[token] = {"ts": time.time(), "apps": apps_reg}
                        _save_apps()
            if log_me:
                _log(f"注册: {hostname} [{room}] ({ip_final})")
            return self._send_json({"token": token, "ok": True,
                                    "seen_ip": ip_final,
                                    # 管理端当前管理员口令哈希：客户端注册时同步到本机
                                    # auth 文件，老师改过管理密码后解冻/还原仍能用新密码
                                    "auth_hash": _get_setting("admin_pw")})

        if path == "/api/heartbeat" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            token = d.get("token")
            if not token:
                return self._send_json({"ok": False, "error": "缺少 token"}, 400)
            with _lock:
                conn = db()
                row = conn.execute("SELECT frozen,locked,usb_blocked,room,sleeping FROM machines WHERE token=?", (token,)).fetchone()
                if row is None:
                    conn.close()
                    return self._send_json({"ok": False, "error": "未注册"}, 404)
                _is_local = _is_local_machine(token)
                # 休眠状态：客户端挂起前由系统休眠钩子上报 sleeping=true，恢复后上报 false。
                # 休眠期间不显示“离线”（只有真正关机/失联超时才算离线）。
                if isinstance(d.get("sleeping"), bool):
                    if d["sleeping"]:
                        conn.execute("UPDATE machines SET sleeping=1, sleep_at=?, status='sleeping' WHERE token=?",
                                     (time.time(), token))
                    else:
                        conn.execute("UPDATE machines SET sleeping=0, sleep_at=0 WHERE token=?",
                                     (token,))
                    row = dict(row)
                    row["sleeping"] = 1 if d["sleeping"] else 0
                # 心跳刷新 IP：只有解析出可用地址时才写。
                # 否则（例如客户端这次没报上、或报了非法字符串）会把已经登记好的
                # 局域网 IP 覆盖成回环，列表里又变成一片 127.0.0.1。
                new_ip = _resolve_ip(req.ip, d.get("ip", ""))
                if _usable_lan_ip(new_ip):
                    conn.execute("UPDATE machines SET status=CASE WHEN sleeping=1 THEN 'sleeping' ELSE 'online' END, last_seen=?, ip=? WHERE token=?",
                                 (time.time(), new_ip, token))
                else:
                    conn.execute("UPDATE machines SET status=CASE WHEN sleeping=1 THEN 'sleeping' ELSE 'online' END, last_seen=? WHERE token=?",
                                 (time.time(), token))
                # 冻结状态以学生机本地实际状态为准：客户端心跳上报 frozen，
                # 不再由指令入队时就直接改（否则建还原点失败/密码不对时列表也会误显示已冻结）
                if isinstance(d.get("frozen"), bool):
                    conn.execute("UPDATE machines SET frozen=? WHERE token=?",
                                 (1 if d["frozen"] else 0, token))
                    row = dict(row)
                    row["frozen"] = 1 if d["frozen"] else 0
                # 客户端版本（旧版客户端不上报，保持原值不覆盖）
                _cv = str(d.get("client_ver") or "").strip()[:32]
                if _cv and re.fullmatch(r"[0-9A-Za-z._+-]+", _cv):
                    conn.execute("UPDATE machines SET client_ver=? WHERE token=?",
                                 (_cv, token))
                # 旧 pending 指令过期作废：学生机离线很久后上线，不应被几小时前的
                # 锁屏/禁用键鼠/关机命中（现场：管理端关掉后学生机键鼠被永久锁死）。
                # 键鼠锁定/锁屏类更严：超过 CMD_LOCK_MAX_AGE 秒就作废——键鼠控制
                # 必须由教师“当前”发起，休眠/重启后绝不自动补执行。
                _now = time.time()
                conn.execute(
                    "UPDATE commands SET status='failed', result=?, finished_at=? "
                    "WHERE token=? AND status='pending' AND created_at < ?",
                    ("已过期（离线超过 1 小时未执行）", _now, token,
                     _now - CMD_PENDING_MAX_AGE))
                if _is_local:
                    # 管理端所在电脑上装的客户端与学生端互斥：不接收任何控制指令
                    conn.execute(
                        "UPDATE commands SET status='failed', result=?, finished_at=? "
                        "WHERE token=? AND status='pending'",
                        (LOCAL_GUARD_TIP, _now, token))
                else:
                    _pend = conn.execute(
                        "SELECT id,action,payload,created_at FROM commands "
                        "WHERE token=? AND status='pending'", (token,)).fetchall()
                    for _c in _pend:
                        if (time.time() - float(_c["created_at"] or 0) > CMD_LOCK_MAX_AGE
                                and _command_locks_input(_c["action"], _c["payload"])):
                            conn.execute(
                                "UPDATE commands SET status='failed', result=?, finished_at=? "
                                "WHERE id=?", (LOCK_CMD_TIP, _now, _c["id"]))
                # 资源用量（旧版客户端不上报这些字段，缺省则跳过）
                usage = {}
                for _k in ("mem_used_mb", "mem_total_mb", "mem_pct",
                           "disk_used_gb", "disk_total_gb", "disk_pct",
                           "net_kbps", "net_mbps"):
                    if _k in d and d[_k] is not None:
                        try:
                            _v = float(d[_k])
                            if _v == _v and 0 <= _v <= 1e9:
                                usage[_k] = _v
                        except Exception:
                            pass
                if usage:
                    conn.execute("UPDATE machines SET %s WHERE token=?" % ", ".join(
                        "%s=?" % k for k in usage), list(usage.values()) + [token])
                if _is_local:
                    cmds = []
                else:
                    cmds = conn.execute(
                        "SELECT id,action,payload,created_at FROM commands WHERE token=? AND status='pending' ORDER BY id",
                        (token,),
                    ).fetchall()
                conn.commit()
                conn.close()
            out = {
                "ok": True,
                "frozen": bool(row["frozen"]),
                "locked": bool(row["locked"]),
                "usb_blocked": bool(row["usb_blocked"]),
                "sleeping": bool(row["sleeping"]),
                "local": bool(_is_local),
                "broadcast": _bcast_on_for(token, row["room"]),
                "commands": [{"id": c["id"], "action": c["action"],
                              "payload": json.loads(c["payload"] or "{}"),
                              "created_at": c["created_at"]} for c in cmds],
            }
            # 签名正确的心跳顺带下发当前管理员口令哈希：老师改过密码后，
            # 在线学生机最多 5 秒就能同步新的解冻/还原口令，不用重新配置。
            sig = req.headers.get("x-sig", "")
            ts = req.headers.get("x-ts", "0")
            if sig and verify_client(_get_setting("client_secret"), token, ts, req.body, sig):
                out["auth_hash"] = _get_setting("admin_pw")
            return self._send_json(out)

        if path == "/api/offline" and method == "POST":
            # 学生机正常关机/重启前主动来报：真正关机才算离线（休眠走 sleeping 标记）。
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            token = safe_name(str(d.get("token") or ""))
            if not token:
                return self._send_json({"ok": False, "error": "缺少 token"}, 400)
            with _lock:
                conn = db()
                row = conn.execute("SELECT 1 FROM machines WHERE token=?", (token,)).fetchone()
                if row is None:
                    conn.close()
                    return self._send_json({"ok": False, "error": "未注册"}, 404)
                conn.execute(
                    "UPDATE machines SET status='offline', sleeping=0, last_seen=0, offline_at=? "
                    "WHERE token=?", (time.time(), token))
                conn.commit()
                conn.close()
            return self._send_json({"ok": True})

        if path == "/api/report" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            sig = req.headers.get("x-sig", "")
            ts = req.headers.get("x-ts", "0")
            if sig and not verify_client(_get_setting("client_secret"), d.get("token", ""), ts, req.body, sig):
                with _lock:
                    conn = db()
                    conn.execute("UPDATE machines SET last_sig_fail=? WHERE token=?", (time.time(), d.get("token", "")))
                    conn.commit()
                    conn.close()
                _audit(req.ip, "上报签名失败", f"token={str(d.get('token', ''))[:8]}", "warn")
                return self._send_json({"ok": False, "error": "签名校验失败"}, 403)
            cmd_id = d.get("id") or d.get("cmd_id")
            with _lock:
                conn = db()
                if cmd_id:
                    conn.execute(
                        "UPDATE commands SET status=?, result=?, finished_at=? WHERE id=?",
                        (clean_text(d.get("status", "done"), 20), clean_text(d.get("result", ""), 500), time.time(), cmd_id),
                    )
                conn.commit()
                conn.close()
            _log(f"命令#{cmd_id} {d.get('status', 'done')}: {d.get('result', '')}")
            return self._send_json({"ok": True})

        if path == "/api/set_password" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            if not verify_hash(d.get("old", ""), _get_setting("admin_pw")):
                _audit(req.ip, "改密失败", "原密码错误", "warn")
                return self._send_json({"ok": False, "error": "原密码错误"})
            ok, msg = password_strength(d.get("new", ""))
            if not ok:
                return self._send_json({"ok": False, "error": msg})
            _set_setting("admin_pw", make_hash(d["new"]))
            _set_setting("pw_initial", "0")
            SESSIONS.revoke(req.state["token"])
            _audit(req.ip, "管理员密码已修改", "")
            _log("管理员密码已修改")
            return self._send_json({"ok": True})

        if path == "/api/client_secret" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            return self._send_json({"secret": _get_setting("client_secret")})

        if path == "/api/client_secret/reset" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            secret = new_key(24)
            _set_setting("client_secret", secret)
            _audit(req.ip, "重置客户端安装密钥", "", "warn")
            return self._send_json({"ok": True, "secret": secret})

        # 客户端部署信息：管理端地址、自动接入开关（供「客户端部署」界面展示）
        if path == "/api/net_info" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            port = _SERVER_PORT[0]
            ifaces = _net_ifaces()
            ips = [d["ip"] for d in ifaces]
            primary = ips[0] if ips else _lan_ip()
            return self._send_json({
                "ok": True, "lan_ip": primary, "port": port,
                "ifaces": ifaces, "ips": ips,
                "usable": bool(ips),
                "discover_port": DISCOVER_PORT, "auto_install": _auto_install_on(),
                "room_default": _get_setting("default_room", "机房1"),
                "url": "http://%s:%d" % (primary, port),
                "urls": ["http://%s:%d" % (ip, port) for ip in (ips or [primary])],
            })

        if path == "/api/auto_install" and method == "POST":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            on = bool(d.get("on"))
            _set_setting("auto_install", "1" if on else "0")
            if d.get("room_default"):
                _set_setting("default_room", clean_text(d["room_default"], 40))
            _audit(req.ip, "客户端自动接入" + ("开启" if on else "关闭"), "", "warn")
            _log(f"客户端自动接入：{'开启' if on else '关闭'}")
            return self._send_json({"ok": True, "auto_install": on})

        if path == "/api/student_msg_switch" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            on = bool(d.get("on", True))
            _set_setting("student_msg_enabled", "1" if on else "0")
            _log("学生消息：" + ("允许" if on else "已禁止"))
            return self._send_json({"ok": True, "msg_enabled": on})

        if path == "/api/url_library" and method == "GET":
            # 教师端「批量打开网页」收藏的网址列表（可保存很多条）
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            try:
                items = json.loads(_get_setting("url_library", "[]"))
            except Exception:
                items = []
            clean, _err = _normalize_url_items(items)
            return self._send_json({"ok": True, "items": clean or []})

        if path == "/api/url_library" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            clean, why = _normalize_url_items(d.get("items") if isinstance(d, dict) else None)
            if clean is None:
                return self._send_json({"ok": False, "error": why}, 400)
            _set_setting("url_library", json.dumps(clean, ensure_ascii=False))
            _log("网页收藏列表已保存：%d 条" % len(clean))
            return self._send_json({"ok": True, "count": len(clean), "items": clean})

        if path == "/api/machines" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("SELECT * FROM machines ORDER BY room, hostname").fetchall()
            conn.close()
            now = time.time()
            out = []
            _local_ips = _local_ip_set() if _local_guard_enabled() else set()
            for row in rows:
                item = dict(row)
                recent = (now - float(item.get("last_seen") or 0)) < 20
                sleeping = bool(item.get("sleeping"))
                # 只有真正关机/失联超时才 offline；休眠中单独显示“休眠中”（可远程唤醒）
                item["online"] = 0 if sleeping else (1 if recent else 0)
                item["sleeping"] = 1 if sleeping else 0
                item["state"] = "sleeping" if sleeping else ("online" if recent else "offline")
                # 装在管理端本机上的客户端（教师机为验证装的）→ 界面标"本机"，
                # 且不会出现在广播接收 / 实时监控采集里
                item["local"] = 1 if (_local_ips and str(item.get("ip") or "") in _local_ips) else 0
                # 回环/空 IP 说明这台机器没报上局域网地址（同机自测、或是验证脚本
                # 留下的记录），前端据此标灰提示，免得老师以为网络出问题
                ipv = str(item.get("ip") or "")
                item["ip_loopback"] = 0 if _usable_lan_ip(ipv) else 1
                out.append(item)
            return self._send_json(out)

        if path == "/api/interact_reply" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            tk = str(d.get("token") or "")
            with _lock:
                conn = db()
                known = conn.execute("SELECT 1 FROM machines WHERE token=?", (tk,)).fetchone()
                conn.close()
                if not known:
                    return self._send_json({"ok": False, "error": "机器未注册"}, 403)
                cur = _INTERACT.get("kind")
                if not cur:
                    return self._send_json({"ok": False, "error": "当前没有进行中的互动"}, 400)
                if str(d.get("kind") or "") != cur:
                    return self._send_json({"ok": False, "error": "互动已结束"}, 400)
                if tk not in _INTERACT["replies"]:      # 抢答只看第一次
                    _INTERACT["replies"][tk] = {
                        "answer": str(d.get("answer") or "")[:120],
                        "ts": time.time(),
                        "seq": len(_INTERACT["replies"]) + 1,
                    }
            return self._send_json({"ok": True})

        if path == "/api/interact_state" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            with _lock:
                snap = {"kind": _INTERACT["kind"], "title": _INTERACT["title"],
                        "options": list(_INTERACT["options"]),
                        "seconds": _INTERACT["seconds"],
                        "started": _INTERACT["started"],
                        "mode": _INTERACT.get("mode", ""),
                        "answer": _INTERACT.get("answer", ""),
                        "replies": dict(_INTERACT["replies"])}
                conn = db()
                names = {r["token"]: r["hostname"]
                         for r in conn.execute("SELECT token,hostname FROM machines")}
                conn.close()
            out = [{"token": tk, "hostname": names.get(tk, tk[:8]),
                    "answer": r["answer"], "ts": r["ts"], "seq": r["seq"]}
                   for tk, r in snap["replies"].items()]
            out.sort(key=lambda x: x["seq"])
            snap["replies"] = out
            snap["ok"] = True
            return self._send_json(snap)

        # ---------- 学生端浮动工具栏：举手 / 留言 ----------
        if path == "/api/handup" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            tk = str(d.get("token") or "")
            with _lock:
                conn = db()
                row = conn.execute("SELECT hostname FROM machines WHERE token=?", (tk,)).fetchone()
                conn.close()
                if not row:
                    return self._send_json({"ok": False, "error": "机器未注册"}, 403)
                _HANDUP[tk] = {"ts": time.time()}
                hname = row["hostname"]
            _log(f"举手: {hname}")
            return self._send_json({"ok": True})

        if path == "/api/handups" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            with _lock:
                conn = db()
                names = {r["token"]: r["hostname"]
                         for r in conn.execute("SELECT token,hostname FROM machines")}
                conn.close()
                items = [{"token": tk, "hostname": names.get(tk, tk[:8]), "ts": v["ts"]}
                         for tk, v in _HANDUP.items()]
            items.sort(key=lambda x: x["ts"])
            return self._send_json({"ok": True, "items": items})

        if path == "/api/handup_clear" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            tk = str(d.get("token") or "")
            with _lock:
                if tk:
                    _HANDUP.pop(tk, None)
                else:
                    _HANDUP.clear()
            return self._send_json({"ok": True})

        if path == "/api/student_msg" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            tk = str(d.get("token") or "")
            text = clean_text(d.get("text", ""), 300).strip()
            if not text:
                return self._send_json({"ok": False, "error": "内容不能为空"}, 400)
            with _lock:
                conn = db()
                row = conn.execute("SELECT hostname FROM machines WHERE token=?", (tk,)).fetchone()
                conn.close()
                if not row:
                    return self._send_json({"ok": False, "error": "机器未注册"}, 403)
                _STU_MSGS.append({"ts": time.time(), "token": tk,
                                  "hostname": row["hostname"], "text": text})
                if len(_STU_MSGS) > 300:
                    del _STU_MSGS[:len(_STU_MSGS) - 300]
            _log(f"学生留言: {row['hostname']} — {text[:40]}")
            return self._send_json({"ok": True})

        if path == "/api/student_msgs" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            try:
                since = float(req.query.get("since", "0") or 0)
            except ValueError:
                since = 0.0
            with _lock:
                items = [dict(m) for m in _STU_MSGS if m["ts"] > since]
            return self._send_json({"ok": True, "items": items})

        # ---------- 答题卡 / 考试 ----------
        if path == "/api/paper_save" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            paper = d.get("paper") or {}
            pid = str(paper.get("id") or "").strip() or uuid.uuid4().hex[:8]
            qs = []
            for i, q in enumerate(paper.get("questions") or [], 1):
                if not isinstance(q, dict):
                    continue
                qs.append({
                    "no": i,
                    "type": str(q.get("type") or "choice")[:10],
                    "title": str(q.get("title") or "")[:300],
                    "options": [str(x)[:100] for x in (q.get("options") or [])][:8],
                    "answer": str(q.get("answer") or "")[:100],
                    "score": int(q.get("score") or 5),
                })
            if not qs:
                return self._send_json({"ok": False, "error": "试卷至少要有一道题"}, 400)
            with _lock:
                _PAPERS[pid] = {"id": pid, "title": str(paper.get("title") or "试卷")[:80],
                                "questions": qs, "saved": time.time()}
                _save_papers()
            _audit(req.ip, "保存答题卡", "%s（%d 题）" % (_PAPERS[pid]["title"], len(qs)))
            return self._send_json({"ok": True, "id": pid})

        if path == "/api/paper_list" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            with _lock:
                out = [{"id": k, "title": v.get("title"),
                        "count": len(v.get("questions") or []),
                        "saved": v.get("saved", 0)} for k, v in _PAPERS.items()]
            out.sort(key=lambda x: -x["saved"])
            return self._send_json({"ok": True, "papers": out})

        if path == "/api/paper_get" and method == "GET":
            pid = req.query.get("id", "")
            with _lock:
                pper = _PAPERS.get(pid)
            if not pper:
                return self._send_json({"ok": False, "error": "试卷不存在"}, 404)
            # 学生端拿不到标准答案
            safe = {"id": pper["id"], "title": pper["title"],
                    "questions": [{"no": q["no"], "type": q["type"], "title": q["title"],
                                   "options": q["options"], "score": q["score"]}
                                  for q in pper["questions"]]}
            return self._send_json({"ok": True, "paper": safe})

        if path == "/api/exam_start" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            pid = str(d.get("paper_id") or "")
            with _lock:
                pper = _PAPERS.get(pid)
                if not pper:
                    return self._send_json({"ok": False, "error": "试卷不存在"}, 404)
                _EXAM.update({"paper": pid, "title": pper["title"],
                              "started": time.time(),
                              "seconds": int(d.get("seconds") or 600),
                              "answers": {}})
            _audit(req.ip, "开始考试", "%s（%d 题）" % (pper["title"], len(pper["questions"])))
            return self._send_json({"ok": True})

        if path == "/api/exam_submit" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            tk = str(d.get("token") or "")
            with _lock:
                conn = db()
                known = conn.execute("SELECT hostname FROM machines WHERE token=?", (tk,)).fetchone()
                conn.close()
                if not known:
                    return self._send_json({"ok": False, "error": "机器未注册"}, 403)
                if not _EXAM.get("paper"):
                    return self._send_json({"ok": False, "error": "当前没有进行中的考试"}, 400)
                ans = d.get("answers") or []
                _EXAM["answers"][tk] = {"answers": ans, "ts": time.time()}
                hname = known["hostname"]
            return self._send_json({"ok": True, "hostname": hname})

        if path == "/api/exam_result" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            with _lock:
                pper = _PAPERS.get(_EXAM.get("paper") or "")
                snap = {"paper": _EXAM.get("paper"), "title": _EXAM.get("title"),
                        "started": _EXAM.get("started"), "seconds": _EXAM.get("seconds"),
                        "answers": dict(_EXAM.get("answers") or {})}
                conn = db()
                names = {r["token"]: r["hostname"]
                         for r in conn.execute("SELECT token,hostname FROM machines")}
                conn.close()
            rows = []
            total = sum(q.get("score", 5) for q in (pper or {}).get("questions", [])) if pper else 0
            for tk, r in snap["answers"].items():
                score, detail = _grade(pper, r.get("answers") or [])
                rows.append({"token": tk, "hostname": names.get(tk, tk[:8]),
                             "score": score, "total": total,
                             "submit": r.get("ts", 0),
                             "detail": detail})
            rows.sort(key=lambda x: -x["score"])
            # 题目清单一起返回：管理端要用它画"逐题正确率"，否则只能看到一堆对错符号
            qs = [{"no": q.get("no"), "type": q.get("type"), "title": q.get("title"),
                   "score": q.get("score")}
                  for q in (pper or {}).get("questions", [])]
            return self._send_json({"ok": True, "paper": snap["paper"], "title": snap["title"],
                                    "count": len(rows), "total": total, "rows": rows,
                                    "started": snap["started"], "seconds": snap["seconds"],
                                    "questions": qs})

        if path == "/api/exam_stop" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            with _lock:
                title = _EXAM.get("title") or ""
                _EXAM.update({"paper": "", "title": "", "answers": {}, "started": 0})
            if title:
                _audit(req.ip, "结束考试", title)
            return self._send_json({"ok": True, "title": title})

        # ---------- 共享白板 ----------
        if path == "/api/board_push" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            with _lock:
                id_pos = _BOARD.setdefault("id_pos", {})
                if d.get("clear"):
                    _BOARD["strokes"] = []
                    _BOARD["id_pos"] = {}
                    _BOARD["cleared_at"] = time.time()
                    _BOARD["seq"] += 1
                    _BOARD["hist"] = [{"seq": _BOARD["seq"], "clear": True, "items": []}]
                    return self._send_json({"ok": True, "seq": _BOARD["seq"]})
                strokes = d.get("strokes") or []
                if len(_BOARD["strokes"]) > 4000:
                    _BOARD["strokes"] = _BOARD["strokes"][-3000:]
                    _BOARD["id_pos"] = {x.get("id"): i for i, x in
                                        enumerate(_BOARD["strokes"]) if x.get("id")}
                    id_pos = _BOARD["id_pos"]
                    # 裁剪过旧笔迹：客户端手里的增量基线已失效，gen+1 让其整份重拉
                    _BOARD["gen"] = int(_BOARD.get("gen", 1)) + 1
                    _BOARD["hist"] = []
                changed = []
                for st in strokes:
                    if isinstance(st, dict) and st.get("pts"):
                        # n=True 表示坐标是 0~1 的比例：师生分辨率不同也能对得上位置
                        norm = bool(st.get("n"))
                        raw = st["pts"][:3000]
                        if norm:
                            pts = [[round(float(x), 4), round(float(y), 4)]
                                   for x, y in raw]
                        else:
                            pts = [[int(x), int(y)] for x, y in raw]
                        # 以前 pts[:400] 直接砍掉尾巴 → 长笔画学生端少一截；
                        # 改为等距抽稀到 ≤600 点（保留首尾），笔画完整不变形。
                        if len(pts) > 600:
                            step = (len(pts) - 1) / 599.0
                            pts = [pts[int(round(i * step))] for i in range(600)]
                        item = {
                            "c": str(st.get("c") or "#D93A3A")[:9],
                            "w": int(st.get("w") or 3),
                            "pts": pts,
                        }
                        if norm:
                            item["n"] = 1
                        if st.get("a"):
                            item["a"] = str(st.get("a"))[:8]   # 作者（学生 token 前缀）
                        for k, lim in (("tool", 16), ("text", 200)):
                            if st.get(k):
                                item[k] = str(st[k])[:lim]
                        if st.get("fs"):
                            try:
                                item["fs"] = int(st["fs"])
                            except Exception:
                                pass
                        sid = str(st.get("id") or "")[:48]
                        if sid:
                            # 带 id 的笔迹：同一条正在画的笔画每 0.3 秒推一次完整快照，
                            # 按 id 覆盖原位置（保持画出顺序），不再每次追加出一堆半截重复笔画。
                            item["id"] = sid
                            k = id_pos.get(sid)
                            if k is not None and 0 <= k < len(_BOARD["strokes"]) \
                                    and _BOARD["strokes"][k].get("id") == sid:
                                old = _BOARD["strokes"][k]
                                if old.get("a") and not item.get("a"):
                                    item["a"] = old["a"]
                                _BOARD["strokes"][k] = item
                            else:
                                _BOARD["strokes"].append(item)
                                id_pos[sid] = len(_BOARD["strokes"]) - 1
                        else:
                            _BOARD["strokes"].append(item)
                        changed.append(item)
                _BOARD["seq"] += 1
                _board_record({"seq": _BOARD["seq"], "clear": False, "items": changed})
                return self._send_json({"ok": True, "seq": _BOARD["seq"]})

        if path == "/api/board_stroke" and method == "POST":
            # 学生端共享白板改为只读（只有老师能写）。旧版客户端仍可能上报笔迹，
            # 这里直接忽略：不写入、不广播，避免学生涂鸦出现在老师和其他学生机上。
            with _lock:
                seq = _BOARD["seq"]
            return self._send_json({"ok": True, "added": 0, "seq": seq, "readonly": True})

        if path == "/api/board_active" and method == "POST":
            # 教师端开始/结束共享白板：学生端白板轮询到 active=false 会自动退出
            # （兜底 board_hide 指令丢失/旧指令没执行的情况，学生窗口不再退不出）
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            on = bool(d.get("on", True))
            with _lock:
                _BOARD["active"] = on
                _BOARD["active_at"] = time.time()
                # 状态变化也推进 seq，让正在长轮询的学生端立刻返回（及时关闭/打开白板）
                _BOARD["seq"] += 1
                _board_record({"seq": _BOARD["seq"], "clear": False, "items": []})
            return self._send_json({"ok": True, "active": on})

        if path == "/api/board_get" and method == "GET":
            q = req.query
            # 旧客户端/旧自检：不带 since → 与原来完全一致的整份返回
            has_since = "since" in q
            since = None
            if has_since:
                try:
                    since = int(q.get("since", "-1"))
                except Exception:
                    since = None
            if since is None:
                with _lock:
                    return self._send_json({"ok": True, "seq": _BOARD["seq"],
                                            "cleared_at": _BOARD["cleared_at"],
                                            "active": _BOARD.get("active"),
                                            "strokes": _BOARD["strokes"]})
            # 新客户端（3.1.114+）：带 since/gen/wait 长轮询，只回增量笔迹，延迟约一个推送周期
            try:
                wait = float(q.get("wait", "0") or 0)
            except Exception:
                wait = 0.0
            wait = max(0.0, min(3.0, wait))
            try:
                cgen = int(q.get("gen", "-1"))
            except Exception:
                cgen = -1
            deadline = time.time() + wait

            def _full():
                return {"ok": True, "seq": _BOARD["seq"], "gen": _BOARD.get("gen", 1),
                        "full": True, "cleared_at": _BOARD["cleared_at"],
                        "active": _BOARD.get("active"), "strokes": _BOARD["strokes"]}

            while True:
                payload = None
                with _lock:
                    cur = _BOARD["seq"]
                    gen = _BOARD.get("gen", 1)
                    if cgen != gen or since < 0 or since > cur:
                        payload = _full()
                    elif since == cur:
                        if wait <= 0 or time.time() >= deadline:
                            payload = {"ok": True, "seq": cur, "gen": gen, "same": True,
                                       "cleared_at": _BOARD["cleared_at"],
                                       "active": _BOARD.get("active")}
                    else:
                        hist = _BOARD.get("hist") or []
                        oldest = hist[0]["seq"] if hist else (cur + 1)
                        if since < oldest - 1 or not hist:
                            payload = _full()
                        else:
                            ups = [h for h in hist if h["seq"] > since]
                            if not ups:
                                payload = _full()
                            else:
                                payload = {"ok": True, "seq": cur, "gen": gen, "full": False,
                                           "cleared_at": _BOARD["cleared_at"],
                                           "active": _BOARD.get("active"),
                                           "updates": [{"seq": h["seq"],
                                                        "clear": bool(h.get("clear")),
                                                        "items": h.get("items") or []}
                                                       for h in ups]}
                if payload is not None:
                    return self._send_json(payload)
                time.sleep(0.02)

        if path == "/api/groups" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            groups = d.get("groups") or []
            if not isinstance(groups, list):
                return self._send_json({"ok": False, "error": "groups 必须是列表"}, 400)
            # 新格式：[{"name": "姓名", "tokens": [...]}, ...]
            # 旧格式（分组讨论均分）：[[token, ...], ...] 也兼容，自动补“第 N 组”
            clean = []
            for i, g in enumerate(groups[:50]):
                if isinstance(g, dict):
                    nm = clean_text(g.get("name") or "", 30) or ("第 %d 组" % (i + 1))
                    tk = [str(t) for t in (g.get("tokens") or []) if t][:200]
                elif isinstance(g, list):
                    nm = "第 %d 组" % (i + 1)
                    tk = [str(t) for t in g if t][:200]
                else:
                    continue
                clean.append({"name": nm, "tokens": tk})
            with _lock:
                _GROUPS[:] = clean
                _save_groups()
            total = sum(len(g.get("tokens") or []) for g in _GROUPS)
            _audit(req.ip, "设置分组", "%d 组，共 %d 台" % (len(_GROUPS), total))
            return self._send_json({"ok": True, "groups": len(_GROUPS), "machines": total})

        if path == "/api/groups" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            with _lock:
                conn = db()
                names = {r["token"]: r["hostname"]
                         for r in conn.execute("SELECT token,hostname FROM machines")}
                conn.close()
                out = [{"index": i + 1,
                        "name": g.get("name") or ("第 %d 组" % (i + 1)),
                        "tokens": list(g.get("tokens") or []),
                        "hostnames": [names.get(t, t[:8])
                                      for t in (g.get("tokens") or [])]}
                       for i, g in enumerate(_GROUPS)]
            return self._send_json({"ok": True, "groups": out})

        if path == "/api/machine_import" and method == "POST":
            # 名单导入：按主机名批量写功能室与备注
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            rows = d.get("rows") or []
            if not isinstance(rows, list):
                return self._send_json({"ok": False, "error": "rows 必须是列表"}, 400)
            hit, miss = 0, []
            with _lock:
                conn = db()
                for r in rows[:3000]:
                    if not isinstance(r, dict):
                        continue
                    h = safe_name(r.get("hostname") or "")
                    if not h:
                        continue
                    room = clean_text(r.get("room") or "", 40)
                    note = clean_text(r.get("note") or "", 120)
                    cur = conn.execute(
                        "UPDATE machines SET room=COALESCE(NULLIF(?,''),room), "
                        "note=COALESCE(NULLIF(?,''),note) WHERE hostname=?",
                        (room, note, h))
                    if cur.rowcount:
                        hit += 1
                    else:
                        miss.append(h)
                conn.commit()
                conn.close()
            _audit(req.ip, "导入名单", "更新 %d 台，未匹配 %d 台" % (hit, len(miss)))
            return self._send_json({"ok": True, "updated": hit, "missing": miss[:80]})

        if path == "/api/machine_update" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            tk = str(d.get("token") or "")
            if not tk:
                return self._send_json({"ok": False, "error": "缺少 token"}, 400)
            room = clean_text(d.get("room") or "", 40)
            note = clean_text(d.get("note") or "", 120)
            with _lock:
                conn = db()
                cur = conn.execute(
                    "UPDATE machines SET room=COALESCE(NULLIF(?,''),room), "
                    "note=COALESCE(NULLIF(?,''),note) WHERE token=?",
                    (room, note, tk))
                conn.commit()
                conn.close()
            if not cur.rowcount:
                return self._send_json({"ok": False, "error": "机器不存在"}, 404)
            return self._send_json({"ok": True})

        if path == "/api/machine_del" and method == "POST":
            # 清理机器记录：谨慎操作。在线/休眠/管理端本机一律不动；
            # 学生机只是关机或重启也会处于“离线”，误删会让它脱离管理
            # （备注/分组丢失，要等下次开机重新注册才回来）。
            # 因此 all_offline 默认只清理离线超过 7 天的旧记录；
            # 明确传 tokens 时也要遵守 min_offline_seconds（默认 0，但仍跳过在线/休眠）。
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            now = time.time()
            offline_before = now - 20
            want = set(d.get("tokens") or [])
            all_offline = bool(d.get("all_offline"))
            try:
                if "min_offline_seconds" in d and d.get("min_offline_seconds") is not None:
                    min_age = max(0.0, float(d.get("min_offline_seconds")))
                else:
                    min_age = (7 * 86400.0) if (all_offline and not want) else 0.0
            except Exception:
                min_age = (7 * 86400.0) if (all_offline and not want) else 0.0
            with _lock:
                conn = db()
                rows = conn.execute(
                    "SELECT token,hostname,ip,last_seen,offline_at,sleeping FROM machines").fetchall()
                drop = []
                skipped_online = skipped_sleeping = skipped_recent = skipped_local = 0
                for row in rows:
                    tk = row["token"]
                    if not all_offline and tk not in want:
                        continue
                    if float(row["last_seen"] or 0) >= offline_before:
                        skipped_online += 1
                        continue                       # 在线，跳过
                    if int(row["sleeping"] or 0):
                        skipped_sleeping += 1
                        continue                       # 休眠中不算离线，保留记录
                    if _is_local_machine(tk):
                        skipped_local += 1
                        continue                       # 管理端本机记录保留
                    if min_age > 0:
                        ts = float(row["last_seen"] or 0) or float(row["offline_at"] or 0)
                        if ts <= 0 or (now - ts) < min_age:
                            skipped_recent += 1
                            continue                   # 离线时间不够长（可能是刚关机/重启）
                    drop.append(tk)
                for tk in drop:
                    conn.execute("DELETE FROM machines WHERE token=?", (tk,))
                    conn.execute("DELETE FROM commands WHERE token=?", (tk,))
                conn.commit()
                conn.close()
            if drop:
                _audit(req.ip, "清理机器记录",
                       f"删除 {len(drop)} 台离线机器（保留: 在线{skipped_online}/休眠{skipped_sleeping}/近期{skipped_recent}）")
                _log(f"清理机器记录: 删除 {len(drop)} 台")
            return self._send_json({"ok": True, "deleted": len(drop),
                                    "skipped_online": skipped_online,
                                    "skipped_sleeping": skipped_sleeping,
                                    "skipped_recent": skipped_recent,
                                    "skipped_local": skipped_local})

        if path == "/api/enqueue" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            action = d.get("action", "")
            if action == "interact":
                # 教师发起新的互动：清空上一轮结果，记录题目与时限
                try:
                    pl = d.get("payload") or {}
                    if isinstance(pl, str):
                        pl = json.loads(pl or "{}")
                except Exception:
                    pl = {}
                with _lock:
                    _INTERACT.update({
                        "kind": str(pl.get("kind") or "signin"),
                        "title": str(pl.get("title") or "")[:200],
                        "options": [str(x)[:60] for x in (pl.get("options") or [])][:8],
                        "seconds": int(pl.get("seconds") or 60),
                        "started": time.time(),
                        "replies": {},
                        "mode": str(pl.get("mode") or "")[:20],
                        "answer": str(pl.get("answer") or "")[:120],
                    })
            if action not in VALID_ACTIONS:
                _audit(req.ip, "非法命令被拒", str(action)[:50], "warn")
                return self._send_json({"ok": False, "error": "非法命令"}, 400)
            tokens_in = [t for t in d.get("tokens", []) if isinstance(t, str)][:500]
            # 管理端所在电脑上的客户端与学生端互斥：绝不能对本机下发控制指令
            # （否则「禁用键鼠/键鼠同步/关机」会把教师机自己锁死/关掉）。
            tokens = [t for t in tokens_in if not _is_local_machine(t)]
            skipped_local = len(tokens_in) - len(tokens)
            if tokens_in and not tokens:
                _audit(req.ip, "拒绝控制管理端本机", str(action)[:40], "warn")
                return self._send_json({
                    "ok": False,
                    "error": "管理端本机与学生端互斥：不能对管理端所在电脑下发学生端控制指令",
                    "skipped_local": skipped_local,
                }, 409)
            payload = json.dumps(d.get("payload", {}), ensure_ascii=False)
            if len(payload) > 10000:
                return self._send_json({"ok": False, "error": "参数过大"}, 400)
            ids = []
            with _lock:
                conn = db()
                for token in tokens:
                    cur = conn.execute(
                        "INSERT INTO commands(token,action,payload,created_at) VALUES(?,?,?,?)",
                        (token, action, payload, time.time()),
                    )
                    ids.append(cur.lastrowid)
                flag_map = {
                    # freeze/unfreeze 不在这里改：冻结状态由客户端心跳上报真实值
                    "lock_screen": ("locked", 1), "unlock_screen": ("locked", 0),
                    "usb_off": ("usb_blocked", 1), "usb_on": ("usb_blocked", 0),
                }
                if action in flag_map:
                    col, val = flag_map[action]
                    for token in tokens:
                        conn.execute(f"UPDATE machines SET {col}=? WHERE token=?", (val, token))
                conn.commit()
                conn.close()
            if action in ("unfreeze", "restore", "shutdown", "uninstall", "system_update", "net_off", "use_baseline", "reset_baseline"):
                _audit(req.ip, f"高危操作: {action}", f"{len(tokens)} 台机器", "warn")
            _log(f"下发 {action} → {len(tokens)} 台机器"
                 + ("（已忽略管理端本机 %d 台）" % skipped_local if skipped_local else ""))
            return self._send_json({"ok": True, "ids": ids,
                                    "skipped_local": skipped_local})

        if path == "/api/wake" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            tokens_in = [t for t in d.get("tokens", []) if isinstance(t, str)][:500]
            tokens = [t for t in tokens_in if not _is_local_machine(t)]
            skipped_local = len(tokens_in) - len(tokens)
            if tokens_in and not tokens:
                return self._send_json({
                    "ok": False,
                    "error": "管理端本机与学生端互斥：本机不需要也不能远程唤醒",
                    "skipped_local": skipped_local,
                }, 409)
            macs = [m for m in d.get("macs", []) if isinstance(m, str)][:500]
            ips = []
            if tokens:
                conn = db()
                for t in tokens:
                    row = conn.execute("SELECT mac, ip FROM machines WHERE token=?", (t,)).fetchone()
                    if row:
                        if row["mac"]:
                            macs.append(row["mac"])
                        if row["ip"]:
                            ips.append(row["ip"])
                conn.close()
            # MAC 去重、清洗、合法性校验（非法 MAC 不纳入唤醒总数）
            seen, clean_macs, skipped = set(), [], []
            for m in macs:
                mm = clean_text(m, 32).upper()
                if not mm or mm in seen:
                    continue
                seen.add(mm)
                if _wol_magic_packet(mm) is None:
                    skipped.append(f"{mm}: MAC 格式非法，已跳过")
                    continue
                clean_macs.append(mm)
            if not clean_macs:
                return self._send_json({"ok": False,
                                        "error": "所选机器没有有效 MAC 地址（请先让它们在线注册一次）"}, 400)
            sent, details = _send_wol(clean_macs, ips)
            details = skipped + details
            _audit(req.ip, "批量唤醒", f"{sent}/{len(clean_macs)} 台", "info")
            _log(f"批量开机: 广播 {sent}/{len(clean_macs)} 台")
            return self._send_json({"ok": sent > 0, "sent": sent,
                                    "total": len(clean_macs), "details": details,
                                    "skipped_local": skipped_local})

        if path == "/api/reports_recent" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            conn = db()
            rows = conn.execute("""
                SELECT token, result, status, MAX(id) FROM commands
                WHERE action=? AND status IN ('done','failed') GROUP BY token
            """, (str(d.get("action", ""))[:40],)).fetchall()
            conn.close()
            return self._send_json([{"token": r[0], "result": r[1], "status": r[2]} for r in rows])

        if path == "/api/logs" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("SELECT ts,msg FROM logs ORDER BY id DESC LIMIT 300").fetchall()
            conn.close()
            return self._send_json([{"ts": r["ts"], "msg": r["msg"]} for r in rows])

        if path == "/api/audit" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("SELECT ts,ip,event,detail,level FROM audit ORDER BY id DESC LIMIT 500").fetchall()
            conn.close()
            return self._send_json([dict(r) for r in rows])

        if path == "/api/packages" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("SELECT id,filename FROM packages ORDER BY id DESC").fetchall()
            conn.close()
            return self._send_json([{"id": r["id"], "filename": r["filename"]} for r in rows])

        if path == "/api/files" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("SELECT id,filename FROM files ORDER BY id DESC").fetchall()
            conn.close()
            return self._send_json([{"id": r["id"], "filename": r["filename"]} for r in rows])

        if path == "/api/upload_pkg" and method == "POST":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            name = safe_name(req.query.get("name", ""))
            if not name or not name.endswith(".deb"):
                _audit(req.ip, "上传被拒", f"非法文件名: {name}", "warn")
                return self._send_json({"ok": False, "error": "只允许上传 .deb 文件"}, 400)
            return self._save_upload(req, name, PKG_DIR, "上传软件包")

        if path == "/api/upload_file" and method == "POST":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            name = safe_name(req.query.get("name", ""))
            if not name:
                return self._send_json({"ok": False, "error": "非法文件名"}, 400)
            return self._save_upload(req, name, FILE_DIR, "上传分发文件")

        if path == "/api/download_pkg" and method == "GET":
            name = safe_name(req.query.get("name", ""))
            p = os.path.join(PKG_DIR, name)
            if not name or not os.path.isfile(p):
                return self._send_json({"ok": False, "error": "文件不存在"}, 404)
            return self._send_file(p, name)

        if path == "/api/download_file" and method == "GET":
            name = safe_name(req.query.get("name", ""))
            p = os.path.join(FILE_DIR, name)
            if not name or not os.path.isfile(p):
                return self._send_json({"ok": False, "error": "文件不存在"}, 404)
            return self._send_file(p, name)

        # ---- 学生机上交文件（收作业） ----
        if path == "/api/submit_upload" and method == "POST":
            # 用客户端 HMAC 签名校验身份，token 必须是已注册机器
            sig = req.headers.get("x-sig", "")
            ts = req.headers.get("x-ts", "0")
            token = safe_name(req.query.get("token", ""))
            if not sig or not verify_client(_get_setting("client_secret"), token, ts, req.body, sig):
                self._upload_progress_done(token)
                _audit(req.ip, "上交文件签名失败", f"token={token[:8]}", "warn")
                return self._send_json({"ok": False, "error": "签名校验失败"}, 403)
            with _lock:
                conn = db()
                m = conn.execute("SELECT hostname,room FROM machines WHERE token=?", (token,)).fetchone()
                conn.close()
            if not m:
                self._upload_progress_done(token)
                return self._send_json({"ok": False, "error": "未注册的机器"}, 403)
            if len(req.body) > MAX_UPLOAD:
                self._upload_progress_done(token)
                return self._send_json({"ok": False, "error": "文件超过 512MB 限制"}, 413)
            name = safe_name(req.query.get("name", ""))
            if not name or name in (".", ".."):
                self._upload_progress_done(token)
                return self._send_json({"ok": False, "error": "非法文件名"}, 400)
            host = safe_name(m["hostname"] or token[:12]) or token[:12]
            room = clean_text(m["room"] or "未分组", 40) or "未分组"
            # 按 房间/机器 隔离，避免不同学生同名作业互相覆盖
            subdir = os.path.join(SUBMIT_DIR, room, host)
            os.makedirs(subdir, exist_ok=True)
            dest = os.path.join(subdir, name)
            with open(dest, "wb") as f:
                f.write(req.body)
            with _lock:
                conn = db()
                conn.execute("INSERT INTO submissions(token,hostname,room,filename,path,uploaded_at,size) "
                             "VALUES(?,?,?,?,?,?,?)",
                             (token, host, room, name, dest, time.time(), len(req.body)))
                conn.commit()
                conn.close()
            self._upload_progress_done(token)
            _log(f"收到上交文件: {room}/{host}/{name} ({len(req.body)//1024}KB)")
            return self._send_json({"ok": True, "path": f"{room}/{host}/{name}"})

        if path == "/api/submit_progress" and method == "GET":
            # 老师端轮询：当前正在上传的文件与进度（按 token 去重，只留最新）
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            now = time.time()
            with _lock:
                stale = [k for k, v in UPLOAD_PROGRESS.items()
                         if now - float(v.get("updated") or 0) > UPLOAD_PROGRESS_TTL]
                for k in stale:
                    UPLOAD_PROGRESS.pop(k, None)
                snap = [dict(v) for v in UPLOAD_PROGRESS.values()]
            names = {}
            try:
                conn = db()
                for r in conn.execute("SELECT token,hostname,room FROM machines").fetchall():
                    names[r["token"]] = (r["hostname"], r["room"])
                conn.close()
            except Exception:
                pass
            out = []
            for v in snap:
                host, room = names.get(v.get("token"), ("", ""))
                total = int(v.get("total") or 0)
                done = int(v.get("done") or 0)
                out.append({
                    "token": v.get("token"),
                    "hostname": host or "未知机器",
                    "room": room or "",
                    "filename": v.get("filename") or "",
                    "done": done,
                    "total": total,
                    "percent": int(done * 100 / total) if total > 0 else 0,
                    "updated": v.get("updated") or 0,
                    "error": v.get("error") or "",
                })
            out.sort(key=lambda x: x.get("updated") or 0, reverse=True)
            return self._send_json(out)

        if path == "/api/submissions_latest" and method == "GET":
            # 轻量查询：老师端不在“文件提交视图”时也用它判断有没有新上传
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            row = conn.execute("SELECT COALESCE(MAX(id),0) AS max_id, COUNT(*) AS cnt "
                               "FROM submissions").fetchone()
            conn.close()
            return self._send_json({"max_id": int(row["max_id"] or 0),
                                    "count": int(row["cnt"] or 0)})

        if path == "/api/submissions" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("SELECT id,hostname,room,filename,uploaded_at,size,path FROM submissions "
                                "ORDER BY id DESC LIMIT 1000").fetchall()
            conn.close()
            return self._send_json([{"id": r["id"], "hostname": r["hostname"], "room": r["room"],
                                     "filename": r["filename"], "uploaded_at": r["uploaded_at"],
                                     "size": r["size"], "path": r["path"]} for r in rows])

        if path == "/api/submissions_dir" and method == "GET":
            # 教师端「打开学生提交文件夹」：返回服务端真实存放目录
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            try:
                os.makedirs(SUBMIT_DIR, exist_ok=True)
            except Exception:
                pass
            return self._send_json({"ok": True, "dir": SUBMIT_DIR})

        if path == "/api/download_submission" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            try:
                sid = int(req.query.get("id", "0"))
            except ValueError:
                sid = 0
            conn = db()
            row = conn.execute("SELECT path,filename FROM submissions WHERE id=?", (sid,)).fetchone()
            conn.close()
            if not row or not os.path.isfile(row["path"]):
                return self._send_json({"ok": False, "error": "文件不存在"}, 404)
            return self._send_file(row["path"], row["filename"])

        if path == "/api/submit_clear" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("SELECT path FROM submissions").fetchall()
            conn.execute("DELETE FROM submissions")
            conn.commit()
            conn.close()
            for r in rows:
                try:
                    os.remove(r["path"])
                except Exception:
                    pass
            _audit(req.ip, "清空上交文件", f"{len(rows)} 份", "info")
            return self._send_json({"ok": True, "deleted": len(rows)})

        if path == "/api/schedules" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("SELECT * FROM schedules ORDER BY time").fetchall()
            conn.close()
            return self._send_json([dict(r) for r in rows])

        if path == "/api/schedules" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            t = clean_text(d.get("time", ""), 5)
            if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", t):
                return self._send_json({"ok": False, "error": "时间格式应为 HH:MM"}, 400)
            if d.get("action") not in ("restore", "shutdown", "lock_screen"):
                return self._send_json({"ok": False, "error": "非法动作"}, 400)
            days = []
            for w in d.get("weekdays", []):
                try:
                    w = int(w)
                except Exception:
                    continue
                if 0 <= w <= 6:
                    days.append(str(w))
            with _lock:
                conn = db()
                conn.execute(
                    "INSERT INTO schedules(time,weekdays,room,action,enabled) VALUES(?,?,?,?,1)",
                    (t, ",".join(days), clean_text(d.get("room", "*"), 40), d["action"]),
                )
                conn.commit()
                conn.close()
            _audit(req.ip, "添加定时任务", f"{t} {d.get('room')} {d.get('action')}")
            return self._send_json({"ok": True})

        if path == "/api/schedules/delete" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            with _lock:
                conn = db()
                conn.execute("DELETE FROM schedules WHERE id=?", (d.get("id"),))
                conn.commit()
                conn.close()
            return self._send_json({"ok": True})

        if path == "/api/monitor" and method == "POST":
            token = safe_name(req.query.get("token", ""))
            if not token:
                return self._send_json({"ok": False, "error": "非法参数"}, 400)
            if len(req.body) > 5 * 1024 * 1024:
                return self._send_json({"ok": False, "error": "图片过大"}, 413)
            conn = db()
            known = conn.execute("SELECT 1 FROM machines WHERE token=?", (token,)).fetchone()
            conn.close()
            if not known:      # 只接受已注册机器的画面，避免任意人覆盖转播帧
                return self._send_json({"ok": False, "error": "机器未注册"}, 403)
            _mon_write(token, req.body)
            return self._send_json({"ok": True})

        if path == "/api/monitor" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            token = safe_name(req.query.get("token", ""))
            p = os.path.join(MON_DIR, f"{token}.jpg")
            if not token or not os.path.isfile(p):
                return self._send_json({"error": "暂无截图"}, 404)
            # 单台放大（实时画面）带 hd=1：通知学生机这几秒切到高清采集，
            # 否则 1000px 的窗口只能把 480 px 缩略图硬拉大，糊得看不清字。
            if req.query.get("hd") == "1":
                _MON_HD[token] = time.time()
            # 支持 If-Modified-Since：画面墙一秒刷一次，没新帧就直接 304，
            # 否则一间教室几十台会把同一张图反复下一遍。
            return self._send_file_cached(p, _mon_stamp(token))

        # ---- 实时监控画面墙 ----
        if path == "/api/monitor_flag" and method == "GET":
            token = safe_name(req.query.get("token", ""))
            if not token:
                return self._send_json({"ok": False, "error": "非法参数"}, 400)
            src_room = ""
            for room, tk in _live_sources().items():
                if tk == token:
                    src_room = room
                    break
            # 装在管理端本机上的客户端（教师机为验证装的那份）：不上墙、不采集，
            # 否则墙上会出现教师机自己看自己的"镜中镜"。
            if _is_local_machine(token):
                return self._send_json({
                    "ok": True, "live": False, "room": "", "on": False,
                    "hd": False, "broadcast": False, "local": True,
                    "interval": MON_INTERVAL,
                })
            # 老师在屏幕广播时，暂停该房间学生端上传缩略图：学生会把"正在全屏
            # 看广播的屏幕"再截回来上墙，墙上的画面与广播互相嵌套成无限镜像。
            room = ""
            try:
                conn = db()
                row = conn.execute("SELECT room FROM machines WHERE token=?", (token,)).fetchone()
                conn.close()
                room = (row["room"] if row else "") or ""
            except Exception:
                room = ""
            teacher_busy = False
            if not src_room:
                teacher_busy = _bcast_on_for(token, room)
            hd = (not src_room) and _mon_hd_active(token)
            interval = LIVE_INTERVAL if src_room else (MON_HD_INTERVAL if hd else MON_INTERVAL)
            return self._send_json({
                "ok": True,
                "live": bool(src_room), "room": src_room,
                "on": _monitor_on(),
                # 被转播的机器要看清操作细节：更高频率 + 客户端会自动提高分辨率
                "interval": interval,
                "hd": bool(hd),            # 单台放大查看 → 高清采集
                "broadcast": bool(teacher_busy),   # 老师正在屏幕广播 → 暂停上传
                "local": False,
                "hd_width": HD_MAX_WIDTH, "hd_quality": HD_QUALITY,
                "live_width": LIVE_MAX_WIDTH, "live_quality": LIVE_QUALITY,
            })

        if path == "/api/monitor_meta" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            ts = {}       # 秒级：兼容 3.1.3 及更早的管理端
            ts_ms = {}    # 毫秒级：画面墙用它判断有没有新帧，一屏几十台也不会漏帧
            try:
                for name in os.listdir(MON_DIR):
                    if not name.endswith(".jpg"):
                        continue
                    tk = name[:-4]
                    try:
                        ms = _mon_stamp(tk)
                    except Exception:
                        continue
                    if ms:
                        ts_ms[tk] = ms
                        ts[tk] = ms // 1000
            except Exception:
                pass
            return self._send_json({"ok": True, "on": _monitor_on(),
                                    "interval": MON_INTERVAL, "ts": ts,
                                    "ts_ms": ts_ms, "count": len(ts_ms)})

        if path == "/api/monitor_switch" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            on = bool(d.get("on", True))
            _set_setting("monitor_on", "1" if on else "0")
            return self._send_json({"ok": True, "on": on})

        if path == "/api/broadcast_begin" and method == "POST":
            # 1.0.4：只给勾选的学生机广播。先登记接收名单，广播线程随后才推帧，
            # 避免旧逻辑按房间放行时同房间未勾选的机器先闪一下全屏广播窗口。
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            tokens = d.get("tokens") or []
            if not isinstance(tokens, list):
                tokens = []
            clean = []
            for t in tokens:
                t = safe_name(str(t or ""))
                if not t or _is_local_machine(t):
                    continue
                if t not in clean:
                    clean.append(t)
            if not clean:
                return self._send_json({"ok": False, "error": "请先勾选要接收广播的学生机"}, 400)
            _set_broadcast_targets(clean)
            # 上一次广播（含异常退出）残留的房间记录先清掉，新广播从空清单开始
            _set_setting("broadcast_rooms", json.dumps([]))
            _set_teacher_rooms([])
            _MON_HD.clear()
            return self._send_json({"ok": True, "tokens": len(clean)})

        if path == "/api/broadcast" and method == "POST":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            room = safe_name(req.query.get("room", "*")) or "*"
            with open(os.path.join(BC_DIR, f"{room}.jpg"), "wb") as f:
                f.write(req.body)
            _mon_stamp("bc:" + room, int(time.time() * 1000))
            rooms = _broadcast_rooms()
            if room not in rooms:
                rooms.append(room)
                _set_setting("broadcast_rooms", json.dumps(rooms))
            tr = _teacher_rooms()
            if room not in tr:
                tr.append(room)
                _set_teacher_rooms(tr)
            # 屏幕广播与学生画面转播互斥：老师一开始广播，该房间就停掉学生转播，
            # 否则 /api/broadcast 取帧会优先返回学生画面，老师播的屏幕反而看不到。
            m = _live_sources()
            if room == "*":
                if m:
                    m.clear()
                    _set_live_sources(m)
            elif room in m:
                m.pop(room, None)
                _set_live_sources(m)
            return self._send_json({"ok": True})

        if path == "/api/broadcast_stop" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            rooms = _broadcast_rooms()
            for room in d.get("rooms", []):
                if room in rooms:
                    rooms.remove(room)
            _set_setting("broadcast_rooms", json.dumps(rooms))
            tr = _teacher_rooms()
            for room in d.get("rooms", []):
                if room in tr:
                    tr.remove(room)
            _set_teacher_rooms(tr)
            _set_broadcast_targets([])      # 停播即清空接收名单，恢复按房间的旧语义
            _MON_HD.clear()      # 停播后重新开始采集，避免残留"高清"标记
            return self._send_json({"ok": True})

        if path == "/api/broadcast" and method == "GET":
            room = safe_name(req.query.get("room", "*")) or "*"
            # 该房间若正在转播某台学生机，优先返回那台机器的最新画面
            src = _live_sources().get(room)
            if src:
                lp = os.path.join(MON_DIR, f"{safe_name(src)}.jpg")
                if os.path.isfile(lp) and time.time() - os.path.getmtime(lp) <= LIVE_FRESH:
                    return self._send_file_cached(lp, _mon_stamp(src))
            p = os.path.join(BC_DIR, f"{room}.jpg")
            if not os.path.isfile(p):
                return self._send_json({"error": "no signal"}, 404)
            return self._send_file_cached(p, _mon_stamp("bc:" + room))

        if path == "/api/broadcast_flag" and method == "GET":
            room = safe_name(req.query.get("room", ""))
            token = safe_name(req.query.get("token", ""))
            # 教师机上也装了一份客户端（为验证）：它绝不能接收自己发出的广播，
            # 否则教师机全屏显示自己的屏幕 → 无限镜像（现场照片里的"镜中镜"）。
            if token and _is_local_machine(token):
                return self._send_json({
                    "broadcast": False, "source": "", "live_token": "",
                    "room": room, "local": True,
                })
            on = _bcast_on_for(token, room)
            src = _live_sources().get(room) or _live_sources().get("*")
            # source=self 表示"本机正在被转播"，接收端据此避免把自己画面播给自己
            return self._send_json({
                "broadcast": on, "source": ("student" if src else "teacher"),
                "live_token": src or "", "room": room, "local": False,
            })

        # ---- 学生画面转播：把某一台学生机的屏幕广播给同组其他学生 ----
        if path == "/api/live_flag" and method == "GET":
            token = safe_name(req.query.get("token", ""))
            if not token:
                return self._send_json({"ok": False, "error": "非法参数"}, 400)
            hit_room = ""
            for room, tk in _live_sources().items():
                if tk == token:
                    hit_room = room
                    break
            return self._send_json({"ok": True, "live": bool(hit_room), "room": hit_room,
                                    "interval": LIVE_INTERVAL})

        if path == "/api/live_start" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            token = safe_name(str(d.get("token", "")))
            room = safe_name(str(d.get("room", ""))) or "机房1"
            if not token:
                return self._send_json({"ok": False, "error": "缺少机器标识"}, 400)
            if _is_local_machine(token):
                return self._send_json({"ok": False,
                                        "error": "不能转播管理端本机的画面，请选一台学生机"}, 400)
            tr = _teacher_rooms()
            if room in tr or "*" in tr:
                return self._send_json({"ok": False,
                                        "error": "该功能室正在屏幕广播，请先停止屏幕广播，再转播学生画面"}, 409)
            conn = db()
            row = conn.execute("SELECT hostname FROM machines WHERE token=?", (token,)).fetchone()
            conn.close()
            if not row:
                return self._send_json({"ok": False, "error": "该机器未注册，无法转播"}, 404)
            m = _live_sources()
            for r, tk in list(m.items()):          # 一台机器同一时间只当一个房间的源
                if tk == token:
                    m.pop(r, None)
            m[room] = token
            _set_live_sources(m)
            rooms = json.loads(_get_setting("broadcast_rooms", "[]"))
            if room not in rooms:
                rooms.append(room)
                _set_setting("broadcast_rooms", json.dumps(rooms))
            _audit(req.ip, "转播学生画面", f"{row['hostname']} → {room}", "warn")
            _log(f"转播学生画面：{row['hostname']} → {room}")
            return self._send_json({"ok": True, "hostname": row["hostname"], "room": room})

        if path == "/api/live_stop" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            m = _live_sources()
            rooms = d.get("rooms")
            if rooms:
                for room in rooms:
                    m.pop(room, None)
            else:
                m.clear()
            _set_live_sources(m)
            left = _broadcast_rooms()
            tr = _teacher_rooms()
            for room in (rooms or list(left)):
                if room not in m and room in left and room not in tr:
                    left.remove(room)
            _set_setting("broadcast_rooms", json.dumps(left))
            if not left:
                _set_broadcast_targets([])
            _audit(req.ip, "停止转播学生画面", ",".join(rooms or ["全部"]), "warn")
            return self._send_json({"ok": True})

        if path == "/api/live_state" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            m = _live_sources()
            conn = db()
            out = []
            for room, tk in m.items():
                row = conn.execute("SELECT hostname, ip FROM machines WHERE token=?",
                                   (tk,)).fetchone()
                out.append({"room": room, "token": tk,
                            "hostname": row["hostname"] if row else "",
                            "ip": row["ip"] if row else ""})
            conn.close()
            return self._send_json({
                "ok": True, "sources": out,
                "teacher_rooms": json.loads(_get_setting("broadcast_rooms", "[]")),
                "broadcast_targets": _broadcast_targets(),
            })

        # ---- 键鼠同步：教师端推送事件，学生端轮询回放 ----
        if path == "/api/input_push" and method == "POST":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            # 三种通道：
            #   tokens: 键鼠同步（老师操作同步到勾选的多台学生机，各写自己的流）
            #   token : 单机远程控制（老师在实时画面窗口里控制某一台）
            #   room  : 按功能室同步（兼容旧面板）
            tok = safe_name(str(d.get("token") or ""))
            room = safe_name(str(d.get("room", "*"))) or "*"
            toks_raw = d.get("tokens")
            keys = []
            skipped_local = 0
            if isinstance(toks_raw, list) and toks_raw:
                for t in toks_raw[:200]:
                    t2 = safe_name(str(t))
                    if t2:
                        if _is_local_machine(t2):
                            skipped_local += 1
                            continue
                        k = "tk:" + t2
                        if k not in keys:
                            keys.append(k)
                if not keys:
                    if skipped_local:
                        # 管理端本机与学生端互斥：不往本机回放教师键鼠
                        return self._send_json({"ok": True, "seq": 0, "streams": 0,
                                                "skipped_local": skipped_local})
                    return self._send_json({"ok": False, "error": "缺少机器标识"}, 400)
            elif tok:
                if _is_local_machine(tok):
                    return self._send_json({"ok": True, "seq": 0, "streams": 0,
                                            "skipped_local": 1})
                keys = ["tk:" + tok]
            else:
                keys = [room]
            raw = d.get("events", [])
            if not isinstance(raw, list) or len(raw) > 100:
                return self._send_json({"ok": False, "error": "事件过多"}, 400)
            allowed_t = {"move", "click", "key", "type", "cursor", "reset",
                         "mdown", "mup", "wheel", "keydown", "keyup", "sync_ping"}
            clean = []
            for e in raw:
                if not isinstance(e, dict):
                    continue
                t = str(e.get("t", ""))[:16]
                if t not in allowed_t:
                    continue
                item = {"t": t}
                for k in ("x", "y", "w", "h", "delta"):
                    if k in e:
                        try:
                            item[k] = int(e[k])
                        except Exception:
                            pass
                if "key" in e:
                    item["key"] = clean_text(str(e["key"]), 40)
                if "text" in e:
                    item["text"] = clean_text(str(e["text"]), 500)
                if "btn" in e:
                    item["btn"] = clean_text(str(e["btn"]), 10)
                clean.append(item)
            if not clean:
                return self._send_json({"ok": True, "seq": 0, "streams": 0})
            seq = 0
            with _lock:
                for key in keys:
                    # seq 用毫秒时间戳做起点、逐条 +1（单调递增且跨服务端重启仍变大）：
                    # 学生端 rc_loop 用 since=上次处理到的 seq 轮询；旧版服务端每次重启
                    # INPUT_STREAMS 从 0 重新计、input_clear 也归零，学生端内存里的 since
                    # 一旦大于服务端当前 seq，新事件（seq 1、2、3…）会被
                    # `e["seq"] > since` 永远过滤掉——表现就是“进学生画面控制不了，
                    # 除非学生端也重启”。改用时间戳基准后，服务重启/新流的事件 seq
                    # 一定比学生机手里旧的 since 大，没升级的旧客户端也能立刻恢复。
                    base = int(time.time() * 1000)
                    st = INPUT_STREAMS.get(key)
                    if st is None:
                        st = {"seq": base, "events": []}
                        INPUT_STREAMS[key] = st
                    elif st["seq"] < base:
                        st["seq"] = base
                    for item in clean:
                        st["seq"] += 1
                        ev = dict(item)
                        ev["seq"] = st["seq"]
                        st["events"].append(ev)
                    st["events"] = st["events"][-INPUT_MAX:]
                    seq = st["seq"]
            return self._send_json({"ok": True, "seq": seq, "streams": len(keys),
                                    "skipped_local": skipped_local})

        if path == "/api/input_poll" and method == "GET":
            tok = safe_name(req.query.get("token", ""))
            room = safe_name(req.query.get("room", "*")) or "*"
            key = ("tk:" + tok) if tok else room
            try:
                since = int(req.query.get("since", "0"))
            except Exception:
                since = 0
            # 长轮询：客户端带 wait=秒 时，没有新事件先挂起等待（最多 wait 秒，≤3），
            # 有事件立刻返回。学生端就不必每 60ms 空转一次（50 台会把服务端打满），
            # 旧客户端不带 wait → wait=0，行为与原来完全一致。
            try:
                wait = float(req.query.get("wait", "0") or 0)
            except Exception:
                wait = 0.0
            wait = max(0.0, min(3.0, wait))
            deadline = time.time() + wait
            while True:
                payload = None
                with _lock:
                    st = INPUT_STREAMS.get(key)
                    if not st:
                        if wait <= 0 or time.time() >= deadline:
                            payload = {"seq": 0, "events": []}
                    else:
                        # 客户端 since 比本流当前 seq 还大（旧服务端清理/重启留下的旧 since，
                        # 或服务端时钟回拨）：当成从头同步，否则它会把后续事件全过滤掉
                        if since > st["seq"]:
                            since = 0
                        events = [e for e in st["events"] if e["seq"] > since]
                        # 控制单次返回体积，避免落后太多的客户端一次拉爆
                        if len(events) > 100:
                            events = events[-100:]
                        if events or wait <= 0 or time.time() >= deadline:
                            payload = {"seq": st["seq"], "events": events}
                if payload is not None:
                    return self._send_json(payload)
                time.sleep(0.015)

        if path == "/api/input_state" and method == "GET":
            tok = safe_name(req.query.get("token", ""))
            room = safe_name(req.query.get("room", "*")) or "*"
            key = ("tk:" + tok) if tok else room
            with _lock:
                st = INPUT_STREAMS.get(key)
                return self._send_json({"seq": st["seq"] if st else 0})

        if path == "/api/input_clear" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            toks_raw = d.get("tokens")
            if isinstance(toks_raw, list) and toks_raw:
                keys = []
                for t in toks_raw[:200]:
                    t2 = safe_name(str(t))
                    if t2:
                        keys.append("tk:" + t2)
            else:
                tok = safe_name(str(d.get("token") or ""))
                room = safe_name(str(d.get("room", "*"))) or "*"
                keys = [("tk:" + tok) if tok else room]
            with _lock:
                for key in keys:
                    st = INPUT_STREAMS.get(key)
                    if st is not None:
                        # 只清空事件，保持 seq 单调递增：各学生端的 rc_loop 用
                        # since=最后处理的 seq 轮询，若这里把 seq 归零，学生端
                        # 还拿着旧的大 since，之后所有事件（seq 从 1 重新开始）
                        # 都会被 e["seq"] > since 过滤掉 —— 关过一次远程控制窗口后
                        # 这台机器就再也控制不了（直到学生端重启）。
                        # 3.1.119+：清空后再补一条 reset 事件，让学生端收到后补发
                        # 鼠标键抬起（远程控制窗口异常关闭/断线时上次按下的左键
                        # 如果丢了 mup，会卡住学生机左键与键盘焦点）。
                        base = int(time.time() * 1000)
                        if st["seq"] < base:
                            st["seq"] = base
                        st["seq"] += 1
                        st["events"] = [{"t": "reset", "seq": st["seq"]}]
            return self._send_json({"ok": True})

        if path == "/api/apps_report" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            token = safe_name(str(d.get("token") or ""))
            if not token:
                return self._send_json({"ok": False, "error": "缺少 token"}, 400)
            sig = req.headers.get("x-sig", "")
            ts = req.headers.get("x-ts", "0")
            if sig and not verify_client(_get_setting("client_secret"), token, ts, req.body, sig):
                return self._send_json({"ok": False, "error": "签名校验失败"}, 403)
            apps = _clean_apps(d.get("apps"))
            with _lock:
                conn = db()
                exists = conn.execute("SELECT 1 FROM machines WHERE token=?", (token,)).fetchone()
                conn.close()
                if not exists:
                    return self._send_json({"ok": False, "error": "未注册"}, 404)
                _load_apps()
                _APPS[token] = {"ts": time.time(), "apps": apps}
                _save_apps()
            return self._send_json({"ok": True, "count": len(apps)})

        if path == "/api/apps_get" and method == "POST":
            err = self._admin_auth(req)
            if err:
                return self._send_json(*err)
            try:
                d = req.json()
            except Exception:
                d = {}
            toks = [safe_name(str(t)) for t in (d.get("tokens") or []) if t][:300]
            with _lock:
                _load_apps()
                conn = db()
                rows = conn.execute("SELECT token, hostname, room FROM machines").fetchall()
                conn.close()
                names = {r["token"]: r["hostname"] for r in rows}
                snap = {t: _APPS.get(t) for t in toks}
            union, no_data = {}, []
            for t in toks:
                info = snap.get(t)
                apps_t = (info or {}).get("apps") or []
                if not apps_t:
                    no_data.append({"token": t, "hostname": names.get(t, "")})
                    continue
                for a in apps_t:
                    ex = a.get("exec", "")
                    if not ex:
                        continue
                    ent = union.setdefault(ex, {"exec": ex, "name": a.get("name", ""),
                                                "have": 0, "missing": []})
                    ent["have"] += 1
            for ex, ent in union.items():
                for t in toks:
                    info = snap.get(t)
                    apps_t = (info or {}).get("apps") or []
                    if not apps_t:
                        continue
                    if not any(a.get("exec") == ex for a in apps_t):
                        ent["missing"].append({"token": t, "hostname": names.get(t, "")})
            apps = sorted(union.values(), key=lambda x: (-int(x.get("have") or 0), x.get("name", "")))
            return self._send_json({"ok": True, "total": len(toks),
                                    "apps": apps, "no_data": no_data})

        if path == "/api/assets" and method == "POST":
            try:
                d = req.json()
            except Exception:
                return self._send_json({"ok": False, "error": "请求格式错误"}, 400)
            with _lock:
                conn = db()
                conn.execute(
                    "INSERT OR REPLACE INTO assets VALUES(?,?,?)",
                    (clean_text(d.get("token", ""), 64), json.dumps(d.get("data", {}), ensure_ascii=False)[:24000], time.time()),
                )
                conn.commit()
                conn.close()
            return self._send_json({"ok": True})

        if path == "/api/assets" and method == "GET":
            err = self._admin_auth(req, need_nonce=False)
            if err:
                return self._send_json(*err)
            conn = db()
            rows = conn.execute("""
                SELECT a.token, a.data, a.ts, m.hostname, m.room
                FROM assets a LEFT JOIN machines m ON a.token=m.token
            """).fetchall()
            conn.close()
            out = []
            for row in rows:
                item = dict(row)
                try:
                    item["data"] = json.loads(item.get("data") or "{}")
                except Exception:
                    item["data"] = {}
                out.append(item)
            return self._send_json(out)

        return self._send_json({"ok": False, "error": "Not Found"}, 404)

    def _save_upload(self, req, name, directory, audit_name):
        path = os.path.join(directory, name)
        if len(req.body) > MAX_UPLOAD:
            return self._send_json({"ok": False, "error": "文件超过 512MB 限制"}, 413)
        with open(path, "wb") as f:
            f.write(req.body)
        with _lock:
            table = "packages" if directory == PKG_DIR else "files"
            conn = db()
            conn.execute(f"INSERT INTO {table}(filename,path,uploaded_at) VALUES(?,?,?)", (name, path, time.time()))
            conn.commit()
            conn.close()
        _audit(req.ip, audit_name, f"{name} ({len(req.body)//1024}KB)")
        _log(f"{audit_name}: {name}")
        return self._send_json({"ok": True})



def _usable_lan_ip(ip):
    """判断一个地址能不能当"这台机器在哪个网段"用来展示。

    回环（127.x / ::1）、未指定（0.0.0.0）、链路本地（169.254.x）都不算。
    客户端连本机管理端时 TCP 源地址必然是回环，这时候只有客户端自己上报的
    局域网 IP 才有意义，所以两边都要判一遍。
    """
    import socket as _s
    ip = (ip or "").strip()
    if not ip:
        return False
    try:
        _s.inet_aton(ip)               # 只接受 IPv4 点分格式，挡掉乱填的字符串
    except Exception:
        return False
    if ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0":
        return False
    return True


def _resolve_ip(peer, claimed):
    """决定这台机器记到库里的 IP。

    原则：TCP 源地址优先（内核给的，客户端伪造不了），只有源地址是回环
    （管理端和学生机装在同一台机器上、或是本机自测）时才采信客户端上报的
    局域网 IP。两样都拿不到可用地址就照实存回环，绝不编造。
    """
    peer = (peer or "").strip()
    if _usable_lan_ip(peer):
        return peer
    claimed = (claimed or "").strip()
    if _usable_lan_ip(claimed):
        return claimed
    return peer or claimed or ""


init_db()
_load_papers()
_load_groups()


DISCOVER_PORT = int(os.environ.get("LABPROTECT_DISCOVER_PORT", "8601"))
# 与客户端 labprotect_discover.MCAST_GROUP 保持一致
DISCOVER_MCAST = os.environ.get("LABPROTECT_MCAST", "239.255.77.88")
_SERVER_PORT = [8600]
_handout_mark = [0.0, 0]


def _default_iface():
    """从 /proc/net/route 读出默认路由所在网卡名（无默认路由时返回空串）。"""
    try:
        with open("/proc/net/route", "r", encoding="utf-8", errors="ignore") as f:
            next(f, "")
            for line in f:
                p = line.split()
                if len(p) >= 3 and p[1] == "00000000":
                    return p[0]
    except Exception:
        pass
    return ""


def _net_ifaces():
    """枚举本机已启用网卡的真实 IPv4（跳过 lo / 169.254 链路本地）。

    必须走 ioctl 直接读网卡地址：麒麟/Ubuntu 的 /etc/hosts 把主机名映射到
    127.0.1.1，用 gethostbyname(gethostname()) 只能拿到 127 段，管理端界面
    就会显示成 127.0.0.1，学生机永远连不上。
    返回 [{"iface", "ip", "mask", "prefix", "brd"}]，默认路由网卡排在最前。
    """
    import socket
    try:
        import fcntl
        import struct
    except Exception:                      # 非 Linux 平台：直接放弃
        return []
    SIOCGIFADDR, SIOCGIFNETMASK = 0x8915, 0x891B
    try:
        names = [n for _i, n in socket.if_nameindex()]
    except Exception:
        names = []
    out = []
    for name in names:
        if name.startswith("lo"):
            continue
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            req = struct.pack("256s", name[:15].encode())
            ip = socket.inet_ntoa(fcntl.ioctl(s.fileno(), SIOCGIFADDR, req)[20:24])
            mask = socket.inet_ntoa(fcntl.ioctl(s.fileno(), SIOCGIFNETMASK, req)[20:24])
        except Exception:
            continue
        finally:
            try:
                s.close()
            except Exception:
                pass
        if not ip or ip.startswith("127.") or ip.startswith("169.254."):
            continue
        try:
            import ipaddress
            iface = ipaddress.IPv4Interface(f"{ip}/{mask}")
            prefix, brd = iface.network.prefixlen, str(iface.network.broadcast_address)
        except Exception:
            prefix, brd = 24, ""
        out.append({"iface": name, "ip": ip, "mask": mask,
                    "prefix": prefix, "brd": brd})
    dft = _default_iface()
    out.sort(key=lambda d: 0 if d["iface"] == dft else 1)
    return out


def _lan_ip():
    """取本机对外的内网 IPv4（客户端自动发现与界面展示都用它）。"""
    got = _net_ifaces()
    if got:
        return got[0]["ip"]
    # 没有可用网卡（网线未插等）：退化为路由探测，最后才落到 127.0.0.1
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(0.4)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
    except Exception:
        ip = ""
    finally:
        try:
            s.close()
        except Exception:
            pass
    if ip and not ip.startswith("127."):
        return ip
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def _is_lan(ip):
    """只对 RFC1918 / 环回地址提供自动发现，避免暴露到公网。"""
    try:
        a, b, _, _ = [int(x) for x in str(ip).split(".")]
    except Exception:
        return False
    return (a == 127 or a == 10 or (a == 192 and b == 168)
            or (a == 172 and 16 <= b <= 31) or (a == 169 and b == 254))


def _auto_install_on():
    return _get_setting("auto_install", "1") != "0"


def _local_ip_toward(peer):
    """取本机通往 peer 的那块网卡的地址（多网卡时避免下发错地址）。"""
    if not peer or str(peer).startswith("127."):
        # 环回访问（本机自测、界面预览）不代表学生机视角，回落到主网卡地址
        return _lan_ip()
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.settimeout(0.3)
        s.connect((peer, 9))
        ip = s.getsockname()[0]
        return ip if ip and not ip.startswith("127.") else _lan_ip()
    except Exception:
        return _lan_ip()
    finally:
        try:
            s.close()
        except Exception:
            pass


def _discover_payload(ip="", local_ip=""):
    """自动发现应答。开启自动接入时才会附带安装密钥与口令哈希。

    local_ip 必须是"这个请求实际到达的本机地址"（UDP 用 IP_PKTINFO 取，
    HTTP 用 socket 的本端地址），不能自己按路由猜：
    管理端有两块网卡时（内网 + 外网，机房很常见），按路由猜会把外网地址
    告诉学生机，学生机拿着它永远连不上——现场"换台机器就不行"多半源于此。
    """
    d = {
        "ok": True, "service": "labprotect-manager", "version": VERSION,
        "host": local_ip or _local_ip_toward(ip), "port": _SERVER_PORT[0],
        "room_default": _get_setting("default_room", "机房1"),
        "auto": _auto_install_on(),
    }
    if d["auto"]:
        d["secret"] = _get_setting("client_secret")
        d["auth_hash"] = _get_setting("admin_pw")
        now = time.time()
        if now - _handout_mark[0] > 30:
            if _handout_mark[1]:
                _log(f"自动发现：过去 {int(now - _handout_mark[0])}s 内下发 {_handout_mark[1]} 次安装凭据")
            _handout_mark[0], _handout_mark[1] = now, 0
        _handout_mark[1] += 1
    return d


def _pktinfo_local_ip(ancdata):
    """从 recvmsg 的辅助数据里取出"包打到的本机地址"。

    struct in_pktinfo { int ipi_ifindex; in_addr ipi_spec_dst; in_addr ipi_addr; }
    ipi_addr 是包头的目的地址，也就是学生机真正连的那个；取不到就返回空串，
    上层会退回按路由猜（_local_ip_toward）。
    """
    import socket as _sk          # 本模块只在函数内用到 socket，这里局部导入
    for level, ctype, cdata in ancdata or []:
        if level == _sk.IPPROTO_IP and ctype == 8 and len(cdata) >= 12:
            try:
                # 广播包里 ipi_addr 是 10.x.x.255（目的地址），发给学生机没用；
                # ipi_spec_dst 才是"这块网卡自己的地址"，学生机连的就是它。
                spec = _sk.inet_ntoa(cdata[4:8])
                if spec and not spec.startswith("0."):
                    return spec
                dst = _sk.inet_ntoa(cdata[8:12])
                if dst and not dst.startswith("0.") and not dst.endswith(".255"):
                    return dst
            except Exception:
                continue
    return ""


def _start_discovery_udp():
    """UDP 广播应答：学生机装完客户端后无需知道管理端 IP。"""
    import socket

    def loop():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except Exception:
            pass
        # IP_PKTINFO=8（Linux）：让内核在 recvmsg 时把目的地址带回来
        try:
            sock.setsockopt(socket.IPPROTO_IP, 8, 1)
        except Exception:
            pass
        # 加入组播组：不少交换机会丢弃 255.255.255.255 广播，但转发组播，
        # 所以客户端两条路都发，这里也必须两条都收（否则组播探测永远没应答）。
        try:
            mreq = socket.inet_aton(DISCOVER_MCAST) + socket.inet_aton("0.0.0.0")
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        except Exception as e:
            _log(f"加入组播组 {DISCOVER_MCAST} 失败：{e}（广播发现仍可用）")
        try:
            sock.bind(("0.0.0.0", DISCOVER_PORT))
        except Exception as e:
            _log(f"自动发现端口 {DISCOVER_PORT}/udp 不可用：{e}（HTTP 自动发现仍可用）")
            return
        _log(f"客户端自动发现已开启：UDP {DISCOVER_PORT} / HTTP /api/discover")
        while True:
            try:
                data, ancdata, _flags, addr = sock.recvmsg(1024, 256)
            except Exception:
                continue
            if not data.startswith(b"LABPROTECT_DISCOVER"):
                continue
            if not _is_lan(addr[0]):
                continue
            # IP_PKTINFO 里带的是"这个包打到本机哪个地址上"，比按路由猜可靠
            local_ip = _pktinfo_local_ip(ancdata)
            try:
                payload = json.dumps(_discover_payload(addr[0], local_ip),
                                     ensure_ascii=False)
                sock.sendto(payload.encode("utf-8"), addr)
            except Exception:
                pass

    t = threading.Thread(target=loop, daemon=True, name="labprotect-discover")
    t.start()
    return t


def _start_discovery_tcp():
    """在固定端口提供 TCP「发现入口」，只回答 /api/discover。

    现场踩过的坑：管理端主端口可能被环境变量改成 8600 以外的值（实测遇到过
    跑在 18799 的情况），而学生机的网段扫描只探 8600，于是"管理端明明在同一
    网段却永远搜不到"。这个固定端口的门牌让客户端总有地方要到真实地址——
    它只回一个 JSON，不能登录、不能操作，暴露面很小。
    """
    class _DiscoverHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_a):
            pass

        def do_GET(self):
            path = (self.path.split("?")[0] or "/").rstrip("/") or "/"
            if path != "/api/discover":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            ip = self.client_address[0] if self.client_address else ""
            if not _is_lan(ip):
                data = json.dumps({"ok": False, "error": "仅限校园内网"},
                                  ensure_ascii=False).encode("utf-8")
                code = 403
            else:
                try:
                    local_ip = self.connection.getsockname()[0]
                except Exception:
                    local_ip = ""
                data = json.dumps(_discover_payload(ip, local_ip),
                                  ensure_ascii=False).encode("utf-8")
                code = 200
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    class _DiscoverServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True
        request_queue_size = 64

    def loop():
        try:
            srv = _DiscoverServer(("0.0.0.0", DISCOVER_PORT), _DiscoverHandler)
        except Exception as e:
            _log(f"发现端口 {DISCOVER_PORT}/tcp 不可用：{e}（不影响主服务）")
            return
        _log(f"发现入口已开启：TCP {DISCOVER_PORT} 门牌 / UDP {DISCOVER_PORT} 广播")
        srv.serve_forever()

    t = threading.Thread(target=loop, daemon=True, name="labprotect-discover-tcp")
    t.start()
    return t


class _Server(ThreadingHTTPServer):
    """给一屋子机器用的 HTTP 服务。

    默认 listen backlog 只有 5：50 台学生机开机同一时刻上报画面时会有一堆
    连接被内核直接丢掉（客户端表现为超时/重试，画面迟迟不出来）。
    这里放到 256，够 50 台机器加管理端并发拉图。
    """

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 256


def start_server(port=8600):
    _SERVER_PORT[0] = port
    # 默认监听所有网卡；可用 LABPROTECT_BIND 指定（例如只绑内网卡 10.x.x.x）
    _bind = os.environ.get("LABPROTECT_BIND", "0.0.0.0") or "0.0.0.0"
    server = _Server((_bind, port), ApiHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _start_discovery_udp()
    except Exception as e:
        _log(f"启动自动发现失败（不影响主服务）：{e}")
    try:
        _start_discovery_tcp()
    except Exception as e:
        _log(f"启动 TCP 发现入口失败（不影响主服务）：{e}")
    return thread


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
    _enable_file_log(os.path.join(DATA_DIR, "labprotect-server.log"))
    port = int(os.environ.get("LABPROTECT_PORT", "8600"))
    print(f"ClassProtect 管理服务已启动: http://0.0.0.0:{port}", flush=True)
    start_server(port)
    while True:
        time.sleep(3600)
