"""FULL 图回归：模拟颜色标定流程生成档案，验证真实赛场照片的检测精度。

基准（操作者现场确认）：
- 01/full/1_1.jpg：12 块——左侧物块 蓝/黄/绿/紫/橙/红，右侧托盘 蓝/黄/红/紫/绿/橙
- 01/full/1_4.jpg：1_1 基础上红色物块放到黄色托盘上（黄托盘被遮挡）
- 01/source/1_2.jpg：仅 6 个物块（6 色全）在画面最右，左半是地面复杂场景（验误检）

注意：1_1 中多个色块的"表观颜色"与直觉相反（紫块读作深藏青 H≈124、黄块读作 H≈23、
橙块读作 H≈9、红块暗到 V≈90）——这正是固定阈值失效、需要按观察位标定的证据。
基准坐标已通过裁剪图人工核对。

画框结果图导出到 data/test_artifacts/full_regression/ 供人工过目。
"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.vision.opencv.color_profile import (  # noqa: E402
    ColorProfileStore,
    ColorSample,
    merge_samples,
    sample_color_region,
)
from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DATA = _REPO_ROOT / "tools/vm_smoke_server/data/smoke_images/testing-data"
_ARTIFACTS = _REPO_ROOT / "data/test_artifacts/full_regression"

pytestmark = pytest.mark.skipif(not (_DATA / "01/full/1_1.jpg").exists(), reason="testing-data 测试图缺失")

# 1_1 基准：颜色 → [(物块中心), (托盘中心)]（像素，人工核对）
GT_1_1 = {
    "RED": [(688, 1511), (2670, 830)],
    "ORANGE": [(673, 1258), (2664, 1409)],
    "YELLOW": [(434, 1056), (1997, 846)],
    "GREEN": [(637, 632), (2004, 1420)],
    "BLUE": [(396, 769), (1337, 862)],
    "PURPLE": [(700, 900), (1359, 1429)],
}
# 1_4：红块压黄托盘的位置（多样本采样点）
RED_ON_TRAY_1_4 = (1984, 857)
# 容差：检出中心与基准中心的最大偏差（px）
_CENTER_TOL_PX = 40
# 用户实际的一次标定档案：样本面积约 4k，但另一批同观察位照片中的完整色块约 36k~66k。
_ONE_SAMPLE_PROFILE = {
    "GREEN": ((56, 67), (47, 148), (23, 73), 4521),
    "BLUE": ((104, 111), (128, 204), (75, 136), 4368),
    "PURPLE": ((119, 128), (74, 173), (13, 59), 3900),
    "YELLOW": ((18, 27), (64, 222), (91, 176), 5435),
    "ORANGE": ((5, 13), (82, 231), (82, 138), 4906),
    "RED": ((0, 8), (166, 240), (44, 89), 4250),
}


def _read(name: str):
    img = cv2.imread(str(_DATA / name))
    assert img is not None, f"无法读取 {name}"
    return img


@pytest.fixture(scope="module")
def calibrated_store(tmp_path_factory):
    """模拟标定页流程：1_1 手动框选采 12 块 + 1_4 红块压托盘追加采样（托盘区多样本）。"""
    store = ColorProfileStore(base_dir=tmp_path_factory.mktemp("colors"))
    img1 = _read("01/full/1_1.jpg")
    for color, positions in GT_1_1.items():
        for cx, cy in positions:
            store.add_sample("wp", color, sample_color_region(img1, rect=(cx - 110, cy - 110, 220, 220)))
    img4 = _read("01/full/1_4.jpg")
    cx, cy = RED_ON_TRAY_1_4
    store.add_sample("wp", "RED", sample_color_region(img4, rect=(cx - 110, cy - 110, 220, 220)))
    return store


def _detect_all(store, img) -> dict[str, list[dict]]:
    det = ColorDetector()
    return {color: det.detect(img, color, profile=store.profile_for("wp", color)) for color in GT_1_1}


def _assert_positions(dets: list[dict], expected: list[tuple[int, int]], color: str) -> None:
    """检出数量相等且每个基准点都有检出中心落在容差内。"""
    assert len(dets) == len(expected), f"{color}: 检出 {len(dets)} 个，期望 {len(expected)} 个: {dets}"
    for ex, ey in expected:
        assert any(
            abs(d["center_u"] - ex) <= _CENTER_TOL_PX and abs(d["center_v"] - ey) <= _CENTER_TOL_PX for d in dets
        ), f"{color}: 基准点 ({ex},{ey}) 无匹配检出: {[(round(d['center_u']), round(d['center_v'])) for d in dets]}"


def _export_annotated(name: str, img, results: dict[str, list[dict]]) -> None:
    """画框导出（人工过目用）：每色候选框 + 中心标签。"""
    out = img.copy()
    for color, dets in results.items():
        for d in dets:
            pts = [[int(x), int(y)] for x, y in d["corners_px"]]
            for i in range(4):
                cv2.line(out, pts[i], pts[(i + 1) % 4], (255, 255, 255), 3)
            cv2.putText(
                out,
                color,
                (int(d["center_u"]) - 40, int(d["center_v"])),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.2,
                (255, 255, 255),
                3,
            )
    _ARTIFACTS.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(_ARTIFACTS / name), out)


class TestFullImageRegression:
    def test_1_1_all_colors_exact(self, calibrated_store):
        """1_1：6 色各恰好检出 2 个（物块+托盘），位置全部命中，零碎片。"""
        results = _detect_all(calibrated_store, _read("01/full/1_1.jpg"))
        _export_annotated("1_1_annotated.jpg", _read("01/full/1_1.jpg"), results)
        for color, expected in GT_1_1.items():
            _assert_positions(results[color], expected, color)

    def test_1_4_block_on_tray(self, calibrated_store):
        """1_4：红=2（压托盘的红块 + 红托盘）；黄=1（黄托盘被红块遮挡，只剩黄物块）。"""
        results = _detect_all(calibrated_store, _read("01/full/1_4.jpg"))
        _export_annotated("1_4_annotated.jpg", _read("01/full/1_4.jpg"), results)
        _assert_positions(results["RED"], [(1984, 857), (2640, 831)], "RED")
        assert len(results["YELLOW"]) == 1
        assert abs(results["YELLOW"][0]["center_u"] - 380) <= _CENTER_TOL_PX

    def test_1_2_no_false_positive_in_complex_background(self, calibrated_store):
        """1_2：每色恰好 1 个，全部在右半幅——左半复杂地面场景零误检。"""
        img = _read("01/source/1_2.jpg")
        results = _detect_all(calibrated_store, img)
        _export_annotated("1_2_annotated.jpg", img, results)
        for color, dets in results.items():
            assert len(dets) == 1, f"{color}: 检出 {len(dets)} 个，期望 1 个"
            assert dets[0]["center_u"] > img.shape[1] * 0.65, f"{color}: 检出点不在右侧物块区"

    @pytest.mark.parametrize("name", ["01/source/1_2.jpg", "03/source/3_11.jpg"])
    def test_one_sample_profile_recovers_complete_source_blocks(self, name):
        """单次低分辨率档案跨批次使用时，6 色均恢复完整块，复杂背景保持零误检。"""
        img = _read(name)
        detector = ColorDetector()
        results = {}
        for color, (h_range, s_range, v_range, area) in _ONE_SAMPLE_PROFILE.items():
            sample = ColorSample(
                ranges=[{"H": h_range, "S": s_range, "V": v_range}],
                area=area,
            )
            results[color] = detector.detect(img, color, profile=merge_samples([sample]))

        _export_annotated(f"{Path(name).stem}_one_sample_annotated.jpg", img, results)
        for color, dets in results.items():
            assert len(dets) == 1, f"{name} {color}: 检出 {len(dets)} 个，期望 1 个"
            assert dets[0]["center_u"] > img.shape[1] * 0.65, f"{name} {color}: 检出点不在右侧物块区"
            sample_area = _ONE_SAMPLE_PROFILE[color][3]
            assert dets[0]["area"] > sample_area * 2.5, f"{name} {color}: 仍返回被旧面积窗截断的局部"
