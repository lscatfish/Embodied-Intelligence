"""统一运动控制互斥器（issue #667 期 4a）。

`MotionControlHub` 吸收 `RobotOperationGate` 的互斥语义并升级为模块激活注册表：
同一时刻仅一个模块 ID 激活，激活 = 独占全部运动下发权；未激活模块的运动端点
一律拒绝（`MotionBusyError` 报文含当前激活者 ID，前端据此渲染"被谁占用"）。

与 `RobotOperationGate` 的关系（共存方式 A，2026-08-22 拍板）：server.py 的 gate
单例直接换成 hub 实例；hub 提供 `acquire`/`release`/`busy_for`/`owner` 兼容面
（语义与 gate 逐位等价），7 个会话调用点零改动。兼容面与 gate 类的删除时限
均为 4c 期（随 gate 删除同 PR 全仓扫残留）。
"""

from __future__ import annotations

from embodied_agent.robot.operation_gate import RobotOperationBusyError

# 模块 ID 词表（issue #667）：新模块接入统一运动控制时在此登记一行即用。
MOTION_MODULE_IDS: tuple[str, ...] = (
    "debug",
    "homography",
    "plane",
    "placement",
    "verticality",
    "compensation",
    "agent",
)

# 已接入统一 jog 端点的模块（issue #667）：4a 接 debug，4b 接 homography/plane
# （期 3 会话 jog 旁路端点前端切走、保留至 4c 删除），其余 4c 迁入。
MOTION_JOG_READY_MODULES: tuple[str, ...] = ("debug", "homography", "plane")


class MotionBusyError(RobotOperationBusyError):
    """运动控制互斥冲突：active_id 为当前激活模块 ID，None 表示尚未激活任何模块。

    继承 `RobotOperationBusyError` 以兼容既有 except 捕获点与 `owner` 属性读取
    （会话服务/gui 路由本期零改动）；4c 删 gate 类时随兼容面一并收编为独立异常。
    """

    def __init__(self, active_id: str | None) -> None:
        self.active_id = active_id
        if active_id is None:
            super().__init__("未激活", "运动控制尚未激活任何模块")
        else:
            super().__init__(active_id)


class MotionControlHub:
    """运动模块互斥激活注册表。

    activate/deactivate/require 均为同步方法——不含 await，一次检查与占用在
    asyncio 任务切换点之间是原子的（同 `RobotOperationGate`）。
    """

    def __init__(self) -> None:
        self._active: str | None = None

    @property
    def active(self) -> str | None:
        """当前激活模块 ID；None = 空闲。"""
        return self._active

    def activate(self, module_id: str, *, force: bool = False) -> None:
        """激活模块（幂等：重复激活自己保持不变）。

        他人占用时抛 `MotionBusyError(active_id)`；force=True 为强制接管
        （debug 页"强制接管"按钮语义：现场判断会话僵死时人为夺取调试权，
        审计日志由调用方落盘）。
        """
        if module_id not in MOTION_MODULE_IDS:
            raise ValueError(f"未注册的运动模块: {module_id}")
        if self._active is not None and self._active != module_id and not force:
            raise MotionBusyError(self._active)
        self._active = module_id

    def deactivate(self, module_id: str) -> None:
        """释放激活；仅持有者生效（非持有者调用为 no-op，同 gate.release 语义）。"""
        if module_id not in MOTION_MODULE_IDS:
            raise ValueError(f"未注册的运动模块: {module_id}")
        if self._active == module_id:
            self._active = None

    def require(self, module_id: str) -> None:
        """运动端点入口闸：module_id 未激活（空闲或被他人占用）时抛 `MotionBusyError`。"""
        if module_id not in MOTION_MODULE_IDS:
            raise ValueError(f"未注册的运动模块: {module_id}")
        if self._active != module_id:
            raise MotionBusyError(self._active)

    # ─── RobotOperationGate 兼容面（删除时限 4c，随 gate 类一并删除）───

    @property
    def owner(self) -> str | None:
        return self._active

    def busy_for(self, owner: str) -> bool:
        return self._active is not None and self._active != owner

    def acquire(self, owner: str) -> None:
        """gate.acquire 语义：同 owner 幂等、他人占用抛错；不校验模块词表（存量 owner 任意）。"""
        if self.busy_for(owner):
            raise MotionBusyError(self._active or "未知流程")
        self._active = owner

    def release(self, owner: str) -> None:
        """gate.release 语义：仅持有者释放，其余静默 no-op。"""
        if self._active == owner:
            self._active = None
