"""实验性任务二颜色识别调试会话。

此会话只服务 Web 调试流程，不参与正式任务卡解析，也不抽象为通用会话框架。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.tasks.assembly_step import AssemblyStepExecutor, AssemblyStepResult
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.colors import VALID_COLORS_ZH, to_en, to_zh
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.service import SelectionCandidate, VisionSelectionResult


class DebugSessionState(Enum):
    INACTIVE = "inactive"
    READY = "ready"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DebugSessionError(RuntimeError):
    """调试会话输入或生命周期冲突。"""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class DebugSessionPrecheckError(DebugSessionError):
    """严格预检失败；items 可直接返回页面展示。"""

    def __init__(self, items: list[dict]):
        super().__init__("precheck_failed", "颜色识别调试预检未通过")
        self.items = items


@dataclass
class DebugStepRecord:
    task: AssemblyTask
    status: str = "pending"
    result: AssemblyStepResult | None = None
    error: str | None = None


class ColorRecognitionDebugSession:
    """内存态、逐步执行且保留 WorldState 的实验会话。"""

    def __init__(self, ctx: AgentContext):
        self._ctx = ctx
        self._executor = AssemblyStepExecutor(ctx)
        self._state = DebugSessionState.INACTIVE
        self._steps: list[DebugStepRecord] = []
        self._current_index = 0
        self._precheck: list[dict] = []
        self._error: str | None = None

    @property
    def state(self) -> DebugSessionState:
        return self._state

    async def create(self, tasks: list[AssemblyTask], *, scene_reset_confirmed: bool) -> dict:
        """确认现场复原后创建新会话；严格预检失败时绝不运动。"""
        if self._state in {DebugSessionState.READY, DebugSessionState.RUNNING}:
            raise DebugSessionError("session_active", "已有颜色识别调试会话正在进行")
        if not scene_reset_confirmed:
            raise DebugSessionError("scene_reset_required", "请先确认物块和托盘已恢复到初始场景")
        normalized = self._validate_tasks(tasks)
        precheck = await self._run_precheck(normalized)
        if any(not item["ok"] for item in precheck):
            raise DebugSessionPrecheckError(precheck)

        self._ctx.world.reset()
        self._steps = [DebugStepRecord(task=task) for task in normalized]
        self._current_index = 0
        self._precheck = precheck
        self._error = None
        self._state = DebugSessionState.READY
        return self.snapshot()

    def build_next_task(self) -> ColorRecognitionDebugTask:
        """取得下一条可取消任务；真正执行仍由 AgentOrchestrator 跟踪。"""
        if self._state is not DebugSessionState.READY:
            raise DebugSessionError("session_not_ready", f"当前会话状态不可执行下一步: {self._state.value}")
        if self._current_index >= len(self._steps):
            raise DebugSessionError("no_pending_step", "会话没有待执行步骤")
        self._state = DebugSessionState.RUNNING
        record = self._steps[self._current_index]
        record.status = "running"
        return ColorRecognitionDebugTask(self._ctx, self, record.task, self._executor)

    def complete_step(self, result: AssemblyStepResult) -> None:
        record = self._steps[self._current_index]
        record.result = result
        if result.success:
            record.status = "completed"
            self._current_index += 1
            self._state = (
                DebugSessionState.COMPLETED if self._current_index == len(self._steps) else DebugSessionState.READY
            )
        else:
            record.status = "failed"
            record.error = result.failure.value if result.failure else "step_failed"
            self._error = record.error
            self._state = DebugSessionState.FAILED
        self._save_evidence()

    def fail_current(self, error: str) -> None:
        if self._current_index < len(self._steps):
            record = self._steps[self._current_index]
            record.status = "failed"
            record.error = error
        self._error = error
        self._state = DebugSessionState.FAILED
        self._save_evidence()

    def cancel(self) -> None:
        if self._current_index < len(self._steps):
            self._steps[self._current_index].status = "cancelled"
        self._state = DebugSessionState.CANCELLED
        self._error = "cancelled"
        self._save_evidence()

    def reset(self) -> None:
        """复位 ready 态（步间等待）会话：存证据后清空会话数据，等同删除会话（issue #131）。

        与 /task/abort 的中止路径（_handle_stop_locked → cancel()）分工不同：中止保留
        会话快照供复盘；复位把会话清回 INACTIVE 初始态，界面不再展示旧会话，可直接重新
        create——对应 issue #131"没法删除创建的那一个对话"的诉求。ready 态本来就有中止
        出口，本方法是不停止任务、不复位机器人的轻量专用出口。running 态须先中止任务
        （任务取消路径会调 cancel()），此处拒绝以免与在跑步骤竞争。
        """
        if self._state is not DebugSessionState.READY:
            raise DebugSessionError(
                "session_not_ready",
                f"当前会话状态不可复位: {self._state.value}（执行中请先中止会话）",
            )
        self.cancel()  # 先按中止语义存证据，证据文件保留完整步骤记录
        self._steps = []
        self._current_index = 0
        self._precheck = []
        self._error = None
        self._state = DebugSessionState.INACTIVE

    def snapshot(self) -> dict:
        return {
            "state": self._state.value,
            "current_step": self._current_index + 1 if self._current_index < len(self._steps) else None,
            "total": len(self._steps),
            "precheck": list(self._precheck),
            "steps": [self._record_dict(record) for record in self._steps],
            "world_state": {
                "placed": dict(self._ctx.world.placed),
                "placed_positions": [list(position) for position in self._ctx.world.placed_positions],
            },
            "error": self._error,
        }

    async def _run_precheck(self, tasks: list[AssemblyTask]) -> list[dict]:
        backend = self._ctx.vision.evidence_backend
        backend_ok = self._ctx.config.vision_backend == "opencv" and backend is not None
        items = [
            {
                "kind": "vision_backend",
                "ok": backend_ok,
                "value": self._ctx.config.vision_backend,
                "reason": None if backend_ok else "opencv_backend_required",
            }
        ]
        robot_ok, vision_ok = await asyncio.gather(
            self._probe(self._ctx.robot.probe),
            self._probe(self._ctx.vision.probe),
        )
        items.extend(
            [
                {
                    "kind": "robot",
                    "ok": robot_ok,
                    "reason": None if robot_ok else "robot_unavailable",
                },
                {
                    "kind": "vision",
                    "ok": vision_ok,
                    "reason": None if vision_ok else "vision_unavailable",
                },
            ]
        )
        items.extend(self._ctx.robot.waypoint_readiness(["source_area_obs", "target_area_obs"]))
        if backend is not None:
            required = {
                "source_area_obs": {to_en(task.block_color) for task in tasks},
                "target_area_obs": {to_en(task.target_color) for task in tasks},
            }
            items.extend(backend.runtime_readiness(required))
        return items

    @staticmethod
    async def _probe(probe) -> bool:
        try:
            return bool(await probe())
        except (ConnectionError, OSError, asyncio.TimeoutError):
            return False

    @staticmethod
    def _validate_tasks(tasks: list[AssemblyTask]) -> list[AssemblyTask]:
        if not 1 <= len(tasks) <= 6:
            raise DebugSessionError("invalid_step_count", "颜色识别调试步骤数必须为 1～6")
        normalized = [
            AssemblyTask(seq=index, block_color=to_zh(task.block_color), target_color=to_zh(task.target_color))
            for index, task in enumerate(tasks, start=1)
        ]
        invalid = [
            color
            for task in normalized
            for color in (task.block_color, task.target_color)
            if color not in VALID_COLORS_ZH
        ]
        if invalid:
            raise DebugSessionError("invalid_color", f"不支持的颜色: {', '.join(invalid)}")
        block_colors = [task.block_color for task in normalized]
        target_colors = [task.target_color for task in normalized]
        if len(set(block_colors)) != len(block_colors):
            raise DebugSessionError("duplicate_block_color", "方块颜色不可重复")
        if len(set(target_colors)) != len(target_colors):
            raise DebugSessionError("duplicate_target_color", "目标托盘颜色不可重复")
        return normalized

    def _save_evidence(self) -> None:
        self._ctx.evidence.save_report("color_recognition_debug", self.snapshot())

    @classmethod
    def _record_dict(cls, record: DebugStepRecord) -> dict:
        return {
            "seq": record.task.seq,
            "block_color": record.task.block_color,
            "target_color": record.task.target_color,
            "status": record.status,
            "result": cls._result_dict(record.result) if record.result else None,
            "error": record.error,
        }

    @classmethod
    def _result_dict(cls, result: AssemblyStepResult) -> dict:
        return {
            "success": result.success,
            "failure": result.failure.value if result.failure else None,
            "confirmation": result.confirmation.value if result.confirmation else None,
            "block_selection": cls._selection_dict(result.block_selection),
            "tray_selection": cls._selection_dict(result.tray_selection),
        }

    @classmethod
    def _selection_dict(cls, result: VisionSelectionResult | None) -> dict | None:
        if result is None:
            return None
        return {
            "selected": cls._object_dict(result.selected),
            "selection_reason": result.selection_reason,
            "image_filename": Path(result.image_path).name if result.image_path else None,
            "layer": result.layer,
            "purpose": result.purpose,  # 解算层所在用途文件夹（issue #159）
            "color_profile": result.color_profile,
            "candidates": [cls._candidate_dict(candidate) for candidate in result.candidates],
        }

    @classmethod
    def _candidate_dict(cls, candidate: SelectionCandidate) -> dict:
        return {
            "index": candidate.index,
            "object": cls._object_dict(candidate.obj),
            "pixel": candidate.pixel,
            "excluded": candidate.excluded,
            "selected": candidate.selected,
            "reason": candidate.reason,
            "distance_to_placed_m": candidate.distance_to_placed_m,
            "distance_to_hint_m": candidate.distance_to_hint_m,
        }

    @staticmethod
    def _object_dict(obj: VisionObject | None) -> dict | None:
        if obj is None:
            return None
        return {
            "x": obj.x,
            "y": obj.y,
            "z": obj.z,
            "angle": obj.angle,
            "color": getattr(obj, "color", None),
        }


class ColorRecognitionDebugTask(BaseTask):
    """会话中的单条实验任务；不扩展到正式任务模型。"""

    name = "color_recognition_debug"

    def __init__(
        self,
        ctx: AgentContext,
        session: ColorRecognitionDebugSession,
        task: AssemblyTask,
        executor: AssemblyStepExecutor,
    ):
        super().__init__(ctx)
        self._session = session
        self._task = task
        self._executor = executor

    async def start(self) -> bool:
        try:
            result = await self._executor.execute(self._task)
        except asyncio.CancelledError:
            self._session.cancel()
            raise  # 不再转 TaskCancelledError；_run_task 统一 catch CancelledError
        except Exception as exc:  # noqa: BLE001 - 调试会话必须保存现场错误并立即停止
            self._session.fail_current(str(exc))
            return False
        self._session.complete_step(result)
        return result.success


__all__ = [
    "ColorRecognitionDebugSession",
    "ColorRecognitionDebugTask",
    "DebugSessionError",
    "DebugSessionPrecheckError",
    "DebugSessionState",
]
