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
