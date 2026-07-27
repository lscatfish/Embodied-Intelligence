"""RobotService 抓取/放置序列测试（mock client，验证命令编排顺序与位姿合成）。"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import PickTarget, RobotPose
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.transform.coordinate import CoordinateTransform


@pytest.fixture()
def config():
    """不加载 .env 的干净配置。"""
    return AppConfig(_env_file=None)


@pytest.fixture()
def transform(config):
    return CoordinateTransform(config)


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
def service(mock_client, waypoints, config, transform):
    return RobotService(client=mock_client, waypoints=waypoints, config=config, transform=transform)


def _target(x=0.3, y=-0.1, z=0.05, angle_deg=0.0):
    """绝对坐标目标 + 单位姿态拍照位（默认 offset 为 0 → 合成位姿即恒等姿态）。"""
    return PickTarget(x=x, y=y, z=z, angle_deg=angle_deg, capture_pose=RobotPose())


class TestPickAt:
    """pick_at 命令序列：movej(悬停) → descend → grip → ascend。"""

    @pytest.mark.asyncio
    async def test_command_sequence(self, service, mock_client):
        """验证 pick_at 按正确顺序调用 movej → descend → grip → ascend。"""
        result = await service.pick_at(_target())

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
        """悬停位姿的 z 应为 config.safe_height，而非目标 z；x/y 取绝对坐标。"""
        await service.pick_at(_target(x=0.3, y=-0.1, z=0.02))

        hover_pose: RobotPose = mock_client.movej.call_args[0][0]
        assert hover_pose.z == pytest.approx(config.safe_height)
        assert hover_pose.z != pytest.approx(0.02)  # 不是目标的 z
        assert hover_pose.x == pytest.approx(0.3)
        assert hover_pose.y == pytest.approx(-0.1)
        assert hover_pose.qw == pytest.approx(1.0)  # 单位姿态（angle=0、拍照位恒等、offset=0）

    @pytest.mark.asyncio
    async def test_descend_ascend_use_config_distance(self, service, mock_client, config):
        """descend/ascend 距离来自 config.descend_distance。"""
        await service.pick_at(_target(x=0.2, y=0.1))

        mock_client.descend.assert_awaited_once_with(config.descend_distance)
        mock_client.ascend.assert_awaited_once_with(config.descend_distance)


class TestPlaceAt:
    """place_at 命令序列：movej(悬停) → descend → release → ascend。"""

    @pytest.mark.asyncio
    async def test_command_sequence(self, service, mock_client):
        """验证 place_at 按正确顺序调用 movej → descend → release → ascend。"""
        result = await service.place_at(_target(x=0.4, y=0.2, z=0.06))

        assert result is True
        assert mock_client.movej.await_count == 1
        assert mock_client.descend.await_count == 1
        assert mock_client.release.await_count == 1
        assert mock_client.ascend.await_count == 1

        calls = mock_client.method_calls
        assert calls[0][0] == "movej"
        assert calls[1][0] == "descend"
        assert calls[2][0] == "release"
        assert calls[3][0] == "ascend"

    @pytest.mark.asyncio
    async def test_hover_uses_safe_z(self, service, mock_client, config):
        """悬停位姿的 z 应为 config.safe_height，而非目标 z。"""
        await service.place_at(_target(x=0.4, y=0.2, z=0.03))

        hover_pose: RobotPose = mock_client.movej.call_args[0][0]
        assert hover_pose.z == pytest.approx(config.safe_height)
        assert hover_pose.z != pytest.approx(0.03)
        assert hover_pose.x == pytest.approx(0.4)
        assert hover_pose.y == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_place_uses_release_not_grip(self, service, mock_client):
        """place_at 调用 release 而非 grip。"""
        await service.place_at(_target(x=0.4, y=0.2))

        mock_client.release.assert_awaited_once()
        mock_client.grip.assert_not_awaited()


class TestPoseComposition:
    """位姿合成：绝对坐标 + 角度/拍照位姿态 → 完整运动位姿。"""

    def test_pick_xy_from_absolute(self, service):
        """吸取位姿 xy 直接取绝对坐标（不再二次变换）。"""
        pose = service.compute_pick_target(_target(x=0.35, y=-0.15, z=0.05))
        assert pose.x == pytest.approx(0.35)
        assert pose.y == pytest.approx(-0.15)

    def test_pick_z_adds_offset_dz(self, service):
        """吸取位姿 z = 目标 z + offset dz。"""
        service.set_transform_offset(0.0, 0.0, 0.01, 0.0)
        pose = service.compute_pick_target(_target(z=0.05))
        assert pose.z == pytest.approx(0.06)

    def test_transform_offset_roundtrip(self, service):
        """set_transform_offset / transform_offset 热更新往返。"""
        service.set_transform_offset(0.01, 0.02, 0.03, 4.0)
        assert service.transform_offset == {"dx": 0.01, "dy": 0.02, "dz": 0.03, "dr": 4.0}


class TestGotoWaypoint:
    """goto_waypoint 点位查询与异常。"""

    @pytest.mark.asyncio
    async def test_missing_waypoint_raises_key_error(self, service):
        """不存在的点位名抛 KeyError。"""
        with pytest.raises(KeyError, match="不存在"):
            await service.goto_waypoint("nonexistent_point")

    @pytest.mark.asyncio
    async def test_existing_waypoint_moves(self, service, mock_client, waypoints):
        """存在的点位正常调用 move_to（内部 movej）。"""
        pose = RobotPose(x=0.5, y=0.3, z=0.12, qw=1.0)
        waypoints.set("test_point", pose, note="测试点")

        result = await service.goto_waypoint("test_point")
        assert result is True
        mock_client.movej.assert_awaited_once()
        actual_pose: RobotPose = mock_client.movej.call_args[0][0]
        assert actual_pose.x == pytest.approx(0.5)
        assert actual_pose.y == pytest.approx(0.3)
