"""运动配置快照到流程语义对象的组合入口。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

from embodied_agent.motion.configuration import (
    MotionConfigurationRepository,
    MotionConfigurationSnapshot,
    OverrideConfirmation,
)
from embodied_agent.motion.flows.base import MotionFlowBase
from embodied_agent.motion.flows.color_debug import ColorDebugMotion
from embodied_agent.motion.flows.homography import HomographyMotion
from embodied_agent.motion.flows.manual import ManualMotion
from embodied_agent.motion.flows.placement import PlacementMotion
from embodied_agent.motion.flows.recovery import RecoveryMotion
from embodied_agent.motion.flows.task1 import Task1Motion
from embodied_agent.motion.flows.task2 import Task2Motion


class MotionManager:
    """为每次业务流程创建绑定不可变配置快照的运动对象。"""

    def __init__(self, repository: MotionConfigurationRepository, robot, *, logger=None):
        self._repository = repository
        self._robot = robot
        self._logger = logger

    async def start_task2(self) -> Task2Motion:
        return Task2Motion(self._robot, await self._load_snapshot(), logger=self._logger)

    async def start_task1(self) -> Task1Motion:
        return Task1Motion(self._robot, await self._load_snapshot(), logger=self._logger)

    async def start_color_debug(self) -> ColorDebugMotion:
        return ColorDebugMotion(self._robot, await self._load_snapshot(), logger=self._logger)

    async def start_homography(self) -> HomographyMotion:
        return HomographyMotion(self._robot, await self._load_snapshot(), logger=self._logger)

    async def start_placement(self) -> PlacementMotion:
        return PlacementMotion(self._robot, await self._load_snapshot(), logger=self._logger)

    async def manual(self) -> ManualMotion:
        return ManualMotion(self._robot, await self._load_snapshot(), logger=self._logger)

    async def recovery(self) -> RecoveryMotion:
        return RecoveryMotion(self._robot, await self._load_snapshot(), logger=self._logger)

    def recovery_for(self, flow: MotionFlowBase) -> RecoveryMotion:
        """创建与既有业务流程使用同一配置快照的恢复动作。"""
        return RecoveryMotion(self._robot, flow._recovery_snapshot(), logger=self._logger)

    async def _load_snapshot(self) -> MotionConfigurationSnapshot:
        return await asyncio.to_thread(self._repository.load)

    def load_configuration(self) -> MotionConfigurationSnapshot:
        """读取供配置界面使用的完整不可变快照。"""
        return self._repository.load()

    def save_configuration(
        self,
        assignments: Mapping[str, str],
        *,
        expected_revision: int,
        confirmations: tuple[OverrideConfirmation, ...] = (),
    ) -> MotionConfigurationSnapshot:
        """保存完整草稿；revision、超档确认和原子写入由仓库统一校验。"""
        return self._repository.save(
            assignments,
            expected_revision=expected_revision,
            confirmations=confirmations,
        )


__all__ = ["MotionManager"]
