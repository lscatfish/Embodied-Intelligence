# SPDX-License-Identifier: Apache-2.0
"""全图回归：模拟颜色标定流程生成档案，验证 pack4 真机照片的检测精度。

数据源：tests/embodied_agent/data/pack4_task2/（PR #185 建立的权威基准集）。
基准照片：
- source_area_obs 首张（00_20260801113935517.jpg）：6 色物块全在画面中
- target_area_obs 首张（00_20260801114021094.jpg）：6 色托盘全在画面中

基准坐标由当前检测器跑出后人工核对（2026-08-02），容差 40px。
画框结果图导出到 data/test_artifacts/full_regression/ 供人工过目。
"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_BLUE, EN_GREEN, EN_ORANGE, EN_PURPLE, EN_RED, EN_YELLOW  # noqa: E402

from embodied_agent.vision.opencv.color_profile import (  # noqa: E402
    ColorProfileStore,
    sample_color_region,
)
from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PACK4 = _REPO_ROOT / "tests/embodied_agent/data/pack4_task2"
_PHOTOS = _PACK4 / "photos"
_ARTIFACTS = _REPO_ROOT / "data/test_artifacts/full_regression"

_SOURCE_IMG = _PHOTOS / "00_20260801113935517.jpg"
_TARGET_IMG = _PHOTOS / "00_20260801114021094.jpg"

# skipif 登记（#686，数据集类）：守卫条件 = pack4 首张照片存在；依赖资源 =
# tests/embodied_agent/data/pack4_task2/photos（git 跟踪；#573 定案：回放套件
# 已退役、照片资产保留供视觉检测回归）。数据集退役时本文件同批删除。
pytestmark = pytest.mark.skipif(not _SOURCE_IMG.exists(), reason="pack4 测试数据缺失")

# 基准：颜色 → 物块中心（像素，source_area_obs 首张）
GT_SOURCE = {
    EN_RED: (1166, 1659),
    EN_ORANGE: (777, 1294),
    EN_YELLOW: (1359, 1213),
    EN_GREEN: (1573, 796),
    EN_BLUE: (1866, 1143),
    EN_PURPLE: (1004, 874),
}
# 基准：颜色 → 托盘中心（像素，target_area_obs 首张）
GT_TARGET = {
    EN_RED: (2115, 728),
    EN_ORANGE: (2129, 1422),
    EN_YELLOW: (1317, 757),
    EN_GREEN: (1349, 1442),
    EN_BLUE: (545, 787),
    EN_PURPLE: (594, 1459),
}
_CENTER_TOL_PX = 40
_SAMPLE_HALF = 110


def _read(path: Path):
    img = cv2.imread(str(path))
    assert img is not None, f"无法读取 {path}"
    return img


def _export_annotated(name: str, img, results: dict[str, list[dict]]) -> None:
    out = img.copy()
    for color, dets in results.items():
        for d in dets:
            pts = [[int(x), int(y)] for x, y in d.corners_px]
            for i in range(4):
                cv2.line(out, pts[i], pts[(i + 1) % 4], (255, 255, 255), 3)
            cv2.putText(
                out,
                color,
                (int(d.center_px[0]) - 40, int(d.center_px[1])),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.2,
                (255, 255, 255),
                3,
            )
    _ARTIFACTS.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(_ARTIFACTS / name), out)


@pytest.fixture(scope="module")
def source_store(tmp_path_factory):
    """模拟标定：在 source 照片上按基准坐标框选 6 色样本建档。"""
    store = ColorProfileStore(base_dir=tmp_path_factory.mktemp("colors_src"))
    img = _read(_SOURCE_IMG)
    for color, (cx, cy) in GT_SOURCE.items():
        store.add_sample(
            SOURCE_AREA_OBS,
            color,
            sample_color_region(img, rect=(cx - _SAMPLE_HALF, cy - _SAMPLE_HALF, _SAMPLE_HALF * 2, _SAMPLE_HALF * 2)),
        )
    return store


@pytest.fixture(scope="module")
def target_store(tmp_path_factory):
    """模拟标定：在 target 照片上按基准坐标框选 6 色样本建档。"""
    store = ColorProfileStore(base_dir=tmp_path_factory.mktemp("colors_tgt"))
    img = _read(_TARGET_IMG)
    for color, (cx, cy) in GT_TARGET.items():
        store.add_sample(
            TARGET_AREA_OBS,
            color,
            sample_color_region(img, rect=(cx - _SAMPLE_HALF, cy - _SAMPLE_HALF, _SAMPLE_HALF * 2, _SAMPLE_HALF * 2)),
        )
    return store


class TestSourceAreaRegression:
    def test_all_six_blocks_detected(self, source_store):
        """source 照片 6 色物块全命中，中心偏差 ≤ 容差。"""
        img = _read(_SOURCE_IMG)
        det = ColorDetector()
        results = {}
        for color, (gt_u, gt_v) in GT_SOURCE.items():
            profile = source_store.profile_for(SOURCE_AREA_OBS, color)
            dets = det.detect(img, color, profile=profile)
            results[color] = dets
            assert len(dets) >= 1, f"{color}: 未检出"
            nearest = min(dets, key=lambda d: abs(d.center_px[0] - gt_u) + abs(d.center_px[1] - gt_v))
            dist = ((nearest.center_px[0] - gt_u) ** 2 + (nearest.center_px[1] - gt_v) ** 2) ** 0.5
            assert dist <= _CENTER_TOL_PX, f"{color}: 偏差 {dist:.1f}px > {_CENTER_TOL_PX}px"
        _export_annotated("source_annotated.jpg", img, results)

    def test_no_false_positives(self, source_store):
        """source 照片每色最多 1 个检出（无误检）。"""
        img = _read(_SOURCE_IMG)
        det = ColorDetector()
        for color in GT_SOURCE:
            profile = source_store.profile_for(SOURCE_AREA_OBS, color)
            dets = det.detect(img, color, profile=profile)
            assert len(dets) <= 1, f"{color}: 误检 {len(dets)} 个"


class TestTargetAreaRegression:
    def test_all_six_trays_detected(self, target_store):
        """target 照片 6 色托盘全命中，中心偏差 ≤ 容差。"""
        img = _read(_TARGET_IMG)
        det = ColorDetector()
        results = {}
        for color, (gt_u, gt_v) in GT_TARGET.items():
            profile = target_store.profile_for(TARGET_AREA_OBS, color)
            dets = det.detect(img, color, profile=profile)
            results[color] = dets
            assert len(dets) >= 1, f"{color}: 未检出"
            nearest = min(dets, key=lambda d: abs(d.center_px[0] - gt_u) + abs(d.center_px[1] - gt_v))
            dist = ((nearest.center_px[0] - gt_u) ** 2 + (nearest.center_px[1] - gt_v) ** 2) ** 0.5
            assert dist <= _CENTER_TOL_PX, f"{color}: 偏差 {dist:.1f}px > {_CENTER_TOL_PX}px"
        _export_annotated("target_annotated.jpg", img, results)

    def test_no_false_positives(self, target_store):
        """target 照片每色最多 1 个检出（无误检）。"""
        img = _read(_TARGET_IMG)
        det = ColorDetector()
        for color in GT_TARGET:
            profile = target_store.profile_for(TARGET_AREA_OBS, color)
            dets = det.detect(img, color, profile=profile)
            assert len(dets) <= 1, f"{color}: 误检 {len(dets)} 个"
