"""GUI REST API 路由测试（/api/status、/api/config、点位 CRUD、/api/text_command）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.config import AppConfig
from embodied_agent.gui.routes import create_router
from embodied_agent.gui.server import GuiServer


@pytest.fixture
def config(tmp_path):
    """测试配置：_env_file=None 避免读 .env，路径指向临时目录，save 不写真实文件。"""
    from unittest.mock import patch

    cfg = AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    with patch.object(AppConfig, "save"):
        yield cfg


@pytest.fixture
def gui(config):
    """构造 GuiServer（不启动 orchestrator）。"""
    return GuiServer(config)


@pytest.fixture
def app(gui, config):
    """构建 FastAPI 应用（仅挂载 API 路由，不含 Socket.IO / 静态文件）。"""
    application = FastAPI()
    application.include_router(create_router(gui, config))
    return application


@pytest.fixture
def client(app):
    return TestClient(app)


class TestHealthEndpoint:
    """GET /api/health 返回 200 + 状态字段。"""

    def test_health_returns_200_with_fields(self, client):
        resp = client.get("/api/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert "state" in data
        # 无 orchestrator 时 state = "idle"
        assert data["state"] == "idle"


class TestConfigEndpoint:
    """POST /api/config 更新配置并返回 ok。"""

    def test_update_config_returns_ok(self, client, config):
        resp = client.post("/api/config", json={"data": {"robot_host": "10.0.0.1"}})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        # 配置已更新
        assert config.robot_host == "10.0.0.1"

    def test_get_config_returns_groups(self, client):
        resp = client.get("/api/config")
        assert resp.status_code == 200
        data = resp.json()
        # to_groups 返回分组字典
        assert "网络" in data
        assert "robot_host" in data["网络"]

    def test_restart_required_only_for_changed_keys(self, client, gui, config):
        """只有真正变化的字段才触发 restart_required（vision_backend 变了才提示重启）。"""
        orchestrator = MagicMock()
        orchestrator.apply_config = AsyncMock(return_value=["vision_backend"])
        gui.set_orchestrator(orchestrator)

        # 改 vision_backend → 应触发 restart
        resp = client.post("/api/config", json={"data": {"vision_backend": "opencv"}})
        assert resp.status_code == 200
        data = resp.json()
        assert data["restart_required"] == ["vision_backend"]
        # apply_config 收到的 changed_keys 应包含 vision_backend
        called_keys = orchestrator.apply_config.call_args[0][0]
        assert "vision_backend" in called_keys

    def test_no_restart_when_value_unchanged(self, client, gui, config):
        """原样保存（值未变）不应触发 restart_required。"""
        orchestrator = MagicMock()
        orchestrator.apply_config = AsyncMock(return_value=[])
        gui.set_orchestrator(orchestrator)

        # 发送当前值（不变）→ changed 为空集 → apply_config 收到空集
        current_backend = config.vision_backend
        resp = client.post("/api/config", json={"data": {"vision_backend": current_backend}})
        assert resp.status_code == 200
        called_keys = orchestrator.apply_config.call_args[0][0]
        assert "vision_backend" not in called_keys


class TestWaypointCRUD:
    """点位 CRUD：GET 列表 / POST 创建 / DELETE 删除。"""

    def test_get_waypoints_returns_dict(self, client):
        resp = client.get("/api/waypoints")
        assert resp.status_code == 200
        data = resp.json()
        # WaypointManager 初始化时写入默认点位
        assert isinstance(data, dict)
        assert "home" in data

    def test_create_waypoint(self, client, gui):
        resp = client.post("/api/waypoints/create", json={"name": "test_wp", "note": "测试点"})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        # 确认已保存
        assert "test_wp" in gui.waypoints.list_all()

    def test_delete_waypoint(self, client, gui):
        # 先创建再删除
        gui.waypoints.create("to_delete", "待删除")
        resp = client.delete("/api/waypoints/to_delete")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert "to_delete" not in gui.waypoints.list_all()


class TestTextCommand:
    """POST /api/text_command：后台执行，HTTP 立即返回。"""

    def test_text_command_returns_immediately(self, client, gui):
        # 模拟 orchestrator 存在
        orchestrator = MagicMock()
        orchestrator.handle_text_command = AsyncMock(return_value=None)
        gui.set_orchestrator(orchestrator)

        resp = client.post("/api/text_command", json={"text": "把红色方块放到黄色托盘"})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_text_command_503_without_orchestrator(self, client):
        resp = client.post("/api/text_command", json={"text": "测试"})
        assert resp.status_code == 503
