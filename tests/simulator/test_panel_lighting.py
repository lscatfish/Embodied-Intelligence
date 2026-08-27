# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板环境光档端点测试（#795 双光源模型；原 #747 / #752 PR-2 整档光影模式拆分）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/render/lighting——
当前环境档来自渲染器实例属性（lighting）、POST 对 CAPTURE 与面板预览两个渲染器
同步 set_lighting、**只动环境光层**（腕部光 wrist_light 不受影响——腕部光唯一源
= DO_00 协议，面板/API 无写入口）、视图载荷经 app 层附加 lighting/wrist_light
字段（#457 scene_locked 先例）、非法 body（缺字段/非字符串 422、空串 400）、
未知非空预设 id 放行（Python 不复制清单，合法性由 JS 侧 lights.js 在出图时校验）。

渲染器用 render_testkit.LightingRecordingRenderer 替身（只伪造浏览器 I/O + 记录
切换），无浏览器环境可跑；真实 WebGL 出图的亮度语义由
tests/simulator/render/webgl/ 锁定（skipif）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from render_testkit import FakeJpegRenderer, LightingRecordingRenderer

from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@pytest.fixture
def rig():
    """面板 + 两个双光源替身渲染器（panel 预览 default/腕部开、CAPTURE dim/腕部开，独立初始值）。

    返回 (panel_renderer, capture_renderer, TestClient)——断言两个渲染器的切换同步。
    """
    world = default_world(seed=42)
    panel_renderer = LightingRecordingRenderer(width=768, height=512, lighting="default", wrist_light=True)
    capture_renderer = LightingRecordingRenderer(lighting="dim", wrist_light=True)
    app = create_panel_app(world, panel_renderer, capture_renderer=capture_renderer)
    return panel_renderer, capture_renderer, TestClient(app)


# ---------- GET 当前环境档 ----------


def test_get_lighting_returns_current_preset(rig) -> None:
    """GET /api/render/lighting 返回当前环境档（来自渲染器实例属性，独立端点供 curl/测试）。"""
    panel_renderer, _capture, client = rig
    assert panel_renderer.lighting == "default"  # 初始值注入
    assert client.get("/api/render/lighting").json() == {"preset": "default"}


def test_get_lighting_none_for_renderer_without_lighting() -> None:
    """无光影能力的渲染器（如 FakeJpegRenderer 默认）→ {"preset": null}（不抛错）。"""
    world = default_world(seed=42)
    client = TestClient(create_panel_app(world, FakeJpegRenderer()))
    assert client.get("/api/render/lighting").json() == {"preset": None}


# ---------- POST 切换环境档（只动环境光层） ----------


def test_post_lighting_switches_both_renderers(rig) -> None:
    """POST 切换对 CAPTURE 与面板预览两个渲染器同步 set_lighting，GET 跟随。"""
    panel_renderer, capture_renderer, client = rig
    response = client.post("/api/render/lighting", json={"preset": "ambient_only"})
    assert response.status_code == 200
    assert response.json() == {"preset": "ambient_only"}
    # 两个渲染器都已切换（断言公开 lighting 属性，不走私有）
    assert panel_renderer.lighting == "ambient_only"
    assert capture_renderer.lighting == "ambient_only"
    assert client.get("/api/render/lighting").json() == {"preset": "ambient_only"}


def test_post_lighting_does_not_touch_wrist_light(rig) -> None:
    """正交性（#795）：POST 切环境档绝不动腕部光层——腕部光唯一源 = DO_00 协议
    （runner.on_light_change），面板/API 无写入口。旧整档切换会把腕部光语义混入
    环境档（LIGHT_ON 冲掉 dim），本测试锁「两层互写不影响」。"""
    panel_renderer, capture_renderer, client = rig
    assert client.post("/api/render/lighting", json={"preset": "ambient_only"}).status_code == 200
    assert panel_renderer.wrist_light is True
    assert capture_renderer.wrist_light is True


def test_post_lighting_without_capture_renderer_switches_panel_only() -> None:
    """未注入 capture_renderer 时只切面板渲染器（单渲染器测试/既有调用零改动）。"""
    world = default_world(seed=42)
    panel_renderer = LightingRecordingRenderer(lighting="default")
    client = TestClient(create_panel_app(world, panel_renderer))
    response = client.post("/api/render/lighting", json={"preset": "dim"})
    assert response.status_code == 200
    assert panel_renderer.lighting == "dim"


def test_post_lighting_unknown_preset_allowed_python_side(rig) -> None:
    """未知非空预设 id 在 Python 侧放行（预设表唯一数据源在 JS 侧 lights.js，不复制
    清单；未知 id 在下次出图时由 JS 抛 SimulatorError——不在本层校验）。"""
    _panel, capture_renderer, client = rig
    response = client.post("/api/render/lighting", json={"preset": "morning"})
    assert response.status_code == 200
    assert capture_renderer.lighting == "morning"


def test_post_lighting_does_not_touch_light_on() -> None:
    """反向不打通（issue #763 / #795）：面板切环境档不回写 world.toolhead.light_on——
    环境档无协议对应物，状态栏灯光只反映 DO_00 协议状态（渲染预设是表现层）。"""
    world = default_world(seed=42)
    client = TestClient(create_panel_app(world, LightingRecordingRenderer(lighting="default")))
    assert world.toolhead.light_on is True
    assert client.post("/api/render/lighting", json={"preset": "ambient_only"}).status_code == 200
    # 即使切到残余环境光观感，协议灯态仍为开（手动遮光 ≠ 关腕部灯）
    assert world.toolhead.light_on is True


# ---------- 非法 body（缺字段/非字符串 422，空串 400） ----------


def test_post_lighting_missing_field_422(rig) -> None:
    """缺 preset 字段 → pydantic 422。"""
    _panel, _capture, client = rig
    assert client.post("/api/render/lighting", json={}).status_code == 422


def test_post_lighting_non_string_422(rig) -> None:
    """preset 非字符串（数字）→ pydantic 422。"""
    _panel, _capture, client = rig
    assert client.post("/api/render/lighting", json={"preset": 123}).status_code == 422


def test_post_lighting_empty_string_400(rig) -> None:
    """preset 空串 / 纯空白 → 400（显式拒绝，不静默回落）。"""
    _panel, capture_renderer, client = rig
    for bad in ("", "   "):
        assert client.post("/api/render/lighting", json={"preset": bad}).status_code == 400
    # 非法请求不改变渲染器状态
    assert capture_renderer.lighting == "dim"


# ---------- 视图载荷附加 lighting / wrist_light（#457 scene_locked 先例） ----------


def test_panel_view_carries_lighting_and_follows_switch(rig) -> None:
    """GET /api/panel/view 附加 lighting 字段（app 层附加，值 = 渲染器实例属性）；
    POST 切换后视图载荷跟随。"""
    _panel, _capture, client = rig
    assert client.get("/api/panel/view").json()["lighting"] == "default"
    client.post("/api/render/lighting", json={"preset": "dim"})
    assert client.get("/api/panel/view").json()["lighting"] == "dim"


def test_panel_view_carries_wrist_light(rig) -> None:
    """GET /api/panel/view 附加 wrist_light 字段（#795：面板 3D 观察窗腕部光同步源，
    值 = 渲染器实例属性；面板只读，无写入口）。"""
    panel_renderer, _capture, client = rig
    assert client.get("/api/panel/view").json()["wrist_light"] is True
    # 协议侧灯态变化（runner.on_light_change 写渲染器）→ 视图载荷跟随
    panel_renderer.set_wrist_light(False)
    assert client.get("/api/panel/view").json()["wrist_light"] is False
