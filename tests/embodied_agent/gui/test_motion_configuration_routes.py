# SPDX-License-Identifier: Apache-2.0
"""运动配置 REST 契约：真实配置仓库，仅替换机器人查询边界。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.gui.api.motion import create_motion_router
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.client import MotionProfileParameters, RobotCommandError

# payloads.py 同目录导入（issue #595，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import motion_configuration  # noqa: E402

_FRONTEND_API = Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "gui" / "frontend" / "src" / "api.js"


class _RobotBoundary:
    def __init__(self, *, query_error: Exception | None = None):
        self._query_error = query_error

    async def get_motion_profiles(self):
        if self._query_error is not None:
            raise self._query_error
        return {
            "VERY_SLOW": MotionProfileParameters(0.05, 0.075, 0.025, 0.05),
            "SLOW": MotionProfileParameters(0.10, 0.15, 0.05, 0.10),
            "MEDIUM": MotionProfileParameters(0.20, 0.30, 0.10, 0.20),
            "FAST": MotionProfileParameters(0.40, 0.60, 0.20, 0.40),
            "VERY_FAST": MotionProfileParameters(0.80, 1.20, 0.40, 0.80),
        }


@pytest.fixture
def motion_client(tmp_path, make_client):
    """真实配置仓库 + 机械臂查询边界替身；HTTP 容器装配走 conftest 工厂（issue #683）。"""

    def _make(*, query_error: Exception | None = None):
        robot = _RobotBoundary(query_error=query_error)
        repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
        motion = MotionManager(repository, robot)
        return make_client(create_motion_router(motion, robot), prefix="/api"), repository

    return _make


def test_configuration_returns_complete_catalog_and_assignments(motion_client):
    client, _repository = motion_client()

    response = client.get("/api/motion/configuration")

    assert response.status_code == 200
    body = response.json()
    assert body["revision"] == 1
    assert body["profiles"] == ["VERY_SLOW", "SLOW", "MEDIUM", "FAST", "VERY_FAST"]
    assert len(body["actions"]) == 39  # 2026-09-25 +homography.self_check_rotate（舞步旋转段 MEDIUM）
    assert len(body["assignments"]) == 39
    first = body["actions"][0]
    assert first == {
        "id": "task1.task_card_observation",
        "flow": "task1",
        "label": "前往场景拍照位",
        "default_profile": "MEDIUM",
        "recommended_max": "VERY_FAST",
        "risk_level": "transit",
        "over_recommended": False,
        "override_confirmed": False,
    }


def test_configuration_save_uses_expected_revision_and_full_draft(motion_client):
    client, repository = motion_client()
    current = client.get("/api/motion/configuration").json()
    assignments = current["assignments"]
    assignments["task1.task_card_observation"] = "FAST"

    saved = client.put(
        "/api/motion/configuration",
        json=motion_configuration(current["revision"], assignments),
    )

    assert saved.status_code == 200
    assert saved.json()["revision"] == 2
    assert repository.load().profile_for("task1.task_card_observation") == "FAST"


def test_revision_conflict_returns_409_without_overwriting(motion_client):
    client, repository = motion_client()
    current = client.get("/api/motion/configuration").json()

    response = client.put(
        "/api/motion/configuration",
        json=motion_configuration(99, current["assignments"]),
    )

    assert response.status_code == 409
    assert response.json()["detail"] == {"reason": "revision_conflict", "current_revision": 1}
    assert repository.load().revision == 1


def test_over_recommended_requires_and_accepts_explicit_confirmation(motion_client):
    client, repository = motion_client()
    current = client.get("/api/motion/configuration").json()
    assignments = current["assignments"]
    action_id = "manual.relative_translation"
    assignments[action_id] = "FAST"

    rejected = client.put(
        "/api/motion/configuration",
        json=motion_configuration(1, assignments),
    )

    assert rejected.status_code == 409
    assert rejected.json()["detail"] == {
        "reason": "override_confirmation_required",
        "risks": [
            {
                "action_id": action_id,
                "label": "相对平移",
                "selected_profile": "FAST",
                "recommended_max": "SLOW",
            }
        ],
    }

    saved = client.put(
        "/api/motion/configuration",
        json=motion_configuration(
            1,
            assignments,
            confirmations=[{"action_id": action_id, "selected_profile": "FAST", "recommended_max": "SLOW"}],
        ),
    )
    assert saved.status_code == 200
    snapshot = repository.load()
    assert snapshot.is_over_recommended(action_id) is True
    assert snapshot.is_override_confirmed(action_id) is True


def test_incomplete_draft_is_rejected_without_partial_save(motion_client):
    client, repository = motion_client()
    assignments = client.get("/api/motion/configuration").json()["assignments"]
    assignments.pop("task1.return_home")

    response = client.put(
        "/api/motion/configuration",
        json=motion_configuration(1, assignments),
    )

    assert response.status_code == 400
    assert repository.load().revision == 1


def test_profiles_returns_live_lua_parameters(motion_client):
    client, _repository = motion_client()

    response = client.get("/api/motion/profiles")

    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["profiles"][-1] == {
        "id": "VERY_FAST",
        "joint_velocity": 0.8,
        "joint_acceleration": 1.2,
        "end_velocity": 0.4,
        "end_acceleration": 0.8,
    }


def test_profiles_query_failure_is_readable_and_does_not_block_configuration(motion_client):
    client, _repository = motion_client(query_error=RobotCommandError("不支持查询"))

    profiles = client.get("/api/motion/profiles")

    assert profiles.status_code == 200
    assert profiles.json() == {"available": False, "profiles": [], "message": "无法读取机器人运动档案"}
    assert client.get("/api/motion/configuration").status_code == 200


def test_frontend_motion_api_matches_rest_contract():
    source = _FRONTEND_API.read_text(encoding="utf-8")

    assert "getMotionConfiguration: () => request('GET', '/motion/configuration')" in source
    assert "request('PUT', '/motion/configuration'" in source
    assert "getMotionProfiles: () => request('GET', '/motion/profiles')" in source
    for field in ("expected_revision: expectedRevision", "assignments", "confirmations"):
        assert field in source
