# SPDX-License-Identifier: Apache-2.0
"""机械臂服务对象：高阶动作封装（点位运动、抓取/放置序列、复位）。

对上（任务对象）只暴露简单方法，内部组合 RobotClient 原子命令与点位表。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass

from embodied_agent.config import AppConfig
from embodied_agent.logging_utils import logged
from embodied_agent.robot.client import MotionProfileParameters, RobotClient, RobotCommandError
from embodied_agent.robot.placement.composition import (
    PlacementCorrectionStack,
    compose_oriented_place_pose,
    compose_place_pose,
    compose_raw_place_pose,
)
from embodied_agent.robot.placement.math import (
    CarriedOrientation,
    PickTarget,
    grip_eccentricity_offset_xy,
    nearest_square_alignment_rad,
)
from embodied_agent.robot.waypoint import WaypointManager, pose_is_taught
from robot_protocol.compensation_math import apply_correction
from robot_protocol.pose import RobotPose, rpy_to_quaternion
from robot_protocol.speed import PickPlaceSpeeds, SpeedGear
from robot_protocol.waypoint_names import HOME

# 严格复位后的 HOME 确认容差（米，工包 F issue #1815）：与序列观察位跳过阈值
# （agent 层 OBS_SKIP_TOLERANCE_M）同口径 20mm——Lua 运动命令到位确认后才回 OK
# （robot_tcp_server.aubo 契约），GETPOSE 复核只防"命令 OK 但位姿异常"的病态，不开新容差。
_RESET_HOME_TOLERANCE_M = 0.02


@dataclass(frozen=True)
class ResetReceipt:
    """严格复位回执（工包 F，issue #1815）。

    ``commands_completed`` 只证明命令链完成（RELEASE 回执 + 回 HOME 返回 +
    最终 GETPOSE 在容差内），不冒充真空释放测量——GRIP/RELEASE 回执仅是
    指令响应（issue #207），无真空传感器。任何一项不满足即为 False 且
    ``reason`` 说明原因；``home_pose`` 为复位后的实测位姿（GETPOSE 失败为 None）。
    """

    commands_completed: bool
    home_pose: RobotPose | None
    reason: str | None


class RobotService:
    """机械臂服务。任务对象只调这里的方法，不关心原子命令细节。"""

    def __init__(
        self,
        client: RobotClient,
        waypoints: WaypointManager,
        config: AppConfig,
        logger=None,
    ):
        self._client = client
        self._waypoints = waypoints
        self._config = config
        self._logger = logger  # AgentLogger | None
        # 组合根完成校正服务构建后整体替换；构建期间的显式单位栈是合法业务状态。
        self._placement_correction_stack_provider: Callable[[str | None], PlacementCorrectionStack] = lambda _tray_key: (
            PlacementCorrectionStack()
        )

    @property
    def is_connected(self) -> bool:
        return self._client.is_connected

    async def apply_config(self, *, host: str, port: int) -> bool:
        """热更新连接参数（透传 client）：断开当前连接，下条命令锁内惰性重连新地址。"""
        return await self._client.apply_config(host=host, port=port)

    async def probe(self) -> bool:
        """探活：GETPOSE 真实收发往返验证机械臂在线（透传 client）。"""
        return await self._client.probe()

    async def close(self) -> None:
        """终止关闭机械臂连接，并打断挂起的命令。"""
        await self._client.close()

    async def get_motion_profiles(self) -> dict[str, MotionProfileParameters]:
        """实时读取 Lua 五档四参数，不缓存、不参与运动门禁。"""
        return await self._client.get_motion_profiles()

    # ─── 精确坐标运动 ───

    def _check_z_lower(self, z: float) -> None:
        """软限幅目标预检：Z 下限（极限层）。越界抛 ValueError，命令不下发。

        只校验运动命令的目标位姿；机械臂自身插值轨迹的瞬态姿态不监控。
        XY 平面不设限制（issue #120）。
        """
        if z < self._config.z_lower_m:
            raise ValueError(f"越界：Z {z:.3f} 低于下限 {self._config.z_lower_m}m")

    def _travel_gear(self, speed_gear: SpeedGear | str | None) -> SpeedGear | str:
        """长距离移动默认挡位：未显式指定时用 config.speed_gear_travel（issue #138）。"""
        return speed_gear if speed_gear is not None else self._config.speed_gear_travel

    @logged("robot")
    async def move_to(self, pose: RobotPose, speed_gear: SpeedGear | str | None = None) -> bool:
        """关节插值运动到绝对位姿（软限幅预检，越界抛 ValueError）。挡位缺省走 travel。"""
        self._check_z_lower(pose.z)
        return await self._client.movej(pose, self._travel_gear(speed_gear))

    @logged("robot")
    async def move_line_to(self, pose: RobotPose, speed_gear: SpeedGear | str | None = None) -> bool:
        """直线插值运动到绝对位姿（软限幅预检，越界抛 ValueError）。挡位缺省走 travel。"""
        self._check_z_lower(pose.z)
        return await self._client.movel(pose, self._travel_gear(speed_gear))

    @logged("robot")
    async def move_rel(self, dx: float, dy: float, dz: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """相对平移（米）。先读当前位姿算目标做软限幅预检，越界抛 ValueError。"""
        pose = await self.get_pose()
        self._check_z_lower(pose.z + dz)
        return await self._client.move_rel(dx, dy, dz, speed_gear)

    @logged("robot")
    async def rotate_rel(
        self, droll: float, dpitch: float, dyaw: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM
    ) -> bool:
        """相对旋转（弧度）。"""
        return await self._client.rotate_rel(droll, dpitch, dyaw, speed_gear)

    @logged("robot")
    async def get_pose(self, *, logged: bool = True) -> RobotPose:
        """当前末端位姿。

        logged=False 静默执行（不打业务日志）：供调试页 250ms 高频轮询，
        避免把 info 当心跳刷屏 Web；业务流程缺省打日志（Web 可见，issue #424 合并
        原 read_pose，同一 wire 调用、刷屏防护语义保留）。
        """
        return await self._client.get_pose()

    # ─── 点位运动 ───

    @property
    def calibration_gear(self) -> str:
        """标定流程移动挡位（config.speed_gear_calibration，慢速优先，issue #138）。"""
        return self._config.speed_gear_calibration

    @property
    def waypoints(self) -> WaypointManager:
        """注入的点位管理器（只读引用；其 get/set 为公开接口）。"""
        return self._waypoints

    @logged("robot")
    async def goto_waypoint(self, name: str, speed_gear: SpeedGear | str | None = None) -> bool:
        """移动到命名点位（内部 = 查表 + move_to 精确坐标）。挡位缺省走 travel。

        守卫：点位未示教（全零占位，含 HOME 模板占位，issue #1027）抛 ValueError，
        不把模板/占位坐标直发机械臂——否则 movej 只会得到不可读的 IK 报错，
        复位/收尾链路（异常恢复、语音复位）会在运行中途失效。
        """
        pose = self._waypoints.get(name)
        if pose is None:
            raise KeyError(f"点位 {name} 不存在（先在点位管理中示教保存）")
        if not pose_is_taught(pose):
            raise ValueError(f"点位 {name} 未示教，请先在点位与校核页示教")
        return await self.move_to(pose, speed_gear)

    def waypoint_pose(self, name: str) -> RobotPose | None:
        """查询点位位姿（建图位姿去重等只读场景，不触发机械臂运动）。"""
        return self._waypoints.get(name)

    def waypoint_readiness(self, names: list[str]) -> list[dict]:
        """检查任务点位是否已示教为有效位姿，不触发机械臂运动。"""
        items = []
        for name in names:
            pose = self._waypoints.get(name)
            ok = pose_is_taught(pose)
            items.append(
                {
                    "kind": "waypoint",
                    "waypoint": name,
                    "ok": ok,
                    "reason": None if ok else "waypoint_missing",
                }
            )
        return items

    @logged("robot")
    async def go_home(self, speed_gear: SpeedGear | str | None = None) -> bool:
        """回原点（home 命名点位）。挡位缺省走 travel。"""
        return await self.goto_waypoint(HOME, speed_gear)

    # ─── 抓取 / 放置序列 ───

    def _grip_heights(self, work_z: float) -> tuple[float, float]:
        """抓放高度解算：(hover_z, touch_z)，工作高度就是轻触法兰位。

        hover = 工作高度 + hover_clearance（高于物块顶，保证接近轨迹不扫到物块）；
        下降终点 touch = 工作高度，不再叠加额外下压。
        对最低点 touch_z 做 Z 下限预检——抓放通道曾绕过预检，
        过期绝对高度配置直接导致臂撞向台面（issue #125 撞机修复）。
        """
        hover_z = work_z + self._config.hover_clearance
        if self._config.hover_clearance <= 0.0:
            raise ValueError(f"配置错误：hover_clearance({self._config.hover_clearance}) 必须大于 0")
        self._check_z_lower(work_z)
        return hover_z, work_z

    def _default_pick_place_speeds(self) -> PickPlaceSpeeds:
        """抓放三段默认挡位：从 config 读（issue #138，GUI 热更新后下条命令生效）。"""
        return PickPlaceSpeeds(
            hover=self._config.speed_gear_hover,
            descend=self._config.speed_gear_descend,
            ascend=self._config.speed_gear_ascend,
        )

    @logged("robot")
    async def pick_at(self, target: PickTarget, speeds: PickPlaceSpeeds | None = None) -> bool:
        """在绝对坐标目标处吸取：movel 直线到 hover → 垂直下降 → 吸取 → 垂直抬升。

        接近段用 movel（直线插值）：movej 是关节空间曲线，轨迹不可预测，
        曾在下降途中扫撞台面/物块（issue #125 撞机修复，用户明确要求直上直下）。
        """
        speeds = (speeds or self._default_pick_place_speeds()).normalized()
        # 就近对正参照：抓取前的实测法兰 rz（issue #268，消除 >90° 行进旋转；#658 恢复）
        current_pose = await self.get_pose()
        pose = self.compute_pick_target(target, current_rz_rad=current_pose.rz)
        hover_z, touch_z = self._grip_heights(pose.z)
        hover = RobotPose(x=pose.x, y=pose.y, z=hover_z, qw=pose.qw, qx=pose.qx, qy=pose.qy, qz=pose.qz)
        await self._client.movel(hover, speeds.hover)
        await self._client.descend(hover_z - touch_z, speeds.descend)
        await self._client.grip()
        # 真空建立需要物理时间（Lua 端仅 0.5s 盲等、无传感器反馈），settle 不足就 ascend 会掉块
        if self._config.grip_settle_s > 0:
            await asyncio.sleep(self._config.grip_settle_s)
        await self._client.ascend(hover_z - touch_z, speeds.ascend)
        return True

    @logged("robot")
    async def place_at(
        self, target: PickTarget, speeds: PickPlaceSpeeds | None = None, *, tray_key: str | None = None
    ) -> bool:
        """在绝对坐标目标处放置：movel 直线到 hover → 垂直下降 → 释放 → 垂直抬升。

        tray_key 传入时叠加自动补偿层（ΔC_A/ΔC_B，issue #265）；缺省行为不变。
        """
        speeds = (speeds or self._default_pick_place_speeds()).normalized()
        pose = self.compute_place_target_for_tray(target, tray_key)
        await self._place_sequence(pose, speeds)
        return True

    @logged("robot")
    async def place_oriented_at(
        self, target: PickTarget, carried: CarriedOrientation, speeds: PickPlaceSpeeds | None = None
    ) -> bool:
        """叠放定向放置（工包 E，issue #1814）：按持块姿态对齐承载块当前观测角放置。

        与 place_at 同一三段动作实现（hover → 下降 → 释放 → 抬升）；位姿合成走
        compose_oriented_place_pose（无 tray_key——叠放目标无槽位补偿语义）。
        """
        speeds = (speeds or self._default_pick_place_speeds()).normalized()
        pose = self.compute_oriented_place_target(target, carried)
        await self._place_sequence(pose, speeds)
        return True

    async def _place_sequence(self, pose: RobotPose, speeds: PickPlaceSpeeds) -> None:
        """放置三段动作单点（place_at / place_oriented_at 共用，不得各自复制顺序）。"""
        hover_z, touch_z = self._grip_heights(pose.z)
        hover = RobotPose(x=pose.x, y=pose.y, z=hover_z, qw=pose.qw, qx=pose.qx, qy=pose.qy, qz=pose.qz)
        await self._client.movel(hover, speeds.hover)
        await self._client.descend(hover_z - touch_z, speeds.descend)
        await self._client.release()
        # 残压泄放需要物理时间（issue #162：release→ascend 零间隔曾把物块带上移、空中掉落）
        if self._config.release_settle_s > 0:
            await asyncio.sleep(self._config.release_settle_s)
        await self._client.ascend(hover_z - touch_z, speeds.ascend)

    # ─── 位姿合成（绝对坐标 → 完整运动位姿） ───

    def compute_pick_target(self, target: PickTarget, *, current_rz_rad: float | None = None) -> RobotPose:
        """合成吸取位姿：只服从源区检测结果与方块角度，不使用放置校正。

        抓取 rz = 规范角就近对正到当前法兰 rz（issue #268；#658 恢复，回退 #648 锁 rz——
        锁 rz 使块源区随机朝向无消角通道、1:1 传入槽位，yaw 学习前提失效，现场 26/26
        样本实锤）：{θ, θ±90°, θ+180°} 中选离当前 rz 最近者，行进旋转恒 ≤45°；块角在
        放置端模 90° 消掉，残差回到「天然只有几度」的可学前提。current_rz_rad 缺省
        不退化对正（rz = 规范角，仅供测试/工具显式调用）。
        垂直度校正 ΔR（issue #268/#254）右乘作用于抓取姿态——杯轴任意 rz 恒垂直。
        杯尖偏心回退（issue #658）：偏心 w 随抓取 rz 旋转，按 [Rz(rz_ref)−Rz(rz_pick)]·w
        回退法兰指令 XY——rz_ref = 拍照位姿 rz（anchor/观察位基准），该处回退恒零，
        与既有 anchor 吸收语义逐位一致；w 由双触测量（calibration/tool/math.py，issue #735 拆出为独立工具标定模块）。
        """
        rz_rad = math.radians(target.angle_deg)
        if current_rz_rad is not None:
            rz_rad = nearest_square_alignment_rad(rz_rad, current_rz_rad)
        qw, qx, qy, qz = rpy_to_quaternion(target.capture_pose.rx, target.capture_pose.ry, rz_rad)
        pose = RobotPose(x=target.x, y=target.y, z=target.z, qw=qw, qx=qx, qy=qy, qz=qz)
        stack = self._placement_correction_stack_provider(None)
        pose = apply_correction(pose, stack.verticality_correction)
        if stack.grip_eccentricity_xy != (0.0, 0.0):
            dx, dy = grip_eccentricity_offset_xy(stack.grip_eccentricity_xy, target.capture_pose.rz, rz_rad)
            pose = RobotPose(x=pose.x + dx, y=pose.y + dy, z=pose.z, qw=pose.qw, qx=pose.qx, qy=pose.qy, qz=pose.qz)
        return pose

    def compute_raw_place_target(self, target: PickTarget) -> RobotPose:
        """合成未经放置校正的 N 点理论法兰位姿（含垂直度校正，属"原始姿态"一层）。"""
        stack = self._placement_correction_stack_provider(None)
        return compose_raw_place_pose(target, stack.verticality_correction)

    def compute_place_target(self, target: PickTarget) -> RobotPose:
        """合成无经验补偿的放置位姿（垂直度 + 高度偏移，ADR 0013）。"""
        stack = self._placement_correction_stack_provider(None).without_compensation()
        return compose_place_pose(target, stack)

    def compute_place_target_for_tray(self, target: PickTarget, tray_key: str | None = None) -> RobotPose:
        """完整校正栈合成：垂直度 ∘ 世界 yaw（学习+板）∘ 工具推压 XY ∘ 高度偏移（ADR 0013）。

        世界 yaw 绕世界 z 左乘（apply_world_compensation，issue #272：施加与视觉
        测量同系——旧法兰局部最右乘在放置姿态 z 反平行下符号反转，正反馈发散）；
        工具推压按最终姿态的工具 X 水平朝向换系（issue #328）。
        provider 未注入或 tray_key 缺省时退化为 compute_place_target（零行为差异）。
        """
        stack = self._placement_correction_stack_provider(tray_key)
        if tray_key is None:
            stack = stack.without_compensation()
        return compose_place_pose(target, stack)

    def compute_oriented_place_target(self, target: PickTarget, carried: CarriedOrientation) -> RobotPose:
        """叠放定向放置位姿合成（工包 E，issue #1814）：数学单点在 compose_oriented_place_pose。

        栈整体传入、纯函数只消费杯尖偏心与几何高度偏移（叠放语义不消费槽位
        学习 yaw/板 yaw/工具推压，也不施加第二次垂直度——实测 grasp_pose 已含）。
        """
        stack = self._placement_correction_stack_provider(None)
        return compose_oriented_place_pose(target, carried, stack)

    def set_placement_correction_stack_provider(
        self, provider: Callable[[str | None], PlacementCorrectionStack]
    ) -> None:
        """整体注入当前校正栈读取器；各层更新后下一次放置立即读取新快照。"""
        self._placement_correction_stack_provider = provider

    # ─── I/O 与控制 ───

    @logged("robot")
    async def grip(self) -> bool:
        return await self._client.grip()

    @logged("robot")
    async def release(self) -> bool:
        return await self._client.release()

    @logged("robot")
    async def light(self, on: bool) -> bool:
        """光源开关。"""
        return await (self._client.light_on() if on else self._client.light_off())

    @logged("robot")
    async def reset(self, speed_gear: SpeedGear | str | None = None) -> None:
        """复位：释放 → 回原点。未连接时跳过（不抛异常）。

        灯光不在复位语义内：开关仅由前端手动控制，程序不自动操作（issue #794）。
        """
        if not self._client.is_connected:
            return
        await self._client.release()
        await self.go_home(speed_gear if speed_gear is not None else self._config.speed_gear_travel)

    @logged("robot")
    async def reset_checked(self, speeds: SpeedGear | str | None = None) -> ResetReceipt:
        """严格复位（工包 F，issue #1815）：ERROR 停留闩的唯一定时解除依据。

        释放/回原点复用既有动作核心（client.release / go_home，不复制实现），
        但每个环节都有回执校验：连接在场 + HOME 已示教 + RELEASE 回执 + 回 HOME
        返回 True + 最终 GETPOSE 在容差内，全部通过才 ``commands_completed=True``。
        未连接、返回 False、HOME 未示教、命令异常、位姿偏离都不清闩（False 回执
        + 原因）；取消（CancelledError）原样上抛，由调用方保持闩。回执只是命令
        完成证明，不是真空释放测量。
        """
        if not self._client.is_connected:
            return ResetReceipt(False, None, "机械臂未连接")
        home = self._waypoints.get(HOME)
        if home is None or not pose_is_taught(home):
            return ResetReceipt(False, None, "HOME 点位未示教，无法确认复位终点")
        try:
            await self._client.release()
            homed = await self.go_home(speeds if speeds is not None else self._config.speed_gear_travel)
            if not homed:
                return ResetReceipt(False, None, "回 HOME 未完成")
            pose = await self.get_pose()
        except (RobotCommandError, ConnectionError) as exc:
            return ResetReceipt(False, None, f"复位命令失败: {exc}")
        if math.dist((pose.x, pose.y, pose.z), (home.x, home.y, home.z)) > _RESET_HOME_TOLERANCE_M:
            return ResetReceipt(False, pose, "复位后位姿偏离 HOME（超出容差）")
        return ResetReceipt(True, pose, None)
