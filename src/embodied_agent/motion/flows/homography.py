# SPDX-License-Identifier: Apache-2.0
"""Homography 标定的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase


class HomographyMotion(MotionFlowBase):
    flow = "homography"

    async def return_to_base(self, pose) -> bool:
        """回到扫点基准位姿（issue #670 期 2：anchor 归中后基准 = 归中观察位，
        不再是示教观察位；动作档案沿用回观察位——同一「回基准」速度语义）。"""
        action_id = MotionActionId.HOMOGRAPHY_RETURN_TO_OBSERVATION
        self._log("return_to_base", action_id)
        return await self._robot.move_to(pose, self._profile(action_id))

    async def move_sweep(self, pose) -> bool:
        action_id = MotionActionId.HOMOGRAPHY_SWEEP_MOVE
        self._log("move_sweep", action_id)
        return await self._robot.move_to(pose, self._profile(action_id))


__all__ = ["HomographyMotion"]
