# SPDX-License-Identifier: Apache-2.0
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

from robot_protocol.pose import RobotPose
from simulator.world.spring import SuctionSpring

# 方块边长（米）：30mm 彩色方块
BLOCK_EDGE = 0.03
# 托盘槽间距（米）
TRAY_SLOT_PITCH = 0.085
# 托盘槽（色块）半宽（米）：槽 = 板上 30mm 色块，与方块同尺寸（issue #441）
TRAY_SLOT_HALF = 0.015
# 托盘板尺寸（米）：近似 A4 纸（210×297mm），长边沿 x、短边沿 y、厚 6mm。
# 原渲染层常量 TRAY_BOARD_HALF_X/HALF_Y/THICKNESS 退役——尺寸单一数据源下沉到
# 一等实体 Plate（ADR 0019 决策 9），renderer 改读实体、不复制常量。
PLATE_HALF_X = 0.1485
PLATE_HALF_Y = 0.105
PLATE_THICKNESS = 0.006

# 任务卡几何（米）：卡局部系半宽与贴面高度（略高于台面赢深度平局）。
# 原渲染层常量随实体下沉（与 PLATE_* 同一模式，ADR 0019 决策 9），renderer/世界层改读实体常量。
CARD_HALF_X = 0.06
CARD_HALF_Y = 0.045
CARD_Z = 0.001

# 相机 dx 内置默认（米）：ADR 0018 占位值待实测；归位实体层（issue #527）——
# 数据模型不依赖配置加载器，mount 从此处取默认参与校验。
CAMERA_DX_DEFAULT = 0.10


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
    """30mm 彩色方块。位姿在工作台局部系（x/y 米，yaw 弧度，逆时针为正）。

    实体是引擎刚体的视图（ADR 0019）：x/y/yaw/z 由引擎 3D 位姿投影得出，
    由 SimWorld 从引擎读回刷新（refresh_block），引擎是位姿的唯一权威。
    z = 底高（方块底面所在水平面高度）：台面 0、板面 Plate.thickness，米。
    """

    color: BlockColor
    x: float
    y: float
    z: float = 0.0
    yaw: float = 0.0
    state: BlockState = BlockState.ON_TABLE
    edge: float = BLOCK_EDGE


@dataclass
class Plate:
    """托盘板（一等实体，ADR 0019 决策 9）：尺寸为全仓库唯一数据源。

    长边沿 x（半宽 0.1485m）、短边沿 y（半宽 0.105m）、厚 0.006m。板与所属 Tray
    同位姿（工作台局部系 x/y/yaw），位姿本身由 Tray 决定，本实体只承载几何尺寸。
    渲染器与引擎建模均从本实体读尺寸，不再复制常量。
    """

    half_x: float = PLATE_HALF_X
    half_y: float = PLATE_HALF_Y
    thickness: float = PLATE_THICKNESS


@dataclass
class Tray:
    """六槽托盘（刚性整板，2 行 × 3 列，每槽一色）。位姿在工作台局部系。

    持有 Plate（板与托盘同位姿）：板的几何尺寸单一来源在 Plate 实体。
    """

    x: float
    y: float
    yaw: float
    pitch: float = TRAY_SLOT_PITCH
    slot_half: float = TRAY_SLOT_HALF
    plate: Plate = field(default_factory=Plate)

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
    """工具头 = 法兰 + 弹簧吸盘 + 腕部相机（相机/吸盘均刚性固连法兰，ADR 0018）。

    - flange：法兰位姿（基坐标系），复用 RobotPose。
    - camera_dx/dy/dz：相机光心相对法兰中心的位置偏移（法兰局部系，米）；
      camera_rx/ry：光轴相对法兰局部 +Z 的小倾角（弧度）；camera_rz：绕法兰
      安装轴的物理安装转角（弧度，全角度合法，issue #533）。偏移仅供视觉取像
      解算使用，吸附判定不看它。dx 默认 0.10m 为占位值，待真机实测替换。
    - spring：吸盘弹簧模型（接触/密封解算；安装下垂距离/倾角/静止长度在其中）。
    - holding：当前吸附的方块引用，未持有为 None。
    - light_on：腕部光源状态（net/robot_server 的 LIGHT_ON/LIGHT_OFF 写这里，
      供快照/面板读取）。默认 True（issue #763 裁决「light_on 初值 = true（默认）」：
      灯开是现场常态，且默认观感保持 default 档——「好识别默认场景」红线）。
    - pump_on：泵开关状态（GRIP/RELEASE 写，issue #508）。吸取成功只由判定
      （引擎接触 + 投影圆包含）决定，与开关时机无关。
    """

    flange: RobotPose = field(default_factory=RobotPose)
    camera_dx: float = CAMERA_DX_DEFAULT
    camera_dy: float = 0.0
    camera_dz: float = 0.0
    camera_rx: float = 0.0
    camera_ry: float = 0.0
    camera_rz: float = 0.0
    spring: SuctionSpring = field(default_factory=SuctionSpring)
    holding: Block | None = None
    light_on: bool = True
    pump_on: bool = False


@dataclass(frozen=True)
class LayoutBlock:
    """布局存档中的方块条目（纯数据 DTO，issue #507）。

    - color：方块颜色（六色恒六块，按颜色标识）；
    - pose3d：基坐标系完整 3D 位姿（引擎权威口径，含真实 z 与翻倒四元数）——
      翻倒姿态忠实保留，不得经 upright 重镜像。
    """

    color: BlockColor
    pose3d: RobotPose


@dataclass(frozen=True)
class LayoutCard:
    """布局存档中的任务卡条目（纯数据 DTO，issue #507）。

    - slot_index：卡位 1/2；
    - x/y/yaw：工作台局部系位姿（米/弧度，逆时针为正）；
    - image：卡片图片字节，无图为 None（载入时写入卡片即无图）。
    """

    slot_index: int
    x: float
    y: float
    yaw: float
    image: bytes | None = None


@dataclass(frozen=True)
class LayoutData:
    """一份布局存档的完整快照（纯数据 DTO，issue #507；由 store/layout_store 产出、SimWorld 消费）。

    坐标口径：workbench 的 x/y/yaw 在**基坐标系**（工作台是唯一挂基系的实体）；
    tray 与 cards 的 x/y/yaw 在**工作台局部系**；blocks 的 pose3d 在**基坐标系**
    （引擎权威 3D 位姿）。不存会话态：法兰位姿、持有状态、光源、场景锁、locked。
    """

    workbench: tuple[float, float, float]  # x, y, yaw（基坐标系）
    tray: tuple[float, float, float]  # x, y, yaw（工作台局部系）
    blocks: tuple[LayoutBlock, ...]
    cards: tuple[LayoutCard, ...]
