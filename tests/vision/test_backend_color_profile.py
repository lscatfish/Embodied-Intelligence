"""OpenCVDetectBackend 颜色档案接线：按观察位编译 profile、热更新、detect_pixels 标记。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample  # noqa: E402


def _write_image(path, extra_fragment: bool = True) -> None:
    """灰底 + 蓝色块 60px（HSV≈107,180,128）+ 可选同色碎片 12px。"""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(107, 180, 128)]]), cv2.COLOR_HSV2BGR)[0, 0])
    cv2.rectangle(img, (290, 210), (350, 270), bgr, -1)
    if extra_fragment:
        cv2.rectangle(img, (94, 94), (106, 106), bgr, -1)
    cv2.imwrite(str(path), img)


def _blue_sample() -> ColorSample:
    return ColorSample(ranges=[{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=3600)


class TestBackendColorProfile:
    def test_detect_sync_uses_profile_for_waypoint(self, tmp_path):
        """有档案的观察位走 profile（面积窗口杀碎片）；无档案的观察位走默认规则。"""
        img_path = tmp_path / "00_test.jpeg"
        _write_image(img_path)
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        store.add_sample("wp1", "BLUE", _blue_sample())
        backend = OpenCVDetectBackend(image_dir=str(tmp_path), color_profiles=store)

        dets = backend._detect_sync(str(img_path), "BLUE", "wp1")
        assert len(dets) == 1  # 碎片被面积窗口杀掉
        assert abs(dets[0]["area"] - 3600) < 500

        dets_default = backend._detect_sync(str(img_path), "BLUE", "wp2")
        assert len(dets_default) == 2  # 默认规则下碎片（144px² ≥ 100）照样检出

    def test_detect_pixels_marks_profile_state(self, tmp_path):
        """detect_pixels 返回 (检测结果, "calibrated"|"default")。"""
        img_path = tmp_path / "00_test.jpeg"
        _write_image(img_path)
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        store.add_sample("wp1", "BLUE", _blue_sample())
        backend = OpenCVDetectBackend(image_dir=str(tmp_path), color_profiles=store)
        image = cv2.imread(str(img_path))

        _, state = backend.detect_pixels(image, "BLUE", "wp1")
        assert state == "calibrated"
        _, state2 = backend.detect_pixels(image, "BLUE", "wp2")
        assert state2 == "default"
        _, state3 = backend.detect_pixels(image, "BLUE", None)
        assert state3 == "default"

    def test_reload_refreshes_color_profile(self, tmp_path):
        """档案文件变更后 reload(waypoint) 使新档案生效（免重启）。"""
        img_path = tmp_path / "00_test.jpeg"
        _write_image(img_path)
        colors_dir = tmp_path / "colors"
        store = ColorProfileStore(base_dir=colors_dir)
        store.add_sample("wp1", "BLUE", _blue_sample())
        backend = OpenCVDetectBackend(image_dir=str(tmp_path), color_profiles=store, base_dir=tmp_path / "homography")
        assert len(backend._detect_sync(str(img_path), "BLUE", "wp1")) == 1

        # 直接改磁盘：删掉样本（模拟标定页删样本/重做标定）
        (colors_dir / "wp1.json").write_text('{"waypoint": "wp1", "colors": {}}', encoding="utf-8")
        backend.reload("wp1")
        assert len(backend._detect_sync(str(img_path), "BLUE", "wp1")) == 2  # 回退默认

    def test_remove_invalidates_color_profile_cache(self, tmp_path):
        """remove(waypoint)（观察位标定整体失效）同步丢弃颜色档案缓存。"""
        img_path = tmp_path / "00_test.jpeg"
        _write_image(img_path)
        colors_dir = tmp_path / "colors"
        store = ColorProfileStore(base_dir=colors_dir)
        store.add_sample("wp1", "BLUE", _blue_sample())
        backend = OpenCVDetectBackend(image_dir=str(tmp_path), color_profiles=store, base_dir=tmp_path / "homography")
        assert len(backend._detect_sync(str(img_path), "BLUE", "wp1")) == 1  # 档案已缓存

        # 磁盘档案被外部清空后 remove：缓存必须同步失效（不能继续用残留档案）
        (colors_dir / "wp1.json").write_text('{"waypoint": "wp1", "colors": {}}', encoding="utf-8")
        backend.remove("wp1")
        assert len(backend._detect_sync(str(img_path), "BLUE", "wp1")) == 2  # 回退默认


def _hsv_rect(img, cx, cy, size, hsv):
    bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[hsv]]), cv2.COLOR_HSV2BGR)[0, 0])
    cv2.rectangle(img, (cx - size // 2, cy - size // 2), (cx + size // 2, cy + size // 2), bgr, -1)


class TestFindCandidates:
    """标定页候选框：档案∪默认并集、中心距去重（档案优先）、碎片过滤。"""

    def _backend(self, tmp_path, store=None) -> OpenCVDetectBackend:
        return OpenCVDetectBackend(
            image_dir=str(tmp_path),
            color_profiles=store or ColorProfileStore(base_dir=tmp_path / "colors"),
            base_dir=tmp_path / "homography",
        )

    def test_union_covers_profile_only_color(self, tmp_path):
        """默认阈值漏检的色块，档案命中补进候选（如暗紫块）。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _hsv_rect(img, 200, 240, 60, (140, 120, 50))  # 暗紫：默认 PURPLE 的 S/V 阈值罩不住
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        store.add_sample(
            "wp", "PURPLE", ColorSample(ranges=[{"H": (130, 150), "S": (90, 150), "V": (20, 80)}], area=3600)
        )
        cands = self._backend(tmp_path, store).find_candidates(img, "wp")
        assert [(c["guessed_color"], round(c["center_u"])) for c in cands] == [("PURPLE", 200)]

    def test_dedupe_prefers_profile_color(self, tmp_path):
        """同一块被档案（黄）与默认（橙）同时检出 → 只留一个候选，猜测色取档案。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _hsv_rect(img, 320, 240, 60, (23, 190, 180))  # H=23：默认判 ORANGE
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        store.add_sample(
            "wp", "YELLOW", ColorSample(ranges=[{"H": (18, 28), "S": (160, 220), "V": (150, 210)}], area=3600)
        )
        cands = self._backend(tmp_path, store).find_candidates(img, "wp")
        assert len(cands) == 1
        assert cands[0]["guessed_color"] == "YELLOW"

    def test_fragment_filter_drops_tiny_and_env(self, tmp_path):
        """碎片（同色小角）与环境小色块（警示牌）被画面比例下限过滤，真块保留。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _hsv_rect(img, 320, 240, 60, (0, 220, 220))  # 红真块 3600px²
        _hsv_rect(img, 100, 100, 10, (0, 220, 220))  # 同色碎片 100px²
        _hsv_rect(img, 540, 100, 12, (15, 220, 220))  # 环境橙块 144px²（下限=307200×0.0005≈154）
        cands = self._backend(tmp_path).find_candidates(img, None)
        assert len(cands) == 1
        assert cands[0]["guessed_color"] == "RED"
        assert cands[0]["area"] == pytest.approx(3600, rel=0.15)

    def test_no_profile_defaults_only(self, tmp_path):
        """无档案（waypoint=None）：纯默认阈值 + 碎片过滤，不影响既有行为。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _hsv_rect(img, 320, 240, 60, (60, 200, 200))  # 绿
        cands = self._backend(tmp_path).find_candidates(img, None)
        assert [c["guessed_color"] for c in cands] == ["GREEN"]

    def test_uniform_area_drops_square_outlier(self, tmp_path):
        """同一平面综合色块以中位面积为基准，明显偏大的方形候选必须被剔除。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        blocks = [
            (80, (0, 220, 220)),
            (180, (15, 220, 220)),
            (280, (30, 220, 220)),
            (380, (60, 220, 220)),
            (480, (110, 220, 220)),
        ]
        for cx, hsv in blocks:
            _hsv_rect(img, cx, 300, 60, hsv)
        _hsv_rect(img, 520, 110, 110, (140, 220, 220))

        cands = self._backend(tmp_path).find_candidates(img, None)

        assert len(cands) == 5
        assert all(c["area"] == pytest.approx(60 * 60, rel=0.15) for c in cands)
