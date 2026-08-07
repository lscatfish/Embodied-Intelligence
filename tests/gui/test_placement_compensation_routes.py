"""放置自动补偿校正 REST adapter 路由测试（issue #265）：stub 服务注入。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.compensation_session import CompensationSessionError
from embodied_agent.gui.api.placement_compensation import create_placement_compensation_router


class StubService:
    def __init__(self):
        self.calls: list[tuple] = []
        self.view = {"stage": "idle", "experience": {"global_mm": [0.0, 0.0, 0.0]}}

    def session_view(self):
        return self.view

    async def precheck(self):
        return [{"kind": "robot", "ok": True}]

    async def start(self, *, mode, rounds, block_colors=None, tray_colors=None):
        self.calls.append(("start", mode, rounds, tuple(block_colors or ()), tuple(tray_colors or ())))
        return {"stage": "running"}

    async def confirm_reset(self):
        self.calls.append(("confirm_reset",))
        return {"stage": "waiting_reset"}

    async def cancel(self):
        self.calls.append(("cancel",))
        return {"stage": "idle"}

    async def resolve_recovery(self):
        self.calls.append(("resolve_recovery",))
        return {"stage": "idle"}

    async def dismiss(self):
        self.calls.append(("dismiss",))
        return {"stage": "idle"}

    def set_layers(self, *, global_active=None, tray_active=None, xy_active=None, yaw_active=None):
        self.calls.append(("set_layers", global_active, tray_active, xy_active, yaw_active))
        return {"global_active": True, "tray_active": True, "xy_active": True, "yaw_active": True}

    def reset_experience(self):
        self.calls.append(("reset_experience",))
        return {"global_active": True, "tray_active": True, "xy_active": True, "yaw_active": True}


@pytest.fixture
def client():
    service = StubService()
    app = FastAPI()
    app.include_router(create_placement_compensation_router(service))
    return TestClient(app), service


def test_status_and_precheck(client):
    http, service = client
    assert http.get("/placement-compensation").json() == service.view
    assert http.get("/placement-compensation/precheck").json() == [{"kind": "robot", "ok": True}]


def test_start_forwards_fields(client):
    http, service = client
    response = http.post(
        "/placement-compensation/session/start",
        json={"mode": "verify", "rounds": 2, "block_colors": ["红", "黄"], "tray_colors": ["蓝", "绿"]},
    )
    assert response.status_code == 200
    assert service.calls[-1] == ("start", "verify", 2, ("红", "黄"), ("蓝", "绿"))


def test_start_default_rounds(client):
    http, service = client
    http.post("/placement-compensation/session/start", json={"mode": "learn"})
    assert service.calls[-1] == ("start", "learn", 3, (), ())


def test_confirm_reset_cancel_recovery_routes(client):
    http, service = client
    assert http.post("/placement-compensation/session/confirm-reset").json()["stage"] == "waiting_reset"
    assert http.post("/placement-compensation/session/cancel").json()["stage"] == "idle"
    assert http.post("/placement-compensation/session/resolve-recovery").json()["stage"] == "idle"
    assert [call[0] for call in service.calls] == ["confirm_reset", "cancel", "resolve_recovery"]


def test_dismiss_route(client):
    http, service = client
    assert http.post("/placement-compensation/session/dismiss").json()["stage"] == "idle"
    assert service.calls[-1] == ("dismiss",)


def test_layers_and_experience_reset(client):
    http, service = client
    response = http.put("/placement-compensation/layers", json={"global_active": False})
    assert response.status_code == 200
    assert ("set_layers", False, None, None, None) in service.calls
    # 通道级启停（issue #272）：xy/yaw 字段透传
    response = http.put("/placement-compensation/layers", json={"yaw_active": False})
    assert response.status_code == 200
    assert ("set_layers", None, None, None, False) in service.calls
    assert http.post("/placement-compensation/experience/reset").status_code == 200
    assert ("reset_experience",) in service.calls


def test_session_error_maps_to_http_exception(client):
    http, service = client

    async def failing_start(**kwargs):
        raise CompensationSessionError("请先继续或结束当前补偿会话", status_code=409, reason="session_not_idle")

    service.start = failing_start
    response = http.post("/placement-compensation/session/start", json={"mode": "learn"})
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_not_idle"
