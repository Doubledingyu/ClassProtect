#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
机房还原客户端 - 卸载前密码验证
供 dpkg prerm / labprotect-uninstall / /opt/labprotect/uninstall.sh 共用。

用法：
  python3 adminverify.py                         # 交互式输入（回显 * ）
  python3 adminverify.py --stdin                 # 从标准输入读一行（批量脚本用）
  python3 adminverify.py --stdin --flag /run/x   # 校验通过后创建标记文件
退出码：0 通过；1 密码错误或无法验证
"""
import os
import sys
import hmac
import getpass
import hashlib

AUTH_FILE = "/var/.labprotect/auth"
CONF_FILE = "/etc/labprotect.conf"
SALT = b"labprotect2026"
ROUNDS = 120000


def _digest(password, salt, rounds):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds).hex()


def load_stored():
    """读取本机保存的管理密码哈希；没有则返回空串（只取首行、去掉空白与BOM）"""
    try:
        with open(AUTH_FILE, "r", errors="replace") as f:
            s = f.readline().strip().lstrip("\ufeff")
        return s
    except Exception:
        return ""


def _parse_pbkdf2(stored):
    """容错解析 pbkdf2$轮数$盐$摘要；异常内容返回 None 而不是崩溃"""
    parts = stored.split("$")
    if len(parts) != 4:
        return None
    tag, rounds, salt_hex, digest = parts
    if not tag.startswith("pbkdf2"):
        return None
    try:
        return int(rounds), salt_hex, digest
    except Exception:
        return None


def verify(password):
    stored = load_stored()
    if not stored:
        return False
    if stored.startswith("pbkdf2"):
        parsed = _parse_pbkdf2(stored)
        if parsed is None:
            # 文件内容异常（被改动/损坏）→ 记录并交由在线校验兜底
            sys.stderr.write("提示：本机密码校验文件格式异常，将尝试由管理端验证。\n")
            return False
        rounds, salt_hex, digest = parsed
        try:
            got = _digest(password, bytes.fromhex(salt_hex), rounds)
            return hmac.compare_digest(got, digest)
        except Exception:
            return False
    # 旧格式：sha256(salt + password)
    legacy = hashlib.sha256((SALT.decode() + password).encode()).hexdigest()
    return hmac.compare_digest(legacy, stored)


def server_of():
    try:
        import json
        return json.load(open(CONF_FILE)).get("server", "")
    except Exception:
        return ""


def online_verify(password):
    """本机没有哈希时，尝试让管理端验证（管理端已验证过登录密码）"""
    srv = server_of()
    if not srv:
        return False
    try:
        import requests
        r = requests.post(f"{srv}/api/login", json={"password": password}, timeout=6).json()
        return bool(r.get("ok"))
    except Exception:
        return False


def read_password(from_stdin):
    if from_stdin:
        line = sys.stdin.readline()
        return line.rstrip("\r\n")
    # 终端：不回显；无终端时退回读一行
    if sys.stdin.isatty():
        try:
            return getpass.getpass("请输入管理密码以确认卸载: ")
        except (EOFError, KeyboardInterrupt):
            return ""
    return sys.stdin.readline().rstrip("\r\n")


def main():
    args = sys.argv[1:]
    from_stdin = "--stdin" in args
    flag = ""
    if "--flag" in args:
        i = args.index("--flag")
        if i + 1 < len(args):
            flag = args[i + 1]

    if not load_stored():
        sys.stderr.write("本机尚未配置管理密码（未运行 labprotect-setup），无法校验。\n")
        return 1

    tries = 1 if from_stdin else 3
    for n in range(tries):
        pw = read_password(from_stdin)
        if not pw:
            sys.stderr.write("未输入密码，已取消。\n")
            return 1
        if verify(pw) or online_verify(pw):
            break
        left = tries - n - 1
        if left > 0:
            sys.stderr.write(f"密码错误，还可重试 {left} 次。\n")
        else:
            sys.stderr.write("密码错误，卸载已被拒绝。若密码已忘记，请联系管理端重置后重试。\n")
            return 1

    if flag:
        try:
            with open(flag, "w") as f:
                f.write("ok\n")
            os.chmod(flag, 0o600)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
