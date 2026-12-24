#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (C) 2026 吴丁丁
# SPDX-License-Identifier: GPL-3.0-only
"""客户端自动发现管理端。

学生机装完客户端 deb 后不需要知道管理端 IP、也不需要手动输入密码，
按下面顺序自动找到管理端并取回安装凭据：

  1. 本机 127.0.0.1:8600  —— 管理端与本机同机安装（单机/教师机演示）
  2. UDP 广播 8601        —— 同一网段最快，约 1 秒
  3. HTTP 扫描本网段 /24  —— 广播被交换机或防火墙拦截时兜底

只用标准库（urllib/socket），不依赖 requests，避免装完就报缺包。
"""

import json
import os
import re
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

MAGIC = b"LABPROTECT_DISCOVER"
UDP_PORT = int(os.environ.get("LABPROTECT_DISCOVER_PORT", "8601"))
# 组播地址：239.255.0.0/16 是"本地管理"用途段，不会和 mDNS/IGMP 撞。
# 同时走广播与组播：不少交换机会丢弃 255.255.255.255 的广播，但会转发组播。
MCAST_GROUP = os.environ.get("LABPROTECT_MCAST", "239.255.77.88")
_p = os.environ.get("LABPROTECT_PORT")
HTTP_PORTS = [int(_p)] if _p else [8600]
# 管理端主端口可能被改过（现场遇到过跑在 18799 的情况），而学生机上没有
# 那个环境变量。8601 是管理端固定开的"发现门牌"端口，无论主端口是什么都能问。
if UDP_PORT not in HTTP_PORTS:
    HTTP_PORTS.append(UDP_PORT)
SERVICE = "labprotect-manager"


def _run(cmd):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True,
                              timeout=5).stdout
    except Exception:
        return ""


# 不该参与搜索的网卡：虚拟化、容器、隧道、网桥。
# 不做过滤的话，学生机上只要装了 Docker（172.17.0.1）、虚拟机（192.168.56.1）
# 或者 VPN（tun0），就会去扫那些没有教师端的网段，又慢又容易搜错。
IGNORED_IF_PREFIX = ("lo", "docker", "veth", "virbr", "br-", "vmnet", "vboxnet",
                     "tun", "tap", "wg", "ppp", "sit", "ip6tnl", "dummy", "cni", "flannel")


def _if_is_ignored(name):
    if not name:
        return False
    n = name.lower()
    return any(n.startswith(p) for p in IGNORED_IF_PREFIX)


def local_ipv4():
    """返回本机可用于搜索的 IPv4 接口 [(ip, prefixlen), ...]。

    排除：回环、169.254 链路本地、以及虚拟/容器/隧道网卡（见 IGNORED_IF_PREFIX）。
    """
    out = []
    txt = _run("ip -4 -o addr show 2>/dev/null")
    for line in txt.splitlines():
        m = re.search(r"^\s*\d+:\s+(\S+)\s+.*inet (\d+\.\d+\.\d+\.\d+)/(\d+)", line)
        if not m:
            continue
        ifname, ip, pfx = m.group(1), m.group(2), int(m.group(3))
        if ip.startswith("127.") or ip.startswith("169.254."):
            continue
        if _if_is_ignored(ifname):
            continue
        out.append((ip, pfx))
    return out


def _broadcasts():
    """本网段的定向广播地址（按真实掩码算，/22、/23 也能算对）。

    例：10.10.104.51/22 → 10.10.107.255。旧实现只处理 /24 与 /16，
    在校园网常见的 /22 掩码下算不出广播地址，自动发现会失效。
    """
    import ipaddress
    targets = ["255.255.255.255"]
    for ip, pfx in local_ipv4():
        try:
            net = ipaddress.ip_network("%s/%d" % (ip, pfx), strict=False)
            targets.append(str(net.broadcast_address))
        except Exception:
            continue
    return list(dict.fromkeys(targets))


def _scan_hosts():
    """枚举待扫描的主机地址：只扫本机所在的 /24，避免 /22 下扫 1000 台太慢。"""
    hosts = []
    seen = set()
    for ip, _pfx in local_ipv4():
        base = ".".join(ip.split(".")[:3])
        for i in range(1, 255):
            h = "%s.%d" % (base, i)
            if h not in seen:
                seen.add(h)
                hosts.append(h)
    return hosts


def probe_detail(host, port=8600, timeout=2.0):
    """探测某个地址，返回 (管理端信息 or None, 诊断原因)。

    装客户端时如果搜不到，老师最需要知道"到底是连不上，还是连上了但不是本程序"。
    把原因带出去，比只返回 None 有用得多。
    """
    import socket as _s
    import urllib.request
    # 先做 TCP 握手：能区分"端口没开/被防火墙丢包"和"端口开着但 HTTP 不对"
    sk = _s.socket()
    sk.settimeout(timeout)
    try:
        sk.connect((host, int(port)))
    except _s.timeout:
        return None, "超时（防火墙拦截或该地址没有这台机器）"
    except ConnectionRefusedError:
        return None, "端口未开放（这台机器在线，但 %d 端口没有程序监听）" % int(port)
    except OSError as e:
        return None, "无法连接（%s）" % (e.strerror or e)
    finally:
        try:
            sk.close()
        except Exception:
            pass
    url = "http://%s:%d/api/discover" % (host, port)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return None, "端口是通的，但不是课堂管理系统服务（%s）" % e.__class__.__name__
    if d.get("service") != SERVICE:
        return None, "端口是通的，但对面不是课堂管理端"
    d["server"] = "http://%s:%d" % (d.get("host") or host, int(d.get("port") or port))
    d["via"] = "http:%s" % host
    return d, "ok"


def http_discover(host, port=8600, timeout=2.0):
    """向某个地址的 /api/discover 查询，返回管理端信息或 None。"""
    d, _why = probe_detail(host, port, timeout)
    return d


def _legacy_http_discover(host, port=8600, timeout=2.0):
    import urllib.request
    url = "http://%s:%d/api/discover" % (host, port)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None
    if d.get("service") != SERVICE:
        return None
    d["server"] = "http://%s:%d" % (d.get("host") or host, int(d.get("port") or port))
    d["via"] = "http:%s" % host
    return d


def multicast_discover(timeout=1.6):
    """向组播地址探测管理端。返回列表，元素同 udp_discover。"""
    import socket
    results = []
    seen = set()
    for ip, _pfx in local_ipv4():
        sk = None
        try:
            sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sk.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
            # 指定从哪块网卡发出：多网卡时否则可能从 docker/vpn 出去
            sk.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                          socket.inet_aton(ip))
            sk.settimeout(timeout)
            sk.sendto(b"LABPROTECT_DISCOVER mcast " + ip.encode(),
                      (MCAST_GROUP, UDP_PORT))
            while True:
                try:
                    data, addr = sk.recvfrom(2048)
                except Exception:
                    break
                try:
                    d = json.loads(data.decode("utf-8", "replace"))
                except Exception:
                    continue
                if d.get("service") != SERVICE:
                    continue
                d["server"] = "http://%s:%d" % (d.get("host") or addr[0],
                                                int(d.get("port") or 8600))
                d.setdefault("via", "mcast:%s" % ip)
                if d["server"] not in seen:
                    seen.add(d["server"])
                    results.append(d)
        except Exception:
            continue
        finally:
            if sk is not None:
                try:
                    sk.close()
                except Exception:
                    pass
    return results


def udp_discover(timeout=1.6):
    """发送 UDP 广播并收集应答。"""
    results = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.35)
    except Exception:
        return results
    for target in _broadcasts():
        for _ in range(2):
            try:
                sock.sendto(MAGIC + b" v1", (target, UDP_PORT))
            except Exception:
                pass
    end = time.time() + timeout
    seen = set()
    while time.time() < end:
        try:
            data, addr = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except Exception:
            break
        try:
            d = json.loads(data.decode("utf-8", "replace"))
        except Exception:
            continue
        if d.get("service") != SERVICE:
            continue
        key = (addr[0], d.get("port"))
        if key in seen:
            continue
        seen.add(key)
        d["server"] = "http://%s:%d" % (d.get("host") or addr[0], int(d.get("port") or 8600))
        d["via"] = "udp:%s" % addr[0]
        results.append(d)
    try:
        sock.close()
    except Exception:
        pass
    return results


def scan_discover(timeout=1.0, workers=64, ports=None, progress=None):
    """兜底：并发扫描本网段的端口。

    以前是单轮 timeout=0.35s —— 在真机上太苛刻：机房里交换机忙、WiFi 有延迟，
    一半以上的主机在 0.35 秒内回不来，结果"明明管理端就在同一网段却搜不到"。
    现在改成两轮：先快速筛一遍，没结果再放慢补扫一次没响应的主机。
    """
    hosts = _scan_hosts()
    if not hosts:
        return []
    use_ports = list(ports or HTTP_PORTS)
    found = []
    hit = set()

    def sweep(targets, tmo, wk):
        def probe(h):
            for port in use_ports:
                d, _why = probe_detail(h, port, tmo)
                if d:
                    return d
            return None
        try:
            with ThreadPoolExecutor(max_workers=wk) as ex:
                for h, d in zip(targets, ex.map(probe, targets)):
                    if d:
                        found.append(d)
                        hit.add(h)
                    if progress:
                        try:
                            progress(h, d)
                        except Exception:
                            pass
        except Exception:
            pass

    sweep(hosts, timeout, workers)
    if not found:
        # 第二轮：只补扫第一轮没命中的，超时翻倍、并发降低（减少丢包）
        rest = [h for h in hosts if h not in hit]
        sweep(rest, max(1.6, timeout * 1.8), max(24, workers // 2))
    return found


def discover(quick=True):
    """自动发现管理端，按可用性排序返回候选列表。

    优先级：本机 > UDP 广播 > 网段扫描。
    每个元素包含 server / room_default / secret / auth_hash（后三者可能为空）。
    """
    cands = []
    seen = set()

    def push(d):
        if not d or not d.get("server"):
            return
        s = d["server"]
        if s in seen:
            return
        seen.add(s)
        cands.append(d)

    # 1) 本机（管理端与学生机同一台机器）
    for _port in HTTP_PORTS:
        push(http_discover("127.0.0.1", _port, timeout=0.8))

    # 2) UDP 组播（交换机对广播的限制通常比组播严）
    for d in multicast_discover():
        push(d)

    # 3) UDP 广播
    for d in udp_discover():
        push(d)

    # 4) 网段扫描（只有在还没找到时才做，避免拖慢安装）
    if not cands and quick:
        for d in scan_discover():
            push(d)
    return cands


def pick_local_first(cands):
    """本机管理端优先。"""
    for d in cands:
        if d.get("host", "").startswith("127.") or d["server"].startswith("http://127.0.0.1"):
            return d
    return cands[0] if cands else None


if __name__ == "__main__":
    t0 = time.time()
    cs = discover()
    print("发现 %d 个管理端（耗时 %.1fs）" % (len(cs), time.time() - t0))
    for c in cs:
        print("  %-28s 来源=%-14s 自动接入=%s 已带凭据=%s"
              % (c.get("server"), c.get("via"), c.get("auto"),
                 bool(c.get("secret"))))
    if not cs:
        print("  未找到。请确认管理端已启动，且与本机在同一网络。")
