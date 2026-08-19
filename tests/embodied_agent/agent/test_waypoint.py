"""点位状态与置顶持久化测试。"""

from __future__ import annotations

import json

import pytest

from embodied_agent.robot.waypoint import WaypointManager
from robot_protocol.pose import RobotPose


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


class TestBuiltinProtection:
    """内设点位删除/清除防护（issue #550）：行永远在，坐标可清不可删。"""

    def test_delete_builtin_waypoint_raises(self, tmp_path):
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        with pytest.raises(KeyError, match="不可删除"):
            waypoints.delete("home")
        assert "home" in waypoints.list_all()

    def test_clear_builtin_waypoint_zeroes_pose_keeps_note_and_pinned(self, tmp_path):
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        waypoints.set("home", RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), note="原点")
        waypoints.set_pinned("home", True)

        waypoints.clear("home")

        wp = waypoints.list_all()["home"]
        assert (wp["x"], wp["y"], wp["z"]) == (0.0, 0.0, 0.0)
        assert (wp["qw"], wp["qx"], wp["qy"], wp["qz"]) == (0.0, 0.0, 0.0, 0.0)
        assert wp["note"] == "原点"
        assert wp["pinned"] is True

    def test_clear_user_waypoint_raises(self, tmp_path):
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        waypoints.create("user_wp", "自建")
        with pytest.raises(KeyError, match="不是内设点位"):
            waypoints.clear("user_wp")

    def test_clear_missing_waypoint_raises(self, tmp_path):
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        with pytest.raises(KeyError):
            waypoints.clear("ghost")

    def test_is_builtin_flag(self, tmp_path):
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        assert waypoints.is_builtin("home") is True
        waypoints.create("user_wp", "自建")
        assert waypoints.is_builtin("user_wp") is False

    def test_default_template_has_no_legacy_sampling_stations(self, tmp_path):
        """默认模板已退役 4 个 left/right 斜采样位（issue #550 一刀切）。"""
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        for name in ("source_area_left", "source_area_right", "target_area_left", "target_area_right"):
            assert name not in waypoints.list_all()
