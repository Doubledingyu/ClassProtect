#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""客户端图形窗口的公共初始化：字体 + Qt 翻译。

interact.py / exam.py / board.py / locker.py 都是独立进程，
每个都要自己加载一次，否则在缺字体的机器上会出现中文方块。

用法（在 QApplication 创建之后、窗口创建之前调用）：
    import fontsetup
    fontsetup.apply(app)
"""
import glob
import os


def icon_path(extra=None):
    """找到统一的 labprotect 应用图标（优先包内资产生成，兼容系统 hicolor 图标）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    cands = []
    for p in (extra or []):
        if p:
            cands.append(p)
    # ⚠ 只优先用 ≤128 的图标：实测（Qt 5.15 xcb）把 256×256 / 512×512 的 PNG
    # 设成窗口图标时，X11 的 _NET_WM_ICON 会被写成空，任务栏/标题栏反而退回
    # python 默认图标（现场“给老师发消息窗口图标还是 python 图标”的根因）。
    # 128 及以下的尺寸都能正常写入 _NET_WM_ICON。
    cands += [
        os.path.join(here, "assets", "icons", "labprotect-128.png"),
        os.path.join(here, "assets", "icons", "labprotect-64.png"),
        os.path.join(here, "assets", "icons", "labprotect-48.png"),
        os.path.join(here, "assets", "icons", "labprotect-32.png"),
        os.path.join(here, "assets", "icons", "labprotect-16.png"),
        "/opt/labprotect/assets/icons/labprotect-128.png",
        "/opt/labprotect/assets/icons/labprotect-64.png",
        "/opt/labprotect-manager/labprotect-128.png",
        "/opt/labprotect-manager/labprotect-64.png",
        "/usr/share/icons/hicolor/128x128/apps/labprotect.png",
        "/usr/share/icons/hicolor/64x64/apps/labprotect.png",
        "/usr/share/icons/hicolor/48x48/apps/labprotect.png",
        os.path.join(here, "assets", "icons", "labprotect-256.png"),
        "/opt/labprotect-manager/labprotect.png",
        "/usr/share/icons/hicolor/256x256/apps/labprotect.png",
    ]
    for p in cands:
        try:
            if p and os.path.isfile(p):
                return p
        except Exception:
            continue
    return ""


def app_icon(extra=None):
    """统一的 labprotect 窗口图标（QIcon）。找不到图标文件时返回空 QIcon。"""
    try:
        from PyQt5.QtGui import QIcon
        ip = icon_path(extra)
        if ip:
            return QIcon(ip)
    except Exception:
        pass
    try:
        from PyQt5.QtGui import QIcon
        return QIcon()
    except Exception:
        return None


def set_window_icon(win, extra=None):
    """给指定窗口显式设置统一图标（部分子窗口不自动继承应用图标时兜底）。"""
    try:
        ic = app_icon(extra)
        if ic is not None and not ic.isNull():
            win.setWindowIcon(ic)
    except Exception:
        pass
    return win


def apply(app, app_id=None, display_name=None):
    """加载随包中文字体、统一窗口图标，并安装 Qt 中文翻译。失败不影响主流程。

    app_id 传桌面文件 basename（如 labprotect-client-setup）：同时设置
    applicationName / desktopFileName，让 UKUI 任务栏把它识别成本程序，
    而不是通用的“python / Qt”图标。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    if app_id:
        try:
            app.setApplicationName(app_id)
        except Exception:
            pass
        try:
            if display_name:
                app.setApplicationDisplayName(display_name)
        except Exception:
            pass
        try:
            if hasattr(app, "setDesktopFileName"):
                app.setDesktopFileName(app_id)
        except Exception:
            pass
    # 统一窗口图标：学生端所有窗口（浮动工具栏/广播/白板/答题卡/提交窗口/配置向导…）
    # 都用同一个 labprotect 图标，不再显示 Python / Qt 默认图标。
    try:
        ic = app_icon()
        if ic is not None and not ic.isNull():
            app.setWindowIcon(ic)
    except Exception:
        pass
    try:
        from PyQt5.QtGui import QFontDatabase
        for d in (os.path.join(here, "vendor", "fonts"),
                  "/usr/share/fonts/opentype/noto"):
            for f in sorted(glob.glob(os.path.join(d, "*.tt[cf]")))[:4]:
                try:
                    QFontDatabase.addApplicationFont(f)
                except Exception:
                    pass
    except Exception:
        pass
    try:
        from PyQt5.QtCore import QTranslator
        tdir = os.path.join(here, "vendor", "translations")
        tr = QTranslator(app)
        # 不同发行版文件名不同：麒麟给的常常是 qt_zh_CN.qm，Qt 官方是 qtbase_zh_CN.qm
        for name in ("qtbase_zh_CN", "qt_zh_CN"):
            if tr.load(name, tdir):
                app.installTranslator(tr)
                app._lp_translator = tr
                break
    except Exception:
        pass
    return app
