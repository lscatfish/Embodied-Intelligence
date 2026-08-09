"""任务二开局建图(装配位置先验)。

建图 = 遍历配置的站位列表,每站全色检测,多站位观测按基坐标合并(取均值、剔除
发散样本)后写入任务二工作区 aggregate(issue #311)。站位集合是数据不是代码:
同 Z、同姿态、纯 XY 平移的站位经「观察位 XY 补偿」复用标定属主的标定层,
现场加站位只需示教点位 + 改配置,不动代码(纯几何配准,见 CONTEXT.md)。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.calibration.board_pose import mean_frame_angle_deg
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.colors import ZH_TO_EN, to_zh
from embodied_agent.vision.task_image import TaskImageStage, image_stage_scope


@dataclass(frozen=True)
class MappingStation:
    """建图站位:示教点位 + 标定属主观察位 + 检测类别。

    标定层与颜色标定档案都挂在标定属主下;站位只是不同站位,经观察位 XY 补偿
    复用属主标定层(同 Z 同姿态纯平移,ΔZ≤5mm / 旋转≤1° 守卫)。
    """

    waypoint: str
    calibration_owner: str
    detects: Literal["block", "tray"]


# 默认建图站位(与 3 点采样行为一致):左右斜采样位未示教时
# 自动按「无效站位跳过 / 重复站位去重」规则落到 2 主站位,行为不变
DEFAULT_MAPPING_STATIONS: tuple[MappingStation, ...] = (
    MappingStation("source_area_obs", "source_area_obs", "block"),
    MappingStation("source_area_left", "source_area_obs", "block"),
    MappingStation("source_area_right", "source_area_obs", "block"),
    MappingStation("target_area_obs", "target_area_obs", "tray"),
    MappingStation("target_area_left", "target_area_obs", "tray"),
    MappingStation("target_area_right", "target_area_obs", "tray"),
)

# 回退策略是去重而非关闭:站位将来真示教后多点采样自动恢复。
_STATION_DEDUP_M = 0.02
_SAMPLE_OUTLIER_M = 0.05


def _accept_samples(samples: list[tuple[float, float]]) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """以首个有效样本为基准,剔除超过 50mm 的发散样本。"""
    if not samples:
        return [], []
    base = samples[0]
    accepted = [sample for sample in samples if math.dist(sample, base) <= _SAMPLE_OUTLIER_M]
    rejected = [sample for sample in samples if math.dist(sample, base) > _SAMPLE_OUTLIER_M]
    return accepted, rejected


def _pose_distance(a: RobotPose, b: RobotPose) -> float:
    return math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))


def _quat_norm(pose: RobotPose) -> float:
    return (pose.qw**2 + pose.qx**2 + pose.qy**2 + pose.qz**2) ** 0.5


class AssemblyPositionPriorBuilder:
    """建立装配位置先验;唯一公开入口是 ``build``。"""

    def __init__(self, ctx: AgentContext):
        self._ctx = ctx

    async def build(
        self,
        tasks: list[AssemblyTask] | None = None,
        *,
        motion,
        stations: tuple[MappingStation, ...] | None = None,
    ) -> None:
        """按站位列表采样任务涉及的物块/托盘颜色,把可靠均值写入任务二工作区。

        ``tasks`` 缺省时扫描六色,供独立测试与诊断使用;正式任务传入解析后的
        装配步骤,只建立本局涉及颜色的位置先验。``stations`` 缺省用
        DEFAULT_MAPPING_STATIONS(现行 3 点采样行为)。没有可靠样本的颜色不写入,
        不阻断后续正式检测。
        """
        ctx = self._ctx
        block_colors = {to_zh(task.block_color) for task in tasks} if tasks else set(ZH_TO_EN)
        tray_colors = {to_zh(task.target_color) for task in tasks} if tasks else set(ZH_TO_EN)
        kind_colors = {"block": block_colors, "tray": tray_colors}
        # 按(检测类别, 标定属主)分组:同组站位复用同一标定层与颜色标定档案
        groups: dict[tuple[str, str], list[MappingStation]] = {}
        for station in tuple(DEFAULT_MAPPING_STATIONS if stations is None else stations):
            groups.setdefault((station.detects, station.calibration_owner), []).append(station)
        ctx.log("agent", "mapping_start", "开始 3 点采样建图")
        for (kind, owner), group in groups.items():
            requested = kind_colors[kind]
            eligible = ctx.vision.position_prior_colors({owner: requested})[owner]
            for color in [candidate for candidate in ZH_TO_EN if candidate in requested - eligible]:
                ctx.log(
                    "agent",
                    "mapping_skip_uncalibrated_color",
                    f"观察位 {owner} 的 {color} 缺少颜色标定经验,跳过位置先验",
                )
            colors = [color for color in ZH_TO_EN if color in eligible]
            if not colors:
                continue
            samples: dict[str, list[tuple[float, float]]] = {color: [] for color in colors}
            frame_angles: dict[str, list[float]] = {color: [] for color in colors}
            visited: list[RobotPose] = []
            for station in group:
                ctx.check_cancel()
                target = ctx.robot.waypoint_pose(station.waypoint)
                if target is None or _quat_norm(target) < 0.5:
                    ctx.log("agent", "mapping_skip_invalid", f"站位 {station.waypoint} 位姿无效(未示教占位),跳过")
                    continue
                if any(_pose_distance(target, previous) < _STATION_DEDUP_M for previous in visited):
                    ctx.log("agent", "mapping_skip_dup", f"站位 {station.waypoint} 与已到访站位重复,去重跳过")
                    continue
                await self._goto_obs(station.waypoint, kind=kind, motion=motion)
                visited.append(target)
                pose = await ctx.robot.get_pose()
                if kind == "block":
                    with image_stage_scope(ctx.vision, TaskImageStage("source_mapping")):
                        found = await ctx.vision.detect_blocks_multi(colors, pose, waypoint=owner)
                else:
                    with image_stage_scope(ctx.vision, TaskImageStage("tray_mapping")):
                        found = await ctx.vision.detect_trays_multi(colors, pose, waypoint=owner)
                for color in colors:
                    objects = found.get(color) or []
                    if objects:
                        samples[color].append(ctx.vision.base_position(objects[0]))
                        frame_angles[color].append(objects[0].angle)
            for color in colors:
                accepted, rejected = _accept_samples(samples[color])
                if rejected:
                    ctx.log(
                        "agent",
                        "mapping_sample_rejected",
                        f"{'B' if kind == 'block' else 'T'}_{color} 拒绝 {len(rejected)} 个发散样本"
                        "(疑似拍到区域外同色物体)",
                    )
                if accepted:
                    average = (
                        sum(sample[0] for sample in accepted) / len(accepted),
                        sum(sample[1] for sample in accepted) / len(accepted),
                    )
                    # 框角建档(issue #273):仅槽位(刚性整板)——纯旋转移动的触发信号;
                    # 多站位折叠角取 4θ 圆均值,样本离散到对称分支时不可信不建档
                    angle = mean_frame_angle_deg(frame_angles[color]) if kind == "tray" else None
                    obj = WorkspaceObject.tray(color) if kind == "tray" else WorkspaceObject.block(color)
                    ctx.workspace.record_mapping(obj, average, frame_angle_deg=angle)
        ctx.log("agent", "mapping_done", f"建图完成,{ctx.workspace.mapped_count()} 个基准位置")

    @staticmethod
    async def _goto_obs(waypoint: str, *, kind: str, motion) -> None:
        if kind == "block":
            await motion.sample_source_prior(waypoint)
        else:
            await motion.sample_target_prior(waypoint)
