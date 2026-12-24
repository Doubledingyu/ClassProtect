# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""Windows 一体机屏幕广播接收窗口（全屏显示教师机/被转播同学的画面）。

画面来源由管理端决定：GET {server}/api/broadcast?room=机房1
  房间正在转播某台学生机时返回该学生机的实时画面，否则返回教师机广播画面。
支持 ETag / 304；全屏置顶、不可退出（Esc/关闭都拦截，停播后由 agent 结束本进程）。

依赖 Pillow（读 JPEG）：1_双击安装.bat 会自动 pip install pillow；离线环境可用
  python -m pip install pillow文件名.whl
"""
import io
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import wincommon as wc
from wincommon import log


def _parse_args(argv):
    d = {"server": os.environ.get("LP_SERVER", ""),
         "room": os.environ.get("LP_BROADCAST_ROOM", "")}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--server" and i + 1 < len(argv):
            d["server"] = argv[i + 1]
            i += 2
        elif a == "--room" and i + 1 < len(argv):
            d["room"] = argv[i + 1]
            i += 2
        else:
            i += 1
    return d


def fetch_frame(server, room, etag="", timeout=4.0):
    """拉一帧广播画面。返回 (kind, data, etag)：
       kind="frame" → data 为 JPEG 字节；kind="same" → 304；kind="none" → 没新画面/失败。
    """
    import urllib.error
    base = str(server or "").strip().rstrip("/")
    url = "%s/api/broadcast?room=%s" % (base, urllib.parse.quote(str(room or "")))
    req = urllib.request.Request(url)
    if etag:
        req.add_header("If-None-Match", etag)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            data = r.read()
            new_etag = r.headers.get("ETag", "") or etag
            if len(data) > 100:
                return "frame", data, new_etag
            return "none", b"", etag
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return "same", b"", etag
        return "none", b"", etag
    except Exception:
        return "none", b"", etag


def run_viewer(server, room):
    server = str(server or "").strip().rstrip("/")
    room = str(room or "机房1")
    if not server:
        log("广播窗口：未配置管理端地址")
        return 1
    try:
        import tkinter as tk
        from PIL import Image, ImageTk
    except Exception as e:
        log("广播窗口缺少组件（需要 tkinter + Pillow）: %s" % e)
        return 1

    root = tk.Tk()
    root.title("屏幕广播")
    root.configure(bg="#000000")
    root.overrideredirect(True)
    try:
        root.attributes("-topmost", True)
        root.attributes("-fullscreen", True)
    except Exception:
        pass
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry("%dx%d+0+0" % (sw, sh))
    canvas = tk.Label(root, bg="#000000", fg="#C9CDD4",
                      text="正在接收画面…", font=("Microsoft YaHei", 20))
    canvas.pack(expand=True, fill="both")

    # 学生无法退出：吞掉按键（Esc/Alt+F4 等）
    def _swallow(_e=None):
        return "break"

    root.bind("<Key>", _swallow)
    root.bind("<Escape>", _swallow)
    try:
        root.protocol("WM_DELETE_WINDOW", lambda: None)
    except Exception:
        pass

    q = queue.Queue(maxsize=3)
    stop = {"on": True}
    st = {"etag": "", "got": False, "fail": 0}

    def poll():
        while stop["on"]:
            kind, data, etag = fetch_frame(server, room, st["etag"])
            if kind == "frame":
                st["etag"] = etag
                try:
                    while not q.empty():
                        q.get_nowait()
                except Exception:
                    pass
                q.put(("frame", data))
                st["fail"] = 0
            elif kind == "same":
                st["fail"] = 0
            else:
                st["fail"] += 1
                if st["fail"] % 12 == 1:
                    q.put(("hint", "正在接收画面…" if not st["got"]
                           else ("画面中断，正在重新连接…" if st["fail"] >= 12 else "")))
            time.sleep(0.2)

    threading.Thread(target=poll, name="lp-bc-poll", daemon=True).start()
    img_ref = {"img": None}

    def pump():
        try:
            while True:
                kind, data = q.get_nowait()
                if kind == "frame":
                    try:
                        im = Image.open(io.BytesIO(data)).convert("RGB")
                        # 适应窗口（保持比例居中）
                        cw, ch = max(1, root.winfo_width()), max(1, root.winfo_height())
                        iw, ih = im.size
                        scale = min(cw / float(iw), ch / float(ih))
                        nw, nh = max(1, int(iw * scale)), max(1, int(ih * scale))
                        if (nw, nh) != (iw, ih):
                            im = im.resize((nw, nh), Image.LANCZOS)
                        ph = ImageTk.PhotoImage(im, master=root)
                        img_ref["img"] = ph
                        canvas.configure(image=ph, text="")
                        st["got"] = True
                    except Exception as e:
                        log("广播画面显示失败: %s" % e)
                elif kind == "hint" and data:
                    canvas.configure(image="", text=data)
        except queue.Empty:
            pass
        try:
            root.after(40, pump)
        except Exception:
            pass

    def _keep_top():
        try:
            root.attributes("-topmost", True)
            root.lift()
            root.focus_force()
        except Exception:
            pass
        try:
            root.after(1000, _keep_top)
        except Exception:
            pass

    root.after(40, pump)
    root.after(500, _keep_top)
    try:
        root.mainloop()
    except Exception:
        pass
    stop["on"] = False
    return 0


def main(argv=None):
    args = _parse_args(list(sys.argv[1:] if argv is None else argv))
    server = args["server"]
    room = args["room"]
    if not server or not room:
        conf = wc.load_conf()
        server = server or conf.get("server") or ""
        room = room or conf.get("room") or "机房1"
    return run_viewer(server, room)


if __name__ == "__main__":
    sys.exit(main())
