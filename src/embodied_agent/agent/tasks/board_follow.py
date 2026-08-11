"""板位姿跟随协调层(issue #273/#311/#341,ADR 0011/0014)。

裁决与提交已收编进任务二工作区 aggregate(agent/workspace.py):三信号触发判定、
全板观测估计 M、选中槽身份交叉验证、「补偿持久化成功后才发布先验」的提交顺序,
全部归 aggregate 统一拥有。本对象只剩观测 I/O 编排(亮灯/取位姿/一帧六色全检)
与裁决结果的托盘对象映射;AssemblyStepExecutor 经 resolve 消费「继续/中止 + 目标
托盘」裁决,不再驱动两阶段 interface。视觉搜索(issue #341)经 observe_board_at
按站位复用同一观测编排、经 resolve_recovery 在搜索后直接裁决(搜索本身就是触发)。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from embodied_agent.agent.tasks.assembly_position_prior import MappingStation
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
# 主观察位站位(resolve 的默认观测站位;与建图主站位同一物理点位)
_DEFAULT_TARGET_STATION = MappingStation(_TARGET_WAYPOINT, _TARGET_WAYPOINT, "tray")


@dataclass(frozen=True)
class BoardObservation:
    """一次全板观测的产物:constellation 观测池 + 各槽选中原生托盘对象(带 capture_pose)。"""

    pool: dict[str, SlotObservation]
    trays: dict[str, TrayObject]  # 中文色 -> 选中托盘对象(仅槽观测,块顶替的不在内)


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

        已确认放置的块以**仅中心**进观测(ADR 0013):块随板平动粘连但可能不随板转动,
        块角度不可用;槽被块遮挡缺测时块中心顶替该槽的观测点,放到第 5 块仍有 6 点可用。
        槽观测优先(带框角),块观测的 frame_angle 恒为 None(不进框角交叉验证)。
        检测类别由站位写死(块/槽两套判据分离);vision waypoint 取标定属主。
        """
        ctx = self._ctx
        owner = station.calibration_owner
        await ctx.robot.light(True)
        try:
            pose = await ctx.robot.get_pose()
            with image_stage_scope(ctx.vision, TaskImageStage("board_observation")):
                found = await ctx.vision.detect_trays_multi(list(ZH_TO_EN), pose, waypoint=owner)
                placed = ctx.workspace.placed_blocks()
                blocks = (
                    await ctx.vision.detect_blocks_multi(
                        [block_color for block_color, _tray_color in placed],
                        pose,
                        waypoint=owner,
                        purpose=PURPOSE_TRAY_BLOCK_TOP,
                    )
                    if placed
                    else {}
                )
        finally:
            await ctx.robot.light(False)
        pool: dict[str, SlotObservation] = {}
        trays: dict[str, TrayObject] = {}
        for color in ZH_TO_EN:
            objects = found.get(color) or []
            if not objects:
                continue
            chosen = _nearest_to_prior(ctx, WorkspaceObject.tray(color), objects)
            pool[f"T_{to_en(color)}"] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=chosen.angle)
            trays[color] = chosen
        for block_color, tray_color in placed:
            key = f"T_{to_en(tray_color)}"
            if key in pool:
                continue  # 槽观测优先(带框角)
            objects = blocks.get(block_color) or []
            if not objects:
                continue
            chosen = _nearest_to_prior(ctx, WorkspaceObject.tray(tray_color), objects)
            pool[key] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=None)
        return BoardObservation(pool=pool, trays=trays)


def _nearest_to_prior(ctx: AgentContext, obj: WorkspaceObject, objects):
    """离既有先验最近的候选;先验缺失取首个。"""
    priors = ctx.workspace.prior_positions(obj)
    if priors:
        hint = priors[0]
        return min(objects, key=lambda candidate: math.hypot(candidate.x - hint[0], candidate.y - hint[1]))
    return objects[0]


__all__ = ["BoardFollowOutcome", "BoardObservation", "BoardPoseFollower"]
