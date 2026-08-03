"""运动配置 REST 契约：真实配置仓库，仅替换机器人查询边界。"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.gui.api.motion import create_motion_router
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.client import MotionProfileParameters, RobotCommandError

_FRONTEND_API = Path(__file__).resolve().parents[2] / "src" / "embodied_agent" / "gui" / "frontend" / "src" / "api.js"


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


def _client(tmp_path, *, query_error: Exception | None = None):
    robot = _RobotBoundary(query_error=query_error)
    repository = MotionConfigurationRepository.create(tmp_path / "assignments.json")
    motion = MotionManager(repository, robot)
    app = FastAPI()
    app.include_router(create_motion_router(motion, robot), prefix="/api")
    return TestClient(app), repository


def test_configuration_returns_complete_catalog_and_assignments(tmp_path):
    client, _repository = _client(tmp_path)

    response = client.get("/api/motion/configuration")

    assert response.status_code == 200
    body = response.json()
    assert body["revision"] == 1
    assert body["profiles"] == ["VERY_SLOW", "SLOW", "MEDIUM", "FAST", "VERY_FAST"]
    assert len(body["actions"]) == 45
    assert len(body["assignments"]) == 45
    first = body["actions"][0]
    assert first == {
        "id": "task1.task_card_observation",
        "flow": "task1",
        "label": "前往任务卡观察位",
        "default_profile": "MEDIUM",
        "recommended_max": "VERY_FAST",
        "risk_level": "transit",
        "over_recommended": False,
        "override_confirmed": False,
    }


def test_configuration_save_uses_expected_revision_and_full_draft(tmp_path):
    client, repository = _client(tmp_path)
    current = client.get("/api/motion/configuration").json()
    assignments = current["assignments"]
    assignments["task1.task_card_observation"] = "FAST"

    saved = client.put(
        "/api/motion/configuration",
        json={"expected_revision": current["revision"], "assignments": assignments, "confirmations": []},
    )

    assert saved.status_code == 200
    assert saved.json()["revision"] == 2
    assert repository.load().profile_for("task1.task_card_observation") == "FAST"


def test_revision_conflict_returns_409_without_overwriting(tmp_path):
    client, repository = _client(tmp_path)
    current = client.get("/api/motion/configuration").json()

    response = client.put(
        "/api/motion/configuration",
        json={"expected_revision": 99, "assignments": current["assignments"], "confirmations": []},
    )

    assert response.status_code == 409
    assert response.json()["detail"] == {"reason": "revision_conflict", "current_revision": 1}
    assert repository.load().revision == 1


def test_over_recommended_requires_and_accepts_explicit_confirmation(tmp_path):
    client, repository = _client(tmp_path)
    current = client.get("/api/motion/configuration").json()
    assignments = current["assignments"]
    action_id = "manual.relative_translation"
    assignments[action_id] = "FAST"

    rejected = client.put(
        "/api/motion/configuration",
        json={"expected_revision": 1, "assignments": assignments, "confirmations": []},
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
        json={
            "expected_revision": 1,
            "assignments": assignments,
            "confirmations": [
                {"action_id": action_id, "selected_profile": "FAST", "recommended_max": "SLOW"}
            ],
        },
    )
    assert saved.status_code == 200
    snapshot = repository.load()
    assert snapshot.is_over_recommended(action_id) is True
    assert snapshot.is_override_confirmed(action_id) is True


def test_incomplete_draft_is_rejected_without_partial_save(tmp_path):
    client, repository = _client(tmp_path)
    assignments = client.get("/api/motion/configuration").json()["assignments"]
    assignments.pop("task1.return_home")

    response = client.put(
        "/api/motion/configuration",
        json={"expected_revision": 1, "assignments": assignments, "confirmations": []},
    )

    assert response.status_code == 400
    assert repository.load().revision == 1


def test_profiles_returns_live_lua_parameters(tmp_path):
    client, _repository = _client(tmp_path)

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


def test_profiles_query_failure_is_readable_and_does_not_block_configuration(tmp_path):
    client, _repository = _client(tmp_path, query_error=RobotCommandError("不支持查询"))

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
