"""吸盘垂直度标定 REST 接缝：撤销压点与删除已落盘数据端点（issue #647）。

真实服务、真实目录，仅替换机械臂/运动边界；fake 模式与 agent 侧
test_verticality.py 会话测试一致（旋转点动直接作用于 fake 位姿真值）。
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.verticality import VerticalityStore
from embodied_agent.calibration.verticality_session import VerticalityCalibrationService
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.verticality import create_verticality_router
from embodied_agent.robot.waypoint import SOURCE_AREA_OBS
from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion

NOMINAL_RX = math.pi - 0.03
NOMINAL_RY = 0.02


def _nominal_pose(rz_deg: float = -89.0) -> RobotPose:
    qw, qx, qy, qz = rpy_to_quaternion(NOMINAL_RX, NOMINAL_RY, math.radians(rz_deg))
    return RobotPose(x=0.4, y=-0.2, z=0.15, qw=qw, qx=qx, qy=qy, qz=qz)


# 尖点标定真值几何（issue #291，与 agent 侧会话测试一致）
TIP_TRUE = (0.008, -0.005, -0.15)
POINT_TRUE = (0.45, -0.18, 0.02)
TIP_PRESSES = ((180.0, 0.0, -90.0), (165.0, 0.0, -90.0), (180.0, 15.0, -90.0), (172.0, -12.0, 45.0))


def _tip_press_pose(rx_deg: float, ry_deg: float, rz_deg: float) -> RobotPose:
    quaternion = rpy_to_quaternion(math.radians(rx_deg), math.radians(ry_deg), math.radians(rz_deg))
    offset = rotate_vector(quaternion, TIP_TRUE)
    return RobotPose(
        x=POINT_TRUE[0] - offset[0],
        y=POINT_TRUE[1] - offset[1],
        z=POINT_TRUE[2] - offset[2],
        qw=quaternion[0],
        qx=quaternion[1],
        qy=quaternion[2],
        qz=quaternion[3],
    )


class _FakeRobot:
    def __init__(self, pose: RobotPose):
        self.pose = pose

    async def get_pose(self):
        return self.pose

    async def probe(self):
        return True


class _FakeWaypoints:
    def __init__(self):
        self._pose = _nominal_pose()

    def get(self, name):
        return self._pose if name == SOURCE_AREA_OBS else None


class _FakeMotion:
    def __init__(self, robot):
        self.robot = robot

    async def jog_rotation(self, droll, dpitch, dyaw):
        pose = self.robot.pose
        qw, qx, qy, qz = rpy_to_quaternion(pose.rx + droll, pose.ry + dpitch, pose.rz + dyaw)
        self.robot.pose = RobotPose(x=pose.x, y=pose.y, z=pose.z, qw=qw, qx=qx, qy=qy, qz=qz)
        return True

    async def jog_translation(self, dx, dy, dz):
        pose = self.robot.pose
        self.robot.pose = RobotPose(
            x=pose.x + dx, y=pose.y + dy, z=pose.z + dz, qw=pose.qw, qx=pose.qx, qy=pose.qy, qz=pose.qz
        )
        return True


class _FakeMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_placement(self):
        return self._motion


@pytest.fixture()
def client(tmp_path):
    robot = _FakeRobot(_nominal_pose())
    motion = _FakeMotion(robot)
    service = VerticalityCalibrationService(
        robot=robot,
        waypoints=_FakeWaypoints(),
        store=VerticalityStore(calibration_root=tmp_path / "calib"),
        config=AppConfig(_env_file=None, vision_backend="opencv"),
        motion=_FakeMotionManager(motion),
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
        client.robot.pose = _tip_press_pose(rx, ry, rz)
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

    response = client.client.delete("/api/verticality/correction")
    assert response.status_code == 200
    body = response.json()
    assert body["calibrated"] is False
    assert body["correction_angle_deg"] is None


def test_delete_correction_during_session_is_409(client):
    assert client.client.post("/api/verticality/session/start", json={"scene_confirmed": True}).status_code == 200
    response = client.client.delete("/api/verticality/correction")  # jogging 阶段
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_active"


def test_delete_tool_tip_returns_public_contract(client):
    _reach_tip_stage(client)
    confirmed = client.client.post("/api/verticality/session/tip/confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["tool_tip"] is not None

    response = client.client.delete("/api/verticality/tool-tip")
    assert response.status_code == 200
    assert response.json()["tool_tip"] is None


def test_delete_tool_tip_during_session_is_409(client):
    _reach_tip_stage(client)  # 尖点标定阶段
    response = client.client.delete("/api/verticality/tool-tip")
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_active"
