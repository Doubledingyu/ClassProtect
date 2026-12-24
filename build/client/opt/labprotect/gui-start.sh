#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# 机房还原客户端 - 图形入口启动器
# 用法: gui-start.sh setup|check
# 说明: 以当前登录用户身份运行 GUI（不提权）。需要 root 的写配置/读日志动作，
#       由 GUI 内部再调用 pkexec 执行命令行程序（命令行不受图形会话限制）。
#       用 pkexec 直接启动 GUI 在 Wayland 下必然失败（root 无法连接用户图形会话），
#       桌面表现就是"双击没反应"。

HERE="$(cd "$(dirname "$0")" && pwd)"
case "${1:-setup}" in
  setup) TITLE="机房还原客户端配置"; PY="$HERE/labprotect-setup-gui.py" ;;
  check) TITLE="机房还原客户端自检"; PY="$HERE/labprotect-check-gui.py" ;;
  *) echo "用法: $0 setup|check" >&2; exit 2 ;;
esac

LOG="${HOME:-/tmp}/.labprotect-gui.log"

# 优先用包内自带的运行时（CPython + PyQt5），这样目标机器没装
# python3-pyqt5 也能开界面——这是"双击没反应"最常见的成因。
PYBIN=""
VEN="$HERE/vendor"
if [ -x "$VEN/bin/python3.8" ] && [ -d "$VEN/lib/python3.8" ]; then
  if PYTHONHOME="$VEN" PYTHONPATH="$VEN/lib/python3.8/site-packages" \
     "$VEN/bin/python3.8" -c "import PyQt5.QtWidgets" >/dev/null 2>&1; then
    PYBIN="$VEN/bin/python3.8"
    export PYTHONHOME="$VEN"
    export PYTHONPATH="$VEN/lib/python3.8/site-packages${PYTHONPATH:+:$PYTHONPATH}"
  fi
fi
if [ -z "$PYBIN" ]; then
  for p in /usr/bin/python3 python3 /usr/bin/python3.8 /usr/bin/python3.7; do
    command -v "$p" >/dev/null 2>&1 || continue
    if "$p" -c "import PyQt5" >/dev/null 2>&1; then PYBIN="$p"; break; fi
  done
fi

msg_box() {  # $1 标题  $2 正文
  local t="$1" b="$2"
  # 优先用 Qt 弹窗：中文显示正常。系统通常没有 zenity/kdialog，
  # 而 xmessage 基于 X11 核心字体，中文会变成一串乱码。
  if [ -n "$PYBIN" ]; then
    "$PYBIN" - "$t" "$b" <<'PYEOF' 2>/dev/null && return 0
import sys
from PyQt5.QtWidgets import QApplication, QMessageBox
app = QApplication(sys.argv[:1])
QMessageBox.warning(None, sys.argv[1], sys.argv[2])
PYEOF
  fi
  if command -v zenity >/dev/null 2>&1; then
    zenity --error --no-wrap --title "$t" --text "$b" 2>/dev/null && return 0
  fi
  if command -v notify-send >/dev/null 2>&1; then
    notify-send -u normal "$t" "$b" 2>/dev/null && return 0
  fi
  if command -v xmessage >/dev/null 2>&1; then   # 最后兜底只用英文，避免乱码
    xmessage -center -title "LabProtect Client" \
      "LabProtect client failed. See log: $LOG" 2>/dev/null
  fi
  echo "[$t] $b" >&2
}

if [ -z "$PYBIN" ]; then
  msg_box "$TITLE - 缺少运行组件" \
"没有找到可用的图形组件（包内自带运行时与系统 PyQt5 都不可用）。

可能是安装包不完整，建议重新安装客户端：
    sudo dpkg -i 机房还原客户端_*_双击安装.deb

若确实要用系统组件，可执行：
    sudo apt install -y python3-pyqt5"
  exit 1
fi

if [ ! -f "$PY" ]; then
  msg_box "$TITLE - 组件缺失" "找不到程序文件：$PY
请重新安装机房还原客户端安装包。"
  exit 1
fi

{
  echo "===== $(date '+%Y-%m-%d %H:%M:%S') 启动 $TITLE ====="
  echo "解释器: $PYBIN  DISPLAY: ${DISPLAY:-未设置}  用户: $(id -un)"
} >> "$LOG" 2>&1

"$PYBIN" "$PY" >> "$LOG" 2>&1
rc=$?
if [ $rc -ne 0 ]; then
  msg_box "$TITLE - 启动失败（退出码 $rc）" \
"最后几行日志：
$(tail -n 15 "$LOG" 2>/dev/null)

完整日志：$LOG"
fi
exit $rc
