"""板位姿跟随协调层(issue #273/#311,ADR 0011)。

裁决与提交已收编进任务二工作区 aggregate(agent/workspace.py):三信号触发判定、
全板观测估计 M、选中槽身份交叉验证、「补偿持久化成功后才发布先验」的提交顺序,
全部归 aggregate 统一拥有。本对象只剩观测 I/O 编排(亮灯/取位姿/一帧六色全检)
与裁决结果的托盘对象映射;AssemblyStepExecutor 经唯一公开入口 resolve 消费
「继续/中止 + 目标托盘」裁决,不再驱动两阶段 interface。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from embodied_agent.agent.workspace import BoardFollowAction, WorkspaceObject
from embodied_agent.calibration.board_pose import BoardTransform, SlotObservation
from embodied_agent.calibration.homography_catalog import PURPOSE_TRAY_BLOCK_TOP
from embodied_agent.vision.colors import ZH_TO_EN, to_en
from embodied_agent.vision.models import TrayObject
from embodied_agent.vision.task_image import TaskImageStage, image_stage_scope

if TYPE_CHECKING:
    from embodied_agent.agent.context import AgentContext
    from embodied_agent.vision.service import VisionSelectionResult

_TARGET_WAYPOINT = "target_area_obs"


@dataclass(frozen=True)
class BoardFollowOutcome:
    """一次局中跟随裁决的结果(调用方面)。tray 为裁决后目标(FOLLOW 时必有)。"""

    action: BoardFollowAction
    tray: TrayObject | None = None
    transform: BoardTransform | None = None
    reason: str = ""


class BoardPoseFollower:
    """全板观测 I/O 编排;唯一公开入口是 resolve。"""

    def __init__(self, ctx: AgentContext):
        self._ctx = ctx

    async def resolve(
        self, target_color: str, tray: TrayObject, selection: VisionSelectionResult
    ) -> BoardFollowOutcome | None:
        """单口裁决:无触发信号返回 None(零观测开销);触发则全板观测后交 aggregate 裁决。"""
        ctx = self._ctx
        available = [candidate for candidate in selection.candidates if not candidate.excluded]
        trigger = ctx.workspace.follow_trigger(
            target_color, ctx.vision.base_position(tray), tray.angle, available_count=len(available)
        )
        if trigger is None:
            return None
        observed = await self._observe_board()
        pool = [candidate.obj for candidate in available] or [tray]
        adjudication = await ctx.workspace.follow_board(
            target_color=target_color,
            candidates=[ctx.vision.base_position(obj) for obj in pool],
            observed=observed,
            trigger=trigger,
        )
        if adjudication.action is BoardFollowAction.ABORT:
            return BoardFollowOutcome(
                action=BoardFollowAction.ABORT, reason=adjudication.reason, transform=adjudication.transform
            )
        selected = min(pool, key=lambda obj: math.dist(ctx.vision.base_position(obj), adjudication.selected_xy))
        return BoardFollowOutcome(action=BoardFollowAction.FOLLOW, tray=selected, transform=adjudication.transform)

    # ─── 内部 ───

    async def _observe_board(self) -> dict[str, SlotObservation]:
        """全板观测:目标观察位一帧六色全检,每色取离既有先验最近的候选(先验缺失取首个)。

        已确认放置的块以**仅中心**进观测(ADR 0013):块随板平动粘连但可能不随板转动,
        块角度不可用;槽被块遮挡缺测时块中心顶替该槽的观测点,放到第 5 块仍有 6 点可用。
        槽观测优先(带框角),块观测的 frame_angle 恒为 None(不进框角交叉验证)。
        """
        ctx = self._ctx
        await ctx.robot.light(True)
        try:
            pose = await ctx.robot.get_pose()
            with image_stage_scope(ctx.vision, TaskImageStage("board_observation")):
                found = await ctx.vision.detect_trays_multi(list(ZH_TO_EN), pose, waypoint=_TARGET_WAYPOINT)
                placed = ctx.workspace.placed_blocks()
                blocks = (
                    await ctx.vision.detect_blocks_multi(
                        [block_color for block_color, _tray_color in placed],
                        pose,
                        waypoint=_TARGET_WAYPOINT,
                        purpose=PURPOSE_TRAY_BLOCK_TOP,
                    )
                    if placed
                    else {}
                )
        finally:
            await ctx.robot.light(False)
        observed: dict[str, SlotObservation] = {}
        for color in ZH_TO_EN:
            objects = found.get(color) or []
            if not objects:
                continue
            priors = ctx.workspace.prior_positions(WorkspaceObject.tray(color))
            if priors:
                hint = priors[0]
                chosen = min(objects, key=lambda obj: math.hypot(obj.x - hint[0], obj.y - hint[1]))
            else:
                chosen = objects[0]
            observed[f"T_{to_en(color)}"] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=chosen.angle)
        for block_color, tray_color in placed:
            key = f"T_{to_en(tray_color)}"
            if key in observed:
                continue  # 槽观测优先(带框角)
            objects = blocks.get(block_color) or []
            if not objects:
                continue
            priors = ctx.workspace.prior_positions(WorkspaceObject.tray(tray_color))
            if priors:
                hint = priors[0]
                chosen = min(objects, key=lambda obj: math.hypot(obj.x - hint[0], obj.y - hint[1]))
            else:
                chosen = objects[0]
            observed[key] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=None)
        return observed


__all__ = ["BoardFollowOutcome", "BoardPoseFollower"]
