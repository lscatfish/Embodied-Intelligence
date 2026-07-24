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

    @abstractmethod
    async def start(self) -> bool:
        """执行任务。返回是否成功。被停止时抛 TaskCancelledError。"""

    async def _goto_obs(self, waypoint: str) -> None:
        """移动到观察位；点位未示教时回退 go_home 并记日志。"""
        try:
            await self.ctx.robot.goto_waypoint(waypoint)
        except KeyError:
            self.ctx.log("robot", "waypoint_missing", f"点位 {waypoint} 未示教，回退 go_home")
            await self.ctx.robot.go_home()
