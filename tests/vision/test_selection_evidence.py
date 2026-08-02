"""视觉定位详细结果：最终选择与业务消歧必须同源。"""

from __future__ import annotations

import pytest

from embodied_agent.calibration.homography_catalog import HomographyCatalog, LayerDraft, LayerRef, LayerScope
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.models import BlockObject, TrayObject, VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.homography import HomographyModel
from embodied_agent.vision.service import VisionService, WorldState
from embodied_agent.vision.vm_adapter import VmDetectAdapter


class _CandidateBackend:
    """检测后端边界替身：返回真实业务坐标候选，不替代 VisionService 决策。"""

    async def detect(self, color, waypoint, capture_pose, *, layer=None, purpose=None):
        return [
            VisionObject(x=0.40, y=0.20, z=0.0, angle=1.0, capture_pose=capture_pose),
            VisionObject(x=0.52, y=0.21, z=0.0, angle=2.0, capture_pose=capture_pose),
        ]

    def reload(self, waypoint):
        pass

    def remove(self, waypoint):
        pass


@pytest.mark.asyncio
async def test_find_tray_detailed_exposes_same_color_exclusion_and_selected_candidate():
    pose = RobotPose(x=0.3, y=0.1, z=0.2, qw=1.0, qx=0.0, qy=0.0, qz=0.0)
    world = WorldState()
    world.mark_placed(
        BlockObject(x=0.1, y=0.1, color="红", capture_pose=pose),
        TrayObject(x=0.4, y=0.2, color="黄", capture_pose=pose),
        (0.4, 0.2),
    )
    vision = VisionService(object(), _CandidateBackend(), world)

    result = await vision.find_tray_detailed("红", pose, waypoint="target_area_obs")

    assert result.selected is not None
    assert result.selected.x == pytest.approx(0.52)
    assert result.selection_reason == "first_available"
    assert len(result.candidates) == 2
    assert result.candidates[0].excluded is True
    assert result.candidates[0].reason == "near_placed_object"
    assert result.candidates[0].distance_to_placed_m == pytest.approx(0.0)
    assert result.candidates[1].selected is True

    # 兼容接口必须复用同一个详细决策，不允许另写一套消歧。
    selected = await vision.find_tray("红", pose, waypoint="target_area_obs")
    assert selected is not None
    assert selected.x == pytest.approx(result.selected.x)


def test_opencv_readiness_requires_default_layers_and_each_needed_color_profile(tmp_path):
    color_dir = tmp_path / "colors"
    color_dir.mkdir()
    (color_dir / "source_area_obs.json").write_text(
        '{"colors":{"RED":{"samples":[{"ranges":[{"H":[0,10],"S":[80,255],"V":[80,255]}],"area":1000}]}}}',
        encoding="utf-8",
    )
    catalog = HomographyCatalog(tmp_path / "homography")
    catalog.publish(
        LayerDraft(
            LayerRef(LayerScope("source_area_obs"), "default"),
            HomographyModel.from_matrix([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]),
            anchor_z=0.0,
            calibration_pose=RobotPose(x=0.3, y=0.1, z=0.2, qw=1.0),
        )
    )
    backend = OpenCVDetectBackend(
        calibrations=catalog.inventory(),
        catalog=catalog,
        color_profiles=ColorProfileStore(base_dir=color_dir),
    )

    vision = VisionService(object(), backend, WorldState())

    assert vision.color_calibration_available() is True
    items = vision.runtime_readiness(
        {
            "source_area_obs": {"RED", "GREEN"},
            "target_area_obs": {"YELLOW"},
        }
    )

    assert items[0] == {
        "kind": "vision_backend",
        "ok": True,
        "value": "opencv",
        "reason": None,
    }
    assert {item["reason"] for item in items if not item["ok"]} == {
        "color_profile_missing",
        "default_homography_missing",
    }
    assert any(
        item["ok"]
        and item["kind"] == "color_profile"
        and item["waypoint"] == "source_area_obs"
        and item["color"] == "RED"
        for item in items
    )


def test_vm_readiness_explicitly_reports_opencv_required():
    vision = VisionService(object(), VmDetectAdapter(object(), object()), WorldState())

    assert vision.color_calibration_available() is False
    items = vision.runtime_readiness({"source_area_obs": {"RED"}})

    assert items == [
        {
            "kind": "vision_backend",
            "ok": False,
            "value": "vm",
            "reason": "opencv_backend_required",
        }
    ]
