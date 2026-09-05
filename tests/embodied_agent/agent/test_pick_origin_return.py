# SPDX-License-Identifier: Apache-2.0
"""#1399 携带失败原位放回与安全释放（PickOrigin + 恢复链行为矩阵）。

**抓取成功（pick 成功）后的一切本步失败收口都进入恢复链**（#1335 §八 /
9-05 统一排期决议，终审 Spec P2-1）——携带复核上限（CARRIED_UNCONFIRMED）、
板状态 INCONSISTENT / 目标不可解析（TRAY_POSE_UNCERTAIN 等单次裁决）与放置
动作未完成（PLACE_ACTION_FAILED）同一入口 ``_with_recovery``。恢复链编排：

1. 原位优先放回：哪里拿的放哪里，保留原抓取方向 yaw；释放前当前帧确认原位可放
   （原位容差内无任何块实体）；
2. 原位不可用 → 预配置安全释放位候选（config 有序逐个尝试，必须当前帧确认为空；
   该处若有实体必须是已确认落槽承载块且顶面可从步骤快照解析 = 承载顶面基准，
   存在未确认实体 = 弃用试下一候选）；
3. 明确掉落（恢复帧原位出现被携带色块 = 块已不在吸盘上）→ 不释放、实例轨迹失效；
4. 原位 + 全部安全位不可用 → not_recovered（failure_code 细分，绝不在未知位置释放）。

原位放回/安全释放都不建立任何放置关系（不调 record_block_on_slot/record_block_on_block）、
保留同一 instance_id 与有效块高，只发布新的位置/轨迹 revision；当前步骤失败收口
（failure 保留原失败码，如 CARRIED_UNCONFIRMED/TRAY_POSE_UNCERTAIN），恢复结果随
``AssemblyStepResult.recovery`` 返回。替身只伪造 I/O（FakeExplorer 脚本帧 /
RecordingRobot 点位表），恢复目标组装、承载顶面解析与位点判定全部复用生产实现。
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly.step import AssemblyStepFailure, PlacementConfirmation
from embodied_agent.agent.workspace import StepRecoveryKind
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.config import AppConfig
from embodied_agent.vision.models import BlockMeasurement, HeightQuality
from robot_protocol.pose import RobotPose
from robot_protocol.workspace_keys import constellation_key

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import (  # noqa: E402
    FakeExplorer,
    RecordingRobot,
    StepEnv,
    carried_tray_frame,
    make_executor,
    make_snapshot,
    recheck_frame,
    six_direct_slots,
    slot_obs,
    slot_priors,
    source_block_frame,
)
from test_assembly_step_order import RecordingVision, make_motion  # noqa: E402
from testkit_data import (  # noqa: E402
    AWAY_POSE,
    tray_baseline_submission,
)

_SESSION = "recovery-test"

# 源区块排布基点（step_testkit.source_block_frame 的 _SOURCE_BLOCK_BASE_XY）：
# 首个被定位块即红块原位
_ORIGIN_XY = (0.10, -0.20)
# 预配置安全释放位候选（config.recovery_safe_release_xy_m）：远离托盘网格与源区
# 原位、彼此间隔 > 位点判定容差
_SAFE_SPOT_1 = (0.32, -0.32)
_SAFE_SPOT_2 = (0.38, -0.34)
_RELEASE_CLEARANCE_M = 0.010
# 测试网格世界台面 z=0（VmHeightSeam 缺省）；槽底接触高度 0.06（RecordingVision
# 存档口径）——两平面分离，承载顶面基准断言必须按槽底解算（评审 P1）
_TABLE_TOUCH_Z = 0.0
_SLOT_FLOOR_Z = 0.06
_CARRIED_HEIGHT_M = 0.030
# 持块工具邻域半径（与生产 _HELD_TOOL_VICINITY_M 对齐）：恢复帧拍照位姿（工具）
# 附近判为持块候选
_HELD_TOOL_VICINITY_M = 0.15


def _recovery_config() -> AppConfig:
    """携带失败恢复配置（#1399 配置缝）：安全释放位候选（有序）+ 释放安全余量。"""
    return AppConfig(
        release_clearance_m=_RELEASE_CLEARANCE_M,
        recovery_safe_release_xy_m=[list(_SAFE_SPOT_1), list(_SAFE_SPOT_2)],
    )


def recovery_frame(*blocks: tuple[str, tuple[float, float]], capture_pose: RobotPose | None = None):
    """恢复观察帧（#1399）：六槽直接观测 + 指定色世界块候选（slot_obs 形态，
    远离托盘网格的候选经生产归类进 active_blocks）。``capture_pose`` 可注入
    （持块候选排除测试：工具相对位置判定依赖恢复帧拍照位姿）。"""
    slots = six_direct_slots()
    for color, xy in blocks:
        slots.append(slot_obs(color, xy))
    snapshot = make_snapshot(tray_slots=slots)
    if capture_pose is not None:
        snapshot = replace(snapshot, capture_pose=capture_pose)
    return snapshot


def _unconfirmed_frames() -> list:
    """目标侧携带复核帧：六槽无被携带块候选（每次复核都 UNCONFIRMED）。"""
    return [recheck_frame("红", "黄", block_on_slot=False) for _ in range(3)]


async def _execute(explorer, *, config=None, vision=None, robot=None):
    """生产口径执行一步（begin_step 冻结 → execute → end_step），返回 (ctx, result)。

    ``vision`` 可注入自定义视觉替身（plane_revision_stale 等档案过期闸场景）；
    ``robot`` 可注入记录型替身（释放失败根因 cause 场景）。
    """
    robot = robot if robot is not None else RecordingRobot(pose=AWAY_POSE)
    ctx = StepEnv(robot, vision if vision is not None else RecordingVision(), explorer=explorer)
    submission, profile = tray_baseline_submission(slot_priors())
    ctx.workspace.record_tray_baseline(submission, profile=profile)
    try:
        ctx.heights.snapshot(_SESSION)
    except RuntimeError:
        ctx.heights.start_session(_SESSION)  # 幂等开启（生产一次/局）
    snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)
    executor = make_executor(
        ctx.robot,
        ctx.vision,
        ctx.workspace,
        ctx.log,
        explorer=ctx.explorer,
        sites=ctx.sites,
        heights=ctx.heights,
        height_builder=ctx.height_builder,
        config=config,
    )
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


def _carried_unconfirmed_explorer(*, recovery: list) -> FakeExplorer:
    """携带全程未确认 + 指定恢复观察帧的脚本回放替身。

    block_locate 用脚本帧定位红块（source_blocks 关闭自动追加，避免恢复帧
    静态回放同色块导致误判掉落），carried_recheck 三次未确认触发恢复链。
    """
    return FakeExplorer(
        frames={
            "block_locate": [source_block_frame("RED")],
            "carried_recheck": _unconfirmed_frames(),
            "recovery_check": recovery,
        },
        source_blocks=(),
    )


class TestReturnToPickOrigin:
    """原位优先放回（#1399 决议 1/3/5/6）：哪里拿的放哪里，保留 instance_id/块高/
    原 yaw，不建立放置关系，当前步骤失败收口。"""

    @staticmethod
    def _assert_identity_preserved(ctx, instance_id: str) -> None:
        """同实例移动保高（#1397/#1399）：恢复结果实例在高度档案中仍有有效记录
        （身份连续 = 未重建/未失效，块高可继续消费）。"""
        assert instance_id
        assert ctx.heights.height_revision(session_id=_SESSION, instance_id=instance_id) is not None

    @pytest.mark.asyncio
    async def test_unconfirmed_conservative_returns_to_origin(self):
        """携带复核全程未确认（UNCONFIRMED，无法证明掉落）→ 保守视为持有走原位
        放回：恢复帧原位空（块被携带）→ returned_to_origin；保留同一 instance_id
        与有效块高、保留原抓取方向 yaw、不建立任何放置关系；failure 保留
        CARRIED_UNCONFIRMED（当前步骤失败收口，后续自动流程继续）。"""
        explorer = _carried_unconfirmed_explorer(recovery=[make_snapshot()])  # 恢复帧原位空
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "returned_to_origin"
        assert recovery.xy_m == _ORIGIN_XY  # 哪里拿的放哪里
        # z = 台面接触高度(0) + 块高(0.030) + release_clearance(0.010)
        assert recovery.z_m == pytest.approx(_TABLE_TOUCH_Z + _CARRIED_HEIGHT_M + _RELEASE_CLEARANCE_M, abs=1e-12)
        assert "place" in ctx.robot.calls  # 恢复释放经 place 语义
        # 原位放回保留原抓取方向 yaw（恢复目标角度 = 抓取目标角度）
        assert ctx.robot.picks[0].angle_deg == pytest.approx(ctx.robot.places[-1].angle_deg)
        # 同一 instance_id 与有效块高保留（同实例移动保高，#1397 已实现）
        self._assert_identity_preserved(ctx, recovery.instance_id)
        # 不建立任何放置关系（原位放回非叠放/入槽）
        assert ctx.workspace.relation_for_block(recovery.instance_id) is None
        # 恢复观察帧留痕
        assert any(call[0] == "recovery_check" for call in ctx.explorer.observe_calls)

    @pytest.mark.asyncio
    async def test_origin_return_numeric_anchor_and_yaw(self):
        """原位放回数值锚：释放 z = 台面 + 块高 + 配置 release_clearance；角度 =
        原抓取 yaw（source_block_frame 框角 5.0°）；高度档案 revision 经当前查询
        校验一致（同实例移动保高，#1397 已实现）。"""
        explorer = _carried_unconfirmed_explorer(recovery=[make_snapshot()])
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.recovery is not None
        assert result.recovery.kind == "returned_to_origin"
        assert result.recovery.z_m == pytest.approx(0.040, abs=1e-12)
        assert ctx.robot.places[-1].angle_deg == pytest.approx(5.0)
        # 高度档案 revision 当前查询一致（恢复链前置闸通过，旧高度未被重测作废）
        assert ctx.heights.height_revision(session_id=_SESSION, instance_id=result.recovery.instance_id) >= 1


class TestSafetyRelease:
    """原位不可用 → 预配置安全释放位（#1399 决议 2/6）：台面基准 / 承载顶面基准 /
    release_clearance；不建立放置关系。"""

    @pytest.mark.asyncio
    async def test_origin_occupied_falls_to_first_safe_spot_on_table(self):
        """原位占用（容差内出现未确认块）→ 安全释放位候选：首个候选当前帧确认为空
        → recovery_released（台面基准 z = 台面 + 块高 + clearance）。"""
        explorer = _carried_unconfirmed_explorer(recovery=[recovery_frame(("BLUE", _ORIGIN_XY))])
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "recovery_released"
        assert recovery.xy_m == _SAFE_SPOT_1  # 有序候选首个可用
        assert recovery.z_m == pytest.approx(_TABLE_TOUCH_Z + _CARRIED_HEIGHT_M + _RELEASE_CLEARANCE_M, abs=1e-12)
        assert "place" in ctx.robot.calls
        # 释放位点落在安全候选而非原位/承载块
        assert recovery.xy_m != _ORIGIN_XY
        assert ctx.workspace.relation_for_block(recovery.instance_id) is None

    @pytest.mark.asyncio
    async def test_safe_spot_with_confirmed_support_block_uses_support_top(self):
        """安全释放位有已确认落槽承载块且顶面可从步骤快照解析 → 承载顶面基准释放
        （顶面 = 槽底存档平面 + 承载块高，与叠放路径同基准；z = 承载顶面 + 被携带
        块高 + clearance；这不是叠放，不建立任何放置关系）。"""
        support_height = 0.028
        explorer = FakeExplorer(
            frames={
                "block_locate": [source_block_frame("RED")],
                "carried_recheck": _unconfirmed_frames(),
                # seed 帧在同一 explorer 会话先建承载块轨迹，恢复帧同位置复现 →
                # 生产关联复用同一 instance_id（已确认落槽承载块）
                "seed_support": [recovery_frame(("GREEN", _SAFE_SPOT_1))],
                "recovery_check": [recovery_frame(("BLUE", _ORIGIN_XY), ("GREEN", _SAFE_SPOT_1))],
            },
            source_blocks=(),
        )
        robot = RecordingRobot(pose=AWAY_POSE)
        ctx = StepEnv(robot, RecordingVision(), explorer=explorer)
        submission, profile = tray_baseline_submission(slot_priors())
        ctx.workspace.record_tray_baseline(submission, profile=profile)
        ctx.heights.start_session(_SESSION)
        # 预置承载块轨迹（同一 explorer 会话）+ 固连关系 + 高度记录（公开接口）；
        # 承载块顶面接触高度 = 槽底存档平面(0.06) + 块高(0.028) = 0.088
        seeded = await ctx.explorer.observe_at_current(
            site=ctx.sites.sites_for("block_area")[0],
            stage="seed_support",
            session_id=_SESSION,
            roles=("block_area",),
        )
        green = seeded.active_blocks(color="GREEN")
        assert len(green) == 1
        support_id = green[0].instance_id
        ctx.workspace.register_instance_color(support_id, "GREEN")
        ctx.workspace.record_block_on_slot(
            instance_id=support_id, slot_id=constellation_key("tray", "GREEN"), reason="placement_action"
        )
        ctx.heights.record_multiview(
            session_id=_SESSION,
            measurement=BlockMeasurement(
                instance_id=support_id,
                color="绿",
                size_mm=30.0,
                top_contact_z_m=_SLOT_FLOOR_Z + support_height,
                top_world_z_m=None,
                height_m=support_height,
                bound_frame_id="seed-support",
                quality=HeightQuality(status="valid"),
                xy_m=_SAFE_SPOT_1,
                angle_deg=0.0,
                capture_pose=RobotPose(x=0.3, y=0.3, z=0.15),
                evidence_ids=("seed-support-ev",),
            ),
        )
        snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)
        executor = make_executor(
            ctx.robot,
            ctx.vision,
            ctx.workspace,
            ctx.log,
            explorer=ctx.explorer,
            sites=ctx.sites,
            heights=ctx.heights,
            height_builder=ctx.height_builder,
            config=_recovery_config(),
        )
        try:
            result = await executor.execute(
                AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
                motion=make_motion(ctx),
                session_id=_SESSION,
                height_snapshot=snapshot,
            )
        finally:
            ctx.heights.end_step(session_id=_SESSION, step=1)

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "recovery_released"
        assert recovery.xy_m == _SAFE_SPOT_1
        # 承载顶面基准（评审 P1）：z = 槽底(0.06) + 承载块高(0.028) + 被携带块高(0.030)
        # + clearance(0.010) = 0.128（不是台面 0.0 基准的 0.068——后者会插入承载块内部）
        assert recovery.z_m == pytest.approx(
            _SLOT_FLOOR_Z + support_height + _CARRIED_HEIGHT_M + _RELEASE_CLEARANCE_M, abs=1e-12
        )
        # 这不是叠放：不建立任何放置关系
        assert ctx.workspace.relation_for_block(recovery.instance_id) is None
        assert ctx.workspace.block_on_block_relation(recovery.instance_id) is None

    @pytest.mark.asyncio
    async def test_all_safe_spots_unavailable_not_recovered(self):
        """原位占用 + 全部安全位存在未确认实体 → not_recovered（failure_code=
        no_safe_release_spot）：保持抬升不释放（无 place），绝不在未知位置释放。"""
        explorer = _carried_unconfirmed_explorer(
            recovery=[
                recovery_frame(
                    ("BLUE", _ORIGIN_XY),
                    ("GREEN", _SAFE_SPOT_1),
                    ("PURPLE", _SAFE_SPOT_2),
                )
            ]
        )
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "not_recovered"
        assert recovery.failure_code == "no_safe_release_spot"
        # 全部候选因「未确认实体」弃用（未进入释放尝试）→ cause 无细分根因
        assert recovery.cause is None
        assert "place" not in ctx.robot.calls

    @pytest.mark.asyncio
    async def test_all_unavailable_keeps_last_release_cause(self):
        """全不可用收口保留最近一次候选释放失败细分（#1399 评审 P2-2）：候选可放但
        释放运动失败 → failure_code 聚合 no_safe_release_spot + cause=release_failed
        （根因不丢，#1400 报告消费可分辨）。"""
        explorer = _carried_unconfirmed_explorer(recovery=[recovery_frame(("BLUE", _ORIGIN_XY))])
        ctx, result = await _execute(explorer, config=_recovery_config(), robot=_FailPlaceRobot())

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "not_recovered"
        assert recovery.failure_code == "no_safe_release_spot"
        assert recovery.cause == "release_failed"


class TestHeldCandidate:
    """持块候选排除（#1399 评审 P2-1）：恢复帧在持块状态拍摄，吸盘上的持块会进
    active_blocks——按「与工具相对位置」排除（中心距恢复帧拍照位姿 ≤
    _HELD_TOOL_VICINITY_M），不使位点恒定「占用」或误判「明确掉落」。"""

    @pytest.mark.asyncio
    async def test_held_block_within_origin_tolerance_not_dropped(self):
        """持块自身落入原位容差内（工具相对位置在邻域内）→ 判为持块候选排除：
        原位不被判占用、不被误判「明确掉落」→ 走原位放回（returned_to_origin）。"""
        # 恢复帧拍照位姿（工具）贴近原位：持块（红块在原位）中心在工具邻域内
        tool = RobotPose(x=_ORIGIN_XY[0] + 0.02, y=_ORIGIN_XY[1], z=0.15)
        explorer = _carried_unconfirmed_explorer(recovery=[recovery_frame(("RED", _ORIGIN_XY), capture_pose=tool)])
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "returned_to_origin"  # 非 dropped：持块被排除
        assert "place" in ctx.robot.calls
        # 未误判掉落：不失效实例
        assert not any(reason == "dropped_recovery" for _session, _ids, reason in ctx.explorer.invalidate_calls)


class TestSpotMultiEntity:
    """位点多实体逐一校验（#1399 评审 P2-3 / S-P2-2）：位点容差内全部实体逐一
    校验，任一未确认实体 = 该候选不可用（试下一候选）。"""

    @pytest.mark.asyncio
    async def test_first_confirmed_second_unconfirmed_rejects_spot(self):
        """SAFE_SPOT_1 同时有「已确认落槽承载块」+「未确认实体」→ 存在未确认实体
        = 该候选不可用（不只验列表头）→ 落到 SAFE_SPOT_2（台面基准）释放。"""
        support_height = 0.028
        explorer = FakeExplorer(
            frames={
                "block_locate": [source_block_frame("RED")],
                "carried_recheck": _unconfirmed_frames(),
                "seed_support": [recovery_frame(("GREEN", _SAFE_SPOT_1))],
                # 位点同时出现确认绿块（seed 轨迹）+ 未确认紫块
                "recovery_check": [
                    recovery_frame(("BLUE", _ORIGIN_XY), ("GREEN", _SAFE_SPOT_1), ("PURPLE", _SAFE_SPOT_1))
                ],
            },
            source_blocks=(),
        )
        robot = RecordingRobot(pose=AWAY_POSE)
        ctx = StepEnv(robot, RecordingVision(), explorer=explorer)
        submission, profile = tray_baseline_submission(slot_priors())
        ctx.workspace.record_tray_baseline(submission, profile=profile)
        ctx.heights.start_session(_SESSION)
        seeded = await ctx.explorer.observe_at_current(
            site=ctx.sites.sites_for("block_area")[0],
            stage="seed_support",
            session_id=_SESSION,
            roles=("block_area",),
        )
        support_id = seeded.active_blocks(color="GREEN")[0].instance_id
        ctx.workspace.register_instance_color(support_id, "GREEN")
        ctx.workspace.record_block_on_slot(
            instance_id=support_id, slot_id=constellation_key("tray", "GREEN"), reason="placement_action"
        )
        ctx.heights.record_multiview(
            session_id=_SESSION,
            measurement=BlockMeasurement(
                instance_id=support_id,
                color="绿",
                size_mm=30.0,
                top_contact_z_m=_SLOT_FLOOR_Z + support_height,
                top_world_z_m=None,
                height_m=support_height,
                bound_frame_id="seed-support",
                quality=HeightQuality(status="valid"),
                xy_m=_SAFE_SPOT_1,
                angle_deg=0.0,
                capture_pose=RobotPose(x=0.3, y=0.3, z=0.15),
                evidence_ids=("seed-support-ev",),
            ),
        )
        snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)
        executor = make_executor(
            ctx.robot,
            ctx.vision,
            ctx.workspace,
            ctx.log,
            explorer=ctx.explorer,
            sites=ctx.sites,
            heights=ctx.heights,
            height_builder=ctx.height_builder,
            config=_recovery_config(),
        )
        try:
            result = await executor.execute(
                AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
                motion=make_motion(ctx),
                session_id=_SESSION,
                height_snapshot=snapshot,
            )
        finally:
            ctx.heights.end_step(session_id=_SESSION, step=1)

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "recovery_released"
        assert recovery.xy_m == _SAFE_SPOT_2  # SAFE_SPOT_1 因未确认实体弃用
        assert recovery.z_m == pytest.approx(_TABLE_TOUCH_Z + _CARRIED_HEIGHT_M + _RELEASE_CLEARANCE_M, abs=1e-12)
        assert any(
            "recovery_candidate_unavailable" in d or action == "recovery_candidate_unavailable"
            for _m, action, d in ctx.log_recorder.logs
        )


class _FailPlaceRobot(RecordingRobot):
    """恢复释放运动失败注入（#1399 评审 P2-2）：place_at 恒返回 False。"""

    async def place_at(self, target, speeds=None, *, tray_key=None):
        self.calls.append("place")
        return False


class _ChangingPlaneVision(RecordingVision):
    """平面 revision 变化注入（#1399 评审 P3-2）：第一次查询（_pick 冻结）返回 1，
    后续查询（恢复链前置闸）返回 2 → plane_revision_stale。"""

    def __init__(self):
        super().__init__()
        self._plane_calls = 0

    def plane_revision(self):
        self._plane_calls += 1
        return 1 if self._plane_calls == 1 else 2


class TestStaleGuards:
    """step 级档案过期前置闸（#1399 评审 P3-2）：平面/高度档案在抓取后重标定/重测
    = 旧坐标/旧高度作废 → not_recovered（不得在未知位置释放）。"""

    @pytest.mark.asyncio
    async def test_plane_revision_stale_blocks_recovery(self):
        """平面存档在抓取后重标定：恢复链前置闸判旧恢复坐标作废 →
        not_recovered(plane_revision_stale)，不释放。"""
        explorer = _carried_unconfirmed_explorer(recovery=[make_snapshot()])
        ctx, result = await _execute(explorer, config=_recovery_config(), vision=_ChangingPlaneVision())

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "not_recovered"
        assert recovery.failure_code == "plane_revision_stale"
        assert "place" not in ctx.robot.calls
        assert any(action == "recovery_plane_stale" for _m, action, _d in ctx.log_recorder.logs)

    @pytest.mark.asyncio
    async def test_height_revision_stale_blocks_recovery(self):
        """高度档案在抓取后重测：恢复链前置闸（当前档案 revision ≠ PickOrigin 冻结
        revision）判旧高度作废 → not_recovered(height_revision_stale)，不释放。"""
        explorer = FakeExplorer(
            frames={
                "block_locate": [source_block_frame("RED")],
                "carried_recheck": _unconfirmed_frames(),
                "seed_origin": [source_block_frame("RED")],
                "recovery_check": [make_snapshot()],
            },
            source_blocks=(),
        )
        robot = RecordingRobot(pose=AWAY_POSE)
        ctx = StepEnv(robot, RecordingVision(), explorer=explorer)
        submission, profile = tray_baseline_submission(slot_priors())
        ctx.workspace.record_tray_baseline(submission, profile=profile)
        ctx.heights.start_session(_SESSION)
        # 预置红块轨迹（与 step block_locate 同位置复现 → 复用同一 instance_id）
        seeded = await ctx.explorer.observe_at_current(
            site=ctx.sites.sites_for("block_area")[0],
            stage="seed_origin",
            session_id=_SESSION,
            roles=("block_area",),
        )
        red = seeded.active_blocks(color="RED")
        assert len(red) == 1
        red_id = red[0].instance_id

        def _measure(height_m=0.030) -> BlockMeasurement:
            return BlockMeasurement(
                instance_id=red_id,
                color="红",
                size_mm=30.0,
                top_contact_z_m=0.030,
                top_world_z_m=None,
                height_m=height_m,
                bound_frame_id="seed-origin",
                quality=HeightQuality(status="valid"),
                xy_m=_ORIGIN_XY,
                angle_deg=0.0,
                capture_pose=RobotPose(x=0.3, y=0.3, z=0.15),
                evidence_ids=("seed-origin-ev",),
            )

        ctx.heights.record_multiview(session_id=_SESSION, measurement=_measure())  # revision 1
        snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)
        # 步级快照冻结（revision 1）；此后 live 服务重测登记 revision 2——恢复链
        # 前置闸查 live revision ≠ PickOrigin 冻结 revision → stale
        ctx.heights.record_multiview(session_id=_SESSION, measurement=_measure())
        executor = make_executor(
            ctx.robot,
            ctx.vision,
            ctx.workspace,
            ctx.log,
            explorer=ctx.explorer,
            sites=ctx.sites,
            heights=ctx.heights,
            height_builder=ctx.height_builder,
            config=_recovery_config(),
        )
        try:
            result = await executor.execute(
                AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
                motion=make_motion(ctx),
                session_id=_SESSION,
                height_snapshot=snapshot,
            )
        finally:
            ctx.heights.end_step(session_id=_SESSION, step=1)

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "not_recovered"
        assert recovery.failure_code == "height_revision_stale"
        assert "place" not in ctx.robot.calls
        assert any(action == "recovery_height_stale" for _m, action, _d in ctx.log_recorder.logs)


class TestDropped:
    """明确掉落（#1399 决议 4）：原位置出现被携带色块 = 块已不在吸盘上 → 不做任何
    放回/释放动作，实例轨迹失效，当前步骤失败收口。"""

    @pytest.mark.asyncio
    async def test_dropped_no_release_and_instance_invalidated(self):
        explorer = _carried_unconfirmed_explorer(recovery=[recovery_frame(("RED", _ORIGIN_XY))])
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.failure is AssemblyStepFailure.CARRIED_UNCONFIRMED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "dropped"
        assert "place" not in ctx.robot.calls  # 不释放
        # 实例轨迹失效（身份连续性失效，不再按旧身份继续抓放）
        assert recovery.instance_id is not None
        assert any(
            session == _SESSION and reason == "dropped_recovery" and recovery.instance_id in ids
            for session, ids, reason in ctx.explorer.invalidate_calls
        )
        assert any(action == "recovery_dropped" for _m, action, _d in ctx.log_recorder.logs)


class TestRecoveryWorkspaceState:
    """恢复结果在 workspace 聚合留痕（#1400：恢复状态/失败统计单一事实源），
    恢复释放不建立任何放置关系。"""

    @pytest.mark.asyncio
    async def test_returned_to_origin_records_recovery_state_for_report(self):
        """原位放回成功：workspace 记录 returned_to_origin 恢复状态（含 cause=None 与
        轨迹快照 revision），失败计数累计到上限；零放置关系。"""
        explorer = _carried_unconfirmed_explorer(recovery=[make_snapshot()])
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.recovery is not None
        stats = ctx.workspace.step_stats(1)
        assert stats.count == 3  # 三次复拍失败全部累计（全阶段共享单一计数）
        assert stats.stages == ("carry_confirm",) * 3
        assert stats.recovery is not None
        assert stats.recovery.kind is StepRecoveryKind.RETURNED_TO_ORIGIN
        assert stats.recovery.cause is None
        assert stats.recovery.xy_m == _ORIGIN_XY
        assert stats.recovery.snapshot_revision is not None  # 轨迹 revision 语义留痕
        instance_id = result.recovery.instance_id
        assert ctx.workspace.relation_for_block(instance_id) is None
        assert ctx.workspace.block_on_block_relation(instance_id) is None

    @pytest.mark.asyncio
    async def test_recovery_released_records_state_without_relations(self):
        """原位占用 → 安全释放位（RECOVERY_RELEASED）：workspace 记录恢复状态、
        不建立 BlockOnSlot/BlockOnBlock 关系（#1400 决议 5 的 workspace 断面断言）。"""
        explorer = _carried_unconfirmed_explorer(recovery=[recovery_frame(("BLUE", _ORIGIN_XY))])
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.recovery is not None
        assert result.recovery.kind == "recovery_released"
        stats = ctx.workspace.step_stats(1)
        assert stats.recovery is not None
        assert stats.recovery.kind is StepRecoveryKind.RECOVERY_RELEASED
        assert stats.recovery.xy_m == _SAFE_SPOT_1
        assert stats.recovery.failure_code is None
        instance_id = result.recovery.instance_id
        assert ctx.workspace.relation_for_block(instance_id) is None
        assert ctx.workspace.block_on_block_relation(instance_id) is None


class TestPostPickFailureRecovery:
    """抓取成功后一切失败收口进恢复链（终审 Spec P2-1）。

    Board INCONSISTENT / TRAY_POSE_UNCERTAIN / TARGET_UNRESOLVED 等目标侧单次
    裁决失败不再「保持抬升直接收口、不进恢复链」——统一经 execute 的
    ``_with_recovery`` 进恢复链（原位优先放回 → 安全释放位；明确掉落不释放），
    恢复后不建立放置关系，下一独立步骤可正常从源区再抓取。
    """

    @pytest.mark.asyncio
    async def test_inconsistent_failure_recovers_to_origin(self):
        """板状态 INCONSISTENT（空帧无拟合，单次裁决失败 TRAY_POSE_UNCERTAIN）→
        恢复链被调用：恢复帧原位空 → returned_to_origin（原位放回）；failure 保留
        原失败码、恢复状态留痕、不建立任何放置关系。"""
        explorer = FakeExplorer(
            frames={
                "block_locate": [source_block_frame("RED")],
                # 空帧：无拟合 = 板状态不可信（三态闸判 INCONSISTENT，单次裁决收口）
                "carried_recheck": [make_snapshot()],
                "recovery_check": [make_snapshot()],  # 恢复帧原位空 → 原位放回
            },
            source_blocks=(),
        )
        ctx, result = await _execute(explorer, config=_recovery_config())

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "returned_to_origin"
        assert recovery.xy_m == _ORIGIN_XY
        assert "place" in ctx.robot.calls  # 恢复释放（原位放回）
        assert any(action == "recovery_returned" for _m, action, _d in ctx.log_recorder.logs)
        # 恢复状态进入 workspace 留痕；不建立任何放置关系
        stats = ctx.workspace.step_stats(1)
        assert stats.recovery is not None
        assert stats.recovery.kind is StepRecoveryKind.RETURNED_TO_ORIGIN
        assert ctx.workspace.relation_for_block(recovery.instance_id) is None
        assert ctx.workspace.block_on_block_relation(recovery.instance_id) is None

    @pytest.mark.asyncio
    async def test_place_action_failed_recovers_without_relation(self):
        """放置动作未完成（place_block 返回 False，终审 Spec P3-1）：与 _pick 同
        口径检查返回值——不提交关系、累计 PLACE 阶段失败，收口进恢复链（机器人
        释放恒失败 → not_recovered(release_failed)，绝不在未知位置释放）。"""
        explorer = FakeExplorer(
            frames={
                "block_locate": [source_block_frame("RED")],
                "carried_recheck": [carried_tray_frame("红", "黄")],
                "recovery_check": [make_snapshot()],
            },
            source_blocks=(),
        )
        ctx, result = await _execute(explorer, config=_recovery_config(), robot=_FailPlaceRobot())

        assert result.failure is AssemblyStepFailure.PLACE_ACTION_FAILED
        recovery = result.recovery
        assert recovery is not None
        assert recovery.kind == "not_recovered"
        assert recovery.failure_code == "release_failed"
        stats = ctx.workspace.step_stats(1)
        assert stats.count == 1
        assert stats.stages == ("place",)
        assert stats.failures[0].reason == "place_block_failed"
        instance_id = recovery.instance_id
        assert ctx.workspace.relation_for_block(instance_id) is None
        assert ctx.workspace.block_on_block_relation(instance_id) is None

    @pytest.mark.asyncio
    async def test_post_recovery_next_step_picks_cleanly(self):
        """持块失败恢复后下一步不被污染：第 1 步 INCONSISTENT 收口进恢复链（原位
        放回，夹爪释放、块落回源区）→ 第 2 步独立步骤从源区正常再抓取并完成放置
        （「下一步在持块状态再抓取」的场景不复存在：抓取前恢复链已释放/放回）。"""
        explorer = FakeExplorer(
            frames={
                # 第 1 步：定位 → INCONSISTENT（空帧）→ 恢复帧原位空（原位放回）
                "block_locate": [source_block_frame("RED"), source_block_frame("RED")],
                "carried_recheck": [make_snapshot(), carried_tray_frame("红", "黄")],
                "recovery_check": [make_snapshot()],
                # 第 2 步复检：目标侧确认（放置复检档 1 → CONFIRMED）
                "placement_check": [recheck_frame("红", "黄")],
            },
            source_blocks=(),
        )
        robot = RecordingRobot(pose=AWAY_POSE)
        ctx = StepEnv(robot, RecordingVision(), explorer=explorer)
        submission, profile = tray_baseline_submission(slot_priors())
        ctx.workspace.record_tray_baseline(submission, profile=profile)
        try:
            ctx.heights.snapshot(_SESSION)
        except RuntimeError:
            ctx.heights.start_session(_SESSION)  # 幂等开启（生产一次/局）
        executor = make_executor(
            ctx.robot,
            ctx.vision,
            ctx.workspace,
            ctx.log,
            explorer=ctx.explorer,
            sites=ctx.sites,
            heights=ctx.heights,
            height_builder=ctx.height_builder,
            config=_recovery_config(),
        )
        # 第 1 步（seq=1）：INCONSISTENT 收口进恢复链
        snapshot = ctx.heights.begin_step(session_id=_SESSION, step=1)
        try:
            result1 = await executor.execute(
                AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
                motion=make_motion(ctx),
                session_id=_SESSION,
                height_snapshot=snapshot,
            )
        finally:
            ctx.heights.end_step(session_id=_SESSION, step=1)
        assert result1.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result1.recovery is not None
        assert result1.recovery.kind == "returned_to_origin"
        assert "place" in ctx.robot.calls  # 恢复释放完成（夹爪不再持块）

        # 第 2 步（seq=2，独立步骤）：从源区正常再抓取并完成放置
        snapshot = ctx.heights.begin_step(session_id=_SESSION, step=2)
        try:
            result2 = await executor.execute(
                AssemblyTask(seq=2, block_color="红", target_kind="tray", target_color="黄"),
                motion=make_motion(ctx),
                session_id=_SESSION,
                height_snapshot=snapshot,
            )
        finally:
            ctx.heights.end_step(session_id=_SESSION, step=2)
        assert result2.failure is None
        assert result2.confirmation is PlacementConfirmation.CONFIRMED
        assert ctx.robot.calls.count("pick") == 2  # 第 2 步从源区真正再抓取
        # 第 2 步放置关系正常建立（恢复链路零污染）
        instance_id = result2.block_selection.instance_id
        assert ctx.workspace.relation_for_block(instance_id) is not None
        assert ctx.workspace.step_stats(1).count == 1  # 第 1 步失败计数独立
        assert ctx.workspace.step_stats(2).count == 0  # 第 2 步零失败
