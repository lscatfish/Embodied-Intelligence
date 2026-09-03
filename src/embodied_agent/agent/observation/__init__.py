# SPDX-License-Identifier: Apache-2.0
"""观察域（issue #1333）：观察点配置 + 探索状态域。

文件地图：
- ``models.py`` — 探索状态域不可变值对象（RegionStatus/SemanticRegionBinding/
  BlockOnSlotRelation/ExplorationSnapshot 等，import vision 契约，不做 I/O）；
- ``sites.py`` — 观察点配置唯一真实实现（schema v2 平铺 sites、v1 启动自动升级、
  站位过滤公共函数 eligible_waypoints）。

``explorer.py``（ObservationExplorer 探索编排）与 ``assessment.py``（单帧评估）按
#1333 目录结构补充决议属本目录，由后续批次（W3/W3b）接入。
"""

from embodied_agent.agent.observation.models import (
    BlockOnSlotRelation,
    ExplorationFailure,
    ExplorationSnapshot,
    RegionStatus,
    RelationState,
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
    "RegionStatus",
    "RelationState",
    "SemanticRegionBinding",
    "eligible_waypoints",
]
