# SPDX-License-Identifier: Apache-2.0
"""携带旋转致偏心（#1937）——吸盘倾斜锥摆物理回归。

实机机理（用户 2026-09-25 现场澄清）：贴块吸附时居中，携带中腕部大旋转
（斜放块 → 槽角，Δyaw 40°+）过程中产生偏心——倾斜吸盘体随腕部旋转做锥摆，
焊接锁定抓取瞬间的相对位姿，块被锥摆弦长拖偏后释放。simulator.yaml
`suction.tilt_sx`（效应标定 4.0°——2026-09-27 块高 16mm 口径重标，按实机黄块事件
+1.2mm@Δ41° 复现）驱动本
行为；本测试锁物理链路（纯引擎，无渲染）：

- tilt=0 对照：携带旋转不产生偏心（焊接刚接、轴无倾）；
- tilt≠0：落点偏心随倾角增大（锥摆弦长单调），量级与效应标定一致；
- 落定姿态跟随腕部旋转（携带旋转已发生）。

改弹簧/焊接/吸附建模时本测试红 = 携带旋转致偏心行为被破坏（#1937 依赖）。
"""

from __future__ import annotations

import math

from sim_world_testkit import GRIP_Z, HOVER_Z, _down_pose

from simulator.config.mount import ToolheadMount
from simulator.world.entities import BlockColor
from simulator.world.layout import default_world

# 抓→放腕部旋转量（对齐实机黄块事件 Δyaw≈41°：45° 斜放 → 槽角）
_CARRY_YAW_DEG = 41.0


def _carry_release_walk_mm(tilt_sx: float, yaw_deg: float = _CARRY_YAW_DEG) -> tuple[float, float, float]:
    """居中吸附 → 抬升携旋转 yaw → 干净位释放；返回 (落点 dx, dy, 落定角, 单位 mm/°)。"""
    world = default_world(mount=ToolheadMount(suction_tilt_sx=tilt_sx))
    block = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    world.set_block_pose(block, 0.10, 0.10, 0.0)
    world.step(50)
    tx, ty = -0.10, 0.10  # 干净放置目标（工作台系）
    tx_b, ty_b = world.table_to_base(tx, ty)
    bx, by = world.table_to_base(block.x, block.y)
    yaw = math.radians(yaw_deg)
    world.move_flange(_down_pose(bx, by, HOVER_Z))
    world.move_flange(_down_pose(bx, by, GRIP_Z))
    assert world.grip() is block, "居中下探未吸上（实验前提破坏）"
    world.move_flange(_down_pose(bx, by, HOVER_Z, yaw=yaw))
    world.move_flange(_down_pose(tx_b, ty_b, HOVER_Z, yaw=yaw))
    world.move_flange(_down_pose(tx_b, ty_b, GRIP_Z + 0.001, yaw=yaw))
    res = world.release()
    return (res.x - tx) * 1000.0, (res.y - ty) * 1000.0, math.degrees(res.yaw)


def test_no_tilt_no_carry_eccentricity() -> None:
    """tilt=0 对照：焊接刚接下携带旋转零偏心（0.1mm 引擎噪声内）。"""
    dx, dy, yaw = _carry_release_walk_mm(0.0)
    assert math.hypot(dx, dy) < 0.1, f"tilt=0 携带旋转产生偏心 ({dx:+.2f},{dy:+.2f})mm——对照失效"
    assert abs(yaw - _CARRY_YAW_DEG) < 1.0, f"落定角 {yaw:.2f}° 未跟随腕部旋转"


def test_tilt_carry_eccentricity_scales_with_tilt() -> None:
    """tilt≠0：携带旋转偏心随倾角单调增大，效应标定值（4.0°→Δ41°≈1.2mm）落带内。

    带 ±0.4mm 容差：物理引擎接触/沉降随机源（世界级微扰）与压缩量差使弦长
    逐次有抖动；带宽锁的是量级与单调性，非逐位。
    """
    walk_small = math.hypot(*_carry_release_walk_mm(math.radians(3.0))[:2])
    walk_calib = math.hypot(*_carry_release_walk_mm(math.radians(4.0))[:2])
    walk_large = math.hypot(*_carry_release_walk_mm(math.radians(5.0))[:2])
    assert walk_small < walk_calib < walk_large, (
        f"偏心不随倾角单调：3.0°→{walk_small:.2f}mm 4.0°→{walk_calib:.2f}mm 5.0°→{walk_large:.2f}mm"
    )
    # simulator.yaml 效应标定锚：4.0°（16mm 块高重标）@ Δ41° ≈ 实机黄块事件 +1.2mm（#1937）
    assert 0.8 <= walk_calib <= 1.6, f"效应标定量级漂移：4.0°→{walk_calib:.2f}mm（期望 ≈1.2mm）"
