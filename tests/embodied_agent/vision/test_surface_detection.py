# SPDX-License-Identifier: Apache-2.0
"""等高任务几何 L1：backend 表面检测入口与指纹闸（issue #1813 工包 C）。

真实检测链路（合成图像 → ColorDetector → 全局相机模型表面解算），fake 只伪造
采图 I/O（FrameSource 脚本写图）；几何/像素观测经 camera_model_testkit 投影
oracle 生成（L1 纪律：不复刻生产解算数学）。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

pytest.importorskip("cv2")

from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    HEIGHT,
    WIDTH,
    build_backend,
    consistent_detection,
    flange_pose,
    publish_synthetic_model,
)
from color_testkit import EN_RED, EN_YELLOW  # noqa: E402

from embodied_agent.camera.store import CameraModelStore, PlaneArchives  # noqa: E402
from embodied_agent.vision.opencv.backend import (  # noqa: E402
    CalibrationNotReadyError,
    OpenCVDetectBackend,
    OpenCVDetectionBatch,
)
from embodied_agent.vision.surface_geometry import (  # noqa: E402
    GeometryChangedError,
    ObservationSurface,
    build_task_geometry,
)
from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402

# 锚定台面口径（2026-09-25）：块高 = anchor − 台面；盘面 = 台面 + 托盘厚度 0.05
TABLE_TOUCH = ANCHOR_TOUCH - 0.03
SLOT_TOUCH = TABLE_TOUCH + 0.05
BLOCK_HEIGHT = ANCHOR_TOUCH - TABLE_TOUCH
YELLOW_BGR = (0, 200, 200)


def draw_block_image(corners_px, *, block_bgr=(0, 0, 220), background=(40, 40, 40)) -> np.ndarray:
    """在投影角点处绘制方块（与合成模型自洽的像素图）。"""
    img = np.empty((HEIGHT, WIDTH, 3), dtype=np.uint8)
    img[:] = background
    box = np.array([(round(px[0]), round(px[1])) for px in corners_px], dtype=np.int32)
    cv2.fillPoly(img, [box], block_bgr)
    return img


def overlay_block(img: np.ndarray, corners_px, block_bgr) -> np.ndarray:
    """在已有合成图上叠加一个方块。"""
    box = np.array([(round(px[0]), round(px[1])) for px in corners_px], dtype=np.int32)
    cv2.fillPoly(img, [box], block_bgr)
    return img


class ScriptedFrameSource:
    """脚本采图 fake：按脚本逐帧写图返回路径；on_capture 钩子供中途换版注入。"""

    backend_name = "scripted"

    def __init__(self, images: list[np.ndarray], tmp_path: Path, on_capture=None):
        self._images = list(images)
        self._dir = tmp_path
        self._on_capture = on_capture
        self.captures = 0

    @property
    def is_connected(self) -> bool:
        return True

    async def capture(self) -> str:
        index = min(self.captures, len(self._images) - 1)
        self.captures += 1
        if self._on_capture is not None:
            self._on_capture()
        path = self._dir / f"00_scripted_{index:03d}.jpeg"
        cv2.imwrite(str(path), self._images[index])
        return str(path)

    async def probe(self) -> bool:
        return True

    def set_image_dir(self, image_dir: str) -> None:
        pass

    async def close(self) -> None:
        pass


def make_surface_fixture(tmp_path, images, *, on_capture=None, table_touch_z=TABLE_TOUCH):
    """组装 store + backend（合成模型与平面存档，采图 fake 构造注入）+ 冻结几何。"""
    from embodied_agent.vision.opencv.color_profile import ColorProfileStore

    frame_source = ScriptedFrameSource(images, Path(tmp_path), on_capture=on_capture)
    store, backend, _archives = build_backend(
        tmp_path,
        image_dir=str(tmp_path),
        table_touch_z=table_touch_z,
        color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
        frame_source=frame_source,
    )
    geometry = build_task_geometry(store.load())
    return store, backend, geometry, frame_source


class TestDetectOnSurface:
    """表面检测：接触高度语义 + 世界坐标恢复 + plane 字段。"""

    @pytest.mark.asyncio
    async def test_source_block_surface_world_xy(self, tmp_path):
        world_xy = (0.42, -0.28)
        det = consistent_detection(world_xy, plane_touch_z=TABLE_TOUCH + BLOCK_HEIGHT)
        _store, backend, geometry, _src = make_surface_fixture(tmp_path, [draw_block_image(det["corners_px"])])

        batch = await backend.detect_on_surface(
            EN_RED, SOURCE_AREA_OBS, flange_pose(), geometry=geometry, surface=ObservationSurface.SOURCE_BLOCK
        )
        assert isinstance(batch, OpenCVDetectionBatch)
        assert batch.plane == "source_block"
        assert len(batch.objects) == 1
        obj = batch.objects[0]
        assert (obj.x, obj.y) == pytest.approx(world_xy, abs=0.001)
        assert obj.z == pytest.approx(geometry.contact_z(ObservationSurface.SOURCE_BLOCK))
        assert batch.capture_pose == flange_pose()
        assert batch.image_path.endswith(".jpeg")
        assert len(batch.detections) == len(batch.objects)  # 像素/对象一一对齐不变量

    @pytest.mark.asyncio
    async def test_stack_top_surface_uses_second_layer_height(self, tmp_path):
        """二层块顶按 S+2H 解算：世界 XY 恢复、z = STACK_TOP 接触高度。"""
        world_xy = (0.40, -0.20)
        stack_z = SLOT_TOUCH + 2 * BLOCK_HEIGHT
        det = consistent_detection(world_xy, plane_touch_z=stack_z)
        _store, backend, geometry, _src = make_surface_fixture(tmp_path, [draw_block_image(det["corners_px"])])

        batch = await backend.detect_on_surface(
            EN_RED, SOURCE_AREA_OBS, flange_pose(), geometry=geometry, surface=ObservationSurface.STACK_TOP
        )
        obj = batch.objects[0]
        assert (obj.x, obj.y) == pytest.approx(world_xy, abs=0.001)
        assert obj.z == pytest.approx(stack_z)
        assert batch.plane == "stack_top"

    @pytest.mark.asyncio
    async def test_multi_color_surface_single_capture(self, tmp_path):
        """多色表面检测一次拍照共享同帧：各色与单色路径等价。"""
        red_det = consistent_detection((0.42, -0.28), plane_touch_z=TABLE_TOUCH + BLOCK_HEIGHT)
        yellow_det = consistent_detection((0.44, -0.24), plane_touch_z=TABLE_TOUCH + BLOCK_HEIGHT)
        img = overlay_block(draw_block_image(red_det["corners_px"]), yellow_det["corners_px"], YELLOW_BGR)
        _store, backend, geometry, src = make_surface_fixture(tmp_path, [img])

        batches = await backend.detect_colors_on_surface(
            [EN_RED, EN_YELLOW],
            SOURCE_AREA_OBS,
            flange_pose(),
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
        )
        assert src.captures == 1  # 一次 CAPTURE
        assert len(batches[EN_RED].objects) == 1
        assert len(batches[EN_YELLOW].objects) == 1
        assert (batches[EN_RED].objects[0].x, batches[EN_RED].objects[0].y) == pytest.approx((0.42, -0.28), abs=0.001)
        assert (batches[EN_YELLOW].objects[0].x, batches[EN_YELLOW].objects[0].y) == pytest.approx(
            (0.44, -0.24), abs=0.001
        )


class TestGeometryFingerprintGuard:
    """指纹闸：入口换版、采图中途换版都抛 GeometryChangedError（issue #1813）。"""

    @pytest.mark.asyncio
    async def test_stale_geometry_rejected_at_entry(self, tmp_path):
        det = consistent_detection((0.42, -0.28), plane_touch_z=TABLE_TOUCH + BLOCK_HEIGHT)
        store, backend, geometry, _src = make_surface_fixture(tmp_path, [draw_block_image(det["corners_px"])])
        # 冻结后换版（平面存档重写 → 新指纹 → 热更新）
        store.update_plane_archives(PlaneArchives(slot_floor_touch_z=SLOT_TOUCH, table_touch_z=TABLE_TOUCH + 0.001))
        backend.reload()
        with pytest.raises(GeometryChangedError):
            await backend.detect_on_surface(
                EN_RED, SOURCE_AREA_OBS, flange_pose(), geometry=geometry, surface=ObservationSurface.SOURCE_BLOCK
            )

    @pytest.mark.asyncio
    async def test_geometry_changed_during_capture_discards_frame(self, tmp_path):
        """曝光中途换版：即使图已拍到也不发布有效定位，弃帧显式报错。"""
        det = consistent_detection((0.42, -0.28), plane_touch_z=TABLE_TOUCH + BLOCK_HEIGHT)

        state = {}

        def swap_during_capture() -> None:
            state["store"].update_plane_archives(PlaneArchives(slot_floor_touch_z=SLOT_TOUCH, table_touch_z=TABLE_TOUCH + 0.002))
            state["backend"].reload()

        store, backend, geometry, src = make_surface_fixture(
            tmp_path, [draw_block_image(det["corners_px"])], on_capture=swap_during_capture
        )
        state["store"], state["backend"] = store, backend

        with pytest.raises(GeometryChangedError):
            await backend.detect_on_surface(
                EN_RED, SOURCE_AREA_OBS, flange_pose(), geometry=geometry, surface=ObservationSurface.SOURCE_BLOCK
            )
        assert src.captures == 1  # 确已采图（换版发生在曝光之后）


class TestUncalibratedSurface:
    """模型未发布/被移除：表面路径的几何失效语义。"""

    def _isolated(self, tmp_path):
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore

        store = CameraModelStore(tmp_path / "camera_model.json")
        backend = OpenCVDetectBackend.load_all(
            store, image_dir=str(tmp_path), color_profiles=ColorProfileStore(base_dir=tmp_path / "colors")
        )
        return store, backend

    @pytest.mark.asyncio
    async def test_model_removed_after_freeze(self, tmp_path):
        """任务开始后模型整体删除（store discard → 热更新移除）：快照失效。"""
        store, backend = self._isolated(tmp_path)
        publish_synthetic_model(store)
        geometry = build_task_geometry(store.load())
        backend.reload()
        store.discard()
        backend.remove()
        with pytest.raises(GeometryChangedError):
            await backend.detect_on_surface(
                EN_RED, SOURCE_AREA_OBS, flange_pose(), geometry=geometry, surface=ObservationSurface.SOURCE_BLOCK
            )

    @pytest.mark.asyncio
    async def test_no_model_keeps_legacy_uncalibrated_semantics(self, tmp_path):
        """未发布模型：既有 detect 入口语义不变（CalibrationNotReadyError）。"""
        _store, backend = self._isolated(tmp_path)
        with pytest.raises(CalibrationNotReadyError):
            await backend.detect(EN_RED, SOURCE_AREA_OBS, flange_pose())


class TestRealDetectorLayerAssessment:
    """L2 真实检测链路层判别（合成 HSV+投影图 + JPEG 传播，issue #1813）。

    实测（本环境，深灰背景）：检测角点系统偏差使期望层 edge_err ≈1mm
    （形态学开闭 + JPEG 边界羽化，随背景对比度方向幅度变化——浅灰背景
    下可至 ~3.5mm，规格默认门 1mm 是否可达取决于场景/档案质量，policy
    构造注入是现场校准通道）；slot/support 替代假设分数 3.2/5.5mm 稳定
    可辨，层间相对判别不受系统偏差影响。
    """

    POLICY = dict(max_edge_error_m=0.002, min_layer_margin_m=0.001)

    def _assess(self, tmp_path, real_surface, assess_surface, *, world=(0.42, -0.28)):
        import asyncio

        from embodied_agent.vision.surface_geometry import SurfaceEvidencePolicy, assess_block_surface

        contact = {
            ObservationSurface.SOURCE_BLOCK: TABLE_TOUCH + BLOCK_HEIGHT,
            ObservationSurface.SUPPORT_BLOCK: SLOT_TOUCH + BLOCK_HEIGHT,
            ObservationSurface.STACK_TOP: SLOT_TOUCH + 2 * BLOCK_HEIGHT,
            ObservationSurface.SLOT: SLOT_TOUCH,
        }[real_surface]
        det = consistent_detection(world, plane_touch_z=contact)
        image = draw_block_image(det["corners_px"], background=(40, 40, 40))
        _store, backend, geometry, _src = make_surface_fixture(tmp_path, [image])

        async def run():
            return await backend.detect_on_surface(
                EN_RED, SOURCE_AREA_OBS, flange_pose(), geometry=geometry, surface=assess_surface
            )

        batch = asyncio.run(run())
        assert len(batch.detections) == 1
        corners = [(float(p[0]), float(p[1])) for p in batch.detections[0]["corners_px"]]
        assessment = assess_block_surface(
            corners,
            color=EN_RED,
            capture_pose=flange_pose(),
            geometry=geometry,
            surface=assess_surface,
            policy=SurfaceEvidencePolicy(**self.POLICY),
        )
        return assessment, (batch.objects[0].x, batch.objects[0].y)

    def test_support_block_candidate_discriminates_slot(self, tmp_path):
        """底层块候选：slot 替代假设明显更差 → confirmed（防槽面印刷误认）。"""
        surface = ObservationSurface.SUPPORT_BLOCK
        assessment, xy = self._assess(tmp_path, surface, surface)
        assert assessment.status == "confirmed"
        assert xy == pytest.approx((0.42, -0.28), abs=0.001)
        assert assessment.alternative_edge_errors_m["slot"] - assessment.edge_error_m > 0.001

    def test_stack_top_candidate_discriminates_lower_layers(self, tmp_path):
        """二层块候选：slot/support 替代均明显更差 → confirmed（层间透视差可辨）。"""
        surface = ObservationSurface.STACK_TOP
        assessment, xy = self._assess(tmp_path, surface, surface)
        assert assessment.status == "confirmed"
        assert xy == pytest.approx((0.42, -0.28), abs=0.001)
        assert min(assessment.alternative_edge_errors_m.values()) - assessment.edge_error_m > 0.001

    def test_slot_entity_assessed_as_block_is_unresolved(self, tmp_path):
        """槽面实体按底层块评估：slot 替代假设分数更优（margin 拒绝）→ layer_unresolved。

        深灰背景下系统偏差使错层绝对边长差仅 ~1.1mm（不超 2mm 门）——绝对门
        分不出，层判别由 margin 语义正确拒绝（替代假设更合理即不确认），
        不升级成实测高度、不伪造置信度。
        """
        assessment, _xy = self._assess(tmp_path, ObservationSurface.SLOT, ObservationSurface.SUPPORT_BLOCK)
        assert assessment.status == "layer_unresolved"
        assert assessment.alternative_edge_errors_m["slot"] < assessment.edge_error_m
