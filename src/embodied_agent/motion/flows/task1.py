"""任务一的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase


class Task1Motion(MotionFlowBase):
    flow = "task1"

    async def move_to_task_card_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_task_card_observation",
            "scene_obs",
            MotionActionId.TASK1_TASK_CARD_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def return_home(self) -> bool:
        action_id = MotionActionId.TASK1_RETURN_HOME
        self._log("return_home", action_id)
        return await self._robot.go_home(self._profile(action_id))


__all__ = ["Task1Motion"]
