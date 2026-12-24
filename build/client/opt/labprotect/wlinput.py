#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""Wayland 输入注入后端（UKUI/KWin 的 org_kde_kwin_fake_input 协议）。

银河麒麟 V10 SP1 默认会话是 UKUI on Wayland（ukui-kwin_wayland），
xdotool 走 XTEST 只能改 XWayland 内部指针，动不了 Wayland 合成器里的真实
光标/焦点，所以远程控制和键鼠同步在 Wayland 学生机上一律“没反应”。

本模块用 ctypes 直连 libwayland-client，绑定合成器的 org_kde_kwin_fake_input
（版本 4：支持绝对坐标移动、按键、滚轮、键盘键码），把现有回放引擎生成的
xdotool 风格命令（mousemove/mousedown/mouseup/click/key/keydown/keyup/type）
翻译成 Wayland 请求发给合成器，在 Wayland 会话里也能真正控制学生机。

合成器不支持该协议/连接失败时 connect() 返回 False，调用方自动退回 xdotool。
环境变量 LABPROTECT_INPUT_BACKEND=xdotool 可强制使用 xdotool（自动化测试用）。
"""
import ctypes
import errno
import glob
import os
import shlex
import threading
import time


# ---------------- 键码表（Linux evdev；KWin 的 processKey 内部会 +8 转 xkb 键码） ----------------
KEY_EVDEV = {
    "Escape": 1, "Tab": 15, "BackSpace": 14, "Return": 28, "Enter": 28,
    "KP_Enter": 96, "Insert": 110, "Delete": 111, "Home": 102, "End": 107,
    "Prior": 104, "Page_Up": 104, "Next": 109, "Page_Down": 109,
    "Left": 105, "Right": 106, "Up": 103, "Down": 108,
    "Caps_Lock": 58, "Num_Lock": 69, "Scroll_Lock": 70, "Pause": 119,
    "Print": 99, "Menu": 127, "KP_Decimal": 83, "KP_Divide": 98,
    "space": 57, "minus": 12, "equal": 13, "bracketleft": 26, "bracketright": 27,
    "backslash": 43, "semicolon": 39, "apostrophe": 40, "grave": 41,
    "comma": 51, "period": 52, "slash": 53,
    "Control_L": 29, "Control_R": 97, "Shift_L": 42, "Shift_R": 54,
    "Alt_L": 56, "Alt_R": 100, "Super_L": 125, "Super_R": 126,
    "Meta_L": 125, "Meta_R": 126, "ISO_Level3_Shift": 92,
}
for _i in range(1, 13):
    KEY_EVDEV["F%d" % _i] = 59 + (_i - 1) if _i <= 10 else (87 if _i == 11 else 88)
for _i in range(10):
    KEY_EVDEV["KP_%d" % _i] = 82 if _i == 0 else (79 + _i)
    KEY_EVDEV[str(_i)] = 11 if _i == 0 else (1 + _i)

# 字母：evdev 键码
_LETTER_EVDEV = {
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23,
    "o": 24, "p": 25, "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35,
    "j": 36, "k": 37, "l": 38, "z": 44, "x": 45, "c": 46, "v": 47, "b": 48,
    "n": 49, "m": 50,
}
for _c, _code in _LETTER_EVDEV.items():
    KEY_EVDEV[_c] = _code
    KEY_EVDEV[_c.upper()] = _code      # key A == shift+a

# 符号名（xdotool keysym 名）→ (evdev, 是否需要 Shift)
_SHIFT_SYMBOLS = {
    "plus": (13, True), "underscore": (12, True), "exclam": (2, True),
    "at": (3, True), "numbersign": (4, True), "dollar": (5, True),
    "percent": (6, True), "asciicircum": (7, True), "ampersand": (8, True),
    "asterisk": (9, True), "parenleft": (10, True), "parenright": (11, True),
    "braceleft": (26, True), "braceright": (27, True), "bar": (43, True),
    "colon": (39, True), "quotedbl": (40, True), "less": (51, True),
    "greater": (52, True), "question": (53, True), "asciitilde": (41, True),
}

# 可打印字符（US 布局）→ (evdev, shift)
_CHAR_MAP = {}
for _c, _code in _LETTER_EVDEV.items():
    _CHAR_MAP[_c] = (_code, False)
    _CHAR_MAP[_c.upper()] = (_code, True)
for _ch, _code in [("1", 2), ("2", 3), ("3", 4), ("4", 5), ("5", 6), ("6", 7),
                   ("7", 8), ("8", 9), ("9", 10), ("0", 11)]:
    _CHAR_MAP[_ch] = (_code, False)
for _ch, _code, _sh in [
    ("-", 12, False), ("_", 12, True), ("=", 13, False), ("+", 13, True),
    ("[", 26, False), ("{", 26, True), ("]", 27, False), ("}", 27, True),
    ("\\", 43, False), ("|", 43, True), (";", 39, False), (":", 39, True),
    ("'", 40, False), ('"', 40, True), ("`", 41, False), ("~", 41, True),
    (",", 51, False), ("<", 51, True), (".", 52, False), (">", 52, True),
    ("/", 53, False), ("?", 53, True), ("!", 2, True), ("@", 3, True),
    ("#", 4, True), ("$", 5, True), ("%", 6, True), ("^", 7, True),
    ("&", 8, True), ("*", 9, True), ("(", 10, True), (")", 11, True),
    (" ", 57, False), ("\t", 15, False), ("\n", 28, False), ("\r", 28, False),
]:
    if _ch not in _CHAR_MAP:
        _CHAR_MAP[_ch] = (_code, _sh)
else:
    # 重名符号（如 _ 已在上面处理）保持已有映射
    for _ch, _code, _sh in [("\t", 15, False), ("\n", 28, False), ("\r", 28, False)]:
        _CHAR_MAP[_ch] = (_code, _sh)

_MODS = {
    "ctrl": "Control_L", "control": "Control_L", "Control_L": "Control_L",
    "shift": "Shift_L", "Shift_L": "Shift_L",
    "alt": "Alt_L", "Alt_L": "Alt_L",
    "super": "Super_L", "meta": "Super_L", "Super_L": "Super_L",
    "super_l": "Super_L", "meta_l": "Super_L",
}

# Linux evdev 按键码（鼠标）
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 272, 273, 274
_BTN_MAP = {"1": BTN_LEFT, "2": BTN_MIDDLE, "3": BTN_RIGHT}

# Wayland fake_input 请求序号（与 ukui-kwin 的协议版本 4 一致）
_REQ_AUTHENTICATE = 0
_REQ_POINTER_MOTION = 1
_REQ_BUTTON = 2
_REQ_AXIS = 3
_REQ_POINTER_MOTION_ABS = 9
_REQ_KEYBOARD_KEY = 10

_SPECS = [
    (b"authenticate", b"ss"),
    (b"pointer_motion", b"ff"),
    (b"button", b"uu"),
    (b"axis", b"uf"),
    (b"touch_down", b"2uff"),
    (b"touch_motion", b"2uff"),
    (b"touch_up", b"2u"),
    (b"touch_cancel", b"2"),
    (b"touch_frame", b"2"),
    (b"pointer_motion_absolute", b"3ff"),
    (b"keyboard_key", b"4uu"),
]


class _WlMessage(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("signature", ctypes.c_char_p),
                ("types", ctypes.c_void_p)]


class _WlInterface(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("version", ctypes.c_int),
                ("method_count", ctypes.c_int), ("methods", ctypes.c_void_p),
                ("event_count", ctypes.c_int), ("events", ctypes.c_void_p)]


class _WlArgument(ctypes.Union):
    _fields_ = [("i", ctypes.c_int32), ("u", ctypes.c_uint32), ("f", ctypes.c_int32),
                ("s", ctypes.c_char_p), ("o", ctypes.c_void_p), ("n", ctypes.c_uint32),
                ("a", ctypes.c_void_p), ("h", ctypes.c_int32)]


# 全局保持引用：libwayland 的代理对象会长期持有这些结构体指针
_MSGS = (_WlMessage * len(_SPECS))()
for _idx, (_nm, _sig) in enumerate(_SPECS):
    _MSGS[_idx].name = _nm
    _MSGS[_idx].signature = _sig
    _MSGS[_idx].types = None
_FAKE_IFACE = _WlInterface(b"org_kde_kwin_fake_input", 4, len(_SPECS),
                           ctypes.cast(_MSGS, ctypes.c_void_p), 0, None)

_LIB = None
_LIB_LOCK = threading.Lock()

_DC_CACHE = {}


def _dc_ifaces(lib):
    """构造 wlr-data-control-unstable-v1 的客户端 wl_interface。

    KWin 的 wl_data_device.set_selection 对非焦点客户端（无输入 serial）不放行，
    而 zwlr_data_control_manager_v1 是给剪贴板管理器用的协议：任意客户端都可以
    直接设置 selection，不需要窗口焦点/serial。UKUI KWin 默认提供该全局（v2）。
    """
    if _DC_CACHE:
        return _DC_CACHE
    offer = _WlInterface()
    source = _WlInterface()
    device = _WlInterface()
    manager = _WlInterface()
    a_offer = ctypes.addressof(offer)
    a_source = ctypes.addressof(source)
    a_device = ctypes.addressof(device)
    a_manager = ctypes.addressof(manager)
    seat_addr = ctypes.cast(ctypes.pointer(
        ctypes.c_char.in_dll(lib, "wl_seat_interface")), ctypes.c_void_p).value
    hold = []

    def _msgs(specs):
        arr = (_WlMessage * len(specs))()
        for i, (nm, sig, types) in enumerate(specs):
            arr[i].name = nm
            arr[i].signature = sig
            if types is not None:
                ta = (ctypes.c_void_p * len(types))(*[t or 0 for t in types])
                hold.append(ta)
                arr[i].types = ctypes.addressof(ta)
        hold.append(arr)
        return ctypes.addressof(arr)

    offer.name = b"zwlr_data_control_offer_v1"
    offer.version = 1
    offer.method_count = 2
    offer.methods = _msgs([
        (b"receive", b"sh", [None, None]),
        (b"destroy", b"", None),
    ])
    # 注意：KWin 的 data-control offer 对象实际会按 wl_data_offer 的事件格式
    # 发 offer/source_actions/action 事件（协议本身未声明事件）。若声明 event_count=0，
    # libwayland 会报 "interface 'zwlr_data_control_offer_v1' has no event 0" 并断开连接。
    # 这里按实际事件补齐声明并挂空监听，兼容 KWin 的实现。
    offer.event_count = 3
    offer.events = _msgs([(b"offer", b"s", [None]),
                          (b"source_actions", b"u", [None]),
                          (b"action", b"u", [None])])

    source.name = b"zwlr_data_control_source_v1"
    source.version = 1
    source.method_count = 2
    source.methods = _msgs([(b"offer", b"s", [None]),
                            (b"destroy", b"", None)])
    source.event_count = 2
    source.events = _msgs([(b"send", b"sh", [None, None]),
                           (b"cancelled", b"", None)])

    device.name = b"zwlr_data_control_device_v1"
    device.version = 2
    device.method_count = 3
    device.methods = _msgs([(b"set_selection", b"o", [a_source]),
                            (b"destroy", b"", None),
                            (b"set_primary_selection", b"o", [a_source])])
    device.event_count = 4
    device.events = _msgs([(b"data_offer", b"n", [a_offer]),
                           (b"selection", b"o", [a_offer]),
                           (b"finished", b"", None),
                           (b"primary_selection", b"o", [a_offer])])

    manager.name = b"zwlr_data_control_manager_v1"
    manager.version = 2
    manager.method_count = 3
    manager.methods = _msgs([(b"create_data_source", b"n", [a_source]),
                             (b"get_data_device", b"no", [a_device, seat_addr]),
                             (b"destroy", b"", None)])
    manager.event_count = 0
    manager.events = None
    _DC_CACHE.update({
        "offer": offer, "source": source, "device": device, "manager": manager,
        "hold": hold, "addr_offer": a_offer, "addr_source": a_source,
        "addr_device": a_device, "addr_manager": a_manager,
    })
    return _DC_CACHE




def _load_lib():
    global _LIB
    with _LIB_LOCK:
        if _LIB is not None:
            return _LIB
        for name in ("libwayland-client.so.0", "libwayland-client.so"):
            try:
                lib = ctypes.CDLL(name)
                break
            except OSError:
                lib = None
        if lib is None:
            raise OSError("libwayland-client not found")
        lib.wl_display_connect.restype = ctypes.c_void_p
        lib.wl_display_connect.argtypes = [ctypes.c_char_p]
        lib.wl_display_connect_to_fd.restype = ctypes.c_void_p
        lib.wl_display_disconnect.argtypes = [ctypes.c_void_p]
        lib.wl_proxy_marshal_constructor.restype = ctypes.c_void_p
        lib.wl_proxy_marshal_constructor.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                      ctypes.c_void_p]
        lib.wl_proxy_marshal_constructor_versioned.restype = ctypes.c_void_p
        lib.wl_proxy_marshal_constructor_versioned.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        # 关键：不声明 argtypes 时 ctypes 会把指针参数截成 32 位（arm64 直接段错误）
        lib.wl_proxy_marshal_array_constructor_versioned.restype = ctypes.c_void_p
        lib.wl_proxy_marshal_array_constructor_versioned.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_uint32]
        lib.wl_proxy_marshal_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                               ctypes.c_void_p]
        lib.wl_proxy_add_listener.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.c_void_p]
        lib.wl_display_roundtrip.argtypes = [ctypes.c_void_p]
        lib.wl_display_roundtrip.restype = ctypes.c_int
        lib.wl_display_flush.argtypes = [ctypes.c_void_p]
        lib.wl_display_flush.restype = ctypes.c_int
        lib.wl_display_get_error.argtypes = [ctypes.c_void_p]
        lib.wl_display_get_error.restype = ctypes.c_int
        lib.wl_display_dispatch_pending.argtypes = [ctypes.c_void_p]
        lib.wl_display_dispatch_pending.restype = ctypes.c_int
        lib.wl_proxy_destroy.argtypes = [ctypes.c_void_p]
        _LIB = lib
        return lib


class WaylandFakeInput(object):
    """通过 org_kde_kwin_fake_input 注入鼠标/键盘事件。"""

    def __init__(self, uid=None, display_name=None, log=None):
        self.uid = uid
        self._display_name = display_name
        self._log = log or (lambda *_: None)
        self._lock = threading.RLock()
        self._lib = None
        self._display = None
        self._proxy = None
        self._cb = None       # 需长期持有回调/监听器引用
        self._listener = None
        self._version = 0
        # 剪贴板（wl_data_device_manager）：用于在 Wayland 下输入中文等非 ASCII 文本
        self._seat_proxy = None
        self._ddm_proxy = None
        self._ddm_version = 0
        self._dcm_proxy = None
        self._dc_version = 0
        self._clip_route = ""
        self._data_device = None
        self._clip_source = None
        self._clip_data = b""
        self._clip_served = False
        self._clip_cbs = []
        self._dd_cbs = None
        self._offer_obs = []
        # 本连接按下但尚未松开的鼠标键（evdev 键码）。用于补发抬起，防止 KWin
        # 的指针按键状态卡在“按下”（会冻结指针焦点、整机点击/拖动都失效）。
        self._pressed = set()

    # ---------------- 连接与绑定 ----------------
    def _runtime_dir(self):
        cands = []
        if self.uid is not None:
            cands.append("/run/user/%d" % int(self.uid))
        for d in sorted(glob.glob("/run/user/*")):
            if d not in cands:
                cands.append(d)
        for d in cands:
            if os.path.isdir(d) and glob.glob(os.path.join(d, "wayland-*")):
                return d
        return ""

    def connect(self):
        with self._lock:
            if self._display:
                return True
            try:
                lib = _load_lib()
            except Exception as e:
                self._log("加载 libwayland-client 失败: %s" % e)
                return False
            rt = self._runtime_dir()
            if not rt:
                return False
            names = []
            if self._display_name:
                names.append(self._display_name)
            for n in ("wayland-0",):
                if n not in names:
                    names.append(n)
            for p in sorted(glob.glob(os.path.join(rt, "wayland-*"))):
                b = os.path.basename(p)
                if not b.endswith(".lock") and b not in names:
                    names.append(b)
            old_rt = os.environ.get("XDG_RUNTIME_DIR")
            old_disp = os.environ.get("WAYLAND_DISPLAY")
            os.environ["XDG_RUNTIME_DIR"] = rt
            try:
                disp = None
                used = ""
                for n in names:
                    if not os.path.exists(os.path.join(rt, n)):
                        continue
                    os.environ["WAYLAND_DISPLAY"] = n
                    try:
                        disp = lib.wl_display_connect(n.encode("utf-8"))
                    except Exception:
                        disp = None
                    if disp:
                        used = n
                        break
                if not disp:
                    return False
                if not self._bind(lib, disp):
                    try:
                        lib.wl_display_disconnect(disp)
                    except Exception:
                        pass
                    return False
                self._lib = lib
                self._display = disp
                self._display_name = used
                self._send(_REQ_AUTHENTICATE, ("s", b"labprotect"),
                           ("s", b"teacher remote control"))
                self._flush()
                # 自愈：老版本/上次异常退出可能只发了按下没发松开，KWin 的指针按键
                # 会一直留在“按下”状态（光标能动但点不动、拖不动，向日葵同受影响）。
                # 新连接先补发左中右键抬起清掉它；本来没按下时客户端会忽略多余抬起。
                try:
                    for _c in (BTN_LEFT, BTN_MIDDLE, BTN_RIGHT):
                        self.button(_c, False)
                    self._flush()
                except Exception:
                    pass
                self._log("Wayland 输入注入已连接（%s/%s）" % (rt, used))
                return True
            finally:
                if old_rt is None:
                    os.environ.pop("XDG_RUNTIME_DIR", None)
                else:
                    os.environ["XDG_RUNTIME_DIR"] = old_rt
                if old_disp is None:
                    os.environ.pop("WAYLAND_DISPLAY", None)
                else:
                    os.environ["WAYLAND_DISPLAY"] = old_disp

    def _bind(self, lib, disp):
        try:
            reg_addr = ctypes.cast(
                ctypes.pointer(ctypes.c_char.in_dll(lib, "wl_registry_interface")),
                ctypes.c_void_p).value
        except Exception:
            return False
        reg = lib.wl_proxy_marshal_constructor(disp, 1, reg_addr, None)
        if not reg:
            return False
        found = []
        globals_map = {}

        CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p,
                              ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32)

        def _on_global(data, registry, name, iface, version):
            try:
                iname = iface.decode("utf-8", "ignore") if iface else ""
            except Exception:
                iname = ""
            if iname:
                globals_map[iname] = (name, version)
            if iname == "org_kde_kwin_fake_input":
                found.append((name, version))

        class _L(ctypes.Structure):
            _fields_ = [("g", CB), ("gr", ctypes.c_void_p)]

        cb = CB(_on_global)
        lst = _L(cb, None)
        self._cb = cb
        self._listener = lst
        lib.wl_proxy_add_listener(reg, ctypes.byref(lst), None)
        lib.wl_display_roundtrip(disp)
        if not found:
            return False
        name, ver = found[0]
        use_ver = min(int(ver), 4)
        if use_ver < 3:
            return False
        proxy = lib.wl_proxy_marshal_constructor_versioned(
            reg, 0, ctypes.addressof(_FAKE_IFACE), use_ver,
            ctypes.c_uint32(name), ctypes.c_char_p(b"org_kde_kwin_fake_input"),
            ctypes.c_uint32(use_ver), ctypes.c_void_p(0))
        if not proxy:
            return False
        self._proxy = proxy
        self._version = use_ver
        # 顺带绑定 wl_seat + wl_data_device_manager（剪贴板用，失败不影响注入）
        self._bind_clipboard_globals(lib, reg, globals_map, disp)
        return True

    def _bind_clipboard_globals(self, lib, reg, globals_map, disp):
        try:
            seat = globals_map.get("wl_seat")
            if seat:
                nm, ver = seat
                use = min(int(ver), 5)
                addr = ctypes.cast(ctypes.pointer(
                    ctypes.c_char.in_dll(lib, "wl_seat_interface")),
                    ctypes.c_void_p).value
                self._seat_proxy = lib.wl_proxy_marshal_constructor_versioned(
                    reg, 0, addr, use, ctypes.c_uint32(nm),
                    ctypes.c_char_p(b"wl_seat"), ctypes.c_uint32(use),
                    ctypes.c_void_p(0))
            ddm = globals_map.get("wl_data_device_manager")
            if ddm:
                nm, ver = ddm
                use = min(int(ver), 3)
                addr = ctypes.cast(ctypes.pointer(
                    ctypes.c_char.in_dll(lib, "wl_data_device_manager_interface")),
                    ctypes.c_void_p).value
                self._ddm_proxy = lib.wl_proxy_marshal_constructor_versioned(
                    reg, 0, addr, use, ctypes.c_uint32(nm),
                    ctypes.c_char_p(b"wl_data_device_manager"),
                    ctypes.c_uint32(use), ctypes.c_void_p(0))
                self._ddm_version = use
            dcm = globals_map.get("zwlr_data_control_manager_v1")
            if dcm:
                info = _dc_ifaces(lib)
                nm, ver = dcm
                use = min(int(ver), 2)
                self._dcm_proxy = lib.wl_proxy_marshal_constructor_versioned(
                    reg, 0, info["addr_manager"], use, ctypes.c_uint32(nm),
                    ctypes.c_char_p(b"zwlr_data_control_manager_v1"),
                    ctypes.c_uint32(use), ctypes.c_void_p(0))
                self._dc_version = use
            if self._seat_proxy:
                lib.wl_display_roundtrip(disp)
        except Exception as e:
            self._log("绑定 Wayland 剪贴板协议失败: %s" % e)
            self._seat_proxy = None
            self._ddm_proxy = None
            self._dcm_proxy = None


    def alive(self):
        with self._lock:
            if not self._display:
                return False
            try:
                return int(self._lib.wl_display_get_error(self._display)) == 0
            except Exception:
                return False

    def close(self):
        with self._lock:
            lib, disp = self._lib, self._display
            if self._proxy and disp:
                try:
                    self.release_all()
                except Exception:
                    pass
            self._display = None
            self._proxy = None
            self._lib = None
            self._seat_proxy = None
            self._ddm_proxy = None
            self._dcm_proxy = None
            self._data_device = None
            self._clip_source = None
            self._clip_cbs = []
            self._dd_cbs = None
            self._offer_obs = []
            if lib and disp:
                try:
                    lib.wl_display_disconnect(disp)
                except Exception:
                    pass

    # ---------------- 底层请求 ----------------
    def _marshal(self, opcode, *args):
        self._marshal_proxy(self._proxy, opcode, *args)

    def _marshal_proxy(self, proxy, opcode, *args):
        arr = (_WlArgument * max(1, len(args)))()
        for i, (kind, val) in enumerate(args):
            setattr(arr[i], kind, val)
        self._lib.wl_proxy_marshal_array(proxy, opcode,
                                         ctypes.cast(arr, ctypes.c_void_p))

    # ---------------- 剪贴板（Wayland 下输入中文等非 ASCII 文本） ----------------
    def _iface_addr(self, sym):
        return ctypes.cast(ctypes.pointer(
            ctypes.c_char.in_dll(self._lib, sym)), ctypes.c_void_p).value

    def _new_proxy_addr(self, mgr, opcode, iface_addr, version, *args):
        # 协议签名第一个参数是新对象 new_id：args 数组要在 0 号位留空占位，
        # 其余协议参数从 1 号位开始（与 wayland-scanner 生成的调用一致）。
        arr = (_WlArgument * (1 + len(args)))()
        for i, (kind, val) in enumerate(args):
            setattr(arr[i + 1], kind, val)
        return self._lib.wl_proxy_marshal_array_constructor_versioned(
            mgr, opcode, ctypes.cast(arr, ctypes.c_void_p), iface_addr, version)

    def _new_proxy_on(self, mgr, opcode, iface_sym, version, *args):
        return self._new_proxy_addr(mgr, opcode, self._iface_addr(iface_sym),
                                    version, *args)

    def _ensure_data_device(self):
        if self._data_device:
            return True
        if not self._lib or not self._display:
            return False
        try:
            if self._dcm_proxy and self._seat_proxy:
                info = _dc_ifaces(self._lib)
                dd = self._new_proxy_addr(self._dcm_proxy, 1, info["addr_device"],
                                          min(int(self._dc_version or 2), 2),
                                          ("o", self._seat_proxy))
                if not dd:
                    return False
                CB = ctypes.CFUNCTYPE
                defs = [
                    CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
                    CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
                    CB(None, ctypes.c_void_p, ctypes.c_void_p),
                    CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
                ]

                def _noop_dc(*_a):
                    return None

                def _on_dc_offer(_data, _dev, offer_proxy):
                    # 新 offer 对象需要监听器接住 KWin 实际发出的 offer 事件
                    try:
                        if not offer_proxy:
                            return
                        OC = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p,
                                              ctypes.c_void_p)

                        def _ocb(*_x):
                            return None
                        ocbs = [OC(_ocb) for _ in range(3)]
                        olst = (ctypes.c_void_p * 3)(
                            *[ctypes.cast(c, ctypes.c_void_p).value for c in ocbs])
                        self._lib.wl_proxy_add_listener(
                            offer_proxy,
                            ctypes.cast(ctypes.byref(olst), ctypes.c_void_p), None)
                        self._offer_obs.append((ocbs, olst))
                        if len(self._offer_obs) > 16:
                            self._offer_obs = self._offer_obs[-4:]
                    except Exception:
                        pass

                cbs = [d(_on_dc_offer if i == 0 else _noop_dc)
                       for i, d in enumerate(defs)]
                lst = (ctypes.c_void_p * len(cbs))(
                    *[ctypes.cast(c, ctypes.c_void_p).value for c in cbs])
                self._lib.wl_proxy_add_listener(
                    dd, ctypes.cast(ctypes.byref(lst), ctypes.c_void_p), None)
                self._dd_cbs = (cbs, lst)
                self._data_device = dd
                self._clip_route = "dc"
                return True
            if not self._ddm_proxy or not self._seat_proxy:
                return False
            ver = min(int(self._ddm_version or 1), 3)
            dd = self._new_proxy_on(self._ddm_proxy, 1, "wl_data_device_interface",
                                    ver, ("o", self._seat_proxy))
            if not dd:
                return False
            # 挂空监听：selection 等事件到来时必须有监听器，否则 libwayland 会报错
            CB = ctypes.CFUNCTYPE
            defs = [
                CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
                CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                   ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32),
                CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
                CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                   ctypes.c_int32, ctypes.c_int32),
                CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                   ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32),
                CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                   ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32),
                CB(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p),
            ]
            def _noop(*_a):
                return None
            cbs = [d(_noop) for d in defs]
            lst = (ctypes.c_void_p * len(cbs))(
                *[ctypes.cast(c, ctypes.c_void_p).value for c in cbs])
            self._lib.wl_proxy_add_listener(
                dd, ctypes.cast(ctypes.byref(lst), ctypes.c_void_p), None)
            self._dd_cbs = (cbs, lst)
            self._data_device = dd
            self._clip_route = "dd"
            return True
        except Exception as e:
            self._log("创建 Wayland 剪贴板数据设备失败: %s" % e)
            return False

    def set_clipboard(self, text):
        """把 text 设为本客户端拥有的 Wayland 剪贴板内容（text/plain;charset=utf-8）。"""
        data = str(text or "").encode("utf-8")
        if not data:
            return False
        with self._lock:
            if not self._ensure_data_device():
                return False
            try:
                if self._clip_route == "dc":
                    info = _dc_ifaces(self._lib)
                    ds = self._new_proxy_addr(self._dcm_proxy, 0,
                                              info["addr_source"], 1)
                else:
                    ver = min(int(self._ddm_version or 1), 3)
                    ds = self._new_proxy_on(self._ddm_proxy, 0,
                                            "wl_data_source_interface", ver)
                if not ds:
                    return False
                self._clip_data = data
                self._clip_served = False
                T = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.c_char_p)
                S = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p,
                                     ctypes.c_char_p, ctypes.c_int32)
                C = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)

                def _target(_d, _p, _mime):
                    return None

                def _cancelled(_d, _p):
                    return None

                def _send(_d, _p, _mime, fd):
                    try:
                        buf = self._clip_data or b""
                        off = 0
                        while off < len(buf):
                            n = os.write(fd, buf[off:])
                            if n <= 0:
                                break
                            off += n
                        self._clip_served = True
                    except Exception as e:
                        self._log("剪贴板数据写入失败: %s" % e)
                    finally:
                        try:
                            os.close(fd)
                        except Exception:
                            pass

                cb_t, cb_s, cb_c = T(_target), S(_send), C(_cancelled)
                # 两个协议的事件表不同：
                #   wl_data_source:       0=target(s) 1=send(s,h) 2=cancelled()
                #   zwlr_data_control_source: 0=send(s,h) 1=cancelled()
                if self._clip_route == "dc":
                    lst = (ctypes.c_void_p * 2)(
                        ctypes.cast(cb_s, ctypes.c_void_p).value,
                        ctypes.cast(cb_c, ctypes.c_void_p).value)
                else:
                    lst = (ctypes.c_void_p * 3)(
                        ctypes.cast(cb_t, ctypes.c_void_p).value,
                        ctypes.cast(cb_s, ctypes.c_void_p).value,
                        ctypes.cast(cb_c, ctypes.c_void_p).value)
                self._lib.wl_proxy_add_listener(
                    ds, ctypes.cast(ctypes.byref(lst), ctypes.c_void_p), None)
                self._clip_cbs.append((cb_t, cb_s, cb_c, lst))
                if len(self._clip_cbs) > 4:
                    self._clip_cbs = self._clip_cbs[-2:]
                for mime in (b"text/plain;charset=utf-8", b"text/plain",
                             b"UTF8_STRING"):
                    self._marshal_proxy(ds, 0, ("s", mime))
                if self._clip_route == "dc":
                    # zwlr_data_control_device_v1.set_selection(source)
                    self._marshal_proxy(self._data_device, 0, ("o", ds))
                else:
                    # wl_data_device.set_selection(source, serial=0)
                    self._marshal_proxy(self._data_device, 1, ("o", ds), ("u", 0))
                old = self._clip_source
                self._clip_source = ds
                if old and old != ds:
                    try:
                        self._marshal_proxy(old, 1)    # wl_data_source.destroy
                        self._lib.wl_proxy_destroy(old)
                    except Exception:
                        pass
                return bool(self._flush())
            except Exception as e:
                self._log("设置 Wayland 剪贴板失败: %s" % e)
                return False

    def paste_text(self, text):
        """用剪贴板 + Ctrl+V 把任意文字（含中文）输入到当前焦点应用。"""
        with self._lock:
            if not self.set_clipboard(text):
                return False
            try:
                self._lib.wl_display_roundtrip(self._display)
            except Exception:
                pass
            time.sleep(0.06)
            self.send_key_combo("ctrl+v")
            self._flush()
            # 目标应用会向合成器请求剪贴板内容，合成器再把 send 事件发回本连接；
            # 必须边等边派发事件（roundtrip），否则 paste 会卡住拿不到数据。
            deadline = time.time() + 0.8
            while time.time() < deadline and not self._clip_served:
                try:
                    self._lib.wl_display_roundtrip(self._display)
                except Exception:
                    break
                if self._clip_served:
                    break
                time.sleep(0.02)
            try:
                self._lib.wl_display_dispatch_pending(self._display)
            except Exception:
                pass
            return True

    def _flush(self):
        """把排队的请求刷给合成器。返回 False 表示连接已坏。"""
        try:
            r = self._lib.wl_display_flush(self._display)
        except Exception:
            return False
        if r == 0 or r == -1:
            if r == -1:
                err = ctypes.get_errno()
                if err not in (0, errno.EAGAIN):
                    return False
                # 发送缓冲区满：做一次 roundtrip 让服务端读走
                try:
                    self._lib.wl_display_roundtrip(self._display)
                except Exception:
                    return False
        try:
            err = int(self._lib.wl_display_get_error(self._display))
            if err:
                return False
        except Exception:
            pass
        return True

    def _send(self, opcode, *args):
        """自动化测试可替换 _marshal 来检查请求序列（不真正连接）。"""
        self._marshal(opcode, *args)

    # ---------------- 原子操作 ----------------
    def move_abs(self, x, y):
        with self._lock:
            self._send(_REQ_POINTER_MOTION_ABS,
                       ("f", int(round(float(x) * 256))),
                       ("f", int(round(float(y) * 256))))

    def button(self, btn_code, pressed):
        code = int(btn_code)
        with self._lock:
            if pressed and code in self._pressed:
                # 同键还处于按下（上一次抬起丢了）：先补发一次抬起再按下，
                # 否则 KWin 会把重复按下丢掉，表现为点击没反应。
                self._send(_REQ_BUTTON, ("u", code), ("u", 0))
            self._send(_REQ_BUTTON, ("u", code), ("u", 1 if pressed else 0))
            if pressed:
                self._pressed.add(code)
            else:
                self._pressed.discard(code)

    def release_all(self, extra=False, flush=True):
        """松开本连接按下的鼠标键，返回已松开的键码列表。

        extra=True 时额外补发左中右键抬起（用于现场修复命令清掉 KWin 里
        没有任何连接认领的卡键）。幂等，可在会话结束/异常/关闭前反复调用。
        """
        with self._lock:
            codes = set(self._pressed)
            if extra:
                codes.update((BTN_LEFT, BTN_MIDDLE, BTN_RIGHT))
            self._pressed.clear()
            if not codes:
                return []
            try:
                for code in sorted(codes):
                    self._send(_REQ_BUTTON, ("u", int(code)), ("u", 0))
                if flush:
                    self._flush()
            except Exception:
                pass
            return sorted(codes)

    def axis(self, axis, value):
        with self._lock:
            self._send(_REQ_AXIS, ("u", int(axis)),
                       ("f", int(round(float(value) * 256))))

    def key_code(self, evdev, pressed, xkb=False):
        """发送键盘键。KWin 的 KeyboardInputRedirection::processKey 接收的是
        Linux evdev 键码（内部 Xkb::updateKey 再 +8 变成 xkb 键码），
        所以这里直接发 evdev 码，不能再额外 +8。"""
        code = int(evdev)
        with self._lock:
            self._send(_REQ_KEYBOARD_KEY, ("u", code),
                       ("u", 1 if pressed else 0))

    def _tap_evdev(self, evdev, shift=False):
        if shift:
            self.key_code(KEY_EVDEV["Shift_L"], True)
        self.key_code(evdev, True)
        self.key_code(evdev, False)
        if shift:
            self.key_code(KEY_EVDEV["Shift_L"], False)

    def _key_spec(self, name):
        """键名 → (evdev, shift)。支持普通键名、单字母大小写、符号名。"""
        name = (name or "").strip()
        if not name:
            return None
        if name in _SHIFT_SYMBOLS:
            return _SHIFT_SYMBOLS[name]
        if name in KEY_EVDEV:
            ev = KEY_EVDEV[name]
            sh = len(name) == 1 and name.isalpha() and name.isupper()
            return ev, sh
        if len(name) == 1 and name in _CHAR_MAP:
            return _CHAR_MAP[name]
        return None

    def send_key_combo(self, combo):
        """发送一次组合键（如 ctrl+c / shift+Tab / ctrl+alt+Delete）。"""
        parts = [p for p in str(combo or "").split("+") if p != ""]
        if not parts:
            return False
        mods = []
        key_name = parts[-1]
        for p in parts[:-1]:
            m = _MODS.get(p) or _MODS.get(p.lower())
            if m:
                mods.append(KEY_EVDEV[m])
        spec = self._key_spec(key_name)
        if spec is None:
            # 最后一段也可能是修饰键本身（如 "Shift_L"）
            if key_name in KEY_EVDEV and key_name.startswith(("Control", "Shift", "Alt", "Super", "Meta")):
                mods.append(KEY_EVDEV[key_name])
                spec = None
            else:
                return False
        ev, sh = spec if spec else (None, False)
        with self._lock:
            for m in mods:
                self.key_code(m, True)
            if ev is not None:
                if sh:
                    self.key_code(KEY_EVDEV["Shift_L"], True)
                self.key_code(ev, True)
                self.key_code(ev, False)
                if sh:
                    self.key_code(KEY_EVDEV["Shift_L"], False)
            for m in reversed(mods):
                self.key_code(m, False)

    def type_text(self, text):
        """输入文字到当前焦点应用。

        - 纯 ASCII（US 布局可打印字符）：逐键注入；
        - 含中文等非 ASCII：设 Wayland 剪贴板 + Ctrl+V 粘贴（fake_input 只能注入
          物理键码，不走输入法无法上屏中文）；剪贴板不可用时返回 False，由调用方
          退回 xdotool。
        """
        text = str(text or "")
        if not text:
            return True
        if any(ch not in _CHAR_MAP for ch in text):
            try:
                return bool(self.paste_text(text))
            except Exception as e:
                self._log("剪贴板粘贴输入失败: %s" % e)
                return False
        with self._lock:
            for ch in text:
                spec = _CHAR_MAP.get(ch)
                if spec is None:
                    continue
                self._tap_evdev(spec[0], shift=spec[1])
            try:
                return bool(self._flush())
            except Exception:
                return True

    # ---------------- xdotool 命令兼容执行 ----------------
    def exec_cmds(self, cmds):
        """执行 _replay_rc_event 生成的一批 xdotool 风格命令。"""
        if not cmds:
            return True
        try:
            toks_list = [shlex.split(str(c)) for c in cmds]
        except Exception:
            toks_list = [[str(c).strip()] for c in cmds]
        with self._lock:
            dirty = False       # 是否有尚未刷给合成器的旧位置请求
            slept = 0.0         # 累计 sleep，防止异常事件流长时间阻塞回放线程
            for toks in toks_list:
                if not toks:
                    continue
                cmd = toks[0]
                args = toks[1:]
                if cmd == "sleep":
                    # 拖动回放的 press→motion 间隔：先把前面积压的移动/按键刷给
                    # 合成器，再等待，KWin 才能把这一串当成"拖窗口"而非单击。
                    # 限制单次总等待，避免异常事件流把回放线程长时间卡住。
                    if dirty:
                        self._flush()
                        dirty = False
                    try:
                        sec = float(args[0]) if args else 0.0
                    except Exception:
                        sec = 0.0
                    sec = min(max(sec, 0.0), 0.05)
                    if sec > 0 and slept < 1.0:
                        time.sleep(sec)
                        slept += sec
                    continue
                if cmd in ("mousemove", "mousemove_relative"):
                    if len(args) < 2:
                        continue
                    x, y = int(float(args[0])), int(float(args[1]))
                    if cmd == "mousemove_relative":
                        # 由调用方保证绝对坐标；相对移动场景很少，忽略
                        continue
                    self.move_abs(x, y)
                    dirty = True
                elif cmd == "mousedown" and args:
                    code = _BTN_MAP.get(str(args[0]))
                    if code:
                        if dirty:
                            # 先把光标移动交给合成器处理完（更新指针焦点）再按键，
                            # 避免“移动+按下”同一批里点击落在上一个窗口
                            self._flush()
                            time.sleep(0.012)
                            dirty = False
                        self.button(code, True)
                        dirty = True
                elif cmd == "mouseup" and args:
                    code = _BTN_MAP.get(str(args[0]))
                    if code:
                        self.button(code, False)
                        dirty = True
                elif cmd == "click" and args:
                    b = str(args[0])
                    if dirty:
                        self._flush()
                        if b == "4" or b == "5":
                            time.sleep(0.005)
                        else:
                            time.sleep(0.012)
                        dirty = False
                    if b == "4":
                        self.axis(0, 15)
                    elif b == "5":
                        self.axis(0, -15)
                    else:
                        code = _BTN_MAP.get(b)
                        if code:
                            self.button(code, True)
                            self.button(code, False)
                    dirty = True
                elif cmd == "key":
                    # key [--clearmodifiers] <combo>
                    rest = [a for a in args if not str(a).startswith("--")]
                    if rest:
                        self.send_key_combo(rest[0])
                elif cmd == "keydown" and args:
                    spec = self._key_spec(args[0])
                    if spec:
                        if spec[1]:
                            self.key_code(KEY_EVDEV["Shift_L"], True)
                        self.key_code(spec[0], True)
                elif cmd == "keyup" and args:
                    spec = self._key_spec(args[0])
                    if spec:
                        self.key_code(spec[0], False)
                        if spec[1]:
                            self.key_code(KEY_EVDEV["Shift_L"], False)
                elif cmd == "type":
                    # type --clearmodifiers --delay N -- <text>
                    txt = ""
                    if "--" in args:
                        txt = " ".join(args[args.index("--") + 1:])
                    else:
                        plain = [a for a in args if not str(a).startswith("--")]
                        # 跳过 --delay 的参数
                        out = []
                        i = 0
                        while i < len(plain):
                            if plain[i] == "4" or plain[i].isdigit():
                                i += 1
                                continue
                            out.append(plain[i])
                            i += 1
                        txt = " ".join(out)
                    self.type_text(txt)
                else:
                    self._log("Wayland 输入忽略未知命令: %s" % cmd)
            return self._flush()
