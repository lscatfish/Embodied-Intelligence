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
from testkit_data import SCENE_OBS  # noqa: E402

from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.placement.math import CarriedOrientation
from robot_protocol.pose import RobotPose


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
    homography = await manager.start_homography()
    await homography.move_sweep("grid-pose")
    await homography.move_selfcheck_line("selfcheck-pose")
    await homography.lift_off_line("lift-pose")
    placement = await manager.start_placement()
    await placement.jog_translation(0.001, 0.0, 0.0)
    await (await manager.manual()).move_linear("manual-pose")
    await (await manager.recovery()).reset_after_agent_event()

    assert robot.calls[0] == ("goto_waypoint", SCENE_OBS, "MEDIUM")
    place_speeds = robot.calls[1][2]
    assert (place_speeds.hover, place_speeds.descend, place_speeds.ascend) == ("MEDIUM", "SLOW", "SLOW")
    assert robot.calls[2] == ("move_to", "grid-pose", "SLOW")
    # 斜角自检接触段与贴块直上均走 movel 直线（issue #125 教训；扫点网格仍 movej；
    # 2026-09-25 现场裁决自检平移段提速 SLOW→FAST）
    assert robot.calls[3] == ("move_line_to", "selfcheck-pose", "FAST")
    assert robot.calls[4] == ("move_line_to", "lift-pose", "SLOW")
    assert robot.calls[5] == ("move_rel", 0.001, 0.0, 0.0, "VERY_SLOW")
    assert robot.calls[6] == ("move_line_to", "manual-pose", "SLOW")
    assert robot.calls[7] == ("reset", "SLOW")


@pytest.mark.asyncio
async def test_task2_oriented_place_reuses_place_profiles(tmp_path: Path) -> None:
    """叠放定向放置/持块归位（工包 E）：复用放置三键档位，经 place_oriented_at 下发。"""
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService()
    manager = MotionManager(repository, robot)
    flow = await manager.start_task2()
    carried = CarriedOrientation(source_angle_deg=10.0, grasp_pose=RobotPose())

    await flow.place_on_block("stack-target", carried)
    await flow.return_to_source("origin-target", carried)

    assert robot.calls[0][0] == "place_oriented_at"
    assert robot.calls[0][1] == "stack-target"
    assert robot.calls[0][2] is carried
    speeds = robot.calls[0][3]
    # 目录默认：place_approach=MEDIUM / place_descend=SLOW / place_ascend=SLOW（与 place_block 同档）
    assert (speeds.hover, speeds.descend, speeds.ascend) == ("MEDIUM", "SLOW", "SLOW")
    assert robot.calls[1][0] == "place_oriented_at"
    assert robot.calls[1][1] == "origin-target"
    assert robot.calls[1][3] == speeds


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
