# SPDX-License-Identifier: Apache-2.0
"""场景目录定义（CAPTURE 图像池按场景组织）。

颜色检测的场景数据（Pose/坐标 fixtures/移行解析）已随 issue #1333 退役删除；
本模块只保留场景名清单，供 CAPTURE 图像池目录与 HTTP 场景切换消费。
"""

from __future__ import annotations

SCENES = ("scene_obs", "task_card_obs", "source_area", "target_area")
SCENE_LABELS = {
    "scene_obs": "任务一卡片",
    "task_card_obs": "任务二卡片",
    "source_area": "物块区",
    "target_area": "托盘区",
}
