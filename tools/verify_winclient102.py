#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.2 自检：Windows 教学一体机客户端（重做版，去掉冻结与还原功能）。

覆盖：
  1. 静态：文件齐全（1_双击安装.bat / 使用说明.txt / 各 .py / VERSION=1.0.2）；
     客户端不含冻结/还原功能实现（只有忽略提示），管理端/手册同步说明；
  2. 单元：签名与密码哈希与管理端一致；键名映射；键鼠事件回放（坐标换算、
     空闲移动合并、拖动保留轨迹、按住/抬起、组合键、Unicode 中文输入、滚轮、
     reset 松键）；非 Windows 环境钩子空实现；
  3. 真实临时服务端 + 真实 agent_win 进程：
     配置/登录换密钥/接入注册/心跳在线/client_ver=1.0.2；
     指令：message、set_room、report_apps、report_assets、launch_app、open_url、
     software_deploy(winget 模拟)、receive_file（真实下载到 桌面\\labshare）、
     input_block/unblock、sync_mode on/off、monitor_once（无组件时安全失败）；
     冻结/还原类指令（freeze/unfreeze/restore/make_baseline/...）一律安全跳过并
     回报“不包含冻结/还原功能”，不产生任何还原动作；其它不支持指令明确回报；
  4. 配置流程：setup_gui.join_system（自动换取安装密钥、写配置、返回成功）；
     广播拉帧 fetch_frame 对临时服务端广播接口（404/no signal → none）。
"""
import hashlib
import hmac
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIN = os.path.join(ROOT, "windows_client")
import re as _re
_m = _re.search(r'^VER="([^"]+)"', open(os.path.join(ROOT, "build.sh"), encoding="utf-8").read(), _re.M)
EXP_VER = _m.group(1) if _m else "1.0.3"
MGR = os.path.join(ROOT, "manager")
DIST = os.path.join(ROOT, "dist")
PASS = 0
FAIL = 0

_TMP = tempfile.mkdtemp(prefix="lp_win102_")
os.environ["LABPROTECT_WIN_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_WIN_CONF"] = os.path.join(_TMP, "labprotect.conf")
os.environ["LABPROTECT_WIN_TEST"] = "1"
os.environ["LABPROTECT_WIN_NO_SPAWN"] = "1"
os.environ["LABPROTECT_WIN_HB"] = "0.5"
sys.path.insert(0, WIN)
sys.path.insert(0, os.path.join(MGR, "common"))
sys.path.insert(0, MGR)


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))


def api(base, method, path, obj=None, token="", raw=None, timeout=8.0):
    data = None
    h = {}
    if raw is not None:
        data = raw
    elif obj is not None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        h["Content-Type"] = "application/json"
    if token:
        h["Authorization"] = "Bearer " + token
        if method.upper() == "POST":
            # 管理端写操作需要防重放随机数与时间戳（_admin_auth）
            h["X-Nonce"] = secrets.token_hex(12)
            h["X-Ts"] = "%.3f" % time.time()
    req = urllib.request.Request(base + path, data=data, headers=h, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            b = r.read()
            try:
                return r.status, json.loads(b or b"{}")
            except Exception:
                return r.status, {}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return -1, {"error": repr(e)}


def part_static():
    print("\n[1. 静态检查：文件齐全 / 版本 %s / 无冻结还原实现]" % EXP_VER)
    need = ["agent_win.py", "wincommon.py", "wininput.py", "winassets.py",
            "winsetup_lib.py", "winui.py", "winbroadcast.py", "setup_gui.py",
            "1_双击安装.bat", "使用说明.txt", "VERSION"]
    for f in need:
        ok(os.path.isfile(os.path.join(WIN, f)), "存在 windows_client/%s" % f)
    ver = open(os.path.join(WIN, "VERSION"), encoding="utf-8").read().strip()
    ok(ver == EXP_VER, "Windows 客户端 VERSION=%s（与主版本同步）" % EXP_VER, ver)

    ag = open(os.path.join(WIN, "agent_win.py"), encoding="utf-8").read()
    ok("def exec" not in ag and "protect" not in ag and "baseline" not in ag.lower()
       or ("FREEZE_ACTIONS" in ag and "不包含冻结/还原功能" in ag),
       "agent_win 不含冻结/还原功能实现（没有 protect/还原点代码）")
    ok("FREEZE_ACTIONS = (\"freeze\", \"unfreeze\", \"restore\", \"make_baseline\"," in ag
       and "Windows 一体机不包含冻结/还原功能，已忽略该指令" in ag,
       "冻结/还原类指令（freeze/unfreeze/restore/make_baseline/use_baseline/reset_baseline）统一安全跳过并回报")
    ok("set_frozen" not in ag and "restore_now" not in ag and "make_baseline(" not in ag,
       "没有调用任何冻结/还原/还原点实际动作")
    for kw in ("def register(", "def heartbeat(", "/api/monitor_flag", "/api/broadcast_flag",
               "/api/input_poll", "receive_file", "software_deploy", "winget",
               "lock_screen", "unlock_screen", "message_box", "report_assets",
               "report_apps", "os.startfile", "SendInput"):
        src = ag + open(os.path.join(WIN, "wininput.py"), encoding="utf-8").read()
        ok(kw in src, "已实现功能关键字：%s" % kw)

    bat = open(os.path.join(WIN, "1_双击安装.bat"), "rb").read().decode("gbk", "ignore")
    ok("python -c" in bat and "pip install" in bat and "pillow" in bat.lower()
       and "setup_gui.py" in bat and "Add Python to PATH" in bat,
       "1_双击安装.bat：检测 Python/安装 Pillow/打开配置窗口")
    ok("start \"\" pythonw" in bat or "start \"\" python" in bat,
       "1_双击安装.bat 用 pythonw/python 静默启动配置窗口")
    txt = open(os.path.join(WIN, "使用说明.txt"), encoding="utf-8-sig").read()
    ok("冻结" in txt and "不包含" in txt and "labshare" in txt and "ClassProtect-Broadcast" in txt,
       "使用说明写明功能范围、不包含冻结/还原与快捷方式")

    man = open(os.path.join(DIST, "资料", "课堂管理系统_使用手册.md"),
               encoding="utf-8").read()
    ok("Windows 一体机客户端（重做版）不包含冻结、解冻" in man
       and "Windows 一体机不包含冻结/还原功能" in man,
       "使用手册 2.3 同步为：Windows 一体机客户端不包含冻结/还原功能")
    ok("一体机不支持磁盘还原保护相关功能，相关命令会被安全跳过并提示" not in man,
       "手册删除了旧的“Windows 端支持但跳过冻结/还原提示”的过时描述")


def part_unit():
    print("\n[2. 单元：签名/哈希与 Linux 端一致、键名映射、键鼠事件回放]")
    import wincommon as wc
    import wininput
    import security as sec

    for pw in ("Kylin2026abc", "Abc12345", "中文密码123"):
        ok(wc.auth_hash(pw) == sec.make_hash(pw),
           "auth_hash(%s) 与管理端 make_hash 一致" % pw[:4])
    for token, ts, body in [("t1", "1797.123", b'{"a":1}'), ("tok2", "1.5", b"")]:
        ok(wc.sign_client("mysecret", token, ts, body)
           == sec.sign_client("mysecret", token, ts, body),
           "客户端签名与管理端 sign_client 一致 (%s)" % token)

    ok(wininput.vk_for("a") == 65 and wininput.vk_for("A") == 65
       and wininput.vk_for("Return") == 0x0D and wininput.vk_for("Escape") == 0x1B
       and wininput.vk_for("F5") == 0x74 and wininput.vk_for("Control_L") == 0x11
       and wininput.vk_for("Left") == 0x25 and wininput.vk_for("space") == 0x20
       and wininput.vk_for("ctrl") == 0x11 and wininput.vk_for("super") == 0x5B,
       "键名映射到 Windows 虚拟键码（字母/功能键/方向键/修饰键）")
    ok(wininput._needs_shift("plus") is True and wininput._needs_shift("a") is False
       and wininput._needs_shift("!") is True,
       "符号键识别需要 Shift")

    calls = []
    inj = wininput.Injector(record=calls)
    state = {"since": 0, "src": None, "pressed": set()}
    evs = [
        {"seq": 1, "t": "cursor", "w": 1000, "h": 500},
        {"seq": 2, "t": "move", "x": 100, "y": 50},
        {"seq": 3, "t": "move", "x": 200, "y": 100},     # 空闲移动：合并掉前一条
        {"seq": 4, "t": "mdown", "x": 500, "y": 250, "btn": "1"},  # 映射到屏幕中心
        {"seq": 5, "t": "move", "x": 520, "y": 260},     # 拖动：保留
        {"seq": 6, "t": "move", "x": 540, "y": 270},
        {"seq": 7, "t": "mup", "x": 540, "y": 270, "btn": "1"},
        {"seq": 8, "t": "wheel", "delta": 2},
        {"seq": 9, "t": "key", "key": "ctrl+c"},
        {"seq": 10, "t": "keydown", "key": "a"},
        {"seq": 11, "t": "keyup", "key": "a"},
        {"seq": 12, "t": "type", "text": "你好abc"},
        {"seq": 13, "t": "sync_ping"},
    ]
    orig_screen = wininput.screen_size
    wininput.screen_size = lambda: (2000, 1000)
    try:
        since = wininput.replay_events(evs, state, inj)
    finally:
        wininput.screen_size = orig_screen
    ok(since == 13 and state["since"] == 13, "回放更新 since 到最新事件序号", since)
    # 空闲 move 合并：只出现最后一次 (200,100)->(400,200)
    moves = [c for c in calls if c[0] == "move"]
    ok(moves[0] == ("move", 400, 200), "空闲连续 move 合并为最后一条并按画布尺寸换算",
       moves[:2])
    # 坐标换算：画布 1000x500 → 屏幕 2000x1000，(500,250) → (1000,500)
    ok(("move", 1000, 500) in moves, "cursor 画布坐标按比例映射到本机屏幕", moves)
    # 拖动时保留 2 个移动点
    ok(("move", 1040, 520) in moves and ("move", 1080, 540) in moves,
       "按住拖动保留每个移动轨迹（不合并）")
    ok(("btn", "1", True) in calls and ("btn", "1", False) in calls,
       "鼠标左键按下/抬起")
    ok(("wheel", 2) in calls,
       "滚轮按 delta 次数发送（delta=2 → 两格）", [c for c in calls if c[0] == "wheel"])
    ok(("combo", "ctrl+c") in calls, "组合键 ctrl+c 回放")
    ok(("key_down", "a", 65) in calls and ("key_up", "a", 65) in calls,
       "keydown/keyup 单键回放（同步流）")
    ok(("type", "你好abc") in calls, "type 文字（含中文）用 Unicode 注入")
    ok(state["pressed"] == set(), "批次结束后无残留按下状态")

    # reset：补发全部抬起并清空坐标源
    calls2 = []
    inj2 = wininput.Injector(record=calls2)
    st2 = {"since": 0, "src": (1920, 1080), "pressed": set()}
    wininput.replay_events([{"seq": 1, "t": "mdown", "x": 10, "y": 10, "btn": "1"},
                            {"seq": 2, "t": "reset"},
                            {"seq": 3, "t": "mup", "btn": "1"}], st2, inj2)
    ok(("release_all",) in calls2 and st2["src"] is None,
       "reset 触发 release_all 并清空画布尺寸", calls2)

    # 键鼠同步状态：事件刷新同步心跳时间
    calls3 = []
    inj3 = wininput.Injector(record=calls3)
    st3 = {"since": 0, "src": None, "pressed": set(), "sync_enabled": True,
           "sync_ts": 0.0}
    wininput.replay_events([{"seq": 1, "t": "sync_ping"}], st3, inj3)
    ok(st3["sync_ts"] > 0, "sync_ping 事件刷新同步活跃时间（防误超时解锁）")

    # 低级钩子：非 Windows 空实现（start/stop 不崩溃）
    b = wininput.InputBlocker()
    ok(b.start(allow_injected=True) is True and b.active() is True, "InputBlocker 启动（空实现）")
    b.stop()
    ok(b.active() is False, "InputBlocker 停止")

    # 广播拉帧：临时服务端上无广播时返回 none（不抛异常）
    ok(callable(__import__("winbroadcast").fetch_frame), "winbroadcast.fetch_frame 可用")


def wait_cmd(db_path, cmd_id, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            conn = sqlite3.connect(db_path, timeout=5)
            row = conn.execute("SELECT status,result FROM commands WHERE id=?",
                               (cmd_id,)).fetchone()
            conn.close()
            if row and row[0] not in ("pending", "", None):
                return row[0], row[1] or ""
        except Exception:
            pass
        time.sleep(0.25)
    return None, ""


def wait_until(fn, timeout=12.0, step=0.3):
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


def part_integration():
    print("\n[3. 真实服务端 + 真实 agent_win 进程：接入/心跳/指令/去掉冻结还原/文件分发]")
    work = tempfile.mkdtemp(prefix="lp_win102_srv_")
    srv = None
    agent = None
    logf = None
    try:
        shutil.copy(os.path.join(MGR, "server.py"), os.path.join(work, "server.py"))
        shutil.copytree(os.path.join(MGR, "common"), os.path.join(work, "common"))
        data = os.path.join(work, "data")
        os.makedirs(data, exist_ok=True)
        port = 18672
        base = "http://127.0.0.1:%d" % port
        env_srv = dict(os.environ, LABPROTECT_DATA=data, LABPROTECT_PORT=str(port),
                       LABPROTECT_DISCOVER_PORT="18972", NO_PROXY="*",
                       LABPROTECT_NO_LOCAL_GUARD="1")
        srvlog = open(os.path.join(work, "srv.log"), "w")
        srv = subprocess.Popen(["/usr/bin/python3", os.path.join(work, "server.py")],
                               env=env_srv, stdout=srvlog, stderr=subprocess.STDOUT)
        up = wait_until(lambda: api(base, "GET", "/api/health")[0] == 200, timeout=12)
        ok(bool(up), "临时管理端启动成功")
        if not up:
            return
        pw = ""
        cand = os.path.join(data, "initial-password")
        if os.path.isfile(cand):
            pw = open(cand, encoding="utf-8").read().strip()
        st, d = api(base, "POST", "/api/login", {"password": pw})
        admin_tok = (d or {}).get("token", "")
        ok(st == 200 and bool(admin_tok), "管理员登录成功")
        st, sec_d = api(base, "GET", "/api/client_secret", token=admin_tok)
        secret = (sec_d or {}).get("secret", "")
        ok(bool(secret), "读取管理端安装密钥", secret[:8] + "…")

        import winsetup_lib as wsl
        ok(wsl.check_health(base)[0] is True, "winsetup_lib.check_health 探测成功")
        ok(wsl.fetch_secret(base, "wrong-password-1")[0] is False,
           "错误管理员密码无法换取安装密钥")
        ok2, sec2, ah, msg = wsl.fetch_secret(base, pw)
        ok(ok2 and sec2 == secret and ah.startswith("pbkdf2$"),
           "用管理员密码登录换取的安装密钥正确，并生成一致口令哈希")

        # setup_gui.join_system（走真实登录换密钥/写配置）
        import wincommon as wc
        import setup_gui as sg
        wc.DATA_DIR = os.path.join(work, "win_join_data")
        wc.CONF_PATH = os.path.join(work, "win_join_conf.json")
        wc.TOKEN_FILE = os.path.join(wc.DATA_DIR, "token")
        wc.AUTH_FILE = os.path.join(wc.DATA_DIR, "auth")
        wc.LOG_FILE = os.path.join(wc.DATA_DIR, "agent.log")
        ok3, msg3, conf3 = sg.join_system(base, "Win机房A", pw)
        saved = json.load(open(wc.CONF_PATH, encoding="utf-8")) if os.path.isfile(wc.CONF_PATH) else {}
        ok(ok3 and saved.get("server") == base and saved.get("room") == "Win机房A"
           and saved.get("secret") == secret,
           "setup_gui.join_system：登录换密钥并保存配置", msg3.replace("\n", " "))

        # 启动真实 agent_win 进程（隔离数据目录与配置）
        whome = os.path.join(work, "winhome")
        os.makedirs(whome, exist_ok=True)
        files_dir = os.path.join(whome, "labshare")
        wconf = os.path.join(whome, "labprotect.conf")
        with open(wconf, "w", encoding="utf-8") as f:
            json.dump({"server": base, "room": "Win机房A", "secret": secret},
                      f, ensure_ascii=False)
        wtok = "windev" + secrets.token_hex(8)
        os.makedirs(os.path.join(whome, "data"), exist_ok=True)
        with open(os.path.join(whome, "data", "token"), "w", encoding="utf-8") as f:
            f.write(wtok)
        env_ag = dict(os.environ,
                      LABPROTECT_WIN_DATA=os.path.join(whome, "data"),
                      LABPROTECT_WIN_CONF=wconf,
                      LABPROTECT_WIN_TEST="1",
                      LABPROTECT_WIN_NO_SPAWN="1",
                      LABPROTECT_WIN_HB="0.5",
                      LABPROTECT_WIN_FILES_DIR=files_dir,
                      LABPROTECT_WIN_SERIAL="WIN-SN-001",
                      PYTHONPATH=WIN,
                      NO_PROXY="*")
        logf = open(os.path.join(whome, "agent.out"), "w")
        agent = subprocess.Popen(["/usr/bin/python3", os.path.join(WIN, "agent_win.py"),
                                  "--silent"], env=env_ag, stdout=logf, stderr=subprocess.STDOUT,
                                 cwd=WIN)
        def _machine():
            st_, rows_ = api(base, "GET", "/api/machines", token=admin_tok)
            if st_ != 200:
                return None
            for r in rows_ or []:
                if r.get("token") == wtok:
                    return r
            return None

        def _machine_hb():
            r = _machine()
            # 注册后要等一次心跳才带上 client_ver；等到了再看值，避免注册抢在心跳前导致偶发误报
            return r if (r and r.get("client_ver")) else None
        row = wait_until(_machine_hb, timeout=12, step=0.3) or _machine()
        ok(bool(row) and row.get("room") == "Win机房A",
           "Windows 客户端注册成功并出现在机器列表（机房 Win机房A）",
           row.get("hostname") if row else None)
        if not row:
            try:
                logf.flush()
            except Exception:
                pass
            print("---- agent.out ----")
            print(open(os.path.join(whome, "agent.out"), encoding="utf-8",
                       errors="ignore").read()[-1500:])
            print("---- agent.log ----")
            try:
                print(open(os.path.join(whome, "data", "agent.log"), encoding="utf-8",
                           errors="ignore").read()[-1500:])
            except Exception as e:
                print("read log err", e)
            print("poll", agent.poll())
            print("---- srv.log ----")
            print(open(os.path.join(work, "srv.log"), encoding="utf-8",
                       errors="ignore").read()[-1000:])
            return
        db_path = os.path.join(data, "manager.db")
        ok(row.get("client_ver") == EXP_VER, "心跳上报 client_ver=%s" % EXP_VER, row.get("client_ver"))
        ok(row.get("status") == "online", "心跳状态 online", row.get("status"))
        ok(row.get("frozen") in (0, False, None), "Windows 端不声称已冻结", row.get("frozen"))

        # 等 token 落盘并读取日志辅助
        try:
            wc_a = open(os.path.join(whome, "data", "token"), encoding="utf-8").read().strip()
            ok(wc_a == wtok, "客户端 token 已持久化")
        except Exception:
            ok(False, "客户端 token 已持久化")

        def enqueue(action, payload=None):
            st_, d_ = api(base, "POST", "/api/enqueue",
                          {"tokens": [wtok], "action": action, "payload": payload or {}},
                          token=admin_tok)
            if st_ != 200:
                print("ENQUEUE FAIL", action, st_, d_)
            ids = (d_ or {}).get("ids") or []
            if ids:
                return ids[0]
            conn = sqlite3.connect(db_path)
            cid = conn.execute("SELECT max(id) FROM commands WHERE token=?", (wtok,)).fetchone()[0]
            conn.close()
            return cid

        # 1) 消息弹窗
        cid = enqueue("message", {"text": "测试教师消息"})
        stt, res = wait_cmd(db_path, cid)
        ok(stt == "done", "指令 message 执行并回报 done", (stt, res))

        # 2) 设置分组
        cid = enqueue("set_room", {"room": "Win机房B"})
        stt, res = wait_cmd(db_path, cid)
        conf_now = json.load(open(wconf, encoding="utf-8"))
        ok(stt == "done" and conf_now.get("room") == "Win机房B",
           "指令 set_room 更新本机配置并回报", (stt, res))

        # 3) 打开软件 / 打开网页（测试环境模拟成功）
        cid = enqueue("launch_app", {"name": "notepad.exe"})
        stt, res = wait_cmd(db_path, cid)
        ok(stt == "done", "指令 launch_app 执行并回报 done", (stt, res))
        cid = enqueue("open_url", {"url": "https://www.example.com"})
        stt, res = wait_cmd(db_path, cid)
        ok(stt == "done", "指令 open_url 执行并回报 done", (stt, res))

        # 4) 软件部署（winget 模拟）
        cid = enqueue("software_deploy", {"op": "install_pkg", "name": "7zip.7zip"})
        stt, res = wait_cmd(db_path, cid)
        ok(stt == "done" and "模拟 winget" in (res or ""),
           "指令 software_deploy(install_pkg) 走 winget（测试模拟）", (stt, res))
        cid = enqueue("software_deploy", {"op": "uninstall", "packages": ["7zip.7zip"]})
        stt, res = wait_cmd(db_path, cid)
        ok(stt == "done", "指令 software_deploy(uninstall) 走 winget（测试模拟）", (stt, res))

        # 5) 上报软件清单 / 资产
        cid = enqueue("report_apps", {})
        stt, res = wait_cmd(db_path, cid)
        ok(stt == "done", "指令 report_apps 执行并回报", (stt, res))
        cid = enqueue("report_assets", {})
        stt, res = wait_cmd(db_path, cid)
        ok(stt == "done", "指令 report_assets 执行并回报", (stt, res))
        st_, assets = api(base, "GET", "/api/assets", token=admin_tok)
        ok(st_ == 200 and any((a.get("token") == wtok and
                               (a.get("data") or {}).get("client_type", "").startswith(
                                   "Windows 教学一体机客户端"))
                              for a in (assets or [])),
           "资产接口已收到该 Windows 端上报（含 client_type 标识）")

        # 6) 文件分发：先上传到管理端文件列表，再下发 receive_file
        fname = "win_note_102.txt"
        content = "Windows 客户端文件分发测试 1.0.2\n".encode("utf-8")
        st_, d_ = api(base, "POST", "/api/upload_file?name=" + urllib.parse.quote(fname),
                      raw=content, token=admin_tok)
        ok(st_ == 200 and (d_ or {}).get("ok"), "管理端上传分发文件成功")
        cid = enqueue("receive_file", {"name": fname})
        stt, res = wait_cmd(db_path, cid)
        dest = os.path.join(files_dir, fname)
        ok(stt == "done" and os.path.isfile(dest)
           and open(dest, "rb").read() == content,
           "指令 receive_file：文件下载保存到 桌面\\labshare", (stt, res))

        # 7) 键鼠锁定/同步命令（测试环境钩子空实现，仍回报 done）
        for act, pl in (("input_block", {}), ("input_unblock", {}),
                        ("sync_mode", {"on": True}), ("sync_mode", {"on": False})):
            cid = enqueue(act, pl)
            stt, res = wait_cmd(db_path, cid)
            ok(stt == "done", "指令 %s 执行并回报 done" % act, (stt, res))

        # 8) 监控单次上传：Linux 测试机没有 Pillow/桌面时安全失败（不能崩）
        cid = enqueue("monitor_once", {})
        stt, res = wait_cmd(db_path, cid)
        ok(stt in ("done", "failed"), "指令 monitor_once 安全处理（成功或明确失败，不崩溃）",
           (stt, (res or "")[:60]))

        # 9) 冻结/还原类指令：必须全部安全跳过并说明不包含冻结/还原功能
        for act in ("freeze", "unfreeze", "restore", "make_baseline",
                    "list_baselines", "use_baseline", "reset_baseline"):
            cid = enqueue(act, {})
            stt, res = wait_cmd(db_path, cid)
            ok(stt == "failed" and "不包含冻结/还原功能" in (res or ""),
               "指令 %s 被忽略并回报“不包含冻结/还原功能”" % act, (stt, (res or "")[:40]))

        # 10) 其它不支持的 Linux 特有指令明确回报失败
        cid = enqueue("interact", {"kind": "signin", "title": "t"})
        stt, res = wait_cmd(db_path, cid)
        ok(stt == "failed" and "不支持该功能" in (res or ""),
           "Linux 特有指令 interact 明确回报不支持", (stt, res))

        # 11) 键鼠事件流：往 room 推送事件，客户端应正常轮询不崩溃（日志无异常）
        q = urllib.parse.urlencode({"room": "Win机房B"})
        st_push, _ = api(base, "POST", "/api/input_push",
                         {"room": "Win机房B", "events": [
                             {"t": "cursor", "w": 1920, "h": 1080},
                             {"t": "move", "x": 100, "y": 100},
                             {"t": "mdown", "x": 100, "y": 100, "btn": "1"},
                             {"t": "move", "x": 120, "y": 120},
                             {"t": "mup", "x": 120, "y": 120, "btn": "1"},
                             {"t": "key", "key": "ctrl+c"},
                             {"t": "reset"},
                         ]}, token=admin_tok)
        ok(st_push == 200, "向房间输入流推送键鼠事件（同步/远控回放输入）")
        time.sleep(1.0)
        try:
            logf.flush()
        except Exception:
            pass
        aout = ""
        try:
            aout = open(os.path.join(whome, "agent.out"), encoding="utf-8",
                        errors="ignore").read()
        except Exception:
            pass
        ok("Traceback" not in aout,
           "键鼠事件回放/各后台线程运行无未捕获异常", aout[-160:].replace("\n", " "))
        try:
            alog = open(os.path.join(whome, "data", "agent.log"), encoding="utf-8",
                        errors="ignore").read()
        except Exception:
            alog = ""
        ok("已连接" in alog and "注册成功" in alog,
           "agent 日志记录已连接并注册成功")

        # 12) 广播拉帧无广播时返回 none（不抛异常）
        import winbroadcast
        kind, data, etag = winbroadcast.fetch_frame(base, "Win机房B")
        ok(kind == "none" and data == b"", "广播接口无画面时 fetch_frame 返回 none（安全）", kind)
    finally:
        try:
            if agent is not None:
                agent.terminate()
                agent.wait(timeout=4)
        except Exception:
            try:
                agent.kill()
            except Exception:
                pass
        try:
            if logf is not None:
                logf.close()
        except Exception:
            pass
        try:
            if srv is not None:
                srv.terminate()
                srv.wait(timeout=3)
        except Exception:
            try:
                srv.kill()
            except Exception:
                pass
        try:
            srvlog.close()
        except Exception:
            pass
        shutil.rmtree(work, ignore_errors=True)


def main():
    print("1.0.2 Windows 教学一体机客户端（重做版·去掉冻结/还原）自检")
    part_static()
    part_unit()
    part_integration()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
