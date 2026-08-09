"""板位姿跟随编排（issue #273，ADR 0011）。

目标区托盘是一块刚性六槽整板；板可能在任务二开局前或局中被合法移动/旋转。
本对象负责「识别 → 同步」两步：

- 识别：局中三信号（选中槽位置偏离建图先验 / 框角跳变 / 同色多候选歧义）触发
  全板观测（目标观察位一帧六色全检），估计整板刚体变换 M；开局则与随补偿经验
  落盘的板位姿锚点比对。
- 同步：constellation 一致且高置信时，建图先验（含框角建档）随 M 更新、补偿经验
  按板绑定假设跟随（XY 残差按真实 Δθ 旋转、yaw 偏移累计后经 provider 按 wrap90
  折叠施加）；constellation 不一致（误识别现形）或特征不足时中止该步——不放置、
  不毒化 WorldState（与会话侧「宁可停绝不猜」同构，issue #272）。

估计器是纯函数（calibration/board_pose.py），本对象只做观测编排与同步应用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from embodied_agent.calibration.board_pose import (
    BoardTransform,
    SlotObservation,
    estimate_board_transform,
)
from embodied_agent.calibration.compensation import wrap_yaw_deviation_deg
from embodied_agent.vision.colors import ZH_TO_EN, to_en
from embodied_agent.vision.models import TrayObject
from embodied_agent.vision.task_image import TaskImageStage, image_stage_scope

if TYPE_CHECKING:
    from embodied_agent.agent.context import AgentContext
    from embodied_agent.calibration.compensation_session import PlacementCompensationService
    from embodied_agent.vision.service import VisionSelectionResult

# 位置偏离触发阈值（米）：沿用 #272 warning 阈值——槽位间距约 85mm，25mm 远在
# 半间距之下、检测噪声之上
_POSITION_TRIGGER_M = 0.025
# 框角跳变触发阈值（度）：检测噪声 ~0.5° 之上、90° 折叠边界之内
_FRAME_ANGLE_TRIGGER_DEG = 3.0
# 裁决候选与预测槽位的匹配容差（米）：检测噪声数 mm 之上、半槽间距之下
_FOLLOW_SELECT_TOLERANCE_M = 0.02
# 跟随显著性门槛：低于它的 M 视为检测噪声，不写补偿/审计（先验已足够准）
_FOLLOW_SIGNIFICANT_M = 0.025
_FOLLOW_SIGNIFICANT_DEG = 3.0

_TARGET_WAYPOINT = "target_area_obs"


class BoardFollowAction(str, Enum):
    """局中跟随裁决动作。"""

    FOLLOW = "follow"
    ABORT = "abort"


class BoardAlignResult(str, Enum):
    """开局锚点比对结果。"""

    ALIGNED = "aligned"
    BOOTSTRAP = "bootstrap"
    NOOP = "noop"
    FAILED = "failed"


@dataclass(frozen=True)
class BoardFollowOutcome:
    """一次局中跟随裁决的结果。tray 为裁决后目标（FOLLOW 时必有）。"""

    action: BoardFollowAction
    tray: TrayObject | None = None
    transform: BoardTransform | None = None
    reason: str = ""


class BoardPoseFollower:
    """整板刚体变换的识别与同步；唯一公开入口是 follow_trigger / observe_and_follow / align_at_game_start。"""

    def __init__(self, ctx: AgentContext, compensation: PlacementCompensationService):
        self._ctx = ctx
        self._compensation = compensation

    # ─── 触发判定（纯读既有观测，零开销） ───

    def follow_trigger(self, target_color: str, tray: TrayObject, selection: VisionSelectionResult) -> str | None:
        """三信号判定：同色多候选歧义 / 位置偏离先验 / 框角跳变。无信号返回 None。"""
        ctx = self._ctx
        key = f"T_{target_color}"
        available = [candidate for candidate in selection.candidates if not candidate.excluded]
        if len(available) > 1:
            return "ambiguity"
        hint = ctx.world.mapped_xy(key)
        if hint is not None:
            base = ctx.vision.base_position(tray)
            if math.hypot(base[0] - hint[0], base[1] - hint[1]) > _POSITION_TRIGGER_M:
                return "position_deviation"
        prior_angle = ctx.world.mapped_frame_angle(key)
        if prior_angle is not None:
            jump = abs(wrap_yaw_deviation_deg(tray.angle - prior_angle))
            if jump > _FRAME_ANGLE_TRIGGER_DEG:
                return "frame_angle_jump"
        return None

    # ─── 局中：全板观测 → 估计 → 跟随/中止 ───

    async def observe_and_follow(
        self, *, target_color: str, candidates: list[TrayObject], trigger: str
    ) -> BoardFollowOutcome:
        """触发后裁决：全板观测估计 M → 选中槽身份交叉验证 → 跟随或中止。"""
        ctx = self._ctx
        observed = await self._observe_board()
        expected = ctx.world.tray_constellation()
        transform = estimate_board_transform(observed=observed, anchor=expected)
        if transform is None:
            ctx.log(
                "agent",
                "board_follow_abort",
                f"板位姿不可重建（触发 {trigger}，检出 {len(observed)} 槽）——特征不足或几何矛盾，中止该步",
            )
            return BoardFollowOutcome(action=BoardFollowAction.ABORT, reason="unreconstructable")

        anchor_slot = expected.get(f"T_{to_en(target_color)}")
        if anchor_slot is None:
            ctx.log("agent", "board_follow_abort", f"{target_color} 无建图先验，无法裁决候选身份，中止该步")
            return BoardFollowOutcome(action=BoardFollowAction.ABORT, reason="no_prior", transform=transform)

        predicted = transform.apply_point(anchor_slot.x_m, anchor_slot.y_m)
        distances = [
            (math.hypot(candidate.x - predicted[0], candidate.y - predicted[1]), candidate) for candidate in candidates
        ]
        matches = [(distance, candidate) for distance, candidate in distances if distance <= _FOLLOW_SELECT_TOLERANCE_M]
        if not matches:
            ctx.log(
                "agent",
                "board_follow_abort",
                f"{target_color} 选中候选不在板几何上（触发 {trigger}）——疑似残留块误识别，中止该步",
            )
            return BoardFollowOutcome(action=BoardFollowAction.ABORT, reason="misidentification", transform=transform)
        tray = min(matches, key=lambda entry: entry[0])[1]

        if self._is_significant(transform):
            ctx.world.apply_board_transform(transform)
            await self._compensation.apply_board_follow(transform, observed)
            ctx.log(
                "agent",
                "board_follow_applied",
                f"板位姿跟随（触发 {trigger}）：平移 ({transform.dx_m * 1000.0:+.1f}, "
                f"{transform.dy_m * 1000.0:+.1f})mm 旋转 {transform.rotation_deg:+.2f}°，"
                f"inlier {transform.inlier_count}，RMS {transform.rms_residual_m * 1000.0:.2f}mm；"
                "建议跑一轮验证模式确认跟随后精度",
            )
        else:
            ctx.log(
                "agent",
                "board_follow_resolve",
                f"触发 {trigger} 经全板观测裁决：M 低于显著性门槛（平移 "
                f"{math.hypot(transform.dx_m, transform.dy_m) * 1000.0:.1f}mm，"
                f"旋转 {transform.rotation_deg:+.2f}°），仅裁决候选、不写补偿",
            )
        return BoardFollowOutcome(action=BoardFollowAction.FOLLOW, tray=tray, transform=transform)

    # ─── 开局：锚点比对 / 自举 ───

    async def align_at_game_start(self) -> BoardAlignResult:
        """开局建图后与板位姿锚点对齐。"""
        ctx = self._ctx
        observed = ctx.world.tray_constellation()
        if len(observed) < 3:
            ctx.log("agent", "board_align_skip", f"建图槽位不足（{len(observed)}），跳过锚点比对")
            return BoardAlignResult.NOOP
        anchor = self._compensation.board_anchor
        if anchor is None:
            await self._compensation.set_board_anchor(observed, reason="开局建图自举（板未动默认假设）")
            return BoardAlignResult.BOOTSTRAP
        transform = estimate_board_transform(observed=observed, anchor=anchor)
        if transform is None:
            # 锚点比对失败 = 补偿经验与现况关系不明；局中触发器对新鲜建图失明，必须显式告警
            ctx.log(
                "agent",
                "board_align_failed",
                "板位姿锚点比对不可重建——补偿经验与当前板位姿关系不明，请检查现场后重学或复位经验",
            )
            return BoardAlignResult.FAILED
        if not self._is_significant(transform):
            return BoardAlignResult.NOOP
        await self._compensation.apply_board_follow(transform, observed)
        ctx.log(
            "agent",
            "board_align_applied",
            f"开局锚点对齐：平移 ({transform.dx_m * 1000.0:+.1f}, {transform.dy_m * 1000.0:+.1f})mm "
            f"旋转 {transform.rotation_deg:+.2f}°，inlier {transform.inlier_count}；"
            "建议跑一轮验证模式确认对齐后精度",
        )
        return BoardAlignResult.ALIGNED

    # ─── 内部 ───

    async def _observe_board(self) -> dict[str, SlotObservation]:
        """全板观测：目标观察位一帧六色全检，每色取离既有先验最近的候选（先验缺失取首个）。"""
        ctx = self._ctx
        await ctx.robot.light(True)
        try:
            pose = await ctx.robot.get_pose()
            with image_stage_scope(ctx.vision, TaskImageStage("board_observation")):
                found = await ctx.vision.detect_trays_multi(list(ZH_TO_EN), pose, waypoint=_TARGET_WAYPOINT)
        finally:
            await ctx.robot.light(False)
        observed: dict[str, SlotObservation] = {}
        for color in ZH_TO_EN:
            objects = found.get(color) or []
            if not objects:
                continue
            hint = ctx.world.mapped_xy(f"T_{color}")
            if hint is not None:
                chosen = min(objects, key=lambda obj: math.hypot(obj.x - hint[0], obj.y - hint[1]))
            else:
                chosen = objects[0]
            observed[f"T_{to_en(color)}"] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=chosen.angle)
        return observed

    @staticmethod
    def _is_significant(transform: BoardTransform) -> bool:
        return (
            math.hypot(transform.dx_m, transform.dy_m) > _FOLLOW_SIGNIFICANT_M
            or abs(transform.rotation_deg) > _FOLLOW_SIGNIFICANT_DEG
        )


__all__ = ["BoardAlignResult", "BoardFollowAction", "BoardFollowOutcome", "BoardPoseFollower"]
