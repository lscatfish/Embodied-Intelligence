"""GlobalCameraModel 合成几何单测（issue #590 Slice A）。

投影 oracle 纪律与仿真渲染器对拍测试同款：用 cv2.projectPoints 独立生成
带畸变的像素观测，不复制生产投影代码（tests/AGENTS.md 测试替身纪律）。
场景参数取与真机同量级：1280×960、60° 水平视场、D≈350mm、斜装俯视。
"""

from __future__ import annotations

import math

import cv2
import numpy as np
import pytest
from camera_model_testkit import mask_area_px

from embodied_agent.vision.opencv.camera_model import GlobalCameraModel, SweepTier
from robot_protocol.pose import RobotPose

WIDTH, HEIGHT = 1280, 960
FOCAL = (WIDTH / 2.0) / math.tan(math.radians(30.0))
DIST_TRUE = np.array([-0.18, 0.06, 0.0008, -0.0006], dtype=np.float64)  # k1,k2,p1,p2

OBS_XY = (0.30, -0.25)
OBS_Z = 0.60
RAISES = (0.0, 0.05, 0.10)
ANCHOR_PLANE_PHYS = 0.20  # 锚定块顶面物理高度（米）
CUP_OFFSET = 0.16  # 法兰 → 杯尖竖直偏移（米，常数）
ANCHOR_TOUCH = ANCHOR_PLANE_PHYS + CUP_OFFSET  # 锚定面接触高度（触摸帧）
CAM_OFFSET = np.array([0.10, 0.05, 0.04])  # 法兰 → 相机光心偏移（世界系常数，朝向锁死下刚体）
BLOCK_XY = (0.466, -0.244)
FLANGE_QUAT = (0.05, 0.02, -0.71, 0.70)  # 任意固定朝向（模型只消费其与基准的一致性）


def _camera_matrix() -> np.ndarray:
    return np.array([[FOCAL, 0, WIDTH / 2], [0, FOCAL, HEIGHT / 2], [0, 0, 1]], dtype=np.float64)


def _world_to_camera_rotation() -> np.ndarray:
    """斜装俯视相机的世界→相机旋转（行 = 相机轴在世界系的方向）。"""
    view = np.array([0.15, -0.10, -1.0])
    view /= np.linalg.norm(view)
    x_axis = np.cross(view, np.array([0.0, 0.0, 1.0]))
    x_axis /= np.linalg.norm(x_axis)
    y_axis = np.cross(view, x_axis)
    y_axis /= np.linalg.norm(y_axis)
    return np.vstack([x_axis, y_axis, view])


_R_WC = _world_to_camera_rotation()


def _project(points_world: np.ndarray, flange_xyz: np.ndarray) -> np.ndarray:
    """世界点 → 畸变像素（cv2 独立 oracle）。"""
    camera_center = np.asarray(flange_xyz) + CAM_OFFSET
    tvec = -_R_WC @ camera_center
    rvec, _ = cv2.Rodrigues(_R_WC)
    projected, _ = cv2.projectPoints(points_world.astype(np.float64), rvec, tvec, _camera_matrix(), DIST_TRUE)
    return projected.reshape(-1, 2)


def _flange_pose(x: float, y: float, z: float) -> RobotPose:
    return RobotPose(x, y, z, *FLANGE_QUAT)


def _grid_offsets(base_step: float, plane_z: float, tier_z: float) -> list[tuple[float, float]]:
    """3×3 网格；档位越高步距按距离比例放大（#590 spec：抬高档步距放大）。"""
    dist = tier_z - plane_z
    dist0 = OBS_Z - plane_z
    step = base_step * dist / dist0
    return [(i * step, j * step) for i in (-1, 0, 1) for j in (-1, 0, 1)]


def _make_tiers(noise_sigma_px: float = 0.0, tier_pixel_shift: int | None = None) -> list[SweepTier]:
    """合成三档扫点观测（含可选像素噪声 / 指定档整体偏移）。"""
    rng = np.random.default_rng(20260820)
    block_world = np.array([[*BLOCK_XY, ANCHOR_PLANE_PHYS]])
    tiers = []
    for tier_index, raise_m in enumerate(RAISES):
        tier_z = OBS_Z + raise_m
        pairs = []
        for dx, dy in _grid_offsets(0.15, ANCHOR_PLANE_PHYS, tier_z):
            flange = np.array([OBS_XY[0] + dx, OBS_XY[1] + dy, tier_z])
            pixel = _project(block_world, flange)[0]
            if noise_sigma_px:
                pixel = pixel + rng.normal(0.0, noise_sigma_px, size=2)
            if tier_pixel_shift is not None and tier_index == tier_pixel_shift:
                pixel = pixel + np.array([3.0, -2.0])
            # 扫点会话的平移恒等式：world = F + (P_obs − P_i)
            world_mm = (
                (BLOCK_XY[0] + OBS_XY[0] - flange[0]) * 1000.0,
                (BLOCK_XY[1] + OBS_XY[1] - flange[1]) * 1000.0,
            )
            pairs.append(((float(pixel[0]), float(pixel[1])), world_mm))
        tiers.append(SweepTier(flange_z=tier_z, point_pairs=tuple(pairs)))
    return tiers


def _calibrate(tiers: list[SweepTier], *, solve_distortion: bool = True) -> GlobalCameraModel:
    return GlobalCameraModel.calibrate(
        tiers,
        reference_pose=_flange_pose(OBS_XY[0], OBS_XY[1], OBS_Z),
        anchor_touch_z=ANCHOR_TOUCH,
        focal_px=FOCAL,
        image_size=(WIDTH, HEIGHT),
        solve_distortion=solve_distortion,
    )


@pytest.fixture(scope="module")
def clean_model() -> GlobalCameraModel:
    return _calibrate(_make_tiers())


@pytest.fixture(scope="module")
def noisy_model() -> GlobalCameraModel:
    return _calibrate(_make_tiers(noise_sigma_px=0.3))


def _random_scenarios(rng: np.random.Generator, count: int) -> list[tuple[RobotPose, float]]:
    """随机运行时场景：(拍照位姿, 目标面接触高度)——任意 XY/Z 平移 + 平面高度。"""
    scenarios = []
    for _ in range(count):
        dx, dy, dz = rng.uniform(-0.15, 0.15), rng.uniform(-0.15, 0.15), rng.uniform(-0.08, 0.12)
        plane_offset = rng.uniform(-0.20, 0.12)  # 目标面相对锚定面的接触高度差
        pose = _flange_pose(OBS_XY[0] + dx, OBS_XY[1] + dy, OBS_Z + dz)
        scenarios.append((pose, ANCHOR_TOUCH + plane_offset))
    return scenarios


def _square_corners_px(center_world: np.ndarray, size_m: float, rotate_deg: float, flange: np.ndarray) -> list:
    """生成已知边长方形 4 角的世界点并投影为像素（估高测试的观测）。"""
    theta = math.radians(rotate_deg)
    half = size_m / 2.0
    local = np.array(
        [
            [-half, -half],
            [half, -half],
            [half, half],
            [-half, half],
        ]
    )
    rot = np.array([[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]])
    corners = np.array([[*center_world[:2], 0.0]]) + np.column_stack([local @ rot.T, np.full(4, center_world[2])])
    pixels = _project(corners, flange)
    return [(float(p[0]), float(p[1])) for p in pixels]


def test_clean_calibration_recovers_geometry_exactly(clean_model: GlobalCameraModel) -> None:
    """无噪声合成数据：结构参数 + 畸变精确恢复，重投影残差≈0。"""
    assert clean_model.quality.reprojection_error_px < 0.05
    assert clean_model.quality.tier_consistency_px < 0.05
    assert np.allclose(np.array(clean_model.distortion), DIST_TRUE, atol=0.02)


def test_transform_exactly_at_arbitrary_pose_and_plane(clean_model: GlobalCameraModel) -> None:
    """任意拍照位姿 × 任意目标面高度：解算精确（针孔下第三列线性非近似）。"""
    rng = np.random.default_rng(7)
    worst = 0.0
    for pose, plane_touch in _random_scenarios(rng, 12):
        plane_phys = plane_touch - CUP_OFFSET
        block = np.array([[*BLOCK_XY, plane_phys]])
        flange = np.array([pose.x, pose.y, pose.z])
        pixel = _project(block, flange)[0]
        x_mm, y_mm = clean_model.transform(pixel[0], pixel[1], capture_pose=pose, plane_touch_z=plane_touch)
        true_mm = (BLOCK_XY[0] * 1000.0, BLOCK_XY[1] * 1000.0)
        worst = max(worst, math.hypot(x_mm - true_mm[0], y_mm - true_mm[1]))
    assert worst < 0.10, f"最坏解算误差 {worst:.3f}mm"


def test_transform_single_matches_batch(clean_model: GlobalCameraModel) -> None:
    """单点入口与批量入口同源：同一像素两条路径解算一致（防双实现分叉，#593）。"""
    rng = np.random.default_rng(23)
    for pose, plane_touch in _random_scenarios(rng, 5):
        pixel = _project(np.array([[*BLOCK_XY, plane_touch - CUP_OFFSET]]), np.array([pose.x, pose.y, pose.z]))[0]
        single = clean_model.transform(pixel[0], pixel[1], capture_pose=pose, plane_touch_z=plane_touch)
        batch = clean_model.transform_points([(pixel[0], pixel[1])], capture_pose=pose, plane_touch_z=plane_touch)[0]
        assert single == pytest.approx(batch)


def test_transform_angle_at_arbitrary_plane(clean_model: GlobalCameraModel) -> None:
    """方块旋转 30°：任意平面/位姿下规范角解算正确（mod-90 折叠口径）。"""
    pose = _flange_pose(OBS_XY[0] + 0.06, OBS_XY[1] - 0.04, OBS_Z + 0.03)
    plane_touch = ANCHOR_TOUCH - 0.03
    plane_phys = plane_touch - CUP_OFFSET
    center = np.array([BLOCK_XY[0], BLOCK_XY[1], plane_phys])
    corners = _square_corners_px(center, 0.030, 30.0, np.array([pose.x, pose.y, pose.z]))
    angle = clean_model.transform_angle(corners, capture_pose=pose, plane_touch_z=plane_touch)
    assert abs(angle - 30.0) < 0.5


def test_estimate_plane_touch_z(clean_model: GlobalCameraModel) -> None:
    """单目估高（#639 面积口径）：掩码像素面积 + 900mm² 先验 → 所在平面接触高度。

    面积缩放按质心处单应 Jacobian 换算，透视非均匀性是 (s/D)² 阶小量——
    该近似是此口径的精度上限来源，合成干净场景容差取 2mm。
    """
    pose = _flange_pose(OBS_XY[0], OBS_XY[1], OBS_Z)
    for plane_offset in (-0.05, 0.0, 0.03):
        plane_touch = ANCHOR_TOUCH + plane_offset
        plane_phys = plane_touch - CUP_OFFSET
        center = np.array([BLOCK_XY[0], BLOCK_XY[1], plane_phys])
        corners = _square_corners_px(center, 0.030, 15.0, np.array([pose.x, pose.y, pose.z]))
        center_px = _project(center.reshape(1, 3), np.array([pose.x, pose.y, pose.z]))[0]
        estimated = clean_model.estimate_plane_touch_z(
            mask_area_px(corners), (float(center_px[0]), float(center_px[1])), capture_pose=pose, size_mm=30.0
        )
        assert abs(estimated - plane_touch) < 0.002


def test_noisy_calibration_stays_submillimeter(noisy_model: GlobalCameraModel) -> None:
    """0.3px 检测噪声：重投影 <0.5px，任意场景解算 <0.6mm，估高 <3mm。"""
    assert noisy_model.quality.reprojection_error_px < 0.5
    rng = np.random.default_rng(11)
    worst = 0.0
    for pose, plane_touch in _random_scenarios(rng, 8):
        plane_phys = plane_touch - CUP_OFFSET
        block = np.array([[*BLOCK_XY, plane_phys]])
        pixel = _project(block, np.array([pose.x, pose.y, pose.z]))[0]
        x_mm, y_mm = noisy_model.transform(pixel[0], pixel[1], capture_pose=pose, plane_touch_z=plane_touch)
        worst = max(worst, math.hypot(x_mm - BLOCK_XY[0] * 1000.0, y_mm - BLOCK_XY[1] * 1000.0))
    assert worst < 0.6, f"噪声下最坏解算误差 {worst:.3f}mm"

    plane_touch = ANCHOR_TOUCH - 0.05
    center = np.array([BLOCK_XY[0], BLOCK_XY[1], plane_touch - CUP_OFFSET])
    corners = _square_corners_px(center, 0.030, 20.0, np.array([OBS_XY[0], OBS_XY[1], OBS_Z]))
    center_px = _project(center.reshape(1, 3), np.array([OBS_XY[0], OBS_XY[1], OBS_Z]))[0]
    estimated = noisy_model.estimate_plane_touch_z(
        mask_area_px(corners),
        (float(center_px[0]), float(center_px[1])),
        capture_pose=_flange_pose(*OBS_XY, OBS_Z),
        size_mm=30.0,
    )
    assert abs(estimated - plane_touch) < 0.003


def test_corrupted_tier_flagged_by_consistency() -> None:
    """数据自检：某档整体像素偏移（方块被碰）→ 跨档一致性指标显著升高。"""
    model = _calibrate(_make_tiers(tier_pixel_shift=1))
    assert model.quality.tier_consistency_px > 1.0


def test_serialization_roundtrip(clean_model: GlobalCameraModel) -> None:
    """to_dict/from_dict 往返：结构参数与解算结果逐位一致。"""
    restored = GlobalCameraModel.from_dict(clean_model.to_dict())
    pose = _flange_pose(OBS_XY[0] + 0.02, OBS_XY[1], OBS_Z - 0.04)
    plane = ANCHOR_TOUCH + 0.01
    pixel = _project(np.array([[*BLOCK_XY, plane - CUP_OFFSET]]), np.array([pose.x, pose.y, pose.z]))[0]
    xy_a = clean_model.transform(pixel[0], pixel[1], capture_pose=pose, plane_touch_z=plane)
    xy_b = restored.transform(pixel[0], pixel[1], capture_pose=pose, plane_touch_z=plane)
    assert xy_a == pytest.approx(xy_b)


def test_calibration_input_validation() -> None:
    tiers = _make_tiers()
    with pytest.raises(ValueError, match="至少需要 2 档"):
        _calibrate([tiers[0]])
    single_point = SweepTier(flange_z=OBS_Z, point_pairs=tiers[0].point_pairs[:5])
    with pytest.raises(ValueError, match="至少需要 6 个点对"):
        _calibrate([single_point, tiers[1]])
    with pytest.raises(ValueError, match="过于接近"):
        _calibrate([tiers[0], SweepTier(flange_z=OBS_Z + 1e-5, point_pairs=tiers[1].point_pairs)])
    with pytest.raises(ValueError, match="基准位姿 Z"):
        _calibrate([tiers[1], tiers[2]])


def _manual_zero_distortion_reprojection(model: GlobalCameraModel, tiers: list[SweepTier]) -> float:
    """零畸变手工重投影（独立 oracle，不复刻生产代码）：raw 像素（零畸变下
    undistort = 恒等）与结构单应投影的逐点 L2 平均。w 为每米相对距离增量，
    h3 = h3_ref + (档法兰 Z − 基准 Z, 米) · w。"""
    h1 = np.array(model.h1, dtype=np.float64)
    h2 = np.array(model.h2, dtype=np.float64)
    h3_ref = np.array(model.h3_ref, dtype=np.float64)
    w = np.array(model.w, dtype=np.float64)
    errs = []
    for tier in tiers:
        t_m = tier.flange_z - model.reference_pose.z
        hom = np.column_stack([h1, h2, h3_ref + t_m * w])
        world = np.array([pair[1] for pair in tier.point_pairs], dtype=np.float64)
        pts = np.column_stack([world, np.ones(len(world))])
        proj = (hom @ pts.T).T
        proj = proj[:, :2] / proj[:, 2:3]
        raw = np.array([pair[0] for pair in tier.point_pairs], dtype=np.float64)
        errs.append(np.linalg.norm(proj - raw, axis=1))
    return float(np.mean(np.concatenate(errs)))


def test_solve_distortion_false_zeroes_distortion_and_keeps_metrics() -> None:
    """solve_distortion=False：跳过畸变优化直接零畸变结构求解——畸变全零、
    质量指标照常计算、重投影 ≈ 同数据零畸变手工值（确定性求解）。"""
    model = _calibrate(_make_tiers(), solve_distortion=False)
    assert model.distortion == (0.0, 0.0, 0.0, 0.0)
    assert model.quality.point_count == 27
    assert model.quality.tier_count == 3
    assert model.quality.reprojection_error_px > 0.0
    assert model.quality.tier_consistency_px > 0.0
    manual = _manual_zero_distortion_reprojection(model, _make_tiers())
    assert model.quality.reprojection_error_px == pytest.approx(manual, rel=1e-6)
    # 确定性：同数据两次零畸变求解逐位一致（默认参数保持既有行为，结构可复现）
    again = _calibrate(_make_tiers(), solve_distortion=False)
    assert model.to_dict() == again.to_dict()
    # 默认 True 行为零变化：强畸变数据仍解出非零畸变
    default = _calibrate(_make_tiers())
    assert np.allclose(np.array(default.distortion), DIST_TRUE, atol=0.02)


def test_optical_footprint_xy_matches_transform_alias(clean_model: GlobalCameraModel) -> None:
    """optical_footprint_xy（issue #670 期 2 归中原语）= transform(主点) 的语义化别名：
    光轴与目标面交点。任意位姿 × 平面逐位一致（防双实现分叉）。"""
    rng = np.random.default_rng(41)
    for pose, plane_touch in _random_scenarios(rng, 6):
        alias = clean_model.optical_footprint_xy(pose, plane_touch)
        direct = clean_model.transform(
            clean_model.principal_u, clean_model.principal_v, capture_pose=pose, plane_touch_z=plane_touch
        )
        assert alias == pytest.approx(direct)
