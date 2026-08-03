"""颜色识别调试的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase
from embodied_agent.robot.speed import PickPlaceSpeeds


class ColorDebugMotion(MotionFlowBase):
    flow = "color_debug"

    async def move_to_target_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_target_observation",
            "target_area_obs",
            MotionActionId.COLOR_DEBUG_TARGET_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def move_to_source_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_source_observation",
            "source_area_obs",
            MotionActionId.COLOR_DEBUG_SOURCE_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def pick_block(self, target) -> bool:
        actions = (
            MotionActionId.COLOR_DEBUG_PICK_APPROACH,
            MotionActionId.COLOR_DEBUG_PICK_DESCEND,
            MotionActionId.COLOR_DEBUG_PICK_ASCEND,
        )
        self._log("pick_block", *actions)
        return await self._robot.pick_at(
            target,
            PickPlaceSpeeds(
                hover=self._profile(actions[0]),
                descend=self._profile(actions[1]),
                ascend=self._profile(actions[2]),
            ),
        )

    async def place_block(self, target) -> bool:
        actions = (
            MotionActionId.COLOR_DEBUG_PLACE_APPROACH,
            MotionActionId.COLOR_DEBUG_PLACE_DESCEND,
            MotionActionId.COLOR_DEBUG_PLACE_ASCEND,
        )
        self._log("place_block", *actions)
        return await self._robot.place_at(
            target,
            PickPlaceSpeeds(
                hover=self._profile(actions[0]),
                descend=self._profile(actions[1]),
                ascend=self._profile(actions[2]),
            ),
        )

    async def reobserve_target(self) -> bool:
        return await self._goto_waypoint(
            "reobserve_target",
            "target_area_obs",
            MotionActionId.COLOR_DEBUG_TARGET_REOBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )


__all__ = ["ColorDebugMotion"]
