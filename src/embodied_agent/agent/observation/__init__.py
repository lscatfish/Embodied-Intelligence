# SPDX-License-Identifier: Apache-2.0
"""观察域（issue #1333 / #1331）：观察点配置 + 探索状态域 + 物块实体值对象 +
全局一对一关联 + 单帧评估 + 探索编排。

文件地图：
- ``models.py`` — 探索状态域与物块实体身份不可变值对象（TrackState/
  BlockCandidateObservation/BlockObservation/BlockTrack/ObservationAmbiguity/
  SlotBlockConflict（#1339 W4 同色槽/物块候选冲突，待多目高度消歧）/
  ObservationTransition/BlockAssociationResult + RegionStatus/
  SemanticRegionBinding/BlockOnSlotRelation/ExplorationSnapshot/SceneClassification +
  TrayBaselineSubmission 六槽基线提交包（#1339 W2：explorer 产出、workspace
  校验消费）+ BoardMotionVerdict/BoardRecheckResult 板移动三态（#1380，
  recheck_board_state 纯函数入口在 assessment），import vision 契约，不做 I/O）；
- ``association.py`` — 同色全局一对一物块关联纯算法（不确定度归一代价 +
  scipy linear_sum_assignment 全局分配 + 最优/次优代价差唯一性，AssociationPolicy
  配置注入，无 I/O/无 workspace 写入/无会话状态）；
- ``sites.py`` — 观察点配置唯一真实实现（schema v2 平铺 sites、v1 启动自动升级、
  站位过滤公共函数 eligible_waypoints）；
- ``assessment.py`` — 单帧区域评估与统一场景归类（纯函数域：classify_scene_candidates
  板先归类产出候选解释——profile+baseline_transform 在场时走 #1380/#1373 无容差
  板先拟合（match_slots_to_profile 档案锚点 + 关系增强终拟合 + relative_transform
  相对基线 M）、缺省恒等降级 + finalize_scene_classification 合并关联/板事件
  （board_moved 判定 = board_motion_verdict 统计显著性检验，无固定位移阈值）+
  recheck_board_state 板移动三态复核（W6 消费）+ assess_* 区域评估 +
  board_transform_from_anchors 锚点包装 + match_slots_to_profile 候选对静态构型
  档案两轮法联合匹配 + complete_slots_from_profile 六槽补全构造单点（#1339 W2
  bootstrap 专用，「候选→槽身份全局匹配」在 bootstrap 语境的唯一实现——classify
  对动态基线的容差命中匹配是另一语义域）；拆开物理类型解释与跨帧身份关联，
  issue #1331 W3）；
- ``explorer.py`` — ObservationExplorer 运行时区域探索唯一 I/O 编排者（discover
  遍历至确认 / bootstrap_tray 开局六槽基线多观察点重合锚点合并（#1339 W2，配
  tray_baseline_submission 提交包查询）/ survey 遍历全部观察点全局关联合并 /
  observe_at_current 单帧完整观察管线（会话档案缓存注入 classify、发布快照携带
  finalize 场景分类供 #1373 直消费）/ capture_at_current 只采原始帧 /
  invalidate 区域级失效 / invalidate_instances 局部实例失效 / snapshot 会话快照
  查询，会话实例轨迹跨观察位延续）。
"""

from embodied_agent.agent.observation.assessment import (
    CandidateClassification,
    ProfileSlotMatch,
    RegionAssessment,
    SceneAssessmentContext,
    assess_block_area,
    assess_task_card,
    assess_tray_area,
    board_motion_verdict,
    board_transform_from_anchors,
    candidates_by_color,
    classify_scene_candidates,
    finalize_scene_classification,
    match_slots_to_profile,
    recheck_board_state,
)
from embodied_agent.agent.observation.association import (
    AssociationPolicy,
    associate_block_candidates,
)
from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.observation.models import (
    BlockAssociationResult,
    BlockCandidateObservation,
    BlockObservation,
    BlockOnSlotRelation,
    BlockTrack,
    BoardMotionVerdict,
    BoardRecheckResult,
    ExplorationFailure,
    ExplorationSnapshot,
    ObservationAmbiguity,
    ObservationTransition,
    RegionStatus,
    RelationState,
    SceneClassification,
    SemanticRegionBinding,
    SlotBlockConflict,
    TrackState,
    TrayBaselineSubmission,
)
from embodied_agent.agent.observation.sites import (
    AREA_CANDIDATE_ROLES,
    MAIN_SITE_IDS,
    OBSERVATION_SITES_CONFIG_ITEM,
    OBSERVATION_SITES_SCHEMA_VERSION,
    ObservationSiteStore,
    eligible_waypoints,
)

__all__ = [
    "AREA_CANDIDATE_ROLES",
    "AssociationPolicy",
    "BlockAssociationResult",
    "BlockCandidateObservation",
    "BlockObservation",
    "BlockOnSlotRelation",
    "BoardMotionVerdict",
    "BoardRecheckResult",
    "BlockTrack",
    "CandidateClassification",
    "ExplorationFailure",
    "ExplorationSnapshot",
    "MAIN_SITE_IDS",
    "OBSERVATION_SITES_CONFIG_ITEM",
    "OBSERVATION_SITES_SCHEMA_VERSION",
    "ObservationAmbiguity",
    "ObservationExplorer",
    "ObservationSiteStore",
    "ObservationTransition",
    "ProfileSlotMatch",
    "RegionAssessment",
    "RegionStatus",
    "RelationState",
    "SceneAssessmentContext",
    "SceneClassification",
    "SemanticRegionBinding",
    "SlotBlockConflict",
    "TrackState",
    "TrayBaselineSubmission",
    "assess_block_area",
    "assess_task_card",
    "assess_tray_area",
    "associate_block_candidates",
    "board_motion_verdict",
    "board_transform_from_anchors",
    "candidates_by_color",
    "classify_scene_candidates",
    "eligible_waypoints",
    "finalize_scene_classification",
    "match_slots_to_profile",
    "recheck_board_state",
]
