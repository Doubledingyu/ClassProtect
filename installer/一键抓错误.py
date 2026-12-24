#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
机房管理软件 —— 一键抓错误 / 现场诊断工具
================================================
用法：双击运行（Linux 用 .desktop，Windows 用 .bat），
      或命令行： python3 一键抓错误.py [--headless] [--out 路径]

它会自动判断自己是"管理端 / Linux学生机 / Windows一体机"中的哪种角色，
把排查 Problems 所需的信息收集到一份报告，放到桌面（或 --out 指定路径）。
把生成的报告文件发给技术支持即可。

纯标准库实现，不依赖 requests / PyQt5。
"""

import os
import sys
import io
import re
import json
import time
import socket
import platform
import subprocess
import datetime
import traceback

IS_WIN = os.name == "nt"

REPORT = []
SECTION = "=" * 72


def line(s=""):
    REPORT.append(str(s))


def header(title):
    line()
    line(SECTION)
    line("  " + title)
    line(SECTION)


def run(cmd, timeout=8):
    """执行命令，返回 (stdout+stderr, 是否成功)。"""
    try:
        p = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout)
        out = p.stdout.decode("utf-8", "replace").strip()
        return out, p.returncode == 0
    except subprocess.TimeoutExpired:
        return "(命令超时: %s)" % cmd, False
    except Exception as e:
        return "(执行异常: %s)" % e, False


def read_file(path, limit=20000, mask=True):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read(limit)
    except Exception as e:
        return "(无法读取 %s : %s)" % (path, e)
    if mask:
        # 脱敏：token / 密码 / secret
        txt = re.sub(r'("?(?:token|password|passwd|secret|client_secret)"?\s*[:=]\s*)[^,\n}"\']+',
                     r"\1<已脱敏>", txt, flags=re.I)
    return txt


def desktop_dir():
    if IS_WIN:
        d = os.path.join(os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")
    else:
        d = os.path.join(os.path.expanduser("~"), "桌面")
        if not os.path.isdir(d):
            d = os.path.join(os.path.expanduser("~"), "Desktop")
    if not os.path.isdir(d):
        d = os.path.expanduser("~")
    return d


def detect_role():
    """判断本机角色。返回 (角色标签, 说明)。可同时命中，取最强特征。"""
    roles = []
    # 管理端特征：manager.db / server.py
    for base in ("/opt/labprotect-manager", "/opt/labprotect/manager"):
        if os.path.isfile(os.path.join(base, "manager.db")):
            roles.append(("管理端", base))
    # Linux 学生机特征
    if os.path.isfile("/etc/labprotect.conf") or os.path.isdir("/opt/labprotect"):
        roles.append(("Linux学生机", "/opt/labprotect"))
    # Windows 一体机特征
    if IS_WIN:
        roles.append(("Windows一体机", os.getcwd()))
    if not roles:
        return ("未识别", "未发现本机安装特征（也可在管理端电脑上运行本工具）")
    return roles[-1]


# ---------------------------------------------------------------- 采集项

def collect_system():
    header("1. 系统信息")
    line("生成时间 : " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    line("系统      : " + platform.platform())
    line("架构      : " + platform.machine())
    line("Python    : " + platform.python_version())
    line("主机名    : " + socket.gethostname())
    try:
        line("本机IP    : " + socket.gethostbyname(socket.gethostname()))
    except Exception:
        line("本机IP    : 获取失败")
    if not IS_WIN:
        out, _ = run("cat /etc/os-release 2>/dev/null | head -6")
        if out:
            line("发行版    : " + out.replace("\n", " | "))
        out, _ = run("date")
        line("系统时间  : " + out)


def collect_role():
    header("2. 角色识别")
    role, base = detect_role()
    line("角色 : %s" % role)
    line("路径 : %s" % base)
    return role, base


def collect_config(role):
    header("3. 本机配置")
    if IS_WIN:
        for p in (os.path.join(desktop_dir(), "labprotect.conf"),
                  os.path.join(os.path.expanduser("~"), "labprotect.conf"),
                  os.path.join(os.getcwd(), "labprotect.conf")):
            if os.path.isfile(p):
                line("[文件] " + p)
                line(read_file(p))
                return
        line("(未找到 labprotect.conf，可能在其它目录)")
    else:
        line("[配置] /etc/labprotect.conf")
        line(read_file("/etc/labprotect.conf"))
        line()
        out, _ = run("ls -la /opt/labprotect/ 2>/dev/null")
        line("[学生机程序目录 /opt/labprotect]")
        line(out or "(不存在)")


def collect_service(role):
    header("4. 服务 / 进程状态")
    if IS_WIN:
        out, _ = run('tasklist /FI "IMAGENAME eq python.exe" 2>&1')
        line("[Python 进程]")
        line(out)
        out, _ = run('netstat -ano | findstr ":8600" 2>&1')
        line("[端口 8600]")
        line(out or "(未监听)")
    else:
        for svc in ("labprotect-agent", "labprotect-boot", "labprotect-freeze",
                    "labprotect-dirty", "labprotect-initbase"):
            out, ok = run("systemctl is-active %s 2>&1" % svc)
            line("%-20s : %s" % (svc, out or ("未知" if not ok else "")))
        out, _ = run("cat /var/.labprotect/last_restore.json 2>/dev/null")
        line("[最近一次还原结果 last_restore.json] " + (out or "(无)"))
        out, _ = run("python3 -c \"import json;d=json.load(open('/var/.labprotect/dirty.json'));"
                     "print('dirty ready=%s overflow=%s clean=%s paths=%d' % (d.get('ready'),"
                     "d.get('overflow'),d.get('clean'),len(d.get('paths') or [])))\" 2>/dev/null")
        line("[脏文件追踪] " + (out or "(无 dirty.json)"))
        out, _ = run("tail -20 /var/.labprotect/initbase.log 2>/dev/null")
        if out:
            line("[后台建立初始还原点 initbase.log]")
            line(out)
        out, _ = run("systemctl status labprotect-agent --no-pager -l 2>&1 | head -30")
        line()
        line("[labprotect-agent 状态详情]")
        line(out)
        out, _ = run("ss -ltnp 2>/dev/null | grep -E ':8600' || netstat -ltnp 2>/dev/null | grep ':8600'")
        line()
        line("[端口 8600 监听]")
        line(out or "(未监听)")


def collect_journal(role):
    header("5. 客户端运行日志（最近 120 行）")
    if IS_WIN:
        # Windows 一体机日志：优先 agent 自己写的日志文件，其次事件查看器
        found = False
        for p in (os.path.join(os.getcwd(), "agent.log"),
                  os.path.join(desktop_dir(), "labprotect-agent.log"),
                  os.path.join(os.environ.get("TEMP", "/tmp"), "labprotect-agent.log")):
            if os.path.isfile(p):
                line("[日志] " + p)
                line(read_file(p, limit=12000, mask=False))
                found = True
        if not found:
            line("(未找到 agent 日志文件；当前版本日志输出到控制台)")
        out, _ = run('wevtutil qe Application /c:30 /rd:true /f:text 2>&1 | findstr /i "python error labprotect" 2>&1')
        line()
        line("[系统事件日志相关条目]")
        line(out or "(无)")
    else:
        # 新版持久日志（含被吞掉的异常）
        for p in ("/var/log/labprotect-agent.log",
                  "/opt/labprotect-manager/labprotect-server.log",
                  "/opt/labprotect/manager/labprotect-server.log"):
            if os.path.isfile(p):
                line("[日志文件] " + p)
                line(read_file(p, limit=15000, mask=False))
                line()
        out, _ = run("journalctl -u labprotect-agent -n 120 --no-pager 2>&1")
        line("[journal: labprotect-agent]")
        line(out or "(无 journal 日志，可能不是 systemd 启动)")
        out, _ = run("journalctl -u labprotect-boot -n 40 --no-pager 2>&1")
        line()
        line("[开机还原服务 labprotect-boot]")
        line(out or "(无)")
        out, _ = run("journalctl -u labprotect-dirty -u labprotect-freeze -u labprotect-initbase "
                     "-n 60 --no-pager 2>&1")
        line()
        line("[秒级冻结服务 labprotect-dirty / labprotect-freeze / labprotect-initbase]")
        line(out or "(无)")


def collect_server_db():
    """若本机是管理端，直接读数据库拿最关键的执行结果。"""
    header("6. 管理端数据库（命令执行结果 / 日志 / 审计）")
    db = None
    for base in ("/opt/labprotect-manager", "/opt/labprotect/manager", os.getcwd()):
        p = os.path.join(base, "manager.db")
        if os.path.isfile(p):
            db = p
            break
    if not db:
        line("(本机未发现 manager.db —— 请在管理端电脑上运行本工具以抓取此项)")
        return
    line("数据库 : " + db)
    try:
        import sqlite3
        conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        conn.row_factory = sqlite3.Row

        def show(title, sql, n=40):
            line()
            line("---- %s ----" % title)
            try:
                rows = conn.execute(sql).fetchall()
                if not rows:
                    line("(空)")
                for r in rows[:n]:
                    line(" | ".join("%s=%s" % (k, r[k]) for k in r.keys()))
            except Exception as e:
                line("(查询失败: %s)" % e)

        def fmt_epoch(v):
            try:
                return datetime.datetime.fromtimestamp(float(v)).strftime("%m-%d %H:%M:%S")
            except Exception:
                return str(v)

        line()
        line("---- 最近命令执行（含失败原因，排障最重要） ----")
        try:
            rows = conn.execute("SELECT created_at, token, action, status, result "
                                "FROM commands ORDER BY id DESC LIMIT 40").fetchall()
            if not rows:
                line("(空)")
            for r in rows:
                who = dict(conn.execute("SELECT hostname FROM machines WHERE token=?", (r["token"],)).fetchone() or {}).get("hostname", r["token"][:10] if r["token"] else "?")
                line("%s | %s | %s | %s | %s | %s" % (
                    fmt_epoch(r["created_at"]), who, r["action"], r["status"], r["result"], ""))
        except Exception as e:
            line("(查询失败: %s)" % e)

        line()
        line("---- 机器在线状态 ----")
        try:
            rows = conn.execute("SELECT hostname, ip, room, status, last_seen FROM machines "
                                "ORDER BY last_seen DESC").fetchall()
            if not rows:
                line("(空)")
            for r in rows:
                line("hostname=%s | ip=%s | room=%s | status=%s | last_seen=%s" % (
                    r["hostname"], r["ip"], r["room"], r["status"], fmt_epoch(r["last_seen"])))
        except Exception as e:
            line("(查询失败: %s)" % e)

        show("服务端运行日志",
             "SELECT ts, msg FROM logs ORDER BY id DESC LIMIT 60")
        show("审计日志",
             "SELECT ts, ip, event, detail, level FROM audit ORDER BY id DESC LIMIT 60")
        conn.close()
    except Exception as e:
        line("(数据库读取失败: %s)" % e)


def collect_connectivity():
    header("7. 连通性自检")
    # 读配置里的 server 地址
    server = None
    conf = "/etc/labprotect.conf"
    if IS_WIN:
        for p in (os.path.join(os.getcwd(), "labprotect.conf"),
                  os.path.join(desktop_dir(), "labprotect.conf")):
            if os.path.isfile(p):
                conf = p
                break
    txt = read_file(conf, mask=False) if os.path.isfile(conf) else ""
    m = re.search(r'["\']?server["\']?\s*[:=]\s*["\']?(https?://[^"\'},\s]+)', txt)
    if m:
        server = m.group(1)
    line("管理端地址 : " + (server or "(未从配置读到，默认 127.0.0.1:8600)"))
    target = (server or "http://127.0.0.1:8600").rstrip("/") + "/api/health"
    try:
        import urllib.request
        with urllib.request.urlopen(target, timeout=4) as r:
            line("健康检查   : OK  " + r.read(200).decode("utf-8", "replace"))
    except Exception as e:
        line("健康检查   : 失败  %s: %s" % (e.__class__.__name__, e))
    out, _ = run("ping -c 2 127.0.0.1 2>&1 || ping -n 2 127.0.0.1 2>&1")
    line()
    line("[本地回环 ping]")
    line(out)


def collect_disk():
    header("8. 磁盘与残余日志")
    if not IS_WIN:
        out, _ = run("df -h 2>&1 | head -20")
        line(out)
        out, _ = run("ls -la /var/log/labprotect* 2>/dev/null")
        line()
        line("[labprotect 相关日志文件]")
        line(out or "(无独立日志文件)")
    else:
        out, _ = run("wmic logicaldisk get size,freespace,caption 2>&1")
        line(out)


def collect_all():
    REPORT[:] = []
    line("机房管理软件 —— 一键错误诊断报告")
    line("诊断工具版本 : 1.0")
    line("=" * 72)
    steps = [collect_system, collect_role, lambda: collect_config(detect_role()[0]),
             lambda: collect_service(detect_role()[0]), lambda: collect_journal(detect_role()[0]),
             collect_server_db, collect_connectivity, collect_disk]
    for fn in steps:
        try:
            fn()
        except Exception:
            header("采集异常: " + fn.__name__)
            line(traceback.format_exc())
    line()
    line(SECTION)
    line("  报告结束 —— 请把本文件完整发给技术支持")
    line(SECTION)
    return "\n".join(REPORT)


def save_report(text, out=None):
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    role, _ = detect_role()
    fname = "机房诊断报告_%s_%s.txt" % (role.replace("一体机", "机"), ts)
    if out:
        if out.lower().endswith(".txt") or (os.path.exists(out) and not os.path.isdir(out)):
            path = out
        else:
            if not os.path.isdir(out):
                os.makedirs(out, exist_ok=True)
            path = os.path.join(out, fname)
    else:
        path = os.path.join(desktop_dir(), fname)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path, None
    except Exception as e:
        return None, str(e)


def gui_main():
    try:
        import tkinter as tk
        from tkinter import scrolledtext, messagebox
    except Exception:
        # 无 tkinter：退化为命令行
        print("[无图形界面，使用命令行模式]")
        text = collect_all()
        path, err = save_report(text)
        print("报告已生成:" if path else "生成失败:", path or err)
        return
    root = tk.Tk()
    root.title("机房管理 - 一键抓错误")
    root.geometry("560x420")
    lbl = tk.Label(root, text="点下面按钮抓取现场信息，生成报告后发给我", font=("Microsoft YaHei", 11))
    lbl.pack(pady=8)
    btn = tk.Button(root, text="开始抓取", font=("Microsoft YaHei", 12), height=2)
    txt = scrolledtext.ScrolledText(root, wrap="word", height=16)

    def on_click():
        btn.config(state="disabled", text="抓取中...")
        root.update()
        text = collect_all()
        path, err = save_report(text)
        txt.delete("1.0", "end")
        if path:
            preview = text[:4000] + ("\n...(完整内容见文件)" if len(text) > 4000 else "")
            txt.insert("end", preview)
            messagebox.showinfo("完成", "报告已保存到桌面：\n%s\n\n请把这个文件发给技术支持。" % path)
        else:
            txt.insert("end", text)
            messagebox.showerror("失败", "报告保存失败: %s" % err)
        btn.config(state="normal", text="重新抓取")

    btn.config(command=on_click)
    btn.pack(fill="x", padx=20)
    txt.pack(fill="both", expand=True, padx=12, pady=8)
    root.mainloop()


def main():
    args = sys.argv[1:]
    if "--headless" in args:
        text = collect_all()
        out = None
        if "--out" in args:
            i = args.index("--out")
            if i + 1 < len(args):
                out = args[i + 1]
        path, err = save_report(text, out)
        print(text)
        print("\n[报告路径] " + (path or ("失败: " + err)))
    else:
        gui_main()


if __name__ == "__main__":
    main()
