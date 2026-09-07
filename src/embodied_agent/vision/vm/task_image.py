# SPDX-License-Identifier: Apache-2.0
"""任务图片展示的类型与窄观察端口。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class TaskImageStage:
    """一次任务拍照的业务阶段，仅供 GUI 展示使用。

    目标经 ``target_kind``/``target_color`` 表达（issue #1809 迁移自 tray_color）；
    ``color`` 为单色检测阶段保留（block_locate/tray_locate 等）。
    """

    kind: str
    color: str | None = None
    block_color: str | None = None
    target_kind: str | None = None
    target_color: str | None = None

    def label(self) -> str:
        labels = {
            "task_card": "任务卡",
            "source_mapping": "源区建图",
            "tray_mapping": "托盘区建图",
            "block_locate": "方块定位",
            "tray_locate": "托盘定位",
            "board_observation": "整板观测",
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
            "target_kind": self.target_kind,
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
