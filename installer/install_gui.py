#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""ClassProtect 1.0 图形化安装入口：双击 .run 后弹出，全程不用命令。"""
import os
import shutil
import subprocess
import sys

try:
    from PyQt5.QtWidgets import (
        QApplication, QHBoxLayout, QLabel, QMessageBox,
        QPushButton, QTextEdit, QVBoxLayout, QWidget,
    )
except Exception as _exc:  # 干净机器可能没装 python3-pyqt5
    print("错误：系统缺少图形库 python3-pyqt5，图形安装向导无法启动：%s" % _exc,
          file=sys.stderr)
    print("请联网后执行： sudo apt-get install -y python3-pyqt5", file=sys.stderr)
    print("或改用终端菜单安装： bash 一键安装包.run --menu", file=sys.stderr)
    raise SystemExit(1)

HERE = os.path.dirname(os.path.abspath(__file__))
INSTALL_SH = os.path.join(HERE, "install.sh")
CHECK_PY = os.path.join(HERE, "check-env.py")


def find_icon():
    """统一的 labprotect 图标（安装包内自带、已安装目录、系统图标主题依次查找）。"""
    for p in (os.path.join(HERE, "labprotect-256.png"),
              os.path.join(HERE, "labprotect-128.png"),
              os.path.join(HERE, "labprotect-64.png"),
              "/opt/labprotect/assets/icons/labprotect-128.png",
              "/opt/labprotect/assets/icons/labprotect-64.png",
              "/opt/labprotect-manager/assets/icons/labprotect-128.png",
              "/usr/share/icons/hicolor/256x256/apps/labprotect.png",
              "/usr/share/icons/hicolor/128x128/apps/labprotect.png",
              "/usr/share/icons/hicolor/64x64/apps/labprotect.png"):
        try:
            if os.path.isfile(p):
                return p
        except Exception:
            continue
    return ""


def register_installer_desktop(icon_src):
    """给安装向导写一个用户级 .desktop：UKUI 任务栏按 app_id 找图标，否则会显示 python 图标。"""
    try:
        if not icon_src:
            return
        home = os.path.expanduser("~")
        if not home or home == "/":
            return
        share = os.path.join(home, ".local", "share")
        lpd = os.path.join(share, "labprotect")
        apps = os.path.join(share, "applications")
        os.makedirs(lpd, exist_ok=True)
        os.makedirs(apps, exist_ok=True)
        dst_icon = os.path.join(lpd, "labprotect.png")
        if os.path.abspath(icon_src) != os.path.abspath(dst_icon):
            shutil.copyfile(icon_src, dst_icon)
        desktop = os.path.join(apps, "labprotect-installer.desktop")
        with open(desktop, "w", encoding="utf-8") as f:
            f.write(
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=课堂管理系统安装向导\n"
                "Name[zh_CN]=课堂管理系统安装向导\n"
                "Comment=课堂管理系统安装向导\n"
                "Exec=/bin/true\n"
                "Icon=%s\n"
                "Terminal=false\n"
                "NoDisplay=true\n"
                "StartupWMClass=labprotect-installer\n"
                "Categories=System;\n" % dst_icon)
        try:
            os.chmod(dst_icon, 0o644)
            os.chmod(desktop, 0o644)
        except Exception:
            pass
    except Exception:
        pass


def run_cmd(args, timeout=900):
    if os.geteuid() != 0:
        if not shutil.which("pkexec"):
            return 127, "", "系统缺少 pkexec，无法弹出授权窗口。"
        args = ["pkexec"] + args
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", "replace"), ""
    except subprocess.TimeoutExpired:
        return 124, "", "执行超时。"
    except Exception as exc:
        return 1, "", f"执行失败：{exc}"


class InstallWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("课堂管理系统 1.0 安装向导")
        self.setMinimumWidth(620)
        self.setMinimumHeight(460)
        try:
            from PyQt5.QtGui import QIcon
            _ic = find_icon()
            if _ic:
                self.setWindowIcon(QIcon(_ic))
        except Exception:
            pass

        info = QLabel(
            "请选择要安装的组件。点击按钮后会弹出系统授权窗口，输入开机密码即可。\n"
            "教师机装「管理端」，学生机装「客户端」；同一台机器只能装一端，\n"
            "如果之前装过另一端会自动替换（不用先手动卸载）。\n"
            "不需要打开终端，也不需要输入任何命令。"
        )
        info.setWordWrap(True)

        self.out = QTextEdit()
        self.out.setReadOnly(True)
        self.out.setPlaceholderText("安装进度和结果显示在这里……")

        btn_manager = QPushButton("安装管理端（教师机）")
        btn_manager.clicked.connect(lambda: self.install("manager"))
        btn_client = QPushButton("安装客户端（学生机）")
        btn_client.clicked.connect(lambda: self.install("client"))
        btn_check = QPushButton("环境自检")
        btn_check.clicked.connect(self.check)
        btn_quit = QPushButton("退出")
        btn_quit.clicked.connect(self.close)

        row1 = QHBoxLayout()
        row1.addWidget(btn_manager)
        row1.addWidget(btn_client)
        row2 = QHBoxLayout()
        row2.addWidget(btn_check)
        row2.addStretch(1)
        row2.addWidget(btn_quit)

        root = QVBoxLayout(self)
        root.addWidget(info)
        root.addLayout(row1)
        root.addLayout(row2)
        root.addWidget(self.out)

    def log(self, text):
        self.out.append(text)
        QApplication.processEvents()

    def install(self, mode):
        names = {"manager": "管理端", "client": "客户端", "all": "管理端 + 客户端"}
        self.out.clear()
        self.log(f"== 正在安装：{names[mode]} ==")
        code, stdout, err = run_cmd(["/bin/bash", INSTALL_SH, mode])
        if stdout:
            self.log(stdout.strip())
        if err:
            self.log(err.strip())
        if code == 0:
            QMessageBox.information(self, "安装完成", f"{names[mode]}安装完成。\n\n"
                                    "教师机：双击桌面“课堂管理端”启动。\n"
                                    "学生机：双击桌面“课堂客户端配置”填表。")
        elif code in (126, 127) and "pkexec" in (err or ""):
            QMessageBox.critical(self, "授权失败", "已取消授权或系统缺少 pkexec。")
        else:
            QMessageBox.critical(self, "安装未完成", f"返回码 {code}，请查看上方输出。")

    def check(self):
        self.out.clear()
        if not os.path.isfile(CHECK_PY):
            self.log("未找到 check-env.py")
            return
        p = subprocess.run(["/usr/bin/python3", CHECK_PY], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=60)
        self.log(p.stdout.decode("utf-8", "replace").strip())


def main():
    # 应用标识要在创建 QApplication 前设置：WM_CLASS / Wayland app_id 才会是
    # labprotect-installer，任务栏用我们的图标而不是 python3 默认图标。
    try:
        from PyQt5.QtCore import QCoreApplication
        QCoreApplication.setApplicationName("labprotect-installer")
    except Exception:
        pass
    app = QApplication(sys.argv)
    try:
        from PyQt5.QtGui import QIcon
        _ic = find_icon()
        if _ic:
            app.setWindowIcon(QIcon(_ic))
            register_installer_desktop(_ic)
    except Exception:
        pass
    try:
        app.setApplicationName("labprotect-installer")
        app.setApplicationDisplayName("课堂管理系统安装向导")
        app.setOrganizationName("ClassProtect")
        if hasattr(app, "setDesktopFileName"):
            app.setDesktopFileName("labprotect-installer")
    except Exception:
        pass
    w = InstallWindow()
    try:
        from PyQt5.QtGui import QIcon
        if not app.windowIcon().isNull():
            w.setWindowIcon(app.windowIcon())
    except Exception:
        pass
    w.show()
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
