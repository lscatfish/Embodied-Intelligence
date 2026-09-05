# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板托盘框线线宽端点测试（#1350）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/tray-print/line-width +
save/reload——读写共享 `RenderState` 唯一运行态（CAPTURE 与面板预览两个出图链路
消费同一状态，与畸变同模式，#923），保存经 save_tray_print_line_width 写回
simulator.yaml tray_print 节（ruamel round-trip 保留注释/其他节）、重置从文件
重读、越界（0.1~0.6mm 外）/非法 body（缺字段/非数值）422。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造浏览器 I/O），无浏览器环境可跑；双端渲染语义由
tests/simulator/render/optix/test_params.py（几何镜像）与
tests/simulator/render/webgl/（契约，skipif）锁定。

yaml 写回测试经 tmp_path 注入路径（monkeypatch web.app 模块内符号，同
test_panel_distortion.py 模式）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

import simulator.web.app as app_module
from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@pytest.fixture
def rig():
    """面板 + 共享渲染状态（默认线宽 0.2mm）+ 生产出图服务。返回 (render_state, TestClient)。"""
    world = default_world(seed=42)
    state = make_render_state()
    capture = make_capture_service(world, state=state, width=768, height=512)
    app = create_panel_app(world, capture, render_state=state)
    return state, TestClient(app)


# ---------- GET 当前线宽 ----------


def test_get_line_width_returns_default(rig) -> None:
    """GET /api/tray-print/line-width 返回当前线宽（默认 0.2mm，yaml 缺省口径）。"""
    _state, client = rig
    assert client.get("/api/tray-print/line-width").json() == {"ring_line_width": pytest.approx(0.0002)}


# ---------- POST 实时调参（写共享 RenderState） ----------


def test_post_line_width_writes_shared_render_state(rig) -> None:
    """POST 线宽 → 写共享 RenderState（下次出图经快照载荷下发），GET 跟随。"""
    state, client = rig
    response = client.post("/api/tray-print/line-width", json={"ring_line_width": 0.00035})
    assert response.status_code == 200
    assert response.json() == {"ring_line_width": pytest.approx(0.00035)}
    assert state.view().tray_line_width == pytest.approx(0.00035)


def test_post_line_width_out_of_range_422(rig) -> None:
    """越界（0.1~0.6mm 可调范围外）→ 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/tray-print/line-width", json={"ring_line_width": 0.00005}).status_code == 422
    assert client.post("/api/tray-print/line-width", json={"ring_line_width": 0.001}).status_code == 422
    assert state.view().tray_line_width == pytest.approx(0.0002)


def test_post_line_width_non_numeric_422(rig) -> None:
    """线宽非数值（字符串）→ pydantic 422。"""
    _state, client = rig
    assert client.post("/api/tray-print/line-width", json={"ring_line_width": "thin"}).status_code == 422


def test_post_line_width_missing_field_422(rig) -> None:
    """缺字段 → pydantic 422；运行态不变。"""
    state, client = rig
    assert client.post("/api/tray-print/line-width", json={}).status_code == 422
    assert state.view().tray_line_width == pytest.approx(0.0002)


# ---------- 保存写回 / 重置（tmp yaml） ----------


def test_save_line_width_writes_yaml_and_reload_restores(rig, tmp_path, monkeypatch) -> None:
    """保存：当前运行态线宽写回 yaml tray_print 节（保留既有注释与其他节）；
    重置：从文件重读重置运行态（改运行态 → 保存 → 再改 → 重置 → 回到保存值）。"""
    yaml_path = tmp_path / "simulator.yaml"
    yaml_path.write_text(
        "# 顶注释保留\ncamera:\n  dx: 0.08  # 行内注释保留\ntray_print:\n  ring_line_width: 0.0004\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(app_module, "save_tray_print_line_width", lambda width: _save_to(width, yaml_path))
    monkeypatch.setattr(app_module, "load_tray_print_line_width", lambda: _load_from(yaml_path))

    state, client = rig
    client.post("/api/tray-print/line-width", json={"ring_line_width": 0.0003})
    # 保存前文件不变（调参不自动落盘，#469 定案）
    assert "0.0003" not in yaml_path.read_text(encoding="utf-8")
    assert client.post("/api/tray-print/line-width/save").status_code == 200
    text = yaml_path.read_text(encoding="utf-8")
    assert "0.0003" in text
    assert "顶注释保留" in text and "行内注释保留" in text  # round-trip 保留注释
    assert "dx: 0.08" in text  # 其他节不动
    # 改运行态 → 重置 → 回保存值
    client.post("/api/tray-print/line-width", json={"ring_line_width": 0.0005})
    assert client.post("/api/tray-print/line-width/reload").status_code == 200
    assert state.view().tray_line_width == pytest.approx(0.0003)


# 保存/重置的文件读写委托给 mount 模块真实现（写 tmp 文件）——端点行为与 mount
# 函数的双重锁定：本文件锁端点接线，test_mount_config 锁 mount 函数本身。
def _save_to(width, path) -> None:
    from simulator.config.mount import save_tray_print_line_width

    save_tray_print_line_width(width, path)


def _load_from(path):
    from simulator.config.mount import load_tray_print_line_width

    return load_tray_print_line_width(path)
