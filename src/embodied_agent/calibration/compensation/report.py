# SPDX-License-Identifier: Apache-2.0
"""补偿会话报告渲染与页面视图组装纯函数（issue #840 自 session.py 拆出）。

``build_session_view`` 组装会话页面展示 dict（issue #423），``render_session_report``
渲染 report.txt 文本（含抓取角耦合回归诊断，issue #282/#268），二者与
``report_sample_row``/``format_mapping`` 同为本模块公开纯函数面；``_std`` 保持私有
（session 的 ``_report_meta`` 轴散布统计跨模块复用）。

无环关键：本模块运行期不 import session/store/models（会话/经验/样本类型只在
``TYPE_CHECKING`` 下引用，运行期鸭子类型），只依赖 compensation.core 数学与
robot_protocol.colors。session.py 单向依赖本模块。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from embodied_agent.calibration.compensation.core import (
    REGRESSION_MIN_SAMPLES,
    REGRESSION_MIN_SPAN_DEG,
    grip_angle_regression,
)
from robot_protocol.colors import to_zh

if TYPE_CHECKING:
    from embodied_agent.calibration.compensation.models import CompensationSample
    from embodied_agent.calibration.compensation.session import CompensationSession
    from embodied_agent.calibration.compensation.store import ExperienceState

__all__ = [
    "build_session_view",
    "format_mapping",
    "render_session_report",
    "report_sample_row",
]

# meta 中"回归结论未预置"的哨兵：不能用 None——样本不足时 grip_angle_regression
# 本身就合法返回 None，用 None 当哨兵会让预置的 None 被误判为缺省而重算一遍。
_MISSING = object()


def build_session_view(
    session: CompensationSession,
    *,
    state: ExperienceState,
    fingerprints: dict[str, str],
    report: dict[str, Any] | None,
    verdict_history: list[dict[str, Any]],
    mean_correction: Any | None = None,
) -> dict[str, Any]:
    """补偿会话页面视图组装纯函数（issue #423）：输入会话状态 + 经验/指纹/页内留存
    快照，输出展示 dict；字段契约与换算行为逐位不变（PlacementCompensationView.vue
    消费清单与 gui 契约测试锁定），服务方法只读状态委托。

    mean_correction 为 None 时不输出 ΔT_mean（调试/兜底工具口径，ADR 0013）。
    """
    estimator = state.estimator
    tool_push = state.tool_push_estimator.correction
    delta_t_mean = None
    if mean_correction is not None:
        delta_t_mean = {
            "translation_mm": [value * 1000.0 for value in mean_correction.translation],
            "angle_deg": mean_correction.angle_deg,
        }
    return {
        "stage": session.stage.value,
        "mode": session.mode,
        "round_index": session.round_index,
        "rounds_total": session.rounds_total,
        "mapping": dict(session.mapping),
        "block_colors": list(session.block_colors),
        "tray_colors": list(session.tray_colors),
        "held": session.held,
        "error": session.error,
        "session_dir": session.session_dir,
        "sample_count": len(session.samples),
        "delta_t_mean": delta_t_mean,
        "verify_verdict": session.last_verdict,
        "report": report,
        "verdict_history": list(verdict_history),
        "last_round": session.last_round,
        "experience": {
            "fingerprints_match": state.is_bound_to(fingerprints),
            **state.activation_flags(),
            # v6 起 yaw 为单层共享估计（ADR 0013）；XY 经验只存在共享工具朝向系。
            "learned_yaw_deg": estimator.yaw_deg,
            "yaw_sample_count": estimator.sample_count,
            "tool_push_mm": {
                "forward_mm": tool_push.forward_m * 1000.0,
                "left_mm": tool_push.left_m * 1000.0,
            },
        },
    }


def format_mapping(mapping: dict[str, str]) -> str:
    """轮映射的中文展示文本（块→托盘），供日志与 report.txt 共用。"""
    return "、".join(f"{to_zh(block)}→{to_zh(tray)}" for block, tray in mapping.items())


def _std(values: list[float]) -> float | None:
    """样本标准差（分母 n−1）；不足两条样本返回 None（与旧口径一致）。"""
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    return math.sqrt(sum((value - mean) ** 2 for value in values) / (len(values) - 1))


def report_sample_row(sample: CompensationSample) -> dict[str, Any]:
    """结构化报告的逐块行（与 report.txt 明细同源，页内表格用，issue #272）。"""
    row = {
        "round": sample.round,
        "block_color": sample.block_color,
        "tray_color": sample.tray_color,
        "status": sample.status,
        "fail_reason": sample.fail_reason,
        "fail_code": sample.fail_code,
        "accepted": sample.accepted,
        "yaw_status": sample.yaw_status,
    }
    deviation = sample.deviation
    if deviation is not None:
        row.update(
            {
                "dx_mm": deviation.dx_mm,
                "dy_mm": deviation.dy_mm,
                "magnitude_mm": deviation.magnitude_mm,
                "yaw_err_deg": deviation.yaw_err_deg,
                "transport_rotation_deg": deviation.transport_rotation_deg,
            }
        )
    return row


def render_session_report(samples: list[CompensationSample], *, meta: dict[str, Any]) -> str:
    """会话报告（report.txt）：逐块明细 + 统计 + 验证模式验收判定。"""
    lines = ["放置自动补偿会话报告（issue #265）", "=" * 46]
    lines.append(f"模式: {meta['mode']}（learn=学习/verify=验证） | 轮数: {meta['rounds']}")
    for index, mapping in enumerate(meta.get("round_mappings", []), start=1):
        lines.append(f"轮 {index} 映射: {format_mapping(mapping)}")
    lines.append("")
    for sample in samples:
        header = f"轮{sample.round} {sample.block_color}→{sample.tray_color}"
        deviation = sample.deviation
        if sample.status != "ok" or deviation is None:
            lines.append(f"{header}: 失败（{sample.fail_reason if sample.fail_reason is not None else '未知'}）")
            continue
        extras = []
        if sample.mode == "learn":
            extras.append(f"accepted={sample.accepted}")
        if sample.yaw_status == "skipped_outlier":
            extras.append("yaw未学(超上限)")
        if sample.yaw_status == "skipped_frame_guard":
            extras.append("yaw未学(框角伪影)")
        suffix = f" {' '.join(extras)}" if extras else ""
        lines.append(
            f"{header}: dx {deviation.dx_mm:+.2f} / dy {deviation.dy_mm:+.2f} mm"
            f"（模 {deviation.magnitude_mm:.2f}） 块框 yaw {deviation.yaw_err_deg:+.2f}°"
            f" 搬运旋转 {deviation.transport_rotation_deg:+.2f}°{suffix}"
        )
    verdict = meta.get("verify_verdict")
    if verdict is not None:
        lines.append("")
        lines.append(
            f"验收判定: {'通过' if verdict['passed'] else '未通过'}"
            f"（最大 {verdict['max_mm']:.2f}mm < {verdict['per_block_limit_mm']}mm，"
            f"均值 {verdict['mean_mm']:.2f}mm < {verdict['mean_limit_mm']}mm）"
        )
    spread = meta.get("axis_spread") or {}
    if spread.get("std_dx_mm") is not None:
        lines.append(f"分轴散布: std_dx {spread['std_dx_mm']:.2f}mm / std_dy {spread['std_dy_mm']:.2f}mm")
    # 回归结论优先取 meta 预置（_finalize 已算过一次，含 np.linalg.lstsq）；
    # 缺省时就地解算，保持工具/测试直接构造 meta 调用本函数的既有用法
    regression = meta.get("regression", _MISSING)
    if regression is _MISSING:
        regression = grip_angle_regression([sample.to_dict() for sample in samples])
    if regression is not None:
        if not regression["sufficient"]:
            lines.append(
                f"抓取角耦合诊断: 数据不足（{regression['n']} 样本，抓取角跨度 {regression['span_deg']:.0f}°；"
                f"需 ≥{REGRESSION_MIN_SAMPLES} 样本且跨度 ≥{REGRESSION_MIN_SPAN_DEG:.0f}°）"
            )
        elif regression["significant"]:
            lines.append(
                f"抓取角耦合诊断: 显著——偏心幅值估计 {regression['amplitude_mm']:.2f}mm"
                f"（{regression['n']} 样本，抓取角跨度 {regression['span_deg']:.0f}°，"
                f"拟合残差 {regression['residual_mm']:.2f}mm / 原始散布 {regression['baseline_mm']:.2f}mm）；"
                "多轮复现显著时可拟合偏心向量上软件 TCP 补偿"
            )
        else:
            lines.append(
                f"抓取角耦合诊断: 未见显著旋转耦合（偏心幅值估计 {regression['amplitude_mm']:.2f}mm，"
                f"{regression['n']} 样本，跨度 {regression['span_deg']:.0f}°）"
            )
    for warning in meta.get("warnings") or []:
        lines.append(f"警告: {warning}")
    if meta.get("learn_note"):
        lines.append("")
        lines.append(f"注: {meta['learn_note']}")
    return "\n".join(lines) + "\n"
