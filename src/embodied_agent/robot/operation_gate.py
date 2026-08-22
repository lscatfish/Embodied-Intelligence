"""机械臂全局操作租约，防止不同业务流程并发下发运动命令。"""

from __future__ import annotations


class RobotOperationBusyError(RuntimeError):
    """机械臂已被另一个业务流程占用。"""

    def __init__(self, owner: str, message: str | None = None) -> None:
        self.owner = owner
        super().__init__(message if message is not None else f"机械臂正被 {owner} 占用")


class RobotOperationGate:
    """事件循环内的轻量独占租约。

    acquire/release 不含 await，因此一次检查与占用在 asyncio 任务切换点之间是原子的。
    同一 owner 重复 acquire 是幂等的，便于一个长会话跨多个 REST 请求持有租约。
    """

    def __init__(self) -> None:
        self._owner: str | None = None

    @property
    def owner(self) -> str | None:
        return self._owner

    def busy_for(self, owner: str) -> bool:
        return self._owner is not None and self._owner != owner

    def acquire(self, owner: str) -> None:
        if self.busy_for(owner):
            raise RobotOperationBusyError(self._owner or "未知流程")
        self._owner = owner

    def release(self, owner: str) -> None:
        if self._owner == owner:
            self._owner = None
