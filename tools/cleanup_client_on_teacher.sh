#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# ==============================================================
#  教师机（管理端）—— 彻底卸载「机房还原客户端」并清理残留
#
#  适用场景：教师机为了验证装过客户端（libprotect-client），后来发现
#  在软件商店/终端里卸载不掉，或者卸完开始菜单还留着「客户端自检 /
#  客户端配置 / 使用手册」等图标。
#
#  做四件事：
#    1. 结束卡住卸载的进程，绕过旧版 prerm 的密码交互（不依赖旧包是否可用）
#    2. 卸载 labprotect-client 包
#    3. 清掉旧版卸载脚本漏删的菜单入口 / 服务 / 配置 / 日志
#    4. 如果本机还装着管理端：修复并保留管理端自己的菜单、帮助、防火墙放行
#
#  用法： sudo bash 教师机_清理客户端残留.sh
# ==============================================================
set -u

C_OK()   { echo -e "\033[32m[OK]\033[0m $*"; }
C_WARN() { echo -e "\033[33m[注意]\033[0m $*"; }
C_ERR()  { echo -e "\033[31m[错误]\033[0m $*" >&2; }

if [ "$(id -u)" -ne 0 ]; then
  if [ -n "${DISPLAY:-}" ] && command -v pkexec >/dev/null 2>&1; then
    exec pkexec bash "$0" "$@"
  fi
  echo "需要管理员权限，请执行： sudo bash $0"
  exit 1
fi

echo "=============================================================="
echo " 机房还原客户端（教师机残留）清理"
echo "=============================================================="

# ---------- 1. 结束可能卡住 dpkg 的验证进程 ----------
for pat in labprotect-verify-gui labprotect-verify; do
  if pgrep -f "$pat" >/dev/null 2>&1; then
    C_WARN "发现卡住的验证进程：$pat，结束它"
    pkill -9 -f "$pat" 2>/dev/null || true
  fi
done

# 等 dpkg / apt 空闲（最多 20 秒），别硬抢锁
for i in $(seq 1 20); do
  if pgrep -x dpkg >/dev/null 2>&1 || pgrep -x apt-get >/dev/null 2>&1 || pgrep -x apt >/dev/null 2>&1; then
    sleep 1
  else
    break
  fi
done

# ---------- 2. 停服务、杀进程 ----------
systemctl stop labprotect-agent 2>/dev/null || true
systemctl disable labprotect-agent 2>/dev/null || true
systemctl disable labprotect-boot 2>/dev/null || true
systemctl stop labprotect-fw 2>/dev/null || true
systemctl disable labprotect-fw 2>/dev/null || true
pkill -f "/opt/labprotect/" 2>/dev/null || true
sleep 0.5
pkill -9 -f "/opt/labprotect/" 2>/dev/null || true

# ---------- 3. 卸载客户端包（带跳过密码校验的标记文件） ----------
HAS_MANAGER=0
if dpkg-query -W -f='${Status}' labprotect-manager 2>/dev/null | grep -q "install ok installed" \
   || [ -d /opt/labprotect-manager ]; then
  HAS_MANAGER=1
fi

STATUS=$(dpkg-query -W -f='${Status}' labprotect-client 2>/dev/null || true)
if echo "$STATUS" | grep -qE "install ok installed|half-|unpacked"; then
  echo "==> 正在卸载 labprotect-client ..."
  FLAG=$(mktemp /run/labprotect-uninstall.XXXXXX 2>/dev/null || mktemp /tmp/labprotect-uninstall.XXXXXX)
  echo ok > "$FLAG"
  export LABPROTECT_UNINSTALL_FLAG="$FLAG"     # 旧版 prerm 看到这个文件就不问密码
  export DEBIAN_FRONTEND=noninteractive
  dpkg --remove labprotect-client || dpkg --purge --force-all labprotect-client || true
  rm -f "$FLAG"
fi
# 只残留配置文件状态也清掉
if dpkg-query -W -f='${Status}' labprotect-client 2>/dev/null | grep -qE "deinstall|config-files"; then
  apt-get purge -y labprotect-client >/dev/null 2>&1 || dpkg --purge --force-all labprotect-client || true
fi
dpkg --configure -a >/dev/null 2>&1 || true

if ! dpkg-query -W -f='${Status}' labprotect-client 2>/dev/null | grep -q "install ok installed"; then
  C_OK "软件包 labprotect-client 已从 dpkg 移除"
else
  C_ERR "软件包仍未完全移除，请把下面输出发给维护人员："
  dpkg-query -W -f='${Status}\n' labprotect-client 2>/dev/null || true
fi

# 纯学生机（本机没有管理端）：先撤防火墙规则，再删脚本
if [ "$HAS_MANAGER" = "0" ] && [ -x /usr/bin/labprotect-openfw ]; then
  timeout 8 /usr/bin/labprotect-openfw close >/dev/null 2>&1 || true
fi

# ---------- 4. 清理旧版卸载脚本漏掉的文件 ----------
rm -f /etc/systemd/system/labprotect-agent.service \
      /etc/systemd/system/labprotect-boot.service \
      /etc/systemd/system/labprotect-fw.service 2>/dev/null || true

# 客户端专用命令（/usr/bin/labprotect-manager 是管理端的，绝不碰）
for c in labprotect-bind labprotect-check labprotect-check-gui labprotect-diag \
         labprotect-doctor labprotect-fixdpkg labprotect-netfix labprotect-openfw \
         labprotect-setup labprotect-setup-gui labprotect-uninstall \
         labprotect-verify labprotect-verify-gui; do
  rm -f "/usr/bin/$c" 2>/dev/null || true
done
rm -f /usr/local/bin/labprotect-check 2>/dev/null || true

rm -f /usr/share/applications/labprotect-client-setup.desktop \
      /usr/share/applications/labprotect-check.desktop \
      /usr/share/applications/labprotect-client-help.desktop 2>/dev/null || true

rm -rf /opt/labprotect /var/.labprotect /var/log/labprotect /opt/labshare 2>/dev/null || true
rm -f /etc/labprotect.conf /var/log/labprotect-autosetup.log 2>/dev/null || true

# ---------- 5. 管理端还在时：修复/保留它自己的东西 ----------
if [ "$HAS_MANAGER" = "1" ]; then
  C_WARN "检测到本机装有管理端，保留并修复管理端自己的入口"
  rm -f /usr/share/applications/labprotect-help.desktop 2>/dev/null || true
  rm -rf /usr/share/labprotect 2>/dev/null || true

  # 管理端离线帮助：新位置 /usr/share/labprotect-manager/help
  if [ -f /opt/labprotect-manager/assets/help/index.html ] && [ ! -f /usr/share/labprotect-manager/help/index.html ]; then
    mkdir -p /usr/share/labprotect-manager 2>/dev/null || true
    cp -r /opt/labprotect-manager/assets/help /usr/share/labprotect-manager/help 2>/dev/null || true
  fi
  if [ -f /usr/share/labprotect-manager/help/index.html ]; then
    cat > /usr/share/applications/labprotect-manager-help.desktop <<'HELPEOF'
[Desktop Entry]
Type=Application
Name=机房还原管理端 使用手册
Comment=本机离线帮助（断网可查）
Exec=xdg-open /usr/share/labprotect-manager/help/index.html
Icon=labprotect
Terminal=false
Categories=System;Documentation;
HELPEOF
    chmod 644 /usr/share/applications/labprotect-manager-help.desktop 2>/dev/null || true
  fi

  # 图标（管理端和窗口图标都用它）
  for s in 16 22 24 32 48 64 128 256; do
    src="/opt/labprotect-manager/assets/icons/labprotect-$s.png"
    [ -f "$src" ] || continue
    mkdir -p "/usr/share/icons/hicolor/${s}x${s}/apps" 2>/dev/null || true
    cp -f "$src" "/usr/share/icons/hicolor/${s}x${s}/apps/labprotect.png" 2>/dev/null || true
  done
  command -v gtk-update-icon-cache >/dev/null 2>&1 && \
    gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true

  # 管理端菜单入口还在不在
  if [ ! -f /usr/share/applications/labprotect-manager.desktop ] && [ -x /opt/labprotect-manager/start-manager.sh ]; then
    cat > /usr/share/applications/labprotect-manager.desktop <<'MGRDESK'
[Desktop Entry]
Type=Application
Name=机房还原管理端
Comment=机房系统还原与教学管控
Exec=/opt/labprotect-manager/start-manager.sh
Path=/opt/labprotect-manager
Icon=labprotect
Terminal=false
StartupNotify=true
StartupWMClass=labprotect-manager
Categories=System;Education;
MGRDESK
    chmod 644 /usr/share/applications/labprotect-manager.desktop 2>/dev/null || true
  fi

  # 管理端的端口放行（8600/tcp 8601/tcp 8601/udp）：重新按管理端自己的单元落一遍
  if [ -x /opt/labprotect-manager/labprotect-openfw ]; then
    /opt/labprotect-manager/labprotect-openfw open --persist --quiet >/dev/null 2>&1 \
      && C_OK "管理端端口放行已恢复（单元 labprotect-manager-fw.service）" \
      || C_WARN "管理端端口放行未成功，请手动执行： sudo /opt/labprotect-manager/labprotect-openfw open --persist"
  fi
else
  # 没有管理端：把共用残留一并清掉
  rm -f /usr/share/applications/labprotect-help.desktop 2>/dev/null || true
  rm -rf /usr/share/labprotect 2>/dev/null || true
  for ic in /usr/share/icons/hicolor/*/apps/labprotect.png; do
    [ -e "$ic" ] && rm -f "$ic" 2>/dev/null || true
  done
fi

systemctl daemon-reload 2>/dev/null || true
command -v update-desktop-database >/dev/null 2>&1 && \
  update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
# 告诉桌面环境刷新应用菜单（麒麟/UKUI 下缓存经常还显示旧图标）
pkill -USR1 -x ukui-menu 2>/dev/null || true

echo ""
echo "== 检查结果 =="
echo "  软件包：$(dpkg-query -W -f='${Status}' labprotect-client 2>/dev/null || echo '已卸载')"
echo "  残留目录：$(ls -d /opt/labprotect /var/.labprotect /etc/labprotect.conf 2>/dev/null | tr '\n' ' ' || true)"
echo "  菜单入口："
ls /usr/share/applications/ 2>/dev/null | grep -i labprotect | sed 's/^/    /' || true
echo ""
if [ "$HAS_MANAGER" = "1" ]; then
  C_OK "完成：客户端已清除，管理端保持可用"
else
  C_OK "完成：客户端已彻底清除"
fi
echo "如果开始菜单里还看得到旧图标，注销重新登录一次即可消失。"
