#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# 双机链路验证：在一个隔离网络里用两个不同 IP 模拟"教师机 + 学生机"。
#
# 为什么需要它：之前的测试全是 127.0.0.1 自己连自己，管理端和学生端在同一个
# 网络栈、同一个地址上，广播发现、源地址选择、路由这些环节根本没被验证过。
# 现场"换台机器就连不上"的问题，就是在这种自欺欺人的测试里漏掉的。
#
# 做法：unshare -Urn 建一个独立网络栈，里面拉一根 veth 线，两端各配一个 IP：
#   教师机 10.99.0.1    学生机 10.99.0.2
# 然后在这个"两台机器"的环境里跑管理端和客户端。
#
# 用法: bash tools/verify_twomachine.sh
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT=19600
DPORT=19601
WORK=/tmp/lp_2m
rm -rf "$WORK"; mkdir -p "$WORK/t" "$WORK/s"

cat > "$WORK/inner.sh" <<'INNER'
set -u
ROOT="$1"; PORT="$2"; DPORT="$3"; WORK="$4"
TA=10.99.0.1     # 教师机
SA=10.99.0.2     # 学生机

say() { echo "$@"; }
ck() { if [ "$1" = 0 ]; then echo "  [OK] $2 ${3:-}"; else echo "  [!!] $2 ${3:-}"; FAIL=1; fi; }
FAIL=0

# ---- 组网：一根 veth，两端各一个 IP，模拟两台机器 ----
ip link add veth-t type veth peer name veth-s 2>/dev/null || true
ip addr add ${TA}/24 dev veth-t 2>/dev/null || true
ip addr add ${SA}/24 dev veth-s 2>/dev/null || true
ip link set veth-t up; ip link set veth-s up; ip link set lo up
say "== 模拟两台机器 =="
say "  教师机 ${TA}  学生机 ${SA}（同一网段 10.99.0.0/24）"

# ---- 起管理端（绑在教师机地址上，像真机一样）----
say ""
say "== 启动管理端（${TA}:${PORT}）=="
mkdir -p "$WORK/t"
LABPROTECT_DATA="$WORK/t" LABPROTECT_PORT="$PORT" LABPROTECT_DISCOVER_PORT="$DPORT" LABPROTECT_BIND="$TA" \
  /usr/bin/python3 "$ROOT/manager/server.py" > "$WORK/srv.log" 2>&1 &
SRV=$!
for i in $(seq 1 60); do
  sleep 0.3
  if /usr/bin/python3 - "$TA" "$PORT" <<'PY' 2>/dev/null
import socket,sys
s=socket.socket(); s.settimeout(1)
try: s.connect((sys.argv[1],int(sys.argv[2]))); sys.exit(0)
except Exception: sys.exit(1)
PY
  then break; fi
done
H=$(/usr/bin/python3 - "$TA" "$PORT" <<'PY'
import urllib.request, json
try:
    r=urllib.request.urlopen("http://%s:%s/api/health"%( __import__("sys").argv[1],__import__("sys").argv[2]), timeout=3)
    print(r.read().decode())
except Exception as e:
    print("ERR", e)
PY
)
case "$H" in *labprotect-manager*) ck 0 "管理端起来了" "$H";; *) ck 1 "管理端没起来" "$H";; esac

# ---- 学生机侧：探测 + 发现 ----
say ""
say "== 学生机探测教师机（TCP）=="
/usr/bin/python3 - "$TA" "$PORT" <<'PY'
import socket, sys
h, p = sys.argv[1], int(sys.argv[2])
s = socket.socket(); s.settimeout(3)
try:
    s.connect((h, p)); print("  [OK] TCP %s:%d 可连接" % (h, p)); sys.exit(0)
except Exception as e:
    print("  [!!] TCP 连不上：%s" % e); sys.exit(1)
finally:
    s.close()
PY
ck $? "学生机 → 教师机 TCP"

say ""
say "== 学生机走 UDP 广播发现（这是自动查找的核心）=="
/usr/bin/python3 - "$TA" "$SA" "$DPORT" <<'PY'
import socket, json, sys, time
ta, sa, dport = sys.argv[1], sys.argv[2], int(sys.argv[3])
sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sk.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
sk.settimeout(2.5)
# 从学生机地址发起，模拟真实源地址
try:
    sk.bind((sa, 0))
except Exception as e:
    print("  [注意] 绑定源地址失败：%s" % e)
msg = b"LABPROTECT_DISCOVER " + sa.encode()
got = None
for target in ("10.99.0.255", "255.255.255.255"):
    try:
        sk.sendto(msg, (target, dport))
    except Exception as e:
        print("  发送到 %s 失败：%s" % (target, e))
try:
    data, addr = sk.recvfrom(2048)
    d = json.loads(data.decode())
    print("  [OK] 收到应答 from %s：server=%s auto=%s secret=%s"
          % (addr, d.get("host"), d.get("auto"), "有" if d.get("secret") else "无"))
    sys.exit(0)
except Exception as e:
    print("  [!!] 没收到广播应答：%s" % e)
    sys.exit(1)
PY
ck $? "UDP 广播发现"
BF=$?

# ---- 学生机侧：完整注册流程（用真实 agent 逻辑）----
say ""
say "== 学生机用真实客户端跑一遍（配置为空，靠自动发现）=="
mkdir -p "$WORK/s"
echo '{"server": "", "room": "机房九", "secret": ""}' > "$WORK/s/labprotect.conf"
LABPROTECT_DATA="$WORK/s" LABPROTECT_CONF="$WORK/s/labprotect.conf" LABPROTECT_BIND="$SA" \
LABPROTECT_TOKEN_FILE="$WORK/s/token" LABPROTECT_AUTH="$WORK/s/auth" \
LABPROTECT_PORT="$PORT" LABPROTECT_DISCOVER_PORT="$DPORT" \
  timeout 25 /usr/bin/python3 "$ROOT/agent/agent.py" > "$WORK/agent.log" 2>&1 &
AG=$!
sleep 12
CONF=$(cat "$WORK/s/labprotect.conf" 2>/dev/null)
case "$CONF" in
  *"--"*) ck 1 "配置被写坏" "$CONF" ;;
  *"$TA"*) ck 0 "客户端自动发现并写入地址" "$CONF" ;;
  *) ck 1 "客户端没配上" "$CONF" ;;
esac

# 管理端有没有收到这台机器
/usr/bin/python3 - "$WORK/t/manager.db" <<'PY'
import sqlite3, sys, time
db = sys.argv[1]
n = 0
for _ in range(20):
    try:
        c = sqlite3.connect(db, timeout=2)
        n = c.execute("SELECT COUNT(*) FROM machines").fetchone()[0]
        c.close()
    except Exception:
        n = 0
    if n: break
    time.sleep(0.5)
print("  管理端 machines 表：%d 行" % n)
sys.exit(0 if n else 1)
PY
ck $? "学生机已注册到管理端"

kill $AG 2>/dev/null || true
kill $SRV 2>/dev/null || true
sleep 1
echo ""
echo "--- 管理端日志（尾 8 行）---"
tail -8 "$WORK/srv.log" 2>/dev/null
echo "--- 客户端日志（尾 12 行）---"
tail -12 "$WORK/agent.log" 2>/dev/null

exit $FAIL
INNER

unshare -Urn --map-root-user bash "$WORK/inner.sh" "$ROOT" "$PORT" "$DPORT" "$WORK"
exit $?
