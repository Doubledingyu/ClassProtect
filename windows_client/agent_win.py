# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""课堂管理系统系统 - Windows 教学一体机客户端 Agent（1.0.8）。

功能（与手册 2.3 一致）：
  - 自动注册/心跳接入管理端（按 token 识别本机）；
  - 接收并执行教师端指令：教师消息弹窗、锁屏/解锁（含黑屏静默）、批量打开软件/网页、
    屏幕广播接收（全屏窗口）、键鼠同步 / 单机远程控制回放（SendInput）、
    监控截图上传、资产信息采集上报、远程关机/重启、
    软件批量安装/更新/卸载（winget）、文件分发（桌面\\labshare）；
  - 不包含冻结/还原功能：本客户端没有还原点/冻结/解冻/还原实现，管理端若误发
    相关指令会安全跳过并回报“Windows 一体机不包含冻结/还原功能，已忽略该指令”。

配置：同目录 labprotect.conf（setup_gui.py 生成）
数据：同目录 data/（token、日志、指令去重记录等）
"""
import argparse
import filecmp
import io
import os
import re
import shutil
import signal
import socket
import sys
import threading
import time
import urllib.parse

import wincommon as wc
import winassets
import wininput
import winsetup_lib as wsl
from wincommon import log

HB_INTERVAL = float(os.environ.get("LABPROTECT_WIN_HB", "3.0") or 3.0)
IS_TEST = os.environ.get("LABPROTECT_WIN_TEST") == "1"
NO_SPAWN = IS_TEST or os.environ.get("LABPROTECT_WIN_NO_SPAWN") == "1"

STOP = threading.Event()
_INJ = wininput.Injector()
_SYNC = {"on": False, "ts": 0.0, "blocker": None}
_LOCKER = {"proc": None}
_BC = {"proc": None, "token": "", "last_log": None}
_BLOCK_RC = wininput.InputBlocker()
_RC_STATE = {"since": 0, "src": None, "pressed": set()}
_ROOM_STATE = {"since": 0, "src": None, "pressed": set()}

_CMDS_LOCK = threading.Lock()
_CMDS_RUNNING = set()
_DONE_LOCK = threading.RLock()    # _mark_done 里会调 _load_done，需要可重入
_DONE_CACHE = None

FREEZE_ACTIONS = ("freeze", "unfreeze", "restore", "make_baseline",
                  "list_baselines", "use_baseline", "reset_baseline")
UNSUPPORTED_ACTIONS = ("interact", "exam_paper", "exam_close", "board_show",
                       "board_hide", "cinema_play", "cinema_stop", "collect_file",
                       "system_update", "usb_off", "usb_on", "mute_off", "mute_on",
                       "web_block", "web_unblock", "app_block", "app_unblock",
                       "net_off", "net_on", "exam_mode", "exam_off", "set_ip")


# ---------------- 单实例 ----------------
_MUTEX = {"handle": None}


def acquire_single_instance():
    """保证同时只跑一个 agent（Windows 用命名互斥体，其他系统用文件锁）。"""
    wc.ensure_dirs()
    if wc.IS_WIN:
        try:
            import ctypes
            h = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\ClassProtectWinAgent")
            last_err = ctypes.windll.kernel32.GetLastError()
            if last_err == 183:  # ERROR_ALREADY_EXISTS
                return False
            _MUTEX["handle"] = h
            return True
        except Exception:
            return True
    try:
        import fcntl
        f = open(os.path.join(wc.DATA_DIR, "agent.lock"), "w")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            f.close()
            return False
        _MUTEX["handle"] = f
        return True
    except Exception:
        return True


# ---------------- 指令去重持久化 ----------------
def _done_file():
    return wc.DONE_CMDS_FILE


def _load_done():
    global _DONE_CACHE
    with _DONE_LOCK:
        if _DONE_CACHE is not None:
            return _DONE_CACHE
        try:
            with open(_done_file(), "r", encoding="utf-8") as f:
                d = json.load(f)
            _DONE_CACHE = d if isinstance(d, dict) else {}
        except Exception:
            _DONE_CACHE = {}
        return _DONE_CACHE


def _mark_done(cid, status, result):
    if cid is None:
        return
    with _DONE_LOCK:
        d = _load_done()
        d[str(cid)] = {"status": status, "result": str(result or "")[:500], "ts": time.time()}
        if len(d) > 500:
            for k in sorted(d.keys(), key=lambda x: d[x].get("ts", 0))[:len(d) - 400]:
                d.pop(k, None)
        try:
            wc.ensure_dirs()
            tmp = _done_file() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, _done_file())
        except Exception:
            pass


# ---------------- 网络：注册 / 心跳 / 回报 ----------------
def register(server, token, conf):
    body = {
        "token": token,
        "hostname": socket.gethostname(),
        "serial": winassets.serial_number(),
        "mac": wc.local_mac(),
        "ip": wc.local_ip(server),
        "os_info": winassets.os_pretty(),
        "room": conf.get("room") or "机房1",
        "secret": conf.get("secret") or "",
        "apps": winassets.installed_apps(),
    }
    st, d = wc.http_json(server, "POST", "/api/register", body, timeout=10)
    if st == 200 and d.get("ok"):
        if d.get("auth_hash"):
            wc.save_auth_hash(d["auth_hash"])
        return True, d
    return False, {"status": st, "error": d.get("error") or ("HTTP %d" % st)}


def heartbeat(server, token, secret):
    hb = {
        "token": token,
        "ip": wc.local_ip(server),
        "frozen": False,      # Windows 客户端无冻结/还原功能，始终上报未冻结
        "sleeping": False,
        "client_ver": wc.app_version(),
    }
    try:
        hb.update(winassets.resource_usage())
    except Exception:
        pass
    return wc.signed_post_json(server, secret, token, "/api/heartbeat", hb, timeout=8)


def report(server, secret, token, cmd_id, status, result):
    _mark_done(cmd_id, status, result)
    try:
        st, d = wc.signed_post_json(server, secret, token, "/api/report",
                                    {"token": token, "cmd_id": cmd_id,
                                     "status": status, "result": str(result or "")[:500]},
                                    timeout=10)
        if st != 200 or not d.get("ok"):
            log("回报指令 %s 结果失败：HTTP %s %s" %
                (cmd_id, st, (d or {}).get("error") or ""))
    except Exception as e:
        log("回报指令 %s 结果失败: %s" % (cmd_id, e))


def report_apps(server, secret, token, force=False):
    apps = winassets.installed_apps(force=force)
    try:
        st, d = wc.signed_post_json(server, secret, token, "/api/apps_report",
                                    {"token": token, "apps": apps}, timeout=15)
        if st == 200 and d.get("ok"):
            return True, "已上报 %d 个已安装软件" % len(apps)
        return False, "上报软件清单失败：%s" % (d.get("error") or ("HTTP %d" % st))
    except Exception as e:
        return False, "上报软件清单失败：%s" % e


def report_assets(server, token):
    a = winassets.collect_assets()
    try:
        st, d = wc.http_json(server, "POST", "/api/assets",
                             {"token": token, "data": a}, timeout=20)
        if st == 200:
            return True, "资产信息已上报"
        return False, "上报失败 HTTP %d" % st
    except Exception as e:
        return False, "上报资产失败：%s" % e


def notify_offline(server, secret, token):
    try:
        wc.signed_post_json(server, secret, token, "/api/offline", {"token": token}, timeout=3)
    except Exception:
        pass


# ---------------- 屏幕捕获 / 监控上传 ----------------
def capture_jpeg(width=0, quality=75):
    """截取主屏并返回 JPEG 字节。依赖 Pillow（ImageGrab）；缺组件时返回 (None, 原因)。"""
    try:
        from PIL import ImageGrab
    except Exception as e:
        return None, "缺少 Pillow（请重新双击 1_双击安装.bat 安装组件）：%s" % e
    try:
        im = ImageGrab.grab()
        if im is None:
            return None, "截屏失败"
        if width and int(width) > 0 and im.width > int(width):
            h = max(1, int(round(im.height * float(width) / float(im.width))))
            im = im.resize((int(width), h), getattr(__import__("PIL.Image", fromlist=["Image"]),
                                                   "LANCZOS", 1))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=int(quality or 75))
        return buf.getvalue(), ""
    except Exception as e:
        return None, "截屏异常：%s" % e


def monitor_upload(server, token, width=0, quality=85):
    jpg, why = capture_jpeg(width=width, quality=quality)
    if not jpg:
        return False, why or "截屏失败"
    try:
        st, _d = wc.http_request(server, "POST",
                                 "/api/monitor?token=" + urllib.parse.quote(token),
                                 raw=jpg, headers={"Content-Type": "image/jpeg"},
                                 timeout=20)
        if st == 200:
            return True, "截图已上传"
        return False, "上传截图失败 HTTP %d" % st
    except Exception as e:
        return False, "上传截图失败：%s" % e


def capture_loop():
    """按管理端要求采屏上传（缩略图/高清/转播源共用一条线程）。"""
    time.sleep(0.8)
    last_shot = 0.0
    no_pil_logged = False
    while not STOP.is_set():
        conf = wc.load_conf()
        server = conf.get("server") or ""
        if not wc.conf_valid(conf):
            time.sleep(1.5)
            continue
        token = wc.get_token()
        try:
            st, d = wc.http_json(server, "GET",
                                 "/api/monitor_flag?token=" + urllib.parse.quote(token),
                                 timeout=4)
            if st != 200:
                time.sleep(1.5)
                continue
        except Exception:
            time.sleep(1.5)
            continue
        live = bool(d.get("live"))
        on = bool(d.get("on", True))
        hd = bool(d.get("hd"))
        bcast = bool(d.get("broadcast"))
        if live:
            width = int(d.get("live_width") or 1920)
            quality = int(d.get("live_quality") or 82)
            interval = float(d.get("interval") or 0.45)
        elif bcast:
            last_shot = 0.0
            time.sleep(1.0)
            continue
        elif on and hd:
            width = int(d.get("hd_width") or 2560)
            quality = int(d.get("hd_quality") or 90)
            interval = float(d.get("interval") or 0.15)
        elif on:
            width, quality, interval = 480, 45, float(d.get("interval") or 1.5)
        else:
            last_shot = 0.0
            time.sleep(1.5)
            continue
        due = last_shot + interval * 0.95
        wait = due - time.time()
        if wait > 0:
            time.sleep(min(wait, interval + 0.2))
            if time.time() < due:
                continue
        last_shot = time.time()
        ok, msg = monitor_upload(server, token, width=width, quality=quality)
        if not ok and "Pillow" in msg and not no_pil_logged:
            no_pil_logged = True
            log("画面采集不可用：" + msg)
            time.sleep(5.0)
        elif not ok:
            time.sleep(1.0)


# ---------------- 广播接收窗口 ----------------
def _bc_running():
    p = _BC.get("proc")
    if p is not None:
        if p.poll() is None:
            return True
        _BC["proc"] = None
    pid = wc.read_pid_file(wc.BROADCAST_PID_FILE)
    return bool(pid and wc.pid_alive(pid))


def start_broadcast(server, room):
    if _bc_running():
        return True
    if NO_SPAWN:
        return True
    p = wc.spawn_detached([sys.executable, wc.BROADCAST_SCRIPT,
                           "--server", server, "--room", room])
    if p is not None:
        _BC["proc"] = p
        try:
            wc.write_pid_file(wc.BROADCAST_PID_FILE, p.pid)
        except Exception:
            pass
        return True
    return False


def stop_broadcast():
    p = _BC.get("proc")
    if p is not None:
        if p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
        _BC["proc"] = None
    pid = wc.read_pid_file(wc.BROADCAST_PID_FILE)
    if pid and wc.pid_alive(pid):
        wc.kill_pid(pid)
    try:
        if os.path.exists(wc.BROADCAST_PID_FILE):
            os.remove(wc.BROADCAST_PID_FILE)
    except Exception:
        pass


def broadcast_flag_loop():
    while not STOP.is_set():
        conf = wc.load_conf()
        server = conf.get("server") or ""
        room = conf.get("room") or "机房1"
        if not wc.conf_valid(conf):
            time.sleep(2.0)
            continue
        token = wc.get_token()
        try:
            q = urllib.parse.urlencode({"room": room, "token": token})
            st, d = wc.http_json(server, "GET", "/api/broadcast_flag?" + q, timeout=4)
            if st == 200:
                on = bool(d.get("broadcast"))
                local = bool(d.get("local"))
                src = str(d.get("live_token") or "")
                running = _bc_running()
                state = (on, bool(src), running, local)
                if state != _BC["last_log"]:
                    _BC["last_log"] = state
                    log("广播状态 on=%s source=%s viewer=%s" % (
                        on, "student" if src else "teacher", "running" if running else "stopped"))
                if local:
                    if running:
                        stop_broadcast()
                elif on and src and src == token:
                    # 本机是被转播源：不打开接收窗口（避免无限镜像）
                    if running:
                        stop_broadcast()
                elif on:
                    if not running:
                        start_broadcast(server, room)
                elif running:
                    stop_broadcast()
        except Exception:
            pass
        time.sleep(2.0)


# ---------------- 锁屏 / 消息 / 关闭软件 ----------------
def _locker_running():
    p = _LOCKER.get("proc")
    if p is not None and p.poll() is None:
        return True
    _LOCKER["proc"] = None
    pid = wc.read_pid_file(wc.LOCKER_PID_FILE)
    return bool(pid and wc.pid_alive(pid))


def stop_locker():
    p = _LOCKER.get("proc")
    if p is not None and p.poll() is None:
        try:
            p.terminate()
        except Exception:
            pass
    _LOCKER["proc"] = None
    pid = wc.read_pid_file(wc.LOCKER_PID_FILE)
    if pid and wc.pid_alive(pid):
        wc.kill_pid(pid)
    try:
        if os.path.exists(wc.LOCKER_PID_FILE):
            os.remove(wc.LOCKER_PID_FILE)
    except Exception:
        pass


def start_locker(black=False, text=""):
    stop_locker()
    if NO_SPAWN:
        return True, ("已黑屏（测试环境）" if black else "已锁屏（测试环境）")
    args = [sys.executable, wc.LOCKER_SCRIPT, "--lock", "--pidfile", wc.LOCKER_PID_FILE]
    if black:
        args.append("--black")
    if text:
        args += ["--text", str(text)[:200]]
    p = wc.spawn_detached(args)
    if p is None:
        return False, "启动锁屏窗口失败"
    _LOCKER["proc"] = p
    try:
        wc.write_pid_file(wc.LOCKER_PID_FILE, p.pid)
    except Exception:
        pass
    return True, ("已黑屏" if black else "已锁屏")


def message_box(text):
    text = str(text or "").strip()
    if NO_SPAWN:
        log("（测试）消息弹窗：%s" % text[:60])
        return True, "消息已发送"
    p = wc.spawn_detached([sys.executable, wc.LOCKER_SCRIPT, "--message", text[:1000]])
    if p is None:
        return False, "弹出消息窗口失败"
    return True, "消息已弹出"


def close_software():
    if not wc.IS_WIN:
        return True, "非 Windows：跳过关闭软件"
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        skip_exe = {"explorer.exe", "python.exe", "pythonw.exe", "shellexperiencehost.exe",
                    "searchhost.exe", "startmenuexperiencehost.exe", "textinputhost.exe",
                    "systemsettings.exe", "taskmgr.exe", "lockapp.exe",
                    "applicationframehost.exe", "dwm.exe", "csrss.exe"}
        mypid = os.getpid()
        closed = []

        def cb(hwnd, lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                if user32.GetWindowTextLengthW(hwnd) <= 0:
                    return True
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == mypid:
                    return True
                h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid.value)
                if h:
                    buf = ctypes.create_unicode_buffer(260)
                    size = wintypes.DWORD(260)
                    if ctypes.windll.kernel32.QueryFullProcessImageNameW(
                            h, 0, buf, ctypes.byref(size)):
                        if os.path.basename(buf.value).lower() in skip_exe:
                            ctypes.windll.kernel32.CloseHandle(h)
                            return True
                    ctypes.windll.kernel32.CloseHandle(h)
                user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                closed.append(pid.value)
            except Exception:
                pass
            return True

        user32.EnumWindows(EnumProc(cb), 0)
        return True, "已通知 %d 个窗口关闭" % len(closed)
    except Exception as e:
        return False, "关闭软件失败：%s" % e


# ---------------- 键鼠同步 / 单机远控 ----------------
def sync_mode(on):
    on = bool(on)
    if on:
        _SYNC["on"] = True
        _SYNC["ts"] = time.time()
        if _SYNC["blocker"] is None:
            _SYNC["blocker"] = wininput.InputBlocker()
        ok = False
        try:
            ok = _SYNC["blocker"].start(allow_injected=True)
        except Exception as e:
            log("键鼠同步锁定物理键鼠失败: %s" % e)
        if ok:
            return True, "键鼠同步已开始（已锁定学生键鼠）"
        return True, "键鼠同步已开始（未能锁定物理键鼠，仍会回放教师键鼠）"
    _SYNC["on"] = False
    _SYNC["ts"] = 0.0
    try:
        if _SYNC["blocker"] is not None:
            _SYNC["blocker"].stop()
    except Exception:
        pass
    _INJ.release_all()
    return True, "键鼠同步已结束，键鼠已恢复"


def sync_watchdog():
    if not _SYNC["on"]:
        return False
    if time.time() - float(_SYNC["ts"] or 0.0) > 12:
        sync_mode(False)
        log("键鼠同步超过 12 秒无教师端信号（可能断网/管理端退出），已自动恢复学生键鼠")
        return True
    return False


def input_control(block):
    if block:
        ok = False
        try:
            ok = _BLOCK_RC.start(allow_injected=True)
        except Exception as e:
            log("禁用键鼠钩子失败: %s" % e)
        if ok:
            return True, "已禁用物理键鼠（老师远程控制仍可用）"
        return True, "已尝试禁用键鼠（系统不支持钩子时可能无效）"
    try:
        _BLOCK_RC.stop()
    except Exception:
        pass
    _INJ.release_all()
    return True, "已恢复键鼠"


def _poll_loop(kind, stop_state=None):
    """键鼠事件轮询回放：kind='rc'（按本机 token）或 'room'（按功能室）。"""
    state = _RC_STATE if kind == "rc" else _ROOM_STATE
    last_ok = time.time()
    released_on_fail = False
    # 首次对齐到最新序号（避免回放历史堆积事件）
    try:
        conf = wc.load_conf()
        server = conf.get("server") or ""
        token = wc.get_token()
        if kind == "rc":
            q = urllib.parse.urlencode({"token": token})
        else:
            q = urllib.parse.urlencode({"room": conf.get("room") or "机房1"})
        if wc.conf_valid(conf):
            st, d = wc.http_json(server, "GET", "/api/input_state?" + q, timeout=5)
            if st == 200:
                state["since"] = int(d.get("seq") or 0)
    except Exception:
        pass
    while not STOP.is_set():
        conf = wc.load_conf()
        server = conf.get("server") or ""
        if not wc.conf_valid(conf):
            time.sleep(0.5)
            continue
        token = wc.get_token()
        poll_ok = False
        try:
            if kind == "rc":
                q = urllib.parse.urlencode({"token": token, "since": state["since"], "wait": "1.5"})
            else:
                q = urllib.parse.urlencode({"room": conf.get("room") or "机房1",
                                            "since": state["since"], "wait": "1.5"})
            st, d = wc.http_json(server, "GET", "/api/input_poll?" + q, timeout=6)
            if st == 200:
                poll_ok = True
                seq = int(d.get("seq") or 0)
                if seq < int(state.get("since") or 0):
                    state["since"] = 0
                    continue
                evs = d.get("events") or []
                if evs:
                    if _SYNC["on"]:
                        _SYNC["ts"] = time.time()
                    state["since"] = wininput.replay_events(evs, state, _INJ)
        except Exception:
            pass
        if poll_ok:
            last_ok = time.time()
            released_on_fail = False
        elif not released_on_fail and (time.time() - last_ok) > 3.0:
            # 管理端断开/崩溃/断网：老师按着的鼠标键不会再有 mup 过来，补发抬起
            released_on_fail = True
            state["pressed"] = set()
            _INJ.release_all()
        sync_watchdog()
        if not poll_ok:
            time.sleep(0.06)
    _INJ.release_all()


def rc_loop():
    _poll_loop("rc")


def input_sync_loop():
    _poll_loop("room")


# ---------------- 文件分发 / 软件部署 / 打开程序 ----------------
def receive_file(server, name):
    safe = os.path.basename(str(name or "").strip())
    if not safe or safe in (".", ".."):
        return False, "非法文件名"
    desk = os.environ.get("LABPROTECT_WIN_FILES_DIR", "").strip()
    if not desk:
        home = os.path.expanduser("~")
        d1 = os.path.join(home, "Desktop", "labshare")
        d2 = os.path.join(home, "桌面", "labshare")
        desk = d1 if (wc.IS_WIN and os.path.isdir(os.path.join(home, "Desktop"))) else (
            d2 if os.path.isdir(os.path.join(home, "桌面")) else d1)
    try:
        os.makedirs(desk, exist_ok=True)
    except Exception as e:
        return False, "无法创建目录 %s：%s" % (desk, e)
    tmp = os.path.join(desk, ".lp_recv_%d.part" % os.getpid())
    ok, msg = wc.download_to_file(
        server, "/api/download_file?name=" + urllib.parse.quote(safe), tmp, timeout=900)
    if not ok:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False, "接收老师文件失败：%s" % msg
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
    try:
        os.replace(tmp, dest)
    except Exception as e:
        try:
            os.remove(tmp)
        except Exception:
            pass
        return False, "保存文件失败：%s" % e
    return True, "文件已保存到桌面\\labshare：%s" % os.path.basename(dest)


def _winget(args, timeout=900):
    if not wc.IS_WIN:
        if IS_TEST:
            return True, "测试环境：模拟 winget %s" % " ".join(args[:5])
        return False, "仅 Windows 支持 winget"
    exe = shutil.which("winget") or shutil.which("winget.exe")
    if not exe:
        return False, "本机没有 winget（可在 Microsoft Store 安装“应用安装程序”，或改用离线安装包）"
    rc, out = wc.run_hidden([exe] + list(args), timeout=timeout)
    tail = (out or "").strip()[-300:]
    if rc == 0:
        return True, "winget 完成"
    return False, "winget 失败(rc=%d)：%s" % (rc, tail or "无输出")


def _pkg_selector(name):
    n = str(name or "").strip()
    if "." in n and " " not in n:
        return ["--id", n, "-e"]
    return ["--name", n]


def _winget_install_common():
    return ["--silent", "--accept-package-agreements", "--accept-source-agreements",
            "--disable-interactivity"]


def software_deploy(payload):
    payload = payload or {}
    op = str(payload.get("op") or "")
    common = _winget_install_common()
    if op == "install_pkg":
        name = str(payload.get("name") or "").strip()
        if not name:
            return False, "未指定要安装的软件"
        ok, msg = _winget(["install"] + _pkg_selector(name) + common)
        return ok, ("已安装 %s：%s" % (name, msg)) if ok else msg
    if op in ("install_apt", "install"):
        pkgs = payload.get("packages") or ([payload.get("name")] if payload.get("name") else [])
        pkgs = [str(x).strip() for x in pkgs if str(x).strip()]
        if not pkgs:
            return False, "未指定要安装的软件"
        res = []
        all_ok = True
        for p in pkgs[:12]:
            ok, msg = _winget(["install"] + _pkg_selector(p) + common)
            all_ok = all_ok and ok
            res.append("%s：%s" % (p, "完成" if ok else msg))
        return all_ok, "；".join(res)[:400]
    if op == "upgrade":
        pkgs = [str(x).strip() for x in (payload.get("packages") or []) if str(x).strip()]
        if pkgs:
            res = []
            all_ok = True
            for p in pkgs[:12]:
                ok, msg = _winget(["upgrade"] + _pkg_selector(p) + common)
                all_ok = all_ok and ok
                res.append("%s：%s" % (p, "完成" if ok else msg))
            return all_ok, "；".join(res)[:400]
        return _winget(["upgrade", "--all"] + common)
    if op == "uninstall":
        pkgs = [str(x).strip() for x in (payload.get("packages") or []) if str(x).strip()]
        if payload.get("name"):
            pkgs.append(str(payload.get("name")).strip())
        if not pkgs:
            return False, "未指定要卸载的软件"
        res = []
        all_ok = True
        for p in pkgs[:12]:
            ok, msg = _winget(["uninstall"] + _pkg_selector(p) +
                              ["--silent", "--disable-interactivity"])
            all_ok = all_ok and ok
            res.append("%s：%s" % (p, "完成" if ok else msg))
        return all_ok, "；".join(res)[:400]
    return False, "未知软件操作: %s" % op


def launch_app(name):
    name = str(name or "").strip().strip('"')
    if not name:
        return False, "未指定程序"
    if not wc.IS_WIN:
        if IS_TEST:
            return True, "测试环境：模拟打开 %s" % name
        return False, "仅 Windows 支持打开程序"
    try:
        os.startfile(name)      # 支持 exe/lnk/文件名（走 ShellExecute）
        return True, "已打开 %s" % name
    except Exception as e:
        rc, out = wc.run_hidden('start "" "%s"' % name.replace('"', ""), shell=True, timeout=8)
        if rc == 0:
            return True, "已打开 %s" % name
        return False, "打开失败：%s（%s）" % (e, (out or "")[:120])


def open_url(url):
    url = str(url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return False, "只允许打开 http/https 网址"
    if not wc.IS_WIN:
        if IS_TEST:
            return True, "测试环境：模拟打开网址 %s" % url
        return False, "仅 Windows 支持打开网页"
    try:
        import webbrowser
        webbrowser.open(url, new=2)
        return True, "已打开网页：%s" % url
    except Exception as e:
        return False, "打开网页失败：%s" % e


# ---------------- 指令执行 ----------------
def execute(server, token, cmd):
    action = str(cmd.get("action") or "")
    payload = cmd.get("payload") or {}
    if not isinstance(payload, dict):
        payload = {}
    try:
        # 冻结/还原：Windows 一体机不包含这些功能，直接说明并忽略（不做任何还原点/冻结操作）
        if action in FREEZE_ACTIONS:
            return False, "Windows 一体机不包含冻结/还原功能，已忽略该指令（%s）；如需防篡改请使用还原卡或第三方还原软件" % action
        if action in UNSUPPORTED_ACTIONS:
            return False, "Windows 一体机不支持该功能：%s" % action
        if action == "shutdown":
            notify_offline(server, wc.load_conf().get("secret") or "", token)
            report(server, wc.load_conf().get("secret") or "", token,
                   cmd.get("id"), "done", "关机指令已下发")
            time.sleep(0.4)
            if wc.IS_WIN:
                wc.run_hidden(["shutdown", "/s", "/t", "0", "/f"], timeout=5)
            else:
                log("（测试）模拟关机")
            return None, None   # 已回报
        if action == "reboot":
            notify_offline(server, wc.load_conf().get("secret") or "", token)
            report(server, wc.load_conf().get("secret") or "", token,
                   cmd.get("id"), "done", "重启指令已下发")
            time.sleep(0.4)
            if wc.IS_WIN:
                wc.run_hidden(["shutdown", "/r", "/t", "0", "/f"], timeout=5)
            else:
                log("（测试）模拟重启")
            return None, None
        if action == "lock_screen":
            return start_locker(False, "")
        if action == "unlock_screen":
            stop_locker()
            return True, "已解锁"
        if action == "black_screen":
            return start_locker(True, payload.get("text", ""))
        if action == "unblack_screen":
            stop_locker()
            return True, "已解除黑屏"
        if action == "message":
            return message_box(payload.get("text", ""))
        if action == "launch_app":
            return launch_app(payload.get("name", ""))
        if action == "open_url":
            return open_url(payload.get("url", ""))
        if action == "close_software":
            return close_software()
        if action == "receive_file":
            return receive_file(server, payload.get("name", ""))
        if action == "software_deploy":
            return software_deploy(payload)
        if action == "install_pkg":
            return software_deploy({"op": "install_pkg", "name": payload.get("name", "")})
        if action == "install_apt":
            return software_deploy({"op": "install_apt", "packages": payload.get("packages", [])})
        if action == "uninstall":
            return software_deploy({"op": "uninstall", "packages": payload.get("packages", [])})
        if action == "set_room":
            conf = wc.load_conf()
            new_room = str(payload.get("room") or "机房1").strip() or "机房1"
            wc.save_conf(conf.get("server") or "", new_room, conf.get("secret") or "")
            return True, "分组已更新: " + new_room
        if action == "report_apps":
            return report_apps(server, wc.load_conf().get("secret") or "", token, force=True)
        if action == "report_assets":
            return report_assets(server, token)
        if action == "monitor_once":
            return monitor_upload(server, token)
        if action == "sync_mode":
            return sync_mode(bool(payload.get("on")))
        if action == "input_block":
            return input_control(True)
        if action == "input_unblock":
            return input_control(False)
        return False, "Windows 一体机不支持该命令: %s" % action
    except Exception as e:
        return False, "执行异常: %s" % e


def run_command(server, token, cmd):
    """同一条指令只执行一次（跨重启生效），执行完回报 /api/report。"""
    cid = cmd.get("id")
    with _CMDS_LOCK:
        if cid in _CMDS_RUNNING:
            return False
        done = _load_done().get(str(cid)) if cid is not None else None
        if done is None:
            _CMDS_RUNNING.add(cid)
    secret = wc.load_conf().get("secret") or ""
    if done is not None:
        # 上次已执行但可能回报失败：只补回报，不重放动作
        try:
            wc.signed_post_json(server, secret, token, "/api/report",
                                {"token": token, "cmd_id": cid,
                                 "status": done.get("status", "done"),
                                 "result": done.get("result", "")}, timeout=10)
        except Exception:
            pass
        return False

    def _go():
        try:
            ok, msg = execute(server, token, cmd)
            if ok is None:
                return      # 已在 execute 内回报（关机/重启）
            report(server, secret, token, cid, "done" if ok else "failed", msg)
        except Exception as e:
            try:
                report(server, secret, token, cid, "failed", "执行异常: %s" % e)
            except Exception:
                pass
        finally:
            with _CMDS_LOCK:
                _CMDS_RUNNING.discard(cid)

    threading.Thread(target=_go, daemon=True, name="lp-cmd-%s" % cmd.get("action")).start()
    return True


# ---------------- 主循环 ----------------
def ensure_worker_threads():
    for name, fn in (("lp-rc", rc_loop), ("lp-sync", input_sync_loop),
                     ("lp-capture", capture_loop), ("lp-bcast", broadcast_flag_loop)):
        threading.Thread(target=fn, name=name, daemon=True).start()


def main_loop():
    registered = False
    last_reg = 0.0
    warn_ts = 0.0
    reg_warn_ts = 0.0
    while not STOP.is_set():
        conf = wc.load_conf()
        server = conf.get("server") or ""
        token = wc.get_token()
        secret = conf.get("secret") or ""
        if not wc.conf_valid(conf):
            if time.time() - warn_ts > 30:
                warn_ts = time.time()
                log("配置不完整（%s），请打开 ClassProtect-Setup 完成配置" % wc.CONF_PATH)
            time.sleep(2.0)
            continue
        try:
            if (not registered) or (time.time() - last_reg > 300):
                ok, d = register(server, token, conf)
                if ok:
                    registered = True
                    last_reg = time.time()
                    log("已连接 %s，注册成功 token=%s…" % (server, token[:8]))
                else:
                    registered = False
                    if time.time() - reg_warn_ts > 30:
                        reg_warn_ts = time.time()
                        log("注册失败 HTTP %s：%s" % (d.get("status"), d.get("error")))
            st, d = heartbeat(server, token, secret)
            if st == 404:
                registered = False
                if time.time() - reg_warn_ts > 30:
                    reg_warn_ts = time.time()
                    log("心跳返回 404（管理端没有这台机器的记录）：%s；将重新注册"
                        % (d.get("error") or ""))
            elif st != 200:
                if time.time() - warn_ts > 30:
                    warn_ts = time.time()
                    log("心跳异常 HTTP %s" % st)
            if st == 200:
                for cmd in (d.get("commands") or []):
                    try:
                        run_command(server, token, cmd)
                    except Exception as e:
                        log("处理指令失败: %s" % e)
            sync_watchdog()
            time.sleep(HB_INTERVAL)
        except Exception as e:
            if time.time() - warn_ts > 30:
                warn_ts = time.time()
                log("暂时无法连接管理端（%s），将持续重试" % e.__class__.__name__)
            sync_watchdog()
            time.sleep(2.0)


def _shutdown(signum=None, frame=None):
    STOP.set()
    try:
        stop_locker()
    except Exception:
        pass
    try:
        stop_broadcast()
    except Exception:
        pass
    try:
        _INJ.release_all()
    except Exception:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description="课堂管理系统 Windows 教学一体机客户端")
    ap.add_argument("--silent", action="store_true", help="后台静默运行（无控制台）")
    ap.add_argument("--version", action="store_true", help="显示版本")
    args = ap.parse_args(argv)

    if args.version:
        print(wc.app_version())
        return 0
    wc.ensure_dirs()
    if not acquire_single_instance():
        log("已有客户端在运行，本次启动退出")
        return 0
    wc.write_pid_file(wc.LOCK_FILE, os.getpid())
    log("课堂管理系统 Windows 一体机客户端已启动  version=%s  conf=%s" %
        (wc.app_version(), wc.CONF_PATH))
    try:
        signal.signal(signal.SIGINT, _shutdown)
        signal.signal(signal.SIGTERM, _shutdown)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _shutdown)
    except Exception:
        pass
    ensure_worker_threads()
    try:
        main_loop()
    except KeyboardInterrupt:
        pass
    finally:
        _shutdown()
        try:
            if os.path.exists(wc.LOCK_FILE):
                os.remove(wc.LOCK_FILE)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
