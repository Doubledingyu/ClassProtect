# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""对 deb 解包出来的真实产物做冒烟：装到机器上就是这个目录。

验证三件事：
  1. 包内自带运行时能 import 管理端（不依赖系统 python3-pyqt5）
  2. 主窗口能建起来，且"没广播就点停止广播"不再炸
  3. 服务端口 /health 报的版本与包名一致

用法: tools/smoke_deb.py <解包根目录> [端口]
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/lp_smoke/opt/labprotect-manager"
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8691
PY = os.path.join(ROOT, "vendor/bin/python3.8")
DATA = "/tmp/lp_smoke_data"

PASS = 0
FAIL = []


def ck(cond, name, detail=""):
    global PASS
    if cond:
        PASS += 1
        print("  ok   %s %s" % (name, detail))
    else:
        FAIL.append(name)
        print("  FAIL %s %s" % (name, detail))


def env():
    """按 labprotect-py 启动器的方式布置环境。

    启动器除了 PYTHONHOME，还会用 PYTHONPATH 显式挂上 vendor 的 site-packages
    ——只在 PYTHONHOME 下跑会 import 不到 PyQt5，别绕过它自己拼。
    """
    e = dict(os.environ)
    v = os.path.join(ROOT, "vendor")
    e["PYTHONHOME"] = v
    sp = os.path.join(v, "lib/python3.8/site-packages")
    old = e.get("PYTHONPATH", "")
    e["PYTHONPATH"] = sp + (":" + old if old else "")
    e["LABPROTECT_DATA"] = DATA
    e["LABPROTECT_PORT"] = str(PORT)
    e["QT_QPA_PLATFORM"] = "offscreen"
    e["NO_PROXY"] = "*"
    return e


GUI = r'''
import os, sys
sys.path.insert(0, os.environ["ROOT"])
import manager as m
m._install_excepthook()
from PyQt5.QtWidgets import QMessageBox
for _n in ("information", "warning", "critical"):
    setattr(QMessageBox, _n, staticmethod(lambda *a, **k: QMessageBox.Ok))
app = m.ManagerApp(sys.argv[:1])
app.setStyle("Fusion")
m.apply_style(app)
win = m.MainWindow()
print("APP_VER=%s" % m.APP_VER)
print("BC_NONE=%s" % (getattr(win, "_bc", "missing") is None))
try:
    win.bc_stop()
    print("BC_STOP=ok")
except Exception as e:
    print("BC_STOP=%r" % e)
# 勾选框必须是真实图片（麒麟主题下没图就渲染成空白）
from PyQt5.QtGui import QPixmap
css = app.styleSheet()
print("CHECK_PNG=%s" % ("ui-check.png" in css))
try:
    win.wall.stop()
except Exception:
    pass
print("DONE")
'''


def main():
    print("[1] 包内运行时")
    ck(os.access(PY, os.X_OK), "包内 python3.8 可执行", PY)
    r = subprocess.run([PY, "-c", "import PyQt5, requests; print('deps ok')"],
                       env=env(), capture_output=True, text=True)
    ck(r.returncode == 0 and "deps ok" in r.stdout,
       "包内 PyQt5 + requests 可用", r.stdout.strip() or r.stderr.strip()[:120])

    print("[2] 管理端界面（离屏）")
    e = env()
    e["ROOT"] = ROOT
    r = subprocess.run([PY, "-c", GUI], env=e, capture_output=True, text=True, timeout=180)
    out = r.stdout
    ck("DONE" in out, "主窗口构造完成", (r.stderr or "")[-200:])
    ck("APP_VER=3.1.29" in out, "版本号为 3.1.29", "")
    ck("BC_NONE=True" in out, "启动后 _bc 为 None", "")
    ck("BC_STOP=ok" in out, "未广播时点「停止广播」不抛异常",
       [ln for ln in out.splitlines() if ln.startswith("BC_STOP")])
    ck("CHECK_PNG=True" in out, "勾选框图标已注入 QSS", "")

    print("[3] 服务与健康检查")
    proc = subprocess.Popen([PY, os.path.join(ROOT, "server.py")], env=env(),
                            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    body = None
    for _ in range(60):
        time.sleep(0.25)
        try:
            # 用 curl 而不是 urllib：容器里 urllib 会吃到环境代理，本机回环反而连不上
            r2 = subprocess.run(
                ["curl", "-s", "--noproxy", "*", "--max-time", "2",
                 "http://127.0.0.1:%d/api/health" % PORT],
                capture_output=True, text=True)
            if r2.stdout.strip():
                body = json.loads(r2.stdout)
                break
        except Exception:
            pass
        if proc.poll() is not None:
            break
    ck(bool(body and body.get("ok")), "/api/health 返回 ok", str(body)[:120])
    ck(bool(body) and body.get("version") == "3.1.29", "服务版本为 3.1.29", str(body and body.get("version")))
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:
        proc.kill()

    print("\n%d 项通过, %d 项失败" % (PASS, len(FAIL)))
    if FAIL:
        print("失败项: " + ", ".join(FAIL))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
