# SPDX-License-Identifier: Apache-2.0
"""AI 模块数据类。"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal, Mapping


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


@dataclass(frozen=True)
class AssemblyTask:
    """单条装配指令（任务卡2 扁平四字段，issue #1338）。

    - ``seq``：数组归一化后的执行序号（展示/追溯用）；原始序号另存 ``raw_seq``。
    - ``block_color``：要抓取/叠放的方块颜色（归一化为中文标准色）。
    - ``target_kind``：目标类型，必填、不允许缺省。``tray`` = 放入托盘槽
      （``target_color`` 为槽色）；``block`` = 叠放到承载方块（``target_color``
      为承载方块颜色）。
    - ``target_color``：目标颜色（归一化为中文标准色）。
    """

    seq: int
    block_color: str
    target_kind: Literal["tray", "block"]
    target_color: str
    raw_seq: int | str | None = None


@dataclass(frozen=True)
class UnresolvedAssemblyStep:
    """无法归一化的单步（任务卡2 局部解析容错，issue #1338）。

    单步缺字段、颜色未知、``target_kind`` 非法或序号无法处理时进入本对象，保留
    原始字段（只读副本）与原因，供报告与证据回溯；不因单步错误否定整张任务卡。
    """

    array_index: int
    raw: Mapping[str, object] | object  # 原始字段只读副本（构造时复制）
    reason: str
    raw_seq: int | str | None = None

    def __init__(
        self,
        array_index: int,
        raw: Mapping[str, object] | object,
        reason: str,
        raw_seq: int | str | None = None,
    ) -> None:
        object.__setattr__(self, "array_index", array_index)
        # 复制成只读映射，防止外部后续修改污染证据
        object.__setattr__(self, "raw", MappingProxyType(dict(raw)) if isinstance(raw, dict) else raw)
        object.__setattr__(self, "reason", reason)
        object.__setattr__(self, "raw_seq", raw_seq)


@dataclass
class AssemblyResult:
    """装配指令解析结果（任务卡2）。

    计数语义（issue #1338 §四）：``card_total`` = 任务卡全部步骤数（含 unresolved）；
    ``executable_total`` = 可执行完整步骤数；``unresolved_total`` = 未决步骤数。
    ``total`` 为兼容旧消费方的只读别名，等价 ``card_total``，不另存重复总数。
    """

    tasks: list[AssemblyTask] = field(default_factory=list)
    unresolved_steps: tuple[UnresolvedAssemblyStep, ...] = ()
    issues: tuple[str, ...] = ()
    card_total: int = 0
    executable_total: int = 0
    unresolved_total: int = 0
    success: bool = False
    error: str = ""
    raw: str = ""  # 大模型原始响应（证据保存用）

    @property
    def total(self) -> int:
        """步骤总数（兼容旧消费方，等价 ``card_total``）。"""
        return self.card_total
