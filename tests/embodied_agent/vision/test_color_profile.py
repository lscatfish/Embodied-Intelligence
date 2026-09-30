# SPDX-License-Identifier: Apache-2.0
"""颜色档案与采样：sample_color_region 纯函数 + ColorProfileStore 持久化。"""

from __future__ import annotations

import json

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_BLUE, EN_GREEN, EN_RED  # noqa: E402

from embodied_agent.vision.opencv.color_profile import (  # noqa: E402
    ColorProfileStore,
    ColorSample,
    merge_samples,
    sample_color_region,
)


def make_block_image(
    color_bgr: tuple[int, int, int],
    center: tuple[int, int] = (320, 240),
    size_px: int = 80,
    img_size: tuple[int, int] = (640, 480),
    noise_seed: int | None = 42,
) -> np.ndarray:
    """灰底 + 纯色方块（可选加噪），返回 BGR 图。"""
    img = np.zeros((img_size[1], img_size[0], 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    cv2.rectangle(
        img,
        (center[0] - size_px // 2, center[1] - size_px // 2),
        (center[0] + size_px // 2, center[1] + size_px // 2),
        color_bgr,
        -1,
    )
    if noise_seed is not None:
        noise = np.random.default_rng(noise_seed).integers(-8, 8, img.shape, dtype=np.int16)
        img = np.clip(img.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    return img


def block_contour(center: tuple[int, int] = (320, 240), size_px: int = 80) -> np.ndarray:
    """方块四角轮廓（与 cv2.findContours 返回同型）。"""
    h = size_px // 2
    return np.array(
        [
            [[center[0] - h, center[1] - h]],
            [[center[0] + h, center[1] - h]],
            [[center[0] + h, center[1] + h]],
            [[center[0] - h, center[1] + h]],
        ],
        dtype=np.int32,
    )


def bgr_to_hsv(bgr: tuple[int, int, int]) -> tuple[int, int, int]:
    px = np.uint8([[bgr]])
    hsv = cv2.cvtColor(px, cv2.COLOR_BGR2HSV)[0, 0]
    return (int(hsv[0]), int(hsv[1]), int(hsv[2]))


class TestSampleColorRegion:
    def test_contour_range_contains_nominal_hsv(self):
        """采样范围应覆盖色块名义 HSV，且足够窄（不罩住背景灰）。"""
        bgr = (0, 130, 255)  # 橙
        nominal = bgr_to_hsv(bgr)
        img = make_block_image(bgr)
        sample = sample_color_region(img, contour=block_contour())
        assert len(sample.ranges) == 1
        r = sample.ranges[0]
        assert r["H"][0] <= nominal[0] <= r["H"][1]
        assert r["S"][0] <= nominal[1] <= r["S"][1]
        assert r["V"][0] <= nominal[2] <= r["V"][1]
        # 宽度受边距约束，不能把半个色相环都罩进去
        assert r["H"][1] - r["H"][0] <= 30

    def test_contour_area_recorded(self):
        sample = sample_color_region(make_block_image((0, 0, 220)), contour=block_contour(size_px=80))
        assert abs(sample.area - 80 * 80) < 80 * 80 * 0.1

    def test_red_hue_wrap_splits_two_ranges(self):
        """H 贴近 0 的红色，边距下界跨 0 → 拆双段。"""
        hsv_px = np.uint8([[[2, 255, 255]]])
        bgr = tuple(int(v) for v in cv2.cvtColor(hsv_px, cv2.COLOR_HSV2BGR)[0, 0])
        img = make_block_image(bgr, noise_seed=None)  # 无噪声，保证 H 稳定贴近 0
        sample = sample_color_region(img, contour=block_contour())
        assert len(sample.ranges) == 2
        lows = sorted(r["H"][0] for r in sample.ranges)
        highs = sorted(r["H"][1] for r in sample.ranges)
        assert lows[0] == 0  # 一段贴 0
        assert highs[-1] == 179  # 一段贴 179

    def test_mottled_red_wrap_never_full_circle(self):
        """麻点红（#1914 贴纸 v2：H 在 0 与 179 两侧双峰）采样不得拉满全色轮——
        线性百分位会产出 H[0,179] 红档案匹配一切（2026-09-24 P1 黄块当红块抓放实证），
        环形百分位必须给出跨零窄双段。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        # 双峰红块：左半 H≈2、右半 H≈177（各自 BGR 换算后拼贴，模拟麻点跨零分布）
        bgr_lo = tuple(int(v) for v in cv2.cvtColor(np.uint8([[[2, 230, 220]]]), cv2.COLOR_HSV2BGR)[0, 0])
        bgr_hi = tuple(int(v) for v in cv2.cvtColor(np.uint8([[[177, 230, 220]]]), cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(img, (280, 200), (319, 279), bgr_lo, -1)
        cv2.rectangle(img, (320, 200), (360, 279), bgr_hi, -1)
        sample = sample_color_region(img, contour=block_contour())
        for r in sample.ranges:
            assert r["H"][1] - r["H"][0] <= 30, f"跨零红被拉满全色轮: {sample.ranges}"
        hues = sorted((r["H"][0], r["H"][1]) for r in sample.ranges)
        assert hues[0][0] == 0 and hues[-1][1] == 179, f"跨零双段形态破坏: {hues}"

    def test_rect_input_trims_edges(self):
        """手动矩形略大于色块（含一圈灰背景）：剔边后采样仍以块色为主。"""
        bgr = (200, 90, 37)  # 蓝（HSV≈112——2026-09-27 默认表重标后取实机蓝窗内）
        nominal = bgr_to_hsv(bgr)
        img = make_block_image(bgr, noise_seed=None)
        # 矩形比块大 20px，四周混入 10px 灰背景
        rect = (320 - 50, 240 - 50, 100, 100)
        sample = sample_color_region(img, rect=rect)
        assert len(sample.ranges) == 1
        r = sample.ranges[0]
        assert r["H"][0] <= nominal[0] <= r["H"][1]
        # 背景灰 S≈0，若未剔边 S 下界会被拉到很低
        assert r["S"][0] > 50

    def test_requires_contour_or_rect(self):
        with pytest.raises(ValueError):
            sample_color_region(make_block_image((0, 0, 220)))

    def test_contour_specular_patch_not_poisoning_sample(self):
        """轮廓采样过中位数多数派过滤（ADR 0031）：块心镜面高光斑（低 S 高 V）
        不得把 S 下界拉崩——原轮廓路径不过滤，样本带毒后检测窗过宽认不出本色。"""
        bgr = (0, 130, 255)  # 橙
        nominal = bgr_to_hsv(bgr)
        img = make_block_image(bgr, noise_seed=None)
        cv2.rectangle(img, (320 - 14, 240 - 14), (320 + 14, 240 + 14), (255, 255, 255), -1)  # 中心高光斑
        sample = sample_color_region(img, contour=block_contour())
        r = sample.ranges[0]
        assert r["S"][0] > nominal[1] - 60, f"S 下界 {r['S'][0]} 被高光拉崩（名义 S={nominal[1]}）"
        assert r["S"][0] <= nominal[1] <= r["S"][1]
        assert r["H"][0] <= nominal[0] <= r["H"][1]


class TestMergeSamples:
    def _sample(self, h: int, area: float) -> ColorSample:
        return ColorSample(ranges=[{"H": (h, h + 4), "S": (100, 200), "V": (100, 200)}], area=area)

    def test_per_sample_matchers(self):
        """每样本独立匹配器：范围各自保留，面积窗口各自独立（远/近景混采不互相稀释）。"""
        profile = merge_samples([self._sample(100, 10000), self._sample(110, 20000)])
        assert profile is not None
        matchers = profile["matchers"]
        assert len(matchers) == 2
        assert matchers[0]["ranges"] == [{"H": (100, 104), "S": (100, 200), "V": (100, 200)}]
        assert matchers[0]["area"] == (pytest.approx(10000 * 0.4), pytest.approx(10000 * 2.5))
        assert matchers[1]["area"] == (pytest.approx(20000 * 0.4), pytest.approx(20000 * 2.5))

    def test_empty_returns_none(self):
        assert merge_samples([]) is None


class TestColorProfileStore:
    def test_roundtrip(self, tmp_path):
        store = ColorProfileStore(base_dir=tmp_path)
        sample = ColorSample(ranges=[{"H": (100, 110), "S": (120, 200), "V": (90, 160)}], area=50000)
        store.add_sample("source_area", EN_BLUE, sample)
        # 重新建实例验证落盘
        store2 = ColorProfileStore(base_dir=tmp_path)
        samples = store2.list_samples("source_area", EN_BLUE)
        assert len(samples) == 1
        assert samples[0].ranges[0]["H"] == (100, 110)
        assert samples[0].area == pytest.approx(50000)

    def test_profile_for_compiles(self, tmp_path):
        store = ColorProfileStore(base_dir=tmp_path)
        s1 = ColorSample(ranges=[{"H": (0, 5), "S": (150, 255), "V": (80, 200)}], area=30000)
        s2 = ColorSample(ranges=[{"H": (170, 179), "S": (150, 255), "V": (80, 200)}], area=40000)
        store.add_sample("tray_area", EN_RED, s1)
        store.add_sample("tray_area", EN_RED, s2)
        profile = store.profile_for("tray_area", EN_RED)
        assert profile is not None
        assert len(profile["matchers"]) == 2  # 每样本一个匹配器
        areas = sorted(m["area"][0] for m in profile["matchers"])
        assert areas[0] == pytest.approx(30000 * 0.4)
        assert areas[1] == pytest.approx(40000 * 0.4)

    def test_missing_file_returns_empty(self, tmp_path):
        store = ColorProfileStore(base_dir=tmp_path)
        assert store.list_samples("nowhere", EN_RED) == []
        assert store.profile_for("nowhere", EN_RED) is None
        assert not store.has_profile("nowhere")

    def test_corrupt_file_returns_empty(self, tmp_path):
        (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
        store = ColorProfileStore(base_dir=tmp_path)
        assert store.list_samples("bad", EN_RED) == []

    def test_delete_sample(self, tmp_path):
        store = ColorProfileStore(base_dir=tmp_path)
        s = ColorSample(ranges=[{"H": (40, 50), "S": (100, 200), "V": (100, 200)}], area=10000)
        store.add_sample("wp", EN_GREEN, s)
        store.add_sample("wp", EN_GREEN, s)
        assert store.delete_sample("wp", EN_GREEN, 0) is True
        assert len(store.list_samples("wp", EN_GREEN)) == 1
        assert store.delete_sample("wp", EN_GREEN, 5) is False

    def test_colors_are_uppercased(self, tmp_path):
        store = ColorProfileStore(base_dir=tmp_path)
        # 刻意保留 "red"/"RED" 字面量（#611 偏离 1，主代理裁决保留）：本测试验证
        # ColorProfileStore 的大写归一化（存储键 = 输入 .upper() 的结果），输出由
        # Python upper() 决定而非 ZH_TO_EN；符号化会与生产映射造假耦合（英文名改名后
        # 本测试应保持绿，符号化反而误红）。
        store.add_sample("wp", "red", ColorSample(ranges=[{"H": (0, 5), "S": (1, 2), "V": (3, 4)}], area=1))
        raw = json.loads((tmp_path / "wp.json").read_text(encoding="utf-8"))
        assert "RED" in raw["colors"]
