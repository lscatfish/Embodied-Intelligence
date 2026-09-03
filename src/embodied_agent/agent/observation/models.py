# SPDX-License-Identifier: Apache-2.0
"""探索状态域值对象（issue #1333）。

区别于 ``vision/models.py`` 的观察数据契约（视觉产出/消费的原始观测），本模块是
agent 编排层的探索状态域：区域绑定、方块-槽位固连关系与不可变探索快照。依赖
单向 agent → vision（import vision 契约，vision 不反向依赖本模块）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from embodied_agent.calibration.board.pose import BoardTransform
from embodied_agent.vision.models import BlockObservation, ObservationSnapshot, TraySlotObservation
from robot_protocol.colors import ZH_TO_EN

# 青/粉/棕只进物块候选（#1333 九色分工：三色 28mm 块不对应任何托盘槽）
BLOCK_ONLY_COLORS = frozenset({"CYAN", "PINK", "BROWN"})
# 托盘槽色 = 九色减去纯块色（托盘六槽基线只含这六色）
TRAY_SLOT_COLORS = frozenset(ZH_TO_EN.values()) - BLOCK_ONLY_COLORS


class RelationState(StrEnum):
    """方块-槽位固连关系状态。

    confirmed → anomalous（方块偏离/滑出/与整板刚体关系冲突）；看不到方块或
    黑框完整不撤销关系（issue #1333 放置固连共识）；invalidated 仅在整局重置/
    世界系不可信时出现。
    """

    CONFIRMED = "confirmed"
    ANOMALOUS = "anomalous"
    INVALIDATED = "invalidated"


@dataclass(frozen=True)
class BlockOnSlotRelation:
    """方块-槽位固连关系（任务二固连状态，workspace aggregate 拥有）。"""

    instance_id: str
    slot_id: str  # "T_RED" 式英文缝键
    state: RelationState
    established_by: str  # 建立来源，如 "placement_action"
    established_at: str  # UTC ISO 时间戳
    evidence_ids: tuple[str, ...]


class RegionStatus(StrEnum):
    """语义区域绑定状态（issue #1333 状态语义共识）。"""

    UNKNOWN = "unknown"
    CANDIDATE = "candidate"
    CONFIRMED = "confirmed"
    UNRESOLVED = "unresolved"
    INCONSISTENT = "inconsistent"


@dataclass(frozen=True)
class SemanticRegionBinding:
    """一次语义区域绑定：区域是观察点集合（不是单个点），绑定是观测结果。"""

    role: str
    status: RegionStatus
    site_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    confidence: float | None
    reason: str


@dataclass(frozen=True)
class ExplorationFailure:
    """一次探索失败记录（按语义会话累计失败次数，不按耗时判失败）。"""

    role: str
    site_id: str
    reason: str


@dataclass(frozen=True)
class SceneClassification:
    """一次场景归类的结果（issue #1333 方案 §7；生产者 = assessment.classify_scene_candidates）。

    slots 是分类+传播补全后的槽观测集（direct/block_marker/propagated 全来源），
    blocks 是独立方块 + 槽上方块标记观测；status 是本帧解释的一致性结论，
    非 ok 时 reason 给出人类可读原因。board_transform 是本帧锚点拟合出的整板
    刚体变换（锚点不足或拟合失败为 None；来源/RMS 证据即 BoardTransform 字段）。
    """

    slots: tuple[TraySlotObservation, ...]
    blocks: tuple[BlockObservation, ...]
    status: Literal["ok", "unresolved", "inconsistent"]
    reason: str
    board_transform: BoardTransform | None = None


# binding_for 的状态秩：confirmed > candidate > unresolved/inconsistent > unknown
_REGION_STATUS_RANK: dict[RegionStatus, int] = {
    RegionStatus.UNKNOWN: 0,
    RegionStatus.UNRESOLVED: 1,
    RegionStatus.INCONSISTENT: 1,
    RegionStatus.CANDIDATE: 2,
    RegionStatus.CONFIRMED: 3,
}


@dataclass(frozen=True)
class ExplorationSnapshot:
    """不可变探索快照：任务对象只消费本快照的公开查询，不遍历候选帧。"""

    session_id: str
    revision: int
    regions: tuple[SemanticRegionBinding, ...]
    observations: tuple[ObservationSnapshot, ...]
    entities: tuple[TraySlotObservation | BlockObservation, ...]
    relations: tuple[BlockOnSlotRelation, ...]
    failures: tuple[ExplorationFailure, ...]

    def binding_for(self, role: str) -> SemanticRegionBinding | None:
        """role 的最高状态绑定；无该 role 返回 None。

        状态秩 confirmed > candidate > unresolved/inconsistent > unknown，
        同秩取最后写入（遍历序即写入序）。
        """
        best: SemanticRegionBinding | None = None
        for binding in self.regions:
            if binding.role != role:
                continue
            if best is None or _REGION_STATUS_RANK[binding.status] >= _REGION_STATUS_RANK[best.status]:
                best = binding
        return best

    def entities_for(self, role: str) -> tuple[TraySlotObservation | BlockObservation, ...]:
        """role 对应的实体观测：tray_area 取全部槽观测、block_area 取全部块观测、
        其他 role（任务卡等）无空间实体。"""
        if role == "tray_area":
            return tuple(entity for entity in self.entities if isinstance(entity, TraySlotObservation))
        if role == "block_area":
            return tuple(entity for entity in self.entities if isinstance(entity, BlockObservation))
        return ()

    def relations_for(self, slot_id: str) -> tuple[BlockOnSlotRelation, ...]:
        """槽位的固连关系（含异常关系——消费方按状态裁决）。"""
        return tuple(relation for relation in self.relations if relation.slot_id == slot_id)

    def relations_for_block(self, instance_id: str) -> tuple[BlockOnSlotRelation, ...]:
        """方块实例的固连关系。"""
        return tuple(relation for relation in self.relations if relation.instance_id == instance_id)
