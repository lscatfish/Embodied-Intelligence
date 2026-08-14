"""板位姿跟随协调层(issue #273/#311/#341,ADR 0011/0014)。

裁决与提交已收编进任务二工作区 aggregate(agent/workspace.py):三信号触发判定、
全板观测估计 M、选中槽身份交叉验证、「补偿持久化成功后才发布先验」的提交顺序,
全部归 aggregate 统一拥有;观测 I/O 编排已单点化到 calibration/board_observation.py
(issue #388),本对象只剩观测调用的差异面注入与裁决结果的托盘对象映射;
AssemblyStepExecutor 经 resolve 消费「继续/中止 + 目标托盘」裁决,不再驱动两阶段
interface。视觉搜索(issue #341)经 observe_board_at 按站位复用同一观测编排、经
resolve_recovery 在搜索后直接裁决(搜索本身就是触发)。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from embodied_agent.agent.tasks.assembly_position_prior import (
    DEFAULT_TRAY_MAPPING_STATION,
    MappingStation,
)
from embodied_agent.agent.workspace import BoardFollowAction, WorkspaceObject
from embodied_agent.calibration.board_observation import BoardObservation, observe_board
from embodied_agent.calibration.board_pose import BoardTransform, SlotObservation
from embodied_agent.vision.colors import ZH_TO_EN, to_zh
from embodied_agent.vision.models import TrayObject
from embodied_agent.vision.task_image import TaskImageStage, image_stage_scope

if TYPE_CHECKING:
    from embodied_agent.agent.context import AgentContext
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.vision.service import VisionSelectionResult

# 主观察位站位(resolve 的默认观测站位;与建图主站位同一定义,单一事实来源)
_DEFAULT_TARGET_STATION = DEFAULT_TRAY_MAPPING_STATION


@dataclass(frozen=True)
class BoardFollowOutcome:
    """一次局中跟随裁决的结果(调用方面)。tray 为裁决后目标(FOLLOW 时必有)。"""

    action: BoardFollowAction
    tray: TrayObject | None = None
    transform: BoardTransform | None = None
    reason: str = ""


class BoardPoseFollower:
    """全板观测 I/O 编排(observe_board_at)+ 裁决入口(resolve / resolve_recovery)。"""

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
        observed = await self.observe_board_at(_DEFAULT_TARGET_STATION)
        pool = [candidate.obj for candidate in available] or [tray]
        adjudication = await ctx.workspace.follow_board(
            target_color=target_color,
            candidates=[ctx.vision.base_position(obj) for obj in pool],
            observed=observed.pool,
            trigger=trigger,
        )
        if adjudication.action is BoardFollowAction.ABORT:
            return BoardFollowOutcome(
                action=BoardFollowAction.ABORT, reason=adjudication.reason, transform=adjudication.transform
            )
        selected = min(pool, key=lambda obj: math.dist(ctx.vision.base_position(obj), adjudication.selected_xy))
        return BoardFollowOutcome(action=BoardFollowAction.FOLLOW, tray=selected, transform=adjudication.transform)

    async def resolve_recovery(
        self, target_color: str, tray: TrayObject, observed: dict[str, SlotObservation]
    ) -> BoardFollowOutcome:
        """视觉搜索后的裁决(issue #341,ADR 0014):搜索本身就是触发,跳过三信号判定,
        搜索拼出的 constellation 直接交单口裁决;选中槽身份交叉验证照常(候选必须落在
        板几何上,防搜索帧混入的假槽)。FOLLOW 即返回搜索找到的托盘对象本身。"""
        ctx = self._ctx
        adjudication = await ctx.workspace.follow_board(
            target_color=target_color,
            candidates=[ctx.vision.base_position(tray)],
            observed=observed,
            trigger="search_recovery",
        )
        if adjudication.action is BoardFollowAction.ABORT:
            return BoardFollowOutcome(
                action=BoardFollowAction.ABORT, reason=adjudication.reason, transform=adjudication.transform
            )
        return BoardFollowOutcome(action=BoardFollowAction.FOLLOW, tray=tray, transform=adjudication.transform)

    # ─── 观测 I/O ───

    async def observe_board_at(self, station: MappingStation) -> BoardObservation:
        """指定站位一帧六色全检,每色取离既有先验最近的候选(先验缺失取首个)。

        编排本体在 calibration/board_observation.py(issue #388 单点化);任务侧差异面
        在此注入:固定全六色检测、waypoint 取站位标定属主、先验查询走工作区建图先验、
        已确认放置块仅中心进观测(ADR 0013)、证据 stage 包装(board_observation)。
        检测类别由站位写死(块/槽两套判据分离)。
        """
        ctx = self._ctx
        return await observe_board(
            robot=ctx.robot,
            vision=ctx.vision,
            colors=list(ZH_TO_EN),
            waypoint=station.calibration_owner,
            slot_prior=lambda slot_key: _mapped_prior(ctx.workspace, slot_key),
            placed=list(ctx.workspace.placed_blocks()),
            evidence_scope=image_stage_scope(ctx.vision, TaskImageStage("board_observation")),
        )


def _mapped_prior(workspace: AssemblyWorkspace, slot_key: str) -> tuple[float, float] | None:
    """槽键("T_<EN>")→ 建图先验 (x, y);先验缺失返回 None(观测方取首个候选)。"""
    priors = workspace.prior_positions(WorkspaceObject.tray(to_zh(slot_key.removeprefix("T_"))))
    return priors[0] if priors else None


__all__ = ["BoardFollowOutcome", "BoardObservation", "BoardPoseFollower"]
