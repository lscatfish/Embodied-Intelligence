# SPDX-License-Identifier: Apache-2.0
"""旋转步进动画执行器直测（issue #553 / spec #561）。

不经过 HTTP：直接构造 YawAnimator 驱动世界，验证动画语义——分步推进终态与原子
rotate_yaw 等价、节奏（恒角速度 + 最短时长下限）、打断续转（新请求从当前真实
yaw 续转）、动画中世界可读且每个采样点满足骑板钢体随动不变量（中间帧即真实
状态，issue 备注：每小步保持随动不变量）、stop_and_wait 让位场景级写入、前置
校验失败零触碰世界。面板端点行为（返回即到位）由 test_panel_ux 兜底。
"""

from __future__ import annotations

import asyncio
import math
import time

import pytest
from sim_world_testkit import _grip_block

from simulator.web.yaw_animator import YawAnimator
from simulator.world import coords
from simulator.world.entities import BlockColor, BlockState
from simulator.world.layout import default_world


def _fast_animator(world, **overrides) -> YawAnimator:
    """测试用加速动画：时长压到 ~0（单步到位），验证终态/校验等非节奏语义。"""
    params = {"speed_dps": 1e6, "min_duration": 0.0, "step_hz": 30.0}
    params.update(overrides)
    return YawAnimator(world, **params)


def _setup_plate_riders(world):
    """骑板随动测试布置（与 test_world_ops 同口径）：BLUE 落槽 + GREEN 板面非槽位。"""
    blue = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    green = next(b for b in world.blocks if b.color is BlockColor.GREEN)
    bx, by = world.tray.slot_center(BlockColor.BLUE)
    world.set_block_pose(blue, bx, by, 0.0)
    world.set_block_pose(green, 0.22, 0.04, 0.1)
    world.step(500)
    return blue, green


def _rider_offset_in_tray_frame(world, block) -> tuple[float, float, float]:
    """骑板方块相对托盘的刚体关系：平移向量旋进托盘系 + 相对 yaw（随动不变量）。

    托盘↔工作台系同属「父子系 2D 刚体变换」，复用 coords 单一实现，不手写展开。
    """
    x, y = coords.base_to_table(world.tray.x, world.tray.y, world.tray.yaw, block.x, block.y)
    return (x, y, coords.base_yaw_to_table(world.tray.yaw, block.yaw))


# ---------- 构造参数校验 ----------


def test_constructor_validates_params() -> None:
    world = default_world(seed=42)
    with pytest.raises(ValueError, match="speed_dps"):
        YawAnimator(world, speed_dps=0)
    with pytest.raises(ValueError, match="min_duration"):
        YawAnimator(world, min_duration=-0.1)
    with pytest.raises(ValueError, match="step_hz"):
        YawAnimator(world, step_hz=0)


# ---------- 终态等价（分步动画 vs 原子一步到位） ----------


@pytest.mark.asyncio
async def test_animated_tray_final_state_matches_atomic() -> None:
    """45° 分步动画走完后的世界终态与原子 rotate_yaw 逐字段一致（沉降语义等价）。"""
    atomic_world = default_world(seed=7)
    _setup_plate_riders(atomic_world)
    atomic_world.rotate_yaw("tray", 45)

    world = default_world(seed=7)
    _setup_plate_riders(world)
    animator = _fast_animator(world)
    assert await animator.rotate("tray", 45) is True

    assert world.tray.yaw == pytest.approx(atomic_world.tray.yaw, abs=1e-6)
    assert world.tray.x == pytest.approx(atomic_world.tray.x, abs=1e-9)
    assert world.tray.y == pytest.approx(atomic_world.tray.y, abs=1e-9)
    for block, atomic_block in zip(world.blocks, atomic_world.blocks, strict=True):
        assert block.x == pytest.approx(atomic_block.x, abs=1e-6)
        assert block.y == pytest.approx(atomic_block.y, abs=1e-6)
        assert block.yaw == pytest.approx(atomic_block.yaw, abs=1e-6)
        assert block.z == pytest.approx(atomic_block.z, abs=1e-6)


@pytest.mark.asyncio
async def test_block_and_card_targets_animate() -> None:
    """三种 target 统一动画路径：方块绕自身中心、任务卡直改字段，均一步档到位。"""
    world = default_world(seed=42)
    animator = _fast_animator(world)
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    before_yaw = red.yaw
    assert await animator.rotate("block:red", -45) is True
    assert red.yaw == pytest.approx(before_yaw + math.radians(-45), abs=1e-3)

    card = next(c for c in world.task_cards if c.slot_index == 1)
    before_card = card.yaw
    assert await animator.rotate("card:1", 45) is True
    assert card.yaw == pytest.approx(before_card + math.radians(45), abs=1e-9)


# ---------- 节奏（恒角速度 + 最短时长下限） ----------


@pytest.mark.asyncio
async def test_duration_floor_and_speed() -> None:
    """默认节奏：45°→90°/s=0.5s、5°→最短时长下限 0.15s；大步明显慢于小步。

    断言直接用名义时长不用容差：动画每小步先等 step_wall 再施加（含首步），名义
    总时长精确等于 duration，墙钟测量只可能因调度拖延更长（issue #953 合同修正：
    此前首步免等少了一个 step_wall，并行负载下可早于下限返回）。
    """
    world = default_world(seed=42)
    animator = YawAnimator(world)  # 90°/s + 0.15s 下限
    t0 = time.perf_counter()
    assert await animator.rotate("tray", 45) is True
    d45 = time.perf_counter() - t0
    t0 = time.perf_counter()
    assert await animator.rotate("tray", 5) is True
    d5 = time.perf_counter() - t0
    assert d45 >= 0.5  # 45° 按 90°/s 名义总时长 0.5s
    assert d5 >= 0.15  # 5° 命中最短时长下限 0.15s
    assert d45 > d5


# ---------- 中间帧即真实状态 + 每小步随动不变量 ----------


@pytest.mark.asyncio
async def test_intermediate_states_real_and_rider_invariant() -> None:
    """动画中世界随时可读到半程位姿（中间帧即真实状态），且每个采样点骑板方块
    相对托盘的刚体关系保持不变（issue #553 备注：每小步保持随动不变量）。"""
    world = default_world(seed=42)
    _setup_plate_riders(world)
    animator = YawAnimator(world)  # 45° → 0.5s，采样窗口充足
    blue, green = (
        next(b for b in world.blocks if b.color is BlockColor.BLUE),
        next(b for b in world.blocks if b.color is BlockColor.GREEN),
    )
    blue0 = _rider_offset_in_tray_frame(world, blue)
    green0 = _rider_offset_in_tray_frame(world, green)
    yaw0 = world.tray.yaw

    task = asyncio.create_task(animator.rotate("tray", 45))
    intermediate_seen = False
    for _ in range(20):  # 采样 ~0.2s（动画 0.5s 的前半段）
        await asyncio.sleep(0.01)
        yaw_now = world.tray.yaw
        if yaw_now - yaw0 > math.radians(1):
            intermediate_seen = True
        assert _rider_offset_in_tray_frame(world, blue) == pytest.approx(blue0, abs=1e-3)
        assert _rider_offset_in_tray_frame(world, green) == pytest.approx(green0, abs=1e-3)
    assert intermediate_seen, "动画中应能读到半程位姿（中间帧即真实状态）"
    assert await task is True
    assert world.tray.yaw == pytest.approx(yaw0 + math.radians(45), abs=1e-6)
    assert _rider_offset_in_tray_frame(world, blue) == pytest.approx(blue0, abs=1e-3)
    assert _rider_offset_in_tray_frame(world, green) == pytest.approx(green0, abs=1e-3)


# ---------- 打断续转 ----------


@pytest.mark.asyncio
async def test_stop_then_continue_from_current_yaw() -> None:
    """打断后续转：被打断的动画回 False，新动画从当前真实 yaw 起算（不回零、不先补完）。"""
    world = default_world(seed=42)
    animator = YawAnimator(world)
    task = asyncio.create_task(animator.rotate("tray", 45))
    await asyncio.sleep(0.2)  # ~40% 进度
    await animator.stop_and_wait()
    assert await task is False
    yaw_interrupted = world.tray.yaw  # 此刻无在途动画，读数稳定
    assert math.radians(1) < yaw_interrupted < math.radians(44), "应停在半程"

    assert await animator.rotate("tray", -5) is True  # 从当前 yaw 续转 -5°
    assert world.tray.yaw == pytest.approx(yaw_interrupted + math.radians(-5), abs=1e-6)


@pytest.mark.asyncio
async def test_concurrent_rotate_interrupts_in_flight() -> None:
    """动画中再点旋转：在途回 False（被打断）、新请求回 True，终态 = 半程 − 5°。"""
    world = default_world(seed=42)
    animator = YawAnimator(world)
    yaw0 = world.tray.yaw
    task1 = asyncio.create_task(animator.rotate("tray", 45))
    await asyncio.sleep(0.15)
    assert world.tray.yaw > yaw0 + math.radians(1)  # 前置：动画确实在途
    task2 = asyncio.create_task(animator.rotate("tray", -5))
    assert await task1 is False
    assert await task2 is True
    # 从打断时刻的真实 yaw（约 30% 进度处）续转 -5°：落在 (−5°, 20°) 开区间
    final = world.tray.yaw - yaw0
    assert -math.radians(5) < final < math.radians(20)


@pytest.mark.asyncio
async def test_queued_rotate_yields_to_stop_and_wait() -> None:
    """让位竞态回归（评审发现）：已排队未开播的旋转不得清掉停止事件开播、把后到的
    场景写入（stop_and_wait，如拖拽提交）挡在锁外等满整段动画——排队旋转进锁即放弃。"""
    world = default_world(seed=42)
    animator = YawAnimator(world)
    yaw0 = world.tray.yaw
    task1 = asyncio.create_task(animator.rotate("tray", 45))
    await asyncio.sleep(0.1)
    task2 = asyncio.create_task(animator.rotate("tray", 45))  # 排队（打断 task1）
    await asyncio.sleep(0)  # 让 task2 完成登记（代际自增 + 排队等锁）
    await animator.stop_and_wait()  # 后到的场景写入：不应被 task2 挡住 0.5s

    assert await task1 is False
    assert await task2 is False, "排队旋转应让位给后到的场景写入，不开播"
    # 让位后世界静止在 task1 的半程，不再有动画推进
    yaw_after = world.tray.yaw
    await asyncio.sleep(0.1)
    assert world.tray.yaw == pytest.approx(yaw_after, abs=1e-12)
    assert math.radians(1) < yaw_after - yaw0 < math.radians(44)


@pytest.mark.asyncio
async def test_stop_and_wait_yields_world_for_scene_write() -> None:
    """stop_and_wait：场景级写入前置——在途动画立即让位（不等满动画时长），锁释放。"""
    world = default_world(seed=42)
    animator = YawAnimator(world)
    task = asyncio.create_task(animator.rotate("tray", 45))  # 0.5s
    await asyncio.sleep(0.1)
    t0 = time.perf_counter()
    await animator.stop_and_wait()
    elapsed = time.perf_counter() - t0
    assert await task is False
    assert elapsed < 0.4, "应在下一个小步等待点立即让位，而非等满 0.5s"
    # 空闲时再调一次（幂等，不挂死）
    await asyncio.wait_for(animator.stop_and_wait(), timeout=1.0)


# ---------- 校验失败零触碰 ----------


@pytest.mark.asyncio
async def test_validation_error_touches_nothing() -> None:
    """档位/目标非法在任何小步施加前抛出：世界状态零变化，执行器仍可用。"""
    world = default_world(seed=42)
    animator = YawAnimator(world)
    yaw0, x0, y0 = world.tray.yaw, world.tray.x, world.tray.y
    with pytest.raises(ValueError, match="档位"):
        await animator.rotate("tray", 10)
    with pytest.raises(ValueError, match="未知旋转目标"):
        await animator.rotate("car:1", 5)
    assert (world.tray.x, world.tray.y, world.tray.yaw) == (x0, y0, yaw0)
    # 校验失败不影响后续正常动画
    assert await animator.rotate("tray", 5) is True


@pytest.mark.asyncio
async def test_invalid_rotate_does_not_interrupt_in_flight() -> None:
    """非法请求零副作用含动画器状态（issue #1109）：校验先于打断登记——在途动画
    不被非法 rotate 打断（修复前 bump 先于 validate，非法请求把在途动画停在半程
    且无人续转）。"""
    world = default_world(seed=42)
    animator = YawAnimator(world)
    yaw0 = world.tray.yaw
    task = asyncio.create_task(animator.rotate("tray", 45))  # 0.5s
    await asyncio.sleep(0.1)
    assert world.tray.yaw > yaw0 + math.radians(1)  # 前置：动画确实在途
    with pytest.raises(ValueError, match="档位"):
        await animator.rotate("tray", 10)  # 非法档位
    with pytest.raises(ValueError, match="未知旋转目标"):
        await animator.rotate("car:1", 5)  # 未知目标
    assert await task is True, "在途动画不应被非法请求打断"
    assert world.tray.yaw == pytest.approx(yaw0 + math.radians(45), abs=1e-6)


# ---------- 吸取与动画共存 ----------


@pytest.mark.asyncio
async def test_held_rider_not_carried_by_animation() -> None:
    """动画前已吸住的骑板方块全程不随动（GRIPPED 每小步被排除，语义既有），
    其余骑板方块与托盘正常转到位；吸取动作本身与动画共存不报错。"""
    world = default_world(seed=42)
    _setup_plate_riders(world)
    green = next(b for b in world.blocks if b.color is BlockColor.GREEN)
    green_before = (green.x, green.y, green.yaw)
    tray_yaw0 = world.tray.yaw
    _grip_block(world, green)  # 吸住板面方块（随动排除前置）
    assert green.state is BlockState.GRIPPED

    animator = _fast_animator(world)
    assert await animator.rotate("tray", 45) is True
    # 持有中方块不随动（位置由 weld 随法兰保持，未被托盘带走）
    assert green.x == pytest.approx(green_before[0], abs=1e-3)
    assert green.y == pytest.approx(green_before[1], abs=1e-3)
    assert world.tray.yaw == pytest.approx(tray_yaw0 + math.radians(45), abs=1e-6)
