# SPDX-License-Identifier: Apache-2.0
"""TrayProfileBuildService 建档会话测试（issue #1401，L1 服务对象 + tmp_path）。

只断公开接口：start/capture/commit/cancel 四操作守卫与累计语义、六槽闸、
失败不改旧档案、revision 单调递增。几何与局部化归 builder/models（既有
L0/L1 锁定），本层不重复断言数值。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from embodied_agent.agent.tray_profile import TrayProfileBuilder, TrayProfileStore
from embodied_agent.agent.tray_profile.build_session import (
    TrayProfileBuildError,
    TrayProfileBuildService,
)
from embodied_agent.agent.tray_profile.models import TRAY_PROFILE_SLOT_IDS
from embodied_agent.agent.tray_profile.store import profile_from_json

from .tray_profile_session_testkit import (
    FakeMotionManager,
    FakeRobot,
    FakeVision,
    collinear_positions,
    taught_waypoint_pose,
    untaught_waypoint_pose,
)

pytestmark = pytest.mark.asyncio


def _service(tmp_path, *, robot=None, vision=None, waypoints=None, busy_flag=None, motion=None):
    """服务工厂：真实 builder+store（tmp_path），替身只伪造 robot/vision/motion I/O。

    ``busy_flag = {"value": bool}`` 为任务运行中状态的可变注入（测试中途翻转）；
    默认观察位为已示教位姿（全零占位 = 未示教，另用例覆盖）。
    """
    store = TrayProfileStore(Path(tmp_path) / "tray_profile")
    builder = TrayProfileBuilder(store)
    busy = busy_flag if busy_flag is not None else {"value": False}
    service = TrayProfileBuildService(
        builder=builder,
        store=store,
        robot=robot if robot is not None else FakeRobot(),
        vision=vision if vision is not None else FakeVision(),
        motion=motion if motion is not None else FakeMotionManager(),
        waypoints=waypoints if waypoints is not None else {"target_area_obs": taught_waypoint_pose()},
        is_task_busy=lambda: busy["value"],
    )
    return service, store


async def test_start_gates(tmp_path):
    """start 守卫：任务运行中 / 机械臂离线拒绝；重复开启 409。"""
    service, _store = _service(tmp_path, busy_flag={"value": True})
    with pytest.raises(TrayProfileBuildError, match="任务运行中") as excinfo:
        await service.start()
    assert excinfo.value.reason == "task_busy"

    service, _store = _service(tmp_path, robot=FakeRobot(online=False))
    with pytest.raises(TrayProfileBuildError, match="机械臂不在线") as excinfo:
        await service.start()
    assert excinfo.value.reason == "robot_unavailable"

    service, _store = _service(tmp_path)
    assert (await service.start())["session"]["stage"] == "collecting"
    with pytest.raises(TrayProfileBuildError, match="会话进行中") as excinfo:
        await service.start()
    assert excinfo.value.reason == "session_active"


async def test_status_empty_and_idle(tmp_path):
    """无档案空态：profile=null，会话 idle 且六槽全缺失。"""
    service, _store = _service(tmp_path)
    view = service.status_view()
    assert view["profile"] is None
    assert view["session"]["stage"] == "idle"
    assert view["session"]["missing_slots"] == list(TRAY_PROFILE_SLOT_IDS)


async def test_capture_accumulates_slots_with_evidence(tmp_path):
    """采帧：运动到观察位 + 逐色检测累计；证据 = 每色图像文件名。"""
    vision = FakeVision()
    motion_manager = FakeMotionManager()
    service, _store = _service(tmp_path, vision=vision, motion=motion_manager)
    await service.start()

    view = await service.capture("target_area_obs")
    assert view["session"]["stage"] == "collecting"
    assert view["session"]["missing_slots"] == []
    assert len(view["session"]["collected_slots"]) == 6
    assert set(slot["slot_id"] for slot in view["session"]["collected_slots"]) == set(TRAY_PROFILE_SLOT_IDS)
    assert len(view["session"]["evidence_ids"]) == 6
    assert view["session"]["captured_waypoints"] == ["target_area_obs"]
    assert motion_manager.motion.waypoints == ["target_area_obs"]
    # 六色逐色检测（检测数学归 vision 服务，本服务只编排）
    assert [color for color, _waypoint in vision.calls] == [slot_id[2:] for slot_id in TRAY_PROFILE_SLOT_IDS]


async def test_capture_partial_and_retry_same_waypoint(tmp_path):
    """部分槽：缺槽显式列出；同观察位重复采帧不重复登记 waypoint。"""
    empty = {"GREEN", "BLUE"}
    vision = FakeVision(empty_colors=empty)
    service, _store = _service(tmp_path, vision=vision)
    await service.start()
    view = await service.capture("target_area_obs")
    assert set(view["session"]["missing_slots"]) == {"T_GREEN", "T_BLUE"}
    assert len(view["session"]["collected_slots"]) == 4

    # 恢复检测后重采（同观察位）：槽补全，waypoint 不重复
    vision.set_empty_colors(set())
    view = await service.capture("target_area_obs")
    assert view["session"]["missing_slots"] == []
    assert view["session"]["captured_waypoints"] == ["target_area_obs"]
    assert len(view["session"]["evidence_ids"]) == 10  # 首采 4 张（缺两色）+ 重采 6 张


async def test_capture_gates(tmp_path):
    """采帧守卫：无会话 409；未示教观察位拒绝（含「存在但未示教」占位点）；任务运行中拒绝。"""
    service, _store = _service(tmp_path, waypoints={})
    with pytest.raises(TrayProfileBuildError, match="无建档会话") as excinfo:
        await service.capture("target_area_obs")
    assert excinfo.value.reason == "session_not_active"

    # 会话已建立但观察位不存在
    service, _store = _service(tmp_path, waypoints={})
    await service.start()
    with pytest.raises(TrayProfileBuildError, match="未示教") as excinfo:
        await service.capture("target_area_obs")
    assert excinfo.value.reason == "waypoint_missing"

    # 内设占位点（存在但全零四元数 = 未示教）：pose_is_taught 判据拒绝，不许 goto_named 兜底
    service, _store = _service(tmp_path, waypoints={"target_area_obs": untaught_waypoint_pose()})
    await service.start()
    with pytest.raises(TrayProfileBuildError, match="未示教") as excinfo:
        await service.capture("target_area_obs")
    assert excinfo.value.reason == "waypoint_missing"

    busy = {"value": False}
    service, _store = _service(tmp_path, busy_flag=busy)
    await service.start()
    busy["value"] = True  # 任务运行中：建档操作（采帧）一律拒绝
    with pytest.raises(TrayProfileBuildError, match="任务运行中") as excinfo:
        await service.capture("target_area_obs")
    assert excinfo.value.reason == "task_busy"


async def test_capture_detection_not_ready(tmp_path):
    """检测未就绪（CalibrationNotReadyError）→ 400，会话保留可重试。"""
    vision = FakeVision(fail_colors={"RED"})
    service, _store = _service(tmp_path, vision=vision)
    await service.start()
    with pytest.raises(TrayProfileBuildError, match="全局相机模型未标定") as excinfo:
        await service.capture("target_area_obs")
    assert excinfo.value.reason == "uncalibrated"
    assert service.status_view()["session"]["stage"] == "collecting"


async def test_commit_partial_slots_rejected(tmp_path):
    """六槽闸：缺任一槽 commit 409，部分槽不接受，会话保留。"""
    vision = FakeVision(empty_colors={"PURPLE"})
    service, _store = _service(tmp_path, vision=vision)
    await service.start()
    await service.capture("target_area_obs")
    with pytest.raises(TrayProfileBuildError, match="部分槽") as excinfo:
        await service.commit("TEST_TRAY")
    assert excinfo.value.reason == "incomplete_slots"
    assert service.status_view()["session"]["stage"] == "collecting"


async def test_commit_full_creates_revision_1(tmp_path):
    """六槽齐 commit：新 revision 1 档案落盘（局部坐标 + 证据 + model_id）。"""
    service, store = _service(tmp_path)
    await service.start()
    await service.capture("target_area_obs")
    view = await service.commit("TEST_TRAY")
    assert view["profile"]["revision"] == 1
    assert view["profile"]["model_id"] == "TEST_TRAY"
    assert len(view["profile"]["slots"]) == 6
    assert len(view["profile"]["evidence_ids"]) == 6
    assert view["session"]["stage"] == "idle"
    profile = store.load()
    assert profile.revision == 1
    assert profile.model_id == "TEST_TRAY"


async def test_commit_invalid_geometry_keeps_old_archives(tmp_path):
    """几何非法（共线）commit 400：不落盘、不改旧档案、会话保留可重采。"""
    service, store = _service(tmp_path, vision=FakeVision(positions=collinear_positions()))
    await service.start()
    await service.capture("target_area_obs")
    with pytest.raises(TrayProfileBuildError, match="共线") as excinfo:
        await service.commit("TEST_TRAY")
    assert excinfo.value.reason == "invalid_observations"
    assert store.latest_revision() == 0
    assert service.status_view()["session"]["stage"] == "collecting"


async def test_commit_revision_monotonic(tmp_path):
    """连续两次建档：revision 单调递增，旧档案保留不被覆盖。"""
    service, store = _service(tmp_path)
    await service.start()
    await service.capture("target_area_obs")
    await service.commit("TEST_TRAY")

    await service.start()
    await service.capture("target_area_obs")
    view = await service.commit("TEST_TRAY")
    assert view["profile"]["revision"] == 2
    assert store.latest_revision() == 2
    archive_path = Path(tmp_path) / "tray_profile" / "rev-0001.json"
    assert profile_from_json(archive_path.read_text(encoding="utf-8")).revision == 1


async def test_cancel_discards_session(tmp_path):
    """cancel 丢弃会话（无新档案）；无会话 cancel 409。"""
    service, store = _service(tmp_path)
    await service.start()
    await service.capture("target_area_obs")
    view = await service.cancel()
    assert view["session"]["stage"] == "idle"
    assert store.latest_revision() == 0
    with pytest.raises(TrayProfileBuildError, match="无建档会话") as excinfo:
        await service.cancel()
    assert excinfo.value.reason == "session_not_active"
