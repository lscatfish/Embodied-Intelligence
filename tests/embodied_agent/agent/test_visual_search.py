"""反应式视觉搜索测试（issue #341，ADR 0014）。

覆盖：块侧遍历/重拍/首命即停/预算耗尽；槽侧观测池合并（最新胜 + 冲突落日志）、
早停、首选观察位记录与消费、reset 生命周期；执行器集成（块恢复成功、槽恢复成功、
槽恢复裁决中止）；未接线时旧行为不变。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from step_testkit import (
    RecordingRobot,
    StepEnv,
    make_executor,
    make_follower,
    make_searcher,
    make_station_provider,
)

from embodied_agent.agent.tasks.assembly_step import AssemblyStepFailure
from embodied_agent.agent.workspace import BoardAbortReason, WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.models import BlockObject, TrayObject
from embodied_agent.vision.service import VisionSelectionResult

# 复用 test_assembly_step_order 的点位与运动工厂（tests/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_assembly_step_order import (  # noqa: E402
    SOURCE_POSE,
    TARGET_POSE,
    make_motion,
)

_SOURCE_LEFT_POSE = SOURCE_POSE.__class__(x=SOURCE_POSE.x + 0.1, y=SOURCE_POSE.y, z=SOURCE_POSE.z, qw=1.0)
_SOURCE_RIGHT_POSE = SOURCE_POSE.__class__(x=SOURCE_POSE.x - 0.1, y=SOURCE_POSE.y, z=SOURCE_POSE.z, qw=1.0)
_TARGET_LEFT_POSE = TARGET_POSE.__class__(x=TARGET_POSE.x + 0.1, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)
_TARGET_RIGHT_POSE = TARGET_POSE.__class__(x=TARGET_POSE.x - 0.1, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)

_WAYPOINTS = {
    "source_area_obs": SOURCE_POSE,
    "source_area_left": _SOURCE_LEFT_POSE,
    "source_area_right": _SOURCE_RIGHT_POSE,
    "target_area_obs": TARGET_POSE,
    "target_area_left": _TARGET_LEFT_POSE,
    "target_area_right": _TARGET_RIGHT_POSE,
}

# 六槽整板先验（2 行 × 3 列，槽距 85mm），与 test_board_follow 同形态
_TRAY_PRIORS = {
    "红": (0.30, 0.40),
    "橙": (0.385, 0.40),
    "黄": (0.47, 0.40),
    "绿": (0.30, 0.485),
    "蓝": (0.385, 0.485),
    "紫": (0.47, 0.485),
}


class SearchVision:
    """视觉 fake：块检测按调用脚本返回；槽全板观测按拍照位姿（站位）返回脚本。"""

    def __init__(self):
        self.block_script: list[BlockObject | None] = []
        self.block_calls: list[str] = []  # 每次调用的标定属主
        self.board_by_pose_x: dict[float, dict[str, list[TrayObject]]] = {}
        self.confirm_calls: list[str] = []

    async def find_block_detailed(self, color, pose, *, waypoint, **kwargs):
        self.block_calls.append(waypoint)
        index = len(self.block_calls) - 1
        selected = self.block_script[index] if index < len(self.block_script) else None
        return VisionSelectionResult(selected=selected, candidates=[], selection_reason="mock")

    async def find_tray_detailed(self, color, pose, *, waypoint, **kwargs):
        board = self.board_by_pose_x.get(round(pose.x, 3), {})
        objects = board.get(color, [])
        return VisionSelectionResult(selected=objects[0] if objects else None, candidates=[], selection_reason="mock")

    async def detect_trays_multi(self, colors, pose, *, waypoint):
        board = self.board_by_pose_x.get(round(pose.x, 3), {})
        return {color: board.get(color, []) for color in colors}

    async def detect_blocks_multi(self, colors, pose, *, waypoint, purpose=None):
        return {color: [] for color in colors}

    async def confirm_placed(self, color, pose, *, waypoint, **kwargs):
        self.confirm_calls.append(waypoint)
        return True

    def base_position(self, obj):
        return (obj.x, obj.y)


def _tray(color: str, xy: tuple[float, float], angle: float = 5.0) -> TrayObject:
    return TrayObject(x=xy[0], y=xy[1], z=0.10, angle=angle, color=color, capture_pose=TARGET_POSE)


def _board(colors=()) -> dict[str, list[TrayObject]]:
    return {color: [_tray(color, _TRAY_PRIORS[color])] for color in colors}


def _make_ctx(*, with_search=True, with_follow=True, retry_delay_s: float = 0.0, stations=None):
    robot = RecordingRobot(waypoints=dict(_WAYPOINTS))
    vision = SearchVision()
    ctx = StepEnv(robot, vision)
    follower = make_follower(robot, vision, ctx.workspace) if with_follow else None
    searcher = (
        make_searcher(robot, vision, ctx.workspace, ctx.log, retry_delay_s=retry_delay_s, stations=stations)
        if with_search
        else None
    )
    ctx.follower = follower
    ctx.searcher = searcher
    return ctx, vision, robot


def _seed_tray_priors(ctx) -> None:
    for color, xy in _TRAY_PRIORS.items():
        ctx.workspace.record_mapping(WorkspaceObject.tray(color), xy, frame_angle_deg=5.0)


class TestBlockSearch:
    """块侧搜索（ADR 0014：找到即用，不写模型；首命即停）。"""

    @pytest.mark.asyncio
    async def test_found_at_second_station_after_empty_first(self):
        """第一站位空（含一次原地重拍），第二站位命中：记首选位、不再走第三站位。"""
        ctx, vision, robot = _make_ctx()
        block = BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color="红", capture_pose=_SOURCE_LEFT_POSE)
        vision.block_script = [None, None, block]  # obs 空 + obs 重拍空 + left 命中

        found = await ctx.searcher.find_missing_block("红", motion=make_motion(ctx))

        assert found is block
        assert robot.calls == ["goto:source_area_obs", "goto:source_area_left"]
        assert vision.block_calls == ["source_area_obs", "source_area_obs", "source_area_obs"]
        assert ctx.workspace.preferred_station("source") == ("source_area_left", "source_area_obs")

    @pytest.mark.asyncio
    async def test_retry_recovers_transient_blockage(self):
        """空检出原地重拍一次：第二拍命中（裁判手离开），不移动即恢复。"""
        ctx, vision, robot = _make_ctx()
        block = BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color="红", capture_pose=SOURCE_POSE)
        vision.block_script = [None, block]

        found = await ctx.searcher.find_missing_block("红", motion=make_motion(ctx))

        assert found is block
        assert robot.calls == ["goto:source_area_obs"]  # 重拍不移动
        assert ctx.workspace.preferred_station("source") == ("source_area_obs", "source_area_obs")

    @pytest.mark.asyncio
    async def test_exhausted_returns_none_without_preferred(self):
        """遍历完（每站位 + 重拍各一次）仍缺：返 None，不记首选位。"""
        ctx, vision, robot = _make_ctx()
        vision.block_script = [None] * 6

        found = await ctx.searcher.find_missing_block("红", motion=make_motion(ctx))

        assert found is None
        assert len(robot.calls) == 3  # 三个源区站位各一次
        assert len(vision.block_calls) == 6
        assert ctx.workspace.preferred_station("source") is None
        assert any(action == "search_exhausted" for _module, action, _msg in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_no_sub_stations_retries_main_once_then_exhausts(self):
        """未配置子点位（user story 12）：块搜索 = 主观察位原地重拍一次后耗尽，不猜坐标。"""
        ctx, vision, robot = _make_ctx(stations=make_station_provider({"source": [], "target": []}))
        vision.block_script = [None] * 2

        found = await ctx.searcher.find_missing_block("红", motion=make_motion(ctx))

        assert found is None
        assert robot.calls == ["goto:source_area_obs"]
        assert vision.block_calls == ["source_area_obs", "source_area_obs"]  # 现拍 + 原地重拍各一次
        assert ctx.workspace.preferred_station("source") is None
        assert any(action == "search_exhausted" for _module, action, _msg in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_custom_sub_station_order_traversed(self):
        """自定义子点位配置：按配置顺序遍历（块侧首命即停，不重复过滤）。"""
        ctx, vision, robot = _make_ctx(
            stations=make_station_provider({"source": ["source_area_right", "source_area_left"], "target": []})
        )
        block = BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color="红", capture_pose=_SOURCE_RIGHT_POSE)
        vision.block_script = [None, None, block]  # 主位空（现拍+重拍）→ 首个子点位 right 命中

        found = await ctx.searcher.find_missing_block("红", motion=make_motion(ctx))

        assert found is block
        assert robot.calls == ["goto:source_area_obs", "goto:source_area_right"]
        # 子点位标定属主从所属区主观察位派生：三拍检测都挂 source_area_obs（与生产派生一致）
        assert vision.block_calls == ["source_area_obs", "source_area_obs", "source_area_obs"]
        assert ctx.workspace.preferred_station("source") == ("source_area_right", "source_area_obs")


class TestBoardSearch:
    """槽侧搜索：观测池合并（最新胜）+ 目标槽命中早停 + 首选位记录。"""

    @pytest.mark.asyncio
    async def test_pool_merged_and_early_stop_when_ready(self):
        """第一站 2 槽无目标，第二站补齐（含目标槽）：池合并 6 槽、早停不走第三站。"""
        ctx, vision, robot = _make_ctx()
        vision.board_by_pose_x = {
            round(TARGET_POSE.x, 3): _board(("红", "橙")),
            round(_TARGET_LEFT_POSE.x, 3): _board(("黄", "绿", "蓝", "紫")),
        }

        result = await ctx.searcher.reobserve_board("黄", motion=make_motion(ctx), follower=ctx.follower)

        assert result is not None
        assert result.tray.color == "黄"
        assert len(result.observed) == 6
        assert robot.calls == ["goto:target_area_obs", "goto:target_area_left"]  # 早停
        assert ctx.workspace.preferred_station("target") == ("target_area_left", "target_area_obs")

    @pytest.mark.asyncio
    async def test_cross_frame_conflict_latest_wins_with_log(self):
        """同槽跨帧偏差 >20mm 判冲突：最新帧胜、旧观测退役、冲突落日志不报警。"""
        ctx, vision, robot = _make_ctx()
        moved = {"红": [_tray("红", (_TRAY_PRIORS["红"][0] + 0.030, _TRAY_PRIORS["红"][1]))]}
        vision.board_by_pose_x = {
            round(TARGET_POSE.x, 3): _board(("红", "橙")),  # 池不足 3 且无目标,继续走
            round(_TARGET_LEFT_POSE.x, 3): {**_board(("黄",)), **moved},
        }

        result = await ctx.searcher.reobserve_board("黄", motion=make_motion(ctx), follower=ctx.follower)

        assert result is not None
        assert result.observed["T_RED"].x_m == pytest.approx(_TRAY_PRIORS["红"][0] + 0.030)
        conflicts = [msg for _module, action, msg in ctx.log_recorder.logs if action == "search_observation_conflict"]
        assert len(conflicts) == 1 and "30.0mm" in conflicts[0]

    @pytest.mark.asyncio
    async def test_exhausted_without_target_returns_none(self):
        """各站有槽但无目标色：遍历完返 None，不记首选位。"""
        ctx, vision, robot = _make_ctx()
        vision.board_by_pose_x = {
            round(TARGET_POSE.x, 3): _board(("红", "橙")),
            round(_TARGET_LEFT_POSE.x, 3): _board(("绿", "蓝")),
            round(_TARGET_RIGHT_POSE.x, 3): _board(("紫",)),
        }

        result = await ctx.searcher.reobserve_board("黄", motion=make_motion(ctx), follower=ctx.follower)

        assert result is None
        assert len(robot.calls) == 3
        assert ctx.workspace.preferred_station("target") is None

    @pytest.mark.asyncio
    async def test_follower_unwired_returns_none(self):
        """板跟随未接线（旧行为边界）：无观测编排可用，不搜索直接 None。"""
        ctx, vision, robot = _make_ctx(with_follow=False)
        vision.board_by_pose_x = {round(TARGET_POSE.x, 3): _board(tuple(_TRAY_PRIORS))}

        result = await ctx.searcher.reobserve_board("黄", motion=make_motion(ctx), follower=ctx.follower)

        assert result is None
        assert robot.calls == []


class TestExecutorRecovery:
    """执行器集成：失败先搜索，恢复成功继续；裁决中止走 TRAY_POSE_UNCERTAIN。"""

    @pytest.mark.asyncio
    async def test_block_recovered_via_search_then_pick_place(self):
        """主观察位块缺失 → 搜索命中 → 照常抓放复检（语音路径不变）。"""
        ctx, vision, robot = _make_ctx(with_follow=False)
        block = BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color="红", capture_pose=SOURCE_POSE)
        vision.block_script = [None, block]  # 主位现拍空 → 搜索第一站位（重拍前）命中
        vision.board_by_pose_x = {round(TARGET_POSE.x, 3): _board(("黄",))}

        result = await make_executor(
            ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower, searcher=ctx.searcher
        ).execute(AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx))

        assert result.failure is None
        assert "pick" in robot.calls and "place" in robot.calls
        assert ctx.workspace.preferred_station("source") == ("source_area_obs", "source_area_obs")

    @pytest.mark.asyncio
    async def test_tray_recovered_via_search_and_follow(self):
        """主观察位槽缺失 → 搜索拼板 → resolve_recovery FOLLOW → 照常抓放。"""
        ctx, vision, robot = _make_ctx()
        _seed_tray_priors(ctx)
        block = BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color="红", capture_pose=SOURCE_POSE)
        vision.block_script = [block]  # 槽恢复后源区现拍一次命中
        vision.board_by_pose_x = {
            round(TARGET_POSE.x, 3): {},  # 主位全空（板被拖走）
            round(_TARGET_LEFT_POSE.x, 3): _board(tuple(_TRAY_PRIORS)),
        }

        result = await make_executor(
            ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower, searcher=ctx.searcher
        ).execute(AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx))

        assert result.failure is None
        assert "pick" in robot.calls and "place" in robot.calls
        assert ctx.workspace.preferred_station("target") == ("target_area_left", "target_area_obs")

    @pytest.mark.asyncio
    async def test_tray_recovery_aborts_when_candidate_off_geometry(self):
        """搜索找到的槽不在板几何上（>20mm 偏离预测）→ 误识别中止，不放置不毒化。"""
        ctx, vision, robot = _make_ctx()
        _seed_tray_priors(ctx)
        off_geometry = {color: [_tray(color, xy)] for color, xy in _TRAY_PRIORS.items() if color != "黄"}
        off_geometry["黄"] = [_tray("黄", (_TRAY_PRIORS["黄"][0] + 0.050, _TRAY_PRIORS["黄"][1]))]
        vision.board_by_pose_x = {
            round(TARGET_POSE.x, 3): {},
            round(_TARGET_LEFT_POSE.x, 3): off_geometry,
        }

        result = await make_executor(
            ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower, searcher=ctx.searcher
        ).execute(AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx))

        assert result.failure is not None
        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result.abort_reason is BoardAbortReason.MISIDENTIFICATION
        assert "place" not in robot.calls

    @pytest.mark.asyncio
    async def test_search_unwired_keeps_old_failure(self):
        """搜索未接线：主位找不到直接 TRAY_NOT_FOUND（旧行为，零站位遍历）。"""
        ctx, vision, robot = _make_ctx(with_search=False)
        vision.board_by_pose_x = {round(TARGET_POSE.x, 3): {}}

        result = await make_executor(
            ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower, searcher=ctx.searcher
        ).execute(AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx))

        assert result.failure is AssemblyStepFailure.TRAY_NOT_FOUND
        assert robot.calls == ["goto:target_area_obs"]


class TestPreferredStation:
    """首选观察位：消费与生命周期（本局内存，reset 清空）。"""

    @pytest.mark.asyncio
    async def test_preferred_station_drives_goto_and_owner(self):
        """首选位设置后：定位/goto 都走首选站位（非主位 goto 走采样动作）。"""
        ctx, vision, robot = _make_ctx(with_follow=False)
        block = BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color="红", capture_pose=_SOURCE_LEFT_POSE)
        vision.block_script = [block]
        vision.board_by_pose_x = {round(TARGET_POSE.x, 3): _board(("黄",))}
        ctx.workspace.set_preferred_station("source", ("source_area_left", "source_area_obs"))

        result = await make_executor(
            ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower, searcher=ctx.searcher
        ).execute(AssemblyTask(seq=1, block_color="红", target_color="黄"), motion=make_motion(ctx))

        assert result.failure is None
        assert "goto:source_area_left" in robot.calls
        assert "goto:source_area_obs" not in robot.calls

    def test_reset_game_clears_preferred(self):
        """新局 reset 清空首选位（跨局无先验价值，ADR 0014）。"""
        ctx, _vision, _robot = _make_ctx()
        ctx.workspace.set_preferred_station("source", ("source_area_left", "source_area_obs"))
        ctx.workspace.set_preferred_station("target", ("target_area_left", "target_area_obs"))

        ctx.workspace.reset_game()

        assert ctx.workspace.preferred_station("source") is None
        assert ctx.workspace.preferred_station("target") is None
