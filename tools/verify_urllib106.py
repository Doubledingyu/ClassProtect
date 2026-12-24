#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.106 自检：批量打开网页 —— 网址收藏夹（保存多条，选中后远程/本地打开）。

覆盖：
  1. 静态：服务端 /api/url_library（GET/POST）与网址清洗；管理端 normalize_web_url /
     UrlLibraryDialog；open_url() 已改为打开网址收藏窗口；open_url 动作下发仍走 enqueue。
  2. 真实服务端：登录后保存/读取多条网址（含缺协议自动补 https://、重名去重、
     过滤 javascript:/file: 危险协议、未登录 401、持久化到 settings 表重读仍在）。
  3. 离屏真实对话框：保存 1/2/3 条网址、同名更新、删除选中；
     选中第 1 条/第 2 条/多条后「本地打开」（教师机 QDesktopServices.openUrl）；
     「远程打开」把选中的网址按 open_url 逐条下发给已勾选学生机；
     未勾选学生机时远程打开给提示、不发命令；重新打开对话框收藏还在。
"""
import os
import sys
import json
import time
import shutil
import tempfile
import subprocess

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
_TMP = tempfile.mkdtemp(prefix="lp_u106_")
os.environ.setdefault("LABPROTECT_DATA", os.path.join(_TMP, "ui_data"))
os.environ.setdefault("LABPROTECT_PORT", "8618")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
sys.path.insert(0, os.path.join(MGR, "common"))
sys.path.insert(0, MGR)
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, BUILD_MGR)
sys.path.insert(0, BUILD_CLI)

PASS = 0
FAIL = 0


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail else ""))


def part_static():
    print("\n[1. 静态检查]")
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    ok("/api/url_library" in sv and "_normalize_url_items" in sv
       and 'path == "/api/url_library" and method == "GET"' in sv
       and 'path == "/api/url_library" and method == "POST"' in sv,
       "服务端提供 /api/url_library GET/POST 与网址清洗")
    ok("def normalize_web_url" in mg and "class UrlLibraryDialog" in mg,
       "管理端有网址规范化与网址收藏对话框")
    _ou = mg.index("def open_url(self")
    seg = mg[_ou:_ou + 800]
    ok("UrlLibraryDialog(self)" in seg and "QInputDialog.getText" not in seg,
       "管理端「打开网页」改为打开网址收藏窗口（不再弹出单行输入框）")
    ok("保存到列表" in mg and "本地打开（教师机）" in mg and "远程打开（学生机）" in mg,
       "对话框提供 保存到列表 / 本地打开（教师机）/ 远程打开（学生机）")
    ok('"open_url"' in sv and "open_url" in sv[sv.index("VALID_ACTIONS"):sv.index("VALID_ACTIONS") + 900],
       "服务端动作白名单仍保留 open_url")
    ok("open_url" in mg[mg.index("def _open_remote"):mg.index("def _open_remote") + 1600]
       and '"action": "open_url"' in mg,
       "远程打开按 open_url 动作逐条 enqueue 下发（兼容旧学生端）")


def api(base, method, path, body=None, token=None, timeout=8):
    import urllib.request
    import urllib.error
    import secrets as _secrets
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
        if method.upper() == "POST":
            h["X-Nonce"] = _secrets.token_hex(12)
            h["X-Ts"] = "%.3f" % time.time()
    req = urllib.request.Request(base + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return -1, {"error": repr(e)}


def part_server():
    print("\n[2. 真实服务端：/api/url_library 收藏读写]")
    workdir = tempfile.mkdtemp(prefix="lp_u106_srv_")
    try:
        shutil.copy(os.path.join(MGR, "server.py"), os.path.join(workdir, "server.py"))
        shutil.copytree(os.path.join(MGR, "common"), os.path.join(workdir, "common"))
        data = os.path.join(workdir, "data")
        os.makedirs(data, exist_ok=True)
        port = 18663
        base = "http://127.0.0.1:%d" % port
        env = dict(os.environ, LABPROTECT_DATA=data, LABPROTECT_PORT=str(port), NO_PROXY="*")
        log = open(os.path.join(workdir, "srv.log"), "w")
        p = subprocess.Popen(["/usr/bin/python3", os.path.join(workdir, "server.py")],
                             env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            up = False
            for _ in range(40):
                st, _d = api(base, "GET", "/api/health")
                if st == 200:
                    up = True
                    break
                time.sleep(0.25)
            ok(up, "服务端启动 /api/health 200")
            pw = ""
            for cand in (os.path.join(data, "initial-password"),
                         "/etc/labprotect/initial-password"):
                if os.path.isfile(cand):
                    try:
                        pw = open(cand, encoding="utf-8").read().strip()
                        break
                    except Exception:
                        pass
            st, d = api(base, "POST", "/api/login", {"password": pw})
            token = (d or {}).get("token", "")
            ok(st == 200 and bool(token), "管理员登录成功")

            # 未登录访问被拒
            st0, _d0 = api(base, "GET", "/api/url_library")
            ok(st0 == 401, "未登录读取网址收藏被拒绝（401）", st0)

            st, d = api(base, "GET", "/api/url_library", token=token)
            ok(st == 200 and d.get("items") == [], "初始网址收藏为空列表", d)

            # 保存 3 条（其中一条不带协议，应自动补 https://）
            items = [
                {"name": "学校官网", "url": "www.school.edu.cn"},
                {"name": "物理实验平台", "url": "https://phy.example.com/lab?id=1"},
                {"name": "内网资源", "url": "192.168.1.10:8080"},
            ]
            st, d = api(base, "POST", "/api/url_library", {"items": items}, token=token)
            ok(st == 200 and d.get("ok") and d.get("count") == 3,
               "保存 3 条网址成功（含缺协议自动补 https://）", d)
            got = d.get("items") or []
            ok([x["url"] for x in got] == [
                "https://www.school.edu.cn",
                "https://phy.example.com/lab?id=1",
                "https://192.168.1.10:8080"],
               "保存后的网址按原顺序规范化", [x["url"] for x in got])
            ok([x["name"] for x in got] == ["学校官网", "物理实验平台", "内网资源"],
               "网址名称一并保存并保持顺序")

            # 重新读取
            st, d2 = api(base, "GET", "/api/url_library", token=token)
            ok(st == 200 and d2.get("items") == got,
               "重新读取网址收藏：3 条都在、顺序内容一致", len(d2.get("items") or []))

            # 重复网址去重 + 更新名称
            st, d3 = api(base, "POST", "/api/url_library", {"items": [
                {"name": "新名称", "url": "https://www.school.edu.cn"},
                {"name": "学校官网", "url": "https://www.school.edu.cn"},
                {"name": "内网资源", "url": "192.168.1.10:8080"},
            ]}, token=token)
            ok(st == 200 and d3.get("count") == 2,
               "重复网址自动去重（同 URL 只留一条）", d3.get("count"))
            ok((d3.get("items") or [{}])[0].get("name") == "新名称",
               "同 URL 再次保存会更新名称", (d3.get("items") or [{}])[0])

            # 危险协议被拒
            for bad in ("javascript:alert(1)", "file:///etc/passwd", "data:text/html,<b>x</b>",
                        "ftp://example.com/x"):
                st4, d4 = api(base, "POST", "/api/url_library",
                              {"items": [{"name": "x", "url": bad}]}, token=token)
                ok(st4 == 400 and d4.get("ok") is False,
                   "危险/非 http 协议被服务端拒绝：%s" % bad.split(":")[0], d4.get("error"))
            # 被拒后原列表不受影响
            st, d5 = api(base, "GET", "/api/url_library", token=token)
            ok(st == 200 and len(d5.get("items") or []) == 2,
               "非法保存失败后已有收藏列表保持不变", len(d5.get("items") or []))
        finally:
            try:
                p.terminate()
                p.wait(timeout=3)
            except Exception:
                p.kill()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def part_dialog():
    print("\n[3. 离屏真实对话框：保存多条 + 选择第1/2/3条 + 本地/远程打开]")
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication, QMessageBox, QWidget
    import manager as m

    infos, warns = [], []
    QMessageBox.information = staticmethod(lambda *a, **k: (infos.append(a[1:3]), QMessageBox.Ok)[1])
    QMessageBox.warning = staticmethod(lambda *a, **k: (warns.append(a[1:3]), QMessageBox.Ok)[1])

    class _Resp(object):
        def __init__(self, d, status=200):
            self._d = d
            self.status_code = status
            self.text = json.dumps(d, ensure_ascii=False)

        def json(self):
            return self._d

    class FakeWin(QWidget):
        def __init__(self):
            super().__init__()
            self.urls = []
            self.enqueued = []
            self.logs = []
            self.tokens = ["t1", "t2"]

        def api(self, method, path, **kw):
            if path == "/api/url_library":
                if method == "get":
                    return _Resp({"ok": True, "items": [dict(x) for x in self.urls]})
                self.urls = [dict(x) for x in ((kw.get("json") or {}).get("items") or [])]
                return _Resp({"ok": True, "count": len(self.urls), "items": list(self.urls)})
            if path == "/api/enqueue":
                self.enqueued.append(kw.get("json"))
                return _Resp({"ok": True, "ids": []})
            return _Resp({"ok": True})

        def selected_tokens(self):
            return list(self.tokens)

        def log_event(self, msg):
            self.logs.append(str(msg))

    app = QApplication.instance() or QApplication(sys.argv[:1])
    win = FakeWin()
    dlg = m.UrlLibraryDialog(win)
    dlg.show()
    for _ in range(4):
        app.processEvents()
    ok(win.urls == [] and dlg.list.rowCount() == 0, "初始收藏为空列表")

    # 依次保存 3 条
    dlg.ed_url.setText("www.school.edu.cn")
    dlg.ed_name.setText("学校官网")
    dlg._save_current()
    dlg.ed_url.setText("https://phy.example.com/lab")
    dlg.ed_name.setText("物理实验平台")
    dlg._save_current()
    dlg.ed_url.setText("192.168.1.10:8080")
    dlg.ed_name.setText("内网资源")
    dlg._save_current()
    app.processEvents()
    ok(len(win.urls) == 3 and len(dlg.items) == 3 and dlg.list.rowCount() == 3,
       "连续保存 3 条网址：列表显示 3 行且已持久化", [x["url"] for x in win.urls])
    ok([x["url"] for x in dlg.items] == [
        "https://www.school.edu.cn", "https://phy.example.com/lab", "https://192.168.1.10:8080"],
       "缺协议网址自动补全 https://，顺序与输入一致")
    ok([dlg.list.item(i, 0).text() for i in range(3)] == ["1", "2", "3"],
       "列表带序号 1/2/3（想选第几条一目了然）")
    ok([dlg.list.item(i, 1).text() for i in range(3)] == ["学校官网", "物理实验平台", "内网资源"],
       "列表显示保存的名称")
    ok(dlg._selected_rows() == [2], "保存后自动选中刚保存的那一条（方便直接打开）")

    # 同 URL 保存更新名称，不重复增加
    dlg.ed_url.setText("https://www.school.edu.cn")
    dlg.ed_name.setText("学校门户")
    dlg._save_current()
    app.processEvents()
    ok(len(dlg.items) == 3 and dlg.items[0]["name"] == "学校门户",
       "同一网址再次保存只更新名称、不重复添加", dlg.items[0])

    # 非法协议拒绝
    warns.clear()
    dlg.ed_url.setText("javascript:alert(1)")
    dlg._save_current()
    ok(bool(warns) and len(dlg.items) == 3, "javascript: 危险网址被拒绝保存", warns[-1] if warns else "")

    # 选中第 1 条 → 本地打开（教师机）
    local_opened = []

    class _FakeDTS(object):
        @staticmethod
        def openUrl(u):
            local_opened.append(u.toString())
            return True

    orig_dts = m.QDesktopServices
    orig_gap = getattr(m, "LOCAL_OPEN_GAP_MS", 1200)
    m.QDesktopServices = _FakeDTS
    m.LOCAL_OPEN_GAP_MS = 10      # 自检把逐条打开间隔改小，不必真等 1.2 秒
    try:
        dlg.list.clearSelection()
        dlg.list.selectRow(0)
        app.processEvents()
        dlg._open_local()
        ok(local_opened == ["https://www.school.edu.cn"],
           "选中第 1 条 → 本地打开：用教师机默认浏览器打开它", local_opened)
        # 选中第 2 条 → 本地打开
        local_opened.clear()
        dlg.list.clearSelection()
        dlg.list.selectRow(1)
        app.processEvents()
        dlg._open_local()
        ok(local_opened == ["https://phy.example.com/lab"],
           "选中第 2 条 → 本地打开：只打开第 2 条", local_opened)
        # 多选第 1 + 第 3 条
        local_opened.clear()
        dlg.list.clearSelection()
        dlg.list.item(0, 0).setSelected(True)
        dlg.list.item(2, 0).setSelected(True)
        app.processEvents()
        urls_sel = dlg._selected_urls()
        ok(len(urls_sel) == 2, "按住 Ctrl 多选：能同时选中第 1、3 条", urls_sel)
        dlg._open_local()
        _t0 = time.time()
        while len(local_opened) < 2 and time.time() - _t0 < 1.5:
            app.processEvents()
            time.sleep(0.01)
        ok(len(local_opened) == 2 and set(local_opened) == {
            "https://www.school.edu.cn", "https://192.168.1.10:8080"},
           "本地打开支持一次打开多条选中的网址（逐条错开，避免同时冷启动抢锁）", local_opened)
        ok(local_opened[0] == "https://www.school.edu.cn",
           "多条本地打开先开第一条，后续按间隔依次打开", local_opened)
    finally:
        m.QDesktopServices = orig_dts
        m.LOCAL_OPEN_GAP_MS = orig_gap

    # 远程打开：选中第 2 条 → 下发 open_url 到已勾选学生机
    win.enqueued.clear()
    infos.clear()
    warns.clear()
    dlg.list.clearSelection()
    dlg.list.selectRow(1)
    app.processEvents()
    dlg._open_remote()
    ok(len(win.enqueued) == 1 and win.enqueued[0].get("action") == "open_url"
       and win.enqueued[0].get("payload") == {"url": "https://phy.example.com/lab"}
       and win.enqueued[0].get("tokens") == ["t1", "t2"],
       "选中第 2 条 → 远程打开：按 open_url 下发给勾选的学生机",
       win.enqueued[0] if win.enqueued else None)
    ok(bool(infos) and "窗口自动最大化" in str(infos[-1]),
       "远程打开成功后提示已下发（含窗口自动最大化说明）", infos[-1] if infos else "")

    # 远程打开多条
    win.enqueued.clear()
    dlg.list.clearSelection()
    dlg.list.item(0, 0).setSelected(True)
    dlg.list.item(1, 0).setSelected(True)
    dlg.list.item(2, 0).setSelected(True)
    app.processEvents()
    dlg._open_remote()
    ok(len(win.enqueued) == 3
       and [x["payload"]["url"] for x in win.enqueued] == [
           "https://www.school.edu.cn", "https://phy.example.com/lab",
           "https://192.168.1.10:8080"],
       "多选 3 条 → 远程打开：逐条下发 3 个 open_url 命令",
       [x["payload"]["url"] for x in win.enqueued])

    # 未勾选学生机时远程打开：提示且不下发
    win.enqueued.clear()
    win.tokens = []
    warns.clear()
    dlg.list.clearSelection()
    dlg.list.selectRow(0)
    app.processEvents()
    dlg._open_remote()
    ok(win.enqueued == [] and bool(warns) and "勾选" in str(warns[-1]),
       "未勾选学生机时远程打开：给提示、不发命令", warns[-1] if warns else "")

    # 删除选中
    win.tokens = ["t1"]
    dlg.list.clearSelection()
    dlg.list.selectRow(1)
    app.processEvents()
    dlg._delete_selected()
    app.processEvents()
    ok(len(dlg.items) == 2 and [x["url"] for x in win.urls] == [
        "https://www.school.edu.cn", "https://192.168.1.10:8080"],
       "删除选中：第 2 条被删，列表与持久化同步", [x["url"] for x in win.urls])

    # 重新打开对话框，从服务端读回收藏
    dlg2 = m.UrlLibraryDialog(win)
    app.processEvents()
    ok(len(dlg2.items) == 2 and dlg2.list.rowCount() == 2,
       "重新打开对话框：之前保存的网址还在（从服务端读取）", len(dlg2.items))

    # 规范化单元测试（边界）
    for raw, exp in [
        ("www.example.com", "https://www.example.com"),
        ("  http://10.0.0.1:8080/a?b=1  ", "http://10.0.0.1:8080/a?b=1"),
        ("https://www.example.com/x", "https://www.example.com/x"),
    ]:
        good, val = m.normalize_web_url(raw)
        ok(good and val == exp, "normalize_web_url(%r) → %s" % (raw, exp), val)
    for bad in ("", "javascript:alert(1)", "file:///etc/passwd", "ftp://x.com/a", "http://"):
        good, _val = m.normalize_web_url(bad)
        ok(not good, "normalize_web_url 拒绝非法网址：%r" % bad)

    for w in (dlg, dlg2):
        try:
            w.close()
        except Exception:
            pass
    app.processEvents()


def main():
    part_static()
    part_server()
    part_dialog()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    rc = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(rc)
