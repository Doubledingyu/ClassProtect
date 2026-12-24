#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""系统盘 + /home 保护、只排除大数据盘、还原点放数据盘 自检（3.1.82，真实 rsync + inotify）

现场问题：系统盘 100G 原来只用 11.4G，装了冻结后涨到 63G —— 还原点把独立数据盘
（/data，含 41G 的 Win11 虚拟机磁盘）也复制进了 /var/.labprotect（系统盘）。

覆盖：
  1. 默认保护 系统盘 + /home（用户桌面/配置必须还原）+ /root，独立挂载的 /boot 也保护；
     只排除大数据盘（/data、/srv 等，虚拟机磁盘所在）；
  2. 数据盘不复制进还原点；还原时数据盘既不回滚也不删除（虚拟机磁盘保留）；
  3. 还原点目录自动放到数据盘（/var/.labprotect/baselines → 数据盘符号链接），
     系统盘不再增长；数据盘未挂载时不会往空挂载点写，退回本地目录；
  4. dirtywatch 不监听数据盘（数据盘写入不产生脏记录）；
  5. protect_all_mounts=true 可恢复“连数据盘一起保护”的旧行为；
  6. reset_baselines 后自动迁到数据盘。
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
    tmp = tempfile.mkdtemp(prefix="lp_store_test_")
    froot = os.path.join(tmp, "root")
    state = os.path.join(tmp, "state")
    datadisk = os.path.join(tmp, "datadisk")
    conf = os.path.join(tmp, "labprotect.conf")
    exclf = os.path.join(tmp, "labprotect.exclude")
    mounts1 = os.path.join(tmp, "mounts1")
    mounts2 = os.path.join(tmp, "mounts2")
    os.makedirs(datadisk, exist_ok=True)
    with open(conf, "w", encoding="utf-8") as f:
        json.dump({"server": "http://127.0.0.1:8600", "exclude": []}, f)
    with open(exclf, "w", encoding="utf-8") as f:
        f.write("# empty\n")
    with open(mounts1, "w", encoding="utf-8") as f:
        f.write(
            "/dev/sda2 / ext4 rw,relatime 0 0\n"
            "/dev/sda1 /boot/efi vfat rw 0 0\n"
            "/dev/sdb1 /data ext4 rw 0 0\n"
            "/dev/sdb2 /home ext4 rw 0 0\n"
            "/dev/sdc1 /srv ext4 rw 0 0\n"
            "tmpfs /run tmpfs rw 0 0\n"
            "proc /proc proc rw 0 0\n")
    with open(mounts2, "w", encoding="utf-8") as f:
        f.write("/dev/sda2 / ext4 rw 0 0\n/dev/sda1 /boot/efi vfat rw 0 0\n")
    os.environ["LABPROTECT_STATE_DIR"] = state
    os.environ["LABPROTECT_ROOT"] = froot
    os.environ["LABPROTECT_CONF"] = conf
    os.environ["LABPROTECT_EXCLUDE_FILE"] = exclf
    os.environ["LABPROTECT_MOUNTS_FILE"] = mounts1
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

    watcher = None
    try:
        w("/etc/a.conf", "a-v1\n")
        w("/usr/share/app.txt", "app\n")
        w("/boot/vmlinuz-test", "kernel\n")
        w("/root/self.txt", "root-note\n")
        w("/data/.ecoengine/vm/win11_arm.vdi", "VDI-DATA-1\n")
        w("/home/u/doc.txt", "DOC-1\n")
        w("/srv/notes.txt", "SRV-1\n")

        print("== 1. 默认只保护系统盘（数据盘挂载点被排除，/boot 仍保护） ==")
        ok(protect.other_mounts() == ["/data", "/srv"],
           "只识别大数据盘挂载点（/home、/boot 属于保护范围）", protect.other_mounts())
        ce = protect.current_excludes()
        ok("/data" in ce and "/srv" in ce and "/home" not in ce and "/boot" not in ce,
           "current_excludes 追加数据盘；/home、/boot 不在排除", ce[-4:])
        ok(protect.is_excluded("/data/.ecoengine/vm/win11_arm.vdi"), "数据盘上的虚拟机磁盘被排除")
        ok(not protect.is_excluded("/home/u/doc.txt"), "独立挂载的 /home 照常保护（桌面要还原）")
        ok(protect.is_excluded("/home/u/.cache/x"), "/home 下的缓存仍按基础排除项排除")
        ok(not protect.is_excluded("/etc/a.conf"), "系统盘普通文件不在排除")
        ok(not protect.is_excluded("/boot/vmlinuz-test"), "独立挂载的 /boot 照常保护")
        ok(protect.is_excluded("/boot/efi/EFI/BOOT"), "/boot/efi 仍按基础排除项排除")

        print("== 2. 还原点自动放到数据盘（系统盘不增长） ==")
        target = protect.prepare_baselines_store(mount=datadisk)
        ok(os.path.islink(protect.BASELINES)
           and os.path.realpath(protect.BASELINES) == os.path.join(datadisk, ".labprotect-baselines"),
           "baselines 变成指向数据盘的符号链接", target)
        ok(protect.make_baseline(progress_cb=lambda *a, **k: None) is True, "建立还原点成功")
        b = protect.active_baseline()
        real_b = os.path.realpath(b)
        ok(real_b.startswith(os.path.join(datadisk, ".labprotect-baselines")),
           "还原点实际落在数据盘（系统盘 /var/.labprotect 只有链接）", os.path.basename(real_b))
        ok(os.path.exists(os.path.join(b, "etc/a.conf"))
           and os.path.exists(os.path.join(b, "usr/share/app.txt"))
           and os.path.exists(os.path.join(b, "boot/vmlinuz-test"))
           and os.path.exists(os.path.join(b, "home/u/doc.txt")),
           "系统盘文件 / 独立 /boot / 用户目录 /home 都进入还原点")
        ok(not os.path.exists(os.path.join(b, "data"))
           and not os.path.exists(os.path.join(b, "srv")),
           "大数据盘（/data、/srv）不再复制进还原点（省掉 41G 虚拟机磁盘）")

        print("== 3. 还原只恢复系统盘；数据盘既不回滚也不删除 ==")
        w("/etc/a.conf", "a-HACKED\n")
        w("/data/.ecoengine/vm/win11_arm.vdi", "VDI-DATA-2\n")
        w("/data/.ecoengine/vm/new_disk.vdi", "NEW-VDI\n")
        w("/home/u/doc.txt", "DOC-2-changed-longer\n")
        w("/srv/notes.txt", "SRV-2\n")
        st = protect.load_state()
        st["frozen"] = True
        st["dirty_trusted"] = False
        protect.save_state(st)
        if os.path.exists(protect.SKIP_MARKER):
            os.remove(protect.SKIP_MARKER)
        r, msg = protect.shutdown_restore()
        ok(r is True and "全盘还原" in msg, "关机全盘还原兜底", msg[:36])
        ok(rd("/etc/a.conf") == "a-v1\n", "系统盘文件被还原")
        ok(rd("/boot/vmlinuz-test") == "kernel\n", "独立 /boot 文件被还原")
        ok(rd("/data/.ecoengine/vm/win11_arm.vdi") == "VDI-DATA-2\n"
           and os.path.exists(absf("/data/.ecoengine/vm/new_disk.vdi")),
           "数据盘虚拟机磁盘不回滚、不删除")
        ok(rd("/home/u/doc.txt") == "DOC-1\n",
           "用户目录 /home 被还原（桌面/文档恢复到冻结时刻）")
        ok(rd("/srv/notes.txt") == "SRV-2\n", "/srv 大数据盘内容保持不变")
        ok(os.path.isdir(os.path.realpath(protect.BASELINES))
           and os.path.isdir(os.path.join(os.path.realpath(protect.BASELINES),
                                          os.path.basename(b))),
           "还原后还原点仍在数据盘（不受还原影响）")

        print("== 4. dirtywatch 不监听数据盘 ==")
        env = dict(os.environ)
        watcher = subprocess.Popen(
            [sys.executable, os.path.join(CLI, "dirtywatch.py"),
             "--root", froot, "--state-dir", state],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            time.sleep(0.1)
            d = protect._read_dirty() or {}
            if d.get("ready"):
                break
        # 清一下之前全盘还原期间的脏记录（按 gen 重置并等守护同步）
        w("/etc/a.conf", "a-dirty\n")
        w("/data/.ecoengine/vm/win11_arm.vdi", "VDI-DIRTY\n")
        w("/home/u/doc.txt", "DOC-DIRTY\n")
        time.sleep(1.5)
        paths = (protect._read_dirty() or {}).get("paths") or []
        ok("/etc/a.conf" in paths, "系统盘改动进入脏集合")
        ok("/home/u/doc.txt" in paths, "用户目录 /home 改动进入脏集合（要被还原）")
        ok(not any(p.startswith("/data") or p.startswith("/srv") for p in paths),
           "大数据盘改动不进入脏集合（不追踪虚拟机磁盘）", [p for p in paths if p.startswith("/")][:6])
        watcher.send_signal(signal.SIGTERM)
        watcher.wait(timeout=6)
        watcher = None

        print("== 5. protect_all_mounts=true 恢复旧行为（连数据盘一起保护） ==")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump({"protect_all_mounts": True}, f)
        time.sleep(0.1)
        ok(not protect.is_excluded("/data/.ecoengine/vm/win11_arm.vdi")
           and not protect.is_excluded("/srv/notes.txt"),
           "开启 protect_all_mounts 后数据盘不再被排除")
        ok("/data" not in protect.current_excludes(), "current_excludes 不再追加数据盘")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump({"server": "http://127.0.0.1:8600", "exclude": []}, f)
        time.sleep(0.1)
        ok(protect.is_excluded("/data/.ecoengine/vm/win11_arm.vdi"),
           "改回默认后恢复只保护系统盘")

        print("== 6. reset 后自动迁回数据盘；数据盘未挂载时退回本地目录 ==")
        r, msg = protect.reset_baselines()
        ok(r is True and os.path.islink(protect.BASELINES)
           and os.path.realpath(protect.BASELINES)
           == os.path.join(datadisk, ".labprotect-baselines"),
           "reset_baselines 清空后仍使用数据盘目录")
        ok(os.listdir(os.path.realpath(protect.BASELINES)) == [], "数据盘上的还原点已清空")
        # 模拟数据盘未挂载：mount 列表里没有 /data、/home、/srv，且 STORE_MOUNT 清空
        real_store = os.path.realpath(protect.BASELINES)
        shutil.move(real_store, real_store + "-offline")
        os.environ["LABPROTECT_MOUNTS_FILE"] = mounts2
        os.environ.pop("LABPROTECT_STORE_MOUNT", None)
        protect._MOUNTS_CACHE["key"] = None
        protect._MOUNTS_CACHE["t"] = 0.0
        got = protect.prepare_baselines_store()
        ok(not os.path.islink(protect.BASELINES) and os.path.isdir(protect.BASELINES),
           "数据盘未挂载时：不往空挂载点写，退回本地真实目录", got)
    finally:
        if watcher is not None and watcher.poll() is None:
            try:
                watcher.kill()
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
