# SPDX-License-Identifier: Apache-2.0
"""多目射线数学 L0 测试（issue #1332 / ADR 0030）。

覆盖：接触坐标 3x4 投影矩阵与既有平面 world_to_pixel 的恒等性（平面语义
不变的回归锚）、像素射线过点性、两帧/多帧联合三角化恢复真值（含不同
接触高度——尺寸 30/28mm 与高度无关，不进三角化）、退化拒绝与基线/视差/
残差指标。合成观测用 camera_model_testkit 的 cv2 独立 oracle 生成。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vision"))

from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    CUP_OFFSET,
    OBS_XY,
    flange_pose,
    project,
    synthetic_model,
)

from embodied_agent.camera.model import (  # noqa: E402
    CameraGeometryError,
    GlobalCameraModel,
    Ray3D,
    TriangulationError,
    triangulate_rays,
)


def _world_point(x_m: float, y_m: float, contact_z_m: float) -> np.ndarray:
    """接触高度坐标世界点 [X_mm, Y_mm, C_mm]（C = 杯尖触到该高度时的法兰 Z×1000）。"""
    return np.array([x_m * 1000.0, y_m * 1000.0, contact_z_m * 1000.0])


def _ray_through_point(model: GlobalCameraModel, flange_xyz, contact_point_mm) -> Ray3D:
    """过接触坐标世界点的观测射线：先换算物理高度（C − 法兰→杯尖偏移）交给
    oracle 正向投影出原始像素，再走生产射线解算（输出仍为接触坐标）。"""
    physical_m = np.array(
        [contact_point_mm[0] / 1000.0, contact_point_mm[1] / 1000.0, contact_point_mm[2] / 1000.0 - CUP_OFFSET]
    )
    pixel = project(np.asarray([physical_m]), flange_xyz)[0]
    return model.pixel_ray_for_contact(flange_pose(*flange_xyz), (float(pixel[0]), float(pixel[1])))


class TestProjectionMatrixMatchesPlaneSemantics:
    """P 矩阵与既有 world_to_pixel 平面语义恒等（回归锚：新 3D 矩阵不改变旧 XY 链）。"""

    @pytest.mark.parametrize(
        ("capture_xyz", "plane_touch_z"),
        [
            ((OBS_XY[0], OBS_XY[1], 0.60), ANCHOR_TOUCH),
            ((OBS_XY[0] + 0.12, OBS_XY[1] - 0.08, 0.60), ANCHOR_TOUCH - 0.05),
            ((OBS_XY[0] - 0.10, OBS_XY[1] + 0.15, 0.65), ANCHOR_TOUCH + 0.03),
        ],
    )
    def test_projection_equals_world_to_pixel(self, capture_xyz, plane_touch_z):
        model = synthetic_model()
        capture_pose = flange_pose(*capture_xyz)
        projection = model.projection_matrix_for_contact(capture_pose)
        for x_mm, y_mm in [(100.0, -80.0), (-240.0, 30.0), (0.0, 0.0), (180.0, 190.0)]:
            homog = projection @ np.array([x_mm, y_mm, plane_touch_z * 1000.0, 1.0])
            via_matrix = (homog[0] / homog[2], homog[1] / homog[2])
            via_plane = model.world_to_pixel(x_mm, y_mm, capture_pose=capture_pose, plane_touch_z=plane_touch_z)
            assert via_matrix == pytest.approx(via_plane, abs=1e-6), (x_mm, y_mm)


class TestPixelRay:
    """像素射线：原始（畸变域）像素 → 去畸变 → 世界系射线，必过真实世界点。"""

    def test_ray_passes_through_world_point(self):
        model = synthetic_model()
        for contact_z in (ANCHOR_TOUCH, ANCHOR_TOUCH - 0.11, ANCHOR_TOUCH + 0.04):
            for flange in (
                (OBS_XY[0], OBS_XY[1], 0.60),
                (OBS_XY[0] + 0.14, OBS_XY[1] + 0.09, 0.62),
            ):
                point = _world_point(OBS_XY[0] + 0.18, OBS_XY[1] - 0.05, contact_z)
                ray = _ray_through_point(model, flange, point)
                delta = point - ray.origin_mm
                along = float(np.dot(delta, ray.direction))
                perpendicular = delta - along * ray.direction
                assert float(np.linalg.norm(perpendicular)) == pytest.approx(0.0, abs=1e-3)
                assert float(np.linalg.norm(ray.direction)) == pytest.approx(1.0)

    def test_degenerate_columns_rejected(self):
        model = synthetic_model()
        degenerate = type(model)(
            focal_px=model.focal_px,
            principal_u=model.principal_u,
            principal_v=model.principal_v,
            distortion=(0.0, 0.0, 0.0, 0.0),
            h1=model.h1,
            h2=model.h2,
            h3_ref=model.h3_ref,
            w=model.h1,  # w 与 h1 共线 → 前三列退化
            reference_pose=model.reference_pose,
            anchor_touch_z=model.anchor_touch_z,
            quality=model.quality,
        )
        with pytest.raises(CameraGeometryError):
            degenerate.pixel_ray_for_contact(flange_pose(), (640.0, 480.0))


class TestTriangulateRays:
    """射线联合三角化：真值恢复、指标输出与退化拒绝。"""

    def test_two_rays_recover_point(self):
        model = synthetic_model()
        point = _world_point(OBS_XY[0] + 0.15, OBS_XY[1] + 0.02, ANCHOR_TOUCH - 0.03)
        flange_a = (OBS_XY[0] - 0.06, OBS_XY[1] - 0.05, 0.60)
        flange_b = (OBS_XY[0] + 0.08, OBS_XY[1] + 0.06, 0.60)
        result = triangulate_rays(
            [_ray_through_point(model, flange_a, point), _ray_through_point(model, flange_b, point)]
        )
        assert result.point_mm == pytest.approx(point, abs=0.5)
        assert result.ray_count == 2
        assert result.max_residual_mm == pytest.approx(0.0, abs=1e-3)
        assert result.rms_mm == pytest.approx(0.0, abs=1e-3)
        assert result.condition_number < 1e4
        # 光心平面距离 178mm（dx=140/dy=110），横向基线 = 扣除视向分量后的投影，
        # 介于平面距离的 95%~100%（几乎竖直俯视、少量倾斜）
        assert 170.0 <= result.lateral_baseline_mm <= 178.0
        assert result.parallax_deg > 1.0

    @pytest.mark.parametrize("contact_z_m", [ANCHOR_TOUCH - 0.055, ANCHOR_TOUCH, ANCHOR_TOUCH + 0.025])
    def test_three_rays_recover_various_heights(self, contact_z_m):
        """不同接触高度的顶面中心都能恢复——高度是自由维，与顶面尺寸无关。"""
        model = synthetic_model()
        point = _world_point(OBS_XY[0] + 0.12, OBS_XY[1] - 0.06, contact_z_m)
        flanges = [
            (OBS_XY[0] - 0.07, OBS_XY[1] - 0.06, 0.60),
            (OBS_XY[0] + 0.07, OBS_XY[1] + 0.02, 0.61),
            (OBS_XY[0], OBS_XY[1] + 0.09, 0.59),
        ]
        rays = [_ray_through_point(model, flange, point) for flange in flanges]
        result = triangulate_rays(rays)
        assert result.point_mm == pytest.approx(point, abs=0.5)
        assert result.ray_count == 3

    def test_collinear_duplicate_rays_rejected(self):
        origin = np.array([0.0, 0.0, 0.0])
        direction = np.array([0.0, 0.0, -1.0])
        ray = Ray3D(origin_mm=origin, direction=direction)
        with pytest.raises(TriangulationError):
            triangulate_rays([ray, ray])

    def test_single_ray_rejected(self):
        with pytest.raises(TriangulationError):
            triangulate_rays([Ray3D(origin_mm=np.zeros(3), direction=np.array([0.0, 0.0, -1.0]))])

    def test_residuals_reported_per_ray(self):
        # 两条正交射线交于原点，第三条偏置 5mm：联合点残差非零且逐帧输出
        ray_a = Ray3D(origin_mm=np.array([100.0, 0.0, 0.0]), direction=np.array([-1.0, 0.0, 0.0]))
        ray_b = Ray3D(origin_mm=np.array([0.0, 100.0, 0.0]), direction=np.array([0.0, -1.0, 0.0]))
        ray_c = Ray3D(origin_mm=np.array([0.0, 0.0, 50.0]), direction=np.array([0.0, 0.0871557, -0.9961947]))
        result = triangulate_rays([ray_a, ray_b, ray_c])
        assert len(result.residual_mm) == 3
        assert result.max_residual_mm > 0.0

    def test_joint_solve_is_not_pairwise_z_average(self):
        """联合最小二乘 ≠ 各帧对 Z 的简单平均（决议 11：禁止帧对平均）。"""
        model = synthetic_model()
        point = _world_point(OBS_XY[0] + 0.10, OBS_XY[1], ANCHOR_TOUCH - 0.04)
        flanges = [
            (OBS_XY[0] - 0.07, OBS_XY[1] - 0.06, 0.60),
            (OBS_XY[0] + 0.07, OBS_XY[1] + 0.06, 0.60),
            (OBS_XY[0], OBS_XY[1] + 0.09, 0.60),
        ]
        # 第三帧观测带 2mm 竖直扰动（模拟单帧中心噪声）
        perturbed = point + np.array([0.0, 0.0, 2.0])
        rays = [_ray_through_point(model, flanges[0], point), _ray_through_point(model, flanges[1], point)]
        rays.append(_ray_through_point(model, flanges[2], perturbed))
        joint = triangulate_rays(rays)
        pair_ab = triangulate_rays(rays[:2]).point_mm
        pair_ac = triangulate_rays([rays[0], rays[2]]).point_mm
        pair_bc = triangulate_rays([rays[1], rays[2]]).point_mm
        naive_mean_z = float(np.mean([pair_ab[2], pair_ac[2], pair_bc[2]]))
        assert joint.point_mm[2] != pytest.approx(naive_mean_z, abs=1e-9)

    def test_lateral_baseline_and_parallax_from_hand_geometry(self):
        """解析几何：两条已知射线的横向基线与视差角有闭式真值。"""
        ray_a = Ray3D(origin_mm=np.array([0.0, 0.0, 0.0]), direction=np.array([0.0, 0.0, -1.0]))
        ray_b = Ray3D(origin_mm=np.array([120.0, 0.0, -30.0]), direction=np.array([0.0, 0.3, -0.9539392]))
        result = triangulate_rays([ray_a, ray_b])
        assert result.lateral_baseline_mm == pytest.approx(120.0, abs=1e-6)
        # 视差角 = 两方向夹角 = atan(0.3 / 0.9539392)
        import math

        assert result.parallax_deg == pytest.approx(math.degrees(math.atan2(0.3, 0.9539392)), abs=1e-4)


class TestReprojectContactPoint:
    """接触坐标三维点重投影：与 world_to_pixel 同链（质量评估的预测端）。"""

    def test_reprojection_consistent_with_plane_semantics(self):
        model = synthetic_model()
        capture_pose = flange_pose(OBS_XY[0] + 0.05, OBS_XY[1] - 0.03, 0.61)
        x_mm, y_mm, plane_touch_z = 150.0, -60.0, ANCHOR_TOUCH - 0.02
        predicted = model.reproject_contact_point(capture_pose, np.array([x_mm, y_mm, plane_touch_z * 1000.0]))
        via_plane = model.world_to_pixel(x_mm, y_mm, capture_pose=capture_pose, plane_touch_z=plane_touch_z)
        assert predicted == pytest.approx(via_plane, abs=1e-6)

    def test_roundtrip_ray_then_reproject(self):
        """完整闭环：世界点 → oracle 像素 → 射线三角化 → 重投影回同一像素。"""
        model = synthetic_model()
        point = _world_point(OBS_XY[0] + 0.16, OBS_XY[1] + 0.03, ANCHOR_TOUCH - 0.06)
        flanges = [
            (OBS_XY[0] - 0.08, OBS_XY[1] - 0.05, 0.60),
            (OBS_XY[0] + 0.09, OBS_XY[1] + 0.07, 0.60),
        ]
        pixels = [
            project(np.asarray([[point[0] / 1000.0, point[1] / 1000.0, point[2] / 1000.0 - CUP_OFFSET]]), flange)[0]
            for flange in flanges
        ]
        rays = [
            model.pixel_ray_for_contact(flange_pose(*flange), (float(px[0]), float(px[1])))
            for flange, px in zip(flanges, pixels)
        ]
        result = triangulate_rays(rays)
        for flange, raw_px in zip(flanges, pixels):
            predicted = model.reproject_contact_point(flange_pose(*flange), result.point_mm)
            assert predicted == pytest.approx((float(raw_px[0]), float(raw_px[1])), abs=2.0)


def test_contact_height_and_physical_height_conversion():
    """接触高度 = 物理高度 + 法兰→杯尖竖直偏移（方案 §2.1 语义的数值锚）。"""
    model = synthetic_model()
    # 锚定块顶物理高 0.20，接触高度 = 0.20 + CUP_OFFSET
    assert model.anchor_touch_z == pytest.approx(0.20 + CUP_OFFSET)
