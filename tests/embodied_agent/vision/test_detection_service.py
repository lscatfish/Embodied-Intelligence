# SPDX-License-Identifier: Apache-2.0
"""DetectionService 策略行为矩阵：仅档案 / 无档案回退默认 / 仅默认 / 并集去重 / 多色共享。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_BLUE, EN_BROWN, EN_PURPLE, EN_RED  # noqa: E402

from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy  # noqa: E402


def _make_image(extra_fragment: bool = True) -> np.ndarray:
    """灰底 + 蓝色块 60px（HSV=112,180,128——2026-09-27 默认表重标后取实机蓝窗内）+ 可选同色碎片 12px。"""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(112, 180, 128)]]), cv2.COLOR_HSV2BGR)[0, 0])
    cv2.rectangle(img, (290, 210), (350, 270), bgr, -1)
    if extra_fragment:
        cv2.rectangle(img, (94, 94), (106, 106), bgr, -1)
    return img


def _make_two_color_image() -> np.ndarray:
    """灰底 + 蓝色块 60px + 红色块 60px（互不遮挡，供多色共享预处理验证）。"""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    blue_bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(107, 180, 128)]]), cv2.COLOR_HSV2BGR)[0, 0])
    red_bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[(0, 200, 150)]]), cv2.COLOR_HSV2BGR)[0, 0])
    cv2.rectangle(img, (100, 100), (160, 160), blue_bgr, -1)
    cv2.rectangle(img, (300, 300), (360, 360), red_bgr, -1)
    return img


def _blue_sample() -> ColorSample:
    return ColorSample(ranges=[{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=3600)


def _service(tmp_path, *, with_profile: bool = True) -> DetectionService:
    store = ColorProfileStore(base_dir=tmp_path / "colors")
    if with_profile:
        store.add_sample("wp1", EN_BLUE, _blue_sample())
    return DetectionService(color_profiles=store)


class TestProfileThenDefault:
    def test_profile_used_when_present(self, tmp_path):
        """有档案：走 profile（面积窗口杀碎片），状态 calibrated。"""
        service = _service(tmp_path)
        dets, status = service.detect(_make_image(), EN_BLUE, "wp1")
        assert status == "calibrated"
        assert len(dets) == 1  # 碎片被面积窗口杀掉
        assert abs(dets[0]["area"] - 3600) < 500

    def test_default_fallback_when_no_profile(self, tmp_path):
        """无档案的观察位：回退默认阈值，状态 default。"""
        service = _service(tmp_path)
        dets, status = service.detect(_make_image(), EN_BLUE, "wp2")
        assert status == "default"
        assert len(dets) == 2  # 默认规则下碎片（144px² ≥ 100）照样检出

    def test_no_waypoint_means_default(self, tmp_path):
        service = _service(tmp_path)
        _, status = service.detect(_make_image(), EN_BLUE, None)
        assert status == "default"


class TestDefaultOnly:
    def test_ignores_existing_profile(self, tmp_path):
        """DEFAULT_ONLY：即使有档案也不用，状态 default。"""
        service = _service(tmp_path)
        dets, status = service.detect(_make_image(), EN_BLUE, "wp1", policy=SearchPolicy.DEFAULT_ONLY)
        assert status == "default"
        assert len(dets) == 2  # 碎片未被档案面积窗口过滤


class TestUnion:
    def test_dedupes_profile_and_default_hits(self, tmp_path):
        """并集：档案与默认阈值命中同一色块时去重为一条，状态 calibrated。"""
        service = _service(tmp_path)
        dets, status = service.detect(_make_image(), EN_BLUE, "wp1", policy=SearchPolicy.UNION)
        assert status == "calibrated"
        assert len(dets) == 2  # 色块两路命中去重为 1 + 默认路径的碎片 1
        areas = sorted(d["area"] for d in dets)
        assert abs(areas[1] - 3600) < 500

    def test_union_without_profile_is_default_only(self, tmp_path):
        """并集 + 无档案：只剩默认阈值一路，不产生重复检出。"""
        service = _service(tmp_path, with_profile=False)
        dets, status = service.detect(_make_image(), EN_BLUE, "wp1", policy=SearchPolicy.UNION)
        assert status == "default"
        assert len(dets) == 2


class TestFindCandidates:
    def test_candidates_carry_guess_and_geometry(self, tmp_path):
        """find_candidates：候选带猜测色与几何信息（服务公共接口冒烟）。"""
        service = _service(tmp_path, with_profile=False)
        candidates = service.find_candidates(_make_image(extra_fragment=False))
        assert len(candidates) == 1
        assert candidates[0]["guessed_color"] == EN_BLUE
        assert abs(candidates[0]["area"] - 3600) < 500


def _hsv_bgr(h, s, v):
    """合成色块 BGR：OpenCV HSV → BGR（检测逻辑合成图自洽）。"""
    return tuple(int(v) for v in cv2.cvtColor(np.uint8([[(h, s, v)]]), cv2.COLOR_HSV2BGR)[0, 0])


def _fill_square(img, cx, cy, side, bgr):
    rect = ((cx, cy), (side, side), 0)
    box = cv2.boxPoints(rect).astype(np.int32)
    cv2.fillPoly(img, [box], bgr)


class TestFindCandidatesMixedEdge:
    """#1812/#1926：面积带按**块顶面边长分组**（30mm 六色 / 28mm 青粉棕）——
    同组面积口径一致，第二层块（距相机更近）不被面积变化排除。"""

    def _service(self, tmp_path):
        return _service(tmp_path, with_profile=False)

    def test_28mm_block_not_excluded_by_uniform_area(self, tmp_path):
        """同面 30mm(60px) + 28mm(56px) + 第二层 30mm(64px，面积+14%)：三块都保留
        （按中心断言——默认粗检下 28mm 青块可能被相邻绿族猜测，中心仍在候选里）。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _fill_square(img, 140, 140, 60, _hsv_bgr(0, 200, 220))  # RED 30mm 远面
        _fill_square(img, 260, 140, 56, _hsv_bgr(90, 255, 255))  # CYAN 28mm 远面
        _fill_square(img, 380, 140, 64, _hsv_bgr(110, 180, 255))  # BLUE 30mm 第二层（+14%）
        candidates = self._service(tmp_path).find_candidates(img)
        centers = {(round(c["center_u"]), round(c["center_v"])) for c in candidates}
        assert centers == {(140, 140), (260, 140), (380, 140)}
        cyan = next(c for c in candidates if round(c["center_u"]) == 260)
        assert abs(cyan["area"] - 3136) < 600  # 28mm 小块面积口径保留，非碎片

    def test_second_layer_block_not_excluded_by_area(self, tmp_path):
        """第二层块距相机更近、面积约 +13%（30mm 叠放）仍在 ±25% 带内，不被排除。

        带宽就是为「同组不同层」留的：块高无法测量，30mm 抬升带来的面积增益只能
        靠带宽吸收，故不能收紧。
        """
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _fill_square(img, 140, 140, 60, _hsv_bgr(0, 200, 220))  # RED 30mm 第一层
        _fill_square(img, 260, 140, 60, _hsv_bgr(110, 180, 255))  # BLUE 30mm 第一层
        _fill_square(img, 380, 140, 64, _hsv_bgr(60, 180, 200))  # GREEN 30mm 第二层（+14%）
        candidates = self._service(tmp_path).find_candidates(img)
        centers = {(round(c["center_u"]), round(c["center_v"])) for c in candidates}
        assert centers == {(140, 140), (260, 140), (380, 140)}

    def test_28mm_larger_than_30mm_peers_kept(self, tmp_path):
        """#1926 实机回归形态：28mm 块像素面积**大于** 30mm 同侪（现场实测：
        28mm 块顶面平整、掩码填充率 0.82~0.98，30mm 色含印刷色格/洗白档只有
        0.54~0.66，于是一个 28mm 块的掩码面积能超过 30mm 块）——分组前它被
        30mm 组定义的中位带顶出候选（现场「青/粉采不出来」）。"""
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        _fill_square(img, 140, 140, 60, _hsv_bgr(0, 200, 220))  # RED 30mm，掩码碎
        _fill_square(img, 260, 140, 60, _hsv_bgr(110, 180, 255))  # BLUE 30mm，掩码碎
        _fill_square(img, 380, 140, 60, _hsv_bgr(60, 180, 200))  # GREEN 30mm，掩码碎
        _fill_square(img, 140, 380, 68, _hsv_bgr(172, 120, 200))  # PINK 28mm，掩码实
        candidates = self._service(tmp_path).find_candidates(img)
        centers = {(round(c["center_u"]), round(c["center_v"])) for c in candidates}
        pink = next((c for c in candidates if (round(c["center_u"]), round(c["center_v"])) == (140, 380)), None)
        assert pink is not None, f"28mm 粉块被 30mm 组的中位带顶出: {centers}"
        assert pink["area"] > max(c["area"] for c in candidates if c is not pink) * 1.1  # 确为「更大」形态


class TestFindCandidatesGuessByNearestDomain:
    """#1926：候选猜测色由「块中位 HSV 到各认领色域的归一化距离」决定，不由扫描序
    先到先得。真机实证：棕块被 ORANGE/RED/BROWN 三份档案同时命中，旧实现按扫描序
    （六色托盘色优先）稳定标成 ORANGE，标签随该帧哪份档案刚好出轮廓在橙/红/棕间跳。

    本组用**预制检出**（不跑图像管线）锁 find_candidates 的仲裁接线——距离数学与
    同块判据本身由 test_color_arbitration.py 用实测 HSV 锁定，此处只验编排。
    """

    # 真机实测（2026-09-24 21:06:53 target_area_obs）同一棕块的三份认领：
    # 方形像素区一致、档案严格域不同（ORANGE 的放宽档把整面纳入，见 #1926）
    _CLAIMS = {
        "ORANGE": [{"H": (9, 16), "S": (162, 219), "V": (105, 166)}],
        "RED": [{"H": (0, 7), "S": (92, 177), "V": (93, 176)}],
        "BROWN": [{"H": (4, 13), "S": (115, 176), "V": (43, 100)}],
    }
    _CORNERS = [[200, 200], [360, 200], [360, 360], [200, 360]]

    def _service(self, tmp_path) -> DetectionService:
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        for color, ranges in self._CLAIMS.items():
            store.add_sample("wp1", color, ColorSample(ranges=ranges, area=25600))
        service = DetectionService(color_profiles=store)
        return service

    def test_brown_block_not_labelled_orange_by_scan_order(self, tmp_path, monkeypatch):
        """同块三色认领、块中位 HSV=(8,145,68)（棕）→ 猜测色必须是最远……最近域
        BROWN。ORANGE/RED 在扫描序里都排在 BROWN 前，先到先得会标成 ORANGE。"""
        service = self._service(tmp_path)
        block = {"center_u": 280.0, "center_v": 280.0, "area": 25600, "corners_px": self._CORNERS}

        def fake_detect(image, color, profile=None):  # noqa: ARG001 - 预制检出替身
            return [dict(block)] if color.upper() in self._CLAIMS else []

        monkeypatch.setattr(service.detector, "detect", fake_detect)
        # 棕块像素：档案三色都命中同一方形区，块中位 HSV 距 BROWN 域为 0
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = cv2.cvtColor(np.uint8([[[8, 145, 68]]]), cv2.COLOR_HSV2BGR)[0, 0]

        candidates = service.find_candidates(img, "wp1")
        assert len(candidates) == 1
        assert candidates[0]["guessed_color"] == "BROWN"

    def test_contested_tie_stays_deterministic(self, tmp_path, monkeypatch):
        """块中位 HSV 落进两色域的重叠段（距离同为 0）时仍按「有档案者胜 → 字母序」
        稳定裁决，不引入按帧跳变。真机重叠段：RED H(0,7)/S(92,177)/V(93,176) 与
        BROWN H(4,13)/S(115,176)/V(43,100) 在 V 93~100 上交叠。"""
        service = self._service(tmp_path)
        block = {"center_u": 280.0, "center_v": 280.0, "area": 25600, "corners_px": self._CORNERS}

        def fake_detect(image, color, profile=None):  # noqa: ARG001 - 预制检出替身
            return [dict(block)] if color.upper() in {"RED", "BROWN"} else []

        monkeypatch.setattr(service.detector, "detect", fake_detect)
        img = np.zeros((480, 640, 3), dtype=np.uint8)
        img[:] = cv2.cvtColor(np.uint8([[[5, 150, 95]]]), cv2.COLOR_HSV2BGR)[0, 0]

        candidates = service.find_candidates(img, "wp1")
        assert [c["guessed_color"] for c in candidates] == ["BROWN"]  # 并列 → 字母序，非扫描序（RED 在前）


class TestDetectMulti:
    """多色入口（issue #1028）：一次预处理多色共享，逐色等价 + 档案状态 + 旁路告警语义保持。"""

    def test_matches_per_color_detect_mixed_profiles(self, tmp_path):
        """PROFILE_THEN_DEFAULT 混合形态：有档案色走档案、无档案色回退默认，结果/状态与逐色 detect 一致。"""
        service = _service(tmp_path)  # 仅 wp1/BLUE 有档案
        img = _make_two_color_image()
        via_multi = service.detect_multi(img, [EN_BLUE, EN_RED], "wp1")
        for color in (EN_BLUE, EN_RED):
            assert via_multi[color] == service.detect(img, color, "wp1")
        assert via_multi[EN_BLUE][1] == "calibrated"
        assert via_multi[EN_RED][1] == "default"

    def test_zh_color_names(self, tmp_path):
        """中文色名入参：to_en 归一后与英文入参逐位一致。"""
        service = _service(tmp_path)
        img = _make_two_color_image()
        via_zh = service.detect_multi(img, ["蓝", "红"], "wp1")
        via_en = service.detect_multi(img, [EN_BLUE, EN_RED], "wp1")
        assert via_zh["蓝"] == via_en[EN_BLUE]
        assert via_zh["红"] == via_en[EN_RED]

    def test_default_only_ignores_profiles(self, tmp_path):
        """DEFAULT_ONLY：即使有档案也不用，全部状态 default。"""
        service = _service(tmp_path)
        via_multi = service.detect_multi(_make_two_color_image(), [EN_BLUE], "wp1", policy=SearchPolicy.DEFAULT_ONLY)
        assert via_multi[EN_BLUE][1] == "default"

    def test_union_not_supported(self, tmp_path):
        """UNION 是 find_candidates 专用并集逻辑，多色入口明确拒绝。"""
        service = _service(tmp_path)
        with pytest.raises(ValueError):
            service.detect_multi(_make_image(), [EN_BLUE], "wp1", policy=SearchPolicy.UNION)


class TestDetectMultiStaleProfile:
    """多色入口保留 #193 旁路告警：档案空检出但默认阈值能检出时告警，只告警不回退。"""

    def test_stale_profile_warns_and_falls_back_to_default(self, tmp_path, sink):
        """过期档案：告警请重标 + 默认阈值兜底检出（2026-09-28 用户裁决对齐标定页
        语义，取代旧「锁死空检」裁决；下游先验/唯一性门继续把关）。"""
        service = _stale_service(tmp_path)  # 蓝块画面 + 蓝 Hue 漂移档案（档案必空检）
        via_multi = service.detect_multi(_make_image(extra_fragment=False), [EN_BLUE], "wp1")
        assert via_multi[EN_BLUE][0] != []  # 默认表兜底检出蓝块
        assert via_multi[EN_BLUE][1] == "calibrated"
        warnings = [r for r in sink.records if r[1] == "color_profile_suspect_stale"]
        assert len(warnings) == 1
        assert "重新标定" in warnings[0][2]

    def test_healthy_profile_no_warning(self, tmp_path, sink):
        service = _service(tmp_path)
        service.detect_multi(_make_two_color_image(), [EN_BLUE, EN_RED], "wp1")
        assert not any(r[1] == "color_profile_suspect_stale" for r in sink.records)


class _CaptureSink:
    """LogSink 捕获替身（tests/infra/test_logging.py 同款模式）。"""

    def __init__(self):
        self.records: list[tuple[str, str, str, str]] = []

    def log(self, module, action, data, level="info"):
        self.records.append((module, action, data, level))


@pytest.fixture
def sink():
    from embodied_agent.logging_utils import set_default_sink

    captured = _CaptureSink()
    set_default_sink(captured)
    yield captured
    set_default_sink(None)


def _stale_service(tmp_path) -> DetectionService:
    """蓝块画面配一份 Hue 漂移的过期档案（H 0-8 红段，档案 Hue 永不放宽 → 必空检出）。"""
    store = ColorProfileStore(base_dir=tmp_path / "colors")
    store.add_sample("wp1", EN_BLUE, ColorSample(ranges=[{"H": (0, 8), "S": (150, 255), "V": (150, 255)}], area=3600))
    return DetectionService(color_profiles=store)


class TestStaleProfileWarning:
    """档案疑似过期告警（issue #193）：档案空检出但默认阈值能检出时告警，只告警不回退。"""

    def test_stale_profile_warns_and_falls_back_to_default(self, tmp_path, sink):
        """过期档案：告警 + 默认兜底检出（2026-09-28 裁决，见 detect_multi 版注释）。"""
        service = _stale_service(tmp_path)
        dets, status = service.detect(_make_image(extra_fragment=False), EN_BLUE, "wp1")
        assert dets != []  # 默认表兜底检出
        assert status == "calibrated"
        warnings = [r for r in sink.records if r[1] == "color_profile_suspect_stale"]
        assert len(warnings) == 1
        assert warnings[0][3] == "warning"
        assert "重新标定" in warnings[0][2]

    def test_healthy_profile_no_warning(self, tmp_path, sink):
        """档案正常检出：不触发旁路试检，无告警。"""
        service = _service(tmp_path)
        dets, _ = service.detect(_make_image(), EN_BLUE, "wp1")
        assert len(dets) == 1
        assert not any(r[1] == "color_profile_suspect_stale" for r in sink.records)

    def test_both_paths_empty_no_warning(self, tmp_path, sink):
        """档案与默认阈值都检不出（画面无目标色）：不是档案过期，无告警。"""
        service = _stale_service(tmp_path)
        blank = np.zeros((480, 640, 3), dtype=np.uint8)
        blank[:] = (40, 40, 40)
        dets, _ = service.detect(blank, EN_BLUE, "wp1")
        assert dets == []
        assert not any(r[1] == "color_profile_suspect_stale" for r in sink.records)

    def test_no_profile_no_warning(self, tmp_path, sink):
        """无档案（默认路径）：无档案可过期，无告警。"""
        service = _service(tmp_path, with_profile=False)
        service.detect(_make_image(), EN_BLUE, "wp1")
        assert not any(r[1] == "color_profile_suspect_stale" for r in sink.records)


class TestProfileRelaxedVCeiling:
    """档案放宽档保留色间 V 分界（#1864 残留放大器）：紫档案不得吃粉块、棕档案不得吃橙块。

    机制：紫/粉、橙/棕在默认表里只靠 V 互斥（PURPLE/BROWN 上限 165 对 PINK/ORANGE
    下限 180），而 `_relax_sv` 放宽档曾把 V 上限一并取消，粉块（H≈154/S≈201/V≈244）
    严格档被 S 下限挡掉、放宽档却命中紫档案。现场紫样本形态按实测值复刻（源区/目标区各一）。
    """

    # (样本范围, 面积)：现场源区/目标区紫档案样本（H/S 同族，靠 V 上限 146/154 隔粉块）
    _PURPLE_SAMPLES = (
        ({"H": (148, 155), "S": (209, 255), "V": (100, 146)}, 106276.0),
        ({"H": (148, 155), "S": (208, 255), "V": (108, 154)}, 140881.0),
    )
    _PURPLE_XY = (100, 200)
    _PINK_XY = (600, 200)
    _BLOCK_PX = 300

    def _service(self, tmp_path) -> DetectionService:
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        for ranges, area in self._PURPLE_SAMPLES:
            store.add_sample("wp1", EN_PURPLE, ColorSample(ranges=[ranges], area=area))
        return DetectionService(color_profiles=store)

    def _image(self, *blocks: tuple[tuple[int, int], tuple[int, int, int]]) -> np.ndarray:
        """灰底 + 指定 HSV 的 300px 色块（面积 9 万 px，落两样本面积窗 [56352, 265690] 内）。"""
        img = np.zeros((700, 1000, 3), dtype=np.uint8)
        img[:] = (40, 40, 40)
        for (x, y), hsv in blocks:
            bgr = tuple(int(v) for v in cv2.cvtColor(np.uint8([[list(hsv)]]), cv2.COLOR_HSV2BGR)[0, 0])
            cv2.rectangle(img, (x, y), (x + self._BLOCK_PX, y + self._BLOCK_PX), bgr, -1)
        return img

    def test_pink_block_yields_no_purple_detection(self, tmp_path):
        """孤立粉块（H=154/S=201/V=244）：严格档挡在 S 下限，放宽档必须挡在 V 上限 → 零检出。"""
        dets, status = self._service(tmp_path).detect(self._image((self._PINK_XY, (154, 201, 244))), EN_PURPLE, "wp1")

        assert status == "calibrated"
        assert dets == []

    def test_true_purple_kept_pink_rejected(self, tmp_path):
        """真紫（H=151/S=239/V=126）照常检出；同帧粉块不混入 → 仅一个检出且中心在紫块。"""
        image = self._image((self._PURPLE_XY, (151, 239, 126)), (self._PINK_XY, (154, 201, 244)))

        dets, _ = self._service(tmp_path).detect(image, EN_PURPLE, "wp1")

        assert len(dets) == 1
        assert abs(dets[0]["center_u"] - 250) < 20 and abs(dets[0]["center_v"] - 350) < 20

    def test_relaxed_path_still_recovers_low_saturation_true_purple(self, tmp_path):
        """放宽档补召回仍成立：低饱和真紫（S=180 低于严格档下限 208）检出，未越 V 上限。"""
        dets, _ = self._service(tmp_path).detect(self._image((self._PURPLE_XY, (151, 180, 126))), EN_PURPLE, "wp1")

        assert len(dets) == 1
        assert abs(dets[0]["center_u"] - 250) < 20

    def test_orange_block_not_detected_through_brown_profile(self, tmp_path):
        """橙/棕同靠 V 互斥：棕档案放宽档不得把亮橙块（H=17/S=200/V=196 > 165）当棕块。"""
        store = ColorProfileStore(base_dir=tmp_path / "colors")
        store.add_sample(
            "wp1", EN_BROWN, ColorSample(ranges=[{"H": (13, 19), "S": (180, 255), "V": (120, 165)}], area=90000)
        )
        service = DetectionService(color_profiles=store)

        dets, status = service.detect(self._image(((250, 200), (17, 200, 196))), EN_BROWN, "wp1")

        assert status == "calibrated"
        assert dets == []
