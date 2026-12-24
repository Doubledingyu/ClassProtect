# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""入口体检：把所有按钮/菜单入口和它的实现逐个对一遍。

报障原话是"有些功能有入口，进去啥也没有"。这类问题有三种形态：
  1. 绑定的方法不存在（AttributeError，点了才炸）
  2. 方法体是空的 / 只有 pass（点了没反应）
  3. 方法体只有一个 QMessageBox 提示（等于没实现）
  4. 控件建了但从来没人往里写数据（运行日志之前就是这样）

这个脚本负责揪出 1/2/3 和"建了不填"的控件；第 4 类靠 CHECKS 里的人工清单兜。

用法: python3 tools/audit_entries.py
"""
import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(HERE, "manager", "manager.py")

# 这些方法只弹提示是合理的（确认框、说明页），不算空壳
ALLOW_PROMPT_ONLY = {
    "do_clean_offline", "confirm_dangerous", "show_about", "help", "open_help",
    "show_gdpr", "show_license", "check_update", "open_log_dir", "copy_addr",
    "choose_wallpaper", "preview_font",
}

PROMPT_CALLS = {"QMessageBox.information", "QMessageBox.warning", "QMessageBox.critical",
                "QMessageBox.about"}

# Qt 自带的槽：绑按钮时不需要我们实现
QT_BUILTIN_SLOTS = {"reject", "accept", "close", "show", "hide", "open", "deleteLater",
                    "raise_", "lower", "clear", "repaint", "update"}

problems = []


def report(kind, name, line, extra=""):
    problems.append((kind, name, line, extra))


def main():
    src = open(SRC, encoding="utf-8").read()
    tree = ast.parse(src)

    # 收集 MainWindow 及其它类的方法：名字 -> (节点, 起始行)
    methods = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for f in node.body:
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    methods.setdefault(f.name, []).append((node.name, f))

    def method_body_size(name):
        """返回方法体的"有效语句数"（去掉 docstring / pass）。"""
        for cls, f in methods.get(name, []):
            n = 0
            for st in f.body:
                if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant) \
                        and isinstance(st.value.value, str):
                    continue                      # docstring
                if isinstance(st, ast.Pass):
                    continue
                n += 1
            return n
        return None

    def only_prompts(name):
        for cls, f in methods.get(name, []):
            for st in f.body:
                if isinstance(st, ast.Expr) and isinstance(st.value, ast.Constant):
                    continue
                # 只有 return QMessageBox.xxx(...) 或 QMessageBox.xxx(...) 一种动作
                calls = []
                for sub in ast.walk(st):
                    if isinstance(sub, ast.Call):
                        calls.append(sub)
                if not calls:
                    return False
                if not all(isinstance(c.func, ast.Attribute)
                           and isinstance(c.func.value, ast.Name)
                           and c.func.value.id == "QMessageBox" for c in calls):
                    return False
            return True
        return False

    # ---- 1. 按钮/菜单里引用的 self.xxx 是否都有定义 ----
    refs = set(re.findall(r"self\.([a-zA-Z_]\w*)\s*[,)]", src))
    handler_refs = set()
    # 形如 ("标签", self.method, "提示")
    for m in re.finditer(r'\(\s*"[^"]*"\s*,\s*self\.([a-zA-Z_]\w*)\s*[,)]', src):
        handler_refs.add(m.group(1))
    for m in re.finditer(r'\.clicked\.connect\(\s*self\.([a-zA-Z_]\w*)', src):
        handler_refs.add(m.group(1))

    attrs = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Attribute):
                    attrs.add(t.attr)
    # self.xxx = ... 形式的属性也算已定义
    for m in re.finditer(r"self\.([a-zA-Z_]\w*)\s*=[^=]", src):
        attrs.add(m.group(1))

    print("== 1. 入口绑定的方法是否存在 ==")
    missing = sorted(h for h in handler_refs
                     if h not in methods and h not in attrs
                     and h not in QT_BUILTIN_SLOTS)
    for h in missing:
        report("方法缺失", h, 0)
        print("  [!!] self.%s 被按钮/菜单引用，但没有定义" % h)
    if not missing:
        print("  [OK] %d 个入口全部能找到实现" % len(handler_refs))

    print("\n== 2. 方法体是否为空 ==")
    empty = []
    for h in sorted(handler_refs):
        if h in attrs and h not in methods:
            continue
        n = method_body_size(h)
        if n == 0:
            empty.append(h)
            report("空方法", h, 0)
            print("  [!!] self.%s 方法体为空（点了没反应）" % h)
    if not empty:
        print("  [OK] 没有空实现")

    print("\n== 3. 是否只有弹窗提示、没有真实动作 ==")
    promptonly = []
    for h in sorted(handler_refs):
        if h in ALLOW_PROMPT_ONLY or h not in methods:
            continue
        if only_prompts(h):
            promptonly.append(h)
            report("仅弹提示", h, 0)
            print("  [!!] self.%s 只有一个提示框，没有实际动作" % h)
    if not promptonly:
        print("  [OK] 没有只弹提示的假实现")

    # ---- 4. 建了控件却从没被赋值（"进去啥也没有"）----
    print("\n== 4. 只建不填的控件 ==")
    widget_attrs = {}
    for m in re.finditer(r"self\.(\w+)\s*=\s*(QTableWidget|QPlainTextEdit|QTextEdit|QListWidget)\(", src):
        widget_attrs[m.group(1)] = m.group(2)
    silent = []
    for name, kind in widget_attrs.items():
        uses = re.findall(r"self\.%s\.(\w+)" % re.escape(name), src)
        writes = {"setRowCount", "setItem", "setHtml", "setPlainText", "append",
                  "insertPlainText", "addItem", "addItems", "setText", "appendPlainText"}
        reads = {"toPlainText", "text", "toHtml", "currentText", "document"}
        # 带 placeholder 又被读取的文本框是"用户输入框"，程序本来就不该往里写
        is_input = ("setPlaceholderText" in uses) and bool(set(uses) & reads)
        if is_input:
            continue
        if not (set(uses) & writes):
            silent.append((name, kind))
            report("只建不填", name, 0)
            print("  [!!] self.%s (%s) 从来没有人往里写数据" % (name, kind))
    if not silent:
        print("  [OK] 所有列表/表格/文本框都有写入点")

    print("\n" + "-" * 60)
    if problems:
        print("发现 %d 处问题：" % len(problems))
        for k, n, ln, ex in problems:
            print("  - [%s] %s %s" % (k, n, ex))
        return 1
    print("入口体检通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
