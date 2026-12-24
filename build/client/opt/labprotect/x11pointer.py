#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""学生端 X11 指针回放后端：XTEST 注入鼠标 + EWMH 处理窗口标题栏/拖动。

为什么需要它：
  银河麒麟 UKUI Wayland 会话（kwin_wayland）里，org_kde_kwin_fake_input 的
  鼠标按键请求可能失效：光标能移动、悬停高亮/提示都正常，但点不动任何东西
  （标题栏关闭/最大化/最小化没反应，按住标题栏拖不动窗口；向日葵远程鼠标
  同样点不动）。而 UKUI 桌面默认 QT_QPA_PLATFORM=xcb / GDK_BACKEND=x11，
  所有桌面程序都跑在 XWayland 上：
    - 鼠标移动/点击/拖动/滚轮：直接走 XTEST（XTestFakeMotionEvent / ButtonEvent），
      由 XWayland 投递给对应窗口，不经过坏掉的 fake_input 按键路径；
    - 鼠标落在窗口标题栏（KWin 服务端装饰，不在 XWayland 里）：
      · 右上角关闭 / 最大化 / 最小化 → 用 EWMH 窗口管理消息（_NET_CLOSE_WINDOW /
        _NET_WM_STATE / WM_CHANGE_STATE）直接完成；
      · 标题栏其它位置按住拖动 → 记录窗口框起点，把后续 move 换算成
        _NET_MOVERESIZE_WINDOW 消息移动窗口，松手结束。
  这样即使 KWin fake_input 按键失效，远程控制仍能点、能拖、能关/最大化/最小化窗口。
"""
import ctypes
import os
import shutil
import subprocess
import threading
import time

_LOCK = threading.RLock()


def _load_libs():
    lib = None
    for nm in ("libX11.so.6", "libX11.so"):
        try:
            lib = ctypes.CDLL(nm)
            break
        except Exception:
            lib = None
    xtst = None
    for nm in ("libXtst.so.6", "libXtst.so"):
        try:
            xtst = ctypes.CDLL(nm)
            break
        except Exception:
            xtst = None
    if lib is None or xtst is None:
        return None, None
    lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    lib.XOpenDisplay.restype = ctypes.c_void_p
    lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    lib.XCloseDisplay.restype = ctypes.c_int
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
    lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.XGetGeometry.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
        ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]
    lib.XGetGeometry.restype = ctypes.c_int
    lib.XTranslateCoordinates.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
        ctypes.c_int, ctypes.c_int,
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_ulong)]
    lib.XTranslateCoordinates.restype = ctypes.c_int
    xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
    xtst.XTestFakeMotionEvent.restype = ctypes.c_int
    xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                          ctypes.c_int, ctypes.c_ulong]
    xtst.XTestFakeButtonEvent.restype = ctypes.c_int
    return lib, xtst


class _Xdo(object):
    """常驻 `xdotool -` 子进程：逐行写入鼠标命令即时生效（XTEST 注入）。

    实测直接 ctypes 调 XTestFakeButtonEvent 在本机 Kylin 上窗口收不到点击，
    而 xdotool 命令行/常驻进程的 mousedown/mouseup 完全正常；所以指针注入
    统一走 xdotool 常驻管道，避免每个事件 fork 一次进程。
    """

    def __init__(self, env=None, ident=None):
        self.env = dict(env or os.environ)
        self.ident = ident
        self.proc = None
        self._lock = threading.RLock()

    @staticmethod
    def available():
        return bool(shutil.which("xdotool") or os.path.isfile("/usr/bin/xdotool"))

    def _spawn(self):
        path = shutil.which("xdotool") or "/usr/bin/xdotool"
        if not os.path.isfile(path):
            raise RuntimeError("xdotool 不存在")
        pre = None
        if self.ident and os.geteuid() == 0:
            uid, gid = int(self.ident[0]), int(self.ident[1])

            def pre():
                try:
                    os.setgroups([])
                except Exception:
                    pass
                try:
                    os.setgid(gid)
                    os.setuid(uid)
                except Exception:
                    pass
        env = dict(self.env)
        if not env.get("DISPLAY"):
            env["DISPLAY"] = ":0"
        self.proc = subprocess.Popen(
            [path, "-"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=env, preexec_fn=pre)

    def send(self, cmd):
        with self._lock:
            last = None
            for _ in range(2):
                try:
                    if self.proc is None or self.proc.poll() is not None:
                        self.close()
                        self._spawn()
                    self.proc.stdin.write((str(cmd) + "\n").encode("utf-8"))
                    self.proc.stdin.flush()
                    return True
                except Exception as e:
                    last = e
                    self.close()
            raise RuntimeError("xdotool 管道写入失败: %s" % last)

    def close(self):
        with self._lock:
            p, self.proc = self.proc, None
            if p is not None:
                try:
                    p.stdin.close()
                except Exception:
                    pass
                try:
                    p.terminate()
                except Exception:
                    pass


class _XClientMessage(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", ctypes.c_int), ("display", ctypes.c_void_p),
                ("window", ctypes.c_ulong), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int), ("data", ctypes.c_long * 5)]


class _XEvent(ctypes.Union):
    _fields_ = [("type", ctypes.c_int), ("xclient", _XClientMessage),
                ("pad", ctypes.c_long * 24)]


class X11Pointer(object):
    """基于 libX11 + libXtst 的指针后端（线程安全，所有方法持锁）。"""

    def __init__(self, env=None, ident=None):
        self._env = dict(env or os.environ)
        self._ident = ident
        self._lib = None
        self._xtst = None
        self._dpy = None
        self._root = 0
        self._atoms = {}
        self._last_xy = (0, 0)
        # 标题栏拖动状态
        self._drag = None
        self._pending = None       # 无边框窗口标题栏按下待判定（拖动 or 单击补发）
        self._suppress_up = False
        self._last_msg = 0.0
        self._last_title_click = (0.0, 0, 0)   # 双击标题栏最大化用
        # 本连接按下但尚未抬起的鼠标键（1/2/3）：用于发现“mup 丢失导致左键卡住”。
        self._down = set()
        self._down_ts = 0.0
        self._xdo = _Xdo(self._env, ident)
        self.open()

    # ---------- 连接 ----------
    def open(self):
        if not _Xdo.available():
            return False
        lib, xtst = _load_libs()
        if lib is None:
            return False
        disp = (self._env.get("DISPLAY") or os.environ.get("DISPLAY") or ":0").strip()
        if not disp:
            disp = ":0"
        xa = (self._env.get("XAUTHORITY") or "").strip()
        with _LOCK:
            old_xa = os.environ.get("XAUTHORITY")
            changed = False
            try:
                if xa and xa != old_xa:
                    os.environ["XAUTHORITY"] = xa
                    changed = True
                dpy = lib.XOpenDisplay(disp.encode("utf-8", "ignore"))
            except Exception:
                dpy = None
            finally:
                if changed:
                    if old_xa is None:
                        os.environ.pop("XAUTHORITY", None)
                    else:
                        os.environ["XAUTHORITY"] = old_xa
        if not dpy:
            return False
        self._lib, self._xtst, self._dpy = lib, xtst, dpy
        self._root = lib.XDefaultRootWindow(dpy)
        self._atoms = {}
        # 自愈：上一进程/升级/被杀时可能留下 XTEST 鼠标键“只按下没抬起”。
        # XWayland 的 XTEST 按键状态不随客户端断开而清空，残留的按下会让
        # KWin 把指针按键一直当成按下（focusUpdatesBlocked），表现就是
        # 鼠标左键点不动、键盘输入也没反应（右键点一下或补发抬起才恢复）。
        # 新连接/新进程启动时先补发左中右键抬起清掉它（没按下时是无害空操作）。
        self._down = set()
        self._down_ts = 0.0
        try:
            for _b in (1, 2, 3):
                self._xdo.send("mouseup %d" % _b)
        except Exception:
            pass
        return True

    def close(self):
        with _LOCK:
            if self._lib is not None and self._dpy:
                try:
                    self._lib.XCloseDisplay(self._dpy)
                except Exception:
                    pass
            self._lib = None
            self._xtst = None
            self._dpy = None
            try:
                self._xdo.close()
            except Exception:
                pass

    def _atom(self, name):
        a = self._atoms.get(name)
        if not a:
            a = self._lib.XInternAtom(self._dpy, name.encode("ascii"), 0)
            self._atoms[name] = a
        return a

    # ---------- 属性读取 ----------
    def _prop(self, wid, name):
        """读 32 位属性，返回 int 列表；失败返回 []。"""
        try:
            atom = self._atom(name)
            atype = ctypes.c_ulong()
            afmt = ctypes.c_int()
            nitems = ctypes.c_ulong()
            after = ctypes.c_ulong()
            prop = ctypes.c_void_p()
            rc = self._lib.XGetWindowProperty(
                self._dpy, int(wid), atom, 0, 8192, 0, 0,
                ctypes.byref(atype), ctypes.byref(afmt), ctypes.byref(nitems),
                ctypes.byref(after), ctypes.byref(prop))
            if rc != 0 or not prop.value or afmt.value != 32:
                if prop.value:
                    self._lib.XFree(prop)
                return []
            arr = ctypes.cast(prop.value, ctypes.POINTER(ctypes.c_ulong))
            out = [int(arr[i]) for i in range(int(nitems.value or 0))]
            self._lib.XFree(prop)
            return out
        except Exception:
            return []

    def _window_geom(self, wid):
        """返回 (x, y, w, h) 客户区在根窗口上的绝对坐标；失败返回 None。"""
        try:
            root_ret = ctypes.c_ulong()
            x = ctypes.c_int()
            y = ctypes.c_int()
            w = ctypes.c_uint()
            h = ctypes.c_uint()
            bw = ctypes.c_uint()
            depth = ctypes.c_uint()
            if not self._lib.XGetGeometry(self._dpy, int(wid), ctypes.byref(root_ret),
                                          ctypes.byref(x), ctypes.byref(y),
                                          ctypes.byref(w), ctypes.byref(h),
                                          ctypes.byref(bw), ctypes.byref(depth)):
                return None
            ax = ctypes.c_int()
            ay = ctypes.c_int()
            child = ctypes.c_ulong()
            if not self._lib.XTranslateCoordinates(
                    self._dpy, int(wid), self._root, 0, 0,
                    ctypes.byref(ax), ctypes.byref(ay), ctypes.byref(child)):
                ax.value, ay.value = x.value, y.value
            return int(ax.value), int(ay.value), int(w.value), int(h.value)
        except Exception:
            return None

    def _window_frame(self, wid):
        """返回 (frame_x, frame_y, frame_w, frame_h, client_x, client_y, client_w, client_h, top)。"""
        g = self._window_geom(wid)
        if not g:
            return None
        cx, cy, cw, ch = g
        if cw <= 1 or ch <= 1:
            return None
        ext = self._prop(wid, "_NET_FRAME_EXTENTS")
        if len(ext) >= 4:
            left, right, top, bottom = ext[0], ext[1], ext[2], ext[3]
        else:
            left = right = top = bottom = 0
        left = max(0, min(left, 200))
        right = max(0, min(right, 200))
        top = max(0, min(top, 200))
        bottom = max(0, min(bottom, 200))
        return (cx - left, cy - top, cw + left + right, ch + top + bottom,
                cx, cy, cw, ch, top)

    def _current_desktop(self):
        p = self._prop(self._root, "_NET_CURRENT_DESKTOP")
        return p[0] if p else 0

    def _stacking(self):
        ids = self._prop(self._root, "_NET_CLIENT_LIST_STACKING")
        if not ids:
            ids = self._prop(self._root, "_NET_CLIENT_LIST")
        return ids

    # ---------- XTEST（经常驻 xdotool 管道注入） ----------
    def move(self, x, y):
        with _LOCK:
            x, y = int(x), int(y)
            self._last_xy = (x, y)
            pd = self._pending
            if pd is not None and self._drag is None:
                # 无边框窗口标题栏：按住移动超过 6px 判定为拖窗口，否则松开时补发点击
                if max(abs(x - pd["sx"]), abs(y - pd["sy"])) >= 6:
                    self._pending = None
                    self._start_drag(pd["wid"], pd["fx"], pd["fy"], pd["sx"], pd["sy"])
                    self._drag_move(x, y)
                self._xdo.send("mousemove %d %d" % (x, y))
                return
            if self._drag is not None:
                self._drag_move(x, y)
            self._xdo.send("mousemove %d %d" % (x, y))

    def _btn_num(self, b):
        # xdotool 风格 1/2/3/4/5 与 X 按钮号一致（4 上滚 / 5 下滚）
        try:
            n = int(str(b))
        except Exception:
            n = 1
        return n if 1 <= n <= 5 else 1

    def button(self, b, down):
        with _LOCK:
            n = self._btn_num(b)
            self._xdo.send(("mousedown " if down else "mouseup ") + str(n))
            down_set = getattr(self, "_down", None)
            if down_set is None:
                down_set = self._down = set()
            if down:
                if not down_set:
                    self._down_ts = time.time()
                down_set.add(n)
            else:
                down_set.discard(n)
                if not down_set:
                    self._down_ts = 0.0

    def wheel(self, up, times=1):
        n = 4 if up else 5
        with _LOCK:
            for _ in range(max(1, min(int(times or 1), 10))):
                self._xdo.send("click %d" % n)

    # ---------- EWMH 窗口控制 ----------
    def _send_root(self, wid, msg_name, data, target=None):
        try:
            ev = _XEvent()
            ev.xclient.type = 33  # ClientMessage
            ev.xclient.serial = 0
            ev.xclient.send_event = 1
            ev.xclient.display = self._dpy
            ev.xclient.window = int(wid)
            ev.xclient.message_type = self._atom(msg_name)
            ev.xclient.format = 32
            for i, v in enumerate(data[:5]):
                ev.xclient.data[i] = int(v)
            mask = (1 << 19) | (1 << 20)  # SubstructureNotify|SubstructureRedirect
            self._lib.XSendEvent(self._dpy, self._root if target is None else int(target),
                                 0, mask, ctypes.byref(ev))
            self._lib.XFlush(self._dpy)
            return True
        except Exception:
            return False

    def action_close(self, wid):
        with _LOCK:
            # EWMH _NET_CLOSE_WINDOW: data0=timestamp, data1=source(2=pager)
            return self._send_root(wid, "_NET_CLOSE_WINDOW", [0, 2, 0, 0, 0])

    def action_minimize(self, wid):
        with _LOCK:
            # ICCCM WM_CHANGE_STATE → IconicState(3)，ClientMessage 发给根窗口、window 字段为 wid
            return self._send_root(wid, "WM_CHANGE_STATE", [3, 0, 0, 0, 0])

    def action_maximize(self, wid):
        with _LOCK:
            st = self._prop(wid, "_NET_WM_STATE")
            av = self._atom("_NET_WM_STATE_MAXIMIZED_VERT")
            ah = self._atom("_NET_WM_STATE_MAXIMIZED_HORZ")
            is_max = (av in st) or (ah in st)
            act = 0 if is_max else 1  # 0=_NET_WM_STATE_REMOVE, 1=_NET_WM_STATE_ADD
            return self._send_root(wid, "_NET_WM_STATE",
                                   [act, av, ah, 2, 0])

    def action_move(self, wid, frame_x, frame_y):
        with _LOCK:
            # _NET_MOVERESIZE_WINDOW: data0 = 指定 x/y 标志(bit8/bit9) | source=2
            return self._send_root(wid, "_NET_MOVERESIZE_WINDOW",
                                   [0x2300, int(frame_x), int(frame_y), 0, 0])

    # ---------- 标题栏命中 ----------
    _CSD_SKIP_TYPES = (
        "_NET_WM_WINDOW_TYPE_DESKTOP", "_NET_WM_WINDOW_TYPE_DOCK",
        "_NET_WM_WINDOW_TYPE_PANEL", "_NET_WM_WINDOW_TYPE_TOOLTIP",
        "_NET_WM_WINDOW_TYPE_MENU", "_NET_WM_WINDOW_TYPE_POPUP_MENU",
        "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU", "_NET_WM_WINDOW_TYPE_COMBO",
        "_NET_WM_WINDOW_TYPE_SPLASH", "_NET_WM_WINDOW_TYPE_NOTIFICATION",
        "_NET_WM_WINDOW_TYPE_TOOLBAR",
    )

    @staticmethod
    def _csd_strip_h(fh):
        """无边框窗口顶部可拖动标题条高度（常见 CSD 标题栏 32~48px）。"""
        strip = max(32, int(round(fh * 0.14)))
        strip = min(strip, 48)
        return min(strip, max(16, fh // 3))

    def _csd_hit(self, wid, fx, fy, fw, fh, x, y):
        """无边框/CSD 窗口命中：跳过桌面/任务栏/菜单/提示等非普通窗口。"""
        if fw < 80 or fh < 60:
            return False
        if not (fx <= x < fx + fw):
            return False
        types = self._prop(wid, "_NET_WM_WINDOW_TYPE")
        if types:
            for nm in self._CSD_SKIP_TYPES:
                if self._atom(nm) in types:
                    return False
        strip = self._csd_strip_h(fh)
        return fy <= y < fy + strip

    def _is_maximized(self, wid):
        st = self._prop(wid, "_NET_WM_STATE")
        av = self._atom("_NET_WM_STATE_MAXIMIZED_VERT")
        ah = self._atom("_NET_WM_STATE_MAXIMIZED_HORZ")
        return (av in st) or (ah in st)

    def titlebar_hit(self, x, y):
        """判断屏幕坐标 (x,y) 是否落在某个窗口标题栏上。

        返回 None（普通客户区/空白，按 XTEST 点击），或
        (wid, action, frame_x, frame_y)，action ∈ {"close","maximize","minimize","move"}。
        """
        with _LOCK:
            try:
                cur_desk = self._current_desktop()
                stack = self._stacking()
                # 从最上层往下找
                for wid in reversed(stack):
                    if int(wid) in (self._root, 0):
                        continue
                    st = self._prop(wid, "_NET_WM_STATE")
                    if self._atom("_NET_WM_STATE_HIDDEN") in st:
                        continue
                    dk = self._prop(wid, "_NET_WM_DESKTOP")
                    if dk and dk[0] not in (cur_desk, 0xFFFFFFFF):
                        continue
                    fr = self._window_frame(wid)
                    if not fr:
                        continue
                    fx, fy, fw, fh, cx, cy, cw, ch, top = fr
                    if not (fx <= x < fx + fw and fy <= y < fy + fh):
                        continue
                    # 命中最上层窗口：标题栏（y 在客户区上方）才拦截，其它交给 XTEST
                    if top <= 0:
                        # 无边框/CSD 窗口（自带标题栏）：顶部条可拖动，按下先不拦截点击
                        if self._csd_hit(wid, fx, fy, fw, fh, x, y):
                            return (wid, "csd_move", fx, fy)
                        return None
                    if y >= cy:
                        return None
                    right = fx + fw
                    # UKUI 标题栏按钮：右上角从右到左 关闭 / 最大化 / 最小化
                    close_w = max(26, min(56, int(round(top * 1.13))))
                    step = max(22, min(48, int(round(top * 0.9))))
                    if x >= right - close_w:
                        return (wid, "close", fx, fy)
                    if x >= right - close_w - step:
                        return (wid, "maximize", fx, fy)
                    if x >= right - close_w - 2 * step:
                        return (wid, "minimize", fx, fy)
                    return (wid, "move", fx, fy)
                return None
            except Exception:
                return None

    # ---------- 标题栏拖动 ----------
    def _start_drag(self, wid, fx, fy, sx, sy):
        fr = self._window_frame(wid)
        fw = fr[2] if fr else 0
        fh = fr[3] if fr else 0
        self._drag = {"wid": wid, "fx": int(fx), "fy": int(fy),
                      "fw": int(fw), "fh": int(fh),
                      "sx": int(sx), "sy": int(sy),
                      "tx": int(sx), "ty": int(sy), "last": 0.0,
                      "max": self._is_maximized(wid), "restored": False}

    def _restore_for_drag(self, d, x, y):
        """拖的是最大化窗口：先还原成普通窗口，再把标题栏对到当前鼠标位置继续拖。"""
        wid = d["wid"]
        old_fx, old_fw = int(d["fx"]), max(1, int(d["fw"]))
        old_fy, old_sy = int(d["fy"]), int(d["sy"])
        av = self._atom("_NET_WM_STATE_MAXIMIZED_VERT")
        ah = self._atom("_NET_WM_STATE_MAXIMIZED_HORZ")
        self._send_root(wid, "_NET_WM_STATE", [0, av, ah, 2, 0])
        try:
            if self._lib is not None and self._dpy:
                self._lib.XSync(self._dpy, 0)
        except Exception:
            pass
        fr = None
        deadline = time.time() + 0.3
        while time.time() < deadline:
            time.sleep(0.02)
            fr = self._window_frame(wid)
            if fr and (int(fr[2]), int(fr[3])) != (old_fw, int(d["fh"]) or old_fw):
                break
        if not fr:
            return
        fx, fy, fw, fh, cx, cy, cw, ch, top = fr
        if fw < 80 or fh < 60:
            return
        # 保持鼠标在标题栏上的相对横向位置不跳；纵向保留原来离窗口顶边的偏移
        rel = (int(x) - old_fx) / float(old_fw)
        rel = max(0.0, min(1.0, rel))
        nfx = int(round(int(x) - rel * fw))
        title_off = max(4, min(old_sy - old_fy, (top if top > 0 else 32)))
        nfy = int(round(int(y) - title_off))
        # 夹回屏幕范围内，避免窗口跑到屏幕外
        sw, sh = self._screen_size()
        if sw > 0 and sh > 0:
            nfx = max(-fw + 80, min(nfx, sw - 80))
            nfy = max(0, min(nfy, sh - 40))
        d["fx"], d["fy"], d["fw"], d["fh"] = nfx, nfy, fw, fh
        d["sx"], d["sy"] = int(x), int(y)
        d["restored"] = True
        self.action_move(wid, nfx, nfy)

    def _screen_size(self):
        try:
            root_ret = ctypes.c_ulong()
            x = ctypes.c_int()
            y = ctypes.c_int()
            w = ctypes.c_uint()
            h = ctypes.c_uint()
            bw = ctypes.c_uint()
            depth = ctypes.c_uint()
            if self._lib.XGetGeometry(self._dpy, int(self._root),
                                      ctypes.byref(root_ret), ctypes.byref(x),
                                      ctypes.byref(y), ctypes.byref(w), ctypes.byref(h),
                                      ctypes.byref(bw), ctypes.byref(depth)):
                return int(w.value), int(h.value)
        except Exception:
            pass
        return 0, 0

    def _drag_move(self, x, y):
        d = self._drag
        if not d:
            return
        if d.get("max") and not d.get("restored"):
            self._restore_for_drag(d, x, y)
            return
        now = time.time()
        d["tx"], d["ty"] = x, y
        # 控制消息频率（~40Hz），避免刷爆 KWin 消息队列
        if now - float(d.get("last", 0.0)) < 0.022:
            return
        d["last"] = now
        nx = int(d["fx"] + (x - d["sx"]))
        ny = int(d["fy"] + (y - d["sy"]))
        self.action_move(d["wid"], nx, ny)

    def press_left(self, x, y):
        """左键按下：命中标题栏则执行窗口操作/进入拖动，否则 XTEST 按下。返回 True 表示已拦截。"""
        with _LOCK:
            self._last_xy = (int(x), int(y))
            hit = self.titlebar_hit(int(x), int(y))
            if hit:
                wid, action, fx, fy = hit
                if action == "close":
                    self.action_close(wid)
                    self._suppress_up = True
                    return True
                if action == "minimize":
                    self.action_minimize(wid)
                    self._suppress_up = True
                    return True
                if action == "maximize":
                    self.action_maximize(wid)
                    self._suppress_up = True
                    return True
                if action == "csd_move":
                    # 无边框窗口：按下先不注入鼠标键，等拖动超过阈值再移动窗口；
                    # 只点不拖则松开时补发一次正常点击，不影响窗口标题栏按钮点击。
                    self._pending = {"wid": wid, "fx": fx, "fy": fy,
                                     "sx": int(x), "sy": int(y), "t": time.time()}
                    return True
                # move：双击标题栏 → 最大化/还原；否则进入窗口拖动
                now = time.time()
                lt, lx, ly = self._last_title_click
                if now - lt < 0.45 and abs(int(x) - lx) <= 6 and abs(int(y) - ly) <= 6:
                    self.action_maximize(wid)
                    self._suppress_up = True
                    self._last_title_click = (0.0, 0, 0)
                    return True
                self._last_title_click = (now, int(x), int(y))
                self._start_drag(wid, fx, fy, x, y)
                return True
            self.button("1", True)
            return False

    def release_left(self, x, y):
        with _LOCK:
            pd = self._pending
            if pd is not None and self._drag is None:
                self._pending = None
                sx, sy = int(pd["sx"]), int(pd["sy"])
                self._last_xy = (sx, sy)
                # 只点不拖：补发一次真实点击，窗口标题栏上的关闭等按钮照常可用
                self._xdo.send("mousemove %d %d" % (sx, sy))
                self._xdo.send("mousedown 1")
                self._xdo.send("mouseup 1")
                return True
            if self._drag is not None:
                d = self._drag
                self._drag = None
                if d.get("max") and not d.get("restored"):
                    return True
                nx = int(d["fx"] + (int(x) - d["sx"]))
                ny = int(d["fy"] + (int(y) - d["sy"]))
                self.action_move(d["wid"], nx, ny)
                return True
            if self._suppress_up:
                self._suppress_up = False
                return True
            self.button("1", False)
            return False

    def release_all(self):
        """结束/异常退出时释放可能仍按住的鼠标键并清除拖动状态，避免卡住鼠标键。

        左中右键都补发抬起：拖窗口/框选/右键菜单卡住都会让 KWin 认为还有键
        按着（冻结指针焦点，键盘输入也会跟着失效）。幂等，可反复调用。
        """
        with _LOCK:
            self._drag = None
            self._pending = None
            self._suppress_up = False
            self._last_title_click = (0.0, 0, 0)
            self._down = set()
            self._down_ts = 0.0
            for _b in (1, 2, 3):
                try:
                    self._xdo.send("mouseup %d" % _b)
                except Exception:
                    pass

    def pressed_stale(self, limit=25.0):
        """是否有一个鼠标键按下超过 limit 秒仍没抬起（mup 丢失的兜底发现）。"""
        with _LOCK:
            down = getattr(self, "_down", None) or set()
            ts = float(getattr(self, "_down_ts", 0.0) or 0.0)
            return bool(down) and ts > 0 and (time.time() - ts) > float(limit)

    def release_button(self, b, x=None, y=None):
        if str(b) == "1":
            return self.release_left(x if x is not None else self._last_xy[0],
                                     y if y is not None else self._last_xy[1])
        with _LOCK:
            self.button(str(b), False)
            return False
