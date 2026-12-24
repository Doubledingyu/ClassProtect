#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""秒级冻结 / 快速还原 真实文件系统自检（3.1.77）

在临时目录里搭一个“假根文件系统 + 假状态目录”，跑真实 inotify 守护（dirtywatch.py）
和真实 rsync，验证：
  1. 还原点建立（含排除 /var/log、/home/*/.cache）；
  2. 修改/新增/删除目录/重命名后，set_frozen(True) 走“增量合并”（秒级、非全盘）；
  3. 冻结后开机不做整盘还原（skip 标记）；
  4. shutdown_restore 只把脏集合路径恢复/删除（快速还原，非全盘）；
  5. 异常断电没有标记时 boot_restore 仍全盘兜底还原；
  6. 守护正常退出后重启继承脏集合；被强杀（异常断电）后 overflow → 自动回退全盘。
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")

PASS = 0
FAIL = 0


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))


def main():
    tmp = tempfile.mkdtemp(prefix="lp_dirty_test_")
    froot = os.path.join(tmp, "root")
    state = os.path.join(tmp, "state")
    os.environ["LABPROTECT_STATE_DIR"] = state
    os.environ["LABPROTECT_ROOT"] = froot
    os.environ["LABPROTECT_INITBASE_DISABLE"] = "1"
    # 假根系统按“单分区（/ 一块盘）”模拟：不受宿主机真实 /home、/data 挂载影响
    _mp = os.path.join(tmp, "mounts")
    with open(_mp, "w", encoding="utf-8") as _f:
        _f.write("/dev/root / ext4 rw 0 0\n")
    os.environ["LABPROTECT_MOUNTS_FILE"] = _mp
    sys.path.insert(0, CLI)
    import protect

    def absf(rel):
        return os.path.join(froot, rel.lstrip("/"))

    def w(rel, content):
        p = absf(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)

    def rd(rel):
        with open(absf(rel), encoding="utf-8") as f:
            return f.read()

    def base_rd(b, rel):
        with open(os.path.join(b, rel.lstrip("/")), encoding="utf-8") as f:
            return f.read()

    procs = []

    def start_watcher():
        env = dict(os.environ)
        p = subprocess.Popen([sys.executable, os.path.join(CLI, "dirtywatch.py"),
                              "--root", froot, "--state-dir", state],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(p)
        for _ in range(80):
            time.sleep(0.1)
            d = protect._read_dirty()
            if d and d.get("ready") and int(d.get("pid", 0)) == p.pid:
                return p
        return p

    def stop_watcher(p, sig=signal.SIGTERM):
        try:
            p.send_signal(sig)
        except Exception:
            pass
        try:
            p.wait(timeout=6)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass

    def snapshot(base, rels):
        out = {}
        for rel in rels:
            p = os.path.join(base, rel.lstrip("/"))
            out[rel] = os.path.exists(p) and (open(p, encoding="utf-8", errors="ignore").read()
                                              if os.path.isfile(p) else "DIR")
        return out

    try:
        # ---------- 搭建假根系统 ----------
        w("/etc/os-release", "NAME=Kylin\n")
        w("/home/u/docs/a.txt", "hello")
        w("/home/u/docs/del.txt", "delete-me")
        w("/home/u/app/run.sh", "#!/bin/sh\necho run\n")
        w("/var/log/x.log", "log1")
        w("/home/u/.cache/c", "cache1")

        print("== 1. 建立还原点（排除日志/缓存） ==")
        assert protect.make_baseline(progress_cb=lambda *a, **k: None) is True
        b = protect.active_baseline()
        ok(bool(b) and os.path.isdir(b), "还原点建立成功", b)
        ok(os.path.exists(os.path.join(b, "etc/os-release")), "基线包含 /etc/os-release")
        ok(not os.path.exists(os.path.join(b, "var/log")), "基线排除 /var/log")
        ok(not os.path.exists(os.path.join(b, "home/u/.cache")), "基线排除 /home/*/.cache")
        ok(protect.load_state().get("dirty_trusted") is True, "建立基线后脏集合标记为可信")
        ok(protect.dirty_state()[0] is None, "守护未启动前脏集合不可用（走全盘兜底）")

        print("== 2. 监听变更并按脏集合秒级冻结 ==")
        wp = start_watcher()
        d = protect._read_dirty() or {}
        ok(d.get("ready") is True and d.get("overflow") is False,
           "dirtywatch 就绪且无溢出", "paths=%d" % len(d.get("paths") or []))
        w("/etc/os-release", "NAME=Kylin-NEW\n")
        w("/home/u/newdir/sub/f.txt", "new-file")
        os.remove(absf("/home/u/docs/del.txt"))
        shutil.rmtree(absf("/home/u/app"))
        os.rename(absf("/home/u/docs/a.txt"), absf("/home/u/docs/a_renamed.txt"))
        w("/var/log/x.log", "log2")                 # 排除目录：不应进脏集合
        w("/home/u/.cache/c", "cache2")             # 排除目录：不应进脏集合
        time.sleep(1.6)
        d = protect._read_dirty() or {}
        paths = d.get("paths") or []
        ok("/etc/os-release" in paths, "修改的配置文件进入脏集合")
        ok("/home/u/newdir/sub/f.txt" in paths, "新增文件（含新目录）进入脏集合")
        ok("/home/u/docs/a_renamed.txt" in paths, "重命名目标进入脏集合")
        ok(any(p.startswith("/home/u/app") for p in paths), "删除的目录进入脏集合")
        ok(not any(p.startswith("/var/log") or p.startswith("/home/u/.cache") for p in paths),
           "排除目录的改动不进入脏集合")
        ps, ov = protect.dirty_state()
        ok(ps is not None and ov is False, "脏集合可信", "n=%d" % len(ps or []))
        t0 = time.time()
        okf, msg = protect.set_frozen(True)
        dt = time.time() - t0
        ok(okf is True and "增量合并" in msg, "冻结走增量合并（非全盘）", "%s 耗时%.2fs" % (msg[:40], dt))
        ok(dt < 8, "增量冻结耗时在秒级", "%.2fs" % dt)
        ok(base_rd(b, "/etc/os-release") == "NAME=Kylin-NEW\n", "基线已更新修改的文件")
        ok(base_rd(b, "/home/u/newdir/sub/f.txt") == "new-file", "基线已包含新增文件")
        ok(not os.path.exists(os.path.join(b, "home/u/docs/del.txt")), "基线已删除被删文件")
        ok(not os.path.exists(os.path.join(b, "home/u/app")), "基线已删除整个目录")
        ok(os.path.exists(os.path.join(b, "home/u/docs/a_renamed.txt"))
           and not os.path.exists(os.path.join(b, "home/u/docs/a.txt")), "基线反映重命名结果")
        ok(os.path.exists(protect.SKIP_MARKER), "冻结后写入一次性跳过标记")
        ok(protect.load_state().get("frozen") is True, "state.frozen=true")
        ok(protect.load_state().get("initializing") in (None, False), "走增量路径不置 initializing")

        print("== 3. 冻结后紧接的开机不整盘还原 ==")
        protect.boot_restore()
        ok(not os.path.exists(protect.SKIP_MARKER), "跳过标记被消费")
        time.sleep(0.8)
        ok(protect.dirty_state() == ([], False), "清空后脏集合为空且可信", protect.dirty_state()[0])

        print("== 4. 关机快速还原（只恢复脏集合路径） ==")
        w("/etc/os-release", "HACKED\n")
        w("/home/u/newdir/sub/f.txt", "hacked\n")
        w("/home/u/hack.txt", "hack")
        w("/home/u/docs/del.txt", "recreated")
        shutil.rmtree(absf("/home/u/newdir"))
        w("/var/log/x.log", "log3")                 # 排除目录：还原不应回滚它
        time.sleep(1.6)
        ps, ov = protect.dirty_state()
        ok(ps is not None and len(ps) > 0, "冻结后改动被重新记录", "n=%d" % len(ps or []))
        t0 = time.time()
        rok, rmsg = protect.shutdown_restore()
        rdt = time.time() - t0
        ok(rok is True and "快速还原" in rmsg, "关机还原走快速还原（非全盘）", rmsg[:50])
        ok(rdt < 8, "快速还原耗时在秒级", "%.2fs" % rdt)
        ok(rd("/etc/os-release") == "NAME=Kylin-NEW\n", "被改配置已恢复")
        ok(rd("/home/u/newdir/sub/f.txt") == "new-file", "被删目录/文件已恢复")
        ok(not os.path.exists(absf("/home/u/hack.txt")), "冻结后新增的文件被删除")
        ok(not os.path.exists(absf("/home/u/docs/del.txt")), "冻结后重建的已删文件被清除")
        ok(rd("/var/log/x.log") == "log3", "排除目录 /var/log 保持不动")
        ok(os.path.exists(protect.SKIP_MARKER), "还原后写入跳过标记")
        try:
            lr = json.load(open(protect.LAST_RESULT_FILE, encoding="utf-8"))
        except Exception:
            lr = {}
        ok(lr.get("action") == "shutdown" and lr.get("ok") is True
           and "快速还原" in str(lr.get("msg", "")), "关机还原结果落盘（含快速还原）")
        ok(protect.dirty_state() == ([], False), "快速还原后脏集合被清空")
        r2, m2 = protect.shutdown_restore()
        ok(r2 is True and "无需还原" in m2, "已经干净时再次关机不重复还原", m2)

        print("== 5. 异常断电（无跳过标记）开机全盘兜底还原 ==")
        os.remove(protect.SKIP_MARKER)
        w("/etc/os-release", "POWERLOSS\n")
        time.sleep(1.1)
        protect.boot_restore()
        try:
            lr = json.load(open(protect.LAST_RESULT_FILE, encoding="utf-8"))
        except Exception:
            lr = {}
        ok(lr.get("action") == "boot" and lr.get("ok") is True, "开机兜底还原完成", lr.get("msg", ""))
        ok(rd("/etc/os-release") == "NAME=Kylin-NEW\n", "异常断电后的改动被还原回基线")
        ok(protect.dirty_state() == ([], False), "兜底还原后脏集合清空且可信")

        print("== 6. 守护正常退出→重启继承脏集合；被强杀→overflow 自动回退全盘 ==")
        w("/etc/os-release", "X3\n")
        time.sleep(1.3)
        d = protect._read_dirty() or {}
        ok("/etc/os-release" in (d.get("paths") or []), "守护记录新改动")
        stop_watcher(wp, signal.SIGTERM)
        d = protect._read_dirty() or {}
        ok(d.get("clean") is True and "/etc/os-release" in (d.get("paths") or []),
           "正常退出：标记 clean 且脏路径保留", "clean=%s" % d.get("clean"))
        wp = start_watcher()
        d = protect._read_dirty() or {}
        ok(d.get("ready") is True and d.get("overflow") is False
           and "/etc/os-release" in (d.get("paths") or []),
           "重启后继承脏集合（解冻期间改动跨重启不丢）")
        stop_watcher(wp, signal.SIGKILL)
        wp = start_watcher()
        time.sleep(0.8)
        d = protect._read_dirty() or {}
        ok(d.get("overflow") is True, "被强杀/断电后重启：overflow=true（不可信）")
        ok(protect.dirty_state() == (None, True), "脏集合不可信→dirty_state 返回 None")
        okf, msg = protect.set_frozen(True)
        ok(okf is True and "全量同步" in msg, "不可信时冻结自动回退全盘 rsync（正确优先）",
           msg[:50])
        ok(base_rd(b, "/etc/os-release") == "X3\n", "全盘同步后基线内容正确")
        time.sleep(1.1)
        ok(protect.dirty_state() == ([], False), "全量同步后脏集合恢复可信")

        print("== 7. 全新机器首次冻结：秒回 → 后台建立初始还原点 → 之后增量 ==")
        stop_watcher(wp, signal.SIGTERM)
        shutil.rmtree(protect.BASELINES, ignore_errors=True)
        os.makedirs(protect.BASELINES, exist_ok=True)
        try:
            os.remove(protect.DIRTY_FILE)
        except Exception:
            pass
        st = protect.load_state()
        st.update({"frozen": False, "baseline": "", "baseline_time": "", "dirty_trusted": False})
        st.pop("initializing", None)
        protect.save_state(st)
        if os.path.exists(protect.SKIP_MARKER):
            os.remove(protect.SKIP_MARKER)
        wp = start_watcher()
        d = protect._read_dirty() or {}
        ok(d.get("ready") is True and d.get("overflow") is False,
           "无还原点时守护从头记录（不置溢出）", "overflow=%s" % d.get("overflow"))
        orig_ensure = protect.ensure_initial_baseline_async
        calls = []
        protect.ensure_initial_baseline_async = lambda force=False: (calls.append(True) or (True, "mock"))
        t0 = time.time()
        okf, msg = protect.set_frozen(True)
        dt = time.time() - t0
        st = protect.load_state()
        ok(okf is True and dt < 5 and st.get("frozen") is True and st.get("initializing") is True,
           "首次冻结秒级返回并置后台建立中", "%.2fs" % dt)
        ok(protect.active_baseline() is None, "此时还没有完整还原点（不会误用未完成的目录）")
        ok(len(calls) == 1 and os.path.exists(protect.SKIP_MARKER),
           "启动了后台建立初始还原点并写跳过标记")
        # 模拟后台建立期间系统又装的软件（应被脏集合记下，不能丢）
        w("/etc/newapp.conf", "installed-while-initializing\n")
        time.sleep(1.2)
        protect.boot_restore()      # 模拟重启（skip 标记消费）
        # 模拟 systemd 启动 __initbase（独立进程，不继承本进程 nice）
        code = ("import sys; sys.path.insert(0, %r); import protect; "
                "print(protect.initial_baseline_worker(print))" % CLI)
        rc = subprocess.run([sys.executable, "-c", code], env=dict(os.environ),
                            capture_output=True, text=True, timeout=120)
        protect.ensure_initial_baseline_async = orig_ensure
        nb = protect.active_baseline()
        st = protect.load_state()
        ok(rc.returncode == 0 and bool(nb) and os.path.isdir(nb),
           "后台 worker 建立初始还原点完成", (rc.stdout or "").strip().splitlines()[-1:] or rc.stderr[-120:])
        ok(st.get("baseline") == nb and st.get("initializing") is False,
           "state.baseline 指向新还原点且 initializing 清除")
        ok(not os.path.exists(os.path.join(protect.BASELINES, ".init")), "临时目录已转正（无 .init 残留）")
        ok(base_rd(nb, "/etc/newapp.conf") == "installed-while-initializing\n"
           or protect.dirty_state()[1] is False, "建立期间的新文件要么进基线、要么留在脏集合")
        time.sleep(1.0)
        ok(protect.dirty_state()[1] is False, "初始还原点建立后脏集合可用（后续冻结不再全盘）")
        w("/etc/newapp.conf", "changed-after-init\n")
        time.sleep(1.3)
        t0 = time.time()
        okf2, msg2 = protect.set_frozen(True)
        dt2 = time.time() - t0
        ok(okf2 is True and "增量合并" in msg2 and dt2 < 8,
           "初始还原点完成后再次冻结走增量（秒级）", "%s %.2fs" % (msg2[:32], dt2))
        ok(base_rd(nb, "/etc/newapp.conf") == "changed-after-init\n", "增量合并内容正确")

        print("== 8. 有还原点但脏集合不可信（升级后首次冻结）：冻结也秒回 + 后台同步 ==")
        stop_watcher(wp, signal.SIGTERM)
        try:
            os.remove(protect.DIRTY_FILE)
        except Exception:
            pass
        st = protect.load_state()
        st.update({"frozen": False, "dirty_trusted": False})
        st.pop("pending_merge", None)
        st.pop("initializing", None)
        protect.save_state(st)
        if os.path.exists(protect.SKIP_MARKER):
            os.remove(protect.SKIP_MARKER)
        w("/etc/pending.conf", "after-upgrade-change\n")
        orig_ensure = protect.ensure_initial_baseline_async
        ens_calls = []
        protect.ensure_initial_baseline_async = (
            lambda force=False: (ens_calls.append(bool(force)) or (True, "mock")))
        t0 = time.time()
        okf, msg = protect.set_frozen(True)
        dt = time.time() - t0
        ok(okf is True and dt < 5 and "后台同步" in msg,
           "脏集合不可信时冻结也秒回（不再同步等几分钟全盘 rsync）",
           "%.2fs %s" % (dt, msg[:34]))
        st = protect.load_state()
        ok(st.get("frozen") is True and st.get("pending_merge") is True and len(ens_calls) == 1,
           "置 pending_merge 并启动后台同步任务")
        ok(protect.active_baseline() == nb and os.path.exists(protect.SKIP_MARKER),
           "不改用新目录，写一次性跳过标记")
        ok(not os.path.exists(os.path.join(nb, "etc/pending.conf")),
           "冻结返回时基线还没同步（真正的工作在后台）")
        protect.boot_restore()          # 模拟重启：消费跳过标记并续后台任务
        code = ("import sys; sys.path.insert(0, %r); import protect; "
                "print(protect.baseline_job_worker(print))" % CLI)
        rc = subprocess.run([sys.executable, "-c", code], env=dict(os.environ),
                            capture_output=True, text=True, timeout=120)
        protect.ensure_initial_baseline_async = orig_ensure
        out = rc.stdout or ""
        ok(rc.returncode == 0 and "同步完成" in out,
           "后台任务把当前系统同步进还原点", (out.strip().splitlines() or [""])[-1][:46])
        st = protect.load_state()
        ok(st.get("pending_merge") is False and st.get("dirty_trusted") is True,
           "同步完成后清 pending_merge 并标记脏集合可信")
        ok(base_rd(nb, "/etc/pending.conf") == "after-upgrade-change\n",
           "还原点内容已更新为冻结时刻的系统")
        ok(protect.active_baseline() == nb, "活动还原点仍是同一目录（就地合并）")
    finally:
        for p in procs:
            if p.poll() is None:
                try:
                    p.kill()
                except Exception:
                    pass
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
