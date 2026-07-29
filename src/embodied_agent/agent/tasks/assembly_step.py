"""任务二单步装配业务。

正式任务与实验性颜色识别调试都通过此深模块执行一次“定位方块 → 定位托盘 →
抓取放置 → 确认并更新世界状态”，调用方只负责会话、播报和失败策略。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from embodied_agent.agent.context import AgentContext
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.colors import to_zh
from embodied_agent.vision.service import VisionSelectionResult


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


@dataclass
class AssemblyStepResult:
    """一次真实装配步骤的完整业务结果。"""

    task: AssemblyTask
    success: bool
    block_selection: VisionSelectionResult | None = None
    tray_selection: VisionSelectionResult | None = None
    confirmation: PlacementConfirmation | None = None
    failure: AssemblyStepFailure | None = None


class AssemblyStepExecutor:
    """复用正式服务对象完成一条装配指令。"""

    def __init__(self, ctx: AgentContext):
        self._ctx = ctx

    async def execute(self, task: AssemblyTask) -> AssemblyStepResult:
        """执行一条装配指令；不决定播报、继续还是终止。"""
        ctx = self._ctx
        block_color = to_zh(task.block_color)
        target_color = to_zh(task.target_color)
        ctx.log("agent", "pick_place", f"第{task.seq}步: {block_color}→{target_color}")

        if ctx.world.is_occupied(target_color):
            return AssemblyStepResult(task=task, success=False, failure=AssemblyStepFailure.TRAY_OCCUPIED)

        await self._goto_obs("source_area_obs")
        block_selection = await self._locate_block(block_color)
        ctx.check_cancel()
        block = block_selection.selected
        if block is None:
            return AssemblyStepResult(
                task=task,
                success=False,
                block_selection=block_selection,
                failure=AssemblyStepFailure.BLOCK_NOT_FOUND,
            )

        await self._goto_obs("target_area_obs")
        tray_selection = await self._locate_tray(target_color)
        ctx.check_cancel()
        tray = tray_selection.selected
        if tray is None:
            return AssemblyStepResult(
                task=task,
                success=False,
                block_selection=block_selection,
                tray_selection=tray_selection,
                failure=AssemblyStepFailure.TRAY_NOT_FOUND,
            )

        await ctx.robot.pick_at(block.to_pick_target())
        ctx.check_cancel()
        await ctx.robot.place_at(tray.to_place_target())
        ctx.check_cancel()

        if block_color == target_color:
            confirmation = PlacementConfirmation.INDETERMINATE
        else:
            await self._goto_obs("target_area_obs")
            pose = await ctx.robot.get_pose()
            placed_ok = await ctx.vision.confirm_placed(target_color, pose, waypoint="target_area_obs")
            confirmation = PlacementConfirmation.CONFIRMED if placed_ok else PlacementConfirmation.FAILED

        ctx.world.mark_placed(block, tray, ctx.vision.base_position(tray))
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
            return await ctx.vision.find_block_detailed(color, pose, waypoint="source_area_obs")
        finally:
            await ctx.robot.light(False)

    async def _locate_tray(self, color: str) -> VisionSelectionResult:
        ctx = self._ctx
        await ctx.robot.light(True)
        try:
            pose = await ctx.robot.get_pose()
            return await ctx.vision.find_tray_detailed(color, pose, waypoint="target_area_obs")
        finally:
            await ctx.robot.light(False)

    async def _goto_obs(self, waypoint: str) -> None:
        """保持正式任务既有兼容语义；严格调试流程会在运动前预检点位。"""
        try:
            await self._ctx.robot.goto_waypoint(waypoint)
        except KeyError:
            self._ctx.log("robot", "waypoint_missing", f"点位 {waypoint} 未示教，回退 go_home")
            await self._ctx.robot.go_home()
