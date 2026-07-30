"""DetectionService 策略行为矩阵：仅档案 / 无档案回退默认 / 仅默认 / 并集去重。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy  # noqa: E402


def _make_image(extra_fragment: bool = True) -> np.ndarray:
    """灰底 + 蓝色块 60px（HSV≈107,180,128）+ 可选同色碎片 12px。"""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(107, 180, 128)]]), cv2.COLOR_HSV2BGR)[0, 0])
    cv2.rectangle(img, (290, 210), (350, 270), bgr, -1)
    if extra_fragment:
        cv2.rectangle(img, (94, 94), (106, 106), bgr, -1)
    return img


def _blue_sample() -> ColorSample:
    return ColorSample(ranges=[{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=3600)


def _service(tmp_path, *, with_profile: bool = True) -> DetectionService:
    store = ColorProfileStore(base_dir=tmp_path / "colors")
    if with_profile:
        store.add_sample("wp1", "BLUE", _blue_sample())
    return DetectionService(color_profiles=store)


class TestProfileThenDefault:
    def test_profile_used_when_present(self, tmp_path):
        """有档案：走 profile（面积窗口杀碎片），状态 calibrated。"""
        service = _service(tmp_path)
        dets, status = service.detect(_make_image(), "BLUE", "wp1")
        assert status == "calibrated"
        assert len(dets) == 1  # 碎片被面积窗口杀掉
        assert abs(dets[0]["area"] - 3600) < 500

    def test_default_fallback_when_no_profile(self, tmp_path):
        """无档案的观察位：回退默认阈值，状态 default。"""
        service = _service(tmp_path)
        dets, status = service.detect(_make_image(), "BLUE", "wp2")
        assert status == "default"
        assert len(dets) == 2  # 默认规则下碎片（144px² ≥ 100）照样检出

    def test_no_waypoint_means_default(self, tmp_path):
        service = _service(tmp_path)
        _, status = service.detect(_make_image(), "BLUE", None)
        assert status == "default"


class TestDefaultOnly:
    def test_ignores_existing_profile(self, tmp_path):
        """DEFAULT_ONLY：即使有档案也不用，状态 default。"""
        service = _service(tmp_path)
        dets, status = service.detect(_make_image(), "BLUE", "wp1", policy=SearchPolicy.DEFAULT_ONLY)
        assert status == "default"
        assert len(dets) == 2  # 碎片未被档案面积窗口过滤


class TestUnion:
    def test_dedupes_profile_and_default_hits(self, tmp_path):
        """并集：档案与默认阈值命中同一色块时去重为一条，状态 calibrated。"""
        service = _service(tmp_path)
        dets, status = service.detect(_make_image(), "BLUE", "wp1", policy=SearchPolicy.UNION)
        assert status == "calibrated"
        assert len(dets) == 2  # 色块两路命中去重为 1 + 默认路径的碎片 1
        areas = sorted(d["area"] for d in dets)
        assert abs(areas[1] - 3600) < 500

    def test_union_without_profile_is_default_only(self, tmp_path):
        """并集 + 无档案：只剩默认阈值一路，不产生重复检出。"""
        service = _service(tmp_path, with_profile=False)
        dets, status = service.detect(_make_image(), "BLUE", "wp1", policy=SearchPolicy.UNION)
        assert status == "default"
        assert len(dets) == 2


class TestFindCandidates:
    def test_candidates_carry_guess_and_geometry(self, tmp_path):
        """find_candidates：候选带猜测色与几何信息（服务公共接口冒烟）。"""
        service = _service(tmp_path, with_profile=False)
        candidates = service.find_candidates(_make_image(extra_fragment=False))
        assert len(candidates) == 1
        assert candidates[0]["guessed_color"] == "BLUE"
        assert abs(candidates[0]["area"] - 3600) < 500
