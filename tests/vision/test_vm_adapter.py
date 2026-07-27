"""VmDetectAdapter 隔离单测：VM 相机系 mm → 绝对坐标米解算。

接缝契约：detect(color, waypoint, capture_pose, *, layer) 输出绝对坐标 VisionObject
（x/y/z 米，angle 度世界系逆时针正）。与 RobotService 共享同一 transform 实例，
offset 热更新后立即生效。
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.models import DetectResult, VisionObject
from embodied_agent.vision.vm_adapter import VmDetectAdapter
from embodied_agent.vision.vm_client import VmClient

# 拍照位姿（原点）：默认配置下 camera_to_robot = pose.xy + mm/1000
POSE_ORIGIN = RobotPose(x=0.0, y=0.0, z=0.1, qw=1.0)


def _adapter(offset=(0.0, 0.0, 0.0, 0.0)):
    """mock VmClient + 真 CoordinateTransform 的适配器。"""
    config = AppConfig(_env_file=None)
    transform = CoordinateTransform(config)
    transform.set_offset(*offset)
    vm = AsyncMock(spec=VmClient)
    return VmDetectAdapter(vm, transform), vm, transform


class TestVmDetectAdapter:
    @pytest.mark.asyncio
    async def test_solves_camera_mm_to_absolute_meters(self):
        adapter, vm, _ = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(command="RED", objects=[VisionObject(x=100.0, y=-50.0, angle=0.0)])
        )
        result = await adapter.detect("RED", "source_area_obs", POSE_ORIGIN)
        assert len(result) == 1
        assert result[0].x == pytest.approx(0.1)  # 100mm → 0.1m
        assert result[0].y == pytest.approx(-0.05)  # -50mm → -0.05m
        assert result[0].z == pytest.approx(AppConfig(_env_file=None).work_z)

    @pytest.mark.asyncio
    async def test_angle_passthrough_world_frame(self):
        """VM 角度已在协议层取反为世界系逆时针正，适配器原样透传。"""
        adapter, vm, _ = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(command="RED", objects=[VisionObject(x=0.0, y=0.0, angle=9.174)])
        )
        result = await adapter.detect("RED", "source_area_obs", POSE_ORIGIN)
        assert result[0].angle == pytest.approx(9.174)

    @pytest.mark.asyncio
    async def test_multiple_objects_batch_solve(self):
        adapter, vm, _ = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(
                command="RED",
                objects=[VisionObject(x=100.0, y=0.0), VisionObject(x=300.0, y=200.0)],
            )
        )
        result = await adapter.detect("RED", "source_area_obs", POSE_ORIGIN)
        assert len(result) == 2
        assert result[0].x == pytest.approx(0.1)
        assert result[1].x == pytest.approx(0.3)
        assert result[1].y == pytest.approx(0.2)

    @pytest.mark.asyncio
    async def test_capture_pose_propagated(self):
        adapter, vm, _ = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(command="RED", objects=[VisionObject(x=0.0, y=0.0)])
        )
        result = await adapter.detect("RED", "source_area_obs", POSE_ORIGIN)
        assert result[0].capture_pose is POSE_ORIGIN

    @pytest.mark.asyncio
    async def test_offset_hot_update_takes_effect(self):
        """与 RobotService 共享 transform：offset 热更新后解算立即生效。"""
        adapter, vm, transform = _adapter()
        vm.detect_objects = AsyncMock(
            return_value=DetectResult(command="RED", objects=[VisionObject(x=0.0, y=0.0)])
        )
        before = await adapter.detect("RED", "source_area_obs", POSE_ORIGIN)
        assert before[0].x == pytest.approx(0.0)

        transform.set_offset(0.01, 0.0, 0.0, 0.0)  # 模拟校核 apply_offset 经 robot 热更新
        after = await adapter.detect("RED", "source_area_obs", POSE_ORIGIN)
        assert after[0].x == pytest.approx(0.01)  # dx 补偿立即生效

    @pytest.mark.asyncio
    async def test_reload_remove_are_noop(self):
        """VM 无标定层概念，reload/remove 为空实现（不抛异常）。"""
        adapter, _, _ = _adapter()
        adapter.reload("source_area_obs")
        adapter.remove("source_area_obs")
