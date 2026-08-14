"""Review 修复：标定真实检测 + async to_thread + 位移补偿接入。"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from embodied_agent.robot.pose import RobotPose

cv2 = pytest.importorskip("cv2")


def make_red_block_image(center=(320, 240), size_px=60):
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    rect = ((center[0], center[1]), (size_px, size_px), 0)
    box = cv2.boxPoints(rect).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    return img


def make_backend(tmp_path, *, calibration_pose=None, anchor_z=0.0):
    """通过标定层目录公开接口装配一个真实 OpenCV 后端。"""
    from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
    from embodied_agent.robot.pose import RobotPose
    from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
    from embodied_agent.vision.opencv.homography import HomographyModel

    model = HomographyModel.from_matrix(
        np.array([[0.5, 0, 0], [0, 0.5, 0], [0, 0, 1]], dtype=np.float64),
        reprojection_error=0.5,
    )
    catalog = HomographyCatalog(tmp_path / "homography")
    calibration_pose = calibration_pose or RobotPose(x=0.0, y=0.0, z=0.15, qw=1.0)
    catalog.publish(
        LayerDraft(
            LayerRef(LayerScope("obs"), "default"),
            model,
            anchor_z=anchor_z,
            calibration_pose=calibration_pose,
        )
    )
    return OpenCVDetectBackend(
        calibrations=catalog.inventory(),
        image_dir=str(tmp_path),
        catalog=catalog,
    )


class TestDetectUsesToThread:
    """detect() 内 CPU 密集操作不阻塞事件循环。"""

    @pytest.mark.asyncio
    async def test_detect_does_not_block_loop(self, tmp_path):
        """detect 执行期间事件循环仍能处理其他协程。"""
        from embodied_agent.robot.pose import RobotPose

        img = make_red_block_image()
        cv2.imwrite(str(tmp_path / "00_test.jpeg"), img)

        backend = make_backend(tmp_path)

        # 并发：detect + 一个 sleep(0) 协程
        loop_responsive = False

        async def check_loop():
            nonlocal loop_responsive
            await asyncio.sleep(0)
            loop_responsive = True

        pose = RobotPose(x=0.0, y=0.0, z=0.15, qw=1.0)
        results, _ = await asyncio.gather(
            backend.detect("RED", "obs", pose),
            check_loop(),
        )
        assert len(results) == 1
        assert loop_responsive


class TestDetectWithDisplacement:
    """detect() 接入位移补偿（由 capture_pose 派生当前 XY）。"""

    @pytest.mark.asyncio
    async def test_detect_applies_displacement(self, tmp_path):
        from embodied_agent.robot.pose import RobotPose

        img = make_red_block_image(center=(320, 240))
        cv2.imwrite(str(tmp_path / "00_test.jpeg"), img)

        backend = make_backend(tmp_path, calibration_pose=RobotPose(x=0.300, y=0.100, z=0.15, qw=1.0))

        # 无位移：capture_pose=calibration_pose → 320*0.5=160mm → 0.160m
        pose_calib = RobotPose(x=0.300, y=0.100, z=0.15, qw=1.0)
        results = await backend.detect("RED", "obs", pose_calib)
        assert abs(results[0].x - 0.160) < 0.001
        assert abs(results[0].y - 0.120) < 0.001

        # 有位移：相机向右移 50mm → x 应加 50mm → 0.210m
        pose_shifted = RobotPose(x=0.350, y=0.100, z=0.15, qw=1.0)
        results = await backend.detect("RED", "obs", pose_shifted)
        assert abs(results[0].x - 0.210) < 0.001
        assert abs(results[0].y - 0.120) < 0.001

    @pytest.mark.asyncio
    async def test_evidence_records_both_poses_and_xy_displacement(self, tmp_path):
        from embodied_agent.robot.pose import RobotPose

        img = make_red_block_image(center=(320, 240))
        cv2.imwrite(str(tmp_path / "00_test.jpeg"), img)

        calibration_pose = RobotPose(x=0.300, y=0.100, z=0.15, qw=1.0)
        backend = make_backend(tmp_path, calibration_pose=calibration_pose)

        pose = RobotPose(x=0.350, y=0.100, z=0.15, qw=1.0)
        batch = await backend.detect_with_evidence("RED", "obs", pose)
        assert batch.calibration_pose == calibration_pose
        assert batch.capture_pose == pose
        assert batch.displacement_xy_m == pytest.approx((0.05, 0.0))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("pose", "delta_z_m", "rotation_deg"),
        [
            (RobotPose(x=0.0, y=0.0, z=0.156, qw=1.0), 0.006, 0.0),
            (RobotPose(x=0.0, y=0.0, z=0.15, qw=0.999847695, qx=0.017452406), 0.0, 2.0),
        ],
    )
    async def test_z_or_rotation_over_tolerance_stops_without_fallback(self, tmp_path, pose, delta_z_m, rotation_deg):
        from embodied_agent.vision.opencv.backend import ObservationPoseMismatchError

        img = make_red_block_image(center=(320, 240))
        cv2.imwrite(str(tmp_path / "00_test.jpeg"), img)
        backend = make_backend(tmp_path)

        with pytest.raises(ObservationPoseMismatchError) as caught:
            await backend.detect("RED", "obs", pose)

        assert caught.value.delta_z_m == pytest.approx(delta_z_m)
        assert caught.value.rotation_deg == pytest.approx(rotation_deg, abs=1e-5)


class TestDetectReturnsAnchorZ:
    """detect 返回的 z = 标定层 anchor_z（抓放工作高度唯一来源，issue #125 撞机修复）。"""

    @pytest.mark.asyncio
    async def test_z_is_layer_anchor_z(self, tmp_path):
        from embodied_agent.robot.pose import RobotPose

        img = make_red_block_image(center=(320, 240))
        cv2.imwrite(str(tmp_path / "00_test.jpeg"), img)

        backend = make_backend(tmp_path, anchor_z=0.231)

        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1.0)
        results = await backend.detect("RED", "obs", pose)
        assert len(results) == 1
        assert results[0].z == pytest.approx(0.231)


class TestCalibrationRealDetection:
    """标定 confirm 端点使用真实像素检测。"""

    def test_confirm_stores_real_pixel_coords(self, tmp_path):
        """sweep 后标定会话中的像素坐标来自实际检测，非硬编码。"""
        from unittest.mock import AsyncMock, MagicMock

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from embodied_agent.calibration.homography_catalog import HomographyCatalog
        from embodied_agent.config import AppConfig
        from embodied_agent.gui.routes import create_router
        from embodied_agent.motion.configuration import MotionConfigurationRepository
        from embodied_agent.motion.executor import MotionManager
        from embodied_agent.robot.pose import RobotPose
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore
        from embodied_agent.vision.opencv.detection_service import DetectionService

        cfg = AppConfig(_env_file=None)
        gui = MagicMock()
        gui.waypoints = MagicMock()
        obs_pose = RobotPose(x=0.3, y=0.1, z=0.15)
        gui.waypoints.get = MagicMock(return_value=obs_pose)

        # 写一张红色块图像到 image_dir
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        img = make_red_block_image(center=(200, 150))
        img_path = str(img_dir / "00_test.jpeg")
        cv2.imwrite(img_path, img)

        # mock context（homography_sweep 需要 ctx.vision.capture_task_card）
        ctx = MagicMock()
        ctx.vision.capture_task_card = AsyncMock(return_value=img_path)
        gui.get_context = MagicMock(return_value=ctx)

        robot = MagicMock()
        robot.goto_waypoint = AsyncMock(return_value=True)
        robot.move_to = AsyncMock()

        async def fake_pose():
            p = MagicMock()
            p.x, p.y, p.z = 0.3, 0.1, 0.09  # anchor 预备位（z 低于观察位 0.15，过 issue #190 校验）
            return p

        robot.get_pose = AsyncMock(side_effect=fake_pose)

        router = create_router(
            gui,
            cfg,
            calibration=None,
            catalog=HomographyCatalog(tmp_path / "calib"),
            robot=robot,
            motion=MotionManager(
                MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
                robot,
            ),
            image_dir=str(img_dir),
            # 隔离机器上的真实颜色档案（runtime_config 现场采样数据）：
            # 合成图色块面积/HSV 不在现场档案窗内，档案优先策略会检不出；
            # 本测试的原意是"无档案走默认阈值"，故注入空档案目录。
            detection=DetectionService(color_profiles=ColorProfileStore(base_dir=tmp_path / "profiles")),
        )
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)

        # 开始标定 → anchor 对齐 → 扫第一个点
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "source_area_obs"})
        assert resp.status_code == 200
        resp = client.post("/api/calibration/homography/anchor")
        assert resp.status_code == 200

        # sweep 应检测图像中的红色块
        resp = client.post("/api/calibration/homography/sweep")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "confirmed"
        # 像素坐标应接近 (200, 150)（图像中红色块中心）
        assert abs(data["pixel_xy"][0] - 200) < 10
        assert abs(data["pixel_xy"][1] - 150) < 10
