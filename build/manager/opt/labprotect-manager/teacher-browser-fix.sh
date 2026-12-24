#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# ==============================================================
#  教师机「奇安信可信浏览器打不开」排查与修复
#
#  背景：奇安信可信浏览器是 Chromium 内核，同一 profile 同时冷启动多个进程
#  （例如一次「批量打开网页 → 本地打开」同时调起很多条网址）容易抢 SingletonLock
#  卡成“没有窗口的后台进程”；之后桌面点浏览器 / 管理端点本地打开，都只是把网址
#  转给这个卡住的实例，表现就是整机浏览器打不开。
#
#  用法：
#     bash 教师机_奇安信浏览器打不开_修复.sh          # 只检查，不改任何东西
#     bash 教师机_奇安信浏览器打不开_修复.sh --fix    # 清理残留进程/锁；仍不行时备份并重置浏览器配置
# ==============================================================
set -u
FIX=0
[ "${1:-}" = "--fix" ] && FIX=1

echo "=============================================================="
echo " 奇安信可信浏览器 打不开 排查"
echo "=============================================================="

echo ""
echo "== 1. 浏览器进程 =="
if pgrep -a -f 'qaxbrowser' >/dev/null 2>&1; then
  pgrep -a -f 'qaxbrowser' | head -20
else
  echo "   当前没有 qaxbrowser 进程"
fi

echo ""
echo "== 2. 磁盘空间（主目录与 /tmp） =="
df -h "$HOME" /tmp 2>/dev/null | sed 's/^/   /'

echo ""
echo "== 3. 根分区与/或 /tmp 权限 =="
ls -ld /tmp "$HOME/.config" 2>/dev/null | sed 's/^/   /'

echo ""
echo "== 4. X 连接数（接近 250 时新 GUI 程序会打不开） =="
if command -v xdpyinfo >/dev/null 2>&1 && [ -n "${DISPLAY:-}" ]; then
  xdpyinfo 2>/dev/null | grep -i 'number of extensions\|maximum request\|clients' | sed 's/^/   /'
else
  echo "   跳过（没有 xdpyinfo 或无 DISPLAY）"
fi

echo ""
echo "== 5. 残留的 Chromium 单实例锁（/tmp/.org.chromium.Chromium.*） =="
ls -ld /tmp/.org.chromium.Chromium.* 2>/dev/null | head -10 | sed 's/^/   /' || echo "   无"

echo ""
echo "== 6. 直接冷启动一次浏览器（看终端报错） =="
LOG=/tmp/qax-fix-check.log
: > "$LOG"
if [ -x /usr/bin/qaxbrowser-safe-stable ]; then
  timeout 6 /usr/bin/qaxbrowser-safe-stable --new-window about:blank >"$LOG" 2>&1 &
  sleep 4
  ERR=$(grep -iE 'error|failed|denied|cannot|missing|maximum|no such|权限|拒绝|失败' "$LOG" | grep -v 'ukuireload\|smbios\|secure_dns\|mesa\|libGL\|gpu-process\|ContextResult\|trustagent\|dpkg' | head -6)
  if [ -n "$ERR" ]; then
    echo "   启动日志里的关键报错："
    printf '%s\n' "$ERR" | sed 's/^/     /'
  else
    echo "   启动日志没有明显致命错误（窗口应在 1~3 秒内出现）"
  fi
else
  echo "   找不到 /usr/bin/qaxbrowser-safe-stable"
fi

if [ "$FIX" != "1" ]; then
  echo ""
  echo "以上为只读检查。若确认浏览器打不开，可执行修复："
  echo "    bash \"$0\" --fix"
  echo "（修复会先结束残留 qaxbrowser 进程并清理 /tmp 下失效的单实例锁；"
  echo "  只有在仍启动失败时，才会先把 ~/.config/qaxbrowser 改名备份再重置，不会直接删除数据。）"
  exit 0
fi

echo ""
echo "== 开始修复 =="
if pgrep -f 'qaxbrowser' >/dev/null 2>&1; then
  echo "--> 结束残留的 qaxbrowser 进程…"
  pkill -f 'qaxbrowser' 2>/dev/null || true
  sleep 1
  pkill -9 -f 'qaxbrowser' 2>/dev/null || true
  sleep 0.5
fi
# 没有浏览器进程时，/tmp 下的 Chromium 单实例目录都是失效残留，可安全清掉
if ! pgrep -f 'qaxbrowser' >/dev/null 2>&1; then
  echo "--> 清理失效的单实例锁目录…"
  rm -rf /tmp/.org.chromium.Chromium.* 2>/dev/null || true
fi

echo "--> 再试一次冷启动…"
: > "$LOG"
timeout 8 /usr/bin/qaxbrowser-safe-stable --new-window about:blank >"$LOG" 2>&1 &
sleep 5
if pgrep -f 'qaxbrowser' >/dev/null 2>&1; then
  echo "   [OK] 浏览器进程已启动，请看屏幕上是否出现浏览器窗口。"
  echo "   如果仍看不到窗口，执行： rm -rf /tmp/.org.chromium.Chromium.*  后注销重新登录一次。"
  exit 0
fi

echo "   [!] 仍未能启动，准备重置用户浏览器配置（先备份，不删除数据）…"
TS=$(date '+%Y%m%d%H%M%S')
if [ -d "$HOME/.config/qaxbrowser" ]; then
  BK="$HOME/.config/qaxbrowser.bak-$TS"
  mv "$HOME/.config/qaxbrowser" "$BK" && echo "   已备份到：$BK"
fi
rm -rf /tmp/.org.chromium.Chromium.* 2>/dev/null || true
timeout 8 /usr/bin/qaxbrowser-safe-stable --new-window about:blank >"$LOG" 2>&1 &
sleep 5
if pgrep -f 'qaxbrowser' >/dev/null 2>&1; then
  echo "   [OK] 重置配置后浏览器已能启动。"
  echo "   需要恢复旧书签/登录时，把备份目录里需要的文件拷回 ~/.config/qaxbrowser。"
else
  echo "   [失败] 浏览器仍无法启动，请把下面日志发给维护人员："
  grep -iE 'error|failed|denied|cannot|missing|maximum|no such' "$LOG" | head -10 | sed 's/^/     /'
  echo "   也可以试：清理 X 连接（注销重新登录/重启电脑）后再打开。"
fi
exit 0
