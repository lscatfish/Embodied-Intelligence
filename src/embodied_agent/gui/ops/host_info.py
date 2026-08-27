# SPDX-License-Identifier: Apache-2.0
"""本机网络接口与 IP 发现。

遵循 AGENTS.md「所有网络服务都要对标交换机」规则：
- 优先返回有线以太网接口 IP；
- 其次无线；
- 过滤回环、链路本地、虚拟/VPN 接口。
"""

from __future__ import annotations

import psutil


def _interface_kind(name: str) -> str:
    """根据接口名猜测类型。"""
    lower = name.lower()
    if "loopback" in lower or lower == "lo":
        return "loopback"
    if any(
        x in lower
        for x in [
            "vpn",
            "virtual",
            "vethernet",
            "tap",
            "tun",
            "meta",
            "hamachi",
            "zerotier",
            "docker",
            "vmware",
            "hyper-v",
        ]
    ):
        return "virtual"
    if "wlan" in lower or "wi-fi" in lower or "wifi" in lower or lower.startswith("wlan"):
        return "wireless"
    if "ethernet" in lower or "以太网" in name or lower.startswith("eth"):
        return "wired"
    return "other"


def _kind_priority(kind: str) -> int:
    return {"wired": 0, "wireless": 1, "other": 2, "virtual": 3}.get(kind, 2)


def _is_discardable_ip(ip: str) -> bool:
    """丢弃回环和链路本地地址。"""
    return ip.startswith("127.") or ip.startswith("169.254.")


def get_host_ips() -> list[dict[str, str | int]]:
    """返回本机候选 IPv4 列表，按「对标交换机」规则排序。

    每个元素：{"name": 接口名, "kind": "wired|wireless|other|virtual",
              "ip": "x.x.x.x", "netmask": "x.x.x.x", "priority": int}
    """
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()
    candidates: list[dict[str, str | int]] = []
    seen: set[str] = set()

    for name, stat in stats.items():
        if not stat.isup:
            continue
        kind = _interface_kind(name)
        if kind == "loopback":
            continue
        for addr in addrs.get(name, []):
            if addr.family != 2:  # AF_INET
                continue
            ip = addr.address
            if _is_discardable_ip(ip):
                continue
            key = f"{name}/{ip}"
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                {
                    "name": name,
                    "kind": kind,
                    "ip": ip,
                    "netmask": addr.netmask or "",
                    "priority": _kind_priority(kind),
                }
            )

    candidates.sort(key=lambda x: (x["priority"], x["name"]))
    return candidates


def get_switch_ip() -> str | None:
    """返回优先级最高的有线/交换机 IP，没有则返回第一个可用 IP。"""
    candidates = get_host_ips()
    return candidates[0]["ip"] if candidates else None
