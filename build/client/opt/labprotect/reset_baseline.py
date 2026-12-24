#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""清空学生机全部还原点并解除冻结（释放磁盘空间 / 配置排除大目录后重建用）。

用法（root）： sudo labprotect-reset-baseline
"""
import sys
sys.path.insert(0, "/opt/labprotect")
try:
    from protect import reset_baselines
    ok, msg = reset_baselines()
    print(msg)
    sys.exit(0 if ok else 1)
except Exception as e:
    print("清空还原点失败: %s" % e)
    sys.exit(1)
