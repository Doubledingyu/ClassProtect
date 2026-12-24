#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.125/3.1.126 自检：GPL-3.0 开源发布 + 第三方开源组件声明与许可证。

覆盖：
  1. 清单文件 THIRD_PARTY_NOTICES.txt：代码来源（KWayland 协议）、随包第三方组件
     名称/版本/许可证/版权、GPL-3.0 开源与 PyQt5 相容性说明、获取源代码、外部工具；
  2. licenses/ 下许可证全文齐全且内容匹配；根 LICENSE 为 GPL-3.0 全文；README 说明许可；
  3. 自有源码（agent/、manager/、build 树、tools/、installer/）均带 SPDX GPL-3.0-only 头；
  4. 管理端协议改为 GPL-3.0 开源版（版本 4），不含与 GPL 冲突的专有限制；
  5. 两端打包树含 LICENSE、README、THIRD_PARTY_NOTICES.txt、licenses/ 与新版帮助；
  6. 使用手册（md/html）包含 GPL-3.0 开源版协议与开源组件声明；
  7. 界面：协议与第三方声明查看窗可正常构造。
"""
import hashlib
import os
import sys
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
_TMP = tempfile.mkdtemp(prefix="lp_open125_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_PORT"] = "18465"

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


def md5(path):
    try:
        return hashlib.md5(open(path, "rb").read()).hexdigest()
    except Exception:
        return ""


def part_notice():
    print("\n[1. 第三方开源组件清单 THIRD_PARTY_NOTICES.txt]")
    p = os.path.join(MGR, "THIRD_PARTY_NOTICES.txt")
    ok(os.path.isfile(p) and os.path.getsize(p) > 2000,
       "源目录存在 THIRD_PARTY_NOTICES.txt",
       os.path.getsize(p) if os.path.isfile(p) else 0)
    t = open(p, encoding="utf-8").read() if os.path.isfile(p) else ""
    ok("软件来源说明" in t and "自研" in t and "KDE KWayland" in t
       and "org_kde_kwin_fake_input" in t and "LGPL-2.1-or-later" in t
       and "Martin Gräßlin" in t and "未从其他开源项目复制源代码" in t,
       "代码来源：自研、未复制开源代码；标注 KWayland org_kde_kwin_fake_input 协议归属")
    ok("Linux 内核 UAPI" in t and "Linux-syscall-note" in t,
       "标注 Linux 输入子系统 UAPI 常量/结构来源")
    ok("本软件整体以 GPL-3.0 开源发布" in t and "LICENSE" in t
       and "GPL-3.0.txt" in t and "对应源代码" in t and "相容" in t,
       "声明整体以 GPL-3.0 开源发布，与随包 PyQt5 GPL-3.0 相容")
    ok("分发本软件或其修改版时，请遵守 GPL-3.0" in t
       and "标明修改内容与日期" in t and "不附加额外" in t
       and "若未来希望改为闭源/专有方式发布" in t
       and "商业许可" in t and "PySide2/PySide6" in t,
       "写明 GPL-3.0 分发义务与未来闭源可选路径（PyQt 商业许可 / PySide2）")
    ok("Python 运行时" in t and "3.8" in t and "PSF License Agreement" in t,
       "列出 Python 3.8 运行时（PSF License）")
    ok("PyQt5" in t and "5.15.4" in t and "GPL-3.0" in t and "Riverbank Computing" in t
       and "sip" in t,
       "列出 PyQt5 5.15.4 / sip（GPL-3.0 或商业许可，Riverbank）")
    ok("requests" in t and "2.22.0" in t and "Apache-2.0" in t
       and "urllib3" in t and "1.25.8" in t and "MIT" in t
       and "certifi" in t and "2019.11.28" in t and "MPL-2.0" in t
       and "chardet" in t and "3.0.4" in t and "LGPL-2.1" in t
       and "idna" in t and "2.8" in t and "BSD-3-Clause" in t
       and "six" in t and "1.14.0" in t and "pkg_resources" in t,
       "列出 requests/urllib3/certifi/chardet/idna/six/pkg_resources 及正确许可证")
    ok("Noto Sans CJK" in t and "SIL OFL 1.1" in t
       and "Droid Sans Fallback" in t and "Apache-2.0" in t
       and "Qt 中文翻译" in t and "qt_zh_CN.qm" in t,
       "列出随包字体（Noto CJK OFL-1.1、Droid Sans Fallback Apache-2.0）与 Qt 中文翻译")
    ok("动态链接" in t and "系统提供的 Qt5" in t,
       "说明 PyQt5 动态链接系统 Qt5（未随包复制 Qt 库）")
    ok("xdotool" in t and "BSD-3-Clause" in t and "wmctrl" in t and "GPL-2.0+" in t
       and "不随本软件分发" in t,
       "列出未随包分发的外部工具及其许可")
    ok("五、获取对应源代码与联系方式" in t and "源码包" in t and "书面要求" in t
       and "开发者：吴丁丁" in t and "13080232879" in t and "491261694@qq.com" in t
       and "微信同号" in t,
       "说明对应源代码获取方式与开发者联系方式（吴丁丁 / 电话微信 / 邮箱）")


def part_licenses():
    print("\n[2. licenses/ 许可证全文与根 LICENSE]")
    d = os.path.join(MGR, "licenses")
    expect = {
        "Python-3.8-LICENSE.txt": "A. HISTORY OF THE SOFTWARE",
        "GPL-3.0.txt": "GNU GENERAL PUBLIC LICENSE",
        "LGPL-2.1.txt": "GNU LESSER GENERAL PUBLIC LICENSE",
        "LGPL-3.0.txt": "GNU LESSER GENERAL PUBLIC LICENSE",
        "Apache-2.0.txt": "Apache License",
        "MPL-2.0.txt": "Mozilla Public License",
        "MIT.txt": "Permission is hereby granted",
        "BSD-3-Clause.txt": "Redistribution and use in source and binary forms",
        "OFL-1.1.txt": "SIL OPEN FONT LICENSE",
    }
    ok(os.path.isdir(d), "存在 licenses/ 目录")
    for fn, kw in expect.items():
        p = os.path.join(d, fn)
        ok(os.path.isfile(p) and os.path.getsize(p) > 500
           and kw in open(p, encoding="utf-8", errors="replace").read(),
           "许可证全文 %s（%s）" % (fn, kw))
    lic = os.path.join(ROOT, "LICENSE")
    lt = open(lic, encoding="utf-8").read() if os.path.isfile(lic) else ""
    ok(os.path.isfile(lic) and lt.startswith("机房还原管理系统（LabProtect）")
       and "Copyright (C) 2026 吴丁丁" in lt and "13080232879" in lt
       and "491261694@qq.com" in lt and "GPL-3.0-only" in lt
       and "GNU GENERAL PUBLIC LICENSE" in lt and "Version 3, 29 June 2007" in lt,
       "项目根目录 LICENSE：顶部为开发者版权与联系方式，下附 GPL-3.0 完整全文")
    gt = open(os.path.join(d, "GPL-3.0.txt"), encoding="utf-8").read()
    ok("GNU GENERAL PUBLIC LICENSE" in gt and "Version 3, 29 June 2007" in gt
       and "吴丁丁" not in gt,
       "licenses/GPL-3.0.txt 保持纯 GPL-3.0 许可证全文（未改写原文）")
    rd = os.path.join(ROOT, "README.md")
    rt = open(rd, encoding="utf-8").read() if os.path.isfile(rd) else ""
    ok(os.path.isfile(rd) and "GPL-3.0-only" in rt
       and "GNU General Public License version 3" in rt
       and "对应源代码" in rt and "THIRD_PARTY_NOTICES.txt" in rt
       and "org_kde_kwin_fake_input" in rt,
       "README.md 说明项目、GPL-3.0 许可、分发义务、第三方组件与代码来源")
    ok("## 作者与联系方式" in rt and "开发者：吴丁丁" in rt
       and "13080232879（微信同号）" in rt and "491261694@qq.com" in rt
       and "版权归开发者 **吴丁丁** 所有" in rt,
       "README.md 写明作者吴丁丁、电话/微信 13080232879、邮箱 491261694@qq.com")


def part_spdx():
    print("\n[3. 自有源码 GPL SPDX 文件头]")
    targets = [
        ("agent/agent.py", "agent/agent.py"),
        ("agent/x11pointer.py", "agent/x11pointer.py"),
        ("manager/manager.py", "manager/manager.py"),
        ("manager/server.py", "manager/server.py"),
        ("manager/reset_password.py", "manager/reset_password.py"),
        ("manager/common/security.py", "manager/common/security.py"),
        ("build.sh", "build.sh"),
        ("installer/install.sh", "installer/install.sh"),
        ("tools/verify_opensource125.py", "tools/verify_opensource125.py"),
        ("客户端 wlinput.py", "build/client/opt/labprotect/wlinput.py"),
        ("客户端 studentbar.py", "build/client/opt/labprotect/studentbar.py"),
        ("管理端 postinst", "build/manager/DEBIAN/postinst"),
    ]
    for label, rel in targets:
        p = os.path.join(ROOT, rel)
        head = open(p, encoding="utf-8", errors="replace").read(600) if os.path.isfile(p) else ""
        ok("SPDX-License-Identifier: GPL-3.0-only" in head
           and "Copyright (C) 2026 吴丁丁" in head,
           "%s 带 GPL-3.0 SPDX 版权头（吴丁丁）" % label)
    # 全量扫描：自有源码目录与两端打包树（排除 vendor/__pycache__/licenses/assets）
    missing = []
    for base, exclude_vendor in ((os.path.join(ROOT, "agent"), False),
                                 (os.path.join(ROOT, "manager"), False),
                                 (os.path.join(ROOT, "tools"), False),
                                 (os.path.join(ROOT, "installer"), False),
                                 (CLI_TREE, True), (MGR_TREE, True)):
        for dp, dns, fns in os.walk(base):
            dns[:] = [x for x in dns if x not in ("__pycache__", "licenses", "assets", ".runstage")]
            if exclude_vendor and "vendor" in dp.split(os.sep):
                dns[:] = []
                continue
            for fn in fns:
                if not (fn.endswith((".py", ".sh")) or fn in (
                        "labprotect-py", "labprotect-openfw", "gui-start.sh",
                        "labprotect-fix-input", "labprotect-setup", "labprotect-doctor")):
                    continue
                p = os.path.join(dp, fn)
                try:
                    head = open(p, encoding="utf-8", errors="replace").read(600)
                except Exception:
                    continue
                if "SPDX-License-Identifier: GPL-3.0-only" not in head:
                    missing.append(os.path.relpath(p, ROOT))
    ok(not missing, "全部自有 .py/.sh 源码均带 GPL-3.0-only SPDX 头", missing[:8])


def part_manager():
    print("\n[4. 管理端协议（GPL-3.0 开源版）与设置页入口]")
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    sv = open(os.path.join(MGR, "server.py"), encoding="utf-8").read()
    ok('DISCLAIMER_VERSION = "5"' in mg, "协议版本升为 5（GPL-3.0 开源版 + 开发者联系方式）")
    ok("第一部分 软件开源许可（GPL-3.0）" in mg
       and "GNU General Public License version 3（GPL-3.0）" in mg
       and "商业性分发" in mg and "完整的对应源代码" in mg
       and "不得附加 GPL-3.0 之外的额外限制" in mg
       and "licenses/GPL-3.0.txt" in mg,
       "协议第一部分改为 GPL-3.0 开源许可（自由使用/修改/分发、分发义务、许可证位置）")
    ok("第二部分 使用提示与免责说明" in mg
       and "不构成对 GPL-3.0 所授予权利的额外限制" in mg
       and "GPL-3.0 第 15、16 条" in mg
       and "第三方开源组件" in mg and "THIRD_PARTY_NOTICES.txt" in mg,
       "协议第二部分为使用提示与免责说明 + 第三方组件说明，并声明不额外限制 GPL 权利")
    ok("十、开发者与联系方式" in mg and "开发者：吴丁丁" in mg
       and "联系电话 / 微信：13080232879（微信同号）" in mg
       and "电子邮箱：491261694@qq.com" in mg
       and "版权归开发者吴丁丁所有" in mg,
       "协议写明开发者吴丁丁、电话/微信 13080232879、邮箱 491261694@qq.com")
    ok("未经权利人书面许可" not in mg and "不得复制、出租、出借、转售" not in mg
       and "反向工程、反编译、反汇编" not in mg,
       "已移除与 GPL-3.0 冲突的专有许可限制条款")
    ok("def third_party_text(" in mg and "def make_third_party_dialog(" in mg
       and "def show_third_party_dialog(" in mg
       and "查看开源组件与许可声明" in mg,
       "设置页保留「查看开源组件与许可声明」入口与查看窗")
    ok('_set_setting("disclaimer_version", "5")' in sv,
       "初始化完成记录 disclaimer_version=5")

    import manager as m
    tp = m.third_party_text()
    ok("PyQt5" in tp and "5.15.4" in tp and "GPL-3.0 开源发布" in tp
       and "org_kde_kwin_fake_input" in tp,
       "third_party_text() 能从源目录读取到完整声明", len(tp))
    from PyQt5.QtWidgets import QApplication, QTextEdit
    app = QApplication.instance() or QApplication(sys.argv[:1])
    dlg = m.make_third_party_dialog()
    ed = dlg.findChild(QTextEdit)
    ok(ed is not None and ed.isReadOnly() and "PyQt5" in ed.toPlainText()
       and "licenses/" in ed.toPlainText(),
       "make_third_party_dialog 只读显示完整声明")
    dlg.close(); dlg.deleteLater()
    lic = m.make_license_dialog()
    led = lic.findChild(QTextEdit)
    lt = led.toPlainText() if led is not None else ""
    ok("软件开源许可（GPL-3.0）" in lt
       and ("对应的源代码" in lt or "对应源代码" in lt),
       "《软件使用许可及免责协议》查看窗为 GPL-3.0 开源版")
    ok("第三方开源组件" in lt and "THIRD_PARTY_NOTICES.txt" in lt
       and "吴丁丁" in lt and "13080232879" in lt and "491261694@qq.com" in lt,
       "协议查看窗包含第三方开源组件说明与开发者联系方式")
    lic.close(); lic.deleteLater()
    app.processEvents()


def part_trees():
    print("\n[5. 两端打包树携带 LICENSE / README / 声明 / 许可证]")
    src_n = os.path.join(MGR, "THIRD_PARTY_NOTICES.txt")
    src_d = os.path.join(MGR, "licenses")
    root_lic = os.path.join(ROOT, "LICENSE")
    root_rd = os.path.join(ROOT, "README.md")
    for label, tree in (("管理端", MGR_TREE), ("客户端", CLI_TREE)):
        n = os.path.join(tree, "THIRD_PARTY_NOTICES.txt")
        ok(os.path.isfile(n) and md5(n) == md5(src_n) and md5(n) != "",
           "%s打包树 THIRD_PARTY_NOTICES.txt 与源码一致" % label)
        li = os.path.join(tree, "LICENSE")
        ok(os.path.isfile(li) and md5(li) == md5(root_lic),
           "%s打包树 LICENSE 为 GPL-3.0 全文" % label)
        rd = os.path.join(tree, "README.md")
        ok(os.path.isfile(rd) and md5(rd) == md5(root_rd),
           "%s打包树 README.md 与源码一致" % label)
        d = os.path.join(tree, "licenses")
        missing = []
        diff = []
        for fn in sorted(os.listdir(src_d)):
            p = os.path.join(d, fn)
            if not os.path.isfile(p):
                missing.append(fn)
            elif md5(p) != md5(os.path.join(src_d, fn)):
                diff.append(fn)
        ok(not missing and not diff,
           "%s打包树 licenses/ 全文齐全且一致（%d 个）" % (label, len(os.listdir(src_d))),
           (missing, diff))


def part_manual():
    print("\n[6. 使用手册与包内帮助同步 GPL-3.0 说明]")
    md = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.md"), encoding="utf-8").read()
    html = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.html"), encoding="utf-8").read()
    ok("### 2.5 软件使用许可与免责协议（GPL-3.0 开源版）" in md
       and "GNU General Public License version 3（GPL-3.0）" in md
       and "对应源代码" in md and "不得附加" in md and "licenses/GPL-3.0.txt" in md,
       "手册 2.5 改为 GPL-3.0 开源版（开源授权、分发义务、源码提供）")
    ok("### 2.6 开源组件与许可声明" in md and "THIRD_PARTY_NOTICES.txt" in md
       and "PyQt5" in md and "GPL-3.0 开源发布" in md and "PySide2" in md,
       "手册 2.6 更新为 GPL-3.0 开源发布与第三方组件声明")
    ok("开源许可（GPL-3.0）" in html and "对应源代码" in html
       and "THIRD_PARTY_NOTICES.txt" in html and "开源组件与许可声明" in html,
       "手册 html 同步包含 GPL-3.0 开源版协议与开源组件声明")
    ok("吴丁丁" in md and "13080232879" in md and "491261694@qq.com" in md
       and "吴丁丁" in html and "13080232879" in html and "491261694@qq.com" in html,
       "手册 md/html 写明开发者吴丁丁及电话、邮箱")
    for tree in (MGR_TREE, CLI_TREE):
        hp = os.path.join(tree, "assets", "help", "index.html")
        if os.path.isfile(hp):
            ht = open(hp, encoding="utf-8").read()
            ok("GPL-3.0 开源版" in ht and "对应源代码" in ht,
               "包内帮助手册已同步（%s）" % os.path.relpath(tree, ROOT))


def main():
    print("3.1.125/3.1.126 GPL-3.0 开源发布与第三方组件许可自检")
    part_notice()
    part_licenses()
    part_spdx()
    part_manager()
    part_trees()
    part_manual()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
