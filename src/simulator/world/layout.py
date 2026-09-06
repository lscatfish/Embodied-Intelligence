# SPDX-License-Identifier: Apache-2.0
"""默认布局工厂。

参考真实拍照位（docs/design/coordinate-system.md §1：法兰位于基坐标系
X=-0.502, Y=-0.018, Z=0.588、法兰朝下）反推的自洽摆位：工作台中心就放在
拍照位正下方的负 X 区域，方块散摆在相机视野覆盖的台面来源区，托盘在
工作台局部 +X 侧，两张任务卡在托盘两侧（工作台局部 ±Y，A5 时代外推到
y=±0.22、避开托盘板角部——默认机位下「完整可见 + 不重叠」无解、取可见性
上界的推导见 DEFAULT_CARD_Y 注释处）。randomize_layout 在此基础上做
种子化扰动。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from robot_protocol.pose import RobotPose
from simulator.world.entities import (
    BLOCK_EDGE_BY_COLOR,
    Block,
    BlockColor,
    TaskCard,
    ToolHead,
    Tray,
    Workbench,
)
from simulator.world.spring import FLANGE_DOWN_QUATERNION, SuctionSpring
from simulator.world.world import SimWorld

if TYPE_CHECKING:
    from simulator.config.mount import CollisionLimits, ToolheadMount

# 工作台默认中心（基坐标系）：与示教器实测拍照位 XY 对齐
WORKBENCH_DEFAULT_X = -0.502
WORKBENCH_DEFAULT_Y = -0.018
# 法兰初始悬停高度（基坐标系 z，米）：取真实拍照位高度
FLANGE_HOME_Z = 0.588

# 方块默认散摆（工作台局部系：x/y 米 + yaw 弧度），位于台面来源区
_DEFAULT_BLOCKS: tuple[tuple[BlockColor, float, float, float], ...] = (
    (BlockColor.RED, -0.20, -0.10, 0.0),
    (BlockColor.ORANGE, -0.20, 0.00, 0.1),
    (BlockColor.YELLOW, -0.20, 0.10, -0.1),
    (BlockColor.GREEN, -0.10, -0.10, 0.2),
    (BlockColor.BLUE, -0.10, 0.00, -0.2),
    (BlockColor.PURPLE, -0.10, 0.10, 0.0),
)

# 追加三色默认散摆（#1421 总决赛九块模式）：28mm 块插在六块网格空隙——
# 与六块最小中心距 0.05（> 两半边长和 0.029），互不压板/卡（托盘在 +X 侧 0.18、
# 任务卡 (0.05, ±0.22)），默认布局即 3D 无重叠（任务卡与托盘板几何验算见
# DEFAULT_CARD_Y 注释）
_DEFAULT_EXTRA_BLOCKS: tuple[tuple[BlockColor, float, float, float], ...] = (
    (BlockColor.CYAN, -0.15, -0.05, 0.15),
    (BlockColor.PINK, -0.15, 0.05, -0.15),
    (BlockColor.BROWN, -0.05, 0.00, 0.05),
)

# 默认逐块高度微差（米，#1422 owner 裁决「各块高度不能完全相同」）：在按色边长
# （六色 0.03 / 三色 0.028）基础上给确定性微差（按色索引梯度，可复现），九块默认
# 高度恰好 24~32mm 连续互异：
#
# - 六色族微差 = (−4, −3, −2, −1, 0, +1)mm → 26/27/28/29/30/31mm（完美梯度）；
# - 三色族微差 = (−4, −3, +4)mm → 24/25/32mm。
#
# **为什么取 ±4mm 而非更小**（防后人改回踩坑，此结论已穷举验证）：±1/±2mm **无解**
# （30mm 族 ±2 内仅 5 值 {28..32}、28mm 族 ±2 内仅 5 值 {26..30}，并集 7 值容不下
# 九块互异）；±3mm **有解**（反例：六色 27/28/29/30/32/33 + 三色 25/26/31）但需
# 两族错位取整、梯度不再连续。本表取 ±4mm 的理由：使六色族保持连续梯度 26~31mm、
# 九块 24~32mm 连续无重复、全部落在 10~60mm 校验量程内——表值不是「最小偏离」解
# （±3mm 也可解），取连续梯度为可读性/复现性优先。
_DEFAULT_HEIGHT_OFFSETS_BY_COLOR: dict[BlockColor, float] = {
    BlockColor.RED: -0.004,
    BlockColor.ORANGE: -0.003,
    BlockColor.YELLOW: -0.002,
    BlockColor.GREEN: -0.001,
    BlockColor.BLUE: 0.0,
    BlockColor.PURPLE: 0.001,
    BlockColor.CYAN: -0.004,
    BlockColor.PINK: -0.003,
    BlockColor.BROWN: 0.004,
}

# 默认高度唯一数据源（米）：默认布局各块的高度 = BLOCK_EDGE_BY_COLOR + 上表微差
# （构造期落进 Block.height；profile 物块参数节缺节时世界块取本值）
DEFAULT_BLOCK_HEIGHT_BY_COLOR: dict[BlockColor, float] = {
    color: BLOCK_EDGE_BY_COLOR[color] + offset for color, offset in _DEFAULT_HEIGHT_OFFSETS_BY_COLOR.items()
}


def resolved_block_heights(
    profile_blocks: Mapping[str, Mapping[str, object]], world_colors: Iterable[BlockColor]
) -> dict[BlockColor, float]:
    """profile 物块参数节 → 当前世界逐块高度（#1422 单源解析，runner 启动装配与
    面板「重置为档案值」共用——同一功能禁止重复实现）。

    默认布局高度（DEFAULT_BLOCK_HEIGHT_BY_COLOR）打底，档案 blocks 节
    （{color: {height}}）覆盖给定颜色；档案中不存在于当前世界块集的颜色跳过
    （六块世界载九块档案只应用子集，不把启动/重载打成损坏错误）。
    """
    present = set(world_colors)
    heights = {color: DEFAULT_BLOCK_HEIGHT_BY_COLOR[color] for color in present}
    for color_name, spec in profile_blocks.items():
        try:
            color = BlockColor(color_name)
        except ValueError:
            continue  # profile 存储层 schema 已拒非法颜色；此处防御性跳过
        if color in present:
            heights[color] = float(spec["height"])
    return heights


# 托盘默认位姿（工作台局部 +X 侧）
TRAY_DEFAULT_X = 0.18
TRAY_DEFAULT_Y = 0.0

# 任务卡默认摆位（工作台局部系，yaw=0；A5 卡半尺寸 CARD_HALF_X=0.074 /
# CARD_HALF_Y=0.105，#1423）。历史值 (0.05, ±0.16) 在 A4 时代（半尺寸 0.06×0.045，
# 卡 y 下缘 0.115 对板 y 上缘 0.105 净空 10mm）与托盘板不相交；#1423 改 A5 后卡
# 前缘探入托盘板角部（横 92.5mm × 纵 50mm 重叠，评审 S-2）。今值 (0.05, ±0.22)
# 的几何验算（工作台局部系，长度单位 mm；托盘板矩形 = 托盘中心 (0.18, 0) ±
# Plate 半宽 (148.5, 105)，即 x∈[31.5, 328.5]、y∈[-105, 105]）：
# - 卡 x∈[-24, 124] 与板 x∈[31.5, 328.5] 有交集，但卡 y∈[115, 325] 与板 y 无
#   交集 → 矩形不相交，垂直间隙 10mm（矩形不相交 ⇔ 至少一轴无交集）；
# - 方块散摆区（默认摆位：x ≤ −0.05；九块模式 brown (−0.05, 0, yaw=0.05) 的旋转
#   角点最大 x ≈ −35.3，六块模式最大角点 x ≈ −82.3）：卡 x 下缘 −24 > 块 x 上缘
#   −35.3 → x 向分离，间隙 ≈11mm（y 向块上缘 ≈ +116.4（黄块 yaw 微转角角点投影）
#   距卡 y 下缘 115 仅 1.4mm，故以 x 分离为准）；
# - 两卡互不重叠：y 区间 [115, 325] 与 [-325, -115] 间距 110mm；
# - 围栏/台面（±600）：卡外缘 x=124、y=325 均在界内，中心落在面板拖拽钳制界
#   （x ±526 / y ±495，clamp_point_to_fence 同口径）内；
# - 默认腕部相机（工具头悬停工作台中心正上方；默认安装参数 dy=0.056 使台面可见
#   四边形为 x∈[-339, 339]、y∈[-282, +170] 的不对称视野，中心偏 −y）：
#   **「完整可见 + 不与板/方块重叠」在默认机位下无解**——视野 y 上缘 +170/下缘
#   −282（不对称），而板（y ±105）/方块散摆区（y ±116）占住视野中央，卡须
#   |y| ≥ 210 才离板；完整可见界则因视野不对称分卡而有差：y+ 卡需 y ≤
#   170 − 105 = 65、y− 卡需 |y| ≤ 282 − 105 = 177，均小于离板必需 |y| ≥ 210
#   → 无解（不取两界均值——65/177 是两张卡各自的真实界）。A4 旧值
#   (0.05, ±0.16) 也只是 ~55% 部分可见（从来不是完整可见）。本值在对称约束下
#   取可见性上界：y+ 卡可见占比 ≈26%（实测 41×61 网格采样）、y− 卡 ≈79%
#   （视野不对称）；候选 (0.05, ±0.28) 实测 slot 1（y+）卡完全出框（四角
#   v∈[−975, −23]，0 像素），y− 卡在该位仍约 51% 可见（四角 v∈[1563, 2515]）
#   ——e2e 拍照链路测试改悬停机位后与默认卡位几何解耦。
DEFAULT_CARD_X = 0.05
DEFAULT_CARD_Y = 0.22


def default_world(
    seed: int | None = None,
    mount: ToolheadMount | None = None,
    collision_limits: CollisionLimits | None = None,
    nine_blocks: bool = False,
) -> SimWorld:
    """构造默认布局的仿真世界。seed 为世界级微扰随机源（release 落点抖动）。

    mount 为工具头安装参数（ADR 0018，默认取内置值：相机 dx=0.10 占位）；
    相机六参数进 ToolHead，吸盘下垂距离/倾角/静止长度进弹簧模型。
    collision_limits 为运动碰撞钳制超限阈值（issue #444 票 06，缺省取内置默认；
    测试可注入小阈值触发超限事件）。
    nine_blocks 为总决赛九块模式（#1421）：在六块基础上追加青/粉/棕 28mm 块
    （EXTRA_BLOCK_COLORS，无托盘槽位、只散摆台面）；块集选择由调用方在构造期
    定死，reset 跟随当前世界块集（SimWorld 层处理）。
    #1422 默认逐块高度互不相同（DEFAULT_BLOCK_HEIGHT_BY_COLOR，owner 裁决）；
    profile 物块参数节覆盖于装配期经 apply_block_heights 应用到世界块。
    """
    if mount is None:
        # ToolheadMount 延迟导入：解 config.mount ⟲ world 包环（issue #527）——
        # config.mount 在 import 区引用 world.entities.CAMERA_DX_DEFAULT，本模块
        # （world 包内）不得模块级反向依赖 config.mount 符号，类型在运行时取。
        from simulator.config.mount import ToolheadMount

        mount = ToolheadMount()
    workbench = Workbench(x=WORKBENCH_DEFAULT_X, y=WORKBENCH_DEFAULT_Y, yaw=0.0)
    toolhead = ToolHead(
        flange=RobotPose(
            x=WORKBENCH_DEFAULT_X,
            y=WORKBENCH_DEFAULT_Y,
            z=FLANGE_HOME_Z,
            qw=FLANGE_DOWN_QUATERNION[0],
            qx=FLANGE_DOWN_QUATERNION[1],
            qy=FLANGE_DOWN_QUATERNION[2],
            qz=FLANGE_DOWN_QUATERNION[3],
        ),
        camera_dx=mount.camera_dx,
        camera_dy=mount.camera_dy,
        camera_dz=mount.camera_dz,
        camera_rx=mount.camera_rx,
        camera_ry=mount.camera_ry,
        camera_rz=mount.camera_rz,
        spring=SuctionSpring(
            rest_length=mount.suction_rest_length,
            mount_drop=mount.suction_mount_drop,
            tilt_sx=mount.suction_tilt_sx,
            tilt_sy=mount.suction_tilt_sy,
        ),
    )
    default_blocks = _DEFAULT_BLOCKS + (_DEFAULT_EXTRA_BLOCKS if nine_blocks else ())
    # 逐块高度（#1422）：默认布局各块高度互不相同（DEFAULT_BLOCK_HEIGHT_BY_COLOR，
    # 确定性微差生成），构造期落进实体；profile 物块参数节覆盖时经
    # SimWorld.apply_block_heights 在装配期替换。
    blocks = [
        Block(color=color, x=x, y=y, yaw=yaw, height=DEFAULT_BLOCK_HEIGHT_BY_COLOR[color])
        for color, x, y, yaw in default_blocks
    ]
    tray = Tray(x=TRAY_DEFAULT_X, y=TRAY_DEFAULT_Y, yaw=0.0)
    task_cards = [
        TaskCard(slot_index=1, x=DEFAULT_CARD_X, y=DEFAULT_CARD_Y, yaw=0.0),
        TaskCard(slot_index=2, x=DEFAULT_CARD_X, y=-DEFAULT_CARD_Y, yaw=0.0),
    ]
    return SimWorld(
        workbench=workbench,
        toolhead=toolhead,
        blocks=blocks,
        tray=tray,
        task_cards=task_cards,
        seed=seed,
        collision_limits=collision_limits,
    )
