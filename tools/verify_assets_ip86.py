#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.86 自检：完整资产采集、IP 配置自动识别与静态递增、谨慎清理离线、统一图标。

覆盖：
  A. 服务端谨慎清理离线：all_offline 默认只删离线超过 7 天的记录；休眠/在线不删；
     指定 tokens 且 min_offline_seconds=0 仍保护休眠/在线；
  B. 资产接口接收并保存完整资产数据（>8KB 也不截断）；
  C. 客户端 collect_assets 采集系统/硬件/存储/网络/软件完整字段且耗时短；
  D. 客户端 set_ip 自动识别当前活动连接（留空/auto），DHCP/静态命令正确、参数校验；
  E. 图标统一：安装向导/配置向导/自检/卸载窗口都绑定 labprotect 图标与 app id，
     安装包携带图标，桌面入口带 StartupWMClass。
"""
import json
import os
import shutil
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
    vaf.WORK = tempfile.mkdtemp(prefix="lp_v86_")
    vaf.PROCS = []
    port, dport = 18830, 18831
    for pt in (port, dport):
        if not vaf.port_free(pt):
            print("端口 %d 被占用" % pt)
            return 2
    srv, c, data, w = vaf.start_server("srv", port, dport, no_local_guard=True)
    vaf.PROCS.append(srv)
    vaf.CUR_DATA = data
    vaf.login(c, data)
    dbp = os.path.join(data, "manager.db")

    def ex(sql, args=()):
        conn = sqlite3.connect(dbp, timeout=5)
        try:
            conn.execute(sql, args)
            conn.commit()
        finally:
            conn.close()

    def tokens():
        conn = sqlite3.connect(dbp, timeout=5)
        try:
            return {r[0] for r in conn.execute("SELECT token FROM machines").fetchall()}
        finally:
            conn.close()

    try:
        now = time.time()
        t_old = vaf.register_virtual(c, "OLD-PC", "机房1", "10.99.1.1", c.secret)
        t_old2 = vaf.register_virtual(c, "OLD2-PC", "机房1", "10.99.1.2", c.secret)
        t_rec = vaf.register_virtual(c, "RECENT-PC", "机房1", "10.99.1.3", c.secret)
        t_slp = vaf.register_virtual(c, "SLEEP-PC", "机房1", "10.99.1.4", c.secret)
        t_on = vaf.register_virtual(c, "ON-PC", "机房1", "10.99.1.5", c.secret)
        t_rec2 = vaf.register_virtual(c, "RECENT2-PC", "机房1", "10.99.1.6", c.secret)
        ex("UPDATE machines SET last_seen=? WHERE token=?", (now - 8 * 86400, t_old))
        ex("UPDATE machines SET last_seen=? WHERE token=?", (now - 9 * 86400, t_old2))
        ex("UPDATE machines SET last_seen=? WHERE token=?", (now - 3600, t_rec))
        ex("UPDATE machines SET last_seen=?, sleeping=1 WHERE token=?", (now - 8 * 86400, t_slp))
        ex("UPDATE machines SET last_seen=? WHERE token=?", (now, t_on))
        ex("UPDATE machines SET last_seen=? WHERE token=?", (now - 3600, t_rec2))

        print("== A. 谨慎清理离线记录 ==")
        st, d, _ = c.admin("POST", "/api/machine_del", {"all_offline": True})
        left = tokens()
        ok(st == 200 and d.get("deleted") == 2,
           "默认只清理离线超过 7 天的旧记录（2 台）", d)
        ok(t_old not in left and t_old2 not in left and t_rec in left
           and t_rec2 in left and t_slp in left and t_on in left,
           "近期离线/休眠/在线机器都保留（不会误删导致学生脱离管理）",
           "left=%d" % len(left))
        ok(d.get("skipped_sleeping") == 1 and d.get("skipped_recent") == 2
           and d.get("skipped_online") >= 1,
           "返回保留原因统计（休眠/近期/在线）", d)
        st, d, _ = c.admin("POST", "/api/machine_del",
                           {"tokens": [t_rec, t_slp], "min_offline_seconds": 0})
        left = tokens()
        ok(st == 200 and d.get("deleted") == 1 and t_rec not in left and t_slp in left
           and d.get("skipped_sleeping") == 1,
           "指定 tokens 清理时仍跳过休眠中的机器", d)

        print("== B. 资产接口保存完整数据 ==")
        big = {"os": "Kylin V10 SP1", "cpu": "Kirin 9000X", "detail_pad": "x" * 15000,
               "gpu": "GPU", "net": [{"name": "eth0", "ip": "10.99.1.5"}]}
        st, d, _ = c.call("POST", "/api/assets", {"token": t_on, "data": big})
        ok(st == 200 and d.get("ok"), "完整资产数据 POST 成功")
        st, rows, _ = c.admin("GET", "/api/assets")
        row = next((r for r in (rows or []) if r.get("token") == t_on), {})
        data_got = row.get("data") or {}
        ok(len(str(data_got.get("detail_pad") or "")) == 15000
           and data_got.get("gpu") == "GPU",
           "超过 8KB 的完整资产数据未被截断", len(str(data_got.get("detail_pad") or "")))

        print("== C. 客户端完整资产采集 ==")
        tmp = tempfile.mkdtemp(prefix="lp_cli86_")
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
            "NO_PROXY": "*", "no_proxy": "*",
        })
        with open(os.environ["LABPROTECT_TOKEN_FILE"], "w") as f:
            f.write("tok86")
        with open(os.environ["LABPROTECT_CONF"], "w") as f:
            json.dump({"server": "http://127.0.0.1:1", "room": "测试", "secret": "s"}, f)
        with open(os.environ["LABPROTECT_MOUNTS_FILE"], "w") as f:
            f.write("/dev/root / ext4 rw 0 0\n")
        os.makedirs(os.environ["LABPROTECT_ROOT"], exist_ok=True)
        sys.path.insert(0, BUILD_CLI)
        import agent
        t0 = time.time()
        a = agent.collect_assets()
        dt = time.time() - t0
        ok(dt < 12.0, "完整资产采集耗时合理（%.2f 秒）" % dt)
        ok(bool(a.get("os")) and bool(a.get("kernel")) and bool(a.get("arch"))
           and bool(a.get("hostname")) and bool(a.get("mac")),
           "采集系统信息（系统名/内核/架构/主机名/MAC）",
           "%s / %s" % (a.get("os"), a.get("kernel")))
        ok(bool(a.get("vendor")) or bool(a.get("product")) or bool(a.get("board")),
           "采集整机厂商/型号/主板", "%s %s" % (a.get("vendor"), a.get("product")))
        ok(bool(a.get("bios")) and a.get("boot_mode") in ("UEFI", "Legacy BIOS"),
           "采集 BIOS 版本与启动方式", "%s / %s" % (a.get("bios"), a.get("boot_mode")))
        ok(bool(a.get("cpu")) and int(a.get("cpu_cores") or 0) >= 1
           and int(a.get("cpu_threads") or 0) >= 1,
           "采集 CPU 型号/核心数/线程数",
           "%s %s核%s线程" % (a.get("cpu"), a.get("cpu_cores"), a.get("cpu_threads")))
        ok("内存" in str(a.get("mem")) and "已用" in str(a.get("mem_detail")),
           "采集内存总量与用量", "%s %s" % (a.get("mem"), a.get("mem_detail")))
        ok(isinstance(a.get("disks"), list) and bool(a.get("disks"))
           and bool(a.get("root_disk")) and bool(a.get("swap")),
           "采集磁盘列表与根分区用量/交换分区",
           "%d 块盘 / %s" % (len(a.get("disks") or []), a.get("root_disk")))
        ok(isinstance(a.get("net"), list) and bool(a.get("net"))
           and bool(a.get("default_iface")),
           "采集网卡列表（IP/MAC/速率）与默认网卡",
           "%d 张网卡 / %s" % (len(a.get("net") or []), a.get("default_iface")))
        ok(bool(a.get("gpu")) and bool(a.get("display")),
           "采集显卡与显示分辨率", "%s / %s" % (a.get("gpu"), a.get("display")))
        ok(int(a.get("packages_count") or 0) > 0 and int(a.get("apps_count") or 0) > 0
           and "个软件包" in str(a.get("packages")),
           "采集软件包数量/常用软件/桌面程序",
           "%s / %d 个桌面程序" % (a.get("packages"), a.get("apps_count") or 0))
        ok(bool(a.get("uptime")) and bool(a.get("timezone")) and bool(a.get("kernel")),
           "采集运行时间/时区等系统信息", "%s / %s" % (a.get("uptime"), a.get("timezone")))
        ok(agent._fmt_size_bytes(1024 ** 3) == "1.0GB"
           and agent._human_uptime(3661) == "1 小时 1 分钟",
           "容量/运行时间格式化正确")

        print("== D. IP 配置：自动识别连接与静态/ DHCP 命令 ==")
        cmds = []
        orig_run = agent.run
        orig_out = agent._cmd_out
        orig_dev = agent._default_route_iface
        agent._default_route_iface = lambda: "eth0"

        class _R:
            returncode = 0
            stdout = ""
            stderr = ""

        agent.run = lambda cmd: (cmds.append(cmd), _R())[1]

        def fake_out(cmd, timeout=5):
            if "nmcli" in cmd:
                return "有线连接 1:eth0:802-3-ethernet\nWired:eth1:802-3-ethernet"
            return ""
        agent._cmd_out = fake_out
        ok(agent.set_ip({"iface": "", "dhcp": True})[0] is True
           and cmds and "nmcli con mod '有线连接 1' ipv4.method auto" in cmds[-1]
           and "nmcli con up '有线连接 1'" in cmds[-1],
           "连接名留空时自动识别默认网卡对应的活动连接并启用 DHCP", cmds[-1:] )
        ok(agent.set_ip({"iface": "auto", "dhcp": False, "ip": "192.168.1.105",
                         "mask": "24", "gw": "192.168.1.1", "dns": "114.114.114.114"})[0] is True
           and "ipv4.method manual" in cmds[-1]
           and "ipv4.addresses 192.168.1.105/24" in cmds[-1]
           and "ipv4.gateway 192.168.1.1" in cmds[-1]
           and "ipv4.dns 114.114.114.114" in cmds[-1]
           and "nmcli con up '有线连接 1'" in cmds[-1],
           "静态 IP 命令完整（地址/掩码/网关/DNS/连接名）", cmds[-1])
        ok(agent.set_ip({"iface": "有线连接 1", "dhcp": False, "ip": "192.168.1.20",
                         "mask": "24"})[0] is True
           and "nmcli con mod '有线连接 1'" in cmds[-1],
           "显式填写连接名可正常配置")
        n0 = len(cmds)
        r_bad = agent.set_ip({"iface": "", "dhcp": False, "ip": "192.168.1.999",
                              "mask": "24"})
        ok(r_bad[0] is False and "非法" in r_bad[1] and len(cmds) == n0,
           "非法 IP 被拒绝且不执行命令", r_bad)
        r_mask = agent.set_ip({"iface": "", "dhcp": False, "ip": "192.168.1.2",
                               "mask": "99"})
        ok(r_mask[0] is False and "掩码" in r_mask[1],
           "非法掩码位数被拒绝", r_mask)

        class _RFail:
            returncode = 1
            stdout = ""
            stderr = "Error: unknown connection"

        agent.run = lambda cmd: _RFail()
        r_fail = agent.set_ip({"iface": "有线连接 1", "dhcp": True})
        ok(r_fail[0] is False and "配置失败" in r_fail[1],
           "nmcli 失败时回传原因", r_fail[1][:40])
        agent.run = orig_run
        agent._cmd_out = orig_out
        agent._default_route_iface = orig_dev

        print("== E. 统一窗口/安装图标 ==")
        def rd(rel):
            return open(os.path.join(ROOT, rel), encoding="utf-8").read()
        post = rd("build/client/DEBIAN/postinst")
        ok("StartupWMClass=labprotect-client-setup" in post
           and "StartupWMClass=labprotect-check" in post,
           "客户端桌面入口绑定正确的 app id（任务栏按本程序图标分组）")
        for rel, appid in (("build/client/opt/labprotect/labprotect-setup-gui.py",
                            "labprotect-client-setup"),
                           ("build/client/usr/bin/labprotect-setup-gui",
                            "labprotect-client-setup"),
                           ("build/client/opt/labprotect/labprotect-check-gui.py",
                            "labprotect-check"),
                           ("build/client/usr/bin/labprotect-check-gui",
                            "labprotect-check")):
            txt = rd(rel)
            ok("fontsetup.apply" in txt and appid in txt
               and "setDesktopFileName" in txt,
               "%s 设置统一图标与 app id" % os.path.basename(rel))
        ok("fontsetup.apply" in rd("build/client/opt/labprotect/adminverify_gui.py")
           and "def icon_path" in rd("build/client/opt/labprotect/fontsetup.py")
           and "setDesktopFileName" in rd("build/client/opt/labprotect/fontsetup.py"),
           "卸载验证窗口与公共初始化都使用 labprotect 图标")
        ins = rd("installer/install_gui.py")
        ok("def find_icon" in ins and "def register_installer_desktop" in ins
           and "labprotect-installer" in ins and "setWindowIcon" in ins,
           "安装向导设置 labprotect 图标并注册 app id（不显示 python 图标）")
        bsh = rd("build.sh")
        ok("labprotect-64.png labprotect-128.png labprotect-256.png" in bsh
           and "labprotect-${_s}.png" in bsh,
           "一键安装包 .run 携带统一图标资源")
        ok("_nmcli_active_conn" in rd("build/client/opt/labprotect/agent.py")
           and "plan_static_ips" in rd("manager/manager.py"),
           "自动识别网络连接与批量 IP 递增逻辑均已落地")

        shutil.rmtree(tmp, ignore_errors=True)
    finally:
        vaf.cleanup()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
