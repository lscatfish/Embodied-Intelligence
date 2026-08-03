from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest

from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager


class FakeRobotService:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def pick_at(self, target, speeds=None):
        self.calls.append(("pick_at", target, speeds))
        return True

    async def place_at(self, target, speeds=None):
        self.calls.append(("place_at", target, speeds))
        return True

    async def goto_waypoint(self, name, speed_gear=None):
        self.calls.append(("goto_waypoint", name, speed_gear))
        return True

    async def go_home(self, speed_gear=None):
        self.calls.append(("go_home", speed_gear))
        return True

    async def move_to(self, pose, speed_gear=None):
        self.calls.append(("move_to", pose, speed_gear))
        return True

    async def move_line_to(self, pose, speed_gear=None):
        self.calls.append(("move_line_to", pose, speed_gear))
        return True

    async def move_rel(self, dx, dy, dz, speed_gear=None):
        self.calls.append(("move_rel", dx, dy, dz, speed_gear))
        return True

    async def rotate_rel(self, droll, dpitch, dyaw, speed_gear=None):
        self.calls.append(("rotate_rel", droll, dpitch, dyaw, speed_gear))
        return True

    async def reset(self, speed_gear=None):
        self.calls.append(("reset", speed_gear))


class FakeLogger:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str, str]] = []

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        self.entries.append((module, action, data))


@pytest.mark.asyncio
async def test_task2_flow_keeps_snapshot_and_new_flow_reads_latest_revision(tmp_path: Path) -> None:
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    robot = FakeRobotService()
    logger = FakeLogger()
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
    first_log = json.loads(logger.entries[0][2])
    second_log = json.loads(logger.entries[1][2])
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

    await (await manager.start_task1()).move_to_task_card_observation()
    await (await manager.start_task2()).place_block("tray")
    await (await manager.start_color_debug()).move_to_source_observation()
    await (await manager.start_homography()).move_sweep("grid-pose")
    placement = await manager.start_placement()
    await placement.jog_translation(0.001, 0.0, 0.0)
    await (await manager.manual()).move_linear("manual-pose")
    await (await manager.recovery()).reset_after_agent_event()

    assert robot.calls[0] == ("goto_waypoint", "scene_obs", "MEDIUM")
    place_speeds = robot.calls[1][2]
    assert (place_speeds.hover, place_speeds.descend, place_speeds.ascend) == ("MEDIUM", "SLOW", "SLOW")
    assert robot.calls[2] == ("goto_waypoint", "source_area_obs", "SLOW")
    assert robot.calls[3] == ("move_to", "grid-pose", "SLOW")
    assert robot.calls[4] == ("move_rel", 0.001, 0.0, 0.0, "VERY_SLOW")
    assert robot.calls[5] == ("move_line_to", "manual-pose", "SLOW")
    assert robot.calls[6] == ("reset", "SLOW")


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
