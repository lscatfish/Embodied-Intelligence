# SPDX-License-Identifier: Apache-2.0
"""反应式视觉搜索（issue #341，ADR 0014）。

现拍找不到槽（槽出视野）时的恢复机制：遍历本区已配置站位重新观测。
块侧恢复已由多目测量的候选观察位序列取代（issue #1332）。
搜索视点与建图站位同构（同 Z 同姿态纯 XY 平移，经观察位 XY 补偿复用标定属主
标定层），零新标定；空检出站位原地重拍一次（~1s，覆盖裁判手瞬挡的时序坏运气）。
搜索站位来自 runtime_config 配置（issue #550，经注入的 StationProvider 读取，
现场加站位不动代码）。

所有权边界：块侧找到即用当次坐标，不写任何模型（块侧无模型）；槽侧每帧观测入池
拼 constellation，裁决交 BoardPoseFollower 既有单口（resolve_recovery），本对象
不碰锚点/先验/补偿状态。搜索只在失败时触发，正常路径零开销。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from embodied_agent.agent.tasks.assembly.prior import (
    MappingStation,
    eligible_stations,
)
from embodied_agent.calibration.board.pose import SlotObservation

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.observation_stations import StationProvider
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.models import TrayObject
    from embodied_agent.vision.service import VisionService

# 跨帧同名观测合并阈（米）：与就近排除集半径同口径；>20mm 判冲突，最新帧胜、旧观测退役
_MERGE_TOLERANCE_M = 0.02
# 槽侧早停条件：目标槽已找到且观测池足以重建板位姿（刚体拟合 ≥3 点）
_POOL_READY_COUNT = 3


@dataclass(frozen=True)
class BoardSearchResult:
    """槽侧搜索产物：目标色槽的当次原生观测（带 capture_pose）+ 跨站位拼出的观测池。"""

    tray: TrayObject
    observed: dict[str, SlotObservation]


class VisualSearcher:
    """反应式视觉搜索。公开入口：reobserve_board（槽侧）。

    块侧搜索已退役（issue #1332）：块定位与高度统一走多目测量
    （vision/multiview.py），候选观察位序列遍历即恢复，不再有独立的
    块出视野搜索路径。依赖经构造期显式注入（issue #429）：
    robot/vision/workspace/log/cancel + stations（站位提供者，读取
    runtime_config 配置，issue #550）；板跟随裁决方不持有，由
    reobserve_board 调用时经 follower 参数传入。
    """

    def __init__(
        self,
        robot: RobotService,
        vision: VisionService,
        workspace: AssemblyWorkspace,
        log: Callable[[str, str, str], None],
        cancel: CancellationGuard,
        *,
        stations: StationProvider,
        retry_delay_s: float = 1.0,
    ):
        self._robot = robot
        self._vision = vision
        self._workspace = workspace
        self._log = log
        self._cancel = cancel
        self._stations_provider = stations
        # 空检出站位原地重拍间隔（秒）：给裁判的手一个离开的时间窗，一次性时序重试，非兜底嵌套
        self._retry_delay_s = retry_delay_s

    async def reobserve_board(
        self, target_color: str, *, motion, follower: BoardPoseFollower | None
    ) -> BoardSearchResult | None:
        """遍历目标区站位,每帧槽观测入池（同色跨帧最新胜）;目标槽找到且池 ≥3 早停。

        follower 由调用方显式传入（issue #429）;None = 板跟随未接线（旧行为边界）,
        无观测编排可用,不搜索直接返 None。返回目标槽原生观测 + 合并观测池
        （交 BoardPoseFollower.resolve_recovery 裁决）;遍历完仍缺目标槽返 None。
        命中后把发现站位记为目标区首选观察位。
        """
        if follower is None:
            # 板跟随未接线（旧行为边界）：无观测编排可用,不搜索
            return None
        self._log("agent", "search_start", f"目标区视觉搜索:{target_color}槽")
        pool: dict[str, SlotObservation] = {}
        tray: TrayObject | None = None
        for station in self._stations():
            self._cancel.checkpoint()
            await motion.sample_target_prior(station.waypoint)
            board = await self._shoot_with_retry(station, lambda: self._observe_nonempty(follower, station))
            if board is None:
                continue
            self._merge_pool(pool, board.pool, station)
            if tray is None and target_color in board.trays:
                tray = board.trays[target_color]
                self._workspace.set_preferred_station("target", (station.waypoint, station.calibration_owner))
                self._log("agent", "search_found", f"站位 {station.waypoint} 找到{target_color}槽,记为目标区首选观察位")
            if tray is not None and len(pool) >= _POOL_READY_COUNT:
                break
        if tray is None:
            self._log("agent", "search_exhausted", f"目标区站位遍历完仍缺{target_color}槽")
            return None
        return BoardSearchResult(tray=tray, observed=pool)

    # ─── 内部 ───

    async def _shoot_with_retry(self, station: MappingStation, shoot):
        """单站位观测纪律：空检出原地等 ~1s 重拍一次（裁判手瞬挡的一次性时序重试，
        非兜底嵌套）；仍空记未覆盖返 None。shoot 为返回结果或 None 的观测闭包。"""
        result = await shoot()
        if result is not None:
            return result
        self._log("agent", "search_retry", f"站位 {station.waypoint} 空检出,{self._retry_delay_s:.0f}s 后原地重拍")
        await asyncio.sleep(self._retry_delay_s)
        result = await shoot()
        if result is None:
            self._log("agent", "search_station_empty", f"站位 {station.waypoint} 未覆盖")
        return result

    @staticmethod
    async def _observe_nonempty(follower, station: MappingStation):
        """全板观测收敛为「池空 = None」（与块侧 None 语义同构，共用重拍纪律）。"""
        board = await follower.observe_board_at(station)
        return board if board.pool else None

    def _stations(self) -> list[MappingStation]:
        """本区有效站位（未示教跳过/重复去重，与建图同一份过滤纪律）。

        站位序来自配置（StationProvider 已按区过滤检测类别，这里不再重复过滤）。
        """
        area = "target"
        eligible, _skipped = eligible_stations(
            self._stations_provider.stations(area),
            self._robot.waypoint_pose,
            on_skip=lambda station, reason: self._log(
                "agent", "search_skip_station", f"站位 {station.waypoint} {reason},跳过"
            ),
        )
        return eligible

    def _merge_pool(
        self, pool: dict[str, SlotObservation], fresh: dict[str, SlotObservation], station: MappingStation
    ) -> None:
        """同色跨帧最新胜:≤20mm 视为同一槽的重复测量(覆盖为新值);>20mm 判冲突,
        最新帧胜、旧观测退役,冲突落日志不报警(ADR 0014:任何早期观测都不是最终真相)。"""
        for key, obs in fresh.items():
            previous = pool.get(key)
            if previous is not None:
                distance = math.hypot(obs.x_m - previous.x_m, obs.y_m - previous.y_m)
                if distance > _MERGE_TOLERANCE_M:
                    self._log(
                        "agent",
                        "search_observation_conflict",
                        f"{key} 跨帧观测冲突(站位 {station.waypoint},偏差 {distance * 1000.0:.1f}mm),取最新帧",
                    )
            pool[key] = obs


__all__ = ["BoardSearchResult", "VisualSearcher"]
