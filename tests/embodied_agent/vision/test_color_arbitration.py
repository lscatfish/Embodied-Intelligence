# SPDX-License-Identifier: Apache-2.0
"""跨色同块仲裁（#1871）：用户断言制入库的检出端配套——同块多色认领按域距离赢者通吃。

L0 锁距离数学（hsv_domain_distance / arbitrate）：色相 0-179 环形、S/V 线性、
并列时有档案者胜。期望值来自 2026-09-19 真机实测（粉 (172,137,168)、红
(4,190,138)、青 (101,136,155)，证据备份 backup_20260920_1056_实测/）。L1 经
DetectionService.detect_multi 锁接线：同块跨色认领裁剪、分立块零行为。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.vision.opencv.color_arbitration import (  # noqa: E402
    arbitrate,
    claims_same_block,
    hsv_domain_distance,
)
from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService  # noqa: E402

# 2026-09-19 真机实测中位 HSV（backup_20260920_1056_实测/photos/00_20260919113641838227.jpeg）
_FIELD_PINK = (172, 137, 168)
_FIELD_RED = (4, 190, 138)
_FIELD_CYAN = (101, 136, 155)

# 由实测中位按采样边距（H±3 / S、V±20）推出的档案域形态
_PINK_DOMAINS = [{"H": (169, 175), "S": (117, 157), "V": (148, 188)}]
_RED_DOMAINS = [{"H": (1, 7), "S": (170, 210), "V": (118, 158)}]
_CYAN_DOMAINS = [{"H": (98, 104), "S": (126, 146), "V": (135, 175)}]
_BLUE_DOMAINS = [{"H": (100, 120), "S": (150, 220), "V": (120, 200)}]


class TestDomainDistance:
    def test_inside_range_zero(self):
        assert hsv_domain_distance((172, 140, 170), _PINK_DOMAINS) == 0.0

    def test_hue_wraps_across_zero(self):
        """H=172 距红域 H(1,7)：环形最近端 1（172→179→0→1 共 9 步），不取线性 165。"""
        assert hsv_domain_distance((172, 190, 138), _RED_DOMAINS) == pytest.approx(9 / 90)

    def test_sv_linear_gap_normalized(self):
        """V=188 距粉域上限 188：S 在域内、H 在域内 → 距离 0；V=198 超上限 10/255。"""
        assert hsv_domain_distance((172, 140, 198), _PINK_DOMAINS) == pytest.approx(10 / 255)


class TestSameBlockPredicate:
    """同块判据用轮廓交叠率：同一块的双色认领近重合；相邻分立块交叠趋近 0。"""

    @staticmethod
    def _det(x0, y0, side):
        return {"corners_px": [[x0, y0], [x0 + side, y0], [x0 + side, y0 + side], [x0, y0 + side]]}

    def test_near_identical_contours_are_same_block(self):
        assert claims_same_block(self._det(100, 100, 60), self._det(101, 101, 60))

    def test_adjacent_blocks_are_not_same_block(self):
        """相邻不同色块（多色表面检测合成场景）：中心距可很小，但交叠率低——
        不得合并仲裁，两个目标都要保留。"""
        assert not claims_same_block(self._det(100, 100, 60), self._det(125, 145, 60))

    def test_disjoint_blocks_are_not_same_block(self):
        assert not claims_same_block(self._det(100, 100, 60), self._det(300, 300, 60))


class TestArbitrateMeasuredPairs:
    def test_field_pink_goes_to_pink(self):
        winners = arbitrate(_FIELD_PINK, ["PINK", "RED"], {"PINK": _PINK_DOMAINS, "RED": _RED_DOMAINS})
        assert winners == "PINK"

    def test_field_red_goes_to_red(self):
        winners = arbitrate(_FIELD_RED, ["PINK", "RED"], {"PINK": _PINK_DOMAINS, "RED": _RED_DOMAINS})
        assert winners == "RED"

    def test_field_cyan_blue_pair(self):
        domains = {"CYAN": _CYAN_DOMAINS, "BLUE": _BLUE_DOMAINS}
        # 实测青块：青域内 0，蓝域 S 差 14/255 → 青
        assert arbitrate(_FIELD_CYAN, ["BLUE", "CYAN"], domains) == "CYAN"
        # 蓝块 (110,180,150)：蓝域内 0，青域 H 差 6/90 → 蓝
        assert arbitrate((110, 180, 150), ["BLUE", "CYAN"], domains) == "BLUE"

    def test_tie_prefers_profiled_then_alpha(self):
        """青绿重叠段双方域内距离同为 0：有档案者胜；都无档案按字母序稳定。"""
        domains = {
            "GREEN": [{"H": (41, 85), "S": (80, 255), "V": (60, 255)}],
            "CYAN": [{"H": (70, 110), "S": (140, 255), "V": (100, 255)}],
        }
        hsv = (78, 200, 230)
        assert arbitrate(hsv, ["CYAN", "GREEN"], domains) == "CYAN"  # 字母序
        assert arbitrate(hsv, ["CYAN", "GREEN"], domains, profiled={"GREEN"}) == "GREEN"


def _hsv_bgr(h, s, v):
    return tuple(int(x) for x in cv2.cvtColor(np.uint8([[(h, s, v)]]), cv2.COLOR_HSV2BGR)[0, 0])


def _fill_square(img, x0, y0, side, bgr):
    cv2.rectangle(img, (x0, y0), (x0 + side, y0 + side), bgr, -1)


class TestDetectMultiArbitration:
    """detect_multi 接线：空间重合的跨色认领裁输家，分立块零行为。"""

    def _pink_red_scene(self) -> np.ndarray:
        """灰底 + 粉块（实测粉 HSV）+ 红块（实测红 HSV），分立两处。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _fill_square(img, 100, 100, 60, _hsv_bgr(*_FIELD_PINK))
        _fill_square(img, 300, 300, 60, _hsv_bgr(*_FIELD_RED))
        return img

    def _service(self, tmp_path, *, with_pink_profile: bool) -> DetectionService:
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        if with_pink_profile:
            store.add_sample("wp1", "PINK", ColorSample(ranges=_PINK_DOMAINS, area=3600))
        return DetectionService(color_profiles=store)

    def test_field_pink_block_not_double_claimed(self, tmp_path):
        """现场形态：粉块落 RED 默认环绕段 (170,179)，PINK 有档案——仲裁后只归
        PINK（有档案者胜），RED 不再把粉块当红块（#1864 抓错块面）。"""
        service = self._service(tmp_path, with_pink_profile=True)
        result = service.detect_multi(self._pink_red_scene(), ["PINK", "RED"], "wp1")
        pink_dets = result["PINK"][0]
        red_dets = result["RED"][0]
        assert len(pink_dets) == 1
        assert 90 < pink_dets[0]["center_u"] < 170  # 粉块在左
        # RED 只剩右侧真红块：粉块上的 RED 认领被仲裁裁掉
        assert len(red_dets) == 1
        assert 290 < red_dets[0]["center_u"] < 370

    def test_adjacent_blocks_untouched_without_coincidence(self, tmp_path):
        """相邻分立块（红 + 黄，中心距小但轮廓交叠≈0）：两个目标都保留，仲裁零行为
        （多色表面检测的合成场景，test_surface_detection 同款语义）。"""
        service = self._service(tmp_path, with_pink_profile=False)
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _fill_square(img, 100, 100, 60, _hsv_bgr(0, 200, 150))  # 红
        _fill_square(img, 130, 150, 60, _hsv_bgr(28, 200, 200))  # 黄，与红块近邻
        result = service.detect_multi(img, ["RED", "YELLOW"], "wp1")
        assert len(result["RED"][0]) == 1
        assert len(result["YELLOW"][0]) == 1
