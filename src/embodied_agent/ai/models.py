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


@dataclass(frozen=True)
class AssemblyRuleProfile:
    """比赛任务卡结构约束配置值对象（issue #1338 W5/#1368）。

    只承载「比赛允许的任务数量/组合约束」，通用解析器不写死数量（#1338 §二.1）：
    任意步数均可归一化，组合校验结果只作为 ``issues`` 证据记录——不补步骤、
    不删步骤、不推断目标类型（#1338 §二.3~5）。默认值 = 现行赛制（5+1/5+0/6+0）。
    """

    name: str = "现行赛制"
    # 合法组合（入槽步数 tray_total, 叠放步数 block_total）
    allowed_combinations: tuple[tuple[int, int], ...] = ((5, 1), (5, 0), (6, 0))

    def validate(self, *, tray_total: int, block_total: int) -> str | None:
        """校验 (入槽步数, 叠放步数) 组合。

        命中允许集返回 None；未命中返回中文提示（进 ``issues`` 与任务报告，只作
        校验证据，不改变解析结果）。
        """
        if (tray_total, block_total) in self.allowed_combinations:
            return None
        combos = "、".join(f"{tray}+{block}" for tray, block in self.allowed_combinations)
        return f"组合(tray={tray_total},block={block_total}) 不在允许集（{combos}，profile={self.name}）"


# 默认规则 profile = 现行赛制（5+1 / 5+0 / 6+0）；生产解析器默认消费此配置
DEFAULT_ASSEMBLY_RULE_PROFILE = AssemblyRuleProfile()


@dataclass
class AssemblyResult:
    """装配指令解析结果（任务卡2）。

    计数语义（issue #1338 §四）：``card_total`` = 任务卡全部步骤数（含 unresolved）；
    ``executable_total`` = 可执行完整步骤数；``unresolved_total`` = 未决步骤数。
    ``total`` 为兼容旧消费方的只读别名，等价 ``card_total``，不另存重复总数。
    ``rule_profile`` 为解析时消费的 ``AssemblyRuleProfile.name``（报告/证据回溯用）。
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
    rule_profile: str = ""  # 解析所消费的 AssemblyRuleProfile.name（#1368 报告字段）

    @property
    def total(self) -> int:
        """步骤总数（兼容旧消费方，等价 ``card_total``）。"""
        return self.card_total
