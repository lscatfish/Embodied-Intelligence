"""TCP 协议层测试：启动 asyncio 冒烟服务 → RobotClient 连接 → 验证全部命令。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
import pytest_asyncio

# 让 tools/ 可 import
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from aubo_smoke_server.server import start_tcp_server
from aubo_smoke_server.state import ArmState, quaternion_to_rpy, rpy_to_quaternion


@pytest_asyncio.fixture
async def smoke_server():
    """启动冒烟服务（ephemeral port），yield (state, port)。"""
    state = ArmState()
    server = await start_tcp_server(state, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield state, port
    server.close()
    await server.wait_closed()


async def _send_recv(port: int, command: str) -> str:
    """发送一条命令，返回响应行。"""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write((command + "\n").encode())
    await writer.drain()
    resp = (await reader.readline()).decode().strip()
    writer.close()
    await writer.wait_closed()
    return resp


class TestSpeedGearProtocol:
    @pytest.mark.asyncio
    async def test_motion_speed_gear_and_legacy_default(self, smoke_server):
        state, port = smoke_server

        assert await _send_recv(port, "HOME,fast") == "OK"
        assert state.speed_gear == "FAST"

        assert await _send_recv(port, "DESCEND,0.01") == "OK"
        assert state.speed_gear == "MEDIUM"

    @pytest.mark.asyncio
    async def test_bad_speed_gear_rejected_without_motion(self, smoke_server):
        state, port = smoke_server
        before = list(state.pose)

        assert await _send_recv(port, "MOVE_REL,0.1,0,0,TURBO") == "ERROR,BAD_SPEED_GEAR"
        assert state.pose == before

    @pytest.mark.asyncio
    async def test_get_motion_profiles_returns_five_four_parameter_profiles(self, smoke_server):
        _, port = smoke_server

        response = await _send_recv(port, "GET_MOTION_PROFILES")
        fields = response.split(",")

        assert fields[0] == "MOTION_PROFILES"
        assert len(fields) == 26
        profiles = {
            fields[index]: tuple(float(value) for value in fields[index + 1 : index + 5])
            for index in range(1, len(fields), 5)
        }
        assert profiles == {
            "VERY_SLOW": (0.05, 0.075, 0.025, 0.05),
            "SLOW": (0.10, 0.15, 0.05, 0.10),
            "MEDIUM": (0.20, 0.30, 0.10, 0.20),
            "FAST": (0.40, 0.60, 0.20, 0.40),
            "VERY_FAST": (0.80, 1.20, 0.40, 0.80),
        }


class TestAbsoluteMove:
    @pytest.mark.asyncio
    async def test_movej_updates_pose(self, smoke_server):
        state, port = smoke_server
        resp = await _send_recv(port, "MOVEJ,0.4,0.1,0.2,1.0,0.0,0.0,0.0")
        assert resp == "OK"
        assert state.pose[0] == pytest.approx(0.4)
        assert state.pose[1] == pytest.approx(0.1)
        assert state.pose[2] == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_movel_updates_pose(self, smoke_server):
        state, port = smoke_server
        resp = await _send_recv(port, "MOVEL,0.5,-0.1,0.3,0.707,0.707,0.0,0.0")
        assert resp == "OK"
        assert state.pose[0] == pytest.approx(0.5)
        assert state.pose[3] == pytest.approx(0.707)

    @pytest.mark.asyncio
    async def test_movej_bad_args(self, smoke_server):
        _, port = smoke_server
        resp = await _send_recv(port, "MOVEJ,0.4,0.1")
        assert resp == "ERROR,BAD_ARGS"

    @pytest.mark.asyncio
    async def test_movej_ik_fail(self, smoke_server):
        _, port = smoke_server
        resp = await _send_recv(port, "MOVEJ,1.0,1.0,1.0,1.0,0.0,0.0,0.0")
        assert resp == "ERROR,IK_FAIL"


class TestRelativeMove:
    @pytest.mark.asyncio
    async def test_move_rel_accumulates(self, smoke_server):
        state, port = smoke_server
        await _send_recv(port, "MOVE_REL,0.01,0.02,-0.03")
        assert state.pose[0] == pytest.approx(0.31)
        assert state.pose[1] == pytest.approx(-0.18)
        assert state.pose[2] == pytest.approx(0.12)

    @pytest.mark.asyncio
    async def test_descend(self, smoke_server):
        state, port = smoke_server
        resp = await _send_recv(port, "DESCEND,0.05")
        assert resp == "OK"
        assert state.pose[2] == pytest.approx(0.10)

    @pytest.mark.asyncio
    async def test_ascend(self, smoke_server):
        state, port = smoke_server
        resp = await _send_recv(port, "ASCEND,0.1")
        assert resp == "OK"
        assert state.pose[2] == pytest.approx(0.25)

    @pytest.mark.asyncio
    async def test_move_rel_ik_fail(self, smoke_server):
        _, port = smoke_server
        resp = await _send_recv(port, "MOVE_REL,1.0,1.0,1.0")
        assert resp == "ERROR,IK_FAIL"


class TestRotateRel:
    @pytest.mark.asyncio
    async def test_rotate_rel_changes_orientation(self, smoke_server):
        state, port = smoke_server
        resp = await _send_recv(port, "ROTATE_REL,0.0,0.0,1.5708")
        assert resp == "OK"
        qw, qx, qy, qz = state.pose[3], state.pose[4], state.pose[5], state.pose[6]
        _, _, yaw = quaternion_to_rpy(qw, qx, qy, qz)
        assert yaw == pytest.approx(1.5708, abs=1e-4)

    @pytest.mark.asyncio
    async def test_rotate_rel_bad_args(self, smoke_server):
        _, port = smoke_server
        resp = await _send_recv(port, "ROTATE_REL,0.1")
        assert resp == "ERROR,BAD_ARGS"


class TestHomeAndIO:
    @pytest.mark.asyncio
    async def test_home_resets_pose(self, smoke_server):
        state, port = smoke_server
        await _send_recv(port, "MOVEJ,0.5,0.1,0.3,1.0,0.0,0.0,0.0")
        resp = await _send_recv(port, "HOME")
        assert resp == "OK"
        assert state.pose == pytest.approx(list(state.home))

    @pytest.mark.asyncio
    async def test_grip_release(self, smoke_server):
        state, port = smoke_server
        await _send_recv(port, "GRIP")
        assert state.suction is True
        await _send_recv(port, "RELEASE")
        assert state.suction is False

    @pytest.mark.asyncio
    async def test_light_on_off(self, smoke_server):
        state, port = smoke_server
        await _send_recv(port, "LIGHT_ON")
        assert state.light is True
        await _send_recv(port, "LIGHT_OFF")
        assert state.light is False


class TestGetpose:
    @pytest.mark.asyncio
    async def test_getpose_returns_current(self, smoke_server):
        _, port = smoke_server
        resp = await _send_recv(port, "GETPOSE")
        assert resp.startswith("POSE,")
        parts = resp.split(",")
        assert len(parts) == 8
        assert float(parts[1]) == pytest.approx(0.3)

    @pytest.mark.asyncio
    async def test_getpose_after_move(self, smoke_server):
        _, port = smoke_server
        await _send_recv(port, "MOVEJ,0.4,0.1,0.2,1.0,0.0,0.0,0.0")
        resp = await _send_recv(port, "GETPOSE")
        parts = resp.split(",")
        assert float(parts[1]) == pytest.approx(0.4)


class TestSpeedAndStop:
    @pytest.mark.asyncio
    async def test_speed(self, smoke_server):
        state, port = smoke_server
        resp = await _send_recv(port, "SPEED,0.05")
        assert resp == "OK"
        assert state.speed == pytest.approx(0.05)


class TestErrorHandling:
    @pytest.mark.asyncio
    async def test_unknown_command(self, smoke_server):
        _, port = smoke_server
        resp = await _send_recv(port, "FLY_TO_MOON")
        assert resp == "ERROR,UNKNOWN_CMD,FLY_TO_MOON"

    @pytest.mark.asyncio
    async def test_empty_line(self, smoke_server):
        _, port = smoke_server
        resp = await _send_recv(port, "")
        assert resp == "ERROR,EMPTY"

    @pytest.mark.asyncio
    async def test_error_injection(self, smoke_server):
        state, port = smoke_server
        state.error_cmd = "MOVEJ"
        resp = await _send_recv(port, "MOVEJ,0.3,-0.2,0.15,1,0,0,0")
        assert resp == "ERROR,INJECTED"
        state.error_cmd = None
        resp = await _send_recv(port, "MOVEJ,0.3,-0.2,0.15,1,0,0,0")
        assert resp == "OK"


class TestMultiClient:
    @pytest.mark.asyncio
    async def test_shared_state_across_connections(self, smoke_server):
        state, port = smoke_server
        await _send_recv(port, "MOVEJ,0.5,0.1,0.3,1.0,0.0,0.0,0.0")
        resp = await _send_recv(port, "GETPOSE")
        parts = resp.split(",")
        assert float(parts[1]) == pytest.approx(0.5)


class TestQuaternionMath:
    def test_rpy_roundtrip(self):
        roll, pitch, yaw = 0.1, 0.2, 0.3
        qw, qx, qy, qz = rpy_to_quaternion(roll, pitch, yaw)
        r2, p2, y2 = quaternion_to_rpy(qw, qx, qy, qz)
        assert r2 == pytest.approx(roll, abs=1e-10)
        assert p2 == pytest.approx(pitch, abs=1e-10)
        assert y2 == pytest.approx(yaw, abs=1e-10)

    def test_identity_quaternion(self):
        roll, pitch, yaw = quaternion_to_rpy(1.0, 0.0, 0.0, 0.0)
        assert roll == pytest.approx(0.0)
        assert pitch == pytest.approx(0.0)
        assert yaw == pytest.approx(0.0)
