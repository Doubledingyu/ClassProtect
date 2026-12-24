# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
机房系统还原系统 - 客户端冻结/还原引擎 v5（秒级冻结 + 快速还原 + 快速开机）

原理（类似"深度冻结"）：
  1. 还原点：受保护目录（/ 及 /home 等挂载）的完整快照，存放在
     /var/.labprotect/baselines/<时间戳>；未改动的文件可与旧还原点共享
     （--link-dest 硬链接）。活动还原点 = state.json 的 baseline。
  2. 脏文件追踪（dirtywatch.py 守护，inotify）：开机后常驻监听受保护目录，
     把变化的路径记录在 /var/.labprotect/dirty.json。
  3. 冻结 = 把「现在这一刻」冻住：
     · 已有还原点（绝大多数情况）：只把脏集合里的变化合并进活动还原点，
       几十~几百个文件几秒完成（不再是“首次 10 分钟、之后也要几分钟”的全盘
       rsync）→ 立即重启，开机跳过还原，体验与深度冻结一致。
     · 还没有还原点（全新机器第一次冻结）：秒级完成并立即重启，真正的整机
       复制交给后台进程（__initbase.py，低优先级，不挡开机）；之后每次冻结
       都走增量。安装完成后 agent 也会空闲后台预建初始还原点，所以通常第一次
       点冻结时还原点已经就绪。
     · 如果脏集合不可信（事件溢出/异常断电/升级自旧版本），自动回退全盘
       rsync 合并——慢一点但结果一定正确。
  4. 关机/一键还原：只把脏集合里的路径从还原点恢复（或删除新增项），
     几秒完成；同样在脏集合不可信时回退全盘 rsync。
  5. 平时冻结状态下的还原在正常关机/重启时做：由 labprotect-freeze.service
     的 ExecStop 调用 shutdown_restore()（此时根分区仍可写），还原完写一次
     性标记 skip_restore_once；下次开机看到标记直接跳过整盘还原 → 冻结后
     开机速度与未冻结一致。若上次是异常断电（关机服务没机会执行），开机
     发现没有标记，仍会全盘补还原一次（只在异常断电后的第一次开机慢）。
     ⚠ 不能用 /usr/lib/systemd/system-shutdown/ 里的钩子：systemd 执行那里
     的脚本时已经卸载/只读挂载了根分区（3.1.72 的故障原因）。
  6. 多点还原：可保存多个还原点，随时切换活动还原点、一键还原到任意还原点。
依赖: rsync、systemd（银河麒麟均自带）
"""
import datetime
import fnmatch
import glob
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

# 状态目录 / 受保护根目录允许用环境变量覆盖（自动化测试/演练用）
STATE_DIR = os.environ.get("LABPROTECT_STATE_DIR", "/var/.labprotect")
ROOT = os.environ.get("LABPROTECT_ROOT", "/")
if not ROOT:
    ROOT = "/"
ROOT = ROOT.rstrip("/") or "/"
BASELINES = os.path.join(STATE_DIR, "baselines")
LEGACY_BASELINE = os.path.join(STATE_DIR, "baseline")   # v1 兼容
STATE_FILE = os.path.join(STATE_DIR, "state.json")
# 一次性标记：本次开机无需再整盘还原（刚冻结/刚还原完，系统已经等于基线）
SKIP_MARKER = os.path.join(STATE_DIR, "skip_restore_once")
DIRTY_FILE = os.path.join(STATE_DIR, "dirty.json")
LAST_RESULT_FILE = os.path.join(STATE_DIR, "last_restore.json")

# 排除目录：不备份、不还原、不追踪（运行时垃圾/日志/缓存）。
# 注意 /var/log 之前没排，麒麟上一次就能攒出几个 GB，明显拖慢冻结/还原。
EXCLUDES = [
    "/proc", "/sys", "/dev", "/run", "/tmp", "/var/.labprotect",
    "/media", "/mnt", "/lost+found",
    "/var/cache", "/var/tmp", "/var/log", "/var/crash",
    "/swapfile", "/boot/efi",
    "/home/*/.cache", "/home/*/.local/share/Trash",
    "/var/lib/apt/lists",
]

MAX_BASELINES = 3              # 最多保留的还原点数量（磁盘换数量，可调大）
LAST_ERROR = ""                # 最近一次建立/回写还原点的失败原因（供界面/回报显示）
LAST_BID = ""                  # 最近一次建立的还原点编号
MIN_FREE_INIT = 6 * 1024 ** 3  # 后台建立初始还原点至少需要的空闲空间（防止把磁盘写满）
MIN_FREE_SYNC = 512 * 1024 ** 2  # 写还原点前至少保留的空闲安全垫
SPACE_ERR_MARK = "磁盘空间不足"  # 空间类错误标记（避免开机反复重试把磁盘写满）
CONF_FILE = os.environ.get("LABPROTECT_CONF", "/etc/labprotect.conf")
EXCLUDE_FILE = os.environ.get("LABPROTECT_EXCLUDE_FILE", "/etc/labprotect.exclude")

# 额外排除目录（不备份、不还原、不追踪）：
#   · /etc/labprotect.conf 里的 "exclude": ["/data/.ecoengine/vm", ...]
#   · /etc/labprotect.exclude 每行一个路径（# 开头是注释）
#   · 环境变量 LABPROTECT_EXCLUDES（分号分隔，测试/演练用）
# 典型用途：Win11 虚拟机磁盘（.vdi 等）动辄几十 GB，复制一份会把根分区撑满，
# 而且虚拟机运行中本身就在持续写盘，不适合做文件级还原。
_EXC_CACHE = {"env": None, "mt": None, "t": 0.0, "list": []}

REAL_FS_TYPES = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "jfs", "reiserfs",
                 "vfat", "exfat", "ntfs", "ntfs3", "fuseblk", "zfs", "hfsplus", "ufs"}
# 系统自身可能独立挂载的目录：单独分区也照常保护（/boot 内核、/usr 等）
# /home、/root 即使用户数据盘单独挂载也必须保护（桌面/文档/配置要还原）；
# 只排除 /data、/srv、/mnt 等大数据/虚拟机磁盘盘（否则几十 GB 的 vdi 会撑爆还原点）。
SYSTEM_MOUNT_PREFIXES = ("/boot", "/usr", "/var", "/etc", "/opt", "/root", "/home",
                         "/sbin", "/bin", "/lib", "/lib32", "/lib64", "/snap")
BASELINE_SCOPE = "sys+home"   # 3.1.82+ 还原点包含：系统盘 + /home + /root
STORE_MOUNT_PRIORITY = ("/data", "/home", "/srv", "/mnt/data")
_MOUNTS_CACHE = {"key": None, "t": 0.0, "list": []}
_ALLMNT_CACHE = {"mt": None, "t": 0.0, "val": False}
TOP_PROTECT = ("bin", "boot", "etc", "home", "lib", "lib32", "lib64", "opt",
               "root", "sbin", "srv", "usr", "var", "dev", "run", "tmp")


def _q(p):
    return shlex.quote(str(p))


def _qdir(p):
    """把目录转成 rsync 的源/目标写法（末尾带 /），顺便做 shell 转义。"""
    s = str(p).rstrip("/")
    return shlex.quote(s + "/" if s else "/")


def _rec_result(action, ok, msg):
    """把最近一次还原动作结果写到状态目录（不受还原影响，方便现场排障）。"""
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(LAST_RESULT_FILE, "w") as f:
            json.dump({"action": action, "ok": bool(ok), "msg": str(msg),
                       "ts": time.time()}, f, ensure_ascii=False)
    except Exception:
        pass


# 兼容旧名
_record_result = _rec_result


def run(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)


def load_state():
    try:
        with open(STATE_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {"frozen": False}
    except Exception:
        return {"frozen": False}


def save_state(s):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


def _norm_exclude_path(x):
    x = str(x or "").strip()
    if not x:
        return ""
    if not x.startswith("/"):
        x = "/" + x
    return x.rstrip("/") or "/"


def _extra_excludes():
    """读取配置里的额外排除目录（带 mtime 缓存，dirtywatch 每个事件都会调用）。"""
    try:
        mt = os.path.getmtime(CONF_FILE)
    except OSError:
        mt = 0
    try:
        emt = os.path.getmtime(EXCLUDE_FILE)
    except OSError:
        emt = 0
    env = os.environ.get("LABPROTECT_EXCLUDES", "")
    now = time.time()
    c = _EXC_CACHE
    if (c["list"] is not None and c["env"] == env and c["mt"] == (mt, emt)
            and now - c["t"] < 5.0):
        return c["list"]
    out = []
    for x in env.split(";"):
        x = _norm_exclude_path(x)
        if x and x not in out:
            out.append(x)
    try:
        with open(CONF_FILE, encoding="utf-8") as f:
            d = json.load(f)
        for x in (d.get("exclude") or []):
            x = _norm_exclude_path(x)
            if x and x not in out:
                out.append(x)
    except Exception:
        pass
    try:
        with open(EXCLUDE_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.split("#", 1)[0]
                x = _norm_exclude_path(line)
                if x and x not in out:
                    out.append(x)
    except Exception:
        pass
    c.update({"env": env, "mt": (mt, emt), "t": now, "list": out})
    return out


def _mounts_path():
    return os.environ.get("LABPROTECT_MOUNTS_FILE", "/proc/mounts")


def other_mounts():
    """根文件系统之外、不属于系统本身的真实挂载点（数据盘：/data、/home 等）。

    默认“只还原系统盘”：这些数据盘不备份、不还原、不追踪——否则像 Win11 虚拟机
    磁盘（几十 GB）会被复制进系统盘的还原点，系统盘占用翻倍甚至写满。
    """
    p = _mounts_path()
    if p == "/proc/mounts":
        key = (p, 0)
    else:
        try:
            key = (p, os.path.getmtime(p))
        except OSError:
            key = (p, 0)
    now = time.time()
    c = _MOUNTS_CACHE
    if c["key"] == key and now - c["t"] < 5.0:
        return list(c["list"])
    out = []
    try:
        with open(p, encoding="utf-8", errors="ignore") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                dev, mnt, fstype = parts[0], parts[1].replace("\\040", " "), parts[2]
                if not dev.startswith("/dev/"):
                    continue
                if fstype not in REAL_FS_TYPES:
                    continue
                if not mnt.startswith("/") or mnt == "/":
                    continue
                m = mnt.rstrip("/") or "/"
                if m == "/" or m in out:
                    continue
                if any(m == pre or m.startswith(pre + "/") for pre in SYSTEM_MOUNT_PREFIXES):
                    continue
                out.append(m)
    except Exception:
        pass
    out.sort()
    c.update({"key": key, "t": now, "list": out})
    return list(out)


def _protect_all_mounts():
    """配置 protect_all_mounts=true 时连数据盘一起保护（旧行为，占空间大）。"""
    try:
        mt = os.path.getmtime(CONF_FILE)
    except OSError:
        mt = 0
    now = time.time()
    c = _ALLMNT_CACHE
    if c["t"] and c["mt"] == mt and now - c["t"] < 5.0:
        return c["val"]
    val = False
    try:
        with open(CONF_FILE, encoding="utf-8") as f:
            d = json.load(f)
        val = bool(d.get("protect_all_mounts"))
    except Exception:
        val = False
    c.update({"mt": mt, "t": now, "val": val})
    return val


def current_excludes():
    """基础排除项 + 配置的额外排除项 + 数据盘挂载点（默认只保护系统盘）。"""
    out = list(EXCLUDES)
    for x in _extra_excludes():
        if x not in out:
            out.append(x)
    if not _protect_all_mounts():
        for m in other_mounts():
            if m not in out and not any(m == e or m.startswith(e + "/") for e in out):
                out.append(m)
    return out


def is_excluded(rel):
    """判断相对受保护根（形如 /var/log 或 /home/a/.cache/x）是否属于排除项。"""
    if not rel:
        return False
    rel = rel.rstrip("/") or "/"
    for e in current_excludes():
        if "*" in e or "?" in e:
            parts = rel.split("/")
            for i in range(1, len(parts) + 1):
                if fnmatch.fnmatchcase("/".join(parts[:i]) or "/", e):
                    return True
        else:
            if rel == e or rel.startswith(e + "/"):
                return True
    return False


def exclude_args():
    return " ".join(shlex.quote("--exclude=" + e) for e in current_excludes())


def _free_bytes():
    """还原点所在分区的空闲字节（还原点可能放在数据盘，要看它的真实位置）。"""
    try:
        if os.path.isdir(BASELINES):
            return shutil.disk_usage(BASELINES).free
        for d in (os.path.dirname(BASELINES), STATE_DIR, "/"):
            if d and os.path.isdir(d):
                return shutil.disk_usage(d).free
    except Exception:
        pass
    return 0


def _store_mount_candidates():
    """可作为还原点存储位置的数据盘（/data、/home 优先，剩余空间大的优先）。"""
    env = os.environ.get("LABPROTECT_STORE_MOUNT", "")
    if env:
        return [m.rstrip("/") or "/" for m in env.split(":") if m.strip()]
    mnts = [m for m in other_mounts()
            if not any(m == p or m.startswith(p + "/") for p in ("/boot", "/boot/efi"))]
    mnts.sort(key=lambda m: (STORE_MOUNT_PRIORITY.index(m)
                             if m in STORE_MOUNT_PRIORITY else 99))
    return mnts


def prepare_baselines_store(mount=None):
    """让还原点目录尽量不占系统盘：把 /var/.labprotect/baselines 做成指向数据盘
    （独立挂载的 /data、/home 等）的符号链接。

    - 已经是符号链接：确保目标目录存在（数据盘没挂载时绝不往空挂载点写）；
    - 是空目录或不存在：迁移成符号链接；
    - 非空真实目录（旧版本已有还原点）：先不动，reset_baselines() 清空后自动迁移；
    - 没有合适的数据盘：保持本地真实目录（只还原系统盘时占用≈一份系统盘）。
    返回实际使用的目录路径。
    """
    try:
        os.makedirs(os.path.dirname(BASELINES), exist_ok=True)
    except Exception:
        pass
    # 已是符号链接
    if os.path.islink(BASELINES):
        real = os.path.realpath(BASELINES)
        parent = os.path.dirname(real)
        if mount:
            usable = os.path.isdir(mount)
        else:
            usable = any(parent == m or parent.startswith(m + "/") for m in other_mounts())
        if usable:
            try:
                os.makedirs(real, mode=0o700, exist_ok=True)
            except Exception:
                pass
            return real
        # 数据盘当前未挂载：不能往空挂载点（其实在系统盘上）写；先挪开悬空链接、
        # 用本地目录保证保护仍可用，数据盘挂载后下次 prepare 会自动迁回。
        try:
            if not os.path.isdir(real):
                try:
                    os.unlink(BASELINES)
                except Exception:
                    pass
                os.makedirs(BASELINES, mode=0o700, exist_ok=True)
                return BASELINES
        except Exception:
            pass
        return BASELINES
    # 真实目录
    if os.path.isdir(BASELINES):
        try:
            if os.listdir(BASELINES):
                return BASELINES          # 旧还原点：不强行迁移
        except Exception:
            return BASELINES
        if not mount and not _store_mount_candidates():
            return BASELINES
        try:
            os.rmdir(BASELINES)
        except Exception:
            return BASELINES
    # 选数据盘
    chosen, best = "", -1
    if mount:
        if os.path.isdir(mount):
            chosen = mount
    else:
        mounted = set(other_mounts())
        if os.environ.get("LABPROTECT_STORE_MOUNT"):
            mounted |= set(_store_mount_candidates())
        for m in _store_mount_candidates():
            try:
                if m not in mounted or not os.path.isdir(m):
                    continue
                free = shutil.disk_usage(m).free
                if free < 2 * 1024 ** 3:
                    continue
                if free > best:
                    best, chosen = free, m
            except Exception:
                continue
    if not chosen:
        try:
            os.makedirs(BASELINES, mode=0o700, exist_ok=True)
        except Exception:
            pass
        return BASELINES
    target = os.path.join(chosen, ".labprotect-baselines")
    try:
        os.makedirs(target, mode=0o700, exist_ok=True)
        os.symlink(target, BASELINES)
        return target
    except Exception:
        try:
            if not os.path.isdir(BASELINES):
                os.makedirs(BASELINES, mode=0o700, exist_ok=True)
        except Exception:
            pass
        return BASELINES


def estimate_transfer(src_dir, dst_dir, link=None):
    """用 rsync --dry-run --stats 预估把 src 同步到 dst 还需传输多少字节。

    返回 (need_bytes or None, err)。用于写入前做空间预检：空间不够就直接报
    “磁盘空间不足”，绝不让 rsync 写到一半把还原点写成半新半旧。
    """
    cmd = ("LC_ALL=C rsync -aHAX --delete --dry-run --stats %s %s%s %s" % (
        exclude_args(), link or "", _qdir(src_dir), _qdir(dst_dir)))
    try:
        r = run(cmd)
    except Exception as e:
        return None, str(e)
    if r.returncode not in (0, 24):
        return None, (r.stderr or "").strip()[-200:]
    m = re.search(r"Total transferred file size:\s*([0-9][0-9,]*)", r.stdout or "")
    if not m:
        return None, ""
    try:
        return int(m.group(1).replace(",", "")), ""
    except Exception:
        return None, ""


def _check_space_for_sync(src_dir, dst_dir, link=None, min_free=0):
    """写入还原点前的空间预检。返回 (ok, msg)。

    min_free>0 时还要求写完后仍保留这么多空闲（新建整份还原点用，防止把根分区写满）。
    """
    need, _err = estimate_transfer(src_dir, dst_dir, link=link)
    free = _free_bytes()
    try:
        min_free = int(min_free or 0)
    except Exception:
        min_free = 0
    if need is None:
        floor = max(MIN_FREE_SYNC, min_free)
        if free and free < floor:
            return False, ("%s（剩余 %.2f GB，至少需要 %.1f GB 空闲）" % (
                SPACE_ERR_MARK, free / 1024.0 ** 3, floor / 1024.0 ** 3))
        return True, ""
    margin = max(64 * 1024 ** 2, int(need * 0.05))
    if free and free < max(min_free, need + margin):
        return False, ("%s：保存当前系统到还原点还需约 %.1f GB，磁盘只剩 %.1f GB。"
                       "请清理磁盘，或在 /etc/labprotect.exclude 里排除大型目录"
                       "（如虚拟机磁盘目录）后重试" % (
                           SPACE_ERR_MARK, need / 1024.0 ** 3, free / 1024.0 ** 3))
    return True, ""


def _safe_rel(rel):
    """只允许形如 usr/bin/foo 的相对路径（防路径穿越/误删）。"""
    if not rel or rel.startswith("/") or "\0" in rel:
        return False
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    if is_excluded("/" + rel):
        return False
    return True


def _set_skip_marker():
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(SKIP_MARKER, "w") as f:
            f.write(str(time.time()))
    except Exception:
        pass


def _skip_marker_exists():
    return os.path.exists(SKIP_MARKER)


def _consume_skip_marker():
    try:
        os.remove(SKIP_MARKER)
        return True
    except Exception:
        return False


# ---------------- 脏集合（inotify） ----------------
def _read_dirty():
    try:
        with open(DIRTY_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def mark_baseline_scope(base):
    """标记某个还原点已是“系统盘 + /home + /root”完整范围（3.1.82+）。"""
    try:
        bid = os.path.basename(str(base).rstrip("/"))
        if not bid:
            return
        st = load_state()
        sc = st.get("baseline_scopes")
        if not isinstance(sc, dict):
            sc = {}
        sc[bid] = BASELINE_SCOPE
        st["baseline_scopes"] = sc
        save_state(st)
    except Exception:
        pass


def _active_scope_ok():
    """当前活动还原点是否是 3.1.82+ 的完整范围（旧版 3.1.81 的还原点不含 /home）。"""
    try:
        st = load_state()
        b = st.get("baseline") or ""
        if not b or not os.path.isdir(b):
            b = active_baseline() or ""
        bid = os.path.basename(str(b).rstrip("/"))
        if not bid:
            return False
        return (st.get("baseline_scopes") or {}).get(bid) == BASELINE_SCOPE
    except Exception:
        return False


def dirty_state():
    """返回 (paths, overflow)。

    paths 为可信的脏路径列表（可能为空列表）；不可信时返回 (None, True)，
    调用方应回退全盘 rsync。
    """
    st = load_state()
    if not st.get("dirty_trusted"):
        return None, True
    # 旧版（3.1.81 及更早）还原点范围不同（不含 /home / 含 /data 副本）：
    # 不能按脏集合小修小补，必须全盘重同步一次把它修正过来。
    if not _active_scope_ok():
        return None, True
    d = _read_dirty()
    if not d:
        return None, True
    if d.get("overflow") or not d.get("ready"):
        return None, True
    out = []
    for p in d.get("paths") or []:
        if not isinstance(p, str) or not p.startswith("/"):
            continue
        rel = p.rstrip("/").lstrip("/")
        if _safe_rel(rel):
            out.append("/" + rel)
    return out, False


def clear_dirty(mark_trusted=True):
    """系统已等于基线：清空脏集合。

    不关闭守护进程，只把脏文件里的 gen +1；守护在下一次刷新时发现 gen 变了
    会丢弃内存里的旧路径，继续记录之后的新变化。若守护没在运行，就把文件写成
    clean=True 的“空且可信”状态，下次守护启动直接继承。
    """
    try:
        orig = _read_dirty() or {}
        try:
            gen = int(orig.get("gen", 0) or 0) + 1
        except Exception:
            gen = 1
        pid = 0
        try:
            pid = int(orig.get("pid", 0) or 0)
        except Exception:
            pid = 0
        alive = bool(pid) and pid != os.getpid() and os.path.exists("/proc/%d" % pid)
        rec = {"gen": gen, "paths": [], "overflow": False,
               "ready": bool(orig.get("ready") and alive),
               "pid": pid if alive else 0,
               "clean": not alive, "ts": time.time()}
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = DIRTY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f)
        os.replace(tmp, DIRTY_FILE)
    except Exception:
        pass
    if mark_trusted:
        st = load_state()
        st["dirty_trusted"] = True
        save_state(st)


# ---------------- 增量应用（系统 <-> 基线） ----------------
def _apply_paths(src_dir, dst_dir, paths):
    """把 paths 从 src_dir 同步到 dst_dir。

    src 中存在：从 src 复制/更新到 dst；src 中不存在而 dst 存在：从 dst 删除。
    目录条目默认只复制目录本身（rsync --files-from 下不递归），文件是否有变化
    已由 inotify 逐条记录，因此无需、也不会递归整棵目录。
    """
    sroot = (src_dir.rstrip("/") or "") + "/"
    droot = (dst_dir.rstrip("/") or "") + "/"
    exists, missing = [], []
    for p in paths:
        rel = p.lstrip("/")
        if not _safe_rel(rel):
            continue
        s = os.path.join(sroot, rel)
        d = os.path.join(droot, rel)
        if os.path.lexists(s):
            exists.append(rel)
        elif os.path.lexists(d):
            missing.append(rel)

    ok = True
    err = ""
    # 1) 删除 src 中不存在的（dst 多出来的）路径：先深后浅
    for rel in sorted(missing, key=lambda r: (-r.count("/"), r)):
        if rel in TOP_PROTECT:
            continue                      # 顶级系统目录不因单条脏记录直接删
        d = os.path.join(droot, rel)
        try:
            if os.path.islink(d) or not os.path.isdir(d):
                os.unlink(d)
            else:
                shutil.rmtree(d)
        except FileNotFoundError:
            pass
        except Exception as e:
            ok = False
            err = str(e)

    # 2) 类型发生变化（文件<->目录/符号链接）先清掉目标，避免 rsync 报错
    def _isdir_nolink(path):
        return os.path.isdir(path) and not os.path.islink(path)

    for rel in exists:
        s = os.path.join(sroot, rel)
        d = os.path.join(droot, rel)
        if not os.path.lexists(d):
            continue
        try:
            if (_isdir_nolink(s) != _isdir_nolink(d)) or (os.path.islink(s) != os.path.islink(d)):
                if _isdir_nolink(d):
                    shutil.rmtree(d)
                else:
                    os.unlink(d)
        except Exception:
            pass

    # 3) 复制/恢复
    if exists:
        exists.sort(key=lambda r: (r.count("/"), r))
        listf = None
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            fd, listf = tempfile.mkstemp(prefix="lp_dirty_", dir=STATE_DIR)
            with os.fdopen(fd, "wb") as f:
                for rel in exists:
                    f.write(os.fsencode(rel) + b"\0")
            # -I（--ignore-times）：脏集合里的路径都是 inotify 明确报告变化过的，
            # 必须无条件同步。默认 quick-check 只看 大小+mtime(秒)，同一秒内改了
            # 同样大小的文件会被误判为没变而漏合并/漏恢复。
            cmd = "rsync -aHAX -I --from0 --files-from=%s %s %s" % (
                _q(listf), _qdir(sroot), _qdir(droot))
            r = run(cmd)
            # 24 = 传输过程中部分文件已消失（并发删除），其余已正确同步
            if r.returncode not in (0, 24):
                ok = False
                err = (r.stderr or "").strip()[-300:] or ("rsync 失败(code %d)" % r.returncode)
        except Exception as e:
            ok = False
            err = str(e)
        finally:
            if listf:
                try:
                    os.unlink(listf)
                except Exception:
                    pass
    return ok, err


# ---------------- 全盘 rsync（兜底） ----------------
def _purge_excluded_from_base(base):
    """删除还原点里当前已被排除的旧副本（如 3.1.80/3.1.81 复制进去的 /data 40GB 虚拟机磁盘）。

    rsync --delete 不会删除 excluded 的路径，所以升级到新排除规则后必须主动清理，
    否则旧还原点里的 /data 副本会一直占着系统盘空间。
    """
    removed = 0
    try:
        broot = os.path.abspath(base)
        for e in current_excludes():
            pat = os.path.join(broot, e.lstrip("/"))
            try:
                hits = glob.glob(pat) if ("*" in e or "?" in e) else ([pat] if os.path.lexists(pat) else [])
            except Exception:
                hits = []
            for h in hits:
                hp = os.path.abspath(h)
                if not hp.startswith(broot + os.sep):
                    continue
                try:
                    if os.path.islink(hp) or not os.path.isdir(hp):
                        os.unlink(hp)
                    else:
                        shutil.rmtree(hp, ignore_errors=True)
                    removed += 1
                except Exception:
                    pass
    except Exception:
        pass
    return removed


def _full_rsync(src_dir, dst_dir):
    cmd = "rsync -aHAX --delete %s %s %s" % (exclude_args(), _qdir(src_dir), _qdir(dst_dir))
    return run(cmd)


def _do_rsync_back(src):
    """把还原点还原回系统（注意：旧版 3.1.81 还原点不含 /home，不能拿它删 /home）。"""
    ex = exclude_args()
    try:
        if not _active_scope_ok():
            ex += " --exclude=/home"
    except Exception:
        pass
    cmd = "rsync -aHAX --delete %s %s %s" % (ex, _qdir(src), _qdir(ROOT))
    return run(cmd)


def _merge_current_into(base):
    """把当前系统合并进还原点 base。返回 (ok, how, err)。"""
    global LAST_ERROR
    paths, _overflow = dirty_state()
    if paths is not None:
        ok, err = _apply_paths(ROOT, base, paths)
        if ok:
            return True, "增量合并 %d 项" % len(paths), ""
        LAST_ERROR = err
    _purge_excluded_from_base(base)
    free = _free_bytes()
    if free and free < MIN_FREE_SYNC:
        err = ("%s（剩余 %.1f MB，至少需要 %.0f MB 空闲）。请清理磁盘，"
               "或在 /etc/labprotect.exclude 里排除大型目录后重试" % (
                   SPACE_ERR_MARK, free / 1024.0 ** 2, MIN_FREE_SYNC / 1024.0 ** 2))
        LAST_ERROR = err
        return False, "", err
    r = _full_rsync(ROOT, base)
    if r.returncode not in (0, 24):
        err = (r.stderr or "").strip()[-300:] or "rsync 失败"
        if "No space left" in err:
            err = SPACE_ERR_MARK + "：" + err
        LAST_ERROR = err
        return False, "", err
    return True, "全量同步", ""


def _restore_system(src):
    """把系统恢复到还原点 src。返回 (ok, how, err)。"""
    paths, _overflow = dirty_state()
    if paths is not None:
        if not paths:
            return True, "无变化（已是基线状态）", ""
        ok, err = _apply_paths(src, ROOT, paths)
        if ok:
            return True, "快速还原 %d 项" % len(paths), ""
        # 增量失败 → 回退全盘，保证还原结果正确
    r = _do_rsync_back(src)
    if r.returncode not in (0, 24):
        return False, "", ((r.stderr or "").strip()[-300:] or "rsync 失败")
    return True, "全盘还原", ""


# ---------------- 还原点管理 ----------------
def active_baseline():
    """当前活动基准目录。

    兼容历史 bug：旧版首次冻结时把 state.json 里的 baseline 字段覆盖丢
    （只剩 frozen:true），导致开机还原找不到基准、冻结形同虚设。
    这里在 state 没有有效 baseline、但 baselines/ 下已有还原点目录时，
    自动采用最新（名字按时间戳排序）的一个并写回 state.json，把已装机器修好。
    以点开头的目录是后台正在建立的临时目录（.init），不是完整还原点。
    """
    st = load_state()
    b = st.get("baseline")
    if b and os.path.isdir(b):
        return b
    if os.path.isdir(LEGACY_BASELINE):      # v1 兼容
        return LEGACY_BASELINE
    try:
        if os.path.isdir(BASELINES):
            ds = [d for d in sorted(os.listdir(BASELINES))
                  if not d.startswith(".") and os.path.isdir(os.path.join(BASELINES, d))]
            if ds:
                best = os.path.join(BASELINES, ds[-1])
                st["baseline"] = best
                st["baseline_time"] = ds[-1]
                save_state(st)
                return best
    except Exception:
        pass
    return None


def make_baseline(progress_cb=print):
    """以当前系统状态创建新还原点并设为活动基准（显式操作，返回 True）。

    已有旧还原点时用 --link-dest 复用其中未改动的文件（硬链接），
    只复制新增/修改过的文件。日常“一键冻结”走 set_frozen() 的秒级增量路径，
    不再每次新建整棵目录树。
    """
    global LAST_ERROR, LAST_BID
    prepare_baselines_store()            # 还原点尽量放数据盘，不占系统盘
    os.makedirs(BASELINES, exist_ok=True)
    base_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bid = base_id
    n = 1
    while os.path.exists(os.path.join(BASELINES, bid)):
        n += 1
        bid = "%s-%d" % (base_id, n)
    dest = os.path.join(BASELINES, bid)
    prev = active_baseline()
    link = ""
    if prev and os.path.isdir(prev) and os.path.abspath(prev) != os.path.abspath(dest):
        link = "--link-dest=%s " % _q(prev)
    progress_cb("正在以当前系统状态创建还原点 %s，请勿断电..."
                % bid)
    LAST_ERROR = ""
    # 写之前先预估需要多少空间：不够直接失败，不写半截坏还原点
    ok_space, smsg = _check_space_for_sync(ROOT, dest, link=link, min_free=MIN_FREE_SYNC)
    if not ok_space:
        LAST_ERROR = smsg
        progress_cb(smsg)
        return False
    cmd = "rsync -aHAX --delete %s %s%s %s" % (exclude_args(), link, _qdir(ROOT), _qdir(dest))
    r = run(cmd)
    if r.returncode not in (0, 24):
        LAST_ERROR = ((r.stderr or "").strip()[-300:] or "rsync 失败")
        if "No space left" in LAST_ERROR:
            LAST_ERROR = SPACE_ERR_MARK + "：" + LAST_ERROR
        progress_cb("基准快照出错: " + (r.stderr or "")[-500:])
        shutil.rmtree(dest, ignore_errors=True)
        return False
    st = load_state()
    st["baseline"] = dest
    st["baseline_time"] = bid
    save_state(st)
    mark_baseline_scope(dest)
    clear_dirty(mark_trusted=True)       # 新还原点=当前系统
    _rotate()
    LAST_BID = bid
    progress_cb("还原点创建完成。")
    return True


def reset_baselines():
    """清空全部还原点并解除冻结（释放磁盘空间 / 配置排除大目录后重建用）。

    返回 (ok, msg)。清理后本地不再处于冻结保护状态，需要重新点“一键冻结”。
    """
    _stop_init_worker()
    try:
        real = os.path.realpath(BASELINES) if os.path.islink(BASELINES) else BASELINES
        if os.path.isdir(real):
            for d in os.listdir(real):
                shutil.rmtree(os.path.join(real, d), ignore_errors=True)
        if os.path.isdir(LEGACY_BASELINE):
            shutil.rmtree(LEGACY_BASELINE, ignore_errors=True)
        # 旧版本占系统盘的真实目录：清空后删掉，让 prepare 把它迁到数据盘
        if not os.path.islink(BASELINES) and os.path.isdir(BASELINES):
            try:
                os.rmdir(BASELINES)
            except Exception:
                pass
        prepare_baselines_store()
    except Exception as e:
        return False, "清空还原点失败: %s" % e
    st = load_state()
    st["baseline"] = ""
    st["baseline_time"] = ""
    st["frozen"] = False
    st["dirty_trusted"] = False
    st.pop("baseline_scopes", None)
    for k in ("initializing", "pending_merge", "init_error", INIT_ERR_TS):
        st.pop(k, None)
    save_state(st)
    clear_dirty(mark_trusted=False)
    _consume_skip_marker()
    try:
        os.unlink(os.path.join(STATE_DIR, "initbase.lock"))
    except Exception:
        pass
    return True, "已清空全部还原点并解除冻结；请重新点「一键冻结」建立新的还原点"


def _rotate():
    """只保留最近 MAX_BASELINES 个还原点（跳过 .init 临时目录）"""
    try:
        bs = sorted(d for d in os.listdir(BASELINES) if not d.startswith("."))
    except Exception:
        return
    for old in bs[:-MAX_BASELINES] if len(bs) > MAX_BASELINES else []:
        shutil.rmtree(os.path.join(BASELINES, old), ignore_errors=True)


def list_baselines():
    if not os.path.isdir(BASELINES):
        return []
    st = load_state()
    out = []
    for b in sorted(d for d in os.listdir(BASELINES) if not d.startswith(".")):
        p = os.path.join(BASELINES, b)
        r = run(f"du -sh '{p}' | cut -f1")
        out.append({"id": b, "size": r.stdout.strip(),
                    "active": st.get("baseline", "").endswith(b)})
    if os.path.isdir(LEGACY_BASELINE) and not out:
        out.append({"id": "baseline(v1)", "size": "-", "active": True})
    return out


def use_baseline(bid):
    """切换活动还原点（下次还原/开机还原将使用它）"""
    dest = os.path.join(BASELINES, bid)
    if not os.path.isdir(dest):
        return False, f"还原点不存在: {bid}"
    _stop_init_worker()               # 切换还原点前结束后台同步/建点，避免写花新基线
    st = load_state()
    st["baseline"] = dest
    st["baseline_time"] = bid
    st["dirty_trusted"] = False       # 系统与所选还原点的差异未知，下次走全盘
    st.pop("pending_merge", None)
    st["initializing"] = False
    save_state(st)
    # 换了还原点，之前“无需还原”的标记作废（下次开机/还原要按新基准来）
    _consume_skip_marker()
    return True, f"活动还原点已切换为 {bid}"


# ---------------- 初始还原点（后台建立） ----------------
INIT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "__initbase.py")
INIT_LOCK = os.path.join(STATE_DIR, "initbase.lock")
INIT_ERR_TS = "init_error_ts"


def _init_worker_pid():
    try:
        with open(INIT_LOCK) as f:
            pid = int((f.read() or "0").strip().split()[0])
        if pid > 1 and os.path.exists("/proc/%d" % pid):
            try:
                with open("/proc/%d/cmdline" % pid, "rb") as f:
                    cmd = f.read().decode("utf-8", "ignore")
                if "__initbase" in cmd:
                    return pid
            except Exception:
                return pid
    except Exception:
        pass
    return 0


def ensure_initial_baseline_async(force=False):
    """需要后台还原点任务时启动 __initbase.py（低优先级，不挡开机）。

    两类后台任务：
      · 没有还原点（initializing）→ 建立初始还原点；
      · 有还原点但冻结时脏集合不可信（pending_merge）→ 把当前盘同步进还原点。
    返回 (started_or_running: bool, msg)。磁盘不足/启动失败返回 False。
    """
    st = load_state()
    has_base = bool(active_baseline())
    pending = bool(st.get("pending_merge"))
    if has_base and not pending:
        if st.get("initializing"):
            st["initializing"] = False
            save_state(st)
        return True, "已有还原点"
    if pending and not has_base:
        # 还原点目录被删/切换丢了：退回“建立初始还原点”
        st["pending_merge"] = False
        st["initializing"] = True
        save_state(st)
        pending = False
    pid = _init_worker_pid()
    if pid:
        if not (st.get("initializing") or st.get("pending_merge")):
            if has_base:
                st["pending_merge"] = True
            else:
                st["initializing"] = True
            save_state(st)
        return True, "后台任务正在运行"
    if not force and st.get("init_error") and SPACE_ERR_MARK in str(st.get("init_error")):
        # 上次因磁盘空间不足失败：不再自动重试（每次开机都白跑），等老师清理磁盘/
        # 配置 exclude 后主动点冻结（force=True）再试
        return False, st.get("init_error")
    if not force and st.get(INIT_ERR_TS) and time.time() - float(st.get(INIT_ERR_TS) or 0) < 600:
        return True, "上次后台任务失败，稍后重试"
    # 空间检查只针对“新建整份还原点”（同盘复制整机）；合并进已有还原点不额外占空间
    if not has_base:
        prepare_baselines_store()
        need = MIN_FREE_INIT
        try:
            d = (BASELINES if os.path.isdir(BASELINES) else
                 (STATE_DIR if os.path.exists(STATE_DIR) else "/"))
            du = shutil.disk_usage(d)
            free, total = du.free, du.total
            if total:
                need = max(MIN_FREE_INIT, int(total * 0.15))
        except Exception:
            free = 0
        if free and free < need:
            msg = "磁盘剩余空间不足（至少需要 %.1f GB，当前 %.1f GB）" % (
                need / 1024.0 ** 3, free / 1024.0 ** 3)
            st["init_error"] = msg
            st[INIT_ERR_TS] = time.time()
            st["initializing"] = False
            save_state(st)
            return False, msg
    if os.environ.get("LABPROTECT_INITBASE_DISABLE") == "1":
        return False, "后台初始化已禁用"
    py = "/opt/labprotect/labprotect-py"
    started = False
    last_err = ""
    # 生产环境用独立 systemd 服务启动：boot_restore 在 oneshot 单元里，直接
    # Popen 的子进程会被 systemd 随 cgroup 一起清掉；systemctl --no-block 启动的
    # labprotect-initbase.service 不受影响。
    if os.path.isdir("/run/systemd/system") and shutil.which("systemctl"):
        try:
            r = run("systemctl --no-block start labprotect-initbase.service >/dev/null 2>&1")
            started = (getattr(r, "returncode", 1) == 0)
        except Exception as e:
            last_err = str(e)
    if not started and os.environ.get("LABPROTECT_INITBASE_DISABLE") != "1":
        if os.path.exists(py) and os.path.exists(INIT_SCRIPT):
            cmd = [py, INIT_SCRIPT]
        else:
            cmd = [sys.executable, INIT_SCRIPT]
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            logp = os.path.join(STATE_DIR, "initbase.log")
            log = open(logp, "ab")
            env = dict(os.environ)
            env["LABPROTECT_STATE_DIR"] = STATE_DIR
            env["LABPROTECT_ROOT"] = ROOT
            subprocess.Popen(cmd, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                             start_new_session=True, env=env, close_fds=True)
            try:
                log.close()
            except Exception:
                pass
            started = True
        except Exception as e:
            last_err = str(e)
    if not started:
        msg = "启动后台还原点进程失败: %s" % (last_err or "systemd/进程创建均不可用")
        st = load_state()
        st["init_error"] = msg
        st[INIT_ERR_TS] = time.time()
        st["initializing"] = False
        save_state(st)
        return False, msg
    st = load_state()
    if has_base:
        st["pending_merge"] = True
    else:
        st["initializing"] = True
    st.pop("init_error", None)
    st.pop(INIT_ERR_TS, None)
    save_state(st)
    return True, "后台任务已启动"


def ensure_scope_upgrade_async():
    """旧版还原点升级迁移：已有还原点但范围是旧规则（3.1.81 不含 /home、可能还带
    /data 大副本）时，后台按新规则全量重同步一次（补齐 /home、删掉旧数据盘副本），
    完成后标记 scope。只对已冻结的机器自动做（避免打扰未冻结的机器）。
    """
    st = load_state()
    base = active_baseline()
    if not base or not st.get("frozen"):
        return False
    if _active_scope_ok():
        return False
    if st.get("pending_merge"):
        return ensure_initial_baseline_async(force=False)[0]
    st["pending_merge"] = True
    save_state(st)
    return ensure_initial_baseline_async(force=False)[0]


def baseline_job_worker(progress_cb=None):
    """后台还原点任务统一入口（__initbase.py 调用）。

    根据 state 决定做哪件事：
      · pending_merge=true 且有还原点 → 把当前盘全盘同步进活动还原点（冻结后台收尾）；
      · 否则 → 建立初始还原点。
    """
    try:
        st = load_state()
        if st.get("pending_merge") and active_baseline():
            return pending_merge_worker(progress_cb)
    except Exception:
        pass
    return initial_baseline_worker(progress_cb)


def _stop_init_worker():
    """结束正在运行的后台还原点任务（切换还原点/一键还原前调用，防止写花基线）。"""
    pid = _init_worker_pid()
    if not pid:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except Exception:
        pass
    for _ in range(25):
        if not os.path.exists("/proc/%d" % pid):
            break
        time.sleep(0.1)
    if os.path.exists("/proc/%d" % pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass


def pending_merge_worker(progress_cb=None):
    """把当前系统全盘同步进活动还原点（冻结时脏集合不可信的后台收尾任务）。

    冻结操作本身已经秒级返回并重启；这里在后台把“冻结时刻的盘面”覆盖进
    还原点（低优先级，不挡开机/使用），完成后清空脏集合并标记可信。
    中途关机/断电：pending_merge 保留，下次开机继续（rsync 增量续传）。
    """
    progress_cb = progress_cb or (lambda *a, **k: None)
    os.makedirs(STATE_DIR, exist_ok=True)
    lockf = None
    try:
        lockf = open(INIT_LOCK, "w")
        try:
            import fcntl
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            try:
                lockf.close()
            except Exception:
                pass
            return False
        lockf.write(str(os.getpid()))
        lockf.flush()
        try:
            os.nice(19)
        except Exception:
            pass
        try:
            subprocess.run("ionice -c 3 -p %d >/dev/null 2>&1" % os.getpid(), shell=True)
        except Exception:
            pass
        st = load_state()
        if not st.get("pending_merge"):
            return True
        base = active_baseline()
        if not base:
            st["pending_merge"] = False
            st["initializing"] = True
            save_state(st)
            return False
        progress_cb("后台把当前系统同步进还原点 %s（低优先级，不挡使用）" % os.path.basename(base))
        _purge_excluded_from_base(base)      # 清掉旧版遗留的 /data 等副本（rsync 不删 excluded）
        ok_space, smsg = _check_space_for_sync(ROOT, base)
        if not ok_space:
            st = load_state()
            st["init_error"] = "冻结后台同步失败：" + smsg
            st[INIT_ERR_TS] = time.time()
            save_state(st)            # 保留 pending_merge，清理空间/加 exclude 后重试
            progress_cb(st["init_error"])
            return False
        r = _full_rsync(ROOT, base)
        if r.returncode not in (0, 24):
            err = ((r.stderr or "").strip()[-300:] or "rsync 失败")
            if "No space left" in err:
                err = SPACE_ERR_MARK + "：" + err
            st = load_state()
            st["init_error"] = "冻结后台同步失败：" + err
            st[INIT_ERR_TS] = time.time()
            save_state(st)            # 保留 pending_merge，下次开机/稍后重试
            progress_cb(st["init_error"])
            return False
        st = load_state()
        st["pending_merge"] = False
        st["baseline_time"] = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        st.pop("init_error", None)
        st.pop(INIT_ERR_TS, None)
        save_state(st)
        mark_baseline_scope(base)
        clear_dirty(mark_trusted=True)
        _rotate()
        progress_cb("冻结后台同步完成：" + os.path.basename(base))
        return True
    finally:
        if lockf is not None:
            try:
                lockf.close()
            except Exception:
                pass


def initial_baseline_worker(progress_cb=None):
    """后台建立初始还原点（由 __initbase.py / boot_restore 调用，独立进程）。

    整机 rsync 到 baselines/.init（续传友好），完成后原子改名为正式还原点。
    期间的变更由 dirtywatch 继续记录；完成后不丢弃脏集合：未变化的文件基线
    与系统一致，脏集合中的路径后续按脏集合幂等合并/还原。
    """
    progress_cb = progress_cb or (lambda *a, **k: None)
    os.makedirs(STATE_DIR, exist_ok=True)
    lockf = None
    try:
        lockf = open(INIT_LOCK, "w")
        try:
            import fcntl
            fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            try:
                lockf.close()
            except Exception:
                pass
            return False
        lockf.write(str(os.getpid()))
        lockf.flush()
        try:
            os.nice(19)
        except Exception:
            pass
        try:
            subprocess.run("ionice -c 3 -p %d >/dev/null 2>&1" % os.getpid(), shell=True)
        except Exception:
            pass
        st = load_state()
        if st.get("pending_merge") and active_baseline():
            # 已有还原点且要后台同步：交给合并任务（先放锁，不能在进程内重复 flock）
            try:
                lockf.close()
            except Exception:
                pass
            lockf = None
            return pending_merge_worker(progress_cb)
        if active_baseline():
            if st.get("initializing"):
                st["initializing"] = False
                save_state(st)
            return True
        prepare_baselines_store()
        os.makedirs(BASELINES, exist_ok=True)
        tmp = os.path.join(BASELINES, ".init")
        os.makedirs(tmp, exist_ok=True)
        progress_cb("后台建立初始还原点开始（低优先级，不挡使用）")
        # 先把最容易在测试/课堂中被误删的用户目录（/home 桌面、/root、/etc）快速
        # 备份进还原点，再补齐系统大目录：这样进桌面后删文件也能被还原。
        for _d in ("/home", "/root", "/etc"):
            if is_excluded(_d):
                continue
            _src = (_d if ROOT == "/" else os.path.join(ROOT, _d.lstrip("/")))
            if not os.path.exists(_src):
                continue
            _dst = os.path.join(tmp, _d.lstrip("/"))
            try:
                os.makedirs(_dst, exist_ok=True)
                progress_cb("后台先备份 %s ..." % _d)
                run("rsync -aHAX %s %s %s" % (exclude_args(), _qdir(_src), _qdir(_dst)))
            except Exception:
                pass
        _purge_excluded_from_base(tmp)
        ok_space, smsg = _check_space_for_sync(ROOT, tmp, min_free=MIN_FREE_SYNC)
        if not ok_space:
            st = load_state()
            st["initializing"] = False
            st["init_error"] = "建立初始还原点失败：" + smsg
            st[INIT_ERR_TS] = time.time()
            save_state(st)
            shutil.rmtree(tmp, ignore_errors=True)
            progress_cb(st["init_error"])
            return False
        r = _full_rsync(ROOT, tmp)
        if r.returncode not in (0, 24):
            err = ((r.stderr or "").strip()[-300:] or "rsync 失败")
            if "No space left" in err:
                err = SPACE_ERR_MARK + "：" + err
            st = load_state()
            st["initializing"] = False
            st["init_error"] = "建立初始还原点失败：" + err
            st[INIT_ERR_TS] = time.time()
            save_state(st)
            shutil.rmtree(tmp, ignore_errors=True)
            progress_cb("后台建立初始还原点失败: " + err)
            return False
        base_id = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        final = os.path.join(BASELINES, base_id)
        n = 1
        while os.path.exists(final):
            n += 1
            final = os.path.join(BASELINES, "%s-%d" % (base_id, n))
        os.rename(tmp, final)
        st = load_state()
        if st.get("baseline") and os.path.isdir(st["baseline"]):
            # 期间用户已切换到别的还原点/新建了还原点：放弃本结果
            shutil.rmtree(final, ignore_errors=True)
            if st.get("initializing"):
                st["initializing"] = False
                save_state(st)
            return True
        st["baseline"] = final
        st["baseline_time"] = os.path.basename(final)
        st["initializing"] = False
        st.pop("init_error", None)
        st.pop(INIT_ERR_TS, None)
        save_state(st)
        mark_baseline_scope(final)
        # 脏集合可用则保留（它记录了建基线期间及之后的全部变化，冻结/还原时
        # 按脏集合幂等处理）；不可用（守护没跑/事件溢出）才重置为空且标为可信。
        d = _read_dirty()
        if d and d.get("ready") and not d.get("overflow"):
            st = load_state()
            st["dirty_trusted"] = True
            save_state(st)
        else:
            clear_dirty(mark_trusted=True)
        _rotate()
        progress_cb("初始还原点建立完成：" + os.path.basename(final))
        return True
    finally:
        if lockf is not None:
            try:
                lockf.close()
            except Exception:
                pass


# ---------------- 开机 / 关机 / 一键还原 ----------------
def boot_restore():
    """开机时由 labprotect-boot.service 调用：冻结状态先还原再放行启动。

    如果刚冻结/刚还原结束（skip_restore_once 标记存在），系统当前就等于基线，
    直接消费标记并返回 —— 不再整盘 rsync，开机速度正常。
    首次冻结的还原点若还在后台建立，开机不还原、继续后台建立（不挡开机）。
    """
    st = load_state()
    if not st.get("frozen"):
        _consume_skip_marker()
        return
    if _skip_marker_exists():
        _consume_skip_marker()
        _record_result("boot", True, "跳过开机还原（上次关机已还原，当前已是基线）")
        if st.get("initializing") or st.get("pending_merge"):
            ensure_initial_baseline_async(force=False)
        return
    src = active_baseline()
    if not src:
        # 首次冻结后后台还没建完还原点：无基线可还原，继续后台建立
        _record_result("boot", True, "首次还原点尚未就绪，开机继续后台建立（本次不还原）")
        ensure_initial_baseline_async(force=False)
        return
    if st.get("pending_merge"):
        # 冻结后后台同步还没做完（又重启/断电）：当前盘≈冻结时刻，不能还原回旧基线；
        # 跳过本次还原，开机继续后台同步（不写跳过标记，同步完成后下次关机正常还原）
        _record_result("boot", True, "冻结后台同步尚未完成，跳过本次还原并继续后台同步")
        ensure_initial_baseline_async(force=False)
        return
    os.makedirs(STATE_DIR, exist_ok=True)
    open(os.path.join(STATE_DIR, "restore_on_boot"), "w").write("1")
    # 异常断电（关机还原没执行）：脏集合不可信，全盘兜底还原一次
    r = _do_rsync_back(src)
    if r.returncode not in (0, 24):
        _record_result("boot", False, "开机兜底还原失败: " +
                       ((r.stderr or "").strip()[-200:] or "rsync 失败"))
        return
    marker = os.path.join(STATE_DIR, "restore_on_boot")
    if os.path.exists(marker):
        os.remove(marker)
    clear_dirty(mark_trusted=True)
    if ROOT == "/":
        run("rm -rf /tmp/* /var/tmp/* 2>/dev/null")
    _record_result("boot", True, "开机兜底还原完成（上次异常关机未做关机还原）")


def shutdown_restore():
    """关机/重启时由 labprotect-freeze.service 的 ExecStop 调用：把系统还原回基线。

    优先走脏集合快速还原（只恢复变化的文件，几秒）；不可信时回退全盘 rsync。
    还原成功后写下 skip_restore_once 标记，下次开机直接跳过整盘还原。
    返回 (ok, msg)。
    """
    st = load_state()
    if not st.get("frozen"):
        return True, "未冻结，无需还原"
    if _skip_marker_exists():
        _record_result("shutdown", True, "当前已是基线状态，无需还原")
        return True, "当前已是基线状态，无需还原"
    if st.get("pending_merge"):
        # 冻结时脏集合不可信，后台同步还没做完：当前盘≈冻结时刻，跳过本次还原
        _set_skip_marker()
        _record_result("shutdown", True, "冻结后台同步尚未完成，跳过本次还原，下次开机继续同步")
        return True, "冻结后台同步尚未完成，跳过本次还原"
    src = active_baseline()
    if not src:
        # 首次还原点还在后台建立：此时系统≈冻结时刻，跳过还原；下次开机继续建立
        _set_skip_marker()
        _record_result("shutdown", True, "首次还原点尚未就绪，跳过本次还原，下次开机继续建立")
        return True, "首次还原点尚未就绪，跳过本次还原"
    ok, how, err = _restore_system(src)
    if not ok:
        msg = "关机还原失败: " + err
        _record_result("shutdown", False, msg)
        return False, msg
    clear_dirty(mark_trusted=True)
    _set_skip_marker()
    try:
        if ROOT == "/":
            run("rm -rf /tmp/* /var/tmp/* 2>/dev/null")
    except Exception:
        pass
    _record_result("shutdown", True, "关机还原完成（%s；下次开机直接跳过整盘还原）" % how)
    return True, "关机还原完成（%s；下次开机直接跳过整盘还原）" % how


def restore_now(bid=None):
    """一键还原：立即回写指定（或活动）基准并重启。

    还原成功后写入 skip_restore_once：重启后的那次开机不再重复还原。
    """
    if bid:
        ok, msg = use_baseline(bid)
        if not ok:
            return False, msg
    src = active_baseline()
    if not src:
        return False, "尚未建立还原点"
    _stop_init_worker()               # 结束可能还在进行的后台建点/同步，避免写花基线
    ok, how, err = _restore_system(src)
    if not ok:
        msg = "还原失败: " + err
        _record_result("restore", False, msg)
        return False, msg
    st = load_state()
    st.pop("pending_merge", None)
    st["initializing"] = False
    save_state(st)
    clear_dirty(mark_trusted=True)
    _set_skip_marker()
    _record_result("restore", True, "一键还原完成（%s），正在重启" % how)
    run("reboot")
    return True, "还原完成（%s），正在重启" % how


def set_frozen(on: bool):
    """切换冻结状态。

    on=True：
      · 已有活动还原点 → 用脏集合秒级合并当前变化到还原点，立即生效；
      · 还没有还原点（全新机器首次冻结）→ 立即返回成功并自动重启，整机复制
        交给后台进程（__initbase.py）慢慢完成，不阻塞老师；
      · 冻结后写入一次性跳过标记，紧接着的重启不再整盘还原，开机快。
    on=False：切换为解冻（重启后不再自动还原；之后改动可在下次冻结时固化）。
    """
    st = load_state()
    if on:
        base = active_baseline()
        if base:
            paths, _overflow = dirty_state()
            if paths is None:
                # 脏集合不可信（旧版本升级后首次冻结 / 事件溢出 / 断电后）：
                # 绝不在冻结操作里同步等几分钟的全盘 rsync —— 秒级置冻结并重启，
                # 当前盘由后台低优先级任务同步进还原点（与首次建还原点同款体验）
                was_frozen = bool(st.get("frozen"))
                had_marker = _skip_marker_exists()
                st["frozen"] = True
                st["frozen_at"] = time.time()
                st["pending_merge"] = True
                st.pop("initializing", None)
                st.pop("init_error", None)
                st.pop(INIT_ERR_TS, None)
                save_state(st)
                _set_skip_marker()
                started, why = ensure_initial_baseline_async(force=True)
                if started:
                    return True, ("已冻结：正在重启使冻结生效；当前系统正在后台同步进还原点 %s"
                                  "（请勿断电，完成后以后每次冻结都是秒级）" % os.path.basename(base))
                # 后台任务起不来（没有 systemd/被禁用）：同步全盘合并兜底，保证冻结生效
                ok, how, err = _merge_current_into(base)
                if not ok:
                    st = load_state()
                    st["frozen"] = was_frozen
                    st.pop("pending_merge", None)
                    st["init_error"] = why
                    save_state(st)
                    if not had_marker:
                        _consume_skip_marker()
                    return False, "建立当前还原点失败：%s（请检查 %s 所在磁盘空间是否足够）" % (
                        err or LAST_ERROR or why or "未知原因", STATE_DIR)
                st = load_state()
                st["frozen"] = True
                st["frozen_at"] = time.time()
                st.pop("pending_merge", None)
                st.pop("initializing", None)
                save_state(st)
                mark_baseline_scope(base)
                clear_dirty(mark_trusted=True)
                _set_skip_marker()
                return True, ("已冻结（%s）：当前系统状态已保存为还原点 %s，以后重启会回到现在这个时间点"
                              % (how, os.path.basename(base)))
            ok, how, err = _merge_current_into(base)
            if not ok:
                return False, "建立当前还原点失败：%s（请检查 %s 所在磁盘空间是否足够）" % (
                    err or LAST_ERROR or "未知原因", STATE_DIR)
            st = load_state()
            st["frozen"] = True
            st["frozen_at"] = time.time()
            st.pop("initializing", None)
            st.pop("pending_merge", None)
            save_state(st)
            mark_baseline_scope(base)
            clear_dirty(mark_trusted=True)
            _set_skip_marker()
            return True, ("已冻结（%s）：当前系统状态已保存为还原点 %s，以后重启会回到现在这个时间点"
                          % (how, os.path.basename(base)))
        # 没有还原点：秒级冻结，后台建立初始还原点
        was_frozen = bool(st.get("frozen"))
        had_marker = _skip_marker_exists()
        st["frozen"] = True
        st["frozen_at"] = time.time()
        st["initializing"] = True
        st.pop("pending_merge", None)
        st.pop("init_error", None)
        st.pop(INIT_ERR_TS, None)
        save_state(st)
        _set_skip_marker()
        started, why = ensure_initial_baseline_async(force=True)
        if not started:
            st = load_state()
            st["frozen"] = was_frozen
            st["initializing"] = False
            st["init_error"] = why
            st[INIT_ERR_TS] = time.time()
            save_state(st)
            if not had_marker:
                _consume_skip_marker()
            return False, "建立还原点失败：%s（请检查 %s 所在磁盘空间）" % (why, STATE_DIR)
        return True, ("已冻结：正在重启使冻结生效；首次还原点在后台建立（请勿断电）"
                      "，完成后以后每次冻结都是秒级")
    st["frozen"] = False
    save_state(st)
    _consume_skip_marker()
    return True, "已解冻：重启后不再还原（装完软件请重新冻结，届时会以当时系统更新还原点）"
