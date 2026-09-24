# SPDX-License-Identifier: Apache-2.0
"""原位/携带检查 L2（issue #1813 工包 C）：合成 HSV+投影场景图行为验证。

场景物理真值经 camera_model_testkit 投影 oracle 独立生成（块/卡片的世界位置
→ 像素），expected 全部来自场景真值；生产检查算法真实跑（真实 Lab 统计/
连通域/候选检测），无渲染环境替代真实渲染图（真实渲染归 G 包）。
"""

from __future__ import annotations

from dataclasses import replace

import cv2
import numpy as np
import pytest

pytest.importorskip("cv2")

from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    CUP_OFFSET,
    FOCAL,
    HEIGHT,
    WIDTH,
    consistent_detection,
    flange_pose,
    project,
    synthetic_tiers,
)
from color_testkit import EN_RED  # noqa: E402

from embodied_agent.camera.model import GlobalCameraModel  # noqa: E402
from embodied_agent.camera.store import PlaneArchives, StoredCameraModel  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService  # noqa: E402
from embodied_agent.vision.opencv.origin_inspection import (  # noqa: E402
    inspect_carried_block,
    inspect_source_origin,
)
from embodied_agent.vision.surface_geometry import (  # noqa: E402
    CarriedObservationFrame,
    OriginReference,
    TaskGeometry,
    build_task_geometry,
)

# 锚定台面口径（2026-09-25）：块高 = anchor − 台面；盘面 = 台面 + 托盘厚度 0.05
SLOT_TOUCH = ANCHOR_TOUCH - 0.03 + 0.05
TABLE_TOUCH = ANCHOR_TOUCH - 0.03
BLOCK_HEIGHT = ANCHOR_TOUCH - TABLE_TOUCH
SOURCE_TOP = TABLE_TOUCH + BLOCK_HEIGHT

RED_BGR = (0, 0, 220)
YELLOW_BGR = (0, 200, 200)
GRAY_BACKGROUND = (120, 120, 120)

ORIGIN_WORLD = (0.42, -0.28)  # 原位块中心（场景真值）
BASE_POSE = flange_pose()


def _geometry() -> TaskGeometry:
    return build_task_geometry(
        StoredCameraModel(
            model=GlobalCameraModel.calibrate(
                synthetic_tiers(),
                reference_pose=BASE_POSE,
                anchor_touch_z=ANCHOR_TOUCH,
                focal_px=FOCAL,
                image_size=(WIDTH, HEIGHT),
            ),
            plane_archives=PlaneArchives(slot_floor_touch_z=SLOT_TOUCH, table_touch_z=TABLE_TOUCH),
            calibrated_at="",
            revision_id="r",
            content_sha256="c",
            fingerprint="fp-origin-l2",
        )
    )


GEOMETRY = _geometry()
# waypoint="" 时无档案可查（等价默认阈值），颜色档案目录不参与本测试
DETECTION = DetectionService()


def block_pixels(world_xy, *, pose=BASE_POSE, size_mm=30.0, plane_touch_z=SOURCE_TOP, angle_deg=0.0):
    """世界方块四角像素（投影 oracle，场景真值；angle_deg 为世界系旋转）。"""
    return consistent_detection(world_xy, plane_touch_z=plane_touch_z, pose=pose, size_mm=size_mm, angle_deg=angle_deg)[
        "corners_px"
    ]


def scene_image(
    *,
    blocks=(),  # [(world_xy, size_mm, bgr)] 或 [(world_xy, size_mm, bgr, angle_deg)]
    pose=BASE_POSE,
    background=GRAY_BACKGROUND,
    light=1.0,
    cards=(),  # [(center_xy, width_m, height_m, bgr)]：轴对齐世界矩形覆盖物（台面 T 平面）
    plane_touch_z=SOURCE_TOP,
):
    """合成台面场景图（物理真值：块/卡片均按投影 oracle 落像素）。"""
    img = np.full((HEIGHT, WIDTH, 3), background, dtype=np.uint8)
    geometry = GEOMETRY
    table_z = geometry.table_touch_z_m
    for block_spec in blocks:
        world_xy, size_mm, bgr = block_spec[:3]
        angle_deg = block_spec[3] if len(block_spec) > 3 else 0.0
        box = np.array(
            [
                (round(p[0]), round(p[1]))
                for p in block_pixels(
                    world_xy, pose=pose, size_mm=size_mm, plane_touch_z=plane_touch_z, angle_deg=angle_deg
                )
            ],
            dtype=np.int32,
        )
        cv2.fillPoly(img, [box], bgr)
    for center_xy, width_m, height_m, bgr in cards:
        corners = []
        # 卡片与 blocks 分支同走 testkit 投影 oracle（cv2 独立实现，DIST_TRUE 畸变域
        # = 检测真实消费域，不依赖被测生产模型）；世界米坐标，台面物理 z = 接触高度
        # − 杯尖偏移（CUP_OFFSET 语义同 consistent_detection 的 plane_touch_z 换算）
        card_z = table_z - CUP_OFFSET
        for du, dv in ((-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5)):
            world_m = np.array([[center_xy[0] + du * width_m, center_xy[1] + dv * height_m, card_z]])
            u, v = project(world_m, (pose.x, pose.y, pose.z))[0]
            corners.append((round(float(u)), round(float(v))))
        cv2.fillPoly(img, [np.array(corners, dtype=np.int32)], bgr)
    if light != 1.0:
        img = np.clip(img.astype(np.float32) * light, 0, 255).astype(np.uint8)
    return img


def make_reference(tmp_path, *, pose=BASE_POSE) -> OriginReference:
    """抓取前基准：原位红块图 + 同源 OriginReference（轮廓来自真实检测，与生产
    build_origin_reference 同源——两侧规格比较携带同一检测系统偏差）。"""
    path = tmp_path / "00_reference.jpeg"
    cv2.imwrite(str(path), scene_image(blocks=[(ORIGIN_WORLD, 30.0, RED_BGR)], pose=pose))
    detected = DETECTION.find_candidates(cv2.imread(str(path)), "")
    origin_candidates = [c for c in detected if c["guessed_color"] == EN_RED]
    assert origin_candidates, "基准帧未检出原位红块（场景生成异常）"
    corners = origin_candidates[0]["corners_px"]
    return OriginReference(
        image_path=str(path),
        capture_pose=pose,
        color="红",
        center_xy_m=ORIGIN_WORLD,
        angle_deg=0.0,
        corners_px=tuple((float(p[0]), float(p[1])) for p in corners),
        geometry_fingerprint=GEOMETRY.fingerprint,
    )


def write_current(tmp_path, image, index: int = 1) -> str:
    path = tmp_path / f"00_current_{index:02d}.jpeg"
    cv2.imwrite(str(path), image)
    return str(path)


def inspect(tmp_path, current_image, *, reference=None, pose=BASE_POSE):
    return inspect_source_origin(
        reference=reference or make_reference(tmp_path),
        current_image_path=current_image,
        capture_pose=pose,
        waypoint="",
        geometry=GEOMETRY,
        detection=DETECTION,
    )


class TestOriginInspectionScenarios:
    """原位检查场景矩阵（expected 来自独立场景物理真值）。"""

    def test_empty_origin_after_pickup(self, tmp_path):
        """背景可见空原位：正面背景证据充分 → empty（视觉层；最终 empty 由调用方结合携带检查）。"""
        current = write_current(tmp_path, scene_image())
        inspection = inspect(tmp_path, current)
        assert inspection.state == "empty"
        assert inspection.geometry_fingerprint == GEOMETRY.fingerprint

    def test_original_block_still_present(self, tmp_path):
        """原块仍在原位（原色原规格原位）→ original_present。"""
        current = write_current(tmp_path, scene_image(blocks=[(ORIGIN_WORLD, 30.0, RED_BGR)]))
        inspection = inspect(tmp_path, current)
        assert inspection.state == "original_present"

    def test_original_present_across_camera_shift(self, tmp_path):
        """相机平移后原块仍在：按当前真实位姿重投影 ROI 仍命中 → original_present。"""
        pose = replace(BASE_POSE, x=BASE_POSE.x + 0.01, y=BASE_POSE.y - 0.006)
        reference = make_reference(tmp_path)
        current = write_current(tmp_path, scene_image(blocks=[(ORIGIN_WORLD, 30.0, RED_BGR)], pose=pose))
        inspection = inspect(tmp_path, current, reference=reference, pose=pose)
        assert inspection.state == "original_present"

    def test_foreign_block_occupies_origin(self, tmp_path):
        """异色块占用原位 → blocked。"""
        current = write_current(tmp_path, scene_image(blocks=[(ORIGIN_WORLD, 30.0, YELLOW_BGR)]))
        inspection = inspect(tmp_path, current)
        assert inspection.state == "blocked"
        assert "占用" in inspection.reason

    def test_grey_occluder_blocks_origin(self, tmp_path):
        """灰色遮挡物盖住原位（九色无检出）→ 连续非背景区域 → blocked。"""
        occluder = ((ORIGIN_WORLD[0] + 0.004, ORIGIN_WORLD[1]), 30.0, (90, 90, 90))
        current = write_current(tmp_path, scene_image(blocks=[occluder]))
        inspection = inspect(tmp_path, current)
        assert inspection.state == "blocked"
        assert "连续非背景" in inspection.reason

    def test_task_card_across_origin_is_inconclusive(self, tmp_path):
        """白任务卡盖过原位（含环带）：背景证据被污染 → unknown（不伪造 empty）。"""
        card = (ORIGIN_WORLD, 0.040, 0.040, (240, 240, 240))
        current = write_current(tmp_path, scene_image(cards=[card]))
        inspection = inspect(tmp_path, current)
        assert inspection.state in ("unknown", "blocked")
        assert inspection.state != "empty"

    def test_moderate_lighting_change_normalized_to_empty(self, tmp_path):
        """中等光照变化（全图 ×0.85）：先按环带中位差归一化再比较 → empty。"""
        current = write_current(tmp_path, scene_image(light=0.85))
        inspection = inspect(tmp_path, current)
        assert inspection.state == "empty"

    def test_severe_lighting_change_is_unknown(self, tmp_path):
        """光照大变（全图 ×0.4）：环带中位差超闸 → unknown（不伪造 empty）。"""
        current = write_current(tmp_path, scene_image(light=0.4))
        inspection = inspect(tmp_path, current)
        assert inspection.state == "unknown"
        assert "光照大变" in inspection.reason

    def test_roi_out_of_view_is_unknown(self, tmp_path):
        """相机大幅平移使原位区域越出当前帧 → unknown。"""
        pose = replace(BASE_POSE, x=BASE_POSE.x + 0.28, y=BASE_POSE.y + 0.05)
        reference = make_reference(tmp_path)
        current = write_current(tmp_path, scene_image(pose=pose))
        inspection = inspect(tmp_path, current, reference=reference, pose=pose)
        assert inspection.state == "unknown"
        assert "越出当前帧视野" in inspection.reason

    def test_reference_image_missing_is_unknown(self, tmp_path):
        """基准图像不可读：结构化理由（unknown），不抛。"""
        reference = make_reference(tmp_path)
        broken = OriginReference(
            image_path=str(tmp_path / "00_gone.jpeg"),
            capture_pose=reference.capture_pose,
            color=reference.color,
            center_xy_m=reference.center_xy_m,
            angle_deg=reference.angle_deg,
            corners_px=reference.corners_px,
            geometry_fingerprint=reference.geometry_fingerprint,
        )
        current = write_current(tmp_path, scene_image())
        inspection = inspect(tmp_path, current, reference=broken)
        assert inspection.state == "unknown"
        assert "不可读" in inspection.reason

    def test_current_image_missing_raises(self, tmp_path):
        """当前帧不可读（I/O 故障）：抛 FileNotFoundError。"""
        with pytest.raises(FileNotFoundError):
            inspect(tmp_path, str(tmp_path / "00_never.jpeg"))


class TestCarriedInspectionScenarios:
    """携带检查场景矩阵（基线点 = 同姿态横向平移的观察位）。"""

    def _frames(self, tmp_path, *, block_a_world, block_b_world, pose_b, index=10):
        img_a = scene_image(blocks=[(block_a_world, 30.0, RED_BGR)] if block_a_world else ())
        img_b = scene_image(blocks=[(block_b_world, 30.0, RED_BGR)] if block_b_world else (), pose=pose_b)
        path_a = write_current(tmp_path, img_a, index)
        path_b = write_current(tmp_path, img_b, index + 1)
        return (
            CarriedObservationFrame(image_path=path_a, capture_pose=BASE_POSE, waypoint=""),
            CarriedObservationFrame(image_path=path_b, capture_pose=pose_b, waypoint=""),
        )

    def _inspect(self, tmp_path, frames):
        return inspect_carried_block(
            EN_RED,
            frames,
            geometry=GEOMETRY,
            detection=DETECTION,
        )

    def test_carried_block_pixel_invariant(self, tmp_path):
        """随工具的块：世界位置随基线平移（相对相机静止）→ 像素保持 → carried。"""
        pose_b = replace(BASE_POSE, x=BASE_POSE.x + 0.03)
        frames = self._frames(
            tmp_path,
            block_a_world=ORIGIN_WORLD,
            block_b_world=(ORIGIN_WORLD[0] + 0.03, ORIGIN_WORLD[1]),
            pose_b=pose_b,
        )
        inspection = self._inspect(tmp_path, frames)
        assert inspection.state == "carried"
        assert inspection.image_paths == (frames[0].image_path, frames[1].image_path)

    def test_table_block_shifts_by_model(self, tmp_path):
        """台面块：世界位置固定，像素按几何模型随基线变化 → not_carried（放下位置证据）。"""
        pose_b = replace(BASE_POSE, x=BASE_POSE.x + 0.03)
        frames = self._frames(tmp_path, block_a_world=ORIGIN_WORLD, block_b_world=ORIGIN_WORLD, pose_b=pose_b)
        inspection = self._inspect(tmp_path, frames)
        assert inspection.state == "not_carried"

    def test_insufficient_baseline_unknown(self, tmp_path):
        """两帧同位置：基线不足，不得假确认 → unknown。"""
        frames = self._frames(
            tmp_path, block_a_world=ORIGIN_WORLD, block_b_world=ORIGIN_WORLD, pose_b=BASE_POSE, index=20
        )
        inspection = self._inspect(tmp_path, frames)
        assert inspection.state == "unknown"
        assert "基线不足" in inspection.reason

    def test_candidate_lost_in_second_view_unknown(self, tmp_path):
        """第二帧候选出视野：不得假确认 → unknown。"""
        pose_b = replace(BASE_POSE, x=BASE_POSE.x + 0.03)
        frames = self._frames(tmp_path, block_a_world=ORIGIN_WORLD, block_b_world=None, pose_b=pose_b, index=30)
        inspection = self._inspect(tmp_path, frames)
        assert inspection.state == "unknown"

    def test_image_missing_raises(self, tmp_path):
        pose_b = replace(BASE_POSE, x=BASE_POSE.x + 0.03)
        frames = (
            CarriedObservationFrame(image_path=str(tmp_path / "00_none_a.jpeg"), capture_pose=BASE_POSE, waypoint=""),
            CarriedObservationFrame(image_path=str(tmp_path / "00_none_b.jpeg"), capture_pose=pose_b, waypoint=""),
        )
        with pytest.raises(FileNotFoundError):
            self._inspect(tmp_path, frames)


class TestReviewFixesOrigin:
    """评审修复（issue #1813 工包C）：original_present 姿态校验与携带块遮挡场景。"""

    def test_rotated_same_color_block_not_original_present(self, tmp_path):
        """原位同色块被旋转 30°（规格/中心不变）：姿态超门 → 非 original_present。

        勘误规格要求 original_present 须原块"原样"（位置/规格/角度）在位——
        仅中心与边长通过而姿态偏离时判占用（blocked）。
        """
        current = write_current(tmp_path, scene_image(blocks=[(ORIGIN_WORLD, 30.0, RED_BGR, 30.0)]))
        inspection = inspect(tmp_path, current)
        assert inspection.state != "original_present"
        assert inspection.state == "blocked"
        assert "异姿态" in inspection.reason

    def test_rotated_within_gate_still_original_present(self, tmp_path):
        """姿态门内的小旋转（1°）仍是原块在位（门注入初值 2° 的正向锁定）。"""
        current = write_current(tmp_path, scene_image(blocks=[(ORIGIN_WORLD, 30.0, RED_BGR, 1.0)]))
        inspection = inspect(tmp_path, current)
        assert inspection.state == "original_present"

    def test_carried_block_over_origin_is_not_empty(self, tmp_path):
        """携带块遮挡原位 ROI：同色块悬空（随工具、块顶之上 6cm）盖住原位 →
        非 empty（候选占用裁决；悬空块按块顶面解算边长显著偏大 → 异规格占用）。"""
        carried_plane = SOURCE_TOP + 0.06
        current = write_current(
            tmp_path, scene_image(blocks=[(ORIGIN_WORLD, 30.0, RED_BGR)], plane_touch_z=carried_plane)
        )
        inspection = inspect(tmp_path, current)
        assert inspection.state in ("blocked", "unknown")
        assert inspection.state != "empty"
