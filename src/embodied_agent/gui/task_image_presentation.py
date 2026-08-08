"""首页任务图片展示会话的单一状态拥有者。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from embodied_agent.vision.task_image import TaskImageStage


class TaskImagePresentationService:
    """仅缓存并推送已有任务图片证据，不参与任何视觉或任务决策。"""

    def __init__(self, emit) -> None:
        self._emit = emit
        self._session: dict | None = None

    def begin_session(self, task_kind: str) -> None:
        self._session = {
            "session_id": str(uuid4()),
            "task_kind": task_kind,
            "revision": 0,
            "started_at": self._now(),
            "records": [],
        }
        self._emit("task_image.snapshot", self.snapshot())

    def snapshot(self) -> dict:
        if self._session is None:
            return {"session": None}
        return {"session": self._public_session()}

    def captured(self, stage: TaskImageStage, image_path: str, *, backend: str, raw_only: bool = False) -> None:
        if self._session is None or not image_path:
            return
        record = self._find(image_path)
        if record is None:
            self._session["revision"] += 1
            record = {
                "record_id": str(uuid4()),
                "sequence": len(self._session["records"]) + 1,
                "revision": self._session["revision"],
                "captured_at": self._now(),
                "image_url": f"/api/images/{Path(image_path).name}",
                "stage": stage.payload(),
                "status": "raw_only" if raw_only else "detecting",
                "backend": backend,
                "overlay_available": backend == "opencv" and not raw_only,
                "detection_count": 0,
                "detections": [],
                "notice": None,
                "_image_path": str(Path(image_path)),
            }
            self._session["records"].append(record)
        self._upsert(record)

    def detections(self, stage: TaskImageStage, image_path: str, detections: list[dict]) -> None:
        if self._session is None or not image_path:
            return
        record = self._find(image_path)
        if record is None:
            self.captured(stage, image_path, backend="opencv")
            record = self._find(image_path)
        if record is None:
            return
        record["stage"] = stage.payload()
        record["overlay_available"] = True
        record["detections"] = detections
        record["detection_count"] = len(detections)
        record["status"] = "detected" if detections else "no_detections"
        self._upsert(record)

    def detection_failed(self, stage: TaskImageStage, image_path: str) -> None:
        record = self._find(image_path) if self._session is not None else None
        if record is None:
            return
        record["stage"] = stage.payload()
        record["status"] = "detection_failed"
        record["notice"] = "识别失败"
        self._upsert(record)

    def _find(self, image_path: str) -> dict | None:
        if self._session is None:
            return None
        normalized = str(Path(image_path))
        return next((record for record in self._session["records"] if record["_image_path"] == normalized), None)

    def _upsert(self, record: dict) -> None:
        if self._session is None:
            return
        self._session["revision"] += 1
        record["revision"] = self._session["revision"]
        self._emit(
            "task_image.upsert",
            {
                "session_id": self._session["session_id"],
                "revision": self._session["revision"],
                "record": self._public_record(record),
            },
        )

    def _public_session(self) -> dict:
        return {
            **{key: value for key, value in self._session.items() if key != "records"},
            "records": [self._public_record(record) for record in self._session["records"]],
        }

    @staticmethod
    def _public_record(record: dict) -> dict:
        return {key: value for key, value in record.items() if key != "_image_path"}

    @staticmethod
    def _now() -> str:
        return datetime.now().astimezone().isoformat(timespec="milliseconds")
