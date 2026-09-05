# SPDX-License-Identifier: Apache-2.0
"""高度来源领域模型（issue #1340 H1）：不可变值对象与枚举，唯一定义处。

本模块是高度领域数据契约的唯一定义处（同一功能禁止重复实现），供人工档案
持久化、模式服务、开局建档与动作链接入共用。来源模式两态（MANUAL/MULTIVIEW）、
记录状态三态、人工档案、逐实例高度记录、会话/步骤快照、解析结果与模式变更
事件全部不可变。持久化人工值单位恒为 mm；几何/动作边界值单位恒为 m。

``Mapping`` 字段在构造时复制为不可变只读映射（MappingProxyType 包装的 dict
拷贝），frozen dataclass 内部不藏可变 dict。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from types import MappingProxyType
from typing import Literal, Mapping

from embodied_agent.vision.models import HeightQuality


class HeightSourceMode(StrEnum):
    """高度来源模式两态：人工档案按颜色取值 / 视觉多目逐实例测量。

    进程默认 MULTIVIEW（裁判可能替换同色方块，旧人工值不一定仍适用）。
    """

    MANUAL = "manual"
    MULTIVIEW = "multiview"


class HeightRecordState(StrEnum):
    """逐实例视觉高度记录状态三态。

    VALID=质量闸通过且 height_m 可派生；UNRESOLVED=测量失败/未过质量闸，
    抓取前须补测；INVALIDATED=身份无法连续证明（ambiguous 类），旧高度不可
    继续继承。同一实例移动/遮挡重现不失效（物理块高与身份不变，#1397）。
    实例结束（explorer.invalidate_instances 以 TrackState.ENDED 表达）不产
    轨迹事件、不通知本服务，故不置 INVALIDATED（评审 S-P3-1：措辞精确）。
    """

    VALID = "valid"
    UNRESOLVED = "unresolved"
    INVALIDATED = "invalidated"


def _readonly_mapping(mapping: Mapping[str, float]) -> Mapping[str, float]:
    """构造时复制为只读映射：frozen dataclass 内不得藏可变 dict。"""
    return MappingProxyType(dict(mapping))


def utc_now_iso() -> str:
    """UTC 当前时间 ISO-8601 字符串（高度包唯一实现处，issue #1359 评审收敛）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class ManualHeightProfile:
    """一次人工高度档案快照（按颜色，单位 mm；heights_mm 只含已填写的颜色）。

    未填写的颜色不产生条目（``None`` 仅存在于磁盘 JSON 的九键全量模板中），
    消费方用 ``color in heights_mm`` 判断该色是否已填写。
    """

    revision: int
    heights_mm: Mapping[str, float]
    updated_at: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "heights_mm", _readonly_mapping(self.heights_mm))


@dataclass(frozen=True)
class BlockHeightRecord:
    """一条逐实例视觉多目高度记录（source 恒为 multiview，人工值不走本记录）。

    state 为 VALID 时 height_m/observed_top_contact_z_m 有效；UNRESOLVED 表示
    测量失败待补测；INVALIDATED 表示身份无法连续证明（ambiguous 类），旧高度
    不可继承。measurement_revision 是测量版本，用于区分同一实例的多次测量
    （同实例移动/遮挡重现不失效、revision 不变，#1397）。
    """

    instance_id: str
    color: str
    height_m: float | None
    source: Literal["multiview"]
    state: HeightRecordState
    measurement_revision: int
    observed_top_contact_z_m: float | None
    quality: HeightQuality
    evidence_ids: tuple[str, ...]
    invalidated_reason: str | None = None


@dataclass(frozen=True)
class ManualHeightConsumption:
    """MANUAL 模式一次逐实例消费记录（报告口径，#1340 W6/#1362 P2）。

    某实例高度在步骤执行中从人工档案解析并绑定到具体实例（instance_id），
    MANUAL 全程无视觉记录，报告据此补全「每实例最终高度来源与 revision」。
    source_revision = 人工档案 revision（start_session 冻结值，与
    ResolvedBlockHeight.source_revision 同源）；height_m 为人工值（mm 已转米）。
    """

    instance_id: str
    color: str
    height_m: float
    source_revision: int


@dataclass(frozen=True)
class HeightRemeasureCount:
    """一次补测/重建计数（#1374 报告口径，任务报告每实例高度档案附带）。

    instance_id 为计数归属实例：补测（remeasure）记在被补测实例名下；重建
    （rebuild）记在身份连续性失效后替代的新实例名下（新实例是最终档案持有者）。
    remeasures/rebuilds 为非负累计，与来源/状态互不影响。
    """

    instance_id: str
    color: str
    remeasures: int
    rebuilds: int


@dataclass(frozen=True)
class HeightSessionSnapshot:
    """会话级高度状态快照（查询/观测面；记录按 instance_id 插入序）。

    source_changes：本会话全部模式变更记录（追加序，#1369 HeightSourceChange
    会话聚合，供任务证据落盘）；remeasure_counts：本会话逐实例补测/重建计数
    （按 instance_id 插入序，#1374，供任务报告）。两者为报告/证据口径的可缺省
    字段，无会话进程级切换不聚合进快照。
    """

    session_id: str
    revision: int
    mode: HeightSourceMode
    manual_profile_revision: int
    records: tuple[BlockHeightRecord, ...]
    pending_mode: HeightSourceMode | None
    manual_consumptions: tuple[ManualHeightConsumption, ...] = ()
    source_changes: tuple[HeightSourceChange, ...] = ()
    remeasure_counts: tuple[HeightRemeasureCount, ...] = ()


@dataclass(frozen=True)
class StepHeightSnapshot:
    """单步冻结的高度快照：begin_step 时生成，步骤执行中所有高度解析只传本快照。

    mode 已应用步骤边界前的 pending 切换；manual_profile 是 start_session 冻结
    的一次读取结果，执行中配置修改不影响当前步骤。
    """

    session_id: str
    step: int
    session_revision: int
    mode: HeightSourceMode
    manual_profile: ManualHeightProfile
    records: tuple[BlockHeightRecord, ...]


@dataclass(frozen=True)
class ResolvedBlockHeight:
    """resolve_height 的解析结果：高度（米）与来源、来源版本、证据。"""

    instance_id: str
    color: str
    height_m: float
    source: HeightSourceMode
    source_revision: int
    evidence_ids: tuple[str, ...]


@dataclass(frozen=True)
class HeightSourceChange:
    """一次模式变更记录（request_mode 返回值，随任务证据保存）。

    session_id 为本次变更所属会话：有会话（start_session 后）时填入；无会话
    （进程级空闲切换）时为 None（评审 P3-④，#1340 §五.8 要求每次变更记录
    session_id）。
    """

    old_mode: HeightSourceMode
    requested_mode: HeightSourceMode
    applied: bool
    effective_step: int | None
    request_text: str
    reason: str
    occurred_at: str
    session_id: str | None = None


__all__ = [
    "BlockHeightRecord",
    "HeightRecordState",
    "HeightRemeasureCount",
    "HeightSessionSnapshot",
    "HeightSourceChange",
    "HeightSourceMode",
    "ManualHeightConsumption",
    "ManualHeightProfile",
    "ResolvedBlockHeight",
    "StepHeightSnapshot",
    "utc_now_iso",
]
