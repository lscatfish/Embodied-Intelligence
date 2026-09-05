# SPDX-License-Identifier: Apache-2.0
"""静态托盘构型档案子包（#1339 W1 / issue #1376）。

文件地图：
- ``models.py`` — 数据契约与几何数学：``TraySlotLocal`` / ``TrayConstellation-
  Profile`` / ``TRAY_PROFILE_SLOT_IDS``（六色槽键）+ ``localize_world_slots``
  （世界六槽 → 局部构型系，质心 + PCA 长轴为 x）+ ``compute_geometry_digest``
  （5mm 量化几何指纹，完整性自校验）+ ``pca_minor_axis_std``（非共线判定口径）；
- ``store.py`` — 档案持久化：``TrayProfileStore``（单调 revision / 旧档案
  不可变 / 原子写 / 损坏明确报错）+ ``TRAY_PROFILE_CONFIG_ITEM``（runtime_config
  dir 项，缺失合法 = NOT_READY）+ ``profile_to_json``/``profile_from_json``；
- ``builder.py`` — ``TrayProfileBuilder`` 受控建档：空托盘完整六槽观测 → 新
  revision 档案；运行时禁学（见模块 docstring）；
- ``build_session.py`` — ``TrayProfileBuildService`` GUI 受控建档会话服务
  （issue #1401，sub #1383）：start/capture/commit/cancel 会话编排，仅调试
  阶段、不接受部分槽、失败不改旧档案（见模块 docstring）。
"""

from embodied_agent.agent.tray_profile.builder import TRAY_PROFILE_MIN_SPREAD_M, TrayProfileBuilder
from embodied_agent.agent.tray_profile.models import (
    TRAY_PROFILE_SLOT_IDS,
    TrayConstellationProfile,
    TraySlotLocal,
    compute_geometry_digest,
    localize_world_slots,
    pca_minor_axis_std,
)
from embodied_agent.agent.tray_profile.store import (
    TRAY_PROFILE_CONFIG_ITEM,
    TrayProfileStore,
    profile_from_json,
    profile_to_json,
)

__all__ = [
    "TRAY_PROFILE_CONFIG_ITEM",
    "TRAY_PROFILE_MIN_SPREAD_M",
    "TRAY_PROFILE_SLOT_IDS",
    "TrayConstellationProfile",
    "TrayProfileBuilder",
    "TrayProfileStore",
    "TraySlotLocal",
    "compute_geometry_digest",
    "localize_world_slots",
    "pca_minor_axis_std",
    "profile_from_json",
    "profile_to_json",
]
