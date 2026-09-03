# SPDX-License-Identifier: Apache-2.0
"""detect_all 等价性验证（issue #357 子步 1）：同图同参下 detect_all 必须与逐色
detect 逐位等价——对图池真照片逐色深比较两路径结果，diff 必须为空
（数量与 ColorCandidate 全字段：center_px、angle_deg、area_px、corners_px、
quality 精确相等）。

覆盖两条预处理路径：
- 档案路径：pack4_task2 真机照片 + 配套颜色档案（与 pool 回归同数据）；
- 默认阈值/洗白增强路径：02 组 gamma 洗白真机照片 + profile=None（触发
  boost_saturation_if_washed），并混入部分有档案颜色验证 detect_all 内部
  两种预处理形态共存时仍逐位等价。
"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import COLORS_EN, EN_BLUE, EN_GREEN, EN_RED  # noqa: E402

from embodied_agent.vision.models import ColorCandidate  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PACK4 = _REPO_ROOT / "tests/embodied_agent/data/pack4_task2"
_PHOTOS_DIR = _PACK4 / "photos"
_PROFILE_DIR = _PACK4 / "calibration/colors"
_WASHED_DIR = _REPO_ROOT / "tools/vm_smoke_server/data/smoke_images/testing-data/02" / SOURCE_AREA_OBS

# skipif 登记（#686，数据集类）：守卫条件 = pack4 照片 + 颜色档案存在；
# 依赖资源 = tests/embodied_agent/data/pack4_task2（photos + calibration/colors，
# git 跟踪；#573 定案：回放套件已退役、照片资产保留供视觉检测回归）。
# 数据集退役时本文件同批删除。
pytestmark = pytest.mark.skipif(
    not (_PHOTOS_DIR / "00_20260801114021094.jpg").exists() or not (_PROFILE_DIR / f"{TARGET_AREA_OBS}.json").exists(),
    reason="pack4 测试数据缺失",
)

_COLORS = list(COLORS_EN)

# 抽样 3 张：首张（全色单检）、中段（ORANGE 双检 + GREEN 遮挡）、尾段（BLUE 遮挡）
_SAMPLE_PHOTOS = [
    "00_20260801114021094.jpg",
    "00_20260801114116143.jpg",
    "00_20260801114259818.jpg",
]


def _diff_results(color: str, expected: list[ColorCandidate], actual: list[ColorCandidate]) -> list[str]:
    """深比较单条颜色的两路径检出，返回人类可读 diff 列表（空 = 逐位等价）。"""
    diffs: list[str] = []
    if len(expected) != len(actual):
        diffs.append(f"{color}: 检出数 {len(actual)} != {len(expected)}")
        return diffs
    for i, (det_ref, det_all) in enumerate(zip(expected, actual, strict=True)):
        pairs = (
            ("color", det_ref.color, det_all.color),
            ("center_px", det_ref.center_px, det_all.center_px),
            ("angle_deg", det_ref.angle_deg, det_all.angle_deg),
            ("area_px", det_ref.area_px, det_all.area_px),
            ("corners_px", det_ref.corners_px, det_all.corners_px),
            ("quality", det_ref.quality, det_all.quality),
        )
        for field, ref, got in pairs:
            if ref != got:
                diffs.append(f"{color}[{i}].{field}: {got!r} != {ref!r}")
    return diffs


@pytest.mark.parametrize("name", _SAMPLE_PHOTOS)
def test_detect_all_matches_detect_with_profiles(name):
    """档案路径：每色 detect(img, color, profile) 与 detect_all 结果逐位等价。"""
    img = cv2.imread(str(_PHOTOS_DIR / name))
    assert img is not None
    store = ColorProfileStore(base_dir=_PROFILE_DIR)
    profiles = {c: store.profile_for(TARGET_AREA_OBS, c) for c in _COLORS}
    det = ColorDetector()
    via_all = det.detect_all(img, _COLORS, profiles)
    diffs: list[str] = []
    for color in _COLORS:
        via_single = det.detect(img, color, profile=profiles[color])
        diffs.extend(_diff_results(color, via_single, via_all[color]))
    assert diffs == [], f"{name} detect_all 与逐色 detect 结果不一致：\n" + "\n".join(diffs)


# skipif 登记（#686，数据集类）：守卫条件 = 02 组源区洗白照片目录存在；
# 依赖资源 = tools/vm_smoke_server/data/smoke_images/testing-data/02（git 跟踪，
# jpg 走 LFS）。数据集退役时本用例同批删除。
@pytest.mark.skipif(not _WASHED_DIR.exists(), reason="02 组洗白测试数据缺失")
def test_detect_all_matches_detect_default_thresholds_washed():
    """默认阈值路径（洗白增强触发）：profile=None 时 detect_all 与逐色 detect 逐位等价。"""
    img = cv2.imread(str(_WASHED_DIR / "point_1_px1401x1575.jpg"))
    assert img is not None
    det = ColorDetector()
    via_all = det.detect_all(img, _COLORS)
    diffs: list[str] = []
    for color in _COLORS:
        via_single = det.detect(img, color)
        diffs.extend(_diff_results(color, via_single, via_all[color]))
    assert diffs == [], "洗白图默认阈值路径 detect_all 与逐色 detect 结果不一致：\n" + "\n".join(diffs)


def test_detect_all_matches_detect_mixed_profiles():
    """混合形态：部分颜色有档案、部分走默认阈值，一次 detect_all 覆盖两种预处理形态。"""
    name = _SAMPLE_PHOTOS[0]
    img = cv2.imread(str(_PHOTOS_DIR / name))
    assert img is not None
    store = ColorProfileStore(base_dir=_PROFILE_DIR)
    profiles = {c: store.profile_for(TARGET_AREA_OBS, c) for c in (EN_RED, EN_GREEN, EN_BLUE)}
    colors = list(COLORS_EN)
    det = ColorDetector()
    via_all = det.detect_all(img, colors, profiles)
    diffs: list[str] = []
    for color in colors:
        via_single = det.detect(img, color, profile=profiles.get(color))
        diffs.extend(_diff_results(color, via_single, via_all[color]))
    assert diffs == [], "混合档案形态 detect_all 与逐色 detect 结果不一致：\n" + "\n".join(diffs)
