# SPDX-License-Identifier: Apache-2.0
"""观察点配置存储（issue #1333 grilling 1/7）：v2 读写与默认文档、v1→v2 启动自动
升级（含子观察点迁移）、sites_for 过滤排序、add_sub_site 命名公式锁、validate 错误
路径、站位过滤纪律 eligible_waypoints。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from embodied_agent.agent.observation.sites import (
    OBSERVATION_SITES_CONFIG_ITEM,
    OBSERVATION_SITES_SCHEMA_VERSION,
    SOURCE_MAIN_SITE_ID,
    TARGET_CARRY_ALT1_SITE_ID,
    TARGET_CARRY_ALT2_SITE_ID,
    TARGET_CARRY_ROLE,
    TARGET_CARRY_SITE_ID,
    TARGET_MAIN_SITE_ID,
    TASK_CARD_SITE_ID,
    ObservationSiteStore,
    eligible_waypoints,
    sub_site_name,
    sub_site_note,
)
from embodied_agent.runtime_config import RuntimeConfigError
from embodied_agent.vision.models import ObservationSite
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import (
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TARGET_CARRY_OBS,
    TARGET_CARRY_OBS_ALT1,
    TARGET_CARRY_OBS_ALT2,
    TASK_CARD_OBS,
)


def _v1_document(*, source_subs=(), target_subs=()) -> dict:
    """v1 旧配置（observation_stations.json，areas.source/target 两区）。"""
    return {
        "schema_version": 1,
        "areas": {
            "source": {"main": SOURCE_AREA_OBS, "sub_stations": list(source_subs)},
            "target": {"main": TARGET_AREA_OBS, "sub_stations": list(target_subs)},
        },
    }


class TestDefaultDocument:
    def test_missing_file_writes_default(self, tmp_path):
        path = tmp_path / "observation_sites.json"
        store = ObservationSiteStore(path)

        # 默认文档：#1398 增加目标侧持块观察位（主位 + 候选位），顺序 =
        # source_main → target_main → target_carry* → task_card
        assert store.sites() == (
            ObservationSite(SOURCE_MAIN_SITE_ID, SOURCE_AREA_OBS, 10, True, ("block_area",)),
            ObservationSite(TARGET_MAIN_SITE_ID, TARGET_AREA_OBS, 10, True, ("tray_area",)),
            ObservationSite(TARGET_CARRY_SITE_ID, TARGET_CARRY_OBS, 10, True, (TARGET_CARRY_ROLE,)),
            ObservationSite(TARGET_CARRY_ALT1_SITE_ID, TARGET_CARRY_OBS_ALT1, 20, True, (TARGET_CARRY_ROLE,)),
            ObservationSite(TARGET_CARRY_ALT2_SITE_ID, TARGET_CARRY_OBS_ALT2, 30, True, (TARGET_CARRY_ROLE,)),
            ObservationSite(TASK_CARD_SITE_ID, TASK_CARD_OBS, 10, True, ("task_card_1", "task_card_2")),
        )
        document = json.loads(path.read_text(encoding="utf-8"))
        assert document["schema_version"] == OBSERVATION_SITES_SCHEMA_VERSION

    def test_existing_file_roundtrip(self, tmp_path):
        path = tmp_path / "observation_sites.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "sites": [
                        {
                            "site_id": "custom_obs",
                            "waypoint": "user_point",
                            "priority": 5,
                            "enabled": False,
                            "candidate_roles": ["block_area", "tray_area"],
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        store = ObservationSiteStore(path)

        assert store.sites() == (ObservationSite("custom_obs", "user_point", 5, False, ("block_area", "tray_area")),)

    def test_create_on_existing_file_raises(self, tmp_path):
        path = tmp_path / "observation_sites.json"
        ObservationSiteStore.create(path)
        with pytest.raises(FileExistsError):
            ObservationSiteStore.create(path)


class TestV1Upgrade:
    def test_v1_migrated_to_v2_and_kept(self, tmp_path):
        """v1 存在且 v2 不存在：启动自动转换写 v2，旧文件保留不删。"""
        (tmp_path / "observation_stations.json").write_text(
            json.dumps(
                _v1_document(
                    source_subs=["source_sub_1", "source_sub_3"],
                    target_subs=["target_sub_2"],
                ),
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        store = ObservationSiteStore(tmp_path / "observation_sites.json")

        assert [(site.site_id, site.waypoint, site.priority, site.candidate_roles) for site in store.sites()] == [
            (SOURCE_MAIN_SITE_ID, SOURCE_AREA_OBS, 10, ("block_area",)),
            ("source_sub_1", "source_sub_1", 20, ("block_area",)),
            ("source_sub_3", "source_sub_3", 30, ("block_area",)),
            (TARGET_MAIN_SITE_ID, TARGET_AREA_OBS, 10, ("tray_area",)),
            ("target_sub_2", "target_sub_2", 20, ("tray_area",)),
            (TASK_CARD_SITE_ID, TASK_CARD_OBS, 10, ("task_card_1", "task_card_2")),
        ]
        # 旧 v1 文件保留不删（升级回滚窗口，W3b 退役时一并清理）
        assert (tmp_path / "observation_stations.json").exists()

    def test_v2_present_wins_over_v1(self, tmp_path):
        """v2 已存在：不做升级，v2 内容原样生效（升级只发生在缺失时）。"""
        (tmp_path / "observation_stations.json").write_text(json.dumps(_v1_document()), encoding="utf-8")
        v2_path = tmp_path / "observation_sites.json"
        v2_path.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "sites": [
                        {
                            "site_id": SOURCE_MAIN_SITE_ID,
                            "waypoint": "renamed_point",
                            "priority": 10,
                            "enabled": True,
                            "candidate_roles": ["block_area"],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

        store = ObservationSiteStore(v2_path)

        assert store.sites()[0].waypoint == "renamed_point"

    def test_config_item_create_default_upgrades_v1(self, tmp_path):
        """组合根补建路径（prepare_runtime_config）同样具备 v1 升级语义。"""
        v1_path = tmp_path / "observation_stations.json"
        v1_path.write_text(json.dumps(_v1_document(source_subs=["source_sub_1"])), encoding="utf-8")
        sites_path = tmp_path / "observation_sites.json"

        OBSERVATION_SITES_CONFIG_ITEM.create_default(sites_path)

        store = ObservationSiteStore(sites_path)
        assert [site.site_id for site in store.sites()] == [
            SOURCE_MAIN_SITE_ID,
            "source_sub_1",
            TARGET_MAIN_SITE_ID,
            TASK_CARD_SITE_ID,
        ]


class TestSitesForRole:
    def test_filters_by_role_and_enabled(self, tmp_path):
        path = tmp_path / "observation_sites.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "sites": [
                        {
                            "site_id": SOURCE_MAIN_SITE_ID,
                            "waypoint": SOURCE_AREA_OBS,
                            "priority": 10,
                            "enabled": True,
                            "candidate_roles": ["block_area"],
                        },
                        {
                            "site_id": "disabled_obs",
                            "waypoint": "disabled_point",
                            "priority": 1,
                            "enabled": False,
                            "candidate_roles": ["block_area"],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        store = ObservationSiteStore(path)

        assert [site.site_id for site in store.sites_for("block_area")] == [SOURCE_MAIN_SITE_ID]

    def test_orders_by_priority_keeping_file_order_on_ties(self, tmp_path):
        path = tmp_path / "observation_sites.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "sites": [
                        {
                            "site_id": "source_sub_b",
                            "waypoint": "source_sub_b",
                            "priority": 20,
                            "enabled": True,
                            "candidate_roles": ["block_area"],
                        },
                        {
                            "site_id": SOURCE_MAIN_SITE_ID,
                            "waypoint": SOURCE_AREA_OBS,
                            "priority": 10,
                            "enabled": True,
                            "candidate_roles": ["block_area"],
                        },
                        {
                            "site_id": "source_sub_a",
                            "waypoint": "source_sub_a",
                            "priority": 20,
                            "enabled": True,
                            "candidate_roles": ["block_area"],
                        },
                        {
                            "site_id": "source_sub_c",
                            "waypoint": "source_sub_c",
                            "priority": 15,
                            "enabled": True,
                            "candidate_roles": ["block_area"],
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        store = ObservationSiteStore(path)

        assert [site.site_id for site in store.sites_for("block_area")] == [
            SOURCE_MAIN_SITE_ID,  # priority 10
            "source_sub_c",  # priority 15
            "source_sub_b",  # priority 20，与 source_sub_a 同秩保持文件序（b 在前）
            "source_sub_a",
        ]

    def test_multi_role_site_matched_by_each_role(self, tmp_path):
        store = ObservationSiteStore(tmp_path / "observation_sites.json")

        assert store.sites_for("task_card_1") == (store.sites()[5],)
        assert store.sites_for("task_card_2") == (store.sites()[5],)

    def test_target_carry_role_returns_priority_ordered_candidates(self, tmp_path):
        """目标侧持块观察位（#1398）：target_carry 角色按 priority 序返回主位 +
        候选位（换点顺序即候选顺序）。"""
        store = ObservationSiteStore(tmp_path / "observation_sites.json")

        carry = store.sites_for(TARGET_CARRY_ROLE)
        assert [site.site_id for site in carry] == [
            TARGET_CARRY_SITE_ID,
            TARGET_CARRY_ALT1_SITE_ID,
            TARGET_CARRY_ALT2_SITE_ID,
        ]
        # 持块观察位不参与 tray_area 主位选择（不默认复用空载观察位语义）
        assert all(site.site_id != TARGET_CARRY_SITE_ID for site in store.sites_for("tray_area"))


class TestSubSiteLifecycle:
    def test_add_sub_site_naming_formula_lock(self, tmp_path):
        """自动命名公式锁（迁移自 test_observation_stations.py）：{area}_sub_{n}。"""
        store = ObservationSiteStore(tmp_path / "observation_sites.json")

        assert store.add_sub_site(SOURCE_MAIN_SITE_ID) == (
            sub_site_name("source", 1),
            sub_site_note("source", 1),
        )
        assert store.add_sub_site(SOURCE_MAIN_SITE_ID) == (
            sub_site_name("source", 2),
            sub_site_note("source", 2),
        )
        assert store.add_sub_site(TARGET_MAIN_SITE_ID) == (
            sub_site_name("target", 1),
            sub_site_note("target", 1),
        )

    def test_add_sub_site_min_unoccupied_across_all_sites(self, tmp_path):
        """n 取全表最小未占用正整数：并入调用方占用名与异区子点。"""
        store = ObservationSiteStore(tmp_path / "observation_sites.json")

        store.add_sub_site(SOURCE_MAIN_SITE_ID, occupied_names=(sub_site_name("source", 2),))
        # 1 未被 waypoints 占用但 2 已被占用：最小未占用是 1
        name, _ = store.add_sub_site(SOURCE_MAIN_SITE_ID, occupied_names=(sub_site_name("source", 1),))
        assert name == sub_site_name("source", 2)

    def test_add_sub_site_inherits_roles_and_priority(self, tmp_path):
        store = ObservationSiteStore(tmp_path / "observation_sites.json")

        store.add_sub_site(TARGET_MAIN_SITE_ID)
        added = store.sites_for("tray_area")[-1]

        assert added.candidate_roles == ("tray_area",)
        assert added.priority >= 20

    def test_add_sub_site_unknown_base_raises(self, tmp_path):
        store = ObservationSiteStore(tmp_path / "observation_sites.json")
        with pytest.raises(KeyError):
            store.add_sub_site("task_card")  # 任务卡主位无子点语义

    def test_remove_sub_site_returns_site_id_and_persists(self, tmp_path):
        store = ObservationSiteStore(tmp_path / "observation_sites.json")
        name, _ = store.add_sub_site(SOURCE_MAIN_SITE_ID)

        assert store.remove_sub_site(name) == name
        assert store.sub_waypoints() == []
        # 变更即存：重建仓库仍生效
        assert ObservationSiteStore(tmp_path / "observation_sites.json").sub_waypoints() == []

    def test_remove_sub_site_missing_raises_key_error(self, tmp_path):
        store = ObservationSiteStore(tmp_path / "observation_sites.json")
        with pytest.raises(KeyError):
            store.remove_sub_site("ghost")

    def test_remove_main_site_rejected(self, tmp_path):
        store = ObservationSiteStore(tmp_path / "observation_sites.json")
        with pytest.raises(ValueError):
            store.remove_sub_site(SOURCE_AREA_OBS)

    def test_site_label_formulas(self, tmp_path):
        store = ObservationSiteStore(tmp_path / "observation_sites.json")

        assert store.site_label(SOURCE_MAIN_SITE_ID) == "物块区主观察位"
        assert store.site_label(TARGET_MAIN_SITE_ID) == "托盘区主观察位"
        assert store.site_label(TASK_CARD_SITE_ID) == "任务卡观察位"
        assert store.site_label(sub_site_name("source", 2)) == "源区补充位2"
        assert store.site_label(sub_site_name("target", 1)) == "托盘区补充位1"
        assert store.site_label("custom_obs") == "custom_obs"

    def test_base_site_id_derivation(self, tmp_path):
        store = ObservationSiteStore(tmp_path / "observation_sites.json")

        assert store.base_site_id(sub_site_name("source", 3)) == SOURCE_MAIN_SITE_ID
        assert store.base_site_id(SOURCE_MAIN_SITE_ID) is None


class TestValidate:
    def _write(self, tmp_path, document) -> Path:
        path = tmp_path / "observation_sites.json"
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        return path

    def test_valid_document_passes(self, tmp_path):
        OBSERVATION_SITES_CONFIG_ITEM.validate(
            self._write(
                tmp_path,
                {
                    "schema_version": 2,
                    "sites": [
                        {
                            "site_id": "obs_01",
                            "waypoint": "point_a",
                            "priority": 10,
                            "enabled": True,
                            "candidate_roles": ["block_area", "tray_area"],
                        }
                    ],
                },
            )
        )

    def test_wrong_schema_version_rejected(self, tmp_path):
        with pytest.raises(RuntimeConfigError):
            OBSERVATION_SITES_CONFIG_ITEM.validate(self._write(tmp_path, {"schema_version": 1, "sites": []}))

    def test_duplicate_waypoint_rejected(self, tmp_path):
        entry = {
            "site_id": "obs_01",
            "waypoint": "point_a",
            "priority": 10,
            "enabled": True,
            "candidate_roles": ["block_area"],
        }
        with pytest.raises(RuntimeConfigError):
            OBSERVATION_SITES_CONFIG_ITEM.validate(
                self._write(
                    tmp_path,
                    {
                        "schema_version": 2,
                        "sites": [
                            entry,
                            {**entry, "site_id": "obs_02"},
                        ],
                    },
                )
            )

    def test_unknown_role_rejected(self, tmp_path):
        with pytest.raises(RuntimeConfigError):
            OBSERVATION_SITES_CONFIG_ITEM.validate(
                self._write(
                    tmp_path,
                    {
                        "schema_version": 2,
                        "sites": [
                            {
                                "site_id": "obs_01",
                                "waypoint": "point_a",
                                "priority": 10,
                                "enabled": True,
                                "candidate_roles": ["kitchen_sink"],
                            }
                        ],
                    },
                )
            )

    def test_bad_field_type_rejected(self, tmp_path):
        with pytest.raises(RuntimeConfigError):
            OBSERVATION_SITES_CONFIG_ITEM.validate(
                self._write(
                    tmp_path,
                    {
                        "schema_version": 2,
                        "sites": [
                            {
                                "site_id": "obs_01",
                                "waypoint": "point_a",
                                "priority": "fast",
                                "enabled": True,
                                "candidate_roles": ["block_area"],
                            }
                        ],
                    },
                )
            )

    def test_invalid_json_rejected(self, tmp_path):
        path = tmp_path / "observation_sites.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(RuntimeConfigError):
            OBSERVATION_SITES_CONFIG_ITEM.validate(path)


def _pose(x: float, y: float) -> RobotPose:
    return RobotPose(x=x, y=y, z=0.15, qw=1.0)


class TestEligibleWaypoints:
    """站位过滤纪律核心（迁移自 prior.eligible_stations）：未示教跳过 + 就近去重。"""

    def test_untaught_pose_skipped(self):
        eligible, skipped = eligible_waypoints(
            ["a", "b"],
            lambda name: None if name == "a" else _pose(0.3, -0.2),
        )

        assert eligible == ["b"]
        assert skipped == [("a", "位姿无效(未示教占位)")]

    def test_zero_quaternion_skipped(self):
        untaught = RobotPose(x=0, y=0, z=0, qw=0.0, qx=0.0, qy=0.0, qz=0.0)
        eligible, skipped = eligible_waypoints(
            ["a", "b"],
            lambda name: untaught if name == "a" else _pose(0.3, -0.2),
        )

        assert eligible == ["b"]
        assert len(skipped) == 1

    def test_nearby_duplicate_deduped(self):
        eligible, skipped = eligible_waypoints(
            ["a", "b"],
            lambda name: _pose(0.3, -0.2) if name == "a" else _pose(0.3, -0.21),
        )

        assert eligible == ["a"]
        assert skipped == [("b", "与已保留站位重复,去重")]

    def test_far_apart_both_kept(self):
        eligible, skipped = eligible_waypoints(
            ["a", "b"],
            lambda name: _pose(0.3, -0.2) if name == "a" else _pose(0.3, -0.4),
        )

        assert eligible == ["a", "b"]
        assert skipped == []

    def test_on_skip_callback_receives_skips(self):
        events: list[tuple[str, str]] = []
        eligible, _ = eligible_waypoints(
            ["a", "b", "c"],
            lambda name: None if name == "a" else (_pose(0.3, -0.2) if name == "b" else _pose(0.3, -0.21)),
            on_skip=lambda name, reason: events.append((name, reason)),
        )

        assert eligible == ["b"]
        assert events == [("a", "位姿无效(未示教占位)"), ("c", "与已保留站位重复,去重")]
