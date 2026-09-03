# SPDX-License-Identifier: Apache-2.0
"""VisionService 消歧逻辑隔离测试（经 OpenCV 检测后端替身，绝对坐标米）。

验证 _disambiguate 在不同场景下的行为：多候选取最近建图位、全部排除返回 None、
无建图提示取首个、confirm_placed 落槽测量口径、AssemblyWorkspace.reset_game 清空。
建图先验与已放置排除集由调用方经 hint_xy/exclude_near 传入（issue #311）。
VM 检测后端已随 issue #1333 退役——测试装配一律经 OpenCVDetectBackend 子类替身。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from embodied_agent.agent.workspace import AssemblyWorkspace, WorkspaceObject
from embodied_agent.vision.capture import VmFrameSource
from embodied_agent.vision.models import ColorCandidate, VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend, OpenCVDetectionBatch
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm.client import VmClient
from robot_protocol.colors import to_en
from robot_protocol.pose import RobotPose

# 复用 step_testkit 的共享 FakeCompensation（tests/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import FakeCompensation  # noqa: E402
from testkit_data import (  # noqa: E402
    TRAY_PRIORS,
    WAYPOINT_SOURCE_OBS,
    WAYPOINT_TARGET_OBS,
    block_instance_snapshot,
    tray_baseline_snapshot,
)


@pytest.fixture
def world():
    return AssemblyWorkspace(FakeCompensation())


@pytest.fixture
def mock_vm():
    """模拟 VmClient（采图连接替身，AsyncMock）。"""
    vm = AsyncMock(spec=VmClient)
    vm.is_connected = True
    return vm


def _candidate(color_en: str, obj: VisionObject) -> ColorCandidate:
    """与业务对象一一对应的像素候选（对齐不变量 #673：detections[i] ↔ objects[i]）。"""
    return ColorCandidate(
        color=color_en,
        center_px=(0.0, 0.0),
        corners_px=((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)),
        area_px=1.0,
        angle_deg=obj.angle,
        quality=None,
    )


class FakeEvidenceBackend(OpenCVDetectBackend):
    """OpenCV 检测后端替身：按色返回注入的绝对坐标候选（只伪造检测 I/O）。"""

    def __init__(self):
        self.objects_by_color: dict[str, list[VisionObject]] = {}

    async def detect_with_evidence(self, color, waypoint, capture_pose, *, plane=None):
        color_en = to_en(color)
        objects = list(self.objects_by_color.get(color_en, []))
        return OpenCVDetectionBatch(
            objects=objects,
            detections=[_candidate(color_en, obj) for obj in objects],
            image_path="/fake/capture.jpg",
            plane=plane,
            capture_pose=capture_pose,
        )


@pytest.fixture
def backend():
    return FakeEvidenceBackend()


@pytest.fixture
def vision_service(mock_vm, backend):
    return VisionService(vm=mock_vm, backend=backend, frame_source=VmFrameSource(mock_vm))


# 拍照位姿：原点
POSE_ORIGIN = RobotPose(x=0.0, y=0.0, z=0.1, qw=1.0)


def _obj(x_m: float, y_m: float) -> VisionObject:
    """绝对坐标候选（米）。"""
    return VisionObject(x=x_m, y=y_m, angle=0.0)


class TestCloseDelegates:
    @pytest.mark.asyncio
    async def test_close_delegates_to_terminal_vm_close(self, vision_service, mock_vm):
        """运行时关闭必须打断 VisionMaster 挂起事务。"""
        await vision_service.close()

        mock_vm.close.assert_awaited_once_with()


class TestDisambiguateMultipleCandidatesUsesHint:
    """多候选时，取离建图位置最近的。"""

    @pytest.mark.asyncio
    async def test_disambiguate_multiple_candidates_uses_hint(self, vision_service, backend, world):
        # 两个红色方块：绝对 0.1m 与 0.3m
        backend.objects_by_color["RED"] = [_obj(0.3, 0.0), _obj(0.1, 0.0)]
        # 建图提示：B_RED 在 (0.1, 0.0) 附近
        world.record_mapping(WorkspaceObject.block("红"), (0.1, 0.0))

        result = await vision_service.find_block_detailed(
            "红",
            POSE_ORIGIN,
            waypoint=WAYPOINT_SOURCE_OBS,
            hint_xy=world.prior_positions(WorkspaceObject.block("红"))[0],
        )

        # 应选离 (0.1, 0.0) 最近的 obj_near（绝对坐标 0.1m）
        assert result.selected is not None
        assert result.selected.x == pytest.approx(0.1)


class TestDisambiguateAllExcludedReturnsNone:
    """所有检测物体都在已放置位置附近 → 返回 None。"""

    @pytest.mark.asyncio
    async def test_disambiguate_all_excluded_returns_none(self, vision_service, backend, world):
        # 方块绝对坐标 = (0.2, 0.1)
        backend.objects_by_color["RED"] = [_obj(0.2, 0.1)]
        # 已放置位置恰好在 (0.2, 0.1)（阈值 0.02m 内）：基线槽坐标 + CONFIRMED 固连
        world.record_tray_baseline(tray_baseline_snapshot({"T_YELLOW": (0.2, 0.1)}))
        world.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        world.record_block_on_slot(instance_id="B_RED_1", slot_id="T_YELLOW", reason="placement_action")

        result = await vision_service.find_block_detailed(
            "红",
            POSE_ORIGIN,
            waypoint=WAYPOINT_SOURCE_OBS,
            exclude_near=list(world.placed_exclusions()),
        )

        assert result.selected is None


class TestDisambiguateNoHintPicksFirst:
    """无建图提示时，多候选取第一个。"""

    @pytest.mark.asyncio
    async def test_disambiguate_no_hint_picks_first(self, vision_service, backend):
        backend.objects_by_color["RED"] = [_obj(0.1, 0.0), _obj(0.3, 0.0)]

        result = await vision_service.find_block("红", POSE_ORIGIN, waypoint=WAYPOINT_SOURCE_OBS)

        # 无 hint 时保持原顺序，取第一个（绝对坐标 0.1m）
        assert result is not None
        assert result.x == pytest.approx(0.1)


class TestConfirmPlacedBlockVerification:
    """放置复检（issue #273 口径，VM 旧口径已随 #1333 退役）：验证「块落在预期槽位」。

    - 块在预期槽位容差内 → 成功；
    - 块出现在别处（误放邻槽/弹出）→ FAILED（位置真相，不重试）；
    - 块未检出 → 双帧复核皆空才 FAILED（沿用 #193 双帧精神）。
    """

    class _FakeOpenCVBackend(OpenCVDetectBackend):
        """只伪造检测 I/O：detect_colors 返回注入的块对象（不重写业务算法）。"""

        def __init__(self, blocks: dict[str, list[VisionObject]]):
            self._blocks = blocks
            self.calls = 0

        async def detect_colors(self, colors, waypoint, capture_pose, *, plane=None):
            self.calls += 1
            return {
                # detections 与 objects 一一对齐（issue #673 生产接缝：落槽测量携带最近点像素）
                color: SimpleNamespace(
                    objects=list(self._blocks.get(color, [])),
                    detections=[
                        ColorCandidate(
                            color=color, center_px=(0.0, 0.0), corners_px=(), area_px=1.0, angle_deg=None, quality=None
                        )
                    ]
                    * len(self._blocks.get(color, [])),
                    image_path="/fake/recheck.jpg",
                )
                for color in colors
            }

    def _service(self, blocks):
        backend = self._FakeOpenCVBackend(blocks)
        vm = AsyncMock(spec=VmClient)
        return VisionService(vm=vm, backend=backend, frame_source=VmFrameSource(vm)), backend

    @pytest.mark.asyncio
    async def test_block_in_expected_slot_confirms(self):
        block = VisionObject(x=0.472, y=0.401, angle=1.0)
        service, _ = self._service({"红": [block]})

        ok = await service.confirm_placed(
            "黄", POSE_ORIGIN, waypoint=WAYPOINT_TARGET_OBS, block_color="红", expected_xy=TRAY_PRIORS["黄"]
        )

        assert ok is True

    @pytest.mark.asyncio
    async def test_block_elsewhere_is_misplacement(self):
        """块检出在 60mm 外（误放邻槽）→ FAILED，且不重试（位置真相）。"""
        block = VisionObject(x=0.47 + 0.06, y=0.40, angle=1.0)
        service, backend = self._service({"红": [block]})

        ok = await service.confirm_placed(
            "黄", POSE_ORIGIN, waypoint=WAYPOINT_TARGET_OBS, block_color="红", expected_xy=TRAY_PRIORS["黄"]
        )

        assert ok is False
        assert backend.calls == 1

    @pytest.mark.asyncio
    async def test_block_missing_double_frame(self):
        """块两帧皆未检出 → FAILED（单帧漏检不误判，#193 双帧口径沿用）。"""
        service, backend = self._service({})

        ok = await service.confirm_placed(
            "黄", POSE_ORIGIN, waypoint=WAYPOINT_TARGET_OBS, block_color="红", expected_xy=TRAY_PRIORS["黄"]
        )

        assert ok is False
        assert backend.calls == 2

    @pytest.mark.asyncio
    async def test_missing_block_color_or_expected_xy_rejected(self):
        """块色/预期槽位缺失 = 配置错误，显式拒绝（VM 旧口径已删，无回退）。"""
        service, _ = self._service({})

        with pytest.raises(ValueError, match="复检需要块色"):
            await service.confirm_placed("黄", POSE_ORIGIN, waypoint=WAYPOINT_TARGET_OBS)


class TestWorkspaceResetClearsAll:
    """reset_game() 后 placed/placed_positions/mapped 全部清空。"""

    def test_workspace_reset_clears_all(self, world):
        world.record_tray_baseline(tray_baseline_snapshot({"T_YELLOW": (0.3, 0.2)}))
        world.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        world.record_block_on_slot(instance_id="B_RED_1", slot_id="T_YELLOW", reason="placement_action")
        world.record_mapping(WorkspaceObject.block("红"), (0.1, 0.05), frame_angle_deg=5.0)

        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if world.is_tray_occupied(c)} == {"黄"}
        assert len(world.placed_exclusions()) == 1
        # 基线槽位（T_YELLOW）+ 块建图（B_RED）：基线即建图先验（issue #1333）
        assert world.mapped_count() == 2
        assert world.prior_frame_angle(WorkspaceObject.block("红")) == pytest.approx(5.0)

        world.reset_game()

        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if world.is_tray_occupied(c)} == set()
        assert world.placed_exclusions() == ()
        assert world.mapped_count() == 0
        assert world.prior_frame_angle(WorkspaceObject.block("红")) is None

    def test_mapped_frame_angle_optional_and_rewritable(self, world):
        """框角建档（issue #273）：可选写入；无角度重写时清除旧角度，不残留。"""
        world.record_mapping(WorkspaceObject.tray("红"), (0.4, -0.1), frame_angle_deg=5.0)
        assert world.prior_frame_angle(WorkspaceObject.tray("红")) == pytest.approx(5.0)
        world.record_mapping(WorkspaceObject.tray("红"), (0.4, -0.1))
        assert world.prior_frame_angle(WorkspaceObject.tray("红")) is None
