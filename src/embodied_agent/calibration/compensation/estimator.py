# SPDX-License-Identifier: Apache-2.0
"""补偿估计算法可插拔缝（issue #566，ADR 0021）：注册表、统一入账回执与估计器协议。

缝层（store/experience）只认识「估计器 Protocol」：
- 每个通道（yaw / 工具推压 XY）持有一个激活的估计器句柄；
- 学习调用统一返回「新实例 + 入账回执」（IngestionReceipt）；
- 序列化载荷为 {algorithm: <组合名>, state: <算法自定义扁平 dict>}，
  加载经 ESTIMATOR_REGISTRY「名字 → 估计器类」分派（ADR 0021 决策 ③）。

换算法/换策略 = 新增一个估计器实现文件 + 注册表登记一行；不再动
ExperienceState 字段定义（state blob 由算法自定义）。

依赖方向（单向语义，见 ADR 0021）：
- compensation.py 只 import 本文件的 IngestionReceipt（放在其模块底部，
  与本文底部对 compensation.py 的登记 import 构成循环引用安全的两处底部导入）；
- 本文件底部 import compensation.py 的两个内置估计器类做登记；
- compensation/store.py 只 import 本文件的分派函数 estimator_from_payload。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, Protocol

# 拒收原因词表（稳定，供日志/GUI 展示）：硬拒收 / 软门拒收；accepted 路径恒 None。
REASON_HARD_REJECT = "hard_reject"
REASON_GATE_SOFT = "gate_soft"


@dataclass(frozen=True)
class IngestionReceipt:
    """学习入账回执：本次观测是否入账及拒收原因（供日志/GUI）。

    yaw 通道（无闸门）恒 accepted=True、reason=None。
    """

    accepted: bool
    reason: str | None = None


class CompensationEstimator(Protocol):
    """补偿估计器协议（结构约束文档化即可，store/experience 按此消费）。

    - ``observed(sample) -> tuple[Self, IngestionReceipt]``：誊写式追加一次观测，
      返回新实例 + 入账回执；
    - ``to_dict() -> dict``：扁平 state blob（字段由算法/策略自定义）；
    - ``from_dict`` 类方法：从 state blob 重建；
    - ``algorithm_name``：注册表名字（算法+策略组合名，如 ``"ema_gated"``）。
    """

    algorithm_name: ClassVar[str]

    def observed(self, sample: Any) -> tuple[Any, IngestionReceipt]:  # noqa: ANN401
        ...

    def to_dict(self) -> dict[str, Any]: ...

    @classmethod
    def from_dict(cls, data: dict[str, Any]):  # noqa: ANN102
        ...


ESTIMATOR_REGISTRY: dict[str, type[CompensationEstimator]] = {}


def register_estimator(estimator_cls: type[CompensationEstimator]) -> None:
    """注册表登记一行：算法+策略组合名（取估计器的 ``algorithm_name``）→ 估计器类。

    换算法/换策略唯一入口（ADR 0021 决策 ③）。
    """
    ESTIMATOR_REGISTRY[estimator_cls.algorithm_name] = estimator_cls


def estimator_class(algorithm: str) -> type[CompensationEstimator]:
    """按算法名取估计器类；未知名字显式抛错（不静默兜底）。

    默认/空态/旧版迁移重建均经此取注册表默认实现（ADR 0021：换默认算法不动 store）。
    """
    try:
        return ESTIMATOR_REGISTRY[algorithm]
    except KeyError:
        raise ValueError(f"未知补偿估计算法: {algorithm!r}") from None


def estimator_from_payload(algorithm: str, state: dict[str, Any]) -> CompensationEstimator:
    """按算法名分派重建估计器；未知名字显式抛错（不静默兜底）。"""
    return estimator_class(algorithm).from_dict(state)


# 底部登记：导入 compensation.py 的两个内置估计器类做登记。注意 import 顺序——
# compensation.py 在模块底部才 import 本文件的 IngestionReceipt，因此无论哪个模块
# 先被导入，本文底部这段都能拿到已定义完成的类（循环引用安全）。
from embodied_agent.calibration.compensation.core import SharedYawEstimator, ToolPushEstimator  # noqa: E402

register_estimator(SharedYawEstimator)  # yaw 通道：无闸门 + alpha 积分
register_estimator(ToolPushEstimator)  # 工具推压通道：自适应幅值门 + alpha 积分


__all__ = [
    "REASON_HARD_REJECT",
    "REASON_GATE_SOFT",
    "CompensationEstimator",
    "ESTIMATOR_REGISTRY",
    "IngestionReceipt",
    "estimator_class",
    "estimator_from_payload",
    "register_estimator",
]
