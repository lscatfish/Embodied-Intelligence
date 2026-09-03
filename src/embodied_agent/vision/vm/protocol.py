# SPDX-License-Identifier: Apache-2.0
"""VM TCP 协议策略层：请求构造 + 响应解析（仅采图链路）。

颜色检测协议（裸颜色命令 + BRANCH 点串响应）已随 issue #1333 退役删除，
本层只保留 CAPTURE 拍照回执的构造与弱解析。权威协议说明见
docs/VisionMaster_TCP视觉接口协议.md（V2.0，颜色检测章节仅历史归档）。
视觉侧后续改协议时，新增一个 VmProtocol 子类并切换配置 vm_protocol 即可，
业务层不动。
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class VmProtocolError(RuntimeError):
    """VM 返回 ERROR/FAILED 或响应无法解析。"""


class VmProtocol(ABC):
    """VM 协议策略接口：把"发什么、怎么解析"从连接层抽离。"""

    name: str = "base"

    @abstractmethod
    def build_capture(self, capture_cmd: str) -> str:
        """构造拍照请求（不含结尾 CRLF）。"""

    @abstractmethod
    def parse_capture(self, raw: str) -> None:
        """解析拍照回执。失败抛 VmProtocolError，成功无返回值。"""


class VmProtocolV2(VmProtocol):
    """协议 V2.0 采图链路：``CAPTURE`` 命令 + 弱解析回执。

    - 拍照回执：弱解析，含 FAILED 抛错，其余（SUCCESS 等）视为成功
    - 非法命令：``ERROR;0;<COMMAND>;``（PING 探活依赖该回执，协议 4.3）
    """

    name = "v2"

    def build_capture(self, capture_cmd: str) -> str:
        return capture_cmd

    def parse_capture(self, raw: str) -> None:
        """弱解析拍照回执：FAILED 抛错，其余视为成功（文件名等细节未约定）。"""
        if "FAILED" in raw.upper():
            raise VmProtocolError(f"VM 拍照失败: {raw.strip()}")


_PROTOCOLS: dict[str, type[VmProtocol]] = {
    VmProtocolV2.name: VmProtocolV2,
}


def create_protocol(name: str) -> VmProtocol:
    """按配置名创建协议策略实例。未知名称抛 ValueError。"""
    cls = _PROTOCOLS.get(name)
    if cls is None:
        raise ValueError(f"未知 VM 协议: {name}（可选: {sorted(_PROTOCOLS)}）")
    return cls()
