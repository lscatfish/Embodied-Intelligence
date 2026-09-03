# SPDX-License-Identifier: Apache-2.0
"""观察域（issue #1333）：观察点配置 + 探索状态域 + 单帧评估。

文件地图：
- ``models.py`` — 探索状态域不可变值对象（RegionStatus/SemanticRegionBinding/
  BlockOnSlotRelation/ExplorationSnapshot/SceneClassification 等，import vision
  契约，不做 I/O）；
- ``sites.py`` — 观察点配置唯一真实实现（schema v2 平铺 sites、v1 启动自动升级、
  站位过滤公共函数 eligible_waypoints）；
- ``assessment.py`` — 单帧区域评估与统一场景归类（纯函数域：classify_scene_candidates
  九步归类 / assess_* 区域评估 / board_transform_from_anchors 锚点包装，复用
  estimate_board_transform 不复制拟合数学）。

``explorer.py``（ObservationExplorer 探索编排，唯一 I/O 编排者）按 #1333 目录
结构补充决议属本目录，由后续批次（W3b）接入。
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
from embodied_agent.agent.observation.models import (
    BlockOnSlotRelation,
    ExplorationFailure,
    ExplorationSnapshot,
    RegionStatus,
    RelationState,
    SceneClassification,
    SemanticRegionBinding,
)
from embodied_agent.agent.observation.sites import (
    MAIN_SITE_IDS,
    OBSERVATION_SITES_CONFIG_ITEM,
    OBSERVATION_SITES_SCHEMA_VERSION,
    ObservationSiteStore,
    eligible_waypoints,
)

__all__ = [
    "BlockOnSlotRelation",
    "ExplorationFailure",
    "ExplorationSnapshot",
    "MAIN_SITE_IDS",
    "OBSERVATION_SITES_CONFIG_ITEM",
    "OBSERVATION_SITES_SCHEMA_VERSION",
    "ObservationSiteStore",
    "RegionAssessment",
    "RegionStatus",
    "RelationState",
    "SceneClassification",
    "SemanticRegionBinding",
    "assess_block_area",
    "assess_task_card",
    "assess_tray_area",
    "board_transform_from_anchors",
    "candidates_by_color",
    "classify_scene_candidates",
    "eligible_waypoints",
]
