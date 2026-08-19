"""批次③：点位统一路由测试——zones label 从 note、点位改名、detect 新入参与兼容、错误三分。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.homography_catalog import HomographyCatalog
from embodied_agent.config import AppConfig
from embodied_agent.gui.routes import create_router
from embodied_agent.gui.server import GuiServer


@pytest.fixture
def config(tmp_path):
    cfg = AppConfig(
        _env_file=None,
        log_dir=str(tmp_path / "logs"),
        image_dir=str(tmp_path / "images"),
        waypoint_file=str(tmp_path / "waypoints.json"),
    )
    with patch.object(AppConfig, "save"):
        yield cfg


@pytest.fixture
def client(config, tmp_path):
    gui = GuiServer(config)
    app = FastAPI()
    app.include_router(
        create_router(gui, config, calibration=MagicMock(), catalog=HomographyCatalog(tmp_path / "homography"))
    )
    return TestClient(app), gui


class TestZonesLabelFromNote:
    """zones 的 label 统一从点位 note 读取（中文名单一来源）。"""

    def test_zones_label_comes_from_note(self, client):
        c, gui = client
        gui.waypoints.update_note("source_area_obs", "自定义源区名")
        zones = {z["key"]: z for z in c.get("/api/zones").json()["zones"]}
        assert zones["source_area_obs"]["label"] == "自定义源区名"

    def test_zones_default_labels_are_zone_names(self, client):
        """默认模板下四个拍照区 note 即拍照区中文名（与旧硬编码 label 对齐）。"""
        c, _ = client
        zones = {z["key"]: z["label"] for z in c.get("/api/zones").json()["zones"]}
        assert zones["scene_obs"] == "任务一拍照区"
        assert zones["task_card_obs"] == "任务二卡拍照区"
        assert zones["source_area_obs"] == "物块源拍照区"
        assert zones["target_area_obs"] == "托盘拍照区"

    def test_zones_needs_calibration_flag(self, client):
        """场景/任务卡拍照位交大模型识图，无需九点标定；物块源/托盘区需标定。"""
        c, _ = client
        zones = {z["key"]: z["needs_calibration"] for z in c.get("/api/zones").json()["zones"]}
        assert zones["scene_obs"] is False
        assert zones["task_card_obs"] is False
        assert zones["source_area_obs"] is True
        assert zones["target_area_obs"] is True


class TestWaypointNoteUpdate:
    """点位改名接口。"""

    def test_update_note(self, client):
        c, gui = client
        resp = c.post("/api/waypoints/note", json={"name": "spare_1", "note": "备用抓取位"})
        assert resp.status_code == 200
        assert gui.waypoints.list_all()["spare_1"]["note"] == "备用抓取位"

    def test_update_note_missing_waypoint_404(self, client):
        c, _ = client
        resp = c.post("/api/waypoints/note", json={"name": "ghost", "note": "x"})
        assert resp.status_code == 404


class TestWaypointPinUpdate:
    """点位置顶状态持久化并返回结构化结果。"""

    def test_pin_and_unpin(self, client):
        c, gui = client
        resp = c.post("/api/waypoints/pin", json={"name": "spare_1", "pinned": True})
        assert resp.status_code == 200
        assert gui.waypoints.list_all()["spare_1"]["pinned"] is True
        resp = c.post("/api/waypoints/pin", json={"name": "spare_1", "pinned": False})
        assert resp.status_code == 200
        assert gui.waypoints.list_all()["spare_1"]["pinned"] is False


class TestCalibDetectParams:
    """识别测试：新入参 waypoint+layer 透传；旧入参 zone 兼容映射；错误三分。"""

    def _client_with_vision(self, config, tmp_path, detect_side_effect=None):
        gui = GuiServer(config)
        ctx = MagicMock()
        pose = MagicMock()
        ctx.robot.get_pose = AsyncMock(return_value=pose)
        if detect_side_effect:
            ctx.vision.detect_blocks = AsyncMock(side_effect=detect_side_effect)
            ctx.vision.detect_trays = AsyncMock(side_effect=detect_side_effect)
        else:
            ctx.vision.detect_blocks = AsyncMock(return_value=[])
            ctx.vision.detect_trays = AsyncMock(return_value=[])
        orchestrator = MagicMock()
        orchestrator.ctx = ctx
        gui.set_orchestrator(orchestrator)
        app = FastAPI()
        app.include_router(
            create_router(gui, config, calibration=MagicMock(), catalog=HomographyCatalog(tmp_path / "homography"))
        )
        return TestClient(app), ctx

    def test_new_params_waypoint_and_layer(self, config, tmp_path):
        c, ctx = self._client_with_vision(config, tmp_path)
        resp = c.post("/api/calibration/detect", json={"waypoint": "scene_obs", "layer": "精层", "color": "RED"})
        assert resp.status_code == 200
        # layer 透传到服务对象
        _, kwargs = ctx.vision.detect_blocks.await_args
        assert kwargs["waypoint"] == "scene_obs"
        assert kwargs["layer"] == "精层"

    def test_target_zone_uses_detect_trays(self, config, tmp_path):
        c, ctx = self._client_with_vision(config, tmp_path)
        resp = c.post("/api/calibration/detect", json={"waypoint": "target_area_obs", "color": "RED"})
        assert resp.status_code == 200
        ctx.vision.detect_trays.assert_awaited_once()

    def test_legacy_zone_param_still_works(self, config, tmp_path):
        """旧入参 zone: source|target 兼容一个版本周期。"""
        c, ctx = self._client_with_vision(config, tmp_path)
        resp = c.post("/api/calibration/detect", json={"zone": "source", "color": "RED"})
        assert resp.status_code == 200
        _, kwargs = ctx.vision.detect_blocks.await_args
        assert kwargs["waypoint"] == "source_area_obs"

    def test_missing_waypoint_and_zone_400(self, config, tmp_path):
        c, _ = self._client_with_vision(config, tmp_path)
        resp = c.post("/api/calibration/detect", json={"color": "RED"})
        assert resp.status_code == 400

    def test_uncalibrated_error_structured_detail(self, config, tmp_path):
        """标定未就绪 → 400 + {reason, waypoint, layer, message}（前端引导依据）。"""
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        c, _ = self._client_with_vision(
            config,
            tmp_path,
            detect_side_effect=CalibrationNotReadyError("uncalibrated", "source_area_obs"),
        )
        resp = c.post("/api/calibration/detect", json={"waypoint": "source_area_obs", "color": "RED"})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail["reason"] == "uncalibrated"
        assert detail["waypoint"] == "source_area_obs"

    def test_layer_not_found_error_structured_detail(self, config, tmp_path):
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        c, _ = self._client_with_vision(
            config,
            tmp_path,
            detect_side_effect=CalibrationNotReadyError("layer_not_found", "source_area_obs", "ghost"),
        )
        resp = c.post("/api/calibration/detect", json={"waypoint": "source_area_obs", "layer": "ghost", "color": "RED"})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail["reason"] == "layer_not_found"
        assert detail["layer"] == "ghost"

    def test_robot_unavailable_has_structured_error_before_capture(self, config, tmp_path):
        c, ctx = self._client_with_vision(config, tmp_path)
        ctx.robot.get_pose.side_effect = ConnectionError("AUBO 未连接")

        resp = c.post("/api/calibration/detect", json={"waypoint": "source_area_obs", "color": "RED"})

        assert resp.status_code == 503
        assert resp.json()["detail"]["reason"] == "robot_unavailable"
        ctx.vision.detect_blocks.assert_not_awaited()
        ctx.vision.detect_trays.assert_not_awaited()

    def test_opencv_returns_same_capture_pixels_image_and_world(self, config, tmp_path):
        from embodied_agent.vision.models import BlockObject

        c, ctx = self._client_with_vision(config, tmp_path)
        pose = ctx.robot.get_pose.return_value
        obj = BlockObject(x=-0.487, y=-0.121, angle=12.5, color="红", capture_pose=pose)
        batch = SimpleNamespace(
            objects=[obj],
            detections=[
                {
                    "center_u": 1983.3,
                    "center_v": 857.4,
                    "corners_px": [(1900.0, 800.0), (2050.0, 800.0), (2050.0, 920.0), (1900.0, 920.0)],
                }
            ],
            image_path="data/images/00_same_capture.jpeg",
        )
        ctx.config.vision_backend = "opencv"
        ctx.vision.detect_blocks_with_evidence = AsyncMock(return_value=batch)
        ctx.vision.base_position.return_value = (-0.487, -0.121)

        resp = c.post(
            "/api/calibration/detect",
            json={"waypoint": "source_area_obs", "layer": "default", "color": "RED"},
        )

        assert resp.status_code == 200
        data = resp.json()
        assert data["image_filename"] == "00_same_capture.jpeg"
        assert data["objects"][0]["pixel"] == {"x": 1983.3, "y": 857.4}
        assert data["objects"][0]["world_mm"] == {"x": -487.0, "y": -121.0}
        assert data["objects"][0]["world_angle"] == 12.5
        ctx.vision.detect_blocks_with_evidence.assert_awaited_once()
        ctx.vision.detect_blocks.assert_not_awaited()
