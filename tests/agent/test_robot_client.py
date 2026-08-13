"""RobotClient 测试（使用 aubo_smoke_server 冒烟服务端，真实 TCP 环路）。

覆盖：命令→OK、ERROR 响应抛 RobotCommandError、GETPOSE 解析、
client 模式锁内惰性重连（断线后下条命令自动重连，不双重连接）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from aubo_smoke_server.server import start_tcp_server
from aubo_smoke_server.state import ArmState

from embodied_agent.robot.client import RobotClient, RobotCommandError
from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.speed import SpeedGear, normalize_speed_gear


@pytest_asyncio.fixture()
async def smoke():
    """启动冒烟服务端（ephemeral port），yield (state, port)。"""
    state = ArmState()
    server = await start_tcp_server(state, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield state, port
    server.close()


class TestCommandResponse:
    @pytest.mark.asyncio
    async def test_ok_command(self, smoke):
        _, port = smoke
        client = RobotClient("127.0.0.1", port)
        await client.establish()
        assert await client.grip() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_error_response_raises(self, smoke):
        """冒烟服务回 ERROR,IK_FAIL → 抛 RobotCommandError。"""
        state, port = smoke
        state.error_cmd = "MOVEJ"
        client = RobotClient("127.0.0.1", port)
        await client.establish()
        with pytest.raises(RobotCommandError, match="INJECTED"):
            await client.movej(RobotPose())
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_get_pose(self, smoke):
        _, port = smoke
        client = RobotClient("127.0.0.1", port)
        await client.establish()
        pose = await client.get_pose()
        assert pose.x == pytest.approx(0.3)
        assert pose.y == pytest.approx(-0.2)
        assert pose.qw == pytest.approx(1.0)
        await client.disconnect()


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
        client._send_and_expect_ok = AsyncMock(return_value=True)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)

        await client.movej(pose)
        client._send_and_expect_ok.assert_awaited_with(f"MOVEJ,{pose.to_command_args()},MEDIUM")

        await client.movel(pose, "slow")
        client._send_and_expect_ok.assert_awaited_with(f"MOVEL,{pose.to_command_args()},SLOW")

        await client.move_rel(0.1, 0.0, 0.0, SpeedGear.FAST)
        client._send_and_expect_ok.assert_awaited_with("MOVE_REL,0.1,0.0,0.0,FAST")

        await client.rotate_rel(0.0, 0.0, 0.1, "VERY_SLOW")
        client._send_and_expect_ok.assert_awaited_with("ROTATE_REL,0.0,0.0,0.1,VERY_SLOW")

        await client.descend(0.05, "VERY_SLOW")
        client._send_and_expect_ok.assert_awaited_with("DESCEND,0.05,VERY_SLOW")

        await client.ascend(0.05, "FAST")
        client._send_and_expect_ok.assert_awaited_with("ASCEND,0.05,FAST")

    @pytest.mark.asyncio
    async def test_invalid_speed_gear_does_not_send(self):
        client = RobotClient()
        client._send_and_expect_ok = AsyncMock(return_value=True)

        with pytest.raises(ValueError, match="速度挡位"):
            await client.movej(RobotPose(), "turbo")

        client._send_and_expect_ok.assert_not_awaited()


class TestMotionProfiles:
    @pytest.mark.asyncio
    async def test_parses_five_four_parameter_profiles(self):
        client = RobotClient()
        client._send_command = AsyncMock(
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
        client._send_command = AsyncMock(return_value="MOTION_PROFILES,VERY_SLOW,0.05")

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
        client._send_command = AsyncMock(return_value=response)

        with pytest.raises(RobotCommandError, match="运动档案响应无效"):
            await client.get_motion_profiles()


class TestLazyReconnect:
    @pytest.mark.asyncio
    async def test_reconnects_after_server_restart(self):
        """先连失败 → 服务起来后下条命令锁内重连成功。"""
        state = ArmState()

        probe = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = probe.sockets[0].getsockname()[1]
        probe.close()
        await probe.wait_closed()

        client = RobotClient("127.0.0.1", port, timeout=1.0)
        with pytest.raises(ConnectionError):
            await client.grip()

        server = await start_tcp_server(state, "127.0.0.1", port)
        try:
            client._clear_cooldown()  # 上次失败进了冷却：本用例测惰性重连本身，显式放行
            assert await client.grip() is True
            assert state.connection_count == 1
        finally:
            await client.disconnect()
            server.close()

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

        state = ArmState()
        server = await start_tcp_server(state, "127.0.0.1", port)
        try:
            client._clear_cooldown()  # 上次失败进了冷却：本用例测惰性重连本身，显式放行
            assert await client.grip() is True
            assert client.is_connected
        finally:
            await client.disconnect()
            server.close()

    @pytest.mark.asyncio
    async def test_establish_returns_true_when_connected(self, smoke):
        _, port = smoke
        client = RobotClient("127.0.0.1", port, timeout=1.0)
        assert await client.establish() is True
        assert client.is_connected
        await client.disconnect()


class TestProbe:
    @pytest.mark.asyncio
    async def test_probe_alive(self, smoke):
        """GETPOSE 真实往返 → True（复用业务连接）。"""
        _, port = smoke
        client = RobotClient("127.0.0.1", port)
        assert await client.probe() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_reuses_business_connection(self, smoke):
        """探活复用业务连接（不开独立连接）：探活后即建立业务连接，且只占一个连接槽。

        单客户端服务端（VM/AUBO）下独立连接拿不到响应会假离线，故探活必须复用业务连接。
        """
        state, port = smoke
        client = RobotClient("127.0.0.1", port)
        assert client.is_connected is False
        assert await asyncio.wait_for(client.probe(), timeout=5) is True
        assert client.is_connected is True  # 探活建立了业务连接
        assert state.connection_count == 1  # 仅一个连接，无独立探活连接
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_unreachable_capped(self):
        """离线 → False（不抛异常），且 2s 封顶不堵业务（看门狗后台探活不卡请求路径）。"""
        client = RobotClient("127.0.0.1", 1, timeout=30.0)  # 业务超时故意设长，验证探活自身封顶
        assert await asyncio.wait_for(client.probe(), timeout=3.0) is False

    @pytest.mark.asyncio
    async def test_probe_error_response(self, smoke):
        """服务回 ERROR → False（服务异常也算探活失败）。"""
        state, port = smoke
        state.error_cmd = "GETPOSE"
        client = RobotClient("127.0.0.1", port)
        assert await client.probe() is False
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_skips_when_business_lock_held(self, smoke):
        """运动命令持锁期间探活：直接判活，不抢锁、不断连（回归 #95/#91）。

        运动命令持 _cmd_lock 等待 lua 阻塞运动完成（可能 >2s）；探活若等锁会 2s
        超时断连、打断运动。快速路径让探活在锁占用时立即返回 True。
        """
        _, port = smoke
        client = RobotClient("127.0.0.1", port)
        await client.establish()
        assert client.is_connected is True

        async with client._cmd_lock:  # 模拟运动命令持锁
            assert await asyncio.wait_for(client.probe(), timeout=1.0) is True
            assert client.is_connected is True  # 未断连

        await client.disconnect()

    @pytest.mark.asyncio
    async def test_probe_lock_held_while_reconnecting_returns_false(self):
        """锁被占用但连接不存在（占用方卡在 _open 重连）→ False（离线不冒充满在线）。

        回归：机械臂断电时调试页 250ms 轮询持续卡 _open 持锁，旧实现持锁即 True，
        状态条常亮假绿灯（实际从未连通）。持锁快速路径必须按 is_connected 区分
        "连接正被业务使用"（True）与"卡在重连"（False）。
        """
        client = RobotClient("127.0.0.1", 1, timeout=1.0)  # 未建立连接：writer 为 None
        assert client.is_connected is False

        async with client._cmd_lock:  # 模拟占用方卡在重连里持锁
            assert await asyncio.wait_for(client.probe(), timeout=1.0) is False


class TestShieldCancelSemantics:
    """验证 _send_command 的 shield/lock 语义。"""

    @pytest.mark.asyncio
    async def test_cancel_inflight_transaction_still_completes(self, smoke, wait_until):
        """外层协程被取消时，shield 保护的事务仍把响应从 socket 读完。"""
        state, port = smoke
        state.latency = 0.1  # 仅制造在途窗口（取消落在事务中段），非断言对象
        client = RobotClient("127.0.0.1", port, timeout=5.0)
        await client.establish()

        task = asyncio.create_task(client.movej(RobotPose(x=0.1, y=0.2, z=0.3)))
        await wait_until(lambda: client._cmd_lock.locked())  # 等事务持锁在途
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        await wait_until(lambda: not client._cmd_lock.locked())  # 等 shield 事务完成、锁释放

        state.latency = 0.0
        assert await client.grip() is True
        await client.disconnect()

    @pytest.mark.asyncio
    async def test_stop_after_cancel_works(self, smoke, wait_until):
        """取消后发送 STOP：锁在事务完成后才释放，STOP 不会与残留事务并发 readline。"""
        state, port = smoke
        state.latency = 0.1  # 仅制造在途窗口（取消落在事务中段），非断言对象
        client = RobotClient("127.0.0.1", port, timeout=5.0)
        await client.establish()

        task = asyncio.create_task(client.movej(RobotPose(x=0.1, y=0.2, z=0.3)))
        await wait_until(lambda: client._cmd_lock.locked())  # 等事务持锁在途
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        await wait_until(lambda: not client._cmd_lock.locked())  # 等 shield 事务完成、锁释放

        state.latency = 0.0
        assert await client.grip() is True
        await client.disconnect()


class TestReleaseDoubleSend:
    """release() 双发兜底回归（issue #207）：物理层无回读校验，连发两次 RELEASE 防偶发丢失。"""

    @pytest.mark.asyncio
    async def test_release_sends_exactly_two_commands(self, smoke):
        """真实 TCP 环路：一次 release() 发出 exactly 2 条 RELEASE，均等到 OK，间隔 ~0.3s。"""
        state, port = smoke
        client = RobotClient("127.0.0.1", port)
        await client.establish()
        assert await client.release() is True
        await client.disconnect()

        releases = [e for e in state.command_log if e["command"] == "RELEASE"]
        assert len(releases) == 2, f"应发 2 条 RELEASE，实际: {[e['raw'] for e in state.command_log]}"
        assert all(e["response"] == "OK" for e in releases)  # 两次都等到了响应
        interval = releases[1]["time"] - releases[0]["time"]
        assert 0.25 <= interval <= 1.0, f"双发间隔应 ~0.3s，实际 {interval:.3f}s"

    @pytest.mark.asyncio
    async def test_first_failure_still_sends_second(self):
        """第一次回 ERROR：第二次仍补发且成功 → 返回 True（best-effort，不早退）。"""
        client = RobotClient()
        client._send_and_expect_ok = AsyncMock(side_effect=[RobotCommandError("ERROR,INJECTED"), True])
        assert await client.release() is True
        assert client._send_and_expect_ok.await_count == 2
        client._send_and_expect_ok.assert_awaited_with("RELEASE")

    @pytest.mark.asyncio
    async def test_second_failure_after_first_success_returns_true(self):
        """第一次 OK、第二次失败：不推翻第一次已确认状态 → 返回 True（与单发语义兼容）。"""
        client = RobotClient()
        client._send_and_expect_ok = AsyncMock(side_effect=[True, RobotCommandError("ERROR,INJECTED")])
        assert await client.release() is True
        assert client._send_and_expect_ok.await_count == 2

    @pytest.mark.asyncio
    async def test_both_fail_raises(self):
        """两次都失败 → 抛 RobotCommandError（异常类型与单发一致），且确实尝试了 2 次。"""
        client = RobotClient()
        client._send_and_expect_ok = AsyncMock(
            side_effect=[RobotCommandError("ERROR,INJECTED"), RobotCommandError("ERROR,INJECTED")]
        )
        with pytest.raises(RobotCommandError):
            await client.release()
        assert client._send_and_expect_ok.await_count == 2

    @pytest.mark.asyncio
    async def test_connection_error_on_first_still_sends_second(self):
        """第一次通信异常（ConnectionError）：第二次仍补发；成功 → True。"""
        client = RobotClient()
        client._send_and_expect_ok = AsyncMock(side_effect=[ConnectionError("对端断开"), True])
        assert await client.release() is True
        assert client._send_and_expect_ok.await_count == 2
