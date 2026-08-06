"""机械臂服务对象：高阶动作封装（点位运动、抓取/放置序列、复位）。

对上（任务对象）只暴露简单方法，内部组合 RobotClient 原子命令与点位表。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable

from embodied_agent.calibration.compensation import CompensationDeviation, derive_compensation
from embodied_agent.calibration.placement import RigidCorrection, apply_correction
from embodied_agent.config import AppConfig
from embodied_agent.logging_utils import logged
from embodied_agent.robot.client import MotionProfileParameters, RobotClient
from embodied_agent.robot.pose import PickTarget, RobotPose, nearest_square_alignment_rad, rpy_to_quaternion
from embodied_agent.robot.speed import PickPlaceSpeeds, SpeedGear
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.transform.coordinate import CoordinateTransform

# 复位原点对应的命名点位（点位管理固定项，可现场示教覆盖坐标）
HOME_WAYPOINT = "home"


class RobotService:
    """机械臂服务。任务对象只调这里的方法，不关心原子命令细节。"""

    def __init__(
        self,
        client: RobotClient,
        waypoints: WaypointManager,
        config: AppConfig,
        transform: CoordinateTransform,
        logger=None,
    ):
        self._client = client
        self._waypoints = waypoints
        self._config = config
        self._transform = transform  # 唯一 transform 实例（与 VM 适配器共享）：相机→吸盘坐标解算
        self._logger = logger  # AgentLogger | None
        self._placement_correction_provider: Callable[[], RigidCorrection] = RigidCorrection
        # 自动补偿层读取器（issue #265）：tray_key → 世界系 (ΔC_A, ΔC_B) 偏差；None=补偿层未启用
        self._compensation_provider: (
            Callable[[str | None], tuple[CompensationDeviation, CompensationDeviation]] | None
        ) = None
        # 垂直度校正读取器（issue #268/#254）：None=未标定/未注入，按单位校正
        self._verticality_provider: Callable[[], RigidCorrection | None] | None = None

    @property
    def is_connected(self) -> bool:
        return self._client.is_connected

    async def apply_config(self, *, host: str, port: int) -> bool:
        """热更新连接参数（透传 client）：断开当前连接，下条命令锁内惰性重连新地址。"""
        return await self._client.apply_config(host=host, port=port)

    async def probe(self) -> bool:
        """探活：GETPOSE 真实收发往返验证机械臂在线（透传 client）。"""
        return await self._client.probe()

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
    async def get_pose(self) -> RobotPose:
        """当前末端位姿。"""
        return await self._client.get_pose()

    async def read_pose(self) -> RobotPose:
        """当前末端位姿（静默：供调试页高频轮询，不打业务日志）。

        与 get_pose 同一 wire 调用，但不经 @logged--业务流程用 get_pose（Web 可见），
        调试轮询用 read_pose（静默），避免 250ms 轮询把 info 当心跳刷屏 Web。
        """
        return await self._client.get_pose()

    # ─── 点位运动 ───

    @property
    def calibration_gear(self) -> str:
        """标定流程移动挡位（config.speed_gear_calibration，慢速优先，issue #138）。"""
        return self._config.speed_gear_calibration

    @logged("robot")
    async def goto_waypoint(self, name: str, speed_gear: SpeedGear | str | None = None) -> bool:
        """移动到命名点位（内部 = 查表 + move_to 精确坐标）。挡位缺省走 travel。"""
        pose = self._waypoints.get(name)
        if pose is None:
            raise KeyError(f"点位 {name} 不存在（先在点位管理中示教保存）")
        return await self.move_to(pose, speed_gear)

    def waypoint_pose(self, name: str) -> RobotPose | None:
        """查询点位位姿（建图位姿去重等只读场景，不触发机械臂运动）。"""
        return self._waypoints.get(name)

    def waypoint_readiness(self, names: list[str]) -> list[dict]:
        """检查任务点位是否已示教为有效位姿，不触发机械臂运动。"""
        items = []
        for name in names:
            pose = self._waypoints.get(name)
            quaternion_norm = (pose.qw**2 + pose.qx**2 + pose.qy**2 + pose.qz**2) ** 0.5 if pose is not None else 0.0
            ok = pose is not None and quaternion_norm > 0.5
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
        return await self.goto_waypoint(HOME_WAYPOINT, speed_gear)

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
        # 就近对正参照：抓取前的实测法兰 rz（issue #268，消除 >90° 行进旋转）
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
        hover_z, touch_z = self._grip_heights(pose.z)
        hover = RobotPose(x=pose.x, y=pose.y, z=hover_z, qw=pose.qw, qx=pose.qx, qy=pose.qy, qz=pose.qz)
        await self._client.movel(hover, speeds.hover)
        await self._client.descend(hover_z - touch_z, speeds.descend)
        await self._client.release()
        # 残压泄放需要物理时间（issue #162：release→ascend 零间隔曾把物块带上移、空中掉落）
        if self._config.release_settle_s > 0:
            await asyncio.sleep(self._config.release_settle_s)
        await self._client.ascend(hover_z - touch_z, speeds.ascend)
        return True

    # ─── 位姿合成（绝对坐标 → 完整运动位姿） ───

    def compute_pick_target(self, target: PickTarget, *, current_rz_rad: float | None = None) -> RobotPose:
        """合成吸取位姿：只服从源区 N 点结果与方块角度，不使用放置校正。

        current_rz_rad（当前实测法兰 rz）提供时在 {θ, θ±90°, θ+180°} 中就选对正角，
        行进旋转恒 ≤45°（issue #268）；缺省保持旧行为（rz = 规范角）。
        垂直度校正 ΔR（issue #268/#254）右乘作用于抓取姿态——杯轴任意 rz 恒垂直。
        """
        rz_rad = math.radians(target.angle_deg)
        if current_rz_rad is not None:
            rz_rad = nearest_square_alignment_rad(rz_rad, current_rz_rad)
        qw, qx, qy, qz = rpy_to_quaternion(target.capture_pose.rx, target.capture_pose.ry, rz_rad)
        pose = RobotPose(x=target.x, y=target.y, z=target.z, qw=qw, qx=qx, qy=qy, qz=qz)
        return self._apply_verticality(pose)

    def compute_raw_place_target(self, target: PickTarget) -> RobotPose:
        """合成未经放置校正的 N 点理论法兰位姿（含垂直度校正，属"原始姿态"一层）。"""
        rz_rad = target.capture_pose.rz
        qw, qx, qy, qz = rpy_to_quaternion(target.capture_pose.rx, target.capture_pose.ry, rz_rad)
        return self._apply_verticality(RobotPose(x=target.x, y=target.y, z=target.z, qw=qw, qx=qx, qy=qy, qz=qz))

    def _apply_verticality(self, pose: RobotPose) -> RobotPose:
        if self._verticality_provider is None:
            return pose
        correction = self._verticality_provider()
        if correction is None or correction.angle_deg == 0.0:
            return pose
        return apply_correction(pose, correction)

    def compute_place_target(self, target: PickTarget) -> RobotPose:
        """以 ``T_raw * ΔT_mean`` 合成正式放置位姿。"""
        return apply_correction(self.compute_raw_place_target(target), self._placement_correction_provider())

    def compute_place_target_for_tray(self, target: PickTarget, tray_key: str | None = None) -> RobotPose:
        """三层串联合成：``T_raw ∘ ΔT_mean ∘ ΔC_A ∘ ΔC_B(tray_key)``（issue #265）。

        补偿 provider 返回世界系偏差 (ΔC_A, ΔC_B)；在合成点经 derive_compensation
        映射到当前法兰系逐层施加——帧映射必须在此做（只有这里知道 raw 位姿）。
        provider 未注入或 tray_key 缺省时退化为 compute_place_target（零行为差异）。
        """
        pose = apply_correction(self.compute_raw_place_target(target), self._placement_correction_provider())
        if self._compensation_provider is not None and tray_key is not None:
            global_deviation, tray_deviation = self._compensation_provider(tray_key)
            for deviation in (global_deviation, tray_deviation):
                if deviation.magnitude_m() > 0.0 or deviation.yaw_deg != 0.0:
                    correction = derive_compensation(
                        pose, dx_m=deviation.dx_m, dy_m=deviation.dy_m, yaw_deg=deviation.yaw_deg
                    )
                    pose = apply_correction(pose, correction)
        return pose

    def set_placement_correction_provider(self, provider: Callable[[], RigidCorrection]) -> None:
        """注入当前全局放置校正读取器；样本启停后下一次放置立即读取新结果。"""
        self._placement_correction_provider = provider

    def set_compensation_provider(
        self, provider: Callable[[str | None], tuple["CompensationDeviation", "CompensationDeviation"]] | None
    ) -> None:
        """注入自动补偿层读取器（tray_key → 世界系 (ΔC_A, ΔC_B) 偏差）；None 关闭补偿层。"""
        self._compensation_provider = provider

    def set_verticality_provider(self, provider: Callable[[], "RigidCorrection | None"] | None) -> None:
        """注入垂直度校正读取器（issue #268/#254）；None 或返回 None 时按单位校正。"""
        self._verticality_provider = provider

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
        """复位：释放 → 关灯 → 回原点。未连接时跳过（不抛异常）。"""
        if not self._client.is_connected:
            return
        await self._client.release()
        await self._client.light_off()
        await self.go_home(speed_gear if speed_gear is not None else self._config.speed_gear_travel)
