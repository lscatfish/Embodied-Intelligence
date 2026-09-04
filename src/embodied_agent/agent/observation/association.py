# SPDX-License-Identifier: Apache-2.0
"""同色全局一对一物块关联纯算法（issue #1331 §五/§三，W2）。

纯函数域：无 I/O、不生成图片、不写 workspace、不持有会话状态。输入当前帧
物块候选、既有轨迹、固连关系提示与整板变换，输出确认观测/未决歧义/事件/
下一版轨迹（``BlockAssociationResult`` 四件同时返回）；调用方不得再逐候选
贪心改写结果。

核心数学（规格 §3）：
- 先按 ``(color, size_mm)`` 分组，规格或颜色不同的边代价为无穷（结构上
  不进入分配矩阵）；
- 每条可行边使用不确定度归一化代价（``delta·delta / (σ_c² + σ_t²)`` 位置项
  + ``wrap90`` 角度项 + 质量项），不引入固定毫米位移阈值；
- 板先拟合：固连方块比较板归一化坐标 ``p_board = R(θ).T @ (p_world − t)``，
  判为异常的固连关系不作板锚点（锚点裁决归评估/工作区，本模块只消费
  ``board_transform``）；固连轨迹确认匹配后的 ``last_center_xy_m`` 同存板
  归一化坐标（板动块不动则不变）；板基准不可用（``board_transform=None``）
  时固连方块的世界系显著位移无法区分板带动与独立移动 → 结构化歧义（不判
  moved，#1331 §七.6 不猜测）；
- ``scipy.optimize.linear_sum_assignment`` 整组最小代价全局一对一分配，
  禁止逐个 ``min()`` 贪心；
- 唯一性 = 最优完整分配 vs 排除已选边后的次优完整分配的无量纲代价差，
  没有明确优势时整组相关项进入 AMBIGUOUS、不复用旧 ID；
- MOVED 只在身份唯一且前后位置差相对联合不确定度显著（置信区间排除同一
  位置）时输出；大位移可匹配，小位移也可因多解而未决；
- 无任何合理历史轨迹且候选解释唯一时用 ``uuid4().hex`` 生成 NEW；
- 一帧缺失 → occluded 保留轨迹；重现但连续性未能由唯一关联证明 →
  reappeared/ambiguous，不自动继承旧 ID。

可调量（位置/角度不确定度、唯一性代价差、置信水平）经 ``AssociationPolicy``
不可变配置对象构造注入；其中**禁止出现"最大允许移动距离"字段**。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from math import sqrt
from uuid import uuid4

import numpy as np
from scipy.optimize import linear_sum_assignment

from embodied_agent.agent.observation.models import (
    BlockAssociationResult,
    BlockCandidateObservation,
    BlockObservation,
    BlockOnSlotRelation,
    BlockTrack,
    ObservationAmbiguity,
    ObservationTransition,
    TrackState,
)
from embodied_agent.calibration.board.pose import BoardTransform
from embodied_agent.vision.multiview import wrap90
from robot_protocol.compensation_math import rotate_xy_deg

# 不可行边代价：远大于一切可行边与未匹配代价，仅占位保证分配矩阵完备。
_INFEASIBLE_COST = 1e12
# 未匹配代价：候选/轨迹本帧不建立匹配的开销（远大于任何现实可行边，故
# 可行边恒优先于未匹配；只防止把"无可解释"错配成低代价匹配）。
_UNMATCH_COST = 1e9


@dataclass(frozen=True)
class AssociationPolicy:
    """关联可调量（构造注入；不得出现"最大允许移动距离"字段）。

    位置不确定度来自候选/轨迹各自的 ``position_sigma_m``（联合 σ_c²+σ_t²，
    缺省用 ``default_position_sigma_m`` 兜底）；本策略提供角度不确定度、
    各代价项权重、唯一性无量纲代价差与 MOVED 置信水平。
    """

    sigma_angle_deg: float = 8.0  # 角度项不确定度（度；wrap90 折叠后比较）
    angle_weight: float = 0.1  # 角度项权重
    quality_weight: float = 0.5  # 质量项权重
    uniqueness_margin: float = 4.0  # 唯一性无量纲代价差闸（最优 vs 次优完整分配）
    confidence_level: float = 3.0  # MOVED 判定置信水平（联合不确定度 σ 倍数）
    default_position_sigma_m: float = 0.008  # 缺省位置不确定度（米，兜底非位移阈值）
    fixed_consistency_bonus: float = 0.5  # 固连一致（板归一化代价小）时的代价减量


def associate_block_candidates(
    *,
    candidates: Sequence[BlockCandidateObservation],
    tracks: Sequence[BlockTrack],
    relation_hints: Sequence[BlockOnSlotRelation],
    board_transform: BoardTransform | None,
    revision: int,
    policy: AssociationPolicy | None = None,
) -> BlockAssociationResult:
    """一帧全局一对一物块关联（规格 §3 公开入口）。

    - candidates：本帧物块候选（世界系或板归一化基准下可比较）；
    - tracks：既有会话轨迹；
    - relation_hints：已确认固连关系提示（只增减关联证据权重/板基准判定，
      不绕过颜色、规格与刚体一致性）；
    - board_transform：本帧整板变换（板先拟合的产物；None = 无板基准可用）；
    - revision：本帧快照版本（写进轨迹 last_seen_revision）；
    - policy：可调量注入，缺省用 ``AssociationPolicy()``。

    返回 ``BlockAssociationResult``（确认观测/未决歧义/事件/下一版轨迹）。
    """
    effective_policy = policy if policy is not None else AssociationPolicy()
    fixed_instance_ids = {relation.instance_id for relation in relation_hints}

    # 按 (color, size_mm) 分组：规格/颜色不同永不进入同一分配（边代价无穷）
    grouped: dict[tuple[str, float], tuple[list[BlockCandidateObservation], list[BlockTrack]]] = {}
    for candidate in candidates:
        grouped.setdefault((candidate.color, candidate.size_mm), ([], []))[0].append(candidate)
    for track in tracks:
        grouped.setdefault((track.color, track.size_mm), ([], []))[1].append(track)

    observations: list[BlockObservation] = []
    ambiguities: list[ObservationAmbiguity] = []
    transitions: list[ObservationTransition] = []
    next_tracks: list[BlockTrack] = []
    for group_candidates, group_tracks in grouped.values():
        obs, amb, trans, next_t = _process_group(
            group_candidates,
            group_tracks,
            policy=effective_policy,
            board_transform=board_transform,
            revision=revision,
            fixed_instance_ids=fixed_instance_ids,
        )
        observations.extend(obs)
        ambiguities.extend(amb)
        transitions.extend(trans)
        next_tracks.extend(next_t)

    return BlockAssociationResult(
        observations=tuple(observations),
        ambiguities=tuple(ambiguities),
        transitions=tuple(transitions),
        tracks=tuple(next_tracks),
    )


def _process_group(
    candidates: list[BlockCandidateObservation],
    tracks: list[BlockTrack],
    *,
    policy: AssociationPolicy,
    board_transform: BoardTransform | None,
    revision: int,
    fixed_instance_ids: set[str],
) -> tuple[
    list[BlockObservation],
    list[ObservationAmbiguity],
    list[ObservationTransition],
    list[BlockTrack],
]:
    """单个 (color, size_mm) 组的全局一对一关联（含唯一性与未匹配处理）。"""
    observations: list[BlockObservation] = []
    ambiguities: list[ObservationAmbiguity] = []
    transitions: list[ObservationTransition] = []
    next_tracks: list[BlockTrack] = []
    n_c = len(candidates)
    n_t = len(tracks)

    # 本帧无候选：全部轨迹 occluded（保留轨迹待重现）
    if n_c == 0:
        for track in tracks:
            transitions.append(_occluded_transition(track))
            next_tracks.append(replace(track, state=TrackState.OCCLUDED))
        return observations, ambiguities, transitions, next_tracks

    # 无既有轨迹：每个候选解释唯一 → NEW（uuid4 新实例）
    if n_t == 0:
        for candidate in candidates:
            instance_id = uuid4().hex
            observations.append(_observation_from_candidate(candidate, instance_id))
            transitions.append(_new_transition(candidate, instance_id))
            next_tracks.append(_track_from_candidate(candidate, instance_id, revision))
        return observations, ambiguities, transitions, next_tracks

    # 边代价矩阵（可行边实数代价，不可行边 _INFEASIBLE_COST 占位）
    cost = np.full((n_c, n_t), _INFEASIBLE_COST, dtype=np.float64)
    edge_position_cost: dict[tuple[int, int], float] = {}
    for i, candidate in enumerate(candidates):
        for j, track in enumerate(tracks):
            position_cost, total = _edge_cost(
                candidate,
                track,
                policy=policy,
                board_transform=board_transform,
                fixed_instance_ids=fixed_instance_ids,
            )
            if total < _INFEASIBLE_COST:
                cost[i, j] = total
                edge_position_cost[(i, j)] = position_cost

    # 补齐方阵：少的一侧垫未匹配代价，保证完备分配（每行每列恰一匹配）
    padded = _assignment_matrix(cost, n_c, n_t)
    row_ind, col_ind = linear_sum_assignment(padded)
    optimal_cost = float(padded[row_ind, col_ind].sum())
    matches = _real_matches(cost, row_ind, col_ind, n_c, n_t)

    # 唯一性：排除已选边后的次优完整分配代价差（无量纲）
    ambiguous_pairs: set[tuple[int, int]] = set()
    for i, j in matches:
        forbidden = padded.copy()
        forbidden[i, j] = _INFEASIBLE_COST
        alt_row, alt_col = linear_sum_assignment(forbidden)
        alt_cost = float(forbidden[alt_row, alt_col].sum())
        if alt_cost - optimal_cost < policy.uniqueness_margin:
            ambiguous_pairs.add((i, j))

    # 牵涉集合：歧义对 + 与该对争夺同一轨迹的其他候选（"整组相关项"一起歧义）
    involved_candidates: set[int] = set()
    involved_tracks: set[int] = set()
    for i, j in ambiguous_pairs:
        involved_candidates.add(i)
        involved_tracks.add(j)
        for k in range(n_c):
            if k != i and cost[k, j] < _INFEASIBLE_COST:
                involved_candidates.add(k)

    matched_rows: dict[int, int] = {i: j for i, j in matches}
    matched_cols = {j for i, j in matches}
    # 板基准不可用歧义涉及的轨迹索引（保留现状，见确认匹配分支）
    unexplained_track_cols: set[int] = set()

    # 候选：歧义 / 唯一确认 / NEW
    for i, candidate in enumerate(candidates):
        if i in involved_candidates:
            possible_ids = tuple(track.instance_id for j, track in enumerate(tracks) if cost[i, j] < _INFEASIBLE_COST)
            ambiguities.append(
                ObservationAmbiguity(
                    candidate_ids=(candidate.candidate_id,),
                    possible_instance_ids=possible_ids,
                    possible_slot_ids=(),
                    reason="全局一对一分配的唯一性代价差不足，无法唯一关联，不复用旧 ID",
                    evidence_ids=candidate.evidence_ids,
                )
            )
            transitions.append(_ambiguous_transition(candidate))
            continue
        matched_track_index = matched_rows.get(i)
        if matched_track_index is None:
            if not _any_feasible_edge(cost, i, n_t):
                # 组内有轨迹但候选无任何可行边（如无位置证据）：不能证明身份 → 歧义
                ambiguities.append(
                    ObservationAmbiguity(
                        candidate_ids=(candidate.candidate_id,),
                        possible_instance_ids=tuple(track.instance_id for track in tracks),
                        possible_slot_ids=(),
                        reason="候选无位置证据，无法与任何轨迹建立唯一关联",
                        evidence_ids=candidate.evidence_ids,
                    )
                )
                transitions.append(_ambiguous_transition(candidate))
                continue
            # 无合理历史轨迹可解释（未被分配选中且未牵涉歧义）→ NEW
            instance_id = uuid4().hex
            observations.append(_observation_from_candidate(candidate, instance_id))
            transitions.append(_new_transition(candidate, instance_id))
            next_tracks.append(_track_from_candidate(candidate, instance_id, revision))
            continue
        # 唯一确认匹配：复用轨迹实例 ID
        track = tracks[matched_track_index]
        position_cost = edge_position_cost.get((i, matched_track_index), float("inf"))
        significant = sqrt(position_cost) >= policy.confidence_level
        fixed = track.relation_slot_id is not None or track.instance_id in fixed_instance_ids
        if significant and fixed and board_transform is None:
            # 板基准不可用（板先拟合失败）时，固连方块的世界系显著位移无法区分
            # 「板带动」与「独立移动」（#1331 §七.6：板锚点不足不能区分板动和块动，
            # 不猜测）——不判 moved、不复用 ID 推进轨迹，以结构化歧义上报；
            # 位移不显著（板与块都没动）时照常 stable
            ambiguities.append(
                ObservationAmbiguity(
                    candidate_ids=(candidate.candidate_id,),
                    possible_instance_ids=(track.instance_id,),
                    possible_slot_ids=(),
                    reason="固连方块显著位移但板基准不可用，无法区分板带动与独立移动（不猜测）",
                    evidence_ids=candidate.evidence_ids,
                )
            )
            transitions.append(_ambiguous_transition(candidate))
            unexplained_track_cols.add(matched_track_index)
            continue
        if track.state is TrackState.OCCLUDED:
            kind = "reappeared"
        elif significant:
            kind = "moved"
        else:
            kind = "stable"
        observations.append(_observation_from_candidate(candidate, track.instance_id))
        transitions.append(_confirmed_transition(kind, track, candidate))
        next_tracks.append(
            _update_track(
                track,
                candidate,
                revision,
                board_transform=board_transform,
                fixed_instance_ids=fixed_instance_ids,
            )
        )

    # 轨迹：牵涉歧义或板基准不可用保留现状；未匹配且未牵涉 → occluded（保留轨迹）
    for j, track in enumerate(tracks):
        if j in involved_tracks or j in unexplained_track_cols:
            next_tracks.append(track)
            continue
        if j in matched_cols:
            continue
        transitions.append(_occluded_transition(track))
        next_tracks.append(replace(track, state=TrackState.OCCLUDED))

    return observations, ambiguities, transitions, next_tracks


def _edge_cost(
    candidate: BlockCandidateObservation,
    track: BlockTrack,
    *,
    policy: AssociationPolicy,
    board_transform: BoardTransform | None,
    fixed_instance_ids: set[str],
) -> tuple[float, float]:
    """返回 (position_cost, total_cost)；任一位置缺省则整边不可行。

    position_cost = delta·delta / (σ_c² + σ_t²)；固连方块在板归一化基准下比较
    （p_board = R(θ).T @ (p_world − t)）；角度项用统一 wrap90 折叠。
    """
    if candidate.center_xy_m is None or track.last_center_xy_m is None:
        return _INFEASIBLE_COST, _INFEASIBLE_COST
    sigma_c = _effective_sigma(candidate.position_sigma_m, policy.default_position_sigma_m)
    sigma_t = _effective_sigma(track.position_sigma_m, policy.default_position_sigma_m)

    fixed = track.relation_slot_id is not None or track.instance_id in fixed_instance_ids
    if fixed and board_transform is not None:
        # 固连轨迹的 last_center_xy_m 存板归一化坐标（随板走不变，见 BlockTrack
        # 字段注释）：仅候选需要经当前板变换归一化到同一基准系比较
        p_candidate = _board_normalize(candidate.center_xy_m, board_transform)
        p_track = track.last_center_xy_m
    else:
        p_candidate = candidate.center_xy_m
        p_track = track.last_center_xy_m

    sigma2 = sigma_c * sigma_c + sigma_t * sigma_t
    delta_x = p_candidate[0] - p_track[0]
    delta_y = p_candidate[1] - p_track[1]
    position_cost = (delta_x * delta_x + delta_y * delta_y) / sigma2

    angle_cost = 0.0
    if candidate.angle_deg is not None and track.last_angle_deg is not None:
        angle_cost = (wrap90(candidate.angle_deg - track.last_angle_deg) / policy.sigma_angle_deg) ** 2
    quality = candidate.detection_quality if candidate.detection_quality is not None else 1.0
    total = position_cost + policy.angle_weight * angle_cost + policy.quality_weight * (1.0 - quality)
    # 固连一致：板归一化位置代价小（块随板走）→ 减量，固连关系只增减证据权重
    if fixed and board_transform is not None and position_cost < policy.confidence_level**2:
        total = max(0.0, total - policy.fixed_consistency_bonus)
    return position_cost, total


def _effective_sigma(value: float | None, default: float) -> float:
    """位置不确定度兜底（非正或缺省用默认值；保证联合 σ² > 0）。"""
    if value is None or value <= 0.0:
        return default
    return value


def _board_normalize(point: tuple[float, float], transform: BoardTransform) -> tuple[float, float]:
    """板归一化坐标：p_board = R(θ).T @ (p_world − t)（固连方块比较基准系）。"""
    return rotate_xy_deg(
        point[0] - transform.dx_m,
        point[1] - transform.dy_m,
        -transform.rotation_deg,
    )


def _assignment_matrix(cost: np.ndarray, n_c: int, n_t: int) -> np.ndarray:
    """把 n_c×n_t 代价矩阵补齐为方阵：少的一侧垫未匹配代价，保证完备分配。"""
    if n_c >= n_t:
        padded = np.full((n_c, n_c), _UNMATCH_COST, dtype=np.float64)
        padded[:, :n_t] = cost
        return padded
    padded = np.full((n_t, n_t), _UNMATCH_COST, dtype=np.float64)
    padded[:n_c, :] = cost
    return padded


def _real_matches(
    cost: np.ndarray, row_ind: np.ndarray, col_ind: np.ndarray, n_c: int, n_t: int
) -> list[tuple[int, int]]:
    """从完备分配中提取真实候选-轨迹匹配（剔除未匹配垫边与不可行占位边）。"""
    matches: list[tuple[int, int]] = []
    for i, j in zip(row_ind, col_ind):
        i = int(i)
        j = int(j)
        if i >= n_c or j >= n_t:
            continue
        if cost[i, j] >= _INFEASIBLE_COST:
            continue
        matches.append((i, j))
    return matches


def _any_feasible_edge(cost: np.ndarray, row: int, n_t: int) -> bool:
    return any(cost[row, j] < _INFEASIBLE_COST for j in range(n_t))


def _observation_from_candidate(candidate: BlockCandidateObservation, instance_id: str) -> BlockObservation:
    """候选 → 确认观测（top_contact_z_m 未知，高度归多目测量）。"""
    return BlockObservation(
        instance_id=instance_id,
        candidate_id=candidate.candidate_id,
        color=candidate.color,
        size_mm=candidate.size_mm,
        center_xy_m=candidate.center_xy_m,
        position_sigma_m=candidate.position_sigma_m,
        top_contact_z_m=None,
        angle_deg=candidate.angle_deg,
        region_roles=candidate.region_roles,
        evidence_ids=candidate.evidence_ids,
    )


def _track_from_candidate(candidate: BlockCandidateObservation, instance_id: str, revision: int) -> BlockTrack:
    """候选 → 新轨迹（自由方块，无固连关系）。"""
    return BlockTrack(
        instance_id=instance_id,
        color=candidate.color,
        size_mm=candidate.size_mm,
        state=TrackState.ACTIVE,
        last_center_xy_m=candidate.center_xy_m,
        position_sigma_m=candidate.position_sigma_m,
        last_angle_deg=candidate.angle_deg,
        last_seen_revision=revision,
        relation_slot_id=None,
        evidence_ids=candidate.evidence_ids,
    )


def _update_track(
    track: BlockTrack,
    candidate: BlockCandidateObservation,
    revision: int,
    *,
    board_transform: BoardTransform | None,
    fixed_instance_ids: set[str],
) -> BlockTrack:
    """确认匹配后的轨迹推进（state=active，位置/角度/版本/证据更新）。

    固连轨迹（relation_slot_id 非空或在固连提示中）与 ``_edge_cost`` 的比较基准
    一致：板基准可用（board_transform 非 None）时 ``last_center_xy_m`` 存板归一化
    坐标 ``p_board = R(θ).T @ (p_world − t)``（板动块不动则不变，见 ``BlockTrack``
    字段注释，#1331 §3）；板基准不可用时存世界系坐标（该帧按世界系比较）。
    """
    center = candidate.center_xy_m
    fixed = track.relation_slot_id is not None or track.instance_id in fixed_instance_ids
    if fixed and board_transform is not None and center is not None:
        center = _board_normalize(center, board_transform)
    return replace(
        track,
        state=TrackState.ACTIVE,
        last_center_xy_m=center,
        position_sigma_m=candidate.position_sigma_m,
        last_angle_deg=candidate.angle_deg,
        last_seen_revision=revision,
        evidence_ids=track.evidence_ids + candidate.evidence_ids,
    )


def _new_transition(candidate: BlockCandidateObservation, instance_id: str) -> ObservationTransition:
    return ObservationTransition(
        kind="new",
        scope="block",
        instance_id=instance_id,
        previous_xy_m=None,
        current_xy_m=candidate.center_xy_m,
        board_transform=None,
        evidence_ids=candidate.evidence_ids,
        reason="首次稳定观测，无合理历史轨迹可关联，生成新实例",
    )


def _confirmed_transition(kind: str, track: BlockTrack, candidate: BlockCandidateObservation) -> ObservationTransition:
    reasons = {
        "stable": "位置相对轨迹变化不显著（置信区间未排除同一位置）",
        "moved": "身份唯一且位置差相对联合不确定度显著，确认同一实例移动",
        "reappeared": "遮挡后重现且唯一关联，实例连续性由位置证据重建",
    }
    return ObservationTransition(
        kind=kind,
        scope="block",
        instance_id=track.instance_id,
        previous_xy_m=track.last_center_xy_m,
        current_xy_m=candidate.center_xy_m,
        board_transform=None,
        evidence_ids=candidate.evidence_ids,
        reason=reasons[kind],
    )


def _occluded_transition(track: BlockTrack) -> ObservationTransition:
    return ObservationTransition(
        kind="occluded",
        scope="block",
        instance_id=track.instance_id,
        previous_xy_m=track.last_center_xy_m,
        current_xy_m=None,
        board_transform=None,
        evidence_ids=track.evidence_ids,
        reason="本帧无该 (颜色, 规格) 候选，轨迹保留待重现",
    )


def _ambiguous_transition(candidate: BlockCandidateObservation) -> ObservationTransition:
    return ObservationTransition(
        kind="ambiguous",
        scope="block",
        instance_id=None,
        previous_xy_m=None,
        current_xy_m=candidate.center_xy_m,
        board_transform=None,
        evidence_ids=candidate.evidence_ids,
        reason="关联唯一性证据不足，不复用旧实例 ID",
    )


__all__ = ["AssociationPolicy", "associate_block_candidates"]
