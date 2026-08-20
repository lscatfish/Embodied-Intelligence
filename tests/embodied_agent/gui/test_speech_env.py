"""根 .env 唤醒引擎（AUBO_SPEECH_WAKEUP_ENGINE）读写测试。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.camera_model_store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.ops import speech_box_env, speech_env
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
    app.include_router(create_router(gui, config, camera_model_store=CameraModelStore(tmp_path / "camera_model.json")))
    return TestClient(app)


@pytest.fixture(autouse=True)
def _patch_env_path(tmp_path, monkeypatch):
    monkeypatch.setattr(speech_env, "ENV_PATH", tmp_path / ".env")
    # 切引擎会同步写 speech_dist/.env（盒子端推理包配置），隔离到临时目录
    monkeypatch.setattr(speech_box_env, "ENV_PATH", tmp_path / "speech_dist" / ".env")


# ─── 单元测试 ───


def test_read_returns_default_when_env_missing():
    assert speech_env.read_wakeup_engine() == "azure"


def test_read_returns_default_when_key_absent():
    speech_env.ENV_PATH.write_text("OPENAI_API_KEY=sk-xxx\n", encoding="utf-8")
    assert speech_env.read_wakeup_engine() == "azure"


def test_read_parses_configured_engine():
    speech_env.ENV_PATH.write_text("AUBO_SPEECH_WAKEUP_ENGINE=kws\n", encoding="utf-8")
    assert speech_env.read_wakeup_engine() == "kws"


def test_read_falls_back_on_invalid_value():
    speech_env.ENV_PATH.write_text("AUBO_SPEECH_WAKEUP_ENGINE=bogus\n", encoding="utf-8")
    assert speech_env.read_wakeup_engine() == "azure"


def test_update_replaces_value_and_keeps_other_lines():
    speech_env.ENV_PATH.write_text(
        "# keep me\nOPENAI_API_KEY=sk-xxx\nAUBO_SPEECH_WAKEUP_ENGINE=azure\n",
        encoding="utf-8",
    )
    speech_env.update_wakeup_engine("kws")
    text = speech_env.ENV_PATH.read_text(encoding="utf-8")
    assert "AUBO_SPEECH_WAKEUP_ENGINE=kws" in text
    assert "# keep me" in text
    assert "OPENAI_API_KEY=sk-xxx" in text


def test_update_appends_key_when_absent():
    speech_env.ENV_PATH.write_text("OPENAI_API_KEY=sk-xxx", encoding="utf-8")
    speech_env.update_wakeup_engine("kws")
    text = speech_env.ENV_PATH.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY=sk-xxx\n" in text
    assert text.endswith("AUBO_SPEECH_WAKEUP_ENGINE=kws\n")


def test_update_creates_env_when_missing():
    speech_env.update_wakeup_engine("azure")
    assert speech_env.ENV_PATH.read_text(encoding="utf-8") == "AUBO_SPEECH_WAKEUP_ENGINE=azure\n"


def test_update_rejects_invalid_engine():
    with pytest.raises(ValueError, match="azure / kws"):
        speech_env.update_wakeup_engine("picovoice")


# ─── 路由集成测试 ───


def test_api_get_speech_env(tmp_path):
    speech_env.ENV_PATH.write_text("AUBO_SPEECH_WAKEUP_ENGINE=kws\n", encoding="utf-8")
    client = _client(tmp_path)
    res = client.get("/api/speech/env")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert data["wakeup_engine"] == "kws"
    assert set(data["readiness"]) == {"azure", "kws"}
    assert all(isinstance(v, bool) for v in data["readiness"].values())


def test_api_update_speech_env(tmp_path):
    client = _client(tmp_path)
    res = client.post("/api/speech/env", json={"wakeup_engine": "kws"})
    assert res.status_code == 200
    assert res.json()["box_env_synced"] is True
    assert "AUBO_SPEECH_WAKEUP_ENGINE=kws" in speech_env.ENV_PATH.read_text(encoding="utf-8")
    # 盒子端推理包配置同步（US10：前端切引擎，盒子端推理使用同样的引擎）
    box_data = speech_box_env.read_speech_box_env()
    assert box_data["AUBO_SPEECH_WAKEUP_ENGINE"] == "kws"


def test_api_update_speech_env_rejects_invalid(tmp_path):
    client = _client(tmp_path)
    res = client.post("/api/speech/env", json={"wakeup_engine": "bogus"})
    assert res.status_code == 400
    assert not speech_env.ENV_PATH.exists()
    assert not speech_box_env.ENV_PATH.exists()
