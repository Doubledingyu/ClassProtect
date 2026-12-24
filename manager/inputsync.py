# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""教师端键鼠同步：全局键鼠采集器（X11 XInput2 / Wayland evdev 采集服务）。

Wayland 会话（银河麒麟默认 UKUI Wayland）下 XInput2 只能看到 XWayland 内部
事件，采不到原生应用的键鼠；此时改为连接 root 服务 labprotect-inputcap
（inputcapd.py）的 Unix 套接字 /run/labprotect/inputcap.sock，由该服务直接读
/dev/input/event* 并发来同样格式的 JSON 事件。X11 下仍走 xinput test-xi2。

旧实现只每 150ms 轮询一次鼠标坐标（xdotool getmouselocation），看不到真实点击、
滚轮和键盘按键，学生机只能看到鼠标乱跑——等于没做成“键鼠同步”。
现在用 `xinput test-xi2 --root` 监听 X11 全局输入事件：

  Motion          → {"t": "move",  "x": .., "y": ..}
  ButtonPress     → 左/中/右键 mdown；滚轮 4/5 → wheel
  ButtonRelease   → mup
  KeyPress/Release→ 用 `xmodmap -pke` 把 keycode 换成 keysym 名 → keydown/keyup

修饰键（Ctrl/Shift/Alt…）也按事件顺序下发 keydown/keyup，学生端用 xdotool
keydown/keyup 回放，所以 Ctrl+C、Shift+字母等组合键都能自然生效。
只依赖 X11 的 xinput / xmodmap（禁用键鼠功能已经依赖 xinput，麒麟桌面默认有）。
"""
import json
import os
import re
import select
import shutil
import socket
import subprocess
import threading
import time

EVENT_RE = re.compile(r"^EVENT type\s+(\d+)\s+\(([^)]*)\)")
DETAIL_RE = re.compile(r"^\s*detail:\s*(-?\d+)")
ROOT_RE = re.compile(r"^\s*root:\s*(-?[\d.]+)/(-?[\d.]+)")

# 只处理普通事件；RawMotion/RawButtonPress 等 raw 事件跳过（否则会重复两遍）
XI_TYPES = {
    "Motion": "move",
    "ButtonPress": "bpress",
    "ButtonRelease": "brelease",
    "KeyPress": "kpress",
    "KeyRelease": "krelease",
}

XMODMAP_RE = re.compile(r"^\s*keycode\s+(\d+)\s*=\s*(\S+)")


def parse_xmodmap(text):
    """解析 `xmodmap -pke`：keycode -> 基础 keysym 名（如 38→a, 50→Shift_L）。"""
    keys = {}
    for line in (text or "").splitlines():
        m = XMODMAP_RE.match(line)
        if not m:
            continue
        name = m.group(2)
        if name and name != "NoSymbol":
            try:
                keys[int(m.group(1))] = name
            except Exception:
                pass
    return keys


def compress_events(events):
    """合并连续 move 以减少无效移动；但按住鼠标拖动期间保留每个轨迹点。

    拖动窗口需要完整的 move 序列 + 真实时间间隔，若把 mdown..mup 之间的
    move 压成一条，学生端回放就只剩"按下→瞬移→抬起"，窗口管理器识别不出拖动。
    """
    out = []
    held = 0
    for e in events or []:
        t = e.get("t")
        if t == "mdown":
            held += 1
        elif t == "mup":
            held = max(0, held - 1)
        if out and t == "move" and out[-1].get("t") == "move" and held == 0:
            out[-1] = e
        else:
            out.append(e)
    return out


class _XPointer(object):
    """读取教师机当前真实鼠标坐标（XQueryPointer，兼容 XWayland）。

    Wayland 下 inputcap 采集服务只能根据 evdev 相对位移从屏幕中心推算坐标，
    不知道老师开始同步前鼠标实际在哪，且相对位移速度/加速度与桌面光标不一致，
    会导致学生机光标与教师机差很远、点击位置对不上。管理端进程本身就在桌面
    会话里（有 DISPLAY/XAUTHORITY），直接问 X 服务器当前光标位置最准确。
    """

    def __init__(self):
        self.lib = None
        self.dpy = None
        self.w = 0
        self.h = 0
        self._tried = 0.0

    def _load(self):
        import ctypes
        for nm in ("libX11.so.6", "libX11.so"):
            try:
                lib = ctypes.CDLL(nm)
                break
            except Exception:
                lib = None
        if lib is None:
            return False
        try:
            lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
            lib.XOpenDisplay.restype = ctypes.c_void_p
            lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
            lib.XDefaultRootWindow.restype = ctypes.c_ulong
            lib.XDefaultScreen.argtypes = [ctypes.c_void_p]
            lib.XDefaultScreen.restype = ctypes.c_int
            lib.XDisplayWidth.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.XDisplayWidth.restype = ctypes.c_int
            lib.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
            lib.XDisplayHeight.restype = ctypes.c_int
            lib.XQueryPointer.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint)]
            lib.XQueryPointer.restype = ctypes.c_int
            lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        except Exception:
            return False
        self.lib = lib
        return True

    def open(self):
        if self.dpy:
            return True
        now = time.time()
        if now - self._tried < 1.5:
            return False
        self._tried = now
        if self.lib is None and not self._load():
            return False
        import ctypes
        disp = os.environ.get("DISPLAY") or ":0"
        try:
            dpy = self.lib.XOpenDisplay(str(disp).encode("utf-8", "ignore"))
        except Exception:
            dpy = None
        if not dpy:
            return False
        self.dpy = dpy
        try:
            sc = self.lib.XDefaultScreen(dpy)
            self.w = int(self.lib.XDisplayWidth(dpy, sc))
            self.h = int(self.lib.XDisplayHeight(dpy, sc))
        except Exception:
            self.w = self.h = 0
        return True

    def pos(self):
        if not self.open():
            return None
        import ctypes
        try:
            root = self.lib.XDefaultRootWindow(self.dpy)
            rr = ctypes.c_ulong()
            cr = ctypes.c_ulong()
            rx = ctypes.c_int()
            ry = ctypes.c_int()
            wx = ctypes.c_int()
            wy = ctypes.c_int()
            mask = ctypes.c_uint()
            ok = self.lib.XQueryPointer(
                self.dpy, root, ctypes.byref(rr), ctypes.byref(cr),
                ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx),
                ctypes.byref(wy), ctypes.byref(mask))
            if not ok:
                self.close()
                return None
            return int(rx.value), int(ry.value)
        except Exception:
            self.close()
            return None

    def close(self):
        try:
            if self.dpy and self.lib is not None:
                self.lib.XCloseDisplay(self.dpy)
        except Exception:
            pass
        self.dpy = None


class Xi2Parser:
    """逐行解析 `xinput test-xi2 --root` 的输出，产出同步事件字典列表。"""

    def __init__(self, keysym_map=None):
        self.keys = dict(keysym_map or {})
        self.cur = None
        self.last_x = 0
        self.last_y = 0

    def _emit(self):
        cur, self.cur = self.cur, None
        if not cur:
            return []
        k = cur.get("kind")
        x = cur["x"] if cur.get("x") is not None else self.last_x
        y = cur["y"] if cur.get("y") is not None else self.last_y
        if cur.get("x") is not None:
            self.last_x, self.last_y = cur["x"], cur["y"]
        if k == "move":
            return [{"t": "move", "x": x, "y": y}]
        if k == "bpress":
            d = int(cur.get("detail") or 0)
            if d in (1, 2, 3):
                return [{"t": "mdown", "btn": str(d), "x": x, "y": y}]
            if d == 4:
                return [{"t": "wheel", "delta": 1}]
            if d == 5:
                return [{"t": "wheel", "delta": -1}]
            return []
        if k == "brelease":
            d = int(cur.get("detail") or 0)
            if d in (1, 2, 3):
                return [{"t": "mup", "btn": str(d), "x": x, "y": y}]
            return []
        if k in ("kpress", "krelease"):
            ks = self.keys.get(int(cur.get("detail") or 0))
            if not ks:
                return []
            return [{"t": "keydown" if k == "kpress" else "keyup", "key": ks}]
        return []

    def feed(self, line):
        raw = (line or "").rstrip("\r\n")
        s = raw.strip()
        if s.startswith("EVENT"):
            out = self._emit()
            m = EVENT_RE.match(s)
            self.cur = None
            if m:
                kind = XI_TYPES.get(m.group(2))
                if kind:
                    self.cur = {"kind": kind, "detail": 0, "x": None, "y": None}
            return out
        if self.cur is None:
            return []
        if not s:
            return self._emit()      # 空行 = 当前事件块结束
        m = DETAIL_RE.match(raw)
        if m:
            try:
                self.cur["detail"] = int(m.group(1))
            except Exception:
                pass
            if self.cur["kind"] in ("kpress", "krelease"):
                return self._emit()
            return []
        m = ROOT_RE.match(raw)
        if m:
            try:
                self.cur["x"] = int(float(m.group(1)))
                self.cur["y"] = int(float(m.group(2)))
            except Exception:
                pass
            if self.cur["kind"] in ("move", "bpress", "brelease"):
                return self._emit()
            return []
        return []


def _which(name):
    p = shutil.which(name)
    if p:
        return p
    ap = "/usr/bin/" + name
    return ap if os.path.isfile(ap) else ""


def _run_cmd_quick(cmd, env, timeout=2.0):
    """执行一条短命令并硬性限时（超时 kill 且不等待子进程管道，防止采集启动卡死）。"""
    try:
        p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL)
    except Exception:
        return -1, ""
    try:
        out, _err = p.communicate(timeout=timeout)
        return p.returncode, (out or b"").decode("utf-8", "ignore")
    except subprocess.TimeoutExpired:
        try:
            p.kill()
        except Exception:
            pass
        try:
            if p.stdout is not None:
                p.stdout.close()
        except Exception:
            pass
        try:
            p.wait(timeout=1.0)
        except Exception:
            pass
        return -1, ""
    except Exception:
        try:
            p.kill()
        except Exception:
            pass
        return -1, ""


class InputCapture(threading.Thread):
    """后台线程：采集教师机全局键鼠事件，批量回调 on_batch(events)。

    - 空闲时每 PING_SEC 秒回调一次 [{"t":"sync_ping"}]，学生端据此判断老师端
      还活着；老师端异常断开（崩溃/断网）时学生端超时自动解锁键鼠。
    - on_state(ok, msg) 回调采集是否可用（缺 xinput、非 X11 等给出原因）。
    - on_size(w, h) 回调教师屏幕分辨率，用于学生端换算坐标。
    """

    BATCH_MS = 0.04
    PING_SEC = 2.0

    def __init__(self, on_batch, on_state=None, on_size=None):
        super().__init__(daemon=True)
        self.on_batch = on_batch
        self.on_state = on_state or (lambda ok, msg="": None)
        self.on_size = on_size or (lambda w, h: None)
        self._on = True
        self.proc = None
        self.sock = None
        self.sock_rest = b""
        self.mode = "xi2"
        # 采集服务握手时上报的设备诊断：已识别的键鼠设备 / 被跳过的设备
        self.devs = None
        self.skipped = None
        # 采集服务每秒上报的运行计数（读了几次/多少字节/生成多少事件），0 事件排查用
        self.capstat = None
        self.parser = Xi2Parser()
        self.xptr = None
        self.env = dict(os.environ)
        self.env.setdefault("DISPLAY", ":0")

    def stop(self):
        self._on = False
        p = self.proc
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass
        s = self.sock
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    @staticmethod
    def _is_wayland():
        forced = os.environ.get("LABPROTECT_CAPTURE_FORCE", "").lower()
        if forced in ("wayland", "wl", "sock"):
            return True
        if forced in ("xi2", "x11"):
            return False
        return (os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
                or bool(os.environ.get("WAYLAND_DISPLAY")))

    def _setup_sock(self):
        """连接教师机键鼠采集服务（root systemd 服务 labprotect-inputcap）。"""
        path = os.environ.get("LABPROTECT_INPUTCAP_SOCK", "/run/labprotect/inputcap.sock")
        if not os.path.exists(path):
            return False, "套接字 %s 不存在" % path
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2.0)
        try:
            s.connect(path)
        except OSError as e:
            try:
                s.close()
            except Exception:
                pass
            return False, str(e)
        buf = b""
        deadline = time.time() + 2.0
        try:
            while b"\n" not in buf and time.time() < deadline:
                try:
                    d = s.recv(4096)
                except socket.timeout:
                    break
                if not d:
                    break
                buf += d
        except OSError as e:
            try:
                s.close()
            except Exception:
                pass
            return False, str(e)
        if b"\n" not in buf:
            try:
                s.close()
            except Exception:
                pass
            return False, "采集服务未返回握手信息"
        line, rest = buf.split(b"\n", 1)
        try:
            info = json.loads(line.decode("utf-8", "ignore"))
        except Exception:
            try:
                s.close()
            except Exception:
                pass
            return False, "采集服务握手信息无效"
        if info.get("t") == "size":
            if info.get("devs") is not None:
                try:
                    self.devs = info.get("devs") or []
                    self.skipped = info.get("skip") or []
                except Exception:
                    pass
            try:
                self.on_size(int(info.get("w") or 0), int(info.get("h") or 0))
            except Exception:
                pass
        else:
            rest = line + b"\n" + rest
        try:
            s.setblocking(False)
        except Exception:
            pass
        self.sock = s
        self.sock_rest = rest
        self.mode = "sock"
        return True, ""

    def _setup(self):
        if self._is_wayland():
            ok, why = self._setup_sock()
            if ok:
                return True, ""
            return False, ("教师机是 Wayland 桌面，键鼠采集服务未运行（%s）。"
                           "请确认服务已启动：sudo systemctl restart labprotect-inputcap"
                           % (why or "连接失败"))
        ok, why = self._setup_xi2()
        if ok:
            return True, ""
        # X11 缺 xinput 时尝试采集服务兜底
        ok2, why2 = self._setup_sock()
        if ok2:
            return True, ""
        return False, why

    def _setup_xi2(self):
        try:
            xd = _which("xdotool")
            if xd:
                _rc, out = _run_cmd_quick([xd, "getdisplaygeometry"], self.env, timeout=2.0)
                parts = (out or "").split()
                if len(parts) == 2:
                    try:
                        self.on_size(int(parts[0]), int(parts[1]))
                    except Exception:
                        pass
        except Exception:
            pass
        keys = {}
        xm = _which("xmodmap")
        if xm:
            try:
                _rc, out = _run_cmd_quick([xm, "-pke"], self.env, timeout=2.0)
                keys = parse_xmodmap(out)
            except Exception:
                keys = {}
        self.parser = Xi2Parser(keys)
        xi = _which("xinput")
        if not xi:
            return False, ("缺少 xinput（无法采集教师端键鼠）。请安装：sudo apt install -y xinput；"
                           "也可用下方按键/文字手动同步")
        cmd = [xi, "test-xi2", "--root"]
        # 二进制、无缓冲读取：不能对 TextIOWrapper 做 select()+readline()，
        # 文本流会一次预读多行进自己的缓冲区，select 只看内核 fd 会以为没数据，
        # 事件全积压在用户态缓冲里，表现为“点了同步没反应/延迟一大截”。
        try:
            self.proc = subprocess.Popen(cmd, env=self.env, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, bufsize=0)
        except Exception as e:
            return False, "启动键鼠采集失败：%s" % e
        return True, ""

    def _open_xptr_bounded(self, timeout=1.2):
        """打开 XQueryPointer（限时）：X 显示异常时绝不阻塞键鼠同步启动。"""
        if os.environ.get("LABPROTECT_SKIP_XPOINTER", "") == "1":
            return None
        box = {}

        def _do():
            try:
                obj = _XPointer()
                box["p"] = obj if obj.open() else None
            except Exception:
                box["p"] = None
        t = threading.Thread(target=_do, daemon=True, name="lp-xptr")
        t.start()
        t.join(timeout)
        if t.is_alive():
            return None
        return box.get("p")

    def run(self):
        """线程入口：任何异常都必须回报 on_state(False)，不能让界面永远停在“正在启动键鼠采集…”."""
        try:
            self._run_impl()
        except Exception as e:
            try:
                import traceback
                traceback.print_exc()
            except Exception:
                pass
            try:
                if self.proc is not None and self.proc.poll() is None:
                    self.proc.terminate()
            except Exception:
                pass
            try:
                if self.sock is not None:
                    self.sock.close()
            except Exception:
                pass
            try:
                self.on_state(False, "键鼠采集启动失败：%s" % e)
            except Exception:
                pass

    def _run_impl(self):
        ok, why = self._setup()
        if not ok:
            self.on_state(False, why)
            return
        self.xptr = self._open_xptr_bounded(1.2)
        try:
            if self.xptr is not None and self.xptr.w > 0 and self.xptr.h > 0:
                # 用真实 X 屏幕尺寸（与 XQueryPointer 坐标同一坐标系）做缩放基准
                self.on_size(self.xptr.w, self.xptr.h)
        except Exception:
            pass
        self.on_state(True, "")
        if self.mode == "sock":
            try:
                self._run_sock()
            finally:
                if self.xptr is not None:
                    self.xptr.close()
            return
        batch = []
        last_flush = time.time()
        last_ping = time.time()
        fdno = self.proc.stdout.fileno()
        buf = b""
        try:
            while self._on:
                try:
                    r, _, _ = select.select([fdno], [], [], 0.03)
                except Exception:
                    r = []
                    time.sleep(0.05)
                if r:
                    try:
                        chunk = os.read(fdno, 8192)
                    except Exception:
                        chunk = b""
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        for ev in self.parser.feed(raw_line.decode("utf-8", "ignore")):
                            batch.append(ev)
                now = time.time()
                if batch and (now - last_flush >= self.BATCH_MS or len(batch) >= 40):
                    if self._emit_batch(compress_events(batch)):
                        batch = []
                        last_flush = now
                        last_ping = now
                    elif len(batch) > 400:
                        batch = batch[-200:]
                elif not batch and now - last_ping >= self.PING_SEC:
                    if self._emit_batch([{"t": "sync_ping"}]):
                        last_ping = now
        except Exception as e:
            self.on_state(False, "键鼠采集异常：%s" % e)
        finally:
            if buf.strip():
                for ev in self.parser.feed(buf.decode("utf-8", "ignore") + "\n"):
                    batch.append(ev)
            if batch:
                self._emit_batch(compress_events(batch))
            try:
                if self.proc is not None and self.proc.poll() is None:
                    self.proc.terminate()
            except Exception:
                pass
            if self.xptr is not None:
                self.xptr.close()
            if self._on:
                self.on_state(False, "键鼠采集已结束（xinput 退出）")

    def _run_sock(self):
        """从采集服务套接字读取 JSON 行事件并批量回调。"""
        sock = self.sock
        if sock is None:
            return
        batch = []
        line_buf = self.sock_rest or b""
        last_flush = time.time()
        last_ping = time.time()

        def _consume_lines(chunk):
            nonlocal line_buf
            line_buf += chunk
            while b"\n" in line_buf:
                raw, line_buf = line_buf.split(b"\n", 1)
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    ev = json.loads(raw.decode("utf-8", "ignore"))
                except Exception:
                    continue
                if not isinstance(ev, dict):
                    continue
                if ev.get("t") == "size":
                    self.on_size(int(ev.get("w") or 0), int(ev.get("h") or 0))
                    continue
                if ev.get("t") == "devs":
                    self.devs = ev.get("items") or []
                    self.skipped = ev.get("skip") or []
                    continue
                if ev.get("t") == "capstat":
                    self.capstat = ev
                    continue
                # 鼠标事件坐标用教师机真实光标位置覆盖（inputcap 的模拟坐标只是兜底）
                self._apply_real_pointer(ev)
                batch.append(ev)

        if line_buf:
            _consume_lines(b"")
        try:
            while self._on:
                try:
                    r, _, _ = select.select([sock], [], [], 0.03)
                except Exception:
                    r = []
                    time.sleep(0.05)
                if r:
                    try:
                        chunk = sock.recv(16384)
                    except (BlockingIOError, InterruptedError):
                        chunk = None
                    except OSError:
                        chunk = b""
                    if chunk == b"":
                        break
                    if chunk:
                        _consume_lines(chunk)
                now = time.time()
                if batch and (now - last_flush >= self.BATCH_MS or len(batch) >= 40):
                    if self._emit_batch(compress_events(batch)):
                        batch = []
                        last_flush = now
                        last_ping = now
                    elif len(batch) > 400:
                        batch = batch[-200:]
                elif not batch and now - last_ping >= self.PING_SEC:
                    if self._emit_batch([{"t": "sync_ping"}]):
                        last_ping = now
        except Exception as e:
            self.on_state(False, "键鼠采集异常：%s" % e)
        finally:
            if batch and self._on:
                self._emit_batch(compress_events(batch))
            try:
                if sock is not None:
                    sock.close()
            except Exception:
                pass
            if self._on:
                self.on_state(False, "键鼠采集服务已断开（labprotect-inputcap 可能已停止）")

    def _apply_real_pointer(self, ev):
        """用 XQueryPointer 的真实光标坐标覆盖鼠标事件坐标（失败时保留原坐标）。"""
        if not isinstance(ev, dict):
            return ev
        if ev.get("t") in ("move", "mdown", "mup", "click") and self.xptr is not None:
            xy = self.xptr.pos()
            if xy:
                ev["x"], ev["y"] = int(xy[0]), int(xy[1])
        return ev

    def _emit_batch(self, batch):
        try:
            self.on_batch(list(batch))
            return True
        except Exception:
            return False
