# SPDX-License-Identifier: Apache-2.0
"""VM TCP 协议策略层：请求构造 + 响应解析。

权威协议说明见 docs/VisionMaster_TCP视觉接口协议.md（V2.0）。
视觉侧后续改协议（如传入机器人位姿、直接返回世界坐标）时，
新增一个 VmProtocol 子类并切换配置 vm_protocol 即可，业务层不动。
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod

from embodied_agent.vision.models import DetectResult, VisionObject

_log = logging.getLogger(__name__)

# (X;Y;ANGLE) 点，三位小数、可为负
_POINT_RE = re.compile(r"\((-?\d+(?:\.\d+)?);(-?\d+(?:\.\d+)?);(-?\d+(?:\.\d+)?)\)")


class VmProtocolError(RuntimeError):
    """VM 返回 ERROR/FAILED 或响应无法解析。"""


class VmProtocol(ABC):
    """VM 协议策略接口：把"发什么、怎么解析"从连接层抽离。"""

    name: str = "base"

    @abstractmethod
    def build_detect(self, color_en: str) -> str:
        """构造颜色检测请求（不含结尾 CRLF）。"""

    @abstractmethod
    def parse_detect(self, raw: str, command: str) -> DetectResult:
        """解析检测响应为 DetectResult（VisionObject 列表 + not_found）。"""

    @abstractmethod
    def build_capture(self, capture_cmd: str) -> str:
        """构造拍照请求（不含结尾 CRLF）。"""

    @abstractmethod
    def parse_capture(self, raw: str) -> None:
        """解析拍照回执。失败抛 VmProtocolError，成功无返回值。"""


class VmProtocolV2(VmProtocol):
    """协议 V2.0：裸颜色命令 + ``BRANCH;COUNT;COLOR;(X;Y;ANGLE)...;`` 单报文多点。

    - 检测请求：``RED``（六种大写颜色之一）
    - 识别到目标：``BRANCH;2;RED;(-47.437;-232.965;-9.174)(-15.530;-51.353;-0.348);``
    - 零结果：``BRANCH;0;RED;;``
    - 非法命令：``ERROR;0;<COMMAND>;`` → 弱匹配（含 ERROR 即）抛 VmProtocolError
    - 拍照回执：弱解析，含 FAILED 抛错，其余（SUCCESS 等）视为成功
    """

    name = "v2"

    def build_detect(self, color_en: str) -> str:
        return color_en.upper()

    def parse_detect(self, raw: str, command: str) -> DetectResult:
        result = DetectResult(command=command)
        line = raw.replace("\r\n", "\n").split("\n")[0].strip()
        # ERROR 弱匹配：视觉侧报文可能带额外字段，只要含 ERROR 即判错
        if "ERROR" in line.upper():
            raise VmProtocolError(f"VM 返回错误: {line}")
        # 点串内部也含分号 (X;Y;ANGLE)，头部字段最多切 3 刀，剩余整体作为点串
        fields = line.split(";", 3)
        if len(fields) < 4:
            raise VmProtocolError(f"VM 响应字段不足: {line}")
        head = fields[0].upper()
        if head != "BRANCH":
            raise VmProtocolError(f"VM 响应无法解析: {line}")
        try:
            count = int(fields[1])
        except ValueError as exc:
            raise VmProtocolError(f"VM 响应 COUNT 非整数: {line}") from exc
        if fields[2].upper() != command.upper():
            _log.warning("VM 颜色回显不一致: 请求 %s, 回显 %s", command, fields[2])
        points = _POINT_RE.findall(fields[3])
        if count > 0 and len(points) != count:
            raise VmProtocolError(f"VM 响应点数与 COUNT 不符: {line}")
        result.objects = [
            # VM 报"图像顺时针为正"；相机朝下无翻转时 = 俯视顺时针 = 负 Rz。
            # 取反使 angle 统一为世界系逆时针正（与 OpenCV transform_angle 一致），可直接作 Rz。
            VisionObject(x=float(x), y=float(y), angle=-float(angle))
            for x, y, angle in points
        ]
        result.not_found = count == 0
        return result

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
