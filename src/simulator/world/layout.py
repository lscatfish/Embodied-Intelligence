# SPDX-License-Identifier: Apache-2.0
"""默认布局工厂。

参考真实拍照位（docs/design/coordinate-system.md §1：法兰位于基坐标系
X=-0.502, Y=-0.018, Z=0.588、法兰朝下）反推的自洽摆位：工作台中心就放在
拍照位正下方的负 X 区域，方块散摆在相机视野覆盖的台面来源区，托盘在
工作台局部 +X 侧。randomize_layout 在此基础上做种子化扰动。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from robot_protocol.pose import RobotPose
from simulator.world.entities import (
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

# 托盘默认位姿（工作台局部 +X 侧）
TRAY_DEFAULT_X = 0.18
TRAY_DEFAULT_Y = 0.0


def default_world(
    seed: int | None = None,
    mount: ToolheadMount | None = None,
    collision_limits: CollisionLimits | None = None,
) -> SimWorld:
    """构造默认布局的仿真世界。seed 为世界级微扰随机源（release 落点抖动）。

    mount 为工具头安装参数（ADR 0018，默认取内置值：相机 dx=0.10 占位）；
    相机六参数进 ToolHead，吸盘下垂距离/倾角/静止长度进弹簧模型。
    collision_limits 为运动碰撞钳制超限阈值（issue #444 票 06，缺省取内置默认；
    测试可注入小阈值触发超限事件）。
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
    blocks = [Block(color=color, x=x, y=y, yaw=yaw) for color, x, y, yaw in _DEFAULT_BLOCKS]
    tray = Tray(x=TRAY_DEFAULT_X, y=TRAY_DEFAULT_Y, yaw=0.0)
    task_cards = [
        TaskCard(slot_index=1, x=0.05, y=0.16, yaw=0.0),
        TaskCard(slot_index=2, x=0.05, y=-0.16, yaw=0.0),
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
