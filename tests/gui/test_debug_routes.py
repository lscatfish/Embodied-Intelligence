"""Debug 路由测试（/api/debug/vision/*）：探活/裸检测/拍照，Agent 未启动 503。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.gui.debug_routes import create_debug_router
from embodied_agent.vision.models import DetectResult, VisionObject


def _make_client(*, orchestrator=True, probe_ok=True, detect_error=None):
    gui = MagicMock()
    if orchestrator:
        ctx = gui._orchestrator.ctx
        ctx.vision.probe = AsyncMock(return_value=probe_ok)
        if detect_error is not None:
            ctx.vision.detect_raw = AsyncMock(side_effect=detect_error)
        else:
            ctx.vision.detect_raw = AsyncMock(
                return_value=DetectResult(command="RED", objects=[VisionObject(x=-47.437, y=-232.965, angle=-9.174)])
            )
        ctx.vision.capture_task_card = AsyncMock(return_value="./data/images/00_202607251500000000.jpeg")
    else:
        gui._orchestrator = None
    app = FastAPI()
    app.include_router(create_debug_router(gui))
    return TestClient(app), gui


class TestVisionProbe:
    def test_probe_ok(self):
        client, _ = _make_client(probe_ok=True)
        resp = client.post("/api/debug/vision/probe")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_probe_fail(self):
        client, _ = _make_client(probe_ok=False)
        resp = client.post("/api/debug/vision/probe")
        assert resp.json()["ok"] is False

    def test_agent_not_started_503(self):
        client, _ = _make_client(orchestrator=False)
        resp = client.post("/api/debug/vision/probe")
        assert resp.status_code == 503


class TestVisionDetect:
    def test_detect_returns_objects(self):
        client, gui = _make_client()
        resp = client.post("/api/debug/vision/detect", json={"color": "红"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["color"] == "RED"
        assert len(data["objects"]) == 1
        assert data["objects"][0]["x"] == pytest.approx(-47.437)
        gui._orchestrator.ctx.vision.detect_raw.assert_awaited_once_with("红")

    def test_detect_connection_error_502(self):
        client, _ = _make_client(detect_error=ConnectionError("VM 未连接"))
        resp = client.post("/api/debug/vision/detect", json={"color": "红"})
        assert resp.status_code == 502


class TestVisionCapture:
    def test_capture_returns_filename(self):
        client, _ = _make_client()
        resp = client.post("/api/debug/vision/capture")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["filename"] == "00_202607251500000000.jpeg"

    def test_capture_empty_path_502(self):
        client, gui = _make_client()
        gui._orchestrator.ctx.vision.capture_task_card = AsyncMock(return_value="")
        resp = client.post("/api/debug/vision/capture")
        assert resp.status_code == 502
