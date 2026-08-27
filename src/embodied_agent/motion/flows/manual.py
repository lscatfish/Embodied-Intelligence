# SPDX-License-Identifier: Apache-2.0
"""调试与手动操作的机械臂运动语义接口。"""

from __future__ import annotations

import math

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase

# 单步点动的合法轴（平移 / 旋转各三轴）
JOG_TRANSLATION_AXES = ("x", "y", "z")
JOG_ROTATION_AXES = ("roll", "pitch", "yaw")


def jog_step_deltas(
    axis: str,
    direction: int,
    translation_step_mm: float,
    rotation_step_deg: float,
) -> tuple[str, tuple[float, float, float]]:
    """单步点动的 axis/direction/步长 → 平移增量（米）或旋转增量（弧度）。

    统一运动控制（issue #667 期 4a 起）的唯一映射实现，供 `/api/motion/jog`
    消费（旧 `/api/debug/arm/jog` 已随 4c 删除）：平移轴取 translation_step_mm 换算米，
    旋转轴取 rotation_step_deg 换算弧度。返回
    ``("translation", (dx, dy, dz))`` 或 ``("rotation", (droll, dpitch, dyaw))``；
    direction 非 ±1 或 axis 非法抛 ValueError（调用端点转 400）。
    """
    if direction not in (1, -1):
        raise ValueError("direction 必须为 +1 或 -1")
    if axis in JOG_TRANSLATION_AXES:
        deltas = {"x": 0.0, "y": 0.0, "z": 0.0}
        deltas[axis] = direction * translation_step_mm / 1000.0
        return "translation", (deltas["x"], deltas["y"], deltas["z"])
    if axis in JOG_ROTATION_AXES:
        step_rad = direction * math.radians(rotation_step_deg)
        deltas = {"roll": 0.0, "pitch": 0.0, "yaw": 0.0}
        deltas[axis] = step_rad
        return "rotation", (deltas["roll"], deltas["pitch"], deltas["yaw"])
    raise ValueError(f"非法 axis: {axis}（应为 x/y/z/roll/pitch/yaw）")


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


__all__ = ["ManualMotion", "jog_step_deltas"]
