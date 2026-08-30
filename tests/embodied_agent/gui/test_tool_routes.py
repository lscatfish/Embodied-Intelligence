# SPDX-License-Identifier: Apache-2.0
"""吸盘工具标定 REST 接缝（issue #735：杯尖双触从相机标定序列拆出为独立工具标定会话）。

服务层业务语义（双触解算 / z 窗口 / 解算拒收清空重触 / skip 置零发布 / 会话内 jog /
删除 / 指纹失效链）已在 calibration 侧 test_tool_session.py 锁定；本文件只锁
**路由适配层**（test_tool_session.py 同族先例 test_verticality_routes.py）：通用步骤
端点 ``/tool/session/step/{step_id}/...`` 与旁路端点 start/cancel/end/delete 的
HTTP 映射 + 错误码转换。几何常量与 I/O 替身复用 calibration 侧 calibration_session_testkit
（跨目录 sys.path 先例同 camera_model_testkit），不复刻。
"""

from __future__ import annotations

import math
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

# 跨目录导入测试工具（calibration 目录 calibration_session_testkit 依赖 vision 目录
# camera_model_testkit——两目录都入 sys.path，同 test_tool_session.py 先例）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "calibration"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from calibration_session_testkit import (  # noqa: E402
    SWEEP_ANCHOR_POSE,
    SWEEP_OBS,
    SWEEP_WAYPOINTS,
    FakeMotionManager,
    FakeRobot,
    FakeWaypoints,
)
from camera_model_testkit import ANCHOR_TOUCH  # noqa: E402

from embodied_agent.calibration.tool import ToolCalibrationService, ToolCalibrationStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.gui.api.tool import create_tool_router  # noqa: E402
from embodied_agent.robot.motion_hub import MotionControlHub  # noqa: E402
from robot_protocol.pose import RobotPose, rpy_to_quaternion  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402

ANCHOR_POSE = SWEEP_ANCHOR_POSE


@pytest.fixture()
def tool_client(tmp_path, make_client):
    """服务自备 + I/O 替身（FakeRobot/FakeMotionManager），HTTP 容器装配走 make_client（issue #683）。

    gui 用 MagicMock + 真 MotionControlHub（tool 路由只需 hub 激活/释放）；
    缺省臂位 = ANCHOR_POSE（start 时吸盘已贴到标定块顶面中心）。
    """
    robot = FakeRobot(ANCHOR_POSE)
    service = ToolCalibrationService(
        robot=robot,
        waypoints=FakeWaypoints(SWEEP_WAYPOINTS),
        store=ToolCalibrationStore(calibration_root=tmp_path / "calibration"),
        config=AppConfig(_env_file=None, anchor_min_drop_m=0.05),
        motion=FakeMotionManager(robot),
        is_task_busy=lambda: False,
    )
    gui = MagicMock()
    gui.motion_hub = MotionControlHub()
    return (
        make_client(create_tool_router(gui, service), prefix="/api"),
        service,
        robot,
        gui,
    )


class TestToolSessionRoutes:
    """tool 会话 REST 接缝：start/prepare/confirm/skip/cancel/end/delete 的 HTTP 映射与错误码转换。

    原 homography 路由的 tip 端点用例（test_calibration_api.py::TestTipTouchApi）随
    杯尖双触拆出（issue #735）迁移至此——等价断言走 /api/tool/session/step/tip/...，
    路由适配层语义逐位保持。
    """

    def test_start_anchor_guard_and_tip_first_step(self, tool_client):
        """start：臂停在观察位高度 → 400（anchor z 校验，不建会话）；贴块顶 →
        200 且首步为 tip、hub 激活 tool。"""
        client, service, robot, gui = tool_client
        robot.pose = replace(robot.pose, z=SWEEP_OBS.z)  # 观察位高度（z 校验必拒）
        resp = client.post("/api/tool/session/start", json={"waypoint": TARGET_AREA_OBS})
        assert resp.status_code == 400
        assert "标定块顶面" in resp.json()["detail"]
        assert client.get("/api/tool/session").json()["active"] is False

        robot.pose = ANCHOR_POSE
        resp = client.post("/api/tool/session/start", json={"waypoint": TARGET_AREA_OBS})
        assert resp.status_code == 200
        data = resp.json()
        assert data["stage"] == "tip"  # 单步序列，start 后即 tip
        assert data["active"] is True
        assert data["anchor"]["z"] == pytest.approx(ANCHOR_TOUCH)
        assert robot.moves == []  # start 不移动机器人
        assert gui.motion_hub.active == "tool"

    def test_step_endpoints_phase_guards(self, tool_client):
        """未开始会话：序列端点一律 409（服务错误码透传）；tip 单步序列下
        locate/sweep 等序列外步骤 400（未知步骤）。"""
        client, _, _, _ = tool_client
        assert client.post("/api/tool/session/step/tip/prepare", json={"side": "pos"}).status_code == 409
        assert client.post("/api/tool/session/step/tip/confirm", json={"side": "pos"}).status_code == 409

        assert client.post("/api/tool/session/start", json={"waypoint": TARGET_AREA_OBS}).status_code == 200
        # tip 单步序列：无 locate/sweep 步骤，越步驱动 400
        assert client.post("/api/tool/session/step/locate/confirm").status_code == 400
        assert client.post("/api/tool/session/step/sweep/confirm").status_code == 400

    def test_tip_prepare_moves_to_offset_yaw_pose(self, tool_client):
        """issue #734：prepare = 抬 50mm 余量转 rz+45° 后自动下降回 anchor 接触高度；
        非法 side 400。"""
        client, _, robot, _ = tool_client
        assert client.post("/api/tool/session/start", json={"waypoint": TARGET_AREA_OBS}).status_code == 200
        resp = client.post("/api/tool/session/step/tip/prepare", json={"side": "pos"})
        assert resp.status_code == 200
        pose = robot.pose
        assert pose.x == pytest.approx(ANCHOR_POSE.x)  # anchor xy
        assert pose.y == pytest.approx(ANCHOR_POSE.y)
        assert pose.z == pytest.approx(ANCHOR_TOUCH)  # 自动下降回 anchor 接触高度（不再停在 +50mm）
        # 观察位 rz 偏 +45°（rz 归一化到 ±180°，按 mod 360 对齐比较）
        assert math.degrees(pose.rz) % 360 == pytest.approx((math.degrees(SWEEP_OBS.rz) + 45.0) % 360)
        # 非法 side
        assert client.post("/api/tool/session/step/tip/prepare", json={"side": "up"}).status_code == 400

    def test_tip_confirm_z_guard_and_skip_flow(self, tool_client):
        """confirm z 窗口守卫（修偏抬离 → 400）；回到接触高度 → 记录触摸；
        只触一侧即 skip → 置零发布（stage complete）。"""
        client, _, robot, gui = tool_client
        assert client.post("/api/tool/session/start", json={"waypoint": TARGET_AREA_OBS}).status_code == 200
        assert client.post("/api/tool/session/step/tip/prepare", json={"side": "pos"}).status_code == 200
        # prepare 已自动下降到接触高度；模拟人工修偏抬离 20mm → z 窗口 400
        qw, qx, qy, qz = rpy_to_quaternion(0.0, 0.0, math.radians(45.0))
        robot.pose = RobotPose(x=ANCHOR_POSE.x, y=ANCHOR_POSE.y, z=0.11, qw=qw, qx=qx, qy=qy, qz=qz)
        assert client.post("/api/tool/session/step/tip/confirm", json={"side": "pos"}).status_code == 400
        # 回到接触高度 → 确认记录（双触未齐，不完成）
        robot.pose = RobotPose(
            x=ANCHOR_POSE.x + 0.01, y=ANCHOR_POSE.y + 0.01, z=ANCHOR_TOUCH, qw=qw, qx=qx, qy=qy, qz=qz
        )
        resp = client.post("/api/tool/session/step/tip/confirm", json={"side": "pos"})
        assert resp.status_code == 200
        assert resp.json()["tip_touches"] == ["pos"]
        assert resp.json()["active"] is True
        # 只触一侧即跳过 → 置零发布（stage complete），hub 释放
        resp = client.post("/api/tool/session/step/tip/skip")
        assert resp.status_code == 200
        assert resp.json()["stage"] == "complete"
        assert resp.json()["tip_eccentricity_xy"] is None
        assert resp.json()["calibrated"] is False
        assert gui.motion_hub.active is None

    def test_cancel_and_end_error_mapping(self, tool_client):
        """cancel 200 清会话释放 hub；非完成态 end 409（错误码透传）。"""
        client, _, _, gui = tool_client
        # 空闲态 cancel：200 幂等
        assert client.post("/api/tool/session/cancel").status_code == 200
        assert client.post("/api/tool/session/start", json={"waypoint": TARGET_AREA_OBS}).status_code == 200
        assert gui.motion_hub.active == "tool"
        # 会话进行中 end → 409
        resp = client.post("/api/tool/session/end")
        assert resp.status_code == 409
        assert "不在完成态" in resp.json()["detail"]
        # cancel 清会话 + 释放 hub
        assert client.post("/api/tool/session/cancel").status_code == 200
        assert client.get("/api/tool/session").json()["active"] is False
        assert gui.motion_hub.active is None

    def test_delete_eccentricity_error_mapping(self, tool_client):
        """删除偏心：未二次确认 409；会话进行中 409；确认后删除成功（calibrated=False）。"""
        client, _, robot, _ = tool_client
        assert client.post("/api/tool/session/start", json={"waypoint": TARGET_AREA_OBS}).status_code == 200
        # 会话进行中删除 → 409（会话空闲守卫）
        resp = client.delete("/api/tool/eccentricity?confirmed=true")
        assert resp.status_code == 409
        assert "会话进行中" in resp.json()["detail"]
        # 完成一版测量后再删除：未二次确认 → 409
        touches = _touch_poses((0.004, 0.002))
        for side in ("pos", "neg"):
            robot.pose = touches[side]
            assert client.post("/api/tool/session/step/tip/confirm", json={"side": side}).status_code == 200
        assert client.post("/api/tool/session/end").status_code == 200
        resp = client.delete("/api/tool/eccentricity?confirmed=false")
        assert resp.status_code == 409
        assert "二次确认" in resp.json()["detail"]
        resp = client.delete("/api/tool/eccentricity?confirmed=true")
        assert resp.status_code == 200
        assert resp.json()["calibrated"] is False


def _touch_poses(w_true: tuple[float, float]) -> dict[str, RobotPose]:
    """由已知偏心真值合成两侧触摸法兰位姿（生产同口径：P = 法兰 + Rz(rz)·w）。"""
    rz0 = SWEEP_OBS.rz
    px = ANCHOR_POSE.x + math.cos(rz0) * w_true[0] - math.sin(rz0) * w_true[1]
    py = ANCHOR_POSE.y + math.sin(rz0) * w_true[0] + math.cos(rz0) * w_true[1]
    poses = {}
    for side, sign in (("pos", 1.0), ("neg", -1.0)):
        rz_i = rz0 + sign * math.pi / 4.0
        qw, qx, qy, qz = rpy_to_quaternion(SWEEP_OBS.rx, SWEEP_OBS.ry, rz_i)
        poses[side] = RobotPose(
            x=px - (math.cos(rz_i) * w_true[0] - math.sin(rz_i) * w_true[1]),
            y=py - (math.sin(rz_i) * w_true[0] + math.cos(rz_i) * w_true[1]),
            z=ANCHOR_TOUCH,
            qw=qw,
            qx=qx,
            qy=qy,
            qz=qz,
        )
    return poses
