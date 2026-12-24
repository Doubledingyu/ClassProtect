#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""磁盘空间不足 / 排除超大目录 自检（3.1.80，真实 rsync）

现场问题：学生机装了 Win11 ARM 虚拟机（/data/.ecoengine/vm/*.vdi 几十 GB），
冻结时把 vdi 也复制进还原点 → 根分区写满（No space left on device），
还原点写到一半坏掉。

覆盖：
  1. /etc/labprotect.conf 的 exclude 与 /etc/labprotect.exclude 生效（动态生效）；
  2. 排除的目录不进还原点；还原/全盘还原时也不还原、不删除它（虚拟机磁盘保留）；
  3. 写入还原点前做空间预检：空间不够直接失败并报“磁盘空间不足”，不建半截还原点；
  4. 后台同步（pending_merge）空间不足失败：保留 pending_merge、不污染旧还原点，
     且之后开机/自动任务不会反复重试拖慢开机；
  5. reset_baselines 清空还原点、解除冻结、释放空间。
"""
import json
import os
import shutil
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
    tmp = tempfile.mkdtemp(prefix="lp_space_test_")
    froot = os.path.join(tmp, "root")
    state = os.path.join(tmp, "state")
    conf = os.path.join(tmp, "labprotect.conf")
    exclf = os.path.join(tmp, "labprotect.exclude")
    with open(conf, "w", encoding="utf-8") as f:
        json.dump({"server": "http://127.0.0.1:8600", "exclude": ["/data/.ecoengine/vm"]}, f)
    with open(exclf, "w", encoding="utf-8") as f:
        f.write("# 不还原的大目录\n/bigdir\n")
    os.environ["LABPROTECT_STATE_DIR"] = state
    os.environ["LABPROTECT_ROOT"] = froot
    os.environ["LABPROTECT_CONF"] = conf
    os.environ["LABPROTECT_EXCLUDE_FILE"] = exclf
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

    try:
        w("/etc/a.conf", "a-v1\n")
        w("/home/u/x.txt", "u\n")
        w("/data/.ecoengine/vm/win11_arm.vdi", "VDI-DATA-1\n")
        w("/bigdir/b.bin", "BIG-DATA\n")

        print("== 1. 排除配置生效（conf.json + labprotect.exclude） ==")
        ok(protect.is_excluded("/data/.ecoengine/vm/win11_arm.vdi"),
           "conf 里 exclude 的目录被排除")
        ok(protect.is_excluded("/bigdir/b.bin"), "labprotect.exclude 里的目录被排除")
        ok(not protect.is_excluded("/data/.ecoengine/vm2/x"),
           "同前缀但不是该目录的路径不误排")
        ok(not protect.is_excluded("/etc/a.conf"), "普通系统文件不排除")
        ok("/data/.ecoengine/vm" in protect.current_excludes(), "current_excludes 合并了配置")
        with open(exclf, "a", encoding="utf-8") as f:
            f.write("/opt/extra_big\n")
        time.sleep(0.05)
        ok(protect.is_excluded("/opt/extra_big/f"), "修改 exclude 文件后动态生效（无需重启）")

        print("== 2. 排除目录不进还原点；还原时也不动它（vdi 保留） ==")
        ok(protect.make_baseline(progress_cb=lambda *a, **k: None) is True, "建立还原点成功")
        b = protect.active_baseline()
        ok(os.path.exists(os.path.join(b, "etc/a.conf")), "普通文件进入还原点")
        ok(not os.path.exists(os.path.join(b, "data/.ecoengine/vm")),
           "虚拟机磁盘目录（几十 GB）不复制进还原点（省空间）")
        ok(not os.path.exists(os.path.join(b, "bigdir")), "exclude 文件里的目录不复制")
        ok(not os.path.exists(os.path.join(b, "opt/extra_big")), "动态追加的 exclude 也生效")
        # 模拟冻结后改动 + 脏集合不可信 → 关机全盘还原
        w("/etc/a.conf", "a-HACKED\n")
        w("/data/.ecoengine/vm/win11_arm.vdi", "VDI-DATA-2\n")
        w("/data/.ecoengine/vm/new_disk.qcow2", "NEW\n")
        w("/bigdir/b.bin", "BIG-DATA-2\n")
        st = protect.load_state()
        st["frozen"] = True
        st["dirty_trusted"] = False
        protect.save_state(st)
        if os.path.exists(protect.SKIP_MARKER):
            os.remove(protect.SKIP_MARKER)
        r, msg = protect.shutdown_restore()
        ok(r is True and "全盘还原" in msg, "脏集合不可信 → 全盘还原兜底", msg[:40])
        ok(rd("/etc/a.conf") == "a-v1\n", "普通系统文件被还原回基线")
        ok(rd("/data/.ecoengine/vm/win11_arm.vdi") == "VDI-DATA-2\n"
           and os.path.exists(absf("/data/.ecoengine/vm/new_disk.qcow2")),
           "排除的虚拟机磁盘既不回滚也不被删除（rsync --exclude 保护）")
        ok(rd("/bigdir/b.bin") == "BIG-DATA-2\n", "exclude 文件里的目录也不动")

        print("== 3. 写还原点前空间预检：不够直接报错，不写半截 ==")
        orig_free = protect._free_bytes
        protect._free_bytes = lambda: 100 * 1024 ** 2     # 模拟只剩 100MB
        before = set(os.listdir(protect.BASELINES))
        w("/etc/a.conf", "a-v2\n")
        bok = protect.make_baseline(progress_cb=lambda *a, **k: None)
        ok(bok is False and "磁盘空间不足" in str(protect.LAST_ERROR),
           "空间不足时新建还原点直接失败并说明原因", str(protect.LAST_ERROR)[:44])
        ok(set(os.listdir(protect.BASELINES)) == before, "失败时不留下半截还原点目录")
        # 增量合并回退全盘时同样检查安全垫
        st = protect.load_state()
        st["dirty_trusted"] = False
        protect.save_state(st)
        r, m = protect.set_frozen(True)      # INITBASE_DISABLE=1 → 后台起不来 → 同步回退
        ok(r is False and "磁盘空间不足" in m,
           "同步合并空间不足也直接失败（不会写到一半满盘）", m[:44])
        protect._free_bytes = orig_free

        print("== 4. 后台同步空间不足：保留 pending_merge、不污染旧还原点、不反复重试 ==")
        w("/etc/a.conf", "a-v3-longer-content\n")
        ok(protect.make_baseline(progress_cb=lambda *a, **k: None) is True, "重建还原点")
        b2 = protect.active_baseline()
        w("/etc/a.conf", "a-v4-unmerged-even-longer\n")
        st = protect.load_state()
        st["frozen"] = True
        st["pending_merge"] = True
        st["dirty_trusted"] = False
        protect.save_state(st)
        code = ("import sys; sys.path.insert(0, %r); import protect\n"
                "protect._free_bytes = lambda: 10 * 1024 ** 2\n"
                "print(protect.baseline_job_worker(print))\n" % CLI)
        rc = subprocess.run([sys.executable, "-c", code], env=dict(os.environ),
                            capture_output=True, text=True, timeout=120)
        out = (rc.stdout or "") + (rc.stderr or "")
        ok(rc.returncode == 0 and "磁盘空间不足" in out,
           "后台同步先做空间预检并报磁盘空间不足", out.strip().splitlines()[-1][:46] if out.strip() else "")
        st = protect.load_state()
        ok(st.get("pending_merge") is True and "磁盘空间不足" in str(st.get("init_error", "")),
           "pending_merge 保留（清理空间后可续）且记录空间错误")
        with open(os.path.join(b2, "etc/a.conf"), encoding="utf-8") as f:
            bcontent = f.read()
        ok(bcontent == "a-v3-longer-content\n", "空间不足时旧还原点内容未被写半截/未污染", repr(bcontent))
        ok(protect.ensure_initial_baseline_async(force=False)[0] is False,
           "空间不足失败后自动任务不再反复重试（不拖慢开机）")
        ok("后台初始化已禁用" in protect.ensure_initial_baseline_async(force=True)[1],
           "用户主动冻结(force)仍会尝试后台任务（清理空间后可恢复）")

        print("== 5. reset_baselines 清空还原点、解除冻结、释放空间 ==")
        r, msg = protect.reset_baselines()
        st = protect.load_state()
        left = os.listdir(protect.BASELINES) if os.path.isdir(protect.BASELINES) else []
        ok(r is True and "已清空" in msg, "清空还原点成功", msg[:36])
        ok(left == [], "baselines 目录已清空（空间释放）", left)
        ok(st.get("frozen") is False and not st.get("baseline")
           and not st.get("pending_merge") and not st.get("initializing")
           and st.get("dirty_trusted") is False, "state 复位：解除冻结、清 pending/initializing",
           {k: st.get(k) for k in ("frozen", "baseline", "pending_merge", "initializing")})
        ok((protect._read_dirty() or {}).get("paths") == [], "脏集合清空")
        ok(not os.path.exists(protect.SKIP_MARKER), "跳过标记清除")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
