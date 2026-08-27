# SPDX-License-Identifier: Apache-2.0
"""检测后端接缝：完成「拍照 → 检测 → 绝对坐标解算」全链路，输出世界系。

DetectBackend 由 VmDetectAdapter 与 OpenCVDetectBackend 两个真实 adapter 实现。
OpenCV 特有的证据、多色与标定能力由 VisionService 在实现内部使用，不另设单 adapter 的假接缝。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from embodied_agent.vision.models import VisionObject
from robot_protocol.pose import RobotPose


@runtime_checkable
class DetectBackend(Protocol):
    """检测后端接口。实现者负责完成「拍照 → 检测 → 绝对坐标解算」全链路。"""

    async def detect(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        plane: str | None = None,
    ) -> list[VisionObject]:
        """检测指定颜色目标，返回绝对坐标候选（x/y/z 米，angle 度，世界系逆时针正）。

        waypoint: 观察位名（OpenCV 据此取颜色档案；VM 忽略）。
        capture_pose: 拍照位姿（VM 据此相机→基坐标解算；OpenCV 据其做模型位姿修正）。
        plane: 解算平面语义（#590）——None = 逐检测估高（方块类），
            "slot_floor" = 槽底存档平面（无标定概念的后端忽略）。
        """
        ...

    def reload(self) -> None:
        """热更新全局相机模型（标定完成/删除后由 store 订阅调用）。无标定概念的后端空实现。"""
        ...

    def remove(self) -> None:
        """模型整体失效。无标定概念的后端空实现。"""
        ...
