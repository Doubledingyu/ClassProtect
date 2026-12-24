#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""版本号同步自检（1.0.x 正式版本线）：各处版本号一致、旧版学生端兼容判断正确。

覆盖：
  1. build.sh VER、两端打包树 VERSION、DEBIAN/control、manager/server 默认版本均为 1.0.0；
  2. dist 下 1.0.0 管理端/客户端 deb 与一键安装包存在，deb Version 字段为 1.0.0；
  3. 学生端版本比较：1.0.0/1.x 对旧版门槛 (3,1,96) 视为满足，3.1.95 等旧版仍判旧；
  4. 管理端提示文案、安装器标题/横幅、README、使用手册与包内帮助同步为 1.0.0。
"""
import os
import subprocess
import sys
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
_TMP = tempfile.mkdtemp(prefix="lp_ver100_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_PORT"] = "18467"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
MGR_TREE = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
CLI_TREE = os.path.join(ROOT, "build", "client", "opt", "labprotect")
DIST = os.path.join(ROOT, "dist")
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


def _cur_ver():
    bs = open(os.path.join(ROOT, "build.sh"), encoding="utf-8").read()
    import re as _re
    m = _re.search(r'^VER="([^"]+)"', bs, _re.M)
    return m.group(1) if m else ""


def part_version():
    import re as _re
    VER = _cur_ver()
    print("\n[1. 版本号 %s 全链路一致]" % VER)
    bs = open(os.path.join(ROOT, "build.sh"), encoding="utf-8").read()
    ok(bool(_re.fullmatch(r"1\.0\.\d+", VER)) and ('VER="%s"' % VER) in bs,
       "build.sh VER=%s（1.0.x 正式版本线）" % VER, VER)
    for label, tree in (("管理端", MGR_TREE), ("客户端", CLI_TREE)):
        vp = os.path.join(tree, "VERSION")
        v = open(vp, encoding="utf-8").read().strip() if os.path.isfile(vp) else ""
        ok(v == VER, "%s打包树 VERSION=%s" % (label, VER), v)
        cp = open(os.path.join(ROOT, "build", "manager" if label == "管理端" else "client",
                               "DEBIAN", "control"), encoding="utf-8").read()
        ok("Version: %s" % VER in cp, "%s DEBIAN/control Version=%s" % (label, VER))
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()
    ok('def _read_app_ver(default="%s"):' % VER in mg
       and 'def _read_version(default="%s"):' % VER in sv,
       "manager.py/server.py 读取 VERSION 的默认值为当前版本 %s" % VER)

    print("\n[2. %s 安装包与 deb 版本字段]" % VER)
    mdeb = os.path.join(DIST, "机房还原管理端_%s_双击安装.deb" % VER)
    cdeb = os.path.join(DIST, "机房还原客户端_%s_双击安装.deb" % VER)
    run = os.path.join(DIST, "机房还原软件_%s_一键安装包.run" % VER)
    ok(os.path.isfile(mdeb), "存在 机房还原管理端_%s_双击安装.deb" % VER)
    ok(os.path.isfile(cdeb), "存在 机房还原客户端_%s_双击安装.deb" % VER)
    ok(os.path.isfile(run), "存在 机房还原软件_%s_一键安装包.run" % VER)
    for label, deb in (("管理端", mdeb), ("客户端", cdeb)):
        ver = ""
        if os.path.isfile(deb):
            try:
                ver = subprocess.run(["dpkg-deb", "-f", deb, "Version"],
                                     capture_output=True, text=True, timeout=10).stdout.strip()
            except Exception:
                ver = ""
        ok(ver == VER, "%s deb Version 字段为 %s" % (label, VER), ver)


def part_compat():
    print("\n[3. 版本比较兼容（1.x 新版本线 vs 旧版 3.1.x）]")
    import manager as mgr
    ok(mgr._client_ver_ge("1.0.0", (3, 1, 96)) is True
       and mgr._client_ver_ge("1.2.3", (3, 1, 96)) is True,
       "1.0.0 / 1.2.3 学生端对旧版门槛 (3,1,96) 视为已升级（不再误报旧版）")
    ok(mgr._client_ver_ge("3.1.96", (3, 1, 96)) is True
       and mgr._client_ver_ge("3.1.100", (3, 1, 96)) is True
       and mgr._client_ver_ge("3.2.0", (3, 1, 96)) is True,
       "旧版本线 3.1.96/3.1.100/3.2.0 仍视为已升级")
    ok(mgr._client_ver_ge("3.1.95", (3, 1, 96)) is False
       and mgr._client_ver_ge("3.1.89", (3, 1, 96)) is False
       and mgr._client_ver_ge("0.9.9", (3, 1, 96)) is False
       and mgr._client_ver_ge("", (3, 1, 96)) is False
       and mgr._client_ver_ge("unknown", (3, 1, 96)) is False,
       "3.1.95/3.1.89/0.9.9/未知版本仍判为旧版")
    VER = _cur_ver()
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    ok("需要学生端 %s（或旧版 3.1.96）及以上" in mg
       and "建议先用 %s 客户端升级这些学生机" in mg
       and "版本未知/低于 %s（旧版低于 3.1.90）" in mg
       and "升级到 %s 客户端" in mg
       and "需要学生端 3.1.96 及以上" not in mg
       and "低于 3.1.49" not in mg,
       "管理端旧版提示文案改为按当前版本 %s 显示（兼容旧版 3.1.96 说明）" % VER)


def part_texts():
    print("\n[4. 安装器 / README / 手册 / 帮助同步当前版本]")
    for rel in ("installer/install.sh", "installer/run-header.sh", "installer/install_gui.py"):
        t = open(os.path.join(ROOT, rel), encoding="utf-8").read()
        ok("LabProtect 1.0" in t and "LabProtect 3.1" not in t
           and "软件 3.1 安装向导" not in t,
           "%s 标题/横幅已改为 1.0" % rel)
    VER = _cur_ver()
    rd = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    ok(("当前正式版本：**%s**" % VER) in rd
       and ("机房还原管理端_%s_双击安装.deb" % VER) in rd,
       "README 写明当前正式版本 %s 与安装包文件名" % VER)
    md = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.md"), encoding="utf-8").read()
    html = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.html"), encoding="utf-8").read()
    ok(("当前版本：**%s**" % VER) in md, "使用手册 md 写明当前版本 %s" % VER)
    ok("当前版本：" in html and ("<strong>%s</strong>" % VER) in html,
       "使用手册 html 写明当前版本 %s" % VER)
    for tree in (MGR_TREE, CLI_TREE):
        hp = os.path.join(tree, "assets", "help", "index.html")
        if os.path.isfile(hp):
            ht = open(hp, encoding="utf-8").read()
            ok("当前版本：" in ht and ("<strong>%s</strong>" % VER) in ht,
               "包内帮助手册写明当前版本 %s（%s）" % (VER, os.path.relpath(tree, ROOT)))


def main():
    print("版本号同步自检（1.0.x 正式版本线）")
    part_version()
    part_compat()
    part_texts()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
