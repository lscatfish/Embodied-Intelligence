# SPDX-License-Identifier: Apache-2.0
"""补偿会话序列步骤（issue #781）：流程 = 显式动作序列（插拔式规范 §2.2/§3.3）。

补偿会话是「N 轮自动执行 + 轮间人工摆回」的循环形态，序列由开局全板观测建档
（``BoardBaselineStep``，可选增强件）+ 每轮一个自动执行步（``RoundStep``，必需）
构成。引擎无需扩展即可承载——自动步由服务 ``start`` / ``confirm_reset`` 锁外
驱动整轮（不逐块 confirm，placement ``AutomaticStep`` 先例）；删一步只改序列元组，
其余步骤零改动。

- ``BoardBaselineStep``（可选，``skippable=True``）：开局一次全板观测建档六槽锚点
  与守卫基准（原 ``session.start`` 内 806-807 逻辑）。删除后回退逐槽首测建档——
  锚点不足时 ``_try_session_board_follow`` 返回 False、``tray_references`` 由首测
  现写，是 ADR 0013 前的真实缺省回退路径。
- ``RoundStep``（必需）：每轮自动跑 6 块（``_run_round`` 逻辑）；逐轮唯一 id
  ``round_1..round_N``（引擎唯一 id 约束）。游标停在下一 RoundStep 时服务进
  WAITING_RESET，``confirm_reset`` 放闸驱动下一轮；末轮完成后 ``_finalize`` →
  COMPLETE。

步骤零会话状态——全部会话状态在 ctx（``CompensationSession``）上，依赖经
``CompensationStepDeps`` 服务回调注入（与 placement/homography 的 deps 束同族）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Awaitable, Callable

from embodied_agent.calibration.sequence import CalibrationStep

if TYPE_CHECKING:
    from embodied_agent.calibration.compensation.session import CompensationSession


@dataclass(frozen=True)
class CompensationStepDeps:
    """补偿序列步骤共享依赖束（服务回调注入；步骤零会话状态，全部状态在 ctx）。

    统一构造签名使 ``COMPENSATION_SEQUENCE`` 可被逐类实例化（序列即数据）；
    RoundStep 逐轮实例化需额外 ``round_index``（唯一 id 约束）。
    """

    bootstrap_board_baseline: Callable[[CompensationSession], Awaitable[None]]  # 开局全板观测建档
    run_round: Callable[[CompensationSession], Awaitable[None]]  # 自动跑一轮（6 块）


class BoardBaselineStep(CalibrationStep):
    """开局全板观测建档（可选，skippable=True）：六槽锚点/位置/框角守卫基准一次就位。

    删除后回退逐槽首测建档（ADR 0013 前的真实缺省路径）：锚点不足时板跟随裁决
    失败、``tray_references`` 由首测现写。
    """

    id = "board_baseline"
    label = "开局全板建档"
    skippable = True

    def __init__(self, deps: CompensationStepDeps):
        self._deps = deps

    async def confirm(self, session: CompensationSession, payload: dict | None = None) -> dict:
        await self._deps.bootstrap_board_baseline(session)
        return {"ok": True, "done": True, "step": self.id}

    def view(self, session: CompensationSession) -> dict:
        return {"skippable": self.skippable, "anchors": len(session.anchor_slots)}


class RoundStep(CalibrationStep):
    """单轮自动执行步（必需）：自动跑 6 块，服务在锁外驱动整轮、不逐块 confirm。

    轮次由构造 ``round_index`` 声明（id ``round_1..round_N``，引擎唯一 id 约束）；
    实际轮次语义读取 ctx 上 ``session.round_index``（start/confirm_reset 维护，
    样本/日志按它归轮）。
    """

    label = "轮次"
    skippable = False

    def __init__(self, deps: CompensationStepDeps, *, round_index: int):
        self._deps = deps
        self._round_index = round_index
        self.id = f"round_{round_index}"

    async def confirm(self, session: CompensationSession, payload: dict | None = None) -> dict:
        await self._deps.run_round(session)
        return {"ok": True, "done": True, "step": self.id}

    def view(self, session: CompensationSession) -> dict:
        return {"skippable": self.skippable, "round": self._round_index}


# 序列即数据（issue #781）：补偿流程的唯一声明——开局建档（可选增强件）→ 逐轮自动
# 执行。轮数只在 start 时确定，``_build_sequence`` 按此元组把 RoundStep 逐轮实例化。
COMPENSATION_SEQUENCE: tuple[type[CalibrationStep], ...] = (
    BoardBaselineStep,
    RoundStep,
)


__all__ = [
    "BoardBaselineStep",
    "COMPENSATION_SEQUENCE",
    "CompensationStepDeps",
    "RoundStep",
]
