#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# ClassProtect 1.0 通用安装入口
set -e

usage() {
  cat <<'EOF'
ClassProtect 1.0 课堂管理系统/管理软件 安装器（银河麒麟 V10，ARM64/x86_64 通用）

直接双击本文件即可弹出图形安装窗口，不需要任何命令：
  - 如果双击后被当作文本打开（从 U 盘/共享目录拷贝后丢了执行权限）：
      在文件所在文件夹右键「在终端中打开」，输入： bash 文件名.run  回车
      或 右键文件 → 属性 → 权限 → 勾选「允许作为程序执行」后再双击。
  - 没有安装 python3-pyqt5 的干净系统会自动改用终端文字菜单安装。

用法（可选）：
  sudo ./一键安装包.run manager   # 只装教师机管理端
  sudo ./一键安装包.run client    # 只装学生机客户端
  ./一键安装包.run --menu         # 终端文字菜单（会弹授权窗口）
  ./一键安装包.run --check        # 只做环境自检，不安装
  ./一键安装包.run --help         # 显示本帮助

说明：
  - 教师机装「管理端」、学生机装「客户端」；同一台机器只能装一端，
    之前装过另一端时安装器会自动替换（不用先手动卸载）。
  - 本包不携带离线依赖，直接使用麒麟系统源中的 python3/PyQt5/rsync 等依赖；
    缺 python3-pyqt5 时安装器会尝试自动从系统源补装。
  - 管理端安装后运行“课堂管理端”桌面图标，或在终端执行 start-manager.sh。
  - 客户端安装后，在桌面双击“课堂客户端配置”，填表即可完成设置，不需要输入命令。
EOF
}

cd "$(dirname "$0")"
SELF_ABS="$PWD/$(basename "$0")"

find_py() {
  local py
  py=$(command -v python3 2>/dev/null || true)
  if [ -z "$py" ] && [ -x /usr/bin/python3 ]; then py=/usr/bin/python3; fi
  printf '%s' "$py"
}

run_check() {
  local py
  py=$(find_py)
  if [ -f ./check-env.py ] && [ -n "$py" ]; then
    "$py" ./check-env.py
  else
    echo "未找到 check-env.py 或系统缺少 python3" >&2
    return 1
  fi
}

MODE="${1:-}"
case "$MODE" in
  -h|--help) usage; exit 0 ;;
  --check)
    run_check; exit $? ;;
  manager|client|--menu|menu) ;;
  all)
    echo "说明：管理端（教师机）与客户端（学生机）互斥，同一台机器只能装一端。" >&2
    echo "      请指定 manager（教师机）或 client（学生机）；不带参数会弹出图形/菜单界面。" >&2
    exit 2 ;;
  "")
    usage; exit 2 ;;
  *) echo "未知参数：${MODE}" >&2; usage; exit 1 ;;
esac

# 终端文字菜单安装（没有 PyQt5 的干净机器用；不需要图形界面）
menu_install() {
  # 需要 root：优先 pkexec（弹系统授权窗口），其次 sudo
  if [ "$(id -u)" -ne 0 ]; then
    if command -v pkexec >/dev/null 2>&1; then
      exec pkexec /bin/bash "$SELF_ABS" --menu
    elif command -v sudo >/dev/null 2>&1; then
      exec sudo /bin/bash "$SELF_ABS" --menu
    fi
    echo "错误：安装需要管理员权限，请用 sudo 运行： sudo bash 一键安装包.run" >&2
    exit 1
  fi
  if [ ! -t 0 ]; then
    # 没有交互终端（例如直接双击没有开终端）：本机装过哪一端就升级哪一端
    if [ -d /opt/labprotect-manager ]; then MODE=manager; return 0; fi
    if [ -d /opt/labprotect ]; then MODE=client; return 0; fi
    echo "未检测到交互终端：请打开终端执行  bash 一键安装包.run --menu" >&2
    exit 2
  fi
  local ans
  while :; do
    echo ""
    echo "========== 课堂管理系统 一键安装 =========="
    echo "  1) 安装管理端（教师机）"
    echo "  2) 安装客户端（学生机）"
    echo "  3) 环境自检（不安装）"
    echo "  0) 退出"
    echo "======================================"
    printf "请输入序号 [1]: "
    if ! IFS= read -r ans; then echo; exit 0; fi
    ans="${ans:-1}"
    case "$ans" in
      1) MODE=manager; return 0 ;;
      2) MODE=client; return 0 ;;
      3) run_check || true; continue ;;
      0|q|Q) exit 0 ;;
      *) echo "无效输入：$ans，请输入 0-3 的数字" ;;
    esac
  done
}

if [ "$MODE" = "--menu" ] || [ "$MODE" = "menu" ]; then
  menu_install
fi

echo "== ClassProtect 1.0 安装环境 =="
echo "系统架构: $(uname -m)"
echo "系统版本: $(. /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-unknown}" || echo unknown)"
if [ "$(id -u)" -ne 0 ]; then
  echo "错误：安装需要 root 权限，请在命令前加 sudo" >&2
  exit 1
fi

# 干净机器可能没有图形库 python3-pyqt5：界面程序（管理端/客户端配置/安装向导）都需要它。
# 系统源可用时自动补装；没联网只提示，不中断安装。
ensure_pyqt5() {
  local py
  py=$(find_py)
  if [ -z "$py" ]; then
    echo "警告：系统缺少 python3，管理端/客户端界面无法运行，请先安装 python3。" >&2
    return 0
  fi
  if "$py" -c 'import PyQt5.QtWidgets' >/dev/null 2>&1; then return 0; fi
  echo "--> 检测到系统缺少 python3-pyqt5（图形界面依赖），尝试从系统源安装…"
  if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y python3-pyqt5 || true
  fi
  if "$py" -c 'import PyQt5.QtWidgets' >/dev/null 2>&1; then
    echo "    python3-pyqt5 安装成功"
  else
    echo "提示：当前未能安装 python3-pyqt5（可能没有联网/系统源）。"
    echo "      装完后若界面打不开，请联网执行："
    echo "        sudo apt-get update && sudo apt-get install -y python3-pyqt5"
  fi
  return 0
}

# ---- 麒麟安全中心「允许安装未知来源应用」授权弹窗自愈 ----
# 该弹窗由两部分组成：
#   · 系统服务 dbus-com.kylin.secriskbox.system.service（root 运行 /usr/bin/secRiskBox --system）
#   · 当前桌面会话里的 /usr/bin/secRiskBox --session（由 /etc/xdg/autostart/secriskbox.desktop 自启）
# 系统服务负责把授权请求发给会话端弹窗；如果会话端进程退出了（重启/登录后偶发退出），
# 系统服务就会报 `service init != 0`，弹窗出不来，dpkg 只能按“验证失败，拒绝安装”处理。
# 注意：只重启 system 服务没用，必须把会话端进程重新拉起来。
session_display_vars() {
  # 从用户桌面会话进程的环境里取 DISPLAY / WAYLAND_DISPLAY，拿不到用默认值
  local uid="$1" p v d="" w=""
  for p in $(pgrep -u "$uid" -f 'ukui-session|ukui-kwin|ksmserver' 2>/dev/null || true); do
    [ -r "/proc/$p/environ" ] || continue
    v=$(tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null | sed -n 's/^DISPLAY=//p' | head -1 || true)
    [ -n "$v" ] && [ -z "$d" ] && d="$v"
    v=$(tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null | sed -n 's/^WAYLAND_DISPLAY=//p' | head -1 || true)
    [ -n "$v" ] && [ -z "$w" ] && w="$v"
  done
  printf '%s|%s' "${d:-:0}" "${w:-wayland-0}"
}

ensure_secriskbox_session() {
  local secbin="${LABPROTECT_SECRISKBOX:-/usr/bin/secRiskBox}"
  local rundir="${LABPROTECT_RUN_USER_DIR:-/run/user}"
  [ -x "$secbin" ] || return 0
  local runtime uid user home kv d w
  for runtime in "$rundir"/*; do
    [ -S "$runtime/bus" ] || continue
    uid="${runtime##*/}"
    case "$uid" in ''|*[!0-9]*) continue ;; esac
    user="$(stat -c '%U' "$runtime" 2>/dev/null || true)"
    [ -n "$user" ] && [ "$user" != "UNKNOWN" ] || user="$(getent passwd "$uid" 2>/dev/null | cut -d: -f1 || true)"
    [ -n "$user" ] || continue
    if pgrep -u "$uid" -f 'secRiskBox --session' >/dev/null 2>&1; then
      continue
    fi
    kv="$(session_display_vars "$uid")"
    d="${kv%%|*}"; w="${kv##*|}"
    home="$(getent passwd "$uid" 2>/dev/null | cut -d: -f6 || true)"
    [ -n "$home" ] || home="/home/$user"
    echo "--> 检测到安全中心授权弹窗进程（secRiskBox --session）没有运行，正在为用户 $user 重新拉起…"
    if command -v runuser >/dev/null 2>&1; then
      setsid runuser -u "$user" -- env DISPLAY="$d" WAYLAND_DISPLAY="$w" \
        XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" \
        XDG_SESSION_TYPE=wayland HOME="$home" USER="$user" \
        "$secbin" --session </dev/null >/dev/null 2>&1 &
    elif command -v su >/dev/null 2>&1; then
      setsid su -s /bin/sh "$user" -c "DISPLAY='$d' WAYLAND_DISPLAY='$w' XDG_RUNTIME_DIR='$runtime' DBUS_SESSION_BUS_ADDRESS='unix:path=$runtime/bus' XDG_SESSION_TYPE=wayland HOME='$home' '$secbin' --session </dev/null >/dev/null 2>&1 &" </dev/null >/dev/null 2>&1 || true
    fi
    sleep 0.5
  done
  # 让系统端服务重新与会话端握手（system 服务在跑时重启一次无害）
  if command -v systemctl >/dev/null 2>&1; then
    systemctl restart dbus-com.kylin.secriskbox.system.service >/dev/null 2>&1 || true
  fi
  sleep 1
}

install_one() {
  local deb="$1" pkg log rc
  if [ ! -f "$deb" ]; then
    echo "错误：找不到安装包 $deb" >&2
    exit 1
  fi
  pkg=$(dpkg-deb -f "$deb" Package 2>/dev/null || echo "")
  echo "--> 安装 $deb"
  log="$(mktemp /tmp/lp-install.XXXXXX 2>/dev/null || echo /tmp/lp-install.log)"
  if command -v apt-get >/dev/null 2>&1; then
    rc=0
    DEBIAN_FRONTEND=noninteractive apt-get install -y "$PWD/$deb" >"$log" 2>&1 || rc=$?
    cat "$log" 2>/dev/null || true
    if [ "$rc" = "0" ]; then
      rm -f "$log" 2>/dev/null || true
      return 0
    fi
    # 麒麟安全中心对未签名 deb 会弹「允许安装未知来源应用」授权框；
    # 如果这个弹窗组件（secRiskBox）异常，dpkg 会直接报“验证失败，拒绝安装”，
    # 表现为“学生端装不上去”。这里识别出来并重启弹窗服务后重试一次，再给明确指引。
    if grep -qE '验证失败|verification failed|拒绝安装|refuse to install' "$log" 2>/dev/null; then
      echo "--> 检测到麒麟安全中心「允许安装未知来源应用」授权弹窗没有弹出（软件包验证被拒），尝试修复授权弹窗后重试一次…"
      ensure_secriskbox_session || true
      rc=0
      DEBIAN_FRONTEND=noninteractive apt-get install -y "$PWD/$deb" >"$log" 2>&1 || rc=$?
      cat "$log" 2>/dev/null || true
      if [ "$rc" = "0" ]; then
        rm -f "$log" 2>/dev/null || true
        return 0
      fi
      echo ""
      echo "【安装被麒麟安全中心拦截】这不是安装包损坏，而是麒麟系统对未签名 deb 需要弹窗授权，当前授权弹窗组件异常。"
      echo "请任选一种方式处理后重新安装："
      echo "  1) 打开终端执行（普通用户即可，不需要 sudo）："
      echo "       nohup /usr/bin/secRiskBox --session >/dev/null 2>&1 &"
      echo "     然后再装；或者直接注销重新登录 / 重启电脑（系统会自动重新拉起授权弹窗进程）；"
      echo "  2) 打开开始菜单里的「安全中心」→「应用保护」，临时关闭「应用来源检查」，装完再开启；"
      echo "  3) 打开终端执行： sudo systemctl restart dbus-com.kylin.secriskbox.system.service 后重装。"
      rm -f "$log" 2>/dev/null || true
      return 1
    fi
    echo "    apt 安装未完成（可能缺依赖且没联网），改用 dpkg 直接安装…"
  fi
  rm -f "$log" 2>/dev/null || true
  if dpkg -i "$deb"; then
    return 0
  fi
  if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get -f install -y || true
  fi
  if [ -n "$pkg" ] && dpkg -s "$pkg" >/dev/null 2>&1; then
    echo "    已安装 $pkg（部分依赖可能缺失，联网后可执行： sudo apt-get -f install）"
    return 0
  fi
  echo "错误：安装 $deb 失败（请查看上面的输出；若提示软件包验证失败/拒绝安装，请按上面的安全中心提示处理后重试）" >&2
  return 1
}

# 不写死版本号：以前这里写死 3.1.19_all，结果 3.1.24 的包里根本没有这些
# 文件名，一键安装必然失败（双击进去就报「找不到安装包」）。改成按包名找。
find_deb() {
  local pkg="$1" hit
  hit=$(ls -1 "${pkg}"_*.deb 2>/dev/null | sort -V | tail -1)
  if [ -z "$hit" ]; then
    echo "错误：包里没有 ${pkg}_*.deb（文件可能损坏，请重新拷一份安装包）" >&2
    exit 1
  fi
  printf '%s\n' "$hit"
}

# 先补 GUI 依赖（离线时只提示不失败），再安装 deb
ensure_pyqt5

case "$MODE" in
  manager) install_one "$(find_deb labprotect-manager)" ;;
  client)  install_one "$(find_deb labprotect-client)" ;;
  *) echo "未知安装目标：$MODE" >&2; exit 2 ;;
esac

echo ""
echo "======================================================"
echo " ClassProtect 1.0 安装完成"
if [ -f /etc/labprotect/initial-password ]; then
  echo ""
  echo " 管理员初始密码：$(cat /etc/labprotect/initial-password 2>/dev/null)"
  echo " 首次打开管理端时输入此密码，向导会要求阅读并同意《软件使用许可及免责协议》、设置新的管理员账号和密码并创建班级。"
  echo " 忘记密码可执行： sudo labprotect-manager --reset-password"
fi
echo " 管理端：点击桌面“课堂管理端”或执行 /opt/labprotect-manager/start-manager.sh"
echo " 客户端：桌面双击“课堂客户端配置”，填管理端 IP/机房名/密码即可"
echo " 环境自检：sudo /opt/labprotect-manager/check-env.py（若已安装）"
echo "======================================================"
