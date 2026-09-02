# SPDX-License-Identifier: Apache-2.0
"""VmDetectAdapter 隔离单测：VM 相机系 mm → 绝对坐标米解算。

接缝契约：detect(color, waypoint, capture_pose, *, plane) 输出绝对坐标 VisionObject
（x/y/z 米，angle 度世界系逆时针正）。相机→吸盘平移来自 N 点标定配置。
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

# tests/vision 目录入 sys.path（color_testkit 符号，跨目录先例同 camera_model_testkit）
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.vision.models import DetectResult, VisionObject  # noqa: E402
from embodied_agent.vision.vm.adapter import VmDetectAdapter  # noqa: E402
from embodied_agent.vision.vm.client import VmClient  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402

# 拍照位姿（原点）：默认配置下解算 = pose.xy + mm/1000
POSE_ORIGIN = RobotPose(x=0.0, y=0.0, z=0.1, qw=1.0)


def _adapter(*, camera_dx=0.0, camera_dy=0.0):
    """mock VmClient + 真实配置的适配器（解算逻辑内联于适配器，issue #424）。"""
    config = AppConfig(_env_file=None, camera_to_suction_dx=camera_dx, camera_to_suction_dy=camera_dy)
    vm = AsyncMock(spec=VmClient)
    return VmDetectAdapter(vm, config), vm


class TestVmDetectAdapter:
    @pytest.mark.asyncio
    async def test_solves_camera_mm_to_absolute_meters(self):
        adapter, vm = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(command=EN_RED, objects=[VisionObject(x=100.0, y=-50.0, angle=0.0)])
        )
        result = await adapter.detect(EN_RED, SOURCE_AREA_OBS, POSE_ORIGIN)
        assert len(result) == 1
        assert result[0].x == pytest.approx(0.1)  # 100mm → 0.1m
        assert result[0].y == pytest.approx(-0.05)  # -50mm → -0.05m
        assert result[0].z == pytest.approx(AppConfig(_env_file=None).work_z)

    @pytest.mark.asyncio
    async def test_angle_passthrough_world_frame(self):
        """VM 角度已在协议层取反为世界系逆时针正，适配器原样透传。"""
        adapter, vm = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(command=EN_RED, objects=[VisionObject(x=0.0, y=0.0, angle=9.174)])
        )
        result = await adapter.detect(EN_RED, SOURCE_AREA_OBS, POSE_ORIGIN)
        assert result[0].angle == pytest.approx(9.174)

    @pytest.mark.asyncio
    async def test_multiple_objects_batch_solve(self):
        adapter, vm = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(
                command=EN_RED,
                objects=[VisionObject(x=100.0, y=0.0), VisionObject(x=300.0, y=200.0)],
            )
        )
        result = await adapter.detect(EN_RED, SOURCE_AREA_OBS, POSE_ORIGIN)
        assert len(result) == 2
        assert result[0].x == pytest.approx(0.1)
        assert result[1].x == pytest.approx(0.3)
        assert result[1].y == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_capture_pose_propagated(self):
        adapter, vm = _adapter()
        vm.detect_objects = AsyncMock(return_value=DetectResult(command=EN_RED, objects=[VisionObject(x=0.0, y=0.0)]))
        result = await adapter.detect(EN_RED, SOURCE_AREA_OBS, POSE_ORIGIN)
        assert result[0].capture_pose is POSE_ORIGIN

    @pytest.mark.asyncio
    async def test_n_point_camera_to_suction_translation_takes_effect(self):
        adapter, vm = _adapter(camera_dx=0.01, camera_dy=-0.02)
        vm.detect_objects = AsyncMock(return_value=DetectResult(command=EN_RED, objects=[VisionObject(x=0.0, y=0.0)]))
        result = await adapter.detect(EN_RED, SOURCE_AREA_OBS, POSE_ORIGIN)
        assert result[0].x == pytest.approx(0.01)
        assert result[0].y == pytest.approx(-0.02)

    @pytest.mark.asyncio
    async def test_solve_uses_capture_pose_origin(self):
        """解算以拍照位姿为原点（相机系相对量 → 基坐标绝对量）。

        承接原 TestCoordinateTransform.test_camera_to_robot 行为锁：
        pose(0.3,-0.2) + (100,-50)mm → (0.4,-0.25)m。
        """
        adapter, vm = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(command=EN_RED, objects=[VisionObject(x=100.0, y=-50.0)])
        )
        pose = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)
        result = await adapter.detect(EN_RED, SOURCE_AREA_OBS, pose)
        assert result[0].x == pytest.approx(0.4)
        assert result[0].y == pytest.approx(-0.25)

    @pytest.mark.asyncio
    async def test_reload_remove_are_noop(self):
        """VM 无全局相机模型概念，reload/remove 为空实现（不抛异常）。"""
        adapter, _ = _adapter()
        adapter.reload()
        adapter.remove()
