# SPDX-License-Identifier: Apache-2.0
"""等高任务几何纯层 L0（issue #1813 工包 C）：表面高度语义、层判别与足迹数学。

独立 oracle：像素观测全部经 camera_model_testkit 的 cv2 投影生成（不复制生产
投影），几何常数手工闭式计算；无替身、无 I/O（StoredCameraModel 直接构造）。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    FOCAL,
    HEIGHT,
    WIDTH,
    consistent_detection,
    flange_pose,
    synthetic_tiers,
)
from color_testkit import EN_CYAN, EN_RED  # noqa: E402

from embodied_agent.camera.model import GlobalCameraModel  # noqa: E402
from embodied_agent.camera.store import PlaneArchives, StoredCameraModel  # noqa: E402
from embodied_agent.robot.placement.math import PickTarget  # noqa: E402
from embodied_agent.vision.models import BlockObject  # noqa: E402
from embodied_agent.vision.surface_geometry import (  # noqa: E402
    GeometryChangedError,
    ObservationSurface,
    SurfaceEvidencePolicy,
    SurfaceMeasurement,
    TaskGeometry,
    assess_block_surface,
    build_origin_reference,
    build_task_geometry,
    point_in_convex_polygon,
    project_footprint,
    stack_angle_delta_deg,
    stack_target,
    support_footprint,
)

# 场景常数（与 camera_model_testkit 缺省存档同源；锚定台面口径 2026-09-25：
# 块高 = anchor − 台面 = 30mm，盘面 = 台面 + 托盘厚度 0.05）
TABLE_TOUCH = ANCHOR_TOUCH - 0.03
SLOT_TOUCH = TABLE_TOUCH + 0.05
BLOCK_HEIGHT = ANCHOR_TOUCH - TABLE_TOUCH


def _geometry(model: GlobalCameraModel | None = None, fingerprint: str = "fp-surface-l0") -> TaskGeometry:
    """直接构造 TaskGeometry（无 I/O；L0 不经 store 落盘）。"""
    return build_task_geometry(
        StoredCameraModel(
            model=model
            or GlobalCameraModel.calibrate(
                synthetic_tiers(),
                reference_pose=flange_pose(),
                anchor_touch_z=ANCHOR_TOUCH,
                focal_px=FOCAL,
                image_size=(WIDTH, HEIGHT),
            ),
            plane_archives=PlaneArchives(slot_floor_touch_z=SLOT_TOUCH, table_touch_z=TABLE_TOUCH),
            calibrated_at="",
            revision_id="r",
            content_sha256="c",
            fingerprint=fingerprint,
        )
    )


class TestTaskGeometry:
    """contact_z 高度语义与构造校验（闭式 oracle）。"""

    def test_contact_z_four_surfaces(self):
        geometry = _geometry()
        assert geometry.block_height_m == pytest.approx(BLOCK_HEIGHT)
        assert geometry.contact_z(ObservationSurface.SOURCE_BLOCK) == pytest.approx(TABLE_TOUCH + BLOCK_HEIGHT)
        assert geometry.contact_z(ObservationSurface.SLOT) == pytest.approx(SLOT_TOUCH)
        assert geometry.contact_z(ObservationSurface.SUPPORT_BLOCK) == pytest.approx(SLOT_TOUCH + BLOCK_HEIGHT)
        assert geometry.contact_z(ObservationSurface.STACK_TOP) == pytest.approx(SLOT_TOUCH + 2 * BLOCK_HEIGHT)

    def test_build_rejects_missing_archives(self):
        model = GlobalCameraModel.calibrate(
            synthetic_tiers(),
            reference_pose=flange_pose(),
            anchor_touch_z=ANCHOR_TOUCH,
            focal_px=FOCAL,
            image_size=(WIDTH, HEIGHT),
        )
        with pytest.raises(ValueError, match="平面存档缺失"):
            build_task_geometry(
                StoredCameraModel(
                    model=model,
                    plane_archives=None,
                    calibrated_at="",
                    revision_id="r",
                    content_sha256="c",
                    fingerprint="f",
                )
            )
        with pytest.raises(ValueError, match="平面存档缺失"):
            build_task_geometry(
                StoredCameraModel(
                    model=model,
                    plane_archives=PlaneArchives(slot_floor_touch_z=SLOT_TOUCH, table_touch_z=None),
                    calibrated_at="",
                    revision_id="r",
                    content_sha256="c",
                    fingerprint="f",
                )
            )

    def test_build_rejects_nonpositive_height(self):
        model = GlobalCameraModel.calibrate(
            synthetic_tiers(),
            reference_pose=flange_pose(),
            anchor_touch_z=ANCHOR_TOUCH,
            focal_px=FOCAL,
            image_size=(WIDTH, HEIGHT),
        )
        # anchor_touch_z 不高于台面（触摸链数据不自洽——块高判据随锚定台面口径走台面）
        with pytest.raises(ValueError, match="块高非正"):
            build_task_geometry(
                StoredCameraModel(
                    model=model,
                    plane_archives=PlaneArchives(slot_floor_touch_z=SLOT_TOUCH, table_touch_z=ANCHOR_TOUCH + 0.01),
                    calibrated_at="",
                    revision_id="r",
                    content_sha256="c",
                    fingerprint="f",
                )
            )


class TestStackTarget:
    """叠放目标组装：z = 承载顶 + 块高；字段契约校验。"""

    def test_stack_target_z_is_support_top_plus_height(self):
        geometry = _geometry()
        support = BlockObject(
            x=0.45,
            y=0.15,
            z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK),
            angle=12.0,
            color="红",
            capture_pose=flange_pose(),
        )
        target = stack_target(support, geometry)
        assert isinstance(target, PickTarget)
        assert target.x == pytest.approx(0.45)
        assert target.y == pytest.approx(0.15)
        assert target.z == pytest.approx(geometry.contact_z(ObservationSurface.STACK_TOP))
        assert target.angle_deg == pytest.approx(12.0)

    def test_stack_target_press_subtracts_shared_with_place(self):
        """放置下压量（place_press_m）同享叠放：z = 承载顶 + 块高 − press；None = 不减组装照常。"""
        geometry = _geometry()
        support = BlockObject(
            x=0.45,
            y=0.15,
            z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK),
            angle=12.0,
            color="红",
            capture_pose=flange_pose(),
        )
        pressed = stack_target(support, geometry, press_m=0.004)
        assert pressed.z == pytest.approx(geometry.contact_z(ObservationSurface.STACK_TOP) - 0.004)
        unpressed = stack_target(support, geometry, press_m=None)
        assert unpressed.z == pytest.approx(geometry.contact_z(ObservationSurface.STACK_TOP))

    def test_stack_target_rejects_mismatched_support_z(self):
        geometry = _geometry()
        support = BlockObject(x=0.45, y=0.15, z=0.1234, angle=0.0, color="红", capture_pose=flange_pose())
        with pytest.raises(ValueError, match="承载观测"):
            stack_target(support, geometry)


class TestAssessBlockSurface:
    """层判别：投影 oracle 生成期望/错层候选，分数与结论独立断言。"""

    def test_support_block_candidate_confirmed(self):
        geometry = _geometry()
        det = consistent_detection(
            (0.45, 0.15), plane_touch_z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK), size_mm=30.0
        )
        assessment = assess_block_surface(
            det["corners_px"],
            color=EN_RED,
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
        )
        assert assessment.status == "confirmed"
        assert assessment.edge_error_m < 0.0005  # 干净观测：边长恢复在半毫米内
        assert "slot" in assessment.alternative_edge_errors_m  # 六色底层候选与 SLOT 假设比较
        assert assessment.angle_deg == pytest.approx(0.0, abs=1.0)

    def test_stack_top_candidate_confirmed_over_two_alternatives(self):
        geometry = _geometry()
        det = consistent_detection(
            (0.45, 0.15), plane_touch_z=geometry.contact_z(ObservationSurface.STACK_TOP), size_mm=30.0
        )
        assessment = assess_block_surface(
            det["corners_px"],
            color=EN_RED,
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
        )
        assert assessment.status == "confirmed"
        assert set(assessment.alternative_edge_errors_m) == {"slot", "support_block"}

    def test_slot_entity_assessed_as_support_block_is_unresolved(self):
        """槽面印刷实体按底层块顶评估：错层边长超门 → layer_unresolved。"""
        geometry = _geometry()
        det = consistent_detection((0.45, 0.15), plane_touch_z=SLOT_TOUCH, size_mm=30.0)
        assessment = assess_block_surface(
            det["corners_px"],
            color=EN_RED,
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
        )
        assert assessment.status == "layer_unresolved"
        assert assessment.edge_error_m > 0.001

    def test_support_block_entity_assessed_as_stack_top_is_unresolved(self):
        """底层块顶按二层评估：错层边长超门 → layer_unresolved。"""
        geometry = _geometry()
        det = consistent_detection(
            (0.45, 0.15), plane_touch_z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK), size_mm=30.0
        )
        assessment = assess_block_surface(
            det["corners_px"],
            color=EN_RED,
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
        )
        assert assessment.status == "layer_unresolved"

    def test_cyan_source_candidate_uses_own_edge_spec(self):
        """青色（28mm）源区候选按本色校验；青无槽位，SUPPORT_BLOCK 评估无 SLOT 替代。"""
        geometry = _geometry()
        det = consistent_detection(
            (0.42, -0.28), plane_touch_z=geometry.contact_z(ObservationSurface.SOURCE_BLOCK), size_mm=28.0
        )
        source_assessment = assess_block_surface(
            det["corners_px"],
            color=EN_CYAN,
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
        )
        assert source_assessment.status == "confirmed"
        assert source_assessment.alternative_edge_errors_m == {}  # 源区无层间歧义

        support_assessment = assess_block_surface(
            det["corners_px"],
            color=EN_CYAN,
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
        )
        assert support_assessment.status == "layer_unresolved"  # 28mm 块放在块顶假设下边长不符
        assert support_assessment.alternative_edge_errors_m == {}  # 青不在六色槽域，无 SLOT 假设

    def test_policy_gates_are_injectable(self):
        geometry = _geometry()
        det = consistent_detection(
            (0.45, 0.15), plane_touch_z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK), size_mm=30.0
        )
        # 收紧边长闸到 1e-6：干净观测也会被判 unresolved（闸注入生效）
        strict = SurfaceEvidencePolicy(max_edge_error_m=1e-6, min_layer_margin_m=1e-3)
        assessment = assess_block_surface(
            det["corners_px"],
            color=EN_RED,
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            policy=strict,
        )
        assert assessment.status == "layer_unresolved"


class TestFootprintMath:
    """足迹投影、凸多边形包含与角差（闭式 oracle）。"""

    def test_project_footprint_recovers_world_center(self):
        geometry = _geometry()
        world_xy = (0.42, -0.28)
        det = consistent_detection(world_xy, plane_touch_z=geometry.contact_z(ObservationSurface.SOURCE_BLOCK))
        corners = project_footprint(
            det["corners_px"],
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
        )
        center_x = sum(x for x, _ in corners) / 4
        center_y = sum(y for _, y in corners) / 4
        assert (center_x, center_y) == pytest.approx(world_xy, abs=1e-4)

    def test_point_in_convex_polygon_unit_square(self):
        square = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))
        assert point_in_convex_polygon((0.5, 0.5), square)
        assert point_in_convex_polygon((0.0, 0.0), square)  # 边界在内
        assert not point_in_convex_polygon((1.2, 0.5), square)
        assert point_in_convex_polygon((1.0005, 0.5), square, margin_m=0.001)  # 容差内出界
        assert not point_in_convex_polygon((1.005, 0.5), square, margin_m=0.001)
        # 顶点序顺/逆时针等价
        clockwise = tuple(reversed(square))
        assert point_in_convex_polygon((0.5, 0.5), clockwise)
        with pytest.raises(ValueError):
            point_in_convex_polygon((0.5, 0.5), ((0.0, 0.0), (1.0, 1.0)))

    def test_stack_angle_delta_is_mod90(self):
        assert stack_angle_delta_deg(10.0, 8.0) == pytest.approx(2.0)
        assert stack_angle_delta_deg(10.0, 10.0 + 90.0) == pytest.approx(0.0, abs=1e-9)


class TestOriginReferenceAndFootprint:
    """原位基准与承载足迹的字段契约。"""

    def _source_measurement(self, geometry: TaskGeometry) -> SurfaceMeasurement:
        det = consistent_detection((0.42, -0.28), plane_touch_z=geometry.contact_z(ObservationSurface.SOURCE_BLOCK))
        block = BlockObject(
            x=0.42,
            y=-0.28,
            z=geometry.contact_z(ObservationSurface.SOURCE_BLOCK),
            angle=det["angle_deg"],
            color="红",
            capture_pose=flange_pose(),
        )
        return SurfaceMeasurement(
            surface=ObservationSurface.SOURCE_BLOCK,
            selected=block,
            pixel=det,
            image_path="/fake/source.jpeg",
            distance_m=0.0,
            assessment=None,
            failure=None,
        )

    def test_build_origin_reference_fields(self):
        geometry = _geometry()
        reference = build_origin_reference(self._source_measurement(geometry), geometry=geometry)
        assert reference.image_path == "/fake/source.jpeg"
        assert reference.color == "红"
        assert reference.center_xy_m == pytest.approx((0.42, -0.28))
        assert reference.geometry_fingerprint == geometry.fingerprint
        assert len(reference.corners_px) == 4

    def test_build_origin_reference_rejects_failed_source(self):
        geometry = _geometry()
        failed = SurfaceMeasurement(
            surface=ObservationSurface.SOURCE_BLOCK,
            selected=None,
            pixel=None,
            image_path="/fake/empty.jpeg",
            distance_m=None,
            assessment=None,
            failure="not_detected",
        )
        with pytest.raises(ValueError, match="未成功"):
            build_origin_reference(failed, geometry=geometry)

    def test_support_footprint_from_bottom_measurement(self):
        geometry = _geometry()
        det = consistent_detection((0.45, 0.15), plane_touch_z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK))
        measurement = SurfaceMeasurement(
            surface=ObservationSurface.SUPPORT_BLOCK,
            selected=BlockObject(
                x=0.45,
                y=0.15,
                z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK),
                angle=5.0,
                color="红",
                capture_pose=flange_pose(),
            ),
            pixel=det,
            image_path="/fake/bottom.jpeg",
            distance_m=0.001,
            assessment=None,
            failure=None,
        )
        footprint = support_footprint(measurement, geometry=geometry)
        assert len(footprint.corners_xy_m) == 4
        center_x = sum(x for x, _ in footprint.corners_xy_m) / 4
        center_y = sum(y for _, y in footprint.corners_xy_m) / 4
        assert (center_x, center_y) == pytest.approx((0.45, 0.15), abs=1e-4)
        assert footprint.angle_deg == pytest.approx(5.0)
        # 底层四角在自身足迹内（自洽）
        assert all(point_in_convex_polygon(p, footprint.corners_xy_m) for p in footprint.corners_xy_m)
        with pytest.raises(ValueError):
            support_footprint(self._source_measurement(geometry), geometry=geometry)  # 源区测量非承载


class TestSurfaceSolveStability:
    """表面解算稳定性：高度变化/相机平移/畸变关闭下世界 XY 恢复一致。"""

    def test_same_xy_across_surface_heights(self):
        """高度变化而无 XY 变化的同一目标：按对应表面解算，世界 XY 稳定。"""
        geometry = _geometry()
        world_xy = (0.44, 0.12)
        for surface in (
            ObservationSurface.SOURCE_BLOCK,
            ObservationSurface.SUPPORT_BLOCK,
            ObservationSurface.STACK_TOP,
        ):
            det = consistent_detection(world_xy, plane_touch_z=geometry.contact_z(surface))
            corners = project_footprint(
                det["corners_px"], capture_pose=flange_pose(), geometry=geometry, surface=surface
            )
            center = (sum(x for x, _ in corners) / 4, sum(y for _, y in corners) / 4)
            assert center == pytest.approx(world_xy, abs=0.0005), f"{surface} 解算漂移"

    def test_same_xy_across_camera_translation(self):
        """跨相机平移（同姿态纯 XY 移位拍照）：世界 XY 恢复一致。"""
        geometry = _geometry()
        world_xy = (0.44, 0.12)
        contact = geometry.contact_z(ObservationSurface.SOURCE_BLOCK)
        base = flange_pose()
        moved = replace(base, x=base.x + 0.02, y=base.y - 0.01)
        centers = []
        for pose in (base, moved):
            det = consistent_detection(world_xy, plane_touch_z=contact, pose=pose)
            corners = project_footprint(
                det["corners_px"], capture_pose=pose, geometry=geometry, surface=ObservationSurface.SOURCE_BLOCK
            )
            centers.append((sum(x for x, _ in corners) / 4, sum(y for _, y in corners) / 4))
        assert centers[0] == pytest.approx(centers[1], abs=0.0005)

    def test_zero_distortion_model_solves_consistently(self):
        """畸变关闭路径：零畸变观测 + solve_distortion=False 模型，表面解算恢复一致。"""
        import numpy as np

        zero_dist = np.zeros(4, dtype=np.float64)
        model = GlobalCameraModel.calibrate(
            synthetic_tiers(distortion=zero_dist),
            reference_pose=flange_pose(),
            anchor_touch_z=ANCHOR_TOUCH,
            focal_px=FOCAL,
            image_size=(WIDTH, HEIGHT),
            solve_distortion=False,
        )
        geometry = _geometry(model=model)
        world_xy = (0.44, 0.12)
        det = consistent_detection(
            world_xy, plane_touch_z=geometry.contact_z(ObservationSurface.SOURCE_BLOCK), distortion=zero_dist
        )
        corners = project_footprint(
            det["corners_px"],
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
        )
        center = (sum(x for x, _ in corners) / 4, sum(y for _, y in corners) / 4)
        assert center == pytest.approx(world_xy, abs=0.0005)


def test_geometry_changed_error_is_runtime_error():
    assert issubclass(GeometryChangedError, RuntimeError)
