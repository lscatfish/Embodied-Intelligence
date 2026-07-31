"""批次②：多层标定（层存取/迁移/默认层/热更新/错误三分/会话恢复/409/Z 微调）。"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.vision.opencv.backend import CalibrationNotReadyError, OpenCVDetectBackend
from embodied_agent.vision.opencv.homography import DEFAULT_LAYER, HomographyModel

cv2 = pytest.importorskip("cv2")


def _make_model(waypoint: str = "obs", layer: str = DEFAULT_LAYER, height: float = 0.1) -> HomographyModel:
    """构造带简单缩放矩阵的模型（1px = 0.1mm）。"""
    model = HomographyModel(waypoint=waypoint, layer=layer, height=height)
    model._matrix = np.array([[0.1, 0, 0], [0, 0.1, 0], [0, 0, 1]], dtype=np.float64)
    model._reproj_error = 0.5
    return model


class TestLayerStorage:
    """目录制多层存取 + 旧格式迁移。"""

    def test_save_and_list_multiple_layers(self, tmp_path):
        _make_model(layer="high", height=0.45).save(tmp_path)
        _make_model(layer="low", height=0.30).save(tmp_path)

        models = HomographyModel.list_layers("obs", tmp_path)
        assert [m.layer for m in models] == ["high", "low"]  # 按层名排序
        assert models[0].height == 0.45
        assert models[1].is_calibrated

    def test_legacy_file_migrated_to_default_layer(self, tmp_path):
        """旧格式 {waypoint}.json → {waypoint}/default.json（幂等）。"""
        legacy = tmp_path / "obs.json"
        legacy.write_text(json.dumps({"waypoint": "obs", "height": 0.2, "matrix": np.eye(3).tolist()}))

        migrated = HomographyModel.migrate_legacy(tmp_path)

        assert migrated == ["obs"]
        assert not legacy.exists()
        assert (tmp_path / "obs" / f"{DEFAULT_LAYER}.json").exists()
        # 迁移后可正常加载
        model = HomographyModel(waypoint="obs", layer=DEFAULT_LAYER)
        assert model.load(tmp_path)
        assert model.height == 0.2

    def test_default_layer_marker_and_fallback(self, tmp_path):
        _make_model(layer="a").save(tmp_path)
        _make_model(layer="b").save(tmp_path)
        # 无标记时取层名排序第一个
        assert HomographyModel.default_layer_name("obs", tmp_path) == "a"
        HomographyModel.set_default_layer("obs", "b", tmp_path)
        assert HomographyModel.default_layer_name("obs", tmp_path) == "b"

    def test_delete_default_layer_repoints_to_remaining(self, tmp_path):
        _make_model(layer="a").save(tmp_path)
        _make_model(layer="b").save(tmp_path)
        HomographyModel.set_default_layer("obs", "a", tmp_path)

        assert HomographyModel.delete_layer("obs", "a", tmp_path)
        assert HomographyModel.default_layer_name("obs", tmp_path) == "b"
        assert not (tmp_path / "obs" / "a.json").exists()

    def test_set_default_missing_layer_raises(self, tmp_path):
        with pytest.raises(LookupError):
            HomographyModel.set_default_layer("obs", "ghost", tmp_path)


class TestBackendLayerResolution:
    """backend 多层解析 + reload/remove 热更新 + 错误三分。"""

    def test_resolve_default_layer(self):
        model = _make_model()
        backend = OpenCVDetectBackend(models={"obs@default": model}, defaults={"obs": "default"})
        assert backend._resolve_model("obs", None) is model

    def test_resolve_explicit_layer(self):
        m_default, m_fine = _make_model(layer="default"), _make_model(layer="fine")
        backend = OpenCVDetectBackend(
            models={"obs@default": m_default, "obs@fine": m_fine}, defaults={"obs": "default"}
        )
        assert backend._resolve_model("obs", "fine") is m_fine

    def test_uncalibrated_when_no_layers(self):
        backend = OpenCVDetectBackend()
        with pytest.raises(CalibrationNotReadyError) as exc_info:
            backend._resolve_model("obs", None)
        assert exc_info.value.reason == "uncalibrated"

    def test_layer_not_found_when_explicit_missing(self):
        backend = OpenCVDetectBackend(models={"obs@default": _make_model()}, defaults={"obs": "default"})
        with pytest.raises(CalibrationNotReadyError) as exc_info:
            backend._resolve_model("obs", "ghost")
        assert exc_info.value.reason == "layer_not_found"

    def test_load_all_scans_directory(self, tmp_path):
        _make_model("obs_a", "default").save(tmp_path)
        _make_model("obs_a", "fine").save(tmp_path)
        _make_model("obs_b", "default").save(tmp_path)

        backend = OpenCVDetectBackend.load_all(base_dir=tmp_path, image_dir=str(tmp_path))

        assert backend.loaded_layer_count == 3
        assert backend._resolve_model("obs_a", "fine").layer == "fine"
        assert backend._resolve_model("obs_b", None).layer == "default"

    def test_reload_picks_up_new_layer(self, tmp_path):
        _make_model("obs", "default").save(tmp_path)
        backend = OpenCVDetectBackend.load_all(base_dir=tmp_path, image_dir=str(tmp_path))
        assert backend.loaded_layer_count == 1

        _make_model("obs", "fine").save(tmp_path)
        backend.reload("obs")

        assert backend.loaded_layer_count == 2
        assert backend._resolve_model("obs", "fine").layer == "fine"

    def test_remove_drops_all_layers(self, tmp_path):
        _make_model("obs", "default").save(tmp_path)
        backend = OpenCVDetectBackend.load_all(base_dir=tmp_path, image_dir=str(tmp_path))
        backend.remove("obs")
        assert backend.loaded_layer_count == 0
        with pytest.raises(CalibrationNotReadyError):
            backend._resolve_model("obs", None)


# ─── 路由接缝 ───


@pytest.fixture
def calib_client(tmp_path):
    """带标定路由的 TestClient（mock gui/ctx/robot；含红色块图像供 collect 检测）。"""
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
    from embodied_agent.robot.pose import RobotPose

    cfg = AppConfig(_env_file=None)
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    box = cv2.boxPoints(((320, 240), (60, 60), 0)).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    img_path = str(img_dir / "00_test.jpeg")
    cv2.imwrite(img_path, img)

    gui = MagicMock()
    pose = RobotPose(x=0.3, y=0.1, z=0.15)  # 真实值对象：nudge 的 dataclasses.replace 依赖它
    gui.waypoints.get = MagicMock(return_value=pose)
    ctx = MagicMock()
    ctx.vision.capture_task_card = AsyncMock(return_value=img_path)
    gui.get_context = MagicMock(return_value=ctx)

    robot = MagicMock()
    robot.goto_waypoint = AsyncMock(return_value=True)
    robot.get_pose = AsyncMock(return_value=pose)
    robot.move_to = AsyncMock()

    router = create_router(
        gui, cfg, calibration=None, homography_dir=str(tmp_path / "calib"), robot=robot, image_dir=str(img_dir)
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), ctx, robot, tmp_path / "calib"


class TestSessionRoutes:
    """会话：GET 恢复视图、409 + force、Z 微调限幅。"""

    def test_session_inactive_when_empty(self, calib_client):
        client, *_ = calib_client
        assert client.get("/api/calibration/homography/session").json() == {"active": False}

    def test_session_view_after_start(self, calib_client):
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs", "layer_name": "粗层", "height": 0.45})
        view = client.get("/api/calibration/homography/session").json()
        assert view["active"] is True
        assert view["waypoint"] == "obs"
        assert view["layer_name"] == "粗层"
        assert view["height"] == 0.45
        assert len(view["records"]) == 9
        assert all(r["status"] == "pending" for r in view["records"])

    def test_start_conflict_409_then_force(self, calib_client):
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs", "height": 0.1})

        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "height": 0.1})
        assert resp.status_code == 409
        assert resp.json()["detail"]["session"]["active"] is True

        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "height": 0.2, "force": True})
        assert resp.status_code == 200

    def test_nudge_moves_and_returns_z(self, calib_client):
        client, _, robot, _ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs", "height": 0.1})
        resp = client.post("/api/calibration/homography/nudge", json={"dz": 0.005})
        assert resp.status_code == 200
        assert resp.json()["z"] == pytest.approx(0.155)
        robot.move_to.assert_awaited_once()

    def test_nudge_large_dz_allowed(self, calib_client):
        """nudge 不再限幅：大 dz 直接透传 move_to（Z 保护只剩 service 的 z_lower_m）。"""
        client, _, robot, _ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs", "height": 0.1})
        resp = client.post("/api/calibration/homography/nudge", json={"dz": 0.06})
        assert resp.status_code == 200
        assert resp.json()["z"] == pytest.approx(0.21)
        robot.move_to.assert_awaited_once()


class TestLayerRoutes:
    """层 CRUD + 首层自动默认 + 误差警示上报。

    （finish 走 collect 的全链路热更新由 test_calibration_api.py 的 full flow 覆盖。）
    """

    def test_layers_empty(self, calib_client):
        client, *_ = calib_client
        resp = client.get("/api/calibration/homography/layers", params={"waypoint": "obs"})
        assert resp.status_code == 200
        assert resp.json() == {"waypoint": "obs", "default_layer": None, "layers": []}

    def test_layers_list_and_default_flag(self, calib_client):
        client, _, _, calib_dir = calib_client
        _make_model("obs", "coarse", 0.45).save(calib_dir)
        _make_model("obs", "fine", 0.30).save(calib_dir)
        HomographyModel.set_default_layer("obs", "fine", calib_dir)

        data = client.get("/api/calibration/homography/layers", params={"waypoint": "obs"}).json()
        assert data["default_layer"] == "fine"
        by_name = {layer_info["layer"]: layer_info for layer_info in data["layers"]}
        assert by_name["fine"]["is_default"] is True
        assert by_name["coarse"]["is_default"] is False
        assert by_name["coarse"]["height"] == 0.45

    def test_set_default_layer_reloads_backend(self, calib_client):
        client, ctx, _, calib_dir = calib_client
        _make_model("obs", "a").save(calib_dir)
        _make_model("obs", "b").save(calib_dir)

        resp = client.post("/api/calibration/homography/layers/default", json={"waypoint": "obs", "layer": "b"})

        assert resp.status_code == 200
        assert HomographyModel.default_layer_name("obs", calib_dir) == "b"
        ctx.vision.reload_calibration.assert_called_with("obs")

    def test_delete_layer_reloads_backend(self, calib_client):
        client, ctx, _, calib_dir = calib_client
        _make_model("obs", "a").save(calib_dir)

        resp = client.delete("/api/calibration/homography/layers/obs/a")

        assert resp.status_code == 200
        assert not (calib_dir / "obs" / "a.json").exists()
        ctx.vision.reload_calibration.assert_called_with("obs")

    def test_delete_missing_layer_404(self, calib_client):
        client, *_ = calib_client
        assert client.delete("/api/calibration/homography/layers/obs/ghost").status_code == 404

    def test_status_reports_layer_overview(self, calib_client):
        client, _, _, calib_dir = calib_client
        model = _make_model("source_area_obs", "default")
        model._reproj_error = 5.0  # 超警示阈值
        model.save(calib_dir)

        data = client.get("/api/calibration/homography/status").json()
        zone = data["source_area_obs"]
        assert zone["calibrated"] is True  # 新语义：误差大也算已标定
        assert zone["layer_count"] == 1
        assert zone["error_excessive"] is True  # 但 UI 应标红
        assert data["scene_obs"]["calibrated"] is False  # 4 区全部出现在状态里
