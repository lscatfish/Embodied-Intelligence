"""EAI_BOX bridge .env 读写测试。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.config import AppConfig
from embodied_agent.gui import env_file
from embodied_agent.gui.routes import create_router
from embodied_agent.gui.server import GuiServer


def _client(tmp_path):
    config = AppConfig(
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    gui = GuiServer(config)
    app = FastAPI()
    app.include_router(create_router(gui, config))
    return TestClient(app)


def _write_env(tmp_path, content: str) -> None:
    env_file.ENV_PATH = tmp_path / ".env"
    env_file.ENV_PATH.write_text(content, encoding="utf-8")


@pytest.fixture(autouse=True)
def _patch_env_path(tmp_path, monkeypatch):
    monkeypatch.setattr(env_file, "ENV_PATH", tmp_path / ".env")


# ─── 单元测试 ───


def test_read_bridge_env_parses_keys():
    env_file.ENV_PATH.write_text(
        "# comment\nAUBO_SPEECH_PC_HTTP_PORT=8765\nAUBO_SPEECH_SAMPLE_RATE=16000\n",
        encoding="utf-8",
    )
    data = env_file.read_bridge_env()
    assert data["AUBO_SPEECH_PC_HTTP_PORT"] == "8765"
    assert data["AUBO_SPEECH_SAMPLE_RATE"] == "16000"
    assert "# comment" not in data


def test_update_bridge_env_replaces_value_and_keeps_comment():
    env_file.ENV_PATH.write_text(
        "# keep me\nAUBO_SPEECH_PC_HTTP_PORT=8765\nAUBO_SPEECH_LOG_INGEST_PORT=8081\n",
        encoding="utf-8",
    )
    env_file.update_bridge_env({"AUBO_SPEECH_PC_HTTP_PORT": "9999"})
    text = env_file.ENV_PATH.read_text(encoding="utf-8")
    assert "AUBO_SPEECH_PC_HTTP_PORT=9999" in text
    assert "AUBO_SPEECH_LOG_INGEST_PORT=8081" in text
    assert "# keep me" in text


def test_update_bridge_env_appends_missing_key():
    env_file.ENV_PATH.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    env_file.update_bridge_env({"AUBO_SPEECH_LOG_INGEST_PORT": "9090"})
    text = env_file.ENV_PATH.read_text(encoding="utf-8")
    assert "AUBO_SPEECH_LOG_INGEST_PORT=9090" in text


def test_validate_rejects_non_int():
    env_file.ENV_PATH.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    with pytest.raises(ValueError, match="必须是整数"):
        env_file.update_bridge_env({"AUBO_SPEECH_PC_HTTP_PORT": "abc"})


def test_validate_rejects_empty_value():
    env_file.ENV_PATH.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不能为空"):
        env_file.update_bridge_env({"AUBO_SPEECH_PC_HTTP_PORT": "  "})


def test_ensure_env_exists_creates_default():
    assert not env_file.ENV_PATH.exists()
    data = env_file.read_bridge_env()
    assert data["AUBO_SPEECH_PC_HTTP_PORT"] == "8765"
    assert env_file.ENV_PATH.exists()


# ─── 路由集成测试 ───


def test_api_get_eai_box_env(tmp_path):
    env_file.ENV_PATH.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    client = _client(tmp_path)
    res = client.get("/api/eai_box/env")
    assert res.status_code == 200
    assert res.json()["data"]["AUBO_SPEECH_PC_HTTP_PORT"] == "8765"


def test_api_update_eai_box_env(tmp_path):
    env_file.ENV_PATH.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    client = _client(tmp_path)
    res = client.post("/api/eai_box/env", json={"data": {"AUBO_SPEECH_PC_HTTP_PORT": "9999"}})
    assert res.status_code == 200
    assert "AUBO_SPEECH_PC_HTTP_PORT=9999" in env_file.ENV_PATH.read_text(encoding="utf-8")


def test_api_update_eai_box_env_rejects_invalid_int(tmp_path):
    env_file.ENV_PATH.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    client = _client(tmp_path)
    res = client.post("/api/eai_box/env", json={"data": {"AUBO_SPEECH_PC_HTTP_PORT": "abc"}})
    assert res.status_code == 400
