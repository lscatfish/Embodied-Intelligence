# SPDX-License-Identifier: Apache-2.0
"""托盘整板位姿估计（issue #273，ADR 0011）：观测 constellation + 锚点 → 刚体变换 M。

板绑定假设下补偿残差随板旋转；特征不足/几何矛盾时诚实声明不可重建（None）。
"""

from __future__ import annotations

import math

import pytest

from embodied_agent.calibration.board.pose import (
    BoardTransform,
    SlotObservation,
    compose,
    estimate_board_transform,
    relative_transform,
)
from robot_protocol.placement_math import mean_frame_angle_deg, wrap_yaw_deviation_deg

_TRAY_KEYS = ["T_RED", "T_ORANGE", "T_YELLOW", "T_GREEN", "T_BLUE", "T_PURPLE"]
_SLOT_STEP_M = 0.085


def _anchor() -> dict[str, SlotObservation]:
    """2 行 × 3 列六槽整板锚点，框角统一 5°。"""
    return {
        key: SlotObservation(
            x_m=0.40 + (index % 3) * _SLOT_STEP_M,
            y_m=-0.10 + (index // 3) * _SLOT_STEP_M,
            frame_angle_deg=5.0,
        )
        for index, key in enumerate(_TRAY_KEYS)
    }


def _rigid_moved(
    constellation: dict[str, SlotObservation],
    *,
    dx_m: float,
    dy_m: float,
    rotation_deg: float,
    origin: tuple[float, float] = (0.0, 0.0),
) -> dict[str, SlotObservation]:
    """独立真值：对 constellation 施加刚体变换（框角按 mod 90 折叠，与检测口径一致）。"""
    theta = math.radians(rotation_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    moved = {}
    for key, slot in constellation.items():
        rx, ry = slot.x_m - origin[0], slot.y_m - origin[1]
        moved[key] = SlotObservation(
            x_m=origin[0] + rx * cos_t - ry * sin_t + dx_m,
            y_m=origin[1] + rx * sin_t + ry * cos_t + dy_m,
            frame_angle_deg=wrap_yaw_deviation_deg(slot.frame_angle_deg + rotation_deg),
        )
    return moved


class TestEstimateBoardTransform:
    def test_pure_translation(self):
        moved = _rigid_moved(_anchor(), dx_m=0.030, dy_m=-0.012, rotation_deg=0.0)
        result = estimate_board_transform(observed=moved, anchor=_anchor())
        assert result is not None
        assert result.dx_m == pytest.approx(0.030, abs=1e-9)
        assert result.dy_m == pytest.approx(-0.012, abs=1e-9)
        assert result.rotation_deg == pytest.approx(0.0, abs=1e-9)
        assert result.inlier_count == 6
        assert result.rms_residual_m == pytest.approx(0.0, abs=1e-9)

    def test_translation_with_rotation_about_board_center(self):
        anchor = _anchor()
        center = (0.40 + _SLOT_STEP_M, -0.10 + _SLOT_STEP_M / 2)
        moved = _rigid_moved(anchor, dx_m=0.0, dy_m=0.0, rotation_deg=10.0, origin=center)
        result = estimate_board_transform(observed=moved, anchor=anchor)
        assert result is not None
        assert result.rotation_deg == pytest.approx(10.0, abs=1e-9)
        # 绕非原点旋转 ≡ 绕原点旋转 + 平移：以 apply_point 逐槽还原为独立判据
        for key, slot in anchor.items():
            assert result.apply_point(slot.x_m, slot.y_m) == pytest.approx((moved[key].x_m, moved[key].y_m), abs=1e-9)

    def test_large_rotation_disambiguated_by_color_constellation(self):
        """板转 80°：框角 mod 90 后只剩 -10°，但六槽颜色排列使 80° 可识别（ADR 0011）。"""
        moved = _rigid_moved(_anchor(), dx_m=0.01, dy_m=0.0, rotation_deg=80.0)
        result = estimate_board_transform(observed=moved, anchor=_anchor())
        assert result is not None
        assert result.rotation_deg == pytest.approx(80.0, abs=1e-9)

    def test_noise_within_tolerance(self):
        anchor = _anchor()
        moved = _rigid_moved(anchor, dx_m=0.020, dy_m=0.005, rotation_deg=6.0)
        noisy = {
            key: SlotObservation(
                x_m=slot.x_m + (0.001 if index % 2 else -0.001),
                y_m=slot.y_m + (0.0005 if index % 3 else -0.0005),
                frame_angle_deg=slot.frame_angle_deg,
            )
            for index, (key, slot) in enumerate(moved.items())
        }
        result = estimate_board_transform(observed=noisy, anchor=anchor)
        assert result is not None
        assert result.inlier_count == 6
        assert result.dx_m == pytest.approx(0.020, abs=0.002)
        assert result.dy_m == pytest.approx(0.005, abs=0.002)
        assert result.rotation_deg == pytest.approx(6.0, abs=0.5)

    def test_insufficient_slots_declared_not_reconstructable(self):
        moved = _rigid_moved(_anchor(), dx_m=0.03, dy_m=0.0, rotation_deg=0.0)
        partial = {key: moved[key] for key in _TRAY_KEYS[:2]}
        assert estimate_board_transform(observed=partial, anchor=_anchor()) is None

    def test_outlier_slot_excluded(self):
        """单槽 89mm 离群（残留块误识别场景）：剔除后由其余 5 槽给出估计。"""
        anchor = _anchor()
        moved = _rigid_moved(anchor, dx_m=0.015, dy_m=0.0, rotation_deg=4.0)
        outlier = moved["T_GREEN"]
        moved["T_GREEN"] = SlotObservation(
            x_m=outlier.x_m + 0.089, y_m=outlier.y_m, frame_angle_deg=outlier.frame_angle_deg
        )
        result = estimate_board_transform(observed=moved, anchor=anchor)
        assert result is not None
        assert result.inlier_count == 5
        assert result.dx_m == pytest.approx(0.015, abs=0.005)
        assert result.rotation_deg == pytest.approx(4.0, abs=1.0)

    def test_inconsistent_geometry_declared_not_reconstructable(self):
        """几何对不上刚性约束（三槽平移、三槽不动）→ 不可重建。"""
        anchor = _anchor()
        moved = _rigid_moved(anchor, dx_m=0.0, dy_m=0.0, rotation_deg=0.0)
        for key in _TRAY_KEYS[:3]:
            slot = moved[key]
            moved[key] = SlotObservation(x_m=slot.x_m + 0.060, y_m=slot.y_m, frame_angle_deg=slot.frame_angle_deg)
        assert estimate_board_transform(observed=moved, anchor=anchor) is None

    def test_frame_angle_crosscheck_rejects_contradiction(self):
        """槽位未动但框角集体跳 10°：刚体不可能，判定不可重建（检测伪影不进入跟随）。"""
        anchor = _anchor()
        contradictory = {
            key: SlotObservation(
                x_m=slot.x_m, y_m=slot.y_m, frame_angle_deg=wrap_yaw_deviation_deg(slot.frame_angle_deg + 10.0)
            )
            for key, slot in anchor.items()
        }
        assert estimate_board_transform(observed=contradictory, anchor=anchor) is None

    def test_missing_anchor_keys_use_intersection(self):
        anchor = _anchor()
        moved = _rigid_moved(anchor, dx_m=-0.02, dy_m=0.01, rotation_deg=-7.0)
        partial_anchor = {key: anchor[key] for key in _TRAY_KEYS[:4]}
        partial_moved = {key: moved[key] for key in _TRAY_KEYS[:4]}
        result = estimate_board_transform(observed=partial_moved, anchor=partial_anchor)
        assert result is not None
        assert result.dx_m == pytest.approx(-0.02, abs=1e-9)
        assert result.rotation_deg == pytest.approx(-7.0, abs=1e-9)


class TestMeanFrameAngle:
    """mod 90 折叠角的圆均值（4θ 映射）：跨 ±45° 折叠边界的样本不发散。"""

    def test_fold_boundary_straddle(self):
        assert mean_frame_angle_deg([44.0, -44.0]) == pytest.approx(45.0, abs=0.5) or mean_frame_angle_deg(
            [44.0, -44.0]
        ) == pytest.approx(-45.0, abs=0.5)

    def test_clustered_samples(self):
        assert mean_frame_angle_deg([5.0, 5.4, 4.6]) == pytest.approx(5.0, abs=0.5)

    def test_dispersed_samples_unreliable(self):
        """样本离散到 90° 对称各分支（0°/45°/-45° 均有）→ 结果不可信，返回 None。"""
        assert mean_frame_angle_deg([0.0, 44.0, -44.0]) is None

    def test_guard_off_always_returns_float(self):
        """守卫关闭（min_resultant=None）时恒返回 float，即使样本离散到对称各分支（issue #386）。

        homography 仅 2 个方向估计、无冗余度，且下游无可信度通道，故显式关闭守卫。
        """
        merged = mean_frame_angle_deg([0.0, 44.0, -44.0], min_resultant=None)
        assert merged is not None
        assert isinstance(merged, float)
        # 守卫关闭不改变合成语义：跨 ±45° 边界的合并结果与守卫开启时一致
        assert mean_frame_angle_deg([44.0, -44.0], min_resultant=None) == pytest.approx(
            mean_frame_angle_deg([44.0, -44.0])
        )


class TestBoardTransformApply:
    """施加器边界（issue #388 单点化）：空集 / 无框角 / 含 None 框角的行为锁定。"""

    _M = BoardTransform(dx_m=0.01, dy_m=-0.02, rotation_deg=10.0, inlier_count=6, rms_residual_m=0.001)

    def test_apply_points_empty(self):
        assert self._M.apply_points({}) == {}

    def test_apply_points_key_agnostic(self):
        """键语义无关：英文缝键原样保留，值与 apply_point 逐点一致。"""
        points = {"T_RED": (0.30, 0.40), "T_YELLOW": (0.47, 0.40)}
        applied = self._M.apply_points(points)
        assert set(applied) == {"T_RED", "T_YELLOW"}
        for key, (x_m, y_m) in points.items():
            assert applied[key] == pytest.approx(self._M.apply_point(x_m, y_m), abs=1e-12)

    def test_apply_point_list_empty(self):
        assert self._M.apply_point_list([]) == []

    def test_apply_frame_angles_empty(self):
        assert self._M.apply_frame_angles({}) == {}

    def test_apply_frame_angles_mod90_fold(self):
        """框角按真实 Δθ 叠加后 mod 90 折叠：40° + 10° = 50° → -40°。"""
        assert self._M.apply_frame_angles({"T_RED": 40.0})["T_RED"] == pytest.approx(-40.0, abs=1e-9)

    def test_apply_slot_none_frame_angle_stays_none(self):
        """未建档框角（None）传播后仍为 None（块中心顶替口径不进框角交叉验证）。"""
        slot = self._M.apply_slot(SlotObservation(x_m=0.30, y_m=0.40, frame_angle_deg=None))
        assert slot.frame_angle_deg is None
        assert (slot.x_m, slot.y_m) == pytest.approx(self._M.apply_point(0.30, 0.40), abs=1e-12)

    def test_apply_slot_frame_angle_folded(self):
        slot = self._M.apply_slot(SlotObservation(x_m=0.30, y_m=0.40, frame_angle_deg=40.0))
        assert slot.frame_angle_deg == pytest.approx(-40.0, abs=1e-9)


# ─── relative_transform：M = current ∘ base⁻¹ 单点数学（#1380 板移动事件专用） ───


class TestRelativeTransform:
    """相对变换复合解析式：恒等式 current(p) = M(base(p)) 为独立 oracle（逐点采样
    锁定，不复刻生产公式）；平移/旋转闭式解分组断言。"""

    def test_current_equals_base_yields_identity(self):
        """a. current == base → M 恒等（零平移零旋转），证据字段取 current。"""
        base = BoardTransform(dx_m=0.31, dy_m=-0.12, rotation_deg=37.0, inlier_count=6, rms_residual_m=0.001)

        m = relative_transform(base, base)

        assert m.dx_m == pytest.approx(0.0, abs=1e-12)
        assert m.dy_m == pytest.approx(0.0, abs=1e-12)
        assert m.rotation_deg == pytest.approx(0.0, abs=1e-12)
        assert m.inlier_count == base.inlier_count
        assert m.rms_residual_m == base.rms_residual_m

    def test_pure_translation_closed_form(self):
        """b. 纯平移复合：M = current 平移 − base 平移（闭式解），恒等式逐点成立。"""
        base = BoardTransform(dx_m=0.30, dy_m=0.40, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        current = BoardTransform(dx_m=0.38, dy_m=0.37, rotation_deg=0.0, inlier_count=5, rms_residual_m=0.002)

        m = relative_transform(current, base)

        assert m.dx_m == pytest.approx(0.08, abs=1e-12)
        assert m.dy_m == pytest.approx(-0.03, abs=1e-12)
        assert m.rotation_deg == pytest.approx(0.0, abs=1e-12)
        assert m.inlier_count == current.inlier_count
        for x_m, y_m in ((0.0, 0.0), (0.10, 0.20), (0.45, -0.30)):
            assert m.apply_point(*base.apply_point(x_m, y_m)) == pytest.approx(current.apply_point(x_m, y_m), abs=1e-12)

    def test_translation_with_rotation_closed_form(self):
        """c. 含旋转复合：M.rotation = θc − θb（闭式解），平移由恒等式在原点锁定
        （M(base(0,0)) = current(0,0) ⇔ t_m = t_c − R(θ_m)t_b）。"""
        base = BoardTransform(dx_m=0.30, dy_m=0.40, rotation_deg=10.0, inlier_count=6, rms_residual_m=0.0)
        current = BoardTransform(dx_m=0.24, dy_m=0.51, rotation_deg=25.0, inlier_count=6, rms_residual_m=0.0)

        m = relative_transform(current, base)

        assert m.rotation_deg == pytest.approx(15.0, abs=1e-12)
        for x_m, y_m in ((0.0, 0.0), (0.10, 0.20), (0.45, -0.30), (1.20, 0.90)):
            assert m.apply_point(*base.apply_point(x_m, y_m)) == pytest.approx(current.apply_point(x_m, y_m), abs=1e-12)

    def test_large_angle_composition_round_trip(self):
        """d. 大角度复合（θc−θb = 235°，归一化表示 −125°）：采样点阵上恒等式保持。"""
        base = BoardTransform(dx_m=-0.20, dy_m=0.15, rotation_deg=-140.0, inlier_count=4, rms_residual_m=0.003)
        current = BoardTransform(dx_m=0.11, dy_m=0.05, rotation_deg=95.0, inlier_count=4, rms_residual_m=0.003)

        m = relative_transform(current, base)

        assert m.rotation_deg == pytest.approx(-125.0, abs=1e-12)
        for x_m in (0.0, 0.1, 0.3, 0.55):
            for y_m in (0.0, -0.1, 0.25, 0.4):
                assert m.apply_point(*base.apply_point(x_m, y_m)) == pytest.approx(
                    current.apply_point(x_m, y_m), abs=1e-12
                )

    def test_rotation_difference_normalized_to_half_turn(self):
        """e. 旋转差归一化到 [-180°, 180°)：θc=175°/θb=−175°（差 350° ≡ −10°）
        表示为 −10°——防止显著性检验把边界外等价角误读（如 2° 读成 −358°，#1380）。"""
        base = BoardTransform(dx_m=0.30, dy_m=0.40, rotation_deg=-175.0, inlier_count=6, rms_residual_m=0.0)
        current = BoardTransform(dx_m=0.31, dy_m=0.41, rotation_deg=175.0, inlier_count=6, rms_residual_m=0.0)

        m = relative_transform(current, base)

        assert m.rotation_deg == pytest.approx(-10.0, abs=1e-9)
        for x_m, y_m in ((0.10, 0.20), (0.45, -0.30)):
            assert m.apply_point(*base.apply_point(x_m, y_m)) == pytest.approx(current.apply_point(x_m, y_m), abs=1e-12)


# ─── compose：M_total = transform ∘ base 前复合单点数学（#1380 施加器单点） ───


class TestComposeTransform:
    """前复合解析式：恒等式 M_total(p) = transform(base(p)) 为独立 oracle（逐点采样
    锁定，不复刻生产公式）；平移/旋转闭式解分组断言。"""

    def test_identity_transform_yields_base(self):
        """a. transform 恒等 → M_total = base（零平移零旋转），证据字段取 transform。"""
        base = BoardTransform(dx_m=0.31, dy_m=-0.12, rotation_deg=37.0, inlier_count=6, rms_residual_m=0.001)
        identity = BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=0.0, inlier_count=5, rms_residual_m=0.002)

        m = compose(identity, base)

        assert m.dx_m == pytest.approx(base.dx_m, abs=1e-12)
        assert m.dy_m == pytest.approx(base.dy_m, abs=1e-12)
        assert m.rotation_deg == pytest.approx(base.rotation_deg, abs=1e-12)
        assert m.inlier_count == identity.inlier_count
        assert m.rms_residual_m == identity.rms_residual_m
        for x_m, y_m in ((0.0, 0.0), (0.10, 0.20), (0.45, -0.30)):
            assert m.apply_point(x_m, y_m) == pytest.approx(base.apply_point(x_m, y_m), abs=1e-12)

    def test_pure_translation_closed_form(self):
        """b. 纯平移复合：M_total 平移 = transform 平移 + base 平移（闭式解），逐点成立。"""
        base = BoardTransform(dx_m=0.30, dy_m=0.40, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        transform = BoardTransform(dx_m=0.08, dy_m=-0.03, rotation_deg=0.0, inlier_count=5, rms_residual_m=0.002)

        m = compose(transform, base)

        assert m.dx_m == pytest.approx(0.38, abs=1e-12)
        assert m.dy_m == pytest.approx(0.37, abs=1e-12)
        assert m.rotation_deg == pytest.approx(0.0, abs=1e-12)
        assert m.inlier_count == transform.inlier_count
        for x_m, y_m in ((0.0, 0.0), (0.10, 0.20), (0.45, -0.30)):
            assert m.apply_point(x_m, y_m) == pytest.approx(
                transform.apply_point(*base.apply_point(x_m, y_m)), abs=1e-12
            )

    def test_translation_with_rotation_closed_form(self):
        """c. 含旋转复合：M_total.rotation = θt + θb（闭式解），平移由恒等式在原点
        锁定（M_total(0,0) = transform(base(0,0))）。"""
        base = BoardTransform(dx_m=0.30, dy_m=0.40, rotation_deg=10.0, inlier_count=6, rms_residual_m=0.0)
        transform = BoardTransform(dx_m=0.24, dy_m=0.51, rotation_deg=15.0, inlier_count=6, rms_residual_m=0.0)

        m = compose(transform, base)

        assert m.rotation_deg == pytest.approx(25.0, abs=1e-12)
        assert (m.dx_m, m.dy_m) == pytest.approx(transform.apply_point(base.dx_m, base.dy_m), abs=1e-12)
        for x_m, y_m in ((0.0, 0.0), (0.10, 0.20), (0.45, -0.30), (1.20, 0.90)):
            assert m.apply_point(x_m, y_m) == pytest.approx(
                transform.apply_point(*base.apply_point(x_m, y_m)), abs=1e-12
            )

    def test_rotation_sum_normalized_to_half_turn(self):
        """d. 旋转角叠加归一化到 [-180°, 180°)：θt=95°/θb=140°（和 235° ≡ −125°）
        表示为 −125°——防止等价角边界外表示（与 relative_transform 同口径）。"""
        base = BoardTransform(dx_m=-0.20, dy_m=0.15, rotation_deg=140.0, inlier_count=4, rms_residual_m=0.003)
        transform = BoardTransform(dx_m=0.11, dy_m=0.05, rotation_deg=95.0, inlier_count=4, rms_residual_m=0.003)

        m = compose(transform, base)

        assert m.rotation_deg == pytest.approx(-125.0, abs=1e-9)
        for x_m in (0.0, 0.1, 0.3, 0.55):
            for y_m in (0.0, -0.1, 0.25, 0.4):
                assert m.apply_point(x_m, y_m) == pytest.approx(
                    transform.apply_point(*base.apply_point(x_m, y_m)), abs=1e-12
                )
