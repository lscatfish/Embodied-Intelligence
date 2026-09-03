# SPDX-License-Identifier: Apache-2.0
"""gui 路由测试共享装配（issue #683）：app/TestClient 搭建单点。

先例曾各自手抄（test_routes.py「先例：test_inference_location.py」复制链），现收敛：
- `config` / `gui` / `app` / `client`：FastAPI + GuiServer + ConfigCommitter(mock) 全栈链，
  与生产 cli 装配同构（路由测试默认入口）；
- `make_app`：create_router 全量装配工厂，特化注入（额外 router kwargs / 自备 gui）
  经工厂差异化，不牺牲各自特化装配点；
- `make_client`：单子路由三行模板（FastAPI + include_router + TestClient）工厂，
  子路由专属服务由各测试文件自备。

命名用 conftest.py（不沿用 step_testkit 避名先例）：fixture 经 pytest 注入使用，
不被 import，且本目录带 `__init__.py`，与根 `tests/conftest.py` 无模块名冲突；
tests/AGENTS.md 明确 gui 路由测试装配走本文件。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.camera.store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.routes import create_router
from embodied_agent.gui.server import GuiServer


@pytest.fixture
def config(tmp_path):
    """测试配置：_env_file=None 隔离 .env，路径指向临时目录，save 打桩不写真实文件。

    进程环境隔离（VISION_BACKEND / ROBOT_MODE 等同名字段环境变量清除）由根
    conftest `_isolate_dotenv_env` autouse fixture 统一负责，此处不再各自 delenv。
    """
    with patch.object(AppConfig, "save"):
        cfg = AppConfig(
            _env_file=None,
            log_dir=str(tmp_path / "logs"),
            image_dir=str(tmp_path / "images"),
            waypoint_file=str(tmp_path / "waypoints.json"),
            observation_stations_file=str(tmp_path / "observation_stations.json"),
            observation_sites_file=str(tmp_path / "observation_sites.json"),
        )
        Path(cfg.image_dir).mkdir(parents=True, exist_ok=True)  # 测试写图的目录先建好
        yield cfg


@pytest.fixture
def gui(config, tmp_path):
    """构造 GuiServer（不启动 orchestrator）；配置管家带 mock 热应用接线（与生产同构）。"""
    from embodied_agent.config_committer import ConfigCommitter

    server = GuiServer(config)
    server.set_config_committer(
        ConfigCommitter(
            config,
            env_path=tmp_path / ".env",
            appliers={"ai": AsyncMock(), "speech": AsyncMock(), "vision": AsyncMock(), "robot": AsyncMock()},
        )
    )
    return server


@pytest.fixture
def make_app(tmp_path):
    """create_router 全量装配工厂：FastAPI + include_router 单点，kwargs 透传差异化。

    camera_model_store（issue #401/#590 实例归一）默认补临时路径实例，与生产
    「路由层不自建 store」约束一致；calibration 等其余注入由调用方显式给。
    """

    def _make(gui: GuiServer | MagicMock, config: AppConfig, **router_kwargs) -> FastAPI:
        router_kwargs.setdefault("camera_model_store", CameraModelStore(tmp_path / "camera_model.json"))
        application = FastAPI()
        application.include_router(create_router(gui, config, **router_kwargs))
        return application

    return _make


@pytest.fixture
def app(gui, config, make_app):
    """构建 FastAPI 应用（仅挂载 API 路由，不含 Socket.IO / 静态文件）。"""
    return make_app(gui, config, calibration=MagicMock())


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def make_client():
    """子路由装配工厂：FastAPI() + include_router + TestClient 三行模板单点。

    子路由（motion / placement / verticality 等专属路由）的配套服务由各测试
    文件自备注入，本工厂只收敛 HTTP 容器装配。
    """

    def _mount(router, *, prefix: str = "") -> TestClient:
        application = FastAPI()
        application.include_router(router, prefix=prefix)
        return TestClient(application)

    return _mount
