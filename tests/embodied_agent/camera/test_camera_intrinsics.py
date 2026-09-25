# SPDX-License-Identifier: Apache-2.0
"""有效焦距自动估计 L0（issue #1811）：数学契约 + 估计协调 + 等价重参数化。

观测像素由参数化内参的 cv2.projectPoints 独立 oracle 生成（分辨率/焦距可变，
不复制生产投影代码；1280 基准场景常数复用 vision/camera_model_testkit）。
"""

from __future__ import annotations

import math
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

# tests/vision 目录入 sys.path（场景常数/基准 oracle 共享符号）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import (  # noqa: E402
    ANCHOR_PLANE_PHYS,
    ANCHOR_TOUCH,
    CAM_OFFSET,
    DIST_TRUE,
    FOCAL,
    HEIGHT,
    OBS_XY,
    OBS_Z,
    WIDTH,
    flange_pose,
)

from embodied_agent.camera.model import (  # noqa: E402
    INTRINSICS_STATUSES,
    CameraModelQuality,
    GlobalCameraModel,
    IntrinsicsDiagnostics,
    IntrinsicsQualityPolicy,
    SweepTier,
    estimate_calibrated_intrinsics,
    estimate_metric_intrinsics,
    renormalize_focal,
)

ZERO_DIST = np.zeros(4)
# 3072×2048 方形像素 47.896°HFOV（真机分辨率，焦距 = 实机实测缺省同源，#1904）
FOCAL_3072 = 3072 / 2.0 / math.tan(math.radians(47.895948124067424 / 2.0))
POLICY = IntrinsicsQualityPolicy(heldout_gate_px=10.0)


def _rotation(roll_deg: float = 0.0) -> np.ndarray:
    """世界→相机旋转（斜装俯视 + 绕光轴安装转角；oracle 几何设定，独立构造）。"""
    view = np.array([0.15, -0.10, -1.0])
    view /= np.linalg.norm(view)
    x_axis = np.cross(view, np.array([0.0, 0.0, 1.0]))
    x_axis /= np.linalg.norm(x_axis)
    y_axis = np.cross(view, x_axis)
    rotation = np.vstack([x_axis, y_axis, view])
    if roll_deg:
        theta = math.radians(roll_deg)
        c, s = math.cos(theta), math.sin(theta)
        rotation = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]]) @ rotation
    return rotation


def _project(
    points_world: np.ndarray,
    flange_xyz,
    *,
    focal: float,
    width: int,
    height: int,
    distortion,
    roll_deg: float = 0.0,
) -> np.ndarray:
    """参数化内参的 cv2 投影 oracle（分辨率/焦距/姿态可变；独立于生产数学）。"""
    center = np.asarray(flange_xyz, dtype=np.float64) + np.asarray(CAM_OFFSET, dtype=np.float64)
    rotation = _rotation(roll_deg)
    tvec = -rotation @ center
    rvec, _ = cv2.Rodrigues(rotation)
    k = np.array([[focal, 0.0, width / 2.0], [0.0, focal, height / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    projected, _ = cv2.projectPoints(
        np.asarray(points_world, dtype=np.float64), rvec, tvec, k, np.asarray(distortion, dtype=np.float64)
    )
    return projected.reshape(-1, 2)


def synthetic_tiers_at(
    *,
    focal: float,
    width: int,
    height: int,
    distortion,
    raises=(0.0, 0.05, 0.10),
    base_step: float = 0.15,
    noise_px: float = 0.0,
    seed: int = 0,
    roll_jitter_deg: float = 0.0,
) -> list[SweepTier]:
    """参数化内参的合成多档扫点（锚定块位于画面中心附近，步距按距离比例放大）。

    roll_jitter_deg > 0 时各档带确定性微偏（模拟法兰姿态抖动破坏「相机固定
    朝向」前提；幅度按档序正弦调制，无随机性）。
    """
    rng = np.random.default_rng(seed)
    block_xy = (OBS_XY[0] + 0.166, OBS_XY[1] + 0.006)
    world = np.array([[*block_xy, ANCHOR_PLANE_PHYS]])
    tiers: list[SweepTier] = []
    for tier_index, raise_m in enumerate(raises):
        tier_z = OBS_Z + raise_m
        distance = tier_z - ANCHOR_PLANE_PHYS
        step = base_step * distance / (OBS_Z - ANCHOR_PLANE_PHYS)
        roll = roll_jitter_deg * math.sin(tier_index * 1.7)
        pairs = []
        for i in (-1, 0, 1):
            for j in (-1, 0, 1):
                flange = np.array([OBS_XY[0] + i * step, OBS_XY[1] + j * step, tier_z])
                pixel = _project(
                    world, flange, focal=focal, width=width, height=height, distortion=distortion, roll_deg=roll
                )[0]
                if noise_px:
                    pixel = pixel + rng.normal(0.0, noise_px, 2)
                world_mm = (
                    (block_xy[0] + OBS_XY[0] - flange[0]) * 1000.0,
                    (block_xy[1] + OBS_XY[1] - flange[1]) * 1000.0,
                )
                pairs.append(((float(pixel[0]), float(pixel[1])), world_mm))
        tiers.append(SweepTier(flange_z=tier_z, point_pairs=tuple(pairs)))
    return tiers


def _calibrate(tiers, *, prior, width, height) -> GlobalCameraModel:
    return GlobalCameraModel.calibrate(
        tiers,
        reference_pose=flange_pose(),
        anchor_touch_z=ANCHOR_TOUCH,
        focal_px=prior,
        image_size=(width, height),
    )


# ─── 数学契约：焦距恢复（验收 1）───


@pytest.mark.parametrize("prior_ratio", [0.7, 1.0, 1.3], ids=lambda r: f"先验{r}x")
@pytest.mark.parametrize("distortion_name", ["零畸变", "强畸变"])
@pytest.mark.parametrize(
    "size,focal_true",
    [((WIDTH, HEIGHT), FOCAL), ((3072, 2048), FOCAL_3072)],
    ids=["1280x960", "3072x2048"],
)
def test_estimate_recovers_true_focal_across_priors_and_scales(prior_ratio, distortion_name, size, focal_true):
    """先验 0.7/1.0/1.3 倍 × 零/非零畸变 × 3072×2048/1280×960 数据尺度：恢复有效
    像素焦距（与求解归一化初值无关；oracle 真值只出现在断言侧，不泄漏进求解）。"""
    width, height = size
    distortion = ZERO_DIST if distortion_name == "零畸变" else DIST_TRUE
    tiers = synthetic_tiers_at(focal=focal_true, width=width, height=height, distortion=distortion)
    model = _calibrate(tiers, prior=focal_true * prior_ratio, width=width, height=height)
    estimate = estimate_metric_intrinsics(model)
    assert estimate.focal_px == pytest.approx(focal_true, rel=2e-3)
    # 结构诊断量同源恢复：主点 = 画面中心（求解口径），skew 近零
    assert estimate.principal_u_px == pytest.approx(width / 2.0, abs=1.0)
    assert estimate.principal_v_px == pytest.approx(height / 2.0, abs=1.0)
    assert abs(estimate.skew_px) / estimate.focal_px < 1e-3
    assert abs(estimate.fx_px - estimate.fy_px) / estimate.focal_px < 1e-3


def test_estimate_rejects_degenerate_structure():
    """结构退化（w 全零 → 投影块秩亏）显式拒绝，不产伪值。"""
    model = GlobalCameraModel(
        focal_px=1000.0,
        principal_u=640.0,
        principal_v=480.0,
        distortion=(0.0, 0.0, 0.0, 0.0),
        h1=(1.0, 0.0, 0.0001),
        h2=(0.0, 1.0, 0.0002),
        h3_ref=(10.0, 20.0, 1.0),
        w=(0.0, 0.0, 0.0),
        reference_pose=flange_pose(),
        anchor_touch_z=ANCHOR_TOUCH,
        quality=CameraModelQuality(reprojection_error_px=0.0, tier_consistency_px=0.0, point_count=27, tier_count=3),
    )
    with pytest.raises(ValueError, match="退化"):
        estimate_metric_intrinsics(model)


# ─── 等价重参数化：renormalize_focal（验收 2）───


def _full_field_pixels() -> list[tuple[float, float]]:
    return [
        (float(u), float(v))
        for u in np.linspace(0.02 * WIDTH, 0.98 * WIDTH, 11)
        for v in np.linspace(0.02 * HEIGHT, 0.98 * HEIGHT, 9)
    ]


def test_renormalize_focal_preserves_geometry_everywhere():
    """重参数化前后 rectify_pixels / transform_points / optical_footprint_xy
    全视野逐点一致（<1e-7px / 1e-7mm）——「换焦距必配畸变缩放」的等价性。"""
    tiers = synthetic_tiers_at(focal=FOCAL, width=WIDTH, height=HEIGHT, distortion=DIST_TRUE)
    model = _calibrate(tiers, prior=FOCAL, width=WIDTH, height=HEIGHT)
    assert any(value != 0.0 for value in model.distortion)  # 前提：非零畸变（缩放才有意义）
    renormalized = renormalize_focal(model, FOCAL * 1.23)
    assert renormalized.focal_px == pytest.approx(FOCAL * 1.23)
    pixels = _full_field_pixels()
    delta_rect = np.abs(model.rectify_pixels(pixels) - renormalized.rectify_pixels(pixels)).max()
    assert delta_rect < 1e-7
    pose = flange_pose()
    before = model.transform_points(pixels, capture_pose=pose, plane_touch_z=ANCHOR_TOUCH)
    after = renormalized.transform_points(pixels, capture_pose=pose, plane_touch_z=ANCHOR_TOUCH)
    delta_world = max(math.hypot(a[0] - b[0], a[1] - b[1]) for a, b in zip(before, after))
    assert delta_world < 1e-7
    assert model.optical_footprint_xy(pose, ANCHOR_TOUCH) == pytest.approx(
        renormalized.optical_footprint_xy(pose, ANCHOR_TOUCH), abs=1e-7
    )


def test_renormalize_focal_without_distortion_scaling_breaks_equivalence():
    """反例必须红：只改 f 不配畸变缩放（裸 replace 焦距）→ rectify 输出显著漂移，
    等价性不成立（锁「畸变系数按同一 scale 整体变换」是实现正确性的必要条件）。"""
    tiers = synthetic_tiers_at(focal=FOCAL, width=WIDTH, height=HEIGHT, distortion=DIST_TRUE)
    model = _calibrate(tiers, prior=FOCAL, width=WIDTH, height=HEIGHT)
    naive = replace(model, focal_px=FOCAL * 1.23)  # 只改 f，畸变不动
    delta = np.abs(model.rectify_pixels(_full_field_pixels()) - naive.rectify_pixels(_full_field_pixels())).max()
    assert delta > 1e-3  # 远超等价性容差：视野边缘畸变域换算错位


def test_renormalize_focal_rejects_nonpositive():
    """归一化尺度必须为正有限数：非正/NaN 显式拒绝。"""
    tiers = synthetic_tiers_at(focal=FOCAL, width=WIDTH, height=HEIGHT, distortion=DIST_TRUE)
    model = _calibrate(tiers, prior=FOCAL, width=WIDTH, height=HEIGHT)
    with pytest.raises(ValueError, match="正有限数"):
        renormalize_focal(model, 0.0)
    with pytest.raises(ValueError, match="正有限数"):
        renormalize_focal(model, float("nan"))


# ─── 估计协调：留出验证与诚实拒绝（验收 3）───


def test_diagnostics_status_vocabulary_enforced():
    """status 受 INTRINSICS_STATUSES 词表约束（构造期校验）：拼错即报错，不静默
    进存档/API（前端 i18n 键取不到文案的故障模式被构造期拦截）。"""
    with pytest.raises(ValueError, match="未知焦距估计状态"):
        IntrinsicsDiagnostics(status="estiamted", normalization_focal_px=FOCAL)
    for status in INTRINSICS_STATUSES:
        IntrinsicsDiagnostics(status=status, normalization_focal_px=FOCAL)


def test_coordination_estimated_on_clean_data_with_diagnostics():
    """干净数据（100mm 档距、9 点/档）：estimated + 诊断字段齐全（留出离散度/
    held-out 误差/档高跨度/点数/结构量/条件数），估计值恢复真值。"""
    tiers = synthetic_tiers_at(focal=FOCAL, width=WIDTH, height=HEIGHT, distortion=DIST_TRUE)
    model = _calibrate(tiers, prior=FOCAL * 0.7, width=WIDTH, height=HEIGHT)  # 错先验也能恢复
    diagnostics = estimate_calibrated_intrinsics(
        model, tiers, image_size=(WIDTH, HEIGHT), solve_distortion=True, policy=POLICY
    )
    assert diagnostics.status == "estimated"
    assert diagnostics.failure_reason is None
    assert diagnostics.estimated_focal_px == pytest.approx(FOCAL, rel=2e-3)
    assert diagnostics.normalization_focal_px == pytest.approx(FOCAL * 0.7)
    assert diagnostics.tier_span_m == pytest.approx(0.10)
    assert diagnostics.point_count == 27
    assert diagnostics.condition is not None and diagnostics.condition > 1.0  # 条件数透出诊断
    assert diagnostics.subset_focal_spread is not None and diagnostics.subset_focal_spread < 0.01
    assert diagnostics.heldout_rms_px is not None and diagnostics.heldout_rms_px < 0.5


@pytest.mark.parametrize(
    "noise_px,roll_jitter_deg",
    [(0.2, 0.0), (0.5, 0.0), (0.0, 0.2), (0.0, 0.5)],
    ids=["噪声0.2px", "噪声0.5px", "姿态微偏0.2°", "姿态微偏0.5°"],
)
def test_coordination_recovers_or_rejects_honestly_under_mild_degradation(noise_px, roll_jitter_deg):
    """0.2/0.5px 噪声与 0.2°/0.5° 姿态微偏：轻度退化下稳定恢复（estimated 且
    误差有界）或诚实拒绝（unstable/unobservable）——两者必居其一，绝不带病 estimated。"""
    tiers = synthetic_tiers_at(
        focal=FOCAL,
        width=WIDTH,
        height=HEIGHT,
        distortion=DIST_TRUE,
        noise_px=noise_px,
        roll_jitter_deg=roll_jitter_deg,
        seed=7,
    )
    model = _calibrate(tiers, prior=FOCAL, width=WIDTH, height=HEIGHT)
    diagnostics = estimate_calibrated_intrinsics(
        model, tiers, image_size=(WIDTH, HEIGHT), solve_distortion=True, policy=POLICY
    )
    assert diagnostics.status in ("estimated", "unstable", "unobservable")
    if diagnostics.status == "estimated":
        # 稳定恢复的边界：轻度退化下误差 ≤1%（实测 <0.3%）
        assert diagnostics.estimated_focal_px == pytest.approx(FOCAL, rel=0.01)
    else:
        assert diagnostics.failure_reason  # 拒绝必带原因


@pytest.mark.parametrize(
    "raises,label",
    [((0.0, 0.05, 0.10), "100mm跨度"), ((0.0, 0.001, 0.002), "2mm跨度")],
)
@pytest.mark.parametrize("noise_px", [0.0, 0.5], ids=["干净", "噪声0.5px"])
def test_coordination_tier_span_tradeoff(raises, label, noise_px):
    """100mm 与 2mm 档高跨度 × 干净/0.5px 噪声：干净数据两者都稳定恢复（焦距
    可辨识性主要由 h1/h2 的米制尺度承载，w 列只需档间互异）；2mm 跨度 + 噪声
    时 w 列约束坍缩 → 子集离散度爆炸 → 诚实拒绝（unstable）。"""
    tiers = synthetic_tiers_at(
        focal=FOCAL,
        width=WIDTH,
        height=HEIGHT,
        distortion=DIST_TRUE,
        raises=raises,
        noise_px=noise_px,
        seed=3,
    )
    model = _calibrate(tiers, prior=FOCAL, width=WIDTH, height=HEIGHT)
    diagnostics = estimate_calibrated_intrinsics(
        model, tiers, image_size=(WIDTH, HEIGHT), solve_distortion=True, policy=POLICY
    )
    if noise_px == 0.0:
        assert diagnostics.status == "estimated"
        assert diagnostics.estimated_focal_px == pytest.approx(FOCAL, rel=1e-3)
    else:
        # 100mm 跨度 + 噪声可恢复；2mm 跨度 + 同噪声必拒绝（小跨度放大 w 列病态）
        if label == "100mm跨度":
            assert diagnostics.status == "estimated"
        else:
            assert diagnostics.status == "unstable"
            assert diagnostics.failure_reason


def test_coordination_unobservable_when_points_cannot_be_held_out():
    """每档 6 点（< 留出下限：训练保 MIN_POINTS_PER_TIER + 留出 ≥2 需 ≥8 点）：
    unobservable——不自造采集步骤，如实声明数据不足。"""
    full = synthetic_tiers_at(focal=FOCAL, width=WIDTH, height=HEIGHT, distortion=DIST_TRUE)
    tiers = [
        SweepTier(
            flange_z=tier.flange_z,
            point_pairs=tuple(pair for i, pair in enumerate(tier.point_pairs) if i in (0, 1, 2, 3, 5, 6)),
        )
        for tier in full
    ]
    model = _calibrate(tiers, prior=FOCAL, width=WIDTH, height=HEIGHT)
    diagnostics = estimate_calibrated_intrinsics(
        model, tiers, image_size=(WIDTH, HEIGHT), solve_distortion=True, policy=POLICY
    )
    assert diagnostics.status == "unobservable"
    assert "不足以分层留出" in diagnostics.failure_reason


def test_coordination_rejects_when_heldout_exceeds_gate():
    """强噪声（2px）数据：全量重投影 ~2px 可过标定质量门，但留出点 RMS 超闸 →
    unstable（估计闸独立于全量质量闸的增量价值）。"""
    tiers = synthetic_tiers_at(focal=FOCAL, width=WIDTH, height=HEIGHT, distortion=DIST_TRUE, noise_px=2.0, seed=0)
    model = _calibrate(tiers, prior=FOCAL, width=WIDTH, height=HEIGHT)
    assert model.quality.reprojection_error_px < POLICY.heldout_gate_px  # 前提：全量口径可过闸
    diagnostics = estimate_calibrated_intrinsics(
        model, tiers, image_size=(WIDTH, HEIGHT), solve_distortion=True, policy=POLICY
    )
    assert diagnostics.status == "unstable"
    assert diagnostics.heldout_rms_px > POLICY.heldout_gate_px


def test_coordination_gated_distortion_is_not_resolved_again_in_subsets():
    """已被畸变可辨识性闸收缩为零畸变的候选（solve_distortion=False）：子集拟合
    同样零畸变——不得偷偷重新解畸变。锁行为证据：子集诊断 stable 且全量/子集
    口径一致（零畸变合成数据下两层都零畸变、估计同值）。"""
    tiers = synthetic_tiers_at(focal=FOCAL, width=WIDTH, height=HEIGHT, distortion=ZERO_DIST)
    model = _calibrate(tiers, prior=FOCAL, width=WIDTH, height=HEIGHT)
    # 前提：零畸变观测解出数值零畸变（NM 收敛至 ~1e-12 量级，非精确 0）
    assert max(abs(value) for value in model.distortion) < 1e-9
    diagnostics = estimate_calibrated_intrinsics(
        model, tiers, image_size=(WIDTH, HEIGHT), solve_distortion=False, policy=POLICY
    )
    assert diagnostics.status == "estimated"
    assert diagnostics.estimated_focal_px == pytest.approx(FOCAL, rel=1e-3)
