# SPDX-License-Identifier: Apache-2.0
"""任务二的机械臂运动语义接口。"""

from __future__ import annotations

from typing import Literal

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS, TASK_CARD_OBS


class Task2Motion(MotionFlowBase):
    flow = "task2"

    # 归中微移复用所在区观察位动作的档位（issue #673 期 5）：同一姿态族的 XY
    # 平移，场合语义一致；不新增动作目录项——assignments.json 键集校验是全等
    # 匹配，加项会破坏全部存量现场配置（无迁移机制）
    _CENTERING_ACTIONS = {
        "source": MotionActionId.TASK2_SOURCE_OBSERVATION,
        "target": MotionActionId.TASK2_TARGET_REOBSERVATION,
    }

    async def move_to_task_card_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_task_card_observation",
            TASK_CARD_OBS,
            MotionActionId.TASK2_TASK_CARD_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def move_to_centered_observation(self, pose: RobotPose, *, area: Literal["source", "target"]) -> bool:
        """归中观察位微移（issue #673 双拍精拍）：移到光轴对准目标的观察位。

        只改 xy 的微小平移（CenteredMeasurement 双拍的中段移位）；档位沿用
        所在区观察位动作（源区=前往物块观察位、目标区=复测观察位）。
        """
        action_id = self._CENTERING_ACTIONS[area]
        self._log("move_to_centered_observation", action_id)
        return await self._robot.move_to(pose, self._profile(action_id))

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
            TARGET_AREA_OBS,
            MotionActionId.TASK2_TARGET_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def move_to_source_observation(self) -> bool:
        return await self._goto_waypoint(
            "move_to_source_observation",
            SOURCE_AREA_OBS,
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

    async def place_on_block(self, target, carried) -> bool:
        """叠放定向放置（工包 E，issue #1814）：按持块姿态对齐承载块当前观测角。

        档位复用放置三键（approach/descend/ascend），无新目录项；不收 tray_key
        （叠放目标无槽位补偿语义）。
        """
        action_ids = (
            MotionActionId.TASK2_PLACE_APPROACH,
            MotionActionId.TASK2_PLACE_DESCEND,
            MotionActionId.TASK2_PLACE_ASCEND,
        )
        self._log("place_on_block", *action_ids)
        return await self._robot.place_oriented_at(target, carried, self._pick_place_speeds(action_ids))

    async def return_to_source(self, target, carried) -> bool:
        """持块定向归还原位（工包 E，issue #1814）：恢复链积木，工包 F 消费。

        保持抓取姿态回到源位释放（不走槽位补偿）；正常序列不调用——成功归还不
        写放置关系、原步骤仍失败，处置归恢复票。
        """
        action_ids = (
            MotionActionId.TASK2_PLACE_APPROACH,
            MotionActionId.TASK2_PLACE_DESCEND,
            MotionActionId.TASK2_PLACE_ASCEND,
        )
        self._log("return_to_source", *action_ids)
        return await self._robot.place_oriented_at(target, carried, self._pick_place_speeds(action_ids))

    async def reobserve_target(self) -> bool:
        return await self._goto_waypoint(
            "reobserve_target",
            TARGET_AREA_OBS,
            MotionActionId.TASK2_TARGET_REOBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def return_home(self) -> bool:
        action_id = MotionActionId.TASK2_RETURN_HOME
        self._log("return_home", action_id)
        return await self._robot.go_home(self._profile(action_id))


__all__ = ["Task2Motion"]
