#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""假 iptables：把规则存到 JSON 里，供 tools/test_openfw.sh 离线验证解析逻辑。

只实现 labprotect-openfw 用到的子集：
  iptables -S [链名]
  iptables -C 链 规则...
  iptables -I 链 位置 规则...
  iptables -D 链 规则...
状态文件由环境变量 FAKE_IPT_STATE 指定。
"""
import json
import os
import sys

STATE = os.environ.get("FAKE_IPT_STATE", "/tmp/fake_ipt.json")
BUILTIN = ["INPUT", "OUTPUT", "FORWARD", "PREROUTING", "POSTROUTING"]
POLICY = {"INPUT": "ACCEPT", "OUTPUT": "ACCEPT", "FORWARD": "ACCEPT"}


def load():
    if os.path.exists(STATE):
        with open(STATE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"rules": []}


def save(d):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def norm(rule):
    return " ".join(rule)


def main(argv):
    if not argv:
        print("fake iptables: 需要参数", file=sys.stderr)
        return 2
    op = argv[0]
    d = load()
    rules = d["rules"]

    if op == "-S" or op == "--list-rules":
        target = argv[1] if len(argv) > 1 else ""
        if not target:
            for b in BUILTIN:
                if b in POLICY:
                    print("-P %s %s" % (b, POLICY[b]))
            for r in rules:
                print(norm(r))
        else:
            print("-P %s %s" % (target, POLICY.get(target, "ACCEPT")) if target in POLICY else "")
            for r in rules:
                if len(r) > 1 and r[1] == target:
                    print(norm(r))
        return 0

    if op in ("-C", "--check"):
        chain, spec = argv[1], norm(argv[2:])
        cand = "-A %s %s" % (chain, spec)
        return 0 if any(norm(r) == cand for r in rules) else 1

    if op in ("-I", "--insert"):
        chain = argv[1]
        rest = argv[2:]
        pos = 1
        if rest and rest[0].isdigit():
            pos = int(rest[0])
            rest = rest[1:]
        new = ["-A", chain] + rest
        idx = [i for i, r in enumerate(rules) if len(r) > 1 and r[1] == chain]
        if idx:
            at = idx[min(pos - 1, len(idx) - 1)]
        else:
            at = len(rules)
        rules.insert(at, new)
        save(d)
        return 0

    if op in ("-D", "--delete"):
        chain, spec = argv[1], norm(argv[2:])
        cand = "-A %s %s" % (chain, spec)
        for i, r in enumerate(rules):
            if norm(r) == cand:
                del rules[i]
                save(d)
                return 0
        return 1

    if op in ("-A", "--append"):
        rules.append(["-A"] + argv[1:])
        save(d)
        return 0

    print("fake iptables: 不支持的参数 %s" % op, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
