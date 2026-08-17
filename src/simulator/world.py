"""仿真世界核心 SimWorld（纯 Python 数据模型，无 I/O、无 asyncio）。

供渲染器 / TCP 服务 / Web 面板三方复用。坐标约定见 docs/design/coordinate-system.md：
- 基坐标系原点在基座中心底面 (0, 0, 0)，米；
- 工作台局部系与基坐标系之间为纯 yaw 平面刚体变换；
- 方块/托盘/任务卡位姿挂工作台局部系，法兰位姿在基坐标系。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from robot_protocol.pose import RobotPose
from simulator.entities import (
    Block,
    BlockColor,
    BlockState,
    TaskCard,
    ToolHead,
    Tray,
    Workbench,
)
from simulator.errors import (
    EmptyGripperError,
    GripperBusyError,
    SimulatorError,
    WorkRadiusExceededError,
)
from simulator.spring import SUCTION_TIP_RADIUS

# AUBO-i5 工作半径（米）：法兰目标位姿到基座原点的距离上限
WORK_RADIUS = 0.8865
# 工作台面高度（基坐标系 z，米）：工作台位姿只有平面分量，台面即 z=0 平面
TABLE_SURFACE_Z = 0.0
# 放下落点微扰幅度：位置 ±0.0005m，朝向 ±0.5°
RELEASE_POS_JITTER = 0.0005
RELEASE_YAW_JITTER = math.radians(0.5)

# randomize_layout 参数：工作台中心在基座周围该半径圆盘内均匀取样（覆盖四象限）
WORKBENCH_RANDOM_RADIUS = 0.45
# 方块散摆区域（工作台局部系）与不重叠约束
SCATTER_X_MIN, SCATTER_X_MAX = -0.25, 0.0
SCATTER_Y_MIN, SCATTER_Y_MAX = -0.15, 0.15
SCATTER_MIN_DISTANCE = 0.04
SCATTER_MAX_TRIES = 50


@dataclass(frozen=True)
class ReleaseResult:
    """放下方块的结果。落点为含微扰后的工作台局部系坐标。"""

    block_color: BlockColor
    x: float
    y: float
    yaw: float
    slot_color: BlockColor | None  # 落入槽的颜色；未落槽为 None
    color_matched: bool | None  # 方块色与槽色是否一致；未落槽为 None。允许放错颜色。


def _xy_within_square(c: float, s: float, dx: float, dy: float, half: float) -> bool:
    """偏移 (dx, dy) 经 yaw（cos=c, sin=s）转入局部系后，是否落入半边长 half 的正方形。"""
    return abs(c * dx + s * dy) <= half and abs(-s * dx + c * dy) <= half


class SimWorld:
    """仿真世界：基座原点 + 工作台 + 工具头 + 方块×6 + 托盘 + 任务卡×2。

    seed：世界级微扰随机源（release 落点抖动），传种子可完全复现；
    randomize_layout 使用独立的 random.Random(seed) 实例，不消费本流。
    """

    def __init__(
        self,
        workbench: Workbench,
        toolhead: ToolHead,
        blocks: list[Block],
        tray: Tray,
        task_cards: list[TaskCard],
        seed: int | None = None,
    ) -> None:
        self.base_origin = (0.0, 0.0, 0.0)
        self.workbench = workbench
        self.toolhead = toolhead
        self.blocks = blocks
        self.tray = tray
        self.task_cards = task_cards
        self._rng = random.Random(seed)
        # 吸附绑定时的相对关系（基坐标系）：方块中心相对吸嘴尖（无压缩）的偏移、
        # 吸附瞬间的法兰 rz 与方块基系 yaw，用于"方块随吸嘴尖走"的位姿推算
        self._grip_offset: tuple[float, float] = (0.0, 0.0)
        self._grip_flange_rz: float = 0.0
        self._grip_block_yaw_base: float = 0.0

    # ---------- 坐标换算（工作台局部系 ↔ 基坐标系，纯 yaw 平面刚体变换） ----------

    def table_to_base(self, x: float, y: float) -> tuple[float, float]:
        """工作台局部系点 → 基坐标系点。"""
        c, s = math.cos(self.workbench.yaw), math.sin(self.workbench.yaw)
        return (self.workbench.x + c * x - s * y, self.workbench.y + s * x + c * y)

    def base_to_table(self, bx: float, by: float) -> tuple[float, float]:
        """基坐标系点 → 工作台局部系点。"""
        c, s = math.cos(self.workbench.yaw), math.sin(self.workbench.yaw)
        dx, dy = bx - self.workbench.x, by - self.workbench.y
        return (c * dx + s * dy, -s * dx + c * dy)

    def table_yaw_to_base(self, yaw: float) -> float:
        """工作台局部系朝向 → 基坐标系朝向。"""
        return yaw + self.workbench.yaw

    def base_yaw_to_table(self, yaw: float) -> float:
        """基坐标系朝向 → 工作台局部系朝向。"""
        return yaw - self.workbench.yaw

    # ---------- 运动与抓放 ----------

    def move_flange(self, pose: RobotPose) -> None:
        """设置法兰目标位姿（瞬时设置；运动时长模拟归后续 TCP ticket）。

        目标位姿到基座原点的距离超过工作半径时抛 WorkRadiusExceededError。
        """
        distance = math.sqrt(pose.x**2 + pose.y**2 + pose.z**2)
        if distance > WORK_RADIUS:
            raise WorkRadiusExceededError(f"目标位姿距基座原点 {distance:.4f}m，超出工作半径 {WORK_RADIUS}m")
        self.toolhead.flange = pose
        self._sync_holding()

    def grip(self) -> Block | None:
        """吸取：吸嘴投影圆（半径 SUCTION_TIP_RADIUS）完全落入某台面上方块顶面
        （方块局部系判定，含方块 yaw），且弹簧压缩量达到最小密封量时吸附绑定
        （方块随吸嘴尖走，ADR 0018）。

        判定参考点是接触解算后的吸嘴尖（吸盘带安装倾角时 ≠ 法兰 XY 投影）。
        未吸到（投影圆未完全落入任何方块 / 密封不足）返回 None——正常业务结果，
        不报错。法兰压得过低导致弹簧压缩超限时，由弹簧模型抛
        SpringOverCompressionError（仅对粗筛通过的近旁候选解算，同旧语义）。
        已持有方块时重复吸取抛 GripperBusyError。
        """
        if self.toolhead.holding is not None:
            raise GripperBusyError("吸盘已持有方块，不能重复吸取")
        flange = self.toolhead.flange
        spring = self.toolhead.spring
        tip_rest = spring.tip_rest(flange)
        axis = spring.axis_base(flange)
        # 压缩回缩的 XY 漂移上限（粗筛余量）：max_compression 沿倾斜轴的水平分量
        max_drift = spring.max_compression * math.hypot(axis[0], axis[1])
        best: Block | None = None
        best_contact = None
        best_distance = math.inf
        best_base: tuple[float, float] = (0.0, 0.0)
        for block in self.blocks:
            if block.state is not BlockState.ON_TABLE:
                continue
            bx, by = self.table_to_base(block.x, block.y)
            yaw_base = self.table_yaw_to_base(block.yaw)
            c, s = math.cos(yaw_base), math.sin(yaw_base)
            # 粗筛：无压缩尖在块系下超出"半宽 + 漂移 + 圆半径"则接触尖也不可能落入
            coarse_half = block.edge / 2.0 + max_drift + SUCTION_TIP_RADIUS
            if not _xy_within_square(c, s, tip_rest[0] - bx, tip_rest[1] - by, coarse_half):
                continue
            # 接触面 = 方块顶面（台面 z=0 + 方块边长）；压缩超限在此抛 SpringOverCompressionError
            contact = spring.contact(flange, TABLE_SURFACE_Z + block.edge)
            # 精判：接触尖投影圆完全落入方块顶面（块局部系）
            if not _xy_within_square(
                c, s, contact.tip[0] - bx, contact.tip[1] - by, block.edge / 2.0 - SUCTION_TIP_RADIUS
            ):
                continue
            distance = math.hypot(contact.tip[0] - bx, contact.tip[1] - by)
            if distance < best_distance:
                best, best_contact, best_distance, best_base = block, contact, distance, (bx, by)
        if best is None or best_contact is None:
            return None
        if not spring.is_sealed(best_contact.compression):
            return None
        self.toolhead.holding = best
        best.state = BlockState.GRIPPED
        # 跟随偏移相对无压缩吸嘴尖记录（吸盘抬起后弹簧回弹，尖移到该处，方块随之）
        self._grip_offset = (best_base[0] - tip_rest[0], best_base[1] - tip_rest[1])
        self._grip_flange_rz = flange.rz
        self._grip_block_yaw_base = self.table_yaw_to_base(best.yaw)
        self._sync_holding()
        return best

    def release(self) -> ReleaseResult:
        """放下持有方块：就地落在当前 XY（工作台局部系加种子化微扰），判定是否落入托盘槽。

        允许放错颜色（color_matched=False），用于暴露 agent 逻辑错误。
        未持有方块时抛 EmptyGripperError。
        """
        block = self.toolhead.holding
        if block is None:
            raise EmptyGripperError("吸盘未持有方块，无法放下")
        self._sync_holding()
        block.x += self._rng.uniform(-RELEASE_POS_JITTER, RELEASE_POS_JITTER)
        block.y += self._rng.uniform(-RELEASE_POS_JITTER, RELEASE_POS_JITTER)
        block.yaw += self._rng.uniform(-RELEASE_YAW_JITTER, RELEASE_YAW_JITTER)
        slot_color = self.tray.slot_at(block.x, block.y)
        block.state = BlockState.IN_SLOT if slot_color is not None else BlockState.ON_TABLE
        self.toolhead.holding = None
        return ReleaseResult(
            block_color=block.color,
            x=block.x,
            y=block.y,
            yaw=block.yaw,
            slot_color=slot_color,
            color_matched=None if slot_color is None else slot_color is block.color,
        )

    def _sync_holding(self) -> None:
        """按吸附时记录的相对关系，把持有方块位姿同步到当前吸嘴尖（随法兰位姿推算）。"""
        block = self.toolhead.holding
        if block is None:
            return
        flange = self.toolhead.flange
        tip = self.toolhead.spring.tip_rest(flange)
        delta_rz = flange.rz - self._grip_flange_rz
        c, s = math.cos(delta_rz), math.sin(delta_rz)
        ox, oy = self._grip_offset
        bx = tip[0] + c * ox - s * oy
        by = tip[1] + s * ox + c * oy
        block.x, block.y = self.base_to_table(bx, by)
        block.yaw = self.base_yaw_to_table(self._grip_block_yaw_base + delta_rz)

    # ---------- 布局 ----------

    def randomize_layout(self, seed: int | None = None) -> None:
        """种子化随机布局：工作台位置/朝向（基座周围圆盘内，覆盖四象限）+ 方块散摆。

        传种子可完全复现；不传为真随机。使用独立的 random.Random(seed)，
        不污染全局随机源，也不消费世界级微扰流。
        """
        rng = random.Random(seed)
        if self.toolhead.holding is not None:
            # 随机化属于整体重摆：解除绑定后统一散摆
            self.toolhead.holding = None
        r = WORKBENCH_RANDOM_RADIUS * math.sqrt(rng.uniform(0.0, 1.0))
        theta = rng.uniform(-math.pi, math.pi)
        self.workbench.x = r * math.cos(theta)
        self.workbench.y = r * math.sin(theta)
        self.workbench.yaw = rng.uniform(-math.pi, math.pi)
        placed: list[tuple[float, float]] = []
        for block in self.blocks:
            for _ in range(SCATTER_MAX_TRIES):
                x = rng.uniform(SCATTER_X_MIN, SCATTER_X_MAX)
                y = rng.uniform(SCATTER_Y_MIN, SCATTER_Y_MAX)
                if all(math.hypot(x - px, y - py) >= SCATTER_MIN_DISTANCE for px, py in placed):
                    break
            else:
                raise SimulatorError("方块散摆空间不足，无法在约束内完成不重叠摆放")
            block.x, block.y = x, y
            block.yaw = rng.uniform(-math.pi, math.pi)
            block.state = BlockState.ON_TABLE
            placed.append((x, y))

    # ---------- 快照 ----------

    def snapshot(self) -> dict:
        """可 JSON 序列化的世界状态快照（供面板状态推送与测试断言）。"""
        self._sync_holding()
        flange = self.toolhead.flange
        spring = self.toolhead.spring
        # 当前吸嘴尖（基坐标系）：持有时按被吸方块顶面接触解算（与渲染器同口径），
        # 空手时取无压缩尖
        if self.toolhead.holding is not None:
            tip_base = spring.contact(flange, TABLE_SURFACE_Z + self.toolhead.holding.edge).tip
        else:
            tip_base = spring.tip_rest(flange)
        return {
            "base_origin": {"x": 0.0, "y": 0.0, "z": 0.0},
            "workbench": {
                "x": self.workbench.x,
                "y": self.workbench.y,
                "yaw": self.workbench.yaw,
                "locked": self.workbench.locked,
            },
            "toolhead": {
                "flange": {
                    "x": flange.x,
                    "y": flange.y,
                    "z": flange.z,
                    "qw": flange.qw,
                    "qx": flange.qx,
                    "qy": flange.qy,
                    "qz": flange.qz,
                },
                # 相机安装参数（法兰局部系：位置偏移米 + 光轴倾角弧度，ADR 0018）
                "camera": {
                    "dx": self.toolhead.camera_dx,
                    "dy": self.toolhead.camera_dy,
                    "dz": self.toolhead.camera_dz,
                    "rx": self.toolhead.camera_rx,
                    "ry": self.toolhead.camera_ry,
                },
                # 吸盘安装几何（法兰局部系）：安装点、单位轴向量、静止长度、唇边半径；
                # tip_base = 当前解算吸嘴尖（基坐标系，供面板画被吸方块高度）
                "suction": {
                    "mount": list(spring.mount_point_local()),
                    "axis": list(spring.axis_local()),
                    "rest_length": spring.rest_length,
                    "tip_radius": SUCTION_TIP_RADIUS,
                    "tip_base": list(tip_base),
                },
                "holding": (self.toolhead.holding.color.value if self.toolhead.holding is not None else None),
                "light_on": self.toolhead.light_on,
            },
            "blocks": [
                {
                    "color": block.color.value,
                    "x": block.x,
                    "y": block.y,
                    "yaw": block.yaw,
                    "state": block.state.value,
                }
                for block in self.blocks
            ],
            "tray": {
                "x": self.tray.x,
                "y": self.tray.y,
                "yaw": self.tray.yaw,
                "slot_pitch": self.tray.pitch,
                "slots": [
                    {"color": color.value, "x": xy[0], "y": xy[1]} for color, xy in self.tray.slot_centers().items()
                ],
            },
            "task_cards": [
                {
                    "slot_index": card.slot_index,
                    "x": card.x,
                    "y": card.y,
                    "yaw": card.yaw,
                    # 字节图片不内嵌快照，只给出可序列化的引用说明
                    "image": (card.image if isinstance(card.image, str) else f"<bytes:{len(card.image)}>"),
                }
                for card in self.task_cards
            ],
        }
