# SPDX-License-Identifier: Apache-2.0
"""仿真世界核心 SimWorld（纯 Python 数据模型，无 I/O、无 asyncio）。

供渲染器 / TCP 服务 / Web 面板三方复用。坐标约定见 docs/design/coordinate-system.md：
- 基坐标系原点在基座中心底面 (0, 0, 0)，米；
- 工作台局部系与基坐标系之间为纯 yaw 平面刚体变换；
- 方块/托盘/任务卡位姿挂工作台局部系，法兰位姿在基坐标系。

物理引擎（ADR 0019，issue #444）：SimWorld 持有 PhysicsWorld，引擎是位姿与碰撞的
唯一权威——方块/托盘板（Plate）在引擎内建刚体，实体对象是引擎刚体的视图：对外
x/y/yaw 由引擎 3D 位姿投影得出（snapshot 协议字段一字不改），Block.z = 底高。
写入（裁判拖动/release/randomize）镜像到引擎（set_pose）；读取（snapshot/renderer）
从引擎投影。工具头（法兰 mocap 运动学体 + 吸盘弹簧滑块，票 04）由 move_flange
驱动，吸嘴尖位姿与弹簧压缩量由引擎给出；grip/release 为**泵开关模型（issue #508）**：
grip = 开泵 + 立即评估一次吸附判定，release = 关泵（持有则解焊沉降落定）。吸附判定
数据源 = 引擎（接触 + 投影圆包含几何规则，判定+吸附收敛在 `_evaluate_suction` 一处），
判定通过后在吸盘弹簧滑块体与方块刚体间建 weld 约束（票 05）——被吸方块随动/参与
碰撞由引擎承担，旧手工簿记 _sync_holding 已退役（仓库无第二份「被吸方块跟随」逻辑）。
release 删 weld 自由落体沉降后判定落点。

对外快照 snapshot() 字段一字不改（web 面板协议红线）；Web 面板的内部通道由
panel_view() 提供——引擎 3D 位姿（z/四元数，含翻倒）与几何尺寸表直喂前端，
前端纯渲染 + 事件回传，不自建平行世界模型。

重物化（rematerialize，issue #485）：工具头安装参数（编译期烘焙进引擎 slide 关节）
运行时调节的唯一通道——带着现有世界状态整体重建引擎场景（读全 3D 位姿 → 新参数
重建 → 写回 → 持有中方块重焊 → 沉降），调参不得改变除工具头几何外的世界状态；
裁判 reset 复用此路径（reset_to_default，从 default_world() 状态重物化；mount
缺省保持当前安装参数，不回退内置占位，#1165）。

布局存档应用（issue #507）：`apply_layout` 把 LayoutData（静止世界快照，由
store/layout_store 序列化层产出）纯数据应用到实体并镜像引擎——翻倒方块基系 3D 位姿
set_pose 直写（不调 sync_entities_to_engine，避免缓存重镜像毁掉翻倒姿态），
落槽 state 由落点几何再推导（不持久化）。世界层保持无 I/O：文件读写只住在
store/layout_store，本模块只吃 LayoutData 纯数据。
"""

from __future__ import annotations

import math
import random
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from robot_protocol.limits import AUBO_I5_WORK_RADIUS_M
from robot_protocol.pose import RobotPose, quaternion_multiply, quaternion_to_rotation_matrix, rpy_to_quaternion
from simulator.physics.ticker import PhysicsTicker
from simulator.physics.world import ContactReport, PhysicsWorld
from simulator.render.snapshot import (
    BlockSnapshot,
    CardSnapshot,
    GeometrySnapshot,
    ToolheadSnapshot,
    TraySnapshot,
    WorldRenderSnapshot,
)
from simulator.world import coords
from simulator.world.entities import (
    CARD_HALF_X,
    CARD_HALF_Y,
    CARD_Z,
    EXTRA_BLOCK_COLORS,
    TRAY_SLOT_HALF,
    Block,
    BlockColor,
    BlockState,
    LayoutData,
    TaskCard,
    ToolHead,
    Tray,
    Workbench,
    validate_block_height,
)
from simulator.world.errors import SimulatorError, WorkRadiusExceededError
from simulator.world.spring import (
    SUCTION_CUP_HALF_HEIGHT,
    SUCTION_SPRING_DAMPING,
    SUCTION_SPRING_STIFFNESS,
    SUCTION_TIP_RADIUS,
    SuctionSpring,
)

if TYPE_CHECKING:
    from simulator.config.mount import CollisionLimits, ToolheadMount

# ---------- 分区一览（SimWorld 类内 7 个注释分区；区号即各分区注释行前缀，
#              「行范围」含两端、随代码移动同步更新） ----------
# [1] 物理引擎场景（ADR 0019：实体 = 引擎刚体的视图）                      L257-505
# [2] 重建（issue #485：#485 工具头安装参数；#1422 方块高度——构造期烘焙参数
#     变化同经清空重建路径）                                                 L506-660
# [3] 坐标换算（工作台局部系 ↔ 基坐标系，纯 yaw 平面刚体变换，委托 coords）    L635-660
# [4] 运动与抓放                                                     L661-850
# [5] 姿态人工干预（issue #503：扶正 + 对象 yaw 步进）                     L851-979
# [6] 布局                                                           L980-1066
# [7] 快照                                                           L1067-1269

# AUBO-i5 工作半径（米）：法兰目标位姿到基座原点的距离上限——常量单一实现于
# robot_protocol.limits（与 Agent 侧扫点可达性预检共用，issue #632）
WORK_RADIUS = AUBO_I5_WORK_RADIUS_M
# 工作台面高度（基坐标系 z，米）：工作台位姿只有平面分量，台面即 z=0 平面
TABLE_SURFACE_Z = 0.0
# 工作台半边长（米，issue #503）：工作台渲染范围与隐形围栏边界的单一来源——
# 台面渲染四边形与物理围栏（隐形墙）共用此常量；渲染器从本模块读（renderer 依赖
# world 而非反向），panel_view 的 geometry 表直接读本模块常量（#526 断环后不再涉及 renderer）。
TABLE_HALF_EXTENT = 0.6
# 隐形围栏（issue #503）：工作台边缘恒启用的不可见物理墙——墙内侧面围成以工作台
# (x,y) 为中心、随 yaw 旋转、半边长 TABLE_HALF_EXTENT 的正方形，对方块与托盘板生效，
# 工具头不受影响（contype/conaffinity 隔离，见 physics.add_wall）。墙高/厚为引擎建模常量。
FENCE_WALL_HEIGHT = 0.4
FENCE_WALL_THICKNESS = 0.01
# 墙体中心离边界的偏移（issue #1092）：边界外半墙厚——墙内侧面贴 ±TABLE_HALF_EXTENT
# 渲染边界。拖拽钳制（clamp_point_to_fence）把对象 footprint 外缘钳到渲染边界，写入
# 位姿与墙体零穿透（此前墙中心压在边界上，对象外缘穿入墙 5mm，软接触下一 tick 把
# 对象弹开 ~13mm，裁判看到的落点与引擎沉降后的真实位置不一致）。
FENCE_WALL_OFFSET = TABLE_HALF_EXTENT + FENCE_WALL_THICKNESS / 2.0
# 墙体引擎名 → 墙体中心的工作台局部系坐标（±X/±Y 四条边）。墙体名的唯一数据源：
# 建墙（_build_fence）与位姿同步（_sync_fence_to_engine）都从这里取墙体名与位置，
# 全仓库无第二处墙体名簿记；墙尺寸由墙所在轴推导（见 _build_fence）。
FENCE_WALL_BODIES: dict[str, tuple[float, float]] = {
    "fence_wall_px": (FENCE_WALL_OFFSET, 0.0),
    "fence_wall_nx": (-FENCE_WALL_OFFSET, 0.0),
    "fence_wall_py": (0.0, FENCE_WALL_OFFSET),
    "fence_wall_ny": (0.0, -FENCE_WALL_OFFSET),
}
# release 删 weld 后给方块自由落体/沉降的引擎步数（500 步 = 1s 仿真）：
# 从 hover 高度（~0.2m）松手落地 + 静止足够（自由落体 0.17s ≈ 85 步，余量给弹跳/滑动）
RELEASE_SETTLE_STEPS = 500
# 泵关脱附余量（米）：release 解焊后引擎侧法兰抬离量 = 当前压缩量 + 本余量——
# 建模真实「泵关→密封即刻失效→残压泄放→臂上升带走杯唇」的耦合断开（#1939
# 用户实测澄清：完全接触后释放从不沿杆推块）。不触 toolhead.flange 簿记
# （GETPOSE 读簿记），业务下一 move 命令自然接管引擎 mocap。无此脱附则压着
# 释放时沉降步里块被压缩弹簧沿斜轴多推 ~0.7mm（实机从未观测的假动作）。
RELEASE_SEAL_BREAK_M = 0.001
# rematerialize 重建后写回位姿再沉降的引擎步数（500 步 = 1s 仿真，与 release/randomize
# 沉降同量级）：重建前若世界处于静止态，写回即稳定，沉降是消解微小初始不一致的余量；
# reset 复用重物化路径时传 0（恢复精确默认布局——对外 snapshot 字段口径与
# default_world() 构造态逐位一致；**方块高度保持当前值不还原**，#1422，与 edge/mount
# 同语义，默认可经面板「重置为档案值」恢复）
REMATERIALIZE_SETTLE_STEPS = 500
# yaw 步进档位（度，issue #503）：±5 / ±45 两档，前端按钮档位、服务端单一校验源
YAW_STEP_STOPS = frozenset({5.0, -5.0, 45.0, -45.0})
# 骑板方块判定容差（米，issue #549）：「方块底面贴板面」判定的 z 容差——方块静置板面时
# z 精确等于 Plate.thickness（引擎位姿投影），容差只吸收引擎微小浮点/沉降噪声（实测
# ~1e-5 级）。注意该容差必须小于板厚：台面方块底面 z=0 与板面差仅 plate.thickness
# = 2.6mm（2026-09-27 实测），容差越过板厚即把台面方块误收成骑板；取 1e-3 =
# 噪声的 100 倍吸收、距台面判别边界留 1.6mm 裕度（旧值 5e-3 配 6mm 板厚退役）。
TRAY_RIDE_Z_TOL = 1e-3
# 翻倒判定容差（弧度，issue #1091）：`set_block_pose` 依引擎 roll/pitch 判断方块是否翻倒
# ——直立块 roll/pitch ≈ 0（引擎噪声 ~1e-6），躺倒块（落面接触）roll 或 pitch = ±π/2；
# 1e-3 清晰分隔两态且余量充足（距直立 >0.05° 即视为翻倒）。翻倒方块拖拽保持姿态
# （禁止扶正——扶正是 right_block/right_all_blocks 显式职责）。
TIP_ROLL_PITCH_EPS = 1e-3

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
# 引擎刚体名：托盘板 / 方块（方块按颜色唯一命名）/ 工具头（法兰 mocap + 吸盘弹簧滑块）
PLATE_BODY = "plate"
FLANGE_BODY = "toolhead_flange"
SUCTION_BODY = "toolhead_suction"
# move_flange 驱动工具头运动学体的沉降参数（票 04）：
# - MOVE_SETTLE_STEPS：每个 mocap 子步后的引擎沉降步数 = 一个 20Hz 插值间隔
#   （50ms 仿真），弹簧随法兰位姿到平衡；
# - MOVE_MAX_POS_STEP：mocap 单子步最大位移（米）。位移超过它时 move_flange 把
#   法兰位姿细分多个子步逐步下沉，每子步给弹簧 25 步沉降时间——避免一次性深穿透
#   把轻量刚体（方块）弹飞。5mm 对直上直下（机器人 movel(hover)→DESCEND 口径）稳定；
#   斜向深穿透方块时需更小子步（2mm），但抓放下压一律垂直进行（test 助手 _descend_to
#   与 net/robot_server 同口径），故 5mm 足够。
MOVE_SETTLE_STEPS = 25
MOVE_MAX_POS_STEP = 0.005
# 运动碰撞钳制（issue #444 票 06）：主动体（吸盘/被吸方块）参与的接触中，接触法向
# 与吸盘轴向点积绝对值超过本值视为「轴向接触」（由弹簧压缩吸收的预期内接触）；
# 低于视为侧向撞击（碰撞）。0.7 ≈ 法向与轴夹角 < 45°——方块顶面/台面/板面的
# 垂直接触法向竖直（|dot|≈1）必豁免，侧壁撞击法向水平（|dot|≈0）必判定碰撞。
MOTION_COLLISION_AXIAL_COS = 0.7


@dataclass(frozen=True)
class ReleaseResult:
    """放下方块的结果。落点为引擎自由沉降后的工作台局部系坐标（无人工微扰，#508）。"""

    block_color: BlockColor
    x: float
    y: float
    yaw: float
    slot_color: BlockColor | None  # 落入槽的颜色；未落槽为 None
    color_matched: bool | None  # 方块色与槽色是否一致；未落槽为 None。允许放错颜色。


@dataclass(frozen=True)
class MotionCollision:
    """运动插值钳制判定结果（issue #444 票 06）。

    - bodies：参与碰撞的实体名（引擎几何名：toolhead_suction / block_<color> /
      plate / table，去重排序）；
    - max_penetration：碰撞接触中的最大穿透深度（米）；
    - max_force：碰撞接触中的最大法向接触力（牛）；
    - over_limit：是否超限（穿透或力超过 CollisionLimits 阈值）。超限只落 sim
      内部日志（含双方实体/量值/仿真时间），不回任何协议错误码（ADR 0019 决策 5）。
    """

    bodies: tuple[str, ...]
    max_penetration: float
    max_force: float
    over_limit: bool


def clamp_point_to_fence(
    x: float,
    y: float,
    half_x: float,
    half_y: float,
    extent: float = TABLE_HALF_EXTENT,
) -> tuple[float, float]:
    """拖拽钳制纯函数（issue #503）：把工作台局部系落点钳到围栏内（对象整体留在围栏内）。

    围栏 = 以工作台为中心、随 yaw 旋转、半边长 extent 的正方形；落点本身已是工作台
    局部系坐标（拖拽端点 POST 载荷约定），而围栏在局部系里正是轴对齐正方形
    [−extent, extent]²，故钳制 = 每轴独立钳到 [−extent + half, extent − half]
    （对象半尺寸内缩），无需工作台位姿——纯 yaw 刚体变换下「局部系轴对齐正方形 ⇔
    基系正方形」严格成立。方块用各自半边长 edge/2（按块取，#1421）、托盘板用
    Plate.half_x/half_y、任务卡用 CARD_HALF_X/Y（尺寸单一数据源在实体/既有常量，
    不复制数字）。
    前端随后复用同一语义做即时反馈（以前端子代理镜像实现为准、服务端为权威）。
    """
    lo_x, hi_x = half_x - extent, extent - half_x
    lo_y, hi_y = half_y - extent, extent - half_y
    return (min(max(x, lo_x), hi_x), min(max(y, lo_y), hi_y))


class SimWorld:
    """仿真世界：基座原点 + 工作台 + 工具头 + 方块（六块或九块，#1421）+ 托盘 + 任务卡×2。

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
        collision_limits: CollisionLimits | None = None,
    ) -> None:
        self.base_origin = (0.0, 0.0, 0.0)
        self.workbench = workbench
        self.toolhead = toolhead
        self.blocks = blocks
        self.tray = tray
        self.task_cards = task_cards
        # 物理引擎（ADR 0019）：位姿/碰撞的唯一权威；由调用方可注入（测试/定制场景），
        # 缺省自建。常驻后台演进由 PhysicsTicker 承担（默认不启动，runner 启动时 start）。
        self.physics = physics if physics is not None else PhysicsWorld(seed=seed)
        # 泵开关簿记互斥（issue #508）：后台 ticker 线程与 asyncio 线程并发判定/开关的
        # 簿记锁；引擎操作本身由 PhysicsWorld 内部锁保护（本锁只串行化 pump_on/holding
        # 的读-改-写与 _evaluate_suction 的判定+吸附临界区）。
        self._suction_lock = threading.Lock()
        # 世界级状态锁（#923/ADR 0025）：串行化全部公开写入口与快照读取——快照
        # （render_snapshot/panel_view/snapshot）在一次持锁内读引擎真值，保证单帧
        # 位姿不撕裂；锁序固定 state lock → _suction_lock → PhysicsWorld 内部锁
        # （反向路径不存在，无死锁；RLock 允许公开方法内部复用）。
        self._state_lock = threading.RLock()
        # 后台 tick 每周期步进后回调世界层持续语义（泵开期间持续吸附判定，issue #508）
        self._ticker = PhysicsTicker(self.physics, on_step=self._evaluate_suction)
        # 运动碰撞钳制超限阈值（issue #444 票 06）：缺省取内置默认，可注入小阈值
        # 供测试触发超限事件（见 check_motion_collision）。
        # CollisionLimits 延迟导入：解 config.mount ⟲ world 包环（issue #527）——
        # config.mount 在 import 区引用 world.entities.CAMERA_DX_DEFAULT，world 包
        # 初始化不得反向模块级依赖 config.mount 符号，类型在运行时取。
        if collision_limits is not None:
            self.collision_limits = collision_limits
        else:
            from simulator.config.mount import CollisionLimits

            self.collision_limits = CollisionLimits()
        self._build_physics_scene()
        self._place_initial_poses()

    # ---------- [1] 物理引擎场景（ADR 0019：实体 = 引擎刚体的视图） ----------

    def _build_physics_scene(self) -> None:
        """在引擎内建场景：z=0 台面 ground plane + 托盘板刚体 + 每方块一刚体 + 工具头。

        工作台台面 = 引擎 z=0 平面（与 TABLE_SURFACE_Z 口径一致）；板尺寸读
        Plate 实体（单一数据源）；方块半尺寸 = (edge/2, edge/2, height/2)（按块取：
        边长 #1421、高度 #1422——盒体尺寸构造期烘焙，高度变化经
        `apply_block_heights` 重建场景生效）。
        工具头（票 04，ADR 0019 决策 7）：法兰 = mocap 运动学体（由 move_flange
        外部位姿驱动，不受动力学影响），吸盘 = 其下弹簧滑块子体（沿吸盘轴滑动，
        携带 9mm 唇边圆柱碰撞体，关节带线性弹簧刚度/阻尼与行程限位）。弹簧
        参数映射（rest_length/max_compression/stiffness/damping）见
        `simulator/world/spring.py` docstring（min_seal 密封门槛已退役，issue #508）。
        隐形围栏（issue #503）：方块与托盘板 conaffinity=3（位 0 + 位 1）——位 1
        与围栏墙体（WALL_COLLISION=2）接触；工具头/台面保持默认 (1,1) 不与墙接触。
        """
        self.physics.add_plane("table", size=(0.5, 0.5, 0.01))
        plate = self.tray.plate
        self.physics.add_box(PLATE_BODY, size=(plate.half_x, plate.half_y, plate.thickness / 2.0), conaffinity=3)
        for block in self.blocks:
            self.physics.add_box(
                self.block_body(block),
                size=(block.edge / 2.0, block.edge / 2.0, block.height / 2.0),
                conaffinity=3,
            )
        self._build_toolhead()
        self._build_fence()

    def _build_fence(self) -> None:
        """在引擎内建隐形围栏：工作台边缘四堵墙（mocap 运动学体 + 盒几何）。

        边界 = 工作台局部系 ±TABLE_HALF_EXTENT 的正方形：墙中心在边界外半墙厚处
        （FENCE_WALL_BODIES，issue #1092），墙内侧面贴渲染边界——钳制写入的对象
        footprint 外缘到边界即与墙体零穿透。墙伸展半长 = 边界 + 半墙厚：相邻墙在
        四角恢复重叠（墙中心外移后若墙长仍只到边界，四角仅对角接触、留角缝）。
        墙体名与局部坐标单一数据源在 FENCE_WALL_BODIES，尺寸由墙所在轴推导。位姿随
        工作台 x/y/yaw 同步（_sync_fence_to_engine，墙由 set_mocap 驱动）。墙体不可见
        是天然的（软渲染器与 three.js 都不渲染物理 geom，无需隐藏逻辑），panel_view
        不新增墙的表达。
        """
        extent = TABLE_HALF_EXTENT
        half_t = FENCE_WALL_THICKNESS / 2.0
        half_h = FENCE_WALL_HEIGHT / 2.0
        span = extent + half_t
        for body, (lx, ly) in FENCE_WALL_BODIES.items():
            # 墙沿伸展轴 = 中心所在轴：±X 墙（ly=0）沿 Y 伸展、±Y 墙（lx=0）沿 X 伸展
            if ly == 0.0:
                size = (half_t, span, half_h)
            else:
                size = (span, half_t, half_h)
            self.physics.add_wall(body, size=size)
        self._sync_fence_to_engine()

    def _sync_fence_to_engine(self) -> None:
        """隐形围栏随工作台位姿同步：四堵墙贴在工作台局部系边界（±offset, 0)/(0, ±offset)。

        工作台 x/y/yaw 的写入统一走 sync_entities_to_engine（拖拽/裁判随机/重物化），
        本方法在其内被调，围栏位姿与工作台变换永远一致——无第二处手工簿记。
        墙体局部坐标 → 基系复用 table_to_base（纯 yaw 刚体变换的唯一实现）；
        墙体朝向 = 工作台系直立四元数（_table_upright_quaternion，与扶正同源）。
        """
        half_h = FENCE_WALL_HEIGHT / 2.0
        qw, qx, qy, qz = self._table_upright_quaternion()
        for body, (lx, ly) in FENCE_WALL_BODIES.items():
            bx, by = self.table_to_base(lx, ly)
            self.physics.set_mocap(body, RobotPose(x=bx, y=by, z=half_h, qw=qw, qx=qx, qy=qy, qz=qz))

    def _build_toolhead(self) -> None:
        """在引擎内建模工具头：法兰 mocap + 吸盘弹簧滑块（参数来自 ToolHead.spring）。

        安装几何（ADR 0018）：安装点 = 法兰局部 (0,0,mount_drop)，吸盘轴 = 局部 +Z
        经倾角 (tilt_sx, tilt_sy) 旋转后的 axis_local；qpos=0 时吸嘴尖（体原点）=
        安装点 + 轴·rest_length。圆柱碰撞体柱轴 = −axis_local（自吸嘴尖指向安装点），
        柱底（唇边）= 吸嘴尖，柱高 = 2·SUCTION_CUP_HALF_HEIGHT（= rest_length 量级，
        与面板画的吸盘柱一致）。
        """
        spring = self.toolhead.spring
        axis = spring.axis_local()
        mount = spring.mount_point_local()
        half = SUCTION_CUP_HALF_HEIGHT
        ref_pos = (
            mount[0] + axis[0] * spring.rest_length,
            mount[1] + axis[1] * spring.rest_length,
            mount[2] + axis[2] * spring.rest_length,
        )
        # 圆柱几何：柱轴 +Z 转到 −axis_local；几何中心 = 体原点 − axis_local·half
        geom_pos = (-axis[0] * half, -axis[1] * half, -axis[2] * half)
        geom_quat = quaternion_multiply(rpy_to_quaternion(spring.tilt_sx, spring.tilt_sy, 0.0), (0.0, 1.0, 0.0, 0.0))
        self.physics.add_mocap(FLANGE_BODY, pose=self.toolhead.flange)
        self.physics.add_spring_slider(
            SUCTION_BODY,
            FLANGE_BODY,
            axis,
            ref_pos=ref_pos,
            ref_quat=(1.0, 0.0, 0.0, 0.0),
            geom_size=(SUCTION_TIP_RADIUS, half, 0.0),
            geom_pos=geom_pos,
            geom_quat=geom_quat,
            range_=(-spring.max_compression, 0.0),
            stiffness=SUCTION_SPRING_STIFFNESS,
            damping=SUCTION_SPRING_DAMPING,
        )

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
        """方块刚体镜像到引擎：由缓存 x/y/yaw/z（工作台局部系）转基系直立位姿。

        z = 底高，直立质心 z = 底高 + **半高**（#1422：高度≠边长时质心偏移随
        height 走，顶面 = z + height）。
        """
        bx, by = self.table_to_base(block.x, block.y)
        yaw = self.table_yaw_to_base(block.yaw)
        qw, qx, qy, qz = rpy_to_quaternion(0.0, 0.0, yaw)
        self.physics.set_pose(
            self.block_body(block),
            RobotPose(x=bx, y=by, z=block.z + block.height / 2.0, qw=qw, qx=qx, qy=qy, qz=qz),
        )

    def refresh_block(self, block: Block) -> None:
        """从引擎读方块 3D 位姿投影回缓存（x/y/yaw 工作台局部系，z = 底面最低点）。"""
        pose = self.block_pose(block)
        lx, ly = self.base_to_table(pose.x, pose.y)
        block.x, block.y = lx, ly
        block.yaw = self.base_yaw_to_table(pose.rz)
        block.z = self._box_min_corner_z(pose, block.edge / 2.0, block.edge / 2.0, block.height / 2.0)

    @staticmethod
    def _half_extent_z(pose: RobotPose, half_x: float, half_y: float, half_z: float) -> float:
        """任意姿态盒体的质心到最低角点的 z 距离：Σ|R 第三行|·半尺寸（#1422 非立方体支撑）。

        R 第三行经 quaternion_to_rotation_matrix（robot_protocol/pose.py 公共实现）取。
        直立（R=I）时退化为 half_z；立方体退化 = half·Σ|R 第三行|（既有半边长口径）；
        高度≠边长的盒体翻倒时按各轴投影加权（层叠物体落面高度的通用解算）。
        """
        rot = quaternion_to_rotation_matrix(pose.qw, pose.qx, pose.qy, pose.qz)
        return float(abs(rot[2, 0]) * half_x + abs(rot[2, 1]) * half_y + abs(rot[2, 2]) * half_z)

    @staticmethod
    def _box_min_corner_z(pose: RobotPose, half_x: float, half_y: float, half_z: float) -> float:
        """直立/翻倒盒体的最低角点 z（底面接触面高度）：c_z − Σ|R 第三行|·半尺寸（委托
        `_half_extent_z`，单一投影和实现）。静置台面/板面的底面高度由此反推。"""
        return float(pose.z - SimWorld._half_extent_z(pose, half_x, half_y, half_z))

    def _points_on_plate(self, points: tuple[tuple[float, float], ...]) -> bool:
        """工作台局部系点集中是否存在点落在托盘板矩形内（含托盘 yaw 的旋转判定）。

        点 → 板判定唯一实现：`_rest_z_for_xy`（单点）与 `_rest_z_for_block`
        （footprint 四角）共用，不复制坐标变换；点先经 `coords.base_to_table`
        转入托盘局部系（2D yaw 刚体变换单一实现），再作半边长矩形判定
        （half_x ≠ half_y 非正方形，不适用 coords.xy_within_square）。
        """
        plate = self.tray.plate
        for px, py in points:
            tx, ty = coords.base_to_table(self.tray.x, self.tray.y, self.tray.yaw, px, py)
            if abs(tx) <= plate.half_x and abs(ty) <= plate.half_y:
                return True
        return False

    def _rest_z_for_xy(self, x: float, y: float) -> float:
        """工作台局部系点 (x, y) 应停靠的底面高度：板面 Plate.thickness，否则台面 0。

        点判定（不含对象尺寸）：骑板方块收集（set_tray_pose，#549「中心在板矩形内」
        语义）使用；方块落高的 footprint 判定见 `_rest_z_for_block`。
        """
        plate = self.tray.plate
        return plate.thickness if self._points_on_plate(((x, y),)) else 0.0

    def _rest_z_for_block(self, x: float, y: float, yaw: float, half: float) -> float:
        """方块（中心 x/y、朝向 yaw、半边长 half，工作台局部系）应停靠的底面高度。

        按整块 footprint 与板矩形是否相交判定（issue #1092）：方块中心在板外但
        footprint 压住板边时，底面写板面高度而非台面 0——此前点判定把压边方块写
        z=0，与板体（占 z∈[0, thickness]）穿透整个板厚，物理沉降把方块横向弹开。
        相交判定 = 方块四角（自身 yaw 旋转）任一在板矩形内，或板四角任一在方块
        footprint 内（板角顶入方块底面的反向构型）；小方块 vs 大板下该组条件完备
        （十字交叉构型要求板边穿过整个方块，几何上不可达）。
        """
        plate = self.tray.plate
        # 方块四角（自身 yaw 旋转）：角点 = 方块局部系 ±half 经纯 yaw 刚体变换（委托 coords）
        corners = tuple(
            coords.table_to_base(x, y, yaw, sx * half, sy * half)
            for sx, sy in ((1.0, -1.0), (1.0, 1.0), (-1.0, 1.0), (-1.0, -1.0))
        )
        # 板四角：托盘局部系 ±(half_x, half_y) 经纯 yaw 刚体变换（委托 coords）
        plate_corners = tuple(
            coords.table_to_base(self.tray.x, self.tray.y, self.tray.yaw, sx * plate.half_x, sy * plate.half_y)
            for sx in (-1.0, 1.0)
            for sy in (-1.0, 1.0)
        )
        if self._points_on_plate(corners):
            return plate.thickness
        return (
            plate.thickness
            if any(
                coords.xy_within_square(math.cos(yaw), math.sin(yaw), pcx - x, pcy - y, half)
                for pcx, pcy in plate_corners
            )
            else 0.0
        )

    def step(self, n: int = 1) -> None:
        """推进引擎 n 个内部步长（同步，测试直接驱动），把方块位姿投影回实体缓存，
        并在泵开未持有时执行持续吸附判定（issue #508，判定+吸附在 `_evaluate_suction`）。"""
        with self._state_lock:
            self.physics.step(n)
            for block in self.blocks:
                self.refresh_block(block)
            self._evaluate_suction()

    @property
    def ticker(self) -> PhysicsTicker:
        """常驻后台步进驱动（默认不启动；runner 启动时 start，测试用 step() 同步驱动）。"""
        return self._ticker

    def set_block_pose(self, block: Block, x: float, y: float, yaw: float) -> None:
        """裁判/引擎共用的方块位姿写入（工作台局部系）：镜像到引擎并重判落槽状态。

        yaw 仅对直立方块生效：直立块按给定 yaw 摆直立（既有语义）；**翻倒块
        （引擎 roll/pitch 非零）保持翻倒姿态、只平移 XY**——yaw 参数对翻倒块不生效
        （缓存 yaw 是引擎四元数投影出的半任意 rz，无独立意义；扶正是
        right_block/right_all_blocks 显式职责），对齐 set_tray_pose/apply_layout
        的「翻倒保持」语义（issue #1091）。底高按方块 footprint 与板矩形相交判定
        （`_rest_z_for_block`，issue #1092：压板边的方块落板面高度，与板体零穿透），
        翻倒块同用（落面贴台面 0 / 板面 thickness），与 web 面板拖拽同一语义
        （set_block_pose 后 snapshot/renderer 从引擎读到同一位置）。
        """
        with self._state_lock:
            pose = self.block_pose(block)
            block.x, block.y, block.yaw = x, y, yaw
            block.z = self._rest_z_for_block(x, y, yaw, block.edge / 2.0)
            if abs(pose.rx) < TIP_ROLL_PITCH_EPS and abs(pose.ry) < TIP_ROLL_PITCH_EPS:
                # 直立：按给定 yaw 镜像直立位姿（既有路径，语义不变）
                self._sync_block_to_engine(block)
            else:
                # 翻倒保持：姿态四元数保引擎值、只平移 XY（禁止扶正）；底高已按
                # footprint 重算，中心 z = 底高 + 半尺寸 z 投影（#1422 非立方体：
                # 各轴半尺寸按 |R 第三行| 加权，不再是「底高 + 半边长」）
                bx, by = self.table_to_base(block.x, block.y)
                q = pose.quaternion
                center_z = block.z + self._half_extent_z(pose, block.edge / 2.0, block.edge / 2.0, block.height / 2.0)
                self.physics.set_pose(
                    self.block_body(block),
                    RobotPose(x=bx, y=by, z=center_z, qw=q[0], qx=q[1], qy=q[2], qz=q[3]),
                )
            slot_color = self.tray.slot_at(x, y)
            block.state = BlockState.IN_SLOT if slot_color is not None else BlockState.ON_TABLE

    def set_tray_pose(self, x: float, y: float, yaw: float) -> None:
        """托盘位姿写入（工作台局部系）：板上接触方块钢体随动（摩擦力简化等效，issue #549）。

        与 set_block_pose 同属「位姿写入」语义区。判定为「骑板方块」的板上方块随托盘
        做刚体固连随动：先按**旧位姿**收集骑板方块（① 非 GRIPPED；② 中心在托盘板
        矩形内——复用 `_rest_z_for_xy` 判定（返回 thickness 即矩形内），禁止复制几何
        判定代码；③ 底面贴板面 `abs(z − thickness) ≤ TRAY_RIDE_Z_TOL`），并把引擎 3D
        位姿（含翻倒姿态）缓存；随后写托盘位姿并镜像板体到引擎，逐骑板方块把相对托盘
        旧中心的向量绕 Δyaw 旋转、叠到新托盘中心（工作台局部系 → 基系写回），姿态
        四元数左乘 Rz(Δyaw)（Δyaw 基系=局部系，`table_yaw_to_base` 纯加法），**z 保持
        引擎原值**——翻倒方块保持翻倒姿态（禁止扶正）；最后 `refresh_block` 刷新缓存并
        按 `tray.slot_at` 重判 IN_SLOT/ON_TABLE。持有中方块（GRIPPED）不随动。

        托盘位姿变化只发生在工作台局部系内、不改变「工作台局部系 ↔ 基系」变换（工作台
        不动），故只需 `_sync_plate_to_engine` 镜像板体，**不需要** `sync_entities_to_engine()`
        整体重镜像与围栏同步（围栏只随工作台）。
        """
        with self._state_lock:
            plate = self.tray.plate
            old_x, old_y, old_yaw = self.tray.x, self.tray.y, self.tray.yaw
            # 1) 按旧位姿收集骑板方块并缓存引擎 3D 位姿（含翻倒姿态）
            riders: list[tuple[Block, RobotPose]] = []
            for block in self.blocks:
                if block.state is BlockState.GRIPPED:
                    continue  # 持有中不随动（即使悬在板上方）
                if abs(block.z - plate.thickness) > TRAY_RIDE_Z_TOL:
                    continue  # 底面未贴板面（台面上或悬空）不随动
                if self._rest_z_for_xy(block.x, block.y) != plate.thickness:
                    continue  # 中心不在托盘板矩形内（复用既有判定，不复制几何代码）
                riders.append((block, self.block_pose(block)))
            # 2) 写托盘位姿并镜像板体到引擎
            self.tray.x, self.tray.y, self.tray.yaw = x, y, yaw
            self._sync_plate_to_engine()
            # 3) 逐骑板方块刚体随动变换写回
            delta = yaw - old_yaw
            rz_q = rpy_to_quaternion(0.0, 0.0, delta)
            c, s = math.cos(delta), math.sin(delta)
            for block, pose in riders:
                # 局部系 ↔ 基系为纯 yaw 平面刚体变换；相对托盘旧中心向量旋转 Δyaw 后叠到新中心
                bx, by = self.base_to_table(pose.x, pose.y)
                dx, dy = bx - old_x, by - old_y
                new_bx, new_by = self.table_to_base(x + c * dx - s * dy, y + s * dx + c * dy)
                q = quaternion_multiply(rz_q, (pose.qw, pose.qx, pose.qy, pose.qz))
                self.physics.set_pose(
                    self.block_body(block),
                    RobotPose(x=new_bx, y=new_by, z=pose.z, qw=q[0], qx=q[1], qy=q[2], qz=q[3]),
                )
                # 刷新缓存（局部系 x/y/yaw + 底高）并按新托盘位姿重判落槽状态
                self.refresh_block(block)
                slot_color = self.tray.slot_at(block.x, block.y)
                block.state = BlockState.IN_SLOT if slot_color is not None else BlockState.ON_TABLE

    def sync_entities_to_engine(self) -> None:
        """把当前实体缓存位姿全部镜像到引擎（工作台/托盘/方块位姿变更后调用）。

        工作台 x/y/yaw 变化会改变「工作台局部系 ↔ 基系」变换，故须整体重镜像；
        隐形围栏随工作台位姿同步（_sync_fence_to_engine）——工作台拖拽/裁判随机/
        重物化等全部写入点都经本方法收敛，围栏位姿无第二处簿记。
        """
        with self._state_lock:
            self._sync_plate_to_engine()
            for block in self.blocks:
                self._sync_block_to_engine(block)
            self._sync_fence_to_engine()

    # ---------- [2] 运行时重建（issue #485 工具头安装参数重物化 + #1165 运行态读取；
    #                #1422 方块高度——构造期烘焙几何容器运行时变化经清空重建） ----------

    def current_mount(self) -> ToolheadMount:
        """当前运行态工具头安装参数（ToolHead 相机六参数 + SuctionSpring 吸盘四参数
        → ToolheadMount，#1165 自 web/routes/mount.py 下沉，全仓唯一映射）。

        面板调参回显/保存写回/部分调参合并与 reset 的「保持当前安装参数」共用本
        读取。无锁（字段级读取，与 web 面板 GET 同步语义；reset 在 _state_lock
        持锁内调用，本方法不可再抢该锁）。ToolheadMount 延迟导入同 layout.py
        （config.mount ⟲ world 包环，issue #527）。
        """
        from simulator.config.mount import ToolheadMount

        spring = self.toolhead.spring
        return ToolheadMount(
            camera_dx=self.toolhead.camera_dx,
            camera_dy=self.toolhead.camera_dy,
            camera_dz=self.toolhead.camera_dz,
            camera_rx=self.toolhead.camera_rx,
            camera_ry=self.toolhead.camera_ry,
            camera_rz=self.toolhead.camera_rz,
            suction_mount_drop=spring.mount_drop,
            suction_tilt_sx=spring.tilt_sx,
            suction_tilt_sy=spring.tilt_sy,
            suction_rest_length=spring.rest_length,
        )

    def rematerialize(
        self, mount: ToolheadMount | None = None, *, settle_steps: int = REMATERIALIZE_SETTLE_STEPS
    ) -> None:
        """带着现有世界状态整体重建引擎场景（重物化，issue #485）。

        流程：重建前从引擎逐刚体读全 3D 位姿（方块含翻倒姿态——`block_pose` 公开读数、
        托盘板、法兰 mocap、吸盘弹簧压缩量）→ 持有中方块先解焊 → 应用新安装参数
        （mount=None 保留当前参数，即同参重建）→ 清空引擎场景并以新参数重建（复用
        `_build_physics_scene`/`_build_toolhead` 的可重入性）→ 写回全部刚体 3D 位姿
        （**不是从实体缓存重镜像**——缓存只有 x/y/yaw/z 投影，翻倒姿态会丢）与弹簧
        压缩量 → 持有中方块按当前相对位姿重焊（`physics.weld` 本就逐次重算参考位姿）
        → 沉降 settle_steps 步到稳定（重焊先于沉降，持有中方块沉降期不自由落体）。

        语义保证：调参不得改变除工具头几何外的世界状态——方块/托盘板/工作台位姿、
        持有关系、吸盘压缩状态全部保留，翻倒方块重建后不「站起来」。

        **前提：无在途运动**——运动执行器插值循环正在写引擎，重建会抽掉其脚下状态。
        执法在调用方：面板场景级写入统一经 `PanelContext.scene_write_window`
        （`MotionExecutor.exclusive_window` 持运动锁，issue #1098——「busy 快照 →
        让位 → 重建」的 await 缝隙已闭合），调参/载入端点另有运动中 409 快速失败
        （#469）；本方法只声明该前提。引擎重建在 PhysicsWorld 内部锁保护下同步
        完成，最终位姿写回是权威（并发后台 tick 的中间步进不影响重建结果）。

        mount 参数（ADR 0018）：吸盘安装参数（mount_drop/tilt_sx/tilt_sy/rest_length）
        经新 SuctionSpring 应用（参数校验沿用 SuctionSpring 构造期校验——非法倾角
        构造即抛 ValueError，校验在重建前完成，失败不改变世界状态）；相机六参数
        （camera_*，不参与引擎建模）直接写 ToolHead 字段。
        """
        with self._state_lock:
            # 1) 重建前从引擎逐刚体读全 3D 位姿（引擎是位姿唯一权威）
            plate_pose = self.physics.get_pose(PLATE_BODY)
            block_poses = [(block, self.block_pose(block)) for block in self.blocks]
            flange_pose = self.physics.get_pose(FLANGE_BODY)
            compression = self.physics.get_spring_compression(SUCTION_BODY)
            holding = self.toolhead.holding
            # 2) 应用新安装参数（先构造 SuctionSpring 完成校验，失败不改变任何状态）
            if mount is not None:
                self.toolhead.spring = SuctionSpring(
                    rest_length=mount.suction_rest_length,
                    mount_drop=mount.suction_mount_drop,
                    tilt_sx=mount.suction_tilt_sx,
                    tilt_sy=mount.suction_tilt_sy,
                )
                self.toolhead.camera_dx = mount.camera_dx
                self.toolhead.camera_dy = mount.camera_dy
                self.toolhead.camera_dz = mount.camera_dz
                self.toolhead.camera_rx = mount.camera_rx
                self.toolhead.camera_ry = mount.camera_ry
                self.toolhead.camera_rz = mount.camera_rz
            # 3) 持有中方块先解焊（重建后按当前相对位姿重焊）
            if holding is not None:
                self.physics.unweld(SUCTION_BODY, self.block_body(holding))
            # 4) 清空引擎场景并以新安装参数重建（_build_physics_scene 可重入）
            self.physics.clear_scene()
            self._build_physics_scene()
            # 5) 写回全部刚体 3D 位姿（法兰 mocap 经 set_mocap；托盘板/方块经 set_pose；
            #    吸盘经恢复压缩量 qpos）
            self.physics.set_pose(PLATE_BODY, plate_pose)
            for block, pose in block_poses:
                self.physics.set_pose(self.block_body(block), pose)
            self.physics.set_mocap(FLANGE_BODY, flange_pose)
            self.physics.set_spring_compression(SUCTION_BODY, compression)
            # 6) 持有中方块按当前相对位姿重焊（physics.weld 每次重算参考位姿）
            if holding is not None:
                self.physics.weld(SUCTION_BODY, self.block_body(holding))
            # 7) 沉降到稳定（重焊后沉降，持有方块随 weld 走不自由落体）；
            #    settle_steps=0 表示不沉降（reset 恢复精确默认布局用）
            if settle_steps > 0:
                self.step(settle_steps)

    def apply_block_heights(self, heights: Mapping[BlockColor, float]) -> None:
        """逐块高度覆盖（#1422）：更新实体 height 并重建引擎场景使新几何生效。

        add_box 的盒体半尺寸在场景构建时编译进引擎（mjGEOM_BOX size 构造期固定），
        高度变化必须清空重建——复用 rematerialize 的「读全 3D 位姿 → 重建（新盒体
        尺寸）→ 写回 → 沉降」路径：重建后位姿写回中心 z（旧几何中心），新盒体若
        穿透/悬空由沉降步消解到正确静止态（底高回贴接触面：台面 0 / 板面
        Plate.thickness），顶面 = z + height。

        校验（失败零写入）：未知颜色 SimulatorError；高度经 `validate_block_height`
        单源校验（10~60mm 量程，越界拒绝不静默钳制）；被吸盘持有的方块拒绝
        （weld 相对位姿与新几何冲突，先放下再调高）。

        与布局存档的关系（#1422 定案）：高度不进布局（布局只存摆位），本方法是
        高度进入世界块（实体 + 引擎）的唯一通道——runner 启动装配与面板调参/
        重置共用；reset_to_default **不**还原高度（与 edge/mount 同语义：几何参数
        保持当前值，恢复档案值经面板「重置为档案值」链路）。
        """
        with self._state_lock:
            # 全部校验通过才统一写入（部分非法时世界零变化）
            resolved = {
                color: validate_block_height(value, where=f"方块 {color.value} 高度")
                for color, value in heights.items()
            }
            for color in resolved:
                block = self._find_block(color)
                if block.state is BlockState.GRIPPED:
                    raise SimulatorError(f"方块 {color.value} 被吸盘持有中，先放下再调高度")
            # 无实际变化 → 零操作（启动装配读默认档案/重置回现值时不多付一次重建沉降）
            pending = {color: height for color, height in resolved.items() if self._find_block(color).height != height}
            if not pending:
                return
            for color, height in pending.items():
                self._find_block(color).height = height
            # 盒体尺寸构造期烘焙：rematerialize（同参重建）拾起新 height 并沉降落定
            self.rematerialize()

    def reset_to_default(self, mount: ToolheadMount | None = None) -> None:
        """就地重置为默认布局（裁判 reset，issue #485 吞并 D）：从 fresh default_world()
        状态重物化——把默认布局应用到现有实体，再整体重建引擎场景。

        世界对象身份不变（web app 引用注入语义不变，不替换任何实体对象）：实体仍由
        调用方持有引用，仅字段回到默认；引擎场景经 `rematerialize` 重建（复用重物化
        路径）。mount 缺省 = 保持当前安装参数（`current_mount()`，与 rematerialize
        的 None 同参语义一致，#1165）：reset 只清布局/灯态/持有/泵，不改变工具头
        安装几何——启动加载的 yaml 几何 reset 后保持，不回退到本会话从未用过的
        内置占位；显式传 mount 则整组还原到指定安装参数。
        """
        # 延迟导入：layout 模块级依赖本模块（default_world 构造 SimWorld），故本模块
        # 反向引用 layout 须在方法内延迟导入，避免模块级双向环（issue #527）。
        from simulator.world.layout import default_world

        with self._state_lock:
            if mount is None:
                mount = self.current_mount()
            # 九块模式跟随当前世界块集（#1421）：reset 是「回默认布局」——当前世界是
            # 九块则回九块默认，六块则回六块默认，不改变方块集合大小
            fresh = default_world(mount=mount, nine_blocks=self._has_extra_blocks())
            # 泵态/持有的读-改-写收进 _suction_lock（与后台 ticker 并发；锁序
            # _suction_lock → PhysicsWorld 内部锁不变，unweld 为引擎短操作留锁内）：
            # 先解除引擎遗留的 weld 绑定（若持有）并清空持有、泵回关闭——重物化前引擎
            # 不得残留约束；reset = 干净状态（issue #508 US 13）
            with self._suction_lock:
                if self.toolhead.holding is not None:
                    self.physics.unweld(SUCTION_BODY, self.block_body(self.toolhead.holding))
                self.toolhead.holding = None
                self.toolhead.pump_on = False
            # 应用默认布局/默认安装参数到现有实体（不替换对象：引用注入语义）
            self.workbench.x = fresh.workbench.x
            self.workbench.y = fresh.workbench.y
            self.workbench.yaw = fresh.workbench.yaw
            self.workbench.locked = fresh.workbench.locked
            self.toolhead.flange = fresh.toolhead.flange
            # 灯态跟随默认世界状态（默认开，issue #763）；reset 不接渲染联动——
            # 状态栏与画面若有偏差，下一次 LIGHT_ON/OFF 协议命令即自愈对齐
            self.toolhead.light_on = fresh.toolhead.light_on
            self.toolhead.camera_dx = fresh.toolhead.camera_dx
            self.toolhead.camera_dy = fresh.toolhead.camera_dy
            self.toolhead.camera_dz = fresh.toolhead.camera_dz
            self.toolhead.camera_rx = fresh.toolhead.camera_rx
            self.toolhead.camera_ry = fresh.toolhead.camera_ry
            self.toolhead.camera_rz = fresh.toolhead.camera_rz
            self.toolhead.spring = fresh.toolhead.spring
            fresh_blocks = {block.color: block for block in fresh.blocks}
            for block in self.blocks:
                source = fresh_blocks[block.color]
                block.x, block.y, block.yaw, block.state = source.x, source.y, source.yaw, source.state
                block.z = 0.0
            self.tray.x = fresh.tray.x
            self.tray.y = fresh.tray.y
            self.tray.yaw = fresh.tray.yaw
            for card in self.task_cards:
                source = next(c for c in fresh.task_cards if c.slot_index == card.slot_index)
                card.x, card.y, card.yaw = source.x, source.y, source.yaw
                # 图片字段整体还原（reset 持有 _state_lock，与 _assemble_render_snapshot
                # 同锁读写；source.image 可能为默认空串 str，保持原类型，#960）
                card.image = source.image
            # 把默认布局整体镜像到旧引擎（引擎 = 位姿权威），再重物化：rematerialize 从
            # 引擎读回默认布局 3D 位姿并重建场景。法兰回默认悬停位、吸盘压缩量归零（fresh
            # 初始态）；settle_steps=0 使重建后与 default_world(mount) 构造态在对外
            # snapshot 字段口径逐位一致（既有 reset 精确等值测试依赖此语义）——**方块
            # 高度与 edge 保持当前值不还原**（#1422，几何参数同 mount 语义）。
            self.sync_entities_to_engine()
            self.physics.set_mocap(FLANGE_BODY, self.toolhead.flange)
            self.physics.set_spring_compression(SUCTION_BODY, 0.0)
            self.rematerialize(mount=mount, settle_steps=0)

    # ---------- [3] 坐标换算（工作台局部系 ↔ 基坐标系，纯 yaw 平面刚体变换） ----------

    def table_to_base(self, x: float, y: float) -> tuple[float, float]:
        """工作台局部系点 → 基坐标系点（纯 yaw 平面刚体变换，委托 coords）。"""
        return coords.table_to_base(self.workbench.x, self.workbench.y, self.workbench.yaw, x, y)

    def base_to_table(self, bx: float, by: float) -> tuple[float, float]:
        """基坐标系点 → 工作台局部系点（纯 yaw 平面刚体变换，委托 coords）。"""
        return coords.base_to_table(self.workbench.x, self.workbench.y, self.workbench.yaw, bx, by)

    def table_yaw_to_base(self, yaw: float) -> float:
        """工作台局部系朝向 → 基坐标系朝向（委托 coords）。"""
        return coords.table_yaw_to_base(self.workbench.yaw, yaw)

    def base_yaw_to_table(self, yaw: float) -> float:
        """基坐标系朝向 → 工作台局部系朝向（委托 coords）。"""
        return coords.base_yaw_to_table(self.workbench.yaw, yaw)

    def _table_upright_quaternion(self) -> tuple[float, float, float, float]:
        """工作台系直立四元数：局部 yaw=0、+Z 朝上 在基系对应的四元数 = Rz(工作台 yaw)。

        扶正（_upright_block）与围栏墙体朝向（_sync_fence_to_engine）共用同一个
        「局部 yaw 归零 ⇔ 基系 Rz(工作台 yaw)」换算，单一实现（不各算一遍）。
        """
        return coords.table_upright_quaternion(self.workbench.yaw)

    # ---------- [4] 运动与抓放 ----------

    def move_flange(self, pose: RobotPose) -> None:
        """设置法兰目标位姿并驱动工具头运动学体（引擎 mocap，票 04）。

        目标位姿到基座原点的距离超过工作半径时抛 WorkRadiusExceededError。
        设置后把工具头从当前位姿驱动到目标（位移/转角过大时细分 mocap 子步并
        逐步沉降，弹簧随位姿到平衡——吸嘴尖位姿/压缩量此后由引擎给出）；
        持有方块时同样驱动，吸附跟随由引擎 weld 约束承担（05 票，无手工簿记）。
        """
        distance = math.sqrt(pose.x**2 + pose.y**2 + pose.z**2)
        if distance > WORK_RADIUS:
            raise WorkRadiusExceededError(f"目标位姿距基座原点 {distance:.4f}m，超出工作半径 {WORK_RADIUS}m")
        with self._state_lock:
            self.toolhead.flange = pose
            self._drive_toolhead(pose)

    def _drive_toolhead(self, target: RobotPose) -> None:
        """把工具头运动学体（法兰 mocap）从当前位姿驱动到 target（票 04）。

        位置位移超过 MOVE_MAX_POS_STEP 时把运动细分为多个 mocap 子步，每子步推进
        MOVE_SETTLE_STEPS（一个 20Hz 插值间隔）让弹簧沉降——避免一次性深穿透把
        轻量刚体（方块）弹飞（mujoco 深穿透接触求解会爆炸）。姿态不细分：法兰
        旋转（yaw 等）发生在抬升高度，不触及方块，直接一步到位（见测试既有语义）。
        """
        current = self.physics.get_pose(FLANGE_BODY)
        dist = math.dist((current.x, current.y, current.z), (target.x, target.y, target.z))
        steps = max(1, math.ceil(dist / MOVE_MAX_POS_STEP))
        for i in range(1, steps + 1):
            t = i / steps
            mid = RobotPose(
                x=current.x + (target.x - current.x) * t,
                y=current.y + (target.y - current.y) * t,
                z=current.z + (target.z - current.z) * t,
                qw=target.qw,
                qx=target.qx,
                qy=target.qy,
                qz=target.qz,
            )
            self.physics.set_mocap(FLANGE_BODY, mid)
            self.step(MOVE_SETTLE_STEPS)

    def check_motion_collision(self) -> MotionCollision | None:
        """运动插值钳制判定（issue #444 票 06）：主动体参与的非预期接触 = 碰撞。

        **预期内接触（豁免，正常路径不误伤）**：主动体参与的接触中，接触法向沿
        吸盘轴向（与轴向点积绝对值 > MOTION_COLLISION_AXIAL_COS，即轴向压缩）且
        弹簧压缩量未达行程限位（< max_compression）——下探被方块顶面顶住、空抓
        压台面/板面、放置时块底触板均由弹簧物理吸收（04 票弹簧滑块），不触发截停。

        **碰撞**：其余主动体参与的接触——侧向撞击（法向不沿轴向）、弹簧压满仍
        穿透、被吸方块横向撞板/撞方块等。返回 MotionCollision（含参与实体名与
        穿透/力量值、是否超限）。

        **只判定不动作**：钳制截停（回退到碰撞前最后无穿透位姿）与超限日志由
        robot_server 运动插值循环执行（每步调用本方法，见 robot_server docstring）。
        机械臂连杆不建碰撞体（ADR 0019 决策 10），既不进主动体也不进被动体。
        """
        compression = self.physics.get_spring_compression(SUCTION_BODY)
        axis = self.toolhead.spring.axis_base(self.toolhead.flange)
        active = {SUCTION_BODY}
        if self.toolhead.holding is not None:
            active.add(self.block_body(self.toolhead.holding))
        hits: list[ContactReport] = []
        for contact in self.physics.contacts():
            if not ({contact.geom_a, contact.geom_b} & active):
                continue  # 非主动体参与的接触（方块静置台面等）与运动钳制无关
            axial = abs(contact.normal[0] * axis[0] + contact.normal[1] * axis[1] + contact.normal[2] * axis[2])
            if axial > MOTION_COLLISION_AXIAL_COS and compression < self.toolhead.spring.max_compression:
                continue  # 预期内：轴向压缩 + 弹簧行程内（弹簧吸收）
            hits.append(contact)
        if not hits:
            return None
        max_penetration = max(c.penetration for c in hits)
        max_force = max(c.normal_force for c in hits)
        bodies = tuple(sorted({c.geom_a for c in hits} | {c.geom_b for c in hits}))
        over_limit = (
            max_penetration > self.collision_limits.max_penetration
            or max_force > self.collision_limits.max_contact_force
        )
        return MotionCollision(
            bodies=bodies,
            max_penetration=max_penetration,
            max_force=max_force,
            over_limit=over_limit,
        )

    def _align_block_to_cup_face(self, block: Block) -> None:
        """抓取瞬间块顶面贴合歪杯面（#1939 实机底噪保真，2026-09-25 用户指令）。

        实机机理：吸盘密封唇随杯面贴合 → 块被吸着时与杯面共面（随杯轴倾角 τ
        倾斜）；松手单边先触、绕接触棱压平 → 放置沉降位移 ≈ 块半高·sinτ
        （物理回归 tests/simulator/test_tilted_settle_offset.py；实机 2.4° ↔
        公共底噪 0.65mm 已闭环）。原实现焊接锁平姿态（块不歪）→ 全流程底噪
        0.2mm 偏乐观。本方法在建焊前把块绕心旋到「顶面法向 = −杯轴（世界系）」，
        再沿 z 落座到原底面高度（最低角贴原底面——台面/板面/槽底通用，XY 与
        吸附包含判定不变）；tilt=0（杯轴竖直）时恒等。
        """
        spring = self.toolhead.spring
        flange = self.toolhead.flange
        rotation = quaternion_to_rotation_matrix(flange.qw, flange.qx, flange.qy, flange.qz)
        axis = spring.axis_local()
        cup_axis = (
            rotation[0][0] * axis[0] + rotation[0][1] * axis[1] + rotation[0][2] * axis[2],
            rotation[1][0] * axis[0] + rotation[1][1] * axis[1] + rotation[1][2] * axis[2],
            rotation[2][0] * axis[0] + rotation[2][1] * axis[1] + rotation[2][2] * axis[2],
        )
        target = (-cup_axis[0], -cup_axis[1], -cup_axis[2])  # 目标顶面法向（朝上）
        horizontal = math.hypot(target[0], target[1])
        if horizontal < 1e-9:
            return  # 杯轴竖直：无倾斜，恒等（tilt=0 行为不变）
        norm = math.sqrt(target[0] ** 2 + target[1] ** 2 + target[2] ** 2)
        nx, ny, nz = target[0] / norm, target[1] / norm, target[2] / norm
        cos_theta = max(-1.0, min(1.0, nz))
        # 世界 up=(0,0,1) → n 的最短弧旋转：轴 = cross(up, n)（水平），半角参数化
        ux, uy = ny / horizontal, -nx / horizontal
        half = math.sqrt(max(0.0, (1.0 + cos_theta) / 2.0))
        sin_half = math.sqrt(max(0.0, (1.0 - cos_theta) / 2.0))
        q_tilt = (half, ux * sin_half, uy * sin_half, 0.0)
        pose = self.physics.get_pose(self.block_body(block))
        q_new = quaternion_multiply(q_tilt, (pose.qw, pose.qx, pose.qy, pose.qz))
        rotated = quaternion_to_rotation_matrix(*q_new)
        half_edge, half_height = block.edge / 2.0, block.height / 2.0
        min_corner_z = min(
            rotated[2][0] * cx + rotated[2][1] * cy + rotated[2][2] * -half_height
            for cx, cy in (
                (-half_edge, -half_edge),
                (half_edge, -half_edge),
                (half_edge, half_edge),
                (-half_edge, half_edge),
            )
        )
        bottom_old = pose.z - half_height  # 平放底面高（倾斜前）
        self.physics.set_pose(
            self.block_body(block),
            RobotPose(
                x=pose.x,
                y=pose.y,
                z=bottom_old - min_corner_z,
                qw=q_new[0],
                qx=q_new[1],
                qy=q_new[2],
                qz=q_new[3],
            ),
        )

    def _evaluate_suction(self) -> Block | None:
        """泵开期间的持续吸附判定（issue #508）：判定+吸附的唯一实现（开泵瞬间与
        持续判定共用，同一功能禁止重复实现）。两条件同时满足才吸附：

        ① 引擎接触：`physics.contacts()` 中存在吸盘刚体（SUCTION_BODY）与某台面
        方块刚体的接触对；
        ② 几何包含：吸嘴尖（引擎解算位姿）投影圆（半径 SUCTION_TIP_RADIUS）完全
        落入该方块顶面（方块局部系、含方块 yaw，`coords.xy_within_square`）。

        高度与判定的关系（#1422 逐块高度可调）：顶面 = edge×edge 的矩形面，
        **水平包含判定与高度无关**（吸附判定只用 XY 投影圆，不使用 z）；高度只改
        变顶面的 z 位置——吸嘴尖须落在顶面上且与方块刚体接触（① 由引擎接触解算
        保证：顶面更高时吸盘在更高位置接触，几何包含的 XY 条件不变，语义正确）。

        候选方块为未被持有的方块（台面/槽内均可，issue #1863：真机槽位是印刷框，
        无物理阻挡；「不得再碰已放置块」的任务规则由 Agent 业务层保证，仿真不做
        硬拦——斜角自检需要在标准标定布局（标定块在槽内）直接抓取消偏）；多块命中
        取距吸嘴尖最近者（沿用既有语义）。命中 → 在吸盘弹簧滑块体 ↔ 方块刚体间建
        weld 约束（随动由引擎承担）并置
        `holding`/GRIPPED；无命中返回 None（正常业务结果，不报错）。泵关或已持有
        直接返回（零开销）。簿记在 `_suction_lock` 内读-改-写（后台 ticker 与
        asyncio 线程并发安全）；引擎操作由 PhysicsWorld 内部锁保护。
        """
        if not self.toolhead.pump_on or self.toolhead.holding is not None:
            return None
        # 世界级写入口同锁（#923）：ticker 回调路径（无外层锁）与 step() 路径
        # （已持 state 锁，RLock 重入零开销）统一在这里拿锁；锁序 state → suction
        with self._state_lock, self._suction_lock:
            # 加锁后复查：并发下另一线程可能已吸附/已关泵（锁外早退只做廉价快路径）
            if not self.toolhead.pump_on or self.toolhead.holding is not None:
                return None
            tip_pose = self.physics.get_pose(SUCTION_BODY)
            tip = (tip_pose.x, tip_pose.y, tip_pose.z)
            # ① 引擎接触：收集与吸盘刚体接触中的非持有方块（台面/槽内均可，按颜色去重，
            #    同一接触对可能产生多个接触点报告）
            contact_blocks: list[Block] = []
            for contact in self.physics.contacts():
                if contact.geom_a == SUCTION_BODY:
                    other = contact.geom_b
                elif contact.geom_b == SUCTION_BODY:
                    other = contact.geom_a
                else:
                    continue
                block = next(
                    (b for b in self.blocks if self.block_body(b) == other and b.state is not BlockState.GRIPPED),
                    None,
                )
                if block is not None and block not in contact_blocks:
                    contact_blocks.append(block)
            # ② 几何包含：投影圆完全落入方块顶面（位姿从引擎读，判定数据源以引擎为准）
            best: Block | None = None
            best_distance = math.inf
            for block in contact_blocks:
                self.refresh_block(block)
                bx, by = self.table_to_base(block.x, block.y)
                yaw_base = self.table_yaw_to_base(block.yaw)
                c, s = math.cos(yaw_base), math.sin(yaw_base)
                if not coords.xy_within_square(c, s, tip[0] - bx, tip[1] - by, block.edge / 2.0 - SUCTION_TIP_RADIUS):
                    continue
                distance = math.hypot(tip[0] - bx, tip[1] - by)
                if distance < best_distance:
                    best, best_distance = block, distance
            if best is None:
                return None
            # 命中 → 块顶面先贴合歪杯面（#1939 底噪保真）再建 weld 约束
            self._align_block_to_cup_face(best)
            self.physics.weld(SUCTION_BODY, self.block_body(best))
            self.toolhead.holding = best
            best.state = BlockState.GRIPPED
            return best

    def grip(self) -> Block | None:
        """开泵（issue #508 泵开关模型）：GRIP = 开泵 + 立即评估一次吸附判定。

        吸附成功只由判定（引擎接触 + 投影圆包含）决定，与按按钮时机无关：已贴上的
        方块开泵即吸；没贴上的开泵不吸（返回 None，泵保持开启，下探到接触后由持续
        判定自动吸附）。返回 `self.toolhead.holding`（当前持有色契约：已持有时第二次
        开泵返回同一方块，幂等无副作用）。未吸到返回 None 是正常业务结果，不报错
        （不再抛 GripperBusyError）。
        """
        with self._state_lock:
            with self._suction_lock:
                self.toolhead.pump_on = True
            self._evaluate_suction()
            return self.toolhead.holding

    def release(self) -> ReleaseResult | None:
        """关泵（issue #508 泵开关模型）：RELEASE = 关泵；持有则先解焊再沉降落定。

        关泵后吸盘与方块之间只剩普通刚体接触（弹簧压缩力与摩擦由引擎结算）。持有时：
        删 weld 约束 → 方块自由落体/沉降（引擎，位姿权威）→ 落定后判定是否落入托盘槽
        （允许放错颜色，color_matched=False 暴露 agent 逻辑错误）。未持有时只关泵返回
        None——幂等、无异常（不再抛 EmptyGripperError）。
        """
        with self._state_lock:
            with self._suction_lock:
                self.toolhead.pump_on = False
                block = self.toolhead.holding
                if block is None:
                    return None
                self.physics.unweld(SUCTION_BODY, self.block_body(block))
                self.toolhead.holding = None
                block.state = BlockState.ON_TABLE
                # 泵关脱附（#1939，2026-09-25 用户实测澄清：完全接触后释放从不
                # 出现沿杆推块）：真实时序 = 泵关→密封失效（耦合即刻断）→残压泄放
                # →臂上升带走杯唇。滑块瞬移回弹压不回去（弹簧把 qpos 弹回 rest），
                # 唯一忠实解耦 = 引擎侧把法兰 mocap 抬离「当前压缩量 + 余量」，
                # 杯唇离开块面后沉降步里块只受重力——不触 toolhead.flange 簿记
                # （GETPOSE 读簿记；业务下一 move 命令接管引擎 mocap，真实臂升）。
                compression = self.physics.get_spring_compression(SUCTION_BODY)
                if compression > 0.0:
                    self.physics.set_mocap(
                        FLANGE_BODY,
                        replace(self.toolhead.flange, z=self.toolhead.flange.z + compression + RELEASE_SEAL_BREAK_M),
                    )
            # 自由落体沉降：落定后方块 x/y/yaw/z 由引擎位姿投影（step 内部 refresh；
            # 泵已关、持有已清，step 内的 _evaluate_suction 直接返回零开销）
            self.step(RELEASE_SETTLE_STEPS)
            slot_color = self.tray.slot_at(block.x, block.y)
            block.state = BlockState.IN_SLOT if slot_color is not None else BlockState.ON_TABLE
            return ReleaseResult(
                block_color=block.color,
                x=block.x,
                y=block.y,
                yaw=block.yaw,
                slot_color=slot_color,
                color_matched=None if slot_color is None else slot_color is block.color,
            )

    # ---------- [5] 姿态人工干预（issue #503：扶正 + 对象 yaw 步进） ----------

    def _upright_block(self, block: Block) -> None:
        """写方块姿态为直立（保持基系 XY 与**底面高度**，彩色面朝上、局部 yaw=0）。

        直立四元数 = 工作台系直立四元数（`_table_upright_quaternion`，与围栏墙体
        朝向同源）。底高保持：先读当前姿态盒体的最低角点 z（接触面），直立后中心
        z = 底高 + 半高——#1422 高度≠边长时翻倒/直立中心高不同（翻倒中心 z =
        底高 + 半边长），不能再保持中心 z 不变；立方体（height=edge）下两值相同、
        行为与既有语义逐位一致。只写位姿不沉降——沉降由调用方
        （right_block/right_all_blocks）统一驱动，避免逐块沉降重复步进。
        """
        pose = self.block_pose(block)
        bottom = self._box_min_corner_z(pose, block.edge / 2.0, block.edge / 2.0, block.height / 2.0)
        qw, qx, qy, qz = self._table_upright_quaternion()
        self.physics.set_pose(
            self.block_body(block),
            RobotPose(x=pose.x, y=pose.y, z=bottom + block.height / 2.0, qw=qw, qx=qx, qy=qy, qz=qz),
        )

    def right_block(self, color: BlockColor) -> None:
        """扶正单块（issue #503）：保持方块 XY 与中心 z 不变，姿态四元数写回直立
        （彩色面朝上、yaw 归零），随后像 release() 一样沉降落定。

        被吸盘持有的方块拒绝（SimulatorError 明确报错）；与拖拽同受「锁定场景」
        约束（web 端点拦截，本方法只声明前置）。单块扶正只修正目标块，不打扰
        其他布局。
        """
        with self._state_lock:
            block = self._find_block(color)
            if self.toolhead.holding is block:
                raise SimulatorError(f"方块 {color.value} 被吸盘持有中，不能扶正")
            self._upright_block(block)
            self.step(RELEASE_SETTLE_STEPS)

    def right_all_blocks(self) -> None:
        """全部扶正（issue #503）：所有方块原地直立（保持各自 XY 与中心 z），沉降落定。

        若吸盘持有任一方块则整体拒绝（明确错误，世界状态不变）——不允许「隔空拧动
        吸着的东西」。
        """
        with self._state_lock:
            if self.toolhead.holding is not None:
                raise SimulatorError("吸盘持有方块中，不能全部扶正")
            for block in self.blocks:
                self._upright_block(block)
            self.step(RELEASE_SETTLE_STEPS)

    def rotate_yaw(self, target: str, delta_deg: float) -> None:
        """绕世界 Z 轴对点选对象做步进旋转（issue #503，对象 yaw 步进；原子一步到位）。

        target 标识点选对象："block:<color>"（方块）/ "tray"（托盘整板）/
        "card:<slot>"（任务卡）。delta_deg 为角度增量（度），仅 ±5 / ±45 两档
        （YAW_STEP_STOPS，前端按钮档位、服务端单一校验源），其余值抛 ValueError。
        - 方块：绕当前中心把姿态左乘 Rz(delta)（世界 Z 方向旋转，保持 XY 与中心 z，
          翻倒方块同样在躺倒姿态绕竖直轴旋转），随后沉降；
        - 托盘整板：刚性旋转板体，板上接触方块钢体随动（摩擦力简化等效，issue #549——
          骑板方块绕托盘中心随板转动，翻倒方块保持翻倒姿态，持有中不随动），随后沉降；
          板体仍保持直立（无俯仰/翻滚）；
        - 任务卡：非物理实体，直接改 yaw 字段（渲染/panel_view 已接卡片 yaw）。
        持有中的方块拒绝旋转；与拖拽同受「锁定场景」约束（web 端点拦截）。
        过程动画（issue #553/#561）不改本方法：web 层 YawAnimator 经 `apply_yaw_delta`
        把一次步进拆成若干小步逐施加，每小步语义与本方法一步到位等价，终态一致。
        """
        self.validate_yaw_rotation(target, delta_deg)
        with self._state_lock:
            self.apply_yaw_delta(target, delta_deg)
            self.settle_yaw_rotation(target)

    def settle_yaw_rotation(self, target: str) -> None:
        """yaw 旋转后的统一沉降（issue #561）：物理对象（方块/托盘板）沉降落定，
        任务卡非物理实体跳过。rotate_yaw 原子路径与步进动画结束路径共用——沉降
        语义单一源，不逐小步沉降。"""
        with self._state_lock:
            if not target.startswith("card:"):
                self.step(RELEASE_SETTLE_STEPS)

    def validate_yaw_rotation(self, target: str, delta_deg: float) -> None:
        """yaw 步进前置校验（档位 + 目标可解析）：失败时零触碰世界状态。

        rotate_yaw 与步进动画执行器（web 层 YawAnimator，issue #561）共用——动画在
        施加任何小步前完成校验，非法档位/未知目标在任何小步之前抛出。持有中方块的
        拒绝在 `apply_yaw_delta` 每次施加时生效（动画首步即抛，世界同样零触碰）。
        """
        if delta_deg not in YAW_STEP_STOPS:
            raise ValueError(f"yaw 步进仅支持 ±5°/±45° 档位: {delta_deg}")
        self._resolve_yaw_rotation(target)

    def _resolve_yaw_rotation(self, target: str):
        """解析 yaw 步进目标 → 实体（方块 / 托盘 / 任务卡）；不可解析抛错（单一解析源）。"""
        if target.startswith("block:"):
            return self._find_block(BlockColor(target[len("block:") :]))
        if target == "tray":
            return self.tray
        if target.startswith("card:"):
            slot = int(target[len("card:") :])
            card = next((c for c in self.task_cards if c.slot_index == slot), None)
            if card is None:
                raise SimulatorError(f"任务卡卡位不存在: {slot}")
            return card
        raise ValueError(f"未知旋转目标: {target}")

    def apply_yaw_delta(self, target: str, delta_deg: float) -> None:
        """对点选对象施加任意小步 Δyaw（度，issue #561 步进动画原语）。

        与 rotate_yaw 的差异：不做档位校验（吃任意小增量，动画逐小步调用）、不沉降
        （沉降由调用方在动画结束后统一驱动一次，不逐小步 1s 沉降）。既有约束每次
        施加都保持：持有中方块拒绝（明确报错，不隔空拧动吸着的东西）、骑板方块钢体
        随动走 `set_tray_pose` 唯一实现（每小步重收集骑板，GRIPPED 方块排除）、
        翻倒方块保持翻倒姿态、任务卡直接改 yaw 字段。
        """
        with self._state_lock:
            delta = math.radians(delta_deg)
            resolved = self._resolve_yaw_rotation(target)
            if target.startswith("block:"):
                if self.toolhead.holding is resolved:
                    raise SimulatorError(f"方块 {resolved.color.value} 被吸盘持有中，不能旋转")
                pose = self.block_pose(resolved)
                rz_q = rpy_to_quaternion(0.0, 0.0, delta)
                q = quaternion_multiply(rz_q, (pose.qw, pose.qx, pose.qy, pose.qz))
                self.physics.set_pose(
                    self.block_body(resolved),
                    RobotPose(x=pose.x, y=pose.y, z=pose.z, qw=q[0], qx=q[1], qy=q[2], qz=q[3]),
                )
            elif target == "tray":
                self.set_tray_pose(self.tray.x, self.tray.y, self.tray.yaw + delta)
            else:
                # card:<slot>（_resolve_yaw_rotation 已排除未知目标）
                resolved.yaw += delta

    def _find_block(self, color: BlockColor) -> Block:
        """按颜色查方块；不存在抛 SimulatorError（六色必备各一 + 三色可选，#1421 防御校验）。"""
        for block in self.blocks:
            if block.color is color:
                return block
        raise SimulatorError(f"未知方块颜色: {color.value}")

    def _has_extra_blocks(self) -> bool:
        """当前世界是否含追加三色块（九块模式，#1421）：reset 回默认布局时保持块集大小。"""
        return any(block.color in EXTRA_BLOCK_COLORS for block in self.blocks)

    # ---------- [6] 布局 ----------

    def randomize_layout(self, seed: int | None = None) -> None:
        """种子化随机布局：工作台位置/朝向（基座周围圆盘内，覆盖四象限）+ 方块散摆。

        传种子可完全复现；不传为真随机。使用独立的 random.Random(seed)，
        不污染全局随机源，也不消费世界级微扰流。

        3D 不重叠（ADR 0019）：方块先在台面区域做 XY 拒绝采样（中心距 ≥
        SCATTER_MIN_DISTANCE 且与托盘板 footprint 不相交，issue #1093——托盘可被
        裁判拖入散摆区，若方块生成在板下会穿板，沉降把轻块推上板面/弹出，破坏
        「全部静置台面」布局；几何判定复用 `_rest_z_for_block`，不复制代码），底高
        0 静置，再整体镜像到引擎并沉降 RANDOMIZE_SETTLE_STEPS 步到 3D 静止态——
        采样已排除任何初始穿透，沉降只消解引擎浮点/软接触噪声。九块模式（#1421）
        含青/粉/棕 28mm 块：全部块同走散摆（块集 = self.blocks，无六色硬编码），
        三色块无槽位、只散摆台面——散摆区本就与托盘板不相交，不进槽。
        """
        with self._state_lock:
            rng = random.Random(seed)
            # 泵态/持有的读-改-写收进 _suction_lock（与后台 ticker 并发；锁序
            # state lock → _suction_lock → PhysicsWorld 内部锁不变，unweld 为引擎
            # 短操作留锁内）：随机化属于整体重摆——先解除 weld 绑定再统一散摆（被吸
            # 方块随动由引擎 weld 承担，须先删约束否则重镜像会与 weld 对抗），散摆完
            # 不会因泵仍开又立刻吸上（整体重摆 = 泵关，issue #508 US 14）
            with self._suction_lock:
                holding = self.toolhead.holding
                if holding is not None:
                    self.physics.unweld(SUCTION_BODY, self.block_body(holding))
                    self.toolhead.holding = None
                self.toolhead.pump_on = False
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
                    if not all(math.hypot(x - px, y - py) >= SCATTER_MIN_DISTANCE for px, py in placed):
                        continue
                    yaw = rng.uniform(-math.pi, math.pi)
                    # 与托盘板 footprint 不相交（issue #1093）：复用 `_rest_z_for_block`
                    # 相交判定——返回板面高度即方块压住/穿入板矩形，重采样绕板散摆；
                    # 托盘被裁判拖入散摆区时方块绕板摆放，空间不足（SCATTER_MAX_TRIES
                    # 耗尽）复用下方统一报错，不静默生成穿模布局。
                    if self._rest_z_for_block(x, y, yaw, block.edge / 2.0) != 0.0:
                        continue
                    break
                else:
                    raise SimulatorError("方块散摆空间不足，无法在约束内完成不重叠摆放")
                block.x, block.y = x, y
                block.yaw = yaw
                block.state = BlockState.ON_TABLE
                block.z = 0.0
                placed.append((x, y))
            # 引擎内 3D 不重叠：整体镜像 + 沉降
            self.sync_entities_to_engine()
            self.step(RANDOMIZE_SETTLE_STEPS)

    def apply_layout(self, data: LayoutData) -> None:
        """应用布局存档（issue #507）：把 LayoutData（静止世界快照，layout_store 序列化
        层产出）纯数据应用到实体并镜像引擎。世界层无 I/O——本方法只吃纯数据。

        流程：
        1. 持有中拒绝（先放下再载入，避免撕裂 weld 约束；web/runner 层另有 409/警告处理）；
        2. 块集一致性校验（#1421 评审 P1）：存档块集 ≠ 运行世界块集 → 零写入前拒绝——
           六块世界载九块存档会在逐块 `_find_block` 中途抛错留下半应用世界（workbench/
           tray/前若干块已写），九块世界载六块存档会静默部分应用；一致才进入写字段；
        3. 写工作台 / 托盘 x/y/yaw 字段（workbench 基系、tray 工作台局部系）；
        4. `_sync_fence_to_engine` + `_sync_plate_to_engine` 重镜像围栏与托盘板——**不得调
           `sync_entities_to_engine`**：它会从实体缓存把方块重镜像成直立位姿（缓存只有
           x/y/yaw/z 投影），毁掉翻倒姿态；翻倒姿态只存在于引擎，须经下方 set_pose 直写；
        5. 逐方块 `physics.set_pose` 按存档基系 3D 位姿直写引擎（翻倒忠实还原）；
        6. 卡片字段与图片直写（None → ""，无图即空串）；
        7. `step(RANDOMIZE_SETTLE_STEPS)` 沉降落定（step 内部已逐块 refresh 从引擎投影）；
        8. 逐块重判落槽：`tray.slot_at` → IN_SLOT/ON_TABLE（state 不持久化，几何再推导）。

        不碰会话态：法兰位姿、持有关系、光源、场景锁、workbench.locked 均不写入。
        """
        with self._state_lock:
            if self.toolhead.holding is not None:
                raise SimulatorError("吸盘持有方块中，先放下再载入布局")
            archive_colors = {b.color for b in data.blocks}
            world_colors = {b.color for b in self.blocks}
            if archive_colors != world_colors:
                raise SimulatorError(
                    f"布局存档块集与当前世界块集不一致（存档 {sorted(c.value for c in archive_colors)} / "
                    f"世界 {sorted(c.value for c in world_colors)}）"
                )
            self.workbench.x, self.workbench.y, self.workbench.yaw = data.workbench
            self.tray.x, self.tray.y, self.tray.yaw = data.tray
            # 围栏与托盘板随新工作台/托盘位姿重镜像（专用同步路径；方块 3D 位姿由
            # set_pose 直写，不走 sync_entities_to_engine 的缓存重镜像）
            self._sync_fence_to_engine()
            self._sync_plate_to_engine()
            for lb in data.blocks:
                block = self._find_block(lb.color)
                self.physics.set_pose(self.block_body(block), lb.pose3d)
            for lc in data.cards:
                card = next((c for c in self.task_cards if c.slot_index == lc.slot_index), None)
                if card is None:
                    raise SimulatorError(f"任务卡卡位不存在: {lc.slot_index}")
                card.x, card.y, card.yaw = lc.x, lc.y, lc.yaw
                # 存档图片字节直写（apply_layout 持有 _state_lock，与快照读取同锁；
                # None → ""，无图即空串——LayoutStore 仍只保存原始字节，#960）
                card.image = lc.image if lc.image is not None else ""
            # 沉降落定（step 内部已逐块 refresh 从引擎投影回缓存）
            self.step(RANDOMIZE_SETTLE_STEPS)
            # 落槽状态几何再推导（state 不持久化，单一事实源 = 落点）
            for block in self.blocks:
                block.state = (
                    BlockState.IN_SLOT if self.tray.slot_at(block.x, block.y) is not None else BlockState.ON_TABLE
                )

    # ---------- [6] 任务卡图片（#960：原始字节唯一读写口） ----------

    def set_card_image(self, slot_index: int, image: bytes) -> None:
        """原子替换任务卡原始图片字节（上传链路唯一写口，#960）。

        查槽/写入都在 `_state_lock` 内完成；`_assemble_render_snapshot` 同锁读取
        （同帧位姿与卡片内容不撕裂）。原始字节是 GET API 与布局存档的无损真值，
        派生 RGB 像素由 CardTextureService 在渲染链路按需解码（锁外）。查不到槽
        抛 SimulatorError。
        """
        with self._state_lock:
            self._find_task_card(slot_index).image = image

    def card_image(self, slot_index: int) -> bytes | None:
        """读取任务卡原始图片字节（无图/历史布局残留 str 一律返回 None）。"""
        with self._state_lock:
            image = self._find_task_card(slot_index).image
            return image if isinstance(image, bytes) and image else None

    def _find_task_card(self, slot_index: int) -> TaskCard:
        """按槽序号查任务卡（调用方持有 `_state_lock`；查不到抛 SimulatorError）。"""
        card = next((c for c in self.task_cards if c.slot_index == slot_index), None)
        if card is None:
            raise SimulatorError(f"任务卡卡位不存在: {slot_index}")
        return card

    # ---------- [7] 快照 ----------

    def _toolhead_snapshot(self) -> ToolheadSnapshot:
        """工具头冻结读数组装（引擎真值；对外 snapshot 与渲染快照共用单一组装，
        不从两条路径重复计算，#923）。

        吸嘴尖取 1e-6 精度（微米级）：引擎解算有浮点噪声，舍入保证同种子快照
        逐位一致（面板协议）。
        """
        toolhead = self.toolhead
        spring = toolhead.spring
        # 当前吸嘴尖（基坐标系，引擎读）：持有时即实际吸嘴尖（含压缩/抬升），
        # 空手时为无压缩尖（弹簧静止位）——与渲染器/面板同口径。
        tip_pose = self.physics.get_pose(SUCTION_BODY)
        return ToolheadSnapshot(
            flange=toolhead.flange,
            camera=(
                toolhead.camera_dx,
                toolhead.camera_dy,
                toolhead.camera_dz,
                toolhead.camera_rx,
                toolhead.camera_ry,
                toolhead.camera_rz,
            ),
            suction_mount=spring.mount_point_local(),
            suction_axis=spring.axis_local(),
            suction_rest_length=spring.rest_length,
            tip_base=(round(tip_pose.x, 6), round(tip_pose.y, 6), round(tip_pose.z, 6)),
            holding=(toolhead.holding.color.value if toolhead.holding is not None else None),
            light_on=toolhead.light_on,
            pump_on=toolhead.pump_on,
        )

    def _toolhead_dict(self, *, internal: bool = False) -> dict:
        """工具头 JSON 段（flange/camera/suction/holding/light_on）。

        序列化自 `_toolhead_snapshot()`（单一组装）：snapshot 与 panel_view 共用
        同一构造（同一功能禁止重复实现）。`internal=True` 时加 `pump_on` 泵状态
        字段（issue #508）——只进 panel_view 内部通道，对外 snapshot 字段集冻结
        （协议红线）。
        """
        t = self._toolhead_snapshot()
        d = {
            "flange": {
                "x": t.flange.x,
                "y": t.flange.y,
                "z": t.flange.z,
                "qw": t.flange.qw,
                "qx": t.flange.qx,
                "qy": t.flange.qy,
                "qz": t.flange.qz,
            },
            # 相机安装参数（法兰局部系：位置偏移米 + 安装姿态角弧度，ADR 0018；rz 全角度合法，issue #533）
            "camera": {
                "dx": t.camera[0],
                "dy": t.camera[1],
                "dz": t.camera[2],
                "rx": t.camera[3],
                "ry": t.camera[4],
                "rz": t.camera[5],
            },
            # 吸盘安装几何（法兰局部系）：安装点、单位轴向量、静止长度、唇边半径；
            # tip_base = 当前解算吸嘴尖（基坐标系，供面板画被吸方块高度）
            "suction": {
                "mount": list(t.suction_mount),
                "axis": list(t.suction_axis),
                "rest_length": t.suction_rest_length,
                "tip_radius": SUCTION_TIP_RADIUS,
                "tip_base": list(t.tip_base),
            },
            "holding": t.holding,
            "light_on": t.light_on,
        }
        if internal:
            d["pump_on"] = t.pump_on
        return d

    def snapshot(self) -> dict:
        """可 JSON 序列化的世界状态快照（供面板状态推送与测试断言）。

        对外 JSON 字段一字不改（web 面板协议，ADR 0019 红线）：方块对外 x/y/yaw
        由引擎 3D 位姿投影得出（本方法先 refresh_block 从引擎投影回缓存），
        不新增 z/翻倒等字段——内部信息如需展示走 sim 自有面板内部通道（panel_view）。
        """
        with self._state_lock:
            # 方块位姿从引擎投影（引擎是权威）：refresh 保证对外 x/y/yaw 与引擎一致
            for block in self.blocks:
                self.refresh_block(block)
            return {
                "base_origin": {"x": 0.0, "y": 0.0, "z": 0.0},
                "workbench": {
                    "x": self.workbench.x,
                    "y": self.workbench.y,
                    "yaw": self.workbench.yaw,
                    "locked": self.workbench.locked,
                },
                "toolhead": self._toolhead_dict(),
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
                    "slot_pitch": self.tray.pitch_x,
                    "slot_pitch_y": self.tray.pitch_y,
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

    def render_snapshot(self) -> WorldRenderSnapshot:
        """世界渲染快照（#923/ADR 0025）：一次 state lock 内读取引擎真值与
        Python 实体状态，组装为不可变值对象。

        快照是 CAPTURE 渲染的输入（RenderState.snapshot 组合光照/材质/畸变后交
        adapter）；生成即释放世界锁——慢速渲染期间世界继续运行（物理 ticker 不
        被出图阻塞），单帧位姿与任务卡原始字节（CardSnapshot.image_bytes）在
        同锁内读取不撕裂（#960；像素解码在锁外由 CardTextureService 承担）。"""
        with self._state_lock:
            return self._assemble_render_snapshot()

    def _assemble_render_snapshot(self) -> WorldRenderSnapshot:
        """渲染快照组装（调用方持有 _state_lock；RLock 重入下亦可安全再入）。"""
        # 方块位姿从引擎投影（引擎是权威）：局部系 x/y/yaw 与 pose3d 同源
        block_entries: list[BlockSnapshot] = []
        for block in self.blocks:
            self.refresh_block(block)
            pose = self.block_pose(block)
            block_entries.append(
                BlockSnapshot(
                    color=block.color.value,
                    x=block.x,
                    y=block.y,
                    yaw=block.yaw,
                    state=block.state.value,
                    edge=block.edge,
                    height=block.height,
                    pose3d=(pose.x, pose.y, pose.z, pose.qw, pose.qx, pose.qy, pose.qz),
                )
            )
        plate = self.tray.plate
        tray_bx, tray_by = self.table_to_base(self.tray.x, self.tray.y)
        tray_qw, tray_qx, tray_qy, tray_qz = rpy_to_quaternion(0.0, 0.0, self.table_yaw_to_base(self.tray.yaw))
        cards = tuple(
            CardSnapshot(
                slot_index=card.slot_index,
                x=card.x,
                y=card.y,
                yaw=card.yaw,
                base_x=self.table_to_base(card.x, card.y)[0],
                base_y=self.table_to_base(card.x, card.y)[1],
                base_yaw=self.table_yaw_to_base(card.yaw),
                z=CARD_Z,
                # 同一把世界锁内冻结原始字节（bytes 不可变，不深拷贝）——同帧位姿
                # 与卡片内容同锁读取不撕裂；RenderState.snapshot 在锁外解码出
                # card_textures 后清回 None（#960）。历史布局的 str 值一律冻结
                # 为 None（card_image 同一口径）
                image_bytes=(card.image if isinstance(card.image, bytes) and card.image else None),
            )
            for card in self.task_cards
        )
        return WorldRenderSnapshot(
            workbench=(self.workbench.x, self.workbench.y, self.workbench.yaw, self.workbench.locked),
            toolhead=self._toolhead_snapshot(),
            blocks=tuple(block_entries),
            tray=TraySnapshot(
                x=self.tray.x,
                y=self.tray.y,
                yaw=self.tray.yaw,
                pitch_x=self.tray.pitch_x,
                pitch_y=self.tray.pitch_y,
                slots=tuple((color.value, xy[0], xy[1]) for color, xy in self.tray.slot_centers().items()),
                pose3d=(tray_bx, tray_by, plate.thickness / 2.0, tray_qw, tray_qx, tray_qy, tray_qz),
            ),
            task_cards=cards,
            geometry=GeometrySnapshot(
                table_half_extent=TABLE_HALF_EXTENT,
                plate_half_x=plate.half_x,
                plate_half_y=plate.half_y,
                plate_thickness=plate.thickness,
                card_half_x=CARD_HALF_X,
                card_half_y=CARD_HALF_Y,
                card_z=CARD_Z,
                slot_patch_half=TRAY_SLOT_HALF,
            ),
        )

    def panel_view(self) -> dict:
        """面板视图（sim 内部通道，ADR 0019 预留）：引擎真值直喂 Web 面板前端。

        与对外 snapshot() 并行（对外字段一字不改是最高红线，test_world_model 结构
        守护）：本视图只供 sim 自有 Web 面板消费，前端据此纯渲染 + 事件回传，不再
        自建平行世界模型（z 启发式/几何常量表/坐标换算）。载荷要点：

        - blocks[]：局部系 x/y/yaw + state + pose3d（基系 x/y/z + 四元数
          qw/qx/qy/qz，从引擎读 3D 位姿，与 renderer 同一路径；翻倒姿态真实）；
        - tray：局部系位姿 + 槽位信息（slot_pitch/slots 沿用）+ pose3d（基系 3D
          位姿：板心 = 台面上 thickness/2，姿态 = 基系 yaw 四元数，与 renderer
          托盘路径一致）；
        - task_cards：局部系 x/y/yaw（拖拽提交用）+ 基系坐标 base_x/base_y/base_yaw
          + z（卡面高度 CARD_Z）；
        - geometry：几何尺寸单一事实源（实体/模块常量，前端不再复制几何常量表）；
        - toolhead：与对外 snapshot 的 toolhead 段同构（_toolhead_dict），另加
          pump_on 泵状态（internal=True，issue #508）——对外 snapshot 字段冻结。

        序列化自 `render_snapshot()`（#923）：同一组装、同一锁，不保留第二套
        几何/位姿组装路径。
        """
        with self._state_lock:
            return self._assemble_render_snapshot().as_view_dict()
