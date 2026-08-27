# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板镜头畸变端点测试（#795）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/camera/distortion +
save/reload——当前系数来自渲染器实例属性（distortion）、POST 对 CAPTURE 与面板
预览两个渲染器同步 set_distortion、保存经 save_camera_distortion 写回
simulator.yaml camera 节（ruamel round-trip 保留注释/其他键）、重置从文件重读、
非法 body（缺字段/非数值 422）、无畸变能力渲染器保存 409。

渲染器用 render_testkit.DistortionRecordingRenderer 替身（只伪造浏览器 I/O +
记录系数），无浏览器环境可跑；真实 WebGL 出图的畸变 warp 语义（GLSL 与
project_camera 对拍）由 tests/simulator/render/webgl/ 锁定（skipif）。

yaml 写回测试经 tmp_path 注入路径（monkeypatch save_camera_distortion 的默认路径
不可行——端点直接引用函数；改为 monkeypatch web.app 模块内符号指向 tmp 文件）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from render_testkit import DistortionRecordingRenderer, FakeJpegRenderer

import simulator.web.app as app_module
from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@pytest.fixture
def rig():
    """面板 + 两个畸变替身渲染器（panel 预览 + CAPTURE，默认全零系数）。

    返回 (panel_renderer, capture_renderer, TestClient)。
    """
    world = default_world(seed=42)
    panel_renderer = DistortionRecordingRenderer(width=768, height=512)
    capture_renderer = DistortionRecordingRenderer()
    app = create_panel_app(world, panel_renderer, capture_renderer=capture_renderer)
    return panel_renderer, capture_renderer, TestClient(app)


# ---------- GET 当前系数 ----------


def test_get_distortion_returns_zero_by_default(rig) -> None:
    """GET /api/camera/distortion 返回当前五系数（默认全零 = 无畸变，yaml 缺省口径）。"""
    _panel, _capture, client = rig
    assert client.get("/api/camera/distortion").json() == {"k1": 0.0, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}


def test_get_distortion_none_for_renderer_without_distortion() -> None:
    """无畸变能力的渲染器（FakeJpegRenderer 基类默认）→ 各键 null（不抛错）。"""
    world = default_world(seed=42)
    client = TestClient(create_panel_app(world, FakeJpegRenderer()))
    assert client.get("/api/camera/distortion").json() == {"k1": None, "k2": None, "p1": None, "p2": None, "k3": None}


# ---------- POST 实时调参 ----------


def test_post_distortion_switches_both_renderers(rig) -> None:
    """POST 五系数全量 → 对 CAPTURE 与面板预览两个渲染器同步 set_distortion，GET 跟随。

    系数次序 = OpenCV 惯例 (k1,k2,p1,p2,k3)——故意给 p1/p2 与 k3 不同值锁次序
    （次序错位本测试必红）。
    """
    panel_renderer, capture_renderer, client = rig
    body = {"k1": -0.2, "k2": 0.05, "p1": 0.001, "p2": -0.002, "k3": 0.01}
    response = client.post("/api/camera/distortion", json=body)
    assert response.status_code == 200
    assert response.json() == body
    assert panel_renderer.distortion == (-0.2, 0.05, 0.001, -0.002, 0.01)
    assert capture_renderer.distortion == (-0.2, 0.05, 0.001, -0.002, 0.01)
    assert client.get("/api/camera/distortion").json() == body


def test_post_distortion_without_capture_renderer_switches_panel_only() -> None:
    """未注入 capture_renderer 时只切面板渲染器（单渲染器测试零改动）。"""
    world = default_world(seed=42)
    panel_renderer = DistortionRecordingRenderer()
    client = TestClient(create_panel_app(world, panel_renderer))
    body = {"k1": 0.1, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}
    assert client.post("/api/camera/distortion", json=body).status_code == 200
    assert panel_renderer.distortion == (0.1, 0.0, 0.0, 0.0, 0.0)


def test_post_distortion_missing_field_422(rig) -> None:
    """缺字段（五系数非全量）→ pydantic 422；渲染器状态不变。"""
    panel_renderer, _capture, client = rig
    assert client.post("/api/camera/distortion", json={"k1": 0.1}).status_code == 422
    assert panel_renderer.distortion == (0.0, 0.0, 0.0, 0.0, 0.0)


def test_post_distortion_non_numeric_422(rig) -> None:
    """系数非数值（字符串）→ pydantic 422。"""
    _panel, _capture, client = rig
    body = {"k1": "big", "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0}
    assert client.post("/api/camera/distortion", json=body).status_code == 422


# ---------- 保存写回 / 重置（tmp yaml） ----------


def test_save_distortion_writes_yaml_and_reload_restores(rig, tmp_path, monkeypatch) -> None:
    """保存：当前运行态系数写回 yaml camera 节（保留既有注释与其他键）；
    重置：从文件重读重置运行态（改运行态 → 保存 → 再改 → 重置 → 回到保存值）。"""
    yaml_path = tmp_path / "simulator.yaml"
    yaml_path.write_text(
        "# 顶注释保留\ncamera:\n  dx: 0.08  # 行内注释保留\n  k1: 0.0\n  k2: 0.0\n  p1: 0.0\n  p2: 0.0\n  k3: 0.0\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(app_module, "save_camera_distortion", lambda coeffs: _save_to(coeffs, yaml_path))
    monkeypatch.setattr(app_module, "load_camera_distortion", lambda: _load_from(yaml_path))

    panel_renderer, capture_renderer, client = rig
    body = {"k1": -0.15, "k2": 0.03, "p1": 0.0, "p2": 0.0, "k3": 0.0}
    client.post("/api/camera/distortion", json=body)
    # 保存前文件不变（调参不自动落盘，#469 定案）
    assert "k1: -0.15" not in yaml_path.read_text(encoding="utf-8")
    assert client.post("/api/camera/distortion/save").status_code == 200
    text = yaml_path.read_text(encoding="utf-8")
    assert "k1: -0.15" in text
    assert "顶注释保留" in text and "行内注释保留" in text  # round-trip 保留注释
    assert "dx: 0.08" in text  # 其余相机键不动（安装参数是 mount 保存的职责）
    # 改运行态 → 重置 → 回保存值（两个渲染器同步）
    client.post("/api/camera/distortion", json={"k1": 0.5, "k2": 0.0, "p1": 0.0, "p2": 0.0, "k3": 0.0})
    assert client.post("/api/camera/distortion/reload").status_code == 200
    assert panel_renderer.distortion == (-0.15, 0.03, 0.0, 0.0, 0.0)
    assert capture_renderer.distortion == (-0.15, 0.03, 0.0, 0.0, 0.0)


def test_save_distortion_without_capability_409() -> None:
    """无畸变能力的渲染器保存 → 409（无值可保存，不静默写零）。"""
    world = default_world(seed=42)
    client = TestClient(create_panel_app(world, FakeJpegRenderer()))
    assert client.post("/api/camera/distortion/save").status_code == 409


# 保存/重置的文件读写委托给 mount 模块真实现（写 tmp 文件）——端点行为与 mount
# 函数的双重锁定：本文件锁端点接线，test_mount_config 锁 mount 函数本身。
def _save_to(coeffs, path) -> None:
    from simulator.config.mount import save_camera_distortion

    save_camera_distortion(coeffs, path)


def _load_from(path):
    from simulator.config.mount import load_camera_distortion

    return load_camera_distortion(path)
