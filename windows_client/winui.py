# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""Windows 一体机窗口：教师消息弹窗 / 锁屏 / 黑屏静默（tkinter）。

用法：
  winui.py --message "老师发的文字"
  winui.py --lock [--black] [--text "提示文字"] [--pidfile 路径]

锁屏/黑屏：全屏置顶无边框窗口，拦截键盘鼠标（低级钩子），拒绝关闭；
只有教师端下发 unlock_screen/black_screen 命令（agent 结束本进程）才解除。
"""
import os
import sys
import time

import wincommon as wc
from wincommon import log


def _parse_args(argv):
    d = {"message": None, "lock": False, "black": False, "text": "",
         "pidfile": "", "full": False}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--message" and i + 1 < len(argv):
            d["message"] = argv[i + 1]
            i += 2
        elif a == "--lock":
            d["lock"] = True
            i += 1
        elif a == "--black":
            d["black"] = True
            i += 1
        elif a == "--full":
            d["full"] = True
            i += 1
        elif a == "--text" and i + 1 < len(argv):
            d["text"] = argv[i + 1]
            i += 2
        elif a == "--pidfile" and i + 1 < len(argv):
            d["pidfile"] = argv[i + 1]
            i += 2
        else:
            i += 1
    return d


def show_message(text):
    import tkinter as tk
    text = str(text or "").strip() or "（老师没有填写消息内容）"
    try:
        root = tk.Tk()
    except Exception as e:
        log("无法创建消息窗（缺少 tkinter）: %s" % e)
        return 1
    root.title("教师消息")
    root.attributes("-topmost", True)
    try:
        root.lift()
        root.focus_force()
    except Exception:
        pass
    w, h = 520, 300
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2)))
    root.configure(bg="#FFFFFF")
    tk.Label(root, text="教师消息", font=("Microsoft YaHei", 14, "bold"),
             bg="#FFFFFF", fg="#1D2129").pack(pady=(18, 8))
    frame = tk.Frame(root, bg="#F7F8FA", highlightbackground="#E5E6EB",
                     highlightthickness=1)
    frame.pack(fill="both", expand=True, padx=22, pady=(0, 12))
    lbl = tk.Label(frame, text=text, font=("Microsoft YaHei", 12),
                   bg="#F7F8FA", fg="#1D2129", wraplength=440, justify="left")
    lbl.pack(padx=14, pady=14, fill="both", expand=True)
    tk.Button(root, text="我知道了", font=("Microsoft YaHei", 11),
              width=14, command=root.destroy).pack(pady=(0, 16))
    try:
        root.bell()
    except Exception:
        pass
    try:
        root.mainloop()
    except Exception:
        pass
    return 0


def show_lock(black=False, text="", pidfile=""):
    import tkinter as tk
    if not text:
        text = ("老师正在讲授\n\n请抬头看屏幕或黑板" if black
                else "本机已被教师锁定\n\n请等待教师解除锁定")
    if pidfile:
        try:
            wc.write_pid_file(pidfile)
        except Exception:
            pass

    # 物理键鼠拦截：锁屏时全部拦截（含注入），黑屏同样拦截
    blocker = None
    try:
        import wininput
        blocker = wininput.InputBlocker()
        blocker.start(allow_injected=False)
    except Exception as e:
        log("锁屏拦截键鼠失败: %s" % e)

    try:
        root = tk.Tk()
    except Exception as e:
        log("无法创建锁屏窗口（缺少 tkinter）: %s" % e)
        return 1
    root.configure(bg="#000000" if black else "#0A0A0E")
    root.overrideredirect(True)
    try:
        root.attributes("-topmost", True)
        root.attributes("-fullscreen", True)
    except Exception:
        pass
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry("%dx%d+0+0" % (sw, sh))
    fg = "#C8CCD8" if not black else "#3A3F4B"
    tk.Label(root, text=text, font=("Microsoft YaHei", 26, "bold"),
             bg="#000000" if black else "#0A0A0E", fg=fg,
             justify="center").pack(expand=True)
    try:
        root.config(cursor="none")
    except Exception:
        pass

    # 吞掉所有按键与鼠标，拒绝关闭
    def _swallow(_e=None):
        return "break"

    root.bind("<Key>", _swallow)
    root.bind("<Button>", _swallow)
    root.bind("<ButtonRelease>", _swallow)
    root.bind("<Motion>", _swallow)
    try:
        root.protocol("WM_DELETE_WINDOW", lambda: None)
    except Exception:
        pass

    def _keep_top():
        try:
            if wc.IS_WIN:
                root.attributes("-topmost", True)
            root.lift()
            root.focus_force()
        except Exception:
            pass
        try:
            root.after(400, _keep_top)
        except Exception:
            pass

    try:
        root.after(300, _keep_top)
        root.focus_force()
    except Exception:
        pass
    try:
        root.mainloop()
    except Exception:
        pass
    try:
        if blocker is not None:
            blocker.stop()
    except Exception:
        pass
    return 0


def main(argv=None):
    args = _parse_args(list(sys.argv[1:] if argv is None else argv))
    if args["lock"]:
        return show_lock(black=args["black"], text=args["text"], pidfile=args["pidfile"])
    if args["message"] is not None:
        return show_message(args["message"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
