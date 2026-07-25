"""RobotService 抓取/放置序列测试（mock client，验证命令编排顺序与参数）。"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager


@pytest.fixture()
def config():
    """不加载 .env 的干净配置。"""
    return AppConfig(_env_file=None)


@pytest.fixture()
def waypoints(tmp_path):
    """使用临时目录的点位管理器。"""
    return WaypointManager(file_path=str(tmp_path / "waypoints.json"))


@pytest.fixture()
def mock_client():
    """记录所有调用的 mock 客户端，命令方法默认返回 True。"""
    client = AsyncMock()
    client.is_connected = True
    # 所有原子命令返回 True（模拟成功）
    client.movej.return_value = True
    client.movel.return_value = True
    client.descend.return_value = True
    client.ascend.return_value = True
    client.grip.return_value = True
    client.release.return_value = True
    client.go_home.return_value = True
    client.stop.return_value = True
    return client


@pytest.fixture()
def service(mock_client, waypoints, config):
    return RobotService(client=mock_client, waypoints=waypoints, config=config)


class TestPickAt:
    """pick_at 命令序列：movej(悬停) → descend → grip → ascend。"""

    @pytest.mark.asyncio
    async def test_command_sequence(self, service, mock_client, config):
        """验证 pick_at 按正确顺序调用 movej → descend → grip → ascend。"""
        target = RobotPose(x=0.3, y=-0.1, z=0.05, qw=1.0)
        result = await service.pick_at(target)

        assert result is True
        assert mock_client.movej.await_count == 1
        assert mock_client.descend.await_count == 1
        assert mock_client.grip.await_count == 1
        assert mock_client.ascend.await_count == 1

        # 验证调用顺序
        calls = mock_client.method_calls
        assert calls[0][0] == "movej"
        assert calls[1][0] == "descend"
        assert calls[2][0] == "grip"
        assert calls[3][0] == "ascend"

    @pytest.mark.asyncio
    async def test_hover_uses_safe_z(self, service, mock_client, config):
        """悬停位姿的 z 应为 config.safe_height，而非目标位姿的 z。"""
        target = RobotPose(x=0.3, y=-0.1, z=0.02, qw=0.707, qx=0.0, qy=0.0, qz=0.707)
        await service.pick_at(target)

        # 取 movej 的实际参数
        hover_pose: RobotPose = mock_client.movej.call_args[0][0]
        assert hover_pose.z == pytest.approx(config.safe_height)
        assert hover_pose.z != pytest.approx(target.z)  # 不是目标的 z
        # x/y/姿态保持目标值
        assert hover_pose.x == pytest.approx(target.x)
        assert hover_pose.y == pytest.approx(target.y)
        assert hover_pose.qw == pytest.approx(target.qw)
        assert hover_pose.qz == pytest.approx(target.qz)

    @pytest.mark.asyncio
    async def test_descend_ascend_use_config_distance(self, service, mock_client, config):
        """descend/ascend 距离来自 config.descend_distance。"""
        target = RobotPose(x=0.2, y=0.1, z=0.05)
        await service.pick_at(target)

        mock_client.descend.assert_awaited_once_with(config.descend_distance)
        mock_client.ascend.assert_awaited_once_with(config.descend_distance)


class TestPlaceAt:
    """place_at 命令序列：movej(悬停) → descend → release → ascend。"""

    @pytest.mark.asyncio
    async def test_command_sequence(self, service, mock_client, config):
        """验证 place_at 按正确顺序调用 movej → descend → release → ascend。"""
        target = RobotPose(x=0.4, y=0.2, z=0.06, qw=1.0)
        result = await service.place_at(target)

        assert result is True
        assert mock_client.movej.await_count == 1
        assert mock_client.descend.await_count == 1
        assert mock_client.release.await_count == 1
        assert mock_client.ascend.await_count == 1

        # 验证调用顺序
        calls = mock_client.method_calls
        assert calls[0][0] == "movej"
        assert calls[1][0] == "descend"
        assert calls[2][0] == "release"
        assert calls[3][0] == "ascend"

    @pytest.mark.asyncio
    async def test_hover_uses_safe_z(self, service, mock_client, config):
        """悬停位姿的 z 应为 config.safe_height，而非目标位姿的 z。"""
        target = RobotPose(x=0.4, y=0.2, z=0.03, qw=1.0)
        await service.place_at(target)

        hover_pose: RobotPose = mock_client.movej.call_args[0][0]
        assert hover_pose.z == pytest.approx(config.safe_height)
        assert hover_pose.z != pytest.approx(target.z)
        assert hover_pose.x == pytest.approx(target.x)
        assert hover_pose.y == pytest.approx(target.y)

    @pytest.mark.asyncio
    async def test_place_uses_release_not_grip(self, service, mock_client):
        """place_at 调用 release 而非 grip。"""
        target = RobotPose(x=0.4, y=0.2, z=0.06)
        await service.place_at(target)

        mock_client.release.assert_awaited_once()
        mock_client.grip.assert_not_awaited()


class TestGotoWaypoint:
    """goto_waypoint 点位查询与异常。"""

    @pytest.mark.asyncio
    async def test_missing_waypoint_raises_key_error(self, service, waypoints):
        """不存在的点位名抛 KeyError。"""
        with pytest.raises(KeyError, match="不存在"):
            await service.goto_waypoint("nonexistent_point")

    @pytest.mark.asyncio
    async def test_existing_waypoint_moves(self, service, mock_client, waypoints):
        """存在的点位正常调用 move_to（内部 movej）。"""
        # 先写入一个自定义点位
        pose = RobotPose(x=0.5, y=0.3, z=0.12, qw=1.0)
        waypoints.set("test_point", pose, note="测试点")

        result = await service.goto_waypoint("test_point")
        assert result is True
        # move_to 内部调用 client.movej
        mock_client.movej.assert_awaited_once()
        actual_pose: RobotPose = mock_client.movej.call_args[0][0]
        assert actual_pose.x == pytest.approx(0.5)
        assert actual_pose.y == pytest.approx(0.3)
