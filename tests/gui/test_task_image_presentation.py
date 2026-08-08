"""首页任务图片展示会话测试。"""

from __future__ import annotations

from embodied_agent.gui.task_image_presentation import TaskImagePresentationService
from embodied_agent.vision.task_image import TaskImageStage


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


def test_same_capture_is_updated_with_existing_detection_evidence():
    service = TaskImagePresentationService(lambda *_: None)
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
