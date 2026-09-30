# SPDX-License-Identifier: Apache-2.0
"""任务二开局建档与站位配置（装配位置先验）。

建档 = 目标区主观察位一帧六槽同帧全检，各槽位置 + 当帧框角直接写入任务二工作区
aggregate（issue #341，ADR 0014：槽侧单站位建档；块侧不建图——块乱动是常态，
每次抓取现拍现找是设计本意；跨站位平均/50mm 发散剔除/4θ 圆均值随之退役）。
站位集合是数据不是代码：同 Z、同姿态、纯 XY 平移的站位经「观察位 XY 补偿」复用
标定属主的标定层，现场加站位只需示教点位 + 改配置，不动代码（纯几何配准，见
CONTEXT.md）。站位清单已产品化为 runtime_config 配置（issue #550，见
observation_stations.py），本模块只保留建档取用的目标区主观察位与站位过滤公共函数。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.calibration.board.pose import (
    SlotObservation,
    estimate_board_transform,
    nominal_tray_constellation,
)
from embodied_agent.robot.waypoint import pose_is_taught
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import TRAY_COLORS_ZH
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import TARGET_AREA_OBS
from robot_protocol.workspace_keys import constellation_key

# 名义网格推断的拟合 RMS 上限（米）：板斜放/网格失配不放行（#1948）
_NOMINAL_INFERENCE_MAX_RMS_M = 0.010

if TYPE_CHECKING:
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.service import VisionService


@dataclass(frozen=True)
class MappingStation:
    """观测站位:示教点位 + 标定属主观察位 + 检测类别。

    标定层与颜色标定档案都挂在标定属主下;站位只是不同站位,经观察位 XY 补偿
    复用属主标定层(同 Z 同姿态纯平移,ΔZ≤5mm / 旋转≤1° 守卫)。
    """

    waypoint: str
    calibration_owner: str
    detects: Literal["block", "tray"]


# 目标区主建档站位(单站位建档的唯一消费者)；同时是观测站位配置中
# target 区主观察位的定义来源（observation_stations.AREA_MAIN_STATIONS 复用）
DEFAULT_TRAY_MAPPING_STATION = MappingStation(TARGET_AREA_OBS, TARGET_AREA_OBS, "tray")

# 回退策略是去重而非关闭:站位将来真示教后搜索覆盖自动恢复。
_STATION_DEDUP_M = 0.02


def eligible_stations(
    stations: Iterable[MappingStation],
    waypoint_pose: Callable[[str], RobotPose | None],
    *,
    detects: Literal["block", "tray"] | None = None,
    on_skip: Callable[[MappingStation, str], None] | None = None,
) -> tuple[list[MappingStation], list[tuple[MappingStation, str]]]:
    """过滤站位,返回 (有效站位, [(跳过站位, 原因)])。

    ``detects`` 限定检测类别(None 不过滤);未示教占位(位姿缺失或四元数范数无效)
    跳过;20mm 内与已保留站位重复去重。``on_skip`` 注入跳过日志回调(纯函数保持
    可纯测,不直接依赖 ctx;跳过项同时经返回值暴露)。建图与视觉搜索共用同一份
    过滤纪律(issue #341,收编 detects 过滤与跳过日志见 issue #394)。
    """
    eligible: list[MappingStation] = []
    skipped: list[tuple[MappingStation, str]] = []
    visited: list[RobotPose] = []
    for station in stations:
        if detects is not None and station.detects != detects:
            continue
        target = waypoint_pose(station.waypoint)
        if not pose_is_taught(target):
            reason = "位姿无效(未示教占位)"
            skipped.append((station, reason))
            if on_skip is not None:
                on_skip(station, reason)
            continue
        if any(_pose_distance(target, previous) < _STATION_DEDUP_M for previous in visited):
            reason = "与已保留站位重复,去重"
            skipped.append((station, reason))
            if on_skip is not None:
                on_skip(station, reason)
            continue
        eligible.append(station)
        visited.append(target)
    return eligible, skipped


def _pose_distance(a: RobotPose, b: RobotPose) -> float:
    return math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))


class AssemblyPositionPriorBuilder:
    """建立槽位 constellation 建档;唯一公开入口是 ``build``。

    依赖经构造期显式注入（issue #429）：robot/vision/workspace/log/cancel。
    """

    def __init__(
        self,
        robot: RobotService,
        vision: VisionService,
        workspace: AssemblyWorkspace,
        log: Callable[[str, str, str], None],
        cancel: CancellationGuard,
    ):
        self._robot = robot
        self._vision = vision
        self._workspace = workspace
        self._log = log
        self._cancel = cancel

    async def build(
        self,
        *,
        motion,
        stations: tuple[MappingStation, ...] | None = None,
    ) -> None:
        """目标区主观察位一帧六槽同帧全检,各槽位置 + 当帧框角写入任务二工作区。

        恒建全六槽（#1944）：板跟随重建整板刚体位姿至少需要 2 个锚点，「只建
        本局涉及槽」曾让单槽小卡（总决赛 1+1 叠放）在裁判挪盘后单锚不可重建、
        整卡 0/2；建档本就是一帧六色同拍，恒全建零额外成本。``stations`` 缺省取
        DEFAULT_TRAY_MAPPING_STATION(测试可注入其他示教站位)。没有可靠观测的
        颜色不写入,不阻断后续正式检测。同色多候选时取距既有先验最近者;
        无先验又有多候选则该槽不写入(不猜,issue #1864),其余槽照常。
        """
        # 托盘六槽建档锁定 TRAY_COLORS_ZH（#1812：青/粉/棕无槽位，不得随九色词表污染槽集合）
        tray_colors = set(TRAY_COLORS_ZH)
        if stations is None:
            station: MappingStation | None = DEFAULT_TRAY_MAPPING_STATION
        else:
            # 注入站位过同一份过滤纪律（#187 零四元数拒往底线，防走 (0,0,0) 撞基座）；
            # 只取槽侧站位,首个有效者即建档站位
            eligible, _skipped = eligible_stations(
                stations,
                self._robot.waypoint_pose,
                detects="tray",
                on_skip=lambda skipped_station, reason: self._log(
                    "agent", "mapping_skip_station", f"站位 {skipped_station.waypoint} {reason},跳过"
                ),
            )
            station = eligible[0] if eligible else None
        if station is None:
            self._log("agent", "mapping_skip_invalid", "站位清单中没有槽侧建档站位,跳过建档")
            return
        owner = station.calibration_owner
        eligible_colors = self._vision.position_prior_colors({owner: tray_colors})[owner]
        for color in [candidate for candidate in TRAY_COLORS_ZH if candidate in tray_colors - eligible_colors]:
            self._log(
                "agent",
                "mapping_skip_uncalibrated_color",
                f"观察位 {owner} 的 {color} 缺少颜色标定经验,跳过位置建档",
            )
        colors = [color for color in TRAY_COLORS_ZH if color in eligible_colors]
        if not colors:
            return
        self._log("agent", "mapping_start", f"开始槽位建档(站位 {station.waypoint})")
        await self._goto_obs(station.waypoint, motion=motion)
        self._cancel.checkpoint()
        pose = await self._robot.get_pose()
        self._cancel.checkpoint()
        with image_stage_scope(self._vision, TaskImageStage("tray_mapping")):
            found = await self._vision.detect_trays_multi(colors, pose, waypoint=owner)
        ambiguous: list[tuple[str, list]] = []
        for color in colors:
            objects = found.get(color) or []
            if not objects:
                continue
            target = WorkspaceObject.tray(color)
            if len(objects) > 1:
                # 唯一性守卫（issue #1864）：同色多候选取 objects[0]（面积最大）曾把空
                # 蓝托盘的阴影误检（面积 > 真紫盘）记为紫先验，第 4 步 85mm 位置偏离中止。
                # 有既有先验取最近者；无先验先挂起（下方名义网格推断，#1948）。
                priors = self._workspace.prior_positions(target)
                if not priors:
                    ambiguous.append((color, objects))
                    continue
                objects = [min(objects, key=lambda obj: math.dist(self._vision.base_position(obj), priors[0]))]
            self._workspace.record_mapping(
                target,
                self._vision.base_position(objects[0]),
                frame_angle_deg=objects[0].angle,
            )
        for color, objects in ambiguous:
            selected = self._select_by_nominal_grid(color, objects)
            if selected is None:
                self._log(
                    "agent",
                    "mapping_ambiguous_slot",
                    f"{color}槽检出 {len(objects)} 个候选且无既有先验、名义网格推断不可用,跳过该槽建档(不猜测)",
                )
                continue
            self._workspace.record_mapping(
                WorkspaceObject.tray(color),
                self._vision.base_position(selected),
                frame_angle_deg=selected.angle,
            )
        self._log("agent", "mapping_done", f"建档完成,{self._workspace.mapped_count()} 个基准位置")

    def _select_by_nominal_grid(self, color: str, objects: list):
        """歧义槽的名义网格推断（#1948）：用本轮已建槽观测对内置名义网格拟合刚体，
        推断该槽位置做就近 hint。推断条件（不满足返回 None 维持诚实跳过）：已建槽
        ≥2（estimate 两点短基线护栏生效）、拟合 RMS ≤10mm（板斜放/网格失配不放行）。
        背景：跨局残块同色冒充槽候选曾让歧义槽全建不上图，下游无 hint 的多候选
        选择撞残块、静默双叠（C 系列组合放卷实锤）。"""
        nominal = nominal_tray_constellation()
        slot_key = constellation_key("tray", color)
        observed = {
            constellation_key("tray", tray_color_zh): SlotObservation(
                x_m=xy[0],
                y_m=xy[1],
                frame_angle_deg=self._workspace.prior_frame_angle(WorkspaceObject.tray(tray_color_zh)),
            )
            for tray_color_zh in TRAY_COLORS_ZH
            if (positions := self._workspace.prior_positions(WorkspaceObject.tray(tray_color_zh)))
            and (xy := positions[0])
        }
        transform = estimate_board_transform(observed=observed, anchor=nominal) if len(observed) >= 2 else None
        if transform is None or transform.rms_residual_m > _NOMINAL_INFERENCE_MAX_RMS_M:
            return None
        predicted = transform.apply_point(nominal[slot_key].x_m, nominal[slot_key].y_m)
        self._log(
            "agent",
            "mapping_inferred_hint",
            f"{color}槽同色多候选,由已建 {len(observed)} 槽名义网格刚体推断(RMS "
            f"{transform.rms_residual_m * 1000:.1f}mm)就近选择",
        )
        return min(objects, key=lambda obj: math.dist(self._vision.base_position(obj), predicted))

    @staticmethod
    async def _goto_obs(waypoint: str, *, motion) -> None:
        await motion.sample_target_prior(waypoint)
