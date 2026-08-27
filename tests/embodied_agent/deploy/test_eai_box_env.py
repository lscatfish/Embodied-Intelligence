# SPDX-License-Identifier: Apache-2.0
"""EAI_BOX bridge .env 读写测试。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.camera.store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.ops import env_file, host_info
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
    app.include_router(
        create_router(gui, config, camera_model_store=CameraModelStore(tmp_path / "camera_model.json"))
    )
    return TestClient(app)


@pytest.fixture(autouse=True)
def _patch_env_path(tmp_path, monkeypatch):
    # frozen 实例不改字段，整体换成指向 tmp_path 的临时实例
    monkeypatch.setattr(env_file, "BRIDGE_ENV", replace(env_file.BRIDGE_ENV, env_path=tmp_path / ".env"))


# ─── 单元测试 ───


def test_read_bridge_env_parses_keys():
    env_file.BRIDGE_ENV.env_path.write_text(
        "# comment\nAUBO_SPEECH_PC_HTTP_PORT=8765\nAUBO_SPEECH_SAMPLE_RATE=16000\n",
        encoding="utf-8",
    )
    data = env_file.BRIDGE_ENV.read()
    assert data["AUBO_SPEECH_PC_HTTP_PORT"] == "8765"
    assert data["AUBO_SPEECH_SAMPLE_RATE"] == "16000"
    assert "# comment" not in data


def test_update_bridge_env_replaces_value_and_keeps_comment():
    env_file.BRIDGE_ENV.env_path.write_text(
        "# keep me\nAUBO_SPEECH_PC_HTTP_PORT=8765\nAUBO_SPEECH_LOG_INGEST_PORT=8081\n",
        encoding="utf-8",
    )
    env_file.BRIDGE_ENV.update({"AUBO_SPEECH_PC_HTTP_PORT": "9999"})
    text = env_file.BRIDGE_ENV.env_path.read_text(encoding="utf-8")
    assert "AUBO_SPEECH_PC_HTTP_PORT=9999" in text
    assert "AUBO_SPEECH_LOG_INGEST_PORT=8081" in text
    assert "# keep me" in text


def test_update_bridge_env_appends_missing_key():
    env_file.BRIDGE_ENV.env_path.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    env_file.BRIDGE_ENV.update({"AUBO_SPEECH_LOG_INGEST_PORT": "9090"})
    text = env_file.BRIDGE_ENV.env_path.read_text(encoding="utf-8")
    assert "AUBO_SPEECH_LOG_INGEST_PORT=9090" in text


def test_validate_rejects_non_int():
    env_file.BRIDGE_ENV.env_path.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    with pytest.raises(ValueError, match="必须是整数"):
        env_file.BRIDGE_ENV.update({"AUBO_SPEECH_PC_HTTP_PORT": "abc"})


def test_validate_rejects_empty_value():
    env_file.BRIDGE_ENV.env_path.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    with pytest.raises(ValueError, match="不能为空"):
        env_file.BRIDGE_ENV.update({"AUBO_SPEECH_PC_HTTP_PORT": "  "})


def test_ensure_env_exists_creates_default():
    assert not env_file.BRIDGE_ENV.env_path.exists()
    data = env_file.BRIDGE_ENV.read()
    assert data["AUBO_SPEECH_PC_HTTP_PORT"] == "8765"
    assert env_file.BRIDGE_ENV.env_path.exists()


# ─── 路由集成测试 ───


def test_api_get_eai_box_env(tmp_path):
    env_file.BRIDGE_ENV.env_path.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    client = _client(tmp_path)
    res = client.get("/api/eai_box/env")
    assert res.status_code == 200
    assert res.json()["data"]["AUBO_SPEECH_PC_HTTP_PORT"] == "8765"


def test_api_update_eai_box_env(tmp_path):
    env_file.BRIDGE_ENV.env_path.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    client = _client(tmp_path)
    res = client.post("/api/eai_box/env", json={"data": {"AUBO_SPEECH_PC_HTTP_PORT": "9999"}})
    assert res.status_code == 200
    assert "AUBO_SPEECH_PC_HTTP_PORT=9999" in env_file.BRIDGE_ENV.env_path.read_text(encoding="utf-8")


def test_api_update_eai_box_env_rejects_invalid_int(tmp_path):
    env_file.BRIDGE_ENV.env_path.write_text("AUBO_SPEECH_PC_HTTP_PORT=8765\n", encoding="utf-8")
    client = _client(tmp_path)
    res = client.post("/api/eai_box/env", json={"data": {"AUBO_SPEECH_PC_HTTP_PORT": "abc"}})
    assert res.status_code == 400


# ─── host IP 自动发现 ───


def test_host_ips_prioritize_wired(monkeypatch):
    from unittest.mock import MagicMock

    def _mock_addrs():
        return {
            "以太网 3": [
                MagicMock(family=2, address="192.168.0.100"),
            ],
            "WLAN": [
                MagicMock(family=2, address="192.168.0.199"),
            ],
            "Meta": [
                MagicMock(family=2, address="198.18.0.1"),
            ],
        }

    def _mock_stats():
        return {
            "以太网 3": MagicMock(isup=True),
            "WLAN": MagicMock(isup=True),
            "Meta": MagicMock(isup=True),
        }

    monkeypatch.setattr(host_info.psutil, "net_if_addrs", _mock_addrs)
    monkeypatch.setattr(host_info.psutil, "net_if_stats", _mock_stats)

    ips = host_info.get_host_ips()
    assert ips[0]["ip"] == "192.168.0.100"
    assert ips[0]["kind"] == "wired"
    assert ips[1]["ip"] == "192.168.0.199"
    assert ips[1]["kind"] == "wireless"
    assert ips[2]["ip"] == "198.18.0.1"
    assert ips[2]["kind"] == "virtual"


def test_host_ips_filter_loopback_and_linklocal(monkeypatch):
    from unittest.mock import MagicMock

    def _mock_addrs():
        return {
            "Loopback": [
                MagicMock(family=2, address="127.0.0.1"),
            ],
            "以太网": [
                MagicMock(family=2, address="169.254.1.1"),
                MagicMock(family=2, address="192.168.1.10"),
            ],
        }

    def _mock_stats():
        return {
            "Loopback": MagicMock(isup=True),
            "以太网": MagicMock(isup=True),
        }

    monkeypatch.setattr(host_info.psutil, "net_if_addrs", _mock_addrs)
    monkeypatch.setattr(host_info.psutil, "net_if_stats", _mock_stats)

    ips = host_info.get_host_ips()
    assert len(ips) == 1
    assert ips[0]["ip"] == "192.168.1.10"


def test_api_host_ips_returns_list(tmp_path):
    client = _client(tmp_path)
    res = client.get("/api/host/ips")
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert isinstance(data["ips"], list)
