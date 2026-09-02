# SPDX-License-Identifier: Apache-2.0
"""补偿会话测试共享装配（issue #783 拆三块收敛）：会话服务装配与闭环接线的单一事实来源。

test_compensation_session（会话行为）与 test_compensation_centering（归中集成）共用；
跨目录复用 vision/camera_model_testkit 与 agent/step_testkit（经 sys.path.insert，
同 tools 测试纪律）。本模块只做 I/O 替身装配，不重写业务算法（tests/AGENTS.md 纪律 4）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

# 跨目录导入测试工具（tests/vision 与 tests/agent 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from camera_model_testkit import publish_synthetic_model  # noqa: E402
from step_testkit import (  # noqa: E402
    FakeCompensationMotion,
    FakeCompensationMotionManager,
    FakeCompensationRobot,
    FakeCompensationVision,
    FakeMultiview,
)

from embodied_agent.calibration.compensation.session import PlacementCompensationService  # noqa: E402
from embodied_agent.calibration.compensation.store import PlacementCompensationStore  # noqa: E402
from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.robot.placement.composition import PlacementCorrectionStack  # noqa: E402


def _camera_store(tmp_path) -> CameraModelStore:
    """合成模型经 testkit 发布到 CameraModelStore（#590 全局模型单指纹）。"""
    store = CameraModelStore(Path(tmp_path) / "camera_model.json")
    publish_synthetic_model(store)
    return store


def _wire(service, *, robot, vision):
    """闭环接线（与生产 cli.py 同构）：robot 整体读取校正栈，vision 读取已施加补偿。

    接线经测试本地保存的 fake 引用直连（不经生产私有属性，tests/AGENTS.md 断言边界）。
    """

    def _stack(tray_key):
        snapshot = service.correction_snapshot(tray_key)
        return PlacementCorrectionStack(
            learned_yaw_deg=snapshot.learned_yaw_deg,
            board_yaw_deg=snapshot.board_yaw_deg,
            tool_push_correction=snapshot.tool_push_correction,
        )

    robot.stack_provider = _stack
    vision.robot = robot
    return service


def _make_service(
    tmp_path,
    config,
    *,
    vision=None,
    motion=None,
    robot=None,
    logger=None,
    measurement=None,
    motion_hub=None,
    multiview=None,
):
    image = tmp_path / "capture.jpg"
    image.write_bytes(b"fake-image")
    motion = motion or FakeCompensationMotion()
    if vision is None:
        vision = FakeCompensationVision(image_path=image, motion=motion)
    else:
        # 测试基建回填：守卫测试自建 FakeVision 时不重复传 image/motion
        vision.bind_recheck(image_path=image, motion=motion)
    robot = robot or FakeCompensationRobot()
    store = PlacementCompensationStore(calibration_root=tmp_path / "calib")
    manager = FakeCompensationMotionManager(motion)
    service = _wire(
        PlacementCompensationService(
            robot=robot,
            camera_model_store=_camera_store(tmp_path),
            store=store,
            config=config,
            motion=manager,
            is_task_busy=lambda: False,
            vision=vision,
            logger=logger,
            # 槽侧归中双拍入口（issue #673）：None = 未接线旧行为（单拍）
            measurement=measurement,
            # 多目逐实例高度测量（issue #1332）：块定位+高度唯一来源（默认恒
            # valid 替身；失败场景由用例替换 service 依赖或注入 status fake）
            multiview=FakeMultiview() if multiview is None else multiview,
            # 运动枢纽（issue #667）：None = 未接线旧行为；收尾链测试（评审 P3）
            # 经 motion_hub= 注入，hub 装配收敛在此
            motion_hub=motion_hub,
        ),
        robot=robot,
        vision=vision,
    )
    # store/manager/hub 随装配回传（评审 P3）：收尾链测试（hub 释放/marker 清除/
    # start_task2 注入）共用同一装配，不再各自重写；缺省 None 保持既有调用兼容
    return SimpleNamespace(
        service=service,
        motion=motion,
        image=image,
        robot=robot,
        vision=vision,
        store=store,
        manager=manager,
        hub=motion_hub,
    )


def _start_kwargs(**overrides):
    kwargs = {
        "mode": "learn",
        "rounds": 2,
        "block_colors": ["RED", "YELLOW"],
        "tray_colors": ["RED", "YELLOW"],
        "seed": 7,
    }
    kwargs.update(overrides)
    return kwargs


__all__ = [
    "_camera_store",
    "_make_service",
    "_start_kwargs",
    "_wire",
]
