"""VM 检测适配器：VM 协议检测 + 相机→绝对坐标解算。

VmClient 检测返回相机系 mm；本适配器按「拍照位姿 + VM 偏移(mm→m) +
N 点标定的相机→吸盘平移」直接解算为机器人基坐标（米），Z 取固定工作高度，
输出与 OpenCV 后端同构的绝对坐标 VisionObject（issue #424：三行算术内联，
transform 包退役）；放置六自由度校正在 RobotService 的放置目标出口单独应用。
"""

from __future__ import annotations

from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.vm_client import VmClient


class VmDetectAdapter:
    """VM 检测后端。忽略 waypoint/layer/purpose（VM 无标定层概念）。"""

    def __init__(self, vm: VmClient, config: AppConfig):
        self._vm = vm
        self._config = config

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

        解算：吸盘目标 = 拍照位姿 XY + VM 偏移(mm→m) + 相机→吸盘平移；Z = 工作高度。
        layer/purpose：VM 无标定层概念，一律忽略（issue #159 签名对齐）。
        """
        result = await self._vm.detect_objects(color)
        objects: list[VisionObject] = []
        for obj in result.objects:
            x_m = capture_pose.x + obj.x / 1000.0 + self._config.camera_to_suction_dx
            y_m = capture_pose.y + obj.y / 1000.0 + self._config.camera_to_suction_dy
            objects.append(
                VisionObject(x=x_m, y=y_m, z=self._config.work_z, angle=obj.angle, capture_pose=capture_pose)
            )
        return objects

    def reload(self, waypoint: str) -> None:
        """VM 无标定层概念，空实现。"""

    def remove(self, waypoint: str) -> None:
        """VM 无标定层概念，空实现。"""
