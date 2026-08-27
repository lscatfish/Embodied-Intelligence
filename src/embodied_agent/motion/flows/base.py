# SPDX-License-Identifier: Apache-2.0
"""业务运动流程共享的快照读取与最小日志实现。"""

from __future__ import annotations

import json

from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationSnapshot
from robot_protocol.speed import PickPlaceSpeeds


class MotionFlowBase:
    """仅供具体流程继承；不向业务层提供通用动作执行接口。"""

    flow: str

    def __init__(self, robot, snapshot: MotionConfigurationSnapshot, *, logger=None):
        self._robot = robot
        self._snapshot = snapshot
        self._logger = logger

    @property
    def snapshot(self) -> MotionConfigurationSnapshot:
        """绑定本流程的不可变配置快照（供 MotionManager 派生同快照的恢复对象）。"""
        return self._snapshot

    def _profile(self, action_id: MotionActionId) -> str:
        return self._snapshot.profile_for(action_id)

    def _log(self, operation: str, *action_ids: MotionActionId) -> None:
        if self._logger is None:
            return
        actions = {
            action_id.value: {
                "profile": self._profile(action_id),
                "over_recommended": self._snapshot.is_over_recommended(action_id),
            }
            for action_id in action_ids
        }
        data = json.dumps(
            {"flow": self.flow, "operation": operation, "revision": self._snapshot.revision, "actions": actions},
            ensure_ascii=False,
            sort_keys=True,
        )
        self._logger.log("motion", "execute", data)

    def _pick_place_speeds(self, action_ids: tuple[MotionActionId, MotionActionId, MotionActionId]) -> PickPlaceSpeeds:
        """按接近、下降、抬升三项动作解析复合抓放档案。"""
        return PickPlaceSpeeds(
            hover=self._profile(action_ids[0]),
            descend=self._profile(action_ids[1]),
            ascend=self._profile(action_ids[2]),
        )

    async def _pick(
        self, operation: str, target, action_ids: tuple[MotionActionId, MotionActionId, MotionActionId]
    ) -> bool:
        self._log(operation, *action_ids)
        return await self._robot.pick_at(target, self._pick_place_speeds(action_ids))

    async def _place(
        self,
        operation: str,
        target,
        action_ids: tuple[MotionActionId, MotionActionId, MotionActionId],
        *,
        tray_key: str | None = None,
    ) -> bool:
        self._log(operation, *action_ids)
        return await self._robot.place_at(target, self._pick_place_speeds(action_ids), tray_key=tray_key)

    async def _goto_waypoint(
        self,
        operation: str,
        waypoint: str,
        action_id: MotionActionId,
        *,
        missing_fallback: MotionActionId | None = None,
    ) -> bool:
        self._log(operation, action_id)
        try:
            return await self._robot.goto_waypoint(waypoint, self._profile(action_id))
        except KeyError:
            if missing_fallback is None:
                raise
            self._log("missing_waypoint_home", missing_fallback)
            return await self._robot.go_home(self._profile(missing_fallback))
