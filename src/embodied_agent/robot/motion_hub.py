# SPDX-License-Identifier: Apache-2.0
"""统一运动控制互斥器（issue #667 期 4，4c 终态）。

`MotionControlHub` 是机械臂运动下发权的唯一裁决者：同一时刻仅一个模块 ID
激活，激活 = 独占全部运动下发权；未激活模块的运动端点一律拒绝
（`MotionBusyError` 报文含当前激活者 ID，前端据此渲染"被谁占用"）。

演进史：期 4a 以兼容面（acquire/release/busy_for）顶替 `RobotOperationGate`
单例（共存方式 A），4c 会话调用点全部迁移 activate/deactivate 直调后，
gate 类与兼容面一并删除（少兼容收官，全仓扫残留见交付报告）。

僵持/断线自动释放（4a/4b 遗留汇总，4c 落地）：

- **会话模块**（homography/plane/placement/verticality/compensation/agent）：
  释放判据挂持有者的**活跃状态回调**（`register_liveness`，组合根把会话
  服务的 `is_active`/会话视图 active 注册进 hub）——会话生命周期长于任何
  心跳窗口且活跃不以页面轮询为前提（服务在后台跑），因此不用超时判活；
  "僵持" = hub 被模块占用但该模块已无活跃会话，`reconcile` 此时自动释放。
- **debug 模块**：页面级心跳租约——前端面板 250ms 轮询 `GET /motion/active`
  即心跳（`heartbeat` 刷新租约时间戳），租约超时（页面关闭/断网/切页）判死。
- **宽限窗口**（`stale_grace_seconds`）：从 activate 到会话真正进入活跃态
  之间有启动窗口（如路由层 activate 后 `await service.start(...)` 建会话），
  宽限期内不校正，杜绝把"启动中"误判为僵持；真僵死通常是长事件，
  宽限（默认 30s）不影响可用性。
- **校正时机**（惰性，无后台任务）：`activate` 冲突路径与 `require` 入口
  先 `reconcile`——下一个来抢/来用的人触发过期检查，事件循环零常驻负担。
- **闩锁**（工包 F，issue #1815）：`latch`/`unlatch`——Agent ERROR 停留
  （持块/在途异常）期间 `agent` 模块被闩：force 接管不可绕过、判死不自动
  释放、deactivate 无效；仅显式复位（reset_checked 回执成功）解除。
"""

from __future__ import annotations

import time
from typing import Callable

# 模块 ID 词表（issue #667）：新模块接入统一运动控制时在此登记一行即用。
MOTION_MODULE_IDS: tuple[str, ...] = (
    "debug",
    "homography",
    "plane",
    "verticality",
    "tool",
    "compensation",
    "agent",
)

# 已接入统一 jog 端点的模块（issue #667）：4a 接 debug、4b 接 homography/plane、
# 4c 接 verticality；issue #735 接 tool（杯尖双触贴合修正，仅平移）——
# homography 的会话内 jog 随 tip 步一并退役（#668 语义由 tool 会话继承）；
# placement 随手动六自由度校正机制整套退役（issue #594）。
# compensation 不在其中——其会话内运动是全自动抓放编排，无人工点动语义，
# 调用 /motion/jog 一律 400。
MOTION_JOG_READY_MODULES: tuple[str, ...] = ("debug", "plane", "verticality", "tool")


class MotionBusyError(RuntimeError):
    """运动控制互斥冲突：active_id 为当前激活模块 ID，None 表示尚未激活任何模块。"""

    def __init__(self, active_id: str | None, message: str | None = None) -> None:
        self.active_id = active_id
        if message is None:
            message = "运动控制尚未激活任何模块" if active_id is None else f"机械臂正被 {active_id} 占用"
        super().__init__(message)


class MotionControlHub:
    """运动模块互斥激活注册表。

    activate/deactivate/require/reconcile 均为同步方法——不含 await，一次
    检查与占用在 asyncio 任务切换点之间是原子的。

    时间相关参数可注入（`now` 单调时钟行程，测试可控）：
    - `stale_grace_seconds`：activate 后的僵持判定宽限（覆盖会话启动窗口）；
    - `debug_lease_seconds`：debug 心跳租约时长（页面轮询间隔的数十倍）。
    """

    def __init__(
        self,
        *,
        stale_grace_seconds: float = 30.0,
        debug_lease_seconds: float = 10.0,
        now: Callable[[], float] = time.monotonic,
    ):
        self._active: str | None = None
        self._activated_at: float = 0.0
        self._liveness: dict[str, Callable[[], bool]] = {}
        self._debug_heartbeat_at: float = 0.0
        self._stale_grace_seconds = stale_grace_seconds
        self._debug_lease_seconds = debug_lease_seconds
        self._now = now
        # 闩锁（工包 F，issue #1815）：ERROR 停留期间占用不可被 force 接管、
        # 不判死自动释放、deactivate 无效——只有 unlatch（显式复位成功）解除
        self._latch: tuple[str, str] | None = None

    @property
    def active(self) -> str | None:
        """当前激活模块 ID；None = 空闲。"""
        return self._active

    @property
    def latched(self) -> str | None:
        """闩锁占用的模块 ID（工包 F）；None = 无闩。"""
        return self._latch[0] if self._latch is not None else None

    # ─── 活性注册与租约（僵持/断线自动释放判据，4c）───

    def register_liveness(self, module_id: str, probe: Callable[[], bool]) -> None:
        """注册持有者活跃状态回调：probe() 为 False 且过宽限 = 僵持，reconcile 自动释放。

        会话模块由组合根把服务的 `is_active`（或会话视图 active 投影）注册进来；
        debug 模块无需外部注册——hub 内建心跳租约判活（`heartbeat`）。
        """
        if module_id not in MOTION_MODULE_IDS:
            raise ValueError(f"未注册的运动模块: {module_id}")
        self._liveness[module_id] = probe

    def heartbeat(self, module_id: str) -> None:
        """debug 页心跳（前端 250ms 轮询 /motion/active 即心跳）：刷新租约时间戳。"""
        if module_id != "debug":
            raise ValueError("心跳租约仅对 debug 模块定义（会话模块判活走 liveness 回调）")
        self._debug_heartbeat_at = self._now()

    def reconcile(self) -> str | None:
        """僵持/租约过期校正：持有者已判死 → 自动释放，返回被释放的模块 ID。

        活跃会话绝不误释放的保证：会话模块判死唯一判据是其 liveness probe
        （= 服务活跃状态），活跃期间 probe 恒 True；「activate → 会话进入活跃态」
        的启动窗口由宽限覆盖。debug 无启动窗口（激活即首拍心跳、页面即持有人），
        租约超时即判死，不受会话宽限约束——断线后 lease_seconds 即释放。
        闩锁占用（工包 F）不参与判死：ERROR 停留是明确的人工处置状态，不是僵持。
        """
        if self._active is None:
            return None
        if self._latch is not None and self._latch[0] == self._active:
            return None
        if self._active != "debug" and self._now() - self._activated_at < self._stale_grace_seconds:
            return None  # 会话模块宽限期内：覆盖启动窗口
        if not self._holder_is_dead(self._active):
            return None
        released, self._active = self._active, None
        return released

    def _holder_is_dead(self, module_id: str) -> bool:
        if module_id == "debug":
            return self._now() - self._debug_heartbeat_at > self._debug_lease_seconds
        probe = self._liveness.get(module_id)
        return probe is not None and not probe()

    # ─── 激活互斥（4a 起，4c 为全量调用点直调形态）───

    def activate(self, module_id: str, *, force: bool = False) -> None:
        """激活模块（幂等：重复激活自己保持不变）。

        他人占用时抛 `MotionBusyError(active_id)`；force=True 为强制接管
        （debug 页"强制接管"按钮语义：现场判断会话僵死时人为夺取调试权，
        审计日志由调用方落盘）。闩锁占用（工包 F）例外：ERROR 停留是待人工
        复位的危险状态，force 也不可绕过——防止新任务/debug 在持块未处置前
        抢占运动权。
        """
        if module_id not in MOTION_MODULE_IDS:
            raise ValueError(f"未注册的运动模块: {module_id}")
        self.reconcile()  # 冲突路径先校正：僵死持有者不阻塞新激活（闩锁除外）
        if self._latch is not None and self._latch[0] != module_id:
            raise MotionBusyError(self._latch[0], f"运动控制已被 {self._latch[0]} 闩锁（异常停止，须显式复位解锁）")
        if self._active is not None and self._active != module_id and not force:
            raise MotionBusyError(self._active)
        if self._active != module_id:
            self._activated_at = self._now()  # 新占用刷新激活时刻（宽限起算）；幂等重激活不重置
        if module_id == "debug":
            self.heartbeat("debug")  # 激活即首拍心跳：租约从激活时刻起算
        self._active = module_id

    def deactivate(self, module_id: str) -> None:
        """释放激活；仅持有者生效（非持有者调用为 no-op）。

        闩锁模块的 deactivate 为 no-op（工包 F）：防止任务协程收尾回调等常规
        释放路径绕过闩——占用只能经 unlatch（显式复位成功）释放。
        """
        if module_id not in MOTION_MODULE_IDS:
            raise ValueError(f"未注册的运动模块: {module_id}")
        if self._latch is not None and self._latch[0] == module_id:
            return
        if self._active == module_id:
            self._active = None

    def latch(self, module_id: str, *, reason: str = "") -> None:
        """闩锁模块占用（工包 F，issue #1815）：ERROR 停留的占用保持。

        语义：模块持有运动权且不可被夺取（activate 含 force 拒绝）、不可被
        判死自动释放（reconcile 跳过）、不可被常规 deactivate 释放；仅
        ``unlatch``（显式复位 reset_checked 回执成功后由 orchestrator 调用）
        解除。重复 latch 幂等（刷新原因）。
        """
        if module_id not in MOTION_MODULE_IDS:
            raise ValueError(f"未注册的运动模块: {module_id}")
        self._active = module_id
        self._activated_at = self._now()
        self._latch = (module_id, reason)

    def unlatch(self, module_id: str) -> None:
        """解除闩锁并释放占用（显式复位成功后的唯一解锁入口，工包 F）。"""
        if self._latch is not None and self._latch[0] == module_id:
            self._latch = None
            if self._active == module_id:
                self._active = None

    def require(self, module_id: str) -> None:
        """运动端点入口闸：module_id 未激活（空闲或被他人占用）时抛 `MotionBusyError`。"""
        if module_id not in MOTION_MODULE_IDS:
            raise ValueError(f"未注册的运动模块: {module_id}")
        self.reconcile()  # 入口先校正：僵死持有者过期后本模块可被激活（而非永远 409）
        if self._active != module_id:
            raise MotionBusyError(self._active)
