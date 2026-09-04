# SPDX-License-Identifier: Apache-2.0
"""单帧区域评估与统一场景归类（issue #1333 方案 §6/§7 + grilling 3/7 决议 4 + issue #1331 W3）。

纯函数域（#1333 目录结构补充决议）：不 I/O、不移动机器人、不拍照、不写盘——
只消费值对象与不可变 ``SceneAssessmentContext``，产出候选 → 槽/块物理解释与
区域评估。**拆开「物理类型解释」与「跨帧身份关联」**（issue #1331 W3）：

- ``classify_scene_candidates(snapshot, context)``：单帧候选 → 槽观测与物块候选
  的物理解释，输出 ``CandidateClassification``（不含实例身份；跨帧身份归
  ``association.py`` 全局一对一关联）；
- ``finalize_scene_classification(candidate_classification, association)``：合并
  关联结果（确认观测/关联歧义/块事件）与板先拟合出的板事件，产出最终
  ``SceneClassification``（含 ambiguities/transitions，供消费方按事件裁决）；
- ``match_slots_to_profile(candidates, profile)``：单帧候选对**静态托盘构型
  档案**（#1339 W1）的联合匹配，两轮法（锚点拟合 → 预测消歧 → 终拟合）产出
  六槽完整槽观测 + local→world 变换（#1339 W2 / issue #1377 bootstrap 专用；
  这是「候选→槽身份全局匹配」在 **bootstrap 语境**的唯一实现，W5 复用不得
  复制——``classify_scene_candidates`` 对本局动态基线的预测容差命中匹配是
  另一语义域（局中观察），不属重复实现）。

整板刚体拟合复用 ``calibration/board/pose.py::estimate_board_transform``
（grilling 3/7 决议 4：复用不复制——最小二乘/离群剔除/框角交叉验证数学已在
该 seam 单点实现），锚点来源/证据/RMS/唯一性在 ``CandidateClassification``
的 ``board_transform`` 上附加。

场景归类（方案 §7 九步 + 板先、块后，逐条落实于 ``classify_scene_candidates``）：
1. 读托盘基线（``context.tray_baseline``，workspace 一次性导出不可变上下文）；
   基线未建 → unresolved；
2. 基线槽经当前变换生成六槽预测位置（``BoardTransform.apply_point``）：profile +
   baseline_transform 接入（#1380/#1373 无容差路径）时预测基准 = ``match_slots_to_profile``
   对静态构型档案的局部→世界拟合——板动任意大幅预测都正确；缺省降级路径恒等
   （板跟随唯一提交路径已把基线随 M 传播，基线即最新位姿）；
3. 同色候选中心落在该色槽预测容差内 → 解释为该槽直接观测；
4. 已确认（CONFIRMED）block_on_slot 关系优先解释已占用槽：容差内方块色候选
   解释为方块标记（进 block_candidates，``region_roles`` 含 ``tray_area``），
   不再当裸槽；**ANOMALOUS 槽不按标记解释**（滑出/偏离位置不可信，issue #1331
   §七.3：被移动/ANOMALOUS 方块不得进入板锚点集合），该槽同色裸槽候选照常直接
   解释；槽无任何候选 → 由构型拟合传播补全（source=propagated，visible=False）；
5. 同色多候选不去重：槽 / 独立方块 / 方块标记各自按位置解释；
6. 不落在任何槽预测容差内的候选 → 独立方块候选（``region_roles`` 含
   ``block_area``）；身份由关联模块判定，本层不产 instance_id；
7. 无法唯一对应（同色两候选都落槽容差内、或一候选同时命中两槽容差）→
   结构化 ``ObservationAmbiguity``（不丢弃候选、不伪造确定实体），整体 unresolved；
8. 九色统一消费 ``detect_observation()`` 已解算到共同世界系的候选（tray_slots）：
   青/粉/棕同样进 tray_slots（slot_id="T_CYAN" 式缝键，永不匹配六槽基线），
   归类层按独立方块候选解释；**不再从像素 ``color_candidates`` 再造 pixel_blocks
   分支**（issue #1331 W3 删除项）——像素候选只作为原始形状/质量证据，经
   ``candidate_id`` 回链，不再生成第二个实体；
9. 颜色候选数量只记录观测事实，不直接代表实体类型。

板先、块后（issue #1331 §七）：先拟合板（直接槽 + CONFIRMED 方块标记锚点，
异常锚点剔除后重算），再输出物块候选交给关联模块在板归一化基准下判独立方块
运动；``finalize_scene_classification`` 据拟合结果生成 ``board_moved`` /
``board_inconsistent`` 板事件（先于块事件）。

unresolved / inconsistent 判据（#1333 状态语义共识 + #1331 §六）：
- unresolved = 信息不足：基线未建、真歧义（候选无法唯一对应）、锚点不足
  （< ``MIN_FIT_ANCHORS``）；板解释失败时未解释的槽色候选无法区分「板位移
  后的槽/槽上块」与「独立方块」（#1331 §七.6 不猜测）→ 不进独立块候选
  （防幽灵实体），以结构化歧义证据上报并整帧降级 unresolved；
- inconsistent = 证据矛盾：锚点数 ≥ ``MIN_FIT_ANCHORS`` 仍拟合失败——
  estimate_board_transform 贪心剔除后 inlier 不足（多数分裂/锚点几何互斥），
  或框角交叉验证不过（位置解与框角解是两个互不相容的板位姿）。锚点不足与
  几何矛盾以锚点数分界，这是本模块对二者唯一的区分判据。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from embodied_agent.agent.observation.models import (
    BLOCK_ONLY_COLORS,
    TRAY_SLOT_COLORS,
    BlockAssociationResult,
    BlockCandidateObservation,
    BlockOnSlotRelation,
    BoardMotionVerdict,
    BoardRecheckResult,
    ObservationAmbiguity,
    ObservationTransition,
    RegionStatus,
    RelationState,
    SceneClassification,
    SlotBlockConflict,
)
from embodied_agent.agent.tray_profile.models import (
    TRAY_PROFILE_SLOT_IDS,
    TrayConstellationProfile,
    TraySlotLocal,
)
from embodied_agent.calibration.board.pose import (
    BoardTransform,
    SlotObservation,
    estimate_board_transform,
    relative_transform,
)
from embodied_agent.vision.models import (
    ColorCandidate,
    ObservationSnapshot,
    TraySlotObservation,
)
from robot_protocol.block_specs import top_size_mm_for
from robot_protocol.workspace_keys import TRAY_KEY_PREFIX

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
# 基线提交（含传播补全）的最少直接槽锚点数（#1339 W2 评审 Spec-P2-1）：3 点
# 相似变换唯一解 + 1 冗余——传播槽按定义与拟合自洽，无冗余锚点时「单槽档案
# 错误」会被 5direct+1propagated 类结构掩盖（评审 Spec item3 构造性弱点收敛）；
# 直接槽 3 个（= MIN_FIT_ANCHORS 可拟合但不冗余）不提交，换观察点/合并继续。
# 未校准待 #1351 实测
TRAY_BASELINE_MIN_DIRECT_SLOTS = 4
# 板移动统计检验噪声下限（米）：完美拟合（rms=0）时 σ 退化保护；检测噪声物理底
# ~1mm。噪声模型参数，非位移幅值阈值（#1380：判定与移动幅值解耦）。未校准待 #1351
_BOARD_SIGMA_FLOOR_M = 0.001
# 板移动统计检验的角度退化尺度（米）：σ_angle(rad) = σ_position / R 的 R——
# 锚点构型尺度，由 inlier 无法得出，退化为 3×2 网格质心到角槽距离（85mm 槽距
# 下 ≈95mm）的保守取整 80mm。噪声模型参数，非角度幅值阈值（#1380）。未校准待 #1351
_BOARD_ROT_SCALE_M = 0.08
# 黑框线证据直接观测质量阈值（[0,1] 综合质量，W3 线证据）：同色槽/块冲突对中
# 恰一候选带槽线匹配证据（occlusion_evidence 非 None）且 line_quality 达到本阈
# 值 → 单帧即定为槽直接观测（#1339 W4 决议七第一优先级：构型+黑框单帧已定）。
# 未校准待 #1351 实测
SLOT_LINE_DIRECT_QUALITY_GATE = 0.5

# 可见构型锚点来源（直接可见槽 + 方块标记，方案 §7「有效构型锚点」；propagated 不算）
MATCHED_SLOT_SOURCES = frozenset({"direct_line", "direct_color", "block_marker"})


@dataclass(frozen=True)
class SceneAssessmentContext:
    """单帧评估不可变上下文（issue #1331 W3，由 ``AssemblyWorkspace.observation_context()``
    一次性导出；评估函数不接收可变 workspace 对象）。

    - tray_baseline：槽键（"T_RED" 式）→ 基线槽观测（SlotObservation，含框角建档）；
    - relations：当前生效的方块-槽位固连关系（含 ANOMALOUS，评估层自行按状态裁决）；
    - instance_colors：实例色登记（instance_id → 英文色）；
    - profile：静态构型档案（#1380/#1373，explorer 会话注入；与 baseline_transform
      同时非 None 时 classify 走无容差板先拟合路径）；
    - baseline_transform：基线 local→world 变换（workspace record 时产生并导出，
      板跟随提交时随 M 复合更新）。

    profile/baseline_transform 为 None = 未接线降级路径（恒等预测，基线即最新
    位姿）。【删除时限：#1351 联合验收后删除降级路径，生产恒非 None】
    """

    tray_baseline: tuple[tuple[str, SlotObservation], ...]
    relations: tuple[BlockOnSlotRelation, ...]
    instance_colors: tuple[tuple[str, str], ...]
    profile: TrayConstellationProfile | None = None
    baseline_transform: BoardTransform | None = None


@dataclass(frozen=True)
class CandidateClassification:
    """单帧候选物理解释（issue #1331 W3；**不含跨帧实例身份**——身份由
    ``association.associate_block_candidates`` 全局关联产生）。

    - slots：分类+传播补全后的六槽槽观测集（direct/block_marker/propagated 全来源）；
    - block_candidates：本帧物块候选（独立方块 + 槽上方块标记，region_roles 区分
      语义角色；中心/质量可缺省，candidate_id 回链原始像素候选证据）；
    - ambiguities：结构化歧义证据（已检测到候选但无法唯一解释，不丢弃不伪造）；
    - board_transform：本帧板先拟合出的整板刚体变换（锚点不足或拟合失败为 None）；
    - status/reason：本帧解释的一致性结论与人类可读原因。
    """

    slots: tuple[TraySlotObservation, ...]
    block_candidates: tuple[BlockCandidateObservation, ...]
    ambiguities: tuple[ObservationAmbiguity, ...]
    board_transform: BoardTransform | None
    status: Literal["ok", "unresolved", "inconsistent"]
    reason: str
    # 同色槽/物块候选冲突（#1339 W4 决议七）：单帧不能唯一解释、待多目高度消歧；
    # 冲突候选保留为独立块候选（不猜槽/块语义），槽留待传播补全，整帧 unresolved——
    # 消费方（step 目标确认阶段）据 conflicts 触发多目顶面探测
    conflicts: tuple[SlotBlockConflict, ...] = ()


@dataclass(frozen=True)
class ProfileSlotMatch:
    """单帧候选对静态构型的联合匹配结果（#1339 W2 / issue #1377）。

    - slots：六槽完整槽观测集（direct/block_marker 透传 + propagated 补全，
      按 ``TRAY_PROFILE_SLOT_IDS`` 序输出）；**仅 status="ok" 时承诺**——非 ok
      即不承诺槽模型（slots/matched_slot_ids 为空、board_transform=None）；
    - board_transform：局部构型系 → 世界系的整板拟合（local→world）；
    - status/reason：ok / unresolved（信息不足：锚点不足、同色双候选无法区分、
      拟合 RMS 超闸）/ inconsistent（锚点 ≥ ``MIN_FIT_ANCHORS`` 仍拟合失败：
      构型锚点与静态档案不可由同一刚体解释）；
    - matched_slot_ids：直接观测命中的槽键（direct/block_marker 来源，
      按 ``TRAY_PROFILE_SLOT_IDS`` 序）。
    """

    slots: tuple[TraySlotObservation, ...]
    board_transform: BoardTransform | None
    status: Literal["ok", "unresolved", "inconsistent"]
    reason: str
    matched_slot_ids: tuple[str, ...]


def _profile_slots_by_color(
    profile: TrayConstellationProfile,
) -> dict[str, TraySlotLocal]:
    """档案六槽按槽色索引（槽键去前缀即色名；六色档案集合已由 store 校验）。"""
    return {slot.slot_id.removeprefix(TRAY_KEY_PREFIX): slot for slot in profile.slots}


def _fit_profile_transform(
    observed: Sequence[tuple[TraySlotLocal, TraySlotObservation]],
) -> BoardTransform | None:
    """锚点对 → ``estimate_board_transform``（anchor 直接喂 profile 局部坐标，
    ``SlotObservation`` 形状兼容；local→world 变换由该拟合给出）。

    这是「候选 → 槽身份全局匹配」在 bootstrap 语境（静态构型档案）的拟合唯一
    实现（与 ``board_transform_from_anchors`` 同口径但锚侧为档案局部坐标），
    W5 复用不得复制；``classify_scene_candidates`` 对本局动态基线的预测容差
    命中匹配是另一语义域（局中观察），不属重复实现。
    """
    anchor_map = {
        local.slot_id: SlotObservation(x_m=local.x_m, y_m=local.y_m, frame_angle_deg=local.direction_deg)
        for local, _obs in observed
    }
    observed_map = {
        local.slot_id: SlotObservation(
            x_m=obs.center_xy_m[0],
            y_m=obs.center_xy_m[1],
            frame_angle_deg=obs.frame_angle_deg,
        )
        for local, obs in observed
    }
    return estimate_board_transform(observed=observed_map, anchor=anchor_map)


def _propagated_evidence_ids(
    slot_id: str, *, profile_revision: int | None, rms_residual_m: float | None
) -> tuple[str, ...]:
    """传播槽证据标签（#1339 W2 评审 Spec-P3 决议五.3 逐槽记录要求）：含档案
    revision 与终拟合 RMS；profile_revision 或 rms 缺失（降级恒等路径）时保持
    原标签（``propagated:<slot_id>``），不伪造拟合来源。"""
    if profile_revision is None or rms_residual_m is None:
        return (f"propagated:{slot_id}",)
    return (f"propagated:{slot_id}:rev{profile_revision}:rms{rms_residual_m * 1000.0:.1f}mm",)


def _propagated_slot_observation(
    local: TraySlotLocal,
    transform: BoardTransform,
    *,
    profile_revision: int | None = None,
    rms_residual_m: float | None = None,
) -> TraySlotObservation:
    """档案槽经拟合变换传播为未观测槽位（位置施加 + 方向 wrap90 折叠，施加数学
    归 ``BoardTransform.apply_slot`` 单点）。"""
    propagated = transform.apply_slot(
        SlotObservation(x_m=local.x_m, y_m=local.y_m, frame_angle_deg=local.direction_deg)
    )
    return TraySlotObservation(
        slot_id=local.slot_id,
        color=local.slot_id.removeprefix(TRAY_KEY_PREFIX),
        center_xy_m=(propagated.x_m, propagated.y_m),
        frame_angle_deg=propagated.frame_angle_deg,
        source="propagated",
        visible=False,
        line_quality=None,
        evidence_ids=_propagated_evidence_ids(
            local.slot_id, profile_revision=profile_revision, rms_residual_m=rms_residual_m
        ),
    )


def complete_slots_from_profile(
    matched: Mapping[str, TraySlotObservation],
    *,
    profile: TrayConstellationProfile,
    transform: BoardTransform,
) -> tuple[TraySlotObservation, ...]:
    """按档案槽键序输出六槽完整槽观测：命中槽透传、未命中槽经变换传播补全。

    传播构造（source="propagated"、visible=False、evidence=
    ``propagated:<slot_id>``、位置/方向经 ``BoardTransform.apply_slot`` 施加）
    的唯一实现——``match_slots_to_profile`` 输出与 explorer 合并路径的缺槽补全
    共用本单点，W5 复用不得复制。
    """
    local_by_color = _profile_slots_by_color(profile)
    slots: list[TraySlotObservation] = []
    for slot_id in TRAY_PROFILE_SLOT_IDS:
        direct = matched.get(slot_id)
        slots.append(
            direct
            if direct is not None
            else _propagated_slot_observation(
                local_by_color[slot_id.removeprefix(TRAY_KEY_PREFIX)],
                transform,
                profile_revision=profile.revision,
                rms_residual_m=transform.rms_residual_m,
            )
        )
    return tuple(slots)


def match_slots_to_profile(
    *,
    candidates: Sequence[TraySlotObservation],
    profile: TrayConstellationProfile,
) -> ProfileSlotMatch:
    """单帧候选对静态托盘构型档案的联合匹配（#1339 W2 / issue #1377，纯函数）。

    两轮法（不组合枚举、不复制拟合数学）：

    1. 候选筛选：只取 ``color in TRAY_SLOT_COLORS`` 且中心非 None 的世界候选
       （九色候选中的六槽色；青/粉/棕不参与），按色分组；
    2. 第一轮（锚点拟合）：锚点 = 每色恰一个候选的槽；唯一候选槽 <
       ``MIN_FIT_ANCHORS`` → unresolved（锚点不足）；对档案局部坐标拟合
       local→world 变换 T₀，拟合失败 → inconsistent（PROFILE_MISMATCH 或
       观测矛盾）；
    3. 第二轮（预测消歧）：T₀ 预测六槽世界位置；多候选色在
       ``SLOT_MATCH_TOLERANCE_M`` 容差内取最近者为该槽观测，两候选都在容差内
       且距离差 < 容差一半 → 该槽 ambiguous（整体降级 unresolved，不猜）；
       唯一候选色锚点同样受 T₀ 预测容差约束（容差外 = 离群候选，保留为独立
       信息不进槽模型，不污染锚点）；容差外候选一律不进 slots——本函数只产
       槽模型，独立块候选归 ``classify_scene_candidates`` 管线；
    4. 终拟合：唯一候选槽 + 消歧成功槽重拟合 T₁；拟合失败 → inconsistent；
       RMS > ``TRAY_RMS_GATE_M`` → unresolved（拟合 RMS 超闸）；
    5. 输出 slots：命中槽透传候选观测（保留 source/line_quality/
       occlusion_evidence/evidence_ids），未命中槽经 T₁ 传播（source=
       propagated、visible=False；补全构造单点见 ``complete_slots_from_profile``）。
       候选不区分来源——direct/direct_line/block_marker 均可作锚点与命中槽
       （block_marker = 已确认固连方块标记中心，残盘/复检后手场景）。

    anchor 直接喂 profile 局部坐标（``SlotObservation`` 形状兼容），local→world
    变换由 ``estimate_board_transform`` 拟合给出——本函数是「候选→槽身份全局
    匹配」在 bootstrap 语境（静态构型档案）的唯一实现，W5 复用不得复制；
    ``classify_scene_candidates`` 对本局动态基线的预测容差命中匹配是另一语义
    域（局中观察），不属重复实现。
    """
    by_color = _profile_slots_by_color(profile)
    grouped: dict[str, list[TraySlotObservation]] = {}
    for obs in candidates:
        if obs.color in TRAY_SLOT_COLORS and obs.center_xy_m is not None:
            grouped.setdefault(obs.color, []).append(obs)

    # 第一轮：唯一候选色锚点（按 TRAY_PROFILE_SLOT_IDS 序，拟合输入确定序）
    unique_anchors: dict[str, TraySlotObservation] = {}
    for slot_id in TRAY_PROFILE_SLOT_IDS:
        entries = grouped.get(slot_id.removeprefix(TRAY_KEY_PREFIX), ())
        if len(entries) == 1:
            unique_anchors[slot_id.removeprefix(TRAY_KEY_PREFIX)] = entries[0]
    if len(unique_anchors) < MIN_FIT_ANCHORS:
        return ProfileSlotMatch(
            slots=(),
            board_transform=None,
            status="unresolved",
            reason=f"锚点不足：唯一候选槽仅 {len(unique_anchors)} 个（< {MIN_FIT_ANCHORS}）",
            matched_slot_ids=(),
        )
    first_pass = _fit_profile_transform([(by_color[color], obs) for color, obs in unique_anchors.items()])
    if first_pass is None:
        return ProfileSlotMatch(
            slots=(),
            board_transform=None,
            status="inconsistent",
            reason=f"构型锚点与静态档案不可由同一刚体解释（PROFILE_MISMATCH 或观测矛盾；锚点 {len(unique_anchors)} 个）",
            matched_slot_ids=(),
        )

    # 第二轮：T₀ 预测消歧。matched[color] = 该色直接命中槽的候选观测；
    # 唯一候选色锚点同样受预测容差约束（容差外 = 离群候选，不入锚点）
    matched: dict[str, TraySlotObservation] = {}
    for slot_id in TRAY_PROFILE_SLOT_IDS:
        color = slot_id.removeprefix(TRAY_KEY_PREFIX)
        local = by_color.get(color)
        entries = grouped.get(color, ())
        if local is None or not entries:
            continue
        predicted = first_pass.apply_point(local.x_m, local.y_m)
        distances = [
            math.hypot(obs.center_xy_m[0] - predicted[0], obs.center_xy_m[1] - predicted[1]) for obs in entries
        ]
        within = sorted(
            ((distance, obs) for distance, obs in zip(distances, entries) if distance <= SLOT_MATCH_TOLERANCE_M),
            key=lambda entry: entry[0],
        )
        if not within:
            continue  # 全员容差外：独立信息，不进槽模型
        if len(within) > 1 and within[1][0] - within[0][0] < SLOT_MATCH_TOLERANCE_M / 2.0:
            # 同色双候选都在容差内且距离差 < 容差一半：无法区分，不猜
            return ProfileSlotMatch(
                slots=(),
                board_transform=None,
                status="unresolved",
                reason=f"{slot_id} 同色 {len(within)} 候选都在预测容差内且距离差 < 容差一半，无法区分（不猜）",
                matched_slot_ids=(),
            )
        matched[color] = within[0][1]

    if len(matched) < MIN_FIT_ANCHORS:
        return ProfileSlotMatch(
            slots=(),
            board_transform=None,
            status="unresolved",
            reason=f"锚点不足：消歧后可用锚点仅 {len(matched)} 个（< {MIN_FIT_ANCHORS}）",
            matched_slot_ids=(),
        )
    final_fit = _fit_profile_transform([(by_color[color], obs) for color, obs in matched.items()])
    if final_fit is None:
        return ProfileSlotMatch(
            slots=(),
            board_transform=None,
            status="inconsistent",
            reason=f"消歧后锚点仍不可由同一刚体解释（PROFILE_MISMATCH 或观测矛盾；锚点 {len(matched)} 个）",
            matched_slot_ids=(),
        )
    if final_fit.rms_residual_m > TRAY_RMS_GATE_M:
        return ProfileSlotMatch(
            slots=(),
            board_transform=None,
            status="unresolved",
            reason=f"拟合 RMS {final_fit.rms_residual_m * 1000.0:.1f}mm 超闸（> {TRAY_RMS_GATE_M * 1000.0:.0f}mm）",
            matched_slot_ids=(),
        )

    # 输出：命中槽透传 + 未命中槽经 T₁ 传播（补全构造单点），按档案槽键序六槽完整
    matched_by_id = {by_color[color].slot_id: obs for color, obs in matched.items()}
    return ProfileSlotMatch(
        slots=complete_slots_from_profile(matched_by_id, profile=profile, transform=final_fit),
        board_transform=final_fit,
        status="ok",
        reason="",
        matched_slot_ids=tuple(slot_id for slot_id in TRAY_PROFILE_SLOT_IDS if slot_id in matched_by_id),
    )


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


def board_motion_verdict(transform: BoardTransform, *, confidence: float = 3.0) -> bool:
    """板移动统计显著性检验（#1380）：平移或旋转超出拟合不确定度 confidence 倍。

    σ_position = max(rms_residual_m / sqrt(inlier_count), _BOARD_SIGMA_FLOOR_M)；
    σ_angle = σ_position / R（R = 锚点构型尺度，由 inlier 无法得出——退化为
    σ_position / _BOARD_ROT_SCALE_M，弧度口径经 degrees 换算为度后比较）。返回
    True = 显著移动（BOARD_MOVED）。

    显著性与移动幅值解耦（#1380 验收：无固定 5mm/25mm/1° 位移阈值）——拟合
    不确定度大（锚点少/残差大）时同样的位移更难判显著，噪声小（多锚点精拟合）
    时亚毫米位移也可判显著。判据常量未校准待 #1351 实测。
    """
    sigma_position = (
        max(transform.rms_residual_m / math.sqrt(transform.inlier_count), _BOARD_SIGMA_FLOOR_M)
        if transform.inlier_count > 0
        else _BOARD_SIGMA_FLOOR_M
    )
    sigma_angle_deg = math.degrees(sigma_position / _BOARD_ROT_SCALE_M)
    return math.hypot(transform.dx_m, transform.dy_m) > confidence * sigma_position or (
        abs(transform.rotation_deg) > confidence * sigma_angle_deg
    )


def candidates_by_color(candidates: Sequence[ColorCandidate]) -> dict[str, tuple[ColorCandidate, ...]]:
    """平铺颜色候选按英文色名分组（保持插入序）。

    九色物理候选统一走世界系（tray_slots）；classify_scene_candidates 已不再消费
    本分组（issue #1331 W3 删除像素块分支后仅剩外部像素候选消费方使用）。
    """
    grouped: dict[str, list[ColorCandidate]] = {}
    for candidate in candidates:
        grouped.setdefault(candidate.color, []).append(candidate)
    return {color: tuple(items) for color, items in grouped.items()}


@dataclass(frozen=True)
class _BoardModelEntry:
    """板模型入路产物（classify 私有值对象，#1380/#1373）。

    - predicted：六槽预测位置（无容差路径 = T₀ 施加档案局部槽；降级 = 恒等基线）；
    - anchor_side：槽解释锚点侧（无容差路径 = 档案局部槽；降级 = 基线槽）；
    - profile_locals：档案局部槽（仅无容差路径非 None，传播补全消费）；
    - first_frame：match 的局部→世界拟合 T₀（仅 match ok 时非 None）；
    - match_failure：档案联合匹配失败的整帧降级结论（status, reason）。
    """

    predicted: dict[str, tuple[float, float]]
    anchor_side: dict[str, SlotObservation]
    profile_locals: dict[str, TraySlotLocal] | None
    first_frame: BoardTransform | None
    match_failure: tuple[Literal["unresolved", "inconsistent"], str] | None


def _board_model_entry(
    *,
    baseline: Mapping[str, SlotObservation],
    context: SceneAssessmentContext,
    tray_slots: Sequence[TraySlotObservation],
) -> _BoardModelEntry:
    """§7 步骤 2 板模型入路（#1380/#1373）。

    profile + baseline_transform 在场 → 无容差板先拟合（``match_slots_to_profile``
    锚点 = 档案局部坐标，板动任意大幅都能拟合 local→world T₀），预测 = T₀ 施加
    档案局部槽——预测不受槽匹配容差限制；缺省（含档案联合匹配失败）→ 恒等降级
    （基线 = 最新提交位姿），锚点侧 = 基线槽。档案联合匹配失败（锚点不足/矛盾）→
    match_failure（整帧降级结论，§7.6 语义保留，不猜测）。
    """
    if context.profile is None or context.baseline_transform is None:
        current = _current_board_transform()
        return _BoardModelEntry(
            predicted={slot_id: current.apply_point(slot.x_m, slot.y_m) for slot_id, slot in baseline.items()},
            anchor_side=dict(baseline),
            profile_locals=None,
            first_frame=None,
            match_failure=None,
        )
    match = match_slots_to_profile(candidates=tray_slots, profile=context.profile)
    if match.status != "ok" or match.board_transform is None:
        current = _current_board_transform()
        return _BoardModelEntry(
            predicted={slot_id: current.apply_point(slot.x_m, slot.y_m) for slot_id, slot in baseline.items()},
            anchor_side=dict(baseline),
            profile_locals=None,
            first_frame=None,
            match_failure=(
                "inconsistent" if match.status == "inconsistent" else "unresolved",
                f"板解释失败（档案联合匹配 {match.status}）：{match.reason}",
            ),
        )
    profile_locals = {local.slot_id: local for local in context.profile.slots}
    first_frame = match.board_transform
    return _BoardModelEntry(
        predicted={slot_id: first_frame.apply_point(local.x_m, local.y_m) for slot_id, local in profile_locals.items()},
        anchor_side={
            slot_id: SlotObservation(x_m=local.x_m, y_m=local.y_m, frame_angle_deg=local.direction_deg)
            for slot_id, local in profile_locals.items()
        },
        profile_locals=profile_locals,
        first_frame=first_frame,
        match_failure=None,
    )


def _scan_slot_hits(
    tray_slots: Sequence[TraySlotObservation],
    predicted: Mapping[str, tuple[float, float]],
) -> tuple[dict[int, str], set[int], list[str]]:
    """§7 步骤 7 预扫：候选落入槽预测容差的登记；一候选命中两槽容差 = 真歧义。"""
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
    return hit_slot, ambiguous, problems


def _interpret_slots(
    *,
    baseline: Mapping[str, SlotObservation],
    anchor_side: Mapping[str, SlotObservation],
    tray_slots: Sequence[TraySlotObservation],
    hit_slot: Mapping[int, str],
    ambiguous: set[int],
    confirmed_relations: Sequence[BlockOnSlotRelation],
    instance_colors: Mapping[str, str],
    snapshot: ObservationSnapshot,
    slot_model_trusted: bool,
) -> tuple[
    dict[str, TraySlotObservation],
    list[BlockCandidateObservation],
    set[int],
    list[tuple[SlotObservation, SlotObservation]],
    set[int],
    list[str],
    list[SlotBlockConflict],
]:
    """§7 步骤 3/4/5 槽解释与关系标记循环（锚点侧随板模型路径切换）。

    返回 (slot_outputs, marker_candidates, consumed, anchors, ambiguous, problems,
    conflicts)：ambiguous 为入参集合的演进（槽模型不可信时的容差内同色多候选
    歧义并入），problems 为本块新增问题（按槽序），conflicts 为同色槽/块候选
    冲突（#1339 W4 决议七，槽模型可信时产出，待多目高度消歧）；锚点对 =
    (锚点侧槽, 直接观测/方块标记中心)，无容差路径锚点侧 = 档案局部槽
    （marker 增强终拟合的输入）。
    """
    slot_outputs: dict[str, TraySlotObservation] = {}
    marker_candidates: list[BlockCandidateObservation] = []
    consumed: set[int] = set()
    anchors: list[tuple[SlotObservation, SlotObservation]] = []
    problems: list[str] = []
    conflicts: list[SlotBlockConflict] = []

    for slot_id in baseline:
        slot_color = slot_id.removeprefix(TRAY_KEY_PREFIX)
        anchor_slot = anchor_side[slot_id]
        in_tol = [
            (index, obs)
            for index, obs in enumerate(tray_slots)
            if index not in ambiguous and hit_slot.get(index) == slot_id
        ]
        relations = [rel for rel in confirmed_relations if rel.slot_id == slot_id]

        # §7 步骤 4：已确认 block_on_slot 关系优先解释已占用槽——方块标记先于裸槽解释
        # （anomalous 槽不按标记解释，见 confirmed_relations 过滤：滑出/偏离位置不可信）
        marker_entries: list[tuple[int, TraySlotObservation]] = []
        if relations:
            relation = relations[0]  # 同槽多条生效关系取首条（数据异常场景，不在此裁决）
            block_color = instance_colors.get(relation.instance_id)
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

        if len(marker_entries) > 1:
            # 标记多候选（已确认关系槽上多同色标记）：非本票同色槽/块冲突场景，
            # 维持结构化歧义（不猜哪个标记是关联块）
            ambiguous.update(index for index, _ in marker_entries)
            problems.append(f"{slot_id} 容差内出现 {len(marker_entries)} 个方块标记候选，无法唯一对应")
            continue  # 该槽不猜：留待传播补全；歧义候选进结构化歧义，不产出确定实体

        if len(direct_entries) > 1:
            if slot_model_trusted:
                # #1339 W4 决议七：按比赛场景解释为「同色槽 + 同色物块」——先试
                # 黑框线证据单帧即定（构型+黑框 = 决议七第一优先级），不能即定则
                # 产出 SlotBlockConflict 待多目高度消歧（高度能分离才完成分类）
                black_entries = [
                    entry
                    for entry in direct_entries
                    if entry[1].occlusion_evidence is not None
                    and entry[1].line_quality is not None
                    and entry[1].line_quality >= SLOT_LINE_DIRECT_QUALITY_GATE
                ]
                if len(black_entries) == 1:
                    # 单帧即定：带黑框候选 = 槽直接观测，另一候选保留为独立块候选
                    direct_index, direct_obs = black_entries[0]
                    consumed.add(direct_index)
                    slot_outputs[slot_id] = direct_obs
                    anchors.append(
                        (
                            anchor_slot,
                            SlotObservation(
                                x_m=direct_obs.center_xy_m[0],
                                y_m=direct_obs.center_xy_m[1],
                                frame_angle_deg=direct_obs.frame_angle_deg,
                            ),
                        )
                    )
                    continue
                # 黑框不足以区分（零候选带证据或多候选带证据）：产冲突证据，
                # 槽保持 propagated 补全、两候选保留为独立块候选（沿用 #1331
                # 不猜测语义——不产确定实体），消费方（step）据 conflicts 触发多目
                candidate_ids = tuple(
                    pid for pid in (_pixel_candidate_id(snapshot, index) for index, _ in direct_entries) if pid
                )
                conflicts.append(
                    SlotBlockConflict(
                        color=slot_color,
                        slot_id=slot_id,
                        candidate_ids=candidate_ids,
                        reason=f"同色双候选均在 {slot_id} 预测容差内，单帧无法区分槽/物块",
                        evidence_ids=candidate_ids,
                    )
                )
                problems.append(
                    f"{slot_id} 同色 {len(direct_entries)} 候选均在预测容差内（黑框不足以区分），"
                    "单帧无法区分槽/物块——待多目高度消歧"
                )
                continue  # 槽不猜：留待传播补全；冲突候选保留为独立块候选
            ambiguous.update(index for index, _ in direct_entries)
            problems.append(f"{slot_id} 容差内出现 {len(direct_entries)} 个同色槽候选，无法唯一对应")
            continue  # 槽模型不可信（板解释失败）：维持结构化歧义，不产冲突

        direct = direct_entries[0] if direct_entries else None
        marker = marker_entries[0] if marker_entries else None
        if marker is not None:
            marker_index, marker_obs = marker
            consumed.add(marker_index)
            marker_candidates.append(
                BlockCandidateObservation(
                    candidate_id=_pixel_candidate_id(snapshot, marker_index),
                    color=marker_obs.color,
                    size_mm=top_size_mm_for(marker_obs.color),
                    center_xy_m=marker_obs.center_xy_m,
                    position_sigma_m=None,
                    angle_deg=marker_obs.frame_angle_deg,
                    detection_quality=None,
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
                    anchor_slot,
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
                    anchor_slot,
                    SlotObservation(x_m=marker_obs.center_xy_m[0], y_m=marker_obs.center_xy_m[1], frame_angle_deg=None),
                )
            )
        # 无任何可见解释的槽：留待拟合后传播补全（调用方统一处理）
    return slot_outputs, marker_candidates, consumed, anchors, ambiguous, problems, conflicts


def _propagate_missing_slots(
    *,
    baseline: Mapping[str, SlotObservation],
    slot_outputs: dict[str, TraySlotObservation],
    profile_locals: Mapping[str, TraySlotLocal] | None,
    frame_fit: BoardTransform | None,
    profile_revision: int | None = None,
) -> None:
    """传播补全：无直接/标记解释的槽经板模型变换预测；无板模型时退恒等（降级
    旧语义）。就地补写 ``slot_outputs`` 至六槽完整（无容差路径经传播构造单点
    ``_propagated_slot_observation``，缺测槽到**新位姿**而非恒等回基线，#1373）。"""
    for slot_id, base_slot in baseline.items():
        if slot_id in slot_outputs:
            continue
        if profile_locals is not None and frame_fit is not None:
            slot_outputs[slot_id] = _propagated_slot_observation(
                profile_locals[slot_id],
                frame_fit,
                profile_revision=profile_revision,
                rms_residual_m=frame_fit.rms_residual_m,
            )
            continue
        fallback = frame_fit if frame_fit is not None else _current_board_transform()
        propagated = fallback.apply_slot(base_slot)
        slot_outputs[slot_id] = TraySlotObservation(
            slot_id=slot_id,
            color=slot_id.removeprefix(TRAY_KEY_PREFIX),
            center_xy_m=(propagated.x_m, propagated.y_m),
            frame_angle_deg=propagated.frame_angle_deg,
            source="propagated",
            visible=False,
            line_quality=None,
            evidence_ids=_propagated_evidence_ids(slot_id, profile_revision=None, rms_residual_m=None),
        )


def _collect_independent_candidates(
    *,
    snapshot: ObservationSnapshot,
    tray_slots: Sequence[TraySlotObservation],
    consumed: set[int],
    ambiguous: set[int],
    board_model_failed: bool,
) -> tuple[list[BlockCandidateObservation], list[tuple[int, TraySlotObservation]]]:
    """§7 步骤 5/6/8：未被槽/标记解释的世界系候选 → 独立方块候选（九色统一，
    不去重；身份归关联模块；像素候选只经 candidate_id 回链，不造第二实体）。

    board_model_failed（板解释失败：锚点不足/拟合失败/档案联合匹配失败）时槽色
    候选改入 board_unexplained（#1331 §七.6：板自身锚点不足不能区分板动和块动，
    不猜测——防幽灵方块实体，保留为结构化歧义证据）；纯块色（青/粉/棕）永不
    对应基线槽，照常按独立方块解释。
    """
    independent_candidates: list[BlockCandidateObservation] = []
    board_unexplained: list[tuple[int, TraySlotObservation]] = []
    for index, obs in enumerate(tray_slots):
        if index in consumed or index in ambiguous:
            continue
        if board_model_failed and obs.color in TRAY_SLOT_COLORS:
            board_unexplained.append((index, obs))
            continue
        independent_candidates.append(
            BlockCandidateObservation(
                candidate_id=_pixel_candidate_id(snapshot, index),
                color=obs.color,
                size_mm=top_size_mm_for(obs.color),
                center_xy_m=obs.center_xy_m,
                position_sigma_m=None,
                angle_deg=obs.frame_angle_deg,
                detection_quality=None,
                region_roles=("block_area",),
                evidence_ids=(f"world_candidate:{obs.slot_id}",),
            )
        )
    return independent_candidates, board_unexplained


def classify_scene_candidates(
    *,
    snapshot: ObservationSnapshot,
    context: SceneAssessmentContext,
) -> CandidateClassification:
    """单帧候选 → 槽/块物理解释统一归类（方案 §7 九步；板先、块后，九步落点见
    模块 docstring）。

    - snapshot：detect_observation 产出的原始采图快照（tray_slots 为已解算到共同
      世界系的九色候选；color_candidates 像素候选仅作质量证据，经 candidate_id
      回链，不再生成第二个实体）。
    - context：workspace 一次性导出的不可变评估上下文（profile/baseline_transform
      同时非 None 时走 #1380/#1373 无容差路径，见下）。

    无容差板先拟合（#1380/#1373）：context.profile 与 context.baseline_transform
    同时在场时，先 ``match_slots_to_profile`` 对静态构型档案拟合局部→世界变换
    T₀（锚点 = 档案局部坐标，板动任意大幅都能拟合），六槽预测 = T₀ 施加档案局部
    槽——预测不受槽匹配容差限制；终拟合（直接槽 + 方块标记混合锚点，锚 = 档案
    局部）得 T_frame，``board_transform`` = ``relative_transform(T_frame,
    baseline_transform)``（本帧相对基线的板变换）。档案联合匹配失败（锚点不足/
    矛盾）→ 板解释失败路径（§7.6 语义保留），整帧按 match.status 降级。缺省
    降级路径（profile/baseline_transform 任一为 None）保持恒等预测行为。

    输出六槽完整槽观测集 + 物块候选（BlockCandidateObservation，无实例身份）+
    结构化歧义 + 板先拟合变换 + 三态结论。托盘整体移动不归本函数恢复——那是板
    跟随链路（BoardPoseFollower → follow_board → commit_board_follow）的职责，
    本函数把拟合结果如实记录并由 finalize 产出 board_moved 板事件。
    """
    baseline = {slot_id: slot for slot_id, slot in context.tray_baseline}
    if not baseline:
        # §7 步骤 1：基线未建，无从生成槽预测，诚实声明而非猜测
        return CandidateClassification(
            slots=(),
            block_candidates=(),
            ambiguities=(),
            board_transform=None,
            status="unresolved",
            reason="托盘基线未建，无法进行槽/块归类",
        )

    # 已确认固连关系（ANOMALOUS 不入标记锚点：滑出/偏离位置不可信，#1331 §七.3）
    confirmed_relations = tuple(rel for rel in context.relations if rel.state is RelationState.CONFIRMED)
    instance_colors = dict(context.instance_colors)
    tray_slots = snapshot.tray_slots

    # §7 步骤 2：板模型入路（无容差板先拟合 / 恒等降级，见 _board_model_entry）
    entry = _board_model_entry(baseline=baseline, context=context, tray_slots=tray_slots)

    # §7 步骤 7 预扫 → 步骤 3/4/5 槽解释与关系标记
    hit_slot, ambiguous, problems = _scan_slot_hits(tray_slots, entry.predicted)
    slot_outputs, marker_candidates, consumed, anchors, ambiguous, interpret_problems, interpret_conflicts = (
        _interpret_slots(
            baseline=baseline,
            anchor_side=entry.anchor_side,
            tray_slots=tray_slots,
            hit_slot=hit_slot,
            ambiguous=ambiguous,
            confirmed_relations=confirmed_relations,
            instance_colors=instance_colors,
            snapshot=snapshot,
            # 槽模型可信 = 板拟合入路有效（无容差路径档案联合匹配成功、降级路径
            # 恒等在位）：可信时才产 #1339 W4 冲突（待多目高度消歧）；板解释失败
            # 时槽预测不可信，维持结构化歧义（§7.6 不猜测）
            slot_model_trusted=entry.match_failure is None,
        )
    )
    problems.extend(interpret_problems)

    # 板先拟合（§6 + #1331 §七.1）：直接槽 + 方块标记的混合锚点；失败判据见模块
    # docstring。档案联合匹配失败时不再对锚点二次拟合——板模型恒为失败（§7.6）
    fitted = None if entry.match_failure is not None else board_transform_from_anchors(anchors)
    # 锚点 ≥ MIN_FIT_ANCHORS 仍拟合失败 = 几何矛盾（区别于锚点不足）
    fit_contradicted = entry.match_failure is None and fitted is None and len(anchors) >= MIN_FIT_ANCHORS
    # 无容差路径关系增强终拟合：classify 锚点拟合失败或锚点不足时退回 T₀
    # （match 已证明该拟合，classify 锚点贫乏不推翻它）
    if entry.first_frame is not None and not fit_contradicted:
        frame_fit = fitted if fitted is not None else entry.first_frame
    else:
        frame_fit = fitted

    # 传播补全 + 独立块候选与歧义
    _propagate_missing_slots(
        baseline=baseline,
        slot_outputs=slot_outputs,
        profile_locals=entry.profile_locals,
        frame_fit=frame_fit,
        profile_revision=context.profile.revision if context.profile is not None else None,
    )
    independent_candidates, board_unexplained = _collect_independent_candidates(
        snapshot=snapshot,
        tray_slots=tray_slots,
        consumed=consumed,
        ambiguous=ambiguous,
        board_model_failed=frame_fit is None or fit_contradicted,
    )

    if board_unexplained:
        if entry.match_failure is not None:
            failure = "档案联合匹配失败"
        elif len(anchors) < MIN_FIT_ANCHORS:
            failure = "锚点不足"
        else:
            failure = "拟合失败"
        problems.append(f"板解释失败（{failure}）：{len(board_unexplained)} 个槽色候选无法区分板位移与独立方块，不猜测")

    block_candidates_out = tuple(marker_candidates + independent_candidates)
    slots_out = tuple(slot_outputs[slot_id] for slot_id in baseline)  # 按基线序输出（六槽完整）
    ambiguities_out = _build_ambiguities(snapshot, tray_slots, ambiguous, entry.predicted) + tuple(
        _board_unexplained_ambiguities(snapshot, board_unexplained)
    )
    conflicts_out = tuple(interpret_conflicts)

    # 输出板变换：无容差路径 = T_frame 相对基线的变换 M（板动事件/关联归一化的
    # 消费口径）；降级路径 = 基线锚点拟合（天然相对基线）；矛盾/失败 = None
    if entry.first_frame is not None and frame_fit is not None and not fit_contradicted:
        board_transform_out: BoardTransform | None = relative_transform(frame_fit, context.baseline_transform)
    else:
        board_transform_out = fitted if entry.match_failure is None else None

    # inconsistent 优先于 unresolved 上报：几何矛盾毒化整帧构型（传播不可信），
    # 局部歧义只影响个别槽的解释
    if fit_contradicted:
        return CandidateClassification(
            slots=slots_out,
            block_candidates=block_candidates_out,
            ambiguities=ambiguities_out,
            board_transform=None,
            status="inconsistent",
            reason=f"锚点 {len(anchors)} 个仍拟合失败：位置/框角互不相容（几何矛盾），整板构型不可信",
            conflicts=conflicts_out,
        )
    if entry.match_failure is not None:
        # 档案联合匹配失败：整帧按 match.status 降级（§7.6 语义保留，不猜测）
        return CandidateClassification(
            slots=slots_out,
            block_candidates=block_candidates_out,
            ambiguities=ambiguities_out,
            board_transform=None,
            status=entry.match_failure[0],
            reason="；".join(part for part in (entry.match_failure[1], *problems) if part),
            conflicts=conflicts_out,
        )
    if problems:
        return CandidateClassification(
            slots=slots_out,
            block_candidates=block_candidates_out,
            ambiguities=ambiguities_out,
            board_transform=board_transform_out,
            status="unresolved",
            reason="；".join(problems),
            conflicts=conflicts_out,
        )
    return CandidateClassification(
        slots=slots_out,
        block_candidates=block_candidates_out,
        ambiguities=ambiguities_out,
        board_transform=board_transform_out,
        status="ok",
        reason="",
        conflicts=conflicts_out,
    )


def finalize_scene_classification(
    candidate_classification: CandidateClassification,
    association: BlockAssociationResult,
) -> SceneClassification:
    """合并候选物理解释与跨帧关联结果，产出最终 ``SceneClassification``（issue #1331 W3）。

    - blocks = 关联确认观测（带实例身份）；歧义候选不产出确定实体；
    - ambiguities = 归类歧义 + 关联歧义合流（全部保留，不丢弃）；
    - transitions = 板事件（板先拟合产物，board_moved/board_inconsistent）+ 块事件
      （关联产物），板先、块后同一帧可多事件共存；
    - status/reason：归类结论为主；关联歧义存在时整帧降级 unresolved（信息不足）。
    """
    board_events: list[ObservationTransition] = []
    transform = candidate_classification.board_transform
    if transform is not None and board_motion_verdict(transform):
        board_events.append(
            ObservationTransition(
                kind="board_moved",
                scope="tray",
                instance_id=None,
                previous_xy_m=None,
                current_xy_m=None,
                board_transform=transform,
                evidence_ids=(),
                reason="板锚点拟合出显著刚体变换（拟合不确定度检验，#1380），由工作区原子提交基线传播",
            )
        )
    if candidate_classification.status == "inconsistent":
        board_events.append(
            ObservationTransition(
                kind="board_inconsistent",
                scope="scene",
                instance_id=None,
                previous_xy_m=None,
                current_xy_m=None,
                board_transform=None,
                evidence_ids=(),
                reason=candidate_classification.reason or "锚点无法由一个刚体模型解释，板状态不可信",
            )
        )

    ambiguities = candidate_classification.ambiguities + association.ambiguities
    status = candidate_classification.status
    reason = candidate_classification.reason
    if association.ambiguities and status == "ok":
        status = "unresolved"
        reasons = [
            part
            for part in (reason, f"关联歧义 {len(association.ambiguities)} 项（候选无法唯一关联，不复用旧 ID）")
            if part
        ]
        reason = "；".join(reasons)

    return SceneClassification(
        slots=candidate_classification.slots,
        blocks=association.observations,
        status=status,
        reason=reason,
        board_transform=candidate_classification.board_transform,
        ambiguities=ambiguities,
        transitions=tuple(board_events) + association.transitions,
        conflicts=candidate_classification.conflicts,
    )


def recheck_board_state(
    classification: SceneClassification,
    *,
    baseline_transform: BoardTransform | None,
) -> BoardRecheckResult:
    """单帧板状态三态复核（#1380，W6 放置前复核消费）。

    判定树：classification.status=inconsistent → INCONSISTENT；无拟合
    （board_transform=None，锚点不足/矛盾不可信）→ INCONSISTENT；有拟合 →
    ``board_motion_verdict(M)`` 显著 → MOVED（携带相对基线变换 M），否则
    UNCHANGED。M（classification.board_transform）已是相对基线口径（无容差
    路径经 ``relative_transform``、降级路径锚点即基线），判定直接检验之；
    baseline_transform 由调用方从 ``workspace.board_baseline_transform()``
    取出对齐基线版本（W6 消费面锚点，不参与本判定）。
    """
    if classification.status == "inconsistent":
        return BoardRecheckResult(
            verdict=BoardMotionVerdict.INCONSISTENT,
            transform=None,
            reason=classification.reason or "板锚点无法由一个刚体模型解释，板状态不可信",
        )
    transform = classification.board_transform
    if transform is None:
        return BoardRecheckResult(
            verdict=BoardMotionVerdict.INCONSISTENT,
            transform=None,
            reason="本帧无板拟合（锚点不足或档案联合匹配失败），板状态不可信",
        )
    if board_motion_verdict(transform):
        return BoardRecheckResult(
            verdict=BoardMotionVerdict.MOVED,
            transform=transform,
            reason="板锚点拟合出相对基线的显著刚体变换（板整体移动）",
        )
    return BoardRecheckResult(
        verdict=BoardMotionVerdict.UNCHANGED,
        transform=None,
        reason="板相对基线无显著移动（拟合不确定度检验未过显著闸）",
    )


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

    判据：有效构型锚点（直接观测 + 方块标记，只数 ``TRAY_SLOT_COLORS`` 槽——
    ``T_CYAN`` 式纯块色世界候选即使 source 是 direct_color 也不算托盘区锚点）
    数 ≥ ``TRAY_CONFIRM_MIN_MATCHED_SLOTS`` 且拟合 RMS ≤ ``TRAY_RMS_GATE_M``
    → confirmed；有部分槽证据 → candidate；零锚点 → unresolved（锚点不足，
    单帧零候选不作负语义结论）；归类结论 inconsistent（几何矛盾）→
    inconsistent；RMS 超闸只降级 candidate 不判矛盾（拟合已剔除离群，幸存
    RMS 是噪声不是互斥证据）。classification 为 None 时直接评估快照槽观测
    （无基线拟合可用，不校验 RMS）。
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
    matched = sum(1 for slot in slots if slot.source in MATCHED_SLOT_SOURCES and slot.color in TRAY_SLOT_COLORS)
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
    classification 为 None 时快照不再携带块观测（issue #1331 W1），本路径无
    实体可评估 → unresolved。
    """
    site = (snapshot.site_id,)
    # classification 为 None 时快照不再携带块观测（ObservationSnapshot.blocks 已删除，
    # issue #1331 W1）——无槽位排除校验的块证据归关联/评估后置链路，本路径无实体可评估
    blocks = classification.blocks if classification is not None else ()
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


def _pixel_candidate_id(snapshot: ObservationSnapshot, world_index: int) -> str:
    """世界系候选回链原始像素候选 candidate_id（issue #1331 §2，禁止消费方各自拼 ID）。

    生产路径（``vision.service.fuse_tray_slots``）对每个像素候选融合出一槽（不丢弃、
    保序），托盘点下 ``tray_slots`` 与 ``color_candidates`` 按索引一一对应；数量
    不符（如非托盘点/测试手构帧）时回链为空串，不强行拼接。
    """
    if world_index < len(snapshot.color_candidates):
        candidate_id = snapshot.color_candidates[world_index].candidate_id
        if candidate_id is not None:
            return candidate_id
    return ""


def _board_unexplained_ambiguities(
    snapshot: ObservationSnapshot,
    unexplained: Sequence[tuple[int, TraySlotObservation]],
) -> tuple[ObservationAmbiguity, ...]:
    """板解释失败时槽色候选的结构化歧义证据（#1331 §四.4/§七.6）。

    候选已检测到但板锚点不足/拟合失败，无法唯一解释为「板位移后的槽/槽上块」
    或「独立方块」——不丢弃候选、不伪造确定实体（不进 block_candidates），
    possible_slot_ids 留空（候选未命中任何槽预测容差，无法对应具体槽）。
    """
    ambiguities: list[ObservationAmbiguity] = []
    for index, obs in unexplained:
        candidate_id = _pixel_candidate_id(snapshot, index)
        ambiguities.append(
            ObservationAmbiguity(
                candidate_ids=(candidate_id,) if candidate_id else (),
                possible_instance_ids=(),
                possible_slot_ids=(),
                reason=f"{obs.color} 候选未命中任何槽预测容差且板解释失败，无法区分板位移与独立方块（不猜测）",
                evidence_ids=(candidate_id,) if candidate_id else (f"world:{obs.slot_id}",),
            )
        )
    return tuple(ambiguities)


def _build_ambiguities(
    snapshot: ObservationSnapshot,
    tray_slots: Sequence[TraySlotObservation],
    ambiguous: set[int],
    predicted: dict[str, tuple[float, float]],
) -> tuple[ObservationAmbiguity, ...]:
    """为歧义候选生成结构化歧义证据（issue #1331 §四：不丢弃候选、不伪造确定实体）。

    每条歧义候选一条 ``ObservationAmbiguity``：candidate_ids 回链像素候选
    （可空），possible_slot_ids 记录其命中的槽预测集，reason 给出人类可读原因。
    """
    ambiguities: list[ObservationAmbiguity] = []
    for index in sorted(ambiguous):
        obs = tray_slots[index]
        candidate_id = _pixel_candidate_id(snapshot, index)
        hits = [
            slot_id
            for slot_id, center in predicted.items()
            if math.hypot(obs.center_xy_m[0] - center[0], obs.center_xy_m[1] - center[1]) <= SLOT_MATCH_TOLERANCE_M
        ]
        if len(hits) > 1:
            reason = f"{obs.color} 候选同时命中 {len(hits)} 个槽预测容差，无法唯一对应"
        else:
            reason = f"{obs.color} 候选落入 {hits[0]} 槽容差但出现同色多候选，无法唯一对应"
        ambiguities.append(
            ObservationAmbiguity(
                candidate_ids=(candidate_id,) if candidate_id else (),
                possible_instance_ids=(),
                possible_slot_ids=tuple(hits),
                reason=reason,
                evidence_ids=(candidate_id,) if candidate_id else (f"world:{obs.slot_id}",),
            )
        )
    return tuple(ambiguities)


def _current_board_transform() -> BoardTransform:
    """降级路径的最新整板变换：恒等（profile/baseline_transform 未接线的过渡路径）。

    板跟随唯一提交路径（commit_board_follow）已把托盘基线随 M 传播，恒等即
    「基线 = 最新提交位姿」；profile + baseline_transform 接线后 classify 走
    无容差板先拟合（见 ``classify_scene_candidates``），本恒等仅剩降级路径消费
    （【删除时限：#1351 联合验收后降级路径整体删除】）。
    """
    return BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=0.0, inlier_count=0, rms_residual_m=0.0)


__all__ = [
    "BLOCK_ONLY_COLORS",
    "CandidateClassification",
    "MATCHED_SLOT_SOURCES",
    "MIN_FIT_ANCHORS",
    "ProfileSlotMatch",
    "RegionAssessment",
    "SLOT_LINE_DIRECT_QUALITY_GATE",
    "SLOT_MATCH_TOLERANCE_M",
    "SceneAssessmentContext",
    "TRAY_BASELINE_MIN_DIRECT_SLOTS",
    "TRAY_CONFIRM_MIN_MATCHED_SLOTS",
    "TRAY_RMS_GATE_M",
    "TRAY_SLOT_COLORS",
    "assess_block_area",
    "assess_task_card",
    "assess_tray_area",
    "board_motion_verdict",
    "board_transform_from_anchors",
    "candidates_by_color",
    "classify_scene_candidates",
    "complete_slots_from_profile",
    "finalize_scene_classification",
    "match_slots_to_profile",
    "recheck_board_state",
]
