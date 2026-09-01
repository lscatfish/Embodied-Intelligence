# SPDX-License-Identifier: Apache-2.0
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

from embodied_agent.calibration.homography.errors import HomographySessionError  # noqa: E402
from embodied_agent.calibration.homography.sweep import HomographySweepService  # noqa: E402
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402


class _BlockingVision:
    """拍照 fake：第 block_on 次（1 起计）capture 阻塞到放行——把扫点原子操作挂起在
    拍照 I/O 上。issue #734：locate 步先消耗 4 次拍照（粗定位 3 帧 + 复检 1 帧），
    扫点首点 = 第 5 次。"""

    def __init__(self, image_path: str, *, block_on: int = 5):
        self.image_path = image_path
        self.block_on = block_on
        self.calls = 0
        self.capture_started = asyncio.Event()
        self.release_capture = asyncio.Event()

    async def capture_task_card(self) -> str:
        self.calls += 1
        if self.calls == self.block_on:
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
    """取消不能打断在途机械臂命令，须等当前原子操作完成后再清会话。

    issue #734：在途原子操作取 locate 步首帧（start 前置 anchor 后 locate 是首个
    含拍照 I/O 的环节）；空检下该帧结束后 locate 显式报错，取消语义不受影响。
    """
    robot = FakeRobot(SWEEP_ANCHOR_POSE)
    vision = _BlockingVision(_image_file(tmp_path), block_on=1)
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

    locate_task = asyncio.create_task(service.confirm_step("locate"))
    await vision.capture_started.wait()
    cancel_task = asyncio.create_task(service.cancel())
    await asyncio.sleep(0)

    assert not cancel_task.done()
    assert service.session_view()["active"] is True

    vision.release_capture.set()
    with pytest.raises(Exception, match="未检测到"):
        await locate_task  # 空检 → locate 首帧显式报错（原子操作正常跑完）
    assert await cancel_task == {"ok": True, "active": False}
    assert service.session_view() == {"active": False}


@pytest.mark.asyncio
async def test_step_request_racing_cancel_returns_business_error(tmp_path):
    """并发竞态回归锁（issue #1053）：步骤驱动方法的会话守卫必须在锁内。

    时序（asyncio.Lock FIFO）：locate 持锁在途（拍照挂起）→ cancel 排队 →
    步骤请求在锁外通过守卫（此刻会话尚在）后排队 → locate 完成释放锁 → cancel
    获锁 teardown（_runner 置 None）→ 步骤请求获锁。
    修复前：锁外旧会话引用通过守卫后对 None runner 调用 confirm_step →
    AttributeError（REST 层不识别 → 500）；修复后：锁内重查守卫 →
    业务错误「未开始标定会话」（API 契约口径）。
    """
    robot = FakeRobot(SWEEP_ANCHOR_POSE)
    vision = _BlockingVision(_image_file(tmp_path), block_on=1)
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

    locate_task = asyncio.create_task(service.confirm_step("locate"))
    await vision.capture_started.wait()
    cancel_task = asyncio.create_task(service.cancel())
    await asyncio.sleep(0)  # cancel 排队（FIFO 先于步骤请求）
    step_task = asyncio.create_task(service.confirm_step("sweep", {"index": 0}))
    await asyncio.sleep(0)  # 步骤请求守卫通过后排队在 cancel 之后

    vision.release_capture.set()
    with pytest.raises(Exception, match="未检测到"):
        await locate_task  # 空检 → locate 显式报错（原子操作正常跑完）
    assert await cancel_task == {"ok": True, "active": False}  # 取消生效清会话
    with pytest.raises(HomographySessionError, match="未开始标定会话"):
        await step_task  # 修复前此处为 AttributeError
    assert service.session_view() == {"active": False}
