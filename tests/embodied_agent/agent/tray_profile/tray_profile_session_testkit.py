# SPDX-License-Identifier: Apache-2.0
"""tray_profile 建档会话测试替身与数据单一事实源（issue #1401）。

- ``grid_positions``：六色槽的脚本化观测位置（取自 tray_profile_testkit 的
  2×3 网格真值数据——测试侧数据单一事实源，不重写生产数学）；
- ``collinear_positions``：共线/退化观测（全部 y=0），建档应 400 且不落盘；
- ``taught_waypoint_pose`` / ``untaught_waypoint_pose``：观察位示教/未示教
  （全零四元数占位）位姿真值（四元数范数判据见生产 pose_is_taught）；
- ``FakeRobot`` / ``FakeMotion`` / ``FakeVision``：机械臂/运动/视觉 I/O 替身
  （fake 只伪造 I/O，几何与检测判定一律走生产实现）。

服务对象测试（agent/tray_profile）与 GUI 路由契约测试（gui/）共用本文件，
不各自复刻替身。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from embodied_agent.vision.opencv.backend import CalibrationNotReadyError
from robot_protocol.pose import RobotPose
from robot_protocol.workspace_keys import TRAY_KEY_PREFIX

try:
    # 本包内测试经相对导入（test_build_session.py 同包先例）
    from .tray_profile_testkit import grid_world_slots
except ImportError:  # gui 测试经 sys.path 顶层导入（跨目录复用先例同 testkit_verticality）
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from tray_profile_testkit import grid_world_slots  # noqa: E402


def grid_positions() -> dict[str, tuple[float, float, float]]:
    """六色英文色 → (x_m, y_m, direction_deg) 世界系观测（2×3 网格真值数据）。"""
    return {
        slot_id.removeprefix(TRAY_KEY_PREFIX): (x_m, y_m, direction_deg)
        for slot_id, x_m, y_m, direction_deg in grid_world_slots()
    }


def collinear_positions() -> dict[str, tuple[float, float, float]]:
    """共线/退化观测（全部 y=0）：PCA 次轴标准差为 0，建档应 400 且不落盘。

    单点定义（agent/gui 两目录测试共用），禁止各测试文件复制。
    """
    return {color: (0.085, 0.0, 0.0) for color in grid_positions()}


def taught_waypoint_pose() -> RobotPose:
    """已示教观察位位姿（单位四元数，范数 1 ≥ TAUGHT_QUAT_NORM_MIN）。"""
    return RobotPose(x=0.3, y=0.0, z=0.1, qw=1.0, qx=0.0, qy=0.0, qz=0.0)


def untaught_waypoint_pose() -> RobotPose:
    """未示教占位位姿（全零四元数，范数 0 < TAUGHT_QUAT_NORM_MIN——内设占位点形态）。"""
    return RobotPose(x=0.0, y=0.0, z=0.0, qw=0.0, qx=0.0, qy=0.0, qz=0.0)


class FakeRobot:
    """RobotService 位姿/探活替身：probe 结果可注入，get_pose 返回固定名义位姿。"""

    def __init__(self, *, online: bool = True, pose=None) -> None:
        self.online = online
        self._pose = pose if pose is not None else SimpleNamespace(x=0.3, y=0.0, z=0.1, rx=0.0, ry=0.0, rz=0.0)
        self.get_pose_calls = 0

    async def probe(self) -> bool:
        return self.online

    async def get_pose(self):
        self.get_pose_calls += 1
        return self._pose


class FakeMotion:
    """ManualMotion 运动替身：只记录 goto_named 调用（不移动、不合成位姿）。"""

    def __init__(self) -> None:
        self.waypoints: list[str] = []

    async def goto_named(self, name: str) -> bool:
        self.waypoints.append(name)
        return True


class FakeMotionManager:
    """MotionManager 替身：manual() 返回同一 FakeMotion 实例。"""

    def __init__(self) -> None:
        self.motion = FakeMotion()

    async def manual(self) -> FakeMotion:
        return self.motion


class FakeVision:
    """VisionService 采帧替身：按颜色脚本返回槽观测/缺槽/检测失败。

    ``positions`` 为六色英文色 → (x_m, y_m, direction_deg)；``empty_colors``
    模拟该色未检出（槽缺）；``fail_colors`` 模拟检测未就绪
    （CalibrationNotReadyError，与生产同异常）。
    """

    def __init__(
        self,
        *,
        positions: dict[str, tuple[float, float, float]] | None = None,
        empty_colors: set[str] | None = None,
        fail_colors: set[str] | None = None,
    ) -> None:
        self._positions = positions if positions is not None else grid_positions()
        self._empty_colors = set(empty_colors or ())
        self._fail_colors = set(fail_colors or ())
        self.calls: list[tuple[str, str]] = []  # (color, waypoint)

    def set_empty_colors(self, colors: set[str]) -> None:
        """调整缺槽色集（模拟下一帧该色可检出）。"""
        self._empty_colors = set(colors)

    async def detect_trays_with_evidence(self, color: str, pose: Any, *, waypoint: str):
        self.calls.append((color, waypoint))
        if color in self._fail_colors:
            raise CalibrationNotReadyError()
        position = self._positions.get(color)
        image_name = f"{waypoint}_{color}.jpg"
        if position is None or color in self._empty_colors:
            return SimpleNamespace(objects=[], image_path=image_name)
        x_m, y_m, direction_deg = position
        obj = SimpleNamespace(x=x_m, y=y_m, angle=direction_deg)
        return SimpleNamespace(objects=[obj], image_path=image_name)


__all__ = [
    "FakeMotion",
    "FakeMotionManager",
    "FakeRobot",
    "FakeVision",
    "collinear_positions",
    "grid_positions",
    "taught_waypoint_pose",
    "untaught_waypoint_pose",
]
