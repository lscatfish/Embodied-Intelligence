# SPDX-License-Identifier: Apache-2.0
"""目标侧持块观察（#1398 新状态机 TARGET_CARRY_OBSERVE → CARRY_CONFIRM）。

携带方块在独立 ``target_carry_obs`` 持块观察位单帧复核（不默认复用空载
target_area_obs、正常路径不双拍）；携带未确认（当前点遮挡/质量不足）按失败次数
切换到下一候选持块观察点重新单帧复核（#1335 §五.4，失败计数累计到本步总次数
``STEP_MAX_FAILURES``，非 wall-clock 超时），候选点取模循环——候选不足
自然回落同点原地复拍（§二.5）；当前点未示教/不可达同样按失败次数换点。机械臂
全程保持安全持块姿态，结果完成前禁止下降释放。

替身只伪造 I/O（FakeExplorer 脚本帧 / RecordingRobot 点位表），携带确认与
板/承载复核判定全部复用生产实现。
"""

from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from embodied_agent.agent.observation.sites import ObservationSiteStore
from embodied_agent.agent.tasks.assembly.step import AssemblyStepFailure
from embodied_agent.agent.workspace import STEP_MAX_FAILURES, StepRecoveryKind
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
    make_snapshot,
    recheck_frame,
    slot_priors,
)
from test_assembly_step_order import make_motion  # noqa: E402
from testkit_data import (  # noqa: E402
    AWAY_POSE,
    WAYPOINT_CARRY_OBS,
    WAYPOINT_CARRY_OBS_ALT1,
    WAYPOINT_CARRY_OBS_ALT2,
    WAYPOINT_SOURCE_OBS,
    WAYPOINT_TARGET_OBS,
    fake_waypoint_world,
    goto,
    tray_baseline_submission,
)

_SESSION = "carry-obs-test"


class _Vision(VmHeightSeam):
    """最小视觉替身：高度组装 seam + 槽底接触高度存档口径。"""

    def slot_floor_touch_z(self):
        return 0.06


def _single_carry_site_store(root) -> ObservationSiteStore:
    """仅主持块观察位的观察点配置（原地复拍场景：候选不足时循环回落同点）。"""
    path = Path(root) / "observation_sites.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "sites": [
                    {
                        "site_id": "source_main",
                        "waypoint": WAYPOINT_SOURCE_OBS,
                        "priority": 10,
                        "enabled": True,
                        "candidate_roles": ["block_area"],
                    },
                    {
                        "site_id": "target_main",
                        "waypoint": WAYPOINT_TARGET_OBS,
                        "priority": 10,
                        "enabled": True,
                        "candidate_roles": ["tray_area"],
                    },
                    {
                        "site_id": "target_carry",
                        "waypoint": WAYPOINT_CARRY_OBS,
                        "priority": 10,
                        "enabled": True,
                        "candidate_roles": ["target_carry"],
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return ObservationSiteStore(path)


async def _execute(explorer, *, waypoints=None, sites=None):
    """生产口径执行一步（begin_step 冻结 → execute → end_step），返回 (ctx, result)。"""
    robot = RecordingRobot(pose=AWAY_POSE, waypoints=waypoints)
    ctx = StepEnv(robot, _Vision(), explorer=explorer, sites=sites)
    submission, profile = tray_baseline_submission(slot_priors())
    ctx.workspace.record_tray_baseline(submission, profile=profile)
    executor = make_executor(
        ctx.robot,
        ctx.vision,
        ctx.workspace,
        ctx.log,
        explorer=ctx.explorer,
        sites=ctx.sites,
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
    """目标侧持块观察单帧复核与失败次数换点/复拍。"""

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
    async def test_unconfirmed_switches_to_candidate_then_confirms(self):
        """携带未确认（当前点质量不足）→ 按失败次数换候选持块观察点重新单帧复核
        （#1335 §五.4）→ 候选点确认后放置；换点后从新点重检、失败计数继续累计。"""
        explorer = FakeExplorer(
            frames={
                # 第 1 帧（主位）无被携带块候选（六槽在、板未动）→ UNCONFIRMED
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
        assert len(carried_checks) == 2  # 主位 1 帧 + 候选位 1 帧
        # 质量不足触发换点：主位只去一次，候选位（alt1）随后被访问
        assert ctx.robot.calls.count(goto(WAYPOINT_CARRY_OBS)) == 1
        assert goto(WAYPOINT_CARRY_OBS_ALT1) in ctx.robot.calls
        assert ctx.robot.calls.index(goto(WAYPOINT_CARRY_OBS_ALT1)) > ctx.robot.calls.index("pick")
        assert "place" in ctx.robot.calls
        assert any(action == "carried_unconfirmed" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_single_carry_site_recaptures_in_place(self):
        """仅主位（无候选）：循环回落同点原地复拍（#1335 §二.5）——第 1 帧未确认
        后同点再采一帧确认，goto 只发生一次（复拍同点跳过）。"""
        explorer = FakeExplorer(
            frames={
                "carried_recheck": [
                    recheck_frame("红", "黄", block_on_slot=False),
                    carried_tray_frame("红", "黄"),
                ],
            },
            source_blocks=("RED",),
        )

        ctx, result = await _execute(
            explorer, sites=_single_carry_site_store(tempfile.mkdtemp(prefix="carry-one-site-"))
        )

        assert result.failure is None
        carried_checks = [call for call in explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == 2  # 原地复拍一次
        # 只有主位：两次都在同一持块观察位，第二次 goto 已被跳过
        assert ctx.robot.calls.count(goto(WAYPOINT_CARRY_OBS)) == 1
        assert goto(WAYPOINT_CARRY_OBS_ALT1) not in ctx.robot.calls
        assert "place" in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_unconfirmed_max_tries_fails_keeps_lifted(self):
        """携带全程未确认（各候选点均遮挡/质量不足）→ CARRIED_UNCONFIRMED：保持
        抬升不释放（无 place），复核恰好 STEP_MAX_FAILURES 次（失败次数
        上限语义，非超时）；上限后走恢复链（#1399：恢复帧红块仍在原位 = 明确掉落
        不释放，实例轨迹失效）。"""
        explorer = FakeExplorer(
            default=lambda: recheck_frame("红", "黄", block_on_slot=False),
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer)

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        assert "pick" in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        carried_checks = [call for call in explorer.observe_calls if call[0] == "carried_recheck"]
        assert len(carried_checks) == STEP_MAX_FAILURES
        # 恢复链接入（#1399）：恢复观察帧显示红块在原位 → 明确掉落，不释放
        assert result.recovery is not None
        assert result.recovery.kind == "dropped"

    @pytest.mark.asyncio
    async def test_switch_to_candidate_site_when_main_untaught(self):
        """主持块观察位未示教（不可达）→ 按失败次数换候选持块观察点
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
        （保持抬升不释放，不回退空载观察位猜测）；上限后走恢复链（#1399：恢复
        帧红块在原位 = 明确掉落不释放）。"""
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
        assert result.recovery is not None
        assert result.recovery.kind == "dropped"

    @pytest.mark.asyncio
    async def test_unconfirmed_then_confirmed_records_failure_count(self):
        """复拍失败一次后确认：步仍成功，但失败计数如实累计（全阶段共享单一计数，
        复拍失败不是无限免费重试——成功路径的已完成步骤报告投影如实保留计数）；
        复拍失败证据（观察帧 evidence_ids）随失败记录透传（证据链闭环）。"""
        explorer = FakeExplorer(
            frames={
                "carried_recheck": [
                    replace(recheck_frame("红", "黄", block_on_slot=False), evidence_ids=("ev-unconfirmed",)),
                    carried_tray_frame("红", "黄"),
                ],
            },
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer)

        assert result.failure is None
        stats = ctx.workspace.step_stats(1)
        assert stats.count == 1
        assert stats.stages == ("carry_confirm",)
        assert stats.failures[0].reason == "carried_unconfirmed"
        assert stats.failures[0].evidence_ids == ("ev-unconfirmed",)

    @pytest.mark.asyncio
    async def test_max_tries_fails_records_count_and_recovery(self):
        """携带全程未确认达到本步失败次数上限（STEP_MAX_FAILURES，收敛自
        STEP_MAX_FAILURES 口径）：workspace 计数 = 上限（阶段不再获得
        无限重试额度），恢复结果（dropped）随恢复状态记录，不带任何放置关系；
        复拍失败证据随记录透传。"""
        explorer = FakeExplorer(
            default=lambda: replace(recheck_frame("红", "黄", block_on_slot=False), evidence_ids=("ev-carry",)),
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer)

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        stats = ctx.workspace.step_stats(1)
        assert stats.count == STEP_MAX_FAILURES
        assert stats.stages == ("carry_confirm",) * STEP_MAX_FAILURES
        assert all(failure.evidence_ids == ("ev-carry",) for failure in stats.failures)
        # 恢复状态已记录：dropped（明确掉落不释放），不建立任何放置关系
        assert stats.recovery is not None
        assert stats.recovery.kind is StepRecoveryKind.DROPPED
        assert stats.recovery.instance_id == result.recovery.instance_id
        assert ctx.workspace.relation_for_block(result.recovery.instance_id) is None
        assert ctx.workspace.block_on_block_relation(result.recovery.instance_id) is None

    @pytest.mark.asyncio
    async def test_failures_accumulate_across_stages_until_step_skipped(self):
        """跨阶段累计与上限跳过：第 1 次复拍未确认（CARRY_CONFIRM）+ 第 2 次空帧
        板状态不可信（BOARD_RECHECK，单次安全失败）→ 本步失败收口统一进恢复链
        （终审 Spec P2-1：抓取后一切失败收口都先恢复——恢复帧红块在原位 = 明确
        掉落不释放）；失败计数跨阶段累计（2 次）、阶段序列保序。"""
        explorer = FakeExplorer(
            frames={
                "carried_recheck": [
                    recheck_frame("红", "黄", block_on_slot=False),  # 携带未确认
                    make_snapshot(),  # 空帧：无拟合 = 板状态不可信（三态闸判 INCONSISTENT）
                ],
            },
            source_blocks=("RED",),
        )

        ctx, result = await _execute(explorer)

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert "place" not in ctx.robot.calls  # 明确掉落：不释放
        stats = ctx.workspace.step_stats(1)
        assert stats.count == 2
        assert stats.stages == ("carry_confirm", "board_recheck")
        # 非携带确认上限收口同样进恢复链（终审 Spec P2-1）：恢复帧显示源区红块
        # 在原位 → dropped（明确掉落不释放）
        assert stats.recovery is not None
        assert stats.recovery.kind is StepRecoveryKind.DROPPED
