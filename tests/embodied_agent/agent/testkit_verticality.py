"""垂直度标定测试共享工具（issue #647）：agent/gui 两侧会话测试共用的几何常量与 I/O 替身。

命名与 `testkit_data` / `camera_model_testkit` 同款（pytest 默认 `test_*` 收集规则不采集本文件）。
依赖方向：agent 侧 `test_verticality.py` 同目录 import；gui 侧 `test_verticality_routes.py`
经 `sys.path.insert(0, <agent 目录>)` 复用（同 camera_model_testkit 跨目录先例）。
替身只伪造 I/O（机械臂位姿、运动下发），使用生产 `robot_protocol.pose` 原语，不复刻生产公式。
"""

from __future__ import annotations

import math

from embodied_agent.robot.waypoint import SOURCE_AREA_OBS
from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion

# 真机下视姿态约定：翻转由 rx 承载（rx≈π，ry≈0）
NOMINAL_RX = math.pi - 0.03
NOMINAL_RY = 0.02


def nominal_pose(rz_deg: float = -89.0, x=0.4, y=-0.2, z=0.15) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(NOMINAL_RX, NOMINAL_RY, math.radians(rz_deg))
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


# 尖点标定真值几何（issue #291）：杯尖向量与尖点世界坐标
TIP_TRUE = (0.008, -0.005, -0.15)
POINT_TRUE = (0.45, -0.18, 0.02)
# 4 个充分多样姿态的压点（roll/pitch 各甩开，可解出 t̄）
TIP_PRESSES = ((180.0, 0.0, -90.0), (165.0, 0.0, -90.0), (180.0, 15.0, -90.0), (172.0, -12.0, 45.0))


def tip_press_pose(rx_deg: float, ry_deg: float, rz_deg: float) -> RobotPose:
    """物理一致的压点位姿：F = p − R·t̄（杯尖恰在尖点上）。"""
    quaternion = rpy_to_quaternion(math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg))
    offset = rotate_vector(quaternion, TIP_TRUE)
    return RobotPose(
        x=POINT_TRUE[0] - offset[0],
        y=POINT_TRUE[1] - offset[1],
        z=POINT_TRUE[2] - offset[2],
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )


class FakeRobot:
    def __init__(self, pose: RobotPose):
        self.pose = pose

    async def get_pose(self):
        return self.pose

    async def probe(self):
        return True

    def waypoint_readiness(self, names):
        return [{"kind": "waypoint", "name": name, "ok": True, "reason": None} for name in names]


class FakeWaypoints:
    def __init__(self):
        self._pose = nominal_pose()

    def get(self, name):
        return self._pose if name == SOURCE_AREA_OBS else None


class FakeMotion:
    """旋转点动直接作用于 fake 机械臂位姿（世界系 RPY 加法，同真机 rotate_rel 口径）。"""

    def __init__(self, robot):
        self.robot = robot
        self.rotations: list[tuple] = []
        self.translations: list[tuple] = []

    async def jog_rotation(self, droll, dpitch, dyaw):
        self.rotations.append((droll, dpitch, dyaw))
        pose = self.robot.pose
        qw, qx, qy, qz = rpy_to_quaternion(pose.rx + droll, pose.ry + dpitch, pose.rz + dyaw)
        self.robot.pose = RobotPose(x=pose.x, y=pose.y, z=pose.z, qw=qw, qx=qx, qy=qy, qz=qz)
        return True

    async def jog_translation(self, dx, dy, dz):
        self.translations.append((dx, dy, dz))
        pose = self.robot.pose
        self.robot.pose = RobotPose(
            x=pose.x + dx, y=pose.y + dy, z=pose.z + dz, qw=pose.qw, qx=pose.qx, qy=pose.qy, qz=pose.qz
        )
        return True

    async def return_home(self):
        return True


class FakeMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_placement(self):
        return self._motion


__all__ = [
    "NOMINAL_RX",
    "NOMINAL_RY",
    "TIP_PRESSES",
    "TIP_TRUE",
    "POINT_TRUE",
    "FakeMotion",
    "FakeMotionManager",
    "FakeRobot",
    "FakeWaypoints",
    "nominal_pose",
    "tip_press_pose",
]
