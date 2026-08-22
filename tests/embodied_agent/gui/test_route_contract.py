"""GUI REST 路由公开 interface 契约测试。"""

from __future__ import annotations

from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.camera_model_store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.routes import create_router
from embodied_agent.gui.server import GuiServer

_ROUTE_CONTRACT = {
    ("GET", "/api/config"),
    ("POST", "/api/config"),
    ("GET", "/api/waypoints"),
    ("POST", "/api/waypoints/capture"),
    ("POST", "/api/waypoints/create"),
    ("POST", "/api/waypoints/goto"),
    ("DELETE", "/api/waypoints/{name}"),
    ("POST", "/api/waypoints/note"),
    ("POST", "/api/waypoints/pin"),
    ("POST", "/api/waypoints/clear"),
    ("POST", "/api/text_command"),
    ("POST", "/api/task/abort"),
    ("POST", "/api/precheck"),
    ("GET", "/api/service_status"),
    ("GET", "/api/motion/configuration"),
    ("PUT", "/api/motion/configuration"),
    ("GET", "/api/motion/profiles"),
    ("GET", "/api/motion/active"),
    ("POST", "/api/motion/activate"),
    ("POST", "/api/motion/deactivate"),
    ("POST", "/api/motion/jog"),
    ("GET", "/api/speech/status"),
    ("POST", "/api/speech/start"),
    ("POST", "/api/speech/stop"),
    ("GET", "/api/speech/env"),
    ("POST", "/api/speech/env"),
    ("GET", "/api/speech/inference-location"),
    ("POST", "/api/speech/inference-location"),
    ("GET", "/api/images"),
    ("GET", "/api/task-image-preview"),
    ("POST", "/api/camera/snapshot"),
    ("GET", "/api/images/{filename}"),
    ("GET", "/api/health"),
    ("GET", "/api/logs/files"),
    ("GET", "/api/logs/read"),
    ("GET", "/api/logs/read_before"),
    ("GET", "/api/eai_box/env"),
    ("POST", "/api/eai_box/env"),
    ("GET", "/api/eai_box/speech_env"),
    ("POST", "/api/eai_box/speech_env"),
    ("GET", "/api/host/ips"),
    ("GET", "/api/zones"),
    ("POST", "/api/zones/save"),
    ("POST", "/api/zones/goto"),
    ("GET", "/api/observation-stations"),
    ("POST", "/api/observation-stations/sub"),
    ("DELETE", "/api/observation-stations/sub/{name}"),
    ("POST", "/api/calibration/detect"),
    ("GET", "/api/placement-correction"),
    ("PUT", "/api/placement-correction/settings"),
    ("POST", "/api/placement-correction/session/start"),
    ("POST", "/api/placement-correction/session/jog"),
    ("GET", "/api/placement-correction/session"),
    ("POST", "/api/placement-correction/session/step/{step_id}/prepare"),
    ("POST", "/api/placement-correction/session/step/{step_id}/confirm"),
    ("POST", "/api/placement-correction/session/step/{step_id}/skip"),
    ("POST", "/api/placement-correction/session/cancel"),
    ("POST", "/api/placement-correction/session/continue"),
    ("POST", "/api/placement-correction/session/end"),
    ("POST", "/api/placement-correction/samples/{sample_id}/activation"),
    ("DELETE", "/api/placement-correction/samples/{sample_id}"),
    ("POST", "/api/eai_box/test"),
    ("POST", "/api/eai_box/deploy"),
    ("GET", "/api/eai_box/deploy-status"),
    ("POST", "/api/eai_box/start"),
    ("POST", "/api/eai_box/stop"),
    ("POST", "/api/eai_box/status"),
    ("GET", "/api/calibration/homography/status"),
    ("DELETE", "/api/calibration/homography/model"),
    ("GET", "/api/calibration/homography/session"),
    ("POST", "/api/calibration/homography/start"),
    ("GET", "/api/calibration/homography/shapes"),
    ("POST", "/api/calibration/homography/step/{step_id}/prepare"),
    ("POST", "/api/calibration/homography/step/{step_id}/confirm"),
    ("POST", "/api/calibration/homography/step/{step_id}/skip"),
    ("POST", "/api/calibration/homography/jog"),
    ("GET", "/api/calibration/homography/jog_steps"),
    ("POST", "/api/calibration/homography/exclude"),
    ("POST", "/api/calibration/homography/cancel"),
    ("GET", "/api/calibration/plane/status"),
    ("GET", "/api/calibration/plane/session"),
    ("POST", "/api/calibration/plane/start"),
    ("POST", "/api/calibration/plane/step/{step_id}/prepare"),
    ("POST", "/api/calibration/plane/step/{step_id}/confirm"),
    ("POST", "/api/calibration/plane/step/{step_id}/skip"),
    ("POST", "/api/calibration/plane/jog"),
    ("GET", "/api/calibration/plane/jog_steps"),
    ("POST", "/api/calibration/plane/cancel"),
    ("POST", "/api/calibration/color/capture"),
    ("POST", "/api/calibration/color/sample"),
    ("GET", "/api/calibration/color/profile/{waypoint}"),
    ("DELETE", "/api/calibration/color/sample"),
}


def test_create_router_preserves_http_interface(tmp_path):
    """路由拆分前后必须保留全部 HTTP 方法与路径。"""
    config = AppConfig(
        _env_file=None,
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    gui = GuiServer(config)

    app = FastAPI()
    app.include_router(
        create_router(
            gui,
            config,
            calibration=MagicMock(),
            camera_model_store=CameraModelStore(tmp_path / "camera_model.json"),
            image_dir=str(tmp_path / "images"),
            motion=MagicMock(),
            robot=MagicMock(),
            placement_correction=MagicMock(),
        )
    )

    actual = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/api/")
        for method in operations
    }
    assert actual == _ROUTE_CONTRACT


def test_color_recognition_routes_removed(tmp_path):
    """issue #240：任务二识别调试接口随功能整体删除，不再注册（404）。"""
    config = AppConfig(
        _env_file=None,
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    gui = GuiServer(config)

    app = FastAPI()
    app.include_router(
        create_router(
            gui,
            config,
            calibration=MagicMock(),
            camera_model_store=CameraModelStore(tmp_path / "camera_model.json"),
            image_dir=str(tmp_path / "images"),
            motion=MagicMock(),
            robot=MagicMock(),
            placement_correction=MagicMock(),
        )
    )
    client = TestClient(app)

    removed_routes = (
        ("GET", "/api/color-recognition/session"),
        ("POST", "/api/color-recognition/session"),
        ("POST", "/api/color-recognition/session/next"),
        ("POST", "/api/color-recognition/session/reset"),
    )
    for method, path in removed_routes:
        response = client.request(method, path, json={} if method == "POST" else None)
        assert response.status_code == 404
