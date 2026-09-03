# SPDX-License-Identifier: Apache-2.0
"""人工高度档案持久化测试（issue #1340 H1）：模板、校验、revision、原子写、损坏。

断言只走公开接口（ManualHeightProfileStore 的 load/save 与配置项描述符），
不触碰生产对象私有属性。
"""

from __future__ import annotations

import json
import math

import pytest

from embodied_agent.agent.height.profile import (
    BLOCK_HEIGHT_COLORS,
    MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM,
    ManualHeightProfileStore,
    ManualHeightRevisionError,
)
from embodied_agent.runtime_config import RuntimeConfigError


def _store(tmp_path) -> ManualHeightProfileStore:
    return ManualHeightProfileStore(tmp_path / "assembly" / "manual_block_heights.json")


def test_missing_file_creates_all_null_template(tmp_path):
    store = _store(tmp_path)
    profile = store.load()
    assert profile.revision == 1
    assert profile.heights_mm == {}  # 全 null → 只读映射无条目
    data = json.loads((tmp_path / "assembly" / "manual_block_heights.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    # atomic_io.write_json 固定 sort_keys=True 排版，九键集合与色名表一致（顺序不保证）
    assert set(data["heights_mm"].keys()) == set(BLOCK_HEIGHT_COLORS)
    assert all(value is None for value in data["heights_mm"].values())


def test_roundtrip_save_load(tmp_path):
    store = _store(tmp_path)
    store.load()  # 建立模板 revision=1
    saved = store.save(expected_revision=1, heights_mm={"RED": 30.0, "CYAN": 28.0})
    assert saved.revision == 2
    loaded = store.load()
    assert loaded.revision == 2
    assert loaded.heights_mm == {"RED": 30.0, "CYAN": 28.0}
    # 盘上九键全量，未填颜色为 null
    data = json.loads((tmp_path / "assembly" / "manual_block_heights.json").read_text(encoding="utf-8"))
    assert data["heights_mm"]["RED"] == 30.0
    assert data["heights_mm"]["CYAN"] == 28.0
    assert data["heights_mm"]["BROWN"] is None


def test_save_accepts_none_as_unfilled(tmp_path):
    store = _store(tmp_path)
    store.load()
    profile = store.save(expected_revision=1, heights_mm={"RED": 30.0, "ORANGE": None})
    assert profile.heights_mm == {"RED": 30.0}


@pytest.mark.parametrize(
    "bad",
    [
        {"RED": 0},
        {"RED": -5.0},
        {"RED": -0.0},
    ],
)
def test_reject_zero_and_negative(tmp_path, bad):
    store = _store(tmp_path)
    store.load()
    with pytest.raises(ValueError, match="有限正数"):
        store.save(expected_revision=1, heights_mm=bad)


@pytest.mark.parametrize(
    "bad",
    [
        {"RED": float("nan")},
        {"RED": float("inf")},
        {"RED": float("-inf")},
    ],
)
def test_reject_nan_infinity(tmp_path, bad):
    store = _store(tmp_path)
    store.load()
    with pytest.raises(ValueError, match="有限正数"):
        store.save(expected_revision=1, heights_mm=bad)


def test_reject_string_number(tmp_path):
    store = _store(tmp_path)
    store.load()
    with pytest.raises(ValueError, match="有限正数"):
        store.save(expected_revision=1, heights_mm={"RED": "30"})


def test_reject_bool(tmp_path):
    store = _store(tmp_path)
    store.load()
    with pytest.raises(ValueError, match="有限正数"):
        store.save(expected_revision=1, heights_mm={"RED": True})


def test_reject_unknown_color(tmp_path):
    store = _store(tmp_path)
    store.load()
    with pytest.raises(ValueError, match="未知颜色键"):
        store.save(expected_revision=1, heights_mm={"BLACK": 30.0})


def test_revision_conflict(tmp_path):
    store = _store(tmp_path)
    store.load()  # revision=1
    with pytest.raises(ManualHeightRevisionError, match="revision 冲突"):
        store.save(expected_revision=99, heights_mm={"RED": 30.0})
    # 冲突未落盘：磁盘 revision 不变
    assert store.load().revision == 1


def test_corrupted_json_raises(tmp_path):
    path = tmp_path / "manual.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="JSON 无效"):
        ManualHeightProfileStore(path).load()


def test_unsupported_schema_raises(tmp_path):
    path = tmp_path / "manual.json"
    path.write_text('{"schema_version": 99, "revision": 1, "updated_at": "x", "heights_mm": {}}', encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="格式无效"):
        ManualHeightProfileStore(path).load()


def test_unknown_color_in_file_raises(tmp_path):
    path = tmp_path / "manual.json"
    payload = {
        "schema_version": 1,
        "revision": 1,
        "updated_at": "x",
        "heights_mm": {"BLACK": 30.0},
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="未知颜色键"):
        ManualHeightProfileStore(path).load()


def test_config_item_create_default_and_validate(tmp_path):
    path = tmp_path / "manual_block_heights.json"
    MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM.create_default(path)
    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["revision"] == 1
    assert data["heights_mm"]["RED"] is None
    MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM.validate(path)  # 正常模板校验通过


def test_config_item_validate_corrupted_raises(tmp_path):
    path = tmp_path / "manual_block_heights.json"
    path.write_text('{"schema_version": 99, "heights_mm": {}}', encoding="utf-8")
    with pytest.raises(RuntimeConfigError):
        MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM.validate(path)


def test_heights_mapping_readonly(tmp_path):
    store = _store(tmp_path)
    store.load()
    profile = store.save(expected_revision=1, heights_mm={"RED": 30.0})
    with pytest.raises(TypeError):
        profile.heights_mm["RED"] = 31.0
    with pytest.raises(TypeError):
        profile.heights_mm["GREEN"] = 28.0


def test_heights_mapping_is_copy_not_alias(tmp_path):
    store = _store(tmp_path)
    store.load()
    source = {"RED": 30.0}
    profile = store.save(expected_revision=1, heights_mm=source)
    source["RED"] = 99.0  # 外部可变映射不再影响已冻结 profile
    assert profile.heights_mm["RED"] == 30.0
    assert math.isfinite(profile.heights_mm["RED"])
