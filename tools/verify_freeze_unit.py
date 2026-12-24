#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""冻结/还原"关机时才还原"的安装配置自检（不依赖真实 systemd/root）：

  背景：3.1.72 曾把还原脚本装到 /usr/lib/systemd/system-shutdown/，但 systemd
  执行那里时根分区已只读/卸载，rsync 写不进去、跳过标记也写不上，导致冻结后
  开机仍然每次整盘还原（很慢）。3.1.73 改为 labprotect-freeze.service：
  开机 ExecStart=/bin/true（零开销），关机时被 Conflicts=shutdown.target 停止，
  在 root 仍可写时执行 ExecStop 还原并写标记，下次开机跳过整盘还原。

本脚本检查 postinst / postrm 里的安装配置满足上述要求，以及 protect.py 的
开机路径在"有跳过标记"时确实不做 rsync（冻结开机速度 = 未冻结开机速度）。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POSTINST = os.path.join(ROOT, "build", "client", "DEBIAN", "postinst")
POSTRM = os.path.join(ROOT, "build", "client", "DEBIAN", "postrm")
PROTECT = os.path.join(ROOT, "build", "client", "opt", "labprotect", "protect.py")
PRERM = os.path.join(ROOT, "build", "client", "DEBIAN", "prerm")
SRV = os.path.join(ROOT, "manager", "server.py")
MGR = os.path.join(ROOT, "manager", "manager.py")

PASS = 0
FAIL = 0


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail else ""))


def main():
    s_post = open(POSTINST, encoding="utf-8").read()
    s_rm = open(POSTRM, encoding="utf-8").read()
    s_pre = open(PRERM, encoding="utf-8").read()
    s_prot = open(PROTECT, encoding="utf-8").read()
    s_srv = open(SRV, encoding="utf-8").read()
    s_mgr = open(MGR, encoding="utf-8").read()

    print("== 关机还原服务单元（在 root 仍可写时执行） ==")
    m = re.search(r"cat > /etc/systemd/system/labprotect-freeze\.service <<'?FZEOF'?\n(.*?)\nFZEOF",
                  s_post, re.S)
    unit = m.group(1) if m else ""
    ok(bool(unit), "postinst 生成 /etc/systemd/system/labprotect-freeze.service", len(unit))
    need = {
        "DefaultDependencies=no": "不套默认依赖（才能挂在 shutdown.target 上）",
        "After=local-fs.target": "文件系统已挂载后再启动/停止",
        "Before=shutdown.target": "在 shutdown.target 之前停止（root 仍未只读）",
        "Conflicts=shutdown.target": "被 shutdown.target 触发停止（触发 ExecStop）",
        "Type=oneshot": "一次性任务",
        "RemainAfterExit=yes": "开机后保持 active，关机才会调用 ExecStop",
        "ExecStart=/bin/true": "开机启动动作零耗时（不拖慢开机）",
        "ExecStop=/opt/labprotect/labprotect-py /opt/labprotect/__shutdown.py":
            "关机时执行还原脚本",
        "TimeoutStopSec=1800": "还原可能几分钟，关机等待上限 30 分钟",
        "WantedBy=sysinit.target": "开机时被拉起为 active",
    }
    for key, why in need.items():
        ok(key in unit, "单元包含 %s（%s）" % (key, why))

    print("== 旧钩子清理与启用 ==")
    ok("cat > /usr/lib/systemd/system-shutdown/" not in s_post,
       "不再往 /usr/lib/systemd/system-shutdown/ 写还原钩子（那时根分区已只读）")
    ok(re.search(r"rm -f /usr/lib/systemd/system-shutdown/labprotect-restore", s_post)
       is not None, "postinst 会清掉 3.1.72 装过的旧关机钩子")
    ok("systemctl enable labprotect-freeze.service" in s_post,
       "postinst 启用 labprotect-freeze.service")

    print("== 关机脚本内容 ==")
    m = re.search(r"cat > /opt/labprotect/__shutdown\.py <<'?SHUTEOF'?\n(.*?)\nSHUTEOF",
                  s_post, re.S)
    sh = m.group(1) if m else ""
    ok("shutdown_restore" in sh and "from protect import" in sh,
       "postinst 生成 __shutdown.py 并调用 protect.shutdown_restore()")

    print("== 卸载清理 ==")
    ok("sctl disable labprotect-freeze" in s_rm,
       "postrm 停用 labprotect-freeze")
    ok("labprotect-freeze.service" in s_rm and "__shutdown.py" in s_rm,
       "postrm 删除服务单元与 __shutdown.py")
    ok("sctl stop labprotect-freeze" not in s_rm,
       "卸载时不触发 ExecStop（避免 dpkg 卸载过程中又做整盘还原）")
    ok("/usr/lib/systemd/system-shutdown/labprotect-restore" in s_rm,
       "postrm 仍清理旧关机钩子")

    print("== 开机路径不做无谓整盘还原（冻结开机速度 = 未冻结） ==")
    boot_fn = s_prot[s_prot.index("def boot_restore():"):s_prot.index("def shutdown_restore():")]
    ok("if not st.get(\"frozen\"):" in boot_fn and "_consume_skip_marker()" in boot_fn,
       "未冻结开机：直接跳过")
    ok("if _skip_marker_exists():" in boot_fn
       and boot_fn.index("_skip_marker_exists()") < boot_fn.index("_do_rsync_back"),
       "有跳过标记时先于 rsync 判断，冻结后正常开机不触发 rsync")
    ok("_do_rsync_back" in boot_fn and boot_fn.index("_skip_marker_exists()") < boot_fn.index("_do_rsync_back"),
       "只有异常断电（无标记）时才在开机兜底还原一次")

    print("== 3.1.77 秒级冻结：脏文件追踪守护与后台初始还原点 ==")
    ok("cat > /etc/systemd/system/labprotect-dirty.service" in s_post
       and "dirtywatch.py" in s_post, "postinst 安装 dirtywatch 守护服务")
    m = re.search(r"cat > /etc/systemd/system/labprotect-dirty\.service <<'DWEOF'\n(.*?)\nDWEOF",
                  s_post, re.S)
    dw = m.group(1) if m else ""
    ok("Restart=on-failure" in dw, "守护被正常停止（SIGTERM 退出 0）不重启，异常退出才重启")
    ok("After=local-fs.target labprotect-boot.service" in dw,
       "守护在开机兜底还原（boot）之后启动，避免还原事件污染脏集合")
    ok("cat > /etc/systemd/system/labprotect-initbase.service" in s_post
       and "__initbase.py" in s_post, "postinst 安装后台初始还原点服务")
    ok("IOSchedulingClass=idle" in s_post and "Nice=19" in s_post,
       "后台整机复制用最低优先级（不挡老师使用）")
    ok("fs.inotify.max_user_watches" in s_post and "/etc/sysctl.d/99-labprotect-inotify.conf" in s_post,
       "postinst 调大 inotify 监听上限（防止事件/监听不足）")
    ok("systemctl enable labprotect-dirty.service" in s_post, "postinst 启用 dirtywatch 开机启动")
    ok("systemctl restart labprotect-dirty.service" in s_post,
       "升级/安装后立即用新代码重启守护")
    ok("sctl stop labprotect-dirty" in s_pre and "labprotect-dirty.service" in s_pre,
       "prerm 停止并删除 dirtywatch 服务")
    ok("labprotect-dirty.service" in s_rm and "labprotect-initbase.service" in s_rm
       and "__initbase.py" in s_rm, "postrm 清理 dirtywatch/initbase 服务与脚本")
    ok("/etc/sysctl.d/99-labprotect-inotify.conf" in s_rm, "postrm 清理 sysctl 配置文件")
    ok("dirtywatch.py" in os.listdir(os.path.join(ROOT, "build", "client", "opt", "labprotect")),
       "客户端目录包含 dirtywatch.py")

    print("== 3.1.79 冻结永远秒级：脏集合不可信时也走后台同步 ==")
    ok("from protect import baseline_job_worker" in s_post,
       "__initbase.py 调统一后台任务入口 baseline_job_worker（建点/冻结后台同步）")
    ok("def pending_merge_worker" in s_prot and "def baseline_job_worker" in s_prot
       and "pending_merge" in s_prot, "protect.py 支持冻结后台同步（pending_merge）")
    shutdown_fn = s_prot[s_prot.index("def shutdown_restore():"):s_prot.index("def restore_now(")]
    ok("pending_merge" in shutdown_fn and "跳过本次还原" in shutdown_fn,
       "后台同步未完成时关机跳过还原（不把冻结时刻还原丢）")
    setf_fn = s_prot[s_prot.index("def set_frozen(on: bool):"):]
    ok("pending_merge" in setf_fn and "ensure_initial_baseline_async(force=True)" in setf_fn,
       "set_frozen 在脏集合不可信时不等待全盘 rsync，转后台同步并立即返回")

    print("== 3.1.80 磁盘空间保护与排除大目录（虚拟机磁盘不复制进还原点） ==")
    ok("LABPROTECT_EXCLUDE_FILE" in s_prot and "/etc/labprotect.exclude" in s_prot
       and "def current_excludes" in s_prot,
       "支持 /etc/labprotect.exclude 与 conf exclude 额外排除目录（动态生效）")
    ok("def _check_space_for_sync" in s_prot and "def estimate_transfer" in s_prot
       and "SPACE_ERR_MARK" in s_prot,
       "写入还原点前用 rsync dry-run 预估空间，不够直接报“磁盘空间不足”")
    ok("def reset_baselines" in s_prot and "/etc/labprotect.exclude" in s_post,
       "protect 提供清空还原点；postinst 生成排除目录示例文件")
    ok(os.path.exists(os.path.join(ROOT, "build", "client", "usr", "bin",
                                   "labprotect-reset-baseline")),
       "提供 labprotect-reset-baseline 命令（学生机本地清空还原点释放空间）")
    ok("reset_baseline" in s_srv and "reset_baseline" in s_mgr and "reset_baseline" in s_mgr,
       "管理端支持远程“清空还原点”（危险操作，需密码确认）")

    print("== 3.1.81 只还原系统盘 + 还原点放数据盘（系统盘占用不翻倍） ==")
    ok("def other_mounts" in s_prot and "def prepare_baselines_store" in s_prot
       and "def _protect_all_mounts" in s_prot,
       "默认只保护系统盘（排除数据盘挂载点）；还原点目录自动放数据盘")
    ok("SYSTEM_MOUNT_PREFIXES" in s_prot and '"/boot"' in s_prot,
       "独立挂载的 /boot 仍照常保护；protect_all_mounts 可恢复旧行为")

    print("== 3.1.82 桌面也能还原（/home 保护）+ 旧还原点自动迁移 ==")
    ok('"/home"' in s_prot and "BASELINE_SCOPE" in s_prot and "def _active_scope_ok" in s_prot,
       "/home（桌面/文档）纳入保护；还原点带范围标记 sys+home")
    ok("def ensure_scope_upgrade_async" in s_prot and "def _purge_excluded_from_base" in s_prot,
       "旧版还原点自动后台迁移（补 /home、清 /data 旧副本释放空间）")
    ok("--exclude=/home" in s_prot, "旧范围还原点全盘还原时临时排除 /home（不误删用户数据）")
    ok('for _d in ("/home", "/root", "/etc")' in s_prot,
       "首次建还原点先备份 /home /root /etc，再补系统盘")
    ok("DefaultDependencies=no" in s_post and "Before=multi-user.target graphical.target" in s_post,
       "后台建还原点服务开机尽早启动（进桌面前先备份 /home）")

    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
