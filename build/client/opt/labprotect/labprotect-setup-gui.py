#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""机房还原客户端 - 图形化配置向导（学生机双击桌面图标即可使用）。

不需要输入任何命令。填写管理端地址、机房名称、管理员密码后，
点击“应用到本机”即可完成配置、注册并启动客户端服务。
"""
import json
import os
import shutil
import subprocess
import sys

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QApplication, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

CONF = "/etc/labprotect.conf"
SETUP = "/usr/bin/labprotect-setup"


def _bare(addr):
    """http://10.10.104.51:8600 → 10.10.104.51:8600。

    配置文件里存完整 URL，但界面统一显示纯地址（老师填的、复制的都是纯地址），
    少一个 http:// 就少一个填错的机会。

    同时过滤"坏值"：配置曾经被写成 server=--auto / room=--room / secret=--server，
    这些值如果原样回填到输入框，老师点一次"应用"就把坏值又写回去，永远修不好。
    所以只接受 主机名或IP[:端口] 这种形式，其它一律当空。
    """
    import re as _re
    a = (addr or "").strip()
    low = a.lower()
    for p in ("http://", "https://"):
        if low.startswith(p):
            a = a[len(p):]
            break
    a = a.rstrip("/")
    if not _re.match(r"^[A-Za-z0-9][A-Za-z0-9._\-]*(:\d{1,5})?$", a):
        return ""
    return a


def load_conf():
    try:
        with open(CONF, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def run_root(args, timeout=180):
    """通过 pkexec 提权执行；已经在 root 下则直接执行。"""
    if os.geteuid() != 0:
        if not shutil.which("pkexec"):
            return 127, "", "系统缺少 pkexec，无法弹出授权窗口，请联系管理员。"
        cmd = ["pkexec"] + args
    else:
        cmd = args
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout)
        out = p.stdout.decode("utf-8", "replace")
        return p.returncode, out, ""
    except subprocess.TimeoutExpired:
        return 124, "", "执行超时，请检查管理端网络或服务状态。"
    except Exception as exc:
        return 1, "", f"执行失败：{exc}"


class SetupWindow(QWidget):
    def __init__(self):
        super().__init__()
        conf = load_conf()
        self.setWindowTitle("机房还原客户端配置向导")
        self.setMinimumWidth(560)
        self.setMinimumHeight(420)

        # 配置文件里存的是完整 URL，但老师看到/填写的是纯地址（不带 http://），
        # 多一个前缀只是多一个填错的机会。
        self.server = QLineEdit(_bare(conf.get("server") or ""))
        self.server.setPlaceholderText("形如 10.10.104.51:8600（不用加 http://），留空则自动搜索")
        _room = (conf.get("room") or "").strip()
        if _room.startswith("--") or _room == "--room":
            _room = ""                      # 坏值不回填，留空给老师自己填
        self.room = QLineEdit(_room)
        self.room.setPlaceholderText("机房1")
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText("可留空：客户端会自动从管理端取得安装凭据；仅当管理端关闭「自动接入」时才需填写")
        self.secret = QLineEdit()
        self.secret.setPlaceholderText("离线时填写；联网时留空即可自动获取")

        form = QFormLayout()
        addr_box = QHBoxLayout()
        addr_box.setContentsMargins(0, 0, 0, 0)
        addr_box.addWidget(self.server, 1)
        self.btn_find = QPushButton("自动查找")
        self.btn_find.setToolTip("在局域网内自动搜索管理端，填好地址和功能室")
        self.btn_find.clicked.connect(self.auto_find)
        addr_box.addWidget(self.btn_find)
        form.addRow(QLabel("管理端地址："), addr_box)
        form.addRow(QLabel("机房 / 功能室："), self.room)
        form.addRow(QLabel("管理员密码："), self.password)
        form.addRow(QLabel("安装密钥（可选）："), self.secret)

        self.output = QTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("操作结果显示在这里……")

        btn_apply = QPushButton("应用到本机")
        btn_apply.clicked.connect(self.apply)
        btn_status = QPushButton("查看当前状态")
        btn_status.clicked.connect(self.status)
        btn_quit = QPushButton("退出")
        btn_quit.clicked.connect(self.close)

        btnbox = QHBoxLayout()
        btnbox.addWidget(btn_apply)
        btnbox.addWidget(btn_status)
        btnbox.addStretch(1)
        btnbox.addWidget(btn_quit)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(self.output)
        root.addLayout(btnbox)

    def log(self, text):
        self.output.append(text)
        QApplication.processEvents()

    def auto_find(self):
        """在局域网内搜索管理端，自动填好地址和功能室。"""
        self.btn_find.setEnabled(False)
        self.btn_find.setText("查找中…")
        self.log("\n== 正在局域网内查找管理端 ==")
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            sys.path.insert(0, "/opt/labprotect")
            import labprotect_discover as disc
            cands = disc.discover()
            if not cands:
                self.log("没找到管理端。请确认管理端已启动、与本机在同一网段。")
                QMessageBox.warning(self, "未找到管理端",
                                    "局域网内没有搜到运行中的管理端。\n\n"
                                    "可以手动填写地址（形如 10.10.104.51:8600，不用加 http://），\n"
                                    "或检查本机网线/网段是否与管理端一致。")
                return
            best = disc.pick_local_first(cands)
            self.server.setText(_bare(best.get("server", "")))
            room = best.get("room_default") or ""
            if room and not self.room.text().strip():
                self.room.setText(room)
            for c in cands:
                self.log("  找到：%-30s 来源=%s 免密接入=%s"
                         % (c.get("server"), c.get("via"), "是" if c.get("secret") else "否"))
            self.log("已填入上面的地址；点「应用到本机」即可完成配置。")
            if not best.get("secret"):
                self.log("[提示] 该管理端关闭了自动接入，需要在下方填写管理员密码。")
        except Exception as e:
            self.log(f"[错误] 查找失败：{e}")
        finally:
            self.btn_find.setEnabled(True)
            self.btn_find.setText("自动查找")

    def apply(self):
        server = self.server.text().strip()
        room = self.room.text().strip()
        pw = self.password.text().strip()
        secret = self.secret.text().strip()
        if not room:
            QMessageBox.warning(self, "输入不完整", "请填写机房 / 功能室名称。")
            return
        self.log(f"\n== 正在配置：{server or '自动发现'} / {room} ==")
        py = sys.executable if os.geteuid() == 0 else "/usr/bin/python3"
        if not server or not pw:
            # 免配置路径：地址或密码任一缺失都走自动发现 + 自动取凭据
            args = [py, SETUP, "--auto", "--room", room]
            if server:
                args += ["--server", server]
            if pw:
                args += ["--password", pw]
        else:
            args = [py, SETUP, server, room, pw]
            if secret:
                args.append(secret)
        code, out, err = run_root(args)
        if out:
            self.log(out.strip())
        if err:
            self.log(err.strip())
        if code == 0:
            QMessageBox.information(self, "配置完成",
                                    "已保存配置并启动客户端服务。\n请在管理端“机器管理”页确认本机已上线。")
        else:
            QMessageBox.critical(self, "配置未成功", f"配置程序返回码 {code}，请查看下方输出。")

    def status(self):
        if not os.path.isfile(SETUP):
            QMessageBox.critical(self, "缺少组件", f"找不到 {SETUP}，请先安装客户端包。")
            return
        code, out, err = run_root(["/usr/bin/python3", SETUP, "--status"])
        self.output.clear()
        self.log(out.strip() or "（无输出）")
        if err:
            self.log(err.strip())
        if code != 0:
            self.log(f"[返回码 {code}]")


def main():
    # 先设应用标识再创建 QApplication：任务栏/窗口标题栏显示统一图标而不是 python 图标
    for _p in (os.path.dirname(os.path.abspath(__file__)), "/opt/labprotect"):
        if _p and _p not in sys.path:
            sys.path.insert(0, _p)
    try:
        from PyQt5.QtCore import QCoreApplication
        QCoreApplication.setApplicationName("labprotect-client-setup")
    except Exception:
        pass
    app = QApplication(sys.argv)
    try:
        import fontsetup
        fontsetup.apply(app, "labprotect-client-setup", "机房还原客户端配置")
    except Exception:
        try:
            from PyQt5.QtGui import QIcon
            for _ic in ("/opt/labprotect/assets/icons/labprotect-128.png",
                        "/opt/labprotect/assets/icons/labprotect-64.png",
                        "/usr/share/icons/hicolor/128x128/apps/labprotect.png"):
                if os.path.isfile(_ic):
                    app.setWindowIcon(QIcon(_ic))
                    break
            app.setApplicationName("labprotect-client-setup")
            if hasattr(app, "setDesktopFileName"):
                app.setDesktopFileName("labprotect-client-setup")
        except Exception:
            pass
    w = SetupWindow()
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
