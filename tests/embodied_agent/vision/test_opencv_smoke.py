# SPDX-License-Identifier: Apache-2.0
"""ticket-07: OpenCV 视觉后端冒烟测试（端到端，无需真实设备）。

全局相机模型（#590）：合成模型经 testkit 发布进 store，真实检测链路
（图像 → ColorDetector → 模型解算）把画面中的红色方块解回已知世界坐标。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import (  # noqa: E402
    HEIGHT,
    TABLE_TOUCH,
    WIDTH,
    build_backend,
    consistent_detection,
    flange_pose,
)
from color_testkit import EN_RED  # noqa: E402

from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402


def make_calibration_image(corners_px: list[tuple[float, float]]) -> np.ndarray:
    """在投影角点处绘制 30mm 红色方块（与合成模型自洽的像素图）。"""
    img = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    box = np.array([(px[0], px[1]) for px in corners_px], dtype=np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    return img


class TestOpenCVSmokeEndToEnd:
    """完整冒烟：标定 → 检测 → 世界坐标 → VisionService 消歧。"""

    @pytest.fixture
    def calibrated_backend(self, tmp_path):
        """已完成标定的 OpenCV 后端（合成全局相机模型 + 平面存档）。"""
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore

        _store, backend, _archives = build_backend(
            tmp_path,
            image_dir=str(tmp_path),
            color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),  # 隔离真实颜色档案
        )
        return backend

    @pytest.mark.asyncio
    async def test_smoke_detect_after_calibration(self, calibrated_backend, tmp_path):
        """标定后检测：合成图像 → 绝对坐标输出（米）。"""
        world_xy = (0.42, -0.28)
        # 块造在台面平面（issue #1332：方块 XY 用台面存档解算，z = 解算平面）
        det = consistent_detection(world_xy, plane_touch_z=TABLE_TOUCH, pose=flange_pose())
        cv2.imwrite(str(tmp_path / "00_smoke.jpeg"), make_calibration_image(det["corners_px"]))

        pose = flange_pose()
        results = await calibrated_backend.detect(EN_RED, SOURCE_AREA_OBS, pose)
        assert len(results) == 1
        obj = results[0]
        # 合成干净数据：解算回已知世界坐标（允许检测中心/角点亚像素噪声）
        assert abs(obj.x - world_xy[0]) < 0.01
        assert abs(obj.y - world_xy[1]) < 0.01

    @pytest.mark.asyncio
    async def test_smoke_vision_service_integration(self, calibrated_backend, tmp_path):
        """VisionService + OpenCV 后端完整链路。"""
        from embodied_agent.vision.service import VisionService

        svc = VisionService(vm=None, backend=calibrated_backend)

        world_xy = (0.40, -0.26)
        # 块造在台面平面（issue #1332：方块 XY 用台面存档解算，z = 解算平面）
        det = consistent_detection(world_xy, plane_touch_z=TABLE_TOUCH, pose=flange_pose())
        cv2.imwrite(str(tmp_path / "00_svc_test.jpeg"), make_calibration_image(det["corners_px"]))

        pose = flange_pose()
        block = await svc.find_block(EN_RED, pose, waypoint=SOURCE_AREA_OBS)

        assert block is not None
        assert abs(block.x - world_xy[0]) < 0.01
        assert abs(block.y - world_xy[1]) < 0.01

    @pytest.mark.asyncio
    async def test_smoke_no_target_returns_none(self, calibrated_backend, tmp_path):
        """无目标时 find_block 返回 None。"""
        from embodied_agent.vision.service import VisionService

        svc = VisionService(vm=None, backend=calibrated_backend)

        img = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
        cv2.imwrite(str(tmp_path / "00_empty.jpeg"), img)

        block = await svc.find_block(EN_RED, flange_pose(), waypoint=SOURCE_AREA_OBS)
        assert block is None
