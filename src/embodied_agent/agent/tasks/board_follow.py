# SPDX-License-Identifier: Apache-2.0
"""板位姿触发裁决(issue #273/#311/#341,ADR 0011/0014 → #1333 v2 收缩)。

裁决与提交收编在任务二工作区 aggregate(agent/workspace.py):全板观测估计 M、
选中槽身份交叉验证、「补偿持久化成功后才发布先验」的提交顺序全部归 aggregate
统一拥有;唯一采图入口 = VisionService.capture_observation(观察域 explorer /
单步链路编排,旧 observe_board_at 站位观测编排已随 v2 退役)。本对象只剩差异面
注入:锚点来源过滤(混合锚点 = 可见槽 + 方块标记,propagated 是基线派生的传播
值,进拟合即循环论证,一律排除)与候选集透传;裁决入口唯一
(``resolve_from_classification``),结果类型唯一(BoardAdjudication,issue #390),
AssemblyStepExecutor 经此消费「继续/中止 + 目标托盘」。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from embodied_agent.agent.observation.models import SceneClassification
from embodied_agent.agent.workspace import BoardAdjudication, BoardFollowTrigger
from embodied_agent.calibration.board.pose import SlotObservation
from embodied_agent.vision.models import TrayObject

if TYPE_CHECKING:
    from embodied_agent.agent.workspace import AssemblyWorkspace

# 混合构型锚点来源(与 assessment._MATCHED_SLOT_SOURCES 同口径):直接可见槽
# (direct_line/direct_color)+ 方块标记(block_marker,已确认放置块的仅中心观测);
# propagated 槽不进拟合
_ANCHOR_SLOT_SOURCES = frozenset({"direct_line", "direct_color", "block_marker"})


class BoardPoseFollower:
    """板位姿触发裁决:全场景帧分类结果的混合锚点 → workspace.follow_board 单口裁决。

    依赖经构造期显式注入(issue #429):仅 workspace 一个窄依赖(采图编排归
    explorer,本对象不再持有 robot/vision)。
    """

    def __init__(self, workspace: AssemblyWorkspace):
        self._workspace = workspace

    async def resolve_from_classification(
        self,
        target_color: str,
        *,
        trigger: BoardFollowTrigger,
        classification: SceneClassification,
        candidates: Sequence[TrayObject],
    ) -> BoardAdjudication:
        """把场景归类的槽观测过滤为混合锚点后交 aggregate 单口裁决。

        锚点 = ``classification.slots`` 中来源为可见槽/方块标记的槽观测
        (方块标记槽不带托盘框角,frame_angle_deg 恒 None,复用其 None 语义);
        candidates 为调用方组装的同色候选集,裁决选中逻辑归 aggregate。
        """
        observed = {
            slot.slot_id: SlotObservation(
                x_m=slot.center_xy_m[0],
                y_m=slot.center_xy_m[1],
                frame_angle_deg=slot.frame_angle_deg,
            )
            for slot in classification.slots
            if slot.source in _ANCHOR_SLOT_SOURCES
        }
        return await self._workspace.follow_board(
            target_color=target_color,
            candidates=candidates,
            observed=observed,
            trigger=trigger,
        )


__all__ = ["BoardPoseFollower"]
