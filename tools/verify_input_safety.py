#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""键盘鼠标锁定安全自检（3.1.84）。

现场问题链（“这台电脑的键盘鼠标又没法正常使用了”）：
  1. 管理端下发“禁用键鼠”（evdev EVIOCGRAB 独占物理键鼠）或锁屏后，管理端被关闭/断网/换 IP，
     学生机再也收不到解除指令 → 键鼠永久锁死；
  2. 指令回报超时后服务端仍是 pending，学生机重启后心跳又拿到旧的 input_block 并再次执行，
     刚清完锁定又被锁上（“客户端一启动鼠标就动不了”）；
  3. 旧指令在管理端堆着永不失效，离线几天的机器开机就会被很早以前的锁屏/开机/禁键鼠命中；
  4. 解锁只按保存的 xinput 设备 id 去 enable，XWayland 重启后 id 变了就解不干净。

本自检覆盖修复：
  A. 管理端失联超过阈值（默认 60s）自动解除 键鼠锁定/键鼠同步/锁屏黑屏；短时失联不误触；
  B. 已执行指令结果落盘（done_cmds.json），重启后同 id 只补回报、不重复执行；
  C. 服务端超过 1 小时的 pending 指令作废；
  D. 解锁/启动时按当前 X 设备全量兜底启用；启动清理残留状态与锁屏遮罩。
"""
import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")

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
    tmp = tempfile.mkdtemp(prefix="lp_insafe_")
    state = os.path.join(tmp, "state")
    os.makedirs(state, exist_ok=True)
    os.environ.update({
        "LABPROTECT_CONF": os.path.join(tmp, "conf.json"),
        "LABPROTECT_TOKEN_FILE": os.path.join(state, "token"),
        "LABPROTECT_AUTH": os.path.join(state, "auth"),
        "LABPROTECT_STATE_DIR": os.path.join(state, "protect"),
        "LABPROTECT_ROOT": os.path.join(tmp, "root"),
        "LABPROTECT_MOUNTS_FILE": os.path.join(tmp, "mounts"),
        "LABPROTECT_INITBASE_DISABLE": "1",
        "LABPROTECT_INPUT_UNLOCK_AFTER": "60",
        "NO_PROXY": "*", "no_proxy": "*",
    })
    with open(os.environ["LABPROTECT_TOKEN_FILE"], "w") as f:
        f.write("tok123")
    with open(os.environ["LABPROTECT_CONF"], "w") as f:
        json.dump({"server": "http://127.0.0.1:1", "room": "测试", "secret": "s"}, f)
    with open(os.environ["LABPROTECT_MOUNTS_FILE"], "w") as f:
        f.write("/dev/root / ext4 rw 0 0\n")
    os.makedirs(os.environ["LABPROTECT_ROOT"], exist_ok=True)
    sys.path.insert(0, BUILD_CLI)
    import agent
    try:
        import requests as _rq  # noqa: F401
    except Exception:
        pass

    print("== 1. 管理端失联过久：自动解除键鼠锁定（防止永久锁死） ==")
    calls = []
    orig_ic = agent.input_control
    orig_sb = agent._sync_banner
    orig_lr = agent._locker_running
    orig_unlock = agent.unlock_screen
    agent.input_control = lambda b: (calls.append(bool(b)), (True, "unlocked"))[1]
    agent._sync_banner = lambda on: None
    agent._locker_running = lambda: False
    unlock_calls = []
    agent.unlock_screen = lambda: (unlock_calls.append(1), (True, "已解锁"))[1]
    with open(agent.INPUT_BLOCK_FILE, "w") as f:
        f.write('{"mode": "evdev", "xinput": ["6"]}')
    r1 = agent.disconnect_watchdog(30)
    ok(r1 is False and not calls and os.path.exists(agent.INPUT_BLOCK_FILE),
       "失联 30 秒（<60s）不解锁，避免网络短抖动误触")
    r2 = agent.disconnect_watchdog(61)
    ok(r2 is True and calls == [False], "失联超过 60 秒自动解除键鼠锁定", calls)
    ok(not os.path.exists(agent.INPUT_BLOCK_FILE),
       "解锁后删除 input_blocked 状态文件")
    # 键鼠同步状态也会被清
    with open(agent.SYNC_STATE_FILE, "w") as f:
        f.write('{"on": true, "prev_blocked": true}')
    calls.clear()
    r3 = agent.disconnect_watchdog(100)
    ok(r3 is True and calls == [False] and not os.path.exists(agent.SYNC_STATE_FILE),
       "失联时同步遗留的键鼠同步状态也一并解除")
    # 锁屏/黑屏遮罩进程
    agent._locker_running = lambda: True
    r4 = agent.disconnect_watchdog(100)
    ok(r4 is True and len(unlock_calls) == 1, "管理端失联时自动关闭残留锁屏/黑屏遮罩")
    agent._locker_running = orig_lr
    agent.unlock_screen = orig_unlock

    print("== 2. 已执行指令落盘：重启后不重放旧的“禁用键鼠/锁屏/关机” ==")
    agent._CMDS_LOCK = agent.threading.Lock()
    agent._CMDS_RUNNING.clear()
    agent._DONE_CMDS.clear()
    try:
        os.remove(agent.DONE_CMDS_FILE)
    except Exception:
        pass
    execs = []
    posts = []

    class _Resp:
        status_code = 200
        content = b"{}"
        text = "{}"

        def json(self):
            return {"ok": True}

    orig_post = agent.requests.post
    orig_sess = agent._sess
    orig_exec = agent.execute

    def fake_post(url, data=None, headers=None, timeout=None, **kw):
        try:
            d = json.loads(data.decode() if isinstance(data, bytes) else data)
        except Exception:
            d = {}
        posts.append(d)
        return _Resp()

    def fake_execute(server, token, cmd):
        execs.append(cmd["id"])
        agent.report(server, token, cmd["id"], "done", "done-%s" % cmd["id"])

    class _FakeSess:
        def post(self, *a, **kw):
            return fake_post(*a, **kw)
    agent._sess = lambda: _FakeSess()      # 3.1.104 起 agent 走 _sess().post（长连接）
    agent.requests.post = fake_post        # 兼容万一还有直接走 requests.post 的地方
    agent.execute = fake_execute

    def wait_cmds():
        for _ in range(100):
            if not agent._CMDS_RUNNING:
                break
            time.sleep(0.02)

    cmd1 = {"id": 8801, "action": "input_block", "payload": {}}
    agent.run_cmd_once("http://x", "tok", cmd1)
    wait_cmds()
    ok(execs == [8801], "首次收到指令：执行一次", execs)
    ok(os.path.exists(agent.DONE_CMDS_FILE), "执行结果已落盘（done_cmds.json）")
    ok(any(p.get("cmd_id") == 8801 and p.get("status") == "done" for p in posts),
       "执行后向管理端回报 done")
    # 模拟学生机重启：内存去重清空，从磁盘恢复
    agent._CMDS_RUNNING.clear()
    agent._DONE_CMDS.clear()
    posts.clear()
    r5 = agent.run_cmd_once("http://x", "tok", cmd1)
    time.sleep(0.05)
    ok(execs == [8801], "重启后管理端仍带下旧指令：不重复执行（不会又锁上键鼠）", execs)
    ok(r5 is False and len(posts) == 1 and posts[0].get("cmd_id") == 8801
       and posts[0].get("status") == "done",
       "重启后旧指令只补回 done 回报，让管理端收起 pending")
    cmd2 = {"id": 8802, "action": "input_unblock", "payload": {}}
    agent.run_cmd_once("http://x", "tok", cmd2)
    wait_cmds()
    ok(execs == [8801, 8802], "新指令 id 正常执行", execs)
    # 权限失败等 report 也会记录，防止失败指令被反复执行
    posts.clear()
    agent.report("http://x", "tok", 8803, "failed", "密码校验失败")
    ok(agent._load_done_cmds().get("8803", {}).get("status") == "failed",
       "失败结果同样落盘（失败指令也不重放）")

    print("== 3. 解锁/启动时兜底恢复 X 输入设备 + 清理残留锁屏 ==")
    agent.input_control = orig_ic
    agent._sync_banner = orig_sb
    cmds_run = []

    class _FR:
        returncode = 0
        stderr = ""
        stdout = (
            "⎡ Virtual core pointer id=2 [master pointer (3)]\n"
            "⎜   ↳ Virtual core XTEST pointer id=4 [slave pointer (2)]\n"
            "⎜   ↳ xwayland-pointer:11 id=6 [slave pointer (2)]\n"
            "⎣ Virtual core keyboard id=3 [master keyboard (2)]\n"
            "    ↳ Virtual core XTEST keyboard id=5 [slave keyboard (3)]\n"
            "    ↳ xwayland-keyboard:11 id=8 [slave keyboard (3)]\n")

    orig_run = agent.subprocess.run
    orig_ensure = agent.ensure_display

    def fake_run(argv, **kw):
        cmds_run.append(list(argv))
        return _FR()

    agent.subprocess.run = fake_run
    agent.ensure_display = lambda: None
    ok(agent.recover_xinput() is True, "recover_xinput 可执行")
    enables = [c[2] for c in cmds_run if len(c) >= 3 and c[1] == "enable"]
    ok(set(enables) == {"6", "8"} and "4" not in enables and "5" not in enables,
       "只启用非 XTEST 的真实从设备（6、8）", enables)

    cmds_run.clear()

    class _Lock:
        def unlock(self):
            return True, ["kbd"]

    agent._evdev_locker = lambda: _Lock()

    with open(agent.INPUT_BLOCK_FILE, "w") as f:
        json.dump({"mode": "evdev", "evdev": ["kbd"], "xinput": ["99"]}, f)
    ok(agent.input_control(False)[0] is True, "input_control(False) 解锁成功")
    enables = [c[2] for c in cmds_run if len(c) >= 3 and c[1] == "enable"]
    ok("99" in enables and "6" in enables and "8" in enables,
       "解锁时先按保存 id、再按当前设备兜底启用（XWayland id 变化也能恢复）", enables)
    ok(not os.path.exists(agent.INPUT_BLOCK_FILE), "解锁后删除状态文件")

    # 启动清理：即使状态文件存在/丢失都能恢复
    rec_calls = []
    unlock_calls2 = []
    agent.recover_xinput = lambda: (rec_calls.append(1), True)[1]
    agent.unlock_screen = lambda: (unlock_calls2.append(1), (True, "已解锁"))[1]
    agent.close_aux = lambda *a, **k: (True, "ok")
    agent._locker_running = lambda: True
    agent._sync_banner = lambda on: None
    locked_calls = []
    agent.input_control = lambda b: (locked_calls.append(bool(b)), (True, "ok"))[1]
    with open(agent.INPUT_BLOCK_FILE, "w") as f:
        f.write('{"mode": "evdev", "xinput": []}')
    with open(agent.SYNC_STATE_FILE, "w") as f:
        f.write('{"on": true}')
    agent.release_stale_input_state()
    ok(not os.path.exists(agent.INPUT_BLOCK_FILE)
       and not os.path.exists(agent.SYNC_STATE_FILE),
       "启动清理残留的 input_blocked / sync_state.json")
    ok(False in locked_calls, "启动时解除残留键鼠锁定")
    ok(rec_calls and unlock_calls2, "启动时恢复 X 输入并关闭残留锁屏/黑屏遮罩")
    rec_calls.clear()
    unlock_calls2.clear()
    agent.release_stale_input_state()
    ok(len(rec_calls) >= 1 and len(unlock_calls2) >= 1,
       "状态文件丢失时启动仍无条件兜底恢复 X 输入/锁屏遮罩")

    agent.subprocess.run = orig_run
    agent.ensure_display = orig_ensure
    agent.requests.post = orig_post
    agent._sess = orig_sess
    agent.execute = orig_exec
    agent.input_control = orig_ic
    agent._sync_banner = orig_sb
    agent._locker_running = orig_lr

    print("== 4. 代码路径检查 ==")
    src = open(os.path.join(BUILD_CLI, "agent.py"), encoding="utf-8").read()
    ok("def disconnect_watchdog" in src
       and "disconnect_watchdog(time.time() - _last_ok[0])" in src,
       "主循环心跳失败时调用失联看门狗")
    ok("DONE_CMDS_FILE" in src and "done_cmds.json" in src
       and "已执行但回报可能失败" in src,
       "已执行指令持久化去重（重启不重放）")
    ok("def recover_xinput" in src and "recover_xinput()" in src,
       "解锁/启动兜底启用全部 X 输入设备")
    srv = open(os.path.join(ROOT, "manager", "server.py"), encoding="utf-8").read()
    ok("CMD_PENDING_MAX_AGE" in srv and "已过期（离线超过 1 小时未执行）" in srv
       and "created_at < ?" in srv,
       "服务端超过 1 小时的 pending 指令过期作废")

    shutil.rmtree(tmp, ignore_errors=True)
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
