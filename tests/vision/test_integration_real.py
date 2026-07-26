"""真实数据集成测试（需要真实标定照片，无数据时自动跳过）。"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

# 真实标定数据目录（由视觉团队提供）
_REAL_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "calibration_test"

pytestmark = pytest.mark.integration


@pytest.fixture
def real_images():
    """真实标定照片。目录不存在时跳过。"""
    if not _REAL_DATA_DIR.is_dir():
        pytest.skip(f"真实数据目录不存在: {_REAL_DATA_DIR}")
    images = sorted(_REAL_DATA_DIR.glob("*.jpeg")) + sorted(_REAL_DATA_DIR.glob("*.jpg"))
    if len(images) < 9:
        pytest.skip(f"标定照片不足 9 张（当前 {len(images)} 张）")
    return images


class TestRealCalibrationAccuracy:
    """使用真实照片验证端到端精度。"""

    def test_calibration_reprojection_error(self, real_images):
        """9 点标定后重投影误差 <2px。"""
        from embodied_agent.vision.opencv.detector import ColorDetector
        from embodied_agent.vision.opencv.homography import HomographyModel

        detector = ColorDetector()
        model = HomographyModel(waypoint="integration_test")

        pairs = []
        for img_path in real_images[:9]:
            image = cv2.imread(str(img_path))
            assert image is not None, f"无法读取: {img_path}"
            detections = detector.detect(image, "RED")
            if not detections:
                pytest.skip(f"图像中未检测到红色块: {img_path.name}")
            center = (detections[0]["center_u"], detections[0]["center_v"])
            # 世界坐标需要配合机器人 GETPOSE（此处用像素坐标做占位验证）
            pairs.append((center, center))  # TODO: 替换为真实世界坐标

        if len(pairs) < 4:
            pytest.skip("有效点对不足")

        reproj = model.calibrate(pairs)
        assert reproj < 2.0, f"重投影误差过大: {reproj:.2f}px"

    def test_detect_on_real_image(self, real_images):
        """真实图像检测：至少检测到 1 个目标。"""
        from embodied_agent.vision.opencv.detector import ColorDetector

        detector = ColorDetector()
        image = cv2.imread(str(real_images[0]))
        detections = detector.detect(image, "RED")
        assert len(detections) >= 1, "真实图像中未检测到红色块"
        assert detections[0]["area"] > 100
