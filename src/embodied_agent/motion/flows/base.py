"""业务运动流程共享的快照读取与最小日志实现。"""

from __future__ import annotations

import json

from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationSnapshot


class MotionFlowBase:
    """仅供具体流程继承；不向业务层提供通用动作执行接口。"""

    flow: str

    def __init__(self, robot, snapshot: MotionConfigurationSnapshot, *, logger=None):
        self._robot = robot
        self._snapshot = snapshot
        self._logger = logger

    def _profile(self, action_id: MotionActionId) -> str:
        return self._snapshot.profile_for(action_id)

    def _recovery_snapshot(self) -> MotionConfigurationSnapshot:
        return self._snapshot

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
