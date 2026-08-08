"""装配位置先验：通过多站位视觉采样，为同色多候选选择建立可选位置提示。

位置先验不参与颜色检测、Homography 解算、候选过滤或颜色完整性判断；缺失时
正式任务继续使用 VisionService 的既有选择语义。该模块只拥有采样站位编排、
退化治理和 ``WorldState.mapped`` 更新。
"""

from __future__ import annotations

import math

from embodied_agent.agent.context import AgentContext
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.calibration.board_pose import mean_frame_angle_deg
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.colors import ZH_TO_EN, to_zh
from embodied_agent.vision.task_image import TaskImageStage, image_stage_scope

# 3 点采样位（CAPTURE_POSITIONS=3 时由 AssemblyTaskRunner 调用）
_SAMPLE_POSITIONS = {
    "B": ["source_area_obs", "source_area_left", "source_area_right"],
    "T": ["target_area_obs", "target_area_left", "target_area_right"],
}

# 采样位 → 主观察位（标定层挂在主观察位下，采样位只是不同站位，复用同一 homography）
_CALIB_OWNER = {
    "source_area_left": "source_area_obs",
    "source_area_right": "source_area_obs",
    "target_area_left": "target_area_obs",
    "target_area_right": "target_area_obs",
}

# 回退策略是去重而非关闭：站位将来真示教后多点采样自动恢复。
_STATION_DEDUP_M = 0.02
_SAMPLE_OUTLIER_M = 0.05


def _accept_samples(samples: list[tuple[float, float]]) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """以首个有效样本为基准，剔除超过 50mm 的发散样本。"""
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
    """建立装配位置先验；唯一公开入口是 ``build``。"""

    def __init__(self, ctx: AgentContext):
        self._ctx = ctx

    async def build(self, tasks: list[AssemblyTask] | None = None, *, motion) -> None:
        """采样任务涉及的物块/托盘颜色，把可靠均值写入世界状态。

        ``tasks`` 缺省时扫描六色，供独立测试与诊断使用；正式任务传入解析后的
        装配步骤，只建立本局涉及颜色的位置先验。没有可靠样本的颜色不写入，
        不阻断后续正式检测。
        """
        ctx = self._ctx
        block_colors = {to_zh(task.block_color) for task in tasks} if tasks else set(ZH_TO_EN)
        tray_colors = {to_zh(task.target_color) for task in tasks} if tasks else set(ZH_TO_EN)
        required = {"source_area_obs": block_colors, "target_area_obs": tray_colors}
        eligible = ctx.vision.position_prior_colors(required)
        area_colors = {"B": eligible["source_area_obs"], "T": eligible["target_area_obs"]}
        ctx.log("agent", "mapping_start", "开始 3 点采样建图")
        for waypoint, colors in required.items():
            for color in [candidate for candidate in ZH_TO_EN if candidate in colors - eligible[waypoint]]:
                ctx.log(
                    "agent",
                    "mapping_skip_uncalibrated_color",
                    f"观察位 {waypoint} 的 {color} 缺少颜色标定经验，跳过位置先验",
                )
        for area, waypoints in _SAMPLE_POSITIONS.items():
            colors = [color for color in ZH_TO_EN if color in area_colors[area]]
            if not colors:
                continue
            samples: dict[str, list[tuple[float, float]]] = {color: [] for color in colors}
            frame_angles: dict[str, list[float]] = {color: [] for color in colors}
            visited: list[RobotPose] = []
            for waypoint in waypoints:
                ctx.check_cancel()
                target = ctx.robot.waypoint_pose(waypoint)
                if target is None or _quat_norm(target) < 0.5:
                    ctx.log("agent", "mapping_skip_invalid", f"站位 {waypoint} 位姿无效（未示教占位），跳过")
                    continue
                if any(_pose_distance(target, previous) < _STATION_DEDUP_M for previous in visited):
                    ctx.log("agent", "mapping_skip_dup", f"站位 {waypoint} 与已到访站位重复，去重跳过")
                    continue
                await self._goto_obs(waypoint, area=area, motion=motion)
                visited.append(target)
                pose = await ctx.robot.get_pose()
                calibration_waypoint = _CALIB_OWNER.get(waypoint, waypoint)
                if area == "B":
                    with image_stage_scope(ctx.vision, TaskImageStage("source_mapping")):
                        found = await ctx.vision.detect_blocks_multi(colors, pose, waypoint=calibration_waypoint)
                else:
                    with image_stage_scope(ctx.vision, TaskImageStage("tray_mapping")):
                        found = await ctx.vision.detect_trays_multi(colors, pose, waypoint=calibration_waypoint)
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
                        f"{area}_{color} 拒绝 {len(rejected)} 个发散样本（疑似拍到区域外同色物体）",
                    )
                if accepted:
                    average = (
                        sum(sample[0] for sample in accepted) / len(accepted),
                        sum(sample[1] for sample in accepted) / len(accepted),
                    )
                    # 框角建档（issue #273）：仅 T_ 槽位（刚性整板）——纯旋转移动的触发信号；
                    # 多站位折叠角取 4θ 圆均值，样本离散到对称分支时不可信不建档
                    angle = mean_frame_angle_deg(frame_angles[color]) if area == "T" else None
                    ctx.world.set_mapped(f"{area}_{color}", average, frame_angle_deg=angle)
        ctx.log("agent", "mapping_done", f"建图完成，{len(ctx.world.mapped)} 个基准位置")

    @staticmethod
    async def _goto_obs(waypoint: str, *, area: str, motion) -> None:
        if area == "B":
            await motion.sample_source_prior(waypoint)
        else:
            await motion.sample_target_prior(waypoint)
