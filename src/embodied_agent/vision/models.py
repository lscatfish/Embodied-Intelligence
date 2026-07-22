"""视觉检测结果数据类。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class VisionObject:
    """视觉检测到的物体（相机坐标系，mm）。父类提供坐标转换和距离计算。"""

    x: float
    y: float
    width: float = 0.0
    height: float = 0.0
    angle: float = 0.0
    area: float = 0.0

    def to_robot_coords(self, transformer, robot_pose) -> tuple[float, float, float]:
        """将自身相机坐标转为机器人基坐标 (x_m, y_m, z_m)。"""
        return transformer.camera_to_robot(self.x, self.y, robot_pose)

    def distance_to(self, other: VisionObject) -> float:
        """计算与另一个物体的距离 (mm)。用于消歧。"""
        return ((self.x - other.x) ** 2 + (self.y - other.y) ** 2) ** 0.5


@dataclass
class BlockObject(VisionObject):
    """源区方块。"""

    color: str = ""


@dataclass
class TrayObject(VisionObject):
    """目标托盘色块。"""

    color: str = ""


@dataclass
class DetectResult:
    """一次检测命令的完整结果。"""

    command: str
    objects: list[VisionObject] = field(default_factory=list)
    image_path: str = ""
    timestamp: str = ""
