"""检测后端 Protocol 定义。VisionService 通过此接口注入不同检测引擎。"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from embodied_agent.vision.models import VisionObject


@runtime_checkable
class DetectBackend(Protocol):
    """检测后端接口。实现者负责完成「拍照 → 检测 → 世界坐标解算」全链路。"""

    async def detect(self, color: str, waypoint: str) -> list[VisionObject]:
        """检测指定颜色的目标，返回世界坐标系下的候选列表。"""
        ...
