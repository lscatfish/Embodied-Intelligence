# SPDX-License-Identifier: Apache-2.0
"""issue #127/#128 回归：calibration_20260731 真机标定测试集重放验证。

用 labels.json 的标注点对重放 HomographyModel.calibrate，结果应对得上当时 finish
落盘的 homography_result.json——8 点（source，点 3 检测失败）与 9 点（target）两个
用例，正是 N 点泛化的现成真机数据。点 3 的 skipped 照片（色块其实在场，颜色档案
失效所致）作为检测负样本回归：默认阈值策略应能检出。

数据集落点：tools/vm_smoke_server/data/smoke_images/testing-data/02（git 跟踪，
jpg 走 LFS）；缺失时整体跳过（同 testing-data 系列测试的约定）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_RED  # noqa: E402

from embodied_agent.vision.opencv.homography import HomographyModel  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

_DATASET_DIR = (
    Path(__file__).resolve().parents[3] / "tools" / "vm_smoke_server" / "data" / "smoke_images" / "testing-data" / "02"
)

# skipif 登记（#686，数据集类）：守卫条件 = 02 组真机标定测试集目录存在；
# 依赖资源 = tools/vm_smoke_server/data/smoke_images/testing-data/02（git 跟踪，
# jpg 走 LFS，浅拉取/LFS 未 smudge 时缺失即跳过）。数据集退役时本文件同批删除。
pytestmark = pytest.mark.skipif(not _DATASET_DIR.is_dir(), reason=f"真机测试集不存在: {_DATASET_DIR}")


def _load_case(waypoint: str) -> tuple[list, dict, dict]:
    """返回 (confirmed 点对, labels, 落盘结果)。点对取每点最终有效记录（labels 顶层字段）。"""
    case_dir = _DATASET_DIR / waypoint
    labels = json.loads((case_dir / "labels.json").read_text(encoding="utf-8"))
    result = json.loads((case_dir / "homography_result.json").read_text(encoding="utf-8"))
    pairs = [(tuple(p["pixel_xy"]), tuple(p["world_xy"])) for p in labels["points"] if p["status"] == "confirmed"]
    return pairs, labels, result


class TestRefitMatchesRecorded:
    """重放拟合 = 当时落盘结果（点数/重投影误差/逐点变换精度）。"""

    @pytest.mark.parametrize(
        ("waypoint", "expected_points"),
        [(SOURCE_AREA_OBS, 8), (TARGET_AREA_OBS, 9)],
    )
    def test_refit(self, waypoint, expected_points):
        pairs, labels, result = _load_case(waypoint)
        assert len(pairs) == expected_points == result["point_count"]

        cv2.setRNGSeed(0)  # findHomography RANSAC 内部用 RNG，定种子保重放稳定
        model = HomographyModel()
        reproj = model.calibrate(pairs)

        # 同一批点对 + 同一求解器：重投影误差应与落盘值一致（容忍 RANSAC 残差抖动）
        assert reproj == pytest.approx(result["reprojection_error_px"], abs=0.05)
        # 逐点回代：标注像素变换后应落在标注世界坐标 1mm 内
        for (u, v), (x_mm, y_mm) in pairs:
            tx, ty = model.transform(u, v)
            assert tx == pytest.approx(x_mm, abs=1.0)
            assert ty == pytest.approx(y_mm, abs=1.0)

    def test_confirmed_world_matches_grid_expectation(self):
        """数据集完整性：confirmed 点的 world_xy 与 anchor+网格推算值一致（0.2mm 量化容差）。"""
        for waypoint in (SOURCE_AREA_OBS, TARGET_AREA_OBS):
            _, labels, _ = _load_case(waypoint)
            for p in labels["points"]:
                if p["status"] != "confirmed":
                    continue
                assert p["world_xy"][0] == pytest.approx(p["expected_world_xy"][0], abs=0.2)
                assert p["world_xy"][1] == pytest.approx(p["expected_world_xy"][1], abs=0.2)


class TestSkippedPhotosAreDetectable:
    """点 3 负样本回归：skipped 照片里色块其实在场，默认阈值策略应检出（issue #129 动机的实据）。

    检测失败是颜色档案失效而非缺块——打包时独立 HSV 复核质心约 (1396,1378)px。
    """

    def test_first_skipped_photo_detects_red_by_default(self):
        from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy

        photo = _DATASET_DIR / SOURCE_AREA_OBS / "point_3_skipped_attempt1.jpg"
        if not photo.exists():
            pytest.skip(f"负样本照片不存在: {photo}")
        image = cv2.imread(str(photo))
        assert image is not None

        detection = DetectionService()
        detections, status = detection.detect(image, EN_RED, SOURCE_AREA_OBS, policy=SearchPolicy.DEFAULT_ONLY)

        assert status == "default"
        assert detections, "默认阈值应能检出 skipped 照片中的 RED 色块（档案失效≠缺块）"
        det = detections[0]
        assert det.center_px[0] == pytest.approx(1396, abs=30)
        assert det.center_px[1] == pytest.approx(1378, abs=30)
