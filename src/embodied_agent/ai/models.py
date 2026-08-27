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
    """单条装配指令。"""

    seq: int = 0
    block_color: str = ""
    target_color: str = ""


@dataclass
class AssemblyResult:
    """装配指令解析结果（任务卡2）。"""

    tasks: list[AssemblyTask] = field(default_factory=list)
    total: int = 0
    success: bool = False
    error: str = ""
    raw: str = ""  # 大模型原始响应（证据保存用）
