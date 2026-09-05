# SPDX-License-Identifier: Apache-2.0
"""任务二的机械臂运动语义接口。"""

from __future__ import annotations

from typing import Literal

from embodied_agent.motion.configuration import MotionActionId
from embodied_agent.motion.flows.base import MotionFlowBase
from embodied_agent.robot.waypoint import pose_is_taught
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import (
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TARGET_CARRY_OBS,
    TASK_CARD_OBS,
)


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

    async def reobserve_target(self) -> bool:
        return await self._goto_waypoint(
            "reobserve_target",
            TARGET_AREA_OBS,
            MotionActionId.TASK2_TARGET_REOBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def move_to_target_carry_observation(self, waypoint: str | None = None) -> bool:
        """移动到目标侧持块观察位（#1398 携带观察独立位，不默认复用空载
        target_area_obs）。

        waypoint=None 取主位 ``TARGET_CARRY_OBS``。档位复用
        ``TASK2_TARGET_REOBSERVATION``（目标区复测观察位动作——同一姿态族的
        目标侧观察语义；assignments.json 键集全等校验，不新增动作目录项，
        复用关系见 motion/AGENTS.md）。

        未示教/缺航点恒返回 False（不触发 go_home 回退）——调用方按失败次数换候选
        持块观察点，不回退空载观察位；``missing_fallback`` 只作已示教点位在途删除
        的运行时防御（正常情况下不可达）。
        """
        waypoint = waypoint if waypoint is not None else TARGET_CARRY_OBS
        if not pose_is_taught(self._robot.waypoint_pose(waypoint)):
            return False
        return await self._goto_waypoint(
            "move_to_target_carry_observation",
            waypoint,
            MotionActionId.TASK2_TARGET_REOBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )

    async def return_to_pick_origin(self, origin, target) -> bool:
        """携带失败恢复（#1399）：回源区观察位 → 移动到 target XY/yaw/Z → place 语义释放。

        只做运动语义：不重新计算高度、不读取工作区——恢复目标（原位放回 / 安全
        释放位）由 step 恢复链经 ``VisionService.build_recovery_target`` 组装后传入
        （``origin`` 仅作语义入参，档位复用现有放置档；未来如需按源区语义分档在
        本方法内扩展）。档位复用：回源区观察位 = ``TASK2_SOURCE_OBSERVATION``
        （与 ``move_to_source_observation`` 同档）、释放 = 放置三档
        ``TASK2_PLACE_APPROACH/DESCEND/ASCEND``（与 ``place_block`` 同档，不新增
        动作目录项，assignments.json 键集全等校验，复用关系见 motion/AGENTS.md）。
        """
        await self._goto_waypoint(
            "return_to_pick_origin",
            SOURCE_AREA_OBS,
            MotionActionId.TASK2_SOURCE_OBSERVATION,
            missing_fallback=MotionActionId.RECOVERY_MISSING_WAYPOINT_HOME,
        )
        return await self._place(
            "return_to_pick_origin",
            target,
            (
                MotionActionId.TASK2_PLACE_APPROACH,
                MotionActionId.TASK2_PLACE_DESCEND,
                MotionActionId.TASK2_PLACE_ASCEND,
            ),
        )

    async def return_home(self) -> bool:
        action_id = MotionActionId.TASK2_RETURN_HOME
        self._log("return_home", action_id)
        return await self._robot.go_home(self._profile(action_id))


__all__ = ["Task2Motion"]
