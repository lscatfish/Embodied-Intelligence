"""槽位建档与站位过滤测试（issue #341，ADR 0014）。

新语义：建档 = 目标区主观察位一帧六槽同帧全检（位置 + 当帧框角直接建档）；
块侧不建图（块乱动是常态，每次抓取现拍现找）；跨站位平均/发散剔除/圆均值退役。
站位过滤纪律（未示教跳过/重复去重）提为 eligible_stations 公共函数，
建档与视觉搜索共用。

历史背景（#178/#179/#181 诊断）：4 个斜采样位未示教（坐标==home）曾退化出
空走 + 无效大摆臂；底线守卫（无效位姿拒往）在 eligible_stations 中保留。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly_position_prior import (
    DEFAULT_TRAY_MAPPING_STATION,
    AssemblyPositionPriorBuilder,
    MappingStation,
    eligible_stations,
)
from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.robot.pose import RobotPose

# 复用 test_agent_flow 的 Mock 群（tests/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agent_flow import make_ctx  # noqa: E402


def _mapping_gotos(robot_client) -> int:
    return robot_client.commands.count("MOVEJ")


class TestSingleStationMapping:
    """单站位槽侧建档（issue #341）：一次 goto、一帧六槽、只建 T_ 槽位。"""

    @pytest.mark.asyncio
    async def test_default_builds_trays_only_in_one_goto(self, tmp_path):
        """缺省 build：只去目标区主观察位一次，建档 6 槽；块侧零建档、零移动。"""
        ctx, _, robot = make_ctx(tmp_path)
        await AssemblyPositionPriorBuilder(
            robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace, log=ctx.log, cancel=ctx.cancel
        ).build(motion=await ctx.motion.start_task2())

        assert _mapping_gotos(robot) == 1
        assert ctx.workspace.mapped_count() == 6
        for color in ("红", "橙", "黄", "绿", "蓝", "紫"):
            assert ctx.workspace.prior_positions(WorkspaceObject.tray(color))
            assert not ctx.workspace.prior_positions(WorkspaceObject.block(color))  # 块侧无模型

    @pytest.mark.asyncio
    async def test_tray_frame_angles_recorded_from_single_frame(self, tmp_path):
        """槽框角取当帧读数直接建档（多站位 4θ 圆均值已退役）。"""
        ctx, _, _ = make_ctx(tmp_path)
        await AssemblyPositionPriorBuilder(
            robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace, log=ctx.log, cancel=ctx.cancel
        ).build(motion=await ctx.motion.start_task2())

        for color in ("红", "橙", "黄", "绿", "蓝", "紫"):
            assert ctx.workspace.prior_frame_angle(WorkspaceObject.tray(color)) is not None

    @pytest.mark.asyncio
    async def test_only_task_tray_colors_scanned(self, tmp_path):
        """按需建档：只扫任务涉及的槽色；块色不再参与（块侧不建档）。"""
        ctx, _, robot = make_ctx(tmp_path)
        from embodied_agent.ai.models import AssemblyTask

        await AssemblyPositionPriorBuilder(
            robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace, log=ctx.log, cancel=ctx.cancel
        ).build(
            [AssemblyTask(seq=1, block_color="红", target_color="绿")],
            motion=await ctx.motion.start_task2(),
        )

        assert _mapping_gotos(robot) == 1
        assert ctx.workspace.mapped_count() == 1
        assert ctx.workspace.prior_positions(WorkspaceObject.tray("绿"))
        assert not ctx.workspace.prior_positions(WorkspaceObject.block("红"))

    @pytest.mark.asyncio
    async def test_custom_station_injected_for_tests(self, tmp_path):
        """stations 参数：注入的第一个槽侧站位取代缺省主站位（测试/诊断用）。"""
        ctx, _, robot = make_ctx(tmp_path)
        custom = MappingStation("target_area_left", "target_area_obs", "tray")
        obs = ctx.robot._waypoints.get("target_area_obs")
        ctx.robot._waypoints.set("target_area_left", RobotPose(x=obs.x + 0.1, y=obs.y, z=obs.z, qw=1.0))

        await AssemblyPositionPriorBuilder(
            robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace, log=ctx.log, cancel=ctx.cancel
        ).build(motion=await ctx.motion.start_task2(), stations=(custom,))

        assert _mapping_gotos(robot) == 1
        assert ctx.workspace.mapped_count() == 6

    @pytest.mark.asyncio
    async def test_no_tray_station_in_list_skips_mapping(self, tmp_path):
        """站位清单无槽侧站位：跳过建档不阻断（零 goto）。"""
        ctx, _, robot = make_ctx(tmp_path)
        block_only = (MappingStation("source_area_obs", "source_area_obs", "block"),)

        await AssemblyPositionPriorBuilder(
            robot=ctx.robot, vision=ctx.vision, workspace=ctx.workspace, log=ctx.log, cancel=ctx.cancel
        ).build(motion=await ctx.motion.start_task2(), stations=block_only)

        assert _mapping_gotos(robot) == 0
        assert ctx.workspace.mapped_count() == 0

    def test_default_tray_station_is_main_obs(self):
        """缺省建档站位 = 目标区主观察位（自属主）。"""
        assert DEFAULT_TRAY_MAPPING_STATION.waypoint == "target_area_obs"
        assert DEFAULT_TRAY_MAPPING_STATION.calibration_owner == "target_area_obs"
        assert DEFAULT_TRAY_MAPPING_STATION.detects == "tray"


class TestEligibleStations:
    """站位过滤纪律（issue #341 提公共）：未示教跳过、重复去重、互异保留。"""

    def _poses(self, mapping: dict[str, RobotPose | None]):
        return lambda name: mapping.get(name)

    def test_invalid_zero_pose_station_skipped(self):
        """底线：四元数无效的占位零位姿（模板默认值）拒绝——真走 (0,0,0) 会撞基座。"""
        stations = (
            MappingStation("a", "owner", "block"),
            MappingStation("b", "owner", "block"),
        )
        poses = self._poses(
            {"a": RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), "b": RobotPose(x=0.0, y=0.0, z=0.0, qw=0.0)}
        )

        eligible, skipped = eligible_stations(stations, poses)

        assert [station.waypoint for station in eligible] == ["a"]
        assert [station.waypoint for station, _reason in skipped] == ["b"]

    def test_untaught_station_skipped(self):
        """点位未示教（waypoint_pose 返回 None）跳过。"""
        stations = (MappingStation("ghost", "owner", "tray"),)
        eligible, skipped = eligible_stations(stations, self._poses({}))
        assert eligible == []
        assert len(skipped) == 1

    def test_duplicate_stations_deduped_not_closed(self):
        """位姿重复（<20mm）去重只留首个；回退策略是去重而非关闭（issue #187 口径）。"""
        stations = (
            MappingStation("obs", "owner", "block"),
            MappingStation("left", "owner", "block"),
            MappingStation("right", "owner", "block"),
        )
        home = RobotPose(x=-0.643, y=-0.208, z=0.440, qw=1.0)
        poses = self._poses({"obs": RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), "left": home, "right": home})

        eligible, skipped = eligible_stations(stations, poses)

        assert [station.waypoint for station in eligible] == ["obs", "left"]
        assert [station.waypoint for station, _reason in skipped] == ["right"]

    def test_distinct_stations_all_kept(self):
        """互异站位全保留（去重不误伤）。"""
        stations = (
            MappingStation("obs", "owner", "tray"),
            MappingStation("left", "owner", "tray"),
            MappingStation("right", "owner", "tray"),
        )
        poses = self._poses(
            {
                "obs": RobotPose(x=0.3, y=0.4, z=0.15, qw=1.0),
                "left": RobotPose(x=0.4, y=0.4, z=0.15, qw=1.0),
                "right": RobotPose(x=0.2, y=0.4, z=0.15, qw=1.0),
            }
        )

        eligible, skipped = eligible_stations(stations, poses)

        assert len(eligible) == 3
        assert skipped == []
