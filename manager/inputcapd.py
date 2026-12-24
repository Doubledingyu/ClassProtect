#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""教师机键鼠全局采集守护进程（Wayland 会话也能采到真实键鼠）。

背景：管理端以普通用户运行；在银河麒麟 UKUI Wayland 会话下，X11 的
`xinput test-xi2 --root` 只能看到 XWayland 内部事件，采不到 Wayland 原生
应用的键盘/鼠标，键鼠同步等于失效。普通用户也无权读 /dev/input/event*。

因此由安装包注册一个 root systemd 服务（labprotect-inputcap）运行本程序：
  - 直接读 /dev/input/event* 的键盘/鼠标/触摸板事件，翻译成与 inputsync 相同
    的 JSON 事件（move/mdown/mup/wheel/keydown/keyup）；
  - 通过 Unix 套接字 /run/labprotect/inputcap.sock 推送给管理端（只允许
    管理员账号 uid 或 root 连接，SO_PEERCRED 校验）；
  - 仅“读”输入事件、不独占设备，不影响老师本机正常使用；支持热插拔重扫。

测试可通过环境变量替换设备目录/套接字/分辨率（用 FIFO 模拟 evdev 设备）：
  LABPROTECT_INPUTCAP_SOCK / _DEVDIR / _UIDFILE / _DEVS / _SCREEN
"""
import errno
import fcntl
import glob
import json
import os
import re
import selectors
import signal
import socket
import struct
import subprocess
import sys
import time

DEFAULT_SOCK = "/run/labprotect/inputcap.sock"
DEFAULT_DEVDIR = "/dev/input"
DEFAULT_UIDFILE = "/etc/labprotect-manager/inputcap.uid"

# 可能对键鼠设备做 EVIOCGRAB 独占的麒麟常驻输入服务（按可能性排序）。
# 只在“管理端正在同步（有客户端连着）且设备被独占读不到事件”时临时停掉，
# 同步结束/客户端断开时立刻恢复，用户不需要动手。
GRAB_SUSPECT_UNITS = ("ukui-input-gather", "com.monitorkey", "ppts")

# ---------------- ioctl / evdev 常量 ----------------
_IOC_READ = 2
_IOC_WRITE = 1


def _ioc(direction, typ, nr, size):
    return ((direction << 30) | ((size & 0x3fff) << 16) |
            ((ord(typ) & 0xff) << 8) | (nr & 0xff))


def _EVIOCGNAME(n=256):
    return _ioc(_IOC_READ, "E", 0x06, n)


def _EVIOCGBIT(ev, n):
    return _ioc(_IOC_READ, "E", 0x20 + ev, n)


_EVIOCGABS = lambda axis: _ioc(_IOC_READ, "E", 0x40 + axis, 24)
_EVIOCGRAB = _ioc(_IOC_WRITE, "E", 0x90, 4)      # 独占设备（其它读者将收不到事件）


def probe_grab(fd):
    """探测设备是否已被其它程序独占（EVIOCGRAB）。

    返回 "free"（没人独占，已立刻放开）/ "busy"（被别的程序独占，EBUSY）/
    "err:…"（其它原因，例如不是 evdev 设备）。EVIOCGRAB 是独占的：
    能抓到自己手里就说明没人独占；EBUSY 说明有程序 grab 着它，
    这时所有其它读者（包括本采集服务）都收不到任何事件 → 表现为 0 事件。
    """
    try:
        fcntl.ioctl(fd, _EVIOCGRAB, 1)
    except OSError as e:
        if e.errno == errno.EBUSY:
            return "busy"
        return "err:%s" % (e.strerror or e)
    try:
        fcntl.ioctl(fd, _EVIOCGRAB, 0)            # 立刻放开，不能影响老师正常使用
    except OSError as e:
        # 极端情况放不开：绝不能留着这个 fd 继续独占键鼠（调用方会把它关掉释放）
        return "err:ungrab:%s" % (e.strerror or e)
    return "free"

EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
SYN_REPORT, SYN_DROPPED = 0, 3
KEY_A, KEY_Z, KEY_SPACE = 30, 44, 57
REL_X, REL_Y = 0, 1
REL_WHEEL = 8
ABS_X, ABS_Y = 0, 1
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 272, 273, 274
BTN_TOOL_FINGER, BTN_TOUCH = 325, 330
_BTN_NAME = {BTN_LEFT: "1", BTN_MIDDLE: "2", BTN_RIGHT: "3"}

# Linux evdev 键码 → 学生端回放认识的名字（与 wlinput.KEY_EVDEV 一致）
EVDEV_KEYSYM = {
    1: "Escape", 2: "1", 3: "2", 4: "3", 5: "4", 6: "5", 7: "6", 8: "7",
    9: "8", 10: "9", 11: "0", 12: "minus", 13: "equal", 14: "BackSpace",
    15: "Tab", 16: "q", 17: "w", 18: "e", 19: "r", 20: "t", 21: "y",
    22: "u", 23: "i", 24: "o", 25: "p", 26: "bracketleft", 27: "bracketright",
    28: "Return", 29: "Control_L", 30: "a", 31: "s", 32: "d", 33: "f",
    34: "g", 35: "h", 36: "j", 37: "k", 38: "l", 39: "semicolon",
    40: "apostrophe", 41: "grave", 42: "Shift_L", 43: "backslash", 44: "z",
    45: "x", 46: "c", 47: "v", 48: "b", 49: "n", 50: "m", 51: "comma",
    52: "period", 53: "slash", 54: "Shift_R", 56: "Alt_L", 57: "space",
    58: "Caps_Lock", 59: "F1", 60: "F2", 61: "F3", 62: "F4", 63: "F5",
    64: "F6", 65: "F7", 66: "F8", 67: "F9", 68: "F10", 69: "Num_Lock",
    70: "Scroll_Lock", 71: "KP_7", 72: "KP_8", 73: "KP_9", 75: "KP_4",
    76: "KP_5", 77: "KP_6", 79: "KP_1", 80: "KP_2", 81: "KP_3", 82: "KP_0",
    83: "KP_Decimal", 87: "F11", 88: "F12", 96: "KP_Enter", 97: "Control_R",
    98: "KP_Divide", 99: "Print", 100: "Alt_R", 102: "Home", 103: "Up",
    104: "Prior", 105: "Left", 106: "Right", 107: "End", 108: "Down",
    109: "Next", 110: "Insert", 111: "Delete", 125: "Super_L",
    126: "Super_R", 127: "Menu",
}

_EV_FMT = "@llHHi"          # struct input_event：tv_sec, tv_usec, type, code, value
_EV_SIZE = struct.calcsize(_EV_FMT)

_BITS_BYTES = 96
# 注意：不要按 "virtual" 一刀切跳过！麒麟输入法的 "CPIS Virtual Keyboard"、虚拟机里的
# "Virtual USB Mouse" 等虚拟设备可能就是系统真正在用的键盘/鼠标来源，跳过了它们就会
# 出现「设备明明在用、采集服务却 0 事件」。只跳过我们自己的/labprotect/uinput/xtest 模拟设备。
_SKIP_NAME_WORDS = ("labprotect", "uinput", "xtest")


def _bit_set(buf, code):
    if not buf or code < 0 or code >= len(buf) * 8:
        return False
    return bool((buf[code >> 3] >> (code & 7)) & 1)


def classify(name, ev_bits, key_bits, rel_bits, abs_bits):
    lname = (name or "").lower()
    for w in _SKIP_NAME_WORDS:
        if w in lname:
            return None
    if not _bit_set(ev_bits, EV_KEY):
        return None
    if (_bit_set(key_bits, KEY_A) and _bit_set(key_bits, KEY_Z)
            and _bit_set(key_bits, KEY_SPACE)):
        return "keyboard"
    if (_bit_set(ev_bits, EV_REL) and _bit_set(rel_bits, REL_X)
            and _bit_set(rel_bits, REL_Y) and _bit_set(key_bits, BTN_LEFT)):
        return "mouse"
    if (_bit_set(ev_bits, EV_ABS) and _bit_set(abs_bits, ABS_X)
            and _bit_set(abs_bits, ABS_Y)
            and (_bit_set(key_bits, BTN_TOUCH)
                 or _bit_set(key_bits, BTN_TOOL_FINGER)
                 or _bit_set(key_bits, BTN_LEFT))):
        return "touch"
    return None


def skip_reason(name, ev_bits, key_bits, rel_bits, abs_bits):
    """给被 classify 跳过的设备一个可读原因（随握手发给管理端，便于现场排查）。"""
    lname = (name or "").lower()
    for w in _SKIP_NAME_WORDS:
        if w in lname:
            return "名称含 %s 被忽略" % w
    if not _bit_set(ev_bits, EV_KEY):
        return "没有按键事件能力"
    return "不匹配键盘/鼠标/触摸特征"


def _get_bits(fd, ev, nbytes=_BITS_BYTES):
    buf = bytearray(nbytes)
    try:
        res = fcntl.ioctl(fd, _EVIOCGBIT(ev, nbytes), buf, True)
    except OSError:
        return b""
    return bytes(res if isinstance(res, (bytes, bytearray)) else buf)


def _get_name(fd):
    buf = bytearray(256)
    try:
        res = fcntl.ioctl(fd, _EVIOCGNAME(256), buf, True)
    except OSError:
        return ""
    raw = res if isinstance(res, (bytes, bytearray)) else buf
    return bytes(raw).split(b"\0")[0].decode("utf-8", "ignore").strip()


def _get_abs_range(fd, axis):
    buf = bytearray(struct.calcsize("@6i"))
    try:
        res = fcntl.ioctl(fd, _EVIOCGABS(axis), buf, True)
        # Python 3.8 的 fcntl.ioctl(bytearray, mutate=True) 返回的是 int（内核返回值），
        # 真数据在就地修改后的 buf 里。原先写 bytes(res if res else buf) 会在 res 非 0
        # 时变成 bytes(整数)（全 0），导致触摸屏范围恒为 (0,0)、坐标按 0-4095 原值乱跳。
        raw = res if isinstance(res, (bytes, bytearray)) else buf
        vals = struct.unpack("@6i", bytes(raw)[:24])
        if vals[2] > vals[1]:
            return vals[1], vals[2]
    except Exception:
        pass
    return 0, 0


def detect_screen_size():
    env = os.environ.get("LABPROTECT_INPUTCAP_SCREEN", "").strip()
    m = re.match(r"^(\d+)x(\d+)$", env)
    if m:
        return max(1, int(m.group(1))), max(1, int(m.group(2)))
    best = None
    for p in glob.glob("/sys/class/drm/card*-*/modes"):
        try:
            with open(p) as f:
                for line in f:
                    m = re.match(r"^(\d+)x(\d+)$", line.strip())
                    if m:
                        w, h = int(m.group(1)), int(m.group(2))
                        if w > 0 and h > 0 and (best is None or w * h > best[0] * best[1]):
                            best = (w, h)
                        break
        except Exception:
            pass
    if best:
        return best
    try:
        with open("/sys/class/graphics/fb0/virtual_size") as f:
            parts = f.read().strip().split(",")
            if len(parts) == 2:
                return max(1, int(parts[0])), max(1, int(parts[1]))
    except Exception:
        pass
    return 1920, 1080


class Pointer(object):
    """全局指针位置（教师机屏幕像素坐标）。"""

    def __init__(self, w, h):
        self.w, self.h = max(1, int(w)), max(1, int(h))
        self.x, self.y = self.w // 2, self.h // 2

    def resize(self, w, h):
        self.w, self.h = max(1, int(w)), max(1, int(h))
        self.x = max(0, min(self.x, self.w - 1))
        self.y = max(0, min(self.y, self.h - 1))

    def move_by(self, dx, dy):
        nx = max(0, min(self.w - 1, self.x + int(dx)))
        ny = max(0, min(self.h - 1, self.y + int(dy)))
        changed = (nx != self.x or ny != self.y)
        self.x, self.y = nx, ny
        return changed

    def move_to(self, x, y):
        nx = max(0, min(self.w - 1, int(x)))
        ny = max(0, min(self.h - 1, int(y)))
        changed = (nx != self.x or ny != self.y)
        self.x, self.y = nx, ny
        return changed


class Device(object):
    def __init__(self, path, name, kind, fd):
        self.path, self.name, self.kind, self.fd = path, name, kind, fd
        self.grab = ""             # probe_grab 结果：free / busy / err:…
        self.buf = b""
        self.rel_dx = 0
        self.rel_dy = 0
        self.abs_cur = {}
        self.abs_range = {}
        self.touch_down = False
        if kind == "touch":
            self.abs_range[ABS_X] = _get_abs_range(fd, ABS_X)
            self.abs_range[ABS_Y] = _get_abs_range(fd, ABS_Y)


def translate_event(dev, ev_type, code, value, pointer):
    """把一条 evdev 事件变成同步事件列表。"""
    if ev_type == EV_SYN:
        if code == SYN_DROPPED:
            dev.rel_dx = dev.rel_dy = 0
            return []
        if code == SYN_REPORT:
            out = []
            # 不限定 kind == "mouse"：键盘+鼠标二合一的虚拟设备（如 CPIS Virtual Keyboard）
            # 会被 classify 判成 keyboard，若这里只认 mouse 就会把它的鼠标移动全丢掉。
            if dev.rel_dx or dev.rel_dy:
                # 即使模拟指针到达边缘也要继续发 move 信号：教师端管理程序会用
                # XQueryPointer 的真实坐标覆盖，不能因为模拟坐标不变就丢移动事件
                pointer.move_by(dev.rel_dx, dev.rel_dy)
                out.append({"t": "move", "x": pointer.x, "y": pointer.y})
                dev.rel_dx = dev.rel_dy = 0
            elif dev.kind == "touch" and dev.abs_cur:
                if _touch_update(dev, pointer):
                    out.append({"t": "move", "x": pointer.x, "y": pointer.y})
            return out
        return []
    if ev_type == EV_REL:
        if code == REL_X:
            dev.rel_dx += int(value)
        elif code == REL_Y:
            dev.rel_dy += int(value)
        elif code == REL_WHEEL:
            # 滚轮：evdev REL_WHEEL(8) 正=向上/远离用户，与学生端 wheel delta=+1 一致
            try:
                steps = int(value)
            except Exception:
                steps = 0
            steps = max(-10, min(10, steps))
            return [{"t": "wheel", "delta": 1 if steps > 0 else -1}
                    for _ in range(abs(steps))]
        return []
    if ev_type == EV_ABS:
        if dev.kind == "touch" and code in (ABS_X, ABS_Y):
            dev.abs_cur[code] = int(value)
        return []
    if ev_type == EV_KEY:
        if code in _BTN_NAME:
            btn = _BTN_NAME[code]
            if value == 1:
                return [{"t": "mdown", "btn": btn, "x": pointer.x, "y": pointer.y}]
            if value == 0:
                return [{"t": "mup", "btn": btn, "x": pointer.x, "y": pointer.y}]
            return []
        if code == BTN_TOUCH and dev.kind == "touch":
            if value == 1:
                _touch_update(dev, pointer)
                dev.touch_down = True
                return [{"t": "mdown", "btn": "1", "x": pointer.x, "y": pointer.y}]
            if value == 0:
                dev.touch_down = False
                return [{"t": "mup", "btn": "1", "x": pointer.x, "y": pointer.y}]
            return []
        if dev.kind == "keyboard":
            name = EVDEV_KEYSYM.get(code)
            if not name:
                return []
            if value in (1, 2):
                return [{"t": "keydown", "key": name}]
            if value == 0:
                return [{"t": "keyup", "key": name}]
        return []
    return []


def _touch_update(dev, pointer):
    ax = dev.abs_cur.get(ABS_X)
    ay = dev.abs_cur.get(ABS_Y)
    if ax is None or ay is None:
        return False
    xmin, xmax = dev.abs_range.get(ABS_X, (0, 0))
    ymin, ymax = dev.abs_range.get(ABS_Y, (0, 0))
    if xmax > xmin:
        px = (ax - xmin) * (pointer.w - 1) / float(xmax - xmin)
    else:
        px = ax
    if ymax > ymin:
        py = (ay - ymin) * (pointer.h - 1) / float(ymax - ymin)
    else:
        py = ay
    return pointer.move_to(round(px), round(py))


def compress_moves(events):
    """合并连续 move；按住鼠标拖动期间保留全部轨迹点（否则拖窗口只剩首尾两点）。"""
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


class InputCapDaemon(object):
    HARDWARE_RESCAN_SEC = 2.0

    def __init__(self, sock_path=None, dev_dir=None, uidfile=None, fake_devs=None,
                 screen=None):
        self.sock_path = sock_path or os.environ.get("LABPROTECT_INPUTCAP_SOCK", DEFAULT_SOCK)
        self.dev_dir = dev_dir or os.environ.get("LABPROTECT_INPUTCAP_DEVDIR", DEFAULT_DEVDIR)
        self.uidfile = uidfile or os.environ.get("LABPROTECT_INPUTCAP_UIDFILE", DEFAULT_UIDFILE)
        self.fake_devs = fake_devs if fake_devs is not None else os.environ.get(
            "LABPROTECT_INPUTCAP_DEVS", "")
        if screen:
            self.w, self.h = screen
        else:
            self.w, self.h = detect_screen_size()
        self.pointer = Pointer(self.w, self.h)
        self.selector = selectors.DefaultSelector()
        self.server = None
        self.clients = []
        self.devs = {}          # path -> Device
        self.skipped = {}       # event 文件名 -> {"p","n","why"} 未识别/被忽略的设备（诊断用）
        # 运行计数（0 事件排查）：每个设备被读了几次/多少字节、生成了多少事件
        self.stat = {"start": time.time(), "in": {}, "out": 0, "drop": 0}
        self._last_stat_ts = 0.0
        self.allowed_uid = self._load_allowed_uid()
        # 有活动桌面会话（/run/user/<uid> 存在）的本机用户都允许连接：
        # 安装时记录的 uid 可能因图形安装取到别的普通用户而“对不上”，
        # 导致管理端连上后立刻被断开、键鼠同步用不了。
        self.run_user_dir = os.environ.get("LABPROTECT_RUN_USER_DIR", "/run/user")
        self.running = True
        self._last_scan = 0.0
        self.suspended = []     # 本次同步期间被我们临时停掉的独占服务（断开时恢复）

    def _load_allowed_uid(self):
        try:
            with open(self.uidfile) as f:
                v = f.read().strip()
            if v.isdigit():
                return int(v)
        except Exception:
            pass
        return None

    def _uid_allowed(self, uid):
        """是否允许该 uid 连接：root / 记录的管理用户 / 有活动登录会话的本机用户。"""
        try:
            uid = int(uid)
        except Exception:
            return False
        if uid == 0:
            return True
        if self.allowed_uid is None or uid == self.allowed_uid:
            return True
        try:
            if os.path.isdir(os.path.join(self.run_user_dir, str(uid))):
                return True
        except Exception:
            pass
        return False

    # ---------------- 设备被其它服务独占（EVIOCGRAB）的自动处理 ----------------
    def _suspended_file(self):
        return os.path.join(os.path.dirname(self.sock_path), "inputcapd.suspended")

    def _systemctl(self, action, unit):
        try:
            r = subprocess.run(["systemctl", action, unit], timeout=6,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return r.returncode == 0
        except Exception:
            return False

    def _is_active(self, unit):
        try:
            r = subprocess.run(["systemctl", "is-active", "--quiet", unit], timeout=4)
            return r.returncode == 0
        except Exception:
            return False

    def _recheck_grabs(self):
        """重新探测所有已打开设备的独占状态（更新 dev.grab）。"""
        for d in list(self.devs.values()):
            try:
                d.grab = probe_grab(d.fd)
            except Exception:
                pass

    def _has_grab_busy(self):
        return any(getattr(d, "grab", "") == "busy" for d in self.devs.values())

    def _save_suspended(self):
        try:
            p = self._suspended_file()
            if self.suspended:
                with open(p, "w") as f:
                    json.dump(list(self.suspended), f)
            elif os.path.exists(p):
                os.unlink(p)
        except Exception:
            pass

    def _restore_grabbers(self):
        """把同步期间临时停掉的独占服务重新启动（同步结束时调用，失败也不抛）。"""
        units = list(self.suspended or [])
        if not units:
            return
        self.suspended = []
        self._save_suspended()
        for unit in units:
            self._systemctl("start", unit)

    def _restore_orphan_suspensions(self):
        """采集服务上次异常退出时可能留着被停掉的服务，启动时恢复它们。"""
        try:
            p = self._suspended_file()
            if os.path.exists(p):
                try:
                    units = json.load(open(p))
                except Exception:
                    units = []
                for u in units or []:
                    self._systemctl("start", str(u))
                os.unlink(p)
        except Exception:
            pass

    def _release_grabbers(self):
        """设备被其它服务 EVIOCGRAB 独占时，临时停掉可疑服务，返回是否已放开。

        只在管理端开始同步（有客户端连着）时调用；停掉的服务记在 self.suspended，
        客户端断开/采集服务退出时由 _restore_grabbers() 恢复。若停了也没放开（不是
        这些服务独占的），立刻把刚停的重新启动恢复原状，避免无谓改动系统。
        """
        if not self._has_grab_busy():
            return True
        newly = []
        for unit in GRAB_SUSPECT_UNITS:
            if unit in (self.suspended or []) or not self._is_active(unit):
                continue
            if not self._systemctl("stop", unit):
                continue
            newly.append(unit)
            self._recheck_grabs()
            if not self._has_grab_busy():
                break
        if self._has_grab_busy():
            for unit in newly:
                self._systemctl("start", unit)
            return False
        self.suspended = list(self.suspended or []) + newly
        self._save_suspended()
        try:
            if newly:
                sys.stderr.write("labprotect-inputcap: 键鼠设备被其它服务独占，"
                                 "已临时停止 %s（同步结束后自动恢复）\n" % "、".join(newly))
                sys.stderr.flush()
        except Exception:
            pass
        return True

    # ---------------- 设备扫描 ----------------
    def _fake_spec(self):
        """LABPROTECT_INPUTCAP_DEVS="event5:mouse,event6:keyboard"（测试用）。"""
        spec = {}
        for part in (self.fake_devs or "").split(","):
            part = part.strip()
            if not part or ":" not in part:
                continue
            nm, kind = part.split(":", 1)
            if kind in ("mouse", "keyboard", "touch"):
                spec[os.path.join(self.dev_dir, nm.strip())] = kind.strip()
        return spec

    def _open_device(self, path, kind, name=""):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            return None
        try:
            dev = Device(path, name, kind, fd)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            return None
        try:
            dev.grab = probe_grab(fd)   # 是否被别的程序 EVIOCGRAB 独占（独占时读不到事件）
        except Exception:
            dev.grab = ""
        if str(dev.grab).startswith("err:ungrab"):
            # 探测时抓到了独占却没能放开：立刻关掉 fd（内核随 fd 关闭自动释放 grab），
            # 绝不把这个 fd 留着，避免变成“我们把老师的键鼠独占了”
            try:
                os.close(fd)
            except OSError:
                pass
            return None
        self.devs[path] = dev
        try:
            self.selector.register(fd, selectors.EVENT_READ, ("dev", dev))
        except Exception:
            pass
        return dev

    def _devs_list(self):
        out = []
        for d in sorted(self.devs.values(), key=lambda x: x.path):
            out.append({"p": os.path.basename(d.path), "n": d.name, "k": d.kind,
                        "g": getattr(d, "grab", "")})
        return out

    def _skip_list(self):
        return [dict(v) for _, v in sorted((self.skipped or {}).items())]

    def _publish_diag(self):
        """设备识别结果变化时打印到日志（journalctl -u labprotect-inputcap 可见）。"""
        try:
            key = json.dumps([self._devs_list(), self._skip_list()],
                             sort_keys=True, ensure_ascii=False)
        except Exception:
            return
        if key == getattr(self, "_last_diag_key", None):
            return
        self._last_diag_key = key
        try:
            ds = ["%s %s%s" % (d["k"], d["n"] or d["p"],
                               "（被其它程序独占Grab）" if d.get("g") == "busy" else "")
                  for d in self._devs_list()]
            sk = ["%s(%s)" % (s.get("n") or s.get("p"), s.get("why")) for s in self._skip_list()]
            sys.stderr.write("labprotect-inputcap: 已识别键鼠 %s；跳过 %s\n"
                             % ("、".join(ds) if ds else "无",
                                "、".join(sk) if sk else "无"))
            sys.stderr.flush()
        except Exception:
            pass

    def scan(self):
        fake = self._fake_spec()
        skipped = {}
        if fake:
            for path, kind in fake.items():
                if path not in self.devs and os.path.exists(path):
                    self._open_device(path, kind, os.path.basename(path))
            # 清理已消失的测试设备
            for path in list(self.devs.keys()):
                if path in fake and not os.path.exists(path):
                    self._drop_device(self.devs[path])
            self.skipped = skipped
            self._publish_diag()
            return
        seen = set()
        for path in sorted(glob.glob(os.path.join(self.dev_dir, "event*"))):
            seen.add(path)
            if path in self.devs:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as e:
                skipped[os.path.basename(path)] = {
                    "p": os.path.basename(path), "n": "",
                    "why": "打开失败：%s" % (e.strerror or e)}
                continue
            try:
                name = _get_name(fd)
                ev = _get_bits(fd, EV_SYN)
                key = _get_bits(fd, EV_KEY)
                rel = _get_bits(fd, EV_REL)
                absb = _get_bits(fd, EV_ABS)
                kind = classify(name, ev, key, rel, absb)
            finally:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if kind:
                self._open_device(path, kind, name)
            else:
                skipped[os.path.basename(path)] = {
                    "p": os.path.basename(path), "n": name,
                    "why": skip_reason(name, ev, key, rel, absb)}
        for path in list(self.devs.keys()):
            if path not in seen and not fake:
                self._drop_device(self.devs[path])
        self.skipped = skipped
        self._publish_diag()

    def _drop_device(self, dev):
        try:
            self.selector.unregister(dev.fd)
        except Exception:
            pass
        try:
            os.close(dev.fd)
        except OSError:
            pass
        self.devs.pop(dev.path, None)

    # ---------------- 套接字/客户端 ----------------
    def setup(self):
        d = os.path.dirname(self.sock_path)
        if d:
            os.makedirs(d, exist_ok=True)
        self._restore_orphan_suspensions()   # 上次异常退出遗留的临时停服务，先恢复
        try:
            os.unlink(self.sock_path)
        except OSError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.setblocking(False)
        s.bind(self.sock_path)
        try:
            os.chmod(self.sock_path, 0o666)
        except OSError:
            pass
        s.listen(8)
        self.server = s
        self.selector.register(s, selectors.EVENT_READ, ("srv", None))
        self.scan()
        self._last_scan = time.time()

    def _broadcast(self, events):
        if not events or not self.clients:
            return
        data = b"".join((json.dumps(e, separators=(",", ":")) + "\n").encode("utf-8")
                        for e in events)
        dead = []
        for c in self.clients:
            try:
                c.send(data)
            except (BlockingIOError, InterruptedError):
                pass
            except OSError:
                dead.append(c)
        for c in dead:
            self._drop_client(c)

    def _drop_client(self, c):
        try:
            self.selector.unregister(c)
        except Exception:
            pass
        try:
            c.close()
        except OSError:
            pass
        if c in self.clients:
            self.clients.remove(c)
        if not self.clients:
            try:
                # 最后一个管理端断开（同步结束）：恢复同步期间临时停掉的独占服务
                self._restore_grabbers()
            except Exception:
                pass

    def _peer_uid(self, conn):
        try:
            raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                  struct.calcsize("3i"))
            pid, uid, gid = struct.unpack("3i", raw)
            return uid
        except Exception:
            return -1

    def _accept(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break
            uid = self._peer_uid(conn)
            if not self._uid_allowed(uid):
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            conn.setblocking(False)
            self.clients.append(conn)
            try:
                self.selector.register(conn, selectors.EVENT_READ, ("cli", conn))
            except Exception:
                pass
            try:
                # 管理端开始同步：若键鼠设备被其它服务独占，自动临时停掉它（断开时恢复）
                self._recheck_grabs()
                self._release_grabbers()
            except Exception:
                pass
            try:
                msg = {"t": "size", "w": self.w, "h": self.h}
                try:
                    # 附带本次识别到的键鼠设备 / 被跳过的设备（老客户端忽略多余字段）
                    msg["devs"] = self._devs_list()
                    msg["skip"] = self._skip_list()
                except Exception:
                    pass
                conn.send((json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8"))
            except OSError:
                self._drop_client(conn)

    def _read_device(self, dev):
        st = self.stat["in"].setdefault(os.path.basename(dev.path), [0, 0])
        st[0] += 1                                  # 被 select 判可读的次数
        try:
            chunk = os.read(dev.fd, 8192)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self.stat["drop"] += 1
            self._drop_device(dev)
            return
        if not chunk:
            self.stat["drop"] += 1
            self._drop_device(dev)
            return
        st[1] += len(chunk)                         # 实际读到的字节数
        dev.buf += chunk
        out = []
        while len(dev.buf) >= _EV_SIZE:
            raw, dev.buf = dev.buf[:_EV_SIZE], dev.buf[_EV_SIZE:]
            _s, _us, ev_type, code, value = struct.unpack(_EV_FMT, raw)
            out.extend(translate_event(dev, ev_type, code, value, self.pointer))
        if out:
            self.stat["out"] += len(out)
            self._broadcast(compress_moves(out))

    def _send_stat(self):
        """每秒把运行计数发给已连接的管理端（0 事件时定位卡在哪一环）。"""
        if not self.clients:
            return
        now = time.time()
        payload = {
            "t": "capstat",
            "pid": os.getpid(),
            "up": int(now - self.stat["start"]),
            "in": {k: list(v) for k, v in self.stat["in"].items()},
            "out": self.stat["out"],
            "drop": self.stat["drop"],
            "clients": len(self.clients),
            "devs": len(self.devs),
        }
        self._broadcast([payload])

    def _handle_client(self, conn):
        try:
            d = conn.recv(4096)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self._drop_client(conn)
            return
        if not d:
            self._drop_client(conn)
        # 客户端目前不发送指令；忽略其上行数据

    def run(self):
        self.setup()

        def _stop(_sig, _frm):
            self.running = False
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, _stop)
            except Exception:
                pass
        try:
            while self.running:
                try:
                    events = self.selector.select(timeout=0.5)
                except (OSError, InterruptedError):
                    events = []
                for key, _mask in events:
                    kind, obj = key.data
                    if kind == "srv":
                        self._accept()
                    elif kind == "dev":
                        self._read_device(obj)
                    elif kind == "cli":
                        self._handle_client(obj)
                now = time.time()
                if now - self._last_scan >= self.HARDWARE_RESCAN_SEC:
                    self._last_scan = now
                    try:
                        self.scan()
                    except Exception:
                        pass
                if now - self._last_stat_ts >= 1.0:
                    self._last_stat_ts = now
                    try:
                        self._send_stat()
                    except Exception:
                        pass
        finally:
            self.cleanup()

    def cleanup(self):
        try:
            self._restore_grabbers()
        except Exception:
            pass
        for c in list(self.clients):
            self._drop_client(c)
        for dev in list(self.devs.values()):
            self._drop_device(dev)
        if self.server is not None:
            try:
                self.selector.unregister(self.server)
            except Exception:
                pass
            try:
                self.server.close()
            except OSError:
                pass
            self.server = None
        try:
            self.selector.close()
        except Exception:
            pass
        try:
            os.unlink(self.sock_path)
        except OSError:
            pass


def main():
    daemon = InputCapDaemon()
    sys.stderr.write("labprotect-inputcap: 监听 %s，设备目录 %s，屏幕 %dx%d\n"
                     % (daemon.sock_path, daemon.dev_dir, daemon.w, daemon.h))
    sys.stderr.flush()
    daemon.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
