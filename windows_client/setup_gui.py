# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""Windows 一体机客户端配置窗口（桌面 ClassProtect-Setup 快捷方式启动）。

功能：
  - 填写/自动发现 管理端地址、机房（功能室）、管理员密码、安装密钥（可选）；
  - “加入控制系统”：向管理端换取安装密钥、保存配置、创建桌面快捷方式与开机自启、
    后台启动 agent_win.py；
  - “取消自启并退出系统”：结束后台程序并删除开机自启；
  - “启动屏幕广播”：手动打开广播接收窗口。
"""
import os
import sys

import wincommon as wc
import winsetup_lib as wsl
from wincommon import log


def join_system(server, room, password="", secret=""):
    """执行接入流程（不弹窗，供界面和自检共用）。返回 (ok, msg, conf)。"""
    server = wsl.normalize_server(server)
    room = str(room or "").strip() or "机房1"
    secret = str(secret or "").strip()
    password = str(password or "").strip()
    if not server:
        return False, "请填写管理端地址（如 http://192.168.1.10:8600）", {}
    ok, health = wsl.check_health(server)
    if not ok:
        return False, health.get("error") or "连接管理端失败", {}
    ahash = ""
    if not secret:
        ok2, secret, ahash, msg2 = wsl.fetch_secret(server, password)
        if not ok2:
            return False, msg2, {}
    else:
        # 手动填了安装密钥：先用它试注册一次，确认密钥正确
        tok = wc.get_token()
        try:
            st, r = wc.http_json(server, "POST", "/api/register", {
                "token": tok, "hostname": __import__("socket").gethostname(),
                "serial": "", "mac": wc.local_mac(), "ip": wc.local_ip(server),
                "os_info": "Windows", "room": room, "secret": secret, "apps": [],
            }, timeout=8)
        except Exception as e:
            return False, "连不上管理端：%s" % e, {}
        if st != 200 or not r.get("ok"):
            return False, "注册失败：%s" % (r.get("error") or ("HTTP %d" % st)), {}
        ahash = str(r.get("auth_hash") or "")
    if not wc.save_conf(server, room, secret):
        return False, "保存配置失败（目录可能不可写）", {}
    if ahash:
        wc.save_auth_hash(ahash)
    # 桌面快捷方式 + 开机自启
    if wc.IS_WIN:
        sok, smsg = wsl.create_shortcuts()
        if not sok:
            log("创建快捷方式警告: %s" % smsg)
    # 启动后台
    wsl.kill_running_agent()
    wc.spawn_detached([sys.executable, os.path.join(wc.APP_DIR, "agent_win.py"), "--silent"]) \
        if wc.IS_WIN else None
    log("已加入控制系统：%s 机房=%s" % (server, room))
    return True, "已加入控制系统\n管理端：%s\n机房：%s\n客户端版本：%s" % (
        server, room, wc.app_version()), {"server": server, "room": room, "secret": secret}


def main():
    import tkinter as tk
    from tkinter import messagebox, ttk

    conf = wc.load_conf()
    root = tk.Tk()
    root.title("课堂管理系统 Windows 一体机客户端 配置")
    root.geometry("520x420")
    root.resizable(False, False)
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    tk.Label(root, text="课堂管理系统 · Windows 一体机客户端",
             font=("Microsoft YaHei", 14, "bold")).pack(pady=(16, 4))
    tk.Label(root, text="版本 %s    （不支持冻结/还原功能，仅提供教学管理功能）" % wc.app_version(),
             font=("Microsoft YaHei", 9), fg="#86909C").pack(pady=(0, 12))

    frm = tk.Frame(root)
    frm.pack(fill="x", padx=28)
    vars_ = {}
    rows = [
        ("server", "管理端地址：", conf.get("server", "") or "http://192.168.1.10:8600"),
        ("room", "机房/功能室：", conf.get("room", "") or "机房1"),
        ("password", "管理员密码：", ""),
        ("secret", "安装密钥：", conf.get("secret", "")),
    ]
    for i, (key, label, default) in enumerate(rows):
        tk.Label(frm, text=label, font=("Microsoft YaHei", 10), anchor="e",
                 width=12).grid(row=i, column=0, sticky="e", pady=6)
        v = tk.StringVar(value=default)
        if key == "password":
            e = tk.Entry(frm, textvariable=v, width=36, show="*")
        else:
            e = tk.Entry(frm, textvariable=v, width=36)
        e.grid(row=i, column=1, sticky="w", pady=6)
        vars_[key] = v

    tip = tk.Label(root, text="管理员密码与教师机管理端一致；安装密钥可留空（联网时自动获取）。",
                   font=("Microsoft YaHei", 9), fg="#86909C")
    tip.pack(pady=(8, 4))

    status = tk.StringVar(value="未连接" if not conf.get("server") else "已配置：%s" % conf.get("server"))
    tk.Label(root, textvariable=status, font=("Microsoft YaHei", 9), fg="#2E7CF6").pack(pady=(2, 8))

    btns = tk.Frame(root)
    btns.pack(pady=4)

    def do_discover():
        status.set("正在搜索管理端…")
        root.update_idletasks()
        try:
            cands = wsl.discover_servers(timeout=1.6)
        except Exception as e:
            cands = []
            log("自动发现异常: %s" % e)
        if not cands:
            messagebox.showinfo("自动发现", "局域网内没有找到管理端。\n请确认教师机已开机，或直接在管理端地址填 http://教师机IP:8600。")
            status.set("未找到管理端")
            return
        best = cands[0]
        vars_["server"].set(best.get("server") or "")
        if best.get("room_default"):
            vars_["room"].set(best.get("room_default"))
        if best.get("secret") and not vars_["secret"].get().strip():
            vars_["secret"].set(best.get("secret") or "")
        status.set("已发现：%s（%s）" % (best.get("server"), best.get("via") or ""))

    def do_join():
        status.set("正在连接并加入…")
        root.update_idletasks()
        ok, msg, _conf = join_system(vars_["server"].get(), vars_["room"].get(),
                                     vars_["password"].get(), vars_["secret"].get())
        if ok:
            status.set("已加入控制系统")
            messagebox.showinfo("加入成功", msg + "\n\n桌面已创建 ClassProtect-Setup（配置）与 ClassProtect-Broadcast（广播）。")
        else:
            status.set("加入失败")
            messagebox.showerror("加入失败", msg)

    def do_broadcast():
        srv = wsl.normalize_server(vars_["server"].get())
        room = vars_["room"].get().strip() or "机房1"
        if not srv:
            messagebox.showwarning("提示", "请先填写管理端地址")
            return
        if wc.IS_WIN:
            wc.spawn_detached([sys.executable, os.path.join(wc.APP_DIR, "winbroadcast.py"),
                               "--server", srv, "--room", room])
        status.set("已打开广播窗口（若有广播会全屏显示）")

    def do_exit():
        wsl.remove_autostart()
        wsl.kill_running_agent()
        for pf in (wc.LOCKER_PID_FILE, wc.BROADCAST_PID_FILE):
            pid = wc.read_pid_file(pf)
            if pid and wc.pid_alive(pid):
                wc.kill_pid(pid)
            try:
                if os.path.exists(pf):
                    os.remove(pf)
            except Exception:
                pass
        messagebox.showinfo("已退出", "已取消开机自启并结束后台程序。\n彻底卸载时删除本文件夹和桌面两个快捷方式即可。")
        root.destroy()

    tk.Button(btns, text="自动发现", width=11, command=do_discover).grid(row=0, column=0, padx=4)
    tk.Button(btns, text="加入控制系统", width=15,
              command=do_join).grid(row=0, column=1, padx=4)
    tk.Button(btns, text="启动屏幕广播", width=13,
              command=do_broadcast).grid(row=0, column=2, padx=4)

    btns2 = tk.Frame(root)
    btns2.pack(pady=(14, 4))
    tk.Button(btns2, text="取消自启并退出系统", width=22,
              command=do_exit).grid(row=0, column=0, padx=4)
    tk.Button(btns2, text="关闭", width=10,
              command=root.destroy).grid(row=0, column=1, padx=4)

    tk.Label(root, text="配置保存在本文件夹 labprotect.conf；日志在 data\\agent.log",
             font=("Microsoft YaHei", 8), fg="#A0A8B4").pack(side="bottom", pady=8)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
