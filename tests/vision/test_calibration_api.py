"""ticket-05: GUI 九点标定 API 接口测试。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from fastapi.testclient import TestClient  # noqa: E402  # cv2 importorskip 之后的延迟导入


@pytest.fixture
def calibration_app(tmp_path):
    """构建带标定路由的 FastAPI 测试应用。"""
    from unittest.mock import AsyncMock, MagicMock

    from embodied_agent.config import AppConfig
    from embodied_agent.robot.pose import RobotPose
    from embodied_agent.vision.opencv.color_profile import ColorProfileStore
    from embodied_agent.vision.opencv.detection_service import DetectionService

    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"  # 颜色档案仅 OpenCV 模式参与采集（VM 模式保持纯默认阈值）

    # 创建带红色块的测试图像（sweep 端点需要真实检测）
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    rect = ((320, 240), (60, 60), 0)
    box = cv2.boxPoints(rect).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    cv2.imwrite(str(img_dir / "00_test.jpeg"), img)

    # 检测服务注入 tmp 档案目录：与仓库 data/ 下真实档案隔离，且可预置样本
    store = ColorProfileStore(base_dir=tmp_path / "colors")
    detection = DetectionService(color_profiles=store)

    # mock gui server
    gui = MagicMock()
    gui.waypoints = MagicMock()

    obs_pose = RobotPose(x=0.3, y=0.1, z=0.15)

    def wp_get(name):
        known = {"source_area_obs", "target_area_obs", "scene_obs", "task_card_obs"}
        return obs_pose if name in known else None

    gui.waypoints.get = MagicMock(side_effect=wp_get)

    # mock context（homography_sweep 需要 ctx.vision.capture_task_card）
    ctx = MagicMock()
    latest_image = {"path": str(img_dir / "00_test.jpeg")}

    async def fake_capture():
        return latest_image["path"]

    ctx.vision.capture_task_card = AsyncMock(side_effect=fake_capture)
    gui.get_context = MagicMock(return_value=ctx)
    gui._latest_image = latest_image
    gui._test_store = store  # 测试经此预置颜色档案样本
    gui._test_cfg = cfg  # 测试经此切换 vision_backend

    # mock robot service：状态驱动——move_to/goto 更新当前位姿，get_pose 读回
    robot_state = {"pose": RobotPose(x=0.32, y=0.12, z=0.09)}  # anchor 预备位（吸盘贴块顶）

    async def fake_move_to(pose):
        robot_state["pose"] = pose

    async def fake_get_pose():
        return robot_state["pose"]

    async def fake_goto(name):
        robot_state["pose"] = wp_get(name)
        return True

    robot = MagicMock()
    robot.get_pose = AsyncMock(side_effect=fake_get_pose)
    robot.move_to = AsyncMock(side_effect=fake_move_to)
    robot.goto_waypoint = AsyncMock(side_effect=fake_goto)

    from embodied_agent.gui.routes import create_router

    router = create_router(
        gui, cfg, calibration=None, homography_dir=str(tmp_path), robot=robot, image_dir=str(img_dir), detection=detection
    )

    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router)
    return TestClient(app), tmp_path, gui


def _start_and_anchor(client):
    """进入 sweep 阶段：start → anchor（anchor 位姿 = 夹具初始位姿 (0.32, 0.12, 0.09)）。"""
    resp = client.post("/api/calibration/homography/start", json={"waypoint": "source_area_obs"})
    assert resp.status_code == 200
    resp = client.post("/api/calibration/homography/anchor")
    assert resp.status_code == 200


def _write_block_image(img_dir, name, cx, cy):
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    box = cv2.boxPoints(((cx, cy), (60, 60), 0)).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    path = str(img_dir / name)
    cv2.imwrite(path, img)
    return path


class TestHomographyCalibrationAPI:
    """九点标定 API 端点。"""

    def test_status_no_calibration(self, calibration_app):
        client, tmp_path, _ = calibration_app
        resp = client.get("/api/calibration/homography/status")
        assert resp.status_code == 200
        data = resp.json()
        assert "source_area_obs" in data or data == {}

    def test_start_requires_waypoint_taught(self, calibration_app):
        client, tmp_path, _ = calibration_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "nonexistent_obs"})
        assert resp.status_code in (400, 422, 503)

    def test_start_with_valid_waypoint(self, calibration_app):
        client, tmp_path, _ = calibration_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "source_area_obs"})
        assert resp.status_code == 200
        data = resp.json()
        assert data.get("ok") is True or "session" in str(data)

    def test_full_calibration_flow(self, calibration_app):
        client, tmp_path, gui = calibration_app
        img_dir = tmp_path / "images"

        _start_and_anchor(client)

        # 扫 9 个点（每次写新图 + 更新 capture 路径 + sweep）
        for i in range(9):
            row, col = divmod(i, 3)
            cx, cy = 150 + col * 170, 120 + row * 130
            gui._latest_image["path"] = _write_block_image(img_dir, f"{i:02d}_pt.jpeg", cx, cy)

            resp = client.post("/api/calibration/homography/sweep")
            assert resp.status_code == 200
            assert resp.json()["status"] == "confirmed"

        # 世界坐标合成：点 0 偏移 (-40mm,-40mm)，world = F + (P_obs − Pᵢ) = (360, 160)mm
        view = client.get("/api/calibration/homography/session").json()
        assert view["phase"] == "review"
        assert view["records"][0]["world_xy"] == [pytest.approx(360.0), pytest.approx(160.0)]

        # 完成标定
        resp = client.post("/api/calibration/homography/finish")
        assert resp.status_code == 200
        data = resp.json()
        assert "reprojection_error_px" in data
        # finish 后热更新识别后端（免重启）+ 首层自动成为默认层
        gui.get_context.return_value.vision.reload_calibration.assert_called_with("source_area_obs")
        from embodied_agent.vision.opencv.homography import HomographyModel

        assert HomographyModel.default_layer_name("source_area_obs", tmp_path) == "default"
        # anchor_z 取自 anchor 时刻法兰 Z（夹具 0.09m）
        model = HomographyModel(waypoint="source_area_obs", layer="default")
        assert model.load(tmp_path)
        assert model.anchor_z == pytest.approx(0.09)

    def test_finish_anchor_z_override(self, calibration_app):
        """finish 可选 anchor_z 参数手动修正层高度（缺省取 anchor 时刻法兰 Z）。"""
        client, tmp_path, gui = calibration_app
        img_dir = tmp_path / "images"

        _start_and_anchor(client)
        for i in range(9):
            row, col = divmod(i, 3)
            gui._latest_image["path"] = _write_block_image(img_dir, f"{i:02d}_pt.jpeg", 150 + col * 170, 120 + row * 130)
            assert client.post("/api/calibration/homography/sweep").status_code == 200

        resp = client.post("/api/calibration/homography/finish", json={"anchor_z": 0.123})
        assert resp.status_code == 200

        from embodied_agent.vision.opencv.homography import HomographyModel

        model = HomographyModel(waypoint="source_area_obs", layer="default")
        assert model.load(tmp_path)
        assert model.anchor_z == pytest.approx(0.123)

    def test_finish_with_degenerate_points_returns_400(self, calibration_app):
        """所有点像素坐标相同（冒烟服务返回同一张图）→ 标定退化，应返回 400 而非 500。"""
        client, tmp_path, gui = calibration_app

        _start_and_anchor(client)

        # 扫 4 个点（同一张图 → 像素坐标全一样）
        for _ in range(4):
            resp = client.post("/api/calibration/homography/sweep")
            assert resp.status_code == 200

        resp = client.post("/api/calibration/homography/finish")
        assert resp.status_code == 400
        assert "退化" in resp.json()["detail"] or "标定失败" in resp.json()["detail"]

    def test_delete_calibration(self, calibration_app):
        client, tmp_path, _ = calibration_app
        resp = client.delete("/api/calibration/homography/source_area_obs")
        assert resp.status_code == 200

    def test_sweep_uses_color_profile_when_present(self, calibration_app):
        """issue #94 回归 + issue #129 两级降级：有颜色档案的观察位，扫点必须先走档案。

        预置 Hue 落在蓝色段的档案（与图中红色块不匹配）：档案被优先尝试但空检，
        经 issue #129 两级降级走 UNION 兜底检出，响应标 color_profile="fallback"。
        若档案被绕开裸走默认阈值（#94 bug），状态会是 "default" 而非 "fallback"。
        """
        from embodied_agent.vision.opencv.color_profile import ColorSample
        from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy

        client, tmp_path, gui = calibration_app
        gui._test_store.add_sample(
            "source_area_obs",
            "RED",
            ColorSample(ranges=[{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=3600),
        )

        # 机制前置断言（原 test_homography_layers.py::TestSweepProfileFallback 并入此处）：
        # 失配档案下仅档案策略确实空检（兜底前的现场状态）；UNION 能检出红块
        detection = DetectionService(color_profiles=gui._test_store)
        image = cv2.imread(gui._latest_image["path"])
        assert detection.detect(image, "RED", "source_area_obs", policy=SearchPolicy.PROFILE_THEN_DEFAULT)[0] == []
        assert detection.detect(image, "RED", "source_area_obs", policy=SearchPolicy.UNION)[0] != []

        _start_and_anchor(client)
        resp = client.post("/api/calibration/homography/sweep")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "confirmed"
        assert data["color_profile"] == "fallback"
        assert data["pixel_xy"] is not None

    def test_sweep_profile_status_calibrated(self, calibration_app):
        """档案匹配时扫点确认成功，响应带 color_profile="calibrated"。"""
        from embodied_agent.vision.opencv.color_profile import ColorSample

        client, tmp_path, gui = calibration_app
        gui._test_store.add_sample(
            "source_area_obs",
            "RED",
            ColorSample(ranges=[{"H": (0, 10), "S": (150, 255), "V": (150, 255)}], area=3600),
        )

        _start_and_anchor(client)
        resp = client.post("/api/calibration/homography/sweep")
        assert resp.status_code == 200
        assert resp.json()["color_profile"] == "calibrated"
        assert resp.json()["status"] == "confirmed"

    def test_sweep_profile_status_default(self, calibration_app):
        """无档案时扫点走默认阈值，响应带 color_profile="default"。"""
        client, tmp_path, _ = calibration_app
        _start_and_anchor(client)
        resp = client.post("/api/calibration/homography/sweep")
        assert resp.status_code == 200
        assert resp.json()["color_profile"] == "default"

    def test_sweep_failure_hint_without_profile(self, calibration_app):
        """无档案且未检出时，该点自动跳过，fail_reason 为默认阈值分案（含颜色标定引导）。"""
        client, tmp_path, gui = calibration_app
        # 无红块的空白图
        blank = np.zeros((480, 640, 3), dtype=np.uint8)
        blank[:] = (40, 40, 40)
        blank_path = str(tmp_path / "images" / "00_blank.jpeg")
        cv2.imwrite(blank_path, blank)
        gui._latest_image["path"] = blank_path

        _start_and_anchor(client)
        resp = client.post("/api/calibration/homography/sweep")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "skipped"
        assert "无颜色档案，使用默认阈值" in data["fail_reason"]

    def test_sweep_vm_mode_ignores_profile(self, calibration_app):
        """VM 模式：即使磁盘存在匹配档案也不用（保持纯默认阈值，与旧版行为一致）。"""
        from embodied_agent.vision.opencv.color_profile import ColorSample

        client, tmp_path, gui = calibration_app
        gui._test_cfg.vision_backend = "vm"
        gui._test_store.add_sample(
            "source_area_obs",
            "RED",
            ColorSample(ranges=[{"H": (0, 10), "S": (150, 255), "V": (150, 255)}], area=3600),
        )

        _start_and_anchor(client)
        resp = client.post("/api/calibration/homography/sweep")
        assert resp.status_code == 200
        assert resp.json()["color_profile"] == "default"
