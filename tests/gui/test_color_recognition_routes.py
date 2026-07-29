"""实验性任务二颜色识别会话 REST 契约。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.config import AppConfig
from embodied_agent.gui.routes import create_router


def _client(tmp_path):
    config = AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    gui = MagicMock()
    gui.agent_running = True
    gui.get_color_recognition_debug_session.return_value = {"state": "inactive", "steps": []}
    gui.create_color_recognition_debug_session = AsyncMock(return_value={"state": "ready", "total": 2, "steps": []})
    gui.run_next_color_recognition_debug_step = AsyncMock(
        return_value={"state": "ready", "current_step": 2, "steps": []}
    )
    app = FastAPI()
    app.include_router(create_router(gui, config))
    return TestClient(app), gui


def test_color_recognition_session_rest_contract(tmp_path):
    client, gui = _client(tmp_path)

    assert client.get("/api/color-recognition/session").json()["state"] == "inactive"
    created = client.post(
        "/api/color-recognition/session",
        json={
            "scene_reset_confirmed": True,
            "steps": [
                {"block_color": "红", "target_color": "黄"},
                {"block_color": "绿", "target_color": "红"},
            ],
        },
    )
    assert created.status_code == 200
    assert created.json()["state"] == "ready"
    next_step = client.post("/api/color-recognition/session/next")
    assert next_step.status_code == 200
    assert next_step.json()["current_step"] == 2
    gui.create_color_recognition_debug_session.assert_awaited_once()
    gui.run_next_color_recognition_debug_step.assert_awaited_once()
