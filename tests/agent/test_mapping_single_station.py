"""单站位槽侧建档的 OpenCV 后端测试（issue #341，ADR 0014）。

建档 = 目标区主观察位一帧六槽同帧全检：一图多色（detect_colors）只调一次、
按托盘底板层用途作用域（tray_floor）、缺本地颜色档案的颜色单独跳过不阻断。
（前身为 issue #208 的站位外循环建图测试；多站位遍历已退役，完整站位清单
转作视觉搜索资产，搜索侧覆盖见 test_visual_search.py。）
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly_position_prior import AssemblyPositionPriorBuilder
from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.vision.colors import ZH_TO_EN
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend, OpenCVDetectionBatch
from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample
from embodied_agent.vision.service import VisionService

# 复用 test_agent_flow 的 Mock 群（tests/agent 目录入 sys.path，同 test_assembly_position_prior 惯例）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agent_flow import make_ctx  # noqa: E402


class FakeMultiColorBackend(OpenCVDetectBackend):
    """OpenCV 测试 adapter：记录 detect_colors 调用并按色返回预设绝对坐标。"""

    def __init__(self, color_profiles: ColorProfileStore, base_dir: Path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog

        super().__init__(HomographyCatalog(base_dir), color_profiles=color_profiles)
        self.multi_calls: list[tuple[str, tuple[str, ...], str | None]] = []  # (waypoint, colors, purpose)

    def place_anchor_z(self, waypoint):
        return 0.24

    async def detect_colors(self, colors, waypoint, capture_pose, *, layer=None, purpose=None):
        self.multi_calls.append((waypoint, tuple(colors), purpose))
        return {
            color: OpenCVDetectionBatch(
                objects=[VisionObject(x=0.45, y=0.30, z=0.23, angle=3.0, capture_pose=capture_pose)],
                detections=[],
                image_path="fake.jpeg",
                layer="default",
                purpose=purpose,
            )
            for color in colors
        }


def _make_opencv_ctx(tmp_path, *, profile_colors=None):
    """make_ctx 基础上换成 OpenCV 测试 adapter（走一图多色路径）。"""
    ctx, vm, robot = make_ctx(tmp_path)
    ctx.config.vision_backend = "opencv"
    color_profiles = ColorProfileStore(base_dir=tmp_path / "colors")
    sample = ColorSample(ranges=[{"H": (0, 10), "S": (80, 255), "V": (80, 255)}], area=1000)
    for color in profile_colors if profile_colors is not None else set(ZH_TO_EN.values()):
        color_profiles.add_sample("target_area_obs", color, sample)
    backend = FakeMultiColorBackend(color_profiles, tmp_path / "homography")
    ctx.vision = VisionService(vm, backend)
    return ctx, robot, backend


class TestSingleStationMappingOpenCV:
    """OpenCV 后端：一帧建档只走一次一图多色检测。"""

    @pytest.mark.asyncio
    async def test_one_multi_color_detect_with_tray_floor_purpose(self, tmp_path):
        """建档一次 goto + 一次 detect_colors（六色同帧），用途 = 托盘底板层。"""
        ctx, robot, backend = _make_opencv_ctx(tmp_path)

        await AssemblyPositionPriorBuilder(
            robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace, log=ctx.log, cancel=ctx.cancel
        ).build(motion=await ctx.motion.start_task2())

        assert robot.commands.count("MOVEJ") == 1
        assert backend.multi_calls == [("target_area_obs", tuple(ZH_TO_EN), "tray_floor")]
        assert ctx.workspace.mapped_count() == 6

    @pytest.mark.asyncio
    async def test_without_color_profiles_builds_nothing(self, tmp_path):
        """本地颜色经验全缺：不建档、不移动、不拍照，不抛错阻断任务。"""
        ctx, robot, backend = _make_opencv_ctx(tmp_path, profile_colors=set())

        await AssemblyPositionPriorBuilder(
            robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace, log=ctx.log, cancel=ctx.cancel
        ).build(motion=await ctx.motion.start_task2())

        assert ctx.workspace.mapped_count() == 0
        assert robot.commands.count("MOVEJ") == 0
        assert backend.multi_calls == []

    @pytest.mark.asyncio
    async def test_missing_profile_skips_only_that_color(self, tmp_path):
        """部分颜色有经验：已有档案照常建档，缺档案颜色单独跳过。"""
        ctx, robot, _ = _make_opencv_ctx(tmp_path, profile_colors={"RED", "GREEN"})
        from embodied_agent.ai.models import AssemblyTask

        await AssemblyPositionPriorBuilder(
            robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace, log=ctx.log, cancel=ctx.cancel
        ).build(
            [
                AssemblyTask(seq=1, block_color="橙", target_color="红"),
                AssemblyTask(seq=2, block_color="蓝", target_color="绿"),
            ],
            motion=await ctx.motion.start_task2(),
        )

        assert ctx.workspace.mapped_count() == 2
        assert ctx.workspace.prior_positions(WorkspaceObject.tray("红"))
        assert ctx.workspace.prior_positions(WorkspaceObject.tray("绿"))
        assert robot.commands.count("MOVEJ") == 1
