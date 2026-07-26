"""视觉检测结果数据类（面向对象：物体自带坐标解算方法）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from embodied_agent.robot.pose import RobotPose


@dataclass
class VisionObject:
    """视觉检测到的物体（相机坐标系，mm；角度：世界系逆时针为正 = Rz 约定）。

    VM 后端在协议解析处已把"图像顺时针正"取反为世界系逆时针正；
    OpenCV 后端 transform_angle 直接输出世界系逆时针角。两后端 angle 约定一致，
    可直接作为机器人 Rz 使用。见 docs/design/coordinate-system.md。

    capture_pose：拍照那一刻的机器人位姿（检测时由 VisionService 记录），
    坐标解算（to_base）依赖它把相机坐标换算到机器人基坐标系。
    """

    x: float
    y: float
    angle: float = 0.0
    capture_pose: RobotPose | None = None
    world_frame: bool = False  # True: x/y 已是世界坐标 mm（OpenCV 后端）

    def to_base(self, transformer) -> tuple[float, float, float]:
        """将自身相机坐标转为机器人基坐标 (x_m, y_m, z_m)。"""
        self._require_capture_pose()
        return transformer.camera_to_robot(self.x, self.y, self.capture_pose)

    def distance_to(self, other: VisionObject) -> float:
        """计算与另一个物体的相机坐标距离 (mm)。用于同帧消歧。"""
        return ((self.x - other.x) ** 2 + (self.y - other.y) ** 2) ** 0.5

    def _require_capture_pose(self) -> None:
        if self.capture_pose is None:
            raise ValueError("capture_pose 未记录，无法做基坐标解算（应通过 VisionService 检测获取）")


@dataclass
class BlockObject(VisionObject):
    """源区方块。"""

    color: str = ""

    def to_pick_pose(self, transformer) -> RobotPose:
        """解算吸取位姿：基坐标 + Rz 匹配方块角度。"""
        self._require_capture_pose()
        return transformer.compute_pick_target(self, self.capture_pose)


@dataclass
class TrayObject(VisionObject):
    """目标托盘色块。"""

    color: str = ""

    def to_place_pose(self, transformer) -> RobotPose:
        """解算放置位姿：基坐标 + 保持拍照位姿态。"""
        self._require_capture_pose()
        return transformer.compute_place_target(self, self.capture_pose)


@dataclass
class DetectResult:
    """一次检测命令的完整结果。"""

    command: str
    objects: list[VisionObject] = field(default_factory=list)
    not_found: bool = False  # VM 返回零结果（BRANCH;0），与通信错误区分
    image_path: str = ""
    timestamp: str = ""
