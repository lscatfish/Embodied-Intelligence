# SPDX-License-Identifier: Apache-2.0
"""恢复与复位的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase


class RecoveryMotion(MotionFlowBase):
    flow = "recovery"

    async def reset_after_agent_event(self) -> None:
        action_id = MotionActionId.RECOVERY_AGENT_HOME
        self._log("reset_after_agent_event", action_id)
        await self._robot.reset(self._profile(action_id))

    async def manual_home(self) -> bool:
        action_id = MotionActionId.RECOVERY_MANUAL_HOME
        self._log("manual_home", action_id)
        return await self._robot.go_home(self._profile(action_id))


__all__ = ["RecoveryMotion"]
