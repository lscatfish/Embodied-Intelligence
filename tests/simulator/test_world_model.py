# SPDX-License-Identifier: Apache-2.0
"""仿真世界模型测试：坐标换算、弹簧引擎化语义、抓放、随机布局、快照、工作半径。"""

import json
import math

import pytest
from sim_world_testkit import GRIP_Z, _descend_to, _down_pose, _grip_block

from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion
from simulator.config.mount import ToolheadMount
from simulator.world import coords
from simulator.world.entities import (
    BLOCK_EDGE_BY_COLOR,
    BLOCK_HEIGHT_MAX,
    BLOCK_HEIGHT_MIN,
    CARD_HALF_X,
    CARD_HALF_Y,
    CARD_Z,
    EXTRA_BLOCK_COLORS,
    SLOT_COLORS,
    TRAY_SLOT_HALF,
    Block,
    BlockColor,
    BlockState,
    LayoutBlock,
    LayoutCard,
    LayoutData,
)
from simulator.world.errors import SimulatorError, WorkRadiusExceededError
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, DEFAULT_BLOCK_HEIGHT_BY_COLOR, default_world
from simulator.world.spring import SUCTION_MAX_COMPRESSION, SUCTION_REST_LENGTH
from simulator.world.world import (
    PLATE_BODY,
    REMATERIALIZE_SETTLE_STEPS,
    SUCTION_BODY,
    TABLE_HALF_EXTENT,
    TABLE_SURFACE_Z,
    WORK_RADIUS,
)


def _block_base_xy(world, block) -> tuple[float, float]:
    return world.table_to_base(block.x, block.y)


def _engine_tip(world) -> tuple[float, float, float]:
    """引擎读吸嘴尖位置（基坐标系，票 04 判定数据源）。"""
    tip = world.physics.get_pose(SUCTION_BODY)
    return (tip.x, tip.y, tip.z)


def _engine_compression(world) -> float:
    """引擎读弹簧压缩量（票 04 判定数据源）。"""
    return world.physics.get_spring_compression(SUCTION_BODY)


# ---------- 坐标换算 ----------


# 接线锁豁免（tests/AGENTS.md「同一生产数学只锁一层」）：本方法层回代恒等数学已在
# test_world_coords.py（L0 锁 coords 纯函数层）为数值权威。本用例刻意保留以守卫
# SimWorld 方法对 coords.py 的**委托接线**——若委托参数序/工作台位姿传入错位，L0
# 纯函数拿不到 self.workbench，无法捕获。容差 1e-12 与 L0 一致，不降低断言敏感度。
def test_coordinate_transform_roundtrip() -> None:
    world = default_world()
    world.workbench.x, world.workbench.y, world.workbench.yaw = -0.4, 0.3, 0.7
    for x, y in [(0.0, 0.0), (0.12, -0.05), (-0.2, 0.18), (0.3, 0.3)]:
        bx, by = world.table_to_base(x, y)
        rx, ry = world.base_to_table(bx, by)
        assert rx == pytest.approx(x, abs=1e-12)
        assert ry == pytest.approx(y, abs=1e-12)


# 接线锁豁免（同 test_coordinate_transform_roundtrip）：yaw 回代 + yaw=0 闭式平移
# 均守卫 SimWorld 方法 → coords.py 的委托接线（yaw 数学数值权威在 L0 的
# test_yaw_round_trip / test_table_to_base_zero_yaw_is_pure_translation）。
def test_yaw_transform_roundtrip() -> None:
    world = default_world()
    world.workbench.yaw = -1.2
    assert world.base_yaw_to_table(world.table_yaw_to_base(0.5)) == pytest.approx(0.5)
    # 工作台 yaw=0 时局部系与基系重合
    world.workbench.yaw = 0.0
    assert world.table_to_base(0.1, 0.2) == pytest.approx((world.workbench.x + 0.1, world.workbench.y + 0.2))


# ---------- 弹簧语义（引擎化，issue #444 票 04：压缩量/吸嘴尖由引擎读） ----------


def test_spring_no_contact_when_flange_high() -> None:
    """法兰悬高：吸嘴尖停在无压缩位（静止长 0.06 下方），压缩量 0（引擎读）。"""
    world = default_world(seed=1)
    world.move_flange(_down_pose(0.3, 0.0, 0.5))
    tip = _engine_tip(world)
    assert tip[0] == pytest.approx(0.3, abs=1e-3)
    assert tip[1] == pytest.approx(0.0, abs=1e-3)
    assert tip[2] == pytest.approx(0.5 - SUCTION_REST_LENGTH, abs=1e-3)
    compression = _engine_compression(world)
    assert compression == pytest.approx(0.0, abs=1e-3)


def test_spring_max_compression_boundary() -> None:
    """压缩超限（>0.08 语义）：压缩量达到最大压缩量 0.08（引擎关节行程限位）后有
    定义良好行为——不再抛旧解析 SpringOverCompressionError；继续下压压缩量被限位
    钳住（轻微软性过冲），吸嘴尖停在方块顶面、方块不穿透台面。

    用 BLUE 块（默认等高，DEFAULT_BLOCK_HEIGHT 单源——#1816/#1422 等高语义不变，
    2026-09-27 起默认高 = 实测 16mm）：断言数值以默认块高顶面为口径校准
    （等高后任意块顶面同高，压缩量口径一致）。"""
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    bx, by = _block_base_xy(world, block)
    # 压缩量 0.08 对应法兰 z = 块顶 DEFAULT_BLOCK_HEIGHT + rest_length 0.06 − 0.08
    top_z = DEFAULT_BLOCK_HEIGHT
    _descend_to(world, bx, by, top_z + SUCTION_REST_LENGTH - SUCTION_MAX_COMPRESSION)
    compression = _engine_compression(world)
    assert compression == pytest.approx(SUCTION_MAX_COMPRESSION, abs=2e-3)
    tip = _engine_tip(world)
    assert tip[2] == pytest.approx(top_z, abs=2e-3)  # 停在方块顶面
    world.refresh_block(block)
    assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=2e-3)  # 方块未穿透台面
    # 继续下压 5mm：压缩量被行程限位钳住（不再显著增大，轻微软性过冲）
    world.move_flange(_down_pose(bx, by, top_z + SUCTION_REST_LENGTH - SUCTION_MAX_COMPRESSION - 0.005))
    compression2 = _engine_compression(world)
    assert compression2 >= compression
    assert compression2 <= SUCTION_MAX_COMPRESSION + 0.01


def test_spring_tilt_shifts_tip_xy_and_compression() -> None:
    """轴向小倾角（绕法兰局部 X 转 sx）：吸嘴尖 XY 偏移与压缩语义与解析模型一致（引擎读）。

    法兰朝下姿态下轴偏向基系 +Y：axis_local = Rz0·Ry0·Rx(sx)·(0,0,1) = (0, −sin sx, cos sx)；
    法兰朝下 R=diag(1,−1,−1) → 基系轴 = (0, sin sx, −cos sx)。无接触尖 = 法兰 + 轴·L；
    接触时压缩沿轴解算：δ = 穿透深度 / cos sx，吸嘴尖停在接触面上且 XY 随压缩回缩。
    压缩量与尖位置由引擎弹簧滑块给出（vs 旧解析 SuctionSpring.contact()）。
    """
    sx = 0.1
    length = SUCTION_REST_LENGTH
    mount = ToolheadMount(suction_tilt_sx=sx)
    world = default_world(seed=1, mount=mount)
    flange_z = length * math.cos(sx)
    # 无穿透临界：尖正好落在台面 z=0，基系 +Y 偏 L·sin(sx)
    world.move_flange(_down_pose(0.2, 0.0, flange_z))
    tip = _engine_tip(world)
    assert tip[0] == pytest.approx(0.2, abs=1e-3)
    assert tip[1] == pytest.approx(length * math.sin(sx), abs=1e-3)
    assert tip[2] == pytest.approx(0.0, abs=1e-3)
    # 法兰压低 0.01：δ = 0.01/cos(sx)，尖停在 z=0，XY = 法兰 + 轴_xy·(L−δ)
    world.move_flange(_down_pose(0.2, 0.0, flange_z - 0.01))
    delta = 0.01 / math.cos(sx)
    compression = _engine_compression(world)
    assert compression == pytest.approx(delta, abs=5e-4)
    tip2 = _engine_tip(world)
    assert tip2[1] == pytest.approx((length - delta) * math.sin(sx), abs=1e-3)
    assert tip2[2] == pytest.approx(0.0, abs=1e-3)


def test_spring_tilt_beyond_horizontal_rejected() -> None:
    """倾角大到轴不再指向法兰工作方向（局部 +Z 分量 ≤ 0）：非法安装，构造即抛错。"""
    from simulator.world.spring import SuctionSpring

    with pytest.raises(ValueError, match="倾角"):
        SuctionSpring(tilt_sx=math.pi / 2)


def test_spring_mount_drop_lowers_tip() -> None:
    """安装点下垂距离：无压缩吸嘴尖 = 法兰下方 mount_drop + rest_length（安装几何，无倾角）。"""
    from simulator.world.spring import SuctionSpring

    spring = SuctionSpring(mount_drop=0.02)
    flange = _down_pose(0.3, 0.4, 0.5)
    assert spring.tip_rest(flange) == pytest.approx((0.3, 0.4, 0.5 - 0.02 - SUCTION_REST_LENGTH), abs=1e-12)


# ---------- 吸取（吸附判定 = 吸嘴投影圆完全落入方块顶面，ADR 0018） ----------


def test_grip_success_and_block_follows_flange() -> None:
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    # 故意带 5mm 偏移（投影圆半径 4.5mm：5+4.5=9.5 ≤ 块半宽 15，完全落入），验证跟随旋转语义
    _descend_to(world, bx + 0.005, by, GRIP_Z)
    assert world.grip() is block
    assert block.state is BlockState.GRIPPED
    assert world.toolhead.holding is block
    # 平移 +0.1 并绕 Z 转 0.3rad：方块按 rz 差值旋转偏移跟随（weld 引擎约束承担）
    world.move_flange(_down_pose(bx + 0.005 + 0.1, by + 0.02, 0.3, yaw=0.3))
    nbx, nby = _block_base_xy(world, block)
    # 引擎吸嘴尖有亚毫米级沉降噪声：1e-4 容差（旧解析模型 1e-9 已不适用）
    assert nbx == pytest.approx(bx + 0.1 + 0.005 - 0.005 * math.cos(0.3), abs=1e-4)
    assert nby == pytest.approx(by + 0.02 - 0.005 * math.sin(0.3), abs=1e-4)
    # rz 旋转语义由引擎验证：weld 后法兰转 rz，方块 yaw 跟上（工作台 yaw=0，表系=基系）
    assert block.yaw == pytest.approx(0.3, abs=1e-3)


def test_grip_containment_boundary() -> None:
    """投影圆口径的边界带：偏移 10.4mm 时圆仍在块内（10.4+4.5=14.9 ≤ 块半宽 15）可吸；
    偏移 10.6mm 时圆探出块边（15.1>15）→ 拒吸。旧半径口径（10mm）下两者都是 miss。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    _descend_to(world, bx + 0.0104, by, GRIP_Z)
    assert world.grip() is block
    world.release()

    world2 = default_world(seed=1)
    block2 = world2.blocks[0]
    bx2, by2 = _block_base_xy(world2, block2)
    _descend_to(world2, bx2 + 0.0106, by2, GRIP_Z)
    assert world2.grip() is None
    assert block2.state is BlockState.ON_TABLE


def test_grip_containment_uses_block_yaw() -> None:
    """投影圆包含判定在方块局部系（含 yaw）：方块转 45° 后，沿基系 X 偏 14mm
    （局部两轴各 14·cos45°≈9.9mm，9.9+4.5≤15 完全落入）可吸；偏 15mm
    （局部各 ≈10.6mm，10.6+4.5>15 探出）拒吸。

    方块 yaw 经引擎位姿写入（set_block_pose，实体 = 引擎刚体视图，ADR 0019）。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    world.set_block_pose(block, block.x, block.y, math.pi / 4)
    bx, by = _block_base_xy(world, block)
    _descend_to(world, bx + 0.014, by, GRIP_Z)
    assert world.grip() is block

    world2 = default_world(seed=1)
    block2 = world2.blocks[0]
    world2.set_block_pose(block2, block2.x, block2.y, math.pi / 4)
    bx2, by2 = _block_base_xy(world2, block2)
    _descend_to(world2, bx2 + 0.015, by2, GRIP_Z)
    assert world2.grip() is None


def test_grip_with_tilted_suction_uses_tip_position() -> None:
    """吸盘带安装倾角时判定参考点是倾斜后的吸嘴尖（不再是法兰 XY 投影）。

    tilt_sx=0.3、法兰朝下：基系轴 = (0, sin0.3, −cos0.3)；GRIP_Z 压缩
    δ=0.02/cos0.3≈0.0209，接触解算后的吸嘴尖相对法兰 +Y 偏 (L−δ)·sin0.3≈11.6mm。
    法兰正对方块 → 接触尖偏出 11.6mm，投影圆探出块边（11.6+4.5>15）→ 拒吸；
    法兰 −Y 预偏无压缩尖偏移量 L·sin0.3≈17.7mm（接触尖落在块心附近）→ 吸附成功。

    倾角经引擎模型构建参数生效：default_world(mount=...) 在构造时把倾角写进引擎
    弹簧滑块（事后改 toolhead.spring 不重建引擎模型，旧解析语义已退役）。
    """
    sx = 0.3
    tip_shift = SUCTION_REST_LENGTH * math.sin(sx)
    mount = ToolheadMount(suction_tilt_sx=sx)
    world = default_world(seed=1, mount=mount)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    _descend_to(world, bx, by, GRIP_Z)
    assert world.grip() is None, "法兰正对时倾斜吸嘴尖已偏出方块顶面"

    world2 = default_world(seed=1, mount=mount)
    block2 = world2.blocks[0]
    bx2, by2 = _block_base_xy(world2, block2)
    _descend_to(world2, bx2, by2 - tip_shift, GRIP_Z)
    assert world2.grip() is block2


def test_grip_miss_out_of_radius() -> None:
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    _descend_to(world, bx + 0.05, by, GRIP_Z)
    assert world.grip() is None
    assert block.state is BlockState.ON_TABLE
    assert world.toolhead.holding is None


def test_grip_light_contact_attaches() -> None:
    """轻接触吸附（issue #508 新语义判别用例）：接触即吸，不再要求压缩量 ≥ 0.01（密封门槛退役）。

    悬高 0.5m 开泵：投影圆不在任何方块内 → grip 返回 None 但 pump_on 为 True（泵开着
    未吸到不报错）；垂直下探到压缩量 ≈0.005 < 旧阈值 0.01 的法兰高度（块高 16mm +
    静止长 0.06 − 0.005 = 0.071，吸嘴尖与方块顶面接触），step 后持续判定自动吸附
    ——判定只由「引擎接触 + 投影圆包含」决定。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    # 悬高 0.5m：泵开但无接触 → 未吸到（正常业务结果，不报错）
    world.move_flange(_down_pose(bx, by, 0.5))
    assert world.grip() is None
    assert world.toolhead.pump_on is True
    assert world.toolhead.holding is None
    # 下探到压缩量 ≈0.005（< 0.01，旧密封门槛不再需要）但吸嘴尖与方块顶面接触中
    world.move_flange(_down_pose(bx, by, DEFAULT_BLOCK_HEIGHT + SUCTION_REST_LENGTH - 0.005))
    world.step(50)
    assert world.toolhead.holding is block
    assert block.state is BlockState.GRIPPED


def test_pump_on_auto_attach_on_descend() -> None:
    """先开泵再下探：悬停开泵（grip 返回 None）→ 垂直下探到 GRIP_Z → 持续判定自动吸附。

    泵开期间在物理步进收敛点持续判定（issue #508 US 2）：吸嘴尖接触方块顶面且投影圆
    完全落入顶面即吸附，不需要掐按按钮的时机。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    world.move_flange(_down_pose(bx, by, 0.2))  # 悬停
    assert world.grip() is None  # 泵开但未接触
    assert world.toolhead.pump_on is True
    world.move_flange(_down_pose(bx, by, GRIP_Z))  # 垂直下探（运动沉降子步中持续判定）
    assert world.toolhead.holding is block
    assert block.state is BlockState.GRIPPED


def test_grip_twice_idempotent() -> None:
    """已持有再开泵：幂等无异常、holding 不变（泵开关模型，不再抛 GripperBusyError）。

    grip() 返回 `self.toolhead.holding`（当前持有契约）——已持有时第二次开泵返回同一方块。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    assert world.grip() is block
    assert world.toolhead.holding is block
    assert world.toolhead.pump_on is True


# ---------- 放下与落槽判定 ----------


def test_release_into_matching_slot() -> None:
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.BLUE)  # 30mm 块（默认微差 0）
    _grip_block(world, block)
    yaw_before = block.yaw  # weld 保持默认散摆 yaw（BLUE 默认 -0.2），落槽后同值
    cx, cy = world.tray.slot_center(BlockColor.BLUE)
    bx, by = world.table_to_base(cx, cy)
    world.move_flange(_down_pose(bx, by, 0.2))
    result = world.release()
    assert result.block_color is BlockColor.BLUE
    assert result.slot_color is BlockColor.BLUE
    assert result.color_matched is True
    assert block.state is BlockState.IN_SLOT
    assert world.toolhead.holding is None
    # 释放 = 引擎自由落体：方块落定在槽心（1e-4 容差，weld 姿态保持 + 垂直下落），
    # 不再有旧人工落点微扰（引擎沉降是唯一差异源，见 devlog 票 05）
    assert result.x == pytest.approx(cx, abs=1e-4)
    assert result.y == pytest.approx(cy, abs=1e-4)
    assert result.yaw == pytest.approx(yaw_before, abs=1e-3)  # 姿态保持（垂直下落不旋转）
    assert block.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)


def test_release_into_wrong_color_slot_allowed() -> None:
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    _grip_block(world, block)
    # 红块放进蓝槽：允许放错，color_matched=False 暴露 agent 逻辑错误
    cx, cy = world.tray.slot_center(BlockColor.BLUE)
    bx, by = world.table_to_base(cx, cy)
    world.move_flange(_down_pose(bx, by, 0.2))
    result = world.release()
    assert result.slot_color is BlockColor.BLUE
    assert result.color_matched is False
    assert block.state is BlockState.IN_SLOT


def test_release_outside_tray() -> None:
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    # 落在台面空处（工作台局部原点，托盘在局部 +X 侧覆盖不到）
    bx, by = world.table_to_base(0.0, 0.0)
    world.move_flange(_down_pose(bx, by, 0.2))
    result = world.release()
    assert result.slot_color is None
    assert result.color_matched is None
    assert block.state is BlockState.ON_TABLE


def test_release_empty_idempotent() -> None:
    """空泵关泵（RELEASE）：返回 None、无异常、pump_on 为 False（不再抛 EmptyGripperError）。"""
    world = default_world(seed=1)
    assert world.release() is None
    assert world.toolhead.pump_on is False


def test_release_turns_pump_off() -> None:
    """持有中关泵：解焊沉降落定，holding=None、pump_on=False（issue #508 US 4）。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    assert world.toolhead.pump_on is True
    result = world.release()
    assert result is not None
    assert world.toolhead.holding is None
    assert world.toolhead.pump_on is False
    assert block.state is BlockState.ON_TABLE


def test_release_under_pressure_does_not_slide() -> None:
    """关泵受压不滑走（spec 测试决策 5 防回归）：关泵后吸盘仍下压（弹簧有压缩）时，
    方块只脱附不横移——XY 位移在摩擦容差内（摩擦由引擎结算，本 issue 该点零改动，
    用例固化语义防回归；issue #508 US5）。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    lx, ly = block.x, block.y  # 抓取前方块中心（工作台局部系）
    _grip_block(world, block)  # 法兰停在 GRIP_Z=0.07，弹簧压缩 ≈0.02
    assert world.toolhead.holding is block
    # 不抬升法兰直接关泵：方块脱附落回，但吸嘴尖仍压在方块顶面（弹簧压缩保持，
    # 方块被夹在吸盘与台面之间）——摩擦由引擎结算，方块不应被侧向推滑
    result = world.release()
    assert result is not None
    assert world.toolhead.holding is None
    assert result.x == pytest.approx(lx, abs=5e-3)
    assert result.y == pytest.approx(ly, abs=5e-3)
    assert block.state is BlockState.ON_TABLE


def test_reset_turns_pump_off() -> None:
    """reset：泵回关闭、无持有的干净状态（issue #508 US 13）。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    bx, by = _block_base_xy(world, block)
    world.move_flange(_down_pose(bx, by, 0.2))
    world.grip()  # 泵开（悬高未吸到）
    assert world.toolhead.pump_on is True
    world.reset_to_default()
    assert world.toolhead.pump_on is False
    assert world.toolhead.holding is None


def test_randomize_turns_pump_off() -> None:
    """randomize：整体重摆 = 泵关（不会摆完立刻又吸上，issue #508 US 14）。"""
    world = default_world(seed=1)
    world.grip()  # 泵开（默认悬停位，未接触）
    assert world.toolhead.pump_on is True
    world.randomize_layout(7)
    assert world.toolhead.pump_on is False
    assert world.toolhead.holding is None


# ---------- 被吸方块参与碰撞（issue #444 票 05：weld 约束 + 引擎碰撞物理） ----------


def test_carry_contacts_plate_then_release_rests_on_plate() -> None:
    """搬运到板上空 → 下降使块底触板面（板面提供支撑，被挡不陷入）→ 释放后停在板面。

    块底 z≈Plate.thickness=0.0026（引擎接触支撑，不穿透板内）；落点为板上非槽位，
    state=ON_TABLE、slot_color=None。直接验证「放置时块底触板即停、RELEASE 后落板面」。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    # 板上非槽位（工作台局部系，落在板面范围内且不在任一槽口）
    tx, ty = 0.2, 0.08
    assert world.tray.slot_at(tx, ty) is None
    bx, by = world.table_to_base(tx, ty)
    world.move_flange(_down_pose(bx, by, 0.2))  # 悬停板上
    world.move_flange(_down_pose(bx, by, GRIP_Z))  # 垂直下降：块底触板面被挡
    result = world.release()
    assert result.slot_color is None
    assert block.state is BlockState.ON_TABLE
    assert block.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)  # 不陷入板内


def test_release_free_fall_lands_without_penetration() -> None:
    """释放 = 删 weld 自由落体：块底悬在 ~2cm 高处松手，落台面静止且不穿透（z≈0，非负）。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    bx, by = world.table_to_base(block.x, block.y)
    # 抬升到块底离台面 ~2cm（弹簧平衡压缩使 offset≈0.08：法兰 z=0.02+0.08=0.096，
    # 块高 16mm 口径）
    world.move_flange(_down_pose(bx, by, 0.096))
    assert 0.015 <= block.z <= 0.025, f"块底应悬在 ~2cm，实测 {block.z:.4f}"
    result = world.release()
    assert result.slot_color is None
    assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)
    assert block.z >= -1e-4  # 不穿透台面
    assert block.state is BlockState.ON_TABLE


def test_carrying_block_into_plate_is_physically_blocked() -> None:
    """被吸方块搬运途中撞板：碰撞物理存在——块被板挡住/推动板，但绝不会穿过板到另一侧。

    低高度横向搬运（块底与板面高度重叠）到板区深处：若引擎无碰撞，块会自由穿过板
    悬在板区上方；实际块被板物理阻挡（块右缘不越过板右缘，且板被推移 = 碰撞力传导）。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    bx, by = world.table_to_base(block.x, block.y)
    world.move_flange(_down_pose(bx, by, 0.091))  # 低搬运高度：块底 ≈0.004，与板侧重叠
    plate0 = world.physics.get_pose(PLATE_BODY)
    plate_left = world.table_to_base(world.tray.x - world.tray.plate.half_x, 0.0)[0]
    # 目标 = 板左缘 + 0.10：位于板区深处（无碰撞时块会悬在板区中央）
    world.move_flange(_down_pose(plate_left + 0.10, by, 0.091))
    world.step(300)
    pb = world.block_pose(block)
    pp = world.physics.get_pose(PLATE_BODY)
    # 碰撞发生了：板被推动（碰撞力经块传导到板）
    assert abs(pp.x - plate0.x) > 1e-3, "被吸方块撞板应推动板（碰撞物理），实测板未动"
    # 块未穿越板到另一侧（块右缘不越过板右缘）
    assert pb.x + block.edge / 2.0 <= pp.x + world.tray.plate.half_x + 1e-3
    # 块未掉进台面之下
    assert block.z >= -1e-3


# ---------- 随机布局 ----------


def test_randomize_layout_same_seed_reproducible() -> None:
    w1 = default_world()
    w1.randomize_layout(42)
    w2 = default_world()
    w2.randomize_layout(42)
    assert w1.snapshot() == w2.snapshot()


def test_randomize_layout_different_seed_differs() -> None:
    w1 = default_world()
    w1.randomize_layout(42)
    w2 = default_world()
    w2.randomize_layout(43)
    snap1, snap2 = w1.snapshot(), w2.snapshot()
    assert snap1["workbench"] != snap2["workbench"] or snap1["blocks"] != snap2["blocks"]


def test_randomize_layout_keeps_blocks_on_table() -> None:
    world = default_world(seed=1)
    _grip_block(world, world.blocks[0])
    world.randomize_layout(7)
    assert world.toolhead.holding is None
    assert all(b.state is BlockState.ON_TABLE for b in world.blocks)


def test_randomize_layout_blocks_rest_non_overlapping() -> None:
    """randomize_layout 引擎内 3D 不重叠（ADR 0019）：全部静置台面（z≈0）、两两中心距 ≥ 各自边长。"""
    world = default_world(seed=1)
    world.randomize_layout(42)
    positions = [(b["x"], b["y"]) for b in world.snapshot()["blocks"]]
    blocks = world.blocks
    for i, (x, y) in enumerate(positions):
        for j in range(i + 1, len(positions)):
            px, py = positions[j]
            assert math.hypot(x - px, y - py) >= max(blocks[i].edge, blocks[j].edge) - 1e-9
    assert all(abs(b.z) <= 1e-3 for b in world.blocks)


def test_randomize_layout_tray_in_scatter_area_blocks_stay_on_table() -> None:
    """托盘拖入散摆区时 randomize_layout 不穿板/叠板（issue #1093）：散摆排除托盘板
    占用区域——全部方块静置台面（z≈0）、两两不重叠、且 footprint 不与托盘板相交，
    不会因初始穿透被引擎推上板面/弹出。托盘位姿本身不被 randomize 改动。
    """
    world = default_world(seed=1)
    # 托盘拖到散摆区中央（面板 /api/tray/move 合法可达）：板覆盖散摆区大部分面积
    world.set_tray_pose(-0.1, 0.0, 0.0)
    world.randomize_layout(42)
    # 全部静置台面（穿板/叠板/被弹出的方块 z 不会 ≈0）
    assert all(abs(b.z) <= 1e-3 for b in world.blocks)
    # 两两中心距 ≥ 各自边长（沿用既有不重叠断言）
    positions = [(b["x"], b["y"]) for b in world.snapshot()["blocks"]]
    blocks = world.blocks
    for i, (x, y) in enumerate(positions):
        for j in range(i + 1, len(positions)):
            px, py = positions[j]
            assert math.hypot(x - px, y - py) >= max(blocks[i].edge, blocks[j].edge) - 1e-9
    # footprint 四角均不在托盘板矩形内（散摆必须绕板；几何判据从公开实体直接计算）
    tray = world.tray
    c, s = math.cos(tray.yaw), math.sin(tray.yaw)
    for b in world.blocks:
        bc, bs = math.cos(b.yaw) * b.edge / 2.0, math.sin(b.yaw) * b.edge / 2.0
        for cx, cy in (
            (b.x + bc + bs, b.y + bs - bc),
            (b.x + bc - bs, b.y + bs + bc),
            (b.x - bc + bs, b.y - bs - bc),
            (b.x - bc - bs, b.y - bs + bc),
        ):
            dx, dy = cx - tray.x, cy - tray.y
            assert not (abs(c * dx + s * dy) <= tray.plate.half_x and abs(-s * dx + c * dy) <= tray.plate.half_y), (
                f"{b.color} footprint 与托盘板相交"
            )
    # 托盘位姿保持裁判拖入的位置（randomize 不重摆托盘）
    assert (world.tray.x, world.tray.y, world.tray.yaw) == pytest.approx((-0.1, 0.0, 0.0))


# ---------- 九块模式（#1421：青/粉/棕 28mm 台面散块） ----------


def test_default_world_nine_blocks_mode() -> None:
    """default_world(nine_blocks=True) 九块模式（#1421）：六块 + 青/粉/棕 28mm 散块。

    九色各一、三色边长 0.028（六色 0.03）、托盘六槽不变（三色无槽位——槽位表
    只含六色）、默认散摆两两中心距 ≥ 各自边长（无重叠）。
    """
    world = default_world(nine_blocks=True, seed=42)
    assert len(world.blocks) == 9
    for block in world.blocks:
        assert block.edge == BLOCK_EDGE_BY_COLOR[block.color]
        assert block.state is BlockState.ON_TABLE
    for color in EXTRA_BLOCK_COLORS:
        assert BLOCK_EDGE_BY_COLOR[color] == 0.028
    # 托盘槽位只含六色（SLOT_COLORS 不变，三色无槽位）
    assert tuple(world.tray.slot_centers()) == SLOT_COLORS
    # 默认散摆无重叠（中心距 ≥ 各自边长；九块在散摆区互不压板/卡）
    blocks = world.blocks
    for i in range(len(blocks)):
        for j in range(i + 1, len(blocks)):
            assert math.hypot(blocks[i].x - blocks[j].x, blocks[i].y - blocks[j].y) >= max(
                blocks[i].edge, blocks[j].edge
            )


@pytest.mark.parametrize("nine_blocks", [False, True])
def test_default_layout_cards_clear_of_plate_blocks_and_fence(nine_blocks: bool) -> None:
    """默认布局 3D 无重叠（#1423 评审 S-2 修复锚）：A5 任务卡默认 (0.05, ±0.22) 与
    托盘板矩形、方块散摆区、另一张卡两两不相交，卡整体留在围栏/台面（±0.6）内。
    六块/九块模式同锚（卡片位姿与块集无关）。注：(0.05, ±0.28) 是曾被实证推翻的
    候选值（见 layout.py DEFAULT_CARD_Y 注释），非本锚定格值。"""
    world = default_world(nine_blocks=nine_blocks, seed=1)
    cards = sorted(world.task_cards, key=lambda c: c.slot_index)
    assert len(cards) == 2
    # 默认卡 yaw=0（轴对齐 → 区间判据成立）
    assert all(c.yaw == pytest.approx(0.0) for c in cards)

    def card_rect(card) -> tuple[float, float, float, float]:
        """任务卡 footprint（轴对齐）：(x_min, x_max, y_min, y_max)。"""
        return (card.x - CARD_HALF_X, card.x + CARD_HALF_X, card.y - CARD_HALF_Y, card.y + CARD_HALF_Y)

    def disjoint(a, b) -> bool:
        """轴对齐矩形不相交 ⇔ 至少一轴无交集。"""
        return a[1] <= b[0] or b[1] <= a[0] or a[3] <= b[2] or b[3] <= a[2]

    plate = world.tray.plate
    assert world.tray.yaw == pytest.approx(0.0)
    plate_rect = (
        world.tray.x - plate.half_x,
        world.tray.x + plate.half_x,
        world.tray.y - plate.half_y,
        world.tray.y + plate.half_y,
    )
    for card in cards:
        # 与托盘板不相交（#1423 S-2：A5 卡曾探入板角 92.5mm×50mm）
        assert disjoint(card_rect(card), plate_rect)
        # 与方块散摆区不相交：卡 x 下缘 ≥ 各块旋转 footprint 的 x 上缘（角点经
        # coords 旋转投影，默认方块 x ≤ −0.05 而卡 x 下缘 = 0.05 − 0.074 = −0.024）
        for block in world.blocks:
            max_corner_x = max(
                coords.table_to_base(block.x, block.y, block.yaw, sx * block.edge / 2, sy * block.edge / 2)[0]
                for sx, sy in ((1.0, 1.0), (1.0, -1.0), (-1.0, 1.0), (-1.0, -1.0))
            )
            assert card_rect(card)[0] >= max_corner_x
    # 两卡互不重叠
    assert disjoint(card_rect(cards[0]), card_rect(cards[1]))
    # 围栏/台面内（卡外缘不出 ±TABLE_HALF_EXTENT）
    for card in cards:
        assert abs(card.x) + CARD_HALF_X <= TABLE_HALF_EXTENT
        assert abs(card.y) + CARD_HALF_Y <= TABLE_HALF_EXTENT


def test_randomize_layout_nine_blocks_scatter() -> None:
    """randomize_layout 九块散摆（#1421）：三色块只散摆台面、不进槽——全部块静置
    台面（z≈0）、两两中心距 ≥ 各自边长、落点不在任何槽位（几何再推导 ON_TABLE）。
    """
    world = default_world(nine_blocks=True, seed=1)
    world.randomize_layout(42)
    assert all(b.state is BlockState.ON_TABLE for b in world.blocks)
    assert all(abs(b.z) <= 1e-3 for b in world.blocks)
    positions = [(b["x"], b["y"]) for b in world.snapshot()["blocks"]]
    blocks = world.blocks
    for i, (x, y) in enumerate(positions):
        for j in range(i + 1, len(positions)):
            px, py = positions[j]
            assert math.hypot(x - px, y - py) >= max(blocks[i].edge, blocks[j].edge) - 1e-9
        assert world.tray.slot_at(x, y) is None  # 散摆排除板矩形，落点不进槽


def test_block_edge_defaults_by_color_and_explicit_honored() -> None:
    """Block.edge 契约（#1421 评审 P2-3）：默认按色取（六色 0.03、三色 0.028）；
    构造显式传 edge 不被按色默认覆盖（__post_init__ 仅 None 时按色取）。"""
    assert Block(color=BlockColor.RED, x=0.0, y=0.0).edge == 0.03
    assert Block(color=BlockColor.YELLOW, x=0.0, y=0.0).edge == 0.03
    assert Block(color=BlockColor.CYAN, x=0.0, y=0.0).edge == 0.028
    assert Block(color=BlockColor.BROWN, x=0.0, y=0.0).edge == 0.028
    # 显式传值 honored：与按色默认不同也保留（不是无条件覆盖）
    assert Block(color=BlockColor.RED, x=0.0, y=0.0, edge=0.025).edge == 0.025
    assert Block(color=BlockColor.CYAN, x=0.0, y=0.0, edge=0.031).edge == 0.031


# ---------- 逐块高度（#1422：height per-block，默认 = 该色边长） ----------


def test_block_height_defaults_to_edge_and_explicit_honored() -> None:
    """Block.height 契约（#1422）：默认 = 该块解析后的 edge（默认 = 边长）；显式
    传 edge 时 height 跟随 edge（先按色/显式解析 edge，再取 height）；
    显式传 height 不被覆盖。"""
    assert Block(color=BlockColor.RED, x=0.0, y=0.0).height == 0.03
    assert Block(color=BlockColor.BROWN, x=0.0, y=0.0).height == 0.028
    # 显式 edge honored → height 跟随（默认 = 该块边长语义）
    assert Block(color=BlockColor.RED, x=0.0, y=0.0, edge=0.025).height == 0.025
    # 显式 height honored（不与按色默认互斥，默认布局高度经此进入实体）
    assert Block(color=BlockColor.RED, x=0.0, y=0.0, height=0.045).height == 0.045
    assert Block(color=BlockColor.RED, x=0.0, y=0.0, edge=0.025, height=0.04).height == 0.04


def test_default_world_heights_equal() -> None:
    """默认布局等高（缺 profile 高度统一默认块高——六块/九块全部等高 16mm（实测），
    顶面边长仍六色 30mm、三色 28mm，等高不表示边长；全部落在 10~60mm 校验量程
    内；同种子构造逐位可复现）。逐块调参能力（apply_block_heights/profile blocks
    节覆盖）单独在下方 test_apply_block_heights_* 验证。"""
    six = default_world(seed=42)
    six_heights = [block.height for block in six.blocks]
    assert six_heights == [DEFAULT_BLOCK_HEIGHT_BY_COLOR[b.color] for b in six.blocks]
    assert all(h == DEFAULT_BLOCK_HEIGHT for h in six_heights)
    nine = default_world(nine_blocks=True, seed=42)
    nine_heights = [block.height for block in nine.blocks]
    assert len(nine_heights) == 9
    assert all(h == DEFAULT_BLOCK_HEIGHT for h in nine_heights)
    for height in nine_heights:
        assert BLOCK_HEIGHT_MIN <= height <= BLOCK_HEIGHT_MAX
    # 可复现：同种子默认布局逐位一致
    assert default_world(seed=7).panel_view() == default_world(seed=7).panel_view()


def test_apply_block_heights_engine_mirror() -> None:
    """引擎侧高度生效（#1422）：apply_block_heights 更新块高度并重建引擎——
    立台面块底高 z ≈ 0、质心 z ≈ height/2、顶面 = z + height；world 块 height 与
    引擎盒体半尺寸一致（get_pose 中心 + step 沉降后由引擎解算）。"""
    world = default_world(seed=42)
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    world.apply_block_heights({BlockColor.RED: 0.045})
    assert red.height == 0.045
    world.step(50)
    assert red.z == pytest.approx(0.0, abs=1e-3)  # 底面贴台面
    pose = world.block_pose(red)
    assert pose.z == pytest.approx(red.z + red.height / 2.0, abs=1e-3)  # 质心 = 底 + 半高
    # 顶面 = z + height：渲染快照 blocks[].height 与引擎几何一致（出图消费同一读数）
    assert world.render_snapshot().as_view_dict()["blocks"] == world.panel_view()["blocks"]


def test_apply_block_heights_validation() -> None:
    """validate_block_height 与 apply_block_heights 前置（#1422）：未知颜色/越界
    （10~60mm 外）/非数值一律 SimulatorError；失败零写入（世界快照不变）。"""
    world = default_world(seed=42)
    before = world.panel_view()
    with pytest.raises(SimulatorError, match="未知方块颜色"):
        world.apply_block_heights({BlockColor.CYAN: 0.03})  # 六块世界无青块
    with pytest.raises(SimulatorError, match="10~60mm"):
        world.apply_block_heights({BlockColor.RED: 0.005})
    with pytest.raises(SimulatorError, match="10~60mm"):
        world.apply_block_heights({BlockColor.RED: 0.09})
    with pytest.raises(SimulatorError, match="方块高度必须是数值"):
        world.apply_block_heights({BlockColor.RED: True})  # type: ignore[dict-item]
    assert world.panel_view() == before  # 全部失败路径零写入


def test_apply_block_heights_rejects_held_block() -> None:
    """被吸盘持有的方块拒调高度（#1422）：weld 相对位姿与新盒体几何冲突，先放下再调。"""
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)  # 抓取（默认高度下 GRIP_Z 链路）
    assert world.toolhead.holding is block
    with pytest.raises(SimulatorError, match="持有中"):
        world.apply_block_heights({block.color: 0.045})
    assert block.height != 0.045


def test_apply_block_heights_same_value_noop() -> None:
    """无实际变化零操作（#1422）：以当前值重设高度不重建引擎——位姿逐位不变
    （启动装配读默认档案与默认布局一致时不多付一次重建沉降）。"""
    world = default_world(seed=42)
    before = world.panel_view()
    world.apply_block_heights({b.color: b.height for b in world.blocks})
    assert world.panel_view() == before


def test_resolved_block_heights_defaults_and_overrides() -> None:
    """resolved_block_heights 单源解析（#1422，runner 与面板重置共用）：默认布局
    高度打底 + 档案 blocks 节覆盖；档案中不存在于当前世界块集的颜色跳过（六块
    世界载九块档案只应用子集）。"""
    from simulator.world.layout import DEFAULT_BLOCK_HEIGHT_BY_COLOR, resolved_block_heights

    world = default_world(seed=42)  # 六块
    colors = [b.color for b in world.blocks]
    # 空档案节 → 全默认
    assert resolved_block_heights({}, colors) == {c: DEFAULT_BLOCK_HEIGHT_BY_COLOR[c] for c in colors}
    # 覆盖 + 未覆盖回默认 + 不存在颜色跳过
    resolved = resolved_block_heights({"red": {"height": 0.045}, "cyan": {"height": 0.024}}, colors)
    assert resolved[BlockColor.RED] == 0.045
    assert resolved[BlockColor.BLUE] == DEFAULT_BLOCK_HEIGHT_BY_COLOR[BlockColor.BLUE]
    assert BlockColor.CYAN not in resolved


def _archive_from(world) -> LayoutData:
    """把当前世界升格为存档快照（LayoutData 纯数据；块集错配双方向测试用）。"""
    return LayoutData(
        workbench=(world.workbench.x, world.workbench.y, world.workbench.yaw),
        tray=(world.tray.x, world.tray.y, world.tray.yaw),
        blocks=tuple(LayoutBlock(color=b.color, pose3d=world.block_pose(b)) for b in world.blocks),
        cards=tuple(LayoutCard(slot_index=c.slot_index, x=c.x, y=c.y, yaw=c.yaw) for c in world.task_cards),
    )


def test_apply_layout_block_set_mismatch_rejected_before_writing() -> None:
    """apply_layout 块集一致性校验（#1421 评审 P1）：六块世界载九块存档 / 九块世界载
    六块存档，都在写任何字段前抛 SimulatorError——workbench/tray/方块位姿零改动，
    杜绝「半应用世界」与「静默部分应用」两种形态。"""
    # 方向一：六块世界 + 九块存档（逐块 _find_block 中途抛错留半应用世界）
    six = default_world(seed=42)
    nine = default_world(nine_blocks=True, seed=42)
    before_six = six.snapshot()
    with pytest.raises(SimulatorError, match="块集"):
        six.apply_layout(_archive_from(nine))
    assert six.snapshot() == before_six
    # 方向二：九块世界 + 六块存档（静默部分应用——三色块停留在应用前位姿）
    before_nine = nine.snapshot()
    with pytest.raises(SimulatorError, match="块集"):
        nine.apply_layout(_archive_from(six))
    assert nine.snapshot() == before_nine


# ---------- 引擎 3D 位姿与快照协议（issue #444 票 03） ----------


def test_block_z_rests_on_table_and_plate() -> None:
    """方块底高（z）由引擎动力学得出（ADR 0019）：台面 z≈0、板面（槽内）z≈Plate.thickness=0.0026。

    快照协议不含 z 字段（一字不改），z 从实体 Block.z（引擎位姿投影）读取。
    """
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    world.set_block_pose(block, -0.2, -0.1, 0.0)
    world.step(500)
    assert block.z == pytest.approx(TABLE_SURFACE_Z, abs=1e-3)
    sx, sy = world.tray.slot_center(BlockColor.RED)
    world.set_block_pose(block, sx, sy, 0.0)
    world.step(500)
    assert block.state is BlockState.IN_SLOT
    assert block.z == pytest.approx(world.tray.plate.thickness, abs=1e-3)


def test_tilted_block_falls_over_and_snapshot_reflects() -> None:
    """方块初始放歪（绕基系 X 转 ~52°）→ 引擎步进后翻倒躺平，快照反映翻倒姿态。

    全 3D 直接证据：翻倒后方块局部 +Z（上方向）不再朝上（up[2]≈0）；
    快照（对外 x/y/yaw 由引擎 3D 位姿投影）随之改变（翻倒方向的位置偏移）。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    pose = world.block_pose(block)
    # 倾角须越稳定界 atan((edge/2)/(height/2)) ≈ 61.9°（30×30×16 盒）：
    # 旧 0.9rad(52°) 对立方成立、对 16mm 高块仍在稳定区内不会倒
    theta = 1.2
    half_h = block.height / 2.0
    half_w = block.edge / 2.0
    q = rpy_to_quaternion(theta, 0.0, 0.0)
    # 最低角点贴台面（cz = (h/2)cosθ + (w/2)sinθ），方块处失稳姿态，必倒
    tilted = RobotPose(
        x=pose.x,
        y=pose.y,
        z=half_h * math.cos(theta) + half_w * math.sin(theta),
        qw=q[0],
        qx=q[1],
        qy=q[2],
        qz=q[3],
    )
    world.physics.set_pose(world.block_body(block), tilted)
    before = world.snapshot()["blocks"][0]
    world.step(3000)
    after = world.snapshot()["blocks"][0]
    p = world.block_pose(block)
    up = rotate_vector((p.qw, p.qx, p.qy, p.qz), (0.0, 0.0, 1.0))
    assert abs(up[2]) < 0.1  # 躺平在台面（局部 +Z 不再朝上）
    assert (after["x"], after["y"], after["yaw"]) != (before["x"], before["y"], before["yaw"])


def test_snapshot_external_schema_unchanged() -> None:
    """快照对外 JSON 结构一字不改（web 面板协议，ADR 0019 最高红线）：结构对比测试。

    与票 03 前的快照字段逐层核对：顶层键、各节键、方块/槽/任务卡条目键与值类型。
    任何对外字段增删改都会使本测试红——新增内部信息（z、翻倒姿态等）只能走 sim
    自有面板内部通道，不得改既有对外字段。
    """
    snap = default_world(seed=1).snapshot()
    assert set(snap) == {"base_origin", "workbench", "toolhead", "blocks", "tray", "task_cards"}
    assert snap["base_origin"] == {"x": 0.0, "y": 0.0, "z": 0.0}
    assert set(snap["workbench"]) == {"x", "y", "yaw", "locked"}
    th = snap["toolhead"]
    assert set(th) == {"flange", "camera", "suction", "holding", "light_on"}
    assert set(th["flange"]) == {"x", "y", "z", "qw", "qx", "qy", "qz"}
    assert set(th["camera"]) == {"dx", "dy", "dz", "rx", "ry", "rz"}
    assert set(th["suction"]) == {"mount", "axis", "rest_length", "tip_radius", "tip_base"}
    for block in snap["blocks"]:
        assert set(block) == {"color", "x", "y", "yaw", "state"}
    assert set(snap["tray"]) == {"x", "y", "yaw", "slot_pitch", "slot_pitch_y", "slots"}
    for slot in snap["tray"]["slots"]:
        assert set(slot) == {"color", "x", "y"}
    for card in snap["task_cards"]:
        assert set(card) == {"slot_index", "x", "y", "yaw", "image"}
    # 值类型不漂移
    assert isinstance(snap["blocks"][0]["x"], float)
    assert isinstance(snap["blocks"][0]["state"], str)
    assert isinstance(snap["tray"]["slots"][0]["color"], str)
    assert isinstance(snap["toolhead"]["holding"], (str, type(None)))


# ---------- 面板视图（sim 内部通道，issue #482） ----------


def test_panel_view_structure_and_engine_truth() -> None:
    """面板视图结构断言 + 与引擎真值一致（issue #482）。

    视图是 sim 内部通道（与对外 snapshot 并行，对外字段一字不改）：载荷字段齐全；
    方块 pose3d 与引擎位姿（world.block_pose）逐字段一致——预期值经 SimWorld 公开
    行为/引擎读数获得，禁止复刻生产数学；toolhead 段 = 对外 snapshot 段 + pump_on
    （issue #508：pump_on 只进内部通道，对外字段冻结）。
    """
    world = default_world(seed=1)
    view = world.panel_view()
    snap = world.snapshot()
    assert set(view) == {"base_origin", "workbench", "toolhead", "blocks", "tray", "task_cards", "geometry"}
    assert view["workbench"] == snap["workbench"]
    # toolhead：对外 snapshot 段 + pump_on（仅内部通道，issue #508）
    assert view["toolhead"]["pump_on"] is False
    assert {k: v for k, v in view["toolhead"].items() if k != "pump_on"} == snap["toolhead"]
    assert set(view["toolhead"]) == set(snap["toolhead"]) | {"pump_on"}
    assert len(view["blocks"]) == len(world.blocks) == 6
    for block, item in zip(world.blocks, view["blocks"]):
        assert set(item) == {"color", "x", "y", "yaw", "state", "edge", "height", "pose3d"}
        assert item["color"] == block.color.value
        assert item["edge"] == block.edge  # 边长 per-block 携带（#1421）
        assert item["height"] == block.height  # 高度 per-block 携带（#1422）
        assert set(item["pose3d"]) == {"x", "y", "z", "qw", "qx", "qy", "qz"}
        # 局部系 x/y/yaw 由引擎投影回缓存（panel_view 内部 refresh_block），与引擎一致
        assert item["x"] == pytest.approx(block.x)
        assert item["y"] == pytest.approx(block.y)
        assert item["yaw"] == pytest.approx(block.yaw)
        assert item["state"] == block.state.value
        # pose3d 与引擎 3D 位姿一致（引擎是位姿唯一权威）
        pose = world.block_pose(block)
        assert item["pose3d"]["x"] == pytest.approx(pose.x)
        assert item["pose3d"]["y"] == pytest.approx(pose.y)
        assert item["pose3d"]["z"] == pytest.approx(pose.z)
        assert item["pose3d"]["qw"] == pytest.approx(pose.qw)
        assert item["pose3d"]["qx"] == pytest.approx(pose.qx)
        assert item["pose3d"]["qy"] == pytest.approx(pose.qy)
        assert item["pose3d"]["qz"] == pytest.approx(pose.qz)


def test_panel_view_tray_taskcard_geometry() -> None:
    """视图 tray/task_cards/geometry 与实体/常量一致（issue #482）。

    预期值全部经 SimWorld 公开行为（table_to_base/table_yaw_to_base）与实体/模块
    常量获得，不复制生产数学。
    """
    world = default_world(seed=1)
    view = world.panel_view()
    # tray：局部系位姿 + 槽位 + 基系 3D 位姿（板心 = 台面上 thickness/2）
    tray = view["tray"]
    assert set(tray) == {"x", "y", "yaw", "slot_pitch", "slot_pitch_y", "slots", "pose3d"}
    assert (tray["x"], tray["y"], tray["yaw"]) == (world.tray.x, world.tray.y, world.tray.yaw)
    assert tray["slot_pitch"] == world.tray.pitch_x
    assert tray["slot_pitch_y"] == world.tray.pitch_y
    assert len(tray["slots"]) == 6
    bx, by = world.table_to_base(world.tray.x, world.tray.y)
    qw, qx, qy, qz = rpy_to_quaternion(0.0, 0.0, world.table_yaw_to_base(world.tray.yaw))
    assert tray["pose3d"] == {
        "x": bx,
        "y": by,
        "z": world.tray.plate.thickness / 2.0,
        "qw": qw,
        "qx": qx,
        "qy": qy,
        "qz": qz,
    }
    # task_cards：局部系（拖拽提交用）+ 基系坐标（含卡 z 高度 CARD_Z）
    assert len(view["task_cards"]) == 2
    for card, item in zip(world.task_cards, view["task_cards"]):
        assert set(item) == {"slot_index", "x", "y", "yaw", "base_x", "base_y", "base_yaw", "z"}
        assert item["slot_index"] == card.slot_index
        assert (item["x"], item["y"], item["yaw"]) == (card.x, card.y, card.yaw)
        cbx, cby = world.table_to_base(card.x, card.y)
        assert item["base_x"] == pytest.approx(cbx)
        assert item["base_y"] == pytest.approx(cby)
        assert item["base_yaw"] == pytest.approx(world.table_yaw_to_base(card.yaw))
        assert item["z"] == CARD_Z
    # geometry：单一事实源 = 实体/模块常量（前端不再复制几何常量表）；
    # 方块边长 per-block（blocks[].edge，#1421），geometry 不再含 block_edge
    geometry = view["geometry"]
    assert "block_edge" not in geometry
    assert geometry["plate_half_x"] == world.tray.plate.half_x
    assert geometry["plate_half_y"] == world.tray.plate.half_y
    assert geometry["plate_thickness"] == world.tray.plate.thickness
    assert geometry["slot_patch_half"] == TRAY_SLOT_HALF
    assert geometry["card_half_x"] == CARD_HALF_X
    assert geometry["card_half_y"] == CARD_HALF_Y
    assert geometry["card_z"] == CARD_Z
    assert geometry["table_half_extent"] == TABLE_HALF_EXTENT


def test_panel_view_pose3d_carries_engine_z() -> None:
    """视图 pose3d 携带引擎真实 z（落槽块 = 板面厚度 + 半边长）。

    issue #482 根因证据：z 单一事实源 = 引擎，前端不再自算 z（#443 拖拽 z 下沉
    随平行世界模型删除消解）。
    """
    world = default_world(seed=1)
    block = next(b for b in world.blocks if b.color is BlockColor.RED)
    sx, sy = world.tray.slot_center(BlockColor.RED)
    world.set_block_pose(block, sx, sy, 0.0)
    world.step(500)
    item = next(i for i in world.panel_view()["blocks"] if i["color"] == "red")
    # 落槽块：块心 z = 板面厚度 + 半高（引擎沉降 ~0.1mm 软接触容差；#1422 高度
    # per-block、#1816 起默认等高 30mm，半高 = height / 2 动态取值）
    assert item["pose3d"]["z"] == pytest.approx(world.tray.plate.thickness + block.height / 2.0, abs=1e-3)
    assert item["state"] == "in_slot"


# ---------- 重物化（issue #485：工具头安装参数运行时重建引擎场景） ----------


def test_rematerialize_same_mount_bitwise_preserves_state() -> None:
    """同参重建：世界状态零漂移（snapshot/panel_view 逐位一致）。

    双子对照：重建侧 `rematerialize()`（内部清空重建 + 写回 + 沉降 N 步），对照侧
    不重建、同步数 `step(N)`——两端从同一构造状态出发，位姿逐位一致。重建必须从
    引擎读全 3D 位姿写回（非实体缓存重镜像），任何状态漂移都会使本测试红。
    """
    w1 = default_world(seed=1)
    w2 = default_world(seed=1)
    w1.rematerialize()  # 同参重建：内部重建 + 写回 + 沉降 REMATERIALIZE_SETTLE_STEPS
    w2.step(REMATERIALIZE_SETTLE_STEPS)  # 不重建：同步数沉降对照
    assert w1.snapshot() == w2.snapshot()
    assert w1.panel_view() == w2.panel_view()


def test_rematerialize_new_mount_applies_suction_params() -> None:
    """新安装参数重建：吸嘴尖静止位/压缩量随新参数生效（引擎场景真重建，非仅实体字段）。

    重建后弹簧滑块几何随 rest_length/mount_drop 变化（吸嘴尖 = 安装点 + 轴·rest_length，
    引擎读），下压台面压缩量随新几何解算——证明参数在引擎里生效。
    """
    world = default_world(seed=1)
    mount = ToolheadMount(suction_rest_length=0.05, suction_mount_drop=0.01)
    world.rematerialize(mount=mount)
    assert world.toolhead.spring.rest_length == 0.05
    assert world.toolhead.spring.mount_drop == 0.01
    # 吸嘴尖静止位（法兰默认悬停位，无接触）：尖 = 法兰下方 mount_drop + rest_length
    flange = world.toolhead.flange
    tip = _engine_tip(world)
    assert tip[0] == pytest.approx(flange.x, abs=1e-3)
    assert tip[2] == pytest.approx(flange.z - 0.01 - 0.05, abs=1e-3)
    # 压缩量语义随新几何（台面 z=0，rest_effective = 0.01+0.05 = 0.06；
    # 压缩 0.02 → 法兰 z = 0.06 − 0.02 = 0.04）
    _descend_to(world, 0.0, 0.0, 0.04)
    assert _engine_compression(world) == pytest.approx(0.02, abs=5e-4)


def test_rematerialize_preserves_tipped_block_pose() -> None:
    """翻倒方块重建后姿态保留（不「站起来」）：位姿来源 = 引擎全 3D 位姿写回。

    实体缓存只有 x/y/yaw/z 投影（yaw = rz），翻倒姿态（绕 X/Y 的倾斜）若从缓存
    重镜像会丢；重建从引擎读全 3D 位姿（含四元数），写回后仍躺平、方向一致。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    pose = world.block_pose(block)
    # 倾角须越稳定界 atan((edge/2)/(height/2)) ≈ 61.9°（30×30×16 盒）
    theta = 1.2
    half_h = block.height / 2.0
    half_w = block.edge / 2.0
    q = rpy_to_quaternion(theta, 0.0, 0.0)
    tilted = RobotPose(
        x=pose.x,
        y=pose.y,
        z=half_h * math.cos(theta) + half_w * math.sin(theta),
        qw=q[0],
        qx=q[1],
        qy=q[2],
        qz=q[3],
    )
    world.physics.set_pose(world.block_body(block), tilted)
    world.step(3000)  # 翻倒躺平
    before = world.block_pose(block)
    up = rotate_vector((before.qw, before.qx, before.qy, before.qz), (0.0, 0.0, 1.0))
    assert abs(up[2]) < 0.1  # 已躺平（局部 +Z 不再朝上）
    world.rematerialize()  # 同参重建
    after = world.block_pose(block)
    for attr in ("x", "y", "z", "qw", "qx", "qy", "qz"):
        assert getattr(after, attr) == pytest.approx(getattr(before, attr), abs=1e-3)
    up_after = rotate_vector((after.qw, after.qx, after.qy, after.qz), (0.0, 0.0, 1.0))
    assert abs(up_after[2]) < 0.1  # 重建后仍躺平


def test_rematerialize_while_holding_rewelds_and_follows() -> None:
    """持有中重建：先解焊 → 重建 → 按当前相对位姿重焊，weld 重焊后随动仍正确。

    抓取（块心正对法兰，偏移 0）后同参重物化：持有关系保留，重焊后平移/旋转法兰
    方块随动（引擎 weld 承担），偏移保持为零。
    """
    world = default_world(seed=1)
    block = world.blocks[0]
    _grip_block(world, block)
    assert world.toolhead.holding is block
    world.rematerialize()  # 同参重物化（持有中）
    assert world.toolhead.holding is block
    assert block.state is BlockState.GRIPPED
    bx, by = _block_base_xy(world, block)
    world.move_flange(_down_pose(bx + 0.1, by + 0.02, 0.3, yaw=0.3))
    nbx, nby = _block_base_xy(world, block)
    assert nbx == pytest.approx(bx + 0.1, abs=1e-4)
    assert nby == pytest.approx(by + 0.02, abs=1e-4)
    assert block.yaw == pytest.approx(0.3, abs=1e-3)


def test_rematerialize_rejects_invalid_tilt_without_state_change() -> None:
    """非法安装参数沿用 SuctionSpring 构造期校验：倾角过大构造即抛错，世界状态不变。"""
    world = default_world(seed=1)
    before = world.snapshot()
    with pytest.raises(ValueError, match="倾角"):
        world.rematerialize(mount=ToolheadMount(suction_tilt_sx=math.pi / 2))
    # 校验发生在任何引擎/实体变更之前：重建失败不改动世界状态
    assert world.snapshot() == before


def test_reset_keeps_current_mount() -> None:
    """reset 走重物化（世界方法）：布局回默认，安装参数保持当前值（#1165）。

    以非默认 mount 构造世界（yaml 式几何，异于内置占位）+ 拖动方块/工作台，
    reset 后与 default_world(mount=同参数) 构造态逐位一致（snapshot 精确等值）
    ——reset 只清布局，不把相机/吸盘几何回退到本会话从未用过的内置占位。
    """
    mount = ToolheadMount(camera_dx=0.0, camera_dy=0.056, suction_rest_length=0.05)
    world = default_world(seed=1, mount=mount)
    world.set_block_pose(world.blocks[0], -0.22, 0.12, 0.9)
    world.workbench.x, world.workbench.y, world.workbench.yaw = 0.3, 0.3, 1.0
    world.sync_entities_to_engine()
    world.reset_to_default()
    fresh = default_world(mount=mount)
    assert world.snapshot() == fresh.snapshot()
    assert world.toolhead.camera_dx == 0.0
    assert world.toolhead.camera_dy == 0.056
    assert world.toolhead.spring.rest_length == 0.05
    assert (world.workbench.x, world.workbench.y, world.workbench.yaw) == (
        fresh.workbench.x,
        fresh.workbench.y,
        fresh.workbench.yaw,
    )


def test_reset_restores_explicit_mount() -> None:
    """reset 显式传 mount：整组还原到指定安装参数（#485 吞并 D 保留口子）。

    运行态先调参到 A（rematerialize 改 rest_length），reset 传 B 后布局与
    安装参数都按 B 还原（snapshot 与 default_world(mount=B) 逐位一致）。
    """
    world = default_world(seed=1)
    world.rematerialize(mount=ToolheadMount(suction_rest_length=0.05))
    assert world.toolhead.spring.rest_length == 0.05

    explicit = ToolheadMount(suction_mount_drop=0.01)
    world.reset_to_default(mount=explicit)

    fresh = default_world(mount=explicit)
    assert world.snapshot() == fresh.snapshot()
    assert world.toolhead.spring.rest_length == fresh.toolhead.spring.rest_length == SUCTION_REST_LENGTH
    assert world.toolhead.spring.mount_drop == fresh.toolhead.spring.mount_drop == 0.01


# ---------- 快照 ----------


def test_snapshot_json_serializable() -> None:
    world = default_world(seed=1)
    text = json.dumps(world.snapshot())
    assert isinstance(text, str)
    snap = world.snapshot()
    assert snap["workbench"]["locked"] is True
    assert len(snap["blocks"]) == 6
    assert len(snap["tray"]["slots"]) == 6
    assert len(snap["task_cards"]) == 2
    assert snap["toolhead"]["holding"] is None


# ---------- 工作半径 ----------


def test_move_flange_out_of_reach_raises() -> None:
    world = default_world(seed=1)
    with pytest.raises(WorkRadiusExceededError):
        world.move_flange(_down_pose(0.8, 0.5, 0.0))


def test_move_flange_within_reach_ok() -> None:
    world = default_world(seed=1)
    # 到基座原点距离 sqrt(0.64+0.09+0.01) ≈ 0.86 < 0.8865
    pose = _down_pose(0.8, 0.3, 0.1)
    world.move_flange(pose)
    assert world.toolhead.flange is pose
    assert math.sqrt(pose.x**2 + pose.y**2 + pose.z**2) <= WORK_RADIUS


# ---------- 世界渲染快照（#923 / ADR 0025：panel_view 序列化自 render_snapshot） ----------


def test_panel_view_serializes_render_snapshot() -> None:
    """panel_view() = render_snapshot().as_view_dict()（同一序列化、同一把锁——
    不保留第二套几何/位姿组装路径，#923）；快照读数为引擎真值。"""
    world = default_world(seed=42)
    world.randomize_layout(seed=7)
    assert world.panel_view() == world.render_snapshot().as_view_dict()
    # 快照结构齐备（blocks pose3d/edge / tray pose3d / geometry / toolhead pump_on）
    snapshot = world.render_snapshot()
    assert len(snapshot.blocks) == 6
    assert all(len(block.pose3d) == 7 for block in snapshot.blocks)
    # 边长 per-block 携带（#1421）：六块默认全 0.03，与实体一致
    assert {block.color: block.edge for block in snapshot.blocks} == {
        block.color.value: block.edge for block in world.blocks
    }
    assert snapshot.toolhead.pump_on is False


def test_render_snapshot_not_torn_under_concurrent_ticker() -> None:
    """并发 ticker 下单帧位姿不撕裂（#923 世界级锁纪律）：后台物理步进与快照读取
    并发，每份快照的方块位姿是同刻读数（as_view_dict 与快照自洽——锁内组装保证
    pose3d 与缓存投影一致，无半更新状态）。

    走公开 `world.ticker`（on_step 已由 `SimWorld.__init__` 装配为持续吸附判定），
    不复刻手搓循环；读窗口取墙钟时长（非固定迭代数）：PhysicsTicker 按 accumulator
    对齐墙钟，窗口过短会「一次都没步进」的空跑、等于把守卫撤掉（#1142）。"""
    import time

    world = default_world(seed=42)
    world.ticker.start(hz=200)
    try:
        deadline = time.monotonic() + 0.12
        while time.monotonic() < deadline:
            snapshot = world.render_snapshot()
            # 快照自洽性：局部系 x/y 与 pose3d 基系读数经同一变换互推（同锁读出，
            # 撕裂（半更新）会导致两套读数不一致）
            for block in snapshot.blocks:
                bx, by = world.table_to_base(block.x, block.y)
                assert math.hypot(bx - block.pose3d[0], by - block.pose3d[1]) < 1e-9
        # 空跑守卫：窗口内物理必须真实推进过（ticker 步进过），否则并发窗口不可达
        assert world.physics.sim_time > 0.0
    finally:
        world.ticker.stop()


# ---------- 任务卡图片原始字节（#960：唯一读写口 + 同锁冻结 + 序列化不含字节） ----------


def test_card_image_accessors_and_unknown_slot() -> None:
    """set_card_image/card_image 是任务卡原始字节唯一读写口：写入/读回逐字节一致、
    无图与历史 str 一律 None、未知槽抛 SimulatorError。"""
    import cv2
    import numpy as np

    from simulator.world.errors import SimulatorError

    world = default_world(seed=1)
    image = np.full((8, 8, 3), (1, 2, 3), dtype=np.uint8)
    ok, buffer = cv2.imencode(".png", image)
    assert ok
    payload = buffer.tobytes()

    assert world.card_image(1) is None  # 默认无图
    world.set_card_image(1, payload)
    assert world.card_image(1) == payload  # 逐字节无损
    world.set_card_image(1, b"")  # 清空 → 无图
    assert world.card_image(1) is None

    for call in (lambda: world.set_card_image(9, payload), lambda: world.card_image(9)):
        with pytest.raises(SimulatorError, match="任务卡卡位不存在"):
            call()


def test_card_bytes_never_enter_serialized_views() -> None:
    """卡片原始字节不进对外 snapshot()/panel_view()/as_view_dict()（#960 锁死现状）：
    对外 image 字段保持 `<bytes:N>` 标记字符串，内部视图本就不含 image 字段。"""
    import cv2
    import numpy as np

    world = default_world(seed=1)
    ok, buffer = cv2.imencode(".png", np.full((4, 4, 3), 9, dtype=np.uint8))
    assert ok
    world.set_card_image(2, buffer.tobytes())

    snap = world.snapshot()
    card = next(c for c in snap["task_cards"] if c["slot_index"] == 2)
    assert card["image"] == f"<bytes:{len(buffer.tobytes())}>"  # 标记字符串，非字节本体
    assert not isinstance(card["image"], bytes)
    for item in world.panel_view()["task_cards"]:
        assert "image" not in item and "image_bytes" not in item
    rendered = world.render_snapshot()
    assert "image" not in str(rendered.as_view_dict()).lower()


def test_render_snapshot_freezes_card_bytes_with_pose() -> None:
    """同锁冻结：同一份 render_snapshot 的位姿与 image_bytes 来自同一次 world 锁内
    读取——上传后下一次快照立即可见字节；快照持有期间再上传不影响旧快照。"""
    import cv2
    import numpy as np

    world = default_world(seed=1)
    ok, buffer = cv2.imencode(".png", np.full((6, 5, 3), (7, 8, 9), dtype=np.uint8))
    assert ok
    payload = buffer.tobytes()

    empty = world.render_snapshot()
    assert all(card.image_bytes is None for card in empty.task_cards)
    world.set_card_image(1, payload)
    uploaded = world.render_snapshot()
    frozen = next(card for card in uploaded.task_cards if card.slot_index == 1)
    assert frozen.image_bytes == payload  # 上传后快照可见（bytes 引用冻结，不拷贝）
    # 快照不可变：再清空不影响已冻结读数
    world.set_card_image(1, b"")
    assert frozen.image_bytes == payload
