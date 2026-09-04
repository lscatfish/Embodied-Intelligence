# SPDX-License-Identifier: Apache-2.0
"""探索状态域与物块实体身份值对象（issue #1333 / #1331 W1）。

本模块是 agent 编排层的观察/探索状态域：区域绑定、方块-槽位固连关系、物块
实体身份值对象（BlockObservation 等，issue #1331 从 vision/models.py 迁入——
实体身份是 Agent 会话概念，不是视觉原始输出）、关联结果与事件。依赖单向
agent → vision（import vision 契约，vision 不反向依赖本模块）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from embodied_agent.calibration.board.pose import BoardTransform
from embodied_agent.vision.models import ObservationSnapshot, TraySlotObservation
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


class TrackState(StrEnum):
    """物块实例轨迹状态（issue #1331 W1）。

    active=当前帧已确认关联；occluded=暂时不可见但轨迹保留（不撤销固连）；
    ended=轨迹结束（会话重置/局部实例失效由探索层产生）。
    """

    ACTIVE = "active"
    OCCLUDED = "occluded"
    ENDED = "ended"


@dataclass(frozen=True)
class BlockCandidateObservation:
    """当前帧物块候选（分类层的物理解释输出，issue #1331 W1）。

    中心/角度/质量均可缺省（像素域候选未解算世界坐标时 center 为 None）；
    region_roles 保留同一物理方块在一帧中的多重语义角色，不复制实例。
    """

    candidate_id: str
    color: str
    size_mm: float
    center_xy_m: tuple[float, float] | None
    position_sigma_m: float | None
    angle_deg: float | None
    detection_quality: float | None
    region_roles: tuple[str, ...]
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class BlockObservation:
    """方块观测（实体身份语义，issue #1331 从 vision/models.py 迁入）。

    同一物理方块在一帧只生成一个 BlockObservation；颜色不能单独充当实例身份。
    candidate_id 回链本帧原始颜色候选证据（空串 = 尚未回链，待评估器填充）；
    position_sigma_m 是中心的位置不确定度（米，未知为 None）。
    注：新增可缺省字段排在末尾（dataclass 缺省字段必须居后），字段集与规格
    §1 完全一致。
    """

    instance_id: str
    color: str
    size_mm: float
    center_xy_m: tuple[float, float] | None
    top_contact_z_m: float | None
    angle_deg: float | None
    region_roles: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    candidate_id: str = ""
    position_sigma_m: float | None = None


@dataclass(frozen=True)
class BlockTrack:
    """会话内实例轨迹（探索层持有，issue #1331 W1）。

    last_center_xy_m：自由方块为世界系坐标；固连方块（relation_slot_id 非空）
    为板归一化坐标 p_board = R(θ).T @ (p_world − t)（板动块不动时不变，供关联
    在板基准系比较）。state=occluded 时保留轨迹待重现。
    """

    instance_id: str
    color: str
    size_mm: float
    state: TrackState
    last_center_xy_m: tuple[float, float] | None
    position_sigma_m: float | None
    last_angle_deg: float | None
    last_seen_revision: int
    relation_slot_id: str | None
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class ObservationAmbiguity:
    """结构化歧义证据（issue #1331 §四）：已检测到候选但无法唯一解释。"""

    candidate_ids: tuple[str, ...]
    possible_instance_ids: tuple[str, ...]
    possible_slot_ids: tuple[str, ...]
    reason: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class SlotBlockConflict:
    """同色槽/物块候选冲突（#1339 W4，决议七）：单帧证据不能唯一解释，待高度辅助消歧。

    业务先验：一种同色槽与同色物块同时出现是正常场景（不是两个同色独立物块）。
    单帧已用槽构型/黑框线证据/中心位置/已确认关系仍无法区分时由归类层产出，
    ``CandidateClassification.conflicts`` 携带——消费方（step 目标确认阶段）据此
    触发多目顶面探测（决议七消歧顺序：单帧能定则定、再高度、同高保持 unresolved）。

    - color：英文色名（与候选/槽色一致）；
    - slot_id：冲突槽键（"T_RED" 式）；
    - candidate_ids：冲突候选回链（像素候选 id，空串不可回链则留空）；
    - reason：触发原因（人类可读）；
    - evidence_ids：证据回链（同 candidate_ids 口径）。
    """

    color: str
    slot_id: str
    candidate_ids: tuple[str, ...]
    reason: str
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class ObservationTransition:
    """观察状态事件（不可变；一个快照可含多个事件共同存在）。

    kind 词表覆盖：block 移动/遮挡/重现/新实例/歧义、板移动/板不一致与
    采集失败；scope 区分事件作用域。board_transform 只由板事件携带。
    """

    kind: Literal[
        "new",
        "stable",
        "moved",
        "occluded",
        "reappeared",
        "ambiguous",
        "board_moved",
        "board_inconsistent",
        "capture_failed",
    ]
    scope: Literal["block", "tray", "scene", "capture"]
    instance_id: str | None
    previous_xy_m: tuple[float, float] | None
    current_xy_m: tuple[float, float] | None
    board_transform: BoardTransform | None
    evidence_ids: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class BlockAssociationResult:
    """一帧全局一对一关联的完整结果（issue #1331 §3）。

    确认观测/未决歧义/事件/下一版轨迹四件同时返回；调用方不得再逐候选
    贪心改写结果。
    """

    observations: tuple[BlockObservation, ...]
    ambiguities: tuple[ObservationAmbiguity, ...]
    transitions: tuple[ObservationTransition, ...]
    tracks: tuple[BlockTrack, ...]


@dataclass(frozen=True)
class TrayBaselineSubmission:
    """一次完整六槽动态基线提交包（#1339 W2 / issue #1377）。

    explorer 产出（``bootstrap_tray``：单帧六槽完整直接建基线，或多观察点部分
    槽观测经重合锚点闸合并）、workspace 校验消费（``record_tray_baseline``：
    完整六槽 + profile revision + 质量校验通过才提交，失败无半更新）。

    - slots：六槽完整槽观测（direct/block_marker/propagated 全来源，slot_id
      集合 == 六色槽键）；
    - profile_revision：依据的静态构型档案 revision（与校验侧档案不一致显式失败）；
    - board_transform：局部→世界拟合证据（终拟合产物；可为 None——单帧全直接
      命中且未拟合的场景不强制携带）；
    - anchor_slot_ids：直接锚点槽键（direct/block_marker 来源）；
    - evidence_ids：证据帧路径等。
    """

    slots: tuple[TraySlotObservation, ...]
    profile_revision: int
    board_transform: BoardTransform | None
    anchor_slot_ids: tuple[str, ...]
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
    # 结构化歧义与状态事件（issue #1331 W1）：歧义/事件多项可共存，不丢弃候选
    ambiguities: tuple[ObservationAmbiguity, ...] = ()
    transitions: tuple[ObservationTransition, ...] = ()
    # 同色槽/物块候选冲突（#1339 W4 决议七）：单帧不能唯一解释、待多目高度消歧；
    # classify 产出、finalize 透传（与 ambiguities 并行——ambiguity 是已到顶的
    # 歧义，conflict 是尚可经高度消歧解决的确定性差）
    conflicts: tuple[SlotBlockConflict, ...] = ()


class BoardMotionVerdict(StrEnum):
    """板移动三态复核结论（#1380/#1373，W6 放置前复核消费）。

    unchanged = 板相对基线无显著移动；moved = 显著移动（携带相对基线变换）；
    inconsistent = 证据矛盾或无拟合，板状态不可信。
    """

    UNCHANGED = "unchanged"
    MOVED = "moved"
    INCONSISTENT = "inconsistent"


@dataclass(frozen=True)
class BoardRecheckResult:
    """单帧板状态复核结果（#1380：值对象归 models，纯函数入口在 assessment）。

    - verdict：三态结论（见 ``BoardMotionVerdict``）；
    - transform：MOVED 时的相对基线板变换（其余状态 None）；
    - reason：人类可读原因。
    """

    verdict: BoardMotionVerdict
    transform: BoardTransform | None
    reason: str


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
    # 会话实例轨迹与观察事件（issue #1331 W1；探索层持有并随快照发布）
    tracks: tuple[BlockTrack, ...] = ()
    transitions: tuple[ObservationTransition, ...] = ()
    # 发布场景分类（#1373/#1380 W5）：observe_at_current 完整观察管线的 finalize
    # 产物直消费入口（六槽完整 + 无容差板先拟合的真实板变换与观测位置）；
    # 其他发布路径（bootstrap_tray/survey/invalidate 等非完整管线）不携带（None）
    classification: SceneClassification | None = None

    def block_for(self, instance_id: str) -> BlockObservation | None:
        """按实例 ID 查块观测；无返回 None。"""
        for entity in self.entities:
            if isinstance(entity, BlockObservation) and entity.instance_id == instance_id:
                return entity
        return None

    def active_blocks(self, *, color: str | None = None) -> tuple[BlockObservation, ...]:
        """本快照的块观测（可按色过滤）；无实体返回空元组。"""
        blocks = tuple(entity for entity in self.entities if isinstance(entity, BlockObservation))
        if color is None:
            return blocks
        return tuple(block for block in blocks if block.color == color)

    def track_for(self, instance_id: str) -> BlockTrack | None:
        """按实例 ID 查轨迹；无返回 None。"""
        for track in self.tracks:
            if track.instance_id == instance_id:
                return track
        return None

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
