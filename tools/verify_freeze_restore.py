#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""冻结→删桌面→重启→恢复 全流程自检（3.1.82，真实 rsync + 真实 inotify 守护）

现场问题：3.1.81 为了省空间把独立挂载的 /home 也排除了，而学生桌面在 /home/<用户>/Desktop
→ 冻结后删桌面文件、重启不恢复（“冻结没起作用”）。

覆盖：
  1. 首次冻结（无基线）→ 后台建立初始还原点：先备份 /home /root /etc，再补全系统盘；
     基线包含用户桌面文件，不包含大数据盘 /data（虚拟机磁盘）；
  2. 冻结后删桌面文件、改系统配置、新增文件 → 关机/重启快速还原：
     被删桌面文件恢复、新增文件清除、系统配置恢复；/data 虚拟机磁盘保持不动；
  3. 旧版（3.1.81）范围还原点（不含 /home）：升级后全盘还原临时排除 /home，
     绝不会把 /home 里现有文件删掉；
  4. 旧范围还原点自动后台迁移：按新范围重同步（补 /home、删旧 /data 副本），
     完成后标记 scope，之后冻结/还原恢复秒级快速路径。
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
    tmp = tempfile.mkdtemp(prefix="lp_fr_test_")
    froot = os.path.join(tmp, "root")
    state = os.path.join(tmp, "state")
    datadisk = os.path.join(tmp, "datadisk")
    conf = os.path.join(tmp, "labprotect.conf")
    exclf = os.path.join(tmp, "labprotect.exclude")
    mounts = os.path.join(tmp, "mounts")
    os.makedirs(datadisk, exist_ok=True)
    with open(conf, "w", encoding="utf-8") as f:
        json.dump({"server": "http://127.0.0.1:8600", "exclude": []}, f)
    with open(exclf, "w", encoding="utf-8") as f:
        f.write("# empty\n")
    with open(mounts, "w", encoding="utf-8") as f:
        f.write("/dev/sda2 / ext4 rw 0 0\n"
                "/dev/sda1 /boot/efi vfat rw 0 0\n"
                "/dev/sdb1 /data ext4 rw 0 0\n"
                "/dev/sdb2 /home ext4 rw 0 0\n")
    os.environ["LABPROTECT_STATE_DIR"] = state
    os.environ["LABPROTECT_ROOT"] = froot
    os.environ["LABPROTECT_CONF"] = conf
    os.environ["LABPROTECT_EXCLUDE_FILE"] = exclf
    os.environ["LABPROTECT_MOUNTS_FILE"] = mounts
    os.environ["LABPROTECT_STORE_MOUNT"] = datadisk
    os.environ["LABPROTECT_INITBASE_DISABLE"] = "1"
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

    def run_worker(entry):
        code = ("import sys; sys.path.insert(0, %r); import protect; "
                "print(protect.%s(print))" % (CLI, entry))
        return subprocess.run([sys.executable, "-c", code], env=dict(os.environ),
                              capture_output=True, text=True, timeout=120)

    def worker_entry_for_job():
        return run_worker("baseline_job_worker")

    watcher = None
    try:
        w("/etc/os-release", "NAME=Kylin-V1\n")
        w("/home/u/Desktop/作业.txt", "homework-v1\n")
        w("/home/u/Desktop/keep.txt", "keep-me\n")
        w("/usr/bin/demo-app", "binary-v1\n")
        w("/root/note.txt", "root-note\n")
        w("/data/.ecoengine/vm/win11.vdi", "VDI-DATA-1\n")

        orig_ensure = protect.ensure_initial_baseline_async
        ensure_calls = []
        protect.ensure_initial_baseline_async = (
            lambda force=False: (ensure_calls.append(bool(force)) or (True, "mock")))

        env = dict(os.environ)
        watcher = subprocess.Popen(
            [sys.executable, os.path.join(CLI, "dirtywatch.py"),
             "--root", froot, "--state-dir", state],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            time.sleep(0.1)
            d = protect._read_dirty() or {}
            if d.get("ready") and int(d.get("pid", 0)) == watcher.pid:
                break

        print("== 1. 首次冻结（无基线）：秒回 + 后台建立还原点（含 /home，不含 /data） ==")
        t0 = time.time()
        okf, msg = protect.set_frozen(True)
        ok(okf is True and time.time() - t0 < 5 and "后台建立" in msg,
           "首次冻结秒级返回并提示后台建立还原点", msg[:36])
        st = protect.load_state()
        ok(st.get("frozen") is True and st.get("initializing") is True
           and len(ensure_calls) == 1, "frozen + initializing，已发起后台任务")
        protect.boot_restore()          # 模拟冻结后的自动重启开机（消费跳过标记）
        rc = run_worker("initial_baseline_worker")
        out = (rc.stdout or "") + (rc.stderr or "")
        b = protect.active_baseline()
        st = protect.load_state()
        ok(rc.returncode == 0 and b and st.get("initializing") is False,
           "后台初始还原点建立完成", (rc.stdout or "").strip().splitlines()[-1][:40])
        ok(protect._active_scope_ok() is True, "还原点标记为新范围 sys+home")
        ok(os.path.exists(os.path.join(b, "home/u/Desktop/作业.txt"))
           and os.path.exists(os.path.join(b, "etc/os-release"))
           and os.path.exists(os.path.join(b, "usr/bin/demo-app")),
           "还原点包含桌面文件 / 系统配置 / 系统程序（先备份 /home 再补系统盘）")
        ok(not os.path.exists(os.path.join(b, "data")),
           "大数据盘 /data（虚拟机磁盘）不进还原点")

        print("== 2. 冻结后删桌面文件 + 改配置 + 新增文件 → 重启恢复 ==")
        os.remove(absf("/home/u/Desktop/作业.txt"))
        w("/home/u/Desktop/new_file.txt", "new-after-freeze\n")
        w("/etc/os-release", "NAME=Kylin-HACKED-LONGER\n")
        w("/usr/bin/demo-app", "binary-HACKED-LONGER\n")
        w("/data/.ecoengine/vm/win11.vdi", "VDI-DATA-2-CHANGED\n")
        time.sleep(1.6)
        paths = (protect._read_dirty() or {}).get("paths") or []
        ok("/home/u/Desktop/作业.txt" in paths, "桌面删除事件进入脏集合")
        ok("/home/u/Desktop/new_file.txt" in paths, "桌面新增文件进入脏集合")
        ok("/etc/os-release" in paths, "系统配置修改进入脏集合")
        ok(not any(p.startswith("/data") for p in paths), "数据盘 /data 改动不追踪")
        t0 = time.time()
        rok, rmsg = protect.shutdown_restore()
        ok(rok is True and "快速还原" in rmsg and time.time() - t0 < 8,
           "重启触发关机快速还原（秒级）", rmsg[:44])
        ok(rd("/home/u/Desktop/作业.txt") == "homework-v1\n",
           "被删的桌面文件恢复了（冻结前的原内容）")
        ok(not os.path.exists(absf("/home/u/Desktop/new_file.txt")),
           "冻结后新增的桌面文件被清除")
        ok(rd("/etc/os-release") == "NAME=Kylin-V1\n" and rd("/usr/bin/demo-app") == "binary-v1\n",
           "系统配置/程序恢复到冻结时刻")
        ok(rd("/data/.ecoengine/vm/win11.vdi") == "VDI-DATA-2-CHANGED\n",
           "/data 虚拟机磁盘保持原样（不还原、不删除）")
        protect.boot_restore()          # 模拟再次开机（消费跳过标记）
        ok(protect.dirty_state() == ([], False), "还原后脏集合清空且可信")

        print("== 3. 旧版（3.1.81）范围还原点：还原时绝不删 /home、自动后台迁移 ==")
        st = protect.load_state()
        st.pop("baseline_scopes", None)     # 模拟 3.1.81 建立的旧还原点（没有新范围标记）
        protect.save_state(st)
        shutil.rmtree(os.path.join(b, "home"))   # 旧还原点里没有 /home 内容
        w("/home/u/Desktop/old_user_file.txt", "KEEP-ALL-USER-DATA\n")
        w("/etc/os-release", "NAME=Kylin-OLD-SCOPE-HACKED\n")
        if os.path.exists(protect.SKIP_MARKER):
            os.remove(protect.SKIP_MARKER)
        ok(protect._active_scope_ok() is False, "旧范围还原点被识别出来")
        ok(protect.dirty_state() == (None, True), "旧范围还原点不走脏集合小修（强制全盘修正）")
        rok, rmsg = protect.shutdown_restore()
        ok(rok is True and "全盘还原" in rmsg, "旧范围还原点还原走全盘兜底", rmsg[:40])
        ok(rd("/home/u/Desktop/old_user_file.txt") == "KEEP-ALL-USER-DATA\n",
           "旧还原点缺 /home 时全盘还原不会删除 /home 现有文件（临时排除保护）")
        ok(rd("/etc/os-release") == "NAME=Kylin-V1\n", "旧范围还原点的系统盘文件正常还原")
        # 旧范围自动迁移（后台按新规则重同步：补 /home、删除旧 /data 副本）
        os.makedirs(os.path.join(b, "data/.ecoengine/vm"), exist_ok=True)
        with open(os.path.join(b, "data/.ecoengine/vm/win11.vdi"), "w") as f:
            f.write("OLD-DATA-COPY\n")
        protect.boot_restore()          # 开机（消费关机写的跳过标记，pending_merge 拉起后台）
        st = protect.load_state()
        ensure_calls.clear()
        migrated = protect.ensure_scope_upgrade_async()
        st = protect.load_state()
        ok(migrated is True and st.get("pending_merge") is True and len(ensure_calls) == 1,
           "旧范围还原点自动置 pending_merge 并发起后台重同步")
        rc = worker_entry_for_job()
        out = (rc.stdout or "") + (rc.stderr or "")
        st = protect.load_state()
        ok(rc.returncode == 0 and "同步完成" in out and st.get("pending_merge") is False,
           "后台重同步完成并清 pending_merge", (rc.stdout or "").strip().splitlines()[-1][:40])
        ok(protect._active_scope_ok() is True, "重同步后还原点升级为新范围")
        ok(os.path.exists(os.path.join(b, "home/u/Desktop/old_user_file.txt")),
           "新范围还原点补上了 /home 内容")
        ok(not os.path.exists(os.path.join(b, "data")),
           "旧还原点里的 /data 副本被清理（释放上百 GB 空间）")
        protect.ensure_initial_baseline_async = orig_ensure

        print("== 4. 迁移完成后：冻结→删桌面→重启 恢复走秒级快速路径 ==")
        time.sleep(1.0)
        os.remove(absf("/home/u/Desktop/old_user_file.txt"))
        w("/home/u/Desktop/after_migrate.txt", "x\n")
        time.sleep(1.6)
        rok, rmsg = protect.shutdown_restore()
        ok(rok is True and "快速还原" in rmsg, "迁移后恢复走快速还原", rmsg[:40])
        ok(rd("/home/u/Desktop/old_user_file.txt") == "KEEP-ALL-USER-DATA\n",
           "再次删桌面文件重启仍能恢复")
    finally:
        if watcher is not None and watcher.poll() is None:
            try:
                watcher.send_signal(signal.SIGTERM)
                watcher.wait(timeout=6)
            except Exception:
                try:
                    watcher.kill()
                except Exception:
                    pass
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
