"""HTTP API 层测试：aiohttp test client 验证全部 REST 端点。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from aubo_smoke_server.state import ArmState
from aubo_smoke_server.web import create_web_app


@pytest_asyncio.fixture
async def client(tmp_path):
    state = ArmState()
    presets_file = tmp_path / "presets.json"
    presets_file.write_text(json.dumps({"Home": [0.3, -0.2, 0.15, 1, 0, 0, 0]}), encoding="utf-8")
    app = create_web_app(state, str(presets_file))
    server = TestServer(app)
    c = TestClient(server)
    await c.start_server()
    yield c, state, presets_file
    await c.close()


class TestPose:
    @pytest.mark.asyncio
    async def test_get_pose(self, client):
        c, state, _ = client
        resp = await c.get("/api/pose")
        data = await resp.json()
        assert resp.status == 200
        assert data["pose"][0] == pytest.approx(0.3)

    @pytest.mark.asyncio
    async def test_set_pose(self, client):
        c, state, _ = client
        resp = await c.post("/api/pose", json={"pose": [0.5, 0.1, 0.2, 1, 0, 0, 0]})
        assert resp.status == 200
        assert state.pose[0] == pytest.approx(0.5)

    @pytest.mark.asyncio
    async def test_set_pose_invalid(self, client):
        c, _, _ = client
        resp = await c.post("/api/pose", json={"pose": [1, 2]})
        assert resp.status == 400


class TestIO:
    @pytest.mark.asyncio
    async def test_get_io(self, client):
        c, _, _ = client
        resp = await c.get("/api/io")
        data = await resp.json()
        assert data == {"suction": False, "light": False}

    @pytest.mark.asyncio
    async def test_set_io(self, client):
        c, state, _ = client
        await c.post("/api/io", json={"suction": True, "light": True})
        assert state.suction is True
        assert state.light is True


class TestPresets:
    @pytest.mark.asyncio
    async def test_get_presets(self, client):
        c, _, _ = client
        resp = await c.get("/api/presets")
        data = await resp.json()
        assert "Home" in data["presets"]

    @pytest.mark.asyncio
    async def test_add_preset(self, client):
        c, _, pf = client
        await c.post("/api/presets", json={"name": "拍照位", "pose": [0.3, -0.2, 0.5, 1, 0, 0, 0]})
        saved = json.loads(pf.read_text(encoding="utf-8"))
        assert "拍照位" in saved

    @pytest.mark.asyncio
    async def test_apply_preset(self, client):
        c, state, _ = client
        resp = await c.post("/api/presets/apply", json={"name": "Home"})
        data = await resp.json()
        assert data["ok"] is True
        assert state.pose[2] == pytest.approx(0.15)

    @pytest.mark.asyncio
    async def test_apply_nonexistent(self, client):
        c, _, _ = client
        resp = await c.post("/api/presets/apply", json={"name": "不存在"})
        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_delete_preset(self, client):
        c, _, pf = client
        await c.delete("/api/presets", json={"name": "Home"})
        saved = json.loads(pf.read_text(encoding="utf-8"))
        assert "Home" not in saved

    @pytest.mark.asyncio
    async def test_delete_nonexistent(self, client):
        c, _, _ = client
        resp = await c.delete("/api/presets", json={"name": "不存在"})
        assert resp.status == 404


class TestConfig:
    @pytest.mark.asyncio
    async def test_get_config(self, client):
        c, _, _ = client
        resp = await c.get("/api/config")
        data = await resp.json()
        assert data == {"error_cmd": None, "latency": 0.0}

    @pytest.mark.asyncio
    async def test_set_config(self, client):
        c, state, _ = client
        await c.post("/api/config", json={"error_cmd": "MOVEJ", "latency": 1.5})
        assert state.error_cmd == "MOVEJ"
        assert state.latency == pytest.approx(1.5)


class TestCommand:
    @pytest.mark.asyncio
    async def test_command_getpose(self, client):
        c, _, _ = client
        resp = await c.post("/api/command", json={"command": "GETPOSE"})
        data = await resp.json()
        assert data["response"].startswith("POSE,")

    @pytest.mark.asyncio
    async def test_command_movej(self, client):
        c, state, _ = client
        resp = await c.post("/api/command", json={"command": "MOVEJ,0.4,0.1,0.2,1,0,0,0"})
        data = await resp.json()
        assert data["response"] == "OK"
        assert state.pose[0] == pytest.approx(0.4)

    @pytest.mark.asyncio
    async def test_command_error_injection(self, client):
        c, state, _ = client
        state.error_cmd = "GRIP"
        resp = await c.post("/api/command", json={"command": "GRIP"})
        data = await resp.json()
        assert data["response"] == "ERROR,INJECTED"


class TestConnections:
    @pytest.mark.asyncio
    async def test_connections_zero(self, client):
        c, _, _ = client
        resp = await c.get("/api/connections")
        data = await resp.json()
        assert data["count"] == 0


class TestIndex:
    @pytest.mark.asyncio
    async def test_index_html(self, client):
        c, _, _ = client
        resp = await c.get("/")
        assert resp.status == 200
        text = await resp.text()
        assert "AUBO" in text
