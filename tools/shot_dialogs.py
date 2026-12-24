# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""离屏渲染各个对话框，用于检查排版（不连服务端）。

用法: QT_QPA_PLATFORM=offscreen python3 tools/shot_dialogs.py <输出目录>
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LABPROTECT_DATA", "/tmp/lp_dlg_data")
os.environ.setdefault("LABPROTECT_PORT", "8612")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "manager"))

import manager as m  # noqa: E402
import shot_ui  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "/tmp"
    os.makedirs(out, exist_ok=True)
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    m.apply_style(app)

    shots = []
    d = m.MessageDialog(selected=4, online=48)
    d.edit.setPlainText("请打开课本第 87 页，看图 4-2 的电路。\n三分钟后我们一起分析这道题。")
    d.resize(760, 560)
    d.show()
    for _ in range(6):
        app.processEvents()
    shots.append((d, "dialog_message.png"))

    files = [
        {"id": 1, "filename": "第一次上机实验说明.pdf", "size": 1421312, "uploaded_at": 1765630000},
        {"id": 2, "filename": "实验素材包.zip", "size": 18874368, "uploaded_at": 1765633600},
        {"id": 3, "filename": "课堂练习.docx", "size": 184320, "uploaded_at": 1765637200},
    ]
    d2 = m.DistDialog(files, 48)
    d2.resize(620, 460)
    d2.show()
    for _ in range(6):
        app.processEvents()
    shots.append((d2, "dialog_dist.png"))

    vids = [
        {"id": 1, "filename": "第四章-电路分析-课堂实录.mp4", "size": 188743680, "uploaded_at": 1765630000},
        {"id": 2, "filename": "欧姆定律演示.mp4", "size": 46137344, "uploaded_at": 1765620000},
        {"id": 3, "filename": "实验安全须知.mkv", "size": 18874368, "uploaded_at": 1765610000},
    ]
    d3 = m.CinemaDialog(vids, selected=4, online=48)
    d3.resize(700, 520)
    d3.show()
    for _ in range(6):
        app.processEvents()
    shots.append((d3, "dialog_cinema.png"))

    # 资产管理：需要一个真 QWidget 当父窗口，api 换成 mock
    from PyQt5.QtWidgets import QWidget as _QW
    _host = _QW()
    _host.api = shot_ui.fake_api.__get__(_host, _QW)
    _host.assets_collect = lambda: None
    d4 = m.AssetsDialog(_host)
    d4.resize(980, 620)
    d4.show()
    for _ in range(8):
        app.processEvents()
    shots.append((d4, "dialog_assets.png"))

    for w, name in shots:
        p = os.path.join(out, name)
        w.grab().save(p, "PNG")
        print("已保存:", p)
        w.close()


if __name__ == "__main__":
    main()
