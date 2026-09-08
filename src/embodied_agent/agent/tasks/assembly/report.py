# SPDX-License-Identifier: Apache-2.0
"""任务二整卡运行报告纯函数（issue #1809）。

单步结果（``StepOutcome``）与整卡汇总（``summarize_steps``）的唯一实现地：
GUI/任务对象/报告落盘一律消费 ``TaskRunReport``，不得各自重算一遍完成数。
本模块零 I/O、零 src 依赖（叶模块），供任务对象与测试直接 import。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

# 单步状态词表（issue #1809）：completed/skipped/failed/blocked/unresolved。
StepStatus = Literal["completed", "skipped", "failed", "blocked", "unresolved"]

# 未执行尾部步骤的原因（任务异常/取消中止后补记）
ABORTED_UNEXECUTED_REASON = "任务中止，未执行"
# 中断步的原因（任务异常/取消发生在该步执行中途，已开始未完成；评审修复 S-02）
ABORTED_INTERRUPTED_REASON = "任务中止，执行中断"


@dataclass(frozen=True)
class StepOutcome:
    """单步装配执行结果（任务二，issue #1809）。

    - ``seq``：步骤序号（= 数组顺序，1 起）。
    - ``source_kind``/``source_color``：抓取源（恒为方块）。
    - ``target_kind``/``target_color``：目标（tray = 托盘槽 / block = 承载方块）。
    - ``reason``：失败/跳过/未决原因（失败用 `AssemblyStepFailure` 值，
      unresolved 用解析未决原因，blocked 用阻断原因）。
    - ``dependency_seq``：block 目标引用的承载方块所属步骤序号（tray 目标为 None）。
      completed/failed/blocked 的 block 目标步均携带（#1844，读报告可直查叠放引用）；
      任务中止补记的尾部步骤不携带。当前仅建模 block→tray 入槽承载（承载 = 该色方块
      入槽那一步）；block-on-block 叠放链的依赖扩展归 E 票（评审修复 SP-03，本票不整线移植）。
    - ``recovery``：本步是否经历恢复（如视觉搜索），None = 未恢复。
    - ``geometry_fingerprint``：任务几何指纹（等高任务几何，E 接线后填充）。
    - ``image_evidence``：本步图像证据路径（定位/复检帧）。
    """

    status: StepStatus
    seq: int
    source_kind: str
    source_color: str
    target_kind: str
    target_color: str
    reason: str | None = None
    dependency_seq: int | None = None
    recovery: str | None = None
    geometry_fingerprint: str | None = None
    image_evidence: list[str] = field(default_factory=list)


class TaskRunStatus(StrEnum):
    """整卡运行状态（issue #1809）：全成功 / 部分成功 / 零成功。"""

    COMPLETED = "completed"
    COMPLETED_WITH_SKIPS = "completed_with_skips"
    FAILED = "failed"


@dataclass(frozen=True)
class TaskRunReport:
    """任务二整卡运行报告（汇总唯一事实源，issue #1809）。

    ``completed``/``uncompleted`` 为只读派生：``uncompleted = card_total - completed``
    （未完成步含 skipped/failed/blocked/unresolved 与未执行尾部）。
    """

    card_total: int
    status: TaskRunStatus
    steps: tuple[StepOutcome, ...]

    @property
    def completed(self) -> int:
        """完成步数（completed 计数）。"""
        return sum(1 for step in self.steps if step.status == "completed")

    @property
    def uncompleted(self) -> int:
        """未完成步数（含 skipped/failed/blocked/unresolved）。"""
        return self.card_total - self.completed


def summarize_steps(card_total: int, steps: Sequence[StepOutcome]) -> TaskRunReport:
    """汇总单步结果为整卡报告（唯一纯函数，issue #1809）。

    总数必须等于 ``card_total``（unresolved 也占步骤位）；全成功 COMPLETED，
    部分成功 COMPLETED_WITH_SKIPS，零成功 FAILED。GUI/任务对象不得各自另算。
    """
    if len(steps) != card_total:
        raise ValueError(f"步骤数 {len(steps)} 与任务卡总数 {card_total} 不一致")
    completed = sum(1 for step in steps if step.status == "completed")
    if completed == card_total:
        status = TaskRunStatus.COMPLETED
    elif completed == 0:
        status = TaskRunStatus.FAILED
    else:
        status = TaskRunStatus.COMPLETED_WITH_SKIPS
    return TaskRunReport(card_total=card_total, status=status, steps=tuple(steps))


__all__ = [
    "ABORTED_INTERRUPTED_REASON",
    "ABORTED_UNEXECUTED_REASON",
    "StepOutcome",
    "StepStatus",
    "TaskRunReport",
    "TaskRunStatus",
    "summarize_steps",
]
