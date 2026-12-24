# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""真机链路验证：配置被写坏的学生机，装上新版到底能不能自己活过来。

这个脚本就是为了解决"开发机上测得好好的，换台机器就不行"：
它不 import 被测模块的单个函数，而是**真的起管理端 + 真的起客户端进程**，
中途把配置文件写成现场那份坏值，然后看客户端能不能自己修好并注册上线。

用法: python3 tools/verify_selfheal.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = "/usr/bin/python3"
# 第一个参数可以指定"客户端代码所在的目录"：
# 传 deb 解包后的 /opt/labprotect，验的就是真正装到机器上的那份代码，
# 而不是工作区里改完还没打包的版本。
AGENT_DIR = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "agent")
def _free_port():
    """占一个空闲端口。固定端口会在连续跑两次时被上一次的残留进程占住，
    表现为"这次突然失败了"，排查半天其实是测试自己的问题。"""
    import socket as _s
    sk = _s.socket()
    sk.bind(("127.0.0.1", 0))
    port = sk.getsockname()[1]
    sk.close()
    return port


PORT = int(os.environ.get("LP_HEAL_PORT", "0")) or _free_port()
DPORT = str(PORT + 1000)

PASS = 0
FAIL = []


def ok(name, cond, detail=""):
    global PASS
    if cond:
        PASS += 1
        print("  [OK] %s%s" % (name, ("   " + str(detail)) if detail else ""))
    else:
        FAIL.append(name)
        print("  [!!] %s   %s" % (name, detail))


def main():
    work = tempfile.mkdtemp(prefix="lp_heal_")
    conf = os.path.join(work, "labprotect.conf")
    token = os.path.join(work, "token")
    auth = os.path.join(work, "auth")
    env = dict(os.environ)
    env.update({
        "LABPROTECT_DATA": work,
        "LABPROTECT_PORT": str(PORT),
        "LABPROTECT_DISCOVER_PORT": DPORT,
        "LABPROTECT_CONF": conf,
        "LABPROTECT_TOKEN_FILE": token,
        "LABPROTECT_AUTH": auth,
        "NO_PROXY": "*", "no_proxy": "*",
        "QT_QPA_PLATFORM": "offscreen",
    })

    srv = None
    ag = None
    try:
        # ---- 1. 起真实管理端 ----
        print("== 1. 启动管理端（端口 %d / 发现 %s）==" % (PORT, DPORT))
        srv = subprocess.Popen([PY, os.path.join(ROOT, "manager", "server.py")],
                               env=env, cwd=os.path.join(ROOT, "manager"),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        body = None
        for _ in range(80):
            time.sleep(0.25)
            r = subprocess.run(["curl", "-s", "--noproxy", "*", "--max-time", "2",
                                "http://127.0.0.1:%d/api/health" % PORT],
                               capture_output=True, text=True)
            if r.stdout.strip():
                body = json.loads(r.stdout)
                break
            if srv.poll() is not None:
                break
        ok("管理端起来了", bool(body and body.get("ok")), str(body)[:80])
        if not body:
            return 1

        # ---- 2. 制造"现场那份坏配置" ----
        print("\n== 2. 写入坏配置（现场原样）==")
        bad = {"server": "http://--auto", "room": "--room", "secret": "--server"}
        with open(conf, "w", encoding="utf-8") as f:
            json.dump(bad, f)
        ok("坏配置已写入", json.load(open(conf))["server"] == "http://--auto")

        # ---- 3. 起真实客户端进程 ----
        print("\n== 3. 启动客户端（不做任何手工干预）==")
        agent_dir = AGENT_DIR
        ag = subprocess.Popen([PY, os.path.join(agent_dir, "agent.py")],
                              env=env, cwd=agent_dir,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        healed = False
        for _ in range(60):
            time.sleep(0.5)
            try:
                cur = json.load(open(conf))
            except Exception:
                continue
            if cur.get("server") and "--" not in cur.get("server", ""):
                healed = True
                break
            if ag.poll() is not None:
                break
        ok("配置被自动修复（不再是 --auto）", healed,
           json.load(open(conf)) if os.path.isfile(conf) else "无配置")
        cur = json.load(open(conf)) if os.path.isfile(conf) else {}
        ok("修复后地址是合法 URL",
           str(cur.get("server", "")).startswith("http://")
           and "--" not in str(cur.get("server", "")), cur.get("server"))
        ok("功能室名不再是被写坏的 --room",
           not str(cur.get("room", "")).startswith("--"), cur.get("room"))
        ok("安装凭据已取到（自动接入默认开启）", bool(cur.get("secret")),
           "有" if cur.get("secret") else "无")

        # ---- 4. 管理端是否真的收到这台机器 ----
        print("\n== 4. 管理端能看到这台机器吗 ==")
        # /api/machines 要管理员令牌，这里直接查服务端数据库最实在
        import sqlite3
        db_file = os.path.join(work, "manager.db")
        seen = 0
        for _ in range(40):
            time.sleep(0.5)
            try:
                conn = sqlite3.connect(db_file, timeout=3)
                seen = conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0]
                conn.close()
            except Exception:
                seen = 0
            if seen:
                break
        ok("客户端已注册到管理端", seen > 0, "machines 表 %d 行" % seen)

        # ---- 5. 坏配置副本留档 ----
        ok("坏配置有备份可查", os.path.isfile(conf + ".bad"))

        # ---- 6. 手工填地址（不给密码）也要能落下配置 ----
        print("\n== 5. 手动填地址、不填密码（老师最常见的操作）==")
        ag.terminate()
        try:
            ag.wait(timeout=5)
        except Exception:
            ag.kill()
        shutil.copy(conf, conf + ".bak")
        with open(conf, "w", encoding="utf-8") as f:
            json.dump({"server": "", "room": "机房2", "secret": ""}, f)
        e2 = dict(env)
        e2["LABPROTECT_SKIP_SERVICE"] = "1"
        r = subprocess.run([PY, os.path.join(agent_dir, "labprotect-setup"),
                            "--auto", "--room", "机房2",
                            "--server", "127.0.0.1:%d" % PORT],
                           env=e2, capture_output=True, text=True, timeout=120)
        out = (r.stdout or "") + (r.stderr or "")
        cur = json.load(open(conf)) if os.path.isfile(conf) else {}
        ok("配置写入了手填地址",
           str(cur.get("server", "")).endswith(":%d" % PORT), cur.get("server"))
        ok("配置里的功能室是老师填的", cur.get("room") == "机房2", cur.get("room"))
        ok("返回码为 0（不再是 4 直接放弃）", r.returncode == 0, r.returncode)
        if r.returncode != 0:
            print("     输出：" + out.strip()[-400:])

    finally:
        for p in (ag, srv):
            if p is None:
                continue
            try:
                p.terminate()
                p.wait(timeout=6)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        shutil.rmtree(work, ignore_errors=True)

    print("\n" + "-" * 58)
    print("通过 %d 项，失败 %d 项" % (PASS, len(FAIL)))
    if FAIL:
        print("失败项: " + "、".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
