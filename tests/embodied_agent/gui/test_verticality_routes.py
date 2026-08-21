"""吸盘垂直度标定 REST 接缝：撤销压点与删除已落盘数据端点（issue #647）。

真实服务、真实目录，仅替换机械臂/运动边界；几何常量与 I/O 替身复用 agent 侧
`testkit_verticality`（跨目录 sys.path 先例同 camera_model_testkit），不复刻。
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
    TIP_PRESSES,
    FakeMotion,
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
    nominal_pose,
    tip_press_pose,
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


def _reach_tip_stage(client) -> None:
    """全程走 HTTP 驱动到尖点标定阶段并压入 4 个多样压点。"""
    c = client.client
    assert c.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200
    assert c.post("/api/verticality/session/confirm").status_code == 200
    assert c.post("/api/verticality/session/tip/start", json={"scene_confirmed": True}).status_code == 200
    for rx, ry, rz in TIP_PRESSES:
        client.robot.pose = tip_press_pose(rx, ry, rz)
        assert c.post("/api/verticality/session/tip/press").status_code == 200


def test_tip_undo_returns_public_contract(client):
    _reach_tip_stage(client)
    response = client.client.post("/api/verticality/session/tip/undo")
    assert response.status_code == 200
    assert response.json()["tip_press_count"] == 3


def test_tip_undo_empty_is_400(client):
    _reach_tip_stage(client)
    for _ in range(4):  # 4 次弹空
        assert client.client.post("/api/verticality/session/tip/undo").status_code == 200
    response = client.client.post("/api/verticality/session/tip/undo")
    assert response.status_code == 400
    assert response.json()["detail"]["reason"] == "no_tip_press"


def test_tip_undo_wrong_stage_is_409(client):
    assert client.client.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200
    response = client.client.post("/api/verticality/session/tip/undo")  # jogging 阶段
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "not_tip_stage"


def test_delete_correction_returns_public_contract(client):
    assert client.client.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200
    confirmed = client.client.post("/api/verticality/session/confirm")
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
    client.client.post("/api/verticality/session/confirm")
    response = client.client.delete("/api/verticality/correction")
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "confirmation_required"
    assert client.client.get("/api/verticality").json()["calibrated"] is True


def test_delete_correction_during_session_is_409(client):
    assert client.client.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200
    response = client.client.delete("/api/verticality/correction?confirmed=true")  # jogging 阶段
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_active"


def test_delete_tool_tip_returns_public_contract(client):
    _reach_tip_stage(client)
    confirmed = client.client.post("/api/verticality/session/tip/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["tool_tip"] is not None

    response = client.client.delete("/api/verticality/tool-tip?confirmed=true")
    assert response.status_code == 200
    assert response.json()["tool_tip"] is None


def test_delete_tool_tip_requires_confirmation(client):
    """不带 confirmed=true 时拒绝删除（409 confirmation_required），落盘保留。"""
    _reach_tip_stage(client)
    client.client.post("/api/verticality/session/tip/confirm")
    response = client.client.delete("/api/verticality/tool-tip")
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "confirmation_required"
    assert client.client.get("/api/verticality").json()["tool_tip"] is not None


def test_delete_tool_tip_during_session_is_409(client):
    _reach_tip_stage(client)  # 尖点标定阶段
    response = client.client.delete("/api/verticality/tool-tip?confirmed=true")
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_active"
