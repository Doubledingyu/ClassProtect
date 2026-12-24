#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# ==============================================================
#  单机端到端验证：管理端 + 客户端 + 坏配置自愈
#
#  不需要 root：服务端数据目录会自动落到 ~/.local/share/labprotect，
#  端口用 186xx，不碰现场在跑的 8600/8601。
#
#  用法：bash tools/verify_local_e2e.sh
# ==============================================================
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
W="$ROOT/.t_e2e"
MPORT=18600
DPORT=18601
MCAST=239.255.77.89

pass=0; fail=0
ok()   { echo "  [PASS] $*"; pass=$((pass+1)); }
no()   { echo "  [FAIL] $*"; fail=$((fail+1)); }

mkdir -p "$W/mgr" "$W/cli" "$W/data"
cp -f "$ROOT/build/manager/opt/labprotect-manager/server.py"   "$W/mgr/"
cp -f "$ROOT/build/manager/opt/labprotect-manager/VERSION"     "$W/mgr/"
cp -rf "$ROOT/build/manager/opt/labprotect-manager/common"     "$W/mgr/"
cp -f "$ROOT/build/client/opt/labprotect/"*.py                 "$W/cli/"
cp -f "$ROOT/build/client/opt/labprotect/labprotect-py"        "$W/cli/" 2>/dev/null || true

cleanup() {
  [ -n "${SPID:-}" ] && kill "$SPID" 2>/dev/null
  [ -n "${APID:-}" ] && kill "$APID" 2>/dev/null
}
trap cleanup EXIT

echo "== 1. 启动管理端（$MPORT/$DPORT）=="
# 端口必须空着：否则会连到别的实例上，断言全看运气（踩过一次）
if ss -ltn 2>/dev/null | grep -q ":$MPORT "; then
  echo "  端口 $MPORT 已被占用，请先停掉占用进程"; exit 1
fi
cd "$W/mgr" || exit 1
# 数据目录固定到测试目录，别让它落到 /var/lib 或别处
LABPROTECT_DATA="$W/data" LABPROTECT_PORT=$MPORT LABPROTECT_DISCOVER_PORT=$DPORT \
  /usr/bin/python3 -u server.py >"$W/mgr.log" 2>&1 &
SPID=$!
for _ in $(seq 1 30); do
  sleep 0.4
  curl -s --noproxy '*' --max-time 2 "http://127.0.0.1:$MPORT/api/health" | grep -q '"ok": true' && break
done
H=$(curl -s --noproxy '*' --max-time 3 "http://127.0.0.1:$MPORT/api/health")
echo "    $H"
# 期望版本不写死：从 build.sh 读，否则每升一版测试就误报一次
EVER=$(grep -m1 '^VER=' "$ROOT/build.sh" 2>/dev/null | tr -d 'VER="' | tr -d "'[:space:]")
[ -n "$EVER" ] || EVER=$(dpkg-deb -f "$(ls -1 "$ROOT"/dist/机房还原管理端_*_双击安装.deb 2>/dev/null | tail -1)" Version 2>/dev/null)
echo "$H" | grep -q "\"version\": \"$EVER\"" && ok "健康检查返回 $EVER（版本单一来源生效）" \
                                         || no "版本号不对：$H"

echo "== 2. 写入坏配置（模拟旧版 setup 留下的 --auto/--room/--server）=="
printf '%s' '{"server": "http://--auto", "room": "--room", "secret": "--server"}' >"$W/conf.json"

echo "== 3. 启动客户端，观察自愈 =="
cd "$W/cli" || exit 1
LABPROTECT_PORT=$MPORT LABPROTECT_DISCOVER_PORT=$DPORT LABPROTECT_MCAST=$MCAST \
LABPROTECT_CONF="$W/conf.json" \
LABPROTECT_TOKEN_FILE="$W/data/token" \
LABPROTECT_AUTH="$W/data/auth" \
  timeout 14 /usr/bin/python3 -u agent.py >"$W/agent.log" 2>&1 &
APID=$!
sleep 12

echo "    --- 客户端日志 ---"
sed 's/^/    /' "$W/agent.log" | head -14

NEWCONF=$(cat "$W/conf.json" 2>/dev/null)
echo "    --- 配置现在 ---"
echo "    $NEWCONF"
case "$NEWCONF" in
  *"--auto"*) no "配置未被修复" ;;
  *"127.0.0.1:$MPORT"*) ok "坏配置已自愈为 http://127.0.0.1:$MPORT" ;;
  *) no "配置内容异常：$NEWCONF" ;;
esac
[ -f "$W/conf.json.bad" ] && ok "坏配置已备份为 conf.json.bad" || no "没有留下坏配置备份"

echo "== 4. 管理端是否真的登记了这台机器 =="
/usr/bin/python3 - "$MPORT" "$W/data" <<'PY'
import glob, os, sqlite3, sys
dbs = [sys.argv[2] + "/manager.db"]
hit = None
for p in dbs:
    try:
        c = sqlite3.connect("file:%s?mode=ro" % p, uri=True)
        n = c.execute("select count(*) from machines").fetchone()[0]
        if n:
            hit = (p, n, c.execute("select hostname,ip,room,last_seen from machines order by last_seen desc limit 3").fetchall())
            c.close()
            break
        c.close()
    except Exception:
        continue
if not hit:
    print("    [FAIL] 数据库里没有任何机器（注册没成功）")
    sys.exit(1)
print("    [PASS] 已登记 %d 台：%s" % (hit[1], hit[0]))
for row in hit[2]:
    print("           %s" % (row,))
PY
[ $? -eq 0 ] && pass=$((pass+1)) || fail=$((fail+1))

echo
echo "结果：通过 $pass 项，失败 $fail 项"
[ "$fail" = "0" ] || exit 1
exit 0
