# SPDX-License-Identifier: Apache-2.0
"""AssemblyRecovery 恢复协调测试（工包 F，issue #1815）。

L1 服务对象测试：真实 AssemblyRecovery 编排 + 只伪造 I/O 的替身（vision
检查/测量结果预设、motion 调用留痕与成败旋钮）。替身真实区分「运动指令
回执」与「视觉 carry 证据」：return_to_source 返回 True 不等于归还成功，
归还成功只由复检证据决定（不把方法返回 True 等同物理成功）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from embodied_agent.agent.context import AgentContext, CancellationGuard
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.tasks.assembly.models import (
    AssemblyPhase,
    AssemblyStepFailure,
    AssemblyStepResult,
    AssemblyStepState,
    PickOrigin,
    PlacementConfirmation,
    RecoveryDisposition,
)
from embodied_agent.agent.tasks.assembly.recovery import AssemblyRecovery
from embodied_agent.agent.tasks.assembly.sequence import AssemblySequenceError
from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner
from embodied_agent.agent.tasks.base import HaltRequired
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.agent.tasks.task_activity import TaskActivityKind
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.config import AppConfig
from embodied_agent.robot.placement.math import CarriedOrientation
from embodied_agent.speech.client.announcer import Announcer
from embodied_agent.vision.opencv.origin_inspection import CarriedInspection, OriginInspection
from embodied_agent.vision.surface_geometry import OriginReference, SurfaceMeasurement

# tests/agent 与 speech 目录入 sys.path（孤立运行自足）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import (  # noqa: E402
    FakeCompensation,
    LogRecorder,
    MockAI,
    make_station_provider,
)
from testkit_data import SOURCE_SUBS  # noqa: E402

from robot_protocol.pose import RobotPose  # noqa: E402

# 场景常量（本文件专用；位姿仅作帧记录用，不参与生产数学断言）
_OBS_POSE = RobotPose(x=0.30, y=-0.10, z=0.25, qw=1.0)
_GRASP_POSE = RobotPose(x=0.31, y=-0.10, z=0.10, qw=1.0)
_ORIGIN_XY = (0.32, -0.12)
_ORIGIN_ANGLE = 7.0
_TABLE_TOUCH_Z = 0.05
_BLOCK_HEIGHT = 0.03


def _make_state(phase: AssemblyPhase = AssemblyPhase.CARRIED) -> AssemblyStepState:
    """持块步状态（等高路径形态：geometry/origin/carried_orientation 齐）。"""
    geometry = SimpleNamespace(
        fingerprint="fp-test",
        contact_z=lambda surface: _TABLE_TOUCH_Z + _BLOCK_HEIGHT,  # 恢复只消费源顶 T+H
    )
    reference = OriginReference(
        image_path="origin.jpg",
        capture_pose=_OBS_POSE,
        color="红",
        center_xy_m=_ORIGIN_XY,
        angle_deg=_ORIGIN_ANGLE,
        corners_px=((1.0, 1.0), (30.0, 1.0), (30.0, 30.0), (1.0, 30.0)),
        geometry_fingerprint="fp-test",
    )
    state = AssemblyStepState(task=AssemblyTask(seq=2, block_color="红", target_kind="block", target_color="黄"))
    state.geometry = geometry
    state.origin = PickOrigin(reference)
    state.carried_orientation = CarriedOrientation(source_angle_deg=_ORIGIN_ANGLE, grasp_pose=_GRASP_POSE)
    state.phase = phase
    return state


class RecoveryVision:
    """恢复链视觉 I/O 替身：检查/测量结果按预设序列返回，采图恒成功。

    判定算法（empty/original_present 区分、携带基线比较）归生产 C 实现，
    本替身只预设其结论，不复刻任何比较逻辑。
    """

    def __init__(
        self,
        *,
        origin_states: list[str] | None = None,
        carried_state: str = "carried",
        return_recheck_failure: str | None = None,
    ):
        self._origin_states = list(origin_states) if origin_states is not None else ["empty"]
        self._carried_state = carried_state
        self._return_recheck_failure = return_recheck_failure
        self.captured = 0
        self.origin_calls = 0
        self.carried_calls: list[tuple[str, ...]] = []

    async def capture_task_card(self) -> str:
        self.captured += 1
        return f"frame_{self.captured}.jpg"

    async def inspect_source_origin(self, reference, capture_pose, *, waypoint, geometry):
        self.origin_calls += 1
        state = self._origin_states.pop(0) if self._origin_states else "unknown"
        return OriginInspection(
            state=state,
            image_path=f"origin_check_{waypoint}.jpg",
            capture_pose=capture_pose,
            geometry_fingerprint=geometry.fingerprint,
            reason="",
        )

    async def inspect_carried_block(self, color, captures, *, geometry):
        self.carried_calls.append(tuple(frame.waypoint for frame in captures))
        return CarriedInspection(
            state=self._carried_state,
            image_paths=tuple(frame.image_path for frame in captures),
            reason="",
        )

    async def measure_block_on_surface(
        self, color, capture_pose, *, waypoint, geometry, surface, expected_xy, support=None, reference_angle_deg=None
    ):
        return SurfaceMeasurement(
            surface=surface,
            selected=None if self._return_recheck_failure == "not_detected" else SimpleNamespace(),
            pixel=None,
            image_path="return_recheck.jpg",
            distance_m=None,
            assessment=None,
            failure=self._return_recheck_failure,
        )


class RecoveryMotion:
    """恢复链运动 I/O 替身：调用留痕 + 成败旋钮（指令回执 ≠ 物理成功）。"""

    def __init__(self, *, return_ok: bool = True):
        self.return_ok = return_ok
        self.calls: list[tuple] = []
        self.return_targets: list = []

    async def move_to_source_observation(self):
        self.calls.append(("goto", "source_main"))
        return True

    async def move_to_target_observation(self):
        self.calls.append(("goto", "target_main"))
        return True

    async def reobserve_target(self):
        self.calls.append(("goto", "target_reobs"))
        return True

    async def sample_source_prior(self, waypoint):
        self.calls.append(("goto", waypoint))
        return True

    async def sample_target_prior(self, waypoint):
        self.calls.append(("goto", waypoint))
        return True

    async def return_to_source(self, target, carried):
        self.calls.append(("return_to_source", target, carried))
        self.return_targets.append(target)
        return self.return_ok


class RecoveryRobot:
    """恢复链机械臂 I/O 替身：连接旋钮 + 固定位姿读取 + 无点位表（跳过判定恒不命中）。"""

    def __init__(self, *, connected: bool = True):
        self.is_connected = connected

    def waypoint_pose(self, name):
        return None

    async def get_pose(self):
        return _OBS_POSE


def _make_recovery(vision, robot=None, *, stations=None) -> AssemblyRecovery:
    return AssemblyRecovery(
        robot=robot or RecoveryRobot(),
        vision=vision,
        log=LogRecorder().log,
        cancel=CancellationGuard(),
        stations=stations if stations is not None else make_station_provider(),
    )


class TestReturnCarried:
    """流程 B：原位检查 → 携带证据 → 归还 → 复检。"""

    @pytest.mark.asyncio
    async def test_empty_and_carried_returns_block_with_source_top_target(self):
        """原位 empty + carry carried → 归还；目标 = 源顶 T+H、原始源角、origin 原始 xy。"""
        vision = RecoveryVision(origin_states=["empty"], carried_state="carried")
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.RETURNED
        target = motion.return_targets[0]
        assert target.x == _ORIGIN_XY[0]
        assert target.y == _ORIGIN_XY[1]
        assert target.z == pytest.approx(_TABLE_TOUCH_Z + _BLOCK_HEIGHT)  # 源顶 T+H，不减 press
        assert target.angle_deg == _ORIGIN_ANGLE
        assert "return_recheck.jpg" in outcome.image_paths

    @pytest.mark.asyncio
    async def test_original_present_means_not_picked_no_motion_no_release(self):
        """原位原块仍在 → not_picked：不释放、不归还、不发起任何放置运动。"""
        vision = RecoveryVision(origin_states=["original_present"])
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.NOT_PICKED
        assert motion.return_targets == []
        assert all(call[0] != "return_to_source" for call in motion.calls)

    @pytest.mark.asyncio
    async def test_origin_blocked_failed_no_release_no_home(self):
        """原位被占用 → failed 记失败继续（ADR 0030-3）：无归还运动、无 RELEASE/HOME。"""
        vision = RecoveryVision(origin_states=["blocked"])
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.FAILED
        assert motion.return_targets == []

    @pytest.mark.asyncio
    async def test_origin_unknown_exhausts_sub_stations_then_halts(self):
        """原位 unknown → 遍历子观察点重查；全部耗尽即 failed 记失败继续（ADR 0030-3）。"""
        vision = RecoveryVision(origin_states=["unknown"] * (1 + len(SOURCE_SUBS)))
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.FAILED
        gotos = [call for call in motion.calls if call[0] == "goto"]
        assert len(gotos) == 1 + len(SOURCE_SUBS)  # 主位 + 全部子点各查一次

    @pytest.mark.asyncio
    async def test_carried_unknown_failed_no_blind_release(self):
        """原位 empty 但携带证据 unknown → failed：视觉不知道不猜，不盲目释放不停机。"""
        vision = RecoveryVision(origin_states=["empty"], carried_state="unknown")
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.FAILED
        assert motion.return_targets == []

    @pytest.mark.asyncio
    async def test_carried_not_carried_failed_block_whereabouts_unknown(self):
        """原位 empty + 携带 not_carried → 块不在工具也不在原位，去向不明记 failed。"""
        vision = RecoveryVision(origin_states=["empty"], carried_state="not_carried")

        outcome = await _make_recovery(vision).recover(_make_state(), motion=RecoveryMotion())

        assert outcome.kind is RecoveryDisposition.FAILED

    @pytest.mark.asyncio
    async def test_return_motion_failure_halted(self):
        """归还运动未完成（指令 False）→ halted 进 ERROR 停留。"""
        vision = RecoveryVision(origin_states=["empty"], carried_state="carried")
        motion = RecoveryMotion(return_ok=False)

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.HALTED
        assert outcome.reason is not None and "运动未完成" in outcome.reason

    @pytest.mark.asyncio
    async def test_return_recheck_failure_failed_no_second_touch(self):
        """归还指令成功但复检位置超差 → failed（不触碰修正已放块，不停机）。"""
        vision = RecoveryVision(
            origin_states=["empty"], carried_state="carried", return_recheck_failure="position_out_of_tolerance"
        )
        motion = RecoveryMotion(return_ok=True)

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.FAILED
        assert motion.return_targets != []  # 归还运动确实发生（指令层成功）
        assert "不触碰修正" in outcome.reason

    @pytest.mark.asyncio
    async def test_hard_failure_disconnected_halted_without_motion(self):
        """硬故障（未连接）：不移动放回，直接 halted。"""
        vision = RecoveryVision()
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision, RecoveryRobot(connected=False)).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.HALTED
        assert motion.calls == []

    @pytest.mark.asyncio
    async def test_pick_in_progress_halted_orientation_missing(self):
        """pick 在途（未取得持块姿态）→ 去向不明 halted，不进入原位检查。"""
        state = _make_state(phase=AssemblyPhase.PICK_IN_PROGRESS)
        state.carried_orientation = None
        vision = RecoveryVision()
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(state, motion=motion)

        assert outcome.kind is RecoveryDisposition.HALTED
        assert motion.calls == []

    @pytest.mark.asyncio
    async def test_missing_origin_failed(self):
        """无原位基准（VM 兼容路径持块异常形态）→ 不能自动归还，记 failed。"""
        state = _make_state()
        state.origin = None
        outcome = await _make_recovery(RecoveryVision()).recover(state, motion=RecoveryMotion())
        assert outcome.kind is RecoveryDisposition.FAILED

    @pytest.mark.asyncio
    async def test_stop_interrupts_recovery_no_release(self):
        """用户 stop 优先打断恢复：取消原样上抛，不再派任何运动。"""
        cancel = CancellationGuard()
        cancel.request_cancel()
        recovery = AssemblyRecovery(
            robot=RecoveryRobot(),
            vision=RecoveryVision(),
            log=LogRecorder().log,
            cancel=cancel,
        )
        motion = RecoveryMotion()

        with pytest.raises(Exception) as exc_info:
            await recovery.recover(_make_state(), motion=motion)

        from embodied_agent.agent.context import TaskCancelledError

        assert isinstance(exc_info.value, TaskCancelledError)
        assert motion.calls == []


class TestVerifyReleased:
    """流程 A：release 后复检失败深查（携带证据区分三态）。"""

    @staticmethod
    def _released_state(recheck_failure: str | None) -> AssemblyStepState:
        state = _make_state(phase=AssemblyPhase.RECHECKED)
        state.recheck_measurement = SurfaceMeasurement(
            surface=None,
            selected=None if recheck_failure == "not_detected" else SimpleNamespace(),
            pixel=None,
            image_path="recheck.jpg",
            distance_m=None,
            assessment=None,
            failure=recheck_failure,
        )
        return state

    @pytest.mark.asyncio
    async def test_still_carried_routes_to_return_flow(self):
        """深查证明仍持有 → 转原位归还流程（empty+carried → returned）。"""
        vision = RecoveryVision(origin_states=["empty"], carried_state="carried")
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(self._released_state("position_out_of_tolerance"), motion=motion)

        assert outcome.kind is RecoveryDisposition.RETURNED
        assert motion.return_targets != []

    @pytest.mark.asyncio
    async def test_detached_with_landing_evidence_released_at_target(self):
        """已脱离 + 复检检出但位置不合格 → released_at_target：不二次触碰、保持占用。"""
        vision = RecoveryVision(carried_state="not_carried")
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(self._released_state("position_out_of_tolerance"), motion=motion)

        assert outcome.kind is RecoveryDisposition.RELEASED_AT_TARGET
        assert motion.return_targets == []

    @pytest.mark.asyncio
    async def test_detached_without_landing_evidence_failed(self):
        """已脱离但复检未检出（落点无证据）→ 去向不明记 failed（不停机，ADR 0030-3）。"""
        vision = RecoveryVision(carried_state="not_carried")

        outcome = await _make_recovery(vision).recover(self._released_state("not_detected"), motion=RecoveryMotion())

        assert outcome.kind is RecoveryDisposition.FAILED
        assert "落点无证据" in outcome.reason

    @pytest.mark.asyncio
    async def test_carried_unknown_failed(self):
        """深查携带状态无法确认 → failed（不以空托盘或原位 empty 单独证明 carry；
        ADR 0030-3：无法确认不再是停机理由，占用保留记失败继续整卡）。"""
        vision = RecoveryVision(carried_state="unknown")

        outcome = await _make_recovery(vision).recover(
            self._released_state("position_out_of_tolerance"), motion=RecoveryMotion()
        )

        assert outcome.kind is RecoveryDisposition.FAILED


class TestCarriedBaseline:
    """携带两帧基线：帧 A 复用原位检查帧、帧 B 换观察点（横向基线）。"""

    @pytest.mark.asyncio
    async def test_second_frame_uses_alternative_station(self):
        """携带检查两帧来自不同观察点（基线条件），且第一帧复用原位检查帧。"""
        vision = RecoveryVision(origin_states=["empty"], carried_state="carried")
        await _make_recovery(vision).recover(_make_state(), motion=RecoveryMotion())

        assert len(vision.carried_calls) == 1
        frames = vision.carried_calls[0]
        assert len(frames) == 2
        assert frames[0] != frames[1]  # 不同观察点（第一帧为复用帧 waypoint=""）

    @pytest.mark.asyncio
    async def test_no_second_station_failed_no_blind_release(self):
        """无子观察点可用（stations 未接线）→ 携带双帧不可得 → failed 不释放不停机。"""
        vision = RecoveryVision(origin_states=["empty"], carried_state="carried")
        recovery = AssemblyRecovery(
            robot=RecoveryRobot(),
            vision=vision,
            log=LogRecorder().log,
            cancel=CancellationGuard(),
            stations=None,
        )

        outcome = await recovery.recover(_make_state(), motion=RecoveryMotion())

        assert outcome.kind is RecoveryDisposition.FAILED
        assert "携带证据不可得" in outcome.reason


class TestHardFaultRouting:
    """硬故障路由（评审修复 SP1）：运动/通信/几何失效不派恢复运动。"""

    @pytest.mark.asyncio
    async def test_place_in_progress_halted_no_motion(self):
        """放置在途（place 运动中途故障形态）：臂位置未知，halted 且零运动。"""
        state = _make_state(phase=AssemblyPhase.PLACE_IN_PROGRESS)
        vision = RecoveryVision()
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(state, motion=motion)

        assert outcome.kind is RecoveryDisposition.HALTED
        assert "在途" in outcome.reason
        assert motion.calls == []
        assert vision.origin_calls == 0  # 未进入原位检查

    def test_is_hard_fault_recognizes_cause_chain(self):
        """is_hard_fault：沿 __cause__ 链识别运动/通信/几何硬故障（L0 纯函数）。"""
        from embodied_agent.agent.tasks.assembly.recovery import is_hard_fault
        from embodied_agent.robot.client import RobotCommandError
        from embodied_agent.vision.surface_geometry import GeometryChangedError

        soft = AssemblySequenceError("持块后承载不可再确认", state=_make_state())
        assert is_hard_fault(soft) is False  # 感知失败（无 cause）：可恢复

        motion_fault = AssemblySequenceError("place 失败", state=_make_state())
        motion_fault.__cause__ = RobotCommandError("AUBO 执行失败")
        assert is_hard_fault(motion_fault) is True

        link_fault = AssemblySequenceError("外层", state=_make_state())
        link_fault.__cause__ = AssemblySequenceError("内层", state=_make_state())
        link_fault.__cause__.__cause__ = ConnectionError("断连")
        assert is_hard_fault(link_fault) is True

        geo_fault = AssemblySequenceError("几何失效", state=_make_state())
        geo_fault.__cause__ = GeometryChangedError("指纹不符")
        assert is_hard_fault(geo_fault) is True

        assert is_hard_fault(RuntimeError("无 cause")) is False


class TestBlockedSubStationRetry:
    """原位 blocked 也试子观察点（评审修复 SP5，规格第 5 条）。"""

    @pytest.mark.asyncio
    async def test_origin_blocked_retries_sub_stations_then_failed(self):
        """主位 blocked → 遍历子点复核；全部 blocked/unknown 才 failed（无归还运动）。"""
        vision = RecoveryVision(origin_states=["blocked"] * (1 + len(SOURCE_SUBS)))
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.FAILED
        assert vision.origin_calls == 1 + len(SOURCE_SUBS)  # 主位 + 全部子点各查一次
        assert motion.return_targets == []

    @pytest.mark.asyncio
    async def test_origin_blocked_then_sub_station_empty_returns(self):
        """主位 blocked（视角受限）→ 子点复核 empty → 正常进入归还 → returned。"""
        vision = RecoveryVision(origin_states=["blocked", "empty"], carried_state="carried")
        motion = RecoveryMotion()

        outcome = await _make_recovery(vision).recover(_make_state(), motion=motion)

        assert outcome.kind is RecoveryDisposition.RETURNED
        assert motion.return_targets != []


class _ActivityGui:
    """runner 集成用 GUI 替身：只留痕 TaskActivity 推送。"""

    def __init__(self):
        self.activities = []

    def push_state(self, state):
        pass

    def push_activity(self, activity):
        self.activities.append(activity)

    def begin_task_image_session(self, kind):
        pass


class _RunnerVision(RecoveryVision):
    """runner 集成视觉替身：等高能力关闭（geometry 冻结 None，execute 不触达），恢复检查可预设。"""

    def surface_tasks_available(self):
        return False


def _make_runner(tmp_path, vision, *, stations=None):
    """真 AssemblyTaskRunner + 真 AssemblyRecovery，视觉/机械臂为 I/O 替身。"""
    config = AppConfig(_env_file=None)
    config.speech_assets_dir = str(tmp_path)
    speech = FakeSpeechClient()
    gui = _ActivityGui()
    ctx = AgentContext(
        config=config,
        speech=speech,
        announcer=Announcer(speech),
        vision=vision,
        robot=RecoveryRobot(),
        motion=SimpleNamespace(),  # execute_one 不触达（start 才需要）
        ai=MockAI(),
        workspace=AssemblyWorkspace(FakeCompensation()),
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        stations=ObservationStationStore(str(tmp_path / "stations.json")),
        gui=gui,
        logger=None,
    )
    cancel = CancellationGuard()
    recovery = AssemblyRecovery(
        robot=ctx.robot,
        vision=vision,
        log=LogRecorder().log,
        cancel=cancel,
        stations=stations if stations is not None else make_station_provider(),
    )
    return AssemblyTaskRunner(ctx, cancel, recovery=recovery), gui


_TASK = AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")


class TestExecuteOneIntegration:
    """runner 级接线闭环（评审修复 SP4）：execute_one → AssemblyRecovery → 派生。"""

    @pytest.mark.asyncio
    async def test_carried_permanent_failure_recovers_to_failed_and_continues(self, tmp_path, monkeypatch):
        """持块感知失败（无硬故障 cause）→ 归还 returned → 本步 failed 留痕、独立步继续。"""
        vision = _RunnerVision(origin_states=["empty"], carried_state="carried")
        runner, gui = _make_runner(tmp_path, vision)
        behavior = {"raise": True}
        normal_reached = []

        async def fake_execute(self, task, *, motion, geometry=None, state=None):
            if behavior["raise"]:
                state = _make_state()
                state.task = task
                raise AssemblySequenceError("持块后承载不可再确认", state=state)
            normal_reached.append(task.seq)
            return AssemblyStepResult(task=task, confirmation=PlacementConfirmation.CONFIRMED)

        import embodied_agent.agent.tasks.assembly.step as step_module

        monkeypatch.setattr(step_module.AssemblyStepExecutor, "execute", fake_execute)

        step = await runner.execute_one(_TASK, 2, motion=RecoveryMotion())

        assert step.status == "failed"
        assert step.recovery == "returned"
        assert step.reason == "sequence_error_returned"
        assert runner.automatic_recovery_allowed is True  # 已归还：无持块收尾允许
        assert runner.requires_reset is False
        kinds = [activity.kind for activity in gui.activities]
        assert TaskActivityKind.RECOVERY_STARTED in kinds
        assert TaskActivityKind.RECOVERY_COMPLETED in kinds

        # 独立步骤继续：第二步正常执行不再触发恢复
        behavior["raise"] = False
        step2 = await runner.execute_one(_TASK, 2, motion=RecoveryMotion())
        assert step2.status == "completed"
        assert normal_reached == [_TASK.seq]

    @pytest.mark.asyncio
    async def test_hard_fault_cause_halts_without_recovery_motion(self, tmp_path, monkeypatch):
        """硬故障 cause（连接断开，phase=carried）：不进入恢复运动，HaltRequired 直抛。"""
        vision = _RunnerVision()
        runner, _gui = _make_runner(tmp_path, vision)

        async def fake_execute(self, task, *, motion, geometry=None, state=None):
            state = _make_state()
            state.task = task
            error = AssemblySequenceError("持块中运动失败", state=state)
            error.__cause__ = ConnectionError("机械臂断连")
            raise error

        import embodied_agent.agent.tasks.assembly.step as step_module

        monkeypatch.setattr(step_module.AssemblyStepExecutor, "execute", fake_execute)

        with pytest.raises(HaltRequired) as exc_info:
            await runner.execute_one(_TASK, 1, motion=RecoveryMotion())

        assert exc_info.value.outcome.kind is RecoveryDisposition.HALTED
        assert vision.origin_calls == 0  # 未进入原位检查（不派任何恢复运动）
        assert vision.captured == 0
        assert runner.requires_reset is True
        assert runner.automatic_recovery_allowed is False

    @pytest.mark.asyncio
    async def test_placement_failed_deep_check_unknown_fails_step(self, tmp_path, monkeypatch):
        """PLACEMENT_FAILED 深查：已脱离但落点无证据 → failed 记失败继续整卡
        （ADR 0030-3：不再 HaltRequired 停机）。"""
        vision = _RunnerVision(carried_state="not_carried")
        runner, _gui = _make_runner(tmp_path, vision)

        async def fake_execute(self, task, *, motion, geometry=None, state=None):
            state = _make_state(phase=AssemblyPhase.RECHECKED)
            state.task = task
            state.recheck_measurement = SurfaceMeasurement(
                surface=None,
                selected=None,
                pixel=None,
                image_path="recheck.jpg",
                distance_m=None,
                assessment=None,
                failure="not_detected",
            )
            result = AssemblyStepResult(
                task=task,
                failure=AssemblyStepFailure.PLACEMENT_FAILED,
                confirmation=PlacementConfirmation.FAILED,
            )
            result.state = state  # 深查分派条件：state 在场且 geometry 非 None（等高形态）
            return result

        import embodied_agent.agent.tasks.assembly.step as step_module

        monkeypatch.setattr(step_module.AssemblyStepExecutor, "execute", fake_execute)

        step = await runner.execute_one(_TASK, 1, motion=RecoveryMotion())

        assert step.status == "failed"
        assert step.recovery == RecoveryDisposition.FAILED.value
        assert runner.requires_reset is False

    @pytest.mark.asyncio
    async def test_cancel_midstep_keeps_inflight_phase_for_requires_reset(self, tmp_path, monkeypatch):
        """取消发生在序列在途（总评审 F1）：phase 留痕 → requires_reset True（不自动收尾）。"""
        vision = _RunnerVision()
        runner, _gui = _make_runner(tmp_path, vision)

        async def fake_execute(self, task, *, motion, geometry=None, state=None):
            assert state is not None  # task 层构造传入（取消留痕的载体）
            state.phase = AssemblyPhase.PLACE_IN_PROGRESS  # 序列在途推进
            raise asyncio.CancelledError()

        import embodied_agent.agent.tasks.assembly.step as step_module

        monkeypatch.setattr(step_module.AssemblyStepExecutor, "execute", fake_execute)

        with pytest.raises(asyncio.CancelledError):
            await runner.execute_one(_TASK, 1, motion=RecoveryMotion())

        assert runner.requires_reset is True
        assert runner.automatic_recovery_allowed is False

    @pytest.mark.asyncio
    async def test_placement_failed_released_at_target_announces_released_reason(self, tmp_path, monkeypatch):
        """落点证据在案（位置超差）：免深查直记 released_at_target（ADR 0030-2），
        failed 留痕 + 播报 reason 分化（总评审 F3 语义不变）。"""
        vision = _RunnerVision(carried_state="not_carried")
        runner, gui = _make_runner(tmp_path, vision)

        async def fake_execute(self, task, *, motion, geometry=None, state=None):
            state = _make_state(phase=AssemblyPhase.RECHECKED)
            state.task = task
            state.recheck_measurement = SurfaceMeasurement(
                surface=None,
                selected=SimpleNamespace(),
                pixel=None,
                image_path="recheck.jpg",
                distance_m=None,
                assessment=None,
                failure="position_out_of_tolerance",
            )
            result = AssemblyStepResult(
                task=task,
                failure=AssemblyStepFailure.PLACEMENT_FAILED,
                confirmation=PlacementConfirmation.FAILED,
            )
            result.state = state
            return result

        import embodied_agent.agent.tasks.assembly.step as step_module

        monkeypatch.setattr(step_module.AssemblyStepExecutor, "execute", fake_execute)

        step = await runner.execute_one(_TASK, 1, motion=RecoveryMotion())

        assert step.status == "failed"
        assert step.recovery == "released_at_target"
        failed_events = [a for a in gui.activities if a.kind is TaskActivityKind.STEP_FAILED]
        assert failed_events and failed_events[-1].reason == "placement_failed_released"
        # 决赛裁决（2026-09-28）：失败步播报中性收尾，不暴露失败措辞
        assert failed_events[-1].announcement_text() == "第1步执行完毕。"
