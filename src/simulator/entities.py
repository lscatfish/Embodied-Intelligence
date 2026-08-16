"""仿真世界实体模型（纯数据，无 I/O、无 asyncio）。

坐标约定（严格遵守 docs/design/coordinate-system.md）：
- 方块 / 托盘 / 任务卡的位姿均为**工作台局部系**：x/y 米，yaw 弧度（逆时针为正）。
- 工作台（Workbench）位姿在**机器人基坐标系**：x/y 米 + yaw（纯平面刚体变换，无俯仰/翻滚）。
- 法兰位姿复用 RobotPose（基坐标系，米 + 四元数 (qw, qx, qy, qz)）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum

from embodied_agent.robot.pose import RobotPose
from simulator.spring import SuctionSpring

# 方块边长（米）：30mm 彩色方块
BLOCK_EDGE = 0.03
# 托盘槽间距（米）
TRAY_SLOT_PITCH = 0.085
# 托盘槽（色块）半宽（米）：槽 = 板上 30mm 色块，与方块同尺寸（issue #441）
TRAY_SLOT_HALF = 0.015


class BlockColor(Enum):
    """六色方块。"""

    RED = "red"
    ORANGE = "orange"
    YELLOW = "yellow"
    GREEN = "green"
    BLUE = "blue"
    PURPLE = "purple"


class BlockState(Enum):
    """方块状态。"""

    ON_TABLE = "on_table"  # 在台面
    GRIPPED = "gripped"  # 被吸附（随法兰走）
    IN_SLOT = "in_slot"  # 已落槽


# 托盘六槽的颜色固定分配：2 行 × 3 列，行优先（index = row * 3 + col）
SLOT_COLORS: tuple[BlockColor, ...] = (
    BlockColor.RED,
    BlockColor.ORANGE,
    BlockColor.YELLOW,
    BlockColor.GREEN,
    BlockColor.BLUE,
    BlockColor.PURPLE,
)


@dataclass
class Block:
    """30mm 彩色方块。位姿在工作台局部系（x/y 米，yaw 弧度，逆时针为正）。"""

    color: BlockColor
    x: float
    y: float
    yaw: float
    state: BlockState = BlockState.ON_TABLE
    edge: float = BLOCK_EDGE


@dataclass
class Tray:
    """六槽托盘（刚性整板，2 行 × 3 列，每槽一色）。位姿在工作台局部系。"""

    x: float
    y: float
    yaw: float
    pitch: float = TRAY_SLOT_PITCH
    slot_half: float = TRAY_SLOT_HALF

    def _slot_center_tray_local(self, color: BlockColor) -> tuple[float, float]:
        """槽心在托盘局部系的坐标。"""
        index = SLOT_COLORS.index(color)
        col, row = index % 3, index // 3
        return ((col - 1) * self.pitch, (0.5 - row) * self.pitch)

    def slot_center(self, color: BlockColor) -> tuple[float, float]:
        """槽心在工作台局部系的坐标。"""
        tx, ty = self._slot_center_tray_local(color)
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        return (self.x + c * tx - s * ty, self.y + s * tx + c * ty)

    def slot_centers(self) -> dict[BlockColor, tuple[float, float]]:
        """全部槽心（工作台局部系），供快照/渲染。"""
        return {color: self.slot_center(color) for color in SLOT_COLORS}

    def slot_at(self, local_x: float, local_y: float) -> BlockColor | None:
        """工作台局部系点 (local_x, local_y) 落入哪个槽；不在任何槽内返回 None。"""
        c, s = math.cos(self.yaw), math.sin(self.yaw)
        dx, dy = local_x - self.x, local_y - self.y
        tx = c * dx + s * dy
        ty = -s * dx + c * dy
        for color in SLOT_COLORS:
            cx, cy = self._slot_center_tray_local(color)
            if abs(tx - cx) <= self.slot_half and abs(ty - cy) <= self.slot_half:
                return color
        return None


@dataclass
class TaskCard:
    """任务卡（卡位 1/2）。位姿在工作台局部系。image 为图片引用（路径或字节）。"""

    slot_index: int
    x: float
    y: float
    yaw: float
    image: str | bytes = ""


@dataclass
class Workbench:
    """工作台刚体。位姿在机器人基坐标系（x/y 米 + yaw 弧度，纯平面变换）。

    locked 默认 True：锁定防止面板误拖；解锁后才允许交互式拖动。
    """

    x: float
    y: float
    yaw: float
    locked: bool = True


@dataclass
class ToolHead:
    """工具头 = 法兰 + 弹簧吸盘 + 腕部相机（相机刚性绑定法兰）。

    - flange：法兰位姿（基坐标系），复用 RobotPose。
    - camera_to_suction_dx/dy：相机光心相对吸盘中心的固定机械偏移（米），
      吸盘中心即法兰中心的 XY 投影；偏移仅供视觉取像解算使用，吸附判定不看它。
    - spring：吸盘弹簧模型（接触/密封解算）。
    - holding：当前吸附的方块引用，未持有为 None。
    - light_on：腕部光源状态（robot_server 的 LIGHT_ON/LIGHT_OFF 写这里，
      供快照/面板读取）。
    """

    flange: RobotPose = field(default_factory=RobotPose)
    camera_to_suction_dx: float = 0.0
    camera_to_suction_dy: float = 0.0
    spring: SuctionSpring = field(default_factory=SuctionSpring)
    holding: Block | None = None
    light_on: bool = False
