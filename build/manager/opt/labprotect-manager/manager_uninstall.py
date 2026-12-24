#!/usr/bin/python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""机房还原管理端 - 受密码保护的卸载程序。

用法：
  sudo labprotect-manager-uninstall              # 输入管理端管理员密码后卸载（保留数据）
  sudo labprotect-manager-uninstall --purge      # 彻底卸载（同时删除 /var/lib/labprotect 数据）
  labprotect-manager-uninstall --verify-only [--password-stdin] [--data-dir DIR]
                                                 # 只校验密码（自检/脚本用），不写标记不卸载

管理端包的 prerm 在 remove/purge 时会检查授权标记
/run/labprotect-manager-uninstall.auth（或环境变量 LABPROTECT_MANAGER_UNINSTALL_FLAG
指向的文件），没有授权就拒绝卸载，避免被随意卸载。
本工具通过验证管理端管理员密码（manager.db 的 admin_pw 哈希；未初始化时比对
/etc/labprotect/initial-password）后才写入授权标记，然后调用 apt/dpkg 卸载。
"""
import getpass
import hashlib
import hmac
import os
import shutil
import sqlite3
import subprocess
import sys
import time

PKG_NAME = "labprotect-manager"
DEFAULT_AUTH = "/run/labprotect-manager-uninstall.auth"
DEFAULT_INITPW = "/etc/labprotect/initial-password"

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def _load_verify_hash():
    try:
        from common.security import verify_hash
        return verify_hash
    except Exception:
        return None


_VERIFY_HASH = _load_verify_hash()


def _hash_dir():
    """返回存放 common/security.py 的所在目录（安装后在 /opt/labprotect-manager）。"""
    return HERE


def _fallback_verify(pw, stored):
    stored = (stored or "").strip()
    if not stored or not pw:
        return False
    if stored.startswith("pbkdf2"):
        parts = stored.split("$")
        if len(parts) != 4:
            return False
        try:
            rounds = int(parts[1])
            digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(parts[2]), rounds).hex()
            return hmac.compare_digest(digest, parts[3])
        except Exception:
            return False
    legacy = hashlib.sha256(("labprotect2026" + pw).encode()).hexdigest()
    return hmac.compare_digest(legacy, stored)


def verify_password(pw, stored):
    """校验管理员密码；优先用包内 common.security.verify_hash（与登录一致）。"""
    if not pw or not stored:
        return False
    if _VERIFY_HASH is not None:
        try:
            return bool(_VERIFY_HASH(pw, stored))
        except Exception:
            pass
    return _fallback_verify(pw, stored)


def find_db(explicit=""):
    """定位管理端数据库 manager.db。"""
    cands = []
    if explicit:
        cands.append(explicit if os.path.isfile(explicit) else os.path.join(explicit, "manager.db"))
    env = os.environ.get("LABPROTECT_DATA", "")
    if env:
        cands.append(os.path.join(env, "manager.db"))
    cands += [
        "/var/lib/labprotect/manager.db",
        "/opt/labprotect-manager/manager.db",
        os.path.expanduser("~/.local/share/labprotect/manager.db"),
    ]
    # 普通用户身份启动过的管理端会把数据放在 ~/.local/share/labprotect
    try:
        for h in sorted(os.listdir("/home")):
            cands.append(os.path.join("/home", h, ".local", "share", "labprotect", "manager.db"))
    except Exception:
        pass
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def stored_admin_hash(db_path):
    if not db_path:
        return ""
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
        row = conn.execute("SELECT value FROM settings WHERE key='admin_pw'").fetchone()
        conn.close()
        return (row[0] if row and row[0] else "")
    except Exception:
        return ""


def initial_password(path=None):
    p = path or os.environ.get("LABPROTECT_INITPW_FILE") or DEFAULT_INITPW
    try:
        with open(p, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def read_password(from_stdin):
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    if sys.stdin.isatty():
        try:
            return getpass.getpass("请输入管理端管理员密码以确认卸载: ")
        except (EOFError, KeyboardInterrupt):
            return ""
    return sys.stdin.readline().rstrip("\r\n")


def write_auth(path):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("ok %d\n" % int(time.time()))
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    purge = "--purge" in args
    verify_only = "--verify-only" in args
    from_stdin = "--password-stdin" in args
    data_dir = ""
    auth_file = os.environ.get("LABPROTECT_MANAGER_UNINSTALL_AUTH") or DEFAULT_AUTH
    if "--data-dir" in args:
        i = args.index("--data-dir")
        if i + 1 < len(args):
            data_dir = args[i + 1]
    if "--auth-file" in args:
        i = args.index("--auth-file")
        if i + 1 < len(args):
            auth_file = args[i + 1]
    if "-h" in args or "--help" in args:
        print(__doc__)
        return 0

    if (not verify_only) and os.geteuid() != 0:
        sys.stderr.write("请用 root 运行：sudo labprotect-manager-uninstall\n")
        return 1

    db = find_db(data_dir)
    stored = stored_admin_hash(db)
    initpw = ""
    if not stored:
        initpw = initial_password()

    if not verify_only:
        print("== 机房还原管理端卸载 ==")
        print("该操作会移除教师机管理端（机房列表、作业、广播等管理功能）。")
        print("如只是升级/维护，请不要卸载。\n")

    # 未初始化（从未启动过管理端、也没有初始密码文件）：没有可校验的密码，提示后放行
    if not stored and not initpw:
        if verify_only:
            print("NO_PASSWORD_RECORD")
            return 0
        print("提示：本机未找到管理员密码记录（管理端可能尚未启动过），将以 root 权限直接卸载。")
    else:
        tries = 1 if (from_stdin or verify_only) else 3
        ok = False
        for n in range(tries):
            pw = read_password(from_stdin)
            if not pw:
                sys.stderr.write("未输入密码，已取消。\n")
                return 1
            if stored and verify_password(pw, stored):
                ok = True
                break
            if initpw and hmac.compare_digest(pw, initpw):
                ok = True
                break
            left = tries - n - 1
            if left > 0:
                sys.stderr.write("密码错误，还可重试 %d 次。\n" % left)
            else:
                sys.stderr.write("密码错误，卸载已被拒绝。请使用管理端登录密码重试。\n")
                return 1
        if ok and verify_only:
            print("PASSWORD_OK")
            return 0
        print("[OK] 密码校验通过")

    if verify_only:
        print("NO_PASSWORD_RECORD")
        return 0

    write_auth(auth_file)
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive",
               LABPROTECT_MANAGER_UNINSTALL_FLAG=auth_file)
    if shutil.which("apt-get"):
        cmd = ["apt-get", "purge" if purge else "remove", "-y", PKG_NAME]
    else:
        cmd = ["dpkg", "--purge" if purge else "--remove", PKG_NAME]
    print("==> 正在卸载…")
    try:
        rc = subprocess.run(cmd, env=env).returncode
    finally:
        try:
            os.remove(auth_file)
        except Exception:
            pass
    if rc == 0:
        print("[OK] 卸载完成")
    else:
        sys.stderr.write("卸载返回码 %d，请查看上方输出。\n" % rc)
    return rc


if __name__ == "__main__":
    sys.exit(main())
