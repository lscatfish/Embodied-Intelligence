# SPDX-License-Identifier: Apache-2.0
"""板位姿触发裁决(issue #273/#311/#341,ADR 0011/0014 → #1333 v2 收缩 → #1331 §6 收缩)。

裁决与提交收编在任务二工作区 aggregate(agent/workspace.py):全板观测估计 M、
选中槽身份交叉验证、「补偿持久化成功后才发布先验」的提交顺序全部归 aggregate
统一拥有;唯一采图入口 = VisionService.capture_observation(观察域 explorer /
单步链路编排)。本对象已收缩为目标槽裁决适配器(issue #1331 §6/#1357):
**不再自建原始候选锚点**(``_nearest_anchors`` 已删除),入口唯一
(``resolve_from_classification``)只消费已经「板先拟合」的 ``SceneClassification``
——分类槽观测集(直接/方块标记/传播全来源)即板锚点与同色候选集,交
``workspace.follow_board`` 单口裁决;结果类型唯一(BoardAdjudication,issue #390)。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from embodied_agent.agent.observation.models import SceneClassification
from embodied_agent.agent.workspace import (
    BoardAbortReason,
    BoardAdjudication,
    BoardFollowAction,
    BoardFollowTrigger,
)
from embodied_agent.calibration.board.pose import SlotObservation
from embodied_agent.vision.models import TrayObject
from robot_protocol.colors import to_en

if TYPE_CHECKING:
    from embodied_agent.agent.workspace import AssemblyWorkspace


class BoardPoseFollower:
    """板位姿触发裁决适配器：消费「板先拟合」分类 → workspace.follow_board 单口裁决。

    依赖经构造期显式注入(issue #429):仅 workspace 一个窄依赖(采图编排归
    explorer,本对象不持有 robot/vision)。
    """

    def __init__(self, workspace: AssemblyWorkspace):
        self._workspace = workspace

    async def resolve_from_classification(
        self,
        *,
        target_color: str,
        classification: SceneClassification,
    ) -> BoardAdjudication:
        """目标槽裁决适配器（issue #1331 §6/#1357）：消费已「板先拟合」的分类。

        槽观测集（分类已含直接/方块标记/传播全来源）即板锚点与同色候选集——本
        对象不再自建原始候选锚点；observed 按槽键直取分类槽观测（传播槽也是板
        先拟合产物，与直接观测同作构型锚点，同槽多候选取首个——余者只进候选集），
        候选集 = 目标色槽观测子集，交 ``workspace.follow_board`` 单口裁决（裁决
        数学与提交顺序归 aggregate 统一拥有）。
        """
        target_en = to_en(target_color)
        observed: dict[str, SlotObservation] = {}
        candidates: list[TrayObject] = []
        for slot in classification.slots:
            if slot.center_xy_m is None:
                continue
            if slot.slot_id not in observed:
                observed[slot.slot_id] = SlotObservation(
                    x_m=slot.center_xy_m[0],
                    y_m=slot.center_xy_m[1],
                    frame_angle_deg=slot.frame_angle_deg,
                )
            if slot.color == target_en:
                candidates.append(TrayObject(x=slot.center_xy_m[0], y=slot.center_xy_m[1], color=target_en))
        if not candidates:
            return BoardAdjudication(
                action=BoardFollowAction.ABORT,
                reason=BoardAbortReason.MISIDENTIFICATION,
            )
        return await self._workspace.follow_board(
            target_color=target_color,
            candidates=candidates,
            observed=observed,
            trigger=self._follow_trigger(target_color, classification),
        )

    def _follow_trigger(self, target_color: str, classification: SceneClassification) -> BoardFollowTrigger:
        """从分类候选推导触发信号（复用 workspace.follow_trigger 生产判定，不复制阈值）。

        trigger 在 follow_board 中仅作日志上下文，不参与裁决结果；本对象只在
        有触发时才被消费方调用（step.py 经 follow_trigger 先行判定），推导不到时
        按位置偏离兜底（仅日志）。
        """
        target_en = to_en(target_color)
        same = [slot for slot in classification.slots if slot.color == target_en and slot.center_xy_m is not None]
        trigger: BoardFollowTrigger | None = None
        if same:
            primary = same[0]
            trigger = self._workspace.follow_trigger(
                target_color,
                primary.center_xy_m,
                primary.frame_angle_deg,
                available_count=len(same),
            )
        return trigger if trigger is not None else BoardFollowTrigger.POSITION_DEVIATION


__all__ = ["BoardPoseFollower"]
