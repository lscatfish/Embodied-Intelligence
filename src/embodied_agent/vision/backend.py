"""检测后端 Protocol 定义。VisionService 通过此接口注入不同检测引擎。"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from embodied_agent.vision.models import VisionObject


@runtime_checkable
class DetectBackend(Protocol):
    """检测后端接口。实现者负责完成「拍照 → 检测 → 世界坐标解算」全链路。"""

    async def detect(self, color: str, waypoint: str, *, layer: str | None = None) -> list[VisionObject]:
        """检测指定颜色的目标，返回世界坐标系下的候选列表。

        layer: 标定层名；None 时用该观察位的默认层（无标定概念的后端忽略此参数）。
        """
        ...

    def reload(self, waypoint: str) -> None:
        """热更新指定观察位的标定（九点标定完成/删层/切默认后调用）。无标定概念的后端空实现。"""
        ...

    def remove(self, waypoint: str) -> None:
        """移除指定观察位的标定。无标定概念的后端空实现。"""
        ...
