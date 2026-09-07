# SPDX-License-Identifier: Apache-2.0
"""任务对象基类。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from embodied_agent.agent.context import AgentContext

if TYPE_CHECKING:
    from embodied_agent.agent.tasks.assembly.models import RecoveryOutcome


class HaltRequired(RuntimeError):  # noqa: N818 - 命名为 issue #1815 定稿规格原文（非错误语义：要求停留）
    """任务须以 ERROR 停留收尾（工包 F，issue #1815）。

    恢复协调判定当前物理状态不允许无持块自动收尾（吸盘可能仍持有物块、
    运动在途去向不明、或归还/复位失败）：orchestrator 捕获后写
    ``AgentState.ERROR`` 并闩运动枢纽——不自动复位、不播「已复位」、
    不标记任务完成；释放/回原点只由用户显式复位触发。程序取消不等价机械
    急停，在途异常不再派恢复运动，提示现场实机急停/确认。

    定义在 tasks 公共基类处（orchestrator 只 import BaseTask 即可捕获，
    不被迫 import 具体 step/恢复实现）。
    """

    def __init__(
        self,
        outcome: "RecoveryOutcome",
        *,
        step: int | None = None,
        phase: str | None = None,
        block_color: str | None = None,
    ) -> None:
        super().__init__(outcome.reason)
        self.outcome = outcome
        self.step = step
        self.phase = phase
        self.block_color = block_color


class BaseTask(ABC):
    """任务对象。start() 内部按顺序调用各服务对象的方法。

    调整任务逻辑 = 改子类 start() 的调用顺序；
    加功能 = 给服务对象加方法 + 在 start() 里插一行调用。
    """

    name: str = "task"

    def __init__(self, ctx: AgentContext):
        self.ctx = ctx
        self._recovery_motion = None

    @property
    def recovery_motion(self):
        return self._recovery_motion

    @property
    def automatic_recovery_allowed(self) -> bool:
        """是否允许无人工介入的自动收尾（工包 F，issue #1815）。

        只读派生属性，由任务内部最近执行状态得出：False = 存在持块/在途/
        去向不明的物理状态，停止后必须 ERROR 停留等待显式复位。缺省 True
        （无持块语义的任务恒允许）。
        """
        return True

    @property
    def requires_reset(self) -> bool:
        """是否处于须显式复位才可继续的状态（工包 F，issue #1815）。

        派生于 halted 物理处置：True 时停止/异常路径不得自动复位回 IDLE，
        运动枢纽闩须由显式复位（reset_checked 回执 commands_completed=True）
        解除。
        """
        return False

    def _bind_motion(self, motion):
        self._recovery_motion = self.ctx.motion.recovery_for(motion)
        return motion

    @abstractmethod
    async def start(self) -> bool:
        """执行任务。返回是否成功。被停止时抛 TaskCancelledError。"""
