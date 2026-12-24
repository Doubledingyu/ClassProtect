# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""
密码与鉴权工具（管理端/客户端共用算法）
- 管理端登录密码: sha256(密码 + 盐)
- 危险命令(解冻/还原等)需携带 auth 哈希，客户端比对 /var/.labprotect/auth
"""
import hashlib
import secrets

SALT = "labprotect2026"


def make_hash(password: str) -> str:
    return hashlib.sha256((SALT + password).encode()).hexdigest()


def new_key() -> str:
    return secrets.token_hex(16)
