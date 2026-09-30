# SPDX-License-Identifier: Apache-2.0
"""OpenCVDetectBackend 颜色档案接线：按观察位编译 profile、热更新。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import build_backend  # noqa: E402
from color_testkit import EN_BLUE  # noqa: E402

from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample  # noqa: E402


def _write_image(path, extra_fragment: bool = True) -> None:
    """灰底 + 蓝色块 60px（HSV=112,180,128——2026-09-27 默认表重标后取实机蓝窗内）+ 可选同色碎片 12px。"""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(112, 180, 128)]]), cv2.COLOR_HSV2BGR)[0, 0])
    cv2.rectangle(img, (290, 210), (350, 270), bgr, -1)
    if extra_fragment:
        cv2.rectangle(img, (94, 94), (106, 106), bgr, -1)
    cv2.imwrite(str(path), img)


def _blue_sample() -> ColorSample:
    return ColorSample(ranges=[{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=3600)


class TestBackendColorProfile:
    def test_detect_uses_profile_for_waypoint(self, tmp_path):
        """有档案的观察位走 profile（面积窗口杀碎片）；无档案的观察位走默认规则。"""
        img_path = tmp_path / "00_test.jpeg"
        _write_image(img_path)
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        store.add_sample("wp1", EN_BLUE, _blue_sample())
        _model_store, backend, _archives = build_backend(tmp_path, image_dir=str(tmp_path), color_profiles=store)

        dets = backend.detect_sync(str(img_path), EN_BLUE, "wp1")
        assert len(dets) == 1  # 碎片被面积窗口杀掉
        assert abs(dets[0]["area"] - 3600) < 500

        dets_default = backend.detect_sync(str(img_path), EN_BLUE, "wp2")
        assert len(dets_default) == 2  # 默认规则下碎片（144px² ≥ 100）照样检出

    def test_reload_refreshes_color_profile(self, tmp_path):
        """档案文件变更后 ColorProfileStore.reload(waypoint) 使新档案生效（免重启）。"""
        img_path = tmp_path / "00_test.jpeg"
        _write_image(img_path)
        colors_dir = tmp_path / "colors"
        store = ColorProfileStore(base_dir=colors_dir)
        store.add_sample("wp1", EN_BLUE, _blue_sample())
        _model_store, backend, _archives = build_backend(tmp_path, image_dir=str(tmp_path), color_profiles=store)
        assert len(backend.detect_sync(str(img_path), EN_BLUE, "wp1")) == 1

        # 直接改磁盘：删掉样本（模拟标定页删样本/重做标定）
        (colors_dir / "wp1.json").write_text('{"waypoint": "wp1", "colors": {}}', encoding="utf-8")
        store.reload("wp1")
        assert len(backend.detect_sync(str(img_path), EN_BLUE, "wp1")) == 2  # 回退默认

    def test_remove_keeps_color_profile_cache(self, tmp_path):
        """remove()（模型整体失效）不影响颜色档案缓存（#590 定稿语义）。"""
        img_path = tmp_path / "00_test.jpeg"
        _write_image(img_path)
        colors_dir = tmp_path / "colors"
        store = ColorProfileStore(base_dir=colors_dir)
        store.add_sample("wp1", EN_BLUE, _blue_sample())
        _model_store, backend, _archives = build_backend(tmp_path, image_dir=str(tmp_path), color_profiles=store)
        assert len(backend.detect_sync(str(img_path), EN_BLUE, "wp1")) == 1  # 档案已缓存

        # remove 只使全局相机模型整体失效，颜色档案缓存必须保留（#590：颜色档案不受影响）
        backend.remove()
        assert len(backend.detect_sync(str(img_path), EN_BLUE, "wp1")) == 1  # 仍走档案，不回退默认


def _hsv_rect(img, cx, cy, size, hsv):
    bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[hsv]]), cv2.COLOR_HSV2BGR)[0, 0])
    cv2.rectangle(img, (cx - size // 2, cy - size // 2), (cx + size // 2, cy + size // 2), bgr, -1)


# 注：find_candidates 的候选行为锁（并集/去重/碎片过滤/均匀面积）在
# test_detection_service.py 单点锁定（backend.find_candidates 是对
# DetectionService 的透传，两文件同为合成 HSV 图真检测链，无接线增量）。
