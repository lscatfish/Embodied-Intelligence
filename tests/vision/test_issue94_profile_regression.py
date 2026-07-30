"""issue #94 真机回归：颜色档案路径 vs 默认阈值路径（冻结快照）。

数据：tools/vm_smoke_server/data/smoke_images/testing-data/issue94/
- colors/：2026-07-30 真机颜色档案快照（自 data/calibration/colors 复制冻结，
  不随重标定漂移）
- images/：同日 56 张真机图中按案例类型挑选的 8 张（本地数据，不入 git；
  缺失时整文件 skip，与 test_full_image_regression 同惯例）

冻结清单由该快照离线生成（新旧路径全组合对比），分三类：
- MUST_DETECT：默认阈值漏检、档案路径检出——issue #94"颜色识别能认出、
  九点标定认不出"的真机场景，防修复回退的核心断言；
- MUST_REJECT：默认阈值的超大误检（面积超档案窗口上限 4~8 倍的桌面/连片），
  档案路径必须拦截；
- CONSISTENT：双路径一致检出，中心距容差 30px（快照实测最大 6.3px）。

只跑清单涉及的组合，空场景图单测全组合。清单需再生成时按上述对比逻辑重跑即可。
"""

from __future__ import annotations

from math import hypot
from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SNAP = _REPO_ROOT / "tools/vm_smoke_server/data/smoke_images/testing-data/issue94"

pytestmark = pytest.mark.skipif(not (_SNAP / "colors" / "source_area_obs.json").exists(), reason="issue94 快照数据缺失")

_WAYPOINTS = ("source_area_obs", "target_area_obs")
_COLORS = ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE")

# 默认阈值漏检、档案路径必须检出：(图像, [(观察位, 颜色), ...])
MUST_DETECT = {
    "00_20260730100333150.jpg": [("target_area_obs", "GREEN")],
    "00_20260730104556695.jpg": [
        ("source_area_obs", "ORANGE"),
        ("source_area_obs", "YELLOW"),
        ("source_area_obs", "GREEN"),
        ("source_area_obs", "PURPLE"),
        ("target_area_obs", "RED"),
        ("target_area_obs", "ORANGE"),
        ("target_area_obs", "YELLOW"),
        ("target_area_obs", "PURPLE"),
    ],
    "00_20260730110127659.jpg": [
        ("source_area_obs", "GREEN"),
        ("source_area_obs", "PURPLE"),
        ("target_area_obs", "PURPLE"),
    ],
    "00_20260730110647642.jpg": [
        ("source_area_obs", "GREEN"),
        ("source_area_obs", "PURPLE"),
        ("target_area_obs", "RED"),
        ("target_area_obs", "PURPLE"),
    ],
    "00_20260730110708822.jpg": [
        ("source_area_obs", "ORANGE"),
        ("source_area_obs", "GREEN"),
        ("source_area_obs", "PURPLE"),
        ("target_area_obs", "ORANGE"),
        ("target_area_obs", "GREEN"),
        ("target_area_obs", "PURPLE"),
    ],
    "00_20260730110758673.jpg": [
        ("source_area_obs", "ORANGE"),
        ("source_area_obs", "YELLOW"),
        ("source_area_obs", "GREEN"),
        ("source_area_obs", "PURPLE"),
        ("target_area_obs", "ORANGE"),
        ("target_area_obs", "YELLOW"),
        ("target_area_obs", "GREEN"),
        ("target_area_obs", "PURPLE"),
    ],
    "00_20260730111525163.jpg": [
        ("target_area_obs", "YELLOW"),
        ("target_area_obs", "GREEN"),
        ("target_area_obs", "PURPLE"),
    ],
}

# 默认阈值的超大误检，档案路径必须拦截
MUST_REJECT = {
    "00_20260730100333150.jpg": [("source_area_obs", "ORANGE"), ("source_area_obs", "YELLOW")],
    "00_20260730104556695.jpg": [("target_area_obs", "BLUE")],
    "00_20260730110127659.jpg": [("target_area_obs", "BLUE")],
    "00_20260730110647642.jpg": [("target_area_obs", "BLUE")],
    "00_20260730110708822.jpg": [("target_area_obs", "BLUE")],
    "00_20260730110758673.jpg": [("source_area_obs", "RED")],
    "00_20260730111525163.jpg": [
        ("source_area_obs", "RED"),
        ("source_area_obs", "ORANGE"),
        ("source_area_obs", "BLUE"),
    ],
}

# 双路径一致检出（中心距容差 30px，快照实测最大 6.3px）
CONSISTENT = {
    "00_20260730100333150.jpg": [
        ("source_area_obs", "RED"),
        ("target_area_obs", "RED"),
        ("target_area_obs", "ORANGE"),
        ("target_area_obs", "YELLOW"),
    ],
    "00_20260730104556695.jpg": [("source_area_obs", "BLUE")],
    "00_20260730110127659.jpg": [
        ("source_area_obs", "RED"),
        ("source_area_obs", "ORANGE"),
        ("source_area_obs", "YELLOW"),
        ("source_area_obs", "BLUE"),
        ("target_area_obs", "RED"),
        ("target_area_obs", "ORANGE"),
        ("target_area_obs", "YELLOW"),
    ],
    "00_20260730110647642.jpg": [
        ("source_area_obs", "ORANGE"),
        ("source_area_obs", "YELLOW"),
        ("source_area_obs", "BLUE"),
        ("target_area_obs", "ORANGE"),
        ("target_area_obs", "YELLOW"),
    ],
    "00_20260730110708822.jpg": [
        ("source_area_obs", "RED"),
        ("source_area_obs", "YELLOW"),
        ("source_area_obs", "BLUE"),
        ("target_area_obs", "RED"),
        ("target_area_obs", "YELLOW"),
    ],
    "00_20260730110758673.jpg": [("target_area_obs", "RED")],
    "00_20260730111525163.jpg": [
        ("target_area_obs", "RED"),
        ("target_area_obs", "ORANGE"),
        ("target_area_obs", "BLUE"),
    ],
}

# 空场景：任何观察位/颜色组合、新旧路径都不得检出
EMPTY_IMAGE = "00_202607300933571005.jpeg"


@pytest.fixture(scope="module")
def service() -> DetectionService:
    return DetectionService(color_profiles=ColorProfileStore(base_dir=_SNAP / "colors"))


@pytest.fixture(scope="module")
def images() -> dict:
    return {p.name: cv2.imread(str(p)) for p in sorted((_SNAP / "images").glob("00_*.*"))}


class TestProfilePathOnRealImages:
    @pytest.mark.parametrize("img", sorted(MUST_DETECT), ids=lambda n: n[9:17])
    def test_must_detect(self, service, images, img):
        """防 #94 回退核心断言：默认阈值漏检的真机场景，档案路径必须检出。"""
        for wp, color in MUST_DETECT[img]:
            dets, status = service.detect(images[img], color, wp, policy=SearchPolicy.PROFILE_THEN_DEFAULT)
            assert dets, f"{img} [{wp}/{color}] 档案路径应检出（默认阈值漏检场景）"
            assert status == "calibrated"

    @pytest.mark.parametrize("img", sorted(MUST_REJECT), ids=lambda n: n[9:17])
    def test_must_reject(self, service, images, img):
        """默认阈值的超大误检，档案路径必须拦截。"""
        for wp, color in MUST_REJECT[img]:
            dets, _ = service.detect(images[img], color, wp, policy=SearchPolicy.PROFILE_THEN_DEFAULT)
            assert not dets, f"{img} [{wp}/{color}] 档案路径必须拦截默认阈值误检"

    @pytest.mark.parametrize("img", sorted(CONSISTENT), ids=lambda n: n[9:17])
    def test_consistent(self, service, images, img):
        """双路径都检出时，结论必须一致（中心距 <30px）。"""
        for wp, color in CONSISTENT[img]:
            d_old = service.detect(images[img], color, wp, policy=SearchPolicy.DEFAULT_ONLY)[0]
            d_new = service.detect(images[img], color, wp, policy=SearchPolicy.PROFILE_THEN_DEFAULT)[0]
            assert d_old and d_new, f"{img} [{wp}/{color}] 双路径都应检出"
            dist = hypot(
                d_old[0]["center_u"] - d_new[0]["center_u"],
                d_old[0]["center_v"] - d_new[0]["center_v"],
            )
            assert dist < 30, f"{img} [{wp}/{color}] 双路径中心距 {dist:.1f}px 超容差"

    def test_empty_scene(self, service, images):
        """空场景：任何组合、新旧路径都不得检出。"""
        for wp in _WAYPOINTS:
            for color in _COLORS:
                d_new = service.detect(images[EMPTY_IMAGE], color, wp, policy=SearchPolicy.PROFILE_THEN_DEFAULT)[0]
                d_old = service.detect(images[EMPTY_IMAGE], color, wp, policy=SearchPolicy.DEFAULT_ONLY)[0]
                assert not d_new and not d_old, f"空场景 [{wp}/{color}] 不应有检出"
