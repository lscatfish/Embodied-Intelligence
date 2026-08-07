"""VM 检测适配器：VM 协议检测 + CoordinateTransform 相机→绝对坐标解算。

VmClient 检测返回相机系 mm；本适配器用 CoordinateTransform.camera_to_robot
解算为机器人基坐标（米），输出与 OpenCV 后端同构的绝对坐标 VisionObject。
transform 实例与 RobotService 共享（cli.py 注入同一实例），只承载 N 点标定得到的
相机→吸盘平移；放置六自由度校正在 RobotService 的放置目标出口单独应用。
"""

from __future__ import annotations

from embodied_agent.robot.pose import RobotPose
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.vm_client import VmClient


class VmDetectAdapter:
    """VM 检测后端。忽略 waypoint/layer/purpose（VM 无标定层概念）。"""

    def __init__(self, vm: VmClient, transform: CoordinateTransform):
        self._vm = vm
        self._transform = transform

    async def detect(
        self,
        color: str,
        waypoint: str,
        capture_pose: RobotPose,
        *,
        layer: str | None = None,
        purpose: str | None = None,
    ) -> list[VisionObject]:
        """VM 检测 → 相机系 mm → 绝对坐标米。angle 已是世界系逆时针正（协议层取反）。

        layer/purpose：VM 无标定层概念，一律忽略（issue #159 签名对齐）。
        """
        result = await self._vm.detect_objects(color)
        objects: list[VisionObject] = []
        for obj in result.objects:
            x_m, y_m, z_m = self._transform.camera_to_robot(obj.x, obj.y, capture_pose)
            objects.append(VisionObject(x=x_m, y=y_m, z=z_m, angle=obj.angle, capture_pose=capture_pose))
        return objects

    def reload(self, waypoint: str) -> None:
        """VM 无标定层概念，空实现。"""

    def remove(self, waypoint: str) -> None:
        """VM 无标定层概念，空实现。"""
