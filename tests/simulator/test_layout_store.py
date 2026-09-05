# SPDX-License-Identifier: Apache-2.0
"""仿真布局存档服务对象测试（issue #507）：多份命名布局存档的序列化层。

LayoutStore（唯一文件 I/O 层）在 tmp_path 注入 root 下：save → 全新世界 apply →
逐字段一致（工作台/托盘/卡片位姿、方块基系 3D 位姿含翻倒四元数、图片字节无损
round-trip、last 指针）；同名覆盖；命名过滤；持有中保存拒绝；损坏存档（截断 YAML/
缺图片文件/未知键/颜色非法/bool 数值）→ 载入报错带路径、列表容错；删除清 last 指针。
SimWorld.apply_layout 的持有拒绝（世界层）一并覆盖。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from sim_world_testkit import _tip_block_side

from robot_protocol.pose import rotate_vector
from simulator.store.layout_store import LAST_FILE, LayoutStore
from simulator.world.entities import BlockColor, BlockState
from simulator.world.errors import SimulatorError
from simulator.world.layout import default_world

# 假 PNG 图片字节（魔数 + 载荷）：save 应原样落盘、load 原样读回（无损 round-trip）
_FAKE_PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(32))


# ---------- round-trip：完整布局逐字段还原 ----------


def test_save_apply_roundtrip_preserves_full_layout(tmp_path) -> None:
    """save → 全新世界 apply → 工作台/托盘/卡片/方块 3D（含翻倒四元数）/图片字节/last 指针全还原。

    侧躺方块 + 落槽方块 + 有图卡片 + 挪位工作台/托盘/卡片——静止世界快照完整往返，
    翻倒姿态不丢（四元数逐位，容差 1e-6 量级），落槽 state 由落点几何再推导。
    """
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    # 挪位：工作台/托盘/两张卡（一卡带图）
    world.workbench.x, world.workbench.y, world.workbench.yaw = -0.3, 0.2, 0.5
    world.tray.x, world.tray.y, world.tray.yaw = 0.35, 0.08, 0.2
    world.task_cards[0].x, world.task_cards[0].y, world.task_cards[0].yaw = 0.05, 0.16, 0.3
    world.task_cards[1].x, world.task_cards[1].y, world.task_cards[1].yaw = 0.05, -0.16, -0.2
    world.task_cards[0].image = _FAKE_PNG
    # 红块侧躺、蓝块进槽（落槽 state 由几何再推导）
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    _tip_block_side(world, red)
    blue = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    sx, sy = world.tray.slot_center(BlockColor.BLUE)
    world.set_block_pose(blue, sx, sy, 0.0)
    world.step(500)
    tipped = world.block_pose(red)  # 存档时的引擎真值（基准）
    store.save(world, "比赛位")

    fresh = default_world(seed=42)
    store.apply(fresh, "比赛位")
    # 工作台 / 托盘（基系 / 工作台局部系）
    assert (fresh.workbench.x, fresh.workbench.y, fresh.workbench.yaw) == pytest.approx((-0.3, 0.2, 0.5))
    assert (fresh.tray.x, fresh.tray.y, fresh.tray.yaw) == pytest.approx((0.35, 0.08, 0.2))
    # 卡片位姿 + 图片字节（有图无损、无图空串）
    c1 = next(c for c in fresh.task_cards if c.slot_index == 1)
    c2 = next(c for c in fresh.task_cards if c.slot_index == 2)
    assert (c1.x, c1.y, c1.yaw) == pytest.approx((0.05, 0.16, 0.3))
    assert (c2.x, c2.y, c2.yaw) == pytest.approx((0.05, -0.16, -0.2))
    assert c1.image == _FAKE_PNG
    assert c2.image == ""
    # 侧躺方块：基系 3D 位姿忠实还原（含四元数，不经 upright 重镜像）
    fresh_red = next(b for b in fresh.blocks if b.color is BlockColor.RED)
    p = fresh.block_pose(fresh_red)
    for attr in ("x", "y", "z", "qw", "qx", "qy", "qz"):
        assert getattr(p, attr) == pytest.approx(getattr(tipped, attr), abs=1e-6)
    up = rotate_vector((p.qw, p.qx, p.qy, p.qz), (0.0, 0.0, 1.0))
    assert abs(up[2]) < 0.5  # 仍侧躺（局部 +Z 不再朝上）
    # 落槽 state 几何再推导：蓝块 IN_SLOT、侧躺红块 ON_TABLE
    fresh_blue = next(b for b in fresh.blocks if b.color is BlockColor.BLUE)
    assert fresh_blue.state is BlockState.IN_SLOT
    assert fresh_red.state is BlockState.ON_TABLE
    # last 指针刷新为该布局
    assert store.read_last() == "比赛位"


# ---------- 同名覆盖 ----------


def test_save_same_name_overwrites(tmp_path) -> None:
    """同名保存覆盖旧档：再载入得到新值，列表仍只有一份。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    world.workbench.x = 0.123
    world.sync_entities_to_engine()
    store.save(world, "A")
    fresh = default_world(seed=42)
    store.apply(fresh, "A")
    assert fresh.workbench.x == pytest.approx(0.123)
    assert store.list_layouts() == ["A"]


# ---------- 命名过滤 ----------


@pytest.mark.parametrize("bad", ["a/b", "..\\x", "", "a" * 33, "a b"])
def test_invalid_name_rejected(tmp_path, bad) -> None:
    """路径分隔符 / 反斜杠 / 空串 / 超长 / 空格 → SimulatorError（save/load/delete 一致）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    with pytest.raises(SimulatorError, match="布局名"):
        store.save(world, bad)
    with pytest.raises(SimulatorError, match="布局名"):
        store.load_data(bad)
    with pytest.raises(SimulatorError, match="布局名"):
        store.delete(bad)


# ---------- 持有中拒绝 ----------


def test_save_and_world_apply_rejected_while_holding(tmp_path) -> None:
    """持有中保存（store.snapshot 拒绝）与载入（world.apply_layout 拒绝）：先放下。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")  # 先存一份有效存档供载入拒绝用例用
    world.toolhead.holding = world.blocks[0]
    with pytest.raises(SimulatorError, match="先放下"):
        store.save(world, "A")
    with pytest.raises(SimulatorError, match="先放下"):
        world.apply_layout(store.load_data("A"))


# ---------- 损坏存档：载入报错带路径、列表容错 ----------


def test_load_data_missing_file_reports_path(tmp_path) -> None:
    store = LayoutStore(tmp_path)
    with pytest.raises(SimulatorError, match="layout.yaml"):
        store.load_data("nope")


def test_load_data_truncated_yaml_reports_path(tmp_path) -> None:
    """截断的 YAML（非法语法）→ SimulatorError 带文件路径。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    layout_path.write_text("version: 1\nworkbench: {x: 0.1", encoding="utf-8")
    with pytest.raises(SimulatorError) as exc:
        store.load_data("A")
    assert str(layout_path) in str(exc.value)


def test_load_data_missing_top_level_keys_reports_path(tmp_path) -> None:
    """YAML 合法但缺顶层键（截断内容）→ SimulatorError 带文件路径（非 KeyError）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    layout_path.write_text("version: 1\nworkbench: {x: 0.1, y: 0.0, yaw: 0.0}\n", encoding="utf-8")
    with pytest.raises(SimulatorError) as exc:
        store.load_data("A")
    assert str(layout_path) in str(exc.value)


def test_load_data_bool_as_number_rejected(tmp_path) -> None:
    """bool 不是数（YAML `x: true`）→ SimulatorError 带文件路径。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    # 只篡改工作台 x 行（safe_dump 块状格式：`  x: -0.502` 是工作台 x，默认红块 pose3d
    # 是 `    x: -0.702`，不会误伤）——其余键完整，保证错误确实来自 bool 数值校验
    text = layout_path.read_text(encoding="utf-8")
    layout_path.write_text(text.replace("  x: -0.502", "  x: true", 1), encoding="utf-8")
    with pytest.raises(SimulatorError, match="必须是数值"):
        store.load_data("A")


# 非有限数值改写点：四类数值通道各取一字段（workbench/tray/方块 pose3d/任务卡），
# 参数化坏值 .nan/.inf/-.inf（load→改→dump 回写，不依赖默认布局的具体数值）
_NON_FINITE_FIELDS = {
    "workbench.x": lambda raw, v: raw["workbench"].__setitem__("x", v),
    "tray.yaw": lambda raw, v: raw["tray"].__setitem__("yaw", v),
    "blocks[0].pose3d.qw": lambda raw, v: raw["blocks"][0]["pose3d"].__setitem__("qw", v),
    "cards[1].y": lambda raw, v: raw["cards"][1].__setitem__("y", v),
}


@pytest.mark.parametrize("field", list(_NON_FINITE_FIELDS))
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_load_data_non_finite_number_rejected(tmp_path, field, value) -> None:
    """非有限数值（YAML `.nan`/`.inf`）通过类型判定 → SimulatorError 带文件路径（#1103）。

    NaN/Inf 若放行会直达引擎刚体位姿且无任何报错（物理爆值保存的毒档静默恢复成坏世界），
    必须在文件层拦下。
    """
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    raw = yaml.safe_load(layout_path.read_text(encoding="utf-8"))
    _NON_FINITE_FIELDS[field](raw, value)
    layout_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    with pytest.raises(SimulatorError, match="必须是有限数值") as exc:
        store.load_data("A")
    assert str(layout_path) in str(exc.value)


def test_load_data_unknown_key_rejected(tmp_path) -> None:
    """未知顶层键 → SimulatorError 带文件路径。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    layout_path.write_text(layout_path.read_text(encoding="utf-8") + "bogus: 1\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="未知键"):
        store.load_data("A")


def test_load_data_illegal_color_rejected(tmp_path) -> None:
    """非法颜色名 → SimulatorError 带文件路径（#1421 起 cyan 合法，取枚举外色名）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    text = layout_path.read_text(encoding="utf-8")
    layout_path.write_text(text.replace("color: red", "color: magenta"), encoding="utf-8")
    with pytest.raises(SimulatorError, match="颜色"):
        store.load_data("A")


def test_load_data_missing_card_image_file_reports_path(tmp_path) -> None:
    """yaml 引用图片文件但文件缺失 → SimulatorError 带文件路径。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    world.task_cards[0].image = _FAKE_PNG
    store.save(world, "A")
    for img in (tmp_path / "A").glob("card1.*"):
        img.unlink()
    with pytest.raises(SimulatorError, match="卡片图片文件缺失"):
        store.load_data("A")


def test_load_data_unreadable_card_image_raises_simulator_error(tmp_path, monkeypatch) -> None:
    """图片文件存在但 OS 层读失败（Windows 独占/ACL/磁盘）→ SimulatorError（#1102）。

    与「文件缺失」同属「存档不可恢复」族——OSError 收敛进唯一 I/O 层为 SimulatorError，
    不穿透击溃 run_sim 启动恢复。monkeypatch read_bytes 伪造 I/O 边界失败
    （先例 test_config_committer：monkeypatch AppConfig.save 抛 OSError）。
    """
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    world.task_cards[0].image = _FAKE_PNG
    store.save(world, "A")
    card_files = list((tmp_path / "A").glob("card*"))
    assert len(card_files) == 1  # 文件确实存在，只模拟「读不出」而非「缺失」

    def _blocked(self: Path, *args, **kwargs) -> bytes:  # noqa: ANN002, ANN003
        raise PermissionError("模拟文件被占用")

    monkeypatch.setattr(Path, "read_bytes", _blocked)
    with pytest.raises(SimulatorError, match="卡片图片文件读取失败"):
        store.load_data("A")


def test_load_data_unreadable_layout_yaml_raises_simulator_error(tmp_path, monkeypatch) -> None:
    """layout.yaml 存在但读不出（锁定/ACL）→ SimulatorError，与卡片图片同族收敛（#1102）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")

    def _blocked(self: Path, *args, **kwargs) -> str:  # noqa: ANN002, ANN003
        raise PermissionError("模拟文件被占用")

    monkeypatch.setattr(Path, "read_text", _blocked)
    with pytest.raises(SimulatorError, match="布局存档读取失败"):
        store.load_data("A")


def test_read_last_unreadable_returns_none(tmp_path, monkeypatch) -> None:
    """last.txt 存在但读不出 → None（视为失效指针 → 回默认布局），不让 OSError 击溃启动（#1102）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    assert store.read_last() == "A"

    def _blocked(self: Path, *args, **kwargs) -> str:  # noqa: ANN002, ANN003
        raise PermissionError("模拟文件被占用")

    monkeypatch.setattr(Path, "read_text", _blocked)
    assert store.read_last() is None


def test_load_data_image_path_escape_rejected(tmp_path) -> None:
    """image 引用带路径分隔符（../）→ 拒绝：图片必须同目录纯文件名，防逃逸出存档目录（S1）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    world.task_cards[0].image = _FAKE_PNG
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    text = layout_path.read_text(encoding="utf-8")
    layout_path.write_text(text.replace("image: card1.png", "image: ../evil.png", 1), encoding="utf-8")
    with pytest.raises(SimulatorError, match="同目录文件名"):
        store.load_data("A")


def test_load_data_slot_out_of_range_rejected(tmp_path) -> None:
    """slot 越界（如 5）→ 载入校验层拒绝：schema 完整性前移，杜绝 apply 中途抛错留下半应用世界（F2）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    text = layout_path.read_text(encoding="utf-8")
    layout_path.write_text(text.replace("- slot: 1", "- slot: 5", 1), encoding="utf-8")
    with pytest.raises(SimulatorError, match="任务卡卡位不完整"):
        store.load_data("A")


def test_load_data_missing_block_color_rejected(tmp_path) -> None:
    """方块缺一色 → 载入校验层拒绝：schema 完整性前移（六色各一，缺一即损坏）（F2）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    data = yaml.safe_load(layout_path.read_text(encoding="utf-8"))
    data["blocks"] = data["blocks"][:5]  # 删掉一个方块 → 缺一色
    layout_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    with pytest.raises(SimulatorError, match="方块颜色集合不完整"):
        store.load_data("A")


# ---------- 九块存档（#1421：六色必备各一 + 青/粉/棕可选各至多一） ----------


def test_save_apply_roundtrip_nine_blocks(tmp_path) -> None:
    """九块存档往返（#1421）：九块世界 save → 全新九块世界 apply → 九块逐一还原，
    三色块 28mm 边长随实体还原、翻倒姿态不丢；三色块无槽位（落点不在槽 →
    ON_TABLE 几何再推导）。"""
    store = LayoutStore(tmp_path)
    world = default_world(nine_blocks=True, seed=42)
    # 挪一块三色块（验证位置还原）+ 侧翻后沉降（验证翻倒姿态还原）
    cyan = next(b for b in world.blocks if b.color is BlockColor.CYAN)
    world.set_block_pose(cyan, -0.05, -0.02, 0.3)
    world.step(500)
    tipped = world.block_pose(cyan)  # 存档时的引擎真值（基准）
    store.save(world, "九块")

    fresh = default_world(nine_blocks=True, seed=42)
    store.apply(fresh, "九块")
    assert len(fresh.blocks) == 9
    assert {b.color for b in fresh.blocks} == set(BlockColor)
    assert all(b.edge == 0.028 for b in fresh.blocks if b.color in (BlockColor.CYAN, BlockColor.PINK, BlockColor.BROWN))
    fresh_cyan = next(b for b in fresh.blocks if b.color is BlockColor.CYAN)
    p = fresh.block_pose(fresh_cyan)
    for attr in ("x", "y", "z", "qw", "qx", "qy", "qz"):
        assert getattr(p, attr) == pytest.approx(getattr(tipped, attr), abs=1e-6)
    # 三色块无槽位：落点不在任何槽 → ON_TABLE（state 由落点几何再推导）
    assert all(b.state is BlockState.ON_TABLE for b in fresh.blocks)


def test_load_data_nine_blocks_missing_base_color_rejected(tmp_path) -> None:
    """九块存档缺六色之一 → 拒绝（#1421：六色必备各一，青/粉/棕可选补救不了）。"""
    store = LayoutStore(tmp_path)
    world = default_world(nine_blocks=True, seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    data = yaml.safe_load(layout_path.read_text(encoding="utf-8"))
    # 删掉六色之一（保留全部三色）→ 校验层拒绝
    data["blocks"] = [b for b in data["blocks"] if b["color"] != "green"]
    layout_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    with pytest.raises(SimulatorError, match="方块颜色集合不完整"):
        store.load_data("A")


def test_load_data_extra_color_duplicate_rejected(tmp_path) -> None:
    """三色重复（两个 cyan）→ 拒绝（#1421：青/粉/棕可选各至多一，重复即损坏）。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    layout_path = tmp_path / "A" / "layout.yaml"
    data = yaml.safe_load(layout_path.read_text(encoding="utf-8"))
    template = {"pose3d": data["blocks"][2]["pose3d"], "color": "cyan"}
    data["blocks"].extend([dict(template), dict(template)])  # 两个 cyan → 重复（六色仍在）
    layout_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    with pytest.raises(SimulatorError, match="方块颜色重复"):
        store.load_data("A")


def test_list_layouts_ignores_residual_dirs(tmp_path) -> None:
    """列表容错：无 layout.yaml 的残档不列出、不炸。"""
    store = LayoutStore(tmp_path)
    (tmp_path / "residual").mkdir()
    (tmp_path / "residual" / "junk.txt").write_text("x", encoding="utf-8")
    assert store.list_layouts() == []
    world = default_world(seed=42)
    store.save(world, "A")
    assert store.list_layouts() == ["A"]


# ---------- 删除与 last 指针 ----------


def test_delete_clears_last_pointer(tmp_path) -> None:
    """删除 last 指向的布局 → 指针一并清除；另一份不受影响。"""
    store = LayoutStore(tmp_path)
    world = default_world(seed=42)
    store.save(world, "A")
    store.save(world, "B")
    assert store.read_last() == "B"
    store.delete("B")
    assert store.read_last() is None
    assert store.list_layouts() == ["A"]


def test_delete_nonexistent_raises(tmp_path) -> None:
    store = LayoutStore(tmp_path)
    with pytest.raises(SimulatorError, match="不存在"):
        store.delete("nope")


def test_read_last_missing_root_returns_none(tmp_path) -> None:
    """root 不存在/无指针文件 → None（run_sim 据此回默认布局）。"""
    store = LayoutStore(tmp_path / "no_such_dir")
    assert store.read_last() is None
    assert store.list_layouts() == []
    assert not (tmp_path / "no_such_dir" / LAST_FILE).exists()
