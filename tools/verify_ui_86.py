#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.86 管理端界面自检（离屏真实主窗口）：
  1. 左侧栏正在进行中的操作深色高亮 + 顶部“正在进行”提示条
     （广播/转播/锁定/黑屏/禁声/白板/键鼠同步/屏幕笔）；
  2. IP 配置：说明文字齐全、默认 DHCP、静态批量按起始 IP 递增分配不同 IP，
     不会把多台配成同一个地址；
  3. 清理离线记录：候选分类只把长期离线列为可清理，休眠/在线/近期离线不清理；
  4. 还原点 / 创建还原点 / 安装模式 都有操作说明（弹窗+按钮提示）；
  5. 资产管理详情展示完整采集项（内核/厂商/BIOS/显卡/网卡/磁盘/软件等）。
"""
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_ui86")
os.environ.setdefault("LABPROTECT_PORT", "8619")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, os.path.join(ROOT, "manager"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, BUILD_CLI)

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
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import (QMessageBox, QLabel, QPushButton, QApplication,
                                 QTableWidget)

    warns, infos, questions = [], [], []

    def _warn(*a, **k):
        warns.append(a)
        return QMessageBox.Ok

    def _info(*a, **k):
        infos.append(a)
        return QMessageBox.Ok

    def _q(*a, **k):
        questions.append(a)
        return QMessageBox.Yes

    QMessageBox.warning = staticmethod(_warn)
    QMessageBox.information = staticmethod(_info)
    QMessageBox.critical = staticmethod(_info)
    QMessageBox.question = staticmethod(_q)

    import manager as m
    import shot_ui

    shot_ui.MACHINES[:] = shot_ui.MACHINES[:6]
    for r in shot_ui.MACHINES:
        r["online"] = 1
        r["sleeping"] = 0
        r["local"] = 0
        r["state"] = "online"
    m.MainWindow.api = shot_ui.fake_api
    app = m.ManagerApp(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    calls = []

    def rec_api(self, method, path, **kw):
        if method == "post" and path.startswith("/api/enqueue"):
            calls.append(kw.get("json") or {})
        return shot_ui.fake_api(self, method, path, **kw)

    m.MainWindow.api = rec_api
    win = m.MainWindow()
    win.resize(1440, 900)
    win.show()
    for _ in range(10):
        app.processEvents()
    win.refresh()
    for _ in range(4):
        app.processEvents()
    win.confirm_dangerous = lambda *a, **k: "pw"

    def side_active(label):
        b = win._side_btns.get(label)
        return b is not None and str(b.property("active") or "0") == "1"

    print("== 1. 左侧栏进行中操作：深色高亮 + 顶部提示条 ==")
    ok(bool(win._side_btns) and "广播本机屏幕" in win._side_btns
       and "批量锁定" in win._side_btns,
       "左侧栏按钮已登记（可按操作状态高亮）", len(win._side_btns))
    ok(not win.side_active_lbl.isVisible() and not win._active_op_labels(),
       "初始没有进行中的操作，提示条隐藏")

    class _DummyBC:
        rooms = ["机房一"]
        frames = 1

        def isRunning(self):
            return True

    win._bc = _DummyBC()
    win._update_bc_badge()
    app.processEvents()
    ok(side_active("广播本机屏幕"), "广播进行中：左侧栏「广播本机屏幕」深色高亮")
    ok(win.side_active_lbl.isVisible()
       and "正在进行" in win.side_active_lbl.text()
       and "广播本机屏幕" in win.side_active_lbl.text(),
       "左侧栏顶部显示“正在进行：广播本机屏幕”深色提示",
       win.side_active_lbl.text())
    win._bc = None
    win._update_bc_badge()
    app.processEvents()
    ok(not side_active("广播本机屏幕") and not win.side_active_lbl.isVisible(),
       "停止广播后高亮与提示条自动消失")

    win._checked = {"t1"}
    win._sync_table_checks(); win._update_top_sel()
    win.lock_sel()
    app.processEvents()
    ok(side_active("批量锁定") and win._op_lock, "批量锁定进行中：按钮深色高亮")
    win.unlock_sel()
    app.processEvents()
    ok(not side_active("批量锁定") and not win._op_lock, "解除锁定后高亮消失")
    win.black_sel()
    app.processEvents()
    ok(side_active("黑屏静默"), "黑屏静默进行中：按钮深色高亮")
    win.unlock_sel(); app.processEvents()
    win.mute_sel(); app.processEvents()
    ok(side_active("禁止发声"), "禁止发声进行中：按钮深色高亮")
    win.unmute_sel(); app.processEvents()
    ok(not side_active("禁止发声"), "恢复声音后高亮消失")

    win._board_on = True; win._refresh_active_ops(); app.processEvents()
    ok(side_active("共享白板") and "共享白板" in win.side_active_lbl.text(),
       "共享白板进行中：按钮深色高亮")
    win._board_on = False; win._refresh_active_ops(); app.processEvents()

    class _DummySync:
        syncing = True
    win._sync = _DummySync(); win._refresh_active_ops(); app.processEvents()
    ok(side_active("键鼠同步"), "键鼠同步进行中：按钮深色高亮")
    win._sync.syncing = False; win._refresh_active_ops(); app.processEvents()
    ok(not side_active("键鼠同步"), "键鼠同步结束后高亮消失")

    class _DummyPen:
        def isVisible(self):
            return True
    win._pen = _DummyPen(); win._refresh_active_ops(); app.processEvents()
    ok(side_active("屏幕笔批注"), "屏幕笔批注进行中：按钮深色高亮")
    win._pen = None; win._refresh_active_ops(); app.processEvents()

    win._live_on = True; win._refresh_active_ops(); app.processEvents()
    ok(side_active("转播学生画面"), "学生画面转播进行中：按钮深色高亮")
    win._live_on = False; win._refresh_active_ops()

    print("== 2. IP 配置：说明清晰、批量静态 IP 逐台递增不重复 ==")
    ok(m.plan_static_ips("192.168.1.101", 3) ==
       ["192.168.1.101", "192.168.1.102", "192.168.1.103"],
       "起始 IP 递增分配：3 台机器得到 3 个不同 IP")
    try:
        m.plan_static_ips("192.168.1.254", 2)
        ok(False, "超出末段范围应报错")
    except ValueError as e:
        ok("254" in str(e) or "不够分配" in str(e), "末段不够分配时明确报错", str(e))
    try:
        m.plan_static_ips("192.168.1.", 2)
        ok(False, "不完整 IP 应报错")
    except ValueError as e:
        ok("格式" in str(e), "不完整起始 IP 明确提示（不再默认 192.168.1.）", str(e))

    win._checked = {"t1", "t2", "t3"}
    win._sync_table_checks(); win._update_top_sel(); win.wall.apply_checks(win._checked)
    dlg = m.IPDialog(win)
    labels = "\n".join(lb.text() for lb in dlg.findChildren(QLabel))
    ok("DHCP" in labels and "不会把多台机器配成同一个地址" in labels
       and "一般机房不需要改这里" in labels,
       "IP 配置对话框写明用途、适用场景与批量不重复说明")
    ok(dlg.dhcp.isChecked() and not dlg.ip.isEnabled(),
       "默认推荐 DHCP 自动获取，静态字段默认禁用")
    dlg.dhcp.setChecked(False)
    dlg.ip.setText("192.168.1.101")
    ok(dlg.ip.isEnabled() and "192.168.1.101 ~ 192.168.1.103" in dlg.preview.text(),
       "切换静态配置时实时预览分配范围（3 台 → .101~.103）", dlg.preview.text())
    calls.clear()
    dlg._send()
    static_calls = [c for c in calls if c.get("action") == "set_ip"]
    ips = [c["payload"]["ip"] for c in static_calls]
    toks = [c["tokens"][0] for c in static_calls]
    ok(len(static_calls) == 3 and len(set(ips)) == 3 and set(ips) ==
       {"192.168.1.101", "192.168.1.102", "192.168.1.103"} and len(set(toks)) == 3,
       "静态批量下发：每台学生机一个独立 IP（不再全部同一个 IP）", list(zip(toks, ips)))
    ok(all(c["payload"].get("dhcp") is False and c["payload"].get("mask") == "24"
           for c in static_calls), "静态配置参数正确下发")
    dlg2 = m.IPDialog(win)
    calls.clear()
    dlg2._send()
    dhcp_calls = [c for c in calls if c.get("action") == "set_ip"]
    ok(len(dhcp_calls) == 1 and len(dhcp_calls[0]["tokens"]) == 3
       and dhcp_calls[0]["payload"].get("dhcp") is True,
       "DHCP 模式一次下发给全部勾选机器", dhcp_calls[:1])

    print("== 3. 清理离线记录：谨慎候选分类 ==")
    now = time.time()
    rows = [
        {"token": "old", "hostname": "OLD-PC", "online": 0, "sleeping": 0,
         "last_seen": now - 9 * 86400},
        {"token": "recent", "hostname": "RECENT-PC", "online": 0, "sleeping": 0,
         "last_seen": now - 3600},
        {"token": "sleep", "hostname": "SLEEP-PC", "online": 0, "sleeping": 1,
         "last_seen": now - 9 * 86400},
        {"token": "on", "hostname": "ON-PC", "online": 1, "sleeping": 0,
         "last_seen": now},
        {"token": "loc", "hostname": "TEACHER", "online": 1, "local": 1,
         "last_seen": now - 9 * 86400},
    ]
    old, recent, prot = m.classify_offline_clean(rows, now=now, days=7)
    ok([r["token"] for r in old] == ["old"], "只把离线超过 7 天的旧记录列为可清理")
    ok([r["token"] for r in recent] == ["recent"], "刚关机/近期离线单独列出，不默认清理")
    ok(prot == 3, "在线/休眠/管理端本机都受保护不参与清理", prot)
    btns = {b.text(): b for b in win.findChildren(QPushButton)}
    ok("清理离线记录" in btns and "谨慎操作" in btns["清理离线记录"].toolTip()
       and "脱离管理" in btns["清理离线记录"].toolTip(),
       "清理离线记录按钮提示谨慎操作与脱离管理风险")

    print("== 4. 还原点 / 创建还原点 / 安装模式 操作说明 ==")
    bd = m.BaselinesDialog(win)
    blabels = "\n".join(lb.text() for lb in bd.findChildren(QLabel))
    ok("操作说明" in blabels and "一键冻结" in blabels and "历史还原点" in blabels
       and "清空全部还原点" in blabels,
       "还原点窗口写明操作说明（用途/恢复/清空）")
    try:
        bd.close()
    except Exception:
        pass
    for label, keys in (("IP配置", ("DHCP", "递增", "不会冲突")),
                        ("还原点", ("历史还原点", "清空", "操作说明")),
                        ("创建还原点", ("不改变冻结状态", "磁盘空间", "一键冻结")),
                        ("安装模式(解冻+装)", ("解冻", "一键冻结", "重新勾选"))):
        tip = btns[label].toolTip() if label in btns else ""
        ok(all(k in tip for k in keys), "按钮「%s」有清晰操作提示" % label, tip[:36])

    win._checked = {"t1"}
    win._sync_table_checks(); win._update_top_sel()
    questions.clear(); calls.clear()
    win.make_bp()
    app.processEvents()
    ok(questions and "不改变学生机当前的冻结/解冻状态" in str(questions[-1])
       and "一键冻结" in str(questions[-1])
       and any(c.get("action") == "make_baseline" for c in calls),
       "创建还原点先弹出操作说明并确认后再下发")
    questions.clear(); calls.clear()
    win.demo_mode()
    app.processEvents()
    ok(questions and "安装模式" in str(questions[-1])
       and "一定要重新勾选" in str(questions[-1])
       and any(c.get("action") == "unfreeze" for c in calls),
       "安装模式先说明“解冻+装完要重新冻结”并确认后再下发")

    print("== 5. 资产管理详情展示完整资产项 ==")
    full_row = {
        "token": "t1", "hostname": "LAB-PC-01", "room": "机房一", "ts": now,
        "data": {
            "os": "Kylin V10 SP1", "kernel": "5.10.97", "arch": "aarch64",
            "hostname": "LAB-PC-01", "ip": "192.168.1.101", "mac": "AA:BB:CC:DD:EE:01",
            "serial": "SN123456", "vendor": "HUAWEI", "product": "QingYun W585",
            "board": "HUAWEI BOARD", "bios": "1.00.13", "bios_date": "01/01/2025",
            "boot_mode": "UEFI", "uptime": "2 小时 5 分钟",
            "cpu": "Kirin 9000X", "cpu_cores": 12, "cpu_threads": 12,
            "cpu_max_mhz": 2900, "mem": "7.5 GB 内存",
            "mem_detail": "已用 5.8 GB / 可用 1.7 GB", "swap": "11.7 GB",
            "disk": "sda 256G", "disks": [
                {"name": "sda", "size": "256G", "model": "SSD", "serial": "S1",
                 "rota": "0", "mount": "/"}],
            "root_disk": "45.1 GB 已用 / 97.9 GB 总量（46%）",
            "gpu": "Kylin GPU", "display": "1920x1080",
            "default_iface": "eth0",
            "net": [{"name": "eth0", "ip": "192.168.1.101", "mac": "AA:BB:CC:DD:EE:01",
                     "speed": 1000}],
            "packages": "2031 个软件包", "key_soft": "wps-office 11.1",
            "apps": "WPS 办公、浏览器", "battery": "95% Discharging",
        },
    }

    def assets_api(self, method, path, **kw):
        if path.startswith("/api/assets"):
            return shot_ui.FakeResp([full_row])
        return shot_ui.fake_api(self, method, path, **kw)

    orig_api = win.api
    win.api = lambda method, path, **kw: assets_api(win, method, path, **kw)
    ad = m.AssetsDialog(win)
    app.processEvents()
    txt = ad.detail.toPlainText()
    ok(all(k in txt for k in ("内核 5.10.97", "序列号", "SN123456", "BIOS",
                              "UEFI", "显卡", "Kylin GPU", "网卡列表",
                              "eth0", "1000 Mbps", "交换分区", "电池")),
       "资产详情展示系统/硬件/存储/网络/软件完整采集项",
       txt[:60].replace("\n", " "))
    for w in (ad, bd):
        try:
            w.close()
        except Exception:
            pass
    win.api = orig_api
    win.force_quit(confirm=False)
    app.processEvents()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
