# SPDX-License-Identifier: Apache-2.0
"""任务二：智能装配。"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from embodied_agent.agent.context import CancellationGuard, TaskCancelledError
from embodied_agent.agent.height.models import HeightSourceMode
from embodied_agent.agent.observation.models import RegionStatus
from embodied_agent.agent.tasks.assembly.entity import (
    EntityResolveFailure,
    ResolvedTaskEntities,
    confirmed_support_instance,
    resolve_task_entities,
)
from embodied_agent.agent.tasks.assembly.step import (
    AssemblyStepExecutor,
    PlacementConfirmation,
)
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind
from embodied_agent.agent.workspace import BoardAlignResult, StepRecoveryRecord, StepStats
from embodied_agent.ai.models import AssemblyResult, AssemblyTask, UnresolvedAssemblyStep
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import to_zh

if TYPE_CHECKING:
    from embodied_agent.agent.context import AgentContext
    from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
    from embodied_agent.agent.height.service import BlockHeightService
    from embodied_agent.agent.observation.explorer import ObservationExplorer
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower

_CONFIRMATION_LOG_TEXT = {
    PlacementConfirmation.CONFIRMED: "复测通过",
    PlacementConfirmation.INDETERMINATE: "不可视觉判定",
    PlacementConfirmation.ANOMALOUS: "复检异常(步仍成功)",
}


def _recovery_dict(record: StepRecoveryRecord | None) -> dict | None:
    """恢复结果报告投影（#1400）：kind+cause 必投影，其余字段完整透出。"""
    if record is None:
        return None
    return {
        "kind": record.kind.value,
        "instance_id": record.instance_id,
        "xy_m": list(record.xy_m) if record.xy_m is not None else None,
        "z_m": record.z_m,
        "failure_code": record.failure_code,
        "cause": record.cause,
        "evidence_ids": list(record.evidence_ids),
        "snapshot_revision": record.snapshot_revision,
    }


@dataclass
class StepExecutionRecord:
    """单条装配步骤的执行记录（runner 拥有，供报告/证据）。

    status：completed = 步骤完成；skipped = 运行时跳过（依赖阻断/实体解析失败/
    executor 失败）；unresolved = 解析层未决步骤（未进入执行）。resolution 为
    工作区派生的实体解析结果（源解析由 step 观测权威完成，source_instance_id
    取执行实际实例）。#1400 新增报告投影：step_failure_count/failure_stages 取
    workspace 失败统计聚合（单一事实源，只读投影不自存）；recovery 为携带失败
    恢复结果（kind+cause）；prerequisite_unavailable 为依赖步骤失败后叠放步骤
    的显式阻断标记；evidence_ids 为失败/恢复证据 ID（保序去重）。
    """

    seq: int
    raw_seq: int | str | None
    block_color: str
    target_kind: str
    target_color: str
    status: Literal["completed", "skipped", "unresolved"]
    failure_reason: str | None = None
    abort_reason: str | None = None
    dependency: Mapping[str, object] | None = None
    resolution: ResolvedTaskEntities | None = None
    source_instance_id: str | None = None
    # #1400：失败统计/恢复状态/依赖显式标记/证据 ID（报告投影）
    step_failure_count: int = 0
    failure_stages: tuple[str, ...] = ()
    recovery: dict | None = None
    prerequisite_unavailable: bool = False
    evidence_ids: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        """报告投影（原始/规范步骤、依赖、实例解析、每步状态、失败统计与恢复）。"""
        return {
            "seq": self.seq,
            "raw_seq": self.raw_seq,
            "block_color": self.block_color,
            "target_kind": self.target_kind,
            "target_color": self.target_color,
            "status": self.status,
            "failure_reason": self.failure_reason,
            "abort_reason": self.abort_reason,
            "dependency": dict(self.dependency) if self.dependency else None,
            "source_ref": (
                self.resolution.source.as_dict() if self.resolution is not None and self.resolution.source else None
            ),
            "target_ref": (
                self.resolution.target.as_dict() if self.resolution is not None and self.resolution.target else None
            ),
            "source_instance_id": self.source_instance_id,
            "step_failure_count": self.step_failure_count,
            "failure_stages": list(self.failure_stages),
            "recovery": self.recovery,
            "prerequisite_unavailable": self.prerequisite_unavailable,
            "evidence_ids": list(self.evidence_ids),
        }


def _build_execution_report(
    *,
    result: AssemblyResult,
    step_results: Sequence[StepExecutionRecord],
    status: str,
) -> dict:
    """任务执行报告纯函数（#1338 §5 报告构造/§9.5，不 I/O）。

    报告包含原始响应（raw_response）、规范步骤（tasks，逐步状态/依赖/实例解析）、
    unresolved 步骤、解析状态与三态执行结果、card/executable/unresolved 分项
    计数与 issues。高度模式/来源 revision（height_records）由调用方在返回结果上
    补充——来源 revision 即各实例高度记录的 measurement_revision（#1340 W6）。
    """
    return {
        "status": status,
        "parse_success": result.success,
        "parse_error": result.error,
        "rule_profile": result.rule_profile,
        "card_total": result.card_total,
        "executable_total": result.executable_total,
        "unresolved_total": result.unresolved_total,
        "raw_response": result.raw,
        "issues": list(result.issues),
        "tasks": [record.as_dict() for record in step_results],
        "unresolved_steps": [
            {
                "array_index": step.array_index,
                "raw": dict(step.raw) if isinstance(step.raw, Mapping) else step.raw,
                "reason": step.reason,
                "raw_seq": step.raw_seq,
            }
            for step in result.unresolved_steps
        ],
    }


class AssemblyTaskRunner(BaseTask):
    """任务卡2：拍照解析指令 → 复述 → 区域探索建基线 → 开局高度建档 → 逐条抓取放置。

    协调者保留核心 AgentContext；单步执行/区域探索/高度建档深模块经构造期窄依赖
    装配（issue #429）：explorer（观察域探索唯一 I/O 编排，必传——bootstrap 与
    单步采帧共用同一会话）；board_follow 为显式可选接线（registry 工厂生产
    恒接线；None = 未接线旧行为边界，触发时由 executor 显式报错）；heights /
    height_builder 为高度域必传接线（issue #1340 §7：本局高度会话唯一状态
    拥有者与开局建档/按需补测编排者——Builder 的多目运动端口经
    ``TaskMotionMultiviewAdapter`` 在本 runner 侧适配注入，窄依赖不做全局单例）。

    三态收口（#1338 §九）：所有步骤完成 = COMPLETED（start 返回 True）；至少
    完成一个但有跳过 = COMPLETED_WITH_SKIPS（流程正常收口但返回 False）；顶层
    解析失败/托盘基线失败/零完成 = FAILED（返回 False）。单步失败不中止独立步骤，
    按依赖规则继续。
    """

    name = "task2"

    def __init__(
        self,
        ctx: AgentContext,
        cancel: CancellationGuard,
        *,
        explorer: ObservationExplorer,
        board_follow: BoardPoseFollower | None = None,
        heights: BlockHeightService,
        height_builder: BlockHeightCatalogBuilder,
    ):
        super().__init__(ctx)
        self._cancel = cancel
        self._explorer = explorer
        self._board_follow = board_follow
        self._heights = heights
        self._height_builder = height_builder
        # 报告用高度终态记录（end_session 前缓存；直调 execute_one 的测试路径不消费）
        self._final_height_records: tuple = ()
        self._final_manual_consumptions: tuple = ()
        self._final_manual_profile_revision: int | None = None
        self._final_height_mode: str | None = None
        # 补测/重建计数（#1374，报告高度档案）：end_session 前缓存的终态快照投影。
        # 模式变更证据（#1369）直接消费 final_snapshot.source_changes，不另存副本。
        self._final_remeasure_counts: tuple = ()
        # 本局逐步执行记录（execute_one 填充，start() 收口报告消费）
        self._step_records: list[StepExecutionRecord] = []
        self._step_executor = AssemblyStepExecutor(
            robot=ctx.robot,
            vision=ctx.vision,
            workspace=ctx.workspace,
            log=ctx.log,
            cancel=cancel,
            config=ctx.config,
            sites=ctx.sites,
            explorer=explorer,
            follower=board_follow,
            heights=heights,
            height_builder=height_builder,
        )

    async def start(self) -> bool:
        ctx = self.ctx
        motion = self._bind_motion(await ctx.motion.start_task2())
        started = time.monotonic()
        self._cancel.checkpoint()
        ctx.workspace.reset_game()  # 新一局：清空工作区（已放置/占用/建图先验）
        session_id = uuid4().hex  # 一局一个探索会话（bootstrap/建档与单步采帧共享）
        self._step_records = []

        # 1. 拍任务卡2 + 大模型解析装配指令
        await motion.move_to_task_card_observation()
        with image_stage_scope(ctx.vision, TaskImageStage("task_card")):
            image_path = await ctx.vision.capture_task_card()
        self._cancel.checkpoint()

        if not image_path:
            ctx.log("agent", "task2_capture_fail", "任务卡拍照失败")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            return False
        ctx.evidence.save_card_image("taskcard2", image_path)

        result = await ctx.ai.parse_assembly(image_path)
        ctx.evidence.save_ai_raw("assembly", ctx.ai.model_name, result.raw)
        self._cancel.checkpoint()

        if not result.success:
            ctx.log("agent", "task2_ai_fail", f"指令解析失败: {result.error}")
            await ctx.announcer.announce_file_and_wait(ctx.asset("card_failed.wav"))
            self._save_failed_report(result, started=started)
            return False
        ctx.evidence.save_assembly(result.tasks, ctx.ai.model_name, result.raw, result=result)

        # 2. 开场总起句（issue #340）：任务书"复述指令内容"由总起句 + 各步步首分句
        # 合计满足。card_total 含 unresolved（#1338 §四.5/§五.2），不再用
        # len(result.tasks) 冒充任务卡总数。announce 入队即返，播报与探索/装配
        # 运动并行（播报串行收敛为 Announcer 内部机制，业务侧无需任何等待）
        recap = TaskActivity(kind=TaskActivityKind.RECAP, total=result.card_total)
        ctx.log("agent", "recap", recap.announcement_text())
        self._emit_activity(recap)

        # 3. bootstrap（#1333 W3b v2 → #1339 W2：多观察点六槽完整 bootstrap）：
        # 静态档案 store 未接线显式报错（组合根纪律，生产恒接线）；探索未确认 =
        # 安全失败：不回退旧 waypoint、不猜区域、不执行抓放；确认后经提交包 +
        # 档案校验原子写入基线（record_tray_baseline）
        if ctx.tray_profiles is None:
            raise RuntimeError("板构型档案 store 未接线（组合根必须注入 TrayProfileStore）")
        snapshot = await self._explorer.bootstrap_tray(
            session_id=session_id,
            stage="assembly_bootstrap",
            motion=motion,
        )
        self._cancel.checkpoint()
        binding = snapshot.binding_for("tray_area")
        if binding is None or binding.status is not RegionStatus.CONFIRMED:
            reason = binding.reason if binding is not None else "无区域绑定"
            ctx.log("agent", "bootstrap_failed", f"托盘区探索未确认：{reason}")
            self._emit_activity(TaskActivity(kind=TaskActivityKind.AREA_EXPLORATION_FAILED, reason=reason))
            self._save_failed_report(result, started=started)
            return False
        profile = ctx.tray_profiles.load()
        submission = self._explorer.tray_baseline_submission(session_id)
        if submission is None or profile is None:
            # 防御（理论不可达：CONFIRMED 绑定必伴提交包与已读档案）
            reason = "基线提交包或静态档案缺失（bootstrap 确认态不一致）"
            ctx.log("agent", "bootstrap_failed", reason)
            self._emit_activity(TaskActivity(kind=TaskActivityKind.AREA_EXPLORATION_FAILED, reason=reason))
            self._save_failed_report(result, started=started)
            return False
        try:
            ctx.workspace.record_tray_baseline(submission, profile=profile)
        except ValueError as exc:
            # 基线校验失败（record_tray_baseline 显式契约）：与探索未确认同构安全失败
            # （W2 评审 Spec item7 P3 遗留）——只捕校验失败，其他异常照旧穿透不兜底
            ctx.log("agent", "bootstrap_failed", f"托盘基线提交校验失败：{exc}")
            self._emit_activity(
                TaskActivity(kind=TaskActivityKind.AREA_EXPLORATION_FAILED, reason=f"托盘基线提交校验失败：{exc}")
            )
            self._save_failed_report(result, started=started)
            return False

        # 板位姿锚点对齐（issue #273/#311）：板在开局前被重摆时，补偿经验先对齐
        # 再生产；纯比对计算（无运动无拍照），可与总起句播报并行；裁决归任务二
        # 工作区 aggregate
        board_alignment = await ctx.workspace.align_at_game_start()
        self._cancel.checkpoint()
        if board_alignment is BoardAlignResult.FAILED:
            # 锚点比对不可重建：补偿经验与当前板位姿关系不明
            self._emit_activity(TaskActivity(kind=TaskActivityKind.ALIGN_FAILED))

        # 4. 高度会话 + 开局建档（#1340 §7，固定在解析任务卡后、正式装配前）：
        # start_session 读取一次人工档案并冻结 revision；MULTIVIEW 模式逐实例
        # 开局建档。建档不完整不连坐整局——真正引用缺档实例的步骤在抓取前
        # 补测（ensure_instance），过不了高度来源闸的步骤明确失败跳过
        session = self._heights.start_session(session_id)
        try:
            if session.mode is HeightSourceMode.MULTIVIEW:
                await self._height_builder.build(session_id=session_id, motion=motion)
                self._cancel.checkpoint()

            # 5. 逐条执行装配
            # 总步数显示消费 card_total（#1338 §四.5）：含 unresolved 的任务卡
            # 全量步数；执行迭代只走可执行步骤，unresolved/依赖阻断/实体解析
            # 失败由 C2 收口（#1338 §5：unresolved 直接 STEP_SKIPPED 不调运动）
            total = result.card_total
            # 解析层未决步骤（#1338 §5.4）：与可执行步骤按任务卡数组位置交错
            # 处理——可执行步骤的 seq 即归一化数组位置，unresolved 以
            # array_index+1 归位；STEP_SKIPPED 就地发出（#1367 评审 P2：不再
            # 先行整批派发），事件顺序还原任务卡原始顺序、报告 tasks 按 seq
            # 升序
            entries: list[tuple[int, AssemblyTask | UnresolvedAssemblyStep]] = []
            entries.extend((unresolved.array_index + 1, unresolved) for unresolved in result.unresolved_steps)
            entries.extend((task.seq, task) for task in result.tasks)
            for _position, step in sorted(entries, key=lambda item: item[0]):
                self._cancel.checkpoint()
                if isinstance(step, UnresolvedAssemblyStep):
                    self._skip_unresolved_step(step, total=total)
                    continue
                # 轻量依赖索引（#1338 §5.3）：target_kind='block' 的步骤依赖已
                # 确认承载实例；承载随执行逐步确认，逐条按工作区当前固连状态
                # 查询（单一事实源，不另存副本）
                dependency = self._dependency_for(step)
                await self.execute_one(
                    step,
                    total,
                    motion=motion,
                    session_id=session_id,
                    dependency_state=dependency,
                )
        finally:
            # 终态记录先缓存再收口（end_session 后会话快照不可再查）；异常/取消
            # 时同样收口高度会话（不残留 active step 阻塞下一局）。
            # height_mode 取 end_session 时刻的最终模式（#1364 收口 #1362 P2 评审
            # 遗留）：局中语音切换过模式的会话，报告如实反映会话最终状态。
            # 先 end_session 再写证据（#1364 Spec-P2）：final_snapshot 是不可变值
            # 对象，会话收口后仍可序列化——证据写盘失败（如 OSError）不得跳过
            # 会话收口，否则残留会话令下一局 start_session 直接 RuntimeError。
            # 两份证据独立落盘（W4h 评审 SP-04）：save_height_catalog 抛错不得连带
            # 跳过 save_height_source_changes——各自 try/except 收集异常，每份失败
            # 各打一行日志，结束统一抛第一个（保序）；两个都失败时 raise 第一个
            # 并链式携带第二个（from save_errors[1]）；异常仍上抛不残留会话。
            final_snapshot = self._heights.snapshot(session_id=session_id)
            self._final_height_records = final_snapshot.records
            self._final_manual_consumptions = final_snapshot.manual_consumptions
            self._final_manual_profile_revision = final_snapshot.manual_profile_revision
            self._final_height_mode = final_snapshot.mode.value
            self._final_remeasure_counts = final_snapshot.remeasure_counts
            self._heights.end_session(session_id=session_id)
            save_errors: list[Exception] = []
            try:
                ctx.evidence.save_height_catalog(session_id=session_id, snapshot=final_snapshot)
            except Exception as exc:
                ctx.log("agent", "task2_height_catalog_fail", f"高度目录证据写盘失败: {exc}")
                save_errors.append(exc)
            # 模式变更证据始终落盘（#1369/#1340 §五.8）：空 changes 也落，证明本局
            # 无模式切换（final_snapshot 为 end_session 前缓存的不可变值对象）
            try:
                ctx.evidence.save_height_source_changes(session_id=session_id, changes=final_snapshot.source_changes)
            except Exception as exc:
                ctx.log("agent", "task2_height_source_changes_fail", f"高度来源变更证据写盘失败: {exc}")
                save_errors.append(exc)
            if save_errors:
                if len(save_errors) > 1:
                    raise save_errors[0] from save_errors[1]
                raise save_errors[0]

        # 6. 三态收口（#1338 §九）：报告记录解析状态、三态执行结果、card/
        # executable/unresolved 数量、逐步状态、依赖、跳过原因与来源 revision
        completed = sum(1 for record in self._step_records if record.status == "completed")
        executable = len(result.tasks)
        if completed == executable and not result.unresolved_steps:
            status: str = "completed"
        elif completed >= 1:
            status = "completed_with_skips"
        else:
            status = "failed"
        report = _build_execution_report(result=result, step_results=self._step_records, status=status)
        report.update(
            {
                "success": status == "completed",
                "duration_s": round(time.monotonic() - started, 2),
                "total": total,
                "done": completed,
                "skipped": len(self._step_records) - completed,
                "height_mode": self._final_height_mode,
                "manual_profile_revision": self._final_manual_profile_revision,
                "height_records": self._height_report_records(session_id),
            }
        )
        ctx.evidence.save_report("task2", report)
        if status == "completed":
            ctx.announcer.announce_file(ctx.asset("task_done.wav"))
            self._emit_activity(TaskActivity(kind=TaskActivityKind.TASK_COMPLETED, total=total))
        else:
            ctx.log(
                "agent",
                "task2_incomplete",
                f"任务三态收口 {status}（完成 {completed}/{total}，未发 task_done）",
            )
        await motion.return_home()
        return status == "completed"

    def _height_report_records(self, session_id: str) -> list[dict]:
        """任务报告的高度档案投影：每实例最终高度来源与 revision（#1340 W6）。

        视觉记录（MULTIVIEW）与人工消费（MANUAL）统一进同一列表——每条含
        source / source_revision；MULTIVIEW 记录另附 state / measurement_revision
        / invalidated_reason（人工记录无视觉状态语义，从简）。每实例另附
        remeasure_count / rebuild_count（#1374：从 end_session 前缓存的计数快照按
        instance_id 查，缺省 0；MANUAL 消费无视觉测量，两键恒 0）。
        数据取 end_session 前缓存的终态（会话结束后快照不可再查）。
        """
        counts = {entry.instance_id: entry for entry in self._final_remeasure_counts}

        def _counts_for(instance_id: str) -> tuple[int, int]:
            entry = counts.get(instance_id)
            if entry is None:
                return 0, 0
            return entry.remeasures, entry.rebuilds

        records = [
            {
                "instance_id": record.instance_id,
                "color": record.color,
                "height_m": record.height_m,
                "source": record.source,
                "state": record.state.value,
                "measurement_revision": record.measurement_revision,
                "source_revision": record.measurement_revision,
                "invalidated_reason": record.invalidated_reason,
                "remeasure_count": _counts_for(record.instance_id)[0],
                "rebuild_count": _counts_for(record.instance_id)[1],
            }
            for record in self._final_height_records
        ]
        records.extend(
            {
                "instance_id": consumption.instance_id,
                "color": consumption.color,
                "height_m": consumption.height_m,
                "source": "manual",
                "source_revision": consumption.source_revision,
                "remeasure_count": 0,
                "rebuild_count": 0,
            }
            for consumption in self._final_manual_consumptions
        )
        return records

    def _save_failed_report(self, result: AssemblyResult, *, started: float) -> None:
        """FAILED 收口落盘（#1338 §九.4/§九.5）：顶层解析失败 / 托盘基线失败
        等 early-return 路径也写三态报告（证据侧不缺 FAILED 证据）。

        高度会话此时尚未开启（开启发生在 bootstrap 之后），高度字段缺省留空；
        未执行任何步骤，done/skipped 恒为 0。
        """
        report = _build_execution_report(result=result, step_results=self._step_records, status="failed")
        report.update(
            {
                "success": False,
                "duration_s": round(time.monotonic() - started, 2),
                "total": result.card_total,
                "done": 0,
                "skipped": 0,
                "height_mode": None,
                "height_records": [],
            }
        )
        self.ctx.evidence.save_report("task2", report)

    # ─── 单条装配指令 ───

    async def execute_one(
        self,
        task: AssemblyTask,
        total: int,
        *,
        motion,
        session_id: str,
        dependency_state: Mapping[str, object] | None = None,
    ) -> bool:
        """执行一条装配指令（抓 block_color 放到 target_color）。返回是否成功。

        session_id 为本局探索会话（start() 生成，一局一个）；生产路径仅 start()
        内部调用，测试/运维直调传入任意会话 id（需先 bootstrap_tray 绑定同一会话）。

        运行时实体解析（#1338 W2）：按 ``task.target_kind`` 分派目标解析
        （禁止由位置/序号推断），工作区派生（不采帧）——目标槽占用/承载前置
        缺失直接结构化跳过、不调用运动；源方块唯一匹配由 step 执行时观测权威
        完成。dependency_state 为 start() 传入的轻量依赖索引条目（承载确认
        实例），随步骤记录进报告。

        步级高度快照（#1340 §五.4/§7）：步首 begin_step 冻结（先应用 pending 模式
        切换），执行中所有高度解析只消费该快照——运动中不切换；步尾 end_step
        由 try/finally 保证异常/取消时同样收口。
        """
        ctx = self.ctx
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        # 步首预告（issue #340）：触发点唯一、每步恰好一次；重拍/复检等内部机制
        # 不产生播报。入队即返，整步运动与播报并行；Announcer FIFO 保证
        # 上一条（含上一步失败句）播完才播本条，零重叠零重复
        self._emit_activity(
            TaskActivity(
                kind=TaskActivityKind.STEP_STARTED,
                step=task.seq,
                total=total,
                block_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
            )
        )
        # 运行时实体解析（工作区派生，不采帧）：目标占用/承载前置闸
        resolution = self._resolve_task_entities(task)
        if resolution.failure is not None:
            # 依赖阻断/资源不可用：不调用运动，直接跳过（#1338 §七.3：只阻断
            # 依赖它的步骤，无依赖的其他步骤继续）
            self._emit_activity(
                TaskActivity(
                    kind=TaskActivityKind.STEP_SKIPPED,
                    step=task.seq,
                    total=total,
                    block_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason=resolution.failure.value,
                )
            )
            self._record_step(
                task,
                status="skipped",
                failure=resolution.failure.value,
                dependency=dependency_state,
                resolution=resolution,
                # #1400：依赖步骤失败后的叠放步骤显式阻断标记（报告投影，替代仅
                # 从 failure_reason 字符串解析的隐式判定）
                prerequisite_unavailable=resolution.failure is EntityResolveFailure.PREREQUISITE_UNAVAILABLE,
                step_stats=self.ctx.workspace.step_stats(task.seq),
            )
            return False

        step_heights = self._heights.begin_step(session_id=session_id, step=task.seq)
        try:
            result = await self._step_executor.execute(
                task, motion=motion, session_id=session_id, height_snapshot=step_heights
            )
        finally:
            self._heights.end_step(session_id=session_id, step=task.seq)
        if result.failure is not None:
            # 可预期失败（issue #273 中止不放置不毒化）：事件带 reason/abort_reason
            # 细分，播报文案由事件渲染（逐字锁定）
            self._emit_activity(
                TaskActivity(
                    kind=TaskActivityKind.STEP_SKIPPED,
                    step=task.seq,
                    total=total,
                    block_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason=result.failure.value,
                    abort_reason=result.abort_reason.value if result.abort_reason is not None else None,
                )
            )
            self._record_step(
                task,
                status="skipped",
                failure=result.failure.value,
                abort_reason=result.abort_reason.value if result.abort_reason is not None else None,
                dependency=dependency_state,
                source_instance_id=result.block_selection.instance_id if result.block_selection is not None else None,
                resolution=resolution,
                step_stats=self.ctx.workspace.step_stats(task.seq),
            )
            return False

        # 复检异常（#1333 复检四档 3/4）：步仍成功，先播异常句再发完成事件
        if result.confirmation is PlacementConfirmation.ANOMALOUS:
            self._emit_activity(
                TaskActivity(
                    kind=TaskActivityKind.PLACEMENT_ANOMALOUS,
                    step=task.seq,
                    total=total,
                    block_color=block_color,
                    target_kind=task.target_kind,
                    target_color=target_color,
                    reason=result.anomaly_reason,
                )
            )
        # 成功：step_completed 事件收编旧 push_progress（robot.progress 已退役，issue #393）
        self._emit_activity(
            TaskActivity(
                kind=TaskActivityKind.STEP_COMPLETED,
                step=task.seq,
                total=total,
                block_color=block_color,
                target_kind=task.target_kind,
                target_color=target_color,
            )
        )
        ctx.log(
            "agent",
            "placed",
            f"{block_color}→{target_color} 完成（{_CONFIRMATION_LOG_TEXT[result.confirmation]}）",
        )
        self._record_step(
            task,
            status="completed",
            dependency=dependency_state,
            source_instance_id=result.block_selection.instance_id if result.block_selection is not None else None,
            resolution=resolution,
            # #1400：步内失败（如复拍一次后确认）也如实投影到完成的步骤记录
            step_stats=self.ctx.workspace.step_stats(task.seq),
        )
        return True

    # ─── 辅助 ───

    def _resolve_task_entities(self, task: AssemblyTask) -> ResolvedTaskEntities:
        """运行时目标实体解析（工作区派生，不采帧；#1338 W2）。"""
        return resolve_task_entities(task, workspace=self.ctx.workspace)

    def _dependency_for(self, task: AssemblyTask) -> Mapping[str, object] | None:
        """轻量依赖索引条目（#1338 §5.3）：block 步骤依赖已确认承载实例。

        承载随执行逐步确认，逐条按工作区当前固连状态查询（单一事实源）；
        tray 步骤无依赖。
        """
        if task.target_kind != "block":
            return None
        support_id = confirmed_support_instance(task.target_color, workspace=self.ctx.workspace)
        return {"support": task.target_color, "support_instance_id": support_id}

    def _skip_unresolved_step(self, unresolved: UnresolvedAssemblyStep, *, total: int) -> None:
        """解析层未决步骤：按原始序号直接 STEP_SKIPPED，不调用运动（#1338 §5.4/§八.6）。"""
        step_number = unresolved.raw_seq if unresolved.raw_seq is not None else unresolved.array_index + 1
        self._emit_activity(
            TaskActivity(
                kind=TaskActivityKind.STEP_SKIPPED,
                step=step_number,
                total=total,
                reason="unresolved_step",
            )
        )
        self._record_step(unresolved, status="unresolved")

    def _record_step(
        self,
        step: AssemblyTask | UnresolvedAssemblyStep,
        *,
        status: str,
        failure: str | None = None,
        abort_reason: str | None = None,
        dependency: Mapping[str, object] | None = None,
        source_instance_id: str | None = None,
        resolution: ResolvedTaskEntities | None = None,
        step_stats: StepStats | None = None,
        prerequisite_unavailable: bool = False,
    ) -> None:
        """记录一条执行记录（frozen 语义的组装口，不暴露可变列表内部）。

        ``resolution`` 由调用方（``execute_one`` 步首）传入执行时的工作区派生
        实体解析结果，本方法不再执行后重解析（#1367 评审 P1：执行完成后目标
        托盘已被本步占据，重解析会命中「槽已占用」导致报告实例解析字段系统性
        失真——报告须记录执行时的解析结果）。``step_stats``（#1400）为 workspace
        失败统计/恢复状态只读视图（报告投影唯一消费口，只读不自存）；
        ``prerequisite_unavailable`` 为依赖步骤失败后叠放步骤的显式阻断标记
        （#1400，见 ``execute_one`` 依赖阻断分支）。
        """
        if isinstance(step, UnresolvedAssemblyStep):
            seq = step.raw_seq if step.raw_seq is not None else step.array_index + 1
            record = StepExecutionRecord(
                seq=seq,
                raw_seq=step.raw_seq,
                block_color="",
                target_kind="",
                target_color="",
                status="unresolved",
                failure_reason=step.reason,
            )
        else:
            record = StepExecutionRecord(
                seq=step.seq,
                raw_seq=step.raw_seq,
                block_color=to_zh(step.block_color),
                target_kind=step.target_kind,
                target_color=to_zh(step.target_color),
                status=status,  # type: ignore[arg-type]
                failure_reason=failure,
                abort_reason=abort_reason,
                dependency=dependency,
                resolution=resolution,
                source_instance_id=source_instance_id,
            )
        if step_stats is not None:
            # #1400 报告投影：失败统计/恢复状态/证据 ID 只读投影（workspace 单一事实源）
            record.step_failure_count = step_stats.count
            record.failure_stages = step_stats.stages
            record.recovery = _recovery_dict(step_stats.recovery)
            evidence_pool = [evidence for failure in step_stats.failures for evidence in failure.evidence_ids]
            if step_stats.recovery is not None:
                evidence_pool.extend(step_stats.recovery.evidence_ids)
            record.evidence_ids = tuple(dict.fromkeys(evidence_pool))
        record.prerequisite_unavailable = prerequisite_unavailable
        self._step_records.append(record)

    def _emit_activity(self, activity: TaskActivity) -> None:
        """TaskActivity 单一发射口（issue #393）：播报文案由事件渲染（逐字锁定），
        同一事件推送 GUI 投影。播报 fire-and-forget（issue #340）：运动不等播报；
        Announcer FIFO 保证失败句先于下一步预告句播完，不串台不盖播。无播报文案
        的事件（step_completed / task_completed）只推送。"""
        text = activity.announcement_text()
        if text is not None:
            self.ctx.announcer.announce(text)
        if self.ctx.gui is not None:
            self.ctx.gui.push_activity(activity)


__all__ = ["AssemblyTaskRunner", "TaskCancelledError"]
