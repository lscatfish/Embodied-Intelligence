# SPDX-License-Identifier: Apache-2.0
"""恢复与复位的机械臂运动语义接口。"""

from __future__ import annotations

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase
from embodied_agent.robot.service import ResetReceipt


class RecoveryMotion(MotionFlowBase):
    flow = "recovery"

    async def reset_after_agent_event(self) -> None:
        action_id = MotionActionId.RECOVERY_AGENT_HOME
        self._log("reset_after_agent_event", action_id)
        await self._robot.reset(self._profile(action_id))

    async def reset_halted_task(self) -> ResetReceipt:
        """ERROR 停留闩的显式复位（工包 F，issue #1815）：严格入口 reset_checked 的回执。

        与 reset_after_agent_event 的差异：不清闩不判成功由回执说话——
        ``commands_completed=False`` 时调用方（orchestrator）保持 ERROR 与运动枢纽闩。
        """
        action_id = MotionActionId.RECOVERY_AGENT_HOME
        self._log("reset_halted_task", action_id)
        return await self._robot.reset_checked(self._profile(action_id))

    async def manual_home(self) -> bool:
        action_id = MotionActionId.RECOVERY_MANUAL_HOME
        self._log("manual_home", action_id)
        return await self._robot.go_home(self._profile(action_id))


__all__ = ["RecoveryMotion"]
