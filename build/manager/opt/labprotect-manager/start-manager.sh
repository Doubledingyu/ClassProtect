#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# 机房还原管理端启动器（银河麒麟 V10 / 国产 Linux 通用）
#
# 设计要点：
# 1) 不用 pkexec / sudo 启动图形窗口。Wayland 下 root 连不上用户图形会话，
#    窗口弹不出来，桌面表现为"双击没反应"。本程序监听 8600（非特权端口），
#    普通用户即可运行。
# 2) 所有提示走 Qt 弹窗（中文正常）。系统里通常没有 zenity/kdialog，
#    而 xmessage 基于 X11 核心字体，中文会显示成乱码，故不再使用。
# 3) 端口被自己上一次的残留进程占用时，自动清理后启动，避免"第二次打不开"。

HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HERE/manager.py"
PORT="${LABPROTECT_PORT:-8600}"
LOG_DIR_DEFAULT="$HOME/.local/share/labprotect"

# ---------- 提示框 ----------
notify() {  # $1 标题  $2 正文
  local t="$1" b="$2"
  if [ -n "$PY" ]; then
    "$PY" - "$t" "$b" <<'PYEOF' 2>/dev/null && return 0
import sys
from PyQt5.QtWidgets import QApplication, QMessageBox
app = QApplication(sys.argv[:1])
QMessageBox.warning(None, sys.argv[1], sys.argv[2])
PYEOF
  fi
  if command -v zenity >/dev/null 2>&1; then
    zenity --warning --no-wrap --title "$t" --text "$b" 2>/dev/null && return 0
  fi
  if command -v notify-send >/dev/null 2>&1; then
    notify-send -u normal "$t" "$b" 2>/dev/null && return 0
  fi
  # 最后兜底：英文，避免中文乱码
  if command -v xmessage >/dev/null 2>&1; then
    xmessage -center -title "LabProtect Manager" \
      "LabProtect Manager needs attention. See log: $LOG" 2>/dev/null
  fi
  echo "[$t] $b" >&2
}

pick_data_dir() {
  local d
  if [ -n "$LABPROTECT_DATA" ]; then
    mkdir -p "$LABPROTECT_DATA" 2>/dev/null && [ -w "$LABPROTECT_DATA" ] && { echo "$LABPROTECT_DATA"; return; }
  fi
  for d in /var/lib/labprotect "$LOG_DIR_DEFAULT"; do
    if mkdir -p "$d" 2>/dev/null && [ -w "$d" ]; then echo "$d"; return; fi
  done
  d="/tmp/labprotect-data-$(id -u)"
  mkdir -p "$d" 2>/dev/null
  echo "$d"
}

# ---------- 诊断模式 ----------
if [ "$1" = "--diag" ]; then
  echo "程序目录 : $HERE"
  echo "数据目录 : $(pick_data_dir)"
  echo "内核架构 : $(uname -srm)"
  echo "桌面会话 : DISPLAY=${DISPLAY:-未设置}  XDG_SESSION_TYPE=${XDG_SESSION_TYPE:-未知}"
  echo "登录用户 : $(id -un) (uid=$(id -u))"
  echo "--- 自带运行时 ---"
  if [ -x "$VEN/bin/python3.8" ]; then
    echo "位置 : $VEN ($(du -sh "$VEN" 2>/dev/null | awk '{print $1}'))"
    if PYTHONHOME="$VEN" PYTHONPATH="$VEN/lib/python3.8/site-packages" \
       QT_QPA_PLATFORM=offscreen "$VEN/bin/python3.8" -c "import PyQt5.QtWidgets, requests" >/dev/null 2>&1; then
      echo "状态 : 可用（不依赖系统 python3-pyqt5）"
    else
      echo "状态 : 存在但不可用（包可能损坏）"
    fi
  else
    echo "状态 : 未打包（回退系统 Python）"
  fi
  echo "--- Python 探测 ---"
  for p in /usr/bin/python3 python3 /usr/bin/python3.8 /usr/bin/python3.7 python3.8 python3.7; do
    command -v "$p" >/dev/null 2>&1 || continue
    if "$p" -c "import PyQt5, requests" >/dev/null 2>&1; then
      echo "可用 : $p ($("$p" -V 2>&1)) PyQt5+requests 正常"
    else
      echo "缺依赖: $p ($("$p" -V 2>&1)) 缺少 PyQt5 或 requests"
    fi
  done
  echo "--- 端口 $PORT ---"
  (ss -ltnp 2>/dev/null || netstat -ltnp 2>/dev/null) | grep -E ":$PORT\b" || echo "端口空闲"
  echo "--- 程序图标 ---"
  [ -f "$HERE/labprotect.png" ] && echo "图标存在: $HERE/labprotect.png" || echo "图标缺失（任务栏会显示 Python 图标）"
  exit 0
fi

# ---------- 忘记管理员密码：重置为新的临时密码（需 root） ----------
if [ "$1" = "--reset-password" ]; then
  if [ "$(id -u)" != "0" ]; then
    echo "请使用管理员权限运行：sudo labprotect-manager --reset-password" >&2
    exit 1
  fi
  RESET_PY="$HERE/reset_password.py"
  if [ ! -f "$RESET_PY" ]; then
    echo "未找到 $RESET_PY，管理端安装包可能不完整，请重新安装管理端。" >&2
    exit 1
  fi
  for _p in /usr/bin/python3 python3 /usr/bin/python3.8 /usr/bin/python3.7; do
    if command -v "$_p" >/dev/null 2>&1; then
      exec "$_p" "$RESET_PY" --owner "${SUDO_USER:-}"
    fi
  done
  echo "找不到 python3，无法重置密码。" >&2
  exit 1
fi

# ---------- 以 root 运行时自动降回真实登录用户 ----------
if [ "$(id -u)" = "0" ] && [ "${LABPROTECT_ALLOW_ROOT:-0}" != "1" ] \
   && [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
  _D="$(pick_data_dir)"
  chown -R "$SUDO_USER" "$_D" 2>/dev/null || true
  # 目标用户的会话环境：不能沿用 root 的 HOME（否则 XAUTHORITY 指到 /root/.Xauthority），
  # 还要把 XDG_RUNTIME_DIR / DBUS / WAYLAND_DISPLAY 带过去，否则管理端后续调浏览器
  # （奇安信可信浏览器等）连不上用户桌面会话，表现为“点本地打开/点浏览器都没反应”。
  _THOME="$(getent passwd "$SUDO_USER" 2>/dev/null | cut -d: -f6)"
  [ -n "$_THOME" ] || _THOME="/home/$SUDO_USER"
  _TUID="$(id -u "$SUDO_USER" 2>/dev/null || echo 1000)"
  _XA="${XAUTHORITY:-$_THOME/.Xauthority}"
  _RT="${XDG_RUNTIME_DIR:-/run/user/$_TUID}"
  _DBA="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$_RT/bus}"
  _WL="${WAYLAND_DISPLAY:-wayland-0}"
  exec su -s /bin/bash "$SUDO_USER" -c \
    "DISPLAY='${DISPLAY:-:0}' XAUTHORITY='$_XA' XDG_RUNTIME_DIR='$_RT' DBUS_SESSION_BUS_ADDRESS='$_DBA' WAYLAND_DISPLAY='$_WL' XDG_SESSION_TYPE='${XDG_SESSION_TYPE:-wayland}' LABPROTECT_DATA='$_D' LABPROTECT_PORT='$PORT' '$HERE/start-manager.sh'"
fi

# ---------- 选择解释器（优先包内自带运行时） ----------
# 管理端自带 CPython + PyQt5 + requests，教师机上没装 python3-pyqt5 也能开。
PY=""
VEN="$HERE/vendor"
if [ -x "$VEN/bin/python3.8" ] && [ -d "$VEN/lib/python3.8" ]; then
  if PYTHONHOME="$VEN" PYTHONPATH="$VEN/lib/python3.8/site-packages" \
     "$VEN/bin/python3.8" -c "import PyQt5.QtWidgets, requests" >/dev/null 2>&1; then
    PY="$VEN/bin/python3.8"
    export PYTHONHOME="$VEN"
    export PYTHONPATH="$VEN/lib/python3.8/site-packages${PYTHONPATH:+:$PYTHONPATH}"
  fi
fi
if [ -z "$PY" ]; then
  for p in /usr/bin/python3 python3 /usr/bin/python3.8 /usr/bin/python3.7 python3.8 python3.7; do
    command -v "$p" >/dev/null 2>&1 || continue
    if "$p" -c "import PyQt5, requests" >/dev/null 2>&1; then PY="$p"; break; fi
  done
fi

DATA_DIR="$(pick_data_dir)"
LOG="$DATA_DIR/labprotect-manager.log"


if [ -z "$PY" ]; then
  notify "机房还原管理端 - 缺少运行组件" \
"没有找到可用的图形组件（包内自带运行时与系统 PyQt5 都不可用）。

可能是安装包不完整，建议重装管理端：
    sudo dpkg -i 机房还原管理端_*_双击安装.deb

若要用系统组件，可执行：
    sudo apt install -y python3-pyqt5 python3-requests

详细诊断可运行：
    $HERE/start-manager.sh --diag"
  exit 1
fi

export LABPROTECT_DATA="$DATA_DIR"
export LABPROTECT_PORT="$PORT"
export NO_PROXY="*"
export no_proxy="*"

{
  echo "===== $(date '+%Y-%m-%d %H:%M:%S') 启动 ====="
  echo "解释器: $PY ($("$PY" -V 2>&1))"
  echo "数据目录: $DATA_DIR"
  echo "DISPLAY: ${DISPLAY:-未设置} 用户: $(id -un)"
} >> "$LOG" 2>&1

# ---------- 端口占用处理 ----------
port_in_use() {
  # 直接读 /proc/net/tcp{,6} 的 LISTEN 状态：不管管理端绑的是 0.0.0.0 还是某块网卡，
  # 也不受系统代理/回环连通性影响，都能准确判断端口是否被占用。
  "$PY" - "$PORT" <<'PYEOF' >/dev/null 2>&1
import sys
port = int(sys.argv[1])
for f in ("/proc/net/tcp", "/proc/net/tcp6"):
    try:
        for line in open(f):
            p = line.split()
            if len(p) > 3 and p[3] == "0A":
                try:
                    if int(p[1].split(":")[1], 16) == port:
                        sys.exit(0)
                except Exception:
                    continue
    except Exception:
        pass
sys.exit(1)
PYEOF
}

port_is_ours() {
  # 端口是否被本程序（管理端 manager.py/server.py）占着（旧版可能用相对路径启动，
  # 命令行里不含 /opt/labprotect-manager/，所以还要看进程 cwd）。
  "$PY" - "$PORT" <<'PYEOF' >/dev/null 2>&1
import os, sys
port = int(sys.argv[1])
inode = None
for f in ("/proc/net/tcp", "/proc/net/tcp6"):
    try:
        for line in open(f):
            p = line.split()
            if len(p) > 9 and p[3] == "0A":
                try:
                    if int(p[1].split(":")[1], 16) == port:
                        inode = p[9]; break
                except Exception:
                    continue
    except Exception:
        pass
    if inode:
        break
if not inode:
    sys.exit(1)
target = "socket:[%s]" % inode
me = os.getpid()
for pid in os.listdir("/proc"):
    if not pid.isdigit() or int(pid) == me:
        continue
    fd_dir = "/proc/%s/fd" % pid
    try:
        fds = os.listdir(fd_dir)
    except Exception:
        continue
    for fd in fds:
        try:
            if os.readlink(os.path.join(fd_dir, fd)) != target:
                continue
            cmd = open("/proc/%s/cmdline" % pid, "rb").read().decode("utf-8", "replace")
            cwd = os.readlink("/proc/%s/cwd" % pid)
        except Exception:
            continue
        if "manager.py" in cmd or "server.py" in cmd or cwd.startswith("/opt/labprotect-manager"):
            sys.exit(0)
        break
sys.exit(1)
PYEOF
}

port_owner() {
  "$PY" - "$PORT" <<'PYEOF' 2>/dev/null
import sys, json, urllib.request
try:
    r = urllib.request.urlopen("http://127.0.0.1:%s/api/health" % sys.argv[1], timeout=2)
    print(json.loads(r.read().decode("utf-8")).get("service") or "unknown")
except Exception:
    print("unknown")
PYEOF
}

activate_window() {
  command -v wmctrl >/dev/null 2>&1 || return 1
  wmctrl -a "机房系统还原管理端" >/dev/null 2>&1 && return 0
  wmctrl -a "机房" >/dev/null 2>&1 && return 0
  return 1
}

kill_port_owner() {
  # 按端口找监听进程并结束（只处理本程序自己的进程），比 pkill 更可靠
  "$PY" - "$PORT" <<'PYEOF' >/dev/null 2>&1
import os, sys, signal
port = int(sys.argv[1])
inode = None
for f in ("/proc/net/tcp", "/proc/net/tcp6"):
    try:
        for line in open(f):
            p = line.split()
            if len(p) > 9 and p[3] == "0A":
                try:
                    if int(p[1].split(":")[1], 16) == port:
                        inode = p[9]
                        break
                except Exception:
                    continue
    except Exception:
        pass
    if inode:
        break
if not inode:
    sys.exit(1)
target = "socket:[%s]" % inode
me = os.getpid()
killed = 0
for pid in os.listdir("/proc"):
    if not pid.isdigit() or int(pid) == me:
        continue
    fd_dir = "/proc/%s/fd" % pid
    try:
        fds = os.listdir(fd_dir)
    except Exception:
        continue
    for fd in fds:
        try:
            if os.readlink(os.path.join(fd_dir, fd)) != target:
                continue
            cmd = open("/proc/%s/cmdline" % pid, "rb").read().decode("utf-8", "replace")
            try:
                cwd = os.readlink("/proc/%s/cwd" % pid)
            except Exception:
                cwd = ""
        except Exception:
            continue
        if "manager.py" in cmd or "server.py" in cmd or cwd.startswith("/opt/labprotect-manager"):
            try:
                os.kill(int(pid), signal.SIGTERM)
                killed += 1
            except Exception:
                pass
        break
sys.exit(0 if killed else 1)
PYEOF
}

kill_stale() {
  pkill -f "labprotect-manager/manager.py" >/dev/null 2>&1
  pkill -f "labprotect-manager/server.py" >/dev/null 2>&1
  sleep 0.8
  kill_port_owner
  for _i in 1 2 3 4 5 6; do
    port_in_use || break
    sleep 0.5
  done
  sleep 0.3
}

# 单实例锁：同一时间只允许一个启动器/管理端实例；后启动的等它就绪后把已有窗口切到前台。
# 注意：锁文件打不开、flock 不可用、或锁被占用但端口上根本没有管理端在跑时，
# 都必须继续启动——否则会出现“双击图标没有任何反应”的静默退出（3.1.108 现场）。
LOCKFILE="$DATA_DIR/labprotect-manager.lock"
LOCKED=0
if command -v flock >/dev/null 2>&1; then
  if ( : >> "$LOCKFILE" ) 2>/dev/null && { exec 9>>"$LOCKFILE"; } 2>/dev/null; then
    if flock -n 9 2>/dev/null; then
      LOCKED=1
    else
      # 锁被占用：等一会儿看是否有管理端真的在运行/启动中
      for _i in 1 2 3 4 5 6; do
        port_in_use && break
        sleep 0.5
      done
      if port_in_use && { [ "$(port_owner)" = "labprotect-manager" ] || port_is_ours; }; then
        if activate_window; then
          echo "$(date '+%F %T') 已有实例在运行，已激活其窗口" >> "$LOG"
          exit 0
        fi
        # 管理端在跑但窗口切不出来（窗口隐藏/旧进程残留）：清理后重新启动
        echo "$(date '+%F %T') 检测到已有管理端在运行但窗口未显示，正在重启" >> "$LOG"
        kill_stale
      else
        # 锁被占用但端口上没有管理端：多半是上次启动异常残留的锁，直接继续启动
        echo "$(date '+%F %T') 锁被占用但端口上没有管理端，继续启动" >> "$LOG"
      fi
    fi
  else
    echo "$(date '+%F %T') 警告：无法打开单实例锁文件 $LOCKFILE，跳过单实例锁继续启动" >> "$LOG"
  fi
fi

if port_in_use; then
  OWNER="$(port_owner)"
  if [ "$OWNER" = "labprotect-manager" ] || port_is_ours; then
    # 还是自己：优先把已有窗口切到前面（不打断正在使用）
    if activate_window; then
      echo "$(date '+%F %T') 已有实例在运行，已激活其窗口" >> "$LOG"
      exit 0
    fi
    # 没有可见窗口 → 上次没退干净的残留进程，清理后继续启动
    echo "$(date '+%F %T') 端口被残留进程占用，正在清理" >> "$LOG"
    kill_stale
    if port_in_use; then
      notify "机房还原管理端 - 启动失败" \
"旧的进程仍然占用 $PORT 端口，无法自动清理。

请在终端执行：
    pkill -9 -f labprotect-manager
然后再打开管理端（或重启电脑）。"
      exit 1
    fi
  else
    notify "机房还原管理端 - 端口被占用" \
"端口 $PORT 已被其他程序占用，管理端无法启动。

排查方法：在终端执行
    ss -ltnp | grep $PORT
确认占用程序后关闭它，再重新打开管理端。"
    exit 1
  fi
fi

# ---------- 启动 ----------
cd "$HERE" || exit 1
"$PY" "$APP" >> "$LOG" 2>&1
rc=$?

if [ $rc -ne 0 ]; then
  TAIL="$(tail -n 20 "$LOG" 2>/dev/null)"
  notify "机房还原管理端 - 启动失败（退出码 $rc）" \
"程序未能正常启动，最后几行日志：
$TAIL

完整日志：$LOG
诊断命令：$HERE/start-manager.sh --diag"
fi
exit $rc
