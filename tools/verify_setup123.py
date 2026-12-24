#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.123/3.1.124 自检：管理端首次安装初始化向导（软件使用许可及免责协议 → 管理员账号密码 → 创建班级 → 部署）。

覆盖：
  1. 静态：服务端初始化接口、管理端向导/登录账号、--reset-password、安装提示文案；
  2. 真实临时服务端：新装 need_setup、初始密码校验与改密、重复初始化拒绝、
     账号或密码错误、创建班级/默认班级/自动接入开关、审计记录、老库升级不打扰；
  3. 向导界面端到端：免责勾选、填入初始密码、设置账号密码、添加/去重/删除班级、
     选择默认班级、部署页地址与完成；向导中途关闭重进（verify 模式验证密码）；
  4. 登录窗：账号 + 密码登录，账号错误/密码错误提示；
  5. reset_password.py：重置为随机临时密码、写回初始密码文件、再次进入向导。
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
_TMP = tempfile.mkdtemp(prefix="lp_setup123_")
_PORT = 18463
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "mgr_data")
os.environ["LABPROTECT_PORT"] = str(_PORT)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
sys.path.insert(0, MGR)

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


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def api(base, method, path, body=None, token="", headers=None):
    url = base + path
    data = None
    hdr = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdr["Content-Type"] = "application/json"
    if token:
        hdr["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=hdr, method=method)
    try:
        r = _OPENER.open(req, timeout=6)
        raw = r.read().decode("utf-8", "replace")
        try:
            return r.status, json.loads(raw)
        except Exception:
            return r.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw
    except Exception as e:
        return 0, {"error": str(e)}


def start_server(workdir, data, port):
    os.makedirs(workdir, exist_ok=True)
    os.makedirs(data, exist_ok=True)
    shutil.copy(os.path.join(MGR, "server.py"), os.path.join(workdir, "server.py"))
    dst_common = os.path.join(workdir, "common")
    if not os.path.isdir(dst_common):
        shutil.copytree(os.path.join(MGR, "common"), dst_common)
    vf = os.path.join(workdir, "VERSION")
    with open(vf, "w", encoding="utf-8") as f:
        f.write("3.1.123\n")
    env = dict(os.environ, LABPROTECT_DATA=data, LABPROTECT_PORT=str(port), NO_PROXY="*")
    log = open(os.path.join(workdir, "srv_%d.log" % port), "a")
    proc = subprocess.Popen(["/usr/bin/python3", os.path.join(workdir, "server.py")],
                            env=env, stdout=log, stderr=subprocess.STDOUT)
    base = "http://127.0.0.1:%d" % port
    for _ in range(60):
        st, _d = api(base, "GET", "/api/health")
        if st == 200:
            return proc, base
        if proc.poll() is not None:
            break
        time.sleep(0.15)
    return proc, base


def stop_server(proc):
    try:
        proc.terminate()
        proc.wait(timeout=4)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def initial_pw(data):
    for p in ("/etc/labprotect/initial-password", os.path.join(data, "initial-password")):
        if os.path.isfile(p):
            # 只认数据目录里的；/etc 里的可能是本机真实管理端的，测试绝不能用到
            if p.startswith(data):
                return open(p, encoding="utf-8").read().strip()
    return ""


def part_static():
    print("\n[1. 静态检查：服务端接口 + 向导界面 + 重置密码脚本 + 安装提示]")
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    rp = open(os.path.join(MGR, "reset_password.py"), encoding="utf-8").read()
    sm = open(os.path.join(BUILD_MGR, "start-manager.sh"), encoding="utf-8").read()
    pi = open(os.path.join(ROOT, "build", "manager", "DEBIAN", "postinst"), encoding="utf-8").read()
    ins = open(os.path.join(ROOT, "installer", "install.sh"), encoding="utf-8").read()

    ok('path == "/api/setup_state"' in sv and 'path == "/api/setup_account"' in sv
       and 'path == "/api/setup_finish"' in sv and "def _setup_needed()" in sv,
       "服务端提供 /api/setup_state、/api/setup_account、/api/setup_finish 与 _setup_needed")
    ok("INSERT OR REPLACE INTO settings VALUES('setup_done','0')" in sv
       and '_set_setting("setup_done", "1")' in sv,
       "新库建库写入 setup_done=0，初始化完成置 1")
    ok("want_user = _get_setting(\"admin_user\", \"admin\")" in sv
       and "given_user is not None and str(given_user).strip() != want_user" in sv,
       "登录支持管理员账号校验（只传密码的老调用仍兼容）")
    ok("管理员账号需为 2~20 位中文、字母、数字或下划线" in sv
       and "新密码不能与初始密码相同" in sv
       and "请先阅读并同意《软件使用许可及免责协议》" in sv
       and "请至少创建一个班级（功能室）" in sv,
       "初始化接口校验账号格式、新密码强度/不能与初始密码相同、须同意须知、至少一个班级")

    ok("DISCLAIMER_TEXT" in mg and "数据与还原" in mg and "课堂管控与隐私" in mg
       and "账号与密码" in mg and "软件说明" in mg,
       "管理端内置使用须知（免责说明）完整条款")
    ok("第一部分 软件开源许可（GPL-3.0）" in mg and "GNU General Public License version 3" in mg
       and "商业性分发" in mg and "完整的对应源代码" in mg and "不得附加 GPL-3.0 之外的额外限制" in mg
       and "第三方开源组件" in mg and 'DISCLAIMER_VERSION = "5"' in mg,
       "管理端内置 GPL-3.0 开源许可（开源授权、分发义务、第三方组件说明）")
    ok("禁止反向工程、禁止再分发" in mg and "不得附加" in mg
       and "反向工程、反编译、反汇编" not in mg,
       "协议不再对用户附加与 GPL-3.0 冲突的专有使用限制")
    ok("def make_license_dialog(" in mg and "def show_license_dialog(" in mg
       and "查看《软件使用许可及免责协议》" in mg,
       "设置页提供《软件使用许可及免责协议》全文查看入口")
    ok("《软件使用许可及免责协议》" in mg and "我已阅读、理解并同意《软件使用许可及免责协议》" in mg
       and "第一步：阅读并同意《软件使用许可及免责协议》" in mg,
       "首次向导第 1 步要求阅读并勾选同意软件使用许可及免责协议")
    ok("class SetupWizardDialog(QDialog):" in mg
       and 'self._steps = ["notice", "account", "classes", "deploy"]' in mg,
       "首次使用向导四步：使用须知 → 管理员账号密码 → 创建班级 → 部署学生机")
    ok('path == "setup_account"' in mg or "/api/setup_account" in mg,
       "向导调用 /api/setup_account 设置账号与密码")
    ok("def _fill_initial_pw(self):" in mg and "/etc/labprotect/initial-password" in mg,
       "向导支持一键填入本机初始密码")
    ok("def _add_class(self):" in mg and "def _del_class(self):" in mg
       and "默认班级（新装学生机自动归入）" in mg,
       "向导支持添加/删除班级并指定默认班级")
    ok('setup_info.get("need_setup")' in mg and "SetupWizardDialog(setup_info)" in mg
       and 'LoginDialog(username=setup_info.get("admin_user") or "admin")' in mg,
       "启动时按 setup_state 进入向导或登录窗（登录窗带管理员账号）")
    ok("self.user = QLineEdit()" in mg and 'json={"username": user, "password": pw}' in mg,
       "登录窗新增管理员账号输入并随密码一起提交")

    ok('if [ "$1" = "--reset-password" ]' in sm and "reset_password.py" in sm
       and "sudo labprotect-manager --reset-password" in sm,
       "启动器支持 sudo labprotect-manager --reset-password")
    ok("def reset_admin_password(" in rp and "pw_initial','1'" in rp
       and "def candidate_dbs(" in rp and "def _write_password_file(" in rp,
       "reset_password.py：更新 admin_pw、置 pw_initial=1 并写初始密码文件")
    ok("首次使用" in pi and "初始化向导" in pi and "--reset-password" in ins
       and "首次打开管理端" in ins,
       "安装脚本提示首次初始化向导与忘记密码重置方法")


def part_api():
    print("\n[2. 真实临时服务端：初始化状态/改密/建班/老库升级兼容]")
    wd = os.path.join(_TMP, "srv_a")
    data = os.path.join(_TMP, "srv_a_data")
    port = _PORT + 1
    proc, base = start_server(wd, data, port)
    try:
        ok(api(base, "GET", "/api/health")[0] == 200, "临时服务端启动成功")
        pw0 = initial_pw(data)
        ok(len(pw0) >= 8, "新库生成随机初始密码", pw0[:2] + "***")
        st, d = api(base, "POST", "/api/login", {"username": "admin", "password": pw0})
        ok(st == 200 and d.get("ok") and d.get("using_default_pw") is True
           and d.get("admin_user") == "admin",
           "初始密码可登录且标记 using_default_pw", d.get("admin_user"))
        st, d = api(base, "GET", "/api/setup_state")
        ok(st == 200 and d.get("need_setup") is True and d.get("account_done") is False
           and d.get("admin_user") == "admin",
           "新装 setup_state：需要向导、账号未设置", d)

        # 错误路径
        st, d = api(base, "POST", "/api/setup_account",
                    {"username": "teacher01", "old_password": "wrong", "new_password": "Kylin2026abc"})
        ok((not d.get("ok")) and "初始密码不正确" in str(d.get("error")),
           "初始密码错误被拒绝", d.get("error"))
        st, d = api(base, "POST", "/api/setup_account",
                    {"username": "teacher01", "old_password": pw0, "new_password": "12345678"})
        ok((not d.get("ok")) and ("字母" in str(d.get("error")) or "密码" in str(d.get("error"))),
           "弱密码（纯数字/过短）被拒绝", d.get("error"))
        st, d = api(base, "POST", "/api/setup_account",
                    {"username": "x", "old_password": pw0, "new_password": "Kylin2026abc"})
        ok((not d.get("ok")) and "管理员账号" in str(d.get("error")),
           "管理员账号过短被拒绝", d.get("error"))
        st, d = api(base, "POST", "/api/setup_account",
                    {"username": "teacher01", "old_password": pw0, "new_password": pw0})
        ok((not d.get("ok")), "新密码与初始密码相同被拒绝", d.get("error"))

        st, d = api(base, "POST", "/api/setup_account",
                    {"username": "teacher01", "old_password": pw0, "new_password": "Kylin2026abc"})
        tok = (d or {}).get("token", "")
        ok(st == 200 and d.get("ok") and bool(tok) and d.get("admin_user") == "teacher01",
           "合法初始密码 + 新账号密码设置成功并返回会话令牌")
        st, d = api(base, "POST", "/api/setup_account",
                    {"username": "teacher02", "old_password": "Kylin2026abc",
                     "new_password": "Another2026xy"})
        ok(st == 403 and not d.get("ok"),
           "账号密码设置后不能再次调用 setup_account 覆盖", st)
        st, d = api(base, "GET", "/api/setup_state")
        ok(d.get("need_setup") is True and d.get("account_done") is True
           and d.get("admin_user") == "teacher01",
           "改密后仍需要完成建班（account_done=True, need_setup=True）", d)

        st, d = api(base, "POST", "/api/login", {"username": "admin", "password": "Kylin2026abc"})
        ok(not d.get("ok") and "账号或密码" in str(d.get("error")),
           "旧账号 admin 不能登录", d.get("error"))
        st, d = api(base, "POST", "/api/login", {"username": "teacher01", "password": pw0})
        ok(not d.get("ok"), "初始密码失效", d.get("error"))
        st, d = api(base, "POST", "/api/login", {"username": "teacher01", "password": "Kylin2026abc"})
        token = (d or {}).get("token", "")
        ok(st == 200 and d.get("ok") and d.get("using_default_pw") is False and token,
           "新账号 + 新密码登录成功（不再提示初始密码）")
        st, d = api(base, "POST", "/api/login", {"password": "Kylin2026abc"})
        ok(st == 200 and d.get("ok"),
           "只传密码的老调用仍兼容（接口向后兼容）")

        # setup_finish 校验
        st, d = api(base, "POST", "/api/setup_finish",
                    {"agree": True, "classes": ["高一(1)班"], "default_room": "高一(1)班"})
        ok(st == 401, "setup_finish 无令牌被拒绝", st)
        st, d = api(base, "POST", "/api/setup_finish",
                    {"agree": False, "classes": ["高一(1)班"], "default_room": "高一(1)班"},
                    token=token)
        ok(st == 400 and "协议" in str(d.get("error")),
           "未同意软件使用许可及免责协议不能完成初始化", d.get("error"))
        st, d = api(base, "POST", "/api/setup_finish",
                    {"agree": True, "classes": [], "default_room": ""}, token=token)
        ok(st == 400 and "班级" in str(d.get("error")),
           "未创建班级不能完成初始化", d.get("error"))
        st, d = api(base, "POST", "/api/setup_finish",
                    {"agree": True, "classes": ["高一(1)班", "计算机1班", "高一(1)班"],
                     "default_room": "计算机1班", "auto_install": False}, token=token)
        ok(st == 200 and d.get("ok") and d.get("classes") == ["高一(1)班", "计算机1班"]
           and d.get("default_room") == "计算机1班",
           "完成初始化：班级去重、保存默认班级", d)
        st, d = api(base, "GET", "/api/setup_state")
        ok(d.get("need_setup") is False and d.get("account_done") is True,
           "初始化完成后 setup_state: need_setup=False", d)
        st, d = api(base, "GET", "/api/net_info", token=token)
        ok(d.get("room_default") == "计算机1班" and d.get("auto_install") is False,
           "默认功能室与自动接入开关已生效", (d.get("room_default"), d.get("auto_install")))
        st, d = api(base, "GET", "/api/audit", token=token) if False else (0, None)
        # 审计记录直接查库确认（/api/audit 需要签名参数，不在这里展开）
        conn = sqlite3.connect(os.path.join(data, "manager.db"))
        rows = [r[0] for r in conn.execute("SELECT event FROM audit").fetchall()]
        kv = dict(conn.execute("SELECT key,value FROM settings").fetchall())
        conn.close()
        ok("首次初始化：设置管理员账号密码" in rows and "首次初始化完成" in rows
           and kv.get("setup_done") == "1" and kv.get("disclaimer_version") == "5"
           and bool(kv.get("disclaimer_agreed_at")),
           "审计记录初始化事件，保存 setup_done/须知同意版本与时间")
    finally:
        stop_server(proc)

    # ---- 老库升级：没有 setup_done 键、已改过密码 → 不应进入向导 ----
    print("\n[2b. 老版本数据库升级：不打扰已初始化用户]")
    wd2 = os.path.join(_TMP, "srv_old")
    data2 = os.path.join(_TMP, "srv_old_data")
    os.makedirs(data2, exist_ok=True)
    sys.path.insert(0, os.path.join(MGR, "common"))
    from security import make_hash
    conn = sqlite3.connect(os.path.join(data2, "manager.db"))
    conn.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO settings VALUES('admin_pw',?)", (make_hash("OldPass2026x"),))
    conn.execute("INSERT INTO settings VALUES('pw_initial','0')")
    conn.execute("INSERT INTO settings VALUES('default_room','机房2')")
    conn.commit()
    conn.close()
    proc, base = start_server(wd2, data2, _PORT + 2)
    try:
        st, d = api(base, "GET", "/api/setup_state")
        ok(st == 200 and d.get("need_setup") is False,
           "老库（无 setup_done、已改过密码）不进入首次向导", d)
        st, d = api(base, "POST", "/api/login", {"username": "admin", "password": "OldPass2026x"})
        ok(st == 200 and d.get("ok") and d.get("using_default_pw") is False,
           "老库原账号 admin + 原密码照常登录")
        # 老库仍使用初始密码 → 升级后应进入向导改密
        conn = sqlite3.connect(os.path.join(data2, "manager.db"))
        conn.execute("INSERT OR REPLACE INTO settings VALUES('pw_initial','1')")
        conn.commit()
        conn.close()
        st, d = api(base, "GET", "/api/setup_state")
        ok(d.get("need_setup") is True and d.get("account_done") is False,
           "老库仍用初始密码时升级后进入向导弹改密", d)
    finally:
        stop_server(proc)

    # ---- 重置密码脚本 ----
    print("\n[2c. 重置管理员密码（忘记密码）]")
    wd3 = os.path.join(_TMP, "srv_rst")
    data3 = os.path.join(_TMP, "srv_rst_data")
    proc, base = start_server(wd3, data3, _PORT + 3)
    try:
        pw0 = initial_pw(data3)
        st, d = api(base, "POST", "/api/setup_account",
                    {"username": "teacher01", "old_password": pw0, "new_password": "Kylin2026abc"})
        tok = (d or {}).get("token", "")
        api(base, "POST", "/api/setup_finish",
            {"agree": True, "classes": ["机房1"], "default_room": "机房1"}, token=tok)
        pw_file = os.path.join(_TMP, "reset_out_pw")
        r = subprocess.run(["/usr/bin/python3", os.path.join(MGR, "reset_password.py"),
                            "--db", os.path.join(data3, "manager.db"), "--file", pw_file],
                           capture_output=True, text=True, timeout=15)
        out = r.stdout + r.stderr
        m = re.search(r"新临时密码：([A-Za-z0-9]+)", out)
        newpw = m.group(1) if m else ""
        ok(r.returncode == 0 and len(newpw) == 10, "reset_password.py 生成 10 位临时密码", newpw[:2] + "***")
        ok(os.path.isfile(pw_file) and open(pw_file, encoding="utf-8").read().strip() == newpw,
           "临时密码写入初始密码文件（供向导一键填入）")
        st, d = api(base, "GET", "/api/setup_state")
        ok(d.get("need_setup") is True and d.get("account_done") is False,
           "重置后重新需要进入首次向导（account_done=False）", d)
        st, d = api(base, "POST", "/api/login", {"username": "teacher01", "password": "Kylin2026abc"})
        ok(not d.get("ok"), "旧密码已失效", d.get("error"))
        st, d = api(base, "POST", "/api/login", {"username": "teacher01", "password": newpw})
        ok(st == 200 and d.get("ok") and d.get("using_default_pw") is True,
           "新临时密码可登录且标记 using_default_pw（随后向导改密）")
    finally:
        stop_server(proc)


def part_ui():
    print("\n[3. 向导界面端到端（真实服务端 + 离屏渲染）]")
    from PyQt5.QtWidgets import QDialog, QApplication, QMessageBox
    QMessageBox.critical = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.Ok)
    QMessageBox.information = staticmethod(lambda *a, **k: QMessageBox.Ok)
    import manager as m

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    wd = os.path.join(_TMP, "srv_ui")
    data = os.path.join(_TMP, "srv_ui_data")
    port = _PORT + 4
    proc, base = start_server(wd, data, port)
    m.BASE = base
    try:
        pw0 = initial_pw(data)
        st, info = api(base, "GET", "/api/setup_state")
        w = m.SetupWizardDialog(info)
        w.show()
        for _ in range(5):
            app.processEvents()
        ok(w._steps == ["notice", "account", "classes", "deploy"] and w._step_i == 0,
           "向导启动停在第 1 步（软件使用许可及免责协议）")
        ok(w.next_btn.isEnabled() is False,
           "未勾选同意《软件使用许可及免责协议》时「下一步」不可点")
        _nt = w.notice_txt.toPlainText()
        ok(len(_nt) > 500 and "软件开源许可（GPL-3.0）" in _nt
           and "数据与还原" in _nt and "第三方开源组件" in _nt
           and ("对应的源代码" in _nt or "对应源代码" in _nt),
           "第 1 步完整显示 GPL-3.0 开源许可 + 第三方组件说明 + 使用提示", len(_nt))
        ok("软件使用许可及免责协议" in w.agree_cb.text(),
           "勾选框明确为同意《软件使用许可及免责协议》", w.agree_cb.text())
        from PyQt5.QtWidgets import QTextEdit as _QTE
        _lic = m.make_license_dialog()
        _ed = _lic.findChild(_QTE)
        ok(_ed is not None and _ed.isReadOnly()
           and "软件开源许可（GPL-3.0）" in _ed.toPlainText()
           and "对应源代码" in _ed.toPlainText(),
           "设置页协议查看窗与向导使用同一份全文（只读）")
        _lic.close()
        _lic.deleteLater()
        w.grab().save(os.path.join(_TMP, "wizard_step1.png"))
        w.agree_cb.setChecked(True)
        app.processEvents()
        ok(w.next_btn.isEnabled() is True, "勾选同意后「下一步」可点")

        w._next()
        app.processEvents()
        ok(w._step_i == 1 and w.setup_box.isVisibleTo(w) and not w.verify_box.isVisibleTo(w),
           "进入第 2 步：设置管理员账号和密码")
        # 网络错误/校验错误
        w.old_pw_edit.setText("wrong-old")
        w.new_pw_edit.setText("Kylin2026abc")
        w.new_pw2_edit.setText("Kylin2026abc")
        w._next()
        ok(w._step_i == 1 and "初始密码不正确" in w.err_lbl.text(),
           "初始密码错误留在本步并提示", w.err_lbl.text())
        # 管理端进程与临时服务端共用同一个数据目录（真实环境也是如此）
        with open(os.path.join(os.environ["LABPROTECT_DATA"], "initial-password"), "w",
                  encoding="utf-8") as _f:
            _f.write(pw0 + "\n")
        w._fill_initial_pw()
        ok(w.old_pw_edit.text() == pw0, "「填入本机初始密码」读取数据目录 initial-password")
        w.new_pw_edit.setText("short1")
        w.new_pw2_edit.setText("short1")
        w._next()
        ok(w._step_i == 1 and w.err_lbl.text() != "", "弱密码本地拦截提示", w.err_lbl.text())
        w.user_edit.setText("teacher01")
        w.new_pw_edit.setText("Kylin2026abc")
        w.new_pw2_edit.setText("Kylin2026abc")
        w.grab().save(os.path.join(_TMP, "wizard_step2.png"))
        w._next()
        app.processEvents()
        ok(w._step_i == 2 and w._account_done is True and bool(m.SESSION.get("token")),
           "设置账号密码成功进入第 3 步（创建班级）", m.SESSION.get("user"))
        ok([w.cls_list.item(i).text() for i in range(w.cls_list.count())] == ["机房1"],
           "班级列表预置「机房1」")
        w.cls_edit.setText("高一(1)班、计算机1班")
        w._add_class()
        ok(w._classes == ["机房1", "高一(1)班", "计算机1班"]
           and w.cls_list.count() == 3 and w.cls_edit.text() == "",
           "支持一次添加多个班级（分隔符/顿号）", w._classes)
        w.cls_edit.setText("机房1")
        w._add_class()
        ok(w._classes.count("机房1") == 1 and "已存在" in w.err_lbl.text(),
           "重复班级不重复添加并提示", w.err_lbl.text())
        w.cls_list.setCurrentRow(0)
        w._del_class()
        ok(w._classes == ["高一(1)班", "计算机1班"] and w._default_room == "高一(1)班",
           "删除默认班级后默认自动落到第一个", (w._classes, w._default_room))
        w.room_combo.setCurrentText("计算机1班")
        ok(w._default_room == "计算机1班", "可指定默认班级")
        w.grab().save(os.path.join(_TMP, "wizard_step3.png"))
        w._next()
        app.processEvents()
        ok(w._step_i == 3, "进入第 4 步（部署学生机并完成）")
        ok("teacher01" in w.dep_user_lbl.text() and "计算机1班" in w.dep_room_lbl.text()
           and "共 2 个班级" in w.dep_room_lbl.text(),
           "完成页显示管理员账号、默认班级与班级列表", w.dep_room_lbl.text())
        ok(w.dep_addr_lbl.text() != "—", "完成页显示管理端地址或明确的未检测到提示",
           w.dep_addr_lbl.text())
        w.grab().save(os.path.join(_TMP, "wizard_step4.png"))
        w._next()
        app.processEvents()
        ok(w.result() == QDialog.Accepted, "点击「完成并进入管理端」向导接受")
        st, state = api(base, "GET", "/api/setup_state")
        st2, ni = api(base, "GET", "/api/net_info", token=m.SESSION.get("token", ""))
        ok(state.get("need_setup") is False and ni.get("room_default") == "计算机1班"
           and ni.get("auto_install") is True,
           "服务端已保存默认班级与自动接入开关，向导不再触发",
           (state.get("need_setup"), ni.get("room_default"), ni.get("auto_install")))

        # ---- 登录窗：账号 + 密码 ----
        print("\n[4. 登录窗账号 + 密码]")
        m.SESSION["token"] = ""
        # 先成功登录一次（同时清零失败计数，避免后续两次错误触发锁定）
        d3 = m.LoginDialog(username="teacher01")
        d3.user.setText("teacher01")
        d3.pw.setText("Kylin2026abc")
        d3.try_login()
        ok(d3.result() == QDialog.Accepted and bool(m.SESSION.get("token"))
           and m.SESSION.get("user") == "teacher01" and m.SESSION.get("using_default_pw") is False,
           "正确账号密码登录成功并写入会话")
        m.SESSION["token"] = ""
        d1 = m.LoginDialog(username="teacher01")
        ok(d1.user.text() == "teacher01" and d1.size().height() > 300,
           "登录窗带管理员账号并预填")
        d1.user.setText("admin")
        d1.pw.setText("Kylin2026abc")
        d1.try_login()
        ok(d1.result() != QDialog.Accepted and "账号或密码" in d1.err.text(),
           "账号不匹配提示「账号或密码错误」且不登录", d1.err.text())
        d2 = m.LoginDialog(username="teacher01")
        d2.user.setText("teacher01")
        d2.pw.setText("wrong-pass-1")
        d2.try_login()
        ok(d2.result() != QDialog.Accepted and "账号或密码" in d2.err.text(),
           "密码错误内联提示", d2.err.text())
        try:
            d1.close(); d2.close(); d3.close()
        except Exception:
            pass
    finally:
        stop_server(proc)

    # ---- 向导中途关闭后重新打开（账号已设置、未完成建班）：验证密码后继续 ----
    print("\n[5. 向导中途关闭重进：验证管理员身份后继续建班]")
    wd = os.path.join(_TMP, "srv_ui2")
    data = os.path.join(_TMP, "srv_ui2_data")
    port = _PORT + 5
    proc, base = start_server(wd, data, port)
    m.BASE = base
    try:
        pw0 = initial_pw(data)
        st, d = api(base, "POST", "/api/setup_account",
                    {"username": "teacher02", "old_password": pw0, "new_password": "Kylin2026xyz"})
        st, info = api(base, "GET", "/api/setup_state")
        ok(info.get("need_setup") is True and info.get("account_done") is True,
           "模拟完成改密后中途关闭：account_done=True、setup_done=0", info)
        w = m.SetupWizardDialog(info)
        w.show()
        for _ in range(4):
            app.processEvents()
        w.agree_cb.setChecked(True)
        w._next()
        app.processEvents()
        ok(w._step_i == 1 and w.verify_box.isVisibleTo(w) and not w.setup_box.isVisibleTo(w),
           "重进向导第 2 步切换为「验证管理员身份」")
        w.verify_pw_edit.setText("bad-pass-1")
        w._next()
        ok(w._step_i == 1 and "账号或密码" in w.err_lbl.text(),
           "验证密码错误停留并提示", w.err_lbl.text())
        w.verify_pw_edit.setText("Kylin2026xyz")
        w._next()
        app.processEvents()
        ok(w._step_i == 2 and bool(w._token), "验证通过进入建班步骤")
        w.cls_edit.setText("计算机2班")
        w._add_class()
        w.room_combo.setCurrentText("计算机2班")
        w._next()
        w._next()
        app.processEvents()
        ok(w.result() == QDialog.Accepted, "续接初始化完成并接受")
        st, state = api(base, "GET", "/api/setup_state")
        ok(state.get("need_setup") is False, "服务端初始化完成", state)
    finally:
        stop_server(proc)

    # ---- 备份向导截图 ----
    try:
        os.makedirs(os.path.join(ROOT, "dist", "资料"), exist_ok=True)
        for i in (1, 2, 3, 4):
            src = os.path.join(_TMP, "wizard_step%d.png" % i)
            if os.path.isfile(src):
                shutil.copy2(src, "/tmp/lp_setup_wizard_step%d.png" % i)
    except Exception:
        pass


def main():
    print("3.1.123 管理端首次安装初始化向导自检")
    part_static()
    part_api()
    part_ui()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
