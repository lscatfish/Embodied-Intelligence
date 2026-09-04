# SPDX-License-Identifier: Apache-2.0
"""观察采图入口测试（issue #1333 方案 §4）：capture_observation / detect_observation。

夹具策略：fake FrameSource 只伪造采图 I/O（合成图落盘并计数），fake
DetectionService 子类只伪造像素检测（返回投影 oracle 生成的自洽候选），
相机模型/平面语义/槽线融合/朝向闸全部走生产链路。
"""

from __future__ import annotations

import math
from pathlib import Path

import cv2
import numpy as np
import pytest

# tests/vision 同目录测试设施（prepend import 模式）
from camera_model_testkit import (
    ANCHOR_TOUCH,
    TABLE_TOUCH,
    consistent_detection,
    flange_pose,
    publish_synthetic_model,
)

from embodied_agent.camera.store import CameraModelStore
from embodied_agent.vision.models import ObservationSite
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detection_service import DetectionService
from embodied_agent.vision.service import VisionService
from robot_protocol.colors import to_en
from robot_protocol.pose import RobotPose

# ─── 观察点先验 ───

BLOCK_SITE = ObservationSite(
    site_id="obs_block",
    waypoint="source_area_obs",
    priority=10,
    enabled=True,
    candidate_roles=("block_area",),
)
TRAY_SITE = ObservationSite(
    site_id="obs_tray",
    waypoint="target_area_obs",
    priority=20,
    enabled=True,
    candidate_roles=("tray_area",),
)


class FakeFrameSource:
    """采图替身：把合成图写入临时目录并返回路径，记录 capture 调用次数。"""

    backend_name = "fake"

    def __init__(self, image_path: Path):
        self.image_path = image_path
        self.capture_calls = 0

    @property
    def is_connected(self) -> bool:
        return True

    async def capture(self) -> str:
        self.capture_calls += 1
        return str(self.image_path)

    async def probe(self) -> bool:
        return True

    def set_image_dir(self, image_dir: str) -> None:
        pass

    async def close(self) -> None:
        pass


class FakeDetection(DetectionService):
    """检测替身：detect_multi 返回按世界坐标投影 oracle 生成的自洽候选。

    只伪造检测 I/O 边界（把给定世界位置的色块"检出来"）；颜色档案策略入参
    透传不解释，槽线融合与解算数学全部走生产实现。
    """

    def __init__(self, worlds: dict[str, tuple[float, float]], plane_touch_z: float):
        super().__init__(color_profiles=ColorProfileStore())
        self._worlds = worlds
        self._plane_touch_z = plane_touch_z

    def detect_multi(self, image, colors, waypoint=None, *, policy=None):
        pose = flange_pose()
        results = {}
        for color in colors:
            world = self._worlds.get(to_en(color))
            dets = (
                [consistent_detection(world, color=to_en(color), plane_touch_z=self._plane_touch_z, pose=pose)]
                if world is not None
                else []
            )
            results[color] = (dets, "default")
        return results


def _synthetic_image(path: Path, slots_px: list[tuple[float, float]] | None = None) -> None:
    """白底合成图：可选在每个槽像素位置画三层同心黑框（供槽线检测消费）。"""
    img = np.full((960, 1280, 3), 255, np.uint8)
    for cx, cy in slots_px or []:
        for half in (46, 60, 74):
            cv2.rectangle(img, (int(cx - half), int(cy - half)), (int(cx + half), int(cy + half)), (0, 0, 0), 4)
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img)


SLOT_FLOOR = ANCHOR_TOUCH - 0.03  # 与 publish_synthetic_model 缺省槽底存档一致


def _make_service(tmp_path, detection: DetectionService):
    """合成模型 store + 注入检测替身的 OpenCV 后端 + fake 采图源。"""
    store = CameraModelStore(Path(tmp_path) / "camera_model.json")
    publish_synthetic_model(store)
    backend = OpenCVDetectBackend.load_all(store, detection=detection)
    frame_path = Path(tmp_path) / "images" / "00_obs.jpeg"
    source = FakeFrameSource(frame_path)
    service = VisionService(None, backend, frame_source=source)
    return service, source


# ─── capture_observation：唯一采图入口 ───


class TestCaptureObservation:
    @pytest.mark.asyncio
    async def test_block_site_returns_nine_color_snapshot(self, tmp_path):
        """物块观察点：九色候选非空（含 candidate_id）、快照字段完整、采图恰好一次。"""
        worlds = {"RED": (0.42, -0.22), "CYAN": (0.48, -0.18), "PINK": (0.36, -0.26), "BROWN": (0.44, -0.30)}
        service, source = _make_service(tmp_path, FakeDetection(worlds, TABLE_TOUCH))
        _synthetic_image(source.image_path)

        snapshot = await service.capture_observation(
            site=BLOCK_SITE,
            stage="assembly_bootstrap",
            capture_pose=flange_pose(),
            session_id="sess-1",
            snapshot_revision=1,
        )

        assert source.capture_calls == 1
        assert snapshot.session_id == "sess-1"
        assert snapshot.snapshot_revision == 1
        assert snapshot.site_id == BLOCK_SITE.site_id
        assert snapshot.waypoint == BLOCK_SITE.waypoint
        assert snapshot.stage == "assembly_bootstrap"
        assert snapshot.image_path == str(source.image_path)
        assert snapshot.capture_pose == flange_pose()
        assert snapshot.captured_at
        # 九色口径：总决赛新增三色（青/粉/棕）都在候选里
        assert {det.color for det in snapshot.color_candidates} >= {"RED", "CYAN", "PINK", "BROWN"}
        # 托盘点管线不跑：无槽观测
        assert snapshot.tray_slots == ()
        # 快照只携带原始证据（candidate_id 由 detect_observation 单点生成）
        assert all(det.candidate_id for det in snapshot.color_candidates)
        assert snapshot.task_card_precheck is None

    @pytest.mark.asyncio
    async def test_tray_site_runs_six_colors_and_fuses_slot_lines(self, tmp_path):
        """托盘观察点：只跑六色槽档案色；槽线命中 → direct_line，未命中 → direct_color。"""
        pose = flange_pose()
        # 槽底平面上的两块：RED（带同心黑框 → 槽线支持）、YELLOW（无框 → 纯颜色）
        red_candidate = consistent_detection((0.44, -0.20), color="RED", plane_touch_z=SLOT_FLOOR, pose=pose)
        service, source = _make_service(
            tmp_path, FakeDetection({"RED": (0.44, -0.20), "YELLOW": (0.52, -0.22)}, SLOT_FLOOR)
        )
        _synthetic_image(source.image_path, slots_px=[red_candidate.center_px])

        snapshot = await service.capture_observation(
            site=TRAY_SITE,
            stage="assembly_bootstrap",
            capture_pose=pose,
            session_id="sess-1",
            snapshot_revision=2,
        )

        # 托盘点现跑九色（替身只检出提供的 RED/YELLOW）：进候选的仍是这两色
        assert {det.color for det in snapshot.color_candidates} == {"RED", "YELLOW"}
        slots = {slot.color: slot for slot in snapshot.tray_slots}
        assert set(slots) == {"RED", "YELLOW"}

        red_slot = slots["RED"]
        assert red_slot.slot_id == "T_RED"
        assert red_slot.source == "direct_line"
        assert red_slot.line_quality is not None and red_slot.line_quality > 0.0
        assert red_slot.visible is True
        # 槽线方向（正交同心框 → mod 90 规范角 0 附近）替代颜色候选角
        assert abs(red_slot.frame_angle_deg) < 5.0
        # 中心解算：颜色候选中心（槽底平面）恢复投影 oracle 的世界位置到毫米级
        assert red_slot.center_xy_m[0] == pytest.approx(0.44, abs=2e-3)
        assert red_slot.center_xy_m[1] == pytest.approx(-0.20, abs=2e-3)

        yellow_slot = slots["YELLOW"]
        assert yellow_slot.slot_id == "T_YELLOW"
        assert yellow_slot.source == "direct_color"
        assert yellow_slot.line_quality is None
        assert yellow_slot.visible is True
        assert yellow_slot.center_xy_m[0] == pytest.approx(0.52, abs=2e-3)
        assert yellow_slot.center_xy_m[1] == pytest.approx(-0.22, abs=2e-3)

    @pytest.mark.asyncio
    async def test_tray_site_cyan_candidate_enters_tray_slots(self, tmp_path):
        """托盘点也检九色：青/粉/棕候选经槽底平面解算进 tray_slots——T_CYAN 式
        缝键、source=direct_color（形态合法但永不匹配六槽基线，归类层按独立方块解释）。"""
        pose = flange_pose()
        service, source = _make_service(tmp_path, FakeDetection({"CYAN": (0.48, -0.18)}, SLOT_FLOOR))
        _synthetic_image(source.image_path)

        snapshot = await service.capture_observation(
            site=TRAY_SITE,
            stage="assembly_bootstrap",
            capture_pose=pose,
            session_id="sess-1",
            snapshot_revision=2,
        )

        assert {det.color for det in snapshot.color_candidates} == {"CYAN"}
        slots = {slot.slot_id: slot for slot in snapshot.tray_slots}
        assert set(slots) == {"T_CYAN"}
        cyan = slots["T_CYAN"]
        assert cyan.color == "CYAN"
        assert cyan.source == "direct_color"
        assert cyan.line_quality is None
        assert cyan.visible is True
        assert cyan.center_xy_m[0] == pytest.approx(0.48, abs=2e-3)
        assert cyan.center_xy_m[1] == pytest.approx(-0.18, abs=2e-3)


# ─── detect_observation：不再次采图 ───


class TestDetectObservation:
    @pytest.mark.asyncio
    async def test_detect_observation_does_not_capture_again(self, tmp_path):
        """对已有快照重跑检测：FrameSource 零调用，颜色候选重算成功且原快照不可变。"""
        service, source = _make_service(tmp_path, FakeDetection({"GREEN": (0.40, -0.24)}, TABLE_TOUCH))
        _synthetic_image(source.image_path)

        snapshot = await service.capture_observation(
            site=BLOCK_SITE, stage="probe", capture_pose=flange_pose(), session_id="sess-2", snapshot_revision=1
        )
        assert source.capture_calls == 1

        redetected = await service.detect_observation(snapshot, site=BLOCK_SITE)
        assert source.capture_calls == 1  # 不再次采图
        assert redetected is not snapshot
        assert {det.color for det in redetected.color_candidates} == {"GREEN"}

    @pytest.mark.asyncio
    async def test_detect_observation_requires_pose_guard(self, tmp_path):
        """拍照朝向偏离标定基准 >1°：拒绝解算（ObservationPoseMismatchError）。"""
        from embodied_agent.vision.opencv.backend import ObservationPoseMismatchError

        service, source = _make_service(tmp_path, FakeDetection({"GREEN": (0.40, -0.24)}, TABLE_TOUCH))
        _synthetic_image(source.image_path)

        # 绕 X 轴 20° 的拍照朝向（基准为 testkit 合成安装角）
        half = math.radians(10)
        tilted = RobotPose(0.30, -0.25, 0.60, math.cos(half), math.sin(half), 0.0, 0.0)
        with pytest.raises(ObservationPoseMismatchError):
            await service.capture_observation(
                site=BLOCK_SITE, stage="probe", capture_pose=tilted, session_id="sess-3", snapshot_revision=1
            )
        # 守卫在解算前、采图后：图已采、快照未产出
        assert source.capture_calls == 1
