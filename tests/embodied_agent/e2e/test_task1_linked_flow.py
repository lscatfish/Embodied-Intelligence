# SPDX-License-Identifier: Apache-2.0
"""任务一主链路 L2 联动测试（#697 期 2）：orchestrator 全栈走通
「唤醒 → 意图 → 场景识别 → 播报 → 完成」。

装配：linked_rig_testkit 全栈（真实 RobotClient/VmClient ↔ 仿真双服务端 +
OpenCV 后端 + 相机模型真值 fixture）+ AgentContext（MotionManager/Task1Motion、
EvidenceStore、真实 RobotService/VisionService/Announcer 串行器）；fake 仅
AI 与语音（MockAI/FakeSpeechClient，合法 I/O 边界替身，tests/AGENTS.md 纪律 4）。
驱动经 FakeSpeechClient.emit_wakeup/emit_asr 走真实语音事件链（orchestrator.run()
注册回调），取代 mock 栈口径的 test_agent_flow 任务一用例（本期按 owner 拍板删除）。

断言全公开接口（tests/AGENTS.md 纪律 2），L2 只断行为与真值一致不重复锁数学：
- 事件链状态迁移：唤醒 → WAITING → 任务执行 → 完成回 IDLE；
- CAPTURE 真到达仿真：image_dir 落盘新渲染图（00_*.jpeg，任务流内拍照）；
- 证据三件套：taskcard1_* / ai_raw_scene_* / report_task1_*（report success=true）；
- 播报行为锁：spoken 含场景描述句；files 含 start_task1.wav / task_done.wav；
- 运动真值：完成后世界法兰 ≈ HOME 航点（引擎真值）。

ALL_DONE 需注册表全部任务（task1+task2）同轮完成（orchestrator._finish_task
语义），归期 3 双任务用例验收；期 2 终态口径 = 完成回 IDLE（#697 期 2 任务书）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.speech.client.announcer import Announcer
from robot_protocol.waypoint_names import HOME, SCENE_OBS

# 本目录 / agent / speech 入 sys.path（rig testkit 与 step_testkit、speech_testkit
# 符号，同 test_agent_flow 跨目录复用先例；本目录插入是自足关键，不依赖导入顺序）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from linked_rig_testkit import start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402

from embodied_agent.vision.multiview import MultiViewHeightMeasurement

# 联动 e2e 依赖真实 WebGL 出图（#752 渲染统一）：无浏览器/GPU 环境整体跳过
# （环境在线性例外，tests/AGENTS.md 已登记；真机部署机有 Edge）
pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group(
        "render_gpu"
    ),  # 真 GPU 出图测试同组串行：多 headless 浏览器并发抢独显会互相拖超时（#926 统一 render_gpu 组，与 simulator 侧 GPU 用例同组）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI, drive_orchestrator  # noqa: E402

# 完成条件轮询上限（秒）：任务流含渲染（~430ms/帧）与往返运动，远小于 220s 硬顶
_COMPLETION_TIMEOUT_S = 30.0
# 法兰到位容差（米）：仿真插值终点即目标位姿，留 1mm 数值余量
_ARRIVAL_TOL_M = 1e-3


@pytest_asyncio.fixture
async def stack(tmp_path):
    """全栈联动 rig + AgentContext/orchestrator（fake 仅 AI/语音）。"""
    rig = await start_linked_rig(tmp_path)
    # 任务一拍照位示教 = 仿真拍照基准位姿（default_world 按真机拍照位反推，初始
    # 法兰位姿即任务卡视野）；SCENE_OBS 默认未示教，必须显式教后 goto 才有效
    rig.waypoints.set(SCENE_OBS, rig.capture_home)
    rig.config.speech_assets_dir = str(tmp_path)

    speech = FakeSpeechClient()
    ctx = AgentContext(
        config=rig.config,
        speech=speech,
        announcer=Announcer(speech),
        vision=rig.vision,
        robot=rig.robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            rig.robot_service,
        ),
        ai=MockAI(intent="task1"),
        workspace=AssemblyWorkspace(FakeCompensation()),
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        stations=ObservationStationStore(str(tmp_path / "observation_stations.json")),
        multiview=MultiViewHeightMeasurement(robot=rig.robot_service, vision=rig.vision),
        gui=None,
        logger=None,
    )
    try:
        yield SimpleNamespace(
            world=rig.world,
            image_dir=rig.image_dir,
            speech=speech,
            ctx=ctx,
            orch=AgentOrchestrator(ctx),
            evidence_dir=tmp_path / "evidence",
            waypoints=rig.waypoints,
        )
    finally:
        await ctx.announcer.close()
        await rig.aclose()


class TestTask1VoiceChain:
    @pytest.mark.asyncio
    async def test_wakeup_asr_to_task1_done(self, stack, wait_until):
        """唤醒 → ASR 意图 task1 → 全栈场景识别 → 完成回 IDLE（端到端主链路）。"""
        orch = stack.orch
        images_before = set(stack.image_dir.glob("00_*"))

        async with drive_orchestrator(orch):
            await stack.speech.emit_wakeup()
            assert orch.state is AgentState.WAITING

            await stack.speech.emit_asr("启动场景识别")
            await wait_until(
                lambda: orch.state is AgentState.IDLE and any(stack.evidence_dir.glob("report_task1_*")),
                timeout=_COMPLETION_TIMEOUT_S,
            )

        # CAPTURE 真到达仿真：任务流内拍照恰落盘一张新渲染图
        new_images = set(stack.image_dir.glob("00_*")) - images_before
        assert len(new_images) == 1

        # 证据三件套（行为断言，不锁内部细节）
        evidence_names = {f.name for f in stack.evidence_dir.glob("*")}
        assert any(n.startswith("taskcard1_") for n in evidence_names)
        assert any(n.startswith("ai_raw_scene_") for n in evidence_names)
        reports = sorted(stack.evidence_dir.glob("report_task1_*.json"))
        assert len(reports) == 1
        report = json.loads(reports[0].read_text(encoding="utf-8"))
        assert report["success"] is True
        assert report["description"] == "桌面上有一个红色苹果"

        # 播报行为锁：场景描述句 + 启动/完成预合成音（与 fake AI 预设同源）
        assert "桌面上有一个红色苹果" in stack.speech.spoken
        assert any(f.endswith("start_task1.wav") for f in stack.speech.files)
        assert any(f.endswith("task_done.wav") for f in stack.speech.files)

        # 运动真值：完成后世界法兰回到 HOME 航点（引擎真值）
        home = stack.waypoints.get(HOME)
        flange = stack.world.toolhead.flange
        assert home is not None
        assert flange.x == pytest.approx(home.x, abs=_ARRIVAL_TOL_M)
        assert flange.y == pytest.approx(home.y, abs=_ARRIVAL_TOL_M)
        assert flange.z == pytest.approx(home.z, abs=_ARRIVAL_TOL_M)
