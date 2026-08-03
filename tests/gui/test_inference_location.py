"""推理位置切换与盒子端部署 API 测试。

覆盖：GET/POST /speech/inference-location（前置校验、生命周期跟随、热更新）、
/speech/status 盒子模式、/eai_box/deploy 按 package 分派、/eai_box/speech_env。
先例：tests/gui/test_routes.py（FastAPI + TestClient + mock orchestrator）。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.config import AppConfig
from embodied_agent.gui.routes import create_router
from embodied_agent.gui.server import GuiServer


@pytest.fixture
def config(tmp_path, monkeypatch):
    from unittest.mock import patch as _patch

    monkeypatch.delenv("VISION_BACKEND", raising=False)
    monkeypatch.delenv("ROBOT_MODE", raising=False)
    cfg = AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    with _patch.object(AppConfig, "save"):
        yield cfg


@pytest.fixture
def gui(config):
    return GuiServer(config)


@pytest.fixture
def app(gui, config):
    application = FastAPI()
    application.include_router(create_router(gui, config, calibration=MagicMock()))
    return application


@pytest.fixture
def client(app):
    return TestClient(app)


class TestInferenceLocationGet:
    def test_default_is_pc(self, client):
        resp = client.get("/api/speech/inference-location")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["location"] == "pc"
        assert data["box_ip"] == ""


class TestInferenceLocationSwitch:
    def _set_orchestrator(self, gui):
        orchestrator = MagicMock()
        orchestrator.apply_config = AsyncMock(return_value=[])
        gui.set_orchestrator(orchestrator)
        return orchestrator

    @patch("embodied_agent.gui.api.speech._box_health", new_callable=AsyncMock)
    def test_switch_to_box_rejected_when_not_ready(self, mock_health, client, gui):
        mock_health.return_value = {"ok": False, "ready": False, "msg": "不可达"}
        gui.speech_service.stop = MagicMock()

        resp = client.post("/api/speech/inference-location", json={"location": "box", "box_ip": "10.0.0.5"})

        data = resp.json()
        assert resp.status_code == 200
        assert data["ok"] is False
        assert data["code"] == "BOX_NOT_READY"
        assert gui.config.speech_inference_location == "pc"  # 配置未变
        gui.speech_service.stop.assert_not_called()

    @patch("embodied_agent.gui.api.speech._box_health", new_callable=AsyncMock)
    def test_switch_to_box_stops_local_and_hot_applies(self, mock_health, client, gui):
        mock_health.return_value = {"ok": True, "ready": True, "msg": "已就绪"}
        gui.speech_service.stop = MagicMock(return_value={"ok": True})
        orchestrator = self._set_orchestrator(gui)

        resp = client.post("/api/speech/inference-location", json={"location": "box", "box_ip": "10.0.0.5"})

        data = resp.json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert data["location"] == "box"
        assert gui.config.speech_inference_location == "box"
        assert gui.config.speech_box_ip == "10.0.0.5"
        assert gui.config.speech_url == "http://10.0.0.5:8765"
        gui.speech_service.stop.assert_called_once()
        orchestrator.apply_config.assert_awaited_once()
        assert orchestrator.apply_config.call_args[0][0] == {"speech_url"}

    def test_switch_to_pc_starts_local(self, client, gui):
        gui.speech_service.start = MagicMock(return_value={"ok": True})
        orchestrator = self._set_orchestrator(gui)
        gui.config.speech_inference_location = "box"
        gui.config.speech_box_ip = "10.0.0.5"
        gui.config.speech_url = "http://10.0.0.5:8765"

        resp = client.post("/api/speech/inference-location", json={"location": "pc", "box_ip": ""})

        data = resp.json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert gui.config.speech_inference_location == "pc"
        assert gui.config.speech_url == "http://127.0.0.1:8765"
        gui.speech_service.start.assert_called_once()
        orchestrator.apply_config.assert_awaited_once()

    def test_switch_to_box_requires_ip(self, client):
        resp = client.post("/api/speech/inference-location", json={"location": "box", "box_ip": "  "})
        assert resp.status_code == 400

    def test_switch_invalid_location_422(self, client):
        resp = client.post("/api/speech/inference-location", json={"location": "remote"})
        assert resp.status_code == 422


class TestSpeechStatusBoxMode:
    @patch("embodied_agent.gui.api.speech._box_health", new_callable=AsyncMock)
    def test_status_reports_box_health(self, mock_health, client, gui):
        mock_health.return_value = {"ok": True, "ready": True, "msg": "已就绪"}
        gui.config.speech_inference_location = "box"
        gui.config.speech_box_ip = "10.0.0.5"

        resp = client.get("/api/speech/status")
        data = resp.json()
        assert data["location"] == "box"
        assert data["url"] == "http://10.0.0.5:8765"
        assert data["ready"] is True

    def test_status_pc_mode_has_location(self, client, gui):
        gui.speech_service.status = MagicMock(return_value={"running": False, "ready": False, "url": ""})
        resp = client.get("/api/speech/status")
        data = resp.json()
        assert data["location"] == "pc"


class TestEaiBoxDeployDispatch:
    def test_deploy_speech_uses_speech_deployer(self, client, monkeypatch):
        speech_deployer = MagicMock()
        speech_deployer.deploy = MagicMock(return_value={"ok": True, "msg": "ok", "steps": []})
        bridge_deployer = MagicMock()
        bridge_deployer.deploy = MagicMock(return_value={"ok": True, "msg": "ok", "steps": []})
        monkeypatch.setattr(
            "embodied_agent.gui.api.eai.SpeechBoxDeployer",
            MagicMock(return_value=speech_deployer),
        )
        monkeypatch.setattr(
            "embodied_agent.gui.api.eai.EaiBoxDeployer",
            MagicMock(return_value=bridge_deployer),
        )

        resp = client.post(
            "/api/eai_box/deploy",
            json={"ip": "1.2.3.4", "user": "u", "password": "p", "package": "speech", "force_models": True},
        )

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        speech_deployer.deploy.assert_called_once()
        bridge_deployer.deploy.assert_not_called()

    def test_speech_env_get(self, client, monkeypatch, tmp_path):
        monkeypatch.setattr(
            "embodied_agent.gui.ops.speech_box_env.ENV_PATH",
            tmp_path / "speech_dist" / ".env",
        )
        resp = client.get("/api/eai_box/speech_env")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert "data" in resp.json()

