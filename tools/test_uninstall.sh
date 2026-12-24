#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# 离线验证客户端卸载脚本（prerm / postrm）：
#   · 绝不交互、绝不卡住（无 tty / 有 pty 两种情况都必须 2 秒内返回 0）
#   · 纯学生机：菜单入口、帮助目录、图标、开机放行单元全部清干净
#   · 教师机双装：只删客户端自己的东西，管理端的入口/共享文件/防火墙单元不动
# 用 LABPROTECT_ROOT 指向临时根目录演练，不碰真实系统。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PRERM="$ROOT/build/client/DEBIAN/prerm"
POSTRM="$ROOT/build/client/DEBIAN/postrm"
T="$(mktemp -d /tmp/lp_uninst.XXXXXX)"
trap 'rm -rf "$T"' EXIT
pass=0; fail=0
ck() { if [ "$1" = "0" ]; then echo "  [PASS] $2"; pass=$((pass+1)); else echo "  [FAIL] $2"; fail=$((fail+1)); fi; }

mk_tree() {
  local R="$1" dual="$2"
  rm -rf "$R"; mkdir -p "$R"
  mkdir -p "$R/opt/labprotect" "$R/opt/labshare" "$R/var/.labprotect" "$R/var/log/labprotect"
  # 3.1.70+ 卸载保护：需要有效的管理员授权标记才允许 remove/purge
  mkdir -p "$R/run"
  echo "ok $(date +%s)" > "$R/run/labprotect-uninstall.auth"
  mkdir -p "$R/etc/systemd/system" "$R/usr/share/applications" "$R/usr/share/labprotect/help"
  mkdir -p "$R/usr/share/icons/hicolor/48x48/apps"
  printf '{"server":"http://1.2.3.4:8600"}\n' > "$R/etc/labprotect.conf"
  : > "$R/var/.labprotect/auth"; : > "$R/usr/share/labprotect/help/index.html"
  : > "$R/usr/share/icons/hicolor/48x48/apps/labprotect.png"
  for f in labprotect-agent.service labprotect-boot.service labprotect-fw.service; do
    : > "$R/etc/systemd/system/$f"
  done
  for d in labprotect-client-setup.desktop labprotect-check.desktop labprotect-client-help.desktop; do
    : > "$R/usr/share/applications/$d"
  done
  if [ "$dual" = "1" ]; then
    mkdir -p "$R/opt/labprotect-manager" "$R/usr/share/labprotect-manager/help"
    : > "$R/usr/share/labprotect-manager/help/index.html"
    : > "$R/usr/share/applications/labprotect-manager.desktop"
    : > "$R/usr/share/applications/labprotect-manager-help.desktop"
    : > "$R/etc/systemd/system/labprotect-manager-fw.service"
  else
    : > "$R/usr/share/applications/labprotect-help.desktop"
  fi
}

echo "== 1. 纯学生机卸载 =="
A="$T/student"; mk_tree "$A" 0
t0=$(date +%s%N)
LABPROTECT_ROOT="$A" timeout 5 bash "$PRERM" remove < /dev/null >/dev/null 2>&1; rc=$?
t1=$(date +%s%N)
ms=$(( (t1 - t0) / 1000000 ))
ck $rc "prerm 无 tty 返回 0"
[ "$ms" -lt 2000 ] && ck 0 "prerm 未阻塞（${ms}ms）" || ck 1 "prerm 耗时异常（${ms}ms）"
ck "$( [ ! -e "$A/etc/systemd/system/labprotect-agent.service" ] && echo 0 || echo 1 )" "prerm 删除 agent 单元"
ck "$( [ ! -e "$A/etc/systemd/system/labprotect-fw.service" ] && echo 0 || echo 1 )" "纯学生机 prerm 删除 fw 单元"

LABPROTECT_ROOT="$A" timeout 8 bash "$POSTRM" remove >/dev/null 2>&1; rc=$?
ck $rc "postrm 返回 0"
left=0
for f in usr/share/applications/labprotect-client-setup.desktop \
         usr/share/applications/labprotect-check.desktop \
         usr/share/applications/labprotect-client-help.desktop \
         usr/share/applications/labprotect-help.desktop \
         usr/share/labprotect usr/share/icons/hicolor/48x48/apps/labprotect.png \
         etc/systemd/system/labprotect-fw.service opt/labshare; do
  [ -e "$A/$f" ] && { left=1; echo "    残留: $f"; }
done
ck $left "postrm 清掉全部菜单/帮助/图标/单元残留"

LABPROTECT_ROOT="$A" bash "$POSTRM" purge >/dev/null 2>&1; rc=$?
ck $rc "postrm purge 返回 0"
ck "$( [ ! -e "$A/opt/labprotect" ] && [ ! -e "$A/etc/labprotect.conf" ] && [ ! -e "$A/var/.labprotect" ] && echo 0 || echo 1 )" "purge 清掉程序目录/配置/还原状态"

echo "== 2. 卸载脚本不含任何密码交互（与极域 prerm 对齐） =="
if grep -qE "labprotect-verify|/dev/tty|read -|getpass|密码" "$PRERM" | grep -vq "^#"; then
  :
fi
# prerm 里除了注释，不允许出现交互式读密码 / 验证器调用
if grep -vE '^\s*#' "$PRERM" | grep -qE "labprotect-verify|/dev/tty|read -|getpass"; then
  ck 1 "prerm 仍包含密码交互"
else
  ck 0 "prerm 不含密码交互（无需输入即可卸载）"
fi
B="$T/stdin"; mk_tree "$B" 0
# stdin 连着一个永不写数据的 fifo：如果脚本试图读 stdin，就会在这里超时
FIFO="$T/stdin.fifo"; mkfifo "$FIFO"
( exec 3>"$FIFO"; sleep 30 ) &
HOLD=$!
timeout 5 bash -c "LABPROTECT_ROOT='$B' bash '$PRERM' remove < '$FIFO'" >/dev/null 2>&1; rc=$?
kill "$HOLD" 2>/dev/null || true
[ "$rc" = "0" ] && ck 0 "stdin 阻塞时 prerm 仍立即返回 0" || ck 1 "prerm 阻塞在 stdin（rc=$rc）"

echo "== 3. 教师机双装：卸载客户端保留管理端 =="
C="$T/dual"; mk_tree "$C" 1
LABPROTECT_ROOT="$C" timeout 5 bash "$PRERM" remove < /dev/null >/dev/null 2>&1; rc=$?
ck $rc "双装 prerm 返回 0"
ck "$( [ -e "$C/opt/labprotect-manager" ] && [ -e "$C/usr/share/applications/labprotect-manager.desktop" ] && echo 0 || echo 1 )" "双装 prerm 不碰管理端"
LABPROTECT_ROOT="$C" timeout 8 bash "$POSTRM" remove >/dev/null 2>&1; rc=$?
ck $rc "双装 postrm 返回 0"
left=0
for f in usr/share/applications/labprotect-client-setup.desktop \
         usr/share/applications/labprotect-check.desktop \
         usr/share/applications/labprotect-client-help.desktop; do
  [ -e "$C/$f" ] && { left=1; echo "    残留: $f"; }
done
ck $left "双装：客户端菜单入口已删"
keep=0
for f in opt/labprotect-manager usr/share/labprotect/help/index.html \
         usr/share/applications/labprotect-manager.desktop \
         usr/share/applications/labprotect-manager-help.desktop \
         usr/share/icons/hicolor/48x48/apps/labprotect.png \
         etc/systemd/system/labprotect-manager-fw.service; do
  [ -e "$C/$f" ] || { keep=1; echo "    被误删: $f"; }
done
ck $keep "双装：管理端目录/帮助/图标/单元均保留"

echo ""
echo "结果：通过 $pass 项，失败 $fail 项"
[ "$fail" = "0" ]
