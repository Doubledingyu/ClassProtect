# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""Windows 一体机资产/软件清单/资源用量采集（标准库 + Win32 API，尽量不依赖外部命令）。"""
import ctypes
import glob
import os
import platform
import shutil
import socket
import threading
import time

from wincommon import IS_WIN, load_conf, local_ip, local_mac, run_hidden, log

_APPS_LOCK = threading.Lock()
_APPS_CACHE = {"ts": 0.0, "sig": "", "apps": None}
_SERIAL_CACHE = {"v": None}


def os_pretty():
    if IS_WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
                def get(n):
                    try:
                        v, _t = winreg.QueryValueEx(k, n)
                        return str(v)
                    except Exception:
                        return ""
                prod = get("ProductName") or "Windows"
                ver = get("DisplayVersion") or get("ReleaseId") or ""
                build = get("CurrentBuildNumber") or get("CurrentBuild") or ""
                # Windows 11 的 ProductName 仍写 Windows 10，用内部版本号区分
                try:
                    if int(str(build).split(".")[0]) >= 22000 and "Windows 10" in prod:
                        prod = prod.replace("Windows 10", "Windows 11")
                except Exception:
                    pass
                s = prod
                if ver:
                    s += " " + ver
                if build:
                    s += " (Build %s)" % build
                return s
        except Exception:
            pass
    try:
        return platform.platform()
    except Exception:
        return "Windows"


def serial_number():
    if _SERIAL_CACHE["v"] is not None:
        return _SERIAL_CACHE["v"]
    val = ""
    env = os.environ.get("LABPROTECT_WIN_SERIAL", "").strip()
    if env:
        val = env
    elif IS_WIN:
        rc, out = run_hidden(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_BIOS).SerialNumber"], timeout=6)
        cand = (out or "").strip().splitlines()[-1].strip() if (out or "").strip() else ""
        if rc == 0 and cand and len(cand) <= 64:
            val = cand
        else:
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                    r"SOFTWARE\Microsoft\Cryptography") as k:
                    g, _t = winreg.QueryValueEx(k, "MachineGuid")
                    val = str(g)
            except Exception:
                val = ""
    _SERIAL_CACHE["v"] = val or "N/A"
    return _SERIAL_CACHE["v"]


def _start_menu_dirs():
    dirs = []
    envs = [os.environ.get("ProgramData", ""), os.environ.get("APPDATA", "")]
    home = os.path.expanduser("~")
    dirs += [os.path.join(envs[0], r"Microsoft\Windows\Start Menu\Programs"),
             os.path.join(envs[1], r"Microsoft\Windows\Start Menu\Programs"),
             os.path.join(home, r"AppData\Roaming\Microsoft\Windows\Start Menu\Programs")]
    # 测试环境可用环境变量追加/替换扫描目录
    ov = os.environ.get("LABPROTECT_WIN_APPS_DIRS", "").strip()
    if ov:
        dirs = [x for x in ov.split(os.pathsep) if x]
    out = []
    for d in dirs:
        if d and os.path.isdir(d) and d not in out:
            out.append(d)
    return out


def installed_apps(force=False):
    """扫描开始菜单 .lnk（Windows 桌面应用），返回 [{"name","exec"}]。

    exec 用快捷方式完整路径：Windows 启动时 os.startfile(.lnk) 等价于
    双击快捷方式（会自动带上工作目录/参数）。
    """
    now = time.time()
    with _APPS_LOCK:
        if (not force) and _APPS_CACHE["apps"] is not None and now - _APPS_CACHE["ts"] < 120:
            return list(_APPS_CACHE["apps"])
        apps = []
        seen = set()
        for d in _start_menu_dirs():
            for root, _dirs, files in os.walk(d):
                for fn in files:
                    low = fn.lower()
                    if not (low.endswith(".lnk") or low.endswith(".url")):
                        continue
                    name = os.path.splitext(fn)[0].strip()
                    if not name or name.startswith("Uninstall") or name.startswith("卸载"):
                        continue
                    # 跳过“卸载 xxx”这类入口
                    if "uninstall" in low or "卸载" in name:
                        continue
                    full = os.path.join(root, fn)
                    key = name.lower()
                    if key in seen:
                        continue
                    seen.add(key)
                    apps.append({"name": name, "exec": full})
                    if len(apps) >= 300:
                        break
                if len(apps) >= 300:
                    break
            if len(apps) >= 300:
                break
        apps.sort(key=lambda x: x["name"].lower())
        sig = "|".join("%s=%s" % (a["name"], a["exec"]) for a in apps)[:2000]
        _APPS_CACHE.update({"ts": now, "sig": sig, "apps": apps})
        return list(apps)


def _memory_status():
    """返回 (总GB, 可用GB, 已用GB, 百分比)。"""
    if IS_WIN:
        try:
            from ctypes import wintypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", wintypes.DWORD),
                            ("dwMemoryLoad", wintypes.DWORD),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = MEMORYSTATUSEX()
            ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                total = ms.ullTotalPhys / 1024.0 ** 3
                avail = ms.ullAvailPhys / 1024.0 ** 3
                used = max(0.0, total - avail)
                pct = int(round(used * 100.0 / total)) if total > 0 else 0
                return total, avail, used, pct
        except Exception:
            pass
    try:
        # 非 Windows（自检环境）：读 /proc/meminfo
        mi = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" in line:
                    k, v = line.split(":", 1)
                    mi[k] = int(v.strip().split()[0])
        total = mi.get("MemTotal", 0) / 1024.0 ** 2
        avail = mi.get("MemAvailable", mi.get("MemFree", 0)) / 1024.0 ** 2
        used = max(0.0, total - avail)
        pct = int(round(used * 100.0 / total)) if total > 0 else 0
        return total, avail, used, pct
    except Exception:
        return 0.0, 0.0, 0.0, 0


def _root_drive():
    d = os.environ.get("SystemDrive") or (os.environ.get("LABPROTECT_WIN_DRIVE") or "")
    if d:
        return d if d.endswith("\\") or d.endswith("/") else d + os.sep
    return "/" if not IS_WIN else "C:\\"


def _disk_usage(path):
    try:
        u = shutil.disk_usage(path)
        return u.total, u.used, u.free
    except Exception:
        return 0, 0, 0


def resource_usage():
    """心跳上报的资源用量（与管理端报告视图字段一致）。"""
    out = {}
    total, avail, used, pct = _memory_status()
    if total > 0:
        out["mem_used_mb"] = round(used * 1024.0, 1)
        out["mem_total_mb"] = round(total * 1024.0, 1)
        out["mem_pct"] = int(pct)
    try:
        tot, us, fr = _disk_usage(_root_drive())
        if tot > 0:
            out["disk_used_gb"] = round(us / 1024.0 ** 3, 1)
            out["disk_total_gb"] = round(tot / 1024.0 ** 3, 1)
            out["disk_pct"] = int(round(us * 100.0 / tot))
    except Exception:
        pass
    return out


def _cpu_name():
    if IS_WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                v, _t = winreg.QueryValueEx(k, "ProcessorNameString")
                if v:
                    return " ".join(str(v).split())
        except Exception:
            pass
    try:
        p = platform.processor()
        return p or platform.machine() or "未知处理器"
    except Exception:
        return "未知处理器"


def _gpu_name():
    if IS_WIN:
        rc, out = run_hidden(
            ["powershell", "-NoProfile", "-Command",
             "(Get-CimInstance Win32_VideoController).Name -join '；'"], timeout=6)
        cand = (out or "").strip()
        if rc == 0 and cand:
            return cand[:200]
    return "—"


def _uptime_sec():
    if IS_WIN:
        try:
            v = ctypes.windll.kernel32.GetTickCount64()
            return int(v // 1000)
        except Exception:
            pass
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as f:
            return int(float(f.read().split()[0]))
    except Exception:
        return 0


def _human_uptime(sec):
    sec = int(sec or 0)
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    if d:
        return "%d 天 %d 小时 %d 分钟" % (d, h, m)
    if h:
        return "%d 小时 %d 分钟" % (h, m)
    return "%d 分钟" % m


def _is_uefi():
    if IS_WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SYSTEM\CurrentControlSet\Control") as k:
                v, _t = winreg.QueryValueEx(k, "PEFirmwareType")
                return "UEFI" if int(v) == 2 else "Legacy BIOS"
        except Exception:
            pass
    return "—"


def _disks():
    out = []
    if IS_WIN:
        try:
            import ctypes
            from ctypes import wintypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for i in range(26):
                if not (mask & (1 << i)):
                    continue
                root = "%s:\\" % chr(ord("A") + i)
                # 只保留固定盘（DRIVE_FIXED=3）
                if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:
                    continue
                tot, us, fr = _disk_usage(root)
                if tot > 0:
                    out.append({"name": root, "size": "%.1f GB" % (tot / 1024.0 ** 3),
                                "mount": root,
                                "used": "%.1f GB 已用 / %.1f GB 可用" % (us / 1024.0 ** 3, fr / 1024.0 ** 3)})
        except Exception:
            pass
    else:
        tot, us, fr = _disk_usage("/")
        if tot > 0:
            out.append({"name": "/", "size": "%.1f GB" % (tot / 1024.0 ** 3),
                        "mount": "/"})
    return out


def _net_list():
    out = []
    ip = local_ip((load_conf() or {}).get("server") or "")
    mac = local_mac()
    ips = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            a = info[4][0]
            if a and not a.startswith("127.") and a not in ips:
                ips.append(a)
    except Exception:
        pass
    if ip and ip not in ips:
        ips.insert(0, ip)
    for a in ips[:4]:
        out.append({"name": "网卡", "ip": a, "mac": mac if a == ip else ""})
    return out, ips


def collect_assets():
    """完整资产信息（字段与管理端资产详情页对应）。"""
    a = {}
    try:
        conf = load_conf()
        a["os"] = os_pretty()
        a["os_name"] = a["os"]
        a["os_version"] = platform.version()
        a["kernel"] = platform.version()
        a["arch"] = platform.machine()
        a["hostname"] = socket.gethostname()
        a["ip"] = local_ip(conf.get("server") or "")
        a["mac"] = local_mac()
        a["default_iface"] = "以太网/WLAN"
        up = _uptime_sec()
        a["uptime_sec"] = up
        a["uptime"] = _human_uptime(up)
        try:
            a["timezone"] = time.strftime("%Z (UTC%z)")
        except Exception:
            pass
        a["boot_mode"] = _is_uefi()

        # 硬件：系统/主板/BIOS 用轻量查询，失败留空
        if IS_WIN:
            rc, out = run_hidden(
                ["powershell", "-NoProfile", "-Command",
                 "$cs=Get-CimInstance Win32_ComputerSystem;"
                 "$b=Get-CimInstance Win32_BIOS;"
                 "$bb=Get-CimInstance Win32_BaseBoard;"
                 "$os=Get-CimInstance Win32_OperatingSystem;"
                 "Write-Output ($cs.Manufacturer+'|'+$cs.Model+'|'+$b.SerialNumber+'|'+$b.SMBIOSBIOSVersion+'|'+$bb.Product+'|'+($os.TotalVisibleMemorySize))"],
                timeout=8)
            if rc == 0 and "|" in (out or ""):
                parts = (out or "").strip().splitlines()[-1].split("|")
                if len(parts) >= 5:
                    a["vendor"] = parts[0].strip()
                    a["product"] = parts[1].strip()
                    ser = parts[2].strip()
                    if ser and ser.lower() not in ("none", "to be filled by o.e.m.", "default string"):
                        a["serial"] = ser
                    a["bios"] = parts[3].strip()
                    a["board"] = parts[4].strip()
        if not a.get("serial"):
            a["serial"] = serial_number()

        # CPU
        a["cpu"] = _cpu_name()
        try:
            a["cpu_threads"] = int(os.cpu_count() or 0)
            a["cpu_cores"] = a["cpu_threads"]
        except Exception:
            pass
        # 内存
        total, avail, used, pct = _memory_status()
        if total > 0:
            a["mem"] = "%.1f GB 内存" % total
            a["mem_detail"] = "已用 %.1f GB / 可用 %.1f GB（%d%%）" % (used, avail, pct)
        else:
            a["mem"] = "—"
        # 磁盘
        ds = _disks()
        a["disks"] = ds
        a["disk"] = "\n".join("%s %s" % (d["name"], d.get("size", "")) for d in ds) or "—"
        try:
            tot, us, fr = _disk_usage(_root_drive())
            if tot > 0:
                a["root_disk"] = "%.1f GB 已用 / %.1f GB 总量（%d%%）" % (
                    us / 1024.0 ** 3, tot / 1024.0 ** 3, int(round(us * 100.0 / tot)))
        except Exception:
            pass
        a["gpu"] = _gpu_name()
        nets, ips = _net_list()
        a["net"] = nets
        a["net_ifaces"] = "\n".join("%s：%s %s" % (n["name"], n["ip"], n["mac"]) for n in nets) or "—"
        apps_list = installed_apps()
        a["apps_count"] = len(apps_list)
        a["apps"] = "、".join(x["name"] for x in apps_list[:80])
        a["packages_count"] = len(apps_list)
        a["packages"] = "%d 个桌面程序" % len(apps_list)
        key_names = [x["name"] for x in apps_list
                     if any(k in x["name"].lower() for k in (
                         "office", "wps", "chrome", "browser", "浏览器", "edge",
                         "wechat", "微信", "qq", "钉钉", "希沃", "python", "7-zip"))]
        a["key_soft"] = "\n".join(key_names[:12]) or "—"
        a["client_type"] = "Windows 教学一体机客户端 %s" % (
            open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION"),
                 "r", encoding="utf-8").read().strip()
            if os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION"))
            else "1.0.8")
    except Exception as e:
        log("采集资产异常: %s" % e)
    return a
