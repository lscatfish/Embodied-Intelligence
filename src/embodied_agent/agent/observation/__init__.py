# SPDX-License-Identifier: Apache-2.0
"""观察域（issue #1333 / #1331）：观察点配置 + 探索状态域 + 物块实体值对象 +
全局一对一关联 + 单帧评估 + 探索编排。

文件地图：
- ``models.py`` — 探索状态域与物块实体身份不可变值对象（TrackState/
  BlockCandidateObservation/BlockObservation/BlockTrack/ObservationAmbiguity/
  ObservationTransition/BlockAssociationResult + RegionStatus/
  SemanticRegionBinding/BlockOnSlotRelation/ExplorationSnapshot/SceneClassification，
  import vision 契约，不做 I/O）；
- ``association.py`` — 同色全局一对一物块关联纯算法（不确定度归一代价 +
  scipy linear_sum_assignment 全局分配 + 最优/次优代价差唯一性，AssociationPolicy
  配置注入，无 I/O/无 workspace 写入/无会话状态）；
- ``sites.py`` — 观察点配置唯一真实实现（schema v2 平铺 sites、v1 启动自动升级、
  站位过滤公共函数 eligible_waypoints）；
- ``assessment.py`` — 单帧区域评估与统一场景归类（纯函数域：classify_scene_candidates
  九步归类 / assess_* 区域评估 / board_transform_from_anchors 锚点包装 /
  candidates_by_color 像素候选分组，复用 estimate_board_transform 不复制拟合数学）；
- ``explorer.py`` — ObservationExplorer 运行时区域探索唯一 I/O 编排者（discover
  优先级遍历/空帧复拍/按角色失败计数、capture_at_current 单步采图、invalidate
  区域级失效、snapshot 会话快照查询）。
"""

from embodied_agent.agent.observation.assessment import (
    RegionAssessment,
    assess_block_area,
    assess_task_card,
    assess_tray_area,
    board_transform_from_anchors,
    candidates_by_color,
    classify_scene_candidates,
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
    ExplorationFailure,
    ExplorationSnapshot,
    ObservationAmbiguity,
    ObservationTransition,
    RegionStatus,
    RelationState,
    SceneClassification,
    SemanticRegionBinding,
    TrackState,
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
    "BlockTrack",
    "ExplorationFailure",
    "ExplorationSnapshot",
    "MAIN_SITE_IDS",
    "OBSERVATION_SITES_CONFIG_ITEM",
    "OBSERVATION_SITES_SCHEMA_VERSION",
    "ObservationAmbiguity",
    "ObservationExplorer",
    "ObservationSiteStore",
    "ObservationTransition",
    "RegionAssessment",
    "RegionStatus",
    "RelationState",
    "SceneClassification",
    "SemanticRegionBinding",
    "TrackState",
    "assess_block_area",
    "assess_task_card",
    "assess_tray_area",
    "associate_block_candidates",
    "board_transform_from_anchors",
    "candidates_by_color",
    "classify_scene_candidates",
    "eligible_waypoints",
]
