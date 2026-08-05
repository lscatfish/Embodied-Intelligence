"""place-verify 分组统计与报告渲染测试（issue #258）：纯计算，零 I/O。

主测试缝：直接构造样本（含失败样本、跨方向、yaw 环绕）→ 断言分组统计、
偏差向量、报告文本。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from analysis import (  # noqa: E402
    PlaceSample,
    render_report,
    select_nearest_object,
    summarize,
    wrap_square_angle_deg,
)


def _sample(round_index, direction, commanded, actual, **kwargs) -> PlaceSample:
    return PlaceSample(
        round_index=round_index,
        direction=direction,
        color="RED",
        commanded_x_mm=commanded[0],
        commanded_y_mm=commanded[1],
        commanded_yaw_deg=commanded[2] if len(commanded) > 2 else 0.0,
        commanded_z_mm=50.0,
        actual_x_mm=actual[0],
        actual_y_mm=actual[1],
        actual_yaw_deg=actual[2] if len(actual) > 2 else 0.0,
        **kwargs,
    )


class TestDeviation:
    def test_deviation_vector_and_magnitude(self):
        """偏差向量 = 实测 - 指令；模 = hypot。"""
        sample = _sample(1, "into_tray", (100.0, 200.0), (103.0, 204.0))
        assert sample.dx_mm == pytest.approx(3.0)
        assert sample.dy_mm == pytest.approx(4.0)
        assert sample.deviation_mm == pytest.approx(5.0)

    def test_yaw_diff_wraps(self):
        """yaw 差 = 复检角−抓取角，mod 90 折叠到 [-45,45)：44°−(−44°)=88° → −2°。"""
        sample = _sample(1, "onto_source", (0.0, 0.0, 10.0), (0.0, 0.0, 44.0), pick_angle_deg=-44.0)
        assert sample.yaw_diff_deg == pytest.approx(-2.0)
        assert wrap_square_angle_deg(190.0) == pytest.approx(10.0)

    def test_yaw_diff_none_without_pick_angle(self):
        """旧会话样本无 pick_angle_deg：yaw 差为 None（口径不可算，不用法兰 rz 凑数）。"""
        sample = _sample(1, "onto_source", (0.0, 0.0, -89.0), (0.0, 0.0, -179.0))
        assert sample.yaw_diff_deg is None

    def test_failed_sample_has_no_deviation(self):
        """failed 样本偏差/yaw 差为 None，不计入统计。"""
        sample = PlaceSample(
            round_index=1,
            direction="into_tray",
            color="RED",
            commanded_x_mm=0.0,
            commanded_y_mm=0.0,
            commanded_yaw_deg=0.0,
            commanded_z_mm=50.0,
            status="failed",
            fail_reason="复检未检出",
        )
        assert sample.deviation_mm is None
        assert sample.yaw_diff_deg is None
        assert sample.to_dict()["status"] == "failed"


class TestSummarize:
    def test_grouped_stats(self):
        """按方向分组：n、均值向量、均值模、标准差、最大模。"""
        samples = [
            _sample(1, "into_tray", (0.0, 0.0), (1.0, 0.0)),
            _sample(2, "into_tray", (0.0, 0.0), (3.0, 0.0)),
            _sample(1, "onto_source", (0.0, 0.0), (0.0, 0.4)),
            _sample(2, "onto_source", (0.0, 0.0), (0.0, 0.6)),
        ]
        groups = summarize(samples)

        tray = groups["into_tray"]
        assert tray.n == 2
        assert tray.mean_dx_mm == pytest.approx(2.0)
        assert tray.mean_dy_mm == pytest.approx(0.0)
        assert tray.mean_dev_mm == pytest.approx(2.0)
        assert tray.max_dev_mm == pytest.approx(3.0)
        assert tray.std_dev_mm == pytest.approx(2**0.5)

        source = groups["onto_source"]
        assert source.n == 2
        assert source.mean_dx_mm == pytest.approx(0.0)
        assert source.mean_dy_mm == pytest.approx(0.5)
        assert source.max_dev_mm == pytest.approx(0.6)

    def test_failed_excluded_and_empty_group(self):
        """failed 样本不进统计；空组统计量为 None。"""
        samples = [
            PlaceSample(
                round_index=1,
                direction="into_tray",
                color="RED",
                commanded_x_mm=0.0,
                commanded_y_mm=0.0,
                commanded_yaw_deg=0.0,
                commanded_z_mm=50.0,
                status="failed",
                fail_reason="x",
            )
        ]
        groups = summarize(samples)
        assert groups["into_tray"].n == 0
        assert groups["into_tray"].mean_dev_mm is None
        assert groups["onto_source"].n == 0

    def test_yaw_stats(self):
        """yaw 差绝对值均值/最大（复检−抓取口径）。"""
        samples = [
            _sample(1, "into_tray", (0.0, 0.0, 0.0), (0.0, 0.0, 2.0), pick_angle_deg=0.0),
            _sample(2, "into_tray", (0.0, 0.0, 0.0), (0.0, 0.0, -4.0), pick_angle_deg=0.0),
        ]
        stats = summarize(samples)["into_tray"]
        assert stats.mean_abs_yaw_diff_deg == pytest.approx(3.0)
        assert stats.max_abs_yaw_diff_deg == pytest.approx(4.0)


class _Obj:
    """消歧测试用候选对象（仅 x/y）。"""

    def __init__(self, x: float, y: float):
        self.x = x
        self.y = y


class TestSelectNearestObject:
    def test_nearest_wins_over_order(self):
        """离预期最近者胜出，与列表顺序（面积降序）无关——#260 面积最大误选的反面。"""
        far = _Obj(0.2, 0.2)  # 列表在前（旧口径 objects[0] 会选它）
        near = _Obj(0.101, 0.049)
        selected = select_nearest_object([far, near], 0.1, 0.05)
        assert selected is near

    def test_over_tolerance_raises(self):
        """最近候选超容差 → 显式报错（拒绝沉默取最大）。"""
        far = _Obj(0.2, 0.2)  # 距预期 ~212mm
        with pytest.raises(LookupError, match="超容差"):
            select_nearest_object([far], 0.1, 0.05)

    def test_empty_raises(self):
        with pytest.raises(LookupError, match="候选为空"):
            select_nearest_object([], 0.1, 0.05)


class TestRenderReport:
    def test_report_sections(self):
        """报告：分组统计 + 逐轮明细 + 失败清单 + 判定树。"""
        samples = [
            _sample(1, "into_tray", (100.0, 200.0), (100.5, 200.5), rel_frame_dx_mm=0.1, rel_frame_dy_mm=-0.2),
            _sample(1, "onto_source", (50.0, 60.0), (50.2, 59.9)),
            PlaceSample(
                round_index=2,
                direction="into_tray",
                color="RED",
                commanded_x_mm=100.0,
                commanded_y_mm=200.0,
                commanded_yaw_deg=0.0,
                commanded_z_mm=50.0,
                status="failed",
                fail_reason="复检未检出 RED 块（槽内）",
            ),
        ]
        text = render_report(samples, meta={"block_color": "RED", "tray_color": "BLUE", "rounds": 10})

        assert "槽内放置（into_tray）: n=1" in text
        assert "空区放置（onto_source）: n=1" in text
        assert "均值向量" in text
        assert "逐轮明细" in text
        assert "块-框=(+0.100,-0.200)mm" in text
        assert "失败样本 1 条" in text
        assert "复检未检出 RED 块（槽内）" in text
        assert "判定树" in text

    def test_report_yaw_dash_without_pick_angle(self):
        """旧会话样本（无 pick_angle_deg）：逐轮明细 yaw 显示 "-"，不拼角度符号、不崩溃。"""
        samples = [_sample(1, "into_tray", (100.0, 200.0), (100.5, 200.5))]
        text = render_report(samples)
        assert "yaw差=-" in text
        assert "yaw差=-°" not in text

    def test_sample_to_dict_roundtrip_fields(self):
        """落盘字段：轮次/方向/颜色/指令/实测/偏差/位姿/照片/抓取角/状态。"""
        sample = _sample(
            3,
            "into_tray",
            (100.0, 200.0, 15.0),
            (101.0, 201.0, 16.0),
            commanded_pose={"x": 0.1},
            recheck_pose={"x": 0.2},
            image="r03_into_tray.jpeg",
            pick_angle_deg=15.0,
        )
        data = sample.to_dict()
        assert data["round_index"] == 3
        assert data["direction"] == "into_tray"
        assert data["commanded"] == {"x_mm": 100.0, "y_mm": 200.0, "z_mm": 50.0, "yaw_deg": 15.0}
        assert data["actual"] == {"x_mm": 101.0, "y_mm": 201.0, "yaw_deg": 16.0}
        assert data["deviation"]["dx_mm"] == pytest.approx(1.0)
        assert data["deviation"]["yaw_diff_deg"] == pytest.approx(1.0)
        assert data["commanded_pose"] == {"x": 0.1}
        assert data["recheck_pose"] == {"x": 0.2}
        assert data["image"] == "r03_into_tray.jpeg"
        assert data["pick_angle_deg"] == 15.0
        assert data["status"] == "ok"
