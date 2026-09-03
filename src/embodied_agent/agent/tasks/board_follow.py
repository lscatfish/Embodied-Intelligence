# SPDX-License-Identifier: Apache-2.0
"""板位姿触发裁决(issue #273/#311/#341,ADR 0011/0014 → #1333 v2 收缩 → B2f)。

裁决与提交收编在任务二工作区 aggregate(agent/workspace.py):全板观测估计 M、
选中槽身份交叉验证、「补偿持久化成功后才发布先验」的提交顺序全部归 aggregate
统一拥有;唯一采图入口 = VisionService.capture_observation(观察域 explorer /
单步链路编排)。本对象只做锚点构建与候选集透传;裁决入口唯一
(``resolve_from_observation``),结果类型唯一(BoardAdjudication,issue #390),
AssemblyStepExecutor 经此消费「继续/中止 + 目标托盘」。

锚点构建 = 无容差就近配对(旧 observe_board 语义恢复,B2f):每槽取该色离基线
先验最近的世界候选,不做容差匹配——板整体平移时全部锚点同步偏移,最小二乘仍
可解出 M;classify 的 20mm 槽匹配容差小于 25mm 位置触发阈值,板偏超容差时其
锚点全部转 propagated、恒中止(B2 已知偏离 2),本链路不再依赖 classify 产物。
混合锚点(v2 决议 §6):直接可见槽 + 已确认方块标记(仅中心,不带框角)。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

from embodied_agent.agent.observation.models import RelationState
from embodied_agent.agent.workspace import BoardAdjudication, BoardFollowTrigger
from embodied_agent.calibration.board.pose import SlotObservation
from embodied_agent.vision.models import ObservationSnapshot, TrayObject
from robot_protocol.workspace_keys import TRAY_KEY_PREFIX

if TYPE_CHECKING:
    from embodied_agent.agent.workspace import AssemblyWorkspace


class BoardPoseFollower:
    """板位姿触发裁决:全场景帧的无容差就近锚点 → workspace.follow_board 单口裁决。

    依赖经构造期显式注入(issue #429):仅 workspace 一个窄依赖(采图编排归
    explorer,本对象不持有 robot/vision)。
    """

    def __init__(self, workspace: AssemblyWorkspace):
        self._workspace = workspace

    async def resolve_from_observation(
        self,
        target_color: str,
        *,
        trigger: BoardFollowTrigger,
        frame: ObservationSnapshot,
        candidates: Sequence[TrayObject],
    ) -> BoardAdjudication:
        """触发裁决:全场景帧的无容差就近锚点 → workspace.follow_board 单口裁决。

        锚点构建恢复旧 observe_board 语义(每色取离基线先验最近的世界候选,不做
        容差配对——板整体平移时全部锚点同步偏移,最小二乘仍可解出 M;离群剔除与
        框角交叉验证在 estimate_board_transform 内部)。混合锚点(v2 决议):
        直接可见槽 + 已确认方块标记。
        candidates 为调用方组装的同色候选集,裁决选中逻辑归 aggregate。
        """
        return await self._workspace.follow_board(
            target_color=target_color,
            candidates=candidates,
            observed=self._nearest_anchors(frame),
            trigger=trigger,
        )

    def _nearest_anchors(self, frame: ObservationSnapshot) -> dict[str, SlotObservation]:
        """无容差就近锚点构建:基线每槽取其解释色的最近世界候选。

        已确认(CONFIRMED)槽经固连关系取方块标记色候选替代——块坐在槽里随板
        平动粘连,标记中心即槽位证据;方块标记只提供中心不带托盘框角(v2 决议
        §6),frame_angle_deg 恒 None。anomalous 槽不作构型锚点,退回该槽颜色的
        裸槽解释(4/7 决议 5——滑出/偏离方块位置不可信,不再经标记色污染板变换)。
        空池的槽不进锚点(被完全遮挡等);锚点不足由 estimate_board_transform
        判不可重建。
        """
        observed: dict[str, SlotObservation] = {}
        baseline = self._workspace.tray_constellation()
        for slot_id, base in baseline.items():
            relations = [
                relation
                for relation in self._workspace.relations_for_slot(slot_id)
                if relation.state is RelationState.CONFIRMED
            ]
            if relations:
                marker_color = self._workspace.instance_color(relations[0].instance_id)
                pool_color = marker_color if marker_color is not None else slot_id.removeprefix(TRAY_KEY_PREFIX)
                keep_angle = False  # 方块标记槽不带框角(仅中心进拟合)
            else:
                pool_color = slot_id.removeprefix(TRAY_KEY_PREFIX)
                keep_angle = True  # 直接槽:框角透传观测值
            pool = [slot for slot in frame.tray_slots if slot.color == pool_color]
            if not pool:
                continue
            nearest = min(pool, key=lambda slot: math.dist(slot.center_xy_m, (base.x_m, base.y_m)))
            observed[slot_id] = SlotObservation(
                x_m=nearest.center_xy_m[0],
                y_m=nearest.center_xy_m[1],
                frame_angle_deg=nearest.frame_angle_deg if keep_angle else None,
            )
        return observed


__all__ = ["BoardPoseFollower"]
