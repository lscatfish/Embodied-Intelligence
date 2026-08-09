"""装配位置先验测试（issue #187）：位姿去重 + 样本合理性门 + 按需扫描。

事故原型（#178/#179/#181 诊断）：4 个斜采样位未示教（坐标==home），
3 点采样建图退化出 12 步 0mm 空走 + 12 步 341mm 无效大摆臂，且把同色托盘当红块采进基准。

设计口径（用户确认）：回退策略是**去重**而非关闭多点采样——重复站位只去一次、
污染样本拒绝入平均；站位将来真示教后多点采样自动恢复。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly_position_prior import AssemblyPositionPriorBuilder
from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.robot.pose import RobotPose

# 复用 test_agent_flow 的 Mock 群（tests/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agent_flow import make_ctx  # noqa: E402


def _mapping_gotos(robot_client) -> int:
    return robot_client.commands.count("MOVEJ")


def _teach(waypoints, name: str, pose: RobotPose, note: str = "已示教") -> None:
    waypoints.set(name, pose, note=note)


class TestMappingGuards:
    """AssemblyPositionPriorBuilder 公开接口的去重回退与按需采样行为。"""

    @pytest.mark.asyncio
    async def test_duplicate_stations_deduped_not_closed(self, tmp_path):
        """站位位姿重复时去重（只去一次），不是关闭多点采样。

        模拟 pack4 实况：left/right 均为 home 位姿（未示教但坐标有效）。
        站位外循环（issue #208）下每区 = obs + left（home，去一次）+ right（与 left
        重复，去重跳过）= 2 次 goto，两区共 4 次（颜色外循环旧结构为每色 2 次 × 12 = 24）。
        """
        ctx, _, robot = make_ctx(tmp_path)
        home = RobotPose(x=-0.643, y=-0.208, z=0.440, qw=1.0)
        for area in ("source", "target"):
            _teach(ctx.robot._waypoints, f"{area}_area_left", home)
            _teach(ctx.robot._waypoints, f"{area}_area_right", home)
        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        assert _mapping_gotos(robot) == 4  # 站位外循环：每区 obs+left 各一次（right 去重），与颜色数解耦
        assert ctx.workspace.mapped_count() == 12  # 建图结果仍完整（不关闭）

    @pytest.mark.asyncio
    async def test_distinct_stations_all_visited(self, tmp_path):
        """站位真示教为互异位姿时，3 点采样完整恢复（去重不误伤）。"""
        ctx, _, robot = make_ctx(tmp_path)
        for area in ("source", "target"):
            obs = ctx.robot._waypoints.get(f"{area}_area_obs")
            _teach(ctx.robot._waypoints, f"{area}_area_left", RobotPose(x=obs.x + 0.1, y=obs.y, z=obs.z, qw=1.0))
            _teach(ctx.robot._waypoints, f"{area}_area_right", RobotPose(x=obs.x - 0.1, y=obs.y, z=obs.z, qw=1.0))
        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        assert _mapping_gotos(robot) == 6  # 站位外循环：3 站位 × 2 区全去（旧颜色外循环为 36）
        assert ctx.workspace.mapped_count() == 12

    @pytest.mark.asyncio
    async def test_invalid_zero_pose_station_skipped(self, tmp_path):
        """底线：四元数无效的占位零位姿（模板默认值）拒绝前往——真走 (0,0,0) 会撞基座。"""
        ctx, _, robot = make_ctx(tmp_path)
        # make_ctx 的 WaypointManager 走模板：left/right 全零占位（norm=0）
        prior = AssemblyPositionPriorBuilder(ctx)
        await prior.build(motion=await ctx.motion.start_task2())

        assert _mapping_gotos(robot) == 2  # 只走 obs（每区 1 次；旧颜色外循环为 12）
        assert ctx.workspace.mapped_count() == 12

    @pytest.mark.asyncio
    async def test_only_task_colors_scanned(self, tmp_path):
        """按需扫描：只扫任务涉及的颜色（B 区只块色、T 区只盘色），不再全 6 色。"""
        ctx, _, robot = make_ctx(tmp_path)
        home = RobotPose(x=-0.643, y=-0.208, z=0.440, qw=1.0)
        for area in ("source", "target"):
            _teach(ctx.robot._waypoints, f"{area}_area_left", home)
            _teach(ctx.robot._waypoints, f"{area}_area_right", home)
        from embodied_agent.ai.models import AssemblyTask

        await AssemblyPositionPriorBuilder(ctx).build(
            [AssemblyTask(seq=1, block_color="红", target_color="绿")],
            motion=await ctx.motion.start_task2(),
        )

        # 每区 obs+left（right 去重）各 2 次 goto，两区共 4 次（与旧结构数值巧合相同：
        # 旧为 2 色 × 2 站位，新为 2 区 × 2 站位，移动次数已与颜色数解耦）
        assert _mapping_gotos(robot) == 4
        assert ctx.workspace.mapped_count() == 2
        assert ctx.workspace.prior_positions(WorkspaceObject.block("红"))
        assert ctx.workspace.prior_positions(WorkspaceObject.tray("绿"))


class TestFrameAngleRecording:
    """建图框角建档（issue #273）：T_ 槽位（刚性整板）记录框角，B_ 块不建档。"""

    @pytest.mark.asyncio
    async def test_tray_priors_record_frame_angle_block_priors_skip(self, tmp_path):
        ctx, _, _ = make_ctx(tmp_path)
        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        assert ctx.workspace.mapped_count() == 12
        for key in ("B_红", "B_橙", "B_黄", "B_绿", "B_蓝", "B_紫", "T_红", "T_橙", "T_黄", "T_绿", "T_蓝", "T_紫"):
            if key.startswith("T_"):
                assert ctx.workspace.prior_frame_angle(WorkspaceObject.tray(key.removeprefix("T_"))) is not None
            else:
                # 源区块每局随机摆放，角度无建档意义
                assert ctx.workspace.prior_frame_angle(WorkspaceObject.block(key.removeprefix("B_"))) is None
