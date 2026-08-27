# SPDX-License-Identifier: Apache-2.0
"""视觉检测结果数据类（面向对象：物体携带绝对坐标与抓取/放置目标解算）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from embodied_agent.robot.placement.math import PickTarget
from robot_protocol.pose import RobotPose


@dataclass
class VisionObject:
    """视觉检测到的物体（绝对坐标系，机器人基坐标系，米；角度：世界系逆时针正 = Rz 约定，度）。

    两检测后端（VM / OpenCV）在适配器内完成"拍照 → 检测 → 绝对坐标解算"，
    输出同构的绝对坐标 VisionObject：
    - VM 后端：协议解析得相机系 mm，适配器按拍照位姿 + 偏移(mm→m) + 相机→吸盘平移解算为基坐标米；
      角度在协议层已取反为世界系逆时针正。
    - OpenCV 后端：homography 得世界系 mm，适配器转米；transform_angle 输出世界系逆时针
      规范角（正方形 mod 90° 折叠到 [-45°,45°)，issue #261：消灭 w/h 交换跳变）。

    capture_pose：拍照那一刻的机器人位姿（检测时由 VisionService 记录），
    供抓取/放置位姿合成提供 Rx/Ry 姿态基准（放置时 Rz 亦取其 rz）。
    见 docs/design/coordinate-system.md。
    """

    x: float  # 绝对坐标 x（米）
    y: float  # 绝对坐标 y（米）
    z: float = 0.0  # 目标面接触高度（米）：OpenCV=逐检测估高/存档平面（杯尖触到该面时的法兰 Z），VM=work_z
    angle: float = 0.0  # 世界系逆时针正（度）
    capture_pose: RobotPose | None = None

    def _require_capture_pose(self) -> None:
        if self.capture_pose is None:
            raise ValueError("capture_pose 未记录，无法合成抓取/放置位姿（应通过 VisionService 检测获取）")


@dataclass
class BlockObject(VisionObject):
    """源区方块。"""

    color: str = ""

    def to_pick_target(self) -> PickTarget:
        """产出抓取目标（绝对坐标 + 方块角度）；完整位姿由机器人服务合成。"""
        self._require_capture_pose()
        return PickTarget(x=self.x, y=self.y, z=self.z, angle_deg=self.angle, capture_pose=self.capture_pose)


@dataclass
class TrayObject(VisionObject):
    """目标托盘色块。

    z 语义（#590）：槽底接触高度（存档平面）。放置下压深度 = z + 本块高度
    （本块顶检测 Z − 台面存档），由 VisionService.build_place_target 单点组装
    （issue #637）——块高厘米级不固定，不再存在「槽内物块层 anchor_z」式的
    单一放置工作高度。
    """

    color: str = ""

    def to_place_target(self) -> PickTarget:
        """产出放置目标（绝对坐标）；完整位姿由机器人服务合成（保持拍照位姿态）。"""
        self._require_capture_pose()
        return PickTarget(x=self.x, y=self.y, z=self.z, angle_deg=self.angle, capture_pose=self.capture_pose)


@dataclass
class DetectResult:
    """一次检测命令的完整结果（VM 裸检测，调试用）。"""

    command: str
    objects: list[VisionObject] = field(default_factory=list)
    not_found: bool = False  # VM 返回零结果（BRANCH;0），与通信错误区分
    image_path: str = ""
    timestamp: str = ""


def average_detections(detections: list[VisionObject]) -> tuple[float, float, float]:
    """多次检测结果取平均，减少单次误差。返回 (avg_x, avg_y, avg_angle)。"""
    if not detections:
        return (0.0, 0.0, 0.0)
    n = len(detections)
    avg_x = sum(d.x for d in detections) / n
    avg_y = sum(d.y for d in detections) / n
    avg_angle = sum(d.angle for d in detections) / n
    return (avg_x, avg_y, avg_angle)
