# SPDX-License-Identifier: Apache-2.0
"""首页任务图片展示会话的单一状态拥有者。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from embodied_agent.vision.vm.task_image import TaskImageStage

_MOTION_ACTIVITY = {
    "move_to_scene_observation": "moving_to_scene_observation",
    "move_to_task_card_observation": "moving_to_task_card_observation",
    "sample_source_prior": "mapping_source_positions",
    "sample_target_prior": "mapping_target_positions",
    "move_to_target_observation": "moving_to_target_observation",
    "move_to_source_observation": "moving_to_source_observation",
    "pick_block": "picking_block",
    "place_block": "placing_block",
    "reobserve_target": "moving_to_placement_check",
    "return_home": "returning_home",
}

# 图片阶段 → 首页活动 code（#1398/#1402 后与生产 image_stage_scope 词表对账：
# task_card/block_locate/recovery_check/placement_check；recovery_check 只入图片
# 记录（label 见 task_image 词表），不投影活动 code——前端活动词表无对应键，
# 不接半接线 code；旧 source_mapping/tray_mapping/tray_locate/board_observation
# 已退役删除；carried_recheck 目标侧持块帧不经 image_stage_scope、不进展示）
_IMAGE_ACTIVITY = {
    "task_card": "reading_task_card",
    "block_locate": "locating_block",
    "placement_check": "checking_placement",
}

_TERMINAL_CODES = frozenset({"completed", "failed", "stopped"})


@dataclass(frozen=True)
class TaskActivityResult:
    """当前任务最近一次可继续执行的单步结果。"""

    code: str
    params: dict[str, str]

    def payload(self) -> dict:
        return {"code": self.code, "params": dict(self.params)}


@dataclass(frozen=True)
class TaskActivity:
    """首页当前工作的内部状态；公开边界统一转为 JSON payload。"""

    code: str
    params: dict[str, str]
    step: int | None
    total: int | None
    last_result: TaskActivityResult | None
    updated_at: str

    def payload(self) -> dict:
        return {
            "code": self.code,
            "params": dict(self.params),
            "step": self.step,
            "total": self.total,
            "last_result": self.last_result.payload() if self.last_result is not None else None,
            "updated_at": self.updated_at,
        }


class TaskImagePresentationService:
    """仅缓存并推送已有任务图片证据，不参与任何视觉或任务决策。"""

    def __init__(self, emit) -> None:
        self._emit = emit
        self._session: dict | None = None
        self._activity_state: TaskActivity | None = None
        self._pending_last_result: TaskActivityResult | None = None

    def begin_session(self, task_kind: str) -> None:
        self._pending_last_result = None
        self._activity_state = self._activity("starting")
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
        self._set_stage_activity(stage)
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
        fallback_color = stage.color or stage.block_color or stage.target_color or "目标"
        public_detections = [
            {**detection, "color": detection.get("color") or fallback_color} for detection in detections
        ]
        record["stage"] = stage.payload()
        record["overlay_available"] = True
        record["detections"] = public_detections
        record["detection_count"] = len(public_detections)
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

    def observe_log(self, entry: dict) -> None:
        """把既有结构化日志投影为展示状态，不参与业务裁决。

        任务二步骤级状态（总起句/步首/跳过/失败/完成）已改由 TaskActivity 结构化
        事件驱动（issue #393），此处不再解析 agent recap/pick_place 与 speech 播报
        文案；speech speak 的 wire 日志保留在 log.entry 通道，不再被本服务消费。
        """
        if self._session is None:
            return
        module = entry.get("module")
        action = entry.get("action")
        data = str(entry.get("data", ""))
        if module == "motion" and action == "execute":
            self._observe_motion(data)
        elif module == "ai" and data.startswith("调用 "):
            if action == "analyze_scene":
                self._set_activity("analyzing_scene")
            elif action == "parse_assembly":
                self._set_activity("parsing_assembly")
        elif module == "agent":
            self._observe_agent(action, data)

    def observe_task_activity(self, activity: dict) -> None:
        """消费任务层 TaskActivity 事件（issue #393）：任务二 activity 投影的唯一事实源。

        投影只产出既有 activity code（recapping_assembly / starting_assembly_step /
        last_result reason），task_image.* 三事件载荷形状不变，前端零改动；
        align_failed / task_completed 无对应前端 code，不投影（终态仍由
        observe_state 收口）。
        """
        if self._session is None:
            return
        kind = activity.get("kind")
        if kind == "recap":
            # 开场总起句（issue #340）：总步数由事件直接携带
            self._set_activity("recapping_assembly", total=activity.get("total"))
            return
        if kind == "step_started":
            self._set_activity(
                "starting_assembly_step",
                params=self._event_params(activity),
                step=activity.get("step"),
                total=activity.get("total"),
                last_result=self._consume_pending_result(),
            )
            return
        if kind == "step_skipped":
            # 跳过原因挂到下一条指令上显示（不闪现）：reason 与前端 i18n
            # last_result code 同名同义
            reason = activity.get("reason")
            if reason is not None:
                self._pending_last_result = TaskActivityResult(reason, self._event_params(activity))
            return
        if kind == "step_completed":
            # 旧 push_progress 语义收编（issue #393）：只补充编号，不改变业务语义
            current = self._activity_state
            if current is None:
                return
            self._set_activity(
                current.code,
                params=current.params,
                step=activity.get("step"),
                total=activity.get("total"),
                last_result=current.last_result,
            )
            return

    def observe_state(self, state: str) -> None:
        """根据既有 Agent 状态迁移收口任务终态。"""
        if self._session is None:
            return
        if state == "error":
            self._set_activity("failed", last_result=self._pending_last_result)
            return
        if state not in {"idle", "all_done"}:
            return
        current = self._activity_state
        if current is None or current.code in _TERMINAL_CODES:
            return
        self._set_activity("completed", last_result=self._pending_last_result)

    def _observe_motion(self, data: str) -> None:
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            return
        if payload.get("flow") != self._session["task_kind"]:
            return
        code = _MOTION_ACTIVITY.get(payload.get("operation"))
        if code is not None:
            self._set_activity(code, params=self._current_params())

    def _observe_agent(self, action: str, data: str) -> None:
        if action == "scene":
            result = TaskActivityResult("scene_recognized", {"description": data})
            self._set_activity("announcing_scene", last_result=result)
            return
        if action == "stop" or action.endswith("_cancelled"):
            self._set_activity("stopped", last_result=self._pending_last_result)
            return
        if action.endswith("_error") or action.endswith("_fail"):
            self._set_activity("failed", last_result=self._pending_last_result)

    @staticmethod
    def _event_params(activity: dict) -> dict:
        """TaskActivity 事件目标字段 → activity params（缺省字段不进 params）。

        目标字段与任务层统一（issue #1338 §八）：``target_kind``（tray/block）
        + ``target_color``；前端 i18n 依 ``target_kind`` 分型渲染托盘/叠放文案。
        """
        return {
            key: activity[key]
            for key in ("block_color", "target_kind", "target_color")
            if activity.get(key) is not None
        }

    def _set_stage_activity(self, stage: TaskImageStage) -> None:
        code = _IMAGE_ACTIVITY.get(stage.kind)
        if code is None:
            return
        params = self._current_params()
        if stage.color:
            key = "block_color" if stage.kind in {"block_locate", "source_mapping"} else "target_color"
            params[key] = stage.color
        if stage.block_color:
            params["block_color"] = stage.block_color
        if stage.target_color:
            params["target_color"] = stage.target_color
        self._set_activity(code, params=params)

    def _set_activity(
        self,
        code: str,
        *,
        params: dict | None = None,
        step: int | None = None,
        total: int | None = None,
        last_result: TaskActivityResult | None = None,
    ) -> None:
        if self._session is None or self._activity_state is None:
            return
        current = self._activity_state
        next_activity = self._activity(
            code,
            params=params if params is not None else self._current_params(),
            step=step if step is not None else current.step,
            total=total if total is not None else current.total,
            last_result=last_result if last_result is not None else current.last_result,
        )
        comparable = (
            next_activity.code,
            next_activity.params,
            next_activity.step,
            next_activity.total,
            next_activity.last_result,
        )
        current_comparable = (current.code, current.params, current.step, current.total, current.last_result)
        if comparable == current_comparable:
            return
        self._session["revision"] += 1
        self._activity_state = next_activity
        self._emit(
            "task_image.activity",
            {
                "session_id": self._session["session_id"],
                "revision": self._session["revision"],
                "activity": next_activity.payload(),
            },
        )

    def _current_params(self) -> dict:
        if self._activity_state is None:
            return {}
        return dict(self._activity_state.params)

    def _consume_pending_result(self) -> TaskActivityResult | None:
        result = self._pending_last_result
        self._pending_last_result = None
        return result

    @classmethod
    def _activity(
        cls,
        code: str,
        *,
        params: dict | None = None,
        step: int | None = None,
        total: int | None = None,
        last_result: TaskActivityResult | None = None,
    ) -> TaskActivity:
        return TaskActivity(
            code=code,
            params=dict(params or {}),
            step=step,
            total=total,
            last_result=last_result,
            updated_at=cls._now(),
        )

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
                "activity": self._activity_state.payload() if self._activity_state is not None else None,
                "record": self._public_record(record),
            },
        )

    def _public_session(self) -> dict:
        return {
            **{key: value for key, value in self._session.items() if key != "records"},
            "activity": self._activity_state.payload() if self._activity_state is not None else None,
            "records": [self._public_record(record) for record in self._session["records"]],
        }

    @staticmethod
    def _public_record(record: dict) -> dict:
        return {key: value for key, value in record.items() if key != "_image_path"}

    @staticmethod
    def _now() -> str:
        return datetime.now().astimezone().isoformat(timespec="milliseconds")
