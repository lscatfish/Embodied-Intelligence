# SPDX-License-Identifier: Apache-2.0
"""渲染档案存储层测试（issue #1410）：ProfileStore 唯一文件 I/O 层。

save/load 往返（camera/tray_print/materials/blocks 各节完整还原，含 focal/exposure/
horizontal_fov_deg/blocks 预留键）；损坏档案（非法 YAML/顶层非映射/未知键/缺必填键/
非有限数值/未知 surface/bool 伪装数值）→ SimulatorError 带路径；save 与 load
同源校验（NaN 拒绝写盘）；命名白名单拒绝路径穿越与非法名；active 指针
读写/清除/缺失/读失败返回 None；load_active 缺失指针自动补 default + 警告、
指向缺失/损坏档案抛错不静默回退；default_profile 与 config/mount 现行默认一致。
断言只走公开接口（save/load_data/list_profiles/delete/read_active/...），
不读 `._` 私有属性。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from simulator.config.mount import (
    DEFAULT_CAMERA_FOV_DEG,
    DEFAULT_EXPOSURE,
    DEFAULT_MATERIALS,
    DEFAULT_TRAY_LINE_WIDTH_M,
)
from simulator.store.profile_store import (
    ACTIVE_FILE,
    DEFAULT_PROFILE_NAME,
    DISTORTION_KEYS,
    PROFILE_DIR_DEFAULT,
    PROFILE_FILE_SUFFIX,
    ProfileData,
    ProfileStore,
    default_profile,
)
from simulator.world.errors import SimulatorError


def _sample_profile() -> ProfileData:
    """一份各节带非默认值的档案（round-trip 用）：畸变非全零、视场角非默认、
    通光量非默认（1.5，#1414）、颗粒非默认（0.02，#1419）、线宽非默认、材质白纸、
    blocks 预留节带一枚高度。"""
    base = default_profile()
    return replace(
        base,
        camera={
            "focal": {},
            "distortion": {"k1": 0.12, "k2": -0.03, "p1": 0.001, "p2": -0.002, "k3": 0.05},
            "exposure": 1.5,
            "grain": 0.02,
            "horizontal_fov_deg": 65.0,
        },
        tray_print={"ring_line_width": 0.00035},
        materials={"table": "white_paper", "tray_board": "tray_default"},
        blocks={"red": {"height": 0.03}},
    )


# ---------- round-trip：完整档案逐字段还原 ----------


def test_save_load_roundtrip_preserves_all_sections(tmp_path) -> None:
    """save → load_data → camera（focal/distortion/exposure）/tray_print/materials/
    blocks 各节逐字段一致；落盘为 <root>/<名>.yaml 单文件。"""
    store = ProfileStore(tmp_path)
    store.save("比赛档", _sample_profile())

    path = tmp_path / f"比赛档{PROFILE_FILE_SUFFIX}"
    assert path.is_file()
    # 落盘 YAML 顶层结构契约（version + 四节）
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert set(raw) >= {"camera", "tray_print", "materials", "blocks"}

    loaded = store.load_data("比赛档")
    assert loaded.camera["focal"] == {}
    assert loaded.camera["exposure"] == pytest.approx(1.5)
    assert loaded.camera["grain"] == pytest.approx(0.02)
    assert loaded.camera["distortion"] == {
        "k1": pytest.approx(0.12),
        "k2": pytest.approx(-0.03),
        "p1": pytest.approx(0.001),
        "p2": pytest.approx(-0.002),
        "k3": pytest.approx(0.05),
    }
    assert loaded.camera["horizontal_fov_deg"] == pytest.approx(65.0)
    assert loaded.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(loaded.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(loaded.blocks["red"]) == {"height": 0.03}


def test_save_uses_default_default_profile_when_not_specified(tmp_path) -> None:
    """直接存 default_profile() → 载入回来与默认一致（畸变全零/线宽默认/材质两节/空 blocks）。"""
    store = ProfileStore(tmp_path)
    store.save("默认档", default_profile())
    assert store.load_data("默认档") == default_profile()


# ---------- 保存同源校验：能保存就能载入 ----------


def test_save_rejects_non_finite_number(tmp_path) -> None:
    """save 与 load 同源校验：非有限数值（NaN）档案不落盘（写下去就读不回来）。"""
    store = ProfileStore(tmp_path)
    base = default_profile()
    bad = replace(
        base,
        camera={
            "focal": {},
            "distortion": {"k1": float("nan"), "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0},
            "exposure": 1.0,
            "grain": 0.012,
            "horizontal_fov_deg": 60.0,
        },
    )
    with pytest.raises(SimulatorError, match="必须是有限数值"):
        store.save("坏档", bad)
    assert "坏档" not in store.list_profiles()


def test_save_rejects_unknown_surface(tmp_path) -> None:
    """save 同源校验：未知 surface（不在 MATERIAL_SURFACES 白名单）拒绝写盘。"""
    store = ProfileStore(tmp_path)
    bad = replace(default_profile(), materials={"slot": "reflective"})
    with pytest.raises(SimulatorError, match="未知键"):
        store.save("坏档", bad)


def test_save_rejects_malformed_profile_data(tmp_path) -> None:
    """ST-3：畸形 ProfileData（任意构造的公开 DTO 缺必填键/错型）→ SimulatorError，
    不泄漏裸 KeyError/TypeError（save 前 `_validate_data` 把关）。"""
    store = ProfileStore(tmp_path)
    with pytest.raises(SimulatorError, match="camera.focal"):
        store.save("坏档", replace(default_profile(), camera={}))
    with pytest.raises(SimulatorError, match="缺少 `k3`"):
        store.save(
            "坏档",
            replace(
                default_profile(),
                camera={"focal": {}, "distortion": {"k1": 0.0, "k2": 0.0, "p1": 0.0, "p2": 0.0}, "exposure": 1.0},
            ),
        )
    with pytest.raises(SimulatorError, match="ring_line_width"):
        store.save("坏档", replace(default_profile(), tray_print={}))
    with pytest.raises(SimulatorError, match="blocks.red"):
        store.save("坏档", replace(default_profile(), blocks={"red": 0.03}))
    assert store.list_profiles() == []


@pytest.mark.parametrize("width", [0.00005, 0.0009])
def test_tray_line_width_out_of_range_rejected(tmp_path, width) -> None:
    """ST-4/ST-7：ring_line_width 越界（0.1~0.6mm 外）save/load 同源拒绝——范围
    校验复用 config/mount.validate_tray_line_width 单一实现，超范围档案不落盘
    （「能保存就能载入」，不落到 RenderState 才补刀）。"""
    store = ProfileStore(tmp_path)
    with pytest.raises(SimulatorError, match="超出可调范围"):
        store.save("坏档", replace(default_profile(), tray_print={"ring_line_width": width}))
    assert "坏档" not in store.list_profiles()
    # load 同源：直接篡改文件同样拒绝
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["tray_print"]["ring_line_width"] = width
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="超出可调范围"):
        store.load_data("A")


# ---------- 损坏档案：载入报错带路径 ----------


def test_load_data_missing_file_reports_path(tmp_path) -> None:
    store = ProfileStore(tmp_path)
    with pytest.raises(SimulatorError, match="档案不存在") as exc:
        store.load_data("nope")
    assert str(tmp_path / f"nope{PROFILE_FILE_SUFFIX}") in str(exc.value)


def test_load_data_truncated_yaml_reports_path(tmp_path) -> None:
    """截断的 YAML（非法语法）→ SimulatorError 带文件路径。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    path.write_text("version: 1\ncamera: {focal:", encoding="utf-8")
    with pytest.raises(SimulatorError, match="YAML 解析失败") as exc:
        store.load_data("A")
    assert str(path) in str(exc.value)


def test_load_data_top_level_not_mapping_reports_path(tmp_path) -> None:
    """顶层是列表（YAML 合法但非映射）→ SimulatorError 带文件路径。"""
    store = ProfileStore(tmp_path)
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    path.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="顶层必须是键值映射") as exc:
        store.load_data("A")
    assert str(path) in str(exc.value)


def test_load_data_unknown_top_level_key_rejected(tmp_path) -> None:
    """未知顶层键 → SimulatorError 带文件路径。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    path.write_text(path.read_text(encoding="utf-8") + "bogus: 1\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="未知键"):
        store.load_data("A")


def test_load_data_missing_required_key_rejected(tmp_path) -> None:
    """YAML 合法但缺顶层必填键（materials）→ SimulatorError 带路径（非 KeyError）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    del data["materials"]
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="缺少 `materials`") as exc:
        store.load_data("A")
    assert str(path) in str(exc.value)


def test_load_data_missing_distortion_key_rejected(tmp_path) -> None:
    """camera.distortion 缺 k3 键 → SimulatorError（schema 完整性前移，缺键即损坏）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    del data["camera"]["distortion"]["k3"]
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="缺少 `k3`"):
        store.load_data("A")


def test_load_data_focal_with_keys_rejected(tmp_path) -> None:
    """reserved 节 focal 出现未知键（#1413 前无合法键）→ SimulatorError。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["camera"]["focal"] = {"f_mm": 12.0}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="未知键"):
        store.load_data("A")


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_load_data_non_finite_number_rejected(tmp_path, value) -> None:
    """非有限数值（YAML `.nan`/`.inf`）→ SimulatorError 带文件路径（#1103 同族）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["camera"]["distortion"]["k1"] = value
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="必须是有限数值") as exc:
        store.load_data("A")
    assert str(path) in str(exc.value)


def test_load_data_bool_as_number_rejected(tmp_path) -> None:
    """bool 不是数（YAML `ring_line_width: true`）→ SimulatorError（显式拒绝）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["tray_print"]["ring_line_width"] = True
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="必须是数值"):
        store.load_data("A")


def test_load_data_unknown_surface_rejected(tmp_path) -> None:
    """materials 节未知表面（不在 MATERIAL_SURFACES 白名单）→ SimulatorError。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["materials"] = {"slot": "reflective"}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="未知键"):
        store.load_data("A")


def test_load_data_non_string_material_name_rejected(tmp_path) -> None:
    """materials 值非字符串 → SimulatorError。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["materials"]["table"] = 5
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="非空字符串"):
        store.load_data("A")


def test_load_data_blocks_unknown_key_rejected(tmp_path) -> None:
    """blocks 条目出现未知键（仅 height 合法）→ SimulatorError。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["blocks"] = {"red": {"width": 0.03}}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="未知键"):
        store.load_data("A")


def test_load_data_unreadable_yaml_raises_simulator_error(tmp_path, monkeypatch) -> None:
    """档案存在但读不出（锁定/ACL）→ SimulatorError 带路径，OSError 不外泄（#1102 同族）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())

    def _blocked(self: Path, *args, **kwargs) -> str:  # noqa: ANN002, ANN003
        raise PermissionError("模拟文件被占用")

    monkeypatch.setattr(Path, "read_text", _blocked)
    with pytest.raises(SimulatorError, match="档案读取失败"):
        store.load_data("A")


def test_list_profiles_unreadable_root_raises_simulator_error(tmp_path, monkeypatch) -> None:
    """ST-5：root 存在但 OS 层读失败（权限/ACL/独占）→ SimulatorError 带路径，
    OSError 不外泄（docstring 收敛承诺；唯一漏网点已收口）。"""
    store = ProfileStore(tmp_path)
    (tmp_path / "A.yaml").write_text("", encoding="utf-8")

    def _blocked(self: Path, *args, **kwargs):  # noqa: ANN002, ANN003
        raise PermissionError("模拟目录不可读")

    monkeypatch.setattr(Path, "iterdir", _blocked)
    with pytest.raises(SimulatorError, match="档案目录读取失败"):
        store.list_profiles()


# ---------- 命名过滤 ----------


@pytest.mark.parametrize("bad", ["a/b", "..\\x", "", "a" * 33, "a b"])
def test_invalid_name_rejected(tmp_path, bad) -> None:
    """路径分隔符 / 反斜杠 / 空串 / 超长 / 空格 → SimulatorError（save/load/delete 一致）。"""
    store = ProfileStore(tmp_path)
    with pytest.raises(SimulatorError, match="档案名"):
        store.save(bad, default_profile())
    with pytest.raises(SimulatorError, match="档案名"):
        store.load_data(bad)
    with pytest.raises(SimulatorError, match="档案名"):
        store.delete(bad)
    with pytest.raises(SimulatorError, match="档案名"):
        store.write_active(bad)


def test_name_whitelist_allows_chinese_ascii_dash_underscore(tmp_path) -> None:
    """白名单内名（中文/英文/数字/`-`/`_`）全部可用。"""
    store = ProfileStore(tmp_path)
    for name in ("比赛档", "profile-1", "alpha_2", "A1"):
        store.save(name, default_profile())
    assert store.list_profiles() == ["A1", "alpha_2", "profile-1", "比赛档"]


# ---------- 列表与删除 ----------


def test_list_profiles_empty_and_ignores_residual_files(tmp_path) -> None:
    """root 不存在 → []；残渣文件（非 .yaml/active.txt）不列出、不炸。"""
    store = ProfileStore(tmp_path / "no_such_dir")
    assert store.list_profiles() == []
    store = ProfileStore(tmp_path)
    (tmp_path / "junk.txt").write_text("x", encoding="utf-8")
    (tmp_path / ACTIVE_FILE).write_text("A", encoding="utf-8")
    assert store.list_profiles() == []
    store.save("A", default_profile())
    assert store.list_profiles() == ["A"]


def test_delete_clears_active_pointer(tmp_path) -> None:
    """删除激活指针指向的档案 → 指针一并清除；未指向的删除不影响指针。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    store.save("B", default_profile())
    store.write_active("A")
    store.delete("A")
    assert store.read_active() is None
    assert store.list_profiles() == ["B"]
    store.write_active("B")
    store.delete("B")
    assert store.read_active() is None


def test_delete_nonexistent_raises(tmp_path) -> None:
    store = ProfileStore(tmp_path)
    with pytest.raises(SimulatorError, match="不存在"):
        store.delete("nope")


# ---------- active 指针 ----------


def test_active_pointer_write_read_clear(tmp_path) -> None:
    """指针整写整读；重复写覆盖；清除后返回 None。"""
    store = ProfileStore(tmp_path)
    assert store.read_active() is None
    store.write_active("档A")
    assert store.read_active() == "档A"
    store.write_active("档B")
    assert store.read_active() == "档B"
    store.clear_active()
    assert store.read_active() is None
    assert not (tmp_path / ACTIVE_FILE).exists()


def test_read_active_missing_root_or_empty_returns_none(tmp_path) -> None:
    """root 不存在/指针为空串/纯空白 → None（视为无指针）。"""
    store = ProfileStore(tmp_path / "no_such_dir")
    assert store.read_active() is None
    (tmp_path / "sim_profiles").mkdir()
    empty = ProfileStore(tmp_path / "sim_profiles")
    for content in ("", "   \n"):
        (tmp_path / "sim_profiles" / ACTIVE_FILE).write_text(content, encoding="utf-8")
        assert empty.read_active() is None


def test_read_active_unreadable_returns_none(tmp_path, monkeypatch) -> None:
    """active.txt 存在但读不出（权限/占用）→ None（视为失效指针 → 补默认档案）。"""
    store = ProfileStore(tmp_path)
    store.write_active("A")
    assert store.read_active() == "A"

    def _blocked(self: Path, *args, **kwargs) -> str:  # noqa: ANN002, ANN003
        raise PermissionError("模拟文件被占用")

    monkeypatch.setattr(Path, "read_text", _blocked)
    assert store.read_active() is None


# ---------- 缺失自动补默认（load_active） ----------


def test_load_active_missing_pointer_creates_default_and_warns(tmp_path, caplog) -> None:
    """active.txt 缺失 → 自动创建 default 档案写盘 + 激活指针 + 警告（且后续可再读）。"""
    store = ProfileStore(tmp_path)
    with caplog.at_level(logging.WARNING, logger="simulator.store.profile_store"):
        profile = store.load_active()
    assert profile == default_profile()
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert (tmp_path / f"{DEFAULT_PROFILE_NAME}{PROFILE_FILE_SUFFIX}").is_file()
    assert "已创建默认档案" in caplog.text
    # 再调用不重复警告（指针已写入）
    caplog.clear()
    assert store.load_active() == default_profile()
    assert "默认档案" not in caplog.text


def test_load_active_missing_pointer_keeps_existing_default(tmp_path, caplog) -> None:
    """SP-1：指针缺失但 default 档案已存在（用户定制）→ 不覆盖档案（字节不变），
    仅补写指针并返回既有档案（对齐 runtime_config「缺失补默认、存在即跳过」）。"""
    store = ProfileStore(tmp_path)
    custom = replace(default_profile(), tray_print={"ring_line_width": 0.0003})
    store.save(DEFAULT_PROFILE_NAME, custom)
    path = tmp_path / f"{DEFAULT_PROFILE_NAME}{PROFILE_FILE_SUFFIX}"
    before = path.read_text(encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="simulator.store.profile_store"):
        profile = store.load_active()
    assert path.read_text(encoding="utf-8") == before  # 定制档案未被重置为内置默认
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.0003)
    assert "默认档案" in caplog.text


def test_load_active_corrupt_profile_raises_not_fallback(tmp_path) -> None:
    """指针指向损坏档案 → SimulatorError 原样抛出（不静默回退、不创建 default）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    store.write_active("A")
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    path.write_text("version: 1\ncamera: {focal:", encoding="utf-8")
    with pytest.raises(SimulatorError, match="YAML 解析失败") as exc:
        store.load_active()
    assert str(path) in str(exc.value)
    assert not (tmp_path / f"{DEFAULT_PROFILE_NAME}{PROFILE_FILE_SUFFIX}").exists()


def test_load_active_missing_target_profile_raises(tmp_path) -> None:
    """指针指向不存在的档案 → SimulatorError（缺失不补默认，属损坏族）。"""
    store = ProfileStore(tmp_path)
    store.write_active("nope")
    with pytest.raises(SimulatorError, match="档案不存在"):
        store.load_active()


# ---------- default_profile 与现行默认一致 ----------


def test_default_profile_matches_current_defaults() -> None:
    """默认档案 = 现行默认汇聚：畸变全零、线宽 0.2mm（config/mount.py
    DEFAULT_TRAY_LINE_WIDTH_M 单源）、相机视场角实机实测 47.896°（#1904，config/mount.py
    DEFAULT_CAMERA_FOV_DEG 单源）、材质默认两节（config/mount.py
    DEFAULT_MATERIALS 单源）、blocks 空。"""
    profile = default_profile()
    assert profile.camera["distortion"] == {"k1": 0.0, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}
    assert profile.camera["focal"] == {}
    assert profile.camera["exposure"] == pytest.approx(DEFAULT_EXPOSURE)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(47.895948124067424)  # 实机实测值锚（#1904）
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(DEFAULT_CAMERA_FOV_DEG)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.0002)
    assert profile.tray_print["ring_line_width"] == pytest.approx(DEFAULT_TRAY_LINE_WIDTH_M)
    assert dict(profile.materials) == dict(DEFAULT_MATERIALS)
    assert dict(profile.materials) == {"table": "painted_steel", "tray_board": "tray_default"}
    assert profile.blocks == {}


# ---------- 相机视场角（#1413：camera 节新键，缺键兼容旧档案） ----------


def test_load_data_missing_fov_key_uses_default(tmp_path) -> None:
    """#1413 缺键兼容（设计选择）：camera 节无 horizontal_fov_deg 键的旧档案
    （#1413 之前生成）按默认值加载——拒绝会让全部既有档案报废、启动失败，
    违背「默认行为不变」红线；新写回的档案必含该键（save 侧 DTO 必填）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    del data["camera"]["horizontal_fov_deg"]
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    profile = store.load_data("A")
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(DEFAULT_CAMERA_FOV_DEG)
    # 旧档案经 merge（读-改-写）后键落盘（指针指向 A 才合并到 A）
    store.write_active("A")
    store.merge_into_active(horizontal_fov_deg=55.0)
    reopened = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert reopened["camera"]["horizontal_fov_deg"] == pytest.approx(55.0)


@pytest.mark.parametrize("fov", [39.9, 80.1])
def test_camera_fov_out_of_range_rejected(tmp_path, fov) -> None:
    """#1413：horizontal_fov_deg 越界（40~80° 外）save/load 同源拒绝——范围校验
    复用 config/mount.validate_camera_fov 单一实现，超范围档案不落盘（「能保存
    就能载入」，不落到 RenderState 才补刀）。"""
    store = ProfileStore(tmp_path)
    bad_camera = dict(default_profile().camera)
    bad_camera["horizontal_fov_deg"] = fov
    with pytest.raises(SimulatorError, match="超出可调范围"):
        store.save("坏档", replace(default_profile(), camera=bad_camera))
    assert "坏档" not in store.list_profiles()
    # load 同源：直接篡改文件同样拒绝
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["camera"]["horizontal_fov_deg"] = fov
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="超出可调范围"):
        store.load_data("A")


def test_merge_into_active_sets_fov_preserving_other_sections(tmp_path) -> None:
    """#1413：merge_into_active(horizontal_fov_deg=...) 只覆盖 fov 键——畸变/
    线宽/材质/预留节原值保留（单源读-改-写不造第二份）。"""
    store = ProfileStore(tmp_path)
    store.save(DEFAULT_PROFILE_NAME, _sample_profile())  # 各节带非默认值（fov=65）
    store.write_active(DEFAULT_PROFILE_NAME)
    store.merge_into_active(horizontal_fov_deg=72.0)
    profile = store.load_active()
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(72.0)
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.12)
    assert profile.camera["focal"] == {} and profile.camera["exposure"] == pytest.approx(1.5)
    assert profile.camera["grain"] == pytest.approx(0.02)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}
    # 反向：只合并畸变 → fov 保持 72
    store.merge_into_active(distortion=(0.1, 0.0, 0.0, 0.0, 0.0))
    assert store.load_active().camera["horizontal_fov_deg"] == pytest.approx(72.0)


# ---------- 通光量（#1414：camera 节数值键，空映射占位/缺键兼容旧档案） ----------


def test_load_data_legacy_exposure_empty_mapping_defaults_to_1(tmp_path) -> None:
    """#1414 旧占位兼容：camera.exposure = {}（#1414 之前生成的档案，预留节占位）
    按默认 1.0 加载不判损坏（与 #1413 fov 缺键同一红线：拒绝会让全部既有档案
    启动失败）；新写回的档案必含数值键（save 侧 DTO 必填）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["camera"]["exposure"] == 1.0  # 新档落盘即为数值
    data["camera"]["exposure"] = {}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    profile = store.load_data("A")
    assert profile.camera["exposure"] == pytest.approx(1.0)


def test_load_data_missing_exposure_key_defaults_to_1(tmp_path) -> None:
    """#1414 缺键兼容：camera 节无 exposure 键 → 按默认 1.0 加载。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    del data["camera"]["exposure"]
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    profile = store.load_data("A")
    assert profile.camera["exposure"] == pytest.approx(1.0)


@pytest.mark.parametrize("exposure", [0.24, 4.1])
def test_exposure_out_of_range_rejected(tmp_path, exposure) -> None:
    """#1414：exposure 越界（0.25~4.0 外）save/load 同源拒绝——范围校验复用
    config/mount.validate_exposure 单一实现，超范围档案不落盘。"""
    store = ProfileStore(tmp_path)
    bad_camera = dict(default_profile().camera)
    bad_camera["exposure"] = exposure
    with pytest.raises(SimulatorError, match="超出可调范围"):
        store.save("坏档", replace(default_profile(), camera=bad_camera))
    assert "坏档" not in store.list_profiles()
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["camera"]["exposure"] = exposure
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="超出可调范围"):
        store.load_data("A")


def test_save_rejects_missing_exposure_key(tmp_path) -> None:
    """#1414 save 侧 DTO 必含 exposure 数值键（缺键拒绝——与 fov 同口径）。"""
    store = ProfileStore(tmp_path)
    bad_camera = dict(default_profile().camera)
    del bad_camera["exposure"]
    with pytest.raises(SimulatorError, match="缺少 `exposure`"):
        store.save("坏档", replace(default_profile(), camera=bad_camera))
    # 旧空映射占位 DTO 同样拒绝（save 侧只能写数值）
    bad_camera = dict(default_profile().camera)
    bad_camera["exposure"] = {}
    with pytest.raises(SimulatorError, match="exposure 必须是数值"):
        store.save("坏档2", replace(default_profile(), camera=bad_camera))


def test_merge_into_active_sets_exposure_preserving_other_sections(tmp_path) -> None:
    """#1414：merge_into_active(exposure=...) 只覆盖 exposure 键——畸变/fov/线宽/
    材质/预留节原值保留（单源读-改-写不造第二份）。"""
    store = ProfileStore(tmp_path)
    store.save(DEFAULT_PROFILE_NAME, _sample_profile())  # 各节带非默认值（exposure=1.5）
    store.write_active(DEFAULT_PROFILE_NAME)
    store.merge_into_active(exposure=2.5)
    profile = store.load_active()
    assert profile.camera["exposure"] == pytest.approx(2.5)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(65.0)
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.12)
    assert profile.camera["grain"] == pytest.approx(0.02)
    assert profile.camera["focal"] == {}
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}
    # 反向：只合并畸变 → exposure 保持 2.5
    store.merge_into_active(distortion=(0.1, 0.0, 0.0, 0.0, 0.0))
    assert store.load_active().camera["exposure"] == pytest.approx(2.5)


# ---------- 出图颗粒（#1419：camera 节数值键，缺键兼容旧档案） ----------


def test_load_data_missing_grain_key_defaults_to_measured(tmp_path) -> None:
    """#1419 缺键兼容：camera 节无 grain 键（#1419 之前生成的档案）→ 按默认
    0.012（真机实测对齐值）加载不判损坏（与 #1413 fov / #1414 exposure 缺键
    兼容同一红线：拒绝会让全部既有档案启动失败）；新写回的档案必含数值键
    （save 侧 DTO 必填）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["camera"]["grain"] == pytest.approx(0.012)  # 新档落盘即为数值
    del data["camera"]["grain"]
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    profile = store.load_data("A")
    assert profile.camera["grain"] == pytest.approx(0.012)


@pytest.mark.parametrize("grain", [-0.001, 0.051])
def test_grain_out_of_range_rejected(tmp_path, grain) -> None:
    """#1419：grain 越界（0.0~0.05 外）save/load 同源拒绝——范围校验复用
    config/mount.validate_grain 单一实现，超范围档案不落盘。"""
    store = ProfileStore(tmp_path)
    bad_camera = dict(default_profile().camera)
    bad_camera["grain"] = grain
    with pytest.raises(SimulatorError, match="超出可调范围"):
        store.save("坏档", replace(default_profile(), camera=bad_camera))
    assert "坏档" not in store.list_profiles()
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["camera"]["grain"] = grain
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="超出可调范围"):
        store.load_data("A")


def test_save_rejects_missing_grain_key(tmp_path) -> None:
    """#1419 save 侧 DTO 必含 grain 数值键（缺键拒绝——与 fov/exposure 同口径）。"""
    store = ProfileStore(tmp_path)
    bad_camera = dict(default_profile().camera)
    del bad_camera["grain"]
    with pytest.raises(SimulatorError, match="缺少 `grain`"):
        store.save("坏档", replace(default_profile(), camera=bad_camera))


def test_merge_into_active_sets_grain_preserving_other_sections(tmp_path) -> None:
    """#1419：merge_into_active(grain=...) 只覆盖 grain 键——畸变/fov/通光量/
    线宽/材质/预留节原值保留（单源读-改-写不造第二份）。"""
    store = ProfileStore(tmp_path)
    store.save(DEFAULT_PROFILE_NAME, _sample_profile())  # 各节带非默认值（grain=0.02）
    store.write_active(DEFAULT_PROFILE_NAME)
    store.merge_into_active(grain=0.005)
    profile = store.load_active()
    assert profile.camera["grain"] == pytest.approx(0.005)
    assert profile.camera["exposure"] == pytest.approx(1.5)
    assert profile.camera["horizontal_fov_deg"] == pytest.approx(65.0)
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.12)
    assert profile.camera["focal"] == {}
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}
    # 反向：只合并畸变 → grain 保持 0.005
    store.merge_into_active(distortion=(0.1, 0.0, 0.0, 0.0, 0.0))
    assert store.load_active().camera["grain"] == pytest.approx(0.005)


# ---------- 键序契约（ST-2）：DISTORTION_KEYS 与畸变写回链一致 ----------


def test_distortion_keys_contract_matches_merge_write_order(tmp_path) -> None:
    """ST-2 键序契约锁定（#1412 评审遗留 S-4 单源化）：DISTORTION_KEYS 就是
    config.mount.CAMERA_LENS_KEYS 同一对象（仓库内畸变五键序唯一定义——档案 schema
    白名单/merge_into_active 落位/runner 装配共用），并与 merge_into_active 写回
    档案的键序一致（同一 OpenCV 惯例 k1,k2,p1,p2,k3——runner 按本键序组五元组喂
    RenderState 才不会畸变错位）。注：save_camera_distortion（yaml 写回链）已于
    #1412 删除——写回目标整体迁移至激活档案，契约直接锁档案落盘键序。"""
    from simulator.config.mount import CAMERA_LENS_KEYS

    assert DISTORTION_KEYS is CAMERA_LENS_KEYS  # 单源化：同一对象，无第二份定义
    assert tuple(DISTORTION_KEYS) == ("k1", "k2", "p1", "p2", "k3")
    store = ProfileStore(tmp_path)
    store.merge_into_active(distortion=(0.1, 0.2, 0.3, 0.4, 0.5))
    raw = yaml.safe_load((tmp_path / f"{DEFAULT_PROFILE_NAME}{PROFILE_FILE_SUFFIX}").read_text(encoding="utf-8"))
    assert list(raw["camera"]["distortion"]) == list(DISTORTION_KEYS)


# ---------- merge_into_active（单源读-改-写，#1412 评审 P1-1 收敛） ----------


def test_merge_into_active_overrides_only_given_section(tmp_path) -> None:
    """只覆盖给定节：畸变合并 → focal/exposure/线宽/材质/blocks 原值保留；
    线宽合并 → 畸变原值保留（不出现半新半旧之外的节被覆写）。"""
    store = ProfileStore(tmp_path)
    store.save(DEFAULT_PROFILE_NAME, _sample_profile())  # 各节带非默认值
    store.write_active(DEFAULT_PROFILE_NAME)
    store.merge_into_active(distortion=(-0.2, 0.05, 0.001, -0.002, 0.01))
    profile = store.load_active()
    assert profile.camera["distortion"] == {
        "k1": pytest.approx(-0.2),
        "k2": pytest.approx(0.05),
        "p1": pytest.approx(0.001),
        "p2": pytest.approx(-0.002),
        "k3": pytest.approx(0.01),
    }
    assert profile.camera["focal"] == {} and profile.camera["exposure"] == pytest.approx(1.5)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert dict(profile.blocks["red"]) == {"height": 0.03}
    # 反向：线宽合并只动线宽节
    store.merge_into_active(ring_line_width=0.0004)
    profile = store.load_active()
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.0004)
    assert profile.camera["distortion"]["k1"] == pytest.approx(-0.2)


def test_merge_into_active_without_pointer_creates_default(tmp_path) -> None:
    """档案根无指针无档案：merge 自动补 default 档案 + 激活指针（与启动装配
    load_active 同口径），值正确落位。"""
    store = ProfileStore(tmp_path)
    store.merge_into_active(distortion=(0.1, 0.0, 0.0, 0.0, 0.0), ring_line_width=0.0003)
    assert store.read_active() == DEFAULT_PROFILE_NAME
    profile = store.load_active()
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.1)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.0003)


def test_merge_into_active_writes_named_active_profile(tmp_path) -> None:
    """激活指针指向具名档案 → 合并写入该档案（default 档案不受影响）。"""
    store = ProfileStore(tmp_path)
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.save("档A", default_profile())
    store.write_active("档A")
    store.merge_into_active(ring_line_width=0.0004)
    assert store.load_data("档A").tray_print["ring_line_width"] == pytest.approx(0.0004)
    assert store.load_data(DEFAULT_PROFILE_NAME).tray_print["ring_line_width"] == pytest.approx(
        DEFAULT_TRAY_LINE_WIDTH_M
    )


# ---------- 逐块高度（#1422：blocks 节 {color: {height}} schema 与 merge） ----------


def test_merge_into_active_sets_block_heights_preserving_other_sections(tmp_path) -> None:
    """#1422：merge_into_active(block_heights=...) 只覆盖给定颜色的 height 键——
    其余颜色、畸变/fov/exposure/线宽/材质原值保留；未覆盖颜色条目也原样保留
    （单源读-改-写不造第二份）。"""
    store = ProfileStore(tmp_path)
    store.save(
        DEFAULT_PROFILE_NAME,
        replace(
            default_profile(),
            camera={
                "focal": {},
                "distortion": {"k1": 0.12, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0},
                "exposure": 1.5,
                "grain": 0.02,
                "horizontal_fov_deg": 55.0,
            },
            tray_print={"ring_line_width": 0.00035},
            materials={"table": "white_paper", "tray_board": "tray_default"},
            blocks={"red": {"height": 0.03}, "cyan": {"height": 0.024}},
        ),
    )
    store.write_active(DEFAULT_PROFILE_NAME)
    store.merge_into_active(block_heights={"red": 0.045, "blue": 0.03})
    profile = store.load_active()
    assert dict(profile.blocks["red"]) == {"height": 0.045}  # 覆盖
    assert dict(profile.blocks["blue"]) == {"height": 0.03}  # 新增
    assert dict(profile.blocks["cyan"]) == {"height": 0.024}  # 未覆盖保留
    assert profile.camera["distortion"]["k1"] == pytest.approx(0.12)
    assert profile.camera["exposure"] == pytest.approx(1.5)
    assert profile.camera["grain"] == pytest.approx(0.02)
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    # 反向收敛：只合并 fov → blocks 保持
    store.merge_into_active(horizontal_fov_deg=60.0)
    assert dict(store.load_active().blocks["red"]) == {"height": 0.045}


@pytest.mark.parametrize("height", [0.005, 0.065])
def test_block_height_out_of_range_rejected(tmp_path, height) -> None:
    """#1422：blocks 节 height 越界（10~60mm 外）save/load 同源拒绝——范围校验复用
    world/entities.validate_block_height 单一实现，超范围档案不落盘。"""
    store = ProfileStore(tmp_path)
    with pytest.raises(SimulatorError, match="10~60mm"):
        store.save("坏档", replace(default_profile(), blocks={"red": {"height": height}}))
    assert "坏档" not in store.list_profiles()
    # load 同源：直接篡改文件同样拒绝
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["blocks"] = {"red": {"height": height}}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="10~60mm"):
        store.load_data("A")


def test_block_height_invalid_color_rejected(tmp_path) -> None:
    """#1422：blocks 节颜色名必须是九色 BlockColor 值——未知颜色 save/load 同源拒绝。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["blocks"] = {"black": {"height": 0.03}}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="颜色名非法"):
        store.load_data("A")
    with pytest.raises(SimulatorError, match="颜色名非法"):
        store.save("坏档", replace(default_profile(), blocks={"black": {"height": 0.03}}))


def test_block_height_bool_rejected(tmp_path) -> None:
    """#1422：bool 不是数（height: true）save/load 同源拒绝（store 共享 num/is_number
    与 validate_block_height 双重防线，错误消息统一「必须是数值」族）。"""
    store = ProfileStore(tmp_path)
    with pytest.raises(SimulatorError, match="必须是数值"):
        store.save("坏档", replace(default_profile(), blocks={"red": {"height": True}}))
    assert "坏档" not in store.list_profiles()
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["blocks"] = {"red": {"height": True}}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="必须是数值"):
        store.load_data("A")


def test_load_data_missing_blocks_key_defaults_to_empty(tmp_path) -> None:
    """#1422 缺键兼容（裁决）：档案缺 `blocks` 键按空映射加载不判损坏——与 camera
    节 fov/exposure 缺键兼容同一口径（#1409/#1422 之间生成的档案若未含该键也
    可载入，视为未覆盖任何颜色）；新写回的档案必含该键（save 侧 DTO 必填）。"""
    store = ProfileStore(tmp_path)
    store.save("A", default_profile())
    path = tmp_path / f"A{PROFILE_FILE_SUFFIX}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    del data["blocks"]
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    profile = store.load_data("A")
    assert profile.blocks == {}
    assert profile.camera["exposure"] == pytest.approx(1.0)  # 其余节不受影响


# ---------- 模块级便捷入口与默认根 ----------


def test_module_level_functions_delegate(tmp_path) -> None:
    """模块级入口（load_profile/save_profile/list_profiles/delete_profile/read_active/
    write_active/clear_active/load_active）与 ProfileStore 同行为（薄委托单实现）。"""
    from simulator.store import profile_store as mod

    mod.save_profile("档A", _sample_profile(), tmp_path)
    loaded = mod.load_profile("档A", tmp_path)
    assert loaded.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert mod.list_profiles(tmp_path) == ["档A"]
    mod.write_active("档A", tmp_path)
    assert mod.read_active(tmp_path) == "档A"
    assert mod.load_active(tmp_path).materials == loaded.materials
    mod.delete_profile("档A", tmp_path)
    assert mod.list_profiles(tmp_path) == []
    mod.clear_active(tmp_path)
    assert mod.read_active(tmp_path) is None


def test_profile_dir_default_anchored_to_repo_root() -> None:
    """PROFILE_DIR_DEFAULT 锚定仓库根 data/sim_profiles（不随 cwd 漂移）。"""
    assert PROFILE_DIR_DEFAULT == Path(__file__).resolve().parents[2] / "data" / "sim_profiles"
