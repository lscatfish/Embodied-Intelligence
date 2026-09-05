# SPDX-License-Identifier: Apache-2.0
"""任务图片展示的类型与窄观察端口。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class TaskImageStage:
    """一次任务拍照的业务阶段，仅供 GUI 展示使用。

    目标字段与任务层统一（issue #1338 §八.4）：``target_color`` 为目标颜色
    （tray = 槽色、block = 承载方块色），``block_color`` 为源方块色；旧
    ``tray_color`` 双轨字段已删除。
    """

    kind: str
    color: str | None = None
    block_color: str | None = None
    target_color: str | None = None

    def label(self) -> str:
        # 展示词表与现行状态机阶段对账（#1398/#1402 后）：生产 image_stage_scope
        # 只消费 task_card/block_locate/recovery_check/placement_check；
        # carried_recheck（目标侧持块帧）目前无 image_stage_scope、不进 GUI 展示
        # （见 gui/AGENTS.md 首页任务图片流注记），词表保留备未来展示；
        # 旧阶段 source_mapping/tray_mapping/tray_locate/board_observation 已随
        # #1398/#1402 退役删除（无生产调用，label 缺省回退原文 kind）
        labels = {
            "task_card": "任务卡",
            "block_locate": "方块定位",
            "carried_recheck": "携带复核",
            "recovery_check": "恢复复核",
            "placement_check": "放置复检",
        }
        base = labels.get(self.kind, self.kind)
        if self.kind == "placement_check" and self.block_color and self.target_color:
            return f"{base}·{self.block_color}→{self.target_color}"
        if self.color:
            return f"{base}·{self.color}"
        return base

    def payload(self) -> dict:
        return {
            "kind": self.kind,
            "color": self.color,
            "block_color": self.block_color,
            "target_color": self.target_color,
            "label": self.label(),
        }


class TaskImagePresentationPort(Protocol):
    """视觉侧向 GUI 发送已有图片证据的失败隔离端口。"""

    def captured(self, stage: TaskImageStage, image_path: str, *, backend: str, raw_only: bool = False) -> None: ...

    def detections(self, stage: TaskImageStage, image_path: str, detections: list[dict]) -> None: ...

    def detection_failed(self, stage: TaskImageStage, image_path: str) -> None: ...


@contextmanager
def image_stage_scope(vision, stage: TaskImageStage):
    """给真实视觉服务附加展示阶段；既有测试 fake 保持原 I/O 接口。"""
    factory = getattr(vision, "image_stage", None)
    if factory is None:
        yield
        return
    with factory(stage):
        yield
