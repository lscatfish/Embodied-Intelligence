"""Homography N 点标定安全取消测试（issue #276）。"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from color_testkit import EN_RED

from embodied_agent.calibration.grid_shapes import resolve_shape
from embodied_agent.calibration.homography_sweep import CameraCalibrationSession, HomographySweepService
from embodied_agent.robot.waypoint import SOURCE_AREA_OBS, TARGET_AREA_OBS


class _BlockingSweepService(HomographySweepService):
    def __init__(self):
        super().__init__(camera_model_store=MagicMock())
        self.sweep_started = asyncio.Event()
        self.release_sweep = asyncio.Event()

    async def _sweep(self, index: int | None = None) -> dict:
        self.sweep_started.set()
        await self.release_sweep.wait()
        return {"ok": True}


@pytest.mark.asyncio
async def test_cancel_waits_for_inflight_atomic_sweep_before_discarding_session():
    """取消不能打断在途机械臂命令，须等当前单点完成后再清会话。"""
    service = _BlockingSweepService()
    service._session = CameraCalibrationSession(
        waypoint=TARGET_AREA_OBS,
        table_waypoint=SOURCE_AREA_OBS,
        color=EN_RED,
        grid_step_mm=40,
        raises_m=(0.0, 0.05, 0.10),
        shape=resolve_shape("grid3x3"),
    )

    sweep_task = asyncio.create_task(service.sweep())
    await service.sweep_started.wait()
    cancel_task = asyncio.create_task(service.cancel())
    await asyncio.sleep(0)

    assert not cancel_task.done()
    assert service.session_view()["active"] is True

    service.release_sweep.set()
    assert await sweep_task == {"ok": True}
    assert await cancel_task == {"ok": True, "active": False}
    assert service.session_view() == {"active": False}
