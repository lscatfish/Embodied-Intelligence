# SPDX-License-Identifier: Apache-2.0
"""面板旋钮端点共享契约测试（#1413 视场角 / #1414 通光量 / #1419 颗粒 / #795 畸变 / #1350 框线线宽）。

五个旋钮端点（fov/exposure/grain/distortion/tray-print 线宽）结构同构：读写共享
`RenderState` 唯一运行态（#923）+ save/reload 经 `ProfileStore.merge_into_active`
写激活档案（#1412）。跨文件同形的样板用例收敛到本共享参数表：

- 非法 body（缺字段/非数值）→ pydantic 422，运行态不变；
- 档案根无激活指针时保存自动补 default 档案（激活指针就位）；
- reload 从激活档案（默认档）重读，运行态回默认值。

各旋钮自身的 GET 默认值 / POST 写共享态 / 越界 422 / save+reload 往返（含端点
专属语义，如 fov 焦距不进 simulator.yaml、畸变系数次序）仍留各端点测试文件。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

from simulator.config.mount import DEFAULT_CAMERA_FOV_DEG
from simulator.store.profile_store import DEFAULT_PROFILE_NAME, ProfileStore, default_profile
from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@dataclass(frozen=True)
class Knob:
    """旋钮端点参数表一行：端点路径 + 合法/非法 body + 运行态与档案取值口径。"""

    endpoint: str  # POST 路径（save/reload 派生后缀）
    write_body: dict[str, Any]  # 合法全量 body（保存期望值 = saved）
    bad_body: dict[str, Any]  # 非数值 body → 422
    partial_body: dict[str, Any]  # 缺字段 body → 422
    view_attr: str  # RenderState.view() 上的运行态属性名
    default: Any  # 默认运行态值
    saved_profile: Any  # write_body 保存后档案中的期望值（profile_getter 取值口径）
    profile_getter: Callable[[Any], Any]  # 档案数据 → 该旋钮的档案值
    dirty_state: dict[str, Any]  # make_render_state 非默认起点（reload 还原用）


KNOBS = [
    pytest.param(
        Knob(
            endpoint="/api/camera/fov",
            write_body={"horizontal_fov_deg": 48.0},
            bad_body={"horizontal_fov_deg": "wide"},
            partial_body={},
            view_attr="camera_fov_deg",
            default=DEFAULT_CAMERA_FOV_DEG,
            saved_profile=48.0,
            profile_getter=lambda p: p.camera["horizontal_fov_deg"],
            dirty_state={"camera_fov_deg": 70.0},
        ),
        id="camera_fov",
    ),
    pytest.param(
        Knob(
            endpoint="/api/camera/exposure",
            write_body={"exposure": 1.8},
            bad_body={"exposure": "bright"},
            partial_body={},
            view_attr="exposure",
            default=1.0,
            saved_profile=1.8,
            profile_getter=lambda p: p.camera["exposure"],
            dirty_state={"exposure": 2.0},
        ),
        id="exposure",
    ),
    pytest.param(
        Knob(
            endpoint="/api/camera/grain",
            write_body={"grain": 0.018},
            bad_body={"grain": "noisy"},
            partial_body={},
            view_attr="grain",
            default=0.012,
            saved_profile=0.018,
            profile_getter=lambda p: p.camera["grain"],
            dirty_state={"grain": 0.02},
        ),
        id="grain",
    ),
    pytest.param(
        Knob(
            endpoint="/api/camera/distortion",
            write_body={"k1": 0.2, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0},
            bad_body={"k1": "big", "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0},
            partial_body={"k1": 0.1},
            view_attr="distortion",
            default=(0.0, 0.0, 0.0, 0.0, 0.0),
            saved_profile=0.2,
            profile_getter=lambda p: p.camera["distortion"]["k1"],
            dirty_state={"distortion": (0.1, 0.0, 0.0, 0.0, 0.0)},
        ),
        id="distortion",
    ),
    pytest.param(
        Knob(
            endpoint="/api/tray-print/line-width",
            write_body={"ring_line_width": 0.0003},
            bad_body={"ring_line_width": "thin"},
            partial_body={},
            view_attr="tray_line_width",
            default=0.0002,
            saved_profile=0.0003,
            profile_getter=lambda p: p.tray_print["ring_line_width"],
            dirty_state={"tray_line_width": 0.0005},
        ),
        id="tray_print_line_width",
    ),
]


def _make_client(store: ProfileStore, **state_overrides):
    """面板 + 共享渲染状态 + 生产出图服务（FakeJpegRenderer 只伪造浏览器 I/O）。"""
    world = default_world(seed=42)
    state = make_render_state(**state_overrides)
    capture = make_capture_service(world, state=state, width=768, height=512)
    app = create_panel_app(world, capture, render_state=state, profile_store=store)
    return state, TestClient(app)


@pytest.mark.parametrize("knob", KNOBS)
def test_post_knob_non_numeric_422(tmp_path, knob: Knob) -> None:
    """旋钮值非数值（字符串）→ pydantic 422。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    _state, client = _make_client(store)
    assert client.post(knob.endpoint, json=knob.bad_body).status_code == 422


@pytest.mark.parametrize("knob", KNOBS)
def test_post_knob_missing_field_422(tmp_path, knob: Knob) -> None:
    """缺字段（非全量）→ pydantic 422；运行态不变。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    state, client = _make_client(store)
    assert client.post(knob.endpoint, json=knob.partial_body).status_code == 422
    assert getattr(state.view(), knob.view_attr) == pytest.approx(knob.default)


@pytest.mark.parametrize("knob", KNOBS)
def test_save_knob_without_active_pointer_creates_default(tmp_path, knob: Knob) -> None:
    """档案根无指针无档案：保存自动补 default（激活指针就位），档案值为当前运行态。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    _state, client = _make_client(store)
    client.post(knob.endpoint, json=knob.write_body)
    assert client.post(f"{knob.endpoint}/save").status_code == 200
    assert store.read_active() == DEFAULT_PROFILE_NAME
    assert knob.profile_getter(store.load_data(DEFAULT_PROFILE_NAME)) == pytest.approx(knob.saved_profile)


@pytest.mark.parametrize("knob", KNOBS)
def test_reload_knob_restores_default(tmp_path, knob: Knob) -> None:
    """重置：激活档案（默认档）→ 运行态回到默认值（非默认起点上重置还原）。"""
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save(DEFAULT_PROFILE_NAME, default_profile())
    store.write_active(DEFAULT_PROFILE_NAME)
    state, client = _make_client(store, **knob.dirty_state)
    assert client.post(f"{knob.endpoint}/reload").status_code == 200
    assert getattr(state.view(), knob.view_attr) == pytest.approx(knob.default)
