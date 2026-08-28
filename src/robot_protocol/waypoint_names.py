# SPDX-License-Identifier: Apache-2.0
"""生产航点名常量（单一事实来源，issue #578/#618，下沉见 issue #679）。

`SOURCE_AREA_OBS`/`TARGET_AREA_OBS` 因 calibration 侧 4 处消费构成
calibration→robot 同层交叉下沉到底座（issue #679 批次 D1）；同组其余
生产航点名一并随迁，保持"生产航点名常量"整组单一事实来源不分裂
（#578 纪律）。`embodied_agent/robot/waypoint.py` 自本模块派生再导出，
全仓库消费方一律 import 引用，不得再出现独立字面量。
"""

from __future__ import annotations

SCENE_OBS = "scene_obs"
TASK_CARD_OBS = "task_card_obs"
SOURCE_AREA_OBS = "source_area_obs"
TARGET_AREA_OBS = "target_area_obs"
HOME = "home"
SPARE_1 = "spare_1"
SPARE_2 = "spare_2"
SPARE_3 = "spare_3"
SPARE_4 = "spare_4"
