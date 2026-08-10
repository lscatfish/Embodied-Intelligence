"""点位状态与置顶持久化测试。"""

from __future__ import annotations

import json

from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.waypoint import WaypointManager


def test_legacy_waypoints_default_to_unpinned(tmp_path):
    path = tmp_path / "waypoints.json"
    path.write_text(
        json.dumps({"home": {"x": 1, "y": 2, "z": 3, "qw": 1, "qx": 0, "qy": 0, "qz": 0, "note": "原点"}}),
        encoding="utf-8",
    )

    waypoints = WaypointManager(str(path))

    assert waypoints.list_all()["home"]["pinned"] is False


def test_pinned_state_survives_teach_and_reload(tmp_path):
    path = tmp_path / "waypoints.json"
    waypoints = WaypointManager(str(path))
    waypoints.set_pinned("home", True)
    waypoints.set("home", RobotPose(x=0.2, y=-0.1, z=0.3, qw=1.0))

    reloaded = WaypointManager(str(path))

    assert reloaded.list_all()["home"]["pinned"] is True
    assert reloaded.get("home").x == 0.2
