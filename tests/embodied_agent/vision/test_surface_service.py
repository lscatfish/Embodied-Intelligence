# SPDX-License-Identifier: Apache-2.0
"""等高任务几何 L1：VisionService 表面接口（issue #1813 工包 C）。

fake 只伪造表面检测 I/O（脚本逐帧返回预设批次）；层判别/足迹/复检门走生产
数学真实计算，像素观测经 camera_model_testkit 投影 oracle 生成。
"""

from __future__ import annotations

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
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.camera.model import GlobalCameraModel  # noqa: E402
from embodied_agent.camera.store import PlaneArchives, StoredCameraModel  # noqa: E402
from embodied_agent.vision.models import VisionObject  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend, OpenCVDetectionBatch  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy  # noqa: E402
from embodied_agent.vision.service import VisionService  # noqa: E402
from embodied_agent.vision.surface_geometry import (  # noqa: E402
    GeometryChangedError,
    ObservationSurface,
    OriginReference,
    SupportFootprint,
    SurfaceMeasurement,
    project_footprint,
    stack_target,
)
from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402

# 锚定台面口径（2026-09-25）：块高 = anchor − 台面；盘面 = 台面 + 托盘厚度 0.05
SUPPORT_TOP = ANCHOR_TOUCH - 0.03 + 0.05 + 0.03  # 承载块顶（盘面 + 块高）
TABLE_TOUCH = ANCHOR_TOUCH - 0.03
SLOT_TOUCH = TABLE_TOUCH + 0.05
BLOCK_HEIGHT = ANCHOR_TOUCH - TABLE_TOUCH

_FINGERPRINT = "fp-surface-service-l0"


def _stored(archives: PlaneArchives | None = PlaneArchives(slot_floor_touch_z=SLOT_TOUCH, table_touch_z=TABLE_TOUCH)):
    return StoredCameraModel(
        model=GlobalCameraModel.calibrate(
            synthetic_tiers(),
            reference_pose=flange_pose(),
            anchor_touch_z=ANCHOR_TOUCH,
            focal_px=FOCAL,
            image_size=(WIDTH, HEIGHT),
        ),
        plane_archives=archives,
        calibrated_at="",
        revision_id="r",
        content_sha256="c",
        fingerprint=_FINGERPRINT,
    )


class ScriptedSurfaceBackend(OpenCVDetectBackend):
    """脚本表面检测 fake：逐帧返回预设 (objects, detections)；伪造指纹与模型快照。

    default_detections：DEFAULT_ONLY 受控回退（issue #1891）的脚本像素序列——
    detect_sync 被覆写为按序弹出，回退方法（detect_on_surface_default_prior）
    的解算与位置先验过滤仍走生产真实逻辑。

    prior_detections：段 2 位置先验档（#1890）的脚本像素序列，覆写
    _detect_prior_sync 按序弹出——世界尺寸门与位置门仍走生产真实逻辑。
    """

    detection = None  # 类属性遮蔽父类 property：实例可直接赋值（原位检查共用真实检测服务）

    def __init__(
        self,
        frames: list[tuple[list, list]],
        stored: StoredCameraModel | None = None,
        default_detections: list[list[dict]] | None = None,
        prior_detections: list[list[dict]] | None = None,
    ):
        self._frames = list(frames)
        self._stored = stored if stored is not None else _stored()
        # _detection 供父类内部（_solve_batch 的 color_profiles 取用链）；
        # detection 实例属性供原位检查（backend.detection）——两者同一实例
        service = DetectionService()
        self._detection = service
        self.detection = service
        self.calls = 0
        self.surfaces: list[str] = []
        self.default_detections = list(default_detections or [])
        self.prior_detections = list(prior_detections or [])

    def detect_sync(self, path: str, color: str, waypoint: str | None = None, *, policy=None) -> list[dict]:
        if policy is SearchPolicy.DEFAULT_ONLY:
            return self.default_detections.pop(0) if self.default_detections else []
        return super().detect_sync(path, color, waypoint, policy=policy)

    def _detect_prior_sync(self, path: str, color: str, waypoint: str) -> list[dict]:
        return self.prior_detections.pop(0) if self.prior_detections else []

    def stored_model(self):
        return self._stored

    def fingerprint(self):
        return self._stored.fingerprint if self._stored is not None else None

    def swap_fingerprint(self, fingerprint: str) -> None:
        """测试旋钮：模拟热更新换版（新 revision 指纹）。"""
        self._stored = StoredCameraModel(
            model=self._stored.model,
            plane_archives=self._stored.plane_archives,
            calibrated_at="",
            revision_id="r2",
            content_sha256="c2",
            fingerprint=fingerprint,
        )

    async def detect_on_surface(self, color, waypoint, capture_pose, *, geometry, surface):
        self.calls += 1
        self.surfaces.append(surface.value)
        objects, detections = self._frames.pop(0) if self._frames else ([], [])
        return OpenCVDetectionBatch(
            objects=list(objects),
            detections=list(detections),
            image_path=f"/fake/surface{self.calls}.jpg",
            plane=surface.value,
        )


def _service(backend) -> VisionService:
    return VisionService(None, backend)


def _detection_at(world_xy, surface: ObservationSurface, geometry, *, size_mm=30.0):
    """与 geometry 自洽的像素检测（投影 oracle）+ 同源 VisionObject。"""
    det = consistent_detection(world_xy, plane_touch_z=geometry.contact_z(surface), size_mm=size_mm)
    obj = VisionObject(
        x=world_xy[0],
        y=world_xy[1],
        z=geometry.contact_z(surface),
        angle=0.0,
        capture_pose=flange_pose(),
    )
    return obj, det


class TestGeometrySnapshot:
    """快照冻结与校验。"""

    def test_snapshot_builds_task_geometry(self):
        backend = ScriptedSurfaceBackend([])
        geometry = _service(backend).geometry_snapshot()
        assert geometry.fingerprint == _FINGERPRINT
        # 锚定台面口径：SUPPORT = 盘面 + 块高 = 台面 + 槽高 + 块高（不再回到 anchor）
        assert geometry.contact_z(ObservationSurface.SUPPORT_BLOCK) == pytest.approx(SUPPORT_TOP)
        assert geometry.contact_z(ObservationSurface.SOURCE_BLOCK) == pytest.approx(ANCHOR_TOUCH)

    def test_snapshot_rejects_missing_archives(self):
        backend = ScriptedSurfaceBackend([], stored=_stored(archives=None))
        with pytest.raises(ValueError, match="平面存档缺失"):
            _service(backend).geometry_snapshot()

    def test_validate_geometry_detects_version_change(self):
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        service.validate_geometry(geometry)  # 一致：通过
        backend._stored = _stored()  # 换版（新对象同指纹）——指纹一致仍通过
        service.validate_geometry(geometry)
        backend._stored = StoredCameraModel(  # 新指纹
            model=backend._stored.model,
            plane_archives=backend._stored.plane_archives,
            calibrated_at="",
            revision_id="r2",
            content_sha256="c2",
            fingerprint="fp-changed",
        )
        with pytest.raises(GeometryChangedError):
            service.validate_geometry(geometry)

    def test_surface_tasks_available(self):
        assert _service(ScriptedSurfaceBackend([])).surface_tasks_available() is True
        assert _service(ScriptedSurfaceBackend([], stored=_stored(archives=None))).surface_tasks_available() is False


class TestFindBlockOnSurface:
    """表面定位：消歧、ambiguous、SLOT 拒绝。"""

    def test_slot_surface_rejected(self):
        backend = ScriptedSurfaceBackend([])
        with pytest.raises(ValueError, match="SLOT"):
            svc = _service(backend)
            import asyncio

            asyncio.run(
                svc.find_block_on_surface(
                    EN_RED,
                    flange_pose(),
                    waypoint=SOURCE_AREA_OBS,
                    geometry=svc.geometry_snapshot(),
                    surface=ObservationSurface.SLOT,
                )
            )

    @pytest.mark.asyncio
    async def test_single_candidate_selected(self):
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.42, -0.28), ObservationSurface.SOURCE_BLOCK, geometry)
        backend._frames = [([obj], [det])]

        result = await service.find_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
        )
        assert result.selected is not None
        assert result.selected.x == pytest.approx(0.42)
        assert result.selected.color == "红"  # 包装为业务对象
        assert result.selection_reason == "first_available"
        assert result.plane == "source_block"
        assert result.image_path == "/fake/surface1.jpg"

    @pytest.mark.asyncio
    async def test_multiple_candidates_without_hint_ambiguous(self):
        """多候选且无 hint：不用任意第一项，返回 ambiguous。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj_a, det_a = _detection_at((0.42, -0.28), ObservationSurface.SOURCE_BLOCK, geometry)
        obj_b, det_b = _detection_at((0.38, -0.22), ObservationSurface.SOURCE_BLOCK, geometry)
        backend._frames = [([obj_a, obj_b], [det_a, det_b])]

        result = await service.find_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
        )
        assert result.selected is None
        assert result.selection_reason == "ambiguous"
        assert all(candidate.reason == "ambiguous" for candidate in result.candidates)

    @pytest.mark.asyncio
    async def test_multiple_candidates_with_hint_pick_nearest(self):
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj_a, det_a = _detection_at((0.42, -0.28), ObservationSurface.SOURCE_BLOCK, geometry)
        obj_b, det_b = _detection_at((0.38, -0.22), ObservationSurface.SOURCE_BLOCK, geometry)
        backend._frames = [([obj_a, obj_b], [det_a, det_b])]

        result = await service.find_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
            hint_xy=(0.39, -0.23),
        )
        assert result.selected is not None
        assert (result.selected.x, result.selected.y) == pytest.approx((0.38, -0.22), abs=0.001)


class TestMeasureBlockOnSurface:
    """表面测量：最近点、双帧复核、层判别、复检门。"""

    @pytest.mark.asyncio
    async def test_within_gates_returns_success(self):
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.45, 0.15), ObservationSurface.STACK_TOP, geometry)
        support_det = consistent_detection(
            (0.45, 0.15), plane_touch_z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK)
        )
        support = SupportFootprint(
            corners_xy_m=project_footprint(
                support_det["corners_px"],
                capture_pose=flange_pose(),
                geometry=geometry,
                surface=ObservationSurface.SUPPORT_BLOCK,
            ),
            angle_deg=0.0,
        )
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=(0.45, 0.15),
            support=support,
        )
        assert isinstance(measurement, SurfaceMeasurement)
        assert measurement.failure is None
        assert measurement.assessment.status == "confirmed"
        assert measurement.distance_m == pytest.approx(0.0, abs=0.001)
        assert measurement.angle_delta_deg == pytest.approx(0.0, abs=1.0)

    @pytest.mark.asyncio
    async def test_wrong_layer_candidate_only_diagnosed_not_failed(self):
        """候选实际在槽面层（错层）：层判别只作诊断证据，不再记失败（2026-09-24 裁决）。

        位置在门内即判成功——「块是否落在期望位」由位置门裁决；层判别结论仍
        完整保留在 assessment（可回溯），但不参与 failure。
        """
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        slot_det = consistent_detection((0.45, 0.15), plane_touch_z=SLOT_TOUCH)  # 槽面实体
        obj = VisionObject(x=0.45, y=0.15, z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK), angle=0.0)
        backend._frames = [([obj], [slot_det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure is None  # 层判别不再是失败判据
        assert measurement.selected is not None  # 观测保留（结构化理由在 assessment）
        assert measurement.assessment.status == "layer_unresolved"
        assert measurement.assessment.reason == "期望层边长超门"

    @pytest.mark.asyncio
    async def test_wrong_layer_candidate_far_from_expected_fails_on_position(self):
        """错层候选 + 远离期望位：由位置门记 position_out_of_tolerance。

        这是层判别退出失败判据后的兜底事实来源——同色槽位印刷被当成块时落在
        别处（实机步骤块色与托盘色恒不同色，印刷别名必隔至少一个槽距）。
        """
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        slot_det = consistent_detection((0.53, 0.15), plane_touch_z=SLOT_TOUCH)
        obj = VisionObject(x=0.53, y=0.15, z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK), angle=0.0)
        backend._frames = [([obj], [slot_det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure == "position_out_of_tolerance"
        assert measurement.distance_m == pytest.approx(0.08, abs=0.002)

    @pytest.mark.asyncio
    async def test_center_error_within_gate_passes(self):
        """中心误差 3mm < 门 20mm：复检通过。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.453, 0.15), ObservationSurface.STACK_TOP, geometry)
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure is None
        assert measurement.distance_m == pytest.approx(0.003, abs=0.001)

    @pytest.mark.asyncio
    async def test_center_error_13mm_band_now_passes(self):
        """中心误差 13mm（10~20mm 带）：2026-09-27 赛前夜裁决自 10mm 放宽到
        20mm 后属门内——实测落点散布 <2mm，本带只在异常时出现，取不误杀好步。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.463, 0.15), ObservationSurface.STACK_TOP, geometry)
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure is None
        assert measurement.distance_m == pytest.approx(0.013, abs=0.001)

    @pytest.mark.asyncio
    async def test_center_error_over_gate_fails(self):
        """中心误差 25mm > 门 20mm：必须报失败（槽距 85mm 级错位仍被拦）。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.475, 0.15), ObservationSurface.STACK_TOP, geometry)
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure == "position_out_of_tolerance"
        assert measurement.distance_m == pytest.approx(0.025, abs=0.001)

    @pytest.mark.asyncio
    async def test_support_angle_delta_over_gate_fails(self):
        """上层块角与承载角差 20° > 15° 门（2026-09-24 自 2° 放宽）：复检失败。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.45, 0.15), ObservationSurface.STACK_TOP, geometry)
        obj.angle = 20.0
        support_det = consistent_detection(
            (0.45, 0.15), plane_touch_z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK)
        )
        support = SupportFootprint(
            corners_xy_m=project_footprint(
                support_det["corners_px"],
                capture_pose=flange_pose(),
                geometry=geometry,
                surface=ObservationSurface.SUPPORT_BLOCK,
            ),
            angle_deg=0.0,
        )
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=(0.45, 0.15),
            support=support,
        )
        assert measurement.failure == "angle_out_of_tolerance"
        assert measurement.angle_delta_deg == pytest.approx(20.0, abs=1.0)

    @pytest.mark.asyncio
    async def test_tray_recheck_angle_within_gate_passes(self):
        """入槽复检角度门（issue #1892）：块复检角与槽建档角差 ≤2° → 通过并记录差值。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.45, 0.15), ObservationSurface.SUPPORT_BLOCK, geometry)
        obj.angle = 3.5
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
            reference_angle_deg=3.0,
        )
        assert measurement.failure is None
        assert measurement.angle_delta_deg == pytest.approx(0.5, abs=1e-9)

    @pytest.mark.asyncio
    async def test_tray_recheck_angle_over_gate_fails(self):
        """入槽复检角度门（issue #1892 现场重现）：槽 +20° 块 +0.76° → 差 19.24° 超门拦下。

        2026-09-21 22:26 轮六块物理扭转 +3.0~+4.1° 静默通过复检，即因入槽侧
        此前无角度门；2026-09-24 现场裁决把角门从 2° 放宽到 15°（与位置门同级，
        2° 卡在实测噪声 2.7~4.2° 上等于随机停机，ADR 0030 下歪块本就记完成）。
        本测试锁「角门仍然存在且字面量分立」，不再锁 3° 级扭转被拦。
        """
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.45, 0.15), ObservationSurface.SUPPORT_BLOCK, geometry)
        obj.angle = 0.76
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
            reference_angle_deg=20.0,
        )
        assert measurement.failure == "angle_out_of_tolerance"  # ADR 0030：角度门分立字面值
        assert measurement.angle_delta_deg == pytest.approx(-19.24, abs=1e-9)

    @pytest.mark.asyncio
    async def test_tray_recheck_small_twist_passes_under_15_deg_gate(self):
        """3° 级物理扭转在 15° 门下放行（ADR 0030：歪块角度超门才拦，位置门另判）。

        2026-09-24 现场实测角度差 2.7~4.2° 全被 2° 门当失败停机的反例；
        放宽后同量级扭转不再制造失败。
        """
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.45, 0.15), ObservationSurface.SUPPORT_BLOCK, geometry)
        obj.angle = 0.76
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
            reference_angle_deg=2.98,
        )
        assert measurement.failure is None
        assert measurement.angle_delta_deg == pytest.approx(-2.22, abs=1e-9)

    @pytest.mark.asyncio
    async def test_out_of_support_footprint_fails(self):
        """上层块四角越出承载足迹（>8mm 容差）：越界失败（中心仍对齐）。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.45, 0.15), ObservationSurface.STACK_TOP, geometry)
        # 承载足迹注入数据取小方形（10mm）：30mm 上层块四角必然越界、中心仍对齐
        support = SupportFootprint(
            corners_xy_m=(
                (0.445, 0.145),
                (0.455, 0.145),
                (0.455, 0.155),
                (0.445, 0.155),
            ),
            angle_deg=0.0,
        )
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=(0.45, 0.15),
            support=support,
        )
        assert measurement.failure == "out_of_footprint"

    @pytest.mark.asyncio
    async def test_stack_offset_5mm_within_margin_passes(self):
        """28mm 块叠 30mm 承载、中心偏差 5mm：测量噪声量级（2026-09-28 仿真实测
        相对噪声 3.5mm）不判失败——旧 1mm 门预算仅 2mm 必然误杀好步。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        # 中心偏 5mm 的 28mm 上层块：角最远伸出 5+14-15 = 4mm，在 8mm 容差内
        obj, det = _detection_at((0.455, 0.15), ObservationSurface.STACK_TOP, geometry, size_mm=28.0)
        support = SupportFootprint(
            corners_xy_m=(
                (0.435, 0.135),
                (0.465, 0.135),
                (0.465, 0.165),
                (0.435, 0.165),
            ),
            angle_deg=0.0,
        )
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=(0.45, 0.15),
            support=support,
        )
        assert measurement.failure is None

    @pytest.mark.asyncio
    async def test_both_frames_empty_is_not_detected(self):
        backend = ScriptedSurfaceBackend([([], []), ([], [])])
        service = _service(backend)
        geometry = service.geometry_snapshot()

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
            expected_xy=(0.42, -0.28),
        )
        assert measurement.failure == "not_detected"
        assert measurement.selected is None
        assert backend.calls == 2


class TestDefaultPriorFallback:
    """空检出受控回退（issue #1891）：档案链空 → 默认阈值同帧复检，
    expected±20mm 唯一候选才采纳；远候选/多候选维持 not_detected。"""

    @pytest.mark.asyncio
    async def test_fallback_rescues_empty_detection(self):
        """档案链空检出 + 默认阈值恰有期望位近旁唯一候选 → 复检经回退通过。

        场景锚定 22:08 现场（青块叠放 S 崩塌漏检→halted）：回退命中即免恢复链。"""
        backend = ScriptedSurfaceBackend(
            [([], [])],
            default_detections=[[consistent_detection((0.453, 0.15), plane_touch_z=SUPPORT_TOP)]],
        )
        service = _service(backend)
        geometry = service.geometry_snapshot()

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure is None
        assert measurement.selected is not None
        assert measurement.fallback == "default_prior"
        assert measurement.distance_m == pytest.approx(0.003, abs=0.001)
        assert backend.calls == 1  # 未触发重拍：同帧回退直接闭环

    @pytest.mark.asyncio
    async def test_far_candidate_adopted_then_position_gate_fails(self):
        """默认域候选离期望 60mm（如异位同色托盘，#1889 场景）：ADR 0030-4 所见
        优先——先验位置不再否决，唯一候选采纳后由位置门如实判 position_out_of_tolerance
        （记 failed 不停机），不再以 not_detected 隐匿送进携带检查。"""
        backend = ScriptedSurfaceBackend(
            [([], [])],
            default_detections=[[consistent_detection((0.51, 0.15), plane_touch_z=SUPPORT_TOP)]],
        )
        service = _service(backend)
        geometry = service.geometry_snapshot()

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure == "position_out_of_tolerance"
        assert measurement.selected is not None
        assert measurement.fallback == "default_prior"
        assert backend.calls == 1

    @pytest.mark.asyncio
    async def test_ambiguous_near_candidates_rejected(self):
        """期望±20mm 内两个默认域候选：唯一性门不满足 → 不猜，维持 not_detected。"""
        backend = ScriptedSurfaceBackend(
            [([], []), ([], [])],
            default_detections=[
                [
                    consistent_detection((0.45, 0.15), plane_touch_z=SUPPORT_TOP),
                    consistent_detection((0.462, 0.15), plane_touch_z=SUPPORT_TOP),
                ]
            ],
        )
        service = _service(backend)
        geometry = service.geometry_snapshot()

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure == "not_detected"
        assert measurement.fallback is None

    @pytest.mark.asyncio
    async def test_prior_segment_rescues_side_face_merged_block(self):
        """段 2（profile_prior，#1890 棕块案例）：默认域也救不了时，档案范围放宽
        aspect 的位置先验档 + 世界尺寸门兜住「顶面+同宽侧面」粘连块。"""
        backend = ScriptedSurfaceBackend(
            [([], [])],
            prior_detections=[[consistent_detection((0.453, 0.15), plane_touch_z=SUPPORT_TOP)]],
        )
        service = _service(backend)
        geometry = service.geometry_snapshot()

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure is None
        assert measurement.selected is not None
        assert measurement.fallback == "profile_prior"
        assert measurement.distance_m == pytest.approx(0.003, abs=0.001)

    @pytest.mark.asyncio
    async def test_prior_segment_world_size_gate_rejects(self):
        """段 2 世界尺寸门：角点解算平均边长超块边长 ±25%（45mm > 37.5mm）即拒，
        维持 not_detected——拦截多块粘连长条。"""
        backend = ScriptedSurfaceBackend(
            [([], []), ([], [])],
            prior_detections=[[consistent_detection((0.453, 0.15), plane_touch_z=SUPPORT_TOP, size_mm=45.0)]],
        )
        service = _service(backend)
        geometry = service.geometry_snapshot()

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure == "not_detected"
        assert measurement.fallback is None

    @pytest.mark.asyncio
    async def test_normal_detection_has_no_fallback_marker(self):
        """档案链正常命中的测量不带回退标记（来源可追溯）。"""
        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        obj, det = _detection_at((0.45, 0.15), ObservationSurface.SUPPORT_BLOCK, geometry)
        backend._frames = [([obj], [det])]

        measurement = await service.measure_block_on_surface(
            EN_RED,
            flange_pose(),
            waypoint=SOURCE_AREA_OBS,
            geometry=geometry,
            surface=ObservationSurface.SUPPORT_BLOCK,
            expected_xy=(0.45, 0.15),
        )
        assert measurement.failure is None
        assert measurement.fallback is None


class TestBuildStackTarget:
    """服务层叠放目标组装（委托纯层单点）。"""

    def test_build_stack_target_via_service(self):
        from embodied_agent.vision.models import BlockObject

        backend = ScriptedSurfaceBackend([])
        service = _service(backend)
        geometry = service.geometry_snapshot()
        support = BlockObject(
            x=0.45,
            y=0.15,
            z=geometry.contact_z(ObservationSurface.SUPPORT_BLOCK),
            angle=0.0,
            color="红",
            capture_pose=flange_pose(),
        )
        target = service.build_stack_target(support, geometry=geometry)
        assert target.z == pytest.approx(geometry.contact_z(ObservationSurface.STACK_TOP))
        assert target == stack_target(support, geometry)


class TestVmBackendSurfaceRejection:
    """VM 后端（非 OpenCV）：表面接口明确报错，不做能力伪装。"""

    @pytest.mark.asyncio
    async def test_vm_backend_rejected(self):
        class VmLikeBackend:
            async def detect(self, color, waypoint, capture_pose, *, plane=None):
                return []

            def reload(self):
                pass

            def remove(self):
                pass

        service = VisionService(None, VmLikeBackend())
        assert service.surface_tasks_available() is False
        with pytest.raises(RuntimeError, match="OpenCV"):
            service.geometry_snapshot()
        with pytest.raises(ValueError, match="SLOT"):
            await service.find_block_on_surface(
                "红",
                flange_pose(),
                waypoint=SOURCE_AREA_OBS,
                geometry=None,
                surface=ObservationSurface.SLOT,
            )


class MiniFrameSource:
    """单帧采图 fake（inspect 编排测试用）：写一张图返回路径，on_capture 可换版。"""

    backend_name = "mini"

    def __init__(self, image, tmp_path, on_capture=None):
        self._image = image
        self._dir = tmp_path
        self._on_capture = on_capture
        self.captures = 0

    @property
    def is_connected(self) -> bool:
        return True

    async def capture(self) -> str:
        self.captures += 1
        if self._on_capture is not None:
            self._on_capture()
        path = self._dir / "00_inspect.jpeg"
        cv2.imwrite(str(path), self._image)
        return str(path)

    async def probe(self) -> bool:
        return True

    def set_image_dir(self, image_dir: str) -> None:
        pass

    async def close(self) -> None:
        pass


class TestInspectSourceOriginService:
    """原位检查服务编排：采图 → 指纹闸 → 算法卸载；场景语义由 test_origin_inspection 锁。"""

    def _service(self, tmp_path, image, *, on_capture=None, stored=None):

        backend = ScriptedSurfaceBackend([], stored=stored or _stored())
        frame = MiniFrameSource(image, tmp_path, on_capture=on_capture)
        service = VisionService(None, backend, frame_source=frame)
        return service, backend, frame

    @pytest.mark.asyncio
    async def test_empty_origin_via_service(self, tmp_path):
        """采图 → 算法 → empty（与 test_origin_inspection 场景同真值）。"""
        from test_origin_inspection import make_reference, scene_image

        service, backend, frame = self._service(tmp_path, scene_image())
        geometry = service.geometry_snapshot()
        reference = make_reference(tmp_path)
        reference = OriginReference(
            image_path=reference.image_path,
            capture_pose=reference.capture_pose,
            color=reference.color,
            center_xy_m=reference.center_xy_m,
            angle_deg=reference.angle_deg,
            corners_px=reference.corners_px,
            geometry_fingerprint=geometry.fingerprint,
        )
        inspection = await service.inspect_source_origin(reference, flange_pose(), waypoint="", geometry=geometry)
        assert inspection.state == "empty"
        assert frame.captures == 1

    @pytest.mark.asyncio
    async def test_reference_from_other_geometry_rejected(self, tmp_path):
        from test_origin_inspection import make_reference, scene_image

        service, _backend, _frame = self._service(tmp_path, scene_image())
        geometry = service.geometry_snapshot()
        reference = make_reference(tmp_path)  # 基准指纹来自另一几何
        with pytest.raises(GeometryChangedError, match="不同版"):
            await service.inspect_source_origin(reference, flange_pose(), waypoint="", geometry=geometry)

    @pytest.mark.asyncio
    async def test_geometry_swap_during_capture_discards(self, tmp_path):
        """采图中途换版：弃帧报 GeometryChangedError，不发布比对结论。"""
        from test_origin_inspection import make_reference, scene_image

        service, backend, frame = self._service(
            tmp_path,
            scene_image(),
            on_capture=lambda: backend.__setattr__(
                "_stored",
                StoredCameraModel(
                    model=backend.stored_model().model,
                    plane_archives=backend.stored_model().plane_archives,
                    calibrated_at="",
                    revision_id="r2",
                    content_sha256="c2",
                    fingerprint="fp-swapped",
                ),
            ),
        )
        geometry = service.geometry_snapshot()
        reference = make_reference(tmp_path)
        reference = OriginReference(
            image_path=reference.image_path,
            capture_pose=reference.capture_pose,
            color=reference.color,
            center_xy_m=reference.center_xy_m,
            angle_deg=reference.angle_deg,
            corners_px=reference.corners_px,
            geometry_fingerprint=geometry.fingerprint,
        )
        with pytest.raises(GeometryChangedError):
            await service.inspect_source_origin(reference, flange_pose(), waypoint="", geometry=geometry)
        assert frame.captures == 1


class TestSurfaceEvidencePolicyInjection:
    """评审修复 SP2/S1（issue #1813）：层判别证据门经 VisionService 构造注入。"""

    @pytest.mark.asyncio
    async def test_injected_evidence_policy_changes_assessment_not_verdict(self):
        """同一干净观测：默认门 confirmed；注入 1e-6 严格门 → 诊断层改判，但不产生失败。

        检测角点系统偏差（1~3.5mm）的现场校准通道仍由此注入——改动的是层判别
        结论（诊断证据），不是失败判定（2026-09-24 起层判别不参与 failure）。
        """
        from embodied_agent.vision.surface_geometry import SurfaceEvidencePolicy

        async def measure(evidence_policy):
            backend = ScriptedSurfaceBackend([])
            inner = VisionService(None, backend, surface_evidence_policy=evidence_policy)
            geometry = inner.geometry_snapshot()
            obj, det = _detection_at((0.45, 0.15), ObservationSurface.STACK_TOP, geometry)
            backend._frames = [([obj], [det])]
            return await inner.measure_block_on_surface(
                EN_RED,
                flange_pose(),
                waypoint=SOURCE_AREA_OBS,
                geometry=geometry,
                surface=ObservationSurface.STACK_TOP,
                expected_xy=(0.45, 0.15),
            )

        default_result = await measure(None)
        assert default_result.failure is None  # 缺省 = SurfaceEvidencePolicy() 行为不变
        assert default_result.assessment.status == "confirmed"

        strict_result = await measure(SurfaceEvidencePolicy(max_edge_error_m=1e-6))
        assert strict_result.failure is None  # 层判别不再是失败判据
        assert strict_result.assessment.status == "layer_unresolved"
