"""机械臂服务对象：高阶动作封装（点位运动、抓取/放置序列、复位）。

对上（任务对象）只暴露简单方法，内部组合 RobotClient 原子命令与点位表。
"""

from __future__ import annotations

from embodied_agent.config import AppConfig
from embodied_agent.gui.waypoint import WaypointManager
from embodied_agent.logging_utils import logged
from embodied_agent.robot.client import RobotClient
from embodied_agent.robot.pose import RobotPose


class RobotService:
    """机械臂服务。任务对象只调这里的方法，不关心原子命令细节。"""

    def __init__(self, client: RobotClient, waypoints: WaypointManager, config: AppConfig, logger=None):
        self._client = client
        self._waypoints = waypoints
        self._config = config
        self._logger = logger  # AgentLogger | None

    @property
    def is_connected(self) -> bool:
        return self._client.is_connected

    async def apply_config(self, *, host: str, port: int) -> bool:
        """热更新连接参数（透传 client）。server 模式返回 False（需重启）。"""
        return await self._client.apply_config(host=host, port=port)

    async def probe(self) -> bool:
        """探活：GETPOSE 真实收发往返验证机械臂在线（透传 client）。"""
        return await self._client.probe()

    # ─── 精确坐标运动 ───

    @logged("robot")
    async def move_to(self, pose: RobotPose) -> bool:
        """关节运动到绝对位姿。"""
        return await self._client.move_joint(pose.x, pose.y, pose.z, pose.qw, pose.qx, pose.qy, pose.qz)

    @logged("robot")
    async def move_line_to(self, pose: RobotPose) -> bool:
        """直线运动到绝对位姿。"""
        return await self._client.move_line(pose.x, pose.y, pose.z, pose.qw, pose.qx, pose.qy, pose.qz)

    @logged("robot")
    async def move_rel(self, dx: float, dy: float, dz: float) -> bool:
        """相对平移（米）。"""
        return await self._client.move_rel(dx, dy, dz)

    @logged("robot")
    async def rotate_rel(self, droll: float, dpitch: float, dyaw: float) -> bool:
        """相对旋转（弧度）。"""
        return await self._client.rotate_rel(droll, dpitch, dyaw)

    @logged("robot")
    async def get_pose(self) -> RobotPose:
        """当前末端位姿。"""
        return await self._client.get_pose()

    # ─── 点位运动 ───

    @logged("robot")
    async def goto_waypoint(self, name: str) -> bool:
        """移动到命名点位（内部 = 查表 + move_to 精确坐标）。"""
        pose = self._waypoints.get(name)
        if pose is None:
            raise KeyError(f"点位 {name} 不存在（先在点位管理中示教保存）")
        return await self.move_to(pose)

    @logged("robot")
    async def go_home(self) -> bool:
        """回原点（拍照位）。"""
        return await self._client.go_home()

    # ─── 抓取 / 放置序列 ───

    @logged("robot")
    async def pick_at(self, pose: RobotPose) -> bool:
        """在目标位姿吸取：上方安全高度 → 下降 → 吸取 → 抬升。"""
        safe_z = self._config.safe_height
        desc = self._config.descend_distance
        await self._client.move_joint(pose.x, pose.y, safe_z, pose.qw, pose.qx, pose.qy, pose.qz)
        await self._client.descend(desc)
        await self._client.grip()
        await self._client.ascend(desc)
        return True

    @logged("robot")
    async def place_at(self, pose: RobotPose) -> bool:
        """在目标位姿放置：上方安全高度 → 下降 → 释放 → 抬升。"""
        safe_z = self._config.safe_height
        desc = self._config.descend_distance
        await self._client.move_joint(pose.x, pose.y, safe_z, pose.qw, pose.qx, pose.qy, pose.qz)
        await self._client.descend(desc)
        await self._client.release()
        await self._client.ascend(desc)
        return True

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
    async def set_speed(self, speed: float) -> bool:
        return await self._client.set_speed(speed)

    @logged("robot")
    async def stop(self) -> bool:
        """急停（命令间隙停止：当前命令结束后立即执行）。"""
        return await self._client.stop()

    @logged("robot")
    async def reset(self) -> None:
        """复位：急停 → 释放 → 关灯 → 回原点。未连接时跳过（不抛异常）。"""
        if not self._client.is_connected:
            return
        await self._client.stop()
        await self._client.release()
        await self._client.light_off()
        await self._client.go_home()
