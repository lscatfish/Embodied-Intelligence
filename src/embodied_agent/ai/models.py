# SPDX-License-Identifier: Apache-2.0
"""AI 模块数据类。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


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
    """单条装配指令（任务卡2 扁平四字段，issue #1809）。

    - ``seq``：数组归一化后的执行序号（展示/追溯用）；原始序号另存 ``raw_seq``。
    - ``block_color``：要抓取的方块颜色（归一化为中文标准色，九色）。
    - ``target_kind``：目标类型，必填、不允许缺省。``tray`` = 放入托盘槽
      （``target_color`` 为槽色，仅六色）；``block`` = 叠放到承载方块
      （``target_color`` 为已入槽底层方块色，仅六色）。
    - ``target_color``：目标颜色（归一化为中文标准色）。
    """

    seq: int
    block_color: str
    target_kind: Literal["tray", "block"]
    target_color: str
    raw_seq: int | str | None = None


@dataclass(frozen=True)
class UnresolvedAssemblyStep:
    """无法归一化的单步（任务卡2 局部解析容错，issue #1809）。

    单步缺字段、颜色未知/不支持、``target_kind`` 非法或序号无法处理时进入本对象，
    保留原始字段（只读副本）与原因，供报告与证据回溯；不因单步错误否定整张任务卡，
    也不做兼容转换（旧 3 键输出缺 target_kind → 整体不可执行）。
    """

    seq: int
    raw: object  # 原始字段副本（构造时复制）
    reason: str

    def __init__(self, seq: int, raw: object, reason: str) -> None:
        object.__setattr__(self, "seq", seq)
        # 复制成只读映射，防止外部后续修改污染证据
        object.__setattr__(self, "raw", dict(raw) if isinstance(raw, dict) else raw)
        object.__setattr__(self, "reason", reason)


@dataclass
class AssemblyResult:
    """装配指令解析结果（任务卡2）。

    计数语义（issue #1809）：``card_total`` = 任务卡全部步骤数（含 unresolved，
    旧 ``total`` 字段一次迁移至此，不留别名）；``executable_total`` /
    ``unresolved_total`` 为只读派生属性。``raw`` 保留未经剥离的原输出（含解析失败）。
    """

    tasks: list[AssemblyTask] = field(default_factory=list)
    unresolved_steps: list[UnresolvedAssemblyStep] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    card_total: int = 0
    success: bool = False
    error: str = ""
    raw: str = ""  # 大模型原始响应（证据保存用）

    @property
    def executable_total(self) -> int:
        """可执行完整步骤数（只读派生）。"""
        return len(self.tasks)

    @property
    def unresolved_total(self) -> int:
        """未决步骤数（只读派生）。"""
        return len(self.unresolved_steps)
