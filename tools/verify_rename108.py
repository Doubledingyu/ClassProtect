#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""1.0.8 自检：软件更名为「课堂管理系统（ClassProtect）」。

覆盖：
  1. 界面/常量：管理端 SOFTWARE_NAME、窗口标题、关于窗口、免责声明、首次向导；学生端悬浮栏；安装向导/安装脚本；
  2. 旧名清理：源码/打包树/README/开源说明/第三方声明/使用手册/帮助页 不再出现旧中文名与旧英文名（迁移代码除外）；
  3. 打包命名：build.sh 输出安装包名为 课堂管理端/课堂客户端/课堂管理系统，版本 1.0.8；DEBIAN/control 描述；
  4. Windows 客户端：快捷方式 ClassProtect-*、使用说明与版本号 1.0.8；
  5. 数据目录迁移：桌面临时目录下旧「机房还原」自动改名成「课堂管理系统」，已保存文件不丢。
"""
import os, sys, tempfile, shutil, re

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
_TMP = tempfile.mkdtemp(prefix="lp_rename108_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_PORT"] = "18467"
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
AGT = os.path.join(ROOT, "agent")
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
MGT = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
DIST = os.path.join(ROOT, "dist")
sys.path.insert(0, MGR)
sys.path.insert(0, CLI)

OLD = "机房" + "还原"          # 自检里用拼接，避免自检源码本身命中旧名
OLD2 = "机房" + "系统还原"
OLD_EN = "Lab" + "Protect"
PASS = 0
FAIL = 0


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s  %s" % (name, str(detail)[:200]))


def read(p):
    return open(p, encoding="utf-8").read()


def part_static():
    print("\n[1. 静态检查：界面名称、文档与打包命名]")
    mg = read(os.path.join(MGR, "manager.py"))
    ok('SOFTWARE_NAME = "课堂管理系统（ClassProtect）"' in mg, "管理端 SOFTWARE_NAME=课堂管理系统（ClassProtect）")
    ok('setWindowTitle("课堂管理端 - 登录")' in mg and 'setWindowTitle("关于 课堂管理系统")' in mg,
       "管理端登录窗标题/关于窗口标题为新名")
    ok("课堂管理系统 软件使用许可及免责协议" in mg, "免责声明标题为新名")
    ok("欢迎使用课堂管理系统" in mg, "首次使用向导欢迎语为新名")
    ok('self.setWindowTitle("课堂管理系统")' in mg, "主窗口标题为新名")
    srv = read(os.path.join(MGR, "server.py"))
    ok("课堂管理系统" in srv and "课堂管理端" not in srv.split("def ")[0], "服务端提示文案为新名")
    sb = read(os.path.join(CLI, "studentbar.py"))
    ok("课堂管理系统" in sb or "课堂客户端" in sb, "学生端悬浮栏使用新名")
    ok("课堂管理系统" in read(os.path.join(CLI, "agent.py")), "学生端 agent 提示使用新名")
    ins = read(os.path.join(ROOT, "installer", "install.sh"))
    ig = read(os.path.join(ROOT, "installer", "install_gui.py"))
    ok("ClassProtect" in ins and "课堂管理系统" in ins and "ClassProtect" in ig, "安装脚本/安装向导为新名 ClassProtect")

    # 旧名清理：源码 + 文档（迁移代码行除外；1.0.8 更名说明与 CHANGELOG 提及旧名属正常）
    def residue(paths, allow_old=True):
        bad = []
        for p in paths:
            if not os.path.isfile(p):
                continue
            for i, line in enumerate(read(p).splitlines(), 1):
                if OLD in line or OLD2 in line:
                    if allow_old and ("os.rename" in line or "迁移" in line or "改名" in line or "_old_" in line):
                        continue
                    bad.append("%s:%d" % (os.path.relpath(p, ROOT), i))
                if OLD_EN in line:
                    bad.append("%s:%d(EN)" % (os.path.relpath(p, ROOT), i))
        return bad

    src_files = []
    for d in ("agent", "manager", "installer", "windows_client", "tools"):
        for fn in sorted(os.listdir(os.path.join(ROOT, d))):
            if fn.endswith((".py", ".sh")) and fn != "verify_rename108.py":
                src_files.append(os.path.join(ROOT, d, fn))
    src_files += [os.path.join(ROOT, "build.sh"), os.path.join(ROOT, "README.md"), os.path.join(ROOT, "OPEN_SOURCE.md"),
                  os.path.join(MGR, "THIRD_PARTY_NOTICES.txt")]
    bad = residue(src_files)
    ok(not bad, "源码/脚本/README/开源说明/第三方声明 无旧名残留", bad[:5])

    docs = [os.path.join(DIST, "资料", "课堂管理系统_使用手册.md"), os.path.join(DIST, "资料", "课堂管理系统_使用手册.html")]
    for tree in (CLI, MGT):
        docs += [os.path.join(tree, "README.md"), os.path.join(tree, "THIRD_PARTY_NOTICES.txt"),
                 os.path.join(tree, "assets", "help", "index.html")]
    bad = [x for x in residue(docs, allow_old=True)]
    # 使用手册里「旧『机房还原』目录」说明属正常，剔除含“旧”的说明行
    bad2 = []
    for x in bad:
        p, ln = x.split(":")[0], int(x.split(":")[1].replace("(EN)", ""))
        line = read(os.path.join(ROOT, p)).splitlines()[ln - 1]
        if "旧" in line or "迁移" in line or "更名" in line:
            continue
        bad2.append(x)
    ok(not bad2, "README/开源说明/第三方声明/使用手册/帮助页 无旧名残留（保留迁移说明）", bad2[:5])
    ok("课堂管理系统（ClassProtect）" in read(os.path.join(ROOT, "README.md")), "README 标题/正文使用新名")

    # 打包命名与版本
    bsh = read(os.path.join(ROOT, "build.sh"))
    ok('VER="1.0.8"' in bsh, "build.sh VER=1.0.8")
    ok('CDEB="$DIST/课堂客户端_${VER}_双击安装.deb"' in bsh
       and 'MDEB="$DIST/课堂管理端_${VER}_双击安装.deb"' in bsh
       and 'RUN="$DIST/课堂管理系统_${VER}_一键安装包.run"' in bsh,
       "安装包产物名改为 课堂客户端/课堂管理端/课堂管理系统")
    ok("verify_rename108.py" in bsh, "build.sh 自检段接入 verify_rename108")
    ctl = read(os.path.join(ROOT, "build", "client", "DEBIAN", "control"))
    mtl = read(os.path.join(ROOT, "build", "manager", "DEBIAN", "control"))
    ok("课堂管理系统" in ctl and OLD not in ctl, "客户端 deb control 描述为新名")
    ok("课堂管理系统" in mtl and OLD not in mtl, "管理端 deb control 描述为新名")

    # Windows
    wsl = read(os.path.join(ROOT, "windows_client", "winsetup_lib.py"))
    ok("ClassProtect-Broadcast.lnk" in wsl and "ClassProtect-Setup.lnk" in wsl and "ClassProtect-Auto.lnk" in wsl,
       "Windows 快捷方式改名为 ClassProtect-*")
    ok("课堂管理系统" in read(os.path.join(ROOT, "windows_client", "使用说明.txt")), "Windows 使用说明为新名")
    ok(read(os.path.join(ROOT, "windows_client", "VERSION")).strip() == "1.0.8", "windows_client/VERSION=1.0.8")
    wc = read(os.path.join(ROOT, "windows_client", "wincommon.py"))
    ok('return "1.0.8"' in wc, "wincommon 默认版本 1.0.8")


def part_migration():
    print("\n[2. 桌面保存目录迁移：旧「机房还原」→「课堂管理系统」]")
    mg = read(os.path.join(MGR, "manager.py"))
    sp = read(os.path.join(MGR, "screenpen.py"))
    sv = read(os.path.join(MGR, "server.py"))
    ok("os.rename" in mg and '"课堂管理系统"' in mg and "export_dir" in mg, "manager.export_dir 含旧目录迁移逻辑")
    ok("os.rename" in sp and '"课堂管理系统"' in sp, "screenpen.export_dir 含旧目录迁移逻辑")
    ok("os.rename" in sv and '"课堂管理系统"' in sv and "学生提交" in sv, "server 提交目录含旧目录迁移逻辑")

    # 真实调用 export_dir（临时桌面目录）
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("lp_mgr_rename108", os.path.join(MGR, "manager.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        desk = os.path.join(_TMP, "桌面")
        olddir = os.path.join(desk, OLD)
        os.makedirs(olddir)
        with open(os.path.join(olddir, "作业.txt"), "w", encoding="utf-8") as f:
            f.write("homework")
        m._user_desktop = lambda: desk
        d = m.export_dir(create=False)
        ok(d == os.path.join(desk, "课堂管理系统"), "export_dir 返回新目录 桌面/课堂管理系统", d)
        ok((not os.path.isdir(olddir)) and os.path.isfile(os.path.join(d, "作业.txt")),
           "旧目录自动改名为新目录，原文件保留")
        # 再调用一次不应出错（幂等）
        d2 = m.export_dir(create=False)
        ok(d2 == d, "再次调用保持新目录（幂等）")
    except Exception as e:
        ok(False, "动态迁移测试执行失败", repr(e)[:160])


def main():
    print("1.0.8 更名为课堂管理系统（ClassProtect） 自检")
    part_static()
    part_migration()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    try:
        shutil.rmtree(_TMP, ignore_errors=True)
    except Exception:
        pass
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
