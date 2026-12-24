#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# ==============================================================
#  屏幕广播链路验证：教师点广播 → 学生端真的拉起接收窗口
#
#  不需要 root：端口用 187xx，数据目录在 .t_bc/，不碰现场在跑的 8600/8601。
#  要紧的是：测试目录里**不放** labprotect-py，让 agent 的 PY_BIN 走
#  /opt/labprotect/labprotect-py（本机已装、带 vendor 运行时的那份），
#  这正是线上真实路径。
#
#  用法：bash tools/verify_broadcast.sh
# ==============================================================
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
W="$ROOT/.t_bc"
MPORT=18700
DPORT=18701
MCAST=239.255.77.91

pass=0; fail=0
ok() { echo "  [PASS] $*"; pass=$((pass+1)); }
no() { echo "  [FAIL] $*"; fail=$((fail+1)); }

mkdir -p "$W/mgr" "$W/cli" "$W/data"
cp -f "$ROOT/build/manager/opt/labprotect-manager/server.py" "$W/mgr/"
cp -f "$ROOT/build/manager/opt/labprotect-manager/VERSION"   "$W/mgr/"
cp -rf "$ROOT/build/manager/opt/labprotect-manager/common"    "$W/mgr/"
cp -f "$ROOT/build/client/opt/labprotect/"*.py                "$W/cli/"
rm -f "$W/cli/labprotect-py"     # 关键：别让测试目录的壳脚本挡住真实运行时

cleanup() {
  [ -n "${SPID:-}" ] && kill "$SPID" 2>/dev/null
  [ -n "${APID:-}" ] && kill "$APID" 2>/dev/null
  # 只杀本测试自己拉起来的那个 viewer，绝不能用 pkill -f viewer.py
  # —— 现场真的在广播时会把学生端的窗口一起干掉。
  [ -n "${HIT:-}" ] && kill "$HIT" 2>/dev/null
}
trap cleanup EXIT

echo "== 1. 启动管理端（$MPORT/$DPORT）=="
rm -f "$W/data/manager.db" "$W/data/token"    # 必须在服务端打开之前删
if ss -ltn 2>/dev/null | grep -q ":$MPORT "; then
  echo "  端口 $MPORT 已被占用，请先停掉占用进程"; exit 1
fi
cd "$W/mgr" || exit 1
LABPROTECT_DATA="$W/data" LABPROTECT_PORT=$MPORT LABPROTECT_DISCOVER_PORT=$DPORT \
  /usr/bin/python3 -u server.py >"$W/mgr.log" 2>&1 &
SPID=$!
for _ in $(seq 1 30); do
  sleep 0.4
  curl -s --noproxy '*' --max-time 2 "http://127.0.0.1:$MPORT/api/health" \
    | grep -q '"ok": true' && break
done
curl -s --noproxy '*' --max-time 3 "http://127.0.0.1:$MPORT/api/health" \
  | grep -q '"ok": true' && ok "管理端已就绪" || { no "管理端没起来"; exit 1; }

echo "== 2. 客户端启动（坏配置 → 自愈 → 注册）=="
printf '%s' '{"server": "http://--auto", "room": "--room", "secret": "--server"}' >"$W/conf.json"
cd "$W/cli" || exit 1
LABPROTECT_PORT=$MPORT LABPROTECT_DISCOVER_PORT=$DPORT LABPROTECT_MCAST=$MCAST \
LABPROTECT_CONF="$W/conf.json" \
LABPROTECT_TOKEN_FILE="$W/data/token" \
LABPROTECT_AUTH="$W/data/auth" \
  timeout 45 /usr/bin/python3 -u agent.py >"$W/agent.log" 2>&1 &
APID=$!
sleep 12
grep -q "注册成功" "$W/agent.log" && ok "客户端已注册" || no "客户端没注册上"

echo "== 3. 模拟教师点「屏幕广播」：往 settings 写 broadcast_rooms = [\"*\"] =="
/usr/bin/python3 - "$W/data/manager.db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", ("broadcast_rooms", '["*"]'))
c.commit(); c.close()
print("    settings.broadcast_rooms = " + '["*"]')
PY

sleep 10

echo "== 4. 学生端是否真的拉起了接收窗口（viewer.py）=="
HIT=""
for pid in $(pgrep -f "viewer.py" 2>/dev/null); do
  envs=$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null)
  case "$envs" in
    *"LP_SERVER=http://127.0.0.1:$MPORT"*) HIT="$pid" ;;
  esac
done
if [ -n "$HIT" ]; then
  ok "viewer.py 已启动（pid=$HIT）"
  echo "      命令行: $(tr '\0' ' ' < /proc/$HIT/cmdline 2>/dev/null)"
else
  no "没有看到本测试的 viewer.py 进程"
  echo "      --- agent.log 尾部 ---"
  tail -8 "$W/agent.log" | sed 's/^/      /'
  echo "      --- viewer.log ---"
  tail -8 "$W/data/viewer.log" 2>/dev/null | sed 's/^/      /'
fi

echo "== 5. viewer 用的是什么解释器（必须是自带运行时，不能是系统 python3）=="
if [ -n "$HIT" ]; then
  CMD=$(tr '\0' ' ' < /proc/$HIT/cmdline 2>/dev/null)
  case "$CMD" in
    *"/opt/labprotect/labprotect-py"*|*"vendor/bin/python3"*)
      ok "解释器是包内自带运行时" ;;
    *"python3 "*) no "解释器是系统 python3：$CMD" ;;
    *) no "解释器无法确认：$CMD" ;;
  esac
fi

echo "== 6. 停止广播后窗口应自动关闭 =="
/usr/bin/python3 - "$W/data/manager.db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", ("broadcast_rooms", "[]"))
c.commit(); c.close()
PY
sleep 9
if [ -n "${HIT:-}" ] && kill -0 "$HIT" 2>/dev/null; then
  no "停止广播后 viewer 仍在（pid=$HIT）"
else
  ok "停止广播后 viewer 已退出"
fi

echo
echo "结果：通过 $pass 项，失败 $fail 项"
[ "$fail" = "0" ] || exit 1
exit 0
