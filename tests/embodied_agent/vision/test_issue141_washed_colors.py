# SPDX-License-Identifier: Apache-2.0
"""issue #141 回归：gamma 洗白现场图的双绿（物块 + 低饱和托盘）识别。

背景：VM 相机 gamma 矫正把暗色饱和度洗没（绿托盘 S=17、绿物块 S=61、紫托盘 S=53），
默认阈值（S≥80/100）大面积失效，且采样护栏曾把 S=17 的托盘样本强制拦截。
修复：护栏改警告放行 + 默认路径自适应 S 增强（lighting.py）+ 橙黄边界修正。

本测试锁死三件事：
1. 低饱和绿托盘样本可采可入库，与物块样本组成双匹配器档案后全图双命中、零误检；
2. 默认阈值路径在洗白图上经自适应增强后也能双命中（候选召回兜底）；
3. 自适应开关只作用于洗白图，正常光照图不触发（01/full 对照）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_GREEN, EN_YELLOW  # noqa: E402

from embodied_agent.vision.opencv.color_profile import ColorProfileStore, sample_color_region  # noqa: E402
from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402
from embodied_agent.vision.opencv.lighting import boost_saturation_if_washed  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ISSUE_IMG = _REPO_ROOT / "tests/embodied_agent/data/issue141/00_20260731122432932.jpg"

# skipif 登记（#686，数据集类）：守卫条件 = issue141 现场照片存在；依赖资源 =
# tests/embodied_agent/data/issue141（issue #141 洗白误检问题的现场复现物证，
# git 跟踪）。数据退役时本文件同批删除。
pytestmark = pytest.mark.skipif(not _ISSUE_IMG.exists(), reason="issue141 测试图缺失")

# 图上两个绿色目标（原图坐标）：左下绿色物块、上方中间暗绿托盘
_CUBE_CENTER = (874, 1459)
_TRAY_CENTER = (1612, 784)
# 采样矩形（与现场手动框选一致）：物块正面 / 托盘盘面
_CUBE_RECT = (740, 1340, 260, 240)
_TRAY_RECT = (1490, 660, 260, 260)
_TOL_PX = 40


def _has_hit(detections: list[dict], center: tuple[int, int]) -> bool:
    return any(
        abs(d.center_px[0] - center[0]) <= _TOL_PX and abs(d.center_px[1] - center[1]) <= _TOL_PX for d in detections
    )


@pytest.fixture
def issue_image():
    img = cv2.imread(str(_ISSUE_IMG))
    assert img is not None
    return img


class TestWashedColorCalibration:
    def test_tray_sample_is_low_saturation(self, issue_image):
        """锁定现场事实：绿托盘采样中位数 S=17（低于警告线 20），物块 S=61。"""
        tray = sample_color_region(issue_image, rect=_TRAY_RECT)
        cube = sample_color_region(issue_image, rect=_CUBE_RECT)
        assert tray.median_hsv[1] < 20
        assert cube.median_hsv[1] > 20

    def test_dual_green_profile_detection(self, issue_image, tmp_path):
        """低饱和托盘样本（S 下限=0）与物块样本建档后：全图双命中、零误检。

        S 下限放到 0 也不污染的机理：白纸被 V 上限挡住、黑回字纹与银面被 H 区间挡住，
        三通道联合约束下 S 通道失守是安全的（issue #141 实测结论）。
        """
        store = ColorProfileStore(base_dir=tmp_path)
        store.add_sample(SOURCE_AREA_OBS, EN_GREEN, sample_color_region(issue_image, rect=_TRAY_RECT))
        store.add_sample(SOURCE_AREA_OBS, EN_GREEN, sample_color_region(issue_image, rect=_CUBE_RECT))
        profile = store.profile_for(SOURCE_AREA_OBS, EN_GREEN)
        assert profile is not None

        detections = ColorDetector().detect(issue_image, EN_GREEN, profile=profile)
        assert _has_hit(detections, _CUBE_CENTER), "绿物块未命中"
        assert _has_hit(detections, _TRAY_CENTER), "绿托盘未命中"
        assert len(detections) == 2, f"出现误检: {[(d['center_u'], d['center_v']) for d in detections]}"


class TestWashedDefaultPathBoost:
    def test_default_thresholds_hit_both_greens(self, issue_image):
        """默认阈值路径（自适应 S 增强）：洗白图上双绿命中，候选召回不再漏托盘。"""
        detections = ColorDetector().detect(issue_image, EN_GREEN)
        assert _has_hit(detections, _CUBE_CENTER), "默认路径绿物块未命中"
        assert _has_hit(detections, _TRAY_CENTER), "默认路径绿托盘未命中（增强/闭运算未生效）"

    def test_yellow_not_absorbed_by_orange(self, issue_image):
        """橙黄边界修正：黄物块（实测 H=25）能被 YELLOW 检出（修复前被 ORANGE 吞掉）。"""
        yellow = ColorDetector().detect(issue_image, EN_YELLOW)
        assert any(abs(d.center_px[0] - 2442) <= 60 and abs(d.center_px[1] - 1444) <= 60 for d in yellow)

    def test_boost_only_on_washed_images(self, issue_image):
        """自适应开关：洗白图触发增强，高饱和图原样通过。"""
        _, boosted = boost_saturation_if_washed(issue_image)
        assert boosted is True
        # 合成高饱和对照：将洗白图饱和度翻倍，模拟正常光照图
        hsv = cv2.cvtColor(issue_image, cv2.COLOR_BGR2HSV).astype("float32")
        hsv[:, :, 1] = (hsv[:, :, 1] * 2.5).clip(0, 255)
        vivid = cv2.cvtColor(hsv.astype("uint8"), cv2.COLOR_HSV2BGR)
        _, boosted_vivid = boost_saturation_if_washed(vivid)
        assert boosted_vivid is False
