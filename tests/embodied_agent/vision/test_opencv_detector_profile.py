# SPDX-License-Identifier: Apache-2.0
"""检测器 profile 模式：标定档案（HSV 范围并集 + 面积窗口）驱动检测；缺省行为不变。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_BLUE, EN_GREEN, EN_ORANGE, EN_PURPLE, EN_RED  # noqa: E402

from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402


def hsv_block_image(
    hsv: tuple[int, int, int],
    center: tuple[int, int] = (320, 240),
    size_px: int = 60,
    img_size: tuple[int, int] = (640, 480),
    extra_blocks: list[tuple[tuple[int, int, int], tuple[int, int], int]] | None = None,
) -> np.ndarray:
    """灰底 + 指定 HSV 方块；extra_blocks: [(hsv, center, size_px), ...] 追加干扰块。"""
    img = np.zeros((img_size[1], img_size[0], 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    blocks = [(hsv, center, size_px)] + (extra_blocks or [])
    for hsv_i, (cx, cy), size in blocks:
        px = np.uint8([[hsv_i]])
        bgr = tuple(int(v) for v in cv2.cvtColor(px, cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(img, (cx - size // 2, cy - size // 2), (cx + size // 2, cy + size // 2), bgr, -1)
    return img


def profile(ranges: list[dict], area: tuple[float, float]) -> dict:
    """单匹配器颜色档案（ColorProfileStore 编译产物形态）。"""
    return {"matchers": [{"ranges": ranges, "area": area}]}


class TestProfileMode:
    def test_in_range_detected(self):
        """标定范围内的色块正常检出。"""
        img = hsv_block_image((23, 190, 180))  # 橙
        det = ColorDetector()
        p = profile([{"H": (18, 28), "S": (160, 220), "V": (150, 210)}], area=(1000, 12000))
        results = det.detect(img, EN_ORANGE, profile=p)
        assert len(results) == 1
        assert abs(results[0]["center_u"] - 320) < 3

    def test_hue_outside_profile_filtered(self):
        """默认阈值能罩住但档案范围外的色块被过滤（色相漂移防护）。"""
        # H=4 的"紫块漂移成近红"案例：默认 RED 阈值会检出，档案（紫 150-165）不应检出
        img = hsv_block_image((4, 210, 120))
        det = ColorDetector()
        assert len(det.detect(img, EN_RED)) == 1  # 默认模式确实会误检
        p = profile([{"H": (150, 165), "S": (80, 255), "V": (40, 255)}], area=(1000, 12000))
        assert det.detect(img, EN_PURPLE, profile=p) == []

    def test_area_window_kills_fragments(self):
        """面积窗口：小碎片与超大区域都被滤掉，只留真块。"""
        img = hsv_block_image(
            (107, 180, 128),  # 蓝真块 60px
            extra_blocks=[
                ((107, 180, 128), (100, 100), 12),  # 同色碎片
                ((107, 180, 128), (540, 400), 200),  # 同色超大
            ],
        )
        det = ColorDetector()
        p = profile([{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=(1080, 10800))
        results = det.detect(img, EN_BLUE, profile=p)
        assert len(results) == 1
        assert abs(results[0]["area"] - 60 * 60) < 60 * 60 * 0.15

    def test_red_dual_ranges(self):
        """档案双段（红色跨界）两段都生效。"""
        img = hsv_block_image(
            (2, 220, 200),
            center=(200, 240),
            extra_blocks=[((177, 220, 200), (460, 240), 60)],
        )
        det = ColorDetector()
        p = profile(
            [
                {"H": (0, 8), "S": (190, 255), "V": (170, 230)},
                {"H": (172, 179), "S": (190, 255), "V": (170, 230)},
            ],
            area=(1000, 12000),
        )
        results = det.detect(img, EN_RED, profile=p)
        assert len(results) == 2

    def test_default_mode_accepts_square_without_profile(self):
        """不传 profile：默认阈值仍能检出标准方形色块。"""
        img = hsv_block_image((0, 0, 0))  # 黑块（不应被任何颜色检出）
        det = ColorDetector()
        assert det.detect(img, EN_RED) == []
        img2 = hsv_block_image((60, 200, 200))  # 绿
        assert len(det.detect(img2, EN_GREEN)) == 1

    def test_profile_without_matchers_raises(self):
        """旧扁平形态、缺失或非 list 的 matchers 键必须显式报错，不做静默降级。"""
        img = hsv_block_image((60, 200, 200))
        det = ColorDetector()
        for bad in (
            {"ranges": [{"H": (55, 65), "S": (150, 255), "V": (150, 255)}], "area": (1000, 12000)},  # 旧扁平形态
            {},  # 缺 matchers 键
            {"matchers": {"ranges": [{"H": (55, 65)}], "area": (1000, 12000)}},  # matchers 非 list
        ):
            with pytest.raises(ValueError, match="matchers"):
                det.detect(img, EN_GREEN, profile=bad)

    def test_default_mode_rejects_rectangle(self):
        """不传 profile：颜色命中但边长比不足 0.90 的长方形必须被剔除。"""
        img = hsv_block_image((60, 200, 200), size_px=60)
        px = np.uint8([[[60, 200, 200]]])
        bgr = tuple(int(v) for v in cv2.cvtColor(px, cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(img, (60, 80), (240, 180), bgr, -1)

        results = ColorDetector().detect(img, EN_GREEN)

        assert len(results) == 1
        assert results[0]["center_u"] == pytest.approx(320, abs=3)

    def test_relaxed_sv_recovers_complete_block(self):
        """严格 S/V 只覆盖半块时，兜底应恢复完整方块，而不是返回半块框。"""
        img = hsv_block_image((107, 180, 128), center=(320, 240), size_px=160)
        px = np.uint8([[[107, 120, 220]]])
        bgr = tuple(int(v) for v in cv2.cvtColor(px, cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(img, (320, 160), (400, 320), bgr, -1)

        det = ColorDetector()
        p = profile([{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=(10000, 30000))
        results = det.detect(img, EN_BLUE, profile=p)

        assert len(results) == 1
        assert results[0]["center_u"] == pytest.approx(320, abs=3)
        assert results[0]["area"] == pytest.approx(160 * 160, rel=0.15)

    def test_stale_pixel_area_window_recovers_cross_scale_block(self):
        """档案来自较低分辨率时，旧像素面积窗不应迫使检测器只截取局部。"""
        img = hsv_block_image((107, 180, 128), size_px=180)
        det = ColorDetector()
        p = profile([{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=(1000, 12000))

        results = det.detect(img, EN_BLUE, profile=p)

        assert len(results) == 1
        assert results[0]["area"] == pytest.approx(180 * 180, rel=0.15)

    def test_shape_filter_rejects_irregular_fragment(self):
        """同色不规则连片即使命中 HSV 与面积，也不能当作方形色块返回。"""
        img = hsv_block_image((107, 180, 128), size_px=60)
        px = np.uint8([[[107, 180, 128]]])
        bgr = tuple(int(v) for v in cv2.cvtColor(px, cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(img, (40, 40), (140, 75), bgr, -1)
        cv2.rectangle(img, (40, 75), (75, 175), bgr, -1)

        det = ColorDetector()
        p = profile([{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=(1000, 12000))
        results = det.detect(img, EN_BLUE, profile=p)

        assert len(results) == 1
        assert results[0]["center_u"] == pytest.approx(320, abs=3)


class TestPerSampleMatchers:
    """matchers 形态（每样本独立面积窗口）：远/近景混采场景的泛用性核心。"""

    def _far_near_profile(self):
        """远景样本（小面积）+ 近景样本（大面积），HSV 范围相同。"""
        rng = [{"H": (100, 115), "S": (150, 210), "V": (100, 160)}]
        return {
            "matchers": [
                {"ranges": rng, "area": (400, 2500)},  # 远景窗口
                {"ranges": rng, "area": (9000, 30000)},  # 近景窗口
            ]
        }

    def test_far_and_near_both_detected(self):
        """远景小块与近景大块各自命中自己的窗口。"""
        img = hsv_block_image(
            (107, 180, 128),
            center=(160, 240),
            size_px=40,  # 近景 1600→超远窗口? 40²=1600 在远景(400,2500)
            extra_blocks=[((107, 180, 128), (480, 240), 120)],  # 近景 14400 在近景窗口
        )
        det = ColorDetector()
        results = det.detect(img, EN_BLUE, profile=self._far_near_profile())
        assert len(results) == 2

    def test_midsize_fragment_rejected_by_both_windows(self):
        """面积介于两窗口之间的碎片：HSV 命中但两个面积窗口都不收 → 过滤。"""
        img = hsv_block_image(
            (107, 180, 128),
            center=(480, 240),
            size_px=120,  # 真块（近景窗口）
            extra_blocks=[((107, 180, 128), (160, 240), 70)],  # 4900：两窗口之间
        )
        det = ColorDetector()
        results = det.detect(img, EN_BLUE, profile=self._far_near_profile())
        assert len(results) == 1
        assert results[0]["area"] == pytest.approx(120 * 120, rel=0.15)

    def test_same_block_two_matchers_deduped(self):
        """同一块同时命中两个匹配器（窗口重叠）→ 去重为一个。"""
        rng = [{"H": (100, 115), "S": (150, 210), "V": (100, 160)}]
        profile = {"matchers": [{"ranges": rng, "area": (1000, 20000)}, {"ranges": rng, "area": (1000, 20000)}]}
        img = hsv_block_image((107, 180, 128), size_px=60)
        det = ColorDetector()
        assert len(det.detect(img, EN_BLUE, profile=profile)) == 1

    def test_nested_fragment_merged(self):
        """嵌套重复（生产场景）：匹配器A命中整盘、匹配器B只命中盘中暗条，
        两者中心距 >80px 躲过中心去重 → 包含合并兜底；空间分开的同色块保留。"""
        img = hsv_block_image(
            (107, 180, 128),  # 整盘（亮）
            center=(320, 240),
            size_px=240,
            extra_blocks=[
                ((107, 180, 88), (210, 240), 20),  # 盘中暗条：中心距 110px，中心在整盘内
                ((107, 180, 128), (560, 120), 160),  # 远处另一块（近景尺度）：必须保留
            ],
        )
        det = ColorDetector()
        profile = {
            "matchers": [
                {"ranges": [{"H": (100, 115), "S": (150, 210), "V": (110, 160)}], "area": (20000, 90000)},  # 整盘
                {"ranges": [{"H": (100, 115), "S": (150, 210), "V": (70, 110)}], "area": (100, 3000)},  # 暗条
            ]
        }
        results = det.detect(img, EN_BLUE, profile=profile)
        assert len(results) == 2
        centers = sorted(round(d["center_u"]) for d in results)
        assert centers == [320, 560]


class TestWashedFallbackTier:
    """泛白第四档（issue #1890/#1891）：三级（严格/S-V 放宽/去面积窗）全空时
    S 下限直降 5 再试一次，只救「Hue 仍在窗内、饱和度被光照洗掉」的块；
    Hue 档案边界与 V 互斥上限不放宽（低饱和像素 H 由噪声主导，放宽即串色）。"""

    def _purple_profile(self) -> dict:
        return profile([{"H": (145, 172), "S": (60, 180), "V": (60, 200)}], area=(1500, 9000))

    def test_s_collapsed_hue_intact_detected(self):
        """S=8（< 放宽档下限 35）但 H 在窗内：第四档捞起（22:08 青块同型，S 崩塌家族）。"""
        img = hsv_block_image((150, 8, 150))
        results = ColorDetector().detect(img, EN_PURPLE, profile=self._purple_profile())
        assert len(results) == 1
        assert abs(results[0]["center_u"] - 320) < 3

    def test_hue_drifted_still_gated(self):
        """泛白到 H 漂出档案窗（#1890 实测同一物理紫块 H 跨全色轮）：第四档仍拒。"""
        img = hsv_block_image((120, 8, 150))
        assert ColorDetector().detect(img, EN_PURPLE, profile=self._purple_profile()) == []

    def test_pure_gray_square_not_detected(self):
        """S=0 纯灰方块（H 落在窗内的灰底噪声）不进第四档：下限 5 挡白噪声。"""
        img = hsv_block_image((150, 0, 150))
        assert ColorDetector().detect(img, EN_PURPLE, profile=self._purple_profile()) == []

    def test_v_ceiling_kept_for_binding_colors(self):
        """紫/粉靠 V 互斥（默认表紫 V 上限 165 < 255 视为承载分界）：第四档沿用
        放宽档的样本 V 上限 200，亮粉块（V=230）不得借泛白档串进紫。"""
        img = hsv_block_image((155, 8, 230))
        assert ColorDetector().detect(img, EN_PURPLE, profile=self._purple_profile()) == []

    def test_healthy_detection_unchanged(self):
        """健康块（严格档即中）不受第四档影响——回退只在全空链路末端生效。"""
        img = hsv_block_image((150, 120, 150))
        results = ColorDetector().detect(img, EN_PURPLE, profile=self._purple_profile())
        assert len(results) == 1


class TestSpecularHoleFill:
    """定向孔洞填充（ADR 0031，issue #1918 中心反光空洞）：泛白补强档改并联并集
    （原三级全空才启用——严格档命中干净槽色块即提前返回，洗白块永远轮不到），
    掩码内部孔洞按像素资格投票整体填回（V 守互斥上限 + H 在窗或 S 低），边界不动。"""

    def _tight_green_profile(self) -> dict:
        # 干净绿样本档案（S 下限 200）：洗白块（S≈150）严格/放宽（160）两级全落空
        return profile([{"H": (41, 85), "S": (200, 255), "V": (60, 255)}], area=(1500, 9000))

    def test_washed_block_with_white_hole_recovered(self):
        """#1918 场景复刻：洗白绿块（S=150）中心白洞（S=0）+ 同帧干净绿槽色块——
        干净色块走严格档、洗白块走泛白填洞档，并联并集两个都要回来。"""
        img = hsv_block_image(
            (60, 150, 160),  # 洗白绿块
            extra_blocks=[((60, 236, 147), (480, 360), 60)],  # 干净绿槽色块
        )
        cv2.rectangle(img, (320 - 12, 240 - 12), (320 + 12, 240 + 12), (255, 255, 255), -1)  # 中心反光白洞
        results = ColorDetector().detect(img, EN_GREEN, profile=self._tight_green_profile())
        centers = {(round(d["center_u"]), round(d["center_v"])) for d in results}
        assert (320, 240) in centers and (480, 360) in centers, f"检出 {centers}"

    def test_v_ceiling_hole_not_filled(self):
        """填洞守 V 互斥上限（#1890 防线不因填洞失效）：亮粉块（内 V=230 > 紫样本
        上限 200）外圈压暗成环（V=190），内洞 V 越上限不得填回，空环仍被实心门拒。"""
        img = hsv_block_image((155, 8, 190), size_px=60)  # 暗紫环（V 在窗内）
        inner_bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(155, 8, 230)]]), cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(img, (320 - 20, 240 - 20), (320 + 20, 240 + 20), inner_bgr, -1)  # 亮粉内芯（V 越上限）
        purple = profile([{"H": (145, 172), "S": (60, 180), "V": (60, 200)}], area=(1500, 9000))
        assert ColorDetector().detect(img, EN_PURPLE, profile=purple) == []


class TestDetectPrior:
    """位置先验检测（#1890 棕块案例）：档案严格范围不变，aspect 下限放宽到 0.80——
    救「顶面+同宽侧面被洗亮连成一体」的块；防线靠调用方的位置门+世界尺寸门。"""

    def _square_with_wedge(self, wedge_px: int = 14, size_px: int = 60) -> np.ndarray:
        """方块 + 顶面同宽楔形（模拟洗亮侧面粘连），同一 HSV。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(9, 86, 211)]]), cv2.COLOR_HSV2BGR)[0, 0])
        x0, y0, x1, y1 = 290, 210, 350, 270
        cv2.rectangle(img, (x0, y0), (x1, y1), bgr, -1)
        cv2.fillPoly(
            img,
            [np.array([[x0, y0], [x1, y0], [x1 - wedge_px // 2, y0 - wedge_px], [x0 + wedge_px // 2, y0 - wedge_px]])],
            bgr,
        )
        return img

    def _brown_profile(self) -> dict:
        return profile([{"H": (5, 13), "S": (54, 119), "V": (166, 255)}], area=(1500, 12000))

    def test_side_face_merged_block_rescued(self):
        """顶面+侧面粘连（aspect≈0.85）：detect 方形门拒，detect_prior 放宽档收。"""
        img = self._square_with_wedge()
        det = ColorDetector()
        p = self._brown_profile()
        assert det.detect(img, EN_PURPLE, profile=p) == []  # 0.90 门拒
        results = det.detect_prior(img, EN_PURPLE, p)
        assert len(results) == 1
        assert abs(results[0]["center_u"] - 320) < 5
        assert abs(results[0]["center_v"] - 240) < 12  # 楔形把中心略上移

    def test_long_bar_still_rejected(self):
        """双块粘连长条（aspect≈0.5）：放宽档仍拒——0.80 下限的意义。"""
        bar = np.zeros((480, 640, 3), dtype=np.uint8)
        bar[:] = (40, 40, 40)
        bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(9, 86, 211)]]), cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(bar, (100, 210), (540, 270), bgr, -1)  # 440x60 长条
        det = ColorDetector()
        assert det.detect_prior(bar, EN_PURPLE, self._brown_profile()) == []

    def test_requires_profile(self):
        """位置先验检测必须带档案（无档案无严格范围可言）。"""
        with pytest.raises(ValueError):
            ColorDetector().detect_prior(hsv_block_image((9, 86, 211)), EN_PURPLE, None)

    def test_healthy_square_preferred_by_normal_path(self):
        """健康方块两条路都收（正常链路不受影响）。"""
        img = hsv_block_image((9, 86, 211))
        det = ColorDetector()
        p = self._brown_profile()
        assert len(det.detect(img, EN_PURPLE, profile=p)) == 1
        assert len(det.detect_prior(img, EN_PURPLE, p)) == 1

    def test_whisker_poisoned_rect_true_corner_rescue(self):
        """细须毁形终版实证（#1890 棕块）：方块 + 3px 细须线把 minAreaRect 撑成
        60×74（aspect 0.81）→ 0.90 门拒；detect_prior 剥须后取真角点收方形本体。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(9, 86, 211)]]), cv2.COLOR_HSV2BGR)[0, 0])
        cv2.rectangle(img, (290, 210), (350, 270), bgr, -1)  # 60x60 方块
        cv2.rectangle(img, (317, 196), (322, 212), bgr, -1)  # 顶部 5x16 细须
        det = ColorDetector()
        p = self._brown_profile()
        assert det.detect(img, EN_PURPLE, profile=p) == []  # 0.90 门被须毒死
        results = det.detect_prior(img, EN_PURPLE, p)
        assert len(results) == 1
        assert abs(results[0]["center_u"] - 320) < 4
        assert abs(results[0]["center_v"] - 240) < 4  # 剥须后中心回到方块几何中心
