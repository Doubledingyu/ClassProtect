# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""离屏渲染管理端主界面，用于检查布局重叠/截断问题。
用法: QT_QPA_PLATFORM=offscreen python3 tools/shot_ui.py <输出png> [宽] [高] [缩放]
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_shot_data")
os.environ.setdefault("LABPROTECT_PORT", "8600")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "manager"))

import manager as m  # noqa: E402


class FakeResp(object):
    def __init__(self, data):
        self._d = data
        self.status_code = 200
        self.text = "{}"
        self.content = b""

    def json(self):
        return self._d


# 截图里的机器数：一间标准机房 50 台，用它检查"一屏能不能看全班"
N_MACHINES = int(os.environ.get("SHOT_MACHINES", "12"))

MACHINES = []
for _n in range(1, N_MACHINES + 1):
    _mt = 15800.0
    _mu = round(_mt * (0.30 + ((_n * 13) % 52) / 100.0), 1)
    _dt = 100.0
    _du = round(14.0 + ((_n * 3) % 68), 1)
    MACHINES.append({
        "token": "t%d" % _n,
        "hostname": "LAB-PC-%02d" % _n,
        "ip": "192.168.1.%d" % (100 + _n),
        "mac": "A4:BB:6D:11:22:%02X" % _n,
        "room": "机房一" if _n <= max(1, N_MACHINES // 2) else "机房二",
        "os_info": "Kylin V10 SP1",
        "online": _n not in (3, 11) and not (_n > 40 and _n % 17 == 0),
        "frozen": True, "locked": _n == 2, "usb_blocked": _n == 1,
        "note": "教师机旁" if _n == 1 else "",
        "ip_loopback": 0,
        "mem_used_mb": _mu, "mem_total_mb": _mt,
        "mem_pct": int(round(_mu * 100.0 / _mt)),
        "disk_used_gb": _du, "disk_total_gb": _dt,
        "disk_pct": int(round(_du * 100.0 / _dt)),
        "net_mbps": 1000,
        "net_kbps": round(3.5 + ((_n * 37) % 900) + ((_n * 11) % 70) / 10.0, 1),
    })

# 分组示例（内存态；fake_api 的 GET/POST /api/groups 都读写它）
FAKE_GROUPS = [{"name": "第 1 组", "tokens": ["t1", "t2", "t5", "t6"]}]
# 网页收藏示例（内存态；fake_api 的 GET/POST /api/url_library 都读写它）
FAKE_URLS = []

# SHOT_LOOPBACK=1：模拟老师实际遇到的画面——列表里有几条 127.0.0.1 的残留记录
if os.environ.get("SHOT_LOOPBACK"):
    for _m in MACHINES[-2:]:
        _m["ip"] = "127.0.0.1"
        _m["ip_loopback"] = 1
        _m["online"] = 0
        _m["hostname"] = "vm-verify" if _m is MACHINES[-1] else "TEACH-ALL-IN-ONE"
    MACHINES[-2]["hostname"] = "TEACH-ALL-IN-ONE"


def fake_api(self, method, path, **kw):
    if path.startswith("/api/machines"):
        return FakeResp(MACHINES)
    if path.startswith("/api/groups"):
        if method == "get":
            names = {x["token"]: x["hostname"] for x in MACHINES}
            return FakeResp({"ok": True, "groups": [
                {"index": i + 1, "name": g["name"], "tokens": list(g["tokens"]),
                 "hostnames": [names.get(t, t[:8]) for t in g["tokens"]]}
                for i, g in enumerate(FAKE_GROUPS)]})
        d = kw.get("json") or {}
        raw = d.get("groups") or []
        FAKE_GROUPS[:] = [
            ({"name": str(g.get("name") or ("第 %d 组" % (i + 1))),
              "tokens": [str(t) for t in (g.get("tokens") or []) if t]}
             if isinstance(g, dict) else
             {"name": "第 %d 组" % (i + 1), "tokens": [str(t) for t in g if t]})
            for i, g in enumerate(raw) if isinstance(g, (dict, list))]
        return FakeResp({"ok": True, "groups": len(FAKE_GROUPS),
                         "machines": sum(len(g["tokens"]) for g in FAKE_GROUPS)})
    if path.startswith("/api/monitor_meta"):
        import time as _t
        now_ms = int(_t.time() * 1000)
        return FakeResp({"ok": True, "on": True, "interval": 1.5,
                         "ts_ms": {"t%d" % i: now_ms for i in range(1, N_MACHINES + 1)},
                         "ts": {"t%d" % i: now_ms // 1000 for i in range(1, N_MACHINES + 1)}})
    if path.startswith("/api/net_info"):
        return FakeResp({
            "ok": True, "lan_ip": "10.10.104.51", "port": 8600,
            "ifaces": [{"iface": "enx64a28af3d030", "ip": "10.10.104.51",
                        "mask": "255.255.252.0", "prefix": 22, "brd": "10.10.107.255"},
                       {"iface": "wlp3s0", "ip": "192.168.1.20",
                        "mask": "255.255.255.0", "prefix": 24, "brd": "192.168.1.255"}],
            "ips": ["10.10.104.51", "192.168.1.20"], "usable": True,
            "url": "http://10.10.104.51:8600",
            "urls": ["http://10.10.104.51:8600", "http://192.168.1.20:8600"],
            "room_default": "机房1", "auto_install": True, "discover_port": 8601,
        })
    if path.startswith("/api/schedules"):
        return FakeResp([])
    if path.startswith("/api/audit"):
        # 审计样例：管理端自身操作（本机）+ 一条学生侧的真实 IP，检查两种显示
        import time as _t
        now = _t.time()
        return FakeResp([
            {"ts": now - 40, "ip": "127.0.0.1", "event": "登录成功", "detail": "", "level": "info"},
            {"ts": now - 130, "ip": "127.0.0.1", "event": "清理机器记录", "detail": "删除 6 台离线机器", "level": "info"},
            {"ts": now - 260, "ip": "10.10.104.88", "event": "非法注册尝试",
             "detail": "主机名=UNKNOWN-PC", "level": "warn"},
            {"ts": now - 300, "ip": "127.0.0.1", "event": "登录失败", "detail": "密码错误", "level": "warn"},
            {"ts": now - 420, "ip": "10.10.104.77", "event": "鉴权失败",
             "detail": "令牌无效/过期/来源不符", "level": "warn"},
        ])
    if path.startswith("/api/assets"):
        # 服务端 /api/assets 返回的 data 已经是 dict，客户端不该再 json.loads 一次
        import time as _t
        now = _t.time()
        return FakeResp([
            {"token": "t1", "hostname": "LAB-PC-01", "room": "机房一", "ts": now - 300,
             "data": {"os": "Kylin V10 SP1 (aarch64)", "cpu": "Phytium FT-2000/4",
                      "mem": "8.0Gi 内存", "disk": "nvme0n1 256G SSD",
                      "packages": "2418 个软件包",
                      "key_soft": "wps-office\nchromium-browser\nvlc",
                      "apps": "WPS 办公、Chromium 浏览器、VLC 媒体播放器、计算器、终端、文件管理器"}},
            {"token": "t4", "hostname": "LAB-PC-04", "room": "机房一", "ts": now - 900,
             "data": {"os": "Kylin V10 SP1 (aarch64)", "cpu": "Phytium FT-2000/4",
                      "mem": "8.0Gi 内存", "disk": "nvme0n1 256G SSD",
                      "packages": "2402 个软件包", "key_soft": "wps-office",
                      "apps": "WPS 办公、Firefox 浏览器、终端、文件管理器"}},
        ])
    if path.startswith("/api/files"):
        return FakeResp([])
    if path.startswith("/api/handups"):
        import time as _t
        now = _t.time()
        return FakeResp({"ok": True, "items": [
            {"token": "t1", "hostname": "LAB-PC-01", "ts": now - 20},
            {"token": "t4", "hostname": "LAB-PC-04", "ts": now - 8},
        ]})
    if path.startswith("/api/student_msgs"):
        return FakeResp({"ok": True, "items": []})
    if path.startswith("/api/logs"):
        import time as _t
        now = _t.time()
        msgs = ["注册: PC-01 [机房一] (10.10.104.61)",
                "广播已开始（教师机 → 全班 50 台）",
                "下发锁定: 3 台成功，0 台失败",
                "转播源切换: PC-07 [机房一]",
                "网页限制已下发: game.qq.com 等 2 个站点",
                "签到结束: 已应答 46 / 50 台",
                "PC-12 心跳恢复正常", "清理离线记录: 删除 6 台"]
        return FakeResp([{"ts": now - i * 37, "msg": m} for i, m in enumerate(msgs)])
    if path.startswith("/api/submissions_latest"):
        return FakeResp({"max_id": 3, "count": 3})
    if path.startswith("/api/submit_progress"):
        if os.environ.get("SHOT_UPLOADS"):
            return FakeResp([
                {"token": "t2", "hostname": "LAB-PC-02", "room": "机房一",
                 "filename": "实验报告-张三.docx", "done": 9437184, "total": 20971520,
                 "percent": 45, "updated": 0},
                {"token": "t7", "hostname": "LAB-PC-07", "room": "机房二",
                 "filename": "作业打包.zip", "done": 1048576, "total": 8388608,
                 "percent": 12, "updated": 0},
            ])
        return FakeResp([])
    if path.startswith("/api/submissions"):
        import time as _t
        now = _t.time()
        return FakeResp([
            {"id": 1, "hostname": "LAB-PC-01", "room": "机房一", "filename": "第一次作业-张三.docx",
             "uploaded_at": now - 240, "size": 184320},
            {"id": 2, "hostname": "LAB-PC-05", "room": "机房一", "filename": "第一次作业-李四.docx",
             "uploaded_at": now - 420, "size": 210944},
            {"id": 3, "hostname": "LAB-PC-08", "room": "机房二", "filename": "实验报告-王五.pdf",
             "uploaded_at": now - 980, "size": 1421312},
        ])
    if path.startswith("/api/exam_result"):
        import time as _t
        return FakeResp({"ok": True, "paper": "p1", "title": "示例：随堂测验",
                         "count": 3, "total": 20,
                         "started": _t.time() - 320, "seconds": 1200,
                         "questions": [
                             {"no": 1, "type": "choice", "title": "CPU 的三级缓存是哪三级？", "score": 5},
                             {"no": 2, "type": "judge", "title": "内存越大，CPU 主频越高。", "score": 5},
                             {"no": 3, "type": "fill", "title": "1 字节 = ____ 位。", "score": 5},
                             {"no": 4, "type": "short", "title": "简述操作系统的作用。", "score": 5},
                         ],
                         "rows": [
                             {"token": "t1", "hostname": "PC-01", "score": 20, "total": 20,
                              "submit": 0, "detail": [{"no": 1, "ok": True}, {"no": 2, "ok": True},
                                                      {"no": 3, "ok": True}, {"no": 4, "ok": None}]},
                             {"token": "t2", "hostname": "PC-05", "score": 15, "total": 20,
                              "submit": 0, "detail": [{"no": 1, "ok": True}, {"no": 2, "ok": False},
                                                      {"no": 3, "ok": True}, {"no": 4, "ok": None}]},
                             {"token": "t3", "hostname": "PC-18", "score": 10, "total": 20,
                              "submit": 0, "detail": [{"no": 1, "ok": False}, {"no": 2, "ok": False},
                                                      {"no": 3, "ok": True}, {"no": 4, "ok": None}]},
                         ]})
    if path.startswith("/api/interact_state"):
        import time as _t
        now = _t.time()
        import os as _os
        if _os.environ.get("SHOT_SURVEY"):
            return FakeResp({"ok": True, "kind": "survey", "title": "你觉得这节课的难点在哪？",
                             "options": ["寻址方式", "中断处理", "流水线", "都懂了"],
                             "seconds": 60, "started": now - 25, "replies": [
                                 {"token": "t1", "hostname": "LAB-PC-01", "answer": "中断处理", "ts": now - 20, "seq": 1},
                                 {"token": "t2", "hostname": "LAB-PC-05", "answer": "中断处理", "ts": now - 18, "seq": 2},
                                 {"token": "t3", "hostname": "LAB-PC-02", "answer": "寻址方式", "ts": now - 15, "seq": 3},
                                 {"token": "t4", "hostname": "LAB-PC-07", "answer": "中断处理", "ts": now - 12, "seq": 4},
                                 {"token": "t5", "hostname": "LAB-PC-09", "answer": "都懂了", "ts": now - 8, "seq": 5},
                             ]})
        return FakeResp({"ok": True, "kind": "quiz", "title": "抢答：CPU 的三级缓存是哪三级？",
                         "options": [], "seconds": 30, "started": now - 12, "replies": [
                             {"token": "t2", "hostname": "PC-05", "answer": "抢答", "ts": now - 9, "seq": 1},
                             {"token": "t1", "hostname": "PC-01", "answer": "抢答", "ts": now - 8, "seq": 2},
                             {"token": "t3", "hostname": "PC-18", "answer": "抢答", "ts": now - 7, "seq": 3},
                         ]})
    if path.startswith("/api/board_get"):
        return FakeResp({"ok": True, "seq": 0, "cleared_at": 0, "strokes": []})
    if path.startswith("/api/board_push"):
        return FakeResp({"ok": True, "seq": 1})
    if path.startswith("/api/client_secret"):
        return FakeResp({"secret": "SAMPLE-SECRET"})
    if path.startswith("/api/url_library"):
        if method == "get":
            return FakeResp({"ok": True, "items": [dict(x) for x in FAKE_URLS]})
        d = kw.get("json") or {}
        FAKE_URLS[:] = [dict(x) for x in (d.get("items") or []) if isinstance(x, dict)]
        return FakeResp({"ok": True, "count": len(FAKE_URLS),
                         "items": [dict(x) for x in FAKE_URLS]})
    return FakeResp({"ok": True})


m.MainWindow.api = fake_api


def demo_frame(idx, host, w=640, h=360):
    """画一张像桌面的假缩略图，用来检查画面墙排布。"""
    import time as _t
    from PyQt5.QtGui import QPixmap, QPainter, QColor, QFont
    from PyQt5.QtCore import QByteArray, QBuffer
    colors = ["#2f6fd0", "#3d8b5f", "#8a5a2b", "#5a4a8a", "#2f7f8a", "#a04a5a"]
    pm = QPixmap(w, h)
    pm.fill(QColor(colors[idx % len(colors)]))
    p = QPainter(pm)
    p.fillRect(24, 30, w - 48, h - 70, QColor("#f5f5f7"))
    p.fillRect(24, 30, w - 48, 24, QColor("#dcdce0"))
    p.setPen(QColor("#1d1d1f"))
    f = QFont()
    f.setPointSize(10)
    p.setFont(f)
    p.drawText(36, 47, host)
    for k in range(4):
        p.fillRect(42, 76 + k * 34, int((w - 120) * (0.45 + 0.13 * k)), 9,
                   QColor("#c9c9cf"))
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QBuffer.WriteOnly)
    pm.save(buf, "JPG", 70)
    buf.close()
    return bytes(ba), int(_t.time())


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp/ui.png"
    w = int(sys.argv[2]) if len(sys.argv) > 2 else 1280
    h = int(sys.argv[3]) if len(sys.argv) > 3 else 800
    scale = float(sys.argv[4]) if len(sys.argv) > 4 else 1.0
    if scale != 1.0:
        os.environ["QT_SCALE_FACTOR"] = str(scale)

    from PyQt5.QtWidgets import QApplication
    app = QApplication(sys.argv[:1])
    app.setApplicationName("labprotect-manager")
    app.setStyle("Fusion")
    m.apply_style(app)
    win = m.MainWindow()
    win.resize(w, h)
    if len(sys.argv) > 5:              # 可选：切到指定页签（数字=索引，文字=运维页名）
        arg = sys.argv[5]
        try:
            if arg.isdigit():
                tabs = win.centralWidget().findChild(
                    __import__("PyQt5.QtWidgets", fromlist=["QTabWidget"]).QTabWidget)
                tabs.setCurrentIndex(int(arg))
            else:
                tabs = win.centralWidget().findChild(
                    __import__("PyQt5.QtWidgets", fromlist=["QTabWidget"]).QTabWidget)
                hit = False
                for i in range(tabs.count()):
                    if tabs.tabText(i) == arg and tabs.isTabVisible(i):
                        tabs.setCurrentIndex(i)
                        hit = True
                        break
                if not hit:
                    win._goto_extra(arg)      # 定时还原/运行日志/安全审计 还在「更多」里
        except Exception as e:
            print("切页签失败:", e)
    win.show()
    # 等窗口真正完成布局：画面墙的列数要按最终视口尺寸重排（有 180ms 去抖）
    import time as _t
    for _ in range(40):
        app.processEvents()
        _t.sleep(0.02)
    # 给画面墙塞几帧假图，检查卡片排布与文字
    if "--no-frames" not in sys.argv:
        for i, (tk, tile) in enumerate(win.wall.tiles.items()):
            if tile.dot.property("off") == "1":
                continue
            data, ts = demo_frame(i, tile.name)
            tile.set_frame(data, ts)
            tile.update_age()
        win.wall._update_stat()
        try:
            win.poll_students()      # 让举手角标出现在截图里
            app.processEvents()
        except Exception:
            pass
        app.processEvents()
    for _ in range(3):
        app.processEvents()
    win.grab().save(out, "PNG")
    print("已保存:", out, win.width(), "x", win.height())
    try:
        win.wall.stop()          # 别让取图线程拖住进程退出
    except Exception:
        pass


if __name__ == "__main__":
    main()
