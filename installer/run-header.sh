#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# ClassProtect 1.0 银河麒麟通用自解压安装包（ARM64 / x86_64）
#
# 用法（任选其一）：
#   1. 双击本文件 → 弹出图形安装向导
#   2. 终端执行： bash 课堂管理系统_xxx_一键安装包.run（不需要可执行权限）
#   3. 如果双击后被记事本/vim 当成文本打开：说明文件从 U 盘/共享目录拷贝后
#      丢了可执行权限。终端里执行 bash 文件名.run 即可；
#      或 右键文件 → 属性 → 权限 → 勾选「允许作为程序执行」后再双击。
set -e
SELF="$0"
MARK=$(grep -an '^__PAYLOAD_BELOW__$' "$SELF" | head -n 1 | cut -d: -f1)
case "$MARK" in
  ''|*[!0-9]*)
    echo "错误：安装包载荷标记缺失，文件可能已损坏，请重新拷贝一份" >&2
    exit 1 ;;
esac
TMP=$(mktemp -d /tmp/labprotect-run.XXXXXX)
trap 'rm -rf "$TMP"' EXIT
tail -n +$((MARK + 1)) "$SELF" | tar -xmzf - -C "$TMP" || {
  echo "错误：解压安装包失败（文件可能损坏或拷贝不完整，请重新拷贝一份）" >&2
  exit 1
}
if [ ! -f "$TMP/install.sh" ]; then
  echo "错误：安装包内容不完整（缺少 install.sh），请重新拷贝一份" >&2
  exit 1
fi

# 找 python3（有的系统不在 /usr/bin 下）
PY=$(command -v python3 2>/dev/null || true)
if [ -z "$PY" ] && [ -x /usr/bin/python3 ]; then PY=/usr/bin/python3; fi

if [ "$#" -eq 0 ]; then
  # 干净机器（没装过 WorkBuddy 等环境）可能没有 python3-pyqt5：
  # 有 PyQt5 走图形安装向导，没有就自动改用终端文字菜单安装（不需要图形库）；
  # 命令行带参数（manager/client/all/--check/--help/--menu）直接交给 install.sh。
  if [ -n "$PY" ] && "$PY" -c 'import PyQt5.QtWidgets' >/dev/null 2>&1; then
    exec "$PY" "$TMP/install_gui.py"
  else
    echo "提示：系统未安装 python3-pyqt5，改用终端菜单安装（无需图形库，操作一样简单）。"
    exec /bin/bash "$TMP/install.sh" --menu
  fi
else
  exec /bin/bash "$TMP/install.sh" "$@"
fi
__PAYLOAD_BELOW__
