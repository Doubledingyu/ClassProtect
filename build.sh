#!/bin/bash
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
# ==============================================================
#  课堂管理系统 —— 构建脚本
#
#  ./build.sh all        构建两个 deb
#  ./build.sh client     只构建客户端
#  ./build.sh manager    只构建管理端
#  ./build.sh verify     只做自检，不打包
#
#  build/client、build/manager 是完整的 deb 目录树；
#  agent/、manager/ 是源码权威副本，构建时覆盖进树里再打包。
# ==============================================================
set -euo pipefail

VER="1.0.8"
ROOT="$(cd "$(dirname "$0")" && pwd)"
DIST="$ROOT/dist"
ARCH="$(dpkg --print-architecture 2>/dev/null || echo arm64)"

CTREE="$ROOT/build/client"
MTREE="$ROOT/build/manager"
CDEB="$DIST/课堂客户端_${VER}_双击安装.deb"
MDEB="$DIST/课堂管理端_${VER}_双击安装.deb"
RUN="$DIST/课堂管理系统_${VER}_一键安装包.run"

ok()   { printf '  [OK] %s\n' "$*"; }
fail() { printf '  [FAIL] %s\n' "$*"; }
step() { printf '\n== %s ==\n' "$*"; }

sync_sources() {
  step "同步源码"
  local n=0 f
  for f in "$ROOT"/agent/*.py; do
    [ -e "$f" ] || continue
    cp -f "$f" "$CTREE/opt/labprotect/$(basename "$f")"; n=$((n+1))
  done
  for f in "$ROOT"/manager/*.py; do
    [ -e "$f" ] || continue
    cp -f "$f" "$MTREE/opt/labprotect-manager/$(basename "$f")"; n=$((n+1))
  done
  # 防火墙放行工具两端口径一致：客户端在 /usr/bin，管理端在 /opt 下（避免同机双装冲突）
  if [ -f "$CTREE/usr/bin/labprotect-openfw" ]; then
    cp -f "$CTREE/usr/bin/labprotect-openfw" "$MTREE/opt/labprotect-manager/labprotect-openfw"
    chmod 755 "$MTREE/opt/labprotect-manager/labprotect-openfw"
    n=$((n+1))
  fi
  # 第三方开源组件许可声明与许可证全文：随两端安装包一起分发
  if [ -f "$ROOT/manager/THIRD_PARTY_NOTICES.txt" ]; then
    cp -f "$ROOT/manager/THIRD_PARTY_NOTICES.txt" "$MTREE/opt/labprotect-manager/THIRD_PARTY_NOTICES.txt"
    cp -f "$ROOT/manager/THIRD_PARTY_NOTICES.txt" "$CTREE/opt/labprotect/THIRD_PARTY_NOTICES.txt"
    n=$((n+1))
  fi
  if [ -d "$ROOT/manager/licenses" ]; then
    mkdir -p "$MTREE/opt/labprotect-manager/licenses" "$CTREE/opt/labprotect/licenses"
    cp -f "$ROOT/manager/licenses/"* "$MTREE/opt/labprotect-manager/licenses/"
    cp -f "$ROOT/manager/licenses/"* "$CTREE/opt/labprotect/licenses/"
    chmod 644 "$MTREE/opt/labprotect-manager/licenses/"* "$CTREE/opt/labprotect/licenses/"* 2>/dev/null || true
    n=$((n+1))
  fi
  # GPL-3.0 开源许可：根 LICENSE 与 README 随两端安装包一起分发
  if [ -f "$ROOT/LICENSE" ]; then
    cp -f "$ROOT/LICENSE" "$MTREE/opt/labprotect-manager/LICENSE"
    cp -f "$ROOT/LICENSE" "$CTREE/opt/labprotect/LICENSE"
    chmod 644 "$MTREE/opt/labprotect-manager/LICENSE" "$CTREE/opt/labprotect/LICENSE" 2>/dev/null || true
    n=$((n+1))
  fi
  if [ -f "$ROOT/README.md" ]; then
    cp -f "$ROOT/README.md" "$MTREE/opt/labprotect-manager/README.md"
    cp -f "$ROOT/README.md" "$CTREE/opt/labprotect/README.md"
    chmod 644 "$MTREE/opt/labprotect-manager/README.md" "$CTREE/opt/labprotect/README.md" 2>/dev/null || true
    n=$((n+1))
  fi
  ok "已同步 $n 个源码文件/许可文件"
}

preflight() {
  step "语法检查"
  local err_n=0 f
  # Python 语法检查用一个 compileall 进程一次过：以前每个 .py 起一个 python3，
  # 30 个文件连续起进程既慢，也容易被外层资源/进程数限制误杀成“已终止”。
  if ! python3 -m compileall -q -x 'vendor|__pycache__' "$CTREE" "$MTREE" >/tmp/lp_pyc.log 2>&1; then
    fail "python 语法检查未通过，详见 /tmp/lp_pyc.log"
    grep -E 'Error|File "' /tmp/lp_pyc.log | tail -12 || true
    exit 1
  fi
  # 用临时清单而不是 <()：部分环境的 /dev/fd 被裁掉，进程替换会静默不执行
  TMPL="$(mktemp)"
  find "$CTREE" "$MTREE" -type f \( -path '*/usr/bin/*' -o -path '*/DEBIAN/*' \) -not -path '*/vendor/*' >"$TMPL"
  while IFS= read -r f; do
    [ -e "$f" ] || continue
    # 只对 bash/sh 脚本做 bash -n；python 脚本由上面的 py_compile 负责
    shebang="$(head -1 "$f")"
    case "$shebang" in
      *python*) continue ;;
      */bash*|*/sh|*/sh\ *|*/env\ bash*|*/env\ sh*) ;;
      *) continue ;;
    esac
    bash -n "$f" 2>/dev/null || { fail "shell: ${f#$ROOT/}"; err_n=1; }
  done <"$TMPL"
  rm -f "$TMPL"
  [ "$err_n" = "0" ] || exit 1
  ok "语法检查通过"
}

stamp() {
  local tree="$1" size
  size=$(du -sk "$tree" | awk '{print $1}')
  size=$((size + 200))
  sed -i "s/^Version: .*/Version: $VER/" "$tree/DEBIAN/control"
  sed -i "s/^Architecture: .*/Architecture: $ARCH/" "$tree/DEBIAN/control"
  sed -i "s/^Installed-Size: .*/Installed-Size: $size/" "$tree/DEBIAN/control"
  # 版本号单一来源：程序目录下的 VERSION，server.py/manager.py 启动时读它
  case "$tree" in
    */client)  printf '%s\n' "$VER" > "$tree/opt/labprotect/VERSION" ;;
    */manager) printf '%s\n' "$VER" > "$tree/opt/labprotect-manager/VERSION" ;;
  esac
}

build_one() {
  local tree="$1" out="$2"
  stamp "$tree"
  chmod 755 "$tree/DEBIAN/postinst" "$tree/DEBIAN/prerm" "$tree/DEBIAN/postrm" 2>/dev/null || true
  find "$tree" -path '*/usr/bin/*' -type f -exec chmod 755 {} + 2>/dev/null || true
  dpkg-deb --root-owner-group --build "$tree" "$out" >/dev/null
  ok "$(basename "$out")  $(du -h "$out" | awk '{print $1}')"
}

verify() {
  step "自检"
  preflight
  bash "$ROOT/tools/test_openfw.sh" >/dev/null 2>&1 && ok "防火墙放行逻辑 9 项通过" || { fail "tools/test_openfw.sh 未通过"; exit 1; }
  if [ "${LABPROTECT_SKIP_FULLCHECK:-0}" = "1" ]; then
    ok "跳过卸载测试与全功能通信验证（LABPROTECT_SKIP_FULLCHECK=1）"
  else
    bash "$ROOT/tools/test_uninstall.sh" >/tmp/lp_uninst.log 2>&1 && ok "卸载逻辑全部通过（纯学生机/双装/无交互）" || { fail "卸载测试未通过，详见 /tmp/lp_uninst.log"; tail -20 /tmp/lp_uninst.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_all_funcs.py" >/tmp/lp_allfuncs.log 2>&1 && ok "管理端↔学生机全功能通信全部通过" || { fail "全功能通信未通过，详见 /tmp/lp_allfuncs.log"; tail -30 /tmp/lp_allfuncs.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_student_ui.py" >/tmp/lp_stui.log 2>&1 && ok "学生端界面、文件弹窗与指令去重全部通过" || { fail "学生端界面自检未通过，详见 /tmp/lp_stui.log"; tail -20 /tmp/lp_stui.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_topbar.py" >/tmp/lp_topbar.log 2>&1 && ok "教师端顶部工具栏与右侧常驻面板 13 项通过" || { fail "顶部工具栏/常驻面板自检未通过，详见 /tmp/lp_topbar.log"; tail -20 /tmp/lp_topbar.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_sel_keep.py" >/tmp/lp_selkeep.log 2>&1 && ok "勾选保持（离线/过滤/画面墙勾选不再丢，“请先勾选机器”误报修复）全部通过" || { fail "勾选保持自检未通过，详见 /tmp/lp_selkeep.log"; tail -25 /tmp/lp_selkeep.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_ui_83.py" >/tmp/lp_ui83.log 2>&1 && ok "3.1.83 界面交互（免密关机重启/空白全选框选/机器分组/表头全选与拖动勾选/下拉优化/资源用量列）全部通过" || { fail "3.1.83 界面交互自检未通过，详见 /tmp/lp_ui83.log"; tail -30 /tmp/lp_ui83.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_ui_85.py" >/tmp/lp_ui85.log 2>&1 && ok "3.1.85 界面（管理端本机不可勾选控制/休眠中状态/远程开机含休眠/键鼠同步排除本机）全部通过" || { fail "3.1.85 界面自检未通过，详见 /tmp/lp_ui85.log"; tail -30 /tmp/lp_ui85.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_ui_86.py" >/tmp/lp_ui86.log 2>&1 && ok "3.1.86 界面（左侧栏进行中操作高亮/完整资产详情/批量IP递增不冲突/清理离线谨慎/还原点与安装模式说明）全部通过" || { fail "3.1.86 界面自检未通过，详见 /tmp/lp_ui86.log"; tail -30 /tmp/lp_ui86.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_live_quiz87.py" >/tmp/lp_live87.log 2>&1 && ok "3.1.87（左侧栏一键解冻/抢答与答题卡发题即刷新与自动刷新/结果弹窗实时刷新/策略记录自动刷新）全部通过" || { fail "3.1.87 实时刷新自检未通过，详见 /tmp/lp_live87.log"; tail -30 /tmp/lp_live87.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_sync88.py" >/tmp/lp_sync88.log 2>&1 && ok "3.1.88（键鼠同步实时镜像：鼠标移动/点击/滚轮/键盘采集→回放全链路、控制台主按钮/应急兜底收起、主线程队列下发、停止解锁）全部通过" || { fail "3.1.88 键鼠同步自检未通过，详见 /tmp/lp_sync88.log"; tail -40 /tmp/lp_sync88.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_close_env89.py" >/tmp/lp_close89.log 2>&1 && ok "3.1.93（远程打开应用继承桌面会话环境 + 管理端关闭收回悬浮条/点悬浮条恢复并最大化铺满桌面/退出管理端入口）全部通过" || { fail "3.1.89 自检未通过，详见 /tmp/lp_close89.log"; tail -40 /tmp/lp_close89.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_maximize90.py" >/tmp/lp_max90.log 2>&1 && ok "3.1.96（远程打开软件窗口铺满桌面：KWin 监听/延迟复扫+pid 匹配、X11 EWMH 重试、旧版学生端版本提示）全部通过" || { fail "3.1.90 窗口最大化自检未通过，详见 /tmp/lp_max90.log"; tail -40 /tmp/lp_max90.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_sync_pos92.py" >/tmp/lp_syncpos92.log 2>&1 && ok "3.1.92（键鼠同步定位：XQueryPointer 真实鼠标坐标覆盖模拟坐标、边缘移动不丢事件、点击位置一致）全部通过" || { fail "3.1.92 键鼠同步定位自检未通过，详见 /tmp/lp_syncpos92.log"; tail -40 /tmp/lp_syncpos92.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_install94.py" >/tmp/lp_install94.log 2>&1 && ok "3.1.94（干净机器安装：一键包缺PyQt5自动文字菜单/丢失执行权限说明、去全部安装、换角色自动替换、防卸载保护不变、残留自动备份、依赖收敛）全部通过" || { fail "3.1.94 安装可靠性自检未通过，详见 /tmp/lp_install94.log"; tail -40 /tmp/lp_install94.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_sync95.py" >/tmp/lp_sync95.log 2>&1 && ok "3.1.95（键鼠同步：开始后窗口自动收回、远程命令结束键鼠同步、启动看门狗/异常兜底、采集服务允许会话用户连接；已移除开机自动首页）全部通过" || { fail "3.1.95 键鼠同步自检未通过，详见 /tmp/lp_sync95.log"; tail -40 /tmp/lp_sync95.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_drag97.py" >/tmp/lp_drag97.log 2>&1 && ok "3.1.97（点住拖动窗口：拖动期间保留全部 move 轨迹、press/motion 之间插入真实 sleep 间隔、跨批次按住状态、空闲仍压缩、Wayland sleep 支持）全部通过" || { fail "3.1.97 拖动修复自检未通过，详见 /tmp/lp_drag97.log"; tail -40 /tmp/lp_drag97.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_clientver98.py" >/tmp/lp_cv98.log 2>&1 && ok "3.1.98（修复 3.1.96 学生端上报 client_ver 导致服务端心跳 500、全部命令含文件分发丢失：去掉函数级 import re、两种心跳都正常下发命令）全部通过" || { fail "3.1.98 client_ver 心跳回归自检未通过，详见 /tmp/lp_cv98.log"; tail -40 /tmp/lp_cv98.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_capdiag99.py" >/tmp/lp_capdiag99.log 2>&1 && ok "3.1.99（键鼠采集自诊断：采集服务握手带识别到的键鼠/跳过设备及原因、journal 日志、0 事件提示直达设备情况；触摸屏 abs 范围修复）全部通过" || { fail "3.1.99 采集自诊断自检未通过，详见 /tmp/lp_capdiag99.log"; tail -40 /tmp/lp_capdiag99.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_capstat100.py" >/tmp/lp_capstat100.log 2>&1 && ok "3.1.100（采集服务运行计数 capstat：每设备读次数/字节、生成事件数、客户端数每秒上报；0 事件提示显示服务读数定位卡点）全部通过" || { fail "3.1.100 采集运行计数自检未通过，详见 /tmp/lp_capstat100.log"; tail -40 /tmp/lp_capstat100.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_grab101.py" >/tmp/lp_grab101.log 2>&1 && ok "3.1.101（键鼠设备被其它程序独占 EVIOCGRAB 探测：devs 带 grab 状态、0 事件提示直接指出被独占并给出 fuser/停服务建议）全部通过" || { fail "3.1.101 设备独占探测自检未通过，详见 /tmp/lp_grab101.log"; tail -40 /tmp/lp_grab101.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_autograb102.py" >/tmp/lp_autograb102.log 2>&1 && ok "3.1.102（设备被其它服务独占时自动临时停服务、断开自动恢复、遗留自愈、失败恢复原状——客户无需手动 sudo）全部通过" || { fail "3.1.102 自动处理独占自检未通过，详见 /tmp/lp_autograb102.log"; tail -40 /tmp/lp_autograb102.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_perf104.py" >/tmp/lp_perf104.log 2>&1 && ok "3.1.104（学生机卡顿/鼠标延迟：HTTP 长连接复用不再每请求建连接触发内核 setsockopt 日志洪泛、input_poll 长轮询 wait、截图 QApplication 全局复用）全部通过" || { fail "3.1.104 性能修复自检未通过，详见 /tmp/lp_perf104.log"; tail -40 /tmp/lp_perf104.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_uifix105.py" >/tmp/lp_uifix105.log 2>&1 && ok "3.1.105/3.1.110/3.1.113（学生/教师悬浮栏细黑条统一 66×6 贴顶、上角直角下角圆角，教师端不再被全局 QPushButton 样式撑高顶下去；悬停展开；弹窗宽限；关机/注销放行；统一 128 图标；saveStateRequest 不误退出管理端）全部通过" || { fail "3.1.105 界面交互修复自检未通过，详见 /tmp/lp_uifix105.log"; tail -40 /tmp/lp_uifix105.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_urllib106.py" >/tmp/lp_urllib106.log 2>&1 && ok "3.1.106（批量打开网页：网址收藏夹可保存很多条/服务端持久化，选中第1/2/3条或多选后远程打开学生机或本地打开教师机，危险协议拦截）全部通过" || { fail "3.1.106 批量打开网页自检未通过，详见 /tmp/lp_urllib106.log"; tail -40 /tmp/lp_urllib106.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_install108.py" >/tmp/lp_install108.log 2>&1 && ok "3.1.108/3.1.109（安装可靠性：管理端升级先停旧进程/单实例锁/端口被自己占用时激活旧窗口不弹8600占用；一键安装器识别麒麟安全中心验证拦截→拉起 secRiskBox --session 会话端弹窗进程+重启服务重试+正确中文指引）全部通过" || { fail "3.1.108 安装可靠性自检未通过，详见 /tmp/lp_install108.log"; tail -40 /tmp/lp_install108.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_board112.py" >/tmp/lp_board112.log 2>&1 && ok "3.1.112（共享白板笔迹同步：长笔画按 id 持续更新不再只推前 300ms；≤600 点等距抽稀保首尾；服务端按 id 原位覆盖不重复追加）全部通过" || { fail "3.1.112 共享白板笔迹同步自检未通过，详见 /tmp/lp_board112.log"; tail -40 /tmp/lp_board112.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_board114.py" >/tmp/lp_board114.log 2>&1 && ok "3.1.114（共享白板动画实时化：教师端 80ms 推送+松手即推；服务端长轮询+按 id 增量；学生端后台长连接线程拉取+位图缓存只重画最后一条，端到端约 10ms）全部通过" || { fail "3.1.114 白板实时同步自检未通过，详见 /tmp/lp_board114.log"; tail -40 /tmp/lp_board114.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_bar115.py" >/tmp/lp_bar115.log 2>&1 && ok "3.1.115（呼出菜单误击不锁死：学生端消息/老师文件、教师端文件收集/分发/发消息/批量打开网页改非模态，悬浮栏保持可点，点另一菜单自动关旧窗开新窗，误击后立即可改点其他菜单）全部通过" || { fail "3.1.115 悬浮栏菜单防误击自检未通过，详见 /tmp/lp_bar115.log"; tail -40 /tmp/lp_bar115.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_submit_single116.py" >/tmp/lp_submit116.log 2>&1 && ok "3.1.116（学生端「交作业」窗口单实例：连点多次/老师重复发起都只保留一个提交窗口，窗口开着时再点只把已有窗口提到最前，关掉后可重新打开）全部通过" || { fail "3.1.116 交作业窗口单实例自检未通过，详见 /tmp/lp_submit116.log"; tail -40 /tmp/lp_submit116.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_rc117.py" >/tmp/lp_rc117.log 2>&1 && ok "3.1.117（单机远程控制：画面居中显示与坐标换算一致，4:3/16:9 混用黑边不偏位，标题栏关闭/最大化/最小化按钮点得中；按住拖动连续轨迹、拖出画面松开必发 mup 不卡鼠标键）全部通过" || { fail "3.1.117 单机远控坐标/拖动自检未通过，详见 /tmp/lp_rc117.log"; tail -40 /tmp/lp_rc117.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_x11ptr118.py" >/tmp/lp_x11ptr118.log 2>&1 && ok "3.1.118/3.1.120（远程控制 X11 指针后端：XTEST 注入点击/拖动/滚轮 + EWMH 控制窗口；有边框窗口标题栏关闭/最大化/最小化/拖动/双击最大化；新增无边框/CSD 窗口（向日葵、WorkBuddy 等）顶部标题条按住拖动、只点不拖补发点击、最大化窗口拖动先还原再移动）全部通过" || { fail "3.1.118 X11 指针后端自检未通过，详见 /tmp/lp_x11ptr118.log"; tail -40 /tmp/lp_x11ptr118.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_btncleanup119.py" >/tmp/lp_btn119.log 2>&1 && ok "3.1.119（鼠标按键不再卡死：wlinput 跟踪按下键/重复按下先补抬起/close 与断开前松开/连接自愈；agent 在 reset/会话结束/丢弃连接时松键；管理端关闭单机远控与结束同步先补 mup 再 reset；labprotect-fix-input 现场补发抬起）全部通过" || { fail "3.1.119 鼠标按键卡死修复自检未通过，详见 /tmp/lp_btn119.log"; tail -40 /tmp/lp_btn119.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_browser121.py" >/tmp/lp_browser121.log 2>&1 && ok "3.1.121（教师机本地打开/奇安信浏览器：管理端清掉 PYTHONHOME/PYTHONPATH 不传给浏览器；补全 XDG/DBUS/WAYLAND 会话环境；多条网址逐条错开打开不再同时冷启动抢 profile 锁；openUrl 失败用干净环境 xdg-open 兜底；启动器 sudo 降权用目标用户 HOME/XAUTHORITY；附带教师机浏览器修复脚本）全部通过" || { fail "3.1.121 教师机浏览器自检未通过，详见 /tmp/lp_browser121.log"; tail -40 /tmp/lp_browser121.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_setup123.py" >/tmp/lp_setup123.log 2>&1 && ok "3.1.123~3.1.127（管理端首次安装初始化向导：阅读并同意《软件使用许可及免责协议（GPL-3.0 开源版）》（GPL-3.0 开源许可 + 第三方开源组件说明 + 使用提示与免责说明 + 开发者吴丁丁联系方式）→ 初始密码验证后设置管理员账号和新密码 → 创建班级/默认班级 → 部署学生机完成；设置页可查看协议与开源组件许可全文；支持 sudo labprotect-manager --reset-password 重置密码；登录窗支持管理员账号；老库升级不打扰）全部通过" || { fail "3.1.123 首次安装初始化向导自检未通过，详见 /tmp/lp_setup123.log"; tail -50 /tmp/lp_setup123.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_about128.py" >/tmp/lp_about128.log 2>&1 && ok "3.1.128（软件内「关于本软件」窗口：管理端更多菜单/设置页入口、学生端悬浮栏「关于」按钮；显示版本/开发者吴丁丁/电话微信 13080232879/邮箱 491261694@qq.com/开源许可 GPL-3.0/版权；支持复制联系方式、查看许可协议与开源组件声明）全部通过" || { fail "3.1.128 关于本软件自检未通过，详见 /tmp/lp_about128.log"; tail -40 /tmp/lp_about128.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_version100.py" >/tmp/lp_ver100.log 2>&1 && ok "1.0.0（版本号重置为 1.0.0 并全链路同步：build.sh/两端 VERSION/DEBIAN control/manager/server 默认版本/1.0.0 安装包与 deb Version/学生端版本比较兼容 1.x 新版本线/安装器文案/README/手册与包内帮助）全部通过" || { fail "1.0.0 版本号同步自检未通过，详见 /tmp/lp_ver100.log"; tail -40 /tmp/lp_ver100.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_stalebar101.py" >/tmp/lp_stalebar101.log 2>&1 && ok "1.0.1（修复升级/重启后学生端悬浮栏点击无反应：agent 记录刚拉起的悬浮栏并给 60 秒启动宽限期，不再把尚未写 pid 的新悬浮栏误判为旧版反复杀掉；无进程时清理残留 pid 文件；studentbar 提前+原子写 pid 文件；旧版进程仍会被正确替换）全部通过" || { fail "1.0.1 悬浮栏误杀修复自检未通过，详见 /tmp/lp_stalebar101.log"; tail -40 /tmp/lp_stalebar101.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_stuckbtn102.py" >/tmp/lp_stuck102.log 2>&1 && ok "1.0.2（修复学生机鼠标左键点不动、键盘也不能用：XTEST 卡键自愈——启动/新连接补发左中右键抬起、退出/升级前先松键、远控/同步轮询断开与心跳失败自动松键、按住超 25 秒兜底松开、服务端 input_clear 补 reset 事件）全部通过" || { fail "1.0.2 鼠标卡键修复自检未通过，详见 /tmp/lp_stuck102.log"; tail -40 /tmp/lp_stuck102.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_winclient102.py" >/tmp/lp_win102.log 2>&1 && ok "1.0.2（Windows 教学一体机客户端重做并去掉冻结/还原功能：安装 bat/配置窗口/注册心跳/消息/锁屏/广播/键鼠回放 SendInput/监控/资产/文件分发/winget；冻结还原类指令安全忽略并回报）全部通过" || { fail "1.0.2 Windows 客户端自检未通过，详见 /tmp/lp_win102.log"; tail -40 /tmp/lp_win102.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_closeukui103.py" >/tmp/lp_close103.log 2>&1 && ok "1.0.3（修复教师端「关闭软件」误关学生机桌面会话组件 ukuismserver/任务栏（cpis-panel-service/panel-daemon/panel-remote），导致点关机/注销/重启无反应：保护名单补齐 ukuismserver、ukuism 前缀、cpis- 前缀、/opt/apps/com.cpis 路径与面板守护进程）全部通过" || { fail "1.0.3 关闭软件误关桌面组件修复自检未通过，详见 /tmp/lp_close103.log"; tail -40 /tmp/lp_close103.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_bc_target104.py" >/tmp/lp_bct104.log 2>&1 && ok "1.0.4（屏幕广播只发给勾选的学生机：bc_start 按 selected_tokens 先登记 /api/broadcast_begin 名单再推帧，broadcast_flag/monitor_flag/心跳按 token 放行，同房间未勾选的机器不收；停播清空名单、本机永远排除、旧按房间协议兼容；画面墙标出“未选入广播”）全部通过" || { fail "1.0.4 定向广播自检未通过，详见 /tmp/lp_bct104.log"; tail -40 /tmp/lp_bct104.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_wallselect105.py" >/tmp/lp_wall105.log 2>&1 && ok "1.0.5（监控视图勾选交互：单击卡片单选/再点取消、Ctrl 加选减选、Shift 连选、点空白取消全部、拖动框选/Ctrl 追加、机器名与小方框可用、全选按钮保留）全部通过" || { fail "1.0.5 监控视图勾选交互自检未通过，详见 /tmp/lp_wall105.log"; tail -40 /tmp/lp_wall105.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_barnopop106.py" >/tmp/lp_barnopop106.log 2>&1 && ok "1.0.6（顶部悬浮栏命令不再弹出主窗口：主窗口收起到悬浮条后点文件分发/文件收集/发消息/打开网页/键鼠同步/锁屏/关机等只执行命令或弹独立小窗，不再 _ensure_main；点名称/已选台数/空白也不弹；仅「返回监控视图」、顶部细黑条、右键「打开主窗口」调起主窗口）全部通过" || { fail "1.0.6 悬浮栏不弹主窗口自检未通过，详见 /tmp/lp_barnopop106.log"; tail -40 /tmp/lp_barnopop106.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_synctarget107.py" >/tmp/lp_synctarget107.log 2>&1 && ok "1.0.7（键鼠同步目标跟随当前勾选：面板显示中且未同步时每拍自动跟随全选/改选/取消，点开始前再拉一次，未勾选拒绝且不退回整房；同步中目标固定；悬浮栏打开时独立呈现不弹主窗口）全部通过" || { fail "1.0.7 键鼠同步目标跟随勾选自检未通过，详见 /tmp/lp_synctarget107.log"; tail -40 /tmp/lp_synctarget107.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_rename108.py" >/tmp/lp_rename108.log 2>&1 && ok "1.0.8（软件更名为「课堂管理系统 / ClassProtect」：界面标题、关于/向导/免责声明、学生端悬浮栏、安装包与向导、Windows 客户端、README/手册/开源说明/Release 文件名统一切换；桌面保存目录改为「课堂管理系统」并自动迁移旧「机房还原」目录；内部服务名/路径/命令保持 labprotect 兼容）全部通过" || { fail "1.0.8 更名自检未通过，详见 /tmp/lp_rename108.log"; tail -40 /tmp/lp_rename108.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_opensource125.py" >/tmp/lp_open125.log 2>&1 && ok "3.1.125~3.1.127（GPL-3.0 开源发布 + 开发者联系方式：根 LICENSE（版权人吴丁丁/电话微信 13080232879/邮箱 491261694@qq.com + GPL-3.0 全文）与源码 SPDX 头、README、两端包内 LICENSE/THIRD_PARTY_NOTICES.txt/licenses/ 全文、协议为 GPL-3.0 开源版并含第三方组件说明、源码获取与开发者联系方式、设置页可查看协议与开源组件许可声明）全部通过" || { fail "3.1.125 开源组件许可自检未通过，详见 /tmp/lp_open125.log"; tail -40 /tmp/lp_open125.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_uifix105.py" >/tmp/lp_uifix105.log 2>&1 && ok "3.1.107（教师端顶部悬浮栏同样：鼠标不在时收起成细黑条、移到黑条上向下展开；学生端细黑条/弹窗宽限/关机放行/图标）全部通过" || { fail "3.1.107 教师端细黑条自检未通过，详见 /tmp/lp_uifix105.log"; tail -40 /tmp/lp_uifix105.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_input_safety.py" >/tmp/lp_insafe.log 2>&1 && ok "键鼠锁定安全（管理端失联自动解锁/指令落盘防重放/旧指令过期/解锁兜底）全部通过" || { fail "键鼠锁定安全自检未通过，详见 /tmp/lp_insafe.log"; tail -30 /tmp/lp_insafe.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_local_sleep.py" >/tmp/lp_localsleep.log 2>&1 && ok "3.1.85 管理端/学生端互斥、休眠不判离线可唤醒、键鼠只由教师当前发起全部通过" || { fail "互斥/休眠/键鼠控制自检未通过，详见 /tmp/lp_localsleep.log"; tail -30 /tmp/lp_localsleep.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_assets_ip86.py" >/tmp/lp_assets86.log 2>&1 && ok "3.1.86 完整资产采集/批量IP自动识别递增/谨慎清理离线/统一安装与窗口图标全部通过" || { fail "资产/IP/清理/图标自检未通过，详见 /tmp/lp_assets86.log"; tail -30 /tmp/lp_assets86.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_3139_ui.py" >/tmp/lp_3139ui.log 2>&1 && ok "3.1.76 文件提交/广播/白板/考试/调查界面自检通过" || { fail "3.1.42 界面自检未通过，详见 /tmp/lp_3139ui.log"; tail -25 /tmp/lp_3139ui.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_submit_live.py" >/tmp/lp_submitlive.log 2>&1 && ok "文件提交自动刷新/新提交高亮/上传进度全部通过" || { fail "文件提交实时显示自检未通过，详见 /tmp/lp_submitlive.log"; tail -25 /tmp/lp_submitlive.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_collect_dnd.py" >/tmp/lp_collectdnd.log 2>&1 && ok "学生端文件提交拖拽上传（整窗接收/提示层/文件夹/过滤/去重）全部通过" || { fail "文件拖拽上传自检未通过，详见 /tmp/lp_collectdnd.log"; tail -25 /tmp/lp_collectdnd.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/test_protect_freeze.py" >/tmp/lp_freeze.log 2>&1 && ok "冻结当前状态/快速开机/启动解锁键鼠全部通过" || { fail "冻结与键鼠自检未通过，详见 /tmp/lp_freeze.log"; tail -30 /tmp/lp_freeze.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_dirty_freeze.py" >/tmp/lp_dirtyfreeze.log 2>&1 && ok "秒级冻结/快速还原（inotify 脏集合增量 + 全盘兜底）全部通过" || { fail "秒级冻结/快速还原自检未通过，详见 /tmp/lp_dirtyfreeze.log"; tail -30 /tmp/lp_dirtyfreeze.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_space_exclude.py" >/tmp/lp_spaceex.log 2>&1 && ok "磁盘空间预检/排除虚拟机大目录/清空还原点全部通过" || { fail "磁盘空间预检/排除大目录自检未通过，详见 /tmp/lp_spaceex.log"; tail -30 /tmp/lp_spaceex.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_store_mount.py" >/tmp/lp_storemount.log 2>&1 && ok "只还原系统盘/数据盘不复制不还原/还原点自动放数据盘全部通过" || { fail "只还原系统盘/还原点放数据盘自检未通过，详见 /tmp/lp_storemount.log"; tail -30 /tmp/lp_storemount.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_freeze_restore.py" >/tmp/lp_fr.log 2>&1 && ok "冻结→删桌面→重启恢复全流程/旧还原点自动迁移全部通过" || { fail "冻结→删桌面→重启恢复自检未通过，详见 /tmp/lp_fr.log"; tail -30 /tmp/lp_fr.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_freeze_unit.py" >/tmp/lp_freezeunit.log 2>&1 && ok "冻结关机还原服务（root可写时执行）/冻结永远秒级（后台同步）/冻结开机与未冻结同样快全部通过" || { fail "冻结关机服务配置自检未通过，详见 /tmp/lp_freezeunit.log"; tail -25 /tmp/lp_freezeunit.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_bar_drag.py" >/tmp/lp_bardrag.log 2>&1 && ok "学生端顶部悬浮条左右拖动/位置记忆/点击展开全部通过" || { fail "悬浮条拖动自检未通过，详见 /tmp/lp_bardrag.log"; tail -25 /tmp/lp_bardrag.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_upgrade_refresh.py" >/tmp/lp_upgrade.log 2>&1 && ok "升级后旧悬浮栏自动替换/安装脚本重启服务立即生效全部通过" || { fail "升级刷新自检未通过，详见 /tmp/lp_upgrade.log"; tail -25 /tmp/lp_upgrade.log; exit 1; }
    /usr/bin/python3 "$ROOT/tools/verify_wall_age.py" >/tmp/lp_wallage.log 2>&1 && ok "画面墙时间显示（毫秒时间戳不溢出/不再显示天文数字分钟）全部通过" || { fail "画面墙时间自检未通过，详见 /tmp/lp_wallage.log"; tail -25 /tmp/lp_wallage.log; exit 1; }
  fi
  # 屏幕广播链路要真开一次图形窗口，构建时默认不跑；手动：
  #   LABPROTECT_BROADCAST_TEST=1 ./build.sh verify
  if [ "${LABPROTECT_BROADCAST_TEST:-0}" = "1" ]; then
    if bash "$ROOT/tools/verify_broadcast.sh" >/tmp/lp_bc.log 2>&1; then
      ok "屏幕广播链路 5 项通过（拉起 viewer/自带运行时/停播关闭）"
    else
      fail "屏幕广播链路未通过，详见 /tmp/lp_bc.log"; tail -20 /tmp/lp_bc.log
      exit 1
    fi
  else
    ok "跳过屏幕广播链路（LABPROTECT_BROADCAST_TEST=1 可开启）"
  fi
  if [ "${LABPROTECT_SKIP_E2E:-0}" = "1" ]; then
    ok "跳过端到端（LABPROTECT_SKIP_E2E=1）"
  else
    if bash "$ROOT/tools/verify_local_e2e.sh" >/tmp/lp_e2e.log 2>&1; then
      ok "端到端 4 项通过（管理端启动/坏配置自愈/注册/入库）"
    else
      fail "端到端未通过，详见 /tmp/lp_e2e.log"; tail -20 /tmp/lp_e2e.log
      exit 1
    fi
  fi
  for d in "$CDEB" "$MDEB"; do
    [ -f "$d" ] || continue
    dpkg-deb -I "$d" >/dev/null 2>&1 && ok "包结构完好 $(basename "$d")" || fail "包结构异常 $(basename "$d")"
  done
}

ship_docs() {
  step "资料目录"
  mkdir -p "$DIST/资料"
  # 这两个脚本必须能单独拷到现场机器上跑，不能只躺在 deb 里
  cp -f "$CTREE/usr/bin/labprotect-diag" "$DIST/资料/学生机诊断.sh"
  cp -f "$CTREE/usr/bin/labprotect-openfw" "$DIST/资料/一键放行防火墙.sh"
  cp -f "$ROOT/tools/cleanup_client_on_teacher.sh" "$DIST/资料/教师机_清理客户端残留.sh"
  chmod 755 "$DIST/资料/学生机诊断.sh" "$DIST/资料/一键放行防火墙.sh" \
           "$DIST/资料/教师机_清理客户端残留.sh"
  ok "已刷新 学生机诊断.sh / 一键放行防火墙.sh / 教师机_清理客户端残留.sh"
}

build_windows_client() {
  step "Windows 一体机客户端"
  /usr/bin/python3 "$ROOT/tools/make_windows_client.py" || { fail "Windows 一体机客户端打包失败"; exit 1; }
  ok "Windows 一体机客户端已同步到 dist/Windows一体机客户端（含 zip，版本 $VER，不含冻结/还原功能）"
}

build_run() {
  step "一键安装包"
  local st="$ROOT/.runstage"
  mkdir -p "$st"
  cp -f "$ROOT/installer/install.sh" "$ROOT/installer/install_gui.py" \
        "$ROOT/installer/check-env.py" "$ROOT/installer/一键抓错误.py" "$st/" 2>/dev/null || true
  # 安装向导也要用统一的 labprotect 图标（否则任务栏会显示 python 图标）
  for _s in 64 128 256; do
    _ic="$CTREE/opt/labprotect/assets/icons/labprotect-${_s}.png"
    [ -f "$_ic" ] && cp -f "$_ic" "$st/labprotect-${_s}.png" || true
  done
  cp -f "$CDEB" "$st/labprotect-client_${VER}_${ARCH}.deb"
  cp -f "$MDEB" "$st/labprotect-manager_${VER}_${ARCH}.deb"
  tar -czf "$st/payload.tgz" -C "$st" \
      labprotect-client_"${VER}_${ARCH}".deb \
      labprotect-manager_"${VER}_${ARCH}".deb \
      labprotect-64.png labprotect-128.png labprotect-256.png \
      install.sh install_gui.py check-env.py 一键抓错误.py
  cat "$ROOT/installer/run-header.sh" "$st/payload.tgz" > "$RUN"
  chmod +x "$RUN"
  rm -f "$st/payload.tgz"
  ok "$(basename "$RUN")  $(du -h "$RUN" | awk '{print $1}')"
}

case "${1:-all}" in
  all)     sync_sources; preflight; build_one "$CTREE" "$CDEB"; build_one "$MTREE" "$MDEB"; ship_docs; build_windows_client; build_run; verify ;;
  client)  sync_sources; preflight; build_one "$CTREE" "$CDEB" ;;
  manager) sync_sources; preflight; build_one "$MTREE" "$MDEB" ;;
  verify)  verify ;;
  *)       echo "用法: $0 {all|client|manager|verify}"; exit 2 ;;
esac

step "完成"
echo "  客户端: $CDEB"
echo "  管理端: $MDEB"
