"""仿真世界核心 SimWorld（纯 Python 数据模型，无 I/O、无 asyncio）。

供渲染器 / TCP 服务 / Web 面板三方复用。坐标约定见 docs/design/coordinate-system.md：
- 基坐标系原点在基座中心底面 (0, 0, 0)，米；
- 工作台局部系与基坐标系之间为纯 yaw 平面刚体变换；
- 方块/托盘/任务卡位姿挂工作台局部系，法兰位姿在基坐标系。

物理引擎（ADR 0019，issue #444）：SimWorld 持有 PhysicsWorld，引擎是位姿与碰撞的
唯一权威——方块/托盘板（Plate）在引擎内建刚体，实体对象是引擎刚体的视图：对外
x/y/yaw 由引擎 3D 位姿投影得出（snapshot 协议字段一字不改），Block.z = 底高。
写入（裁判拖动/release/randomize）镜像到引擎（set_pose）；读取（snapshot/renderer）
从引擎投影。grip/release/spring 本票保持旧解析语义（04/05 票引擎化接管），旧语义
写方块位姿时同步镜像引擎，保证引擎与实体缓存一致。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from robot_protocol.pose import RobotPose, rpy_to_quaternion
from simulator.camera import quaternion_to_rotation_matrix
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
from simulator.physics import PhysicsTicker, PhysicsWorld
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
# randomize_layout 引擎沉降步数：散摆（XY 拒绝采样不重叠）后交给引擎沉降到 3D 静止
# （500 步 = 1s 仿真，足够稳定；方块已静止摆放，沉降主要消解任何初始穿透）
RANDOMIZE_SETTLE_STEPS = 500
# 引擎刚体名：托盘板 / 方块（方块按颜色唯一命名）
PLATE_BODY = "plate"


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
        physics: PhysicsWorld | None = None,
    ) -> None:
        self.base_origin = (0.0, 0.0, 0.0)
        self.workbench = workbench
        self.toolhead = toolhead
        self.blocks = blocks
        self.tray = tray
        self.task_cards = task_cards
        self._rng = random.Random(seed)
        # 物理引擎（ADR 0019）：位姿/碰撞的唯一权威；由调用方可注入（测试/定制场景），
        # 缺省自建。常驻后台演进由 PhysicsTicker 承担（默认不启动，runner 启动时 start）。
        self.physics = physics if physics is not None else PhysicsWorld(seed=seed)
        self._ticker = PhysicsTicker(self.physics)
        self._build_physics_scene()
        self._place_initial_poses()
        # 吸附绑定时的相对关系（基坐标系）：方块中心相对吸嘴尖（无压缩）的偏移、
        # 吸附瞬间的法兰 rz 与方块基系 yaw，用于"方块随吸嘴尖走"的位姿推算
        self._grip_offset: tuple[float, float] = (0.0, 0.0)
        self._grip_flange_rz: float = 0.0
        self._grip_block_yaw_base: float = 0.0

    # ---------- 物理引擎场景（ADR 0019：实体 = 引擎刚体的视图） ----------

    def _build_physics_scene(self) -> None:
        """在引擎内建场景：z=0 台面 ground plane + 托盘板刚体 + 每方块一刚体。

        工作台台面 = 引擎 z=0 平面（与 TABLE_SURFACE_Z 口径一致）；板尺寸读
        Plate 实体（单一数据源）；方块半边长 = edge/2（单一数据源 BLOCK_EDGE）。
        """
        self.physics.add_plane("table", size=(0.5, 0.5, 0.01))
        plate = self.tray.plate
        self.physics.add_box(PLATE_BODY, size=(plate.half_x, plate.half_y, plate.thickness / 2.0))
        for block in self.blocks:
            half = block.edge / 2.0
            self.physics.add_box(self.block_body(block), size=(half, half, half))

    @staticmethod
    def block_body(block: Block) -> str:
        """方块在引擎内的刚体名（按颜色唯一）。"""
        return f"block_{block.color.value}"

    def block_pose(self, block: Block) -> RobotPose:
        """方块引擎位姿（基坐标系，权威；含真实 z 与翻倒姿态）。"""
        return self.physics.get_pose(self.block_body(block))

    def _place_initial_poses(self) -> None:
        """把实体初始缓存位姿镜像到引擎（构造后调用一次；之后由各写路径镜像）。"""
        self._sync_plate_to_engine()
        for block in self.blocks:
            self._sync_block_to_engine(block)

    def _sync_plate_to_engine(self) -> None:
        """托盘板刚体镜像到引擎：位姿取 Tray（板与托盘同位姿），底高 0 静置台面。"""
        bx, by = self.table_to_base(self.tray.x, self.tray.y)
        yaw = self.table_yaw_to_base(self.tray.yaw)
        qw, qx, qy, qz = rpy_to_quaternion(0.0, 0.0, yaw)
        self.physics.set_pose(
            PLATE_BODY,
            RobotPose(x=bx, y=by, z=self.tray.plate.thickness / 2.0, qw=qw, qx=qx, qy=qy, qz=qz),
        )

    def _sync_block_to_engine(self, block: Block) -> None:
        """方块刚体镜像到引擎：由缓存 x/y/yaw/z（工作台局部系）转基系直立位姿。"""
        bx, by = self.table_to_base(block.x, block.y)
        yaw = self.table_yaw_to_base(block.yaw)
        qw, qx, qy, qz = rpy_to_quaternion(0.0, 0.0, yaw)
        self.physics.set_pose(
            self.block_body(block),
            RobotPose(x=bx, y=by, z=block.z + block.edge / 2.0, qw=qw, qx=qx, qy=qy, qz=qz),
        )

    def refresh_block(self, block: Block) -> None:
        """从引擎读方块 3D 位姿投影回缓存（x/y/yaw 工作台局部系，z = 底面最低点）。"""
        pose = self.block_pose(block)
        lx, ly = self.base_to_table(pose.x, pose.y)
        block.x, block.y = lx, ly
        block.yaw = self.base_yaw_to_table(pose.rz)
        block.z = self._box_min_corner_z(pose, block.edge / 2.0)

    @staticmethod
    def _box_min_corner_z(pose: RobotPose, half: float) -> float:
        """直立/翻倒盒体的最低角点 z（底面接触面高度）：c_z − half·Σ|R 第三行|。

        R 第三行经 quaternion_to_rotation_matrix（camera.py 全库唯一实现）取。
        直立（R=I）时退化为 c_z − half，即静置台面/板面的底面高度。
        """
        rot = quaternion_to_rotation_matrix(pose.qw, pose.qx, pose.qy, pose.qz)
        return float(pose.z - half * (abs(rot[2, 0]) + abs(rot[2, 1]) + abs(rot[2, 2])))

    def _rest_z_for_xy(self, x: float, y: float) -> float:
        """工作台局部系点 (x, y) 应停靠的底面高度：板面 Plate.thickness，否则台面 0。

        以托盘局部系判定是否落在板面范围（含托盘 yaw）。
        """
        plate = self.tray.plate
        c, s = math.cos(self.tray.yaw), math.sin(self.tray.yaw)
        dx, dy = x - self.tray.x, y - self.tray.y
        tx = c * dx + s * dy
        ty = -s * dx + c * dy
        return plate.thickness if abs(tx) <= plate.half_x and abs(ty) <= plate.half_y else 0.0

    def step(self, n: int = 1) -> None:
        """推进引擎 n 个内部步长（同步，测试直接驱动），并把方块位姿投影回实体缓存。"""
        self.physics.step(n)
        for block in self.blocks:
            self.refresh_block(block)

    @property
    def ticker(self) -> PhysicsTicker:
        """常驻后台步进驱动（默认不启动；runner 启动时 start，测试用 step() 同步驱动）。"""
        return self._ticker

    def set_block_pose(self, block: Block, x: float, y: float, yaw: float) -> None:
        """裁判/引擎共用的方块位姿写入（工作台局部系）：镜像到引擎并重判落槽状态。

        底高由落点决定（板面/台面），与 web 面板拖拽同一语义（set_block_pose 后
        snapshot/renderer 从引擎读到同一位置）。
        """
        block.x, block.y, block.yaw = x, y, yaw
        block.z = self._rest_z_for_xy(x, y)
        self._sync_block_to_engine(block)
        slot_color = self.tray.slot_at(x, y)
        block.state = BlockState.IN_SLOT if slot_color is not None else BlockState.ON_TABLE

    def sync_entities_to_engine(self) -> None:
        """把当前实体缓存位姿全部镜像到引擎（工作台/托盘/方块位姿变更后调用）。

        工作台 x/y/yaw 变化会改变「工作台局部系 ↔ 基系」变换，故须整体重镜像。
        """
        self._sync_plate_to_engine()
        for block in self.blocks:
            self._sync_block_to_engine(block)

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
            # 位姿从引擎读（可能被后台 tick 移动过）：旧语义判定保持，但数据源以引擎为准
            self.refresh_block(block)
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
        # 旧语义落点镜像到引擎：底高 = 槽内板面（0.006）或台面（0），此后物理接管
        block.z = self.tray.plate.thickness if slot_color is not None else 0.0
        self._sync_block_to_engine(block)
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
        """按吸附时记录的相对关系，把持有方块位姿同步到当前吸嘴尖（随法兰位姿推算）。

        旧语义（04/05 票引擎化接管）：方块直立随吸嘴尖走；同步结果镜像到引擎刚体，
        保证 snapshot/renderer 从引擎读到的位姿与解析跟随一致。
        """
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
        # 被吸方块底高 = 吸嘴尖 z − 边长（顶面贴吸嘴），镜像到引擎
        block.z = tip[2] - block.edge
        self._sync_block_to_engine(block)

    # ---------- 布局 ----------

    def randomize_layout(self, seed: int | None = None) -> None:
        """种子化随机布局：工作台位置/朝向（基座周围圆盘内，覆盖四象限）+ 方块散摆。

        传种子可完全复现；不传为真随机。使用独立的 random.Random(seed)，
        不污染全局随机源，也不消费世界级微扰流。

        3D 不重叠（ADR 0019）：方块先在台面区域做 XY 拒绝采样（中心距 ≥
        SCATTER_MIN_DISTANCE，即不重叠），底高 0 静置，再整体镜像到引擎并沉降
        RANDOMIZE_SETTLE_STEPS 步到 3D 静止态——任何初始穿透由引擎消解。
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
            block.z = 0.0
            placed.append((x, y))
        # 引擎内 3D 不重叠：整体镜像 + 沉降
        self.sync_entities_to_engine()
        self.step(RANDOMIZE_SETTLE_STEPS)

    # ---------- 快照 ----------

    def snapshot(self) -> dict:
        """可 JSON 序列化的世界状态快照（供面板状态推送与测试断言）。

        对外 JSON 字段一字不改（web 面板协议，ADR 0019 红线）：方块对外 x/y/yaw
        由引擎 3D 位姿投影得出（本方法先 refresh_block 从引擎投影回缓存），
        不新增 z/翻倒等字段——内部信息如需展示走 sim 自有面板内部通道。
        """
        self._sync_holding()
        flange = self.toolhead.flange
        spring = self.toolhead.spring
        # 方块位姿从引擎投影（引擎是权威）：refresh 保证对外 x/y/yaw 与引擎一致
        for block in self.blocks:
            self.refresh_block(block)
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
