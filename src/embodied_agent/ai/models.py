# SPDX-License-Identifier: Apache-2.0
"""AI 模块数据类。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class IntentResult:
    """意图识别结果。"""

    intent: str  # "task1" | "task2" | "stop" | "unknown"
    confidence: float = 0.0
    raw_text: str = ""


@dataclass
class SceneResult:
    """场景识别结果（任务卡1）。"""

    description: str = ""
    objects: list[str] = field(default_factory=list)
    success: bool = False
    raw: str = ""  # 大模型原始响应（证据保存用）


@dataclass
class AssemblyTask:
    """单条装配指令。

    target_kind（issue #1332 叠放支持）：``tray`` = 目标是托盘槽（默认，
    入槽）；``block`` = 目标是已放置方块（叠放，承载面 = 该块当前重新
    多目观测的顶面）。目标色在两种 kind 下分别解释为槽色/已放置块色。
    """

    seq: int = 0
    block_color: str = ""
    target_color: str = ""
    target_kind: str = "tray"


@dataclass
class AssemblyResult:
    """装配指令解析结果（任务卡2）。"""

    tasks: list[AssemblyTask] = field(default_factory=list)
    total: int = 0
    success: bool = False
    error: str = ""
    raw: str = ""  # 大模型原始响应（证据保存用）
