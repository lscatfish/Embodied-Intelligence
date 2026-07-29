"""视觉调试路由联调测试（/api/debug/vision/*）。

模拟前端实际调用：颜色名统一英文（RED/ORANGE 等），覆盖 VM 和 OpenCV 两种后端。
从 tests/gui/test_debug_routes.py 迁入（import 改为 debug.router），逻辑不变。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

cv2 = pytest.importorskip("cv2")

from embodied_agent.debug.router import create_debug_router  # noqa: E402
from embodied_agent.vision.models import DetectResult, VisionObject  # noqa: E402


def _make_client(*, orchestrator=True, backend="vm", probe_ok=True, detect_error=None, image_path=None):
    gui = MagicMock()
    if orchestrator:
        ctx = gui._orchestrator.ctx
        ctx.config.vision_backend = backend
        ctx.vision.probe = AsyncMock(return_value=probe_ok)
        if detect_error is not None:
            ctx.vision.detect_raw = AsyncMock(side_effect=detect_error)
        else:
            ctx.vision.detect_raw = AsyncMock(
                return_value=DetectResult(command="RED", objects=[VisionObject(x=-47.437, y=-232.965, angle=-9.174)])
            )
        ctx.vision.capture_task_card = AsyncMock(return_value=image_path or "./data/images/00_test.jpeg")
        if backend == "opencv":
            # detect 走真实 OpenCV 后端（档案存储指向不存在目录 → 回退默认阈值）
            from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
            from embodied_agent.vision.opencv.color_profile import ColorProfileStore

            ctx.vision.opencv_backend = OpenCVDetectBackend(
                color_profiles=ColorProfileStore(base_dir="./nonexistent_color_calib_dir")
            )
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


class TestVisionDetectVM:
    """VM 模式：前端传英文颜色名 -> detect_raw -> VM 协议。"""

    def test_detect_english_color(self):
        client, gui = _make_client(backend="vm")
        resp = client.post("/api/debug/vision/detect", json={"color": "RED"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["color"] == "RED"
        assert len(data["objects"]) == 1
        assert data["objects"][0]["x"] == pytest.approx(-47.437)
        gui._orchestrator.ctx.vision.detect_raw.assert_awaited_once_with("RED")

    def test_detect_connection_error_502(self):
        client, _ = _make_client(backend="vm", detect_error=ConnectionError("VM 未连接"))
        resp = client.post("/api/debug/vision/detect", json={"color": "RED"})
        assert resp.status_code == 502


class TestVisionDetectOpenCV:
    """OpenCV 模式：前端传英文颜色名 -> CAPTURE -> 本地 ColorDetector。"""

    def test_detect_opencv_finds_color(self, tmp_path):
        # 生成带红色块的测试图
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        cv2.rectangle(img, (280, 200), (360, 280), (0, 0, 220), -1)
        img_path = str(tmp_path / "test.jpeg")
        cv2.imwrite(img_path, img)

        client, gui = _make_client(backend="opencv", image_path=img_path)
        resp = client.post("/api/debug/vision/detect", json={"color": "RED"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["not_found"] is False
        assert data["color_profile"] == "default"  # 无颜色档案 → 默认阈值
        assert data["image_filename"] == "test.jpeg"
        assert len(data["objects"]) >= 1
        assert len(data["objects"][0]["corners_px"]) == 4
        # 验证 CAPTURE 被调用
        gui._orchestrator.ctx.vision.capture_task_card.assert_awaited_once()

    def test_detect_opencv_not_found(self, tmp_path):
        # 纯黑图 -> 检测不到
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img_path = str(tmp_path / "black.jpeg")
        cv2.imwrite(img_path, img)

        client, _ = _make_client(backend="opencv", image_path=img_path)
        resp = client.post("/api/debug/vision/detect", json={"color": "RED"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["image_filename"] == "black.jpeg"
        assert data["not_found"] is True
        assert data["objects"] == []

    def test_detect_opencv_returns_pixel_angle(self, tmp_path):
        img_path = str(tmp_path / "angle.jpeg")
        cv2.imwrite(img_path, np.zeros((20, 20, 3), dtype=np.uint8))
        client, gui = _make_client(backend="opencv", image_path=img_path)
        gui._orchestrator.ctx.vision.opencv_backend.detect_pixels = MagicMock(
            return_value=(
                [{"center_u": 12.5, "center_v": 8.0, "angle_deg": 17.5}],
                "calibrated",
            )
        )

        resp = client.post(
            "/api/debug/vision/detect",
            json={"color": "ORANGE", "waypoint": "source_area_obs"},
        )

        assert resp.status_code == 200
        assert resp.json()["image_filename"] == "angle.jpeg"
        assert resp.json()["objects"] == [{"x": 12.5, "y": 8.0, "angle": 17.5, "corners_px": []}]

    def test_detect_opencv_capture_fail_502(self):
        client, gui = _make_client(backend="opencv")
        gui._orchestrator.ctx.vision.capture_task_card = AsyncMock(side_effect=ConnectionError("VM 未连接"))
        resp = client.post("/api/debug/vision/detect", json={"color": "RED"})
        assert resp.status_code == 502


class TestVisionCapture:
    def test_capture_returns_filename(self):
        client, _ = _make_client(image_path="./data/images/00_202607251500000000.jpeg")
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
