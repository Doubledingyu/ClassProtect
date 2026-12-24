#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# 机房系统还原系统 - 客户端安装脚本 v2（银河麒麟/兆芯）
# 用法: sudo bash install-agent.sh http://<管理端IP>:8600 [功能室名] [管理密码]
# 管理密码必须与管理端登录密码一致（用于危险命令校验）
set -e
SERVER=$1
ROOM=${2:-未分组}
ADMINPW=$3
[ -z "$SERVER" ] && echo "用法: sudo bash install-agent.sh http://<管理端IP>:8600 [功能室名] [管理密码]" && exit 1
[ -z "$ADMINPW" ] && read -rsp "请设置管理密码(需与管理端一致): " ADMINPW && echo

apt-get install -y python3-requests python3-pyqt5 rsync imagemagick scrot >/dev/null 2>&1 || true

mkdir -p /opt/labprotect /var/.labprotect /opt/labshare
chmod 700 /var/.labprotect
cp agent.py protect.py locker.py viewer.py /opt/labprotect/
cp ../common/auth.py /opt/labprotect/

# 计算管理密码哈希（危险命令校验用）
AUTH=$(python3 -c "
import sys; sys.path.insert(0,'/opt/labprotect')
from auth import make_hash; print(make_hash('''$ADMINPW'''))")
echo -n "$AUTH" > /var/.labprotect/auth
chmod 600 /var/.labprotect/auth

cat > /etc/labprotect.conf <<EOF
{"server": "$SERVER", "room": "$ROOM"}
EOF
chmod 600 /etc/labprotect.conf

cat > /etc/systemd/system/labprotect-agent.service <<'EOF'
[Unit]
Description=Lab Protect Agent
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/bin/python3 /opt/labprotect/agent.py
Restart=always
RestartSec=5
# 加固：防止被普通用户篡改/停用
ProtectSystem=strict
ReadWritePaths=/var/.labprotect /opt/labprotect /opt/labshare /etc /tmp

[Install]
WantedBy=multi-user.target
EOF

cat > /etc/systemd/system/labprotect-boot.service <<'EOF'
[Unit]
Description=Lab Protect Boot Restore (Deep-Freeze style)
DefaultDependencies=no
After=local-fs.target
Before=systemd-tmpfiles-setup.service
ConditionPathExists=/var/.labprotect/state.json

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/labprotect/protect_boot.py
TimeoutStartSec=1800

[Install]
WantedBy=sysinit.target
EOF

cat > /opt/labprotect/protect_boot.py <<'EOF'
import sys; sys.path.insert(0, "/opt/labprotect")
from protect import boot_restore
boot_restore()
EOF

systemctl daemon-reload
systemctl enable --now labprotect-agent.service
systemctl enable labprotect-boot.service
echo "客户端安装完成（功能室: $ROOM）。"
