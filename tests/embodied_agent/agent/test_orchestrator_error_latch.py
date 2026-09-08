# SPDX-License-Identifier: Apache-2.0
"""orchestrator ERROR 停留与运动枢纽闩接线测试（工包 F，issue #1815）。

公开接口验证场景（勘误要求）：HaltRequired → ERROR + 闩（不自动复位、不播
"已复位"、不标记完成）；断线时点复位仍 ERROR、重连未再显式复位不能启动任务；
False/中断同样停留；显式复位完成才解除；force 激活不可绕闩；重复 stop 不清闩；
无持块异常维持既有自动复位回 IDLE（回归）。
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from embodied_agent.agent.context import AgentContext, CancellationGuard
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.registry import TASK_SPECS_BY_NAME
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks.assembly.models import RecoveryDisposition, RecoveryOutcome
from embodied_agent.agent.tasks.base import BaseTask, HaltRequired
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.config import AppConfig
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.motion_hub import MotionBusyError, MotionControlHub
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.speech.client.announcer import Announcer
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import HOME, SOURCE_AREA_OBS, TARGET_AREA_OBS

# tests/agent 与 speech 目录入 sys.path（共享 testkit，孤立运行自足）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI, drive_orchestrator  # noqa: E402
from testkit_data import SOURCE_POSE, TARGET_POSE  # noqa: E402

_HOME_POSE = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)

_HALT_OUTCOME = RecoveryOutcome(kind=RecoveryDisposition.HALTED, reason="原位被占用，保留吸盘")


class HarnessRobotClient:
    """可控机械臂客户端 I/O 替身：连接开关 + 命令留痕 + 位姿随 movej 跟踪。"""

    def __init__(self):
        self.connected = True
        self.commands: list[str] = []
        self.pose = _HOME_POSE

    @property
    def is_connected(self) -> bool:
        return self.connected

    async def release(self):
        self.commands.append("RELEASE")
        return True

    async def movej(self, pose, speed_gear=None):
        self.commands.append("MOVEJ")
        self.pose = pose
        return True

    async def get_pose(self):
        return self.pose


class FakeGui:
    """GUI 协议最小替身：运动枢纽 + 状态/活动推送留痕。"""

    def __init__(self):
        self.motion_hub = MotionControlHub()
        self.states: list[AgentState] = []
        self.activities: list[object] = []

    def push_state(self, state: AgentState) -> None:
        self.states.append(state)

    def push_activity(self, activity) -> None:
        self.activities.append(activity)

    def begin_task_image_session(self, kind: str) -> None:
        pass

    def get_state(self) -> str:
        return self.states[-1].value if self.states else "idle"


class ScriptedTask(BaseTask):
    """脚本化任务：按注入行为收尾，持块态经 requires_reset 表达（只读派生）。"""

    name = "task1"

    def __init__(self, ctx, *, behavior, in_flight: bool):
        super().__init__(ctx)
        self._behavior = behavior
        self._in_flight = in_flight
        self.started = asyncio.Event()

    @property
    def automatic_recovery_allowed(self) -> bool:
        return not self._in_flight

    @property
    def requires_reset(self) -> bool:
        return self._in_flight

    async def start(self) -> bool:
        self.started.set()
        return await self._behavior()


def make_error_ctx(tmp_path):
    """装配 ERROR 停留测试上下文：真 RobotService/MotionManager + 可控 I/O 替身。"""
    config = AppConfig(_env_file=None)
    config.speech_assets_dir = str(tmp_path)
    client = HarnessRobotClient()
    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    waypoints.set(HOME, _HOME_POSE, note="原点")
    waypoints.set(SOURCE_AREA_OBS, SOURCE_POSE)
    waypoints.set(TARGET_AREA_OBS, TARGET_POSE)
    robot = RobotService(client, waypoints, config)
    speech = FakeSpeechClient()
    gui = FakeGui()
    ctx = AgentContext(
        config=config,
        speech=speech,
        announcer=Announcer(speech),
        vision=None,
        robot=robot,
        motion=MotionManager(MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"), robot),
        ai=MockAI(intent="task1"),
        workspace=AssemblyWorkspace(FakeCompensation()),
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        stations=ObservationStationStore(str(tmp_path / "observation_stations.json")),
        gui=gui,
        logger=None,
        cancel=CancellationGuard(),
    )
    return ctx, gui, client


async def _run_scripted_task(tmp_path, monkeypatch, *, behavior, in_flight: bool, wait_until):
    """经真实事件链（唤醒→ASR→意图→factory）启动脚本化任务并等其收尾。"""
    ctx, gui, client = make_error_ctx(tmp_path)
    task_holder: dict[str, ScriptedTask] = {}
    original_spec = TASK_SPECS_BY_NAME["task1"]

    def factory(agent_ctx):
        task = ScriptedTask(agent_ctx, behavior=behavior, in_flight=in_flight)
        task_holder["task"] = task
        return task

    import embodied_agent.agent.orchestrator as orch_module

    monkeypatch.setitem(orch_module.TASK_SPECS_BY_NAME, "task1", replace(original_spec, factory=factory))
    orch = AgentOrchestrator(ctx)
    async with drive_orchestrator(orch):
        await ctx.speech.emit_wakeup()
        await ctx.speech.emit_asr("启动场景识别")
        await asyncio.wait_for(task_holder["task"].started.wait(), timeout=5)
        # 等状态机收尾到终态（False/异常极速路径下任务协程可能先于抓取结束）
        await wait_until(lambda: orch.state in (AgentState.ERROR, AgentState.IDLE, AgentState.ALL_DONE))
    return orch, ctx, gui, client


class TestHaltErrorLatch:
    """HaltRequired → ERROR 停留：闩枢纽、保留任务、不自动复位。"""

    @pytest.mark.asyncio
    async def test_halt_required_enters_error_and_latches_hub(self, tmp_path, monkeypatch, wait_until):
        async def behavior():
            raise HaltRequired(_HALT_OUTCOME, step=1, phase="carried", block_color="红")

        orch, ctx, gui, client = await _run_scripted_task(
            tmp_path, monkeypatch, behavior=behavior, in_flight=True, wait_until=wait_until
        )

        assert orch.state is AgentState.ERROR
        assert gui.motion_hub.active == "agent"  # ERROR 期间 Agent 仍持 hub
        assert gui.motion_hub.latched == "agent"  # done_callback 不释放（闩保持）
        assert client.commands == []  # 无 RELEASE / 无 HOME：不在未知位置松开吸盘
        assert any("机械臂状态待确认" in s for s in ctx.speech.spoken)
        assert "task1" not in orch.completed_tasks  # 不标记任务完成

    @pytest.mark.asyncio
    async def test_force_activate_cannot_bypass_latch(self, tmp_path, monkeypatch, wait_until):
        async def behavior():
            raise HaltRequired(_HALT_OUTCOME, step=1, phase="carried")

        _orch, _ctx, gui, _client = await _run_scripted_task(
            tmp_path, monkeypatch, behavior=behavior, in_flight=True, wait_until=wait_until
        )

        with pytest.raises(MotionBusyError):
            gui.motion_hub.activate("debug", force=True)
        assert gui.motion_hub.active == "agent"

    @pytest.mark.asyncio
    async def test_exception_with_inflight_state_also_halts(self, tmp_path, monkeypatch, wait_until):
        """未结构化异常 + 持块态 → 同通道 ERROR 停留（不自动复位）。"""

        async def behavior():
            raise RuntimeError("运动中断连")

        orch, _ctx, _gui, client = await _run_scripted_task(
            tmp_path, monkeypatch, behavior=behavior, in_flight=True, wait_until=wait_until
        )

        assert orch.state is AgentState.ERROR
        assert client.commands == []

    @pytest.mark.asyncio
    async def test_false_with_inflight_state_halts(self, tmp_path, monkeypatch, wait_until):
        async def behavior():
            return False

        orch, _ctx, _gui, client = await _run_scripted_task(
            tmp_path, monkeypatch, behavior=behavior, in_flight=True, wait_until=wait_until
        )

        assert orch.state is AgentState.ERROR
        assert client.commands == []

    @pytest.mark.asyncio
    async def test_plain_exception_still_recovers_to_idle(self, tmp_path, monkeypatch, wait_until):
        """回归：无持块态异常维持旧行为——语音反馈 + 自动复位 + 回 IDLE。"""

        async def behavior():
            raise RuntimeError("AI 超时")

        orch, ctx, _gui, client = await _run_scripted_task(
            tmp_path, monkeypatch, behavior=behavior, in_flight=False, wait_until=wait_until
        )

        assert orch.state is AgentState.IDLE
        assert "RELEASE" in client.commands  # 旧自动复位链路（release→home）
        assert "MOVEJ" in client.commands
        assert any("已复位" in s for s in ctx.speech.spoken)


class TestErrorResetFlow:
    """ERROR 停留后的显式复位：断线保持、重连不自动继续、成功才解除。"""

    @staticmethod
    async def _halted_orch(tmp_path, monkeypatch, wait_until):
        async def behavior():
            raise HaltRequired(_HALT_OUTCOME, step=1, phase="carried")

        return await _run_scripted_task(tmp_path, monkeypatch, behavior=behavior, in_flight=True, wait_until=wait_until)

    @pytest.mark.asyncio
    async def test_reset_completes_clears_error_and_latch(self, tmp_path, monkeypatch, wait_until):
        orch, _ctx, gui, client = await self._halted_orch(tmp_path, monkeypatch, wait_until)

        await orch.handle_text_command("复位")

        assert orch.state is AgentState.IDLE
        assert gui.motion_hub.active is None
        assert gui.motion_hub.latched is None
        assert "RELEASE" in client.commands  # 严格复位链路真实下发

    @pytest.mark.asyncio
    async def test_reset_while_disconnected_keeps_error_then_reconnect_needs_reset(
        self, tmp_path, monkeypatch, wait_until
    ):
        """断线时点复位 → 仍 ERROR；重连但未再次显式复位不能启动任务；再复位才解除。"""
        orch, ctx, gui, client = await self._halted_orch(tmp_path, monkeypatch, wait_until)
        client.connected = False

        await orch.handle_text_command("复位")
        assert orch.state is AgentState.ERROR  # 严格回执：未连接不清闩
        assert gui.motion_hub.latched == "agent"

        client.connected = True  # 重连：不自动继续旧步骤
        await orch.handle_text_command("启动场景识别")
        assert orch.state is AgentState.ERROR
        assert any("复位" in s or "停止" in s for s in ctx.speech.spoken)

        await orch.handle_text_command("复位")  # 再次显式复位（连接在场）→ 成功解除
        assert orch.state is AgentState.IDLE
        assert gui.motion_hub.latched is None

    @pytest.mark.asyncio
    async def test_repeat_stop_does_not_clear_latch(self, tmp_path, monkeypatch, wait_until):
        """重复 stop 不清闩：ERROR 保持、复位入口不变。"""
        orch, _ctx, gui, client = await self._halted_orch(tmp_path, monkeypatch, wait_until)

        await orch.handle_stop()
        assert orch.state is AgentState.ERROR
        assert gui.motion_hub.latched == "agent"

        await orch.handle_stop()
        assert orch.state is AgentState.ERROR
        assert gui.motion_hub.latched == "agent"
        assert client.commands == []  # stop 不触发自动复位

        await orch.handle_text_command("复位")
        assert orch.state is AgentState.IDLE


class TestStopInFlight:
    """持块/在途停止：不自动复位，转 ERROR 停留。"""

    @pytest.mark.asyncio
    async def test_stop_during_inflight_task_goes_error_not_reset(self, tmp_path, monkeypatch):
        hang = asyncio.Event()
        task_holder: dict[str, ScriptedTask] = {}
        ctx, gui, client = make_error_ctx(tmp_path)
        original_spec = TASK_SPECS_BY_NAME["task1"]

        async def behavior():
            await hang.wait()
            return True

        def factory(agent_ctx):
            task = ScriptedTask(agent_ctx, behavior=behavior, in_flight=True)
            task_holder["task"] = task
            return task

        import embodied_agent.agent.orchestrator as orch_module

        monkeypatch.setitem(orch_module.TASK_SPECS_BY_NAME, "task1", replace(original_spec, factory=factory))
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("启动场景识别")
            await asyncio.wait_for(task_holder["task"].started.wait(), timeout=5)

            await orch.handle_stop()

            assert orch.state is AgentState.ERROR
            assert gui.motion_hub.latched == "agent"
            assert client.commands == []  # 取消只停后续 PC 命令，不自动释放/回原点
            assert any("stopped.wav" in f for f in ctx.speech.files)

            await orch.handle_text_command("复位")
            assert orch.state is AgentState.IDLE


class TestErrorVoiceReset:
    """ERROR 态语音复位入口（评审修复 SP2）：与文字/GUI 通道同开复位。"""

    @pytest.mark.asyncio
    async def test_voice_reset_clears_error_and_latch(self, tmp_path, monkeypatch, wait_until):
        """ERROR 停留时语音「复位」→ 严格复位成功 → 解闩回 IDLE（与文字通道同语义）。"""
        orch, ctx, gui, _client = await TestErrorResetFlow._halted_orch(tmp_path, monkeypatch, wait_until)
        assert orch.state is AgentState.ERROR

        await ctx.speech.emit_asr("复位")

        assert orch.state is AgentState.IDLE
        assert gui.motion_hub.latched is None
        assert any("已复位" in s for s in ctx.speech.spoken)  # 语音路径 announce=True

    @pytest.mark.asyncio
    async def test_voice_other_commands_rejected_in_error(self, tmp_path, monkeypatch, wait_until):
        """ERROR 态非复位/停止语音被拒绝（提示先行复位），停留保持。"""
        orch, _ctx, gui, _client = await TestErrorResetFlow._halted_orch(tmp_path, monkeypatch, wait_until)

        await orch.ctx.speech.emit_asr("开始装配")

        assert orch.state is AgentState.ERROR
        assert gui.motion_hub.latched == "agent"


class TestRealRunnerInflightStop:
    """真实 AssemblyTaskRunner（registry 工厂装配）的在途 stop（总评审 F1）。

    锁定完整链路：序列在途 phase 推进 → 取消路径留痕 _current_state →
    requires_reset 派生 → orchestrator 转 ERROR 停留 + 闩 + 不自动释放
    （此前 _current_state 只在步完成/序列异常时写入，在途取消丢失 phase，
    stop 误走自动 RELEASE+HOME——ScriptedTask 恒真 requires_reset 掩盖了缺口）。
    """

    @pytest.mark.asyncio
    async def test_stop_between_pick_and_place_error_latch_no_release(self, tmp_path, monkeypatch, wait_until):
        """pick 抬升后、place 前停止（phase 在 pick_in_progress/carried）：ERROR + 闩 + 无 RELEASE。"""
        from test_agent_flow import make_ctx

        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        gui = FakeGui()
        ctx.gui = gui
        # 真实 task2 经 registry 工厂全接线（板跟随/视觉搜索/归中测量/恢复协调）；
        # orchestrator 启动时自行 factory 创建实例——断言走 orchestrator 公开行为
        released_before = robot.commands.count("RELEASE")
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await orch.handle_text_command("开始装配")
            await wait_until(lambda: orch.state is AgentState.EXECUTING_TASK2, timeout=5)
            # pick 抬升命令出现 = 抓取序列已在途（grip 已发），place 尚未开始
            await wait_until(lambda: "ASCEND" in robot.commands, timeout=10)

            await orch.handle_stop()

            # 进 ERROR 分支即证明 stop 时真实 task 的 requires_reset 为 True
            # （否则走旧自动复位路径回 IDLE）；闩与无 RELEASE 锁定不自动释放红线
            assert orch.state is AgentState.ERROR
            assert gui.motion_hub.latched == "agent"
            assert robot.commands.count("RELEASE") == released_before  # 无自动释放
