# SPDX-License-Identifier: Apache-2.0
"""仿真机械臂运动执行器直测（issue #481）。

不经过 TCP：直接构造 `MotionExecutor` 驱动世界，验证执行器自身的运动语义——
time_scale 加速墙钟时长、STOP 打断、碰撞钳制回退、工作半径拒绝、挡位/构造参数
校验。TCP 协议行为由 `test_robot_server.py`（一行未动）兜底。
"""

from __future__ import annotations

import asyncio
import math
import time

import pytest
from sim_world_testkit import _down_pose

from robot_protocol.pose import RobotPose
from simulator.config.mount import CollisionLimits
from simulator.motion.motion_executor import MotionExecutor
from simulator.world.entities import BlockColor
from simulator.world.layout import default_world


def _flange_xyz(pose: RobotPose) -> tuple[float, float, float]:
    return (pose.x, pose.y, pose.z)


# ---------- 构造参数校验 ----------


def test_constructor_validates_time_scale_and_step_hz():
    world = default_world(seed=42)
    with pytest.raises(ValueError, match="time_scale"):
        MotionExecutor(world, time_scale=0)
    with pytest.raises(ValueError, match="step_hz"):
        MotionExecutor(world, time_scale=1.0, step_hz=0)


# ---------- 到位语义 ----------


@pytest.mark.asyncio
async def test_move_to_completed_returns_target_pose():
    """到位语义：completed 且 final_pose/世界法兰精确等于目标。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    target = _down_pose(-0.6, 0.1, 0.3)
    outcome = await executor.move_to(target, "FAST")
    assert outcome.status == "completed"
    assert outcome.collision is None
    assert _flange_xyz(outcome.final_pose) == pytest.approx(_flange_xyz(target), abs=1e-9)
    assert _flange_xyz(world.toolhead.flange) == pytest.approx(_flange_xyz(target), abs=1e-9)


@pytest.mark.asyncio
async def test_unknown_gear_raises():
    """未知挡位抛 ValueError（执行器自身输入校验；TCP 层在解析时已挡下）。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    with pytest.raises(ValueError, match="未知运动挡位"):
        await executor.move_to(_down_pose(-0.6, 0.1, 0.3), "TURBO")


# ---------- time_scale 时长语义 ----------


@pytest.mark.asyncio
async def test_time_scale_speeds_up_wall_duration():
    """time_scale 只压缩墙钟时长：同段运动 10x 实测耗时显著短于 1x（量级验证）。

    1x 的插值步进等待是确定性的（(steps-1)·step_wall≈0.77s），故 1x 耗时存在
    确定性下界；10x 把这段等待除以 10，实测墙钟明显缩短（步进计算开销与
    time_scale 无关，故不用精确比值，只断言量级）。

    用较小的 step_hz=5.0（默认 20.0 时 steps≈33）：每步的插值/碰撞计算开销
    （slerp、move_flange、碰撞判定）与 time_scale 无关，会污染墙钟测量——CI 高负载
    下计算开销淹没 10x 的等待压缩，令比值摊薄到断言临界。降低步数（steps≈9）后
    计算开销显著下降，1x 等待 1.65s 重新主导，等待压缩可测量且可复现。
    断言不放松：仍要求 10x 快于 1x 的一半（敏感度不变）。
    """
    target = _down_pose(-0.6, 0.1, 0.3)  # 距 home ≈0.33m，FAST 仿真时长 ≈1.65s
    durations: list[float] = []
    for scale in (1.0, 10.0):
        world = default_world(seed=42)
        executor = MotionExecutor(world, time_scale=scale, step_hz=5.0)
        t0 = time.perf_counter()
        outcome = await executor.move_to(target, "FAST")
        durations.append(time.perf_counter() - t0)
        assert outcome.status == "completed"
    d1, d10 = durations
    assert d1 >= 0.6  # 1x 至少等满插值步进（确定性下界，含物理步进余量）
    assert d10 < d1 / 2  # 10x 明显加速


# ---------- STOP ----------


@pytest.mark.asyncio
async def test_stop_interrupts_in_flight_motion():
    """STOP 打断在途运动：move_to 回 stopped，法兰停在中途（final_pose 即当前法兰）。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=1.0)
    # VERY_SLOW 末端速度 0.025 m/s：约 1.12m 路程需 ~45s，不会被自然跑完
    target = _down_pose(0.5, 0.3, 0.2)
    move_task = asyncio.create_task(executor.move_to(target, "VERY_SLOW"))
    await asyncio.sleep(0.3)
    executor.stop()
    outcome = await asyncio.wait_for(move_task, timeout=5.0)
    assert outcome.status == "stopped"
    flange = world.toolhead.flange
    # 法兰停在中途、不在目标；final_pose 与世界法兰一致
    assert math.dist(_flange_xyz(flange), _flange_xyz(target)) > 0.5
    assert _flange_xyz(outcome.final_pose) == pytest.approx(_flange_xyz(flange), abs=1e-9)


@pytest.mark.asyncio
async def test_stop_idempotent_outside_motion():
    """运动外 stop() 幂等：不影响后续正常运动（下一次 move_to 开始时清除 STOP 事件）。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    executor.stop()
    executor.stop()
    target = _down_pose(-0.6, 0.1, 0.3)
    outcome = await executor.move_to(target, "FAST")
    assert outcome.status == "completed"
    assert _flange_xyz(world.toolhead.flange) == pytest.approx(_flange_xyz(target), abs=1e-9)


# ---------- 碰撞钳制回退（issue #444 票 06） ----------


@pytest.mark.asyncio
async def test_collision_clamps_back_to_previous_pose():
    """吸盘侧向平移撞方块：move_to 回 clamped，法兰回退到碰撞前最后无穿透位姿。

    与 TCP 层 test_lateral_push_clamps_and_moves_block 同一场景；此处直测执行器，
    final_pose 即回退后的截停点（世界法兰一致），不在目标。
    """
    world = default_world(seed=42)
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)
    executor = MotionExecutor(world, time_scale=100.0)
    # 先到红块左侧低高度（吸盘与方块侧壁同高），再水平穿过方块位置 → 侧向撞击
    o1 = await executor.move_to(_down_pose(bx - 0.06, by, 0.065), "MEDIUM")
    assert o1.status == "completed"
    o2 = await executor.move_to(_down_pose(bx + 0.06, by, 0.065), "MEDIUM")
    assert o2.status == "clamped"
    assert o2.collision is not None
    assert "toolhead_suction" in o2.collision.bodies and f"block_{red.color.value}" in o2.collision.bodies
    # final_pose 即世界法兰（回退截停点），未到位
    flange = world.toolhead.flange
    assert _flange_xyz(flange) == pytest.approx(_flange_xyz(o2.final_pose), abs=1e-9)
    assert abs(o2.final_pose.x - (bx + 0.06)) > 0.02


@pytest.mark.asyncio
async def test_collision_over_limit_reported_in_outcome():
    """超限碰撞：clamped 且 outcome.collision.over_limit=True（超限信息随值对象透出）。"""
    world = default_world(
        seed=42,
        collision_limits=CollisionLimits(max_penetration=1e-6, max_contact_force=1e-6),
    )
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)
    executor = MotionExecutor(world, time_scale=100.0)
    o1 = await executor.move_to(_down_pose(bx - 0.06, by, 0.065), "MEDIUM")
    assert o1.status == "completed"
    o2 = await executor.move_to(_down_pose(bx + 0.06, by, 0.065), "MEDIUM")
    assert o2.status == "clamped"
    assert o2.collision is not None and o2.collision.over_limit is True


# ---------- 工作半径 ----------


@pytest.mark.asyncio
async def test_out_of_radius_rejected_without_moving():
    """工作半径预检：越界目标回 out_of_radius，法兰保持不动。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    home = world.toolhead.flange
    outcome = await executor.move_to(_down_pose(2.0, 0.0, 0.5), "MEDIUM")
    assert outcome.status == "out_of_radius"
    assert outcome.collision is None
    assert _flange_xyz(outcome.final_pose) == pytest.approx(_flange_xyz(home), abs=1e-9)
    assert _flange_xyz(world.toolhead.flange) == pytest.approx(_flange_xyz(home), abs=1e-9)


# ---------- 场景写入独占窗口（issue #1098） ----------


@pytest.mark.asyncio
async def test_exclusive_window_holds_busy_and_defers_move_to():
    """窗口核心语义：持锁即 busy=True，窗口内新 move_to 在锁外排队不启动
    （法兰零移动——「无在途运动」由持锁事实保证），释放后排队运动取窗口内写下
    的世界状态为起点续跑完成。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0)
    target = _down_pose(-0.6, 0.1, 0.3)
    async with executor.exclusive_window():
        assert executor.busy is True
        flange_before = world.toolhead.flange
        task = asyncio.create_task(executor.move_to(target, "FAST"))
        for _ in range(10):  # 多个调度周期：move_to 只能停在锁等待，不得插值
            await asyncio.sleep(0)
        assert _flange_xyz(world.toolhead.flange) == pytest.approx(_flange_xyz(flange_before), abs=1e-12)
    outcome = await asyncio.wait_for(task, timeout=5.0)
    assert outcome.status == "completed"
    assert _flange_xyz(world.toolhead.flange) == pytest.approx(_flange_xyz(target), abs=1e-9)


@pytest.mark.asyncio
async def test_exclusive_window_waits_for_in_flight_motion():
    """在途运动时进窗口 = 排队等它让出：窗口进入时刻运动必然已结束（区别于
    busy 快照的 advisory 检查——原 TOCTOU 缝隙的根源）。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=1.0)
    # VERY_SLOW 远目标自然时长 ~45s，持锁秒级（与 test_panel_mount 409 测试同手法）
    target = RobotPose(x=0.5, y=0.3, z=0.2, qw=0.0, qx=1.0, qy=0.0, qz=0.0)
    move_task = asyncio.create_task(executor.move_to(target, "VERY_SLOW"))
    await asyncio.sleep(0.05)
    assert executor.busy is True

    records: list[bool] = []

    async def _enter_window_and_record() -> None:
        async with executor.exclusive_window():
            records.append(executor.busy)  # 窗口内锁必被本窗口持有
            records.append(move_task.done())  # 进入时刻在途运动必然已结束

    window_task = asyncio.create_task(_enter_window_and_record())
    await asyncio.sleep(0.05)
    assert not records, "运动在途，窗口应仍在锁外排队"
    executor.stop()  # 公开打断，运动让出锁
    outcome = await asyncio.wait_for(move_task, timeout=5.0)
    assert outcome.status == "stopped"
    await asyncio.wait_for(window_task, timeout=5.0)
    assert records == [True, True]


# ---------- 端点执行误差（实机对齐，2026-09-25） ----------


def test_constructor_validates_execution_error_sigma():
    world = default_world(seed=42)
    with pytest.raises(ValueError, match="execution_error_sigma_m"):
        MotionExecutor(world, time_scale=1.0, execution_error_sigma_m=-1e-4)


@pytest.mark.asyncio
async def test_execution_error_scatter_bounded_and_zero_mean():
    """σ=0.03mm/轴（实机 652 对命令/GETPOSE |ΔXY|≤0.141mm 的复现）：落点散布
    非零存在、有界（≤5σ 同实测上界量级）、均值远小于上界（零均值散布而非固定
    偏置）；世界簿记（GETPOSE 口径）= 实际落点。"""
    world = default_world(seed=42)
    executor = MotionExecutor(world, time_scale=100.0, execution_error_sigma_m=0.00003)
    target = _down_pose(-0.6, 0.1, 0.3)
    deltas = []
    for _ in range(30):
        outcome = await executor.move_to(target, "VERY_FAST")
        assert outcome.status == "completed"
        deltas.append(math.hypot(outcome.final_pose.x - target.x, outcome.final_pose.y - target.y))
    assert 0.0 < max(deltas) <= 0.00015
    assert sum(deltas) / len(deltas) < 0.00006  # <2σ：零均值
    flange = world.toolhead.flange
    assert math.hypot(flange.x - target.x, flange.y - target.y) == pytest.approx(deltas[-1], abs=1e-12)


@pytest.mark.asyncio
async def test_execution_error_seed_reproducible():
    """同种子同执行序 → 同落点序列（可比/可复现契约）；异种子序列不同。"""
    target = _down_pose(-0.6, 0.1, 0.3)
    finals = []
    for seed in (0, 0, 1):
        world = default_world(seed=42)
        executor = MotionExecutor(world, time_scale=100.0, execution_error_sigma_m=0.00003, execution_error_seed=seed)
        outcome = await executor.move_to(target, "VERY_FAST")
        finals.append((outcome.final_pose.x, outcome.final_pose.y, outcome.final_pose.z))
    assert finals[0] == finals[1]
    assert finals[0] != finals[2]
