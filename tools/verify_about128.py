#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.128 自检：软件内「关于本软件」窗口（版本 + 开发者吴丁丁联系方式 + 开源许可）。

覆盖：
  1. 管理端：更多菜单「关于本软件…」、设置页「关于本软件」入口；关于窗口显示软件名/版本/开发者/
     电话微信/邮箱/开源许可/版权；复制联系方式按钮写入剪贴板；许可协议/开源组件按钮；关闭按钮；
  2. 学生端：悬浮栏「关于」按钮、非模态关于窗口、开发者信息与复制联系方式；
  3. 使用手册与包内帮助写明关于窗口入口与开发者信息。
"""
import json
import os
import sys
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["NO_PROXY"] = "*"
os.environ["no_proxy"] = "*"
_TMP = tempfile.mkdtemp(prefix="lp_about128_")
os.environ["LABPROTECT_DATA"] = os.path.join(_TMP, "data")
os.environ["LABPROTECT_PORT"] = "18466"
os.environ["LABPROTECT_CONF"] = os.path.join(_TMP, "conf.json")
os.environ["LABPROTECT_TOKEN_FILE"] = os.path.join(_TMP, "token")
os.environ["LABPROTECT_BAR_POS"] = os.path.join(_TMP, "bar_pos.json")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
DIST = os.path.join(ROOT, "dist")
sys.path.insert(0, MGR)
sys.path.insert(0, CLI)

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


def part_static():
    print("\n[1. 静态检查：管理端/学生端关于窗口与入口]")
    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    sb = open(os.path.join(CLI, "studentbar.py"), encoding="utf-8").read()
    ok('SOFTWARE_NAME = "机房还原管理系统（LabProtect）"' in mg
       and 'DEVELOPER_NAME = "吴丁丁"' in mg
       and 'DEVELOPER_PHONE = "13080232879"' in mg
       and 'DEVELOPER_WECHAT = "13080232879"' in mg
       and 'DEVELOPER_EMAIL = "491261694@qq.com"' in mg
       and 'LICENSE_NAME = "GNU General Public License v3.0（GPL-3.0-only）"' in mg,
       "管理端集中定义软件名/开发者吴丁丁/电话微信/邮箱/开源许可常量")
    ok("def make_about_dialog(parent=None):" in mg and "def show_about_dialog(parent=None):" in mg,
       "管理端提供关于窗口构造与展示函数")
    mseg = mg[mg.index("def _show_more_menu(self):"):mg.index("def _goto_extra(self, name):")]
    ok("关于本软件…" in mseg and "show_about_dialog(self)" in mseg,
       "右上角「更多」菜单包含「关于本软件…」")
    ok('b_about = QPushButton("关于本软件")' in mg and "show_about_dialog(self)" in mg,
       "设置页提供「关于本软件」按钮入口")

    ok('DEVELOPER_NAME = "吴丁丁"' in sb and 'DEVELOPER_PHONE = "13080232879"' in sb
       and 'DEVELOPER_EMAIL = "491261694@qq.com"' in sb,
       "学生端定义开发者姓名/电话/邮箱常量")
    ok("class AboutDialog(QDialog):" in sb and 'self.b_about = self._btn("关于"' in sb
       and "def on_about(self):" in sb and "self._open_bar_dlg(AboutDialog(self))" in sb,
       "学生端悬浮栏新增「关于」按钮与非模态关于窗口")
    ok("self.b_about, self.fold" in sb,
       "关于按钮加入悬浮栏拖动按钮组（按住可拖动悬浮栏）")


def part_ui_manager():
    print("\n[2. 管理端关于窗口（离屏渲染）]")
    from PyQt5.QtWidgets import QApplication, QWidget, QDialog
    import manager as m
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    dlg = m.make_about_dialog()
    dlg.show()
    for _ in range(6):
        app.processEvents()
    ok(dlg.name_lbl.text() == "机房还原管理系统（LabProtect）", "显示软件名称", dlg.name_lbl.text())
    ok(m.APP_VER in dlg.ver_lbl.text() and "版本" in dlg.ver_lbl.text(),
       "显示当前版本号", dlg.ver_lbl.text())
    ok(dlg.dev_lbl.text() == "吴丁丁", "显示开发者：吴丁丁", dlg.dev_lbl.text())
    ok("13080232879" in dlg.phone_lbl.text() and "微信同号" in dlg.phone_lbl.text(),
       "显示电话/微信 13080232879（微信同号）", dlg.phone_lbl.text())
    ok(dlg.email_lbl.text() == "491261694@qq.com", "显示邮箱 491261694@qq.com", dlg.email_lbl.text())
    ok("GPL-3.0" in dlg.lic_lbl.text() and "General Public License" in dlg.lic_lbl.text(),
       "显示开源许可 GPL-3.0", dlg.lic_lbl.text())
    ok("2026" in dlg.copyright_lbl.text() and "吴丁丁" in dlg.copyright_lbl.text(),
       "显示版权声明 Copyright (C) 2026 吴丁丁", dlg.copyright_lbl.text())
    ok(all(hasattr(dlg, a) for a in ("copy_btn", "lic_btn", "tp_btn", "close_btn")),
       "提供复制联系方式 / 查看许可协议 / 开源组件声明 / 关闭按钮")

    nvis = sum(1 for w in dlg.findChildren(QWidget)
               if w.isVisibleTo(dlg) and w.width() > 4 and w.height() > 4)
    pm = dlg.grab()
    ok(nvis >= 14 and not pm.isNull() and pm.width() == 560 and pm.height() == 500,
       "关于窗口布局完整、可正常渲染", "%d 控件 %dx%d" % (nvis, pm.width(), pm.height()))
    try:
        pm.save("/tmp/lp_about_manager.png")
    except Exception:
        pass

    QApplication.clipboard().setText("")
    dlg.copy_btn.click()
    app.processEvents()
    clip = QApplication.clipboard().text()
    ok("吴丁丁" in clip and "13080232879" in clip and "491261694@qq.com" in clip
       and "微信同号" in clip and dlg.copy_btn.text() == "已复制",
       "点击「复制联系方式」把姓名/电话微信/邮箱写入剪贴板", clip.replace("\n", " | "))

    dlg.close_btn.click()
    app.processEvents()
    ok(dlg.result() == QDialog.Accepted, "点击「关闭」关闭关于窗口")
    try:
        dlg.deleteLater()
    except Exception:
        pass


def part_ui_student():
    print("\n[3. 学生端关于窗口与悬浮栏「关于」按钮]")
    from PyQt5.QtWidgets import QApplication, QDialog, QWidget
    from PyQt5.QtCore import Qt
    with open(os.environ["LABPROTECT_CONF"], "w", encoding="utf-8") as f:
        json.dump({"server": "http://127.0.0.1:1", "room": "机房1"}, f)
    with open(os.environ["LABPROTECT_TOKEN_FILE"], "w", encoding="utf-8") as f:
        f.write("abc")
    import studentbar as sb
    app = QApplication.instance() or QApplication(sys.argv[:1])

    ab = sb.AboutDialog()
    ab.show()
    for _ in range(5):
        app.processEvents()
    it = ab.info_lbl.text()
    ok("开发者：吴丁丁" in it and "13080232879（微信同号）" in it
       and "491261694@qq.com" in it and "GPL-3.0" in it and "Copyright (C) 2026 吴丁丁" in it,
       "学生端关于窗口显示开发者姓名、电话/微信、邮箱、GPL-3.0、版权")
    ver = ""
    try:
        ver = open(os.path.join(CLI, "VERSION"), encoding="utf-8").read().strip()
    except Exception:
        pass
    ok(bool(ver) and ver in ab.ver_lbl.text() and "学生端" in ab.ver_lbl.text(),
       "学生端关于窗口显示当前版本号", ab.ver_lbl.text())
    QApplication.clipboard().setText("")
    ab.copy_btn.click()
    app.processEvents()
    clip = QApplication.clipboard().text()
    ok("吴丁丁" in clip and "13080232879" in clip and "491261694@qq.com" in clip,
       "学生端「复制联系方式」写入剪贴板")
    nvis = sum(1 for w in ab.findChildren(QWidget)
               if w.isVisibleTo(ab) and w.width() > 4 and w.height() > 4)
    pm = ab.grab()
    ok(nvis >= 6 and not pm.isNull(), "学生端关于窗口可正常渲染", "%d 控件" % nvis)
    try:
        pm.save("/tmp/lp_about_student.png")
    except Exception:
        pass
    ab.close()
    ab.deleteLater()

    bar = sb.StudentBar()
    bar.setAttribute(Qt.WA_DontShowOnScreen, True)
    bar.show()
    for _ in range(5):
        app.processEvents()
    ok(hasattr(bar, "b_about") and bar.b_about.text() == "关于",
       "学生端悬浮栏有「关于」按钮", bar.b_about.text() if hasattr(bar, "b_about") else "")
    bar.b_about.click()
    for _ in range(4):
        app.processEvents()
    d = getattr(bar, "_bar_dlg", None)
    ok(isinstance(d, sb.AboutDialog) and d.isVisible(),
       "点击「关于」以非模态弹出关于窗口（不阻塞悬浮栏）", type(d).__name__ if d else None)
    ok(not getattr(d, "isModal", lambda: False)(),
       "关于窗口为非模态（悬浮栏可继续点其它按钮）")
    try:
        bar._close_bar_dlg()
    except Exception:
        pass
    try:
        bar.close()
        bar.deleteLater()
    except Exception:
        pass
    app.processEvents()


def part_doc():
    print("\n[4. 使用手册与帮助手册写明关于窗口入口与开发者信息]")
    md = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.md"), encoding="utf-8").read()
    html = open(os.path.join(DIST, "资料", "机房还原管理系统_使用手册.html"), encoding="utf-8").read()
    ok("### 3.11 关于本软件与开发者信息" in md and "关于本软件…" in md
       and "吴丁丁" in md and "13080232879" in md and "491261694@qq.com" in md
       and "复制联系方式" in md,
       "手册新增 3.11 关于本软件章节（入口、内容、复制联系方式）")
    ok("关于本软件与开发者信息" in html and "吴丁丁" in html and "复制联系方式" in html,
       "手册 html 同步包含关于本软件章节")
    for tree in (os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager"),
                 CLI):
        hp = os.path.join(tree, "assets", "help", "index.html")
        if os.path.isfile(hp):
            ht = open(hp, encoding="utf-8").read()
            ok("关于本软件与开发者信息" in ht and "吴丁丁" in ht,
               "包内帮助手册已同步（%s）" % os.path.relpath(tree, ROOT))


def main():
    print("3.1.128 软件「关于本软件」窗口与开发者信息自检")
    part_static()
    part_ui_manager()
    part_ui_student()
    part_doc()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
