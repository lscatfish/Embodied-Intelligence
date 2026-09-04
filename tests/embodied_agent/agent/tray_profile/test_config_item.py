# SPDX-License-Identifier: Apache-2.0
"""tray_profile 配置项与组合根接线测试（issue #1376）。

装配调用统一走 cli.runtime_config_items() 锁生产接线（test_runtime_config
先例）：改接线测试即红，测试不复刻描述符表。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from embodied_agent.agent.tray_profile import TRAY_PROFILE_CONFIG_ITEM, TrayProfileStore
from embodied_agent.cli import runtime_config_items
from embodied_agent.runtime_config import RuntimeConfigError, prepare_runtime_config

from .tray_profile_testkit import make_profile


def _prepare(root: Path | str):
    return prepare_runtime_config(root=root, items=runtime_config_items())


def test_config_item_contract():
    """描述符契约：dir 项、缺失合法（create_default=None=未建档 NOT_READY）。"""
    assert TRAY_PROFILE_CONFIG_ITEM.key == "tray_profile"
    assert TRAY_PROFILE_CONFIG_ITEM.kind == "dir"
    assert TRAY_PROFILE_CONFIG_ITEM.create_default is None


def test_missing_tray_profile_dir_is_legal(tmp_path):
    """目录缺失不报错：未建档合法（create_default=None，不补默认）。"""
    paths = _prepare(tmp_path / "runtime_config")
    assert not (paths.root / "tray_profile").exists()


def test_valid_archive_passes_validate(tmp_path):
    """手动放置合法档案（rev-0001.json）后 prepare 校验通过。"""
    root = tmp_path / "runtime_config"
    paths = _prepare(root)
    TrayProfileStore(paths.root / "tray_profile").save(make_profile(revision=1))
    _prepare(root)  # 不抛即通过


def test_damaged_archive_fails_validate(tmp_path):
    """放置损坏档案（JSON 无效）→ prepare 校验抛 RuntimeConfigError。"""
    root = tmp_path / "runtime_config"
    paths = _prepare(root)
    archive_dir = paths.root / "tray_profile"
    archive_dir.mkdir()
    (archive_dir / "rev-0001.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="JSON 无效"):
        _prepare(root)


def test_tampered_archive_fails_validate(tmp_path):
    """手改槽坐标不改指纹（digest 不符）→ prepare 校验抛错。"""
    root = tmp_path / "runtime_config"
    paths = _prepare(root)
    TrayProfileStore(paths.root / "tray_profile").save(make_profile(revision=1))
    archive = paths.root / "tray_profile" / "rev-0001.json"
    payload = json.loads(archive.read_text(encoding="utf-8"))
    payload["slots"][0]["y_m"] = payload["slots"][0]["y_m"] + 0.01
    archive.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="geometry_digest"):
        _prepare(root)


def test_tray_profile_path_not_dir_fails_validate(tmp_path):
    """配置根下 tray_profile 是文件而不是目录 → 校验抛错。"""
    root = tmp_path / "runtime_config"
    paths = _prepare(root)
    (paths.root / "tray_profile").write_text("not a dir", encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="不是目录"):
        _prepare(root)
