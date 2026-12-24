#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""忘记管理员密码时，把管理员密码重置为新的随机临时密码（需 sudo）。

用法（教师机终端）：
    sudo labprotect-manager --reset-password

做的事情：
  1. 找到管理端数据库 manager.db，把 admin_pw 换成新随机临时密码的哈希，
     并把 pw_initial 重新置 1 —— 下次打开管理端会再次进入首次使用向导，
     要求用临时密码验证后设置新的管理员账号和密码；
  2. 把临时密码写入 /etc/labprotect/initial-password（及数据目录下 initial-password），
     首次使用向导里的「填入本机初始密码」可直接读取；
  3. 在终端打印新的临时密码。

只依赖 Python 标准库；管理端自带的 vendor Python 或系统 python3 都能运行。
"""
import argparse
import os
import pwd
import secrets
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    from common.security import make_hash
except Exception:  # 直接以 common 目录为根运行时的兜底
    sys.path.insert(0, os.path.join(HERE, "common"))
    from security import make_hash

ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def gen_password(n=10):
    return "".join(secrets.choice(ALPHABET) for _ in range(n))


def candidate_dbs(owner=""):
    cands = []
    env = os.environ.get("LABPROTECT_DATA", "").strip()
    if env:
        cands.append(os.path.join(env, "manager.db"))
    cands.append("/var/lib/labprotect/manager.db")
    cands.append(os.path.join(HERE, "manager.db"))
    homes = []
    if owner:
        try:
            homes.append(pwd.getpwnam(owner).pw_dir)
        except Exception:
            pass
    if os.environ.get("HOME"):
        homes.append(os.environ["HOME"])
    try:
        for d in sorted(os.listdir("/home")):
            homes.append(os.path.join("/home", d))
    except Exception:
        pass
    for h in homes:
        cands.append(os.path.join(h, ".local", "share", "labprotect", "manager.db"))
    out = []
    for c in cands:
        if c not in out and os.path.isfile(c):
            out.append(c)
    return out


def _chown_user(path, owner):
    if not owner:
        return
    try:
        pw = pwd.getpwnam(owner)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _write_password_file(path, pw, owner=""):
    """写入初始密码文件（0640；有 owner 时归到该用户组/用户）。"""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(pw + "\n")
    try:
        os.chmod(path, 0o640)
    except Exception:
        pass
    _chown_user(path, owner)


def reset_admin_password(db_path, pw, files=None, owner=""):
    """更新数据库管理员密码为 pw，并标记为初始密码；返回写成功的密码文件列表。"""
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT OR REPLACE INTO settings VALUES('admin_pw',?)", (make_hash(pw),))
        conn.execute("INSERT OR REPLACE INTO settings VALUES('pw_initial','1')")
        # setup_done 保持原值（pw_initial=1 已足够让管理端进入初始化向导）
        conn.commit()
    finally:
        conn.close()
    written = []
    for path in (files or []):
        if not path:
            continue
        try:
            _write_password_file(path, pw, owner)
            written.append(path)
        except Exception:
            continue
    return written


def main(argv=None):
    ap = argparse.ArgumentParser(description="重置机房还原管理端管理员密码")
    ap.add_argument("--owner", default="", help="管理员所在的桌面用户（sudo 时自动带 SUDO_USER）")
    ap.add_argument("--db", default="", help="指定 manager.db 路径（默认自动查找）")
    ap.add_argument("--file", default="", help="初始密码文件路径（默认 /etc/labprotect/initial-password）")
    a = ap.parse_args(argv)

    if a.db:
        db_path = a.db if os.path.isfile(a.db) else ""
    else:
        cands = candidate_dbs(a.owner)
        db_path = cands[0] if cands else ""
    if not db_path:
        print("未找到管理端数据库 manager.db，无法重置密码。")
        print("请确认管理端已安装并至少运行过一次；或用 --db 指定 manager.db 路径。")
        return 1

    pw = gen_password(10)
    data_dir = os.path.dirname(os.path.abspath(db_path))
    files = []
    if a.file:
        files.append(a.file)
    else:
        files += ["/etc/labprotect/initial-password",
                  os.path.join(data_dir, "initial-password")]
    written = reset_admin_password(db_path, pw, files, a.owner)
    if not written:
        print("数据库已更新，但临时密码文件写入失败；请记录下面的临时密码：")

    print("=" * 68)
    print("  管理员密码已重置")
    print("  数据库：%s" % db_path)
    print("  新临时密码：%s" % pw)
    print("  请保存此密码，然后重新打开「机房还原管理端」：")
    print("  向导会要求输入此临时密码，并设置新的管理员账号和密码。")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
