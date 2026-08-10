"""补偿经验状态管家（issue #308）：prepare → persist → publish 铁律的唯一拥有者。

所有对补偿经验的领域变更（学习入账、层/通道启停、板位姿跟随、锚点建档、清空、
失效链重载）只能经本 module 的具名窗口提交：从当前已发布快照构造新快照 →
原子持久化并校验 → 成功才一次性发布。持久化失败时旧快照继续生效，
内存真相与落盘真相任何时刻都是同一本账。同一把提交锁序列化所有变更，
杜绝读-改-写交错造成的静默覆盖（lost-update：学习入账与页面启停交错时
后写不再覆盖先写）。

估计数学留在 `compensation.py`（纯），持久化留在 `compensation_store.py`（原子写）；
本 module 只拥有「发布顺序与并发序列化」这一件事。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import replace

from embodied_agent.calibration.board_pose import BoardTransform, SlotObservation
from embodied_agent.calibration.compensation import CompensationDeviation, ToolPushCorrection
from embodied_agent.calibration.compensation_store import ExperienceState, PlacementCompensationStore


class CompensationExperience:
    """补偿经验的已发布快照与事务提交。

    调用方只能表达一次领域变化并得到成功后的新快照；拿不到可变的内部估计器，
    也无法绕过持久化直接发布。
    """

    def __init__(self, store: PlacementCompensationStore) -> None:
        self._store = store
        self._state = store.load_state()
        self._lock = asyncio.Lock()

    @property
    def current(self) -> ExperienceState:
        """当前已发布快照（只读值对象；任何变更必须走具名窗口）。"""
        return self._state

    async def record_observation(
        self,
        tray_key: str,
        deviation: CompensationDeviation,
        *,
        yaw_measured: bool,
        fingerprints: Mapping[str, str],
        tool_push_increment: ToolPushCorrection | None = None,
    ) -> tuple[bool, ExperienceState]:
        """学习入账：喂「残差负值」修正增量，绑定会话锁定的标定指纹。

        回执 (accepted, 新快照)：残差超拒收半径时 accepted=False、估计值不变
        （指纹重绑仍持久化，与既有会话检查点语义一致）。
        """
        accepted = False

        def prepare(state: ExperienceState) -> ExperienceState:
            nonlocal accepted
            # 旧调用方未提供朝向系增量时仅作兼容：把 dx/dy 视为已经在朝向系，
            # 生产会话始终显式传入 tool_push_increment。
            push_increment = tool_push_increment or ToolPushCorrection(deviation.dx_m, deviation.dy_m)
            estimator_deviation = (
                deviation if tool_push_increment is None else CompensationDeviation(yaw_deg=deviation.yaw_deg)
            )
            estimator, yaw_accepted = state.estimator.observed(tray_key, estimator_deviation, yaw_measured=yaw_measured)
            tool_push_estimator, push_accepted = state.tool_push_estimator.observed(push_increment)
            accepted = yaw_accepted and push_accepted
            checkpoint = state.for_session_checkpoint(fingerprints)
            if not accepted:
                return checkpoint
            return replace(
                checkpoint,
                estimator=estimator,
                tool_push_estimator=tool_push_estimator,
            )

        new_state = await self._commit(prepare)
        return accepted, new_state

    async def set_activation(
        self,
        *,
        global_active: bool | None = None,
        tray_active: bool | None = None,
        xy_active: bool | None = None,
        yaw_active: bool | None = None,
    ) -> ExperienceState:
        """启停补偿层与通道（不影响经验数据；指纹沿用经验采集时绑定值）。"""
        return await self._commit(
            lambda state: state.with_activation(
                global_active=global_active,
                tray_active=tray_active,
                xy_active=xy_active,
                yaw_active=yaw_active,
            )
        )

    async def apply_board_follow(
        self, transform: BoardTransform, observed_anchor: Mapping[str, SlotObservation]
    ) -> ExperienceState:
        """板位姿跟随：累计安全 yaw 的真实来源角并更新锚点，不改工具经验。"""
        return await self._commit(lambda state: state.with_board_follow(transform, observed_anchor))

    async def record_anchor(self, anchor: Mapping[str, SlotObservation]) -> ExperienceState:
        """锚点建档：学习会话记录 / v3 旧经验首局自举。不动估计值。"""
        return await self._commit(lambda state: state.with_board_anchor(anchor))

    async def reset(self, fingerprints: Mapping[str, str]) -> ExperienceState:
        """清空经验并绑定当前标定指纹；保留层/通道启停（issue #281），锚点随经验作废。"""
        return await self._commit(lambda state: state.reset_for_current_calibration(fingerprints))

    def reload(self) -> ExperienceState:
        """失效链重载（启动 / 垂直度标定变更后）：从盘重读并发布。

        同步读小文件，与既有调用场景（构造、标定变更回调）一致；不进入提交锁——
        重读语义是「以盘为准」，与并发提交的写-写序列化无关。
        """
        self._state = self._store.load_state()
        return self._state

    async def _commit(self, prepare: Callable[[ExperienceState], ExperienceState]) -> ExperienceState:
        """铁律流程：prepare → persist → publish。全 module 唯一，窗口不得自行编排。"""
        async with self._lock:
            new_state = prepare(self._state)
            await asyncio.to_thread(self._store.save_state, new_state)
            self._state = new_state
        return new_state


__all__ = ["CompensationExperience"]
