# SPDX-License-Identifier: Apache-2.0
"""视觉定位详细结果：最终选择与业务消歧必须同源。"""

from __future__ import annotations

import pytest
from camera_model_testkit import build_backend
from color_testkit import ZH_RED

from embodied_agent.vision.models import ColorCandidate, VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend, OpenCVDetectionBatch
from embodied_agent.vision.service import VisionService
from robot_protocol.colors import to_en
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import TARGET_AREA_OBS


class _CandidateBackend(OpenCVDetectBackend):
    """OpenCV 检测后端边界替身：返回真实业务坐标候选，不替代 VisionService 决策。"""

    def __init__(self):
        pass  # 只伪造检测 I/O，不触碰父类构造（store/模型与本测试无关）

    async def detect_with_evidence(self, color, waypoint, capture_pose, *, plane=None):
        objects = [
            VisionObject(x=0.40, y=0.20, z=0.0, angle=1.0, capture_pose=capture_pose),
            VisionObject(x=0.52, y=0.21, z=0.0, angle=2.0, capture_pose=capture_pose),
        ]
        detections = [
            ColorCandidate(
                color=to_en(ZH_RED), center_px=(0.0, 0.0), corners_px=(), area_px=1.0, angle_deg=None, quality=None
            )
        ] * len(objects)
        return OpenCVDetectionBatch(
            objects=objects, detections=detections, image_path="/fake/tray.jpg", plane=plane, capture_pose=capture_pose
        )


@pytest.mark.asyncio
async def test_find_tray_detailed_exposes_same_color_exclusion_and_selected_candidate():
    pose = RobotPose(x=0.3, y=0.1, z=0.2, qw=1.0, qx=0.0, qy=0.0, qz=0.0)
    vision = VisionService(object(), _CandidateBackend())

    # 已放置位置 (0.4, 0.2) 由调用方经 exclude_near 传入（issue #311：视觉不持有任务状态）
    result = await vision.find_tray_detailed(ZH_RED, pose, waypoint=TARGET_AREA_OBS, exclude_near=[(0.4, 0.2)])

    assert result.selected is not None
    assert result.selected.x == pytest.approx(0.52)
    assert result.selection_reason == "first_available"
    assert len(result.candidates) == 2
    assert result.candidates[0].excluded is True
    assert result.candidates[0].reason == "near_placed_object"
    assert result.candidates[0].distance_to_placed_m == pytest.approx(0.0)
    assert result.candidates[1].selected is True

    # 兼容接口必须复用同一个详细决策，不允许另写一套消歧。
    # 排除集由调用方传入后，兼容口径无排除参数，只能在无排除场景比对同一决策路径。
    selected = await vision.find_tray(ZH_RED, pose, waypoint=TARGET_AREA_OBS)
    unfiltered = await vision.find_tray_detailed(ZH_RED, pose, waypoint=TARGET_AREA_OBS)
    assert selected is not None
    assert selected.x == pytest.approx(unfiltered.selected.x)


class _PlainSeamBackend:
    """非 OpenCV 后端缝（DetectBackend Protocol 注入缝）：颜色标定能力不可用。"""

    async def detect(self, color, waypoint, capture_pose, *, plane=None):
        return []

    def reload(self) -> None:
        pass

    def remove(self) -> None:
        pass


def test_color_calibration_available_follows_backend_type(tmp_path):
    """颜色标定可用性判断：OpenCV 后端为 True，非 OpenCV 注入缝为 False（issue #240 保留接口）。"""
    _model_store, backend, _archives = build_backend(tmp_path)
    opencv_vision = VisionService(object(), backend)

    assert opencv_vision.color_calibration_available() is True

    seam_vision = VisionService(object(), _PlainSeamBackend())
    assert seam_vision.color_calibration_available() is False
