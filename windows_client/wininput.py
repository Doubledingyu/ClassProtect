# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""Windows 键鼠注入与回放（Win32 SendInput），以及同步/锁屏时的物理键鼠拦截。

设计要点：
  - 教师端（管理端）下发的键鼠同步/单机远控事件结构与 Linux 端一致：
      cursor {w,h}、move {x,y}、mdown/mup {x,y,btn}、click {x,y,btn}、
      wheel {delta}、key {key}、keydown/keyup {key}、type {text}、reset、
      sync_ping
  - 坐标按 cursor 画布尺寸映射到本机屏幕；
  - 按住拖动期间保留每个 move 并留出真实时间间隔（Windows 窗口拖动需要
    “按下→若干移动→抬起”的连续事件流，不能合并成一条）；
  - reset / 断线时补发全部抬起，避免鼠标键/按键卡住；
  - 键鼠同步/锁定期间用低级钩子（WH_KEYBOARD_LL/WH_MOUSE_LL）拦截物理
    键盘鼠标，但放行我们自己注入的事件（带 INJECTED 标志）。
"""
import ctypes
import threading
import time

from wincommon import IS_WIN, log

# ---------------- 键名 → Windows 虚拟键码 ----------------
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B

MODS = {
    "ctrl": VK_CONTROL, "control": VK_CONTROL, "Control_L": VK_CONTROL,
    "Control_R": VK_CONTROL,
    "shift": VK_SHIFT, "Shift_L": VK_SHIFT, "Shift_R": VK_SHIFT,
    "alt": VK_MENU, "Alt_L": VK_MENU, "Alt_R": VK_MENU,
    "super": VK_LWIN, "win": VK_LWIN, "Super_L": VK_LWIN, "Super_R": VK_LWIN,
    "meta": VK_LWIN,
}

KEYS = {
    "Escape": 0x1B, "Tab": 0x09, "BackSpace": 0x08, "Return": 0x0D,
    "KP_Enter": 0x0D, "space": 0x20,
    "Delete": 0x2E, "Insert": 0x2D, "Home": 0x24, "End": 0x23,
    "Page_Up": 0x21, "Prior": 0x21, "Page_Down": 0x22, "Next": 0x22,
    "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28,
    "Caps_Lock": 0x14, "Num_Lock": 0x90, "Scroll_Lock": 0x91,
    "Print": 0x2C, "Menu": 0x5D,
    "minus": 0xBD, "equal": 0xBB, "comma": 0xBC, "period": 0xBE,
    "slash": 0xBF, "backslash": 0xDC, "semicolon": 0xBA, "apostrophe": 0xDE,
    "bracketleft": 0xDB, "bracketright": 0xDD, "grave": 0xC0,
    "KP_7": 0x67, "KP_8": 0x68, "KP_9": 0x69, "KP_4": 0x64, "KP_5": 0x65,
    "KP_6": 0x66, "KP_1": 0x61, "KP_2": 0x62, "KP_3": 0x63, "KP_0": 0x60,
    "KP_Decimal": 0x6E, "KP_Divide": 0x6F, "KP_Multiply": 0x6A,
    "KP_Add": 0x6B, "KP_Subtract": 0x6D,
    # xdotool 风格符号名（管理端 Ctrl/符号快捷键用）
    "plus": 0xBB, "underscore": 0xBD, "exclam": 0x31, "at": 0x32,
    "numbersign": 0x33, "dollar": 0x34, "percent": 0x35, "asciicircum": 0x36,
    "ampersand": 0x37, "asterisk": 0x38, "parenleft": 0x39, "parenright": 0x30,
}
for _i in range(1, 13):
    KEYS["F%d" % _i] = 0x6F + _i   # F1=0x70 ... F12=0x7B

# 需要带 KEYEVENTF_EXTENDEDKEY 的键
EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
                0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x90, 0x6F, 0xA3, 0xA5}

SHIFTED_SYMBOLS = {"plus": True, "underscore": True, "exclam": True, "at": True,
                   "numbersign": True, "dollar": True, "percent": True,
                   "asciicircum": True, "ampersand": True, "asterisk": True,
                   "parenleft": True, "parenright": True}


def vk_for(name):
    """键名 → 虚拟键码 vk；找不到返回 0。"""
    n = str(name or "").strip()
    if not n:
        return 0
    if len(n) == 1:
        ch = n.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
    if n in MODS:
        return MODS[n]
    if n in KEYS:
        return KEYS[n]
    # 兼容小写/大小写混写（如 "return"、"page_up"）
    low = n.lower()
    for k, v in KEYS.items():
        if k.lower() == low:
            return v
    for k, v in MODS.items():
        if k.lower() == low:
            return v
    return 0


def _needs_shift(name):
    n = str(name or "").strip()
    if n in SHIFTED_SYMBOLS:
        return True
    return len(n) == 1 and n in '~!@#$%^&*()_+{}|:"<>?'


# ---------------- SendInput 常量（平台无关，非 Windows 下为占位） ----------------
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


# ---------------- SendInput 结构（Windows） ----------------
if IS_WIN:
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    _user32 = ctypes.windll.user32


def screen_size():
    """本机主屏分辨率 (宽, 高)。"""
    if IS_WIN:
        try:
            w = int(_user32.GetSystemMetrics(0))
            h = int(_user32.GetSystemMetrics(1))
            if w > 0 and h > 0:
                return w, h
        except Exception:
            pass
    return 1920, 1080


class Injector(object):
    """SendInput 注入器（线程安全）。非 Windows 下只记录调用，供自检使用。"""

    def __init__(self, record=None):
        self._lock = threading.RLock()
        self._pressed_btns = set()
        self._pressed_vks = set()
        self.calls = [] if record is None and not IS_WIN else record

    # ---- 底层 ----
    def _send(self, *inputs):
        if not IS_WIN:
            return
        if not inputs:
            return
        arr = (INPUT * len(inputs))(*inputs)
        try:
            _user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
        except Exception:
            pass

    def _mouse(self, flags, dx=0, dy=0, data=0):
        if not IS_WIN:
            return
        inp = INPUT()
        inp.type = INPUT_MOUSE
        inp.u.mi = MOUSEINPUT(int(dx), int(dy), int(data) & 0xFFFFFFFF, int(flags), 0, 0)
        self._send(inp)

    def _key(self, vk, up=False, extended=None, scan=0, unicode_mode=False):
        if not IS_WIN:
            return
        inp = INPUT()
        inp.type = INPUT_KEYBOARD
        flags = 0
        if up:
            flags |= KEYEVENTF_KEYUP
        if unicode_mode:
            flags |= KEYEVENTF_UNICODE
        else:
            if extended is None:
                extended = vk in EXTENDED_VKS
            if extended:
                flags |= KEYEVENTF_EXTENDEDKEY
        inp.u.ki = KEYBDINPUT(int(vk) if not unicode_mode else 0, int(scan), flags, 0, 0)
        self._send(inp)

    # ---- 对外动作 ----
    def move_abs(self, x, y):
        with self._lock:
            if self.calls is not None:
                self.calls.append(("move", int(x), int(y)))
            w, h = screen_size()
            nx = int(round(max(0, min(int(x), w - 1)) * 65535.0 / max(1, w - 1)))
            ny = int(round(max(0, min(int(y), h - 1)) * 65535.0 / max(1, h - 1)))
            self._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, nx, ny)

    def button(self, btn, down):
        b = str(btn or "1")
        with self._lock:
            if self.calls is not None:
                self.calls.append(("btn", b, bool(down)))
            if b == "3":
                fl = MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP
            elif b == "2":
                fl = MOUSEEVENTF_MIDDLEDOWN if down else MOUSEEVENTF_MIDDLEUP
            else:
                b = "1"
                fl = MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP
            if down:
                self._pressed_btns.add(b)
            else:
                self._pressed_btns.discard(b)
            self._mouse(fl)

    def click(self, btn="1"):
        self.button(btn, True)
        time.sleep(0.02)
        self.button(btn, False)

    def wheel(self, delta):
        with self._lock:
            d = int(delta or 0)
            if self.calls is not None:
                self.calls.append(("wheel", d))
            if d == 0:
                return
            steps = max(-10, min(10, abs(d)))
            for _ in range(steps):
                self._mouse(MOUSEEVENTF_WHEEL, data=(120 if d > 0 else -120))

    def key_down(self, name):
        with self._lock:
            vk = vk_for(name)
            if self.calls is not None:
                self.calls.append(("key_down", str(name), vk))
            if not vk:
                return
            if _needs_shift(name) and vk not in (VK_SHIFT,):
                self._key(VK_SHIFT)
            self._key(vk)
            self._pressed_vks.add(vk)

    def key_up(self, name):
        with self._lock:
            vk = vk_for(name)
            if self.calls is not None:
                self.calls.append(("key_up", str(name), vk))
            if not vk:
                return
            self._key(vk, up=True)
            self._pressed_vks.discard(vk)
            if _needs_shift(name) and vk not in (VK_SHIFT,):
                self._key(VK_SHIFT, up=True)

    def key_tap(self, name):
        with self._lock:
            if self.calls is not None:
                self.calls.append(("key", str(name)))
            vk = vk_for(name)
            if not vk:
                return
            shift = _needs_shift(name) and vk not in (VK_SHIFT,)
            if shift:
                self._key(VK_SHIFT)
            self._key(vk)
            time.sleep(0.01)
            self._key(vk, up=True)
            if shift:
                self._key(VK_SHIFT, up=True)

    def key_combo(self, combo):
        """组合键，如 "ctrl+c"、"ctrl+shift+alt+super+Delete"、"Return"。"""
        parts = [x.strip() for x in str(combo or "").split("+") if x.strip()]
        if not parts:
            return
        with self._lock:
            if self.calls is not None:
                self.calls.append(("combo", "+".join(parts)))
            mods = []
            for p in parts[:-1]:
                vk = MODS.get(p) or MODS.get(p.lower()) or vk_for(p)
                if vk:
                    mods.append(vk)
            main = parts[-1]
            main_vk = vk_for(main)
            for vk in mods:
                self._key(vk)
            if main_vk:
                if _needs_shift(main) and VK_SHIFT not in mods:
                    self._key(VK_SHIFT)
                self._key(main_vk)
                time.sleep(0.012)
                self._key(main_vk, up=True)
                if _needs_shift(main) and VK_SHIFT not in mods:
                    self._key(VK_SHIFT, up=True)
            elif len(main) == 1:
                self._type_unicode(main)
            for vk in reversed(mods):
                self._key(vk, up=True)

    def _type_unicode(self, text):
        for ch in str(text):
            cp = ord(ch)
            self._key(0, up=False, scan=cp, unicode_mode=True)
            self._key(0, up=True, scan=cp, unicode_mode=True)

    def type_text(self, text):
        text = str(text or "")
        if not text:
            return
        with self._lock:
            if self.calls is not None:
                self.calls.append(("type", text))
            self._type_unicode(text)

    def release_all(self):
        """松开全部仍按着的鼠标键与键盘键（reset/断线时调用，防卡键）。"""
        with self._lock:
            if self.calls is not None:
                self.calls.append(("release_all",))
            for b in list(self._pressed_btns):
                self.button(b, False)
            for vk in list(self._pressed_vks):
                self._key(vk, up=True)
            self._pressed_btns.clear()
            self._pressed_vks.clear()
            if IS_WIN:
                for vk in (VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN,
                           0x5C, 0x91, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5):
                    self._key(vk, up=True)


# ---------------- 事件回放（与 Linux 端 _apply_live_events 语义一致） ----------------
def _map_coord(x, y, src):
    if src and src[0] > 0 and src[1] > 0:
        sw, sh = src
        dw, dh = screen_size()
        x = int(x * dw / float(sw))
        y = int(y * dh / float(sh))
    return max(0, min(int(x), 10000)), max(0, min(int(y), 10000))


def replay_events(events, state, injector, drag_gap=0.010, press_gap=0.03):
    """回放一批事件，返回更新后的 since。

    state: {"since":0, "src":None, "pressed":set(), "sync_ts":0.0,
            "sync_enabled":False, "on_event":callable|None}
    """
    if not events:
        return state.get("since", 0)
    pressed = state.get("pressed")
    if pressed is None:
        pressed = state["pressed"] = set()
    # 1) 合并空闲移动；拖动期间（未松开）保留每个点
    merged = []
    for e in events:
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
                item["_drag"] = True
            merged.append(item)

    for e in merged:
        try:
            state["since"] = max(int(state.get("since", 0)), int(e.get("seq", 0)))
        except Exception:
            pass
        t = e.get("t")
        if t == "sync_ping":
            state["sync_ts"] = time.time()
            continue
        if t == "cursor":
            try:
                w, h = int(e.get("w") or 0), int(e.get("h") or 0)
            except Exception:
                w = h = 0
            if w > 0 and h > 0:
                state["src"] = (w, h)
            continue
        if t == "reset":
            injector.release_all()
            state["src"] = None
            state["pressed"] = set()
            pressed = state["pressed"]
            continue
        if t in ("move", "mdown", "mup", "click", "wheel"):
            btn = str(e.get("btn", "1"))
            if btn not in ("1", "2", "3"):
                btn = "1"
            if t == "mup":
                injector.button(btn, False)
                continue
            if t == "wheel":
                injector.wheel(int(e.get("delta") or 0))
                continue
            x, y = e.get("x"), e.get("y")
            if x is None or y is None:
                continue
            try:
                x, y = int(x), int(y)
            except Exception:
                continue
            x, y = _map_coord(x, y, state.get("src"))
            injector.move_abs(x, y)
            if e.get("_drag"):
                time.sleep(drag_gap)
            if t == "mdown":
                time.sleep(press_gap)
                injector.button(btn, True)
            elif t == "click":
                injector.click(btn)
            continue
        if t == "key":
            injector.key_combo(e.get("key", ""))
            continue
        if t == "keydown":
            injector.key_down(e.get("key", ""))
            continue
        if t == "keyup":
            injector.key_up(e.get("key", ""))
            continue
        if t == "type":
            injector.type_text(e.get("text", ""))
            continue
    if state.get("sync_enabled"):
        state["sync_ts"] = time.time()
    return state.get("since", 0)


# ---------------- 低级钩子：拦截物理键鼠（同步/锁屏用） ----------------
class InputBlocker(object):
    """WH_KEYBOARD_LL + WH_MOUSE_LL 低级钩子：回调返回 1 吞掉物理事件。

    allow_injected=True 时放行带 INJECTED 标志的事件（键鼠同步时老师注入
    的 SendInput 要能生效）；锁屏时 allow_injected=False 全部拦截。
    必须在带消息循环的线程里安装；本类自己起线程跑 GetMessage 循环。
    非 Windows 下空实现（仅记录状态，便于自检）。
    """

    def __init__(self):
        self._active = False
        self._allow_injected = True
        self._tid = 0
        self._thread = None
        self._hook_kb = None
        self._hook_ms = None
        self._kb_proc = None
        self._ms_proc = None
        self._ready = threading.Event()
        self.ok = False

    def active(self):
        return self._active

    def start(self, allow_injected=True):
        if self._active:
            self._allow_injected = bool(allow_injected)
            return True
        self._allow_injected = bool(allow_injected)
        self._active = True
        if not IS_WIN:
            self.ok = True
            return True
        self._ready.clear()
        self._thread = threading.Thread(target=self._pump, name="lp-win-hooks", daemon=True)
        self._thread.start()
        self._ready.wait(1.5)
        return bool(self.ok)

    def stop(self):
        self._active = False
        if not IS_WIN:
            self.ok = False
            return
        try:
            if self._tid:
                _user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)  # WM_QUIT
        except Exception:
            pass
        th, self._thread = self._thread, None
        if th is not None:
            try:
                th.join(1.0)
            except Exception:
                pass
        self.ok = False

    def _pump(self):
        try:
            from ctypes import wintypes
            self._tid = int(ctypes.windll.kernel32.GetCurrentThreadId())
            WH_KEYBOARD_LL = 13
            WH_MOUSE_LL = 14

            class KBDLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                            ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                            ("dwExtraInfo", ctypes.c_size_t)]

            class MSLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                            ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                            ("dwExtraInfo", ctypes.c_size_t)]

            LRESULT = ctypes.c_ssize_t
            HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
            _user32.SetWindowsHookExW.restype = ctypes.c_void_p
            _user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
            _user32.CallNextHookEx.restype = LRESULT
            _user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                               wintypes.WPARAM, wintypes.LPARAM]
            _user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]

            def _kb(nCode, wParam, lParam):
                try:
                    if nCode >= 0 and self._active:
                        kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                        injected = bool(kb.flags & 0x10)  # LLKHF_INJECTED
                        if not (self._allow_injected and injected):
                            return 1
                except Exception:
                    pass
                return _user32.CallNextHookEx(None, nCode, wParam, lParam)

            def _ms(nCode, wParam, lParam):
                try:
                    if nCode >= 0 and self._active:
                        ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                        injected = bool(ms.flags & 0x01)  # LLMHF_INJECTED
                        if not (self._allow_injected and injected):
                            return 1
                except Exception:
                    pass
                return _user32.CallNextHookEx(None, nCode, wParam, lParam)

            self._kb_proc = HOOKPROC(_kb)
            self._ms_proc = HOOKPROC(_ms)
            hmod = ctypes.windll.kernel32.GetModuleHandleW(None)
            self._hook_kb = _user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_proc, hmod, 0)
            self._hook_ms = _user32.SetWindowsHookExW(WH_MOUSE_LL, self._ms_proc, hmod, 0)
            self.ok = bool(self._hook_kb and self._hook_ms)
            self._ready.set()
            if not self.ok:
                return
            msg = wintypes.MSG()
            while self._active:
                r = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r <= 0:
                    break
            try:
                if self._hook_kb:
                    _user32.UnhookWindowsHookEx(self._hook_kb)
                if self._hook_ms:
                    _user32.UnhookWindowsHookEx(self._hook_ms)
            except Exception:
                pass
            self._hook_kb = self._hook_ms = None
            self.ok = False
        except Exception as e:
            log("键鼠拦截钩子启动失败: %s" % e)
            self.ok = False
            self._ready.set()
