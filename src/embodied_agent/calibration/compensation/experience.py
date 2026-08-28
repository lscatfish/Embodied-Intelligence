# SPDX-License-Identifier: Apache-2.0
"""补偿经验状态管家（issue #308）：prepare → persist → publish 铁律的唯一拥有者。

所有对补偿经验的领域变更（学习入账、层/通道启停、板位姿跟随、锚点建档、清空、
失效链重载）只能经本 module 的具名窗口提交：从当前已发布快照构造新快照 →
原子持久化并校验 → 成功才一次性发布。持久化失败时旧快照继续生效，
内存真相与落盘真相任何时刻都是同一本账。同一把提交锁序列化所有变更，
杜绝读-改-写交错造成的静默覆盖（lost-update：学习入账与页面启停交错时
后写不再覆盖先写）。

估计数学留在 `compensation/core.py`（纯），持久化留在 `compensation/store.py`（原子写）；
本 module 只拥有「发布顺序与并发序列化」这一件事。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import replace

from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation
from embodied_agent.calibration.compensation.estimator import IngestionReceipt
from embodied_agent.calibration.compensation.store import ExperienceState, PlacementCompensationStore
from robot_protocol.compensation_math import ToolPushCorrection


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
        *,
        yaw_sample_deg: float | None,
        fingerprints: Mapping[str, str],
        tool_push_increment: ToolPushCorrection,
    ) -> tuple[bool, ExperienceState]:
        """学习入账：喂「残差负值」修正增量，绑定会话锁定的标定指纹。

        yaw_sample_deg 为 None（框角守卫拒学/yaw 超上限）时 yaw 通道保持既有估计；
        v6 起 yaw 入账不再按托盘拆分（单层共享，ADR 0013）。
        回执 (accepted, 新快照)：增量被闸门（拒收半径/自适应幅值门）拦截时
        accepted=False、修正量不变（指纹重绑仍持久化，与既有会话检查点语义一致）；
        幅值门待定链（issue #547 范式迁移判据）是计数证据而非修正量，拒收也随快照
        持久化——否则连续同向超门样本永远无法累计到迁移阈值。
        """
        accepted = False

        def prepare(state: ExperienceState) -> ExperienceState:
            nonlocal accepted
            # 指纹失效=作废（issue #659）：未绑定态的首笔入账先把旧估计/锚点/板 yaw 偏移
            # 按 reset 语义清零再绑定——失效不是「沉睡到下一笔入账时复活」。现场实锤：
            # 重标定后首笔入账把旧板偏移 +69.97° 与旧学习 +2.36° 原样重绑到新指纹，
            # 幻影修正 −17.67° 施加到整轮放置（旧值随 checkpoint 重绑即生效）。
            if not state.is_bound_to(fingerprints):
                state = state.reset_for_current_calibration(fingerprints)
            # 两通道统一入账回执（ADR 0021）：yaw 通道无闸门恒 accepted，
            # 工具推压通道裁决经 GatedIngestionPolicy（拒收/范式迁移语义已内聚进策略）。
            estimator, _yaw_receipt = (
                state.estimator.observed(yaw_sample_deg)
                if yaw_sample_deg is not None
                else (state.estimator, IngestionReceipt(accepted=True))
            )
            tool_push_estimator, push_receipt = state.tool_push_estimator.observed(tool_push_increment)
            accepted = push_receipt.accepted
            checkpoint = state.for_session_checkpoint(fingerprints)
            if not accepted:
                # 修正量不变（拒收路径不动 correction），但待定链必须入账
                return replace(checkpoint, tool_push_estimator=tool_push_estimator)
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
        xy_active: bool | None = None,
        yaw_active: bool | None = None,
    ) -> ExperienceState:
        """启停补偿通道（不影响经验数据；指纹沿用经验采集时绑定值）。"""
        return await self._commit(
            lambda state: state.with_activation(
                xy_active=xy_active,
                yaw_active=yaw_active,
            )
        )

    async def apply_board_follow(
        self, transform: BoardTransform, observed_anchor: Mapping[str, SlotObservation]
    ) -> ExperienceState:
        """板位姿跟随：累计安全 yaw 的真实来源角并更新锚点，不改工具经验。"""
        return await self._commit(lambda state: state.with_board_follow(transform, observed_anchor))

    async def record_anchor(
        self, anchor: Mapping[str, SlotObservation], *, fingerprints: Mapping[str, str] | None = None
    ) -> ExperienceState:
        """锚点建档：学习会话记录 / v3 旧经验首局自举。不动估计值。

        指纹失效=作废（issue #659）：给定当前标定指纹且经验未绑定到它时，先按
        reset 语义清零估计/锚点/板 yaw 偏移再绑定建档——旧世界的板位姿事实不得
        随新锚点混入新账。fingerprints 缺省（缺标定层解析不到）保持旧语义只建档。
        """

        def prepare(state: ExperienceState) -> ExperienceState:
            if fingerprints is not None and not state.is_bound_to(fingerprints):
                state = state.reset_for_current_calibration(fingerprints)
            return state.with_board_anchor(anchor)

        return await self._commit(prepare)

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
