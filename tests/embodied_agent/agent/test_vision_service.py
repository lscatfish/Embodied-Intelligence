# SPDX-License-Identifier: Apache-2.0
"""VisionService 消歧逻辑隔离测试（经 VmDetectAdapter，绝对坐标米）。

验证 _disambiguate 在不同场景下的行为：多候选取最近建图位、全部排除返回 None、
无建图提示取首个、confirm_placed 依赖 find_tray、AssemblyWorkspace.reset_game 清空。
建图先验与已放置排除集由调用方经 hint_xy/exclude_near 传入（issue #311）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from embodied_agent.agent.workspace import AssemblyWorkspace, WorkspaceObject
from embodied_agent.config import AppConfig
from embodied_agent.vision.capture import VmFrameSource
from embodied_agent.vision.models import DetectResult, VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm.adapter import VmDetectAdapter
from embodied_agent.vision.vm.client import VmClient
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
def config():
    """默认配置（所有偏移为零），_env_file=None 避免读 .env。"""
    return AppConfig(_env_file=None)


@pytest.fixture
def world():
    return AssemblyWorkspace(FakeCompensation())


@pytest.fixture
def mock_vm():
    """模拟 VmClient：AsyncMock，detect_objects 返回可配置的 DetectResult（相机系 mm）。"""
    vm = AsyncMock(spec=VmClient)
    vm.is_connected = True
    return vm


@pytest.fixture
def vision_service(mock_vm, config):
    backend = VmDetectAdapter(mock_vm, config)
    return VisionService(vm=mock_vm, backend=backend, frame_source=VmFrameSource(mock_vm))


# 拍照位姿：原点（默认配置下解算 = pose.xy + x_mm/1000）
POSE_ORIGIN = RobotPose(x=0.0, y=0.0, z=0.1, qw=1.0)


def _vm_obj(x_mm: float, y_mm: float) -> VisionObject:
    """VM 相机系原始检测对象（mm）。"""
    return VisionObject(x=x_mm, y=y_mm, angle=0.0)


@pytest.mark.asyncio
async def test_close_delegates_to_terminal_vm_close(vision_service, mock_vm):
    """运行时关闭必须打断 VisionMaster 挂起事务。"""
    await vision_service.close()

    mock_vm.close.assert_awaited_once_with()


class TestDisambiguateMultipleCandidatesUsesHint:
    """多候选时，取离建图位置最近的。"""

    @pytest.mark.asyncio
    async def test_disambiguate_multiple_candidates_uses_hint(self, vision_service, mock_vm, world):
        # 两个红色方块：x=100mm → 绝对 0.1m，x=300mm → 绝对 0.3m
        obj_near = _vm_obj(100.0, 0.0)
        obj_far = _vm_obj(300.0, 0.0)
        mock_vm.detect_objects = AsyncMock(return_value=DetectResult(command="RED", objects=[obj_far, obj_near]))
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
    async def test_disambiguate_all_excluded_returns_none(self, vision_service, mock_vm, world):
        # 方块绝对坐标 = (0.2, 0.1)
        obj = _vm_obj(200.0, 100.0)
        mock_vm.detect_objects = AsyncMock(return_value=DetectResult(command="RED", objects=[obj]))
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
    async def test_disambiguate_no_hint_picks_first(self, vision_service, mock_vm):
        obj_a = _vm_obj(100.0, 0.0)
        obj_b = _vm_obj(300.0, 0.0)
        # VM 返回顺序：obj_a 在前
        mock_vm.detect_objects = AsyncMock(return_value=DetectResult(command="RED", objects=[obj_a, obj_b]))
        # 不传 hint（无建图提示）

        result = await vision_service.find_block("红", POSE_ORIGIN, waypoint=WAYPOINT_SOURCE_OBS)

        # 无 hint 时保持原顺序，取第一个（绝对坐标 0.1m）
        assert result is not None
        assert result.x == pytest.approx(0.1)


class TestConfirmPlacedUsesFindTray:
    """confirm_placed：find_tray 返回 None（托盘不可见）→ True。"""

    @pytest.mark.asyncio
    async def test_confirm_placed_uses_find_tray(self, vision_service, mock_vm):
        # VM 检测不到黄色物体 → find_tray 返回 None → confirm_placed = True
        mock_vm.detect_objects = AsyncMock(return_value=DetectResult(command="YELLOW", objects=[], not_found=True))

        result = await vision_service.confirm_placed("黄", POSE_ORIGIN, waypoint=WAYPOINT_TARGET_OBS)

        assert result is True

    @pytest.mark.asyncio
    async def test_confirm_placed_tray_visible_returns_false(self, vision_service, mock_vm):
        # VM 仍能检测到黄色托盘 → confirm_placed = False
        tray = _vm_obj(150.0, 50.0)
        mock_vm.detect_objects = AsyncMock(return_value=DetectResult(command="YELLOW", objects=[tray]))

        result = await vision_service.confirm_placed("黄", POSE_ORIGIN, waypoint=WAYPOINT_TARGET_OBS)

        assert result is False


class TestConfirmPlacedBlockVerification:
    """放置复检升级（issue #273）：OpenCV 路径验证「块落在预期槽位」，替代托盘消失即成功。

    - 块在预期槽位容差内 → 成功；
    - 块出现在别处（误放邻槽/弹出）→ FAILED（位置真相，不重试）；
    - 块未检出 → 双帧复核皆空才 FAILED（沿用 #193 双帧精神）。
    """

    class _FakeOpenCVBackend(OpenCVDetectBackend):
        """只伪造检测 I/O：detect_colors 返回注入的块对象（不重写业务算法）。"""

        def __init__(self, blocks: dict[str, list[VisionObject]]):
            self._blocks = blocks
            self.calls = 0

        async def detect_colors(self, colors, waypoint, capture_pose, *, layer=None, purpose=None):
            self.calls += 1
            return {
                # detections 与 objects 一一对齐（issue #673 生产接缝：落槽测量携带最近点像素）
                color: SimpleNamespace(
                    objects=list(self._blocks.get(color, [])),
                    detections=[{"center_u": 0.0, "center_v": 0.0} for _ in self._blocks.get(color, [])],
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
