# SPDX-License-Identifier: Apache-2.0
"""任务二运行时实体解析值对象（issue #1338 W2/#1367 C2）。

任务卡（ai 域）只输出颜色语义，本模块在运行时把颜色引用绑定到当前物理实体
（实体解析层）：托盘目标绑定稳定槽身份 ``T_<COLOR>``（位置来自当前动态板
基线）；方块源目标绑定当前唯一可见、身份连续、具有有效高度来源的方块实例；
方块承载目标只绑定已确认落槽（CONFIRMED）的方块实例。

解析入口是纯函数（不 I/O）：消费 ``AssemblyWorkspace`` 的公开派生查询（固连
关系/实例色登记）与发布快照的公开查询（``active_blocks``），不让任务对象
遍历观察域私有状态。同色多候选、槽占用、承载缺失全部返回结构化结果
（``ResolvedTaskEntities``），不抛裸异常、不静默取首个。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.observation.models import ExplorationSnapshot, RelationState
from robot_protocol.colors import to_en
from robot_protocol.workspace_keys import constellation_key

if TYPE_CHECKING:
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.ai.models import AssemblyTask


class EntityResolveFailure(StrEnum):
    """运行时实体解析的结构化失败（字面量即 TaskActivity 跳过原因词，逐位不动）。

    - source_unavailable：源同色候选不唯一/源实例不可用；
    - block_not_found：源区零候选；
    - tray_occupied：目标托盘槽已占用；
    - tray_not_found：目标托盘候选缺失（基线未建/不可见）；
    - target_unresolved：承载/目标同色候选无法唯一解析；
    - prerequisite_unavailable：承载方块未确认落槽（叠放前置依赖未满足）。
    """

    SOURCE_UNAVAILABLE = "source_unavailable"
    BLOCK_NOT_FOUND = "block_not_found"
    TRAY_OCCUPIED = "tray_occupied"
    TRAY_NOT_FOUND = "tray_not_found"
    TARGET_UNRESOLVED = "target_unresolved"
    PREREQUISITE_UNAVAILABLE = "prerequisite_unavailable"


@dataclass(frozen=True)
class EntityRef:
    """运行时实体引用：任务卡颜色语义 + 运行时补齐的槽身份/方块实例身份。

    - ``kind="tray"``：绑定稳定槽身份（``slot_id`` = ``T_<COLOR>`` 缝键），
      位置来自当前动态板基线；
    - ``kind="block"``：绑定方块实例（``instance_id``），承载目标只绑定已确认
      落槽的实例。
    """

    kind: Literal["tray", "block"]
    color: str  # 中文色（领域语言）
    instance_id: str | None = None
    slot_id: str | None = None

    @classmethod
    def tray(cls, color_zh: str) -> EntityRef:
        """托盘槽引用：槽身份 = 英文缝键（T_<COLOR>）。"""
        return cls(kind="tray", color=color_zh, slot_id=constellation_key("tray", color_zh))

    @classmethod
    def block(cls, color_zh: str, instance_id: str) -> EntityRef:
        """方块实例引用：绑定运行时唯一确认的 instance_id。"""
        return cls(kind="block", color=color_zh, instance_id=instance_id)

    @property
    def constellation_key(self) -> str | None:
        """英文缝键（T_<COLOR> 式）；仅托盘槽引用有值。"""
        return self.slot_id

    def as_dict(self) -> dict:
        """报告/证据投影（结构化、不泄露可变内部）。"""
        return {
            "kind": self.kind,
            "color": self.color,
            "instance_id": self.instance_id,
            "slot_id": self.slot_id,
        }


@dataclass(frozen=True)
class ResolvedTaskEntities:
    """一条装配指令的运行时实体解析结果（结构化，失败 = failure is not None）。

    - ``source``：源方块引用（``snapshot`` 提供时按发布快照唯一匹配解析，
      runner 预检阶段不采帧时为 None，源解析交给 step 执行时观测权威完成）；
    - ``target``：目标引用（托盘槽 / 已确认落槽承载方块，工作区派生）；
    - ``failure``：结构化失败（含同色多候选/槽占用/承载缺失），非 None 时
      source/target 为 None。
    """

    task: AssemblyTask
    source: EntityRef | None = None
    target: EntityRef | None = None
    failure: EntityResolveFailure | None = None

    @property
    def resolved(self) -> bool:
        """实体引用全部解析成功（无结构化失败）。"""
        return self.failure is None


def resolve_task_entities(
    task: AssemblyTask,
    *,
    workspace: AssemblyWorkspace,
    snapshot: ExplorationSnapshot | None = None,
) -> ResolvedTaskEntities:
    """运行时实体解析唯一公开入口（纯函数，不 I/O）。

    按 ``target_kind`` 分派目标解析（禁止由位置/序号推断）：
    - ``tray``：目标 = 稳定槽身份；目标槽已占用 → ``TRAY_OCCUPIED``。
    - ``block``：目标 = 已确认落槽承载方块（``CONFIRMED`` 固连派生）；承载
      缺失/未确认 → ``PREREQUISITE_UNAVAILABLE``。

    ``snapshot`` 提供时一并解析源方块（发布快照同色候选唯一匹配；零候选 =
    ``BLOCK_NOT_FOUND``，多候选 = ``SOURCE_UNAVAILABLE``）。不提供快照时源
    解析留空（runner 预检不采帧，源解析由 step 执行时观测权威完成）。
    """
    target = _resolve_target(task, workspace=workspace)
    if target.failure is not None:
        return target
    source: EntityRef | None = None
    if snapshot is not None:
        blocks = snapshot.active_blocks(color=to_en(task.block_color))
        if not blocks:
            return ResolvedTaskEntities(task=task, failure=EntityResolveFailure.BLOCK_NOT_FOUND)
        if len(blocks) > 1:
            return ResolvedTaskEntities(task=task, failure=EntityResolveFailure.SOURCE_UNAVAILABLE)
        source = EntityRef.block(task.block_color, blocks[0].instance_id)
    return ResolvedTaskEntities(task=task, source=source, target=target.target)


def _resolve_target(task: AssemblyTask, *, workspace: AssemblyWorkspace) -> ResolvedTaskEntities:
    """目标引用解析（工作区派生，不采帧）。"""
    if task.target_kind == "block":
        support = confirmed_support_instance(task.target_color, workspace=workspace)
        if support is None:
            return ResolvedTaskEntities(task=task, failure=EntityResolveFailure.PREREQUISITE_UNAVAILABLE)
        return ResolvedTaskEntities(task=task, target=EntityRef.block(task.target_color, support))
    if workspace.is_tray_occupied(task.target_color):
        return ResolvedTaskEntities(task=task, failure=EntityResolveFailure.TRAY_OCCUPIED)
    return ResolvedTaskEntities(task=task, target=EntityRef.tray(task.target_color))


def confirmed_support_instance(color_zh: str, *, workspace: AssemblyWorkspace) -> str | None:
    """已确认落槽（CONFIRMED）的承载方块实例（叠放前置闸，issue #1338 §六.1）。

    从固连关系 + 实例色登记派生（同一事实源，不存第二份）：ANOMALOUS 关系
    位置不可信、不得作为承载面，只有 CONFIRMED 才允许叠放。
    """
    en = to_en(color_zh)
    for instance_id, instance_color in workspace.observation_context().instance_colors:
        if instance_color != en:
            continue
        relation = workspace.relation_for_block(instance_id)
        if relation is not None and relation.state is RelationState.CONFIRMED:
            return instance_id
    return None


__all__ = [
    "EntityRef",
    "EntityResolveFailure",
    "ResolvedTaskEntities",
    "confirmed_support_instance",
    "resolve_task_entities",
]
