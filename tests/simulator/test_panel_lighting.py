# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板环境光档端点测试（#795 双光源模型；#923 状态收口改造）。

FastAPI TestClient 直测 create_panel_app：GET/POST /api/render/lighting——当前
环境档与切换都读写共享 `RenderState` 唯一运行态（CAPTURE 与面板预览两个出图链路
消费同一状态，#923——「双 renderer 同步」已删）、**只动环境光层**（腕部光开关
wrist_light 读世界真值 toolhead.light_on，DO_00 协议为唯一写源，面板/API 无写
入口）、视图载荷经 app 层附加 lighting（完整定义 + active）/wrist_light 字段
（#457 scene_locked 先例）、非法 body（缺字段/非字符串 422、空串 400）、**未知
预设 id 当场 422**（#923：Python 持有完整预设表后前移校验，不再「放行等 JS 出图
报错」）。

渲染链路用 render_testkit.make_capture_service（生产 CaptureService + 快照数学 +
FakeJpegRenderer 只伪造浏览器 I/O），无浏览器环境可跑；真实 WebGL 出图的亮度语义
由 tests/simulator/render/webgl/ 锁定（skipif）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from render_testkit import make_capture_service, make_render_state

from simulator.web.app import create_panel_app
from simulator.world.layout import default_world


@pytest.fixture
def rig():
    """面板 + 共享渲染状态（active=default）+ 生产出图服务。

    返回 (render_state, TestClient)——断言读写同一 RenderState。
    """
    world = default_world(seed=42)
    state = make_render_state(active_lighting="default")
    capture = make_capture_service(world, state=state, width=768, height=512)
    app = create_panel_app(world, capture, render_state=state)
    return state, TestClient(app)


# ---------- GET 当前环境档 ----------


def test_get_lighting_returns_current_preset(rig) -> None:
    """GET /api/render/lighting 返回当前环境档（RenderState 运行态，独立端点供 curl/测试）。"""
    state, client = rig
    assert state.view().lighting == "default"
    assert client.get("/api/render/lighting").json() == {"preset": "default"}


# ---------- POST 切换环境档（只动环境光层，写共享 RenderState） ----------


def test_post_lighting_writes_shared_render_state(rig) -> None:
    """POST 切换写共享 RenderState（CAPTURE 与面板预览两个出图链路同一状态源，
    下次出图同步生效——不再有第二个需要手工同步的渲染器状态），GET 跟随。"""
    state, client = rig
    response = client.post("/api/render/lighting", json={"preset": "ambient_only"})
    assert response.status_code == 200
    assert response.json() == {"preset": "ambient_only"}
    assert state.view().lighting == "ambient_only"
    assert client.get("/api/render/lighting").json() == {"preset": "ambient_only"}


def test_post_lighting_does_not_touch_wrist_light(rig) -> None:
    """正交性（#795/#923）：POST 切环境档绝不动腕部光层——腕部光唯一源 = DO_00 协议
    （world.toolhead.light_on），面板/API 无写入口。本测试锁「两层互写不影响」。"""
    world = default_world(seed=42)
    state = make_render_state(active_lighting="default")
    client = TestClient(create_panel_app(world, make_capture_service(world, state=state), render_state=state))
    assert world.toolhead.light_on is True
    assert client.post("/api/render/lighting", json={"preset": "ambient_only"}).status_code == 200
    assert world.toolhead.light_on is True
    assert client.get("/api/panel/view").json()["wrist_light"] is True


def test_post_lighting_unknown_preset_422(rig) -> None:
    """未知非空预设 id 当场 422（#923：预设表唯一真相源在 Python——simulator.yaml
    `lighting.presets`，RenderState.set_lighting 校验拒绝；不再「放行等 JS 出图
    报错」）。"""
    state, client = rig
    response = client.post("/api/render/lighting", json={"preset": "morning"})
    assert response.status_code == 422
    assert "morning" in response.json()["detail"]
    assert state.view().lighting == "default"  # 非法请求零触碰


def test_post_lighting_does_not_touch_light_on(rig) -> None:
    """反向不打通（issue #763 / #795）：面板切环境档不回写 world.toolhead.light_on——
    环境档无协议对应物，状态栏灯光只反映 DO_00 协议状态（渲染预设是表现层）。"""
    world = default_world(seed=42)
    state = make_render_state(active_lighting="default")
    client = TestClient(create_panel_app(world, make_capture_service(world, state=state), render_state=state))
    assert world.toolhead.light_on is True
    assert client.post("/api/render/lighting", json={"preset": "ambient_only"}).status_code == 200
    # 即使切到残余环境光观感，协议灯态仍为开（手动遮光 ≠ 关腕部灯）
    assert world.toolhead.light_on is True


# ---------- 非法 body（缺字段/非字符串 422，空串 400） ----------


def test_post_lighting_missing_field_422(rig) -> None:
    """缺 preset 字段 → pydantic 422。"""
    _state, client = rig
    assert client.post("/api/render/lighting", json={}).status_code == 422


def test_post_lighting_non_string_422(rig) -> None:
    """preset 非字符串（数字）→ pydantic 422。"""
    _state, client = rig
    assert client.post("/api/render/lighting", json={"preset": 123}).status_code == 422


def test_post_lighting_empty_string_400(rig) -> None:
    """preset 空串 / 纯空白 → 400（显式拒绝，不静默回落）。"""
    state, client = rig
    for bad in ("", "   "):
        assert client.post("/api/render/lighting", json={"preset": bad}).status_code == 400
    # 非法请求不改变运行态
    assert state.view().lighting == "default"


# ---------- 视图载荷附加 lighting / wrist_light（#457 scene_locked 先例） ----------


def test_panel_view_carries_lighting_and_follows_switch(rig) -> None:
    """GET /api/panel/view 附加 lighting 字段（完整定义 + active，app 层附加，值 =
    RenderState 运行态——前端下拉选项与 applyLighting 消费完整定义，#923）；
    POST 切换后视图载荷跟随。"""
    _state, client = rig
    payload = client.get("/api/panel/view").json()["lighting"]
    assert payload["active"] == "default"
    assert payload["preset"]["ambient"]["intensity"] == 0.95  # active 预设完整定义 0.6→0.95（#1418 光照调优）
    assert set(payload["presets"]) == {"default", "dim", "ambient_only"}
    client.post("/api/render/lighting", json={"preset": "dim"})
    payload = client.get("/api/panel/view").json()["lighting"]
    assert payload["active"] == "dim"
    assert payload["preset"]["ambient"]["intensity"] == 0.28


def test_panel_view_carries_wrist_light(rig) -> None:
    """GET /api/panel/view 附加 wrist_light 字段（#795：面板 3D 观察窗腕部光同步源，
    #923 起读世界快照 toolhead.light_on 真值——DO_00 协议为唯一写源，面板只读）。"""
    world = default_world(seed=42)
    state = make_render_state()
    client = TestClient(create_panel_app(world, make_capture_service(world, state=state), render_state=state))
    assert client.get("/api/panel/view").json()["wrist_light"] is True
    # 协议侧灯态变化（LIGHT_OFF 写 world.toolhead.light_on）→ 视图载荷跟随
    world.toolhead.light_on = False
    assert client.get("/api/panel/view").json()["wrist_light"] is False
