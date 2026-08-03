"""调试与手动操作的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase


class ManualMotion(MotionFlowBase):
    flow = "manual"

    async def goto_named(self, name: str) -> bool:
        return await self._goto_waypoint("goto_named", name, MotionActionId.MANUAL_NAMED_WAYPOINT)

    async def move_joint(self, pose) -> bool:
        action_id = MotionActionId.MANUAL_ABSOLUTE_JOINT
        self._log("move_joint", action_id)
        return await self._robot.move_to(pose, self._profile(action_id))

    async def move_linear(self, pose) -> bool:
        action_id = MotionActionId.MANUAL_ABSOLUTE_LINEAR
        self._log("move_linear", action_id)
        return await self._robot.move_line_to(pose, self._profile(action_id))

    async def move_relative(self, dx: float, dy: float, dz: float) -> bool:
        action_id = MotionActionId.MANUAL_RELATIVE_TRANSLATION
        self._log("move_relative", action_id)
        return await self._robot.move_rel(dx, dy, dz, self._profile(action_id))

    async def rotate_relative(self, droll: float, dpitch: float, dyaw: float) -> bool:
        action_id = MotionActionId.MANUAL_RELATIVE_ROTATION
        self._log("rotate_relative", action_id)
        return await self._robot.rotate_rel(droll, dpitch, dyaw, self._profile(action_id))


__all__ = ["ManualMotion"]
