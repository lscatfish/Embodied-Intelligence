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

    async def move_selfcheck_line(self, pose) -> bool:
        """斜角自检抓放接触段直线移动（movel）——movej 关节曲线在块顶/台面
        接触段 xy 弓弯刮蹭、拖拽标定块污染 e 测量（issue #125 撞机教训，
        2026-09-24 现场发现自检舞步误用扫点 movej 原语）。"""
        action_id = MotionActionId.HOMOGRAPHY_SELF_CHECK_MOVE
        self._log("move_selfcheck_line", action_id)
        return await self._robot.move_line_to(pose, self._profile(action_id))

    async def lift_off_line(self, pose) -> bool:
        """标定开始贴块直上（movel）：anchor 后吸盘仍压在标定块顶，抬升起步段
        必须 XY 不动的直线——movej 关节曲线屈臂，吸盘在脱开前横拖块顶把块
        推离锚定点（issue #125 同源教训，2026-09-24 现场发现）。"""
        action_id = MotionActionId.HOMOGRAPHY_ANCHOR_LIFT
        self._log("lift_off_line", action_id)
        return await self._robot.move_line_to(pose, self._profile(action_id))


__all__ = ["HomographyMotion"]
