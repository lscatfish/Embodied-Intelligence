# SPDX-License-Identifier: Apache-2.0
"""垂直度标定测试共享工具（issue #647）：calibration/gui 两侧会话测试共用的几何常量与 I/O 替身。

命名与 `testkit_data` / `camera_model_testkit` 同款（pytest 默认 `test_*` 收集规则不采集本文件）。
依赖方向：calibration 侧 `test_verticality.py` 同目录 import；gui 侧 `test_verticality_routes.py`
经 `sys.path.insert(0, <calibration 目录>)` 复用（同 camera_model_testkit 跨目录先例）。
替身只伪造 I/O（机械臂位姿、运动下发），使用生产 `robot_protocol.pose` 原语，不复刻生产公式。
"""

from __future__ import annotations

import math

from robot_protocol.pose import RobotPose, rpy_to_quaternion
from robot_protocol.waypoint_names import SOURCE_AREA_OBS

# 真机下视姿态约定：翻转由 rx 承载（rx≈π，ry≈0）
NOMINAL_RX = math.pi - 0.03
NOMINAL_RY = 0.02


def nominal_pose(rz_deg: float = -89.0, x=0.4, y=-0.2, z=0.15) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(NOMINAL_RX, NOMINAL_RY, math.radians(rz_deg))
    return RobotPose(x=x, y=y, z=z, qw=qw, qx=qx, qy=qy, qz=qz)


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
    "FakeMotion",
    "FakeMotionManager",
    "FakeRobot",
    "FakeWaypoints",
    "nominal_pose",
]
