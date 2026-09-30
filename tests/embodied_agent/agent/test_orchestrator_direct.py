# SPDX-License-Identifier: Apache-2.0
"""注入式命令（handle_direct_task）状态机语义测试（用户裁决 2026-09-30）。

公开接口验证场景：IDLE/ALL_DONE 接受并启动 task2（清单原样传 runner）；
执行中/外部占用/ERROR 停留一律拒绝（direct_ignored，与文字通道同款闸）。
runner 侧「跳过拍照解析」行为由 task2_verify 黑盒 s0 场景端到端覆盖
（本套件定位即业务链验证，见 tools/task2_verify/README.md）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

import embodied_agent.agent.orchestrator as orch_module
from embodied_agent.agent.context import AgentContext, CancellationGuard
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks.base import BaseTask
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.config import AppConfig
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.speech.client.announcer import Announcer
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import HOME, SOURCE_AREA_OBS, TARGET_AREA_OBS

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI, drive_orchestrator  # noqa: E402
from testkit_data import SOURCE_POSE, TARGET_POSE  # noqa: E402

_HOME_POSE = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)

_STEPS = [
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
]


class _HoldRobotClient:
    """I/O 替身：恒连接、命令留痕（任务运动经它走，位姿原地）。"""

    def __init__(self):
        self.commands: list[str] = []

    @property
    def is_connected(self) -> bool:
        return True

    async def release(self):
        self.commands.append("RELEASE")
        return True

    async def movej(self, pose, speed_gear=None):
        self.commands.append("MOVEJ")
        return True

    async def get_pose(self):
        return _HOME_POSE


class _FakeGui:
    def __init__(self):
        from embodied_agent.robot.motion_hub import MotionControlHub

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


class _ScriptedTask2(BaseTask):
    """占位 task2：started 置位后按 behavior 收尾。"""

    name = "task2"

    def __init__(self, ctx, *, behavior=None, in_flight: bool = False):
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
        if self._behavior is None:
            await asyncio.Event().wait()  # 挂起占位（执行中场景）
            return True
        return await self._behavior()


def _make_ctx(tmp_path):
    config = AppConfig(_env_file=None)
    config.speech_assets_dir = str(tmp_path)
    client = _HoldRobotClient()
    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    waypoints.set(HOME, _HOME_POSE, note="原点")
    waypoints.set(SOURCE_AREA_OBS, SOURCE_POSE)
    waypoints.set(TARGET_AREA_OBS, TARGET_POSE)
    robot = RobotService(client, waypoints, config)
    speech = FakeSpeechClient()
    gui = _FakeGui()
    ctx = AgentContext(
        config=config,
        speech=speech,
        announcer=Announcer(speech),
        vision=None,
        robot=robot,
        motion=MotionManager(MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"), robot),
        ai=MockAI(intent="task2"),
        workspace=AssemblyWorkspace(FakeCompensation()),
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        stations=ObservationStationStore(str(tmp_path / "observation_stations.json")),
        gui=gui,
        logger=None,
        cancel=CancellationGuard(),
    )
    return ctx


def _spy_factory(monkeypatch, *, behavior=None, in_flight: bool = False) -> dict:
    """替换 orchestrator 模块的 task2_factory：捕获 preset_steps 并返回占位任务。"""
    captured: dict = {}

    def spy(ctx, *, preset_steps=None):
        captured["steps"] = preset_steps
        captured["task"] = _ScriptedTask2(ctx, behavior=behavior, in_flight=in_flight)
        return captured["task"]

    monkeypatch.setattr(orch_module, "task2_factory", spy)
    return captured


class TestHandleDirectTask:
    @pytest.mark.asyncio
    async def test_idle_starts_task2_with_preset_steps(self, tmp_path, monkeypatch):
        ctx = _make_ctx(tmp_path)
        captured = _spy_factory(monkeypatch)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await orch.handle_direct_task(_STEPS)
            await asyncio.wait_for(captured["task"].started.wait(), timeout=5)
            assert orch.state is AgentState.EXECUTING_TASK2
            assert captured["steps"] == _STEPS

    @pytest.mark.asyncio
    async def test_all_done_starts_new_round(self, tmp_path, monkeypatch):
        ctx = _make_ctx(tmp_path)
        captured = _spy_factory(monkeypatch)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            orch.state = AgentState.ALL_DONE
            await orch.handle_direct_task(_STEPS)
            await asyncio.wait_for(captured["task"].started.wait(), timeout=5)
            assert orch.state is AgentState.EXECUTING_TASK2

    @pytest.mark.asyncio
    async def test_executing_rejected(self, tmp_path, monkeypatch):
        ctx = _make_ctx(tmp_path)
        first = _spy_factory(monkeypatch)  # behavior=None：挂起占位
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await orch.handle_direct_task(_STEPS)
            await asyncio.wait_for(first["task"].started.wait(), timeout=5)
            assert orch.state is AgentState.EXECUTING_TASK2

            second = _spy_factory(monkeypatch)
            await orch.handle_direct_task(_STEPS)
            await asyncio.sleep(0.1)
            assert "task" not in second  # 未启动第二个任务
            assert orch.state is AgentState.EXECUTING_TASK2
            assert first["task"].started.is_set()

    @pytest.mark.asyncio
    async def test_external_operation_busy_rejected(self, tmp_path, monkeypatch):
        ctx = _make_ctx(tmp_path)
        captured = _spy_factory(monkeypatch)
        orch = AgentOrchestrator(ctx)

        async def _cancel():
            return None

        orch.set_external_operation_guard(is_busy=lambda: True, cancel=_cancel)
        async with drive_orchestrator(orch):
            await orch.handle_direct_task(_STEPS)
            await asyncio.sleep(0.1)
            assert "task" not in captured
            assert orch.state is AgentState.IDLE

    @pytest.mark.asyncio
    async def test_error_latch_rejected(self, tmp_path, monkeypatch):
        ctx = _make_ctx(tmp_path)
        captured = _spy_factory(monkeypatch)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            orch.state = AgentState.ERROR
            await orch.handle_direct_task(_STEPS)
            await asyncio.sleep(0.1)
            assert "task" not in captured
            assert orch.state is AgentState.ERROR
