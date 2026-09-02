# SPDX-License-Identifier: Apache-2.0
"""放置校正会话的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS


class PlacementMotion(MotionFlowBase):
    flow = "placement"

    async def move_to_source_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_source_observation", SOURCE_AREA_OBS, MotionActionId.PLACEMENT_SOURCE_OBSERVATION
        )

    async def sample_source_prior(self, waypoint: str) -> bool:
        """goto 任意源区观察站位（issue #1332 多目换位；复用任务二源区采样动作，
        不新增动作目录项——assignments.json 键集全等校验会破坏存量现场配置）。"""
        return await self._goto_waypoint(
            "sample_block_station",
            waypoint,
            MotionActionId.TASK2_SOURCE_PRIOR_SAMPLING,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def move_to_centered_observation(self, pose: RobotPose, *, area: str) -> bool:
        """归中观察位微移（issue #1332 多目 framing；沿任务二源区观察位档位）。"""
        action_id = MotionActionId.TASK2_SOURCE_OBSERVATION
        self._log("move_to_centered_observation", action_id)
        return await self._robot.move_to(pose, self._profile(action_id))

    async def pick_block(self, target) -> bool:
        return await self._pick(
            "pick_block",
            target,
            (
                MotionActionId.PLACEMENT_PICK_APPROACH,
                MotionActionId.PLACEMENT_PICK_DESCEND,
                MotionActionId.PLACEMENT_PICK_ASCEND,
            ),
        )

    async def move_to_target_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_target_observation", TARGET_AREA_OBS, MotionActionId.PLACEMENT_TARGET_OBSERVATION
        )

    async def move_to_place_hover(self, pose) -> bool:
        action_id = MotionActionId.PLACEMENT_PLACE_APPROACH
        self._log("move_to_place_hover", action_id)
        return await self._robot.move_line_to(pose, self._profile(action_id))

    async def move_near_tray(self, pose) -> bool:
        action_id = MotionActionId.PLACEMENT_NEAR_TRAY
        self._log("move_near_tray", action_id)
        return await self._robot.move_line_to(pose, self._profile(action_id))

    async def jog_translation(self, dx: float, dy: float, dz: float) -> bool:
        action_id = MotionActionId.PLACEMENT_TRANSLATION_JOG
        self._log("jog_translation", action_id)
        return await self._robot.move_rel(dx, dy, dz, self._profile(action_id))

    async def jog_rotation(self, droll: float, dpitch: float, dyaw: float) -> bool:
        action_id = MotionActionId.PLACEMENT_ROTATION_JOG
        self._log("jog_rotation", action_id)
        return await self._robot.rotate_rel(droll, dpitch, dyaw, self._profile(action_id))

    async def ascend_after_release(self, pose) -> bool:
        action_id = MotionActionId.RECOVERY_PLACEMENT_RELEASE_ASCEND
        self._log("ascend_after_release", action_id)
        return await self._robot.move_line_to(pose, self._profile(action_id))

    async def safe_ascend(self, pose) -> bool:
        action_id = MotionActionId.RECOVERY_PLACEMENT_UNCERTAIN_ASCEND
        self._log("safe_ascend", action_id)
        return await self._robot.move_line_to(pose, self._profile(action_id))


__all__ = ["PlacementMotion"]
