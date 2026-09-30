# SPDX-License-Identifier: Apache-2.0
"""仿真机械臂 TCP 服务端测试（issue #405）。

全部用**真实 RobotClient**（src/embodied_agent/robot/client.py，不改一行）直连
127.0.0.1 临时端口跑通：连接 → GETPOSE → 各运动命令 → 抓放全流程 → 错误路径
→ STOP 中断。STOP/非法命令无对应 client 方法，用裸 socket 发原始命令行。

运动碰撞钳制（issue #444 票 06）用同一模板验证：下探被方块顶面顶住是正常路径
（弹簧行程内豁免，GRIP 成功）；侧向撞方块/搬运撞板钳制截停（move 仍回 OK、无
错误码）；超限只写 sim 内部日志。

time_scale=100 加速（STOP 用例外用真机速度），保证单测试 <5s。
"""

from __future__ import annotations

import asyncio
import logging
import math

import pytest
import pytest_asyncio
from sim_world_testkit import GRIP_Z, HOVER_Z, _down_pose

from embodied_agent.robot.client import RobotClient, RobotCommandError
from robot_protocol.speed import SpeedGear
from simulator.config.mount import CollisionLimits
from simulator.net.robot_server import create_robot_server
from simulator.world.entities import BlockColor, BlockState
from simulator.world.layout import default_world
from simulator.world.spring import FLANGE_DOWN_QUATERNION, SUCTION_MAX_COMPRESSION
from simulator.world.world import SUCTION_BODY


@pytest_asyncio.fixture
async def rig():
    """默认布局世界 + time_scale=100 的仿真服务 + 已连接的真实 RobotClient。"""
    world = default_world(seed=42)
    async with create_robot_server(world, "127.0.0.1", 0, time_scale=100.0) as server:
        client = RobotClient("127.0.0.1", server.port, timeout=10.0)
        assert await client.establish()
        yield world, server, client
        await client.close()


async def _raw_command(port: int, line: str) -> str:
    """裸 socket 发一行命令读一行响应（覆盖 client 没有方法的命令与非法输入）。"""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write((line + "\n").encode("ascii"))
        await writer.drain()
        return (await reader.readline()).decode("ascii").rstrip("\r\n")
    finally:
        writer.close()


# ---------- 基本连接与查询 ----------


@pytest.mark.asyncio
async def test_getpose_returns_default_flange_pose(rig):
    world, _, client = rig
    pose = await client.get_pose()
    flange = world.toolhead.flange
    assert pose.x == pytest.approx(flange.x, abs=1e-9)
    assert pose.y == pytest.approx(flange.y, abs=1e-9)
    assert pose.z == pytest.approx(flange.z, abs=1e-9)
    assert (pose.qw, pose.qx, pose.qy, pose.qz) == pytest.approx(FLANGE_DOWN_QUATERNION)


@pytest.mark.asyncio
async def test_get_motion_profiles_five_gears(rig):
    _, _, client = rig
    profiles = await client.get_motion_profiles()
    assert set(profiles) == {"VERY_SLOW", "SLOW", "MEDIUM", "FAST", "VERY_FAST"}
    medium = profiles["MEDIUM"]
    assert (
        medium.joint_velocity,
        medium.joint_acceleration,
        medium.end_velocity,
        medium.end_acceleration,
    ) == pytest.approx((0.20, 0.30, 0.10, 0.20))


# ---------- 运动 ----------


@pytest.mark.asyncio
async def test_movej_arrives_at_target_pose(rig):
    """到位才回 OK：movej 返回后世界法兰与 GETPOSE 都精确等于目标。"""
    world, _, client = rig
    target = _down_pose(-0.6, 0.1, 0.3)
    assert await client.movej(target, SpeedGear.FAST)
    pose = await client.get_pose()
    assert (pose.x, pose.y, pose.z) == pytest.approx((target.x, target.y, target.z), abs=1e-9)
    assert (pose.qw, pose.qx, pose.qy, pose.qz) == pytest.approx(FLANGE_DOWN_QUATERNION)
    flange = world.toolhead.flange
    assert (flange.x, flange.y, flange.z) == pytest.approx((target.x, target.y, target.z), abs=1e-9)


@pytest.mark.asyncio
async def test_relative_motions(rig):
    """MOVE_REL/ROTATE_REL/DESCEND/ASCEND 相对当前位姿生效。"""
    _, _, client = rig
    start = await client.get_pose()
    assert await client.move_rel(0.05, 0.02, -0.1)
    pose = await client.get_pose()
    assert (pose.x, pose.y, pose.z) == pytest.approx((start.x + 0.05, start.y + 0.02, start.z - 0.1), abs=1e-9)

    assert await client.rotate_rel(0.0, 0.0, 0.5)
    pose = await client.get_pose()
    assert pose.rz == pytest.approx(start.rz + 0.5, abs=1e-6)

    assert await client.descend(0.1)
    pose = await client.get_pose()
    assert pose.z == pytest.approx(start.z - 0.2, abs=1e-9)
    assert await client.ascend(0.2)
    pose = await client.get_pose()
    assert pose.z == pytest.approx(start.z, abs=1e-9)


@pytest.mark.asyncio
async def test_light_on_off(rig):
    _, server, client = rig
    assert await client.light_on()
    assert server.light_on is True
    assert await client.light_off()
    assert server.light_on is False


# ---------- 抓放全流程 ----------


@pytest.mark.asyncio
async def test_grip_carry_release_into_slot(rig):
    """抓→运→放全流程：红块被吸起随法兰走，最终落入托盘红槽且颜色匹配。"""
    world, _, client = rig
    red = next(block for block in world.blocks if block.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)
    sx, sy = world.tray.slot_center(BlockColor.RED)
    sx_base, sy_base = world.table_to_base(sx, sy)

    # 抓取：hover → 下降 → 吸 → 抬升（GRIP 幂等：已持有再吸仍 OK）
    assert await client.movel(_down_pose(bx, by, HOVER_Z))
    assert await client.descend(HOVER_Z - GRIP_Z)
    assert await client.grip()
    assert world.toolhead.holding is red
    assert await client.grip()  # 幂等
    assert await client.ascend(HOVER_Z - GRIP_Z)

    # 搬运：方块随法兰走（05 票：weld 约束由引擎承担，无手工簿记）
    assert await client.movel(_down_pose(sx_base, sy_base, HOVER_Z))
    # 引擎 weld 跟随 + 亚毫米级沉降噪声：1e-4 容差（旧解析模型 1e-9 已不适用）
    assert (red.x, red.y) == pytest.approx((sx, sy), abs=1e-4)

    # 放置：下降 → 释放 → 抬升；落槽判定正确（释放后无人工微扰 #508，
    # 引擎沉降噪声在 1mm 容差内、远小于槽口半宽 0.02）
    assert await client.descend(HOVER_Z - GRIP_Z)
    assert await client.release()
    assert world.toolhead.holding is None
    assert red.state is BlockState.IN_SLOT
    assert world.tray.slot_at(red.x, red.y) is BlockColor.RED
    assert abs(red.x - sx) <= 0.001 and abs(red.y - sy) <= 0.001
    assert await client.ascend(HOVER_Z - GRIP_Z)


@pytest.mark.asyncio
async def test_release_empty_gripper_idempotent(rig):
    """空吸盘 RELEASE 幂等 OK：client.release() 双发兜底两次都必须 OK。"""
    _, _, client = rig
    assert await client.release()


@pytest.mark.asyncio
async def test_grip_without_block_returns_ok(rig):
    """吸盘开了就是开了：上方无方块时 GRIP 仍回 OK（吸没吸到由视觉复测暴露）。"""
    world, _, client = rig
    assert await client.grip()
    assert world.toolhead.holding is None


# ---------- 错误路径 ----------


@pytest.mark.asyncio
async def test_out_of_radius_move_rejected_before_moving(rig):
    """越界目标 → ERROR,IK_FAIL，法兰保持不动。"""
    world, _, client = rig
    home = await client.get_pose()
    with pytest.raises(RobotCommandError, match="IK_FAIL"):
        await client.movej(_down_pose(2.0, 0.0, 0.5))
    flange = world.toolhead.flange
    assert (flange.x, flange.y, flange.z) == pytest.approx((home.x, home.y, home.z), abs=1e-9)


@pytest.mark.asyncio
async def test_bad_args_and_bad_gear(rig):
    """参数个数错（含无挡位字段）/非数值 → BAD_ARGS；非法挡位 → BAD_SPEED_GEAR；未知命令 → UNKNOWN_CMD。"""
    _, server, _ = rig
    assert await _raw_command(server.port, "MOVEJ,1,2,3") == "ERROR,BAD_ARGS"
    assert await _raw_command(server.port, "DESCEND,abc") == "ERROR,BAD_ARGS"
    assert await _raw_command(server.port, "DESCEND,0.1,TURBO") == "ERROR,BAD_SPEED_GEAR"
    # 参数个数恰为 expected（无挡位字段）也报 BAD_ARGS——运动命令必须携带挡位（末位）
    assert await _raw_command(server.port, "MOVEJ,0.1,0.2,0.3,0,1,0,0") == "ERROR,BAD_ARGS"
    assert await _raw_command(server.port, "DESCEND,0.1") == "ERROR,BAD_ARGS"
    # 个数对 + 挡位合法但数值非法 → BAD_ARGS（覆盖 float 解析错误分支）
    assert await _raw_command(server.port, "DESCEND,abc,FAST") == "ERROR,BAD_ARGS"
    assert await _raw_command(server.port, "FOO") == "ERROR,UNKNOWN_CMD,FOO"
    assert await _raw_command(server.port, "") == "ERROR,EMPTY"


# ---------- 非法输入消毒与超长帧（issue #1096） ----------


@pytest.mark.asyncio
async def test_non_ascii_unknown_command_sanitized_echo_keeps_connection(rig):
    """非 ASCII 帧（#1096）：U+FFFD 回显消毒为 ?，连接保持可继续一问一答。

    修复前回显原样携带 U+FFFD，encode("ascii") 抛 UnicodeEncodeError 逃逸，
    客户端只见 EOF 无协议回执。
    """
    _, server, _ = rig
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    try:
        # "移动"（UTF-8 6 字节）→ 6 个 U+FFFD → 全部消毒为 ?；部分坏帧只替换坏字符
        writer.write("移动\n".encode("utf-8"))
        writer.write(b"MOVEJ\xff\n")
        await writer.drain()
        assert (await reader.readline()).decode("ascii").rstrip("\r\n") == "ERROR,UNKNOWN_CMD,??????"
        assert (await reader.readline()).decode("ascii").rstrip("\r\n") == "ERROR,UNKNOWN_CMD,MOVEJ?"
        # 同一连接继续一问一答，不再裸断
        writer.write(b"GETPOSE\n")
        await writer.drain()
        assert (await reader.readline()).startswith(b"POSE,")
    finally:
        writer.close()


@pytest.mark.asyncio
async def test_oversized_line_error_receipt_then_disconnect(rig):
    """超长无换行帧（>64KB 行限，#1096）：回 ERROR,LONG_LINE 后断连——每条输入必有回执，不裸断。"""
    _, server, _ = rig
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    try:
        writer.write(b"A" * 70000)
        await writer.drain()
        assert (await reader.readline()).decode("ascii").rstrip("\r\n") == "ERROR,LONG_LINE"
        # 回执后服务端主动断连（帧失控，重连重新同步）
        assert await reader.readline() == b""
    finally:
        writer.close()


# ---------- 运动碰撞钳制（issue #444 票 06） ----------


@pytest.mark.asyncio
async def test_descend_onto_block_top_is_exempt_and_grip_ok(rig):
    """下探被方块顶面顶住是正常路径：弹簧行程内不触发钳制，GRIP 成功（不被误伤）。

    垂直下降吸嘴尖压方块顶面，压缩量 ≈0.006（块高 16mm 口径；< 行程限位 0.08）由弹簧物理吸收，
    check_motion_collision 豁免——法兰精确到位（move 回 OK 未被提前截停）、
    吸嘴尖停在方块顶面，随后 GRIP 密封成功。

    压缩量 = 块高 0.016 − (GRIP_Z 0.07 − 静止长 0.06) = 0.006（默认块高口径校准）。
    """
    world, _, client = rig
    blue = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    bx, by = world.table_to_base(blue.x, blue.y)
    assert await client.movel(_down_pose(bx, by, HOVER_Z))
    assert await client.descend(HOVER_Z - GRIP_Z)  # 0.12 → 0.07
    # 未提前截停：法兰精确到位（钳制若误伤会回退到 hover 高度）
    pose = await client.get_pose()
    assert pose.z == pytest.approx(GRIP_Z, abs=1e-9)
    # 吸嘴尖被方块顶面顶住：引擎弹簧压缩量 ≈0.006（行程内由弹簧吸收；压缩量不再是
    # 吸附门槛，判据改接触口径——issue #508）
    compression = world.physics.get_spring_compression(SUCTION_BODY)
    assert compression == pytest.approx(0.006, abs=3e-3)
    assert compression < SUCTION_MAX_COMPRESSION
    assert await client.grip()
    assert world.toolhead.holding is blue


@pytest.mark.asyncio
async def test_lateral_push_clamps_and_moves_block(rig):
    """吸盘侧向平移撞方块：运动钳制截停（move 回 OK 按到位语义），法兰停在途中，方块被推动。

    吸盘圆柱（法兰下方 z≈0.005-0.065）与方块（z≈0-0.016）高度重叠，水平 movej 穿过
    方块位置 → 侧向撞击（接触法向不沿吸盘轴）→ 碰撞钳制回退到碰撞前最后无穿透
    位姿；应答语义与现状一致（OK、无错误码）。
    """
    world, _, client = rig
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)
    assert await client.movel(_down_pose(bx - 0.06, by, 0.065))
    x0 = world.block_pose(red).x
    target_x = bx + 0.06
    assert await client.movej(_down_pose(target_x, by, 0.065), SpeedGear.MEDIUM)
    pose = await client.get_pose()
    # 钳制截停：法兰未到位（停在途中，未穿到目标另一侧）
    assert abs(pose.x - target_x) > 0.02
    assert pose.x > x0 - 0.06  # 确实离开了起点
    # 方块被推动（碰撞力传导，物理真实）
    assert abs(world.block_pose(red).x - x0) > 1e-3


@pytest.mark.asyncio
async def test_carry_into_plate_clamps_then_release_rests_on_plate(rig):
    """搬运被吸方块撞板：运动钳制截停（move 回 OK），方块被板左缘挡住；RELEASE 后停在板面。

    低高度水平撞板（块底略高于台面、低于板面）被板左缘物理阻挡 → 钳制截停；
    随后抬升、垂直下降到板面上方（块底触板为正常放置路径，弹簧吸收豁免）→
    RELEASE 落板面（底 ≈ Plate.thickness=0.0026）。
    """
    world, _, client = rig
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)
    plate_left = world.table_to_base(world.tray.x - world.tray.plate.half_x, 0.0)[0]
    hover_x = plate_left - 0.05
    target_x = plate_left + 0.08  # 板区深处（无碰撞时方块会悬在板区中央）
    # 抓取 + 抬升
    assert await client.movel(_down_pose(bx, by, HOVER_Z))
    assert await client.descend(HOVER_Z - GRIP_Z)
    assert await client.grip()
    assert world.toolhead.holding is red
    assert await client.ascend(HOVER_Z - GRIP_Z)
    # 高空绕开源区方块到板外台面上方，再降到低高度（块底略高于台面、低于板面）
    assert await client.movel(_down_pose(hover_x, by, 0.3))
    # 法兰 0.077：块底 ≈0.001（略高于台面、低于板面 0.0026）——16mm 块高口径
    assert await client.movel(_down_pose(hover_x, by, 0.077))
    # 水平撞板 → 钳制截停（move 回 OK、无错误码）
    assert await client.movej(_down_pose(target_x, by, 0.077), SpeedGear.MEDIUM)
    pose = await client.get_pose()
    world.refresh_block(red)
    # 法兰被截停（未到位）且方块被板左缘挡住（未深入板区）
    assert abs(pose.x - target_x) > 0.02
    assert world.block_pose(red).x <= plate_left + 0.03
    # 抬升 → 垂直放置到板面上方（块底触板豁免）→ RELEASE 停在板面
    assert await client.movel(_down_pose(target_x, by, 0.3))
    assert await client.movel(_down_pose(target_x, by, GRIP_Z))
    assert await client.release()
    assert world.toolhead.holding is None
    world.refresh_block(red)
    # 底高 = 质心 − 半高（#1422 高度 per-block、#1816 起默认等高 30mm——
    # 半高从 height 动态取值，「− 半边长」只对立方体成立）
    assert world.block_pose(red).z - red.height / 2 == pytest.approx(world.tray.plate.thickness, abs=1e-3)


@pytest.mark.asyncio
async def test_collision_over_limit_logged(caplog):
    """超限碰撞只写 sim 内部日志（双方实体+量值），协议侧无错误码（move 回 OK）。

    注入极小阈值（max_penetration=1e-6）使任何碰撞都超限；侧向撞方块截停后断言
    robot_server 日志含双方实体（toolhead_suction/block_red）与量值字段，move 仍
    按到位语义回 OK（ADR 0019 决策 5：超限不进任何协议响应）。
    """
    world = default_world(
        seed=42,
        collision_limits=CollisionLimits(max_penetration=1e-6, max_contact_force=1e-6),
    )
    async with create_robot_server(world, "127.0.0.1", 0, time_scale=100.0) as server:
        client = RobotClient("127.0.0.1", server.port, timeout=10.0)
        await client.establish()
        try:
            red = next(b for b in world.blocks if b.color is BlockColor.RED)
            bx, by = world.table_to_base(red.x, red.y)
            assert await client.movel(_down_pose(bx - 0.06, by, 0.065))
            with caplog.at_level(logging.WARNING, logger="simulator.net.robot_server"):
                assert await client.movej(_down_pose(bx + 0.06, by, 0.065), SpeedGear.MEDIUM)
            messages = [rec.message for rec in caplog.records]
            assert any("toolhead_suction" in m and "block_red" in m for m in messages), messages
            assert any("穿透" in m and "法向力" in m and "仿真时间" in m for m in messages), messages
            # 协议侧：法兰被截停且 move 回 OK（无错误码）
            pose = await client.get_pose()
            assert abs(pose.x - (bx + 0.06)) > 0.02
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_clamp_within_limits_also_logged(rig, caplog):
    """未超限的钳制截停同样 WARNING 落 sim 日志（issue #1869），协议侧仍回 OK。

    默认碰撞阈值下侧向撞方块 → clamped 且 over_limit=False：截停事实必须报在
    sim 内部（含截停位），不再仅限超阈值那档；协议语义不变（move 回 OK）。
    """
    world, _, client = rig
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)
    assert await client.movel(_down_pose(bx - 0.06, by, 0.065))
    with caplog.at_level(logging.WARNING, logger="simulator.net.robot_server"):
        assert await client.movej(_down_pose(bx + 0.06, by, 0.065), SpeedGear.MEDIUM)
    messages = [rec.message for rec in caplog.records]
    assert any("钳制截停" in m and "toolhead_suction" in m and "block_red" in m for m in messages), messages
    assert any("截停位" in m and "超限=False" in m for m in messages), messages
    # 协议侧：法兰被截停且 move 已回 OK（无错误码）
    pose = await client.get_pose()
    assert abs(pose.x - (bx + 0.06)) > 0.02


# ---------- STOP ----------


@pytest.mark.asyncio
async def test_stop_interrupts_in_flight_motion(wait_until):
    """STOP 取消在途运动：在途 movej 回 ERROR,STOPPED，STOP 回 OK，法兰停在中途。"""
    world = default_world(seed=42)
    async with create_robot_server(world, "127.0.0.1", 0, time_scale=1.0) as server:
        mover = RobotClient("127.0.0.1", server.port, timeout=30.0)
        observer = RobotClient("127.0.0.1", server.port, timeout=10.0)
        assert await mover.establish()
        assert await observer.establish()
        try:
            start = await mover.get_pose()
            # VERY_SLOW 末端速度 0.025 m/s：约 1.12m 路程需 ~45s，不会被自然跑完
            target = _down_pose(0.5, 0.3, 0.2)
            move_task = asyncio.create_task(mover.movej(target, SpeedGear.VERY_SLOW))
            # 等法兰实际离开起点（VERY_SLOW 0.025 m/s，推进 1e-3m 约需 40ms），
            # 不再固定睡 0.5s 白等
            await wait_until(
                lambda: (
                    math.dist(
                        (world.toolhead.flange.x, world.toolhead.flange.y, world.toolhead.flange.z),
                        (start.x, start.y, start.z),
                    )
                    > 1e-3
                ),
                timeout=5.0,
            )

            # 运动中 GETPOSE 返回当前插值位姿：已离开起点、远未到终点
            mid = await observer.get_pose()
            assert math.dist((mid.x, mid.y, mid.z), (start.x, start.y, start.z)) > 1e-3
            assert math.dist((mid.x, mid.y, mid.z), (target.x, target.y, target.z)) > 0.5

            assert await _raw_command(server.port, "STOP") == "OK"
            with pytest.raises(RobotCommandError, match="STOPPED"):
                await asyncio.wait_for(move_task, timeout=5.0)

            # 法兰停在途中，不在目标
            flange = world.toolhead.flange
            assert math.dist((flange.x, flange.y, flange.z), (target.x, target.y, target.z)) > 0.5
        finally:
            await mover.close()
            await observer.close()


# ---------- 生命周期（issue #1100） ----------


@pytest.mark.asyncio
async def test_close_with_idle_client_returns_bounded():
    """#1100：close 时存在已连接未下发数据的客户端，close 有界返回（wait_closed 不挂起）。

    修复前 close() 快照 _writers 关闭已知写者后靠 server.wait_closed() 兜剩余——
    已 accept 但 handler 尚未登记的连接不在快照、readline 阻塞等客户端数据 →
    wait_closed 永不返回，关停链卡死。修复后 close_clients() 关闭权威集合，
    close 必有界返回、客户端随后收 EOF。
    """
    world = default_world(seed=42)
    server = create_robot_server(world, "127.0.0.1", 0, time_scale=100.0)
    await server.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
    try:
        # wait_for 兜底：若回归到 wait_closed 挂死路径则超时失败，而不是卡住测试
        await asyncio.wait_for(server.close(), timeout=2.0)
        assert await reader.readline() == b""  # close 后服务端主动断连
    finally:
        writer.close()
