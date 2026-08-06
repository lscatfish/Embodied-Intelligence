"""任务二的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase


class Task2Motion(MotionFlowBase):
    flow = "task2"

    async def move_to_task_card_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_task_card_observation",
            "task_card_obs",
            MotionActionId.TASK2_TASK_CARD_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def sample_source_prior(self, waypoint: str) -> bool:
        return await self._goto_waypoint(
            "sample_source_prior",
            waypoint,
            MotionActionId.TASK2_SOURCE_PRIOR_SAMPLING,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def sample_target_prior(self, waypoint: str) -> bool:
        return await self._goto_waypoint(
            "sample_target_prior",
            waypoint,
            MotionActionId.TASK2_TARGET_PRIOR_SAMPLING,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def move_to_target_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_target_observation",
            "target_area_obs",
            MotionActionId.TASK2_TARGET_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def move_to_source_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_source_observation",
            "source_area_obs",
            MotionActionId.TASK2_SOURCE_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def pick_block(self, target) -> bool:
        return await self._pick(
            "pick_block",
            target,
            (
                MotionActionId.TASK2_PICK_APPROACH,
                MotionActionId.TASK2_PICK_DESCEND,
                MotionActionId.TASK2_PICK_ASCEND,
            ),
        )

    async def place_block(self, target, *, tray_key: str | None = None) -> bool:
        return await self._place(
            "place_block",
            target,
            (
                MotionActionId.TASK2_PLACE_APPROACH,
                MotionActionId.TASK2_PLACE_DESCEND,
                MotionActionId.TASK2_PLACE_ASCEND,
            ),
            tray_key=tray_key,
        )

    async def reobserve_target(self) -> bool:
        return await self._goto_waypoint(
            "reobserve_target",
            "target_area_obs",
            MotionActionId.TASK2_TARGET_REOBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def return_home(self) -> bool:
        action_id = MotionActionId.TASK2_RETURN_HOME
        self._log("return_home", action_id)
        return await self._robot.go_home(self._profile(action_id))


__all__ = ["Task2Motion"]
