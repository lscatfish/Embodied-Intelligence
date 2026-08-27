# SPDX-License-Identifier: Apache-2.0
"""issue #192：VM 02 组 Gamma 照片视觉鲁棒性交叉测试回归。

02 组（tools/vm_smoke_server/data/smoke_images/testing-data/02，2026-07-31 真机九点
标定）照片经 VM 自带 Gamma 增强、饱和度被洗白，是 #182 低饱和洗白增强机制
（vision/opencv/lighting.py 的 boost_saturation_if_washed）针对的现场场景。本测试
对该组全部照片跑默认阈值检测管线（SearchPolicy.DEFAULT_ONLY，即洗白增强路径）：

- confirmed 点（source RED 8 张 + target GREEN 9 张）：必须检出，且检出中心与
  labels.json 标注真值的像素误差 ≤15px；再经各观察位落盘单应（homography_result.json）
  变换，世界坐标误差 ≤2mm。
- source 点 3 的 8 张 skipped 照片：历史 skipped 是**当时颜色档案失效**（打包复核：
  色块在场，质心约 (1396,1378)px），不是算法检不出——默认阈值策略必须全部检出，
  作为"档案失效≠缺块"的负样本回归（呼应 #129）。
- 交叉基线：同一检测器对 pack4_task2（tests/embodied_agent/data/pack4_task2）同色系的 12 张
  已知颜色照片（6 物块 + 6 托盘，任务序 橙→绿,绿→黄,红→紫,紫→红,黄→蓝,蓝→橙 由
  timeline.json 事件映射）做默认阈值检出基线。两组均为 VM Gamma 洗白图、均触发
  洗白增强，检出率均 100%——Gamma 洗白的影响被增强机制吸收。

数据集缺失时整体跳过（同 testing-data / pack4 系列测试约定）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_BLUE, EN_GREEN, EN_ORANGE, EN_PURPLE, EN_RED, EN_YELLOW  # noqa: E402

from embodied_agent.vision.opencv.detection_service import (  # noqa: E402
    DetectionService,
    SearchPolicy,
)
from embodied_agent.vision.opencv.lighting import boost_saturation_if_washed  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

_DATASET_DIR = (
    Path(__file__).resolve().parents[3] / "tools" / "vm_smoke_server" / "data" / "smoke_images" / "testing-data" / "02"
)
_PACK4_DIR = Path(__file__).resolve().parents[1] / "data" / "pack4_task2"

# 像素误差容差：实测最大 7.7px（confirmed 点），取 15px 留余量
_PIXEL_TOL = 15.0
# 世界坐标误差容差：实测最大 0.81mm（经落盘单应回代），取 2mm
_WORLD_TOL_MM = 2.0
# 点 3 skipped 照片复核质心（打包时独立 HSV 复核，见 02/README.md 已知缺失节）
_SKIPPED_CENTROID = (1396.0, 1378.0)
_SKIPPED_TOL = 30.0

# pack4_task2 基线：(预期颜色, 照片文件名)。物块照片为 6 次 detect_blocks 事件对应
# CAPTURE 帧（任务序 block_color=橙,绿,红,紫,黄,蓝），托盘照片为 6 次 detect_trays
# 事件对应帧（托盘色=绿,黄,紫,红,蓝,橙），映射由 timeline.json capture_event_idx 推出。
_PACK4_BASELINE = [
    (EN_ORANGE, SOURCE_AREA_OBS, "00_20260801114054750.jpg"),
    (EN_GREEN, SOURCE_AREA_OBS, "00_20260801114119858.jpg"),
    (EN_RED, SOURCE_AREA_OBS, "00_20260801114146037.jpg"),
    (EN_PURPLE, SOURCE_AREA_OBS, "00_20260801114212066.jpg"),
    (EN_YELLOW, SOURCE_AREA_OBS, "00_20260801114236630.jpg"),
    (EN_BLUE, SOURCE_AREA_OBS, "00_20260801114303647.jpg"),
    (EN_GREEN, TARGET_AREA_OBS, "00_20260801114058597.jpg"),
    (EN_YELLOW, TARGET_AREA_OBS, "00_20260801114123516.jpg"),
    (EN_PURPLE, TARGET_AREA_OBS, "00_20260801114149540.jpg"),
    (EN_RED, TARGET_AREA_OBS, "00_20260801114215719.jpg"),
    (EN_BLUE, TARGET_AREA_OBS, "00_20260801114240304.jpg"),
    (EN_ORANGE, TARGET_AREA_OBS, "00_20260801114307385.jpg"),
]

# skipif 登记（#686，数据集类）：守卫条件 = 02 组真机标定测试集目录存在；
# 依赖资源 = tools/vm_smoke_server/data/smoke_images/testing-data/02（git 跟踪，
# jpg 走 LFS，浅拉取/LFS 未 smudge 时缺失即跳过）。数据集退役时本文件同批删除。
pytestmark = pytest.mark.skipif(not _DATASET_DIR.is_dir(), reason=f"真机测试集不存在: {_DATASET_DIR}")


def _load_case(waypoint: str) -> tuple[dict, np.ndarray]:
    case_dir = _DATASET_DIR / waypoint
    labels = json.loads((case_dir / "labels.json").read_text(encoding="utf-8"))
    matrix = np.array(
        json.loads((case_dir / "homography_result.json").read_text(encoding="utf-8"))["matrix"],
        dtype=np.float64,
    )
    return labels, matrix


def _detect_default(image: np.ndarray, color: str, waypoint: str) -> list[dict]:
    detections, status = DetectionService().detect(image, color, waypoint, policy=SearchPolicy.DEFAULT_ONLY)
    assert status == "default"
    return detections


def _nearest(detections: list[dict], u: float, v: float) -> tuple[dict, float]:
    best, best_dist = None, math.inf
    for det in detections:
        dist = math.hypot(det["center_u"] - u, det["center_v"] - v)
        if dist < best_dist:
            best, best_dist = det, dist
    return best, best_dist


def _read_photo(waypoint: str, filename: str) -> np.ndarray:
    path = _DATASET_DIR / waypoint / filename
    if not path.exists():
        pytest.skip(f"照片不存在: {path}")
    image = cv2.imread(str(path))
    assert image is not None
    return image


class TestConfirmedPointsDetection:
    """02 组 confirmed 点：默认阈值（洗白增强）管线必须检出，中心误差在容差内。"""

    @pytest.mark.parametrize("waypoint", [SOURCE_AREA_OBS, TARGET_AREA_OBS])
    def test_detect_rate_and_pixel_error(self, waypoint):
        labels, _ = _load_case(waypoint)
        color = labels["color"]
        confirmed = [p for p in labels["points"] if p["status"] == "confirmed"]
        errors = []
        for p in confirmed:
            image = _read_photo(waypoint, p["image_filename"])
            detections = _detect_default(image, color, waypoint)
            assert detections, f"{waypoint} 点 {p['index']} 默认阈值应检出 {color} 色块"
            det, dist = _nearest(detections, *p["pixel_xy"])
            assert dist <= _PIXEL_TOL, (
                f"{waypoint} 点 {p['index']} 中心误差 {dist:.1f}px 超容差 {_PIXEL_TOL}px "
                f"(真值 {p['pixel_xy']}, 检出 ({det['center_u']:.0f},{det['center_v']:.0f}))"
            )
            errors.append(dist)
        # 检出率 100%（上面逐点已断言，此处聚合防未来有人放宽单点断言）
        assert len(errors) == len(confirmed)

    @pytest.mark.parametrize("waypoint", [SOURCE_AREA_OBS, TARGET_AREA_OBS])
    def test_world_error_via_recorded_homography(self, waypoint):
        """检出中心经该次标定落盘单应变换，世界坐标与标注真值一致（顺带验证单应可用）。"""
        labels, matrix = _load_case(waypoint)
        color = labels["color"]
        for p in labels["points"]:
            if p["status"] != "confirmed":
                continue
            image = _read_photo(waypoint, p["image_filename"])
            detections = _detect_default(image, color, waypoint)
            det, _ = _nearest(detections, *p["pixel_xy"])
            pt = cv2.perspectiveTransform(np.array([[(det["center_u"], det["center_v"])]], dtype=np.float64), matrix)[
                0, 0
            ]
            world_err = math.hypot(pt[0] - p["world_xy"][0], pt[1] - p["world_xy"][1])
            assert world_err <= _WORLD_TOL_MM, (
                f"{waypoint} 点 {p['index']} 世界误差 {world_err:.2f}mm 超容差 {_WORLD_TOL_MM}mm"
            )

    @pytest.mark.parametrize("waypoint", [SOURCE_AREA_OBS, TARGET_AREA_OBS])
    def test_washout_boost_triggered(self, waypoint):
        """02 组照片必须被判定为 Gamma 洗白场景并触发 S 通道增强——检出靠的是增强机制。"""
        labels, _ = _load_case(waypoint)
        for p in labels["points"]:
            for attempt in p["attempts"]:
                image = _read_photo(waypoint, attempt["image_filename"])
                _, boosted = boost_saturation_if_washed(image)
                assert boosted, f"{waypoint}/{attempt['image_filename']} 应触发洗白增强（p99(S) < 阈值）"


class TestSkippedNegativeSamples:
    """source 点 3 的 8 张 skipped 照片：色块在场、当时档案失效所致，默认阈值必须全部检出。"""

    def test_all_attempts_detect_red(self):
        labels, _ = _load_case(SOURCE_AREA_OBS)
        point3 = next(p for p in labels["points"] if p["status"] == "skipped")
        assert point3["attempt_count"] == 8
        for attempt in point3["attempts"]:
            image = _read_photo(SOURCE_AREA_OBS, attempt["image_filename"])
            detections = _detect_default(image, EN_RED, SOURCE_AREA_OBS)
            assert detections, f"点 3 第 {attempt['attempt']} 次尝试照片默认阈值应检出 RED 色块（档案失效≠缺块）"
            det, dist = _nearest(detections, *_SKIPPED_CENTROID)
            assert dist <= _SKIPPED_TOL, (
                f"点 3 第 {attempt['attempt']} 次尝试中心误差 {dist:.1f}px 超容差 "
                f"(复核质心 {_SKIPPED_CENTROID}, 检出 ({det['center_u']:.0f},{det['center_v']:.0f}))"
            )


# skipif 登记（#686，数据集类）：守卫条件 = pack4_task2 数据集目录存在；
# 依赖资源 = tests/embodied_agent/data/pack4_task2（#573 定案：回放套件已退役、
# 照片资产保留供视觉检测回归）。数据集退役时本类同批删除。
@pytest.mark.skipif(not _PACK4_DIR.is_dir(), reason=f"pack4_task2 数据集不存在: {_PACK4_DIR}")
class TestPack4CrossBaseline:
    """交叉基线：同一检测器对 pack4_task2 同色系照片的默认阈值检出。

    pack4 与 02 组同为 VM Gamma 洗白图（均触发增强），基线检出率 100% 说明
    02 组的满分检出不是数据集特性，而是洗白增强机制对 Gamma 影响的普适吸收。
    """

    @pytest.mark.parametrize(
        ("color", "waypoint", "filename"),
        _PACK4_BASELINE,
        ids=[f"{wp}-{c}" for c, wp, _ in _PACK4_BASELINE],
    )
    def test_pack4_photo_detected(self, color, waypoint, filename):
        path = _PACK4_DIR / "photos" / filename
        if not path.exists():
            pytest.skip(f"照片不存在: {path}")
        image = cv2.imread(str(path))
        assert image is not None

        _, boosted = boost_saturation_if_washed(image)
        detections = _detect_default(image, color, waypoint)

        assert boosted, f"{filename} 应触发洗白增强（与 02 组同为 Gamma 洗白图）"
        assert detections, f"{filename} 默认阈值应检出 {color}（{waypoint}）"
