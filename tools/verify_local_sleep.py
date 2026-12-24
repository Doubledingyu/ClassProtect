#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.85 自检：管理端/学生端互斥 + 休眠不判离线 + 键鼠控制只由教师当前发起。

覆盖：
  A. 服务端本机互斥：/api/enqueue、/api/input_push、/api/wake 都过滤管理端本机 token；
     心跳响应带 local 标记并拒绝下发本机指令；混合选择时只发给真正学生机；
  B. 休眠/离线：心跳 sleeping=true → 列表 state=sleeping（不显示离线，online=0）、
     /api/offline（关机）→ offline；清理离线记录不删休眠机器；
  C. 键鼠控制新鲜度：超过 60 秒的禁用键鼠/键鼠同步/锁屏指令自动作废，不补执行；
     教师刚发起的正常下发；心跳响应带 created_at；
  D. 客户端：休眠钩子 notify_power_event 写/清标记并发心跳；notify_offline 报离线；
     enable_wake_sources 打开 USB 键鼠 wakeup 并设置网卡 WoL；本机模式拒绝锁定键鼠、
     拒绝执行指令、不回放键鼠；过期锁定指令在客户端也拒绝执行；
  E. 安装脚本：systemd 休眠钩子、__sleep.py、__shutdown.py 通知离线、postrm 清理。
"""
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, os.path.join(ROOT, "tools"))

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
    import verify_all_funcs as vaf
    vaf.WORK = tempfile.mkdtemp(prefix="lp_localsleep_")
    vaf.PROCS = []
    port, dport = 18820, 18821
    for pt in (port, dport):
        if not vaf.port_free(pt):
            print("端口 %d 被占用" % pt)
            return 2
    srv, c, data, w = vaf.start_server("srv", port, dport, no_local_guard=False)
    vaf.PROCS.append(srv)
    vaf.CUR_DATA = data
    vaf.login(c, data)
    dbp = os.path.join(data, "manager.db")

    def q(sql, args=()):
        conn = sqlite3.connect(dbp, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]
        finally:
            conn.close()

    def ex(sql, args=()):
        conn = sqlite3.connect(dbp, timeout=5)
        try:
            conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()

    def machine(tok):
        st, rows, _ = c.admin("GET", "/api/machines")
        for r in (rows or []):
            if r.get("token") == tok:
                return r
        return {}

    try:
        try:
            lan_ip = socket.gethostbyname_ex(socket.gethostname())[2][0]
        except Exception:
            lan_ip = "127.0.0.1"
        tk_local = vaf.register_virtual(c, "TEACHER-PC", "机房1", lan_ip, c.secret)
        tk_remote = vaf.register_virtual(c, "STU-01", "机房1", "10.99.77.5", c.secret)
        ex("UPDATE machines SET mac=? WHERE token=?", ("AA:BB:CC:DD:EE:01", tk_remote))

        print("== A. 管理端本机与学生端互斥 ==")
        ml, mr = machine(tk_local), machine(tk_remote)
        ok(ml.get("local") == 1 and mr.get("local") == 0,
           "机器列表区分管理端本机 local=1 / 学生机 local=0")
        ok(ml.get("state") == "online" and ml.get("sleeping") == 0,
           "正常在线机器 state=online")

        st, d, _ = c.admin("POST", "/api/enqueue",
                           {"tokens": [tk_local], "action": "input_block", "payload": {}})
        ok(st == 409 and d.get("ok") is False and "互斥" in str(d.get("error", "")),
           "只选管理端本机：拒绝下发控制指令（禁用键鼠不会锁死教师机）", d.get("error"))
        ok(len(q("SELECT 1 FROM commands WHERE token=?", (tk_local,))) == 0,
           "被拒绝的本机指令没有写入命令队列")

        st, d, _ = c.admin("POST", "/api/enqueue",
                           {"tokens": [tk_local, tk_remote], "action": "input_block",
                            "payload": {}})
        ok(st == 200 and d.get("ok") and len(d.get("ids") or []) == 1
           and d.get("skipped_local") == 1,
           "混合勾选：只下发真正学生机，忽略管理端本机",
           "ids=%s skipped=%s" % (d.get("ids"), d.get("skipped_local")))
        rows = q("SELECT token FROM commands WHERE action='input_block'")
        ok(len(rows) == 1 and rows[0]["token"] == tk_remote,
           "命令队列里只有学生机 token")
        ex("DELETE FROM commands WHERE token=?", (tk_remote,))

        st, d, _ = c.admin("POST", "/api/input_push",
                           {"tokens": [tk_local, tk_remote],
                            "events": [{"t": "move", "x": 10, "y": 20}]})
        ok(st == 200 and d.get("ok") and d.get("streams") == 1
           and d.get("skipped_local") == 1,
           "键鼠同步事件：跳过管理端本机、只推给学生机", d)
        st, dl, _ = c.call("GET", "/api/input_poll?token=" + tk_local + "&since=0")
        st, dr, _ = c.call("GET", "/api/input_poll?token=" + tk_remote + "&since=0")
        ok(not (dl.get("events") or []) and len(dr.get("events") or []) == 1,
           "本机流里没有事件（不会在教师机自己回放键鼠）")
        st, d, _ = c.admin("POST", "/api/input_push",
                           {"tokens": [tk_local],
                            "events": [{"t": "move", "x": 1, "y": 1}]})
        ok(d.get("ok") and d.get("streams") == 0 and d.get("skipped_local") == 1,
           "只推管理端本机：直接忽略不报错（键鼠同步窗口可正常使用）", d)

        st, d, _ = c.admin("POST", "/api/wake", {"tokens": [tk_local]})
        ok(st == 409 and "互斥" in str(d.get("error", "")),
           "远程开机也排除管理端本机", d.get("error"))
        st, d, _ = c.admin("POST", "/api/wake", {"tokens": [tk_remote]})
        ok(st == 200 and d.get("ok") and d.get("sent") == 1,
           "学生机远程唤醒正常发送魔术包", d)

        # 本机心跳：返回 local=true、不下发任何指令
        ex("INSERT INTO commands(token,action,payload,created_at) VALUES(?,?,?,?)",
           (tk_local, "input_block", "{}", time.time()))
        st, hb, _ = c.call("POST", "/api/heartbeat", {"token": tk_local})
        ok(hb.get("local") is True and hb.get("commands") == [],
           "管理端本机心跳标记 local=true 且不下发控制指令", hb.get("local"))
        r = q("SELECT status,result FROM commands WHERE token=? ORDER BY id DESC LIMIT 1",
              (tk_local,))
        ok(r and r[0]["status"] == "failed" and "互斥" in r[0]["result"],
           "本机遗留的旧指令被标记失败（不会锁键鼠）", r)
        st, hbr, _ = c.call("POST", "/api/heartbeat", {"token": tk_remote})
        ok(hbr.get("local") is False, "普通学生机心跳 local=false")

        print("== B. 休眠不算离线，只有真正关机才离线，休眠机器可唤醒 ==")
        st, d, _ = c.call("POST", "/api/heartbeat",
                          {"token": tk_remote, "sleeping": True})
        ok(st == 200 and d.get("ok") and d.get("sleeping") is True,
           "客户端上报休眠：心跳响应 sleeping=true")
        m = machine(tk_remote)
        ok(m.get("state") == "sleeping" and m.get("sleeping") == 1 and m.get("online") == 0,
           "机器列表：休眠中 state=sleeping（不显示离线）", m.get("state"))
        # 休眠超过 20 秒（last_seen 变旧）仍不是离线
        ex("UPDATE machines SET last_seen=? WHERE token=?", (time.time() - 3600, tk_remote))
        m = machine(tk_remote)
        ok(m.get("sleeping") == 1 and m.get("state") == "sleeping",
           "休眠超过 20 秒/一小时仍标记休眠中而不是离线")
        st, d, _ = c.admin("POST", "/api/machine_del", {"tokens": [tk_remote]})
        ok(d.get("deleted") == 0 and machine(tk_remote).get("token") == tk_remote,
           "清理离线记录不会删掉休眠中的机器")
        st, d, _ = c.admin("POST", "/api/wake", {"tokens": [tk_remote]})
        ok(st == 200 and d.get("ok") and d.get("sent") == 1,
           "休眠中的机器可以用远程开机（WoL）唤醒", d.get("sent"))
        st, d, _ = c.call("POST", "/api/heartbeat",
                          {"token": tk_remote, "sleeping": False})
        m = machine(tk_remote)
        ok(m.get("state") == "online" and m.get("sleeping") == 0 and m.get("online") == 1,
           "恢复后心跳 sleeping=false：立刻回到在线")
        st, d, _ = c.call("POST", "/api/offline", {"token": tk_remote})
        ok(st == 200 and d.get("ok"), "/api/offline 关机通知接口可用")
        m = machine(tk_remote)
        ok(m.get("state") == "offline" and m.get("online") == 0 and m.get("sleeping") == 0,
           "正常关机后才显示离线")
        st, d, _ = c.call("POST", "/api/heartbeat", {"token": tk_remote})
        ok(machine(tk_remote).get("state") == "online", "机器重新上线后恢复在线")

        print("== C. 键鼠控制只由教师当前发起：过期锁定指令作废 ==")
        now = time.time()
        ids = {}
        for name, act, pl, ts in (
                ("old_block", "input_block", "{}", now - 120),
                ("fresh_block", "input_block", "{}", now - 5),
                ("old_sync_on", "sync_mode", '{"on": true}', now - 120),
                ("old_sync_off", "sync_mode", '{"on": false}', now - 120),
                ("old_lock", "lock_screen", "{}", now - 300),
                ("fresh_sync", "sync_mode", '{"on": true}', now - 2)):
            cur = sqlite3.connect(dbp).execute(
                "INSERT INTO commands(token,action,payload,created_at) VALUES(?,?,?,?)",
                (tk_remote, act, pl, ts))
            ids[name] = cur.lastrowid
            cur.connection.commit()
            cur.connection.close()
        st, hb, _ = c.call("POST", "/api/heartbeat", {"token": tk_remote})
        got = {x["id"]: x for x in (hb.get("commands") or [])}
        ok(ids["old_block"] not in got and ids["old_sync_on"] not in got
           and ids["old_lock"] not in got,
           "超过 60 秒的禁用键鼠/进入键鼠同步/锁屏指令不下发（休眠重启后不会自动锁键鼠）")
        ok(ids["old_sync_off"] in got,
           "过期的“退出键鼠同步”解锁指令仍下发（不会让学生机一直锁着键鼠）")
        ok(ids["fresh_block"] in got and ids["fresh_sync"] in got,
           "教师刚刚发起的锁定指令正常下发")
        ok(all(("created_at" in x) for x in got.values()),
           "下发的指令带 created_at（客户端可二次判断新鲜度）")
        q_old = q("SELECT status,result FROM commands WHERE id=?", (ids["old_block"],))
        ok(q_old and q_old[0]["status"] == "failed" and "过期" in q_old[0]["result"],
           "过期锁定指令标记为失败（不会补执行）", q_old)
        ex("DELETE FROM commands WHERE token=?", (tk_remote,))

        print("== D. 客户端：休眠/离线通知、唤醒源、本机互斥、过期拒绝 ==")
        tmp = tempfile.mkdtemp(prefix="lp_cli85_")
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
            "LABPROTECT_SLEEP_FLAG": os.path.join(tmp, "run", "sleeping"),
            "NO_PROXY": "*", "no_proxy": "*",
        })
        with open(os.environ["LABPROTECT_TOKEN_FILE"], "w") as f:
            f.write("tok85")
        with open(os.environ["LABPROTECT_CONF"], "w") as f:
            json.dump({"server": "http://127.0.0.1:1", "room": "测试", "secret": "s"}, f)
        with open(os.environ["LABPROTECT_MOUNTS_FILE"], "w") as f:
            f.write("/dev/root / ext4 rw 0 0\n")
        os.makedirs(os.environ["LABPROTECT_ROOT"], exist_ok=True)
        sys.path.insert(0, BUILD_CLI)
        import agent
        agent.SLEEP_FLAG_FILE = os.environ["LABPROTECT_SLEEP_FLAG"]

        sent = []
        orig_post = agent.signed_post
        agent.signed_post = lambda server, token, path, obj, timeout=5: (
            sent.append((path, dict(obj))), type("R", (), {"status_code": 200})())[1]
        r, msg = agent.notify_power_event("pre", "suspend")
        ok(r is True and os.path.exists(agent.SLEEP_FLAG_FILE),
           "休眠前钩子写入休眠标记")
        ok(sent and sent[-1][0] == "/api/heartbeat" and sent[-1][1].get("sleeping") is True,
           "休眠前上报 sleeping=true 心跳（管理端显示休眠中）", sent[-1][1] if sent else None)
        r, msg = agent.notify_power_event("post", "suspend")
        ok(r is True and not os.path.exists(agent.SLEEP_FLAG_FILE)
           and sent[-1][0] == "/api/heartbeat" and sent[-1][1].get("sleeping") is False,
           "恢复后立即上报 sleeping=false 心跳（马上回到在线）")
        sent.clear()
        ok(agent.notify_offline("http://127.0.0.1:1", "tok85") is True
           and sent and sent[-1][0] == "/api/offline" and sent[-1][1].get("token") == "tok85",
           "关机通知调用 /api/offline（只有关机才离线）")

        # 唤醒源：fake sysfs
        fs = os.path.join(tmp, "fakeroot")
        # 真实 sysfs 是符号链接到 devices 树：键鼠 -> 父 HUB -> 根 HUB
        dev_tree = os.path.join(fs, "sys", "devices", "usb1", "1-1", "1-1.2")
        for rel, name, wake in (
                ("1-1.2.3", "HUAWEI USB Optical Mouse", "disabled"),
                ("1-1.2.4", "HUAWEI USB Wired Keyboard", "disabled"),
                ("1-1.2/other", "USB2.0 HUB Port", "disabled"),
                ("1-1/root", "USB2.0 HUB", "disabled"),
                ("usb1", "xHCI Host Controller", "disabled")):
            dd = (os.path.join(dev_tree, os.path.basename(rel))
                  if "/" in rel else
                  (os.path.join(dev_tree, rel) if rel.startswith("1-1.")
                   else os.path.join(fs, "sys", "devices", "usb1" if rel == "usb1"
                                     else rel.split("/")[0])))
            os.makedirs(os.path.join(dd, "power"), exist_ok=True)
            with open(os.path.join(dd, "product"), "w") as f:
                f.write(name)
            with open(os.path.join(dd, "power", "wakeup"), "w") as f:
                f.write(wake)
        # 父 HUB（1-1.2）与根 HUB（usb1）也有 wakeup
        hub = os.path.join(dev_tree, "power")
        os.makedirs(hub, exist_ok=True)
        with open(os.path.join(hub, "wakeup"), "w") as f:
            f.write("disabled")
        # bus/usb/devices 下建符号链接（与真实 sysfs 一致）
        bl = os.path.join(fs, "sys", "bus", "usb", "devices")
        os.makedirs(bl, exist_ok=True)
        links = {
            "1-1.2.3": os.path.join(dev_tree, "1-1.2.3"),
            "1-1.2.4": os.path.join(dev_tree, "1-1.2.4"),
            "1-1.2": dev_tree,
            "1-1": os.path.join(fs, "sys", "devices", "usb1", "1-1"),
            "usb1": os.path.join(fs, "sys", "devices", "usb1"),
            "9-9": os.path.join(dev_tree, "other"),
        }
        for name, tgt in links.items():
            lp = os.path.join(bl, name)
            if not os.path.exists(lp):
                try:
                    os.symlink(tgt, lp)
                except Exception:
                    pass
        os.environ["LABPROTECT_SYSFS_ROOT"] = fs
        rf = os.path.join(tmp, "route")
        with open(rf, "w") as f:
            f.write("Iface\tDestination\tGateway\tFlags\n"
                    "enx0\t00000000\t0101A8C0\t0003\n"
                    "enx0\t0001A8C0\t00000000\t0001\n")
        os.environ["LABPROTECT_NET_ROUTE_FILE"] = rf
        os.environ["LABPROTECT_ETHTOOL"] = "/usr/sbin/ethtool"
        runs = []
        orig_run = agent.subprocess.run
        agent.subprocess.run = lambda *a, **k: (runs.append(a[0]),
                                               type("R", (), {"returncode": 0})())[1]
        changed = agent.enable_wake_sources()
        def wake_of(dev):
            return open(os.path.join(fs, "sys/bus/usb/devices", dev,
                                     "power", "wakeup")).read().strip()
        ok(wake_of("1-1.2.3") == "enabled" and wake_of("1-1.2.4") == "enabled",
           "USB 鼠标/键盘 wakeup 设为 enabled（动鼠标/键盘即可唤醒休眠）", changed)
        ok(wake_of("1-1.2") == "enabled" and wake_of("usb1") == "enabled",
           "父 HUB / 根 HUB 的 wakeup 也一起打开（否则鼠标唤醒信号到不了系统）")
        ok(wake_of("9-9") == "disabled", "非键鼠路径上的设备不改动")
        ok(any("wol" in r and "g" in r for r in runs),
           "对默认路由网卡执行 ethtool wol g（休眠也能被网络唤醒）", runs)
        agent.subprocess.run = orig_run
        os.environ.pop("LABPROTECT_SYSFS_ROOT", None)
        os.environ.pop("LABPROTECT_NET_ROUTE_FILE", None)

        # 本机互斥：拒绝锁定键鼠 / 拒绝执行指令
        agent._LOCAL_MODE[0] = True
        ok(agent.input_control(True)[0] is False
           and "互斥" in agent.input_control(True)[1],
           "管理端本机模式下禁止锁定键鼠（input_control 拒绝）")
        r, m2 = agent.sync_mode(True)
        ok(r is False and "互斥" in m2, "管理端本机模式下禁止进入键鼠同步锁定")
        reps = []
        ic_calls = []
        orig_report = agent.report
        orig_ic = agent.input_control
        agent.report = lambda server, token, cid, stt, res: reps.append((cid, stt, res))
        agent.input_control = lambda b: (ic_calls.append(bool(b)), (True, "ok"))[1]
        agent.execute("http://127.0.0.1:1", "tok85",
                      {"id": 9001, "action": "input_block", "payload": {}})
        ok(reps and reps[-1][1] == "failed" and "互斥" in reps[-1][2] and not ic_calls,
           "管理端本机模式忽略学生端控制指令（不会锁死教师机）", reps[-1] if reps else None)
        agent._LOCAL_MODE[0] = False
        reps.clear()
        # 过期锁定指令：客户端二次拒绝
        agent.execute("http://127.0.0.1:1", "tok85",
                      {"id": 9002, "action": "input_block", "payload": {},
                       "created_at": time.time() - 600})
        ok(reps and reps[-1][1] == "failed" and "过期" in reps[-1][2] and not ic_calls,
           "客户端拒绝过期补发的禁用键鼠指令（非教师当前发起）")
        reps.clear()
        agent.execute("http://127.0.0.1:1", "tok85",
                      {"id": 9003, "action": "input_block", "payload": {},
                       "created_at": time.time() - 2})
        ok(ic_calls == [True] and reps and reps[-1][1] == "done",
           "教师当前发起的禁用键鼠指令正常执行")
        agent.input_control = orig_ic
        agent.report = orig_report
        agent.signed_post = orig_post

        print("== E. 安装/卸载脚本检查 ==")
        s_post = open(os.path.join(ROOT, "build", "client", "DEBIAN", "postinst"),
                      encoding="utf-8").read()
        s_rm = open(os.path.join(ROOT, "build", "client", "DEBIAN", "postrm"),
                    encoding="utf-8").read()
        s_agent = open(os.path.join(BUILD_CLI, "agent.py"), encoding="utf-8").read()
        ok("/usr/lib/systemd/system-sleep/labprotect-sleep" in s_post
           and "/opt/labprotect/__sleep.py" in s_post
           and "notify_power_event" in s_post,
           "postinst 安装 systemd 休眠钩子与 __sleep.py")
        ok("from agent import notify_offline" in s_post and "notify_offline()" in s_post,
           "__shutdown.py 关机前通知管理端离线")
        ok("labprotect-sleep" in s_rm and "__sleep.py" in s_rm,
           "postrm 卸载时清理休眠钩子")
        ok("is_local_mode()" in s_agent and "stop_studentbar" in s_agent
           and '"sleeping": sleeping_flag()' in s_agent,
           "客户端主循环带休眠标记、本机模式收起学生端功能")
        ok("def enable_wake_sources" in s_agent and "def notify_power_event" in s_agent
           and "def notify_offline" in s_agent,
           "客户端提供休眠/离线/唤醒源处理函数")

        shutil.rmtree(tmp, ignore_errors=True)
    finally:
        vaf.cleanup()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
