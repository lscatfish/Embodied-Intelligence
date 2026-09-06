# SPDX-License-Identifier: Apache-2.0
"""simulator 世界操作测试共享助手（tests/AGENTS.md「共享替身收敛 testkit」，issue #1143）。

世界抓取/放倒流程的纯 SimWorld 公开调用助手与抓取几何常量，曾在 world_model /
world_ops / panel_ux / yaw_animator / robot_server / layout_store / motion_executor /
e2e_assembly 八个文件逐字复制（同一抓取口径多处锁漂移风险）。本文件是唯一实现处：

- `GRIP_Z`：抓取时法兰高度（世界模型口径，ADR 0018 安装参数推导）。
- `HOVER_Z`：垂直下降前的悬停高度（先悬停再直降，避开斜向深穿透弹开轻量方块）。
- `_down_pose()`：法兰朝下工作姿态工厂（roll=π，绕 Z 可带 yaw）。
- `_descend_to()`：真实机器人抓放下压流程（悬停后直降）。
- `_grip_block()`：把法兰移到方块正上方悬停下探并吸取（前置成功断言）。
- `_tip_block_side()`：把方块在台面放倒（绕 X 转 90° 侧躺）并沉降。

只做公开接口调用，不涉及生产数学复刻；改抓取/放倒口径只动本文件。
"""

from __future__ import annotations

import math

from robot_protocol.pose import RobotPose, rpy_to_quaternion

# 抓取时法兰高度：台面 z=0 + 方块边长 0.03 = 方块顶面 0.03；flange_z=0.07 时
# 压缩量 = 0.03 - (0.07 - 0.06) = 0.02 ≥ 密封量（ADR 0018 安装参数口径）。
# #1422 起默认布局高度差异化（六色 26~31mm、仅 BLUE = 30mm）：本常量只对 30mm
# 块精确成立（30mm 块压缩量 0.02；26mm 块压缩量 ≈0.016——远高于密封门槛，无
# 功能性风险）——需要精确压缩量口径的用例选 BLUE 块，选块方负责口径。
GRIP_Z = 0.07
# 悬停高度：垂直下降前的水平到位高度（高于一切方块顶面 0.03，悬挂时无接触）
HOVER_Z = 0.2


def _down_pose(x: float, y: float, z: float, yaw: float = 0.0) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(math.pi, 0.0, yaw)
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


def _descend_to(world, x: float, y: float, z: float, hover_z: float = HOVER_Z) -> None:
    """真实机器人抓放下压流程：先平移到 (x,y) 悬停再垂直下降到 z。

    斜向深穿透会把轻量方块弹开（引擎深穿透接触求解的既有约束），直上直下与
    robot_server 的 movel(hover) → DESCEND 同口径。
    """
    world.move_flange(_down_pose(x, y, hover_z))
    world.move_flange(_down_pose(x, y, z))


def _grip_block(world, block, grip_z: float = GRIP_Z) -> None:
    """把法兰移到方块正上方（悬停后垂直下降）并吸取（前置成功断言）。"""
    bx, by = world.table_to_base(block.x, block.y)
    _descend_to(world, bx, by, grip_z)
    assert world.grip() is block


def _tip_block_side(world, block, settle_steps: int = 2000) -> None:
    """把方块在台面放倒（绕 X 转 90° 侧躺）并沉降（立方体侧躺中心高 = 半边长）。"""
    pose = world.block_pose(block)
    half = block.edge / 2.0
    q = rpy_to_quaternion(math.pi / 2, 0.0, 0.0)
    world.physics.set_pose(
        world.block_body(block),
        RobotPose(x=pose.x, y=pose.y, z=half, qw=q[0], qx=q[1], qy=q[2], qz=q[3]),
    )
    world.step(settle_steps)
