"""任务二开局建档与站位配置（装配位置先验）。

建档 = 目标区主观察位一帧六槽同帧全检，各槽位置 + 当帧框角直接写入任务二工作区
aggregate（issue #341，ADR 0014：槽侧单站位建档；块侧不建图——块乱动是常态，
每次抓取现拍现找是设计本意；跨站位平均/50mm 发散剔除/4θ 圆均值随之退役）。
站位集合是数据不是代码：同 Z、同姿态、纯 XY 平移的站位经「观察位 XY 补偿」复用
标定属主的标定层，现场加站位只需示教点位 + 改配置，不动代码（纯几何配准，见
CONTEXT.md）。完整站位清单同时是反应式视觉搜索（visual_search）的搜索资产，
一配两用。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.colors import ZH_TO_EN, to_zh
from embodied_agent.vision.task_image import TaskImageStage, image_stage_scope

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


# 站位清单(issue #341):一配两用——建档只取目标区主观察位;完整清单是
# 反应式视觉搜索的搜索资产。左右斜采样位未示教时按「无效站位跳过 / 重复站位
# 去重」规则自动落到主站位,行为不变
DEFAULT_MAPPING_STATIONS: tuple[MappingStation, ...] = (
    MappingStation("source_area_obs", "source_area_obs", "block"),
    MappingStation("source_area_left", "source_area_obs", "block"),
    MappingStation("source_area_right", "source_area_obs", "block"),
    MappingStation("target_area_obs", "target_area_obs", "tray"),
    MappingStation("target_area_left", "target_area_obs", "tray"),
    MappingStation("target_area_right", "target_area_obs", "tray"),
)

# 目标区主建档站位(单站位建档的唯一消费者)
DEFAULT_TRAY_MAPPING_STATION = MappingStation("target_area_obs", "target_area_obs", "tray")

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
        if target is None or _quat_norm(target) < 0.5:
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


def _quat_norm(pose: RobotPose) -> float:
    return (pose.qw**2 + pose.qx**2 + pose.qy**2 + pose.qz**2) ** 0.5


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
        tasks: list[AssemblyTask] | None = None,
        *,
        motion,
        stations: tuple[MappingStation, ...] | None = None,
    ) -> None:
        """目标区主观察位一帧六槽同帧全检,各槽位置 + 当帧框角写入任务二工作区。

        ``tasks`` 缺省时扫描六色,供独立测试与诊断使用;正式任务传入解析后的
        装配步骤,只建立本局涉及槽位的建档。``stations`` 缺省取
        DEFAULT_TRAY_MAPPING_STATION(测试可注入其他示教站位)。没有可靠观测的
        颜色不写入,不阻断后续正式检测。
        """
        tray_colors = {to_zh(task.target_color) for task in tasks} if tasks else set(ZH_TO_EN)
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
        for color in [candidate for candidate in ZH_TO_EN if candidate in tray_colors - eligible_colors]:
            self._log(
                "agent",
                "mapping_skip_uncalibrated_color",
                f"观察位 {owner} 的 {color} 缺少颜色标定经验,跳过位置建档",
            )
        colors = [color for color in ZH_TO_EN if color in eligible_colors]
        if not colors:
            return
        self._log("agent", "mapping_start", f"开始槽位建档(站位 {station.waypoint})")
        await self._goto_obs(station.waypoint, motion=motion)
        self._cancel.checkpoint()
        pose = await self._robot.get_pose()
        self._cancel.checkpoint()
        with image_stage_scope(self._vision, TaskImageStage("tray_mapping")):
            found = await self._vision.detect_trays_multi(colors, pose, waypoint=owner)
        for color in colors:
            objects = found.get(color) or []
            if not objects:
                continue
            self._workspace.record_mapping(
                WorkspaceObject.tray(color),
                self._vision.base_position(objects[0]),
                frame_angle_deg=objects[0].angle,
            )
        self._log("agent", "mapping_done", f"建档完成,{self._workspace.mapped_count()} 个基准位置")

    @staticmethod
    async def _goto_obs(waypoint: str, *, motion) -> None:
        await motion.sample_target_prior(waypoint)
