# SPDX-License-Identifier: Apache-2.0
"""吸盘垂直度标定 REST 接缝：删除已落盘校正端点（issue #647）。

真实服务、真实目录，仅替换机械臂/运动边界；几何常量与 I/O 替身复用 calibration 侧
`testkit_verticality`（跨目录 sys.path 先例同 camera_model_testkit），不复刻。
尖点标定端点已随 t̄ 链路下线（issue #648），其专属接缝测试同票删除。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# 跨目录导入测试工具（calibration 目录 testkit_verticality，同 camera_model_testkit 先例）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "calibration"))

from testkit_verticality import (  # noqa: E402
    FakeMotion,
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
    nominal_pose,
)

from embodied_agent.calibration.verticality.math import VerticalityStore  # noqa: E402
from embodied_agent.calibration.verticality.session import VerticalityCalibrationService  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.gui.api.verticality import create_verticality_router  # noqa: E402


@pytest.fixture()
def client(tmp_path, make_client):
    """服务自备，HTTP 容器装配走 conftest make_client 工厂（issue #683）。"""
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
    return SimpleNamespace(
        client=make_client(create_verticality_router(service), prefix="/api"), service=service, robot=robot
    )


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


def test_session_view_excludes_global_correction_fields(client):
    """/session 与根 GET /verticality 分工（issue #704）：会话视图不含全局已落盘
    校正状态（calibrated/correction_angle_deg/reference/measured_at——根端点专属），
    但保留序列聚合与会话字段——与 placement /session 契约形状对齐。"""
    assert client.client.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200

    session = client.client.get("/api/verticality/session").json()
    for global_field in ("calibrated", "correction_angle_deg", "reference", "measured_at"):
        assert global_field not in session
    assert session["stage"] == "jogging"
    assert [step["id"] for step in session["sequence"]] == ["jogging"]
    assert session["current"] == "jogging"

    # 根端点仍是平铺全量（前端零改动的字段形状不变）
    status = client.client.get("/api/verticality").json()
    assert status["stage"] == "jogging"
    assert "calibrated" in status
    assert status["sequence"] == session["sequence"]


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
