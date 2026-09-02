# SPDX-License-Identifier: Apache-2.0
"""补偿会话报告渲染测试（issue #783 拆块）：report.txt 文本与抓取角回归诊断。

自 test_compensation_session 拆出；纯函数级单测，直接构造 CompensationSample 调用
render_session_report，不建服务/硬件。
"""

from __future__ import annotations

import math

from embodied_agent.calibration.compensation.models import CompensationSample, PlacementDeviation
from embodied_agent.calibration.compensation.report import render_session_report


class TestReportRendering:
    def test_report_lists_failed_and_ok_samples(self):
        samples = [
            CompensationSample(
                round=1,
                block_color="RED",
                tray_color="BLUE",
                tray_key="T_BLUE",
                mode="verify",
                status="failed",
                timestamp="2026-08-01T10:00:01",
                fail_reason="复检消歧失败",
                accepted=False,
            ),
            CompensationSample(
                round=1,
                block_color="GREEN",
                tray_color="YELLOW",
                tray_key="T_YELLOW",
                mode="verify",
                status="ok",
                timestamp="2026-08-01T10:00:02",
                deviation=PlacementDeviation(
                    dx_mm=0.2,
                    dy_mm=-0.1,
                    magnitude_mm=0.224,
                    yaw_err_deg=0.3,
                    transport_rotation_deg=0.4,
                ),
                accepted=False,
            ),
        ]
        report = render_session_report(
            samples, meta={"mode": "verify", "rounds": 1, "round_mappings": [], "verify_verdict": None}
        )
        assert "失败（复检消歧失败）" in report
        assert "GREEN→YELLOW" in report
        assert "块框 yaw +0.30°" in report
        assert "搬运旋转 +0.40°" in report


class TestGripAngleRegression:
    """落点偏差 vs 抓取角回归诊断（issue #268）：吸盘带载偏心的零成本测量通道。"""

    @staticmethod
    def _samples_with_rotating_bias(n: int, amplitude_mm: float, *, span_deg: float = 80.0):
        """构造偏差向量随抓取角旋转的合成样本：dev = 均值 + R(-θ)·v。"""
        samples = []
        v = (amplitude_mm, amplitude_mm / 5.0)
        for i in range(n):
            theta = -span_deg / 2 + span_deg * i / max(n - 1, 1)
            rad = math.radians(theta)
            dx = 0.5 + v[0] * math.cos(rad) + v[1] * math.sin(rad)
            dy = -0.4 - v[0] * math.sin(rad) + v[1] * math.cos(rad)
            samples.append(
                CompensationSample(
                    round=1,
                    block_color="RED",
                    tray_color="BLUE",
                    tray_key="T_BLUE",
                    mode="learn",
                    status="ok",
                    timestamp="2026-08-01T10:00:00",
                    accepted=True,
                    pick_angle_deg=theta,
                    deviation=PlacementDeviation(
                        dx_mm=dx,
                        dy_mm=dy,
                        magnitude_mm=math.hypot(dx, dy),
                        yaw_err_deg=0.0,
                        transport_rotation_deg=0.0,
                    ),
                )
            )
        return samples

    def test_significant_rotating_bias_estimates_amplitude(self):
        samples = self._samples_with_rotating_bias(12, 1.5)
        report = render_session_report(
            samples, meta={"mode": "learn", "rounds": 1, "round_mappings": [], "verify_verdict": None}
        )
        assert "抓取角耦合诊断" in report
        assert "偏心幅值估计 1.5" in report  # 幅值还原到 0.1mm 精度
        assert "显著" in report

    def test_flat_deviation_reports_not_significant(self):
        samples = self._samples_with_rotating_bias(12, 0.02)
        report = render_session_report(
            samples, meta={"mode": "learn", "rounds": 1, "round_mappings": [], "verify_verdict": None}
        )
        assert "抓取角耦合诊断: 未见显著旋转耦合" in report

    def test_insufficient_span_or_count_is_honest(self):
        samples = self._samples_with_rotating_bias(3, 1.5, span_deg=10.0)
        report = render_session_report(
            samples, meta={"mode": "learn", "rounds": 1, "round_mappings": [], "verify_verdict": None}
        )
        assert "抓取角耦合诊断: 数据不足" in report
