# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path

import pytest

# agent 目录入 sys.path（step_testkit / testkit_data 符号，会话 fake 家族收敛处 #682）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from step_testkit import FakeRobotService, LogRecorder  # noqa: E402
from testkit_data import SCENE_OBS, SOURCE_OBS, WAYPOINT_CARRY_OBS, WAYPOINT_CARRY_OBS_ALT1  # noqa: E402

from embodied_agent.agent.tasks.assembly.models import PickOrigin
from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from robot_protocol.pose import RobotPose


@pytest.mark.asyncio
async def test_move_to_target_carry_observation_reuses_reobservation_profile(tmp_path: Path) -> None:
    """目标侧持块观察位（#1398）档位复用 TASK2_TARGET_REOBSERVATION（目标区复测
    观察位动作）；不新增动作目录项（assignments.json 键集全等校验约束）。"""
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService()
    manager = MotionManager(repository, robot)

    flow = await manager.start_task2()
    ok = await flow.move_to_target_carry_observation()

    assert ok is True
    assert robot.calls == [("goto_waypoint", WAYPOINT_CARRY_OBS, "MEDIUM")]
    # 复用关系锁定：与 reobserve_target 同一动作目录项（键集全等校验口径）
    assign = repository.load().assignments
    assert assign[MotionActionId.TASK2_TARGET_REOBSERVATION.value] == "MEDIUM"


@pytest.mark.asyncio
async def test_move_to_target_carry_observation_untaught_returns_false(tmp_path: Path) -> None:
    """持块观察位未示教：返回 False（调用方按失败次数换候选点），不执行 goto、
    不回退空载观察位。"""
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService(waypoints={})  # 全部点位未示教
    manager = MotionManager(repository, robot)

    flow = await manager.start_task2()
    ok = await flow.move_to_target_carry_observation()

    assert ok is False
    assert robot.calls == []


@pytest.mark.asyncio
async def test_move_to_target_carry_observation_explicit_candidate_waypoint(tmp_path: Path) -> None:
    """显式传入候选持块观察点：goto 使用指定候选位点名（换点语义）。"""
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService(waypoints={WAYPOINT_CARRY_OBS_ALT1: RobotPose(x=0.3, y=0.4, z=0.15, qw=1.0)})
    manager = MotionManager(repository, robot)

    flow = await manager.start_task2()
    ok = await flow.move_to_target_carry_observation(WAYPOINT_CARRY_OBS_ALT1)

    assert ok is True
    assert robot.calls == [("goto_waypoint", WAYPOINT_CARRY_OBS_ALT1, "MEDIUM")]


@pytest.mark.asyncio
async def test_return_to_pick_origin_reuses_source_obs_and_place_profiles(tmp_path: Path) -> None:
    """携带失败恢复（#1399）运动语义：回源区观察位 = TASK2_SOURCE_OBSERVATION、
    释放 = 放置三档（与 place_block 同档，不新增动作目录项）；只做运动语义，
    不重算高度、不读工作区（target 由 step 恢复链组装后传入）。"""
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService()
    manager = MotionManager(repository, robot)

    flow = await manager.start_task2()
    origin = PickOrigin(
        instance_id="inst-1",
        xy_m=(0.10, -0.20),
        angle_deg=5.0,
        support_plane="table",
        capture_pose=RobotPose(x=0.3, y=0.3, z=0.15),
        snapshot_revision=1,
        plane_revision=1,
        height_revision=1,
        evidence_ids=("ev-1",),
    )
    target = RobotPose(x=0.10, y=-0.20, z=0.04)
    ok = await flow.return_to_pick_origin(origin, target)

    assert ok is True
    # 回源区观察位（SOURCE_AREA_OBS，TASK2_SOURCE_OBSERVATION 档）+ 释放（放置三档）
    assert robot.calls[0] == ("goto_waypoint", SOURCE_OBS, "MEDIUM")
    assert robot.calls[1][0] == "place_at"
    assert robot.calls[1][1] is target
    speeds = robot.calls[1][2]
    assert (speeds.hover, speeds.descend, speeds.ascend) == ("MEDIUM", "SLOW", "SLOW")
    # 复用关系锁定：与 source observation / place_block 同一动作目录项（键集全等校验口径）
    assign = repository.load().assignments
    assert assign[MotionActionId.TASK2_SOURCE_OBSERVATION.value] == "MEDIUM"
    assert assign[MotionActionId.TASK2_PLACE_APPROACH.value] == "MEDIUM"


@pytest.mark.asyncio
async def test_task2_flow_keeps_snapshot_and_new_flow_reads_latest_revision(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService()
    logger = LogRecorder()
    manager = MotionManager(repository, robot, logger=logger)
    first_flow = await manager.start_task2()

    current = repository.load()
    assignments = dict(current.assignments)
    assignments[MotionActionId.TASK2_PICK_APPROACH.value] = "VERY_SLOW"
    assignments[MotionActionId.TASK2_PICK_DESCEND.value] = "VERY_SLOW"
    assignments[MotionActionId.TASK2_PICK_ASCEND.value] = "VERY_SLOW"
    repository.save(assignments, expected_revision=current.revision)

    await first_flow.pick_block("first-target")
    second_flow = await manager.start_task2()
    await second_flow.pick_block("second-target")

    first_speeds = robot.calls[0][2]
    second_speeds = robot.calls[1][2]
    assert (first_speeds.hover, first_speeds.descend, first_speeds.ascend) == ("MEDIUM", "SLOW", "MEDIUM")
    assert (second_speeds.hover, second_speeds.descend, second_speeds.ascend) == (
        "VERY_SLOW",
        "VERY_SLOW",
        "VERY_SLOW",
    )
    first_log = json.loads(logger.logs[0][2])
    second_log = json.loads(logger.logs[1][2])
    assert first_log["flow"] == "task2"
    assert first_log["operation"] == "pick_block"
    assert first_log["revision"] == 1
    assert first_log["actions"][MotionActionId.TASK2_PICK_DESCEND.value]["profile"] == "SLOW"
    assert second_log["revision"] == 2


@pytest.mark.asyncio
async def test_flow_semantics_select_profiles_for_each_business_group(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService()
    manager = MotionManager(repository, robot)

    await (await manager.start_task1()).move_to_scene_observation()
    await (await manager.start_task2()).place_block("tray")
    await (await manager.start_homography()).move_sweep("grid-pose")
    placement = await manager.start_placement()
    await placement.jog_translation(0.001, 0.0, 0.0)
    await (await manager.manual()).move_linear("manual-pose")
    await (await manager.recovery()).reset_after_agent_event()

    assert robot.calls[0] == ("goto_waypoint", SCENE_OBS, "MEDIUM")
    place_speeds = robot.calls[1][2]
    assert (place_speeds.hover, place_speeds.descend, place_speeds.ascend) == ("MEDIUM", "SLOW", "SLOW")
    assert robot.calls[2] == ("move_to", "grid-pose", "SLOW")
    assert robot.calls[3] == ("move_rel", 0.001, 0.0, 0.0, "VERY_SLOW")
    assert robot.calls[4] == ("move_line_to", "manual-pose", "SLOW")
    assert robot.calls[5] == ("reset", "SLOW")


@pytest.mark.asyncio
async def test_manual_operation_reads_latest_configuration_on_next_request(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService()
    manager = MotionManager(repository, robot)
    first_request = await manager.manual()

    current = repository.load()
    assignments = dict(current.assignments)
    assignments[MotionActionId.MANUAL_ABSOLUTE_JOINT.value] = "MEDIUM"
    repository.save(assignments, expected_revision=current.revision)

    await first_request.move_joint("first-pose")
    await (await manager.manual()).move_joint("second-pose")

    assert robot.calls == [
        ("move_to", "first-pose", "SLOW"),
        ("move_to", "second-pose", "MEDIUM"),
    ]


@pytest.mark.asyncio
async def test_starting_flow_does_not_block_event_loop_while_reading_configuration(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    original_load = repository.load
    reading = threading.Event()
    release = threading.Event()

    def slow_load():
        reading.set()
        if not release.wait(timeout=1):
            raise TimeoutError("测试未能及时释放配置读取")
        return original_load()

    repository.load = slow_load
    manager = MotionManager(repository, FakeRobotService())

    flow_task = asyncio.create_task(manager.start_task2())
    await asyncio.to_thread(reading.wait, 1)
    await asyncio.sleep(0)

    assert not flow_task.done()
    release.set()
    assert await flow_task is not None
