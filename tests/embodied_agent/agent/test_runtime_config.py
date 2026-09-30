# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import ast
import json
import logging
from pathlib import Path

import pytest

from embodied_agent.cli import runtime_config_items
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationRepository
from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS
from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigPaths, prepare_runtime_config


def _prepare_runtime_config(root: Path | str) -> RuntimeConfigPaths:
    """装配调用统一走 cli 的 runtime_config_items() 锁生产接线（#813）。

    测试不复刻描述符表，复用组合根同一函数——改接线测试即红。
    """
    return prepare_runtime_config(root=root, items=runtime_config_items())


def test_partial_root_restores_missing_defaults(tmp_path: Path) -> None:
    """已存在根缺项自愈：缺什么补什么，已有文件（哪怕内容是空 dict）不动（#629）。"""
    root = tmp_path / "runtime_config"
    root.mkdir()
    (root / "waypoints.json").write_text("{}", encoding="utf-8")

    paths = _prepare_runtime_config(root=root)

    assert paths.manifest.is_file()
    assert paths.observation_stations.is_file()
    assert paths.motion_assignments.is_file()
    assert paths.colors.is_dir()
    assert paths.placement_correction.is_dir()
    assert json.loads(paths.waypoints.read_text(encoding="utf-8")) == {}


def test_missing_waypoints_restored_to_default(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """误删 waypoints.json：补 DEFAULT_WAYPOINTS 并打警告（#629 现场场景）。"""
    paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
    paths.waypoints.unlink()

    with caplog.at_level(logging.WARNING, logger="embodied_agent.runtime_config"):
        restored = _prepare_runtime_config(root=paths.root)

    assert json.loads(restored.waypoints.read_text(encoding="utf-8")) == DEFAULT_WAYPOINTS
    assert "waypoints.json" in caplog.text


def test_missing_placement_correction_dir_restored(tmp_path: Path) -> None:
    """误删 placement_correction 目录：补空目录后校验通过（#629 实际故障场景）。"""
    paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
    paths.placement_correction.rmdir()

    restored = _prepare_runtime_config(root=paths.root)

    assert restored.placement_correction.is_dir()


def test_env_root_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """root 缺省取 EMBODIED_RUNTIME_CONFIG（仿真联调/验证驱动官方入口）。

    make_sim_runtime 文档自始宣称该入口，生产此前未实现（黑盒验证九跑实证：
    env 传了但 agent 仍读根目录 runtime_config）。显式传 root 优先于 env。
    """
    env_root = tmp_path / "sim_runtime"
    env_root.mkdir()
    (env_root / "waypoints.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("EMBODIED_RUNTIME_CONFIG", str(env_root))

    paths = prepare_runtime_config(items=runtime_config_items())
    assert paths.root == env_root
    assert paths.waypoints.parent == env_root

    explicit = tmp_path / "explicit_root"
    explicit.mkdir()
    assert prepare_runtime_config(root=explicit, items=runtime_config_items()).root == explicit

    monkeypatch.delenv("EMBODIED_RUNTIME_CONFIG")
    cwd_root = prepare_runtime_config(items=runtime_config_items(), root=tmp_path)
    assert cwd_root.root == tmp_path  # 无 env 时按显式 root（缺省路径语义由调用方保证）


def test_root_is_file_fails(tmp_path: Path) -> None:
    (tmp_path / "runtime_config").write_text("not a dir", encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="不是目录"):
        _prepare_runtime_config(root=tmp_path / "runtime_config")


def test_invalid_manifest_schema_fails(tmp_path: Path) -> None:
    paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
    paths.manifest.write_text('{"schema_version":99}', encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="schema_version"):
        _prepare_runtime_config(root=paths.root)


def test_invalid_manifest_top_level_non_dict_fails(tmp_path: Path) -> None:
    """manifest.json 顶层为合法 JSON 但非对象 → 报格式无效而非裸 AttributeError（#1152）。"""
    for index, content in enumerate(("[]", '"1"', "42", "null")):
        paths = _prepare_runtime_config(root=tmp_path / f"runtime_config_{index}")
        paths.manifest.write_text(content, encoding="utf-8")

        with pytest.raises(RuntimeConfigError, match="现场配置格式无效"):
            _prepare_runtime_config(root=paths.root)


def test_invalid_camera_model_fails(tmp_path: Path) -> None:
    """全局相机模型文件存在但损坏（指纹不符/格式无效）→ 校验失败（#590）。"""
    paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
    paths.camera_model.parent.mkdir(parents=True, exist_ok=True)
    paths.camera_model.write_text('{"schema_version":1,"revision_id":"x"}', encoding="utf-8")

    with pytest.raises(RuntimeConfigError, match="全局相机模型"):
        _prepare_runtime_config(root=paths.root)


def test_invalid_color_profile_fails(tmp_path: Path) -> None:
    paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
    profile = paths.colors / "source_area_obs.json"
    profile.write_text(
        '{"waypoint":"source_area_obs","colors":{"RED":{"samples":[{}]}}}',
        encoding="utf-8",
    )

    with pytest.raises(RuntimeConfigError, match="颜色档案"):
        _prepare_runtime_config(root=paths.root)


def test_invalid_place_height_offset_fails(tmp_path: Path) -> None:
    """place_height.json 存在但损坏/格式无效 → 校验失败（退役后目录唯一内容，issue #594）。"""
    paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
    (paths.placement_correction / "place_height.json").write_text(
        '{"schema_version":1,"height_offset_m":"not-a-number"}', encoding="utf-8"
    )

    with pytest.raises(RuntimeConfigError, match="放置高度偏移"):
        _prepare_runtime_config(root=paths.root)


class TestObservationStationsConfig:
    """观测站位配置（issue #550）：新根生成 / 结构校验。"""

    def test_new_root_generates_observation_stations_default(self, tmp_path: Path) -> None:
        paths = _prepare_runtime_config(root=tmp_path / "runtime_config")

        # 新根内容契约（#582 改写为写默认模板）：点位文件即默认模板、运动分配全为默认档位
        assert json.loads(paths.waypoints.read_text(encoding="utf-8")) == DEFAULT_WAYPOINTS
        snapshot = MotionConfigurationRepository(paths.motion_assignments).load()
        assert snapshot.assignments == {action.id: action.default_profile for action in ACTION_CATALOG}
        data = json.loads(paths.observation_stations.read_text(encoding="utf-8"))
        assert data["schema_version"] == 1
        assert data["areas"]["source"] == {"main": "source_area_obs", "sub_stations": []}
        assert data["areas"]["target"] == {"main": "target_area_obs", "sub_stations": []}

    def test_invalid_observation_stations_schema_fails(self, tmp_path: Path) -> None:
        paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
        paths.observation_stations.write_text('{"schema_version": 99}', encoding="utf-8")

        with pytest.raises(RuntimeConfigError, match="观测站位配置"):
            _prepare_runtime_config(root=paths.root)

    def test_invalid_observation_stations_area_fails(self, tmp_path: Path) -> None:
        paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
        paths.observation_stations.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "areas": {"source": {"main": "source_area_obs", "sub_stations": []}},
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(RuntimeConfigError, match="观测站位配置"):
            _prepare_runtime_config(root=paths.root)

    def test_invalid_observation_stations_sub_format_fails(self, tmp_path: Path) -> None:
        paths = _prepare_runtime_config(root=tmp_path / "runtime_config")
        paths.observation_stations.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "areas": {
                        "source": {"main": "source_area_obs", "sub_stations": "bad"},
                        "target": {"main": "target_area_obs", "sub_stations": []},
                    },
                }
            ),
            encoding="utf-8",
        )

        with pytest.raises(RuntimeConfigError, match="观测站位配置"):
            _prepare_runtime_config(root=paths.root)


def test_runtime_config_has_no_domain_imports() -> None:
    """依赖方向守护（规范 §6）：runtime_config 属顶层骨架，禁止 import 领域层（#813）。

    领域配置项经描述符归还 owner 模块、由组合根（cli.runtime_config_items()）装配，
    调度核心只认契约不认领域。AST 扫描生产文件，口径与验收 grep 一致。
    """
    # cwd 相对写法在非仓库根运行时解析到不存在的路径（issue #1111），须以 __file__ 锚定仓库根。
    path = Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "runtime_config.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    forbidden = ("agent", "calibration", "camera", "motion", "robot", "vision", "speech")
    violations = [
        f"{node.lineno}:{node.module}"
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and any(
            node.module == f"embodied_agent.{domain}" or node.module.startswith(f"embodied_agent.{domain}.")
            for domain in forbidden
        )
    ]
    assert not violations, "\n".join(violations)
