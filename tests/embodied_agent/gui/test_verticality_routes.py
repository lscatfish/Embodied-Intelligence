"""吸盘垂直度标定 REST 接缝：删除已落盘校正端点（issue #647）。

真实服务、真实目录，仅替换机械臂/运动边界；几何常量与 I/O 替身复用 agent 侧
`testkit_verticality`（跨目录 sys.path 先例同 camera_model_testkit），不复刻。
尖点标定端点已随 t̄ 链路下线（issue #648），其专属接缝测试同票删除。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# 跨目录导入测试工具（agent 目录 testkit_verticality，同 camera_model_testkit 先例）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from testkit_verticality import (  # noqa: E402
    FakeMotion,
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
    nominal_pose,
)

from embodied_agent.calibration.verticality import VerticalityStore  # noqa: E402
from embodied_agent.calibration.verticality_session import VerticalityCalibrationService  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.gui.api.verticality import create_verticality_router  # noqa: E402


@pytest.fixture()
def client(tmp_path):
    robot = FakeRobot(nominal_pose())
    motion = FakeMotion(robot)
    service = VerticalityCalibrationService(
        robot=robot,
        waypoints=FakeWaypoints(),
        store=VerticalityStore(calibration_root=tmp_path / "calib"),
        config=AppConfig(_env_file=None, vision_backend="opencv"),
        motion=FakeMotionManager(motion),
        is_task_busy=lambda: False,
    )
    app = FastAPI()
    app.include_router(create_verticality_router(service), prefix="/api")
    return SimpleNamespace(client=TestClient(app), service=service, robot=robot)


def test_delete_correction_returns_public_contract(client):
    assert client.client.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200
    confirmed = client.client.post("/api/verticality/session/step/jogging/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["calibrated"] is True

    response = client.client.delete("/api/verticality/correction?confirmed=true")
    assert response.status_code == 200
    body = response.json()
    assert body["calibrated"] is False
    assert body["correction_angle_deg"] is None


def test_delete_correction_requires_confirmation(client):
    """不带 confirmed=true 时拒绝删除（409 confirmation_required），落盘保留。"""
    assert client.client.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200
    client.client.post("/api/verticality/session/step/jogging/confirm")
    response = client.client.delete("/api/verticality/correction")
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "confirmation_required"
    assert client.client.get("/api/verticality").json()["calibrated"] is True


def test_delete_correction_during_session_is_409(client):
    assert client.client.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200
    response = client.client.delete("/api/verticality/correction?confirmed=true")  # jogging 阶段
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_active"
