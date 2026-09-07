# SPDX-License-Identifier: Apache-2.0
"""首页任务图片展示会话测试。"""

from __future__ import annotations

import json

from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind
from embodied_agent.gui.task_image_presentation import TaskImagePresentationService
from embodied_agent.vision.vm.task_image import TaskImageStage


def test_session_replaces_old_records_and_hides_internal_path():
    events = []
    service = TaskImagePresentationService(lambda event, payload: events.append((event, payload)))

    service.begin_session("task1")
    service.captured(TaskImageStage("task_card"), "C:/images/one.jpeg", backend="vm", raw_only=True)
    first = service.snapshot()["session"]

    assert first["task_kind"] == "task1"
    assert first["records"][0]["status"] == "raw_only"
    assert "_image_path" not in first["records"][0]

    service.begin_session("task2")
    second = service.snapshot()["session"]

    assert second["task_kind"] == "task2"
    assert second["records"] == []
    assert second["session_id"] != first["session_id"]
    assert events[0][0] == "task_image.snapshot"
    assert second["activity"]["code"] == "starting"


def test_same_capture_is_updated_with_existing_detection_evidence():
    events = []
    service = TaskImagePresentationService(lambda event, payload: events.append((event, payload)))
    stage = TaskImageStage("block_locate", color="红")
    service.begin_session("task2")
    service.captured(stage, "data/images/one.jpeg", backend="opencv")
    service.detections(
        stage,
        "data/images/one.jpeg",
        [
            {
                "color": "红",
                "center_u": 10.0,
                "center_v": 20.0,
                "corners_px": [],
                "area": 1.0,
                "angle_deg": 0.0,
                "selection": "selected",
                "reason": "",
            }
        ],
    )

    records = service.snapshot()["session"]["records"]
    assert len(records) == 1
    assert records[0]["status"] == "detected"
    assert records[0]["detection_count"] == 1
    assert records[0]["stage"]["label"] == "方块定位·红"
    upsert = next(payload for event, payload in reversed(events) if event == "task_image.upsert")
    assert upsert["activity"]["code"] == "locating_block"


def test_single_color_detection_inherits_color_from_stage():
    service = TaskImagePresentationService(lambda *_: None)
    stage = TaskImageStage("block_locate", color="红")
    service.begin_session("task2")
    service.captured(stage, "data/images/one.jpeg", backend="opencv")
    service.detections(
        stage,
        "data/images/one.jpeg",
        [
            {
                "center_u": 10.0,
                "center_v": 20.0,
                "corners_px": [],
                "area": 1.0,
                "angle_deg": 0.0,
                "selection": "selected",
                "reason": "first_available",
            }
        ],
    )

    detection = service.snapshot()["session"]["records"][0]["detections"][0]
    assert detection["color"] == "红"


def test_existing_events_project_current_task_activity_without_task_callbacks():
    """TaskActivity 事件驱动（issue #393）：recap/step_started + motion 日志投影当前活动。"""
    events = []
    service = TaskImagePresentationService(lambda event, payload: events.append((event, payload)))
    service.begin_session("task2")

    service.observe_task_activity(TaskActivity(kind=TaskActivityKind.RECAP, total=2).payload())
    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_STARTED,
            step=1,
            total=2,
            block_color="红",
            target_kind="tray",
            target_color="黄",
        ).payload()
    )
    service.observe_log(
        {
            "module": "motion",
            "action": "execute",
            "data": json.dumps({"flow": "task2", "operation": "pick_block"}),
        }
    )

    activity = service.snapshot()["session"]["activity"]
    assert activity["code"] == "picking_block"
    assert activity["step"] == 1
    assert activity["total"] == 2
    assert activity["params"] == {"block_color": "红", "target_kind": "tray", "target_color": "黄"}
    assert events[-1][0] == "task_image.activity"


def test_opening_recap_sets_total_from_step_count():
    """总起句（issue #340）：recap 事件携带总步数，后续 step_started 继承/一致。"""
    service = TaskImagePresentationService(lambda *_: None)
    service.begin_session("task2")

    service.observe_task_activity(TaskActivity(kind=TaskActivityKind.RECAP, total=6).payload())
    assert service.snapshot()["session"]["activity"]["total"] == 6

    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_STARTED,
            step=1,
            total=6,
            block_color="红",
            target_kind="tray",
            target_color="黄",
        ).payload()
    )
    activity = service.snapshot()["session"]["activity"]
    assert activity["step"] == 1
    assert activity["total"] == 6


def test_skip_result_is_attached_to_next_instruction_instead_of_flashing():
    service = TaskImagePresentationService(lambda *_: None)
    service.begin_session("task2")
    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_STARTED, step=1, block_color="红", target_kind="tray", target_color="黄"
        ).payload()
    )
    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_SKIPPED,
            step=1,
            block_color="红",
            target_kind="tray",
            target_color="黄",
            reason="block_not_found",
        ).payload()
    )

    assert service.snapshot()["session"]["activity"]["last_result"] is None

    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_STARTED, step=2, block_color="蓝", target_kind="tray", target_color="绿"
        ).payload()
    )
    activity = service.snapshot()["session"]["activity"]
    assert activity["step"] == 2
    assert activity["last_result"] == {
        "code": "block_not_found",
        "params": {"block_color": "红", "target_kind": "tray", "target_color": "黄"},
    }


def test_step_completed_updates_step_numbers_without_changing_code():
    """step_completed 收编旧 push_progress 语义（issue #393）：只补充编号。"""
    service = TaskImagePresentationService(lambda *_: None)
    service.begin_session("task2")
    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_STARTED,
            step=1,
            total=2,
            block_color="红",
            target_kind="tray",
            target_color="黄",
        ).payload()
    )
    service.observe_task_activity(TaskActivity(kind=TaskActivityKind.STEP_COMPLETED, step=1, total=2).payload())

    activity = service.snapshot()["session"]["activity"]
    assert activity["code"] == "starting_assembly_step"
    assert activity["step"] == 1
    assert activity["total"] == 2
    assert activity["params"] == {"block_color": "红", "target_kind": "tray", "target_color": "黄"}


def test_step_failed_attaches_placement_failed_to_next_instruction():
    """step_failed（placement_failed）与跳过同口径：挂到下一条指令，不闪现。"""
    service = TaskImagePresentationService(lambda *_: None)
    service.begin_session("task2")
    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_STARTED, step=1, block_color="红", target_kind="tray", target_color="黄"
        ).payload()
    )
    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_FAILED,
            step=1,
            block_color="红",
            target_kind="tray",
            target_color="黄",
            reason="placement_failed",
        ).payload()
    )

    assert service.snapshot()["session"]["activity"]["last_result"] is None

    service.observe_task_activity(
        TaskActivity(
            kind=TaskActivityKind.STEP_STARTED, step=2, block_color="蓝", target_kind="tray", target_color="绿"
        ).payload()
    )
    activity = service.snapshot()["session"]["activity"]
    assert activity["last_result"] == {
        "code": "placement_failed",
        "params": {"block_color": "红", "target_kind": "tray", "target_color": "黄"},
    }


def test_terminal_activity_persists_in_snapshot():
    service = TaskImagePresentationService(lambda *_: None)
    service.begin_session("task1")
    service.observe_log({"module": "ai", "action": "analyze_scene", "data": "调用 'card.jpeg'"})
    service.observe_state("idle")

    activity = service.snapshot()["session"]["activity"]
    assert activity["code"] == "completed"

    service.observe_state("waiting")
    assert service.snapshot()["session"]["activity"] == activity


def test_scene_announcement_exposes_recognition_text():
    service = TaskImagePresentationService(lambda *_: None)
    service.begin_session("task1")

    service.observe_log({"module": "agent", "action": "scene", "data": "桌面上有一个红色苹果"})

    activity = service.snapshot()["session"]["activity"]
    assert activity["code"] == "announcing_scene"
    assert activity["last_result"] == {
        "code": "scene_recognized",
        "params": {"description": "桌面上有一个红色苹果"},
    }


def test_task_failure_and_stop_are_terminal_states():
    service = TaskImagePresentationService(lambda *_: None)
    service.begin_session("task1")
    service.observe_log({"module": "agent", "action": "task1_error", "data": "boom"})
    service.observe_state("idle")
    assert service.snapshot()["session"]["activity"]["code"] == "failed"

    service.begin_session("task2")
    service.observe_log({"module": "agent", "action": "stop", "data": "收到停止指令"})
    service.observe_state("idle")
    assert service.snapshot()["session"]["activity"]["code"] == "stopped"
