# SPDX-License-Identifier: Apache-2.0
"""目标侧持块观察（#1398 新状态机 TARGET_CARRY_OBSERVE → CARRY_CONFIRM）。

携带方块在独立 ``target_carry_obs`` 持块观察位单帧复核（不默认复用空载
target_area_obs、正常路径不双拍）；携带未确认按失败次数原地复拍（上限
``CARRIED_CONFIRM_MAX_TRIES``，非 wall-clock 超时）；当前点视野不合格（未示教/
不可达）按失败次数换候选持块观察点。机械臂全程保持安全持块姿态，结果完成前
禁止下降释放。

替身只伪造 I/O（FakeExplorer 脚本帧 / RecordingRobot 点位表），携带确认与
板/承载复核判定全部复用生产实现。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly.step import CARRIED_CONFIRM_MAX_TRIES, AssemblyStepFailure
from embodied_agent.ai.models import AssemblyTask

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import (  # noqa: E402
    FakeExplorer,
    RecordingRobot,
    StepEnv,
    VmHeightSeam,
    carried_tray_frame,
    make_executor,
    recheck_frame,
    slot_priors,
)
from test_assembly_step_order import make_motion  # noqa: E402
from testkit_data import (  # noqa: E402
    AWAY_POSE,
    WAYPOINT_CARRY_OBS,
    WAYPOINT_CARRY_OBS_ALT1,
    WAYPOINT_CARRY_OBS_ALT2,
    fake_waypoint_world,
    goto,
    tray_baseline_submission,
)

_SESSION = "carry-obs-test"


class _Vision(VmHeightSeam):
    """最小视觉替身：高度组装 seam + 槽底接触高度存档口径。"""

    def slot_floor_touch_z(self):
        return 0.06


async def _execute(explorer, *, waypoints=None):
    """生产口径执行一步（begin_step 冻结 → execute → end_step），返回 (ctx, result)。"""
    robot = RecordingRobot(pose=AWAY_POSE, waypoints=waypoints)
    ctx = StepEnv(robot, _Vision(), explorer=explorer)
    submission, profile = tray_baseline_submission(slot_priors())
    ctx.workspace.record_tray_baseline(submission, profile=profile)
    executor = make_executor(
        ctx.robot,
        ctx.vision,
        ctx.workspace,
        ctx.log,
        explorer=ctx.explorer,
        heights=ctx.heights,
        height_builder=ctx.height_builder,
    )
    try:
        ctx.heights.snapshot(_SESSION)
    except RuntimeError:
        ctx.heights.start_session(_SESSION)  # 幂等开启（生产一次/局）
    snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)
    try:
        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            motion=make_motion(ctx),
            session_id=_SESSION,
            height_snapshot=snapshot,
        )
    finally:
        ctx.heights.end_step(session_id=_SESSION, step=1)
    return ctx, result


class TestCarryObservation:
    """目标侧持块观察单帧复核与失败次数复拍。"""

    @pytest.mark.asyncio
    async def test_confirmed_single_frame_no_double_capture(self):
        """正常路径：目标侧只采携带单帧（不默认双拍），确认后直接放置。"""
        explorer = FakeExplorer(
            frames={"carried_recheck": [carried_tray_frame("红", "黄")]},
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer)

        assert result.failure is None
        carried_checks = [call for call in explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == 1  # 单帧正常路径不双拍
        assert explorer.capture_calls == []  # 低层采帧入口零调用（走完整观察管线）
        assert ctx.robot.calls.index("pick") < ctx.robot.calls.index("place")

    @pytest.mark.asyncio
    async def test_unconfirmed_recaptures_in_place_then_confirms(self):
        """携带未确认 → 原地复拍（同点再采一帧，goto 跳过）→ 次帧确认后放置。"""
        explorer = FakeExplorer(
            frames={
                # 第 1 帧无被携带块候选（六槽在、板未动）→ UNCONFIRMED
                "carried_recheck": [
                    recheck_frame("红", "黄", block_on_slot=False),
                    carried_tray_frame("红", "黄"),
                ],
            },
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer)

        assert result.failure is None
        carried_checks = [call for call in explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == 2  # 复拍一次
        # 复拍同点：第二次 goto 已在持块观察位被跳过（原地复拍语义）
        assert ctx.robot.calls.count(goto(WAYPOINT_CARRY_OBS)) == 1
        assert any(action == "carried_unconfirmed" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_unconfirmed_max_tries_fails_keeps_lifted(self):
        """携带全程未确认 → CARRIED_UNCONFIRMED：保持抬升不释放（无 place），
        复核恰好 CARRIED_CONFIRM_MAX_TRIES 次（失败次数上限语义，非超时）。"""
        explorer = FakeExplorer(
            default=lambda: recheck_frame("红", "黄", block_on_slot=False),
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer)

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        assert "pick" in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        carried_checks = [call for call in explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == CARRIED_CONFIRM_MAX_TRIES

    @pytest.mark.asyncio
    async def test_switch_to_candidate_site_when_main_untaught(self):
        """主持块观察位未示教（视野不合格）→ 按失败次数换候选持块观察点
        （target_carry_obs_alt1）→ 候选位确认后正常放置；不回退空载观察位。"""
        world = fake_waypoint_world()
        del world[WAYPOINT_CARRY_OBS]  # 主位未示教
        explorer = FakeExplorer(
            frames={"carried_recheck": [carried_tray_frame("红", "黄")]},
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer, waypoints=world)

        assert result.failure is None
        # 候选位移动发生，主位未示教不执行 goto；候选位移动在 pick 之后
        assert goto(WAYPOINT_CARRY_OBS_ALT1) in ctx.robot.calls
        assert goto(WAYPOINT_CARRY_OBS) not in ctx.robot.calls
        assert ctx.robot.calls.index(goto(WAYPOINT_CARRY_OBS_ALT1)) > ctx.robot.calls.index("pick")
        assert "place" in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_all_carry_sites_untaught_fails_carried_unconfirmed(self):
        """主位 + 全部候选位均未示教 → 换点耗尽后 CARRIED_UNCONFIRMED 收口
        （保持抬升不释放，不回退空载观察位猜测）。"""
        world = fake_waypoint_world()
        for name in (WAYPOINT_CARRY_OBS, WAYPOINT_CARRY_OBS_ALT1, WAYPOINT_CARRY_OBS_ALT2):
            del world[name]
        explorer = FakeExplorer(
            frames={"carried_recheck": [carried_tray_frame("红", "黄")]},
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer, waypoints=world)

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        assert "pick" in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        # 三个点各试一次后收口（换点按失败次数，无回退空载观察位）
        assert goto(WAYPOINT_CARRY_OBS_ALT1) not in ctx.robot.calls
        assert goto(WAYPOINT_CARRY_OBS_ALT2) not in ctx.robot.calls
