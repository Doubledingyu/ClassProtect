#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.94 自检：干净机器（没装过 WorkBuddy / 没装过 PyQt5）的安装可靠性。

  1. 一键安装包 .run：
     - 不再写死 /usr/bin/python3；没有 python3-pyqt5 时自动改用终端文字菜单安装；
     - 解压失败/载荷标记异常给出明确中文提示（不再把二进制当命令执行）；
     - 提示从 U 盘拷贝后丢了执行权限时用 bash 文件名.run 或勾选允许作为程序执行；
     - 端到端：真实 header + 假载荷，验证 --help、GUI 分支、无 PyQt5 回退菜单分支。
  2. 安装器 UI/脚本：
     - 管理端与学生端互斥，去掉会自相矛盾的「全部安装（推荐）」；同一台机器切换角色可自动替换；
     - install.sh：apt 失败回退 dpkg；自动补装 python3-pyqt5；--menu 文字菜单。
  3. 双击 deb 安装失败（“软件包验证失败，拒绝安装”）的根因修复：
     - 已装学生端客户端时安装管理端（或反过来），安装器按 Conflicts 先卸旧组件时，
       prerm 检测到正在安装的 .deb 流程，放行“换角色”；手动 dpkg -r/apt remove 仍须授权；
     - 旧版残留目录不再 exit 1 挡死安装，自动备份到 /var/backups。
  4. 依赖：客户端不再硬依赖 imagemagick（改为 Recommends）。
"""
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INST = os.path.join(ROOT, "installer")
PRERM_C = os.path.join(ROOT, "build", "client", "DEBIAN", "prerm")
PRERM_M = os.path.join(ROOT, "build", "manager", "DEBIAN", "prerm")
PREINST_C = os.path.join(ROOT, "build", "client", "DEBIAN", "preinst")
PREINST_M = os.path.join(ROOT, "build", "manager", "DEBIAN", "preinst")
CTRL_C = os.path.join(ROOT, "build", "client", "DEBIAN", "control")
CTRL_M = os.path.join(ROOT, "build", "manager", "DEBIAN", "control")

PASS = 0
FAIL = 0


def ok(cond, name, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))
    else:
        FAIL += 1
        print("  [FAIL] %s%s" % (name, ("  " + str(detail)) if detail != "" else ""))


def rd(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def run(cmd, env=None, timeout=20, stdin=b""):
    e = dict(os.environ)
    if env:
        e.update(env)
    try:
        p = subprocess.run(cmd, input=stdin, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout, env=e)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except Exception as exc:
        return -1, "", str(exc)


def write_fake_proc(root, entries):
    """entries: {pid: [argv...]}"""
    os.makedirs(root, exist_ok=True)
    for pid, argv in entries.items():
        d = os.path.join(root, str(pid))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(b"\0".join(a.encode("utf-8") for a in argv) + b"\0")


def mk_root(base, with_auth=False):
    if os.path.isdir(base):
        shutil.rmtree(base, ignore_errors=True)
    for d in ("opt/labprotect", "opt/labshare", "var/.labprotect",
              "var/log/labprotect", "run", "etc/systemd/system",
              "usr/share/applications", "usr/share/icons/hicolor/48x48/apps",
              "var/lib/dpkg"):
        os.makedirs(os.path.join(base, d), exist_ok=True)
    if with_auth:
        with open(os.path.join(base, "run/labprotect-uninstall.auth"), "w") as f:
            f.write("ok %d\n" % int(__import__("time").time()))
        with open(os.path.join(base, "run/labprotect-manager-uninstall.auth"), "w") as f:
            f.write("ok %d\n" % int(__import__("time").time()))
    return base


def main():
    tmp = tempfile.mkdtemp(prefix="lp_ins94_")
    try:
        print("== A. 一键安装包 header 可靠性 ==")
        hdr = rd(os.path.join(INST, "run-header.sh"))
        ok("command -v python3" in hdr and '[ -x /usr/bin/python3 ]' in hdr,
           "不写死 /usr/bin/python3：PATH 里找 python3，兜底 /usr/bin/python3")
        ok("import PyQt5.QtWidgets" in hdr and 'install.sh" --menu' in hdr,
           "没有 python3-pyqt5 的干净机器自动回退终端菜单安装")
        ok('if [ ! -f "$TMP/install.sh" ]' in hdr and "*[!0-9]*" in hdr,
           "解压/载荷异常有明确中文报错（不会把二进制当命令执行）")
        ok("bash 文件名.run" in hdr and "允许作为程序执行" in hdr,
           "header 说明双击被当文本打开时的运行办法（丢失执行权限）")

        # A2. 端到端：真实 header + 假载荷
        fake_payload = os.path.join(tmp, "payload")
        os.makedirs(fake_payload, exist_ok=True)
        with open(os.path.join(fake_payload, "install.sh"), "w", encoding="utf-8") as f:
            f.write('#!/bin/bash\necho "FAKE_INSTALL args=$*"\n')
        real_sh = os.path.join(INST, "install.sh")
        shutil.copyfile(real_sh, os.path.join(fake_payload, "real_install.sh"))
        tgz = os.path.join(tmp, "payload.tgz")
        with tarfile.open(tgz, "w:gz") as tf:
            tf.add(os.path.join(fake_payload, "install.sh"), arcname="install.sh")
        run_path = os.path.join(tmp, "test.run")
        with open(run_path, "wb") as out:
            out.write(open(os.path.join(INST, "run-header.sh"), "rb").read())
            out.write(open(tgz, "rb").read())
        os.chmod(run_path, 0o755)
        rc, out, err = run(["/bin/bash", run_path, "--help"])
        ok(rc == 0 and "FAKE_INSTALL args=--help" in out,
           "真实 header 解压并执行 install.sh（--help 冒烟）", out.strip()[:60])
        if os.path.exists("/bin/dash"):
            rc, out, _e = run(["/bin/dash", run_path, "--help"])
            ok(rc == 0 and "FAKE_INSTALL args=--help" in out,
               "header 兼容 /bin/sh(dash) 执行")

        # A3. 没有 PyQt5：自动走 --menu
        fbin = os.path.join(tmp, "fbin_nopyqt")
        os.makedirs(fbin, exist_ok=True)
        with open(os.path.join(fbin, "python3"), "w") as f:
            f.write("#!/bin/bash\n# 模拟干净机器：没有 python3-pyqt5\nexit 1\n")
        os.chmod(os.path.join(fbin, "python3"), 0o755)
        rc, out, err = run(["/bin/bash", run_path],
                           env={"PATH": fbin + ":" + os.environ.get("PATH", "")})
        ok(rc == 0 and "FAKE_INSTALL args=--menu" in out and "python3-pyqt5" in out,
           "干净机器缺 PyQt5：自动改用终端菜单（install.sh --menu）", out.strip().splitlines()[:2])

        # A4. 有 PyQt5：启动图形安装向导
        fbin2 = os.path.join(tmp, "fbin_pyqt")
        os.makedirs(fbin2, exist_ok=True)
        with open(os.path.join(fbin2, "python3"), "w") as f:
            f.write('#!/bin/bash\nif [ "$1" = "-c" ]; then exit 0; fi\necho "PYGUI $*"\n')
        os.chmod(os.path.join(fbin2, "python3"), 0o755)
        rc, out, err = run(["/bin/bash", run_path],
                           env={"PATH": fbin2 + ":" + os.environ.get("PATH", "")})
        ok(rc == 0 and "PYGUI" in out and "install_gui.py" in out,
           "有 PyQt5：启动图形安装向导 install_gui.py", out.strip()[:80])

        print("== B. 安装器脚本与界面（互斥/自动替换/依赖） ==")
        ins = rd(os.path.join(INST, "install.sh"))
        ok("--menu" in ins and "安装管理端（教师机）" in ins and "安装客户端（学生机）" in ins,
           "install.sh 提供终端文字菜单：管理端 / 客户端 / 环境自检 / 退出")
        ok("全部安装（推荐）" not in ins and "全部安装" not in ins,
           "去掉自相矛盾的「全部安装」（两端互斥不可同机共存）")
        ok("自动替换" in ins and "只能装一端" in ins,
           "使用说明写明一台只能装一端、装另一端自动替换")
        ok("def ensure_pyqt5" not in ins and "ensure_pyqt5()" in ins
           and "apt-get install -y python3-pyqt5" in ins,
           "install.sh 检测并自动补装 python3-pyqt5")
        ok("apt 安装未完成" in ins and "dpkg -i \"$deb\"" in ins,
           "apt 安装失败自动回退 dpkg -i（离线干净机也能装）")
        gui = rd(os.path.join(INST, "install_gui.py"))
        ok("全部安装" not in gui and "同一台机器只能装一端" in gui
           and "会自动替换" in gui,
           "安装向导界面去掉「全部安装」，写明只能装一端且自动替换")
        ok("缺少图形库 python3-pyqt5" in gui and "SystemExit(1)" in gui,
           "图形向导缺 PyQt5 时给出中文提示而非直接崩溃")

        cc = rd(CTRL_C)
        mc = rd(CTRL_M)
        ok("Depends: python3, rsync\n" in cc and "imagemagick" in cc
           and "Depends:" in cc and "imagemagick" not in cc.split("Recommends:")[0],
           "客户端硬依赖只留 python3, rsync（imagemagick 移入 Recommends）")
        ok("Conflicts: labprotect-manager" in cc and "Conflicts: labprotect-client" in mc,
           "管理端/客户端保持包级互斥")

        print("== C. 已装一端时双击安装另一端：自动切换不再被防卸载拦死 ==")
        proc_ok = os.path.join(tmp, "proc_switch")
        write_fake_proc(proc_ok, {
            "1001": ["/usr/bin/kylin-installer",
                     "file:///home/u/Desktop/%E6%9C%BA%E6%88%BF%E8%BF%98%E5%8E%9F%E7%AE%A1%E7%90%86%E7%AB%AF_3.1.94_%E5%8F%8C%E5%87%BB%E5%AE%89%E8%A3%85.deb"],
            "1002": ["/usr/bin/apt-get", "install", "-y", "/tmp/x/labprotect-manager_3.1.94_arm64.deb"],
        })
        proc_remove = os.path.join(tmp, "proc_manual")
        write_fake_proc(proc_remove, {
            "2001": ["/usr/bin/dpkg", "--remove", "labprotect-client"],
            "2002": ["/usr/bin/apt", "remove", "labprotect-client"],
        })

        # 客户端 prerm：有安装器在装 .deb → 放行
        R1 = mk_root(os.path.join(tmp, "r_client_ok"))
        rc, out, err = run(["/bin/bash", PRERM_C, "remove"],
                           env={"LABPROTECT_ROOT": R1, "LABPROTECT_PROC_ROOT": proc_ok})
        ok(rc == 0, "已装客户端时双击安装管理端：客户端 prerm 放行移除（自动换角色）",
           (rc, (err or out).strip()[-80:]))
        # 手动 dpkg -r / apt remove → 仍拒绝
        R2 = mk_root(os.path.join(tmp, "r_client_no"))
        rc, out, err = run(["/bin/bash", PRERM_C, "remove"],
                           env={"LABPROTECT_ROOT": R2, "LABPROTECT_PROC_ROOT": proc_remove})
        ok(rc != 0 and "禁止卸载" in (err + out),
           "手动 dpkg -r / apt remove 客户端仍被拒绝（防卸载保护不变）")
        # 管理端 prerm 同理
        R3 = mk_root(os.path.join(tmp, "r_mgr_ok"))
        rc, out, err = run(["/bin/bash", PRERM_M, "remove"],
                           env={"LABPROTECT_ROOT": R3, "LABPROTECT_PROC_ROOT": proc_ok})
        ok(rc == 0, "已装管理端时双击安装客户端：管理端 prerm 放行移除")
        R4 = mk_root(os.path.join(tmp, "r_mgr_no"))
        rc, out, err = run(["/bin/bash", PRERM_M, "remove"],
                           env={"LABPROTECT_ROOT": R4, "LABPROTECT_PROC_ROOT": proc_remove})
        ok(rc != 0 and "禁止卸载" in (err + out),
           "手动卸载管理端仍须授权（防卸载保护不变）")
        # 有授权标记时照常放行（旧行为不回归）
        R5 = mk_root(os.path.join(tmp, "r_auth"), with_auth=True)
        rc, out, err = run(["/bin/bash", PRERM_C, "remove"],
                           env={"LABPROTECT_ROOT": R5, "LABPROTECT_PROC_ROOT": proc_remove})
        ok(rc == 0, "持有授权标记时客户端照常可卸载（原有授权卸载不回归）")

        print("== D. 旧版残留目录不再挡死双击安装 ==")
        R6 = mk_root(os.path.join(tmp, "r_res_c"))
        os.makedirs(os.path.join(R6, "opt/labprotect-manager"), exist_ok=True)
        with open(os.path.join(R6, "opt/labprotect-manager/manager.py"), "w") as f:
            f.write("# residue\n")
        rc, out, err = run(["/bin/bash", PREINST_C, "install"],
                           env={"LABPROTECT_ROOT": R6})
        moved = os.path.join(R6, "opt/labprotect-manager")
        bkp = []
        bd = os.path.join(R6, "var/backups")
        if os.path.isdir(bd):
            bkp = [d for d in os.listdir(bd) if d.startswith("labprotect-residue-manager-")]
        ok(rc == 0 and not os.path.exists(moved) and len(bkp) == 1
           and os.path.isfile(os.path.join(bd, bkp[0], "labprotect-manager", "manager.py")),
           "客户端安装：残留的管理端目录自动备份到 /var/backups（不 exit 1）",
           (rc, (err or out).strip()[:60]))

        R7 = mk_root(os.path.join(tmp, "r_res_m"))
        os.makedirs(os.path.join(R7, "opt/labprotect"), exist_ok=True)
        with open(os.path.join(R7, "opt/labprotect/agent.py"), "w") as f:
            f.write("# residue\n")
        rc, out, err = run(["/bin/bash", PREINST_M, "install"],
                           env={"LABPROTECT_ROOT": R7})
        moved = os.path.join(R7, "opt/labprotect")
        bkp = []
        bd = os.path.join(R7, "var/backups")
        if os.path.isdir(bd):
            bkp = [d for d in os.listdir(bd) if d.startswith("labprotect-residue-client-")]
        ok(rc == 0 and not os.path.exists(moved) and len(bkp) == 1
           and os.path.isfile(os.path.join(bd, bkp[0], "labprotect", "agent.py")),
           "管理端安装：残留的客户端目录自动备份到 /var/backups（不 exit 1）",
           (rc, (err or out).strip()[:60]))

        print("== E. 最新一键安装包 .run 内容完整 ==")
        dist = os.path.join(ROOT, "dist")
        runs = [os.path.join(dist, x) for x in os.listdir(dist)
                if x.endswith("_一键安装包.run")] if os.path.isdir(dist) else []
        runs.sort(key=lambda p: os.path.getmtime(p))
        if runs:
            raw = open(runs[-1], "rb").read()
            mark = b"__PAYLOAD_BELOW__\n"
            idx = raw.find(mark)
            head = raw[:idx + len(mark)] if idx >= 0 else b""
            ok(idx > 0 and head == open(os.path.join(INST, "run-header.sh"), "rb").read(),
               "最新 .run 的 header 与 installer/run-header.sh 一致", os.path.basename(runs[-1]))
            names = []
            try:
                with tarfile.open(fileobj=io.BytesIO(raw[idx + len(mark):]), mode="r:gz") as tf:
                    names = tf.getnames()
            except Exception as exc:
                names = ["ERR:%s" % exc]
            ok(any(n.endswith("install.sh") for n in names)
               and any(n.endswith("install_gui.py") for n in names)
               and any("labprotect-manager_" in n and n.endswith(".deb") for n in names)
               and any("labprotect-client_" in n and n.endswith(".deb") for n in names),
               "最新 .run 载荷含 install.sh / install_gui.py / 双端 deb",
               len(names))
        else:
            ok(False, "dist 下存在一键安装包 .run")

        print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
        return 0 if FAIL == 0 else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
