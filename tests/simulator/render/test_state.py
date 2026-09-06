# SPDX-License-Identifier: Apache-2.0
"""RenderState 两阶段快照测试（render/state.py，L1：公开接口断言）。

#960：snapshot() 第一阶段锁内冻结世界读数（含任务卡原始字节 image_bytes）、
第二阶段锁外解码出规范化 card_textures 并清空 image_bytes——本文件锁「最终交给
renderer 的快照只暴露 card_textures 规范纹理、world.task_cards[*].image_bytes
已清 None」与快照不可变性（返回后换卡不改变旧快照）。解码/规范化数学本身由
tests/simulator/render/test_card_texture.py（L0）锁，此处只断行为。
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 复用 render_testkit（同 conftest 先例）

from render_testkit import make_render_state  # noqa: E402

from simulator.render.camera import VirtualCamera  # noqa: E402
from simulator.world.layout import default_world  # noqa: E402


def _png_bytes(image: np.ndarray) -> bytes:
    ok, buffer = cv2.imencode(".png", image)
    assert ok
    return buffer.tobytes()


def test_tray_line_width_runtime_switch_and_validation() -> None:
    """框线线宽（#1350）：快照携带运行值；set_tray_line_width 原子切换、越界抛
    SimulatorError 且运行态不变（校验单一来源 = config.mount.validate_tray_line_width）。"""
    import pytest

    from simulator.world.errors import SimulatorError

    world = default_world(seed=42)
    state = make_render_state()
    assert state.snapshot(world, VirtualCamera()).tray_line_width == pytest.approx(0.0002)  # 默认 0.2mm
    state.set_tray_line_width(0.0005)
    assert state.view().tray_line_width == pytest.approx(0.0005)
    assert state.snapshot(world, VirtualCamera()).tray_line_width == pytest.approx(0.0005)
    with pytest.raises(SimulatorError, match="tray_print.ring_line_width"):
        state.set_tray_line_width(0.001)  # 越界（> 0.6mm）
    assert state.view().tray_line_width == pytest.approx(0.0005)  # 拒绝后运行态不变


def test_exposure_runtime_switch_and_validation() -> None:
    """通光量（#1414）：快照携带运行值（默认 1.0 恒等）；set_exposure 原子切换、
    越界抛 SimulatorError 且运行态不变（校验单一来源 =
    config.mount.validate_exposure）。"""
    import pytest

    from simulator.world.errors import SimulatorError

    world = default_world(seed=42)
    state = make_render_state()
    assert state.snapshot(world, VirtualCamera()).exposure == pytest.approx(1.0)  # 默认 1.0（恒等）
    state.set_exposure(1.5)
    assert state.view().exposure == pytest.approx(1.5)
    assert state.snapshot(world, VirtualCamera()).exposure == pytest.approx(1.5)
    with pytest.raises(SimulatorError, match="camera.exposure"):
        state.set_exposure(4.1)  # 越界（> 4.0）
    assert state.view().exposure == pytest.approx(1.5)  # 拒绝后运行态不变


def test_grain_runtime_switch_and_validation() -> None:
    """出图颗粒（#1419）：快照携带运行值（默认 0.012 对齐真机实测）；
    set_grain 原子切换（0 = 关闭颗粒）、越界抛 SimulatorError 且运行态不变
    （校验单一来源 = config.mount.validate_grain）。"""
    import pytest

    from simulator.world.errors import SimulatorError

    world = default_world(seed=42)
    state = make_render_state()
    assert state.snapshot(world, VirtualCamera()).grain == pytest.approx(0.012)  # 默认 0.012（实测对齐）
    state.set_grain(0.0)  # 关闭颗粒（像素级直通）
    assert state.view().grain == pytest.approx(0.0)
    assert state.snapshot(world, VirtualCamera()).grain == pytest.approx(0.0)
    state.set_grain(0.02)
    assert state.view().grain == pytest.approx(0.02)
    with pytest.raises(SimulatorError, match="camera.grain"):
        state.set_grain(0.051)  # 越界（> 0.05）
    assert state.view().grain == pytest.approx(0.02)  # 拒绝后运行态不变


def test_snapshot_exposes_only_normalized_card_textures() -> None:
    """最终 RenderSnapshot：卡片内容只在 card_textures（升序、占位/上传图正确），
    world.task_cards[*].image_bytes 已清为 None（原始字节不构成第二条渲染路径）。"""
    world = default_world(seed=42)
    state = make_render_state()
    world.set_card_image(2, _png_bytes(np.full((8, 6, 3), (10, 20, 30), dtype=np.uint8)))
    snapshot = state.snapshot(world, VirtualCamera())

    # card_textures：槽 1 无图 → 占位（212×300 A5 竖版）；槽 2 上传图（宽 6 高 8、BGR→RGB）
    assert [texture.slot_index for texture in snapshot.card_textures] == [1, 2]
    slot1, slot2 = snapshot.card_textures
    assert (slot1.width, slot1.height) == (212, 300)
    assert (slot2.width, slot2.height) == (6, 8)
    assert slot2.rgb8[:3] == bytes([30, 20, 10])
    # 原始编码字节已清空
    assert all(card.image_bytes is None for card in snapshot.world.task_cards)
    # 序列化面（as_view_dict / panel_view）不内嵌卡片字节
    view_text = repr(snapshot.world.as_view_dict())
    assert "image" not in view_text


def test_snapshot_immutable_after_card_change() -> None:
    """不可变性：snapshot 返回后换卡/清卡不改变旧快照的 card_textures。"""
    world = default_world(seed=7)
    state = make_render_state()
    first = state.snapshot(world, VirtualCamera())
    original = [texture.fingerprint for texture in first.card_textures]

    world.set_card_image(1, _png_bytes(np.full((4, 4, 3), (200, 100, 50), dtype=np.uint8)))
    assert [texture.fingerprint for texture in first.card_textures] == original  # 旧快照不动
    second = state.snapshot(world, VirtualCamera())
    changed = next(texture for texture in second.card_textures if texture.slot_index == 1)
    assert changed.fingerprint != original[0]
    assert changed.rgb8[:3] == bytes([50, 100, 200])  # BGR (200,100,50) → RGB


def test_state_and_world_snapshots_agree_while_locked() -> None:
    """同帧一致性：state.snapshot 的位姿与卡片内容来自同一次 world 锁内读取——
    上传后下一次快照立即可见（无图 → 上传图 → 再清空占位的完整可见序列）。"""
    world = default_world(seed=3)
    state = make_render_state()
    empty = state.snapshot(world, VirtualCamera())
    assert all(texture.width == 212 for texture in empty.card_textures)  # 占位

    payload = _png_bytes(np.full((2, 2, 3), (0, 0, 255), dtype=np.uint8))
    world.set_card_image(1, payload)
    uploaded = state.snapshot(world, VirtualCamera())
    texture = next(t for t in uploaded.card_textures if t.slot_index == 1)
    assert texture.rgb8[:3] == bytes([255, 0, 0])
    # 位姿与卡片内容同一次读取：快照卡位姿与当前世界视图一致
    view_card = next(c for c in uploaded.world.as_view_dict()["task_cards"] if c["slot_index"] == 1)
    live_card = next(c for c in world.panel_view()["task_cards"] if c["slot_index"] == 1)
    assert (view_card["x"], view_card["y"]) == (live_card["x"], live_card["y"])
