#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.98 自检：修复 3.1.96 引入的「带 client_ver 心跳 → 服务端 500 → 学生端收不到任何命令」回归。

根因：server.py 的 ApiHandler._route 内在第 2272 行有 `import re`（函数级导入），
Python 编译期把 re 标记为 _route 的局部变量；v3.1.96 在心跳处理（约 1141 行）
新增 `re.fullmatch(...)`，运行时该行先于 `import re` 执行，触发
`local variable 're' referenced before assignment`，心跳返回 500，
commands 全丢 —— 表现为「学生端升到 3.1.96 后文件分发（及一切命令）收不到」。

自检内容：
  1. 静态：_route 的字节码 co_varnames 不含 re；源码不再有函数级 `import re`。
  2. 动态：启动真实服务端，注册机器并入队 receive_file，
     分别用 3.1.95（无 client_ver）/3.1.96（有 client_ver）心跳请求，
     两者都必须 200 且拿到 receive_file 命令。
"""
import os
import sys
import ast
import types
import json
import time
import shutil
import sqlite3
import tempfile
import subprocess
import signal
import urllib.request
import urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
sys.path.insert(0, MGR)
sys.path.insert(0, os.path.join(MGR, "common"))

from common.security import sign_client  # noqa: E402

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


def find_route_code(path):
    """返回 ApiHandler._route 编译后的 code object。"""
    tree = ast.parse(open(path, encoding="utf-8").read())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "ApiHandler":
            for fn in node.body:
                if isinstance(fn, ast.FunctionDef) and fn.name == "_route":
                    mod = compile(ast.Module(body=[fn], type_ignores=[]), path, "exec")
                    for c in mod.co_consts:
                        if isinstance(c, types.CodeType) and c.co_name == "_route":
                            return c
    return None


def static_checks(server_src):
    print("\n[静态检查]")
    code = find_route_code(server_src)
    ok(code is not None, "能定位 ApiHandler._route 的 code object")
    if code is None:
        return
    ok("re" not in code.co_varnames,
       "_route 不再把 re 当局部变量（否则 re.fullmatch 会未赋值即引用）",
       "co_varnames 含 re" if "re" in code.co_varnames else "clean")
    # 源码层面：client_ver 校验仍使用全局 re.fullmatch（功能不能丢）
    src = open(server_src, encoding="utf-8").read()
    ok("re.fullmatch" in src and "client_ver" in src,
       "client_ver 版本号校验逻辑仍在（不能因修 bug 把功能删掉）")


def start_server(workdir, data, port):
    env = dict(os.environ, LABPROTECT_DATA=data, LABPROTECT_PORT=str(port), NO_PROXY="*")
    srv = os.path.join(workdir, "server.py")
    log = open(os.path.join(workdir, "selfcheck_srv.log"), "w")
    p = subprocess.Popen(["/usr/bin/python3", srv], env=env, stdout=log, stderr=subprocess.STDOUT)
    return p, log


def post(base, path, body, headers=None):
    data = json.dumps(body).encode() if not isinstance(body, bytes) else body
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(base + path, data=data, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return -1, {"error": repr(e)}


def dynamic_checks():
    print("\n[动态检查] 真实服务端心跳下发命令")
    workdir = tempfile.mkdtemp(prefix="lp_cv98_")
    try:
        # 用当前源码 server.py + manager/common
        shutil.copy(os.path.join(MGR, "server.py"), os.path.join(workdir, "server.py"))
        shutil.copytree(os.path.join(MGR, "common"), os.path.join(workdir, "common"))
        data = os.path.join(workdir, "data")
        os.makedirs(data, exist_ok=True)
        port = 18661
        base = "http://127.0.0.1:%d" % port
        p, log = start_server(workdir, data, port)
        try:
            time.sleep(2.5)
            conn = sqlite3.connect(os.path.join(data, "manager.db"))
            conn.row_factory = sqlite3.Row
            secret = conn.execute("SELECT value FROM settings WHERE key='client_secret'").fetchone()[0]
            tok = "cv98_token"
            conn.execute(
                "INSERT INTO machines(token,hostname,ip,room,status,last_seen,sleeping) "
                "VALUES(?,?,?,?,'online',?,0)",
                (tok, "自检机", "192.168.1.60", "机房1", time.time()))
            conn.execute(
                "INSERT INTO commands(token,action,payload,created_at) VALUES(?,?,?,?)",
                (tok, "receive_file", json.dumps({"name": "test.txt"}), time.time()))
            conn.commit()
            conn.close()

            results = {}
            for label, extra in (("3.1.95", {}), ("3.1.96", {"client_ver": "3.1.96"})):
                hb = {"token": tok, "ip": "192.168.1.60", "frozen": False,
                      "sleeping": False}
                hb.update(extra)
                body = json.dumps(hb).encode()
                ts = str(int(time.time()))
                sig = sign_client(secret, tok, ts, body)
                st, resp = post(base, "/api/heartbeat", body, {"X-Ts": ts, "X-Sig": sig})
                cmds = [c.get("action") for c in (resp.get("commands") or [])]
                results[label] = (st, cmds, resp.get("error", ""))
                ok(st == 200, "%s 心跳返回 200" % label, "status=%s %s" % (st, resp.get("error", "")))
                ok("receive_file" in cmds,
                   "%s 心跳能拿到文件分发命令" % label, "commands=%s" % cmds)

            ok(results["3.1.95"][:2] == results["3.1.96"][:2],
               "3.1.95 / 3.1.96 心跳下发的命令一致（不再因 client_ver 丢命令）")
        finally:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()
            log.close()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def main():
    print("=== 3.1.98 client_ver 心跳回归自检 ===")
    static_checks(os.path.join(MGR, "server.py"))
    dynamic_checks()
    print("\n结果: PASS=%d FAIL=%d" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
