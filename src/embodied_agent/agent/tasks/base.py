# SPDX-License-Identifier: Apache-2.0
"""任务对象基类。"""

from __future__ import annotations

from abc import ABC, abstractmethod

from embodied_agent.agent.context import AgentContext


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

    def _bind_motion(self, motion):
        self._recovery_motion = self.ctx.motion.recovery_for(motion)
        return motion

    @abstractmethod
    async def start(self) -> bool:
        """执行任务。返回是否成功。被停止时抛 TaskCancelledError。"""
