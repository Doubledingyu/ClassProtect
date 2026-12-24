# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
安全模块：会话令牌、防重放、限流、签名校验、密码强度
设计要点（对标等保 2.0 三级的技术要求）：
  1. 管理端登录 → 颁发短期会话令牌（默认 8 小时），不再裸传密码哈希
  2. 令牌用 HMAC 绑定来源 IP，防止令牌被窃取后异地使用
  3. 所有管理写操作校验令牌 + 时间戳 + nonce（防重放）
  4. 登录失败限流（5 次/5 分钟锁定），防暴力破解
  5. 客户端上报用共享密钥 HMAC 签名，防伪造
  6. 密码强度校验 + PBKDF2 慢哈希存储
"""
import os
import json
import time
import hmac
import base64
import hashlib
import secrets
import ipaddress
import re

# ---------------- 密码哈希（PBKDF2-HMAC-SHA256，兼容旧 sha256） ----------------
SALT = "labprotect2026"
PBKDF2_ROUNDS = 120000


def make_hash(password: str) -> str:
    """新格式：pbkdf2$轮数$盐$摘要；旧数据为纯 sha256 hex"""
    salt = SALT.encode()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_hash(password: str, stored: str) -> bool:
    """恒定时间比对，同时兼容旧 sha256 格式（登录成功后可自动升级）"""
    if not stored:
        return False
    if stored.startswith("pbkdf2$"):
        try:
            _, rounds, salt_hex, digest = stored.split("$")
            dk = hashlib.pbkdf2_hmac("sha256", password.encode(),
                                     bytes.fromhex(salt_hex), int(rounds))
            return hmac.compare_digest(dk.hex(), digest)
        except Exception:
            return False
    legacy = hashlib.sha256((SALT + password).encode()).hexdigest()
    return hmac.compare_digest(legacy, stored)


def is_legacy_hash(stored: str) -> bool:
    return bool(stored) and not stored.startswith("pbkdf2$")


def password_strength(pw: str):
    """返回 (ok, 提示)。要求：≥8 位，含字母与数字，不能是弱口令"""
    weak = {"admin123", "12345678", "password", "123456", "admin888",
            "qwerty12", "88888888", "adminadmin"}
    if len(pw) < 8:
        return False, "密码至少 8 位"
    if pw.lower() in weak:
        return False, "该密码过于常见，请更换"
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        return False, "密码需同时包含字母和数字"
    return True, ""


def new_key(n=32) -> str:
    return secrets.token_hex(n)


# ---------------- 会话令牌 ----------------
class SessionStore:
    """内存会话表（管理端单机运行，够用且无落盘泄露风险）"""

    def __init__(self, ttl=8 * 3600):
        self.ttl = ttl
        self._s = {}

    def issue(self, ip: str) -> str:
        tok = secrets.token_urlsafe(32)
        self._s[tok] = {"ip": ip, "exp": time.time() + self.ttl,
                        "nonces": {}, "created": time.time()}
        return tok

    def check(self, tok: str, ip: str) -> bool:
        e = self._s.get(tok)
        if not e:
            return False
        if e["exp"] < time.time():
            self._s.pop(tok, None)
            return False
        # 令牌绑定 IP：防窃取后异地使用
        try:
            same = ipaddress.ip_address(e["ip"]) == ipaddress.ip_address(ip)
        except Exception:
            same = e["ip"] == ip
        return same

    def check_nonce(self, tok: str, nonce: str, ts) -> bool:
        """防重放：nonce 不得重复，时间戳偏离不超过 120 秒"""
        e = self._s.get(tok)
        if not e or not nonce:
            return False
        try:
            if abs(time.time() - float(ts)) > 120:
                return False
        except Exception:
            return False
        now = time.time()
        e["nonces"] = {k: v for k, v in e["nonces"].items() if now - v < 300}
        if nonce in e["nonces"]:
            return False
        e["nonces"][nonce] = now
        return True

    def revoke(self, tok: str):
        self._s.pop(tok, None)

    def gc(self):
        now = time.time()
        for k in [k for k, v in self._s.items() if v["exp"] < now]:
            self._s.pop(k, None)


# ---------------- 登录限流 ----------------
class RateLimiter:
    """按 IP 统计失败次数，超阈值锁定"""

    def __init__(self, max_fail=5, window=300, lock=600):
        self.max_fail, self.window, self.lock = max_fail, window, lock
        self._f = {}

    def blocked(self, ip: str) -> int:
        """返回剩余锁定秒数，0 表示未锁定"""
        rec = self._f.get(ip)
        if not rec:
            return 0
        if rec.get("until", 0) > time.time():
            return int(rec["until"] - time.time())
        return 0

    def fail(self, ip: str):
        rec = self._f.setdefault(ip, {"n": 0, "first": time.time(), "until": 0})
        if time.time() - rec["first"] > self.window:
            rec.update(n=0, first=time.time())
        rec["n"] += 1
        if rec["n"] >= self.max_fail:
            rec["until"] = time.time() + self.lock
            rec["n"] = 0
            rec["first"] = time.time()

    def reset(self, ip: str):
        self._f.pop(ip, None)


# ---------------- 客户端签名 ----------------
def sign_client(secret: str, token: str, ts, body: bytes) -> str:
    msg = f"{token}|{ts}|".encode() + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def verify_client(secret: str, token: str, ts, body: bytes, sig: str) -> bool:
    try:
        if abs(time.time() - float(ts)) > 300:      # 5 分钟有效期
            return False
    except Exception:
        return False
    return hmac.compare_digest(sign_client(secret, token, ts, body), sig or "")


# ---------------- 输入清洗 ----------------
def safe_name(name: str) -> str:
    """防止路径穿越：只保留文件名部分，过滤危险字符"""
    if not name:
        return ""
    name = os.path.basename(name.replace("\\", "/"))
    name = re.sub(r"[\x00-\x1f]", "", name)
    if name in ("", ".", "..") or name.startswith("."):
        return ""
    return name[:200]


def clean_text(s: str, maxlen=500) -> str:
    """命令参数文本清洗：去控制字符、限长"""
    if s is None:
        return ""
    s = str(s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s)
    return s[:maxlen]
