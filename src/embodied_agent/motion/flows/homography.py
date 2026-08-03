"""Homography 标定的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase


class HomographyMotion(MotionFlowBase):
    flow = "homography"

    async def return_to_observation(self, waypoint: str) -> bool:
        return await self._goto_waypoint(
            "return_to_observation",
            waypoint,
            MotionActionId.HOMOGRAPHY_RETURN_TO_OBSERVATION,
        )

    async def move_sweep(self, pose) -> bool:
        action_id = MotionActionId.HOMOGRAPHY_SWEEP_MOVE
        self._log("move_sweep", action_id)
        return await self._robot.move_to(pose, self._profile(action_id))


__all__ = ["HomographyMotion"]
