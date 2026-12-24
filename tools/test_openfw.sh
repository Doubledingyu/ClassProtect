#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# ==============================================================
#  labprotect-openfw 离线验证
#
#  用假的 iptables / id / systemctl 复现麒麟 KSC 的链结构，
#  验证「检测 → 放行 → 幂等 → 撤销」四步都对。
#  不需要 root，不碰真实防火墙。
#
#  用法：bash tools/test_openfw.sh
# ==============================================================
set -u
cd "$(dirname "$0")/.." || exit 1

FW="build/client/usr/bin/labprotect-openfw"
WORK=".t_openfw"
mkdir -p "$WORK/bin"
export FAKE_IPT_STATE="$PWD/$WORK/ipt.json"

# --- 假命令 ---
cat >"$WORK/bin/iptables" <<EOF
#!/bin/bash
exec /usr/bin/python3 "$PWD/tools/fake_iptables.py" "\$@"
EOF
cat >"$WORK/bin/id" <<'EOF'
#!/bin/bash
[ "$1" = "-u" ] && { echo 0; exit 0; }
exec /usr/bin/id "$@"
EOF
cat >"$WORK/bin/systemctl" <<'EOF'
#!/bin/bash
case "$1" in
  is-active)
    case "$2" in
      ksc-defender-init) echo inactive ;;
      *) echo inactive ;;
    esac
    exit 3 ;;
esac
exit 0
EOF
chmod +x "$WORK/bin/"*

export PATH="$PWD/$WORK/bin:$PATH"

# --- 构造 KSC 链（照抄 libkysec_extend.so 里的实际规则） ---
/usr/bin/python3 - <<PY
import json
rules = [
 ["-A","OUTPUT","-o","enx64a28af3d014","-j","KSC_PUBLIC_OUTPUT"],
 ["-A","INPUT","-i","enx64a28af3d014","-j","KSC_PUBLIC_INPUT"],
 ["-A","KSC_PUBLIC_OUTPUT","-m","conntrack","--ctstate","RELATED,ESTABLISHED,DNAT","-j","ACCEPT"],
 ["-A","KSC_PUBLIC_OUTPUT","-p","udp","-j","ACCEPT"],
 ["-A","KSC_PUBLIC_OUTPUT","-j","DROP"],
 ["-A","KSC_PUBLIC_INPUT","-i","lo","-j","ACCEPT"],
 ["-A","KSC_PUBLIC_INPUT","-m","conntrack","--ctstate","RELATED,ESTABLISHED,DNAT","-j","ACCEPT"],
 ["-A","KSC_PUBLIC_INPUT","-j","KSC_IN_PUBLIC_ALLOW"],
 ["-A","KSC_PUBLIC_INPUT","-j","REJECT","--reject-with","icmp-host-prohibited"],
]
json.dump({"rules": rules}, open("$FAKE_IPT_STATE","w"), ensure_ascii=False)
PY

pass=0; fail=0
chk() {  # chk "说明" 命令...
  local desc="$1"; shift
  if "$@" >/dev/null 2>&1; then echo "  [PASS] $desc"; pass=$((pass+1));
  else echo "  [FAIL] $desc"; fail=$((fail+1)); fi
}

echo "== 1. check 应识别出 KSC 链且判定未放行 =="
OUT=$(bash "$FW" check 2>&1)
echo "$OUT" | sed 's/^/    /'
echo "$OUT" | grep -q "KSC_PUBLIC_OUTPUT" && { echo "  [PASS] 找到出站链"; pass=$((pass+1)); } || { echo "  [FAIL] 未找到出站链"; fail=$((fail+1)); }
echo "$OUT" | grep -q "末条规则是 DROP" && { echo "  [PASS] 识别为默认拒绝"; pass=$((pass+1)); } || { echo "  [FAIL] 未识别默认拒绝"; fail=$((fail+1)); }
echo "$OUT" | grep -q "open --persist" && { echo "  [PASS] 给出放行建议"; pass=$((pass+1)); } || { echo "  [FAIL] 未给建议"; fail=$((fail+1)); }

echo "== 2. open 后端口应全部放行 =="
bash "$FW" open >/dev/null 2>&1
OUT2=$(bash "$FW" check 2>&1)
echo "$OUT2" | sed 's/^/    /'
echo "$OUT2" | grep -q "已在主链放行" && { echo "  [PASS] 结论：主链已放行"; pass=$((pass+1)); } || { echo "  [FAIL] 结论不对"; fail=$((fail+1)); }
# 主链放行才是关键：安全中心重建自己的链也影响不到
echo "$OUT2" | grep -q "主链已有本程序的放行规则" && { echo "  [PASS] 主链规则已生效"; pass=$((pass+1)); } || { echo "  [FAIL] 主链规则缺失"; fail=$((fail+1)); }

echo "== 3. 幂等：再 open 一次不应重复加规则 =="
n1=$(grep -c "ACCEPT" "$FAKE_IPT_STATE")
bash "$FW" open >/dev/null 2>&1
n2=$(grep -c "ACCEPT" "$FAKE_IPT_STATE")
if [ "$n1" = "$n2" ]; then echo "  [PASS] 规则数不变 ($n1)"; pass=$((pass+1));
else echo "  [FAIL] 规则数 $n1 -> $n2"; fail=$((fail+1)); fi

echo "== 4. 放行规则必须排在 DROP 之前 =="
if /usr/bin/python3 - "$FAKE_IPT_STATE" <<'PY'
import json,sys
rules=json.load(open(sys.argv[1]))["rules"]
for ch in ("KSC_PUBLIC_OUTPUT","KSC_PUBLIC_INPUT"):
    seq=[r for r in rules if len(r)>1 and r[1]==ch]
    drop=[i for i,r in enumerate(seq) if r[-1] in ("DROP","REJECT","icmp-host-prohibited")]
    acc=[i for i,r in enumerate(seq) if "--dport" in r]
    if not drop or not acc:
        sys.exit("链 %s 结构异常" % ch)
    if min(acc) > min(drop):
        sys.exit("链 %s 的 ACCEPT 排在 DROP 之后" % ch)
print("   两条链的放行规则都在 DROP 之前")
PY
then echo "  [PASS] 顺序正确"; pass=$((pass+1)); else echo "  [FAIL] 顺序错误"; fail=$((fail+1)); fi

echo "== 5. close 应撤销干净 =="
bash "$FW" close >/dev/null 2>&1
OUT3=$(bash "$FW" check 2>&1)
echo "$OUT3" | grep -q "未放行" && { echo "  [PASS] 规则已撤销"; pass=$((pass+1)); } || { echo "  [FAIL] 未撤销"; fail=$((fail+1)); }

echo "== 6. 无自定义链时不应崩 =="
/usr/bin/python3 -c "
import json
json.dump({'rules':[['-P','OUTPUT','ACCEPT']]}, open('$FAKE_IPT_STATE','w'))
"
OUT4=$(bash "$FW" check 2>&1)
echo "$OUT4" | grep -q "没有自定义链" && { echo "  [PASS] 正常提示"; pass=$((pass+1)); } || { echo "  [FAIL] 提示缺失"; fail=$((fail+1)); }
echo "$OUT4" | grep -qiE "unbound variable|command not found" && { echo "  [FAIL] 脚本报错"; fail=$((fail+1)); }

echo
echo "结果：通过 $pass 项，失败 $fail 项"
[ "$fail" = "0" ] || exit 1
