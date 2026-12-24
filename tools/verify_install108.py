#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""3.1.108 自检：安装可靠性修复（学生端装不上 / 教师端 8600 端口被占用）。

现场（2026-12-18 装 3.1.106 时）：
  1. 学生机安装 3.1.106 失败：dpkg 报“软件包 ... 验证失败，拒绝安装！: 对设备不适当的 ioctl 操作”。
     /var/log/kysec.log 显示麒麟安全中心 pkgsign 授权（auth_type=9）弹窗组件异常：
     syslog `secRiskBox: service init != 0` → `showSecRiskBoxForAuth failed: ret=-3` → result=forbid。
     这是麒麟对未签名 deb 的系统级授权弹窗，不是包损坏；3.1.107 同样存在。
  2. 教师机 3.1.106 装上后提示“通信端口 8600 被占用，管理端无法启动”：
     升级时旧管理端进程仍占用 8600（旧版/相对路径启动的进程 prerm 的 pkill 匹配不到；
     或重复双击启动器同时探测端口都判空闲，第二个启动失败弹框）。3.1.107 同样存在。

3.1.108 修复：
  - 管理端 preinst 在解包前清理正在运行的旧管理端（按 cmdline 路径 + /proc/<pid>/cwd
    双通道识别，兼容相对路径启动），prerm 同步加固并等进程退出；
  - start-manager.sh：端口检测直接读 /proc/net/tcp{,6}（任意监听地址）；
    识别“占用者是不是自己”（cmdline 或 cwd）；加 flock 单实例锁；杀残留后等端口释放；
  - manager.py：启动绑定失败时先探测 /api/health 的 service=labprotect-manager，
    是自己就把旧窗口切到前台并正常退出，不再弹“端口被占用”；
  - installer/install.sh：识别麒麟安全中心“验证失败/拒绝安装”拦截 → 重启
    dbus-com.kylin.secriskbox.system.service 后自动重试一次；仍失败给出安全中心/重启的
    明确中文指引（不再只说“缺少系统依赖”）。
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NO_PROXY", "*")
os.environ.setdefault("no_proxy", "*")
_TMP = tempfile.mkdtemp(prefix="lp_inst108_")
os.environ.setdefault("LABPROTECT_DATA", os.path.join(_TMP, "data"))
os.environ.setdefault("LABPROTECT_PORT", "8619")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MGR = os.path.join(ROOT, "manager")
BUILD_MGR = os.path.join(ROOT, "build", "manager", "opt", "labprotect-manager")
sys.path.insert(0, os.path.join(MGR, "common"))
sys.path.insert(0, MGR)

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


def bash_ok(path):
    p = subprocess.run(["bash", "-n", path], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
    return p.returncode == 0, p.stderr.decode("utf-8", "replace")[:200]


def part_static():
    print("\n[1. 静态检查：脚本补丁齐全且语法正确]")
    preinst = os.path.join(ROOT, "build", "manager", "DEBIAN", "preinst")
    prerm = os.path.join(ROOT, "build", "manager", "DEBIAN", "prerm")
    sm = os.path.join(BUILD_MGR, "start-manager.sh")
    inst = os.path.join(ROOT, "installer", "install.sh")
    for p in (preinst, prerm, sm, inst):
        good, err = bash_ok(p)
        ok(good, "bash -n 语法通过：%s" % os.path.relpath(p, ROOT), err if not good else "")

    pi = open(preinst, encoding="utf-8").read()
    ok("stop_old_manager()" in pi and "\nstop_old_manager\n" in pi,
       "管理端 preinst 解包前调用 stop_old_manager 停旧管理端")
    ok("readlink \"$d/cwd\"" in pi and "labprotect-manager*" in pi,
       "preinst 按 /proc/<pid>/cwd 识别相对路径启动的旧管理端")
    ok("kill -TERM" in pi and "pkill -9 -f \"labprotect-manager/manager.py\"" in pi,
       "preinst 先 TERM 再 KILL 旧管理端进程")

    pr = open(prerm, encoding="utf-8").read()
    ok("readlink \"$d/cwd\"" in pr and "server.py" in pr and "manager.py" in pr,
       "管理端 prerm 同样按 cmdline+cwd 清理旧进程")
    ok("for _i in 1 2 3 4 5 6" in pr and "sleep 0.3" in pr,
       "prerm 等待旧进程退出、端口释放后才结束")

    s = open(sm, encoding="utf-8").read()
    ok("/proc/net/tcp" in s and "p[3] == \"0A\"" in s,
       "start-manager.sh 直接读 /proc/net/tcp{,6} 判断监听端口（任意绑定地址）")
    ok("port_is_ours()" in s and 'cwd.startswith("/opt/labprotect-manager")' in s,
       "启动器能识别“占用端口的是不是管理端自己”（cmdline/cwd）")
    ok("flock -n 9" in s and "LOCKFILE=" in s,
       "启动器加 flock 单实例锁，避免重复双击同时启动两个实例")
    ok('if [ "$OWNER" = "labprotect-manager" ] || port_is_ours; then' in s,
       "端口占用分支：自己占用时走激活/清理流程，不误报“其他程序占用”")
    ok("for _i in 1 2 3 4 5 6; do\n    port_in_use || break\n    sleep 0.5" in s,
       "kill_stale 杀残留后等待 8600 真正释放再启动")
    ok('exec 9>>"$LOCKFILE"' in s and "无法打开单实例锁" in s,
       "单实例锁：锁文件打不开时不再静默退出，继续启动并记日志")
    ok("锁被占用但端口上没有管理端" in s and "本次不重复启动" not in s,
       "锁被占用但端口无管理端时继续启动（修复双击图标无反应）")
    ok("检测到已有管理端在运行但窗口未显示" in s and "kill_stale" in s,
       "已有管理端在跑但窗口切不出来时清理残留并重新启动")

    mg = open(os.path.join(MGR, "manager.py"), encoding="utf-8").read()
    ok("def _existing_manager_running" in mg and "def _activate_existing_manager" in mg,
       "manager.py 提供“已有管理端在运行”探测与窗口激活")
    seg = mg[mg.index("except OSError as e:"):mg.index("except OSError as e:") + 900]
    ok("_existing_manager_running(SERVER_PORT)" in seg
       and "_activate_existing_manager()" in seg,
       "manager.py 绑定端口失败时先判断是不是管理端自己：是则激活旧窗口并正常退出")
    ok('d.get("service") == "labprotect-manager"' in mg,
       "通过 /api/health 的 service 字段确认是管理端自己（不误判其他程序）")

    ins = open(inst, encoding="utf-8").read()
    ok("验证失败|verification failed|拒绝安装|refuse to install" in ins,
       "一键安装器能识别麒麟安全中心“验证失败/拒绝安装”拦截")
    ok("systemctl restart dbus-com.kylin.secriskbox.system.service" in ins,
       "安装器检测到拦截后自动重启 secRiskBox 授权弹窗服务并重试一次")
    ok("应用保护" in ins and "临时关闭" in ins and "应用来源检查" in ins,
       "仍失败时给出安全中心/重启的中文处理指引")
    ok("ensure_secriskbox_session()" in ins and "session_display_vars()" in ins,
       "安装器新增 secRiskBox 会话端弹窗进程检查/拉起（sys+session 双服务模型）")
    ok("secRiskBox --session" in ins and "注销重新登录" in ins,
       "失败指引含“拉起 secRiskBox --session / 注销重新登录”的正确恢复办法")


def part_existing_manager():
    print("\n[2. 真实服务：已有管理端在跑时重复启动不再弹“端口被占用”]")
    workdir = tempfile.mkdtemp(prefix="lp_inst108_srv_")
    port = 18664
    srv = None
    try:
        shutil.copy(os.path.join(MGR, "server.py"), os.path.join(workdir, "server.py"))
        shutil.copytree(os.path.join(MGR, "common"), os.path.join(workdir, "common"))
        data = os.path.join(workdir, "data")
        os.makedirs(data, exist_ok=True)
        env = dict(os.environ, LABPROTECT_DATA=data, LABPROTECT_PORT=str(port),
                   NO_PROXY="*", no_proxy="*", QT_QPA_PLATFORM="offscreen")
        log = open(os.path.join(workdir, "srv.log"), "w")
        srv = subprocess.Popen(["/usr/bin/python3", os.path.join(workdir, "server.py")],
                               env=env, stdout=log, stderr=subprocess.STDOUT)
        up = False
        for _ in range(40):
            try:
                with urllib.request.urlopen("http://127.0.0.1:%d/api/health" % port,
                                            timeout=1) as r:
                    d = json.loads(r.read().decode("utf-8"))
                    if d.get("service") == "labprotect-manager":
                        up = True
                        break
            except Exception:
                time.sleep(0.25)
        ok(up, "测试用管理服务已在 %d 端口运行" % port)

        import manager as m
        ok(m._existing_manager_running(port) is True,
           "_existing_manager_running 能识别端口上已有管理端")
        ok(m._existing_manager_running(18665) is False,
           "端口上没有管理端时返回 False（空端口）")

        # 起一个假 HTTP 服务（不是管理端），确认不会被误判为“管理端自己"
        class _OtherSrv(object):
            def __init__(self):
                self.s = socket.socket()
                self.s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                self.s.bind(("127.0.0.1", 18666))
                self.s.listen(5)
            def serve(self):
                while True:
                    try:
                        c, _ = self.s.accept()
                        c.recv(2048)
                        body = b'{"ok": true, "service": "something-else"}'
                        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                  b"Content-Length: " + str(len(body)).encode() +
                                  b"\r\nConnection: close\r\n\r\n" + body)
                        c.close()
                    except Exception:
                        break
        other = _OtherSrv()
        th = threading.Thread(target=other.serve, daemon=True)
        th.start()
        time.sleep(0.15)
        ok(m._existing_manager_running(18666) is False,
           "其他程序占用端口时不会被误判为管理端（仍按原流程报占用）")
        other.s.close()

        # 真正再启动一个 manager.py 进程（指向同一端口）：
        # 应快速正常退出（退出码 0）且输出“已有管理端实例在运行”，不弹致命错误框。
        env2 = dict(os.environ, LABPROTECT_DATA=os.path.join(workdir, "data2"),
                    LABPROTECT_PORT=str(port), NO_PROXY="*", no_proxy="*",
                    QT_QPA_PLATFORM="offscreen")
        os.makedirs(env2["LABPROTECT_DATA"], exist_ok=True)
        t0 = time.time()
        p = subprocess.run(["/usr/bin/python3", os.path.join(BUILD_MGR, "manager.py")],
                           env=env2, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=25)
        dt = time.time() - t0
        out = (p.stdout or b"").decode("utf-8", "replace")
        ok(p.returncode == 0, "重复启动管理端退出码 0（不是致命错误退出）",
           "rc=%s %.1fs" % (p.returncode, dt))
        ok("已有管理端实例在运行" in out,
           "重复启动时提示已有实例并尝试激活旧窗口，不再弹“端口被占用”", out.strip()[-120:])
        ok("通信端口" not in out and "被占用，管理端无法启动" not in out,
           "没有出现“通信端口 8600 被占用，管理端无法启动”的报错")
        ok(dt < 15, "重复启动很快返回（不会卡在端口占用提示）", "%.1fs" % dt)
    finally:
        if srv is not None:
            try:
                srv.terminate()
                srv.wait(timeout=3)
            except Exception:
                srv.kill()
        shutil.rmtree(workdir, ignore_errors=True)


def part_installer():
    print("\n[3. 一键安装器：麒麟安全中心拦截识别 / 拉起 secRiskBox 会话端 / 重试（假命令端到端）]")
    tmp = tempfile.mkdtemp(prefix="lp_inst108_inst_")
    try:
        shutil.copy(os.path.join(ROOT, "installer", "install.sh"),
                    os.path.join(tmp, "install.sh"))
        open(os.path.join(tmp, "labprotect-client_9.9.9_arm64.deb"), "wb").write(b"x")

        # 假的图形登录会话目录：<rundir>/1000/bus（Unix socket）
        ruser = os.path.join(tmp, "runuser", "1000")
        os.makedirs(ruser)
        _sk = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        _sk.bind(os.path.join(ruser, "bus"))
        _sk.listen(1)

        # 假的 /usr/bin/secRiskBox（只要可执行即可，真正调用由 runuser 假命令记录）
        fake_sec = os.path.join(tmp, "secRiskBox")
        open(fake_sec, "w").write("#!/bin/sh\nexit 0\n")
        os.chmod(fake_sec, 0o755)

        fakebin = os.path.join(tmp, "bin")
        os.makedirs(fakebin, exist_ok=True)
        open(os.path.join(fakebin, "id"), "w").write(
            "#!/bin/sh\ncase \"$1\" in -u) echo 0 ;; -un) echo root ;; *) echo 0 ;; esac\n")
        open(os.path.join(fakebin, "systemctl"), "w").write(
            "#!/bin/sh\necho \"systemctl $@\" >> \"$FAKE_LOG\"\nexit 0\n")
        # 假 pgrep：默认“没有 secRiskBox --session 在跑”（退出 1）；FAKE_SESSION_ALIVE=1 时返回一个 pid
        open(os.path.join(fakebin, "pgrep"), "w").write(
            "#!/bin/sh\necho \"pgrep $@\" >> \"$FAKE_LOG\"\n"
            "if [ \"$FAKE_SESSION_ALIVE\" = 1 ]; then echo 1234; exit 0; fi\nexit 1\n")
        # 假 runuser：记录调用（真正的 secRiskBox 由 setsid 后台执行假脚本，不影响系统）
        open(os.path.join(fakebin, "runuser"), "w").write(
            "#!/bin/sh\necho \"runuser $@\" >> \"$FAKE_LOG\"\nexit 0\n")
        # 假 apt-get：第 1 次按麒麟安全中心拦截失败；retry 模式第 2 次成功，fail 模式一直失败
        open(os.path.join(fakebin, "apt-get"), "w").write(
            "#!/bin/sh\n"
            "echo \"apt-get $@\" >> \"$FAKE_LOG\"\n"
            "n=$(cat \"$FAKE_COUNT\" 2>/dev/null || echo 0)\n"
            "n=$((n + 1)); echo \"$n\" > \"$FAKE_COUNT\"\n"
            "if [ \"$FAKE_MODE\" = fail ] || [ \"$n\" = 1 ]; then\n"
            "  echo \"dpkg: 处理归档 /tmp/x/labprotect-client_9.9.9_arm64.deb (--unpack)时出错：\" >&2\n"
            "  echo \" 软件包 /tmp/x/labprotect-client_9.9.9_arm64.deb验证失败，拒绝安装！: 对设备不适当的 ioctl 操作\" >&2\n"
            "  exit 1\n"
            "fi\n"
            "echo \"正在设置 labprotect-client (9.9.9) ...\"\n"
            "exit 0\n")
        for n in ("id", "systemctl", "apt-get", "pgrep", "runuser"):
            os.chmod(os.path.join(fakebin, n), 0o755)

        def run_case(mode, alive="0"):
            for f in ("count", "log"):
                try:
                    os.unlink(os.path.join(tmp, f))
                except Exception:
                    pass
            env = dict(os.environ)
            env["PATH"] = fakebin + ":/usr/bin:/bin"
            env["FAKE_LOG"] = os.path.join(tmp, "log")
            env["FAKE_COUNT"] = os.path.join(tmp, "count")
            env["FAKE_MODE"] = mode
            env["FAKE_SESSION_ALIVE"] = alive
            env["LABPROTECT_RUN_USER_DIR"] = os.path.join(tmp, "runuser")
            env["LABPROTECT_SECRISKBOX"] = fake_sec
            p = subprocess.run(["bash", os.path.join(tmp, "install.sh"), "client"],
                               env=env, cwd=tmp, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=40)
            out = (p.stdout or b"").decode("utf-8", "replace")
            log = ""
            try:
                log = open(os.path.join(tmp, "log"), encoding="utf-8").read()
            except Exception:
                pass
            return p.returncode, out, log

        # ① 会话端进程不在（本次现场的情况）：拉起 secRiskBox --session → 重启 system 服务 → 重试成功
        rc, out, log = run_case("retry")
        ok(rc == 0, "安全中心弹窗异常：自动拉起 secRiskBox 会话端 + 重启服务后第二次安装成功", "rc=%s" % rc)
        ok("验证失败，拒绝安装" in out and "尝试修复授权弹窗后重试" in out,
           "安装器识别出“软件包验证失败，拒绝安装”并说明在修复重试")
        ok("检测到安全中心授权弹窗进程（secRiskBox --session）没有运行" in out,
           "安装器指出根因：会话端 secRiskBox --session 没在运行")
        runuser_lines = [l for l in log.splitlines() if l.startswith("runuser ")]
        ok(len(runuser_lines) == 1 and "-u " in runuser_lines[0]
           and "--session" in runuser_lines[0] and "DISPLAY=" in runuser_lines[0]
           and "XDG_RUNTIME_DIR=" in runuser_lines[0] and "DBUS_SESSION_BUS_ADDRESS=" in runuser_lines[0],
           "确实以桌面用户身份带显示/会话总线环境拉起 /usr/bin/secRiskBox --session",
           runuser_lines[0][:160] if runuser_lines else "(无)")
        ok(log.count("systemctl restart dbus-com.kylin.secriskbox.system.service") == 1,
           "拉起会话端后还重启了 system 服务让两者重新握手",
           log.count("systemctl restart dbus-com.kylin.secriskbox.system.service"))
        ok(log.count("apt-get install -y") == 2,
           "重试一次 apt-get 安装（共 2 次）", log.count("apt-get install -y"))
        ok("安装完成" in out, "重试成功后正常输出安装完成")

        # ② 会话端进程还活着：不重复拉起，仍重启系统服务并重试
        rc1, out1, log1 = run_case("retry", alive="1")
        ok(rc1 == 0 and "runuser " not in log1,
           "会话端 secRiskBox --session 已存在时不重复拉起", "rc=%s" % rc1)
        ok("apt-get install -y" in log1 and log1.count("apt-get install -y") == 2,
           "会话端正常时同样会重试安装并成功")

        # ③ 一直失败：不假装成功，给出包含正确恢复办法的中文指引
        rc2, out2, log2 = run_case("fail")
        ok(rc2 == 1, "安全中心一直异常时安装失败并返回非 0（不会假装成功）", "rc=%s" % rc2)
        ok("应用保护" in out2 and "应用来源检查" in out2 and "重启电脑" in out2,
           "仍失败时给出安全中心关闭“应用来源检查”/重启的中文指引")
        ok("nohup /usr/bin/secRiskBox --session" in out2 and "注销重新登录" in out2,
           "仍失败时给出“拉起 secRiskBox --session / 注销重新登录”的指引")
        ok("验证失败" in out2 or "apt-get install -y" in out2,
           "失败时把 dpkg 原始错误也输出给用户，便于排查")
        try:
            _sk.close()
        except Exception:
            pass
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

def main():
    part_static()
    part_existing_manager()
    part_installer()
    print("\n结果：通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    rc = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(rc)
