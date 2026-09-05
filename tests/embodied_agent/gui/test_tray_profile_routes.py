# SPDX-License-Identifier: Apache-2.0
"""托盘建档 REST 契约测试（issue #1401，API 接缝 + 真实服务/临时目录）。

真实 builder+store+service（tmp_path），仅替换机械臂/运动/视觉 I/O 替身
（复用 agent/tray_profile 会话 testkit，跨目录 sys.path 先例同 verticality）；
只断 HTTP 契约字段与错误码，几何/局部化断言归 L1/L0。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent" / "tray_profile"))

from tray_profile_session_testkit import (  # noqa: E402
    FakeMotionManager,
    FakeRobot,
    FakeVision,
    collinear_positions,
    taught_waypoint_pose,
    untaught_waypoint_pose,
)

from embodied_agent.agent.tray_profile import TrayProfileBuilder, TrayProfileStore  # noqa: E402
from embodied_agent.agent.tray_profile.build_session import TrayProfileBuildService  # noqa: E402
from embodied_agent.gui.api.tray_profile import create_tray_profile_router  # noqa: E402


def _make_service(tmp_path, *, vision=None, task_busy=False, waypoints=None):
    """服务工厂：真实 builder+store（tmp_path），替身只伪造 robot/vision I/O。"""
    store = TrayProfileStore(tmp_path / "tray_profile")
    return TrayProfileBuildService(
        builder=TrayProfileBuilder(store),
        store=store,
        robot=FakeRobot(),
        vision=vision if vision is not None else FakeVision(),
        motion=FakeMotionManager(),
        waypoints=waypoints if waypoints is not None else {"target_area_obs": taught_waypoint_pose()},
        is_task_busy=lambda: task_busy,
    )


def _mount(service, make_client):
    return make_client(create_tray_profile_router(service), prefix="/api")


@pytest.fixture()
def client(tmp_path, make_client):
    """服务自备，HTTP 容器装配走 conftest make_client 工厂（issue #683）。"""
    service = _make_service(tmp_path)
    return SimpleNamespace(client=_mount(service, make_client), service=service, tmp_path=tmp_path)


def test_get_empty_state(client):
    """无档案空态：profile=null，会话 idle 六槽缺失。"""
    response = client.client.get("/api/tray-profile")
    assert response.status_code == 200
    body = response.json()
    assert body["profile"] is None
    assert body["session"]["stage"] == "idle"
    assert len(body["session"]["missing_slots"]) == 6


def test_start_session(client):
    """start → 200 collecting；重复 start 409 session_active。"""
    assert client.client.post("/api/tray-profile/session/start").status_code == 200
    duplicate = client.client.post("/api/tray-profile/session/start")
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["reason"] == "session_active"


def test_start_rejects_task_busy(tmp_path, make_client):
    """任务运行中（正式评审任务执行期）start 409 task_busy。"""
    service = _make_service(tmp_path, task_busy=True)
    response = _mount(service, make_client).post("/api/tray-profile/session/start")
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "task_busy"


def test_capture_accumulates_and_reports_missing(client):
    """capture：累计槽观测与证据；重复采帧 waypoint 不重复登记。"""
    assert client.client.post("/api/tray-profile/session/start").status_code == 200
    response = client.client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    assert response.status_code == 200
    session = response.json()["session"]
    assert session["stage"] == "collecting"
    assert session["missing_slots"] == []
    assert len(session["collected_slots"]) == 6
    assert len(session["evidence_ids"]) == 6
    assert session["captured_waypoints"] == ["target_area_obs"]


def test_capture_partial_slots(tmp_path, make_client):
    """部分槽：缺槽显式列出（六槽不接受部分提交）。"""
    client = _mount(_make_service(tmp_path, vision=FakeVision(empty_colors={"GREEN"})), make_client)
    assert client.post("/api/tray-profile/session/start").status_code == 200
    response = client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    assert response.status_code == 200
    assert response.json()["session"]["missing_slots"] == ["T_GREEN"]


def test_capture_requires_started_session(client):
    """未 start 时 capture/cancel/commit 409 session_not_active。"""
    response = client.client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "session_not_active"
    cancel = client.client.post("/api/tray-profile/session/cancel")
    assert cancel.status_code == 409
    assert cancel.json()["detail"]["reason"] == "session_not_active"
    commit = client.client.post("/api/tray-profile/session/commit", json={"model_id": "TEST_TRAY"})
    assert commit.status_code == 409
    assert commit.json()["detail"]["reason"] == "session_not_active"


def test_capture_waypoint_missing(client):
    """观察位未示教 409 waypoint_missing（未示教点不采帧）。"""
    assert client.client.post("/api/tray-profile/session/start").status_code == 200
    response = client.client.post("/api/tray-profile/session/capture", json={"waypoint": "not_taught"})
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "waypoint_missing"


def test_capture_untaught_builtin_waypoint_409(tmp_path, make_client):
    """内设占位点（存在但全零四元数 = 未示教）：409 waypoint_missing 而非 500。"""
    client = _mount(_make_service(tmp_path, waypoints={"target_area_obs": untaught_waypoint_pose()}), make_client)
    assert client.post("/api/tray-profile/session/start").status_code == 200
    response = client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "waypoint_missing"


def test_capture_empty_waypoint_422(client):
    """畸形载荷：空 waypoint 422（Pydantic 层拦截，不进服务）。"""
    assert client.client.post("/api/tray-profile/session/start").status_code == 200
    assert client.client.post("/api/tray-profile/session/capture", json={"waypoint": ""}).status_code == 422


def test_commit_partial_slots_409(tmp_path, make_client):
    """部分槽提交 409 incomplete_slots：六槽齐才可建档。"""
    client = _mount(_make_service(tmp_path, vision=FakeVision(empty_colors={"PURPLE"})), make_client)
    assert client.post("/api/tray-profile/session/start").status_code == 200
    client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    response = client.post("/api/tray-profile/session/commit", json={"model_id": "TEST_TRAY"})
    assert response.status_code == 409
    assert response.json()["detail"]["reason"] == "incomplete_slots"
    # 失败后 GET 仍无档案（旧档案不变）
    assert client.get("/api/tray-profile").json()["profile"] is None


def test_commit_creates_new_revision(client):
    """六槽齐 commit → revision 1 档案并返回；后续 GET 可读。"""
    assert client.client.post("/api/tray-profile/session/start").status_code == 200
    client.client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    response = client.client.post("/api/tray-profile/session/commit", json={"model_id": "TEST_TRAY"})
    assert response.status_code == 200
    profile = response.json()["profile"]
    assert profile["revision"] == 1
    assert profile["model_id"] == "TEST_TRAY"
    assert len(profile["slots"]) == 6
    assert response.json()["session"]["stage"] == "idle"
    assert client.client.get("/api/tray-profile").json()["profile"]["revision"] == 1


def test_commit_invalid_geometry_keeps_archives(tmp_path, make_client):
    """几何非法（共线）commit 400：不产生档案、get 仍空态；revision 不推进。"""
    client = _mount(_make_service(tmp_path, vision=FakeVision(positions=collinear_positions())), make_client)
    assert client.post("/api/tray-profile/session/start").status_code == 200
    client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    response = client.post("/api/tray-profile/session/commit", json={"model_id": "TEST_TRAY"})
    assert response.status_code == 400
    assert response.json()["detail"]["reason"] == "invalid_observations"
    assert client.get("/api/tray-profile").json()["profile"] is None


def test_revision_monotonic_and_old_archive_kept(client):
    """连续两次建档 revision 单调递增，旧档案文件保留。"""
    assert client.client.post("/api/tray-profile/session/start").status_code == 200
    client.client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    assert client.client.post("/api/tray-profile/session/commit", json={"model_id": "TEST_TRAY"}).status_code == 200

    assert client.client.post("/api/tray-profile/session/start").status_code == 200
    client.client.post("/api/tray-profile/session/capture", json={"waypoint": "target_area_obs"})
    second = client.client.post("/api/tray-profile/session/commit", json={"model_id": "TEST_TRAY"})
    assert second.status_code == 200
    assert second.json()["profile"]["revision"] == 2
    root = Path(client.tmp_path) / "tray_profile"
    assert (root / "rev-0001.json").is_file()
    assert (root / "rev-0002.json").is_file()


def test_cancel_discards_session(client):
    """cancel 丢弃会话；取消后 GET 回 idle 且无档案。"""
    assert client.client.post("/api/tray-profile/session/start").status_code == 200
    response = client.client.post("/api/tray-profile/session/cancel")
    assert response.status_code == 200
    body = response.json()
    assert body["session"]["stage"] == "idle"
    assert body["profile"] is None
