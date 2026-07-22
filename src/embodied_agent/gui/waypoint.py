"""机器人点位管理。持久化到 data/waypoints.json。"""

from __future__ import annotations

import json
from pathlib import Path

from embodied_agent.robot.pose import RobotPose

DEFAULT_WAYPOINTS: dict[str, dict] = {
    "home": {"x": 0.0, "y": -0.2, "z": 0.15, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "原点/拍照位"},
    "task_card_obs": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "任务卡观察位（待示教）"},
    "source_area_obs": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "源区观察位（待示教）"},
    "target_area_obs": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "目标区观察位（待示教）"},
    "source_area_left": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "源区左斜采样位（待示教）"},
    "source_area_right": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "源区右斜采样位（待示教）"},
    "target_area_left": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "目标区左斜采样位（待示教）"},
    "target_area_right": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "目标区右斜采样位（待示教）"},
    "safe_position": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "安全避让位（待示教）"},
    "spare_1": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "扩展位1"},
    "spare_2": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "扩展位2"},
    "spare_3": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "扩展位3"},
    "spare_4": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "扩展位4"},
}


class WaypointManager:
    """机器人点位管理。持久化到 JSON 文件。"""

    def __init__(self, file_path: str = "data/waypoints.json"):
        self._path = Path(file_path)
        self._waypoints = self._load()

    def _load(self) -> dict:
        if self._path.exists():
            return json.loads(self._path.read_text(encoding="utf-8"))
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(DEFAULT_WAYPOINTS, ensure_ascii=False, indent=2), encoding="utf-8")
        return dict(DEFAULT_WAYPOINTS)

    def save(self) -> None:
        self._path.write_text(json.dumps(self._waypoints, ensure_ascii=False, indent=2), encoding="utf-8")

    def get(self, name: str) -> RobotPose | None:
        wp = self._waypoints.get(name)
        if wp is None:
            return None
        return RobotPose(x=wp["x"], y=wp["y"], z=wp["z"], qw=wp["qw"], qx=wp["qx"], qy=wp["qy"], qz=wp["qz"])

    def set(self, name: str, pose: RobotPose, note: str = "") -> None:
        self._waypoints[name] = {
            "x": pose.x, "y": pose.y, "z": pose.z,
            "qw": pose.qw, "qx": pose.qx, "qy": pose.qy, "qz": pose.qz,
            "note": note or self._waypoints.get(name, {}).get("note", ""),
        }
        self.save()

    def create(self, name: str, note: str = "") -> None:
        if name not in self._waypoints:
            self._waypoints[name] = {"x": 0, "y": 0, "z": 0, "qw": 0, "qx": 0, "qy": 0, "qz": 0, "note": note}
            self.save()

    def delete(self, name: str) -> None:
        self._waypoints.pop(name, None)
        self.save()

    def list_all(self) -> dict:
        return dict(self._waypoints)

    def capture_current(self, name: str, robot, note: str = "") -> RobotPose:
        """从机器人读取当前位姿，保存到指定名称。"""
        pose = robot.get_pose()
        self.set(name, pose, note)
        return pose
