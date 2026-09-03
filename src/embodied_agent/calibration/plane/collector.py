# SPDX-License-Identifier: Apache-2.0
"""平面标定阶段采样协作者（issue #842 自 ``plane/session`` 独立成件，照 homography ``SweepPointScanner`` 先例）。

``PlaneSampleCollector`` 是 slot/table 两步骤共用的子动作单点实现；会话错误类
``PlaneCalibrationError`` 在 ``plane/errors``。阶段身份是显式参数（``phase``）
而非会话隐式状态。

拍照/网格扫交叉校验已退役（issue #1332）：面积估高对掩码面积漂移灵敏，
连同单目估高链一并退出标定流程——台面与槽面各自单点一次直接接触即建立
平面基准（ADR 0030），不再有视觉交叉校验子动作。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from embodied_agent.calibration.plane.errors import PlaneCalibrationError

if TYPE_CHECKING:
    from embodied_agent.calibration.plane.session import PlaneCalibrationSession
    from embodied_agent.config import AppConfig


class PlaneSampleCollector:
    """阶段采样协作者：slot/table 两步骤共用的触摸入账单点实现。

    阶段身份是显式参数（``phase`` ∈ slot/table，由步骤自身传入）而非会话隐式
    状态——删除任一步骤不影响另一阶段的采样语义（规范 §2.2 硬条款 1）。
    """

    def __init__(
        self,
        *,
        robot,
        waypoints,
        config: AppConfig | None,
        log: Callable[[str, str], None],
    ):
        self._robot = robot
        self._waypoints = waypoints
        self._config = config
        self._log = log

    async def touch(self, session: "PlaneCalibrationSession", phase: str) -> dict:
        """记录一次触摸（阶段 A 裸托盘槽面 / 阶段 B 裸台面）：GETPOSE z 入账。

        高度只信触摸（issue #660/#661/#1332）：两个平面各自单点一次直接接触
        即建立基准（台面足够平整，不要求空间多点或重复采样）。校验当前 z 比
        本阶段观察位至少低 anchor_min_drop_m（防把观察位高度当触摸，issue #190 同口径）。
        """
        pose = await self._robot.get_pose()
        waypoint = session.table_waypoint if phase == "table" else session.slot_waypoint
        obs = self._waypoints.get(waypoint)
        min_drop = self._config.anchor_min_drop_m
        if obs is not None and obs.z - pose.z < min_drop:
            target = "盘面" if phase == "slot" else "裸台面"
            raise PlaneCalibrationError(
                f"臂还在观察位附近（当前 z={pose.z * 1000:.0f}mm，观察位 z={obs.z * 1000:.0f}mm）。"
                f"请先点动下降轻触{target}（z 至少比观察位低 {min_drop * 1000:.0f}mm），再记录触摸"
            )
        samples = session.slot_touch_samples if phase == "slot" else session.table_touch_samples
        samples.append(pose.z)
        self._log(
            "plane_calibration_touch",
            f"触摸入账（阶段 {phase}）: z={pose.z * 1000:.1f}mm（第 {len(samples)} 点）",
        )
        return {
            "ok": True,
            "phase": phase,
            "touch_z": pose.z,
            "slot_touch_count": len(session.slot_touch_samples),
            "table_touch_count": len(session.table_touch_samples),
        }


__all__ = ["PlaneSampleCollector"]
