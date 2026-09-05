# SPDX-License-Identifier: Apache-2.0
"""托盘构型档案 store 测试（issue #1376，L1 文件面门面，tmp_path 真实文件系统）。

断言只走公开接口（load/save/latest_revision、profile_to_json/from_json），
不触碰生产对象私有属性；损坏/篡改档案例子以 RuntimeConfigError 显式失败。
"""

from __future__ import annotations

import json
import os
from dataclasses import replace

import pytest

from embodied_agent.agent.tray_profile import (
    TrayProfileStore,
    TraySlotLocal,
    profile_from_json,
    profile_to_json,
)
from embodied_agent.runtime_config import RuntimeConfigError

from .tray_profile_testkit import grid_local_slots, make_profile


def _store(tmp_path) -> TrayProfileStore:
    return TrayProfileStore(tmp_path / "tray_profile")


def test_save_load_roundtrip(tmp_path):
    store = _store(tmp_path)
    profile = make_profile(revision=1, model_id="TEST_TRAY")
    store.save(profile)
    assert store.latest_revision() == 1
    assert store.load() == profile


def test_json_roundtrip_equality():
    """序列化/反序列化往返逐字段相等（digest 一致、槽集合不变）。"""
    profile = make_profile(revision=3)
    assert profile_from_json(profile_to_json(profile)) == profile


def test_load_none_when_missing_or_empty(tmp_path):
    """目录不存在/无档案 → None（构型未就绪 NOT_READY 的唯一来源，不抛错）。"""
    store = _store(tmp_path)
    assert store.latest_revision() == 0
    assert store.load() is None
    (tmp_path / "tray_profile").mkdir()
    assert store.load() is None


def test_save_rejects_revision_not_above_latest(tmp_path):
    """revision 必须严格大于磁盘最新（旧档案不可覆盖）。"""
    store = _store(tmp_path)
    store.save(make_profile(revision=1))
    with pytest.raises(ValueError, match="revision 必须超过"):
        store.save(make_profile(revision=1))
    with pytest.raises(ValueError, match="revision 必须超过"):
        store.save(make_profile(revision=0))
    assert store.latest_revision() == 1


def test_save_rejects_inconsistent_digest(tmp_path):
    """档案自洽校验：槽几何与 geometry_digest 不符拒绝写盘。"""
    store = _store(tmp_path)
    profile = make_profile(revision=1)
    inconsistent = replace(
        profile,
        slots=tuple(
            TraySlotLocal(slot.slot_id, slot.x_m + 0.01, slot.y_m, slot.direction_deg) for slot in profile.slots
        ),
    )
    with pytest.raises(ValueError, match="geometry_digest"):
        store.save(inconsistent)
    assert store.latest_revision() == 0


def test_save_rejects_invalid_fields(tmp_path):
    """写读同单点校验：save 写前即拒收「永远读不回」的档案（空串/非整数 revision）。"""
    store = _store(tmp_path)
    with pytest.raises(RuntimeConfigError, match="model_id 无效"):
        store.save(make_profile(revision=1, model_id=""))
    with pytest.raises(RuntimeConfigError, match="profile_id 无效"):
        store.save(make_profile(revision=1, profile_id=""))
    with pytest.raises(RuntimeConfigError, match="revision 必须为 ≥1 的整数"):
        store.save(make_profile(revision=True))
    with pytest.raises(RuntimeConfigError, match="revision 必须为 ≥1 的整数"):
        store.save(make_profile(revision=1.5))
    assert store.latest_revision() == 0


def test_save_rejects_non_finite_coordinate(tmp_path):
    """NaN 坐标写前拒绝（与读取同一 _finite_number 谓词，不落盘）。"""
    store = _store(tmp_path)
    profile = make_profile(revision=1)
    nan_slots = (
        TraySlotLocal(profile.slots[0].slot_id, float("nan"), profile.slots[0].y_m, profile.slots[0].direction_deg),
        *profile.slots[1:],
    )
    with pytest.raises(RuntimeConfigError, match="有限数字"):
        store.save(replace(profile, slots=nan_slots))
    assert store.latest_revision() == 0


def test_save_rejects_invalid_slot_set(tmp_path):
    """非六槽集合（5 槽、digest 按同集合自洽）读路径终将拒绝 → save 写前同样拒。"""
    store = _store(tmp_path)
    with pytest.raises(RuntimeConfigError, match="恰六条"):
        store.save(make_profile(revision=1, slots=grid_local_slots()[:5]))
    assert store.latest_revision() == 0


def test_save_and_load_reject_same_invalid_profile(tmp_path):
    """写读对称验证：同一非法档案（空 model_id）save 拒，手写盘后 load 同样拒。"""
    store = _store(tmp_path)
    bad = make_profile(revision=1, model_id="")
    with pytest.raises(RuntimeConfigError, match="model_id 无效"):
        store.save(bad)
    workspace = tmp_path / "tray_profile"
    workspace.mkdir()
    (workspace / "rev-0001.json").write_text(profile_to_json(bad), encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="model_id 无效"):
        store.load()


def test_old_revision_kept_after_new_save(tmp_path):
    """旧档案不可变：save 新版本后旧文件仍在且内容逐字节不变（存档日志语义）。"""
    store = _store(tmp_path)
    store.save(make_profile(revision=1, model_id="MODEL-A"))
    first_file = tmp_path / "tray_profile" / "rev-0001.json"
    first_content = first_file.read_text(encoding="utf-8")
    store.save(make_profile(revision=2, model_id="MODEL-B"))
    assert first_file.read_text(encoding="utf-8") == first_content
    assert (tmp_path / "tray_profile" / "rev-0002.json").is_file()
    latest = store.load()
    assert latest is not None
    assert latest.revision == 2
    assert latest.model_id == "MODEL-B"


def test_save_atomic_no_temp_residue_on_failure(tmp_path, monkeypatch):
    """原子写：os.replace 失败时目录无残留临时文件、目标档案未生成。"""

    def _boom(source, target):
        raise OSError("disk full")

    store = _store(tmp_path)
    monkeypatch.setattr(os, "replace", _boom)
    with pytest.raises(OSError, match="disk full"):
        store.save(make_profile(revision=1))
    assert (tmp_path / "tray_profile").is_dir()
    assert list((tmp_path / "tray_profile").iterdir()) == []


def test_load_corrupted_json_raises(tmp_path):
    (tmp_path / "tray_profile").mkdir()
    (tmp_path / "tray_profile" / "rev-0001.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="JSON 无效"):
        _store(tmp_path).load()


def test_load_digest_tamper_raises(tmp_path):
    """手改槽坐标不改指纹 = 完整性自校验失败（防手改档案）。"""
    store = _store(tmp_path)
    store.save(make_profile(revision=1))
    archive = tmp_path / "tray_profile" / "rev-0001.json"
    payload = json.loads(archive.read_text(encoding="utf-8"))
    payload["slots"][0]["x_m"] = payload["slots"][0]["x_m"] + 0.01
    archive.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="geometry_digest"):
        store.load()


def test_load_filename_revision_mismatch_raises(tmp_path):
    """文件名 revision 与档案内 revision 不一致 → 显式报错。"""
    store = _store(tmp_path)
    store.save(make_profile(revision=1))
    (tmp_path / "tray_profile" / "rev-0002.json").write_text(
        profile_to_json(make_profile(revision=1)), encoding="utf-8"
    )
    with pytest.raises(RuntimeConfigError, match="不一致"):
        store.load()


def test_load_invalid_slot_set_raises(tmp_path):
    """slot_id 集合必须恰为六色槽键（非法色/缺色档案读取即抛）。"""
    workspace = tmp_path / "tray_profile"
    workspace.mkdir()
    payload = json.loads(profile_to_json(make_profile(revision=1)))
    payload["slots"][0]["slot_id"] = "T_BLACK"
    (workspace / "rev-0001.json").write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="slot_id 集合"):
        _store(tmp_path).load()
