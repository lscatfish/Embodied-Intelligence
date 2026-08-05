"""视觉误差分析核心测试（issue #255，issue #257 迁 tools/vision_error/）：纯计算，零 I/O。

主测试缝：构造样本集（掉色、离群、样本不足、跨环带）→ 断言散差统计、
环带分组、警示与报告文本。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from error_analysis import (  # noqa: E402
    ErrorAnalyzer,
    ErrorSample,
    MissingEvent,
)

W, H = 1280, 960  # 测试图像尺寸（归一化半径分母 = 半对角线）


def _sample(color, station, u, v, x_mm, y_mm) -> ErrorSample:
    return ErrorSample(
        color=color,
        station_index=station,
        station_label=f"station-{station}",
        pixel_u=u,
        pixel_v=v,
        world_x_mm=x_mm,
        world_y_mm=y_mm,
    )


def _analyzer() -> ErrorAnalyzer:
    return ErrorAnalyzer(image_width=W, image_height=H)


class TestSelfConsistencyStats:
    def test_mean_and_deviation(self):
        """每色均值用该色全部样本独立计算；偏差 = 样本到均值的距离。"""
        samples = [
            _sample("RED", 0, 640, 480, 100.0, 200.0),
            _sample("RED", 1, 660, 480, 103.0, 200.0),
            _sample("RED", 2, 620, 480, 97.0, 200.0),
        ]
        report = _analyzer().analyze(samples, [])
        red = report.color("RED")
        assert red.sample_count == 3
        assert red.mean_x_mm == pytest.approx(100.0)
        assert red.mean_y_mm == pytest.approx(200.0)
        # 偏差：0, 3, 3 → 均值 2.0，最大 3.0
        assert red.mean_dev_mm == pytest.approx(2.0)
        assert red.max_dev_mm == pytest.approx(3.0)
        assert red.std_dev_mm == pytest.approx(math.sqrt(3.0))  # stdev([0,3,3])

    def test_outlier_visible_in_max(self):
        """离群样本体现在最大偏差，均值偏差保持小。"""
        samples = [_sample("RED", i, 640, 480, 100.0, 200.0) for i in range(5)]
        samples.append(_sample("RED", 5, 640, 480, 105.0, 200.0))
        red = _analyzer().analyze(samples, []).color("RED")
        assert red.max_dev_mm == pytest.approx(5.0 - 5.0 / 6)  # 均值被拉高 5/6
        assert red.mean_dev_mm < 1.5

    def test_per_color_means_are_independent(self):
        """掉色时各色均值只用自己出现过的样本，互不影响。"""
        samples = [
            _sample("RED", 0, 640, 480, 100.0, 200.0),
            _sample("RED", 1, 640, 480, 102.0, 200.0),
            _sample("GREEN", 0, 300, 300, 50.0, 80.0),
            # GREEN 第 1 站缺失
            _sample("GREEN", 2, 300, 300, 52.0, 80.0),
        ]
        missing = [MissingEvent(color="GREEN", station_index=1, station_label="station-1")]
        report = _analyzer().analyze(samples, missing)
        assert report.color("RED").mean_x_mm == pytest.approx(101.0)
        green = report.color("GREEN")
        assert green.sample_count == 2
        assert green.mean_x_mm == pytest.approx(51.0)
        assert green.missing_stations == (1,)
        assert green.detected_stations == (0, 2)


class TestRingBands:
    def test_ring_assignment(self):
        """按像素离画面中心归一化距离分内/中/外三环。"""
        cx, cy = W / 2, H / 2
        half_diag = math.hypot(W, H) / 2
        analyzer = _analyzer()  # 默认环界 (1/3, 2/3)
        assert analyzer.ring_of(cx, cy) == "内环"
        r_mid = half_diag * 0.5
        assert analyzer.ring_of(cx + r_mid, cy) == "中环"
        r_out = half_diag * 0.9
        assert analyzer.ring_of(cx + r_out, cy) == "外环"

    def test_custom_ring_bounds(self):
        analyzer = ErrorAnalyzer(image_width=W, image_height=H, ring_bounds=(0.25, 0.5))
        half_diag = math.hypot(W, H) / 2
        assert analyzer.ring_of(W / 2 + half_diag * 0.4, H / 2) == "中环"
        assert analyzer.ring_of(W / 2 + half_diag * 0.6, H / 2) == "外环"

    def test_per_ring_stats(self):
        """跨环带分布：各环带独立统计均值/最大/标准差。"""
        cx, cy = W / 2, H / 2
        half_diag = math.hypot(W, H) / 2
        samples = [
            # 内环两个样本：偏差 0 与 2
            _sample("RED", 0, cx, cy, 100.0, 200.0),
            _sample("RED", 1, cx + 10, cy, 102.0, 200.0),
            # 外环一个样本：偏差 5
            _sample("RED", 2, cx + half_diag * 0.9, cy, 106.0, 200.0),
        ]
        red = _analyzer().analyze(samples, []).color("RED")
        rings = {ring.name: ring for ring in red.rings}
        assert rings["内环"].count == 2
        assert rings["中环"].count == 0
        assert rings["外环"].count == 1
        # 世界均值 = 308/3；内环偏差 = |100 - 308/3| 与 |102 - 308/3|
        mean = 308.0 / 3
        assert rings["内环"].max_dev_mm == pytest.approx(abs(mean - 100.0))
        assert rings["外环"].mean_dev_mm == pytest.approx(abs(106.0 - mean))


class TestWarningsAndBoundary:
    def test_low_sample_count_warns(self):
        """同色有效样本 <5 给出警示；>=5 不警示。"""
        samples = [_sample("RED", i, 640, 480, 100.0 + i, 200.0) for i in range(4)]
        report = _analyzer().analyze(samples, [])
        assert any("样本" in w and "不足" in w for w in report.color("RED").warnings)

        samples.append(_sample("RED", 4, 640, 480, 104.0, 200.0))
        report = _analyzer().analyze(samples, [])
        assert report.color("RED").warnings == ()

    def test_custom_min_samples(self):
        analyzer = ErrorAnalyzer(image_width=W, image_height=H, min_samples=2)
        samples = [_sample("RED", 0, 640, 480, 100.0, 200.0)]
        assert analyzer.analyze(samples, []).color("RED").warnings != ()
        samples.append(_sample("RED", 1, 640, 480, 101.0, 200.0))
        assert analyzer.analyze(samples, []).color("RED").warnings == ()

    def test_persistent_missing_boundary(self):
        """某色从第 N 站起持续缺失 → 报告可检出边界信息。"""
        samples = [
            _sample("RED", 0, 640, 480, 100.0, 200.0),
            _sample("RED", 1, 640, 480, 101.0, 200.0),
            _sample("RED", 2, 640, 480, 102.0, 200.0),
        ]
        missing = [MissingEvent(color="RED", station_index=i, station_label=f"station-{i}") for i in (3, 4, 5)]
        red = _analyzer().analyze(samples, missing).color("RED")
        assert red.persistent_missing_from == 3
        assert red.missing_stations == (3, 4, 5)

    def test_intermittent_missing_is_not_persistent(self):
        """中间掉色但后面又检出 → 无持续缺失边界。"""
        samples = [
            _sample("RED", 0, 640, 480, 100.0, 200.0),
            _sample("RED", 2, 640, 480, 102.0, 200.0),
            _sample("RED", 3, 640, 480, 103.0, 200.0),
            _sample("RED", 4, 640, 480, 104.0, 200.0),
            _sample("RED", 5, 640, 480, 105.0, 200.0),
        ]
        missing = [MissingEvent(color="RED", station_index=1, station_label="station-1")]
        red = _analyzer().analyze(samples, missing).color("RED")
        assert red.persistent_missing_from is None
        assert red.missing_stations == (1,)


class TestReportText:
    def test_render_text_contains_key_sections(self):
        samples = [
            _sample("RED", 0, 640, 480, 100.0, 200.0),
            _sample("RED", 1, 640, 480, 103.0, 200.0),
        ]
        missing = [MissingEvent(color="GREEN", station_index=1, station_label="station-1")]
        text = _analyzer().analyze(samples, missing).render_text()
        assert "RED" in text
        assert "内环" in text and "中环" in text and "外环" in text
        assert "最大" in text and "标准差" in text
        assert "样本" in text and "不足" in text  # RED 只有 2 个样本
        assert "GREEN" in text  # 全缺失的颜色也要出现在报告里
        assert "缺失" in text

    def test_per_sample_detail_in_report(self):
        """逐样本明细：站位、像素、世界坐标、偏差。"""
        samples = [
            _sample("RED", 0, 640, 480, 100.0, 200.0),
            _sample("RED", 1, 660, 480, 103.0, 200.0),
        ]
        text = _analyzer().analyze(samples, []).render_text()
        assert "station-0" in text and "station-1" in text
        assert "640" in text and "660" in text

    def test_to_dict_roundtrip_fields(self):
        samples = [_sample("RED", 0, 640, 480, 100.0, 200.0)]
        data = _analyzer().analyze(samples, []).to_dict()
        assert data["image_width"] == W and data["image_height"] == H
        assert data["colors"][0]["color"] == "RED"
        assert data["colors"][0]["sample_count"] == 1


class TestMissingExpectedPixel:
    def test_expected_pixel_rendered_in_missing_detail(self):
        """掉色事件带预期像素 → 报告出缺失明细段（spec：缺失事件含站位与像素预期区域）。"""
        samples = [
            _sample("RED", 0, 640, 480, 100.0, 200.0),
            _sample("RED", 2, 640, 480, 101.0, 200.0),
        ]
        missing = [
            MissingEvent(color="RED", station_index=1, station_label="station-1", expected_u=150.0, expected_v=100.0)
        ]
        text = _analyzer().analyze(samples, missing).render_text()
        assert "缺失明细" in text
        assert "预期像素=(150.0,100.0)" in text

    def test_no_expected_pixel_no_detail_section(self):
        """预期像素不可得（该色无既有样本）→ 不出缺失明细段，只记缺失站位。"""
        samples = [_sample("RED", 0, 640, 480, 100.0, 200.0)]
        missing = [MissingEvent(color="GREEN", station_index=0, station_label="station-0")]
        text = _analyzer().analyze(samples, missing).render_text()
        assert "缺失站位" in text
        assert "缺失明细" not in text
