#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""物理键鼠锁定后端（Linux evdev EVIOCGRAB）。

银河麒麟默认 UKUI on Wayland 会话里，`xinput disable` 只能禁用 XWayland 的
从设备，合成器（ukui-kwin_wayland）依然直接读 libinput，学生物理键鼠照常能用。
“禁用键鼠”和“键鼠同步期间锁学生键鼠”在 Wayland 机上因此失效。

本模块直接打开 /dev/input/event*，用 EVIOCGRAB 独占抓取所有键盘/鼠标/触摸设备：
  - 合成器收不到这些物理设备的任何事件 → 学生动不了键鼠；
  - 老师远程控制/键鼠同步走 Wayland fake_input 或 XTEST 注入，不经过物理设备，
    照常有效；
  - 进程退出（含崩溃/被杀）时内核自动释放 grab，不会把机器永久锁死；
  - 需要 root（agent 以 systemd root 服务运行）。失败时 lock() 返回 (False, [])，
    调用方自动退回 X11 的 xinput disable。
"""
import errno
import fcntl
import glob
import os
import select
import threading
import time

_IOC_READ = 2
_IOC_WRITE = 1


def _ioc(direction, typ, nr, size):
    return ((direction << 30) | ((size & 0x3fff) << 16) |
            ((ord(typ) & 0xff) << 8) | (nr & 0xff))


EVIOCGRAB = _ioc(_IOC_WRITE, "E", 0x90, 4)


def EVIOCGNAME(length=256):
    return _ioc(_IOC_READ, "E", 0x06, length)


def EVIOCGBIT(ev, length):
    return _ioc(_IOC_READ, "E", 0x20 + ev, length)


EV_SYN = 0
EV_KEY = 1
EV_REL = 2
EV_ABS = 3

KEY_A = 30
KEY_Z = 44
KEY_SPACE = 57
REL_X = 0
REL_Y = 1
ABS_X = 0
ABS_Y = 1
BTN_LEFT = 272
BTN_TOOL_FINGER = 325
BTN_TOUCH = 330

_BITS_BYTES = 96     # 覆盖 EV_KEY 的 KEY_MAX(0x2ff=767) 位
_SKIP_NAME_WORDS = ("labprotect", "uinput", "xtest", "virtual")


def _bit_set(buf, code):
    if not buf or code < 0 or code >= len(buf) * 8:
        return False
    return bool((buf[code >> 3] >> (code & 7)) & 1)


def classify(name, ev_bits, key_bits, rel_bits, abs_bits):
    """根据设备名与能力位判断是否属于要锁定的键盘/鼠标/触摸设备。"""
    lname = (name or "").lower()
    for w in _SKIP_NAME_WORDS:
        if w in lname:
            return None
    if not _bit_set(ev_bits, EV_KEY):
        return None
    # 键盘：具备完整字母键（过滤电源键、音量/多媒体控制键等小键盘设备）
    if (_bit_set(ev_bits, EV_KEY) and _bit_set(key_bits, KEY_A)
            and _bit_set(key_bits, KEY_Z) and _bit_set(key_bits, KEY_SPACE)):
        return "keyboard"
    # 鼠标：相对坐标 + 左键
    if (_bit_set(ev_bits, EV_REL) and _bit_set(rel_bits, REL_X)
            and _bit_set(rel_bits, REL_Y) and _bit_set(key_bits, BTN_LEFT)):
        return "mouse"
    # 触摸板 / 触摸屏：绝对坐标 + 触摸/手指/左键
    if (_bit_set(ev_bits, EV_ABS) and _bit_set(abs_bits, ABS_X)
            and _bit_set(abs_bits, ABS_Y)
            and (_bit_set(key_bits, BTN_TOUCH) or _bit_set(key_bits, BTN_TOOL_FINGER)
                 or _bit_set(key_bits, BTN_LEFT))):
        return "touch"
    return None


def _get_bits(fd, ev, nbytes=_BITS_BYTES):
    buf = bytearray(nbytes)
    try:
        res = fcntl.ioctl(fd, EVIOCGBIT(ev, nbytes), buf, True)
    except OSError:
        return b""
    if isinstance(res, (bytes, bytearray)):
        return bytes(res)
    return bytes(buf)


def _get_name(fd):
    buf = bytearray(256)
    try:
        res = fcntl.ioctl(fd, EVIOCGNAME(256), buf, True)
    except OSError:
        return ""
    raw = res if isinstance(res, (bytes, bytearray)) else buf
    return bytes(raw).split(b"\0")[0].decode("utf-8", "ignore").strip()


def list_devices(dev_root="/dev/input"):
    """扫描 /dev/input/event*，返回可锁定的 [{'path','name','kind'}]。"""
    out = []
    for path in sorted(glob.glob(os.path.join(dev_root, "event*"))):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            name = _get_name(fd)
            ev = _get_bits(fd, EV_SYN) or _get_bits(fd, 0)
            key = _get_bits(fd, EV_KEY)
            rel = _get_bits(fd, EV_REL)
            absb = _get_bits(fd, EV_ABS)
            kind = classify(name, ev, key, rel, absb)
            if kind:
                out.append({"path": path, "name": name, "kind": kind})
        except Exception:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    return out


class EvdevLocker(object):
    """持有被 EVIOCGRAB 独占的设备 fd；释放时 ioctl 0 并 close。"""

    def __init__(self, dev_root=None):
        self.dev_root = dev_root
        self._lock = threading.RLock()
        self._grabs = []       # [(fd, path, name, kind)]
        self._thread = None
        self._stop = threading.Event()

    def locked(self):
        return bool(self._grabs)

    def device_names(self):
        with self._lock:
            return [g[2] or g[1] for g in self._grabs]

    def lock(self):
        """独占抓取所有物理键鼠设备。返回 (ok, [设备名])。"""
        with self._lock:
            if self._grabs:
                return True, self.device_names()
            root = self.dev_root or os.environ.get("LABPROTECT_EVDEV_DIR", "/dev/input")
            devs = list_devices(root)
            grabbed = []
            for d in devs:
                try:
                    fd = os.open(d["path"], os.O_RDONLY | os.O_NONBLOCK)
                except OSError:
                    continue
                try:
                    fcntl.ioctl(fd, EVIOCGRAB, 1)
                except OSError:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    continue
                grabbed.append((fd, d["path"], d["name"], d["kind"]))
            if not grabbed:
                for fd, _p, _n, _k in grabbed:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                return False, []
            self._grabs = grabbed
            self._stop.clear()
            t = threading.Thread(target=self._drain_loop, name="evdev-drain", daemon=True)
            self._thread = t
            t.start()
            return True, [g[2] or g[1] for g in grabbed]

    def unlock(self):
        """释放所有独占抓取，恢复物理键鼠。返回 (True, [设备名])。"""
        with self._lock:
            self._stop.set()
            grabs, self._grabs = self._grabs, []
            self._thread = None
            names = []
            for fd, path, name, _kind in grabs:
                names.append(name or path)
                try:
                    fcntl.ioctl(fd, EVIOCGRAB, 0)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
            return True, names

    def _drain_loop(self):
        """读掉被独占设备的事件（丢弃），避免 evdev 缓冲积满。"""
        while not self._stop.is_set():
            with self._lock:
                fds = [g[0] for g in self._grabs]
            if not fds:
                break
            try:
                ready, _, _ = select.select(fds, [], [], 0.3)
            except (OSError, ValueError):
                time.sleep(0.05)
                continue
            for fd in ready:
                try:
                    os.read(fd, 4096)
                except OSError as e:
                    if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                        pass
