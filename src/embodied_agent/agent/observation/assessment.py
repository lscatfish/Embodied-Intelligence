# SPDX-License-Identifier: Apache-2.0
"""单帧区域评估与统一场景归类（issue #1333 方案 §6/§7 + grilling 3/7 决议 4）。

纯函数域（#1333 目录结构补充决议）：不 I/O、不移动机器人、不拍照、不写盘——
只消费值对象与 ``AssemblyWorkspace`` 公开接口，产出候选 → 槽/块实体解释与区域
评估。整板刚体拟合复用 ``calibration/board/pose.py::estimate_board_transform``
（grilling 3/7 决议 4：复用不复制——最小二乘/离群剔除/框角交叉验证数学已在
该 seam 单点实现），锚点来源/证据/RMS/唯一性在 ``SceneClassification`` 上附加。

场景归类（方案 §7 九步，逐条落实于 ``classify_scene_candidates``）：
1. 读托盘基线（``workspace.tray_constellation``）与最新整板变换（本批探索快照
   尚无变换字段，恒等——板跟随唯一提交路径已把基线随 M 传播，基线即最新位姿）；
   基线未建 → unresolved；
2. 基线槽经当前变换生成六槽预测位置（``BoardTransform.apply_point``）；
3. 同色候选中心落在该色槽预测容差内 → 解释为该槽直接观测；
4. 生效 block_on_slot 关系优先解释已占用槽：容差内方块色候选解释为方块标记
   （进 blocks，``region_roles`` 含 ``tray_area``，evidence 注明 block_marker），
   不再当裸槽；槽无任何候选 → 由构型拟合传播补全（source=propagated，
   visible=False）；
5. 同色多候选不去重：槽 / 独立方块 / 方块标记各自按位置解释；
6. 不落在任何槽预测容差内的候选 → 独立方块（实例关联三级：固连关系反查 →
   快照既有一致者 → 稳定帧内 ID，未关联在 evidence 注明）；
7. 无法唯一对应（同色两候选都落槽容差内、或一候选同时命中两槽容差）→
   unresolved；
8. 青/粉/棕（CYAN/PINK/BROWN）只进物块候选（托盘基线只有六槽色，结构上
   永不匹配槽）；
9. 颜色候选数量 0/1/2 只记录观测事实（落进 slots/blocks 结构），不直接代表
   实体类型。

unresolved / inconsistent 判据（#1333 状态语义共识）：
- unresolved = 信息不足：基线未建、真歧义（候选无法唯一对应）、锚点不足
  （< ``MIN_FIT_ANCHORS``）；
- inconsistent = 证据矛盾：锚点数 ≥ ``MIN_FIT_ANCHORS`` 仍拟合失败——
  estimate_board_transform 贪心剔除后 inlier 不足（多数分裂/锚点几何互斥），
  或框角交叉验证不过（位置解与框角解是两个互不相容的板位姿）。锚点不足与
  几何矛盾以锚点数分界，这是本模块对二者唯一的区分判据。
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from embodied_agent.agent.observation.models import (
    RegionStatus,
    RelationState,
    SceneClassification,
)
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.calibration.board.pose import (
    BoardTransform,
    SlotObservation,
    estimate_board_transform,
)
from embodied_agent.vision.models import (
    BlockObservation,
    ColorCandidate,
    ObservationSnapshot,
    TraySlotObservation,
)
from robot_protocol.block_specs import top_size_mm_for
from robot_protocol.colors import ZH_TO_EN
from robot_protocol.workspace_keys import TRAY_KEY_PREFIX, constellation_key

# ─── 判据常量（全部未经实体数据校准，#1333 黑框线评估纪律；生产闸值待 #1351 实测） ───

# 候选与槽预测位置的匹配容差（米）：检测噪声数 mm 之上、槽距 85mm 的半间距
# 之下（口径对齐板跟随裁决容差 _FOLLOW_SELECT_TOLERANCE_M，未校准）
SLOT_MATCH_TOLERANCE_M = 0.02
# 整板拟合最少锚点数：与 estimate_board_transform 默认 min_inliers 一致
# （两点相似变换有无穷多解，三点起唯一）；少于它只判「锚点不足」不判矛盾
MIN_FIT_ANCHORS = 3
# 托盘区确认的最低匹配槽数（直接观测 + 方块标记，方案 §7「有效构型锚点」口径；未校准）
TRAY_CONFIRM_MIN_MATCHED_SLOTS = 4
# 托盘区确认的拟合 RMS 可接受阈值（米，未校准）：超闸不确认（降级 candidate），
# 但拟合已剔除离群、RMS 只反映幸存锚点噪声，不构成矛盾故不判 inconsistent
TRAY_RMS_GATE_M = 0.01
# 像素域候选按正方形顶面解释的质量闸（ColorCandidate.quality 由检测器正方形门
# 裕度派生；未校准，None = 无质量信息不拦）
SQUARE_QUALITY_GATE = 0.5

# 青/粉/棕只进物块候选（#1333 九色分工：三色 28mm 块不对应任何托盘槽）
BLOCK_ONLY_COLORS = frozenset({"CYAN", "PINK", "BROWN"})
# 托盘槽色 = 九色减去纯块色（托盘六槽基线只含这六色）
TRAY_SLOT_COLORS = frozenset(ZH_TO_EN.values()) - BLOCK_ONLY_COLORS

# 可见构型锚点来源（直接可见槽 + 方块标记，方案 §7「有效构型锚点」；propagated 不算）
_MATCHED_SLOT_SOURCES = frozenset({"direct_line", "direct_color", "block_marker"})


def board_transform_from_anchors(
    anchors: Sequence[tuple[SlotObservation, SlotObservation]],
) -> BoardTransform | None:
    """把带来源的锚点对包装成 ``estimate_board_transform`` 入参并调用（grilling 3/7 决议 4）。

    anchors 元素 = (基线锚 q_i, 当前观测 p_i)，两种合法来源：
    - 直接可见槽：基线槽位 vs 当前槽观测（观测侧可带框角，参与框角交叉验证）；
    - 已确认 block_on_slot 方块标记：基线槽位 vs 当前方块中心——已确认方块只
      提供中心不提供托盘框角（方案 §6），观测侧 frame_angle_deg 须为 None。

    返回拟合出的整板刚体变换（含 inlier/RMS 证据）；锚点数不足
    （< ``MIN_FIT_ANCHORS``）或拟合失败（几何矛盾/框角交叉验证不过，判据见
    模块 docstring）返回 None。拟合数学不复刻，全部在 board_pose seam 单点。
    """
    if len(anchors) < MIN_FIT_ANCHORS:
        return None
    # 键语义无关（estimate_board_transform 内部只用键对齐锚点与观测），按序号合成
    anchor_map = {f"anchor_{index}": pair[0] for index, pair in enumerate(anchors)}
    observed_map = {f"anchor_{index}": pair[1] for index, pair in enumerate(anchors)}
    return estimate_board_transform(observed=observed_map, anchor=anchor_map)


def classify_scene_candidates(
    *,
    color_candidates: Mapping[str, Sequence[ColorCandidate]],
    tray_slots: Sequence[TraySlotObservation],
    workspace: AssemblyWorkspace,
    snapshot: ObservationSnapshot,
) -> SceneClassification:
    """单帧候选 → 槽/块实体统一归类（方案 §7 九步；九步落点见模块 docstring）。

    - color_candidates：像素域候选（按英文色名分组）——只用于纯块色（青/粉/棕）
      的物块候选与正方形质量门；槽色像素候选由 detect 解算世界坐标后经
      tray_slots 进入归类（像素计数不直接代表实体类型，§7 步骤 9）。
    - tray_slots：detect_observation 产出的世界系直接观测（direct_line/direct_color）。
    - workspace：只消费公开接口（tray_constellation/relations_for_slot/
      relation_for_block/placement_of/current_exploration）。
    - snapshot：拍帧上下文（site_id 帧内 ID、blocks 既有实例一致性关联）。

    输出六槽完整槽观测集（direct/block_marker/propagated）+ blocks（独立方块与
    方块标记）+ 三态结论；托盘整体移动（观测全部偏离预测）不归本函数恢复——
    那是板跟随链路（BoardPoseFollower → follow_board → commit_board_follow）
    的职责，本函数把偏离如实记录为未匹配候选与 propagated 槽。
    """
    baseline = workspace.tray_constellation()
    if not baseline:
        # §7 步骤 1：基线未建，无从生成槽预测，诚实声明而非猜测
        return SceneClassification(slots=(), blocks=(), status="unresolved", reason="托盘基线未建，无法进行槽/块归类")

    # §7 步骤 2：六槽预测位置 = 基线锚点经当前整板变换（本批恒等，见 _current_board_transform）
    current = _current_board_transform()
    predicted = {slot_id: current.apply_point(slot.x_m, slot.y_m) for slot_id, slot in baseline.items()}

    # §7 步骤 7（先扫一遍命中情况）：候选落入槽容差的登记；一候选命中两槽容差 = 真歧义
    hit_slot: dict[int, str] = {}
    ambiguous: set[int] = set()
    problems: list[str] = []
    for index, obs in enumerate(tray_slots):
        hits = [
            slot_id
            for slot_id, center in predicted.items()
            if math.hypot(obs.center_xy_m[0] - center[0], obs.center_xy_m[1] - center[1]) <= SLOT_MATCH_TOLERANCE_M
        ]
        if len(hits) > 1:
            ambiguous.add(index)
            problems.append(f"{obs.color} 候选同时命中 {len(hits)} 个槽预测容差（{'/'.join(hits)}），无法唯一对应")
        elif hits:
            hit_slot[index] = hits[0]

    slot_outputs: dict[str, TraySlotObservation] = {}
    marker_blocks: list[BlockObservation] = []
    consumed: set[int] = set()
    anchors: list[tuple[SlotObservation, SlotObservation]] = []

    for slot_id, base_slot in baseline.items():
        slot_color = slot_id.removeprefix(TRAY_KEY_PREFIX)
        in_tol = [
            (index, obs)
            for index, obs in enumerate(tray_slots)
            if index not in ambiguous and hit_slot.get(index) == slot_id
        ]
        relations = [
            relation
            for relation in workspace.relations_for_slot(slot_id)
            if relation.state in (RelationState.CONFIRMED, RelationState.ANOMALOUS)
        ]

        # §7 步骤 4：生效 block_on_slot 关系优先解释已占用槽——方块标记先于裸槽解释
        marker_entries: list[tuple[int, TraySlotObservation]] = []
        if relations:
            relation = relations[0]  # 同槽多条生效关系取首条（数据异常场景，不在此裁决）
            block_color = _registered_block_color(workspace, relation.instance_id)
            if block_color is None:
                # 实例色未登记：槽位关系在场，容差内全部候选按方块标记解释（evidence 注明）
                marker_entries = in_tol
            else:
                marker_entries = [(index, obs) for index, obs in in_tol if obs.color == block_color]
        marker_indexes = {index for index, _ in marker_entries}
        # 槽自身颜色的候选 = 裸槽直接观测（未被标记解释占用者）；同色两候选都落容差 → 真歧义
        direct_entries = [
            (index, obs) for index, obs in in_tol if index not in marker_indexes and obs.color == slot_color
        ]

        if len(marker_entries) > 1 or len(direct_entries) > 1:
            ambiguous.update(index for index, _ in marker_entries + direct_entries)
            problems.append(
                f"{slot_id} 容差内出现 {len(marker_entries)} 个方块标记候选 / {len(direct_entries)} 个同色槽候选，无法唯一对应"
            )
            continue  # 该槽不猜：留待传播补全；歧义候选既不进 slots 也不进 blocks

        direct = direct_entries[0] if direct_entries else None
        marker = marker_entries[0] if marker_entries else None
        if marker is not None:
            marker_index, marker_obs = marker
            consumed.add(marker_index)
            marker_blocks.append(
                BlockObservation(
                    instance_id=relations[0].instance_id,
                    color=marker_obs.color,
                    size_mm=top_size_mm_for(marker_obs.color),
                    center_xy_m=marker_obs.center_xy_m,
                    top_contact_z_m=None,
                    angle_deg=marker_obs.frame_angle_deg,
                    region_roles=("tray_area",),
                    evidence_ids=(f"block_marker:{slot_id}",),
                )
            )
        if direct is not None:
            direct_index, direct_obs = direct
            consumed.add(direct_index)
            # 直接观测透传（槽位/来源/质量证据归 detect_observation）
            slot_outputs[slot_id] = direct_obs
            anchors.append(
                (
                    base_slot,
                    SlotObservation(
                        x_m=direct_obs.center_xy_m[0],
                        y_m=direct_obs.center_xy_m[1],
                        frame_angle_deg=direct_obs.frame_angle_deg,
                    ),
                )
            )
        elif marker is not None:
            # 槽由方块标记间接观测（§7 步骤 4）：标记中心即槽位证据，不带托盘框角
            _, marker_obs = marker
            slot_outputs[slot_id] = TraySlotObservation(
                slot_id=slot_id,
                color=slot_color,
                center_xy_m=marker_obs.center_xy_m,
                frame_angle_deg=None,
                source="block_marker",
                visible=True,
                line_quality=None,
                evidence_ids=(f"block_marker:{relations[0].instance_id}",),
            )
            anchors.append(
                (
                    base_slot,
                    SlotObservation(x_m=marker_obs.center_xy_m[0], y_m=marker_obs.center_xy_m[1], frame_angle_deg=None),
                )
            )
        # 无任何可见解释的槽：留待拟合后传播补全（下方统一处理）

    # 本帧锚点拟合（§6）：直接槽 + 方块标记的混合锚点；失败判据见模块 docstring
    fitted = board_transform_from_anchors(anchors)

    # 传播补全：无直接/标记解释的槽经拟合变换（无拟合时经当前变换=恒等）预测
    for slot_id, base_slot in baseline.items():
        if slot_id in slot_outputs:
            continue
        propagated = (fitted if fitted is not None else current).apply_slot(base_slot)
        slot_outputs[slot_id] = TraySlotObservation(
            slot_id=slot_id,
            color=slot_id.removeprefix(TRAY_KEY_PREFIX),
            center_xy_m=(propagated.x_m, propagated.y_m),
            frame_angle_deg=propagated.frame_angle_deg,
            source="propagated",
            visible=False,
            line_quality=None,
            evidence_ids=(f"propagated:{slot_id}",),
        )

    # §7 步骤 5/6：未被槽/标记解释的世界系候选 → 独立方块（不去重，各自解释）
    independent_blocks: list[BlockObservation] = []
    for index, obs in enumerate(tray_slots):
        if index in consumed or index in ambiguous:
            continue
        instance_id, evidence = _associate_instance(workspace, snapshot, obs.color)
        independent_blocks.append(
            BlockObservation(
                instance_id=instance_id,
                color=obs.color,
                size_mm=top_size_mm_for(obs.color),
                center_xy_m=obs.center_xy_m,
                top_contact_z_m=None,
                angle_deg=obs.frame_angle_deg,
                region_roles=("block_area",),
                evidence_ids=evidence,
            )
        )

    # §7 步骤 8：纯块色像素候选 → 物块候选（世界坐标未解算，解算归多目/相机模型）
    pixel_blocks: list[BlockObservation] = []
    for color, candidates in color_candidates.items():
        if color not in BLOCK_ONLY_COLORS:
            continue
        for candidate in candidates:
            if candidate.quality is not None and candidate.quality < SQUARE_QUALITY_GATE:
                continue
            instance_id, evidence = _associate_instance(workspace, snapshot, color)
            pixel_blocks.append(
                BlockObservation(
                    instance_id=instance_id,
                    color=color,
                    size_mm=top_size_mm_for(color),
                    center_xy_m=None,
                    top_contact_z_m=None,
                    angle_deg=candidate.angle_deg,
                    region_roles=("block_area",),
                    evidence_ids=evidence
                    + (f"candidate_px:{candidate.center_px[0]:.0f},{candidate.center_px[1]:.0f}",),
                )
            )

    slots_out = tuple(slot_outputs[slot_id] for slot_id in baseline)  # 按基线序输出（六槽完整）
    blocks_out = tuple(marker_blocks + independent_blocks + pixel_blocks)

    # inconsistent 优先于 unresolved 上报：几何矛盾毒化整帧构型（传播不可信），
    # 局部歧义只影响个别槽的解释
    if len(anchors) >= MIN_FIT_ANCHORS and fitted is None:
        return SceneClassification(
            slots=slots_out,
            blocks=blocks_out,
            status="inconsistent",
            reason=f"锚点 {len(anchors)} 个仍拟合失败：位置/框角互不相容（几何矛盾），整板构型不可信",
        )
    if problems:
        return SceneClassification(slots=slots_out, blocks=blocks_out, status="unresolved", reason="；".join(problems))
    return SceneClassification(slots=slots_out, blocks=blocks_out, status="ok", reason="", board_transform=fitted)


@dataclass(frozen=True)
class RegionAssessment:
    """单帧区域评估结论（纯评估值对象； explorer 消费后落 SemanticRegionBinding）。"""

    role: str
    status: RegionStatus
    confidence: float | None
    reason: str
    site_ids: tuple[str, ...] = ()


def assess_tray_area(
    snapshot: ObservationSnapshot, classification: SceneClassification | None = None
) -> RegionAssessment:
    """托盘区单帧评估（自适应证据闸，非固定帧数）。

    判据：有效构型锚点（直接观测 + 方块标记）数 ≥ ``TRAY_CONFIRM_MIN_MATCHED_SLOTS``
    且拟合 RMS ≤ ``TRAY_RMS_GATE_M`` → confirmed；有部分槽证据 → candidate；
    零锚点 → unresolved（锚点不足，单帧零候选不作负语义结论）；归类结论
    inconsistent（几何矛盾）→ inconsistent；RMS 超闸只降级 candidate 不判矛盾
    （拟合已剔除离群，幸存 RMS 是噪声不是互斥证据）。classification 为 None 时
    直接评估快照槽观测（无基线拟合可用，不校验 RMS）。
    """
    site = (snapshot.site_id,)
    if classification is not None and classification.status == "inconsistent":
        return RegionAssessment(
            role="tray_area",
            status=RegionStatus.INCONSISTENT,
            confidence=None,
            reason=classification.reason or "整板构型几何矛盾",
            site_ids=site,
        )
    if classification is not None and classification.status == "unresolved":
        return RegionAssessment(
            role="tray_area",
            status=RegionStatus.UNRESOLVED,
            confidence=None,
            reason=classification.reason or "槽/块归类未决",
            site_ids=site,
        )

    slots = classification.slots if classification is not None else snapshot.tray_slots
    matched = sum(1 for slot in slots if slot.source in _MATCHED_SLOT_SOURCES)
    confidence = matched / len(slots) if slots else None
    if matched >= TRAY_CONFIRM_MIN_MATCHED_SLOTS:
        transform = classification.board_transform if classification is not None else None
        if transform is not None and transform.rms_residual_m > TRAY_RMS_GATE_M:
            return RegionAssessment(
                role="tray_area",
                status=RegionStatus.CANDIDATE,
                confidence=confidence,
                reason=f"六槽构型匹配 {matched} 个，但拟合 RMS {transform.rms_residual_m * 1000.0:.1f}mm 超可接受阈值",
                site_ids=site,
            )
        return RegionAssessment(
            role="tray_area",
            status=RegionStatus.CONFIRMED,
            confidence=confidence,
            reason=f"六槽构型匹配 {matched} 个（直接观测 + 方块标记），拟合一致",
            site_ids=site,
        )
    if matched >= 1:
        return RegionAssessment(
            role="tray_area",
            status=RegionStatus.CANDIDATE,
            confidence=confidence,
            reason=f"部分槽证据（{matched} 个有效构型锚点），不足以确认",
            site_ids=site,
        )
    return RegionAssessment(
        role="tray_area",
        status=RegionStatus.UNRESOLVED,
        confidence=None,
        reason="锚点不足（0 个可见槽/方块标记；单帧零候选不作负语义结论）",
        site_ids=site,
    )


def assess_block_area(
    snapshot: ObservationSnapshot, classification: SceneClassification | None = None
) -> RegionAssessment:
    """物块区单帧评估。

    判据：独立方形顶面候选存在且归类一致（候选均不落槽预测容差 = 与已知槽位
    排除关系成立，分类阶段已保证）→ confirmed；有独立候选但归类未决/矛盾 →
    candidate（块解释可信度打折，不作矛盾升级）；无候选 → unresolved（单帧零
    候选不作负语义结论——可能是遮挡/曝光/漏检/暂空，不返回 inconsistent）。
    classification 为 None 时直接评估快照块观测（无槽位排除校验 → 最高 candidate）。
    """
    site = (snapshot.site_id,)
    blocks = classification.blocks if classification is not None else snapshot.blocks
    independents = [block for block in blocks if "block_area" in block.region_roles]
    if not independents:
        return RegionAssessment(
            role="block_area",
            status=RegionStatus.UNRESOLVED,
            confidence=None,
            reason="本帧无独立方形顶面候选（单帧零候选不作负语义结论）",
            site_ids=site,
        )
    if classification is None:
        return RegionAssessment(
            role="block_area",
            status=RegionStatus.CANDIDATE,
            confidence=None,
            reason=f"独立方块候选 {len(independents)} 个（未经槽位排除校验）",
            site_ids=site,
        )
    if classification.status == "ok":
        return RegionAssessment(
            role="block_area",
            status=RegionStatus.CONFIRMED,
            confidence=None,
            reason=f"独立方块候选 {len(independents)} 个，与已知槽位排除关系成立",
            site_ids=site,
        )
    return RegionAssessment(
        role="block_area",
        status=RegionStatus.CANDIDATE,
        confidence=None,
        reason=f"独立方块候选 {len(independents)} 个，但场景归类 {classification.status}（{classification.reason}）",
        site_ids=site,
    )


def assess_task_card(
    snapshot: ObservationSnapshot, *, expected_task: Literal["task_card_1", "task_card_2"]
) -> RegionAssessment:
    """任务卡区单帧评估（阶段专用预检门控，#1333 任务卡预检共识）。

    判据：预检通过（可见/完整/清晰/可解析且匹配当前阶段）→ confirmed；预检
    失败（字段不满足，含未预检）→ unresolved（换点/补拍，不作负语义结论）；
    预检结果与阶段要求不一致（卡可见可读但不是当前阶段目标卡）→ inconsistent。
    质量字段先于阶段匹配判定：不可见的卡其 matches 判定不可靠，归预检失败。
    """
    site = (snapshot.site_id,)
    precheck = snapshot.task_card_precheck
    if precheck is None:
        return RegionAssessment(
            role=expected_task,
            status=RegionStatus.UNRESOLVED,
            confidence=None,
            reason="任务卡预检未执行",
            site_ids=site,
        )
    if not (precheck.visible and precheck.complete and precheck.readable and precheck.parseable):
        issues = "；".join(precheck.issues) if precheck.issues else precheck.reason
        return RegionAssessment(
            role=expected_task,
            status=RegionStatus.UNRESOLVED,
            confidence=None,
            reason=f"任务卡预检失败：{issues or '可见性/完整性/清晰度/可解析性不满足'}",
            site_ids=site,
        )
    if not precheck.matches_expected_task:
        return RegionAssessment(
            role=expected_task,
            status=RegionStatus.INCONSISTENT,
            confidence=None,
            reason="预检结果与当前阶段要求不一致（可见卡不是本阶段目标卡）",
            site_ids=site,
        )
    return RegionAssessment(
        role=expected_task,
        status=RegionStatus.CONFIRMED,
        confidence=None,
        reason="任务卡预检通过（可见/完整/清晰/可解析且匹配当前阶段）",
        site_ids=site,
    )


def _current_board_transform() -> BoardTransform:
    """最新整板变换：本批探索快照（ExplorationSnapshot）尚无变换字段，恒等。

    板跟随唯一提交路径（commit_board_follow）已把托盘基线随 M 传播，恒等即
    「基线 = 最新提交位姿」；后续批次在快照接入变换字段后改从
    ``workspace.current_exploration()`` 读取。
    """
    return BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=0.0, inlier_count=0, rms_residual_m=0.0)


def _registered_block_color(workspace: AssemblyWorkspace, instance_id: str) -> str | None:
    """实例已登记颜色（英文）：经当前探索快照实体反查（publish_exploration 登记侧）。"""
    exploration = workspace.current_exploration()
    if exploration is None:
        return None
    for entity in exploration.entities:
        if isinstance(entity, BlockObservation) and entity.instance_id == instance_id:
            return entity.color
    return None


def _associate_instance(
    workspace: AssemblyWorkspace, snapshot: ObservationSnapshot, color: str
) -> tuple[str, tuple[str, ...]]:
    """独立方块候选的实例关联（§7 步骤 6 三级）：返回 (instance_id, evidence_ids)。

    1. 固连关系反查：该色已关联实例（placement_of → 槽 → 生效关系）——候选在
       槽预测容差之外出现即其关联实例的滑出证据；
    2. 快照既有一致者：本帧 detect 侧同色块观测的 instance_id；
    3. 稳定帧内 ID：f"{site_id}:{color}"，evidence 注明未关联。
    """
    tray_color_zh = workspace.placement_of(color)
    if tray_color_zh is not None:
        slot_id = constellation_key("tray", tray_color_zh)
        for relation in workspace.relations_for_slot(slot_id):
            if relation.state in (RelationState.CONFIRMED, RelationState.ANOMALOUS):
                return relation.instance_id, (f"relation:{relation.instance_id}", f"outside_slot:{slot_id}")
    for block in snapshot.blocks:
        if block.color == color:
            return block.instance_id, (f"snapshot_entity:{block.instance_id}",)
    return f"{snapshot.site_id}:{color}", ("未关联",)


def candidates_by_color(
    candidates: Iterable[ColorCandidate],
) -> dict[str, tuple[ColorCandidate, ...]]:
    """像素候选按英文色名分组（保持插入序）——``classify_scene_candidates``
    的 ``color_candidates`` 入参组装器（探索编排消费）。

    W3b-A 按 #1333 技术规范先行补入；并行批次 W3b-B1 如重复落同名实现，
    合并时保留任一份即可（同签名纯函数，无行为差异）。
    """
    grouped: dict[str, list[ColorCandidate]] = {}
    for candidate in candidates:
        grouped.setdefault(candidate.color, []).append(candidate)
    return {color: tuple(group) for color, group in grouped.items()}


__all__ = [
    "BLOCK_ONLY_COLORS",
    "MIN_FIT_ANCHORS",
    "RegionAssessment",
    "SLOT_MATCH_TOLERANCE_M",
    "SQUARE_QUALITY_GATE",
    "TRAY_CONFIRM_MIN_MATCHED_SLOTS",
    "TRAY_RMS_GATE_M",
    "TRAY_SLOT_COLORS",
    "assess_block_area",
    "assess_task_card",
    "assess_tray_area",
    "board_transform_from_anchors",
    "candidates_by_color",
    "classify_scene_candidates",
]
