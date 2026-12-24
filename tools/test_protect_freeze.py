#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""冻结/还原逻辑自检（不碰真实 /var/.labprotect，不执行真实 rsync；3.1.77 版）

验证：
  1. 全新机器第一次冻结：秒级返回（不做同步整机 rsync），置 frozen/initializing，
     写一次性跳过标记，后台建立初始还原点；
  2. 已有还原点时冻结：只把当前状态增量/全量合并进活动还原点（不新建整棵目录树）；
     脏集合可信时走 --files-from 增量（秒级）；不可信时回退全盘 rsync；
  3. 首次冻结后开机（有跳过标记）不还原；还原点还没建完时也不阻塞、继续后台建立；
  4. 平时冻结：关机时还原（脏集合可信→快速还原；不可信→全盘），下次开机跳过；
  5. 异常断电（没跑关机还原）时开机仍全盘兜底还原；
  6. restore_now 只还原一次并重启；
  7. 显式“新建还原点”（make_baseline）支持多点还原：第二次用 --link-dest 复用旧点；
  8. 合并失败时冻结返回失败、不切换冻结状态；
  9. 客户端启动时自动解除遗留的键鼠锁定（保持原测试）。
"""
import json
import os
import shutil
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


class _R(object):
    def __init__(self, rc=0, out="", err=""):
        self.returncode = rc
        self.stdout = out
        self.stderr = err


def main():
    tmp = tempfile.mkdtemp(prefix="lp_freeze_test_")
    froot = os.path.join(tmp, "root")
    state_dir = os.path.join(tmp, "state")
    os.makedirs(os.path.join(froot, "etc"), exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)
    with open(os.path.join(froot, "etc", "a.conf"), "w") as f:
        f.write("hello\n")
    os.environ["LABPROTECT_STATE_DIR"] = state_dir
    os.environ["LABPROTECT_ROOT"] = froot
    os.environ["LABPROTECT_INITBASE_DISABLE"] = "1"
    sys.path.insert(0, CLI)
    import protect

    calls = []
    state = {"rc": 0, "rc_inc": 0, "init": []}

    def fake_run(cmd):
        calls.append(cmd)
        if cmd.startswith("rsync"):
            toks = cmd.split()
            if any(t.startswith("--files-from=") for t in toks):
                return _R(state["rc_inc"], "", "fake inc fail" if state["rc_inc"] else "")
            last = toks[-1].strip("'").rstrip("/") or "/"
            if last == protect.ROOT.rstrip("/"):
                return _R(state["rc"], "", "fake restore fail" if state["rc"] else "")
            if last == protect.ROOT.rstrip("/") + "/" + last:
                pass
            dest = last
            if "/baselines/" in dest or dest.endswith("baselines"):
                try:
                    os.makedirs(dest, exist_ok=True)
                except Exception:
                    pass
                return _R(state["rc"], "", "fake snapshot fail" if state["rc"] else "")
            return _R(0, "", "")
        if cmd.startswith("du "):
            return _R(0, "10M\n", "")
        return _R(0, "", "")

    protect.run = fake_run

    def fake_ensure(force=False):
        state["init"].append(bool(force))
        return True, "mock"

    protect.ensure_initial_baseline_async = fake_ensure

    root_dir = protect.ROOT.rstrip("/")

    def inc_calls():
        return [c for c in calls if c.startswith("rsync") and "--files-from=" in c]

    def restore_calls():
        return [c for c in calls
                if c.startswith("rsync") and "--files-from=" not in c
                and (c.split()[-1].strip("'").rstrip("/") or "/") == root_dir]

    def base_calls():
        return [c for c in calls
                if c.startswith("rsync") and "--files-from=" not in c
                and "/baselines/" in c]

    def set_dirty_json(paths, ready=True, overflow=False, gen=1):
        os.makedirs(state_dir, exist_ok=True)
        with open(protect.DIRTY_FILE, "w") as f:
            json.dump({"gen": gen, "paths": list(paths), "overflow": overflow,
                       "ready": ready, "pid": 0, "clean": True, "ts": 0}, f)

    print("== 1. 全新机器首次冻结：秒级返回，后台建立初始还原点 ==")
    r, msg = protect.set_frozen(True)
    st = protect.load_state()
    ok(r is True and st.get("frozen") is True and st.get("initializing") is True,
       "首次冻结成功且标记后台建立中", msg[:40])
    ok(len(restore_calls()) == 0 and len(base_calls()) == 0 and len(inc_calls()) == 0,
       "首次冻结同步阶段不做任何整机 rsync（秒级）")
    ok(len(state["init"]) == 1 and state["init"][-1] is True,
       "发起了后台建立初始还原点")
    ok(os.path.exists(protect.SKIP_MARKER), "冻结后写入一次性跳过标记")

    print("== 2. 首次冻结后开机：跳过还原；还原点还在后台建时继续后台建立 ==")
    n0 = len(calls)
    protect.boot_restore()
    ok(not os.path.exists(protect.SKIP_MARKER), "跳过标记被消费")
    ok(len(state["init"]) == 2, "initializing 状态开机后继续拉起后台建立")
    ok(len(restore_calls()) == 0, "有跳过标记时不做整盘还原")
    # 模拟“首次冻结后异常断电直接开机”：无标记、无还原点 → 不还原、继续后台建立
    os.makedirs(protect.STATE_DIR, exist_ok=True)
    protect.boot_restore()
    ok(len(restore_calls()) == 0, "还原点尚未就绪时开机不做无意义的 rsync")
    ok(len(state["init"]) == 3, "继续后台建立初始还原点")

    print("== 3. 有还原点但脏集合不可信：冻结秒回，后台同步还原点（不再卡几分钟） ==")
    protect.set_frozen(False)
    base1 = os.path.join(protect.BASELINES, "20260101-000001")
    os.makedirs(os.path.join(base1, "etc"), exist_ok=True)
    with open(os.path.join(base1, "etc", "a.conf"), "w") as f:
        f.write("hello\n")
    st = protect.load_state()
    st["baseline"] = base1
    st["baseline_time"] = "20260101-000001"
    st["dirty_trusted"] = False
    st["frozen"] = False
    st.pop("initializing", None)
    st.pop("pending_merge", None)
    protect.save_state(st)
    set_dirty_json(["/etc/a.conf"], ready=False)
    n_init, n_base, n_inc, n_rest = (len(state["init"]), len(base_calls()),
                                     len(inc_calls()), len(restore_calls()))
    t0 = time.time()
    r, msg = protect.set_frozen(True)
    ok(r is True and "后台同步" in msg, "冻结秒级返回并提示后台同步还原点", msg[:40])
    ok(len(base_calls()) == n_base and len(inc_calls()) == n_inc
       and len(restore_calls()) == n_rest,
       "冻结操作本身不做任何同步 rsync（不会再等 3~5 分钟）")
    ok(len(state["init"]) == n_init + 1, "已发起后台同步任务")
    st = protect.load_state()
    ok(st.get("frozen") is True and st.get("pending_merge") is True
       and not st.get("initializing"), "state：frozen + pending_merge")
    ok(os.path.exists(protect.SKIP_MARKER), "冻结后写入跳过标记")
    ok(st.get("dirty_trusted") is False and len(os.listdir(protect.BASELINES)) == 1,
       "脏集合待后台同步完成后再置可信，不新建还原点目录")

    print("== 3b. 后台任务起不来时，回退同步全盘合并（保证冻结仍生效） ==")
    protect.set_frozen(False)
    st = protect.load_state()
    st.update({"frozen": False, "dirty_trusted": False})
    st.pop("pending_merge", None)
    protect.save_state(st)
    if os.path.exists(protect.SKIP_MARKER):
        os.remove(protect.SKIP_MARKER)
    real_ensure = protect.ensure_initial_baseline_async
    protect.ensure_initial_baseline_async = lambda force=False: (False, "后台不可用")
    n_base = len(base_calls())
    r, msg = protect.set_frozen(True)
    protect.ensure_initial_baseline_async = real_ensure
    st = protect.load_state()
    ok(r is True and "全量同步" in msg, "后台不可用时冻结回退同步全盘合并", msg[:40])
    ok(len(base_calls()) == n_base + 1 and os.path.basename(base1) in base_calls()[-1]
       and "--link-dest" not in base_calls()[-1],
       "合并进活动还原点（不新建目录树、不加 --link-dest）")
    ok(st.get("frozen") is True and not st.get("pending_merge")
       and not st.get("initializing"), "回退成功后清 pending_merge")
    ok(st.get("dirty_trusted") is True and (protect._read_dirty() or {}).get("paths") == [],
       "同步合并后脏集合被清空且标记可信")

    print("== 3c. 后台同步未完成时：关机/开机不还原（不丢冻结时刻），一键还原清掉任务 ==")
    protect.set_frozen(False)
    st = protect.load_state()
    st.update({"frozen": True, "pending_merge": True})
    st.pop("initializing", None)
    protect.save_state(st)
    if os.path.exists(protect.SKIP_MARKER):
        os.remove(protect.SKIP_MARKER)
    n_rest, n_inc = len(restore_calls()), len(inc_calls())
    r, msg = protect.shutdown_restore()
    ok(r is True and "尚未完成" in msg, "pending_merge 时关机跳过还原并保留后台同步", msg[:30])
    ok(len(restore_calls()) == n_rest and len(inc_calls()) == n_inc,
       "跳过时不做任何 rsync（关机快）")
    st = protect.load_state()
    ok(os.path.exists(protect.SKIP_MARKER) and st.get("pending_merge") is True,
       "写跳过标记且 pending_merge 保留")
    n_init = len(state["init"])
    protect.boot_restore()            # 有跳过标记开机：消费标记并续后台任务
    ok(len(state["init"]) == n_init + 1 and not os.path.exists(protect.SKIP_MARKER),
       "开机继续拉起后台同步任务并消费跳过标记")
    # 同步还没做完又断电开机（无跳过标记）：不还原回旧基线，续后台任务
    st = protect.load_state()
    st["pending_merge"] = True
    protect.save_state(st)
    if os.path.exists(protect.SKIP_MARKER):
        os.remove(protect.SKIP_MARKER)
    n_rest, n_init = len(restore_calls()), len(state["init"])
    protect.boot_restore()
    ok(len(restore_calls()) == n_rest,
       "同步未完成又断电开机：不还原回旧基线（不丢冻结状态）")
    ok(len(state["init"]) == n_init + 1, "继续拉起后台同步任务")
    # 一键还原：结束后台任务并清 pending_merge
    st = protect.load_state()
    st["pending_merge"] = True
    st["dirty_trusted"] = False
    protect.save_state(st)
    r, msg = protect.restore_now()
    st = protect.load_state()
    ok(r is True and not st.get("pending_merge") and not st.get("initializing"),
       "一键还原清掉 pending_merge/initializing", msg[:30])

    print("== 4. 脏集合可信时冻结：只增量合并变化文件（秒级） ==")
    protect.boot_restore()            # 消费掉上一步的跳过标记
    protect.set_frozen(False)
    set_dirty_json(["/etc/a.conf"], ready=True, overflow=False)
    st = protect.load_state()
    st["dirty_trusted"] = True
    protect.save_state(st)
    n_inc, n_base = len(inc_calls()), len(base_calls())
    r, msg = protect.set_frozen(True)
    ok(r is True and "增量合并" in msg, "冻结走增量合并", msg[:40])
    ok(len(inc_calls()) == n_inc + 1 and len(base_calls()) == n_base,
       "只调用一次 --files-from rsync，不做全盘合并")
    ok("--from0" in inc_calls()[-1], "增量使用 NUL 分隔路径清单（安全处理特殊字符）")
    ok(protect.load_state().get("frozen") is True and os.path.exists(protect.SKIP_MARKER),
       "增量合并后冻结生效并写跳过标记")

    print("== 5. 增量失败自动回退全盘（结果仍正确） ==")
    protect.boot_restore()
    protect.set_frozen(False)
    set_dirty_json(["/etc/a.conf"], ready=True, overflow=False)
    st = protect.load_state()
    st["dirty_trusted"] = True
    protect.save_state(st)
    state["rc_inc"] = 1
    n_base = len(base_calls())
    r, msg = protect.set_frozen(True)
    state["rc_inc"] = 0
    ok(r is True and "全量同步" in msg and len(base_calls()) == n_base + 1,
       "增量 rsync 失败时自动回退全盘（不会漏合并）", msg[:40])

    print("== 6. 冻结后正常开机不还原；关机还原跟脏集合走 ==")
    protect.boot_restore()            # 消费掉冻结后的 marker
    set_dirty_json([], ready=True)    # 守护运行中：空且可信
    st = protect.load_state()
    st["dirty_trusted"] = True
    protect.save_state(st)
    n_before, n_inc_before = len(restore_calls()), len(inc_calls())
    r, msg = protect.shutdown_restore()
    ok(r is True, "脏集合为空（无改动）时关机直接通过", msg[:30])
    ok(len(restore_calls()) == n_before and len(inc_calls()) == n_inc_before,
       "无变化时关机不做任何 rsync")
    ok(os.path.exists(protect.SKIP_MARKER), "关机还原后写入跳过标记")
    try:
        lr = json.load(open(protect.LAST_RESULT_FILE, encoding="utf-8"))
    except Exception:
        lr = {}
    ok(lr.get("action") == "shutdown" and lr.get("ok") is True,
       "关机还原结果写入 last_restore.json（现场可查）", lr.get("msg", "")[:30])
    r2, m2 = protect.shutdown_restore()
    ok(r2 is True and "无需还原" in m2, "已干净时再次关机不重复还原", m2)
    protect.boot_restore()
    ok(len(restore_calls()) == n_before, "关机已还原后的开机跳过 rsync（开机快）")

    print("== 6b. 脏集合可信时关机走快速还原（只恢复变化路径） ==")
    protect.set_frozen(False)
    set_dirty_json([], ready=True)
    protect.set_frozen(True)          # 重新冻结（脏集合为空）
    protect.boot_restore()            # 开机
    set_dirty_json(["/etc/a.conf"], ready=True, overflow=False)
    st = protect.load_state()
    st["dirty_trusted"] = True
    protect.save_state(st)
    os.remove(protect.SKIP_MARKER) if os.path.exists(protect.SKIP_MARKER) else None
    n_inc, n_rest = len(inc_calls()), len(restore_calls())
    r, msg = protect.shutdown_restore()
    ok(r is True and "快速还原" in msg and len(inc_calls()) == n_inc + 1
       and len(restore_calls()) == n_rest,
       "关机只对脏路径做一次 --files-from 恢复（秒级）", msg[:40])
    ok(os.path.exists(protect.SKIP_MARKER)
       and (protect._read_dirty() or {}).get("paths") == []
       and protect.load_state().get("dirty_trusted") is True,
       "快速还原后写跳过标记并清空脏集合")
    protect.boot_restore()

    print("== 7. 关机速度（冻结正常关机后开机）与未冻结开机一致 ==")
    protect.set_frozen(False)
    c0 = len(calls)
    protect.boot_restore()
    unfrozen_boot_cost = len(calls) - c0
    set_dirty_json([], ready=True)
    st = protect.load_state()
    st["dirty_trusted"] = True
    protect.save_state(st)
    protect.set_frozen(True)          # 冻结（脏集合为空）
    protect.boot_restore()            # 模拟冻结后第一次开机（消费标记）
    protect.shutdown_restore()        # 正常关机（无改动，秒过并写标记）
    c0 = len(calls)
    protect.boot_restore()
    frozen_fast_boot_cost = len(calls) - c0
    ok(unfrozen_boot_cost == 0 and frozen_fast_boot_cost == 0,
       "冻结后（正常关机）开机与未冻结开机开销完全相同：都不做整盘 rsync",
       "unfrozen=%d frozen=%d" % (unfrozen_boot_cost, frozen_fast_boot_cost))

    print("== 8. 异常断电（关机钩子没跑）：开机仍全盘兜底还原 ==")
    if os.path.exists(protect.SKIP_MARKER):
        os.remove(protect.SKIP_MARKER)
    st = protect.load_state()
    st["dirty_trusted"] = False       # 断电后脏集合不可信
    protect.save_state(st)
    n_before = len(restore_calls())
    protect.boot_restore()
    ok(len(restore_calls()) == n_before + 1, "没有跳过标记时开机全盘兜底还原一次（安全）")
    ok(not os.path.exists(os.path.join(protect.STATE_DIR, "restore_on_boot")),
       "兜底还原完成后清理 restore_on_boot 标记")
    try:
        lr = json.load(open(protect.LAST_RESULT_FILE, encoding="utf-8"))
    except Exception:
        lr = {}
    ok(lr.get("action") == "boot" and lr.get("ok") is True,
       "开机兜底还原结果落盘", lr.get("msg", "")[:30])

    print("== 9. 一键还原只还原一次 ==")
    n_before = len(restore_calls())
    r, msg = protect.restore_now()
    ok(r is True and len(restore_calls()) == n_before + 1, "restore_now 还原一次", msg[:40])
    ok(os.path.exists(protect.SKIP_MARKER), "restore_now 后写入跳过标记（重启开机不重复还原）")
    ok(any(c.strip() == "reboot" for c in calls), "restore_now 调用重启")
    n_after = len(restore_calls())
    protect.boot_restore()
    ok(len(restore_calls()) == n_after, "restore_now 重启后的开机跳过第二次还原")

    print("== 10. 显式新建还原点（多点还原）：第二次用 --link-dest 复用旧点 ==")
    protect.set_frozen(False)
    shutil.rmtree(protect.BASELINES, ignore_errors=True)
    os.makedirs(protect.BASELINES, exist_ok=True)
    st = protect.load_state()
    st["baseline"] = ""
    st["baseline_time"] = ""
    protect.save_state(st)
    old_bs = set(os.listdir(protect.BASELINES))
    ok(protect.make_baseline(progress_cb=lambda *a, **k: None) is True, "第一次新建还原点成功")
    b1 = protect.active_baseline()
    ok(len(base_calls()) > 0 and "--link-dest" not in base_calls()[-1],
       "首次新建带全量快照")
    # 让 fake_run 为 dest 建目录后 active_baseline 才能切换
    ok(protect.make_baseline(progress_cb=lambda *a, **k: None) is True, "第二次新建还原点成功")
    st = protect.load_state()
    b2 = protect.active_baseline()
    ok(b2 and b1 and os.path.abspath(b2) != os.path.abspath(b1),
       "新建了不同的还原点", (os.path.basename(b1), os.path.basename(b2)))
    ok("--link-dest=" in base_calls()[-1] and os.path.basename(b1) in base_calls()[-1],
       "第二次快照带 --link-dest 复用旧基线（多点还原省空间）")
    ok(len(set(os.listdir(protect.BASELINES))) > len(old_bs), "旧还原点仍保留")

    print("== 11. 增量与回退全盘都失败时冻结返回失败且不切换状态 ==")
    protect.set_frozen(False)
    set_dirty_json(["/etc/a.conf"], ready=True, overflow=False)
    st = protect.load_state()
    st["dirty_trusted"] = True
    st.pop("pending_merge", None)
    protect.save_state(st)
    if os.path.exists(protect.SKIP_MARKER):
        os.remove(protect.SKIP_MARKER)
    state["rc"] = 1
    state["rc_inc"] = 1
    r, msg = protect.set_frozen(True)
    state["rc"] = 0
    state["rc_inc"] = 0
    ok(r is False and protect.load_state().get("frozen") is False,
       "合并失败时冻结返回失败且不置 frozen=true", msg[:40])
    ok(not os.path.exists(protect.SKIP_MARKER), "失败时不写跳过标记")

    print("== 12. 客户端启动解除遗留键鼠锁定 ==")
    tdir = tempfile.mkdtemp(prefix="lp_agent_")
    try:
        conf = os.path.join(tdir, "conf.json")
        with open(conf, "w") as f:
            f.write('{"server": "http://127.0.0.1:1", "room": "机房1"}')
        os.environ["LABPROTECT_CONF"] = conf
        os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(tdir, "token")
        os.environ["LABPROTECT_AUTH"] = os.path.join(tdir, "auth")
        import agent
        agent.TOKEN_FILE = os.path.join(tdir, "token")
        agent.INPUT_BLOCK_FILE = os.path.join(tdir, "input_blocked")
        agent.SYNC_STATE_FILE = os.path.join(tdir, "sync_state.json")
        open(agent.INPUT_BLOCK_FILE, "w").write("{}")
        open(agent.SYNC_STATE_FILE, "w").write('{"on": true, "prev_blocked": false}')
        called = []
        agent.input_control = lambda block: (called.append(bool(block)), (True, "ok"))[1]
        agent._SYNC_ACTIVE.update({"on": True, "ts": 123.0, "prev_blocked": True})
        agent.release_stale_input_state()
        ok(called == [False], "启动时调用 input_control(False) 解除锁定", called)
        ok(not os.path.exists(agent.INPUT_BLOCK_FILE)
           and not os.path.exists(agent.SYNC_STATE_FILE),
           "遗留的 input_blocked / sync_state.json 被清理")
        ok(agent._SYNC_ACTIVE.get("on") is False, "同步状态复位")
        called.clear()
        agent.release_stale_input_state()
        ok(called == [], "没有遗留状态时不额外操作")
    finally:
        shutil.rmtree(tdir, ignore_errors=True)

    shutil.rmtree(tmp, ignore_errors=True)
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
