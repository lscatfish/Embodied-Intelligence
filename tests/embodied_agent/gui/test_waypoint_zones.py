# SPDX-License-Identifier: Apache-2.0
"""批次③：点位统一路由测试——zones label 从 note、点位改名、detect 新入参与兼容、错误三分。

（#590 用途层退役：layer 参数已从 detect 路由移除，相关用例删除。）
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from embodied_agent.gui.server import GuiServer
from robot_protocol.waypoint_names import SCENE_OBS, SOURCE_AREA_OBS, SPARE_1, TARGET_AREA_OBS, TASK_CARD_OBS

# payloads.py 同目录导入（issue #595，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import calib_detect, waypoint_note, waypoint_pin  # noqa: E402

# config / gui / client 共享 fixture 见 conftest.py（issue #683 装配单点）


class TestZonesLabelFromNote:
    """zones 的 label 统一从点位 note 读取（中文名单一来源）。"""

    def test_zones_label_comes_from_note(self, client, gui):
        gui.waypoints.update_note(SOURCE_AREA_OBS, "自定义源区名")
        zones = {z["key"]: z for z in client.get("/api/zones").json()["zones"]}
        assert zones[SOURCE_AREA_OBS]["label"] == "自定义源区名"

    def test_zones_default_labels_are_zone_names(self, client):
        """默认模板下四个拍照区 note 即拍照区中文名（与旧硬编码 label 对齐）。"""
        zones = {z["key"]: z["label"] for z in client.get("/api/zones").json()["zones"]}
        assert zones[SCENE_OBS] == "任务一拍照区"
        assert zones[TASK_CARD_OBS] == "任务二卡拍照区"
        assert zones[SOURCE_AREA_OBS] == "物块源拍照区"
        assert zones[TARGET_AREA_OBS] == "托盘拍照区"

    def test_zones_needs_calibration_flag(self, client):
        """场景/任务卡拍照位交大模型识图，无需九点标定；物块源/托盘区需标定。"""
        zones = {z["key"]: z["needs_calibration"] for z in client.get("/api/zones").json()["zones"]}
        assert zones[SCENE_OBS] is False
        assert zones[TASK_CARD_OBS] is False
        assert zones[SOURCE_AREA_OBS] is True
        assert zones[TARGET_AREA_OBS] is True


class TestWaypointNoteUpdate:
    """点位改名接口。"""

    def test_update_note(self, client, gui):
        resp = client.post("/api/waypoints/note", json=waypoint_note(SPARE_1, "备用抓取位"))
        assert resp.status_code == 200
        assert gui.waypoints.list_all()[SPARE_1]["note"] == "备用抓取位"

    def test_update_note_missing_waypoint_404(self, client):
        resp = client.post("/api/waypoints/note", json=waypoint_note("ghost", "x"))
        assert resp.status_code == 404


class TestWaypointPinUpdate:
    """点位置顶状态持久化并返回结构化结果。"""

    def test_pin_and_unpin(self, client, gui):
        resp = client.post("/api/waypoints/pin", json=waypoint_pin(SPARE_1, True))
        assert resp.status_code == 200
        assert gui.waypoints.list_all()[SPARE_1]["pinned"] is True
        resp = client.post("/api/waypoints/pin", json=waypoint_pin(SPARE_1, False))
        assert resp.status_code == 200
        assert gui.waypoints.list_all()[SPARE_1]["pinned"] is False


class TestCalibDetectParams:
    """识别测试：waypoint 透传；旧入参 zone 兼容映射；错误三分（#590 用途层退役，layer 已移除）。"""

    def _client_with_vision(self, config, make_app, detect_side_effect=None):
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
        return TestClient(make_app(gui, config, calibration=MagicMock())), ctx

    def test_waypoint_param_passes_through(self, config, make_app):
        c, ctx = self._client_with_vision(config, make_app)
        resp = c.post("/api/calibration/detect", json=calib_detect("RED", waypoint=SCENE_OBS))
        assert resp.status_code == 200
        _, kwargs = ctx.vision.detect_blocks.await_args
        assert kwargs["waypoint"] == SCENE_OBS

    def test_target_zone_uses_detect_trays(self, config, make_app):
        c, ctx = self._client_with_vision(config, make_app)
        resp = c.post("/api/calibration/detect", json=calib_detect("RED", waypoint=TARGET_AREA_OBS))
        assert resp.status_code == 200
        ctx.vision.detect_trays.assert_awaited_once()

    def test_legacy_zone_param_still_works(self, config, make_app):
        """旧入参 zone: source|target 兼容一个版本周期。"""
        c, ctx = self._client_with_vision(config, make_app)
        resp = c.post("/api/calibration/detect", json=calib_detect("RED", zone="source"))
        assert resp.status_code == 200
        _, kwargs = ctx.vision.detect_blocks.await_args
        assert kwargs["waypoint"] == SOURCE_AREA_OBS

    def test_missing_waypoint_and_zone_400(self, config, make_app):
        c, _ = self._client_with_vision(config, make_app)
        # 未传 waypoint/zone 以模型默认 None 落体（payloads.calib_detect），路由同样判 400
        resp = c.post("/api/calibration/detect", json=calib_detect("RED"))
        assert resp.status_code == 400

    def test_uncalibrated_error_structured_detail(self, config, make_app):
        """标定未就绪 → 400 + {reason, message}（前端引导依据，#590 全局模型单指纹）。"""
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        c, _ = self._client_with_vision(
            config,
            make_app,
            detect_side_effect=CalibrationNotReadyError("uncalibrated"),
        )
        resp = c.post("/api/calibration/detect", json=calib_detect("RED", waypoint=SOURCE_AREA_OBS))
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail["reason"] == "uncalibrated"

    def test_robot_unavailable_has_structured_error_before_capture(self, config, make_app):
        c, ctx = self._client_with_vision(config, make_app)
        ctx.robot.get_pose.side_effect = ConnectionError("AUBO 未连接")

        resp = c.post("/api/calibration/detect", json=calib_detect("RED", waypoint=SOURCE_AREA_OBS))

        assert resp.status_code == 503
        assert resp.json()["detail"]["reason"] == "robot_unavailable"
        ctx.vision.detect_blocks.assert_not_awaited()
        ctx.vision.detect_trays.assert_not_awaited()

    def test_opencv_returns_same_capture_pixels_image_and_world(self, config, make_app):
        from embodied_agent.vision.models import BlockObject

        c, ctx = self._client_with_vision(config, make_app)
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
            json=calib_detect("RED", waypoint=SOURCE_AREA_OBS),
        )

        assert resp.status_code == 200
        data = resp.json()
        assert data["image_filename"] == "00_same_capture.jpeg"
        assert data["objects"][0]["pixel"] == {"x": 1983.3, "y": 857.4}
        assert data["objects"][0]["world_mm"] == {"x": -487.0, "y": -121.0}
        assert data["objects"][0]["world_angle"] == 12.5
        ctx.vision.detect_blocks_with_evidence.assert_awaited_once()
        ctx.vision.detect_blocks.assert_not_awaited()
