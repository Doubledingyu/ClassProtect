#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""课堂管理系统 - 脏文件追踪守护（inotify）

目的（3.1.77 起）：把“冻结”和“还原”从全盘扫描/拷贝变成“只处理变化文件”，
达到深度冻结式的秒级体验：

  · 常驻监听受保护目录（inotify），把发生变化的路径（修改/新建/删除/改名/权限）
    记录到 /var/.labprotect/dirty.json；
  · 冻结时只把这些变化路径合并进活动还原点（几秒），不再全盘 rsync；
  · 关机还原时只把变化路径从还原点恢复/删除（几秒），不再全盘 rsync；
  · 一旦事件溢出、守护异常退出/断电、或首次升级没有历史记录，protect.py 检测到
    dirty.json 的 overflow/clean/ready 状态不可信，会自动回退全盘 rsync（慢但正确）。

dirty.json 字段：
  gen      保护逻辑每次“清空脏集合”会 +1，守护发现 gen 变了就丢掉内存里的旧路径
  paths    相对受保护根（/）的绝对路径列表
  overflow 是否发生过事件队列溢出/监听失败（true 时不可信，走全盘兜底）
  ready    目录监听是否初始化完成
  clean    上次是否正常退出（false = 被强杀/断电，下次启动置 overflow）
  pid      守护进程 pid

环境变量（测试/演练用）：
  LABPROTECT_STATE_DIR   默认 /var/.labprotect
  LABPROTECT_WATCH_ROOT  默认 /（测试时指向临时目录）
"""
import ctypes
import errno
import json
import os
import select
import signal
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

try:
    import protect as _protect
except Exception:                                   # pragma: no cover
    _protect = None


def _excluded(rel):
    if _protect is not None:
        try:
            return _protect.is_excluded(rel)
        except Exception:
            pass
    rel = (rel or "").rstrip("/") or "/"
    for e in ("/proc", "/sys", "/dev", "/run", "/tmp", "/var/.labprotect",
              "/media", "/mnt", "/lost+found", "/var/cache", "/var/tmp",
              "/var/log", "/var/crash", "/swapfile", "/boot/efi"):
        if rel == e or rel.startswith(e + "/"):
            return True
    return False


# inotify 常量（Linux 内核 ABI，稳定）
IN_MODIFY = 0x00000002
IN_ATTRIB = 0x00000004
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_FROM = 0x00000040
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_Q_OVERFLOW = 0x00004000
IN_IGNORED = 0x00008000
IN_ONLYDIR = 0x01000000
IN_DONT_FOLLOW = 0x02000000
IN_EXCL_UNLINK = 0x04000000
IN_ISDIR = 0x40000000

WATCH_MASK = (IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_MOVED_FROM |
              IN_MOVED_TO | IN_CREATE | IN_DELETE | IN_DELETE_SELF |
              IN_MOVE_SELF | IN_ONLYDIR | IN_DONT_FOLLOW | IN_EXCL_UNLINK)

MAX_PATHS = 200000          # 脏路径上限，超过则 overflow → 走全盘兜底
_HDR = struct.Struct("iIII")


def _load_libc():
    for name in ("libc.so.6", "libc.so", None):
        try:
            lib = ctypes.CDLL(name, use_errno=True)
            if hasattr(lib, "inotify_init1"):
                return lib
        except Exception:
            continue
    raise OSError("无法加载 libc inotify 接口")


class DirtyWatcher(object):
    def __init__(self, root=None, state_dir=None):
        self.root = os.path.abspath(root or os.environ.get("LABPROTECT_WATCH_ROOT", "/"))
        self.state_dir = state_dir or os.environ.get("LABPROTECT_STATE_DIR", "/var/.labprotect")
        self.dirty_file = os.path.join(self.state_dir, "dirty.json")
        self.wd = {}            # wd -> rel（"/" 开头）
        self.dirs = {}          # rel -> wd
        self.paths = set()
        self.pts = {}               # path -> 首次记录时间（用于 gen 重置时保留 clear 后的新事件）
        self.overflow = False
        self.ready = False
        self.gen = 0
        self.pid = os.getpid()
        self._fd = -1
        self._running = False
        self._dirty_changed = False
        self._watch_fail = 0
        self._libc = None

    # ---------- 路径映射 ----------
    def _abs(self, rel):
        if self.root == "/":
            return rel
        if rel == "/":
            return self.root
        return os.path.join(self.root, rel.lstrip("/"))

    def _rel(self, full):
        if self.root == "/":
            return full
        if full == self.root:
            return "/"
        if full.startswith(self.root + os.sep):
            return full[len(self.root):]
        return full

    # ---------- 记录 ----------
    def _mark(self, rel):
        if not rel or not rel.startswith("/") or rel == "/":
            return
        if _excluded(rel):
            return
        if len(self.paths) >= MAX_PATHS:
            if not self.overflow:
                self.overflow = True
                self._dirty_changed = True
            return
        # 每次事件都刷新时间：clear_dirty 之后对同一路径的新改动必须算作“clear 后”
        self.pts[rel] = time.time()
        self.paths.add(rel)
        self._dirty_changed = True

    # ---------- watch ----------
    def _add_watch(self, full, rel):
        if rel in self.dirs:
            return self.dirs[rel]
        if self._libc is None:
            self._libc = _load_libc()
        wd = self._libc.inotify_add_watch(self._fd, os.fsencode(full), WATCH_MASK)
        if wd < 0:
            err = ctypes.get_errno()
            self._watch_fail += 1
            # 监听数/内存不足意味着有目录没被跟踪，脏集合不可信 → 兜底全盘
            if err in (errno.ENOSPC, errno.ENOMEM):
                if not self.overflow:
                    self.overflow = True
                    self._dirty_changed = True
            return -1
        old = self.wd.get(wd)
        if old is not None and old != rel:
            # 同一 inode 被重命名到新路径：解绑旧路径映射
            if self.dirs.get(old) == wd:
                self.dirs.pop(old, None)
        self.wd[wd] = rel
        self.dirs[rel] = wd
        return wd

    def _scan(self):
        """递归给受保护目录建 watch（后台初始化；先加顶层再深入）。"""
        self._add_watch(self.root, "/")
        stack = [""]
        while stack:
            rel = stack.pop()
            full = self._abs(rel or "/")
            try:
                it = os.scandir(full)
            except OSError:
                continue
            try:
                with it:
                    for e in it:
                        try:
                            if not e.is_dir(follow_symlinks=False):
                                continue
                        except OSError:
                            continue
                        crel = (rel.rstrip("/") + "/" + e.name)
                        if _excluded(crel):
                            continue
                        self._add_watch(e.path, crel)
                        stack.append(crel)
            except OSError:
                pass

    def _adopt_dir(self, rel):
        """新出现/移入的目录：整棵树加入脏集合并补上 watch。"""
        stack = [rel]
        while stack:
            cur = stack.pop()
            if _excluded(cur):
                continue
            self._mark(cur)
            full = self._abs(cur)
            if cur not in self.dirs:
                self._add_watch(full, cur)
            try:
                it = os.scandir(full)
            except OSError:
                continue
            try:
                with it:
                    for e in it:
                        cr = cur.rstrip("/") + "/" + e.name
                        if _excluded(cr):
                            continue
                        self._mark(cr)
                        try:
                            if e.is_dir(follow_symlinks=False):
                                stack.append(cr)
                        except OSError:
                            pass
            except OSError:
                pass

    def _forget_tree(self, rel):
        """目录被删/被移走：取消其下 watch 并清掉映射（避免旧路径继续收事件）。"""
        pre = rel.rstrip("/") + "/"
        for r in [r for r in self.dirs if r == rel or r.startswith(pre)]:
            wd = self.dirs.pop(r, None)
            if wd is not None:
                self.wd.pop(wd, None)
                try:
                    self._libc.inotify_rm_watch(self._fd, wd)
                except Exception:
                    pass

    # ---------- 事件 ----------
    def _handle(self, wd, mask, name_b):
        if mask & IN_Q_OVERFLOW:
            self.overflow = True
            self._dirty_changed = True
            return
        rel_dir = self.wd.get(wd)
        if rel_dir is None:
            return
        if mask & IN_IGNORED:
            self.wd.pop(wd, None)
            if self.dirs.get(rel_dir) == wd:
                self.dirs.pop(rel_dir, None)
            return
        name = os.fsdecode(name_b) if name_b else ""
        rel = (rel_dir.rstrip("/") + "/" + name) if name else rel_dir
        if _excluded(rel):
            return
        isdir = bool(mask & IN_ISDIR) or bool(mask & (IN_DELETE_SELF | IN_MOVE_SELF))
        if isdir and (mask & (IN_CREATE | IN_MOVED_TO)):
            self._adopt_dir(rel)
            self._dirty_changed = True
            return
        if not name and (mask & (IN_DELETE_SELF | IN_MOVE_SELF)):
            # 目录自身被删/被移走：标记该目录（真删会是整棵树），并摘掉它的 watch
            self._mark(rel)
            self._forget_tree(rel)
            return
        if isdir and (mask & (IN_DELETE | IN_MOVED_FROM)):
            # 条目的删除/移出事件；子项各自的删除事件会由子目录 watch 记下，
            # 这里只把目录路径本身加入脏集合，watch 留给内核的 IN_IGNORED 清理。
            self._mark(rel)
            return
        if mask & (IN_MODIFY | IN_ATTRIB | IN_CLOSE_WRITE | IN_CREATE | IN_DELETE |
                   IN_MOVED_FROM | IN_MOVED_TO | IN_DELETE_SELF | IN_MOVE_SELF):
            self._mark(rel)

    def _read_events(self):
        while True:
            try:
                data = os.read(self._fd, 256 * 1024)
            except BlockingIOError:
                return
            except InterruptedError:
                continue
            except OSError as e:
                if e.errno in (errno.EAGAIN, errno.EINTR):
                    return
                raise
            if not data:
                return
            off, n = 0, len(data)
            while off + 16 <= n:
                wd, mask, _cookie, ln = _HDR.unpack_from(data, off)
                off += 16
                raw = data[off:off + ln]
                off += ln
                nb = raw.split(b"\0", 1)[0]
                self._handle(wd, mask, nb)

    # ---------- 持久化 ----------
    def _read_file(self):
        try:
            with open(self.dirty_file, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _write_record(self, clean, ready=None):
        rec = {"gen": self.gen, "paths": sorted(self.paths),
               "overflow": bool(self.overflow),
               "ready": bool(self.ready if ready is None else ready),
               "pid": self.pid, "clean": bool(clean), "ts": time.time()}
        tmp = self.dirty_file + ".tmp"
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(rec, f)
            os.replace(tmp, self.dirty_file)
        except Exception:
            pass

    def _load_initial(self):
        # 上一次的进程若还活着（双开），置 overflow
        old = self._read_file()
        old_pid = int(old.get("pid", 0) or 0)
        if old_pid and old_pid != self.pid and os.path.exists("/proc/%d" % old_pid):
            self.overflow = True
        if old:
            self.gen = int(old.get("gen", 0) or 0)
            for p in old.get("paths") or []:
                if isinstance(p, str) and p.startswith("/"):
                    rel = p.rstrip("/")
                    if rel and rel != "/" and not _excluded(rel):
                        self.paths.add(rel)
            if old.get("overflow") or not old.get("clean", False):
                self.overflow = True
        else:
            # 没有历史记录：若系统已经有还原点（升级自旧版本），无法知道历史改动 → 兜底；
            # 全新未冻结的机器（还没有还原点）可以从零开始记录，不需要溢出。
            has_base = False
            if _protect is not None:
                try:
                    has_base = bool(_protect.active_baseline())
                except Exception:
                    has_base = False
            self.overflow = has_base
        self._dirty_changed = True

    def _sync_gen(self):
        cur = self._read_file()
        if cur and int(cur.get("gen", 0) or 0) != self.gen:
            self.gen = int(cur.get("gen", 0) or 0)
            # 只保留 protect 清空（clear_dirty）之后新记录的事件，避免把清空瞬间
            # 前后的新改动一起丢掉。
            try:
                cut = float(cur.get("ts") or 0)
            except Exception:
                cut = 0
            self.paths = set(p for p in self.paths if self.pts.get(p, 0) > cut)
            self.pts = {p: self.pts.get(p, 0) for p in self.paths}
            self.overflow = False
            self._dirty_changed = True

    def _flush(self, force=False):
        # 每次都看一眼 gen：protect 清空脏集合（clear_dirty）时只改文件，不关进程，
        # 这里发现 gen 变了就丢弃内存里的旧路径，继续记录之后的新变化。
        self._sync_gen()
        if not force and not self._dirty_changed:
            return
        self._write_record(clean=False)
        self._dirty_changed = False

    # ---------- 生命周期 ----------
    def _on_term(self, signum, frame):
        self._running = False

    def run(self):
        os.makedirs(self.state_dir, exist_ok=True)
        self._libc = _load_libc()
        self._fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self._fd < 0:
            raise OSError("inotify_init1 失败: %s" % os.strerror(ctypes.get_errno()))
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, self._on_term)
            except Exception:
                pass
        try:
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
        except Exception:
            pass
        self._load_initial()
        # 先写一条 ready=false 的记录，避免外部把旧的 clean 记录当成当前状态
        self._write_record(clean=False, ready=False)
        self._scan()
        self.ready = True
        self._write_record(clean=False, ready=True)
        self._dirty_changed = False
        self._running = True
        last_flush = time.time()
        while self._running:
            try:
                r, _, _ = select.select([self._fd], [], [], 0.5)
            except InterruptedError:
                continue
            if r:
                self._read_events()
            now = time.time()
            if now - last_flush >= 0.5:
                self._flush()
                last_flush = now
        # 退出：再收一次事件，检查 gen 后写 clean 记录
        try:
            self._read_events()
        except Exception:
            pass
        self._sync_gen()
        self._write_record(clean=True)
        try:
            os.close(self._fd)
        except Exception:
            pass
        return 0

    def stop(self):
        self._running = False


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="ClassProtect dirty file watcher")
    ap.add_argument("--root", default=None)
    ap.add_argument("--state-dir", default=None)
    a = ap.parse_args(argv)
    w = DirtyWatcher(root=a.root, state_dir=a.state_dir)
    return w.run()


if __name__ == "__main__":
    sys.exit(main())
