"""任务二单步装配业务。

正式任务与实验性颜色识别调试都通过此深模块执行一次“定位托盘 → 定位方块 →
抓取放置 → 确认并更新世界状态”，调用方只负责会话、播报和失败策略。

拍摄路径换序（issue #188）：复测后臂停在 target 侧，旧序“先物块后托盘”让下一步
长途回 source 拍照、再去 target 拍照、再回 source 抓——每步多一次 target↔source 往返。
新序“先托盘后物块”：原地拍托盘（已在观察位则跳过 goto）→ 去物块区拍块 → 原地抓取 →
放置 → 复测。失败顺序随之变化：TRAY_NOT_FOUND 先于 BLOCK_NOT_FOUND。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.workspace import BoardFollowAction, WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.colors import to_en, to_zh
from embodied_agent.vision.service import VisionSelectionResult
from embodied_agent.vision.task_image import TaskImageStage, image_stage_scope

# 观察位跳过阈值（米）：当前位姿与目标点位距离小于它则已在观察位，跳过 goto
# （与建图站位去重 _STATION_DEDUP_M 同口径）
_OBS_SKIP_TOLERANCE_M = 0.02


class PlacementConfirmation(Enum):
    """单条装配的放置确认结果。"""

    CONFIRMED = "confirmed"
    FAILED = "failed"
    INDETERMINATE = "indeterminate"


class AssemblyStepFailure(Enum):
    """可预期的单步失败，策略由上层任务决定。"""

    TRAY_OCCUPIED = "tray_occupied"
    BLOCK_NOT_FOUND = "block_not_found"
    TRAY_NOT_FOUND = "tray_not_found"
    PLACEMENT_FAILED = "placement_failed"
    # 板位姿跟随裁决中止（issue #273）：误识别现形 / 位姿不可重建，不放置不毒化
    TRAY_POSE_UNCERTAIN = "tray_pose_uncertain"


@dataclass
class AssemblyStepResult:
    """一次真实装配步骤的完整业务结果。"""

    task: AssemblyTask
    success: bool
    block_selection: VisionSelectionResult | None = None
    tray_selection: VisionSelectionResult | None = None
    confirmation: PlacementConfirmation | None = None
    failure: AssemblyStepFailure | None = None
    # 板位姿跟随中止原因（issue #273/#311）：misidentification / unreconstructable / no_prior / persist_failed
    abort_reason: str | None = None


class AssemblyStepExecutor:
    """复用正式服务对象完成一条装配指令。"""

    def __init__(self, ctx: AgentContext):
        self._ctx = ctx

    async def execute(self, task: AssemblyTask, *, motion) -> AssemblyStepResult:
        """执行一条装配指令；不决定播报、继续还是终止。"""
        ctx = self._ctx
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        ctx.log("agent", "pick_place", f"第{task.seq}步: {block_color}→{target_color}")

        if ctx.workspace.is_tray_occupied(target_color):
            return AssemblyStepResult(task=task, success=False, failure=AssemblyStepFailure.TRAY_OCCUPIED)

        # 先托盘后物块（issue #188）：上一步复测后臂在 target 侧，原地拍托盘
        await self._goto_obs("target_area_obs", motion.move_to_target_observation)
        tray_selection = await self._locate_tray(target_color)
        ctx.check_cancel()
        tray = tray_selection.selected
        if tray is None:
            return AssemblyStepResult(
                task=task,
                success=False,
                tray_selection=tray_selection,
                failure=AssemblyStepFailure.TRAY_NOT_FOUND,
            )
        # 板位姿跟随（issue #273/#311，ADR 0011）：单口裁决——提交定位结果，
        # 消费「继续/中止 + 目标托盘」，不再驱动两阶段 interface
        follower = ctx.board_follow
        if follower is not None:
            outcome = await follower.resolve(target_color, tray, tray_selection)
            if outcome is not None:
                if outcome.action is BoardFollowAction.ABORT:
                    return AssemblyStepResult(
                        task=task,
                        success=False,
                        tray_selection=tray_selection,
                        failure=AssemblyStepFailure.TRAY_POSE_UNCERTAIN,
                        abort_reason=outcome.reason,
                    )
                tray = outcome.tray

        await self._goto_obs("source_area_obs", motion.move_to_source_observation)
        block_selection = await self._locate_block(block_color)
        ctx.check_cancel()
        block = block_selection.selected
        if block is None:
            return AssemblyStepResult(
                task=task,
                success=False,
                block_selection=block_selection,
                tray_selection=tray_selection,
                failure=AssemblyStepFailure.BLOCK_NOT_FOUND,
            )

        await motion.pick_block(block.to_pick_target())
        ctx.check_cancel()
        # tray_key 路由自动补偿层 B（issue #265）；缺省行为与无补偿时完全一致
        await motion.place_block(tray.to_place_target(), tray_key=f"T_{to_en(target_color)}")
        ctx.check_cancel()

        if block_color == target_color:
            confirmation = PlacementConfirmation.INDETERMINATE
        else:
            await self._goto_obs("target_area_obs", motion.reobserve_target)
            pose = await ctx.robot.get_pose()
            # 复检升级（issue #273）：验证块落预期槽位；旧「托盘消失即成功」在残留/
            # 遮挡场景静默误判成功（2026-08-07 实锤）
            with image_stage_scope(
                ctx.vision, TaskImageStage("placement_check", block_color=block_color, tray_color=target_color)
            ):
                placed_ok = await ctx.vision.confirm_placed(
                    target_color,
                    pose,
                    waypoint="target_area_obs",
                    block_color=block_color,
                    expected_xy=ctx.vision.base_position(tray),
                    exclude_near=list(ctx.workspace.placed_exclusions()),
                )
            confirmation = PlacementConfirmation.CONFIRMED if placed_ok else PlacementConfirmation.FAILED

        # 复检 FAILED：只记占用保护（不重复触碰目标位），不记位置——放置位置未知，
        # 写入排除集即毒化「就近已放置排除」（issue #273 修复失败也毒化）
        ctx.workspace.record_placement(
            block_color,
            target_color,
            ctx.vision.base_position(tray),
            confirmed=confirmation is not PlacementConfirmation.FAILED,
        )
        return AssemblyStepResult(
            task=task,
            success=confirmation is not PlacementConfirmation.FAILED,
            block_selection=block_selection,
            tray_selection=tray_selection,
            confirmation=confirmation,
            failure=AssemblyStepFailure.PLACEMENT_FAILED if confirmation is PlacementConfirmation.FAILED else None,
        )

    async def _locate_block(self, color: str) -> VisionSelectionResult:
        ctx = self._ctx
        await ctx.robot.light(True)
        try:
            pose = await ctx.robot.get_pose()
            with image_stage_scope(ctx.vision, TaskImageStage("block_locate", color=color)):
                return await ctx.vision.find_block_detailed(
                    color,
                    pose,
                    waypoint="source_area_obs",
                    hint_xy=self._prior_hint(WorkspaceObject.block(color)),
                    exclude_near=list(ctx.workspace.placed_exclusions()),
                )
        finally:
            await ctx.robot.light(False)

    async def _locate_tray(self, color: str) -> VisionSelectionResult:
        ctx = self._ctx
        await ctx.robot.light(True)
        try:
            pose = await ctx.robot.get_pose()
            with image_stage_scope(ctx.vision, TaskImageStage("tray_locate", color=color)):
                return await ctx.vision.find_tray_detailed(
                    color,
                    pose,
                    waypoint="target_area_obs",
                    hint_xy=self._prior_hint(WorkspaceObject.tray(color)),
                    exclude_near=list(ctx.workspace.placed_exclusions()),
                )
        finally:
            await ctx.robot.light(False)

    def _prior_hint(self, obj: WorkspaceObject) -> tuple[float, float] | None:
        """建图先验作消歧 hint(清单形状,现行实现恰为 0 或 1 个)。"""
        priors = self._ctx.workspace.prior_positions(obj)
        return priors[0] if priors else None

    async def _goto_obs(self, waypoint: str, move) -> None:
        """移动到观察位；当前已在该点位（位置容差内）则跳过运动（issue #188）。

        保持正式任务既有兼容语义；严格调试流程会在运动前预检点位。
        """
        target = self._ctx.robot.waypoint_pose(waypoint)
        if target is not None:
            pose = await self._ctx.robot.get_pose()
            if math.dist((pose.x, pose.y, pose.z), (target.x, target.y, target.z)) < _OBS_SKIP_TOLERANCE_M:
                self._ctx.log("robot", "obs_skip", f"已在观察位 {waypoint}，跳过 goto")
                return
        await move()
