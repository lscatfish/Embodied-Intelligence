"""Homography 标定会话安全取消测试（issue #276；#672 期 3 改经序列接口）。

取消不能打断在途机械臂命令：拍照 I/O（capture）阻塞在扫点原子操作中间时，
cancel 等该原子操作完成后再清会话。阻塞点经共享替身伪造（FakeVision 阻塞变体），
其余装配复用 calibration_session_testkit（#682）。
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")  # 无 OpenCV 环境跳过（与同目录测试同族）

import sys  # noqa: E402
from pathlib import Path  # noqa: E402

# tests/vision 目录入 sys.path（color_testkit 共享符号，跨目录先例同 camera_model_testkit）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from calibration_session_testkit import (  # noqa: E402
    SWEEP_ANCHOR_POSE,
    SWEEP_WAYPOINTS,
    FakeContext,
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.calibration.homography.sweep import HomographySweepService  # noqa: E402
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402


class _BlockingVision:
    """拍照 fake：首次 capture 阻塞到放行——把扫点原子操作挂起在拍照 I/O 上。"""

    def __init__(self, image_path: str):
        self.image_path = image_path
        self.capture_started = asyncio.Event()
        self.release_capture = asyncio.Event()

    async def capture_task_card(self) -> str:
        self.capture_started.set()
        await self.release_capture.wait()
        return self.image_path


class _EmptyDetection:
    """检测 fake：恒空检（取消测试只关心锁语义，不关心点对产出）。"""

    def detect(self, image, color, waypoint, *, policy=None):
        return ([], "default")


def _image_file(tmp_path) -> str:
    path = tmp_path / "00_sweep.jpeg"
    cv2.imwrite(str(path), np.zeros((960, 1280), dtype=np.uint8))
    return str(path)


@pytest.mark.asyncio
async def test_cancel_waits_for_inflight_atomic_sweep_before_discarding_session(tmp_path):
    """取消不能打断在途机械臂命令，须等当前单点完成后再清会话。"""
    robot = FakeRobot(SWEEP_ANCHOR_POSE)
    vision = _BlockingVision(_image_file(tmp_path))
    service = HomographySweepService(
        robot=robot,
        waypoints=FakeWaypoints(SWEEP_WAYPOINTS),
        get_context=lambda: FakeContext(vision),
        detection=_EmptyDetection(),
        config=AppConfig(
            _env_file=None,
            vision_backend="opencv",
            camera_tier_raises_m="0.0,0.05,0.10",
            image_dir=str(tmp_path),
        ),
        motion=FakeMotionManager(robot),
        camera_model_store=CameraModelStore(tmp_path / "camera_model.json"),
    )
    await service.start(waypoint=TARGET_AREA_OBS, color=EN_RED, grid_step_mm=150.0)
    await service.confirm_step("anchor")
    await service.skip_step("tip")

    sweep_task = asyncio.create_task(service.confirm_step("sweep"))
    await vision.capture_started.wait()
    cancel_task = asyncio.create_task(service.cancel())
    await asyncio.sleep(0)

    assert not cancel_task.done()
    assert service.session_view()["active"] is True

    vision.release_capture.set()
    swept = await sweep_task
    assert swept["ok"] is True
    assert await cancel_task == {"ok": True, "active": False}
    assert service.session_view() == {"active": False}
