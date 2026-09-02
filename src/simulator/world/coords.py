# SPDX-License-Identifier: Apache-2.0
"""simulator/world/coords.py — 工作台局部系 ↔ 基坐标系纯坐标变换（单一实现）。

坐标约定见 docs/design/coordinate-system.md：工作台位姿（wx, wy, wyaw）在基坐标系，
方块/托盘/任务卡位姿挂工作台局部系；局部系 ↔ 基系为纯 yaw 平面刚体变换（yaw 逆时针
为正），朝向为纯加减法。本模块只含纯函数——零状态、无 I/O、无 asyncio，与 world 包
纪律一致（issue #869：从 SimWorld 聚合根抽出，world/world.py 方法改委托本模块，
同输入同输出、导入面零改动）。

SimWorld 的坐标换算方法（table_to_base / base_to_table / table_yaw_to_base /
base_yaw_to_table / _table_upright_quaternion）与吸附几何判定（xy_within_square）
全部委托本模块；`clamp_point_to_fence` 本体留在 world/world.py（已公开纯函数，
本模块不复制）。托盘槽位几何（entities.Tray 的 slot_center / slot_at）与板面
矩形判定（world.py `_points_on_plate` / `_rest_z_for_block` 角点生成）同样委托
本模块（issue #1090）——「父系位姿 (x, y, yaw) ↔ 子系点」的 2D 纯 yaw 平面
刚体变换全仓只此一处实现，任何父子系实例（工作台↔基系、托盘↔工作台系、
方块/板自身 yaw 角点）复用同一函数；coords 的「工作台」命名只是首个语义场景，
参数为普通浮点位姿，函数本体不引用任何工作台实体。
"""

from __future__ import annotations

import math

from robot_protocol.pose import rpy_to_quaternion


def table_to_base(wx: float, wy: float, wyaw: float, x: float, y: float) -> tuple[float, float]:
    """工作台局部系点 (x, y) → 基坐标系点（工作台位姿 wx/wy/wyaw，yaw 逆时针为正）。"""
    c, s = math.cos(wyaw), math.sin(wyaw)
    return (wx + c * x - s * y, wy + s * x + c * y)


def base_to_table(wx: float, wy: float, wyaw: float, bx: float, by: float) -> tuple[float, float]:
    """基坐标系点 (bx, by) → 工作台局部系点（工作台位姿 wx/wy/wyaw）。"""
    c, s = math.cos(wyaw), math.sin(wyaw)
    dx, dy = bx - wx, by - wy
    return (c * dx + s * dy, -s * dx + c * dy)


def table_yaw_to_base(wyaw: float, yaw: float) -> float:
    """工作台局部系朝向 → 基坐标系朝向（yaw 为纯加法）。"""
    return yaw + wyaw


def base_yaw_to_table(wyaw: float, yaw: float) -> float:
    """基坐标系朝向 → 工作台局部系朝向（yaw 为纯减法）。"""
    return yaw - wyaw


def table_upright_quaternion(wyaw: float) -> tuple[float, float, float, float]:
    """工作台系直立四元数：局部 yaw=0、+Z 朝上在基系对应的四元数 = Rz(wyaw)。

    供「把工作台局部系内的直立朝向换算为基系姿态」的场景复用——局部 yaw 归零 ⇔
    基系 Rz(工作台 yaw)，单一实现（不各算一遍）。
    """
    return rpy_to_quaternion(0.0, 0.0, wyaw)


def xy_within_square(c: float, s: float, dx: float, dy: float, half: float) -> bool:
    """偏移 (dx, dy) 经 yaw（cos=c, sin=s）转入局部系后，是否落入半边长 half 的正方形。"""
    return abs(c * dx + s * dy) <= half and abs(-s * dx + c * dy) <= half
