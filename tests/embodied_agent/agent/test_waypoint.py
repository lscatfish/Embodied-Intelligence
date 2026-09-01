# SPDX-License-Identifier: Apache-2.0
"""点位状态与置顶持久化测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS, WAYPOINTS_CONFIG_ITEM, WaypointManager
from robot_protocol.pose import RobotPose

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from testkit_data import HOME  # noqa: E402


def test_legacy_waypoints_default_to_unpinned(tmp_path):
    path = tmp_path / "waypoints.json"
    path.write_text(
        json.dumps({HOME: {"x": 1, "y": 2, "z": 3, "qw": 1, "qx": 0, "qy": 0, "qz": 0, "note": "原点"}}),
        encoding="utf-8",
    )

    waypoints = WaypointManager(str(path))

    assert waypoints.list_all()[HOME]["pinned"] is False


def test_pinned_state_survives_teach_and_reload(tmp_path):
    path = tmp_path / "waypoints.json"
    waypoints = WaypointManager(str(path))
    waypoints.set_pinned(HOME, True)
    waypoints.set(HOME, RobotPose(x=0.2, y=-0.1, z=0.3, qw=1.0))

    reloaded = WaypointManager(str(path))

    assert reloaded.list_all()[HOME]["pinned"] is True
    assert reloaded.get(HOME).x == 0.2


class TestBuiltinProtection:
    """内设点位删除/清除防护（issue #550）：行永远在，坐标可清不可删。"""

    def test_delete_builtin_waypoint_raises(self, tmp_path):
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        with pytest.raises(KeyError, match="不可删除"):
            waypoints.delete(HOME)
        assert HOME in waypoints.list_all()

    def test_clear_builtin_waypoint_zeroes_pose_keeps_note_and_pinned(self, tmp_path):
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        waypoints.set(HOME, RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), note="原点")
        waypoints.set_pinned(HOME, True)

        waypoints.clear(HOME)

        wp = waypoints.list_all()[HOME]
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
        assert waypoints.is_builtin(HOME) is True
        waypoints.create("user_wp", "自建")
        assert waypoints.is_builtin("user_wp") is False

    def test_default_template_has_no_legacy_sampling_stations(self, tmp_path):
        """默认模板已退役 4 个 left/right 斜采样位（issue #550 一刀切）。"""
        waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
        for name in ("source_area_left", "source_area_right", "target_area_left", "target_area_right"):
            assert name not in waypoints.list_all()


class TestAtomicPersist:
    """点位落盘原子化（issue #1030）：save 与模板直写必须走共享原子写原语。

    原子写排版固定为 sort_keys + 尾随换行（atomic_io 全仓单一事实），断电位只留
    完整旧文件或完整新文件，不留半截 JSON；本组测试锁定该落盘形态（原子写路径唯一
    可观测面），不锁业务语义字节。
    """

    def test_fresh_manager_writes_valid_json_with_trailing_newline(self, tmp_path):
        """缺文件首次构造：模板经原子写落盘，尾随换行且可解析（先证伪：直写无尾换行）。"""
        path = tmp_path / "waypoints.json"
        WaypointManager(str(path))

        raw = path.read_text(encoding="utf-8")
        assert raw.endswith("\n")
        assert json.loads(raw) == DEFAULT_WAYPOINTS

    def test_fresh_template_bytes_match_config_item_default(self, tmp_path):
        """模板双实现收敛：_load 缺文件分支与配置项 create_default 产出一致字节。"""
        path = tmp_path / "waypoints.json"
        WaypointManager(str(path))
        config_default = tmp_path / "config_default.json"
        WAYPOINTS_CONFIG_ITEM.create_default(config_default)

        assert path.read_bytes() == config_default.read_bytes()

    def test_save_writes_sorted_keys_with_trailing_newline(self, tmp_path):
        """save 经原子写原语：顶层键按 sort_keys 落盘 + 尾随换行（先证伪：直写保插入序无尾换行）。"""
        path = tmp_path / "waypoints.json"
        waypoints = WaypointManager(str(path))
        waypoints.create("zz_custom", "后建")
        waypoints.create("aa_custom", "先建")

        data = json.loads(path.read_text(encoding="utf-8"))
        assert list(data.keys()) == sorted(data.keys())
        assert path.read_text(encoding="utf-8").endswith("\n")

    def test_save_leaves_no_temporary_files(self, tmp_path):
        """原子写清理：save 后目录无残留临时文件。"""
        path = tmp_path / "waypoints.json"
        waypoints = WaypointManager(str(path))
        waypoints.set(HOME, RobotPose(x=0.2, y=-0.1, z=0.3, qw=1.0))

        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []

    def test_corrupt_file_raises_without_rebuild(self, tmp_path):
        """损坏文件启动即抛错、不静默重建（#629：示教数据宁可当场暴露，自动重建=静默丢数据）。"""
        path = tmp_path / "waypoints.json"
        path.write_text("{ not valid json", encoding="utf-8")

        with pytest.raises(json.JSONDecodeError):
            WaypointManager(str(path))
        assert path.read_text(encoding="utf-8") == "{ not valid json"
