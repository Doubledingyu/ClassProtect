#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""学生端「文件提交」弹窗拖拽上传自检（离屏，无需真实显示器）：

  1. 弹窗开启整窗拖放（acceptDrops + 事件过滤器 + 拖入提示层）；
  2. 把文件拖到标题文字 / 提示文字 / 列表 / 对话框空白处都能加入提交列表，
     拖入时提示层出现、松手后消失，文件自动勾选；
  3. 拖入文件夹会递归找出符合类型要求的文件；
  4. 类型不符的文件被忽略并给出提示，不会阻塞弹窗；
  5. 重复拖入同一文件不会重复添加；中文/空格/括号文件名正常。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_CLI = os.path.join(ROOT, "build", "client", "opt", "labprotect")
PY = "/usr/bin/python3" if os.path.isfile("/usr/bin/python3") else sys.executable
SCRIPT = os.path.join(BUILD_CLI, "collect_dialog.py")

PASS = 0
FAIL = 0


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail else ""))


def run_selftest(extra, path, exts="docx"):
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["DISPLAY"] = os.environ.get("DISPLAY", ":0")
    env["NO_PROXY"] = "*"
    env.update(extra)
    args = [PY, SCRIPT, "--selftest", "--server", "http://127.0.0.1:1",
            "--token", "tk", "--path", path, "--exts", exts]
    try:
        r = subprocess.run(args, capture_output=True, text=True, env=env, timeout=40)
    except Exception as e:
        return {}
    for ln in reversed((r.stdout or "").splitlines()):
        ln = ln.strip()
        if ln.startswith("{") and ln.endswith("}"):
            try:
                return json.loads(ln)
            except Exception:
                pass
    return {}


def main():
    tmp = tempfile.mkdtemp(prefix="lp_dnd_")
    try:
        base = os.path.join(tmp, "base")
        empty = os.path.join(tmp, "empty")
        ext = os.path.join(tmp, "ext")
        folder = os.path.join(tmp, "folder")
        sub = os.path.join(folder, "子目录")
        for d in (base, empty, ext, sub):
            os.makedirs(d, exist_ok=True)

        def touch(d, name, data=b"x"):
            with open(os.path.join(d, name), "wb") as f:
                f.write(data)

        touch(base, "已有作业.docx")
        touch(base, "忽略.txt")
        touch(ext, "拖入 的作业 (1).docx")
        touch(ext, "不对格式.txt")
        touch(folder, "说明书.pdf")
        touch(folder, "readme.txt")
        touch(sub, "草稿.docx")

        print("== 弹窗拖放入口（整窗） ==")
        d = run_selftest({}, base)
        ok(bool(d.get("accept_drops")) and bool(d.get("list_accept_drops"))
           and bool(d.get("has_overlay")) and bool(d.get("has_filter")),
           "弹窗/列表可接收拖放，已安装整窗事件过滤器与拖入提示层",
           (d.get("accept_drops"), d.get("has_overlay")))
        ok(d.get("count") == 1 and d.get("checked") == 1,
           "指定目录中符合类型的文件照常预勾选",
           "%s/%s" % (d.get("count"), d.get("checked")))

        print("== 拖到窗口任意位置都能加入列表 ==")
        drop_file = os.path.join(ext, "拖入 的作业 (1).docx")
        for target, desc in (("title", "标题文字区"), ("hint", "提示文字区"),
                             ("list", "文件列表区"), ("dialog", "对话框空白处")):
            d = run_selftest({"LP_COLLECT_DND_TARGET": target,
                              "LP_COLLECT_DND_TEST_PATHS": drop_file},
                             empty, "docx")
            info = (d.get("dnd") or {}).get(target) or {}
            ok(bool(info.get("enter_accepted")) and bool(info.get("drop_accepted")),
               "拖到%s：接收拖入并接受松手" % desc, info)
            ok(bool(info.get("overlay_on")) and bool(info.get("overlay_off")),
               "拖到%s：拖入时显示提示层、松手后自动收起" % desc, info)
            ok(d.get("count") == 1 and d.get("checked") == 1
               and "已拖入 1 个文件" in str(d.get("tip", "")),
               "拖到%s：文件加入列表并自动勾选" % desc,
               (d.get("count"), d.get("tip")))

        print("== 拖入文件夹 / 多文件 / 类型过滤 ==")
        d = run_selftest({"LP_COLLECT_DND_TARGET": "title",
                          "LP_COLLECT_DND_TEST_PATHS": folder}, empty, "docx,pdf")
        names = sorted(os.path.basename(x) for x in d.get("files", []))
        ok(d.get("count") == 2 and names == sorted(["说明书.pdf", "草稿.docx"]),
           "拖入文件夹：递归找出 docx、pdf，忽略 txt", d.get("files"))

        d = run_selftest({"LP_COLLECT_DND_TARGET": "list",
                          "LP_COLLECT_DND_TEST_PATHS": drop_file + "|" + folder},
                         empty, "docx")
        ok(d.get("count") == 2, "一次拖入多个文件/文件夹可全部加入",
           d.get("files"))

        d = run_selftest({"LP_COLLECT_DND_TARGET": "title",
                          "LP_COLLECT_DND_TEST_PATHS": os.path.join(ext, "不对格式.txt")},
                         empty, "docx")
        ok(d.get("checked") == 0 and not (d.get("files") or [])
           and "类型不符" in str(d.get("tip", "")),
           "拖入类型不符的文件：忽略并提示，不弹错卡住", d.get("tip"))

        print("== 去重 ==")
        d = run_selftest({"LP_COLLECT_DROP_PATHS": drop_file + "|" + drop_file},
                         empty, "docx")
        ok(d.get("drop_added") == 1 and d.get("drop_count") == 1
           and d.get("drop_checked") == 1,
           "重复拖入同一文件不会重复添加", (d.get("drop_added"), d.get("drop_count")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n==== 结果：%d 通过 / %d 失败 ====" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
