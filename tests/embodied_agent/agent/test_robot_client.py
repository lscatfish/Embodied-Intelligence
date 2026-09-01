# SPDX-License-Identifier: Apache-2.0
"""RobotClient 测试（仿真机械臂服务端 simulator robot_server，真实 TCP 环路）。

覆盖客户端自身语义：锁内惰性重连、探活（复用业务连接/持锁快速路径；2s 封顶由基类
tests/embodied_agent/net/test_tcp_line_client.py 锁定）、
send_command 的 shield/取消语义、release() 双发兜底、速度挡位与运动档案解析。
断言只走公开接口（send_command/send_and_expect_ok/command_busy/state/is_connected），
锁占用用慢响应真实服务端让事务真实持锁，不读写私有状态。

服务端历史为 tools/aubo_smoke_server，其退役后（#681）迁移到 simulator
robot_server（协议严格超集）。基本命令的真实环路（GETPOSE 解析、ERROR 路径、
抓放流程、RELEASE 幂等双发）由 tests/simulator/test_robot_server.py 用同一
真实 RobotClient 直连锁定，按非冗余判据本文件不再重复，只保留客户端语义。
"""

from __future__ import annotations

import asyncio
import contextlib
import math
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from embodied_agent.robot.client import RobotClient, RobotCommandError
from robot_protocol.pose import RobotPose
from robot_protocol.speed import SpeedGear, normalize_speed_gear
from simulator.net.robot_server import create_robot_server
from simulator.world.layout import default_world

# 法兰朝下工作姿态（docs/design/coordinate-system.md §1）
_DOWN_QUATERNION = (0.0, 1.0, 0.0, 0.0)


def _down_pose(x: float, y: float, z: float) -> RobotPose:
    return RobotPose(
        x=x, y=y, z=z, qw=_DOWN_QUATERNION[0], qx=_DOWN_QUATERNION[1], qy=_DOWN_QUATERNION[2], qz=_DOWN_QUATERNION[3]
    )


async def _raw_command(port: int, line: str) -> str:
    """裸 socket 发一行命令读一行响应（覆盖 client 没有方法的命令，如 STOP）。"""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write((line + "\n").encode("ascii"))
        await writer.drain()
        return (await reader.readline()).decode("ascii").rstrip("\r\n")
    finally:
        writer.close()


async def _start_slow_holder() -> tuple[asyncio.Server, int]:
    """慢服务端：读一行后挂起不响应（让 RobotClient 事务真实持锁）。"""

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            await reader.readline()
            await asyncio.sleep(30)
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


@pytest_asyncio.fixture()
async def sim_server():
    """仿真机械臂服务端（ephemeral port，time_scale=100 加速）。"""
    world = default_world(seed=42)
    async with create_robot_server(world, "127.0.0.1", 0, time_scale=100.0) as server:
        yield server


class TestSpeedGear:
    def test_normalizes_enum_and_case(self):
        assert normalize_speed_gear(SpeedGear.VERY_SLOW) == "VERY_SLOW"
        assert normalize_speed_gear("fast") == "FAST"

    def test_rejects_unknown_value(self):
        with pytest.raises(ValueError, match="速度挡位"):
            normalize_speed_gear("turbo")

    @pytest.mark.asyncio
    async def test_motion_commands_append_speed_gear(self):
        client = RobotClient()
        client.send_and_expect_ok = AsyncMock(return_value=True)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)

        await client.movej(pose)
        client.send_and_expect_ok.assert_awaited_with(f"MOVEJ,{pose.to_command_args()},MEDIUM")

        await client.movel(pose, "slow")
        client.send_and_expect_ok.assert_awaited_with(f"MOVEL,{pose.to_command_args()},SLOW")

        await client.move_rel(0.1, 0.0, 0.0, SpeedGear.FAST)
        client.send_and_expect_ok.assert_awaited_with("MOVE_REL,0.1,0.0,0.0,FAST")

        await client.rotate_rel(0.0, 0.0, 0.1, "VERY_SLOW")
        client.send_and_expect_ok.assert_awaited_with("ROTATE_REL,0.0,0.0,0.1,VERY_SLOW")

        await client.descend(0.05, "VERY_SLOW")
        client.send_and_expect_ok.assert_awaited_with("DESCEND,0.05,VERY_SLOW")

        await client.ascend(0.05, "FAST")
        client.send_and_expect_ok.assert_awaited_with("ASCEND,0.05,FAST")

    @pytest.mark.asyncio
    async def test_invalid_speed_gear_does_not_send(self):
        client = RobotClient()
        client.send_and_expect_ok = AsyncMock(return_value=True)

        with pytest.raises(ValueError, match="速度挡位"):
            await client.movej(RobotPose(), "turbo")

        client.send_and_expect_ok.assert_not_awaited()


class TestMotionProfiles:
    @pytest.mark.asyncio
    async def test_parses_five_four_parameter_profiles(self):
        client = RobotClient()
        client.send_command = AsyncMock(
            return_value=(
                "MOTION_PROFILES,"
                "VERY_SLOW,0.05,0.075,0.025,0.05,"
                "SLOW,0.10,0.15,0.05,0.10,"
                "MEDIUM,0.20,0.30,0.10,0.20,"
                "FAST,0.40,0.60,0.20,0.40,"
                "VERY_FAST,0.80,1.20,0.40,0.80"
            )
        )

        profiles = await client.get_motion_profiles()

        assert tuple(profiles) == ("VERY_SLOW", "SLOW", "MEDIUM", "FAST", "VERY_FAST")
        assert profiles["VERY_FAST"].joint_velocity == pytest.approx(0.80)
        assert profiles["VERY_FAST"].joint_acceleration == pytest.approx(1.20)
        assert profiles["VERY_FAST"].end_velocity == pytest.approx(0.40)
        assert profiles["VERY_FAST"].end_acceleration == pytest.approx(0.80)

    @pytest.mark.asyncio
    async def test_rejects_malformed_profiles_response(self):
        client = RobotClient()
        client.send_command = AsyncMock(return_value="MOTION_PROFILES,VERY_SLOW,0.05")

        with pytest.raises(RobotCommandError, match="运动档案响应无效"):
            await client.get_motion_profiles()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "response",
        (
            (
                "MOTION_PROFILES,"
                "SLOW,0.05,0.075,0.025,0.05,"
                "VERY_SLOW,0.10,0.15,0.05,0.10,"
                "MEDIUM,0.20,0.30,0.10,0.20,"
                "FAST,0.40,0.60,0.20,0.40,"
                "VERY_FAST,0.80,1.20,0.40,0.80"
            ),
            (
                "MOTION_PROFILES,"
                "VERY_SLOW,nan,0.075,0.025,0.05,"
                "SLOW,0.10,0.15,0.05,0.10,"
                "MEDIUM,0.20,0.30,0.10,0.20,"
                "FAST,0.40,0.60,0.20,0.40,"
                "VERY_FAST,0.80,1.20,0.40,0.80"
            ),
        ),
    )
    async def test_rejects_wrong_order_or_non_finite_parameter(self, response):
        client = RobotClient()
        client.send_command = AsyncMock(return_value=response)

        with pytest.raises(RobotCommandError, match="运动档案响应无效"):
            await client.get_motion_profiles()


class TestLazyReconnect:
    @pytest.mark.asyncio
    async def test_reconnects_after_server_restart(self):
        """先连失败 → 服务起来后下条命令锁内重连成功。"""
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = RobotClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client.grip()

        world = default_world(seed=42)
        async with create_robot_server(world, "127.0.0.1", port):
            try:
                client.reset_cooldown()  # 上次失败进了冷却：本用例测惰性重连本身，显式放行
                assert await client.grip() is True
            finally:
                await client.disconnect()

    @pytest.mark.asyncio
    async def test_establish_soft_fail_then_lazy_reconnect(self):
        """establish 软失败：首连失败返回 False 不抛，服务起来后下条命令锁内惰性重连。"""
        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = RobotClient("127.0.0.1", port, timeout=1.0)
        assert await client.establish() is False
        assert client.is_connected is False

        world = default_world(seed=42)
        async with create_robot_server(world, "127.0.0.1", port):
            try:
                client.reset_cooldown()  # 上次失败进了冷却：本用例测惰性重连本身，显式放行
                assert await client.grip() is True
                assert client.is_connected
            finally:
                await client.disconnect()

    @pytest.mark.asyncio
    async def test_establish_returns_true_when_connected(self, sim_server):
        client = RobotClient("127.0.0.1", sim_server.port, timeout=1.0)
        assert await client.establish() is True
        assert client.is_connected
        await client.disconnect()


class TestProbe:
    @pytest.mark.asyncio
    async def test_probe_alive(self, sim_server):
        """GETPOSE 真实往返 → True（复用业务连接）。"""
        client = RobotClient("127.0.0.1", sim_server.port)
        assert await client.probe() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_reuses_business_connection(self, sim_server):
        """探活复用业务连接（不开独立连接）：探活后即建立业务连接，后续业务命令直接可用。

        单客户端服务端（真机 VM/AUBO）下独立连接拿不到响应会假离线，故探活必须复用
        业务连接。仿真服务端是多客户端，连接槽计数不可鉴别，不再断言连接数，保留
        "探活建连 + 同连接服役业务"的行为断言。
        """
        client = RobotClient("127.0.0.1", sim_server.port)
        assert client.is_connected is False
        assert await asyncio.wait_for(client.probe(), timeout=5) is True
        assert client.is_connected is True  # 探活建立了业务连接
        assert await client.grip() is True  # 业务命令走同一连接正常服役
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_unreachable_returns_false(self):
        """拒连端口 → False（不抛异常）。

        探活自身封顶（对端不回话/建连挂起时按探活超时快速判 False，不落业务超时）
        是 TcpLineClient 基类行为，由 tests/embodied_agent/net/test_tcp_line_client.py
        的 test_probe_offline_returns_false_capped / test_probe_hanging_connect_times_out_capped
        真实跑满（回归 #1119），本文件按非冗余判据不再重复。
        """
        client = RobotClient("127.0.0.1", 1, timeout=30.0)  # 拒连即时失败，业务超时长短不影响
        assert await asyncio.wait_for(client.probe(), timeout=3.0) is False

    @pytest.mark.asyncio
    async def test_probe_error_response(self):
        """服务回 ERROR → False（服务异常也算探活失败）。

        仿真服务端 GETPOSE 无故障注入面，此分支用最小 I/O 替身（只伪造线路响应，
        不含任何生产数学）。
        """

        async def _handler(reader, writer):
            while await reader.readline():
                writer.write(b"ERROR,INJECTED\n")
                await writer.drain()

        server = await asyncio.start_server(_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            client = RobotClient("127.0.0.1", port)
            assert await client.probe() is False
            await client.disconnect()
        finally:
            server.close()

    @pytest.mark.asyncio
    async def test_probe_skips_when_business_lock_held(self, wait_until):
        """运动命令持锁期间探活：直接判活，不抢锁、不断连（回归 #95/#91）。

        运动命令持命令锁等待 lua 阻塞运动完成（可能 >2s）；探活若等锁会 2s
        超时断连、打断运动。快速路径让探活在锁占用时立即返回 True。
        """
        server, port = await _start_slow_holder()
        client = RobotClient("127.0.0.1", port, timeout=2.0)
        hold: asyncio.Task | None = None
        try:
            assert await client.establish() is True
            assert client.is_connected is True

            hold = asyncio.create_task(client.send_command("GETPOSE"))  # 真实业务命令持锁
            await wait_until(lambda: client.command_busy)
            assert await asyncio.wait_for(client.probe(), timeout=1.0) is True
            assert client.is_connected is True  # 未断连
        finally:
            await client.disconnect()
            if hold is not None:
                hold.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hold
            server.close()

    @pytest.mark.asyncio
    async def test_probe_lock_held_while_reconnecting_returns_false(self, monkeypatch):
        """锁被占用但连接不存在（占用方卡在 open 重连）→ False（离线不冒充满在线）。

        回归：机械臂断电时调试页 250ms 轮询持续卡 open 持锁，旧实现持锁即 True，
        状态条常亮假绿灯（实际从未连通）。持锁快速路径必须按 is_connected 区分
        "连接正被业务使用"（True）与"卡在重连"（False）。
        """
        started = asyncio.Event()

        async def _hanging_open_connection(*_args, **_kwargs):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(asyncio, "open_connection", _hanging_open_connection)
        client = RobotClient("127.0.0.1", 1, timeout=1.0)  # 未建立连接：writer 为 None
        hold = asyncio.create_task(client.send_command("GETPOSE"))  # 占用方卡在重连里持锁
        await started.wait()
        assert client.is_connected is False
        try:
            assert await asyncio.wait_for(client.probe(), timeout=1.0) is False
        finally:
            hold.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hold
            await client.close()


class TestShieldCancelSemantics:
    """验证 send_command 的 shield/lock 语义。"""

    @pytest.mark.asyncio
    async def test_cancel_inflight_transaction_still_completes(self, wait_until):
        """外层协程被取消时，shield 保护的事务仍把响应从 socket 读完。

        仿真服务端 VERY_SLOW 长路程制造在途窗口（约 45s，不会自然跑完）。先等法兰
        真动起来保证取消落在事务中段；取消后外层取消处理器会等 shield 事务读完响应
        才结束，故立即由裸 socket 发 STOP 终结在途运动——shield 读到 ERROR,STOPPED
        才释放锁，后续命令不与残留事务并发 readline（锁释放后连接正常服役）。
        """
        world = default_world(seed=42)
        async with create_robot_server(world, "127.0.0.1", 0, time_scale=1.0) as server:
            client = RobotClient("127.0.0.1", server.port, timeout=30.0)
            await client.establish()
            try:
                start = await client.get_pose()
                task = asyncio.create_task(client.movej(_down_pose(0.5, 0.3, 0.2), SpeedGear.VERY_SLOW))
                await wait_until(  # 等运动真在途（法兰已离起点），保证取消落在事务中段
                    lambda: (
                        math.dist(
                            (world.toolhead.flange.x, world.toolhead.flange.y, world.toolhead.flange.z),
                            (start.x, start.y, start.z),
                        )
                        > 1e-3
                    )
                )
                task.cancel()
                # 取消处理器等 shield 事务读响应：立即 STOP 喂它 ERROR,STOPPED 退出
                assert await _raw_command(server.port, "STOP") == "OK"
                with pytest.raises(asyncio.CancelledError):
                    await task
                await wait_until(lambda: not client.command_busy)  # shield 事务完成、锁释放

                assert await client.grip() is True
            finally:
                await client.disconnect()


class TestReleaseDoubleSend:
    """release() 双发兜底回归（issue #207）：物理层无回读校验，连发两次 RELEASE 防偶发丢失。

    真实环路的双发幂等由 tests/simulator/test_robot_server.py 锁定（仿真服务端
    RELEASE 幂等恒回 OK，release() 双发两次都必须 OK），本类只锁客户端双发计数语义。
    """

    @pytest.mark.asyncio
    async def test_first_failure_still_sends_second(self):
        """第一次回 ERROR：第二次仍补发且成功 → 返回 True（best-effort，不早退）。"""
        client = RobotClient()
        client.send_and_expect_ok = AsyncMock(side_effect=[RobotCommandError("ERROR,INJECTED"), True])
        assert await client.release() is True
        assert client.send_and_expect_ok.await_count == 2
        client.send_and_expect_ok.assert_awaited_with("RELEASE")

    @pytest.mark.asyncio
    async def test_second_failure_after_first_success_returns_true(self):
        """第一次 OK、第二次失败：不推翻第一次已确认状态 → 返回 True（与单发语义兼容）。"""
        client = RobotClient()
        client.send_and_expect_ok = AsyncMock(side_effect=[True, RobotCommandError("ERROR,INJECTED")])
        assert await client.release() is True
        assert client.send_and_expect_ok.await_count == 2

    @pytest.mark.asyncio
    async def test_both_fail_raises(self):
        """两次都失败 → 抛 RobotCommandError（异常类型与单发一致），且确实尝试了 2 次。"""
        client = RobotClient()
        client.send_and_expect_ok = AsyncMock(
            side_effect=[RobotCommandError("ERROR,INJECTED"), RobotCommandError("ERROR,INJECTED")]
        )
        with pytest.raises(RobotCommandError):
            await client.release()
        assert client.send_and_expect_ok.await_count == 2

    @pytest.mark.asyncio
    async def test_connection_error_on_first_still_sends_second(self):
        """第一次通信异常（ConnectionError）：第二次仍补发；成功 → True。"""
        client = RobotClient()
        client.send_and_expect_ok = AsyncMock(side_effect=[ConnectionError("对端断开"), True])
        assert await client.release() is True
        assert client.send_and_expect_ok.await_count == 2
