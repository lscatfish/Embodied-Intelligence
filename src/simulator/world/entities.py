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

from robot_protocol.block_specs import block_edge_m
from robot_protocol.pose import RobotPose
from simulator.world import coords
from simulator.world.errors import SimulatorError
from simulator.world.spring import SuctionSpring

# 方块边长（米）：六色 30mm、青/粉/棕 28mm（总决赛九色，#1421）。
# 边长单一数据源 = BLOCK_EDGE_BY_COLOR（Block.edge 按色取，无全局单常量）
# 托盘槽间距（米，2026-09-27 实测口径）：列向（3 槽长轴）85mm、行向（2 槽）75mm
# ——上午 10:07 局六槽精拍 + 手测双源互证（列距 84.0~85.7 / 行距 75.0~75.4），
# 旧单值 85 正方形为工程近似退役
TRAY_SLOT_PITCH_X = 0.085
TRAY_SLOT_PITCH_Y = 0.075
# 托盘槽（色块）半宽（米）：槽 = 板上 30mm 色块，与方块同尺寸（issue #441）
TRAY_SLOT_HALF = 0.015
# 托盘板尺寸（米）：近似 A4 纸（210×297mm），长边沿 x、短边沿 y；厚 2.6mm
# （2026-09-27 实机卡尺实测 2.5~2.7mm 取中——板厚 = 槽面相对台面抬升高度，
# 平面标定 #1878 测量输入同口径；旧值 6mm 工程近似退役）。
# 原渲染层常量 TRAY_BOARD_HALF_X/HALF_Y/THICKNESS 退役——尺寸单一数据源下沉到
# 一等实体 Plate（ADR 0019 决策 9），renderer 改读实体、不复制常量。
PLATE_HALF_X = 0.1485
PLATE_HALF_Y = 0.105
PLATE_THICKNESS = 0.0026

# 任务卡几何（米）：A5 = 148×210mm 竖版——短边 148mm 沿 x（半宽 0.074）、长边
# 210mm 沿 y（半高 0.105）、卡面高度略高于台面赢深度平局（#1423）。
# 原渲染层常量随实体下沉（与 PLATE_* 同一模式，ADR 0019 决策 9），renderer/世界层改读实体常量。
CARD_HALF_X = 0.074
CARD_HALF_Y = 0.105
CARD_Z = 0.001

# 相机 dx 内置默认（米）：ADR 0018 占位值待实测；归位实体层（issue #527）——
# 数据模型不依赖配置加载器，mount 从此处取默认参与校验。
CAMERA_DX_DEFAULT = 0.10


class BlockColor(Enum):
    """方块颜色：基础六色（托盘槽色）+ 总决赛追加三色（青/粉/棕，28mm 台面散块，#1421）。"""

    RED = "red"
    ORANGE = "orange"
    YELLOW = "yellow"
    GREEN = "green"
    BLUE = "blue"
    PURPLE = "purple"
    CYAN = "cyan"
    PINK = "pink"
    BROWN = "brown"


# 追加三色（#1421）：青/粉/棕 28mm 方块，无托盘槽位（SLOT_COLORS 六槽不变），属台面散块
EXTRA_BLOCK_COLORS: tuple[BlockColor, ...] = (
    BlockColor.CYAN,
    BlockColor.PINK,
    BlockColor.BROWN,
)

# 方块边长（米，按色）：六色 30mm、青/粉/棕 28mm。#1421 起 BLOCK_EDGE 全局单常量
# 退役——边长随块携带（Block.edge，默认按色取），渲染/物理/钳制全部按块消费。
# 数值派生自中立 `robot_protocol.block_specs.block_edge_m`（#1812：simulator 不
# import embodied_agent，block_specs 在 robot_protocol，无依赖方向问题），
# 本模块不复制数值表；未知颜色在导入期即抛错（fail-fast）。
BLOCK_EDGE_BY_COLOR: dict[BlockColor, float] = {color: block_edge_m(color.value) for color in BlockColor}

# 方块高度量程（米，#1422 逐块高度可调）：10~60mm 保守区间——任务书口径为「正方体、
# 高度未知」（#1330：28mm 块的允许高度范围尚未取得实测数据），无硬性来源；取保守
# 区间覆盖默认等高（30mm，#1816）与常见未知高度，校验单一实现
# `validate_block_height`（profile schema / SimWorld.apply_block_heights / 面板端点
# 共用一个校验点），越界 SimulatorError 拒绝（不静默钳制）。
BLOCK_HEIGHT_MIN = 0.010
BLOCK_HEIGHT_MAX = 0.060


def validate_block_height(value: object, *, where: str) -> float:
    """方块高度校验（单一实现，#1422）：数值有限、正数且落在 10~60mm 量程内。

    与 config/mount validate_camera_fov 同模式：一次调用同时完成类型归一与量程
    校验（bool 不是数），profile schema / 世界写入 / 端点三层复用同一规则。
    """
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise SimulatorError(f"{where}: 方块高度必须是数值，得到 {value!r}")
    height = float(value)
    if not math.isfinite(height) or not BLOCK_HEIGHT_MIN <= height <= BLOCK_HEIGHT_MAX:
        raise SimulatorError(
            f"{where}: 方块高度必须在 {BLOCK_HEIGHT_MIN * 1000:.0f}~{BLOCK_HEIGHT_MAX * 1000:.0f}mm 范围内，"
            f"得到 {height}"
        )
    return height


class BlockState(Enum):
    """方块状态。"""

    ON_TABLE = "on_table"  # 在台面
    GRIPPED = "gripped"  # 被吸附（随法兰走）
    IN_SLOT = "in_slot"  # 已落槽


# 托盘六槽的颜色固定分配：2 行 × 3 列，行优先（index = row * 3 + col）。
# 2026-09-27 实测排布 [红黄蓝 / 橙绿紫]（上午 10:07 局六槽精拍坐标按色聚类），
# 旧 [红橙黄 / 绿蓝紫] 为工程近似退役
SLOT_COLORS: tuple[BlockColor, ...] = (
    BlockColor.RED,
    BlockColor.YELLOW,
    BlockColor.BLUE,
    BlockColor.ORANGE,
    BlockColor.GREEN,
    BlockColor.PURPLE,
)


@dataclass
class Block:
    """彩色方块（六色 30mm、青/粉/棕 28mm，#1421）。位姿在工作台局部系（x/y 米，yaw 弧度，逆时针为正）。

    实体是引擎刚体的视图（ADR 0019）：x/y/yaw/z 由引擎 3D 位姿投影得出，
    由 SimWorld 从引擎读回刷新（refresh_block），引擎是位姿的唯一权威。
    z = 底高（方块底面所在水平面高度）：台面 0、板面 Plate.thickness，米。
    edge = 边长（米，按色默认取 BLOCK_EDGE_BY_COLOR；显式传值 honored）。
    height = 高度（米，默认 = 该色边长——「默认 = 边长」语义在 __post_init__
    按 edge 解析后取；显式传值 honored）。高度是**逐块**几何参数（#1422）：
    顶面 = z + height，物理高度与渲染高度同一数据源（引擎 add_box 半尺寸
    (edge/2, edge/2, height/2)，双端渲染按块消费）。高度不进布局存档（布局只存
    摆位），由设备档案 profile 物块参数节携带（{color: {height}}，缺节 = 默认
    布局高度）；与 #1340 / ADR 0030 对齐：仿真侧可设任意高度供 agent 逐物块
    估高链路验证——总决赛规则中 30mm/28mm 为顶面边长、高度统一（等高，#1816，
    共用同一触摸标定高度），顶面尺寸不表示高度（issue #1330 项目适配要求）。
    """

    color: BlockColor
    x: float
    y: float
    z: float = 0.0
    yaw: float = 0.0
    state: BlockState = BlockState.ON_TABLE
    edge: float | None = None  # None = 按色取（BLOCK_EDGE_BY_COLOR）
    height: float | None = None  # None = 按该块 edge 取（默认 = 边长，#1422）

    def __post_init__(self) -> None:
        if self.edge is None:
            self.edge = BLOCK_EDGE_BY_COLOR[self.color]
        if self.height is None:
            self.height = self.edge


@dataclass
class Plate:
    """托盘板（一等实体，ADR 0019 决策 9）：尺寸为全仓库唯一数据源。

    长边沿 x（半宽 0.1485m）、短边沿 y（半宽 0.105m）、厚 0.0026m。板与所属 Tray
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
    pitch_x: float = TRAY_SLOT_PITCH_X
    pitch_y: float = TRAY_SLOT_PITCH_Y
    slot_half: float = TRAY_SLOT_HALF
    plate: Plate = field(default_factory=Plate)

    def _slot_center_tray_local(self, color: BlockColor) -> tuple[float, float]:
        """槽心在托盘局部系的坐标（列向 pitch_x 85 / 行向 pitch_y 75，实测口径）。

        行号沿 +y 增长：row0（SLOT_COLORS 前三 = 红黄蓝）在 −y 近排、row1（橙绿紫）
        在 +y 远排——2026-09-27 实测摆盘（机器人系 y 小 = 近排红黄蓝）。
        """
        index = SLOT_COLORS.index(color)
        col, row = index % 3, index // 3
        return ((col - 1) * self.pitch_x, (row - 0.5) * self.pitch_y)

    def slot_center(self, color: BlockColor) -> tuple[float, float]:
        """槽心在工作台局部系的坐标（托盘局部系 → 工作台局部系纯 yaw 刚体变换，委托 coords）。"""
        tx, ty = self._slot_center_tray_local(color)
        return coords.table_to_base(self.x, self.y, self.yaw, tx, ty)

    def slot_centers(self) -> dict[BlockColor, tuple[float, float]]:
        """全部槽心（工作台局部系），供快照/渲染。"""
        return {color: self.slot_center(color) for color in SLOT_COLORS}

    def slot_at(self, local_x: float, local_y: float) -> BlockColor | None:
        """工作台局部系点 (local_x, local_y) 落入哪个槽；不在任何槽内返回 None。"""
        tx, ty = coords.base_to_table(self.x, self.y, self.yaw, local_x, local_y)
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

    - color：方块颜色（六色必备各一 + 青/粉/棕各至多一，#1421；按颜色标识）；
    - pose3d：基坐标系完整 3D 位姿（引擎权威口径，含真实 z 与翻倒四元数）——
      翻倒姿态忠实保留，不得经 upright 重镜像。
    """

    color: BlockColor
    pose3d: RobotPose


@dataclass(frozen=True)
class LayoutCard:
    """布局存档中的任务卡条目（纯数据 DTO，issue #507；schema v2 语义，#1424）。

    - slot_index：卡位 1/2；
    - x/y/yaw：工作台局部系位姿（米/弧度，逆时针为正）；
    - image：卡片图片**内嵌字节**（v2 主通道，与图片引用通道并存——引用由
      `_parse_cards` 读盘升字节后落进本字段）；无图为 None（载入时写入卡片即无图）。
      「任务卡选图/展示哪几张照片」归顶层 profile 侧管理是方向，本票不拆内嵌通道。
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
