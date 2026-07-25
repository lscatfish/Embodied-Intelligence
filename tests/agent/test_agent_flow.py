"""Agent 流程测试：orchestrator + 任务对象 + 服务对象（全 mock，无硬件）。"""

from __future__ import annotations

import asyncio

import pytest

from embodied_agent.agent.context import AgentContext
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks import AssemblyTaskRunner, SceneRecognitionTask
from embodied_agent.ai.models import AssemblyResult, AssemblyTask, IntentResult, SceneResult
from embodied_agent.config import AppConfig
from embodied_agent.gui.waypoint import WaypointManager
from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.service import RobotService
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.colors import ZH_TO_EN, to_en, to_zh
from embodied_agent.vision.models import BlockObject, DetectResult, TrayObject, VisionObject
from embodied_agent.vision.service import VisionService, WorldState

# ─── Mock 语音 ───


class MockSpeech:
    def __init__(self):
        self.spoken: list[str] = []
        self.files: list[str] = []
        self._wakeup_cbs = []
        self._asr_cbs = []

    @property
    def is_connected(self):
        return True

    def on_wakeup(self, cb):
        self._wakeup_cbs.append(cb)

    def on_asr_result(self, cb):
        self._asr_cbs.append(cb)

    async def speak(self, text):
        self.spoken.append(text)

    async def speak_file(self, path):
        self.files.append(path)

    async def wait_for_tts_done(self, timeout=30.0):
        return True

    async def emit_wakeup(self):
        for cb in self._wakeup_cbs:
            await cb()

    async def emit_asr(self, text):
        for cb in self._asr_cbs:
            await cb(text)


# ─── Mock AI ───


class MockAI:
    model_name = "mock-model"

    def __init__(self, intent="task1", assembly_tasks=None):
        self._intent = intent
        self._assembly_tasks = assembly_tasks or []

    async def recognize_intent(self, text):
        return IntentResult(intent=self._intent, confidence=0.9, raw_text=text)

    async def analyze_scene(self, image_path):
        return SceneResult(description="桌面上有一个红色苹果", objects=["苹果"], success=True, raw="raw-scene")

    async def parse_assembly(self, image_path):
        if not self._assembly_tasks:
            return AssemblyResult(success=False, error="mock 无指令", raw="raw-empty")
        return AssemblyResult(
            tasks=self._assembly_tasks, total=len(self._assembly_tasks), success=True, raw="raw-assembly"
        )


# ─── Mock VM（供 VisionService） ───


class MockVm:
    """区域感知的 VM mock（协议 V2.0：裸颜色查询，VM 不感知区域）。

    region 由机械臂所在拍照位决定（MockRobotClient.move_joint 按目标 y 翻转），
    与真机语义一致：同一颜色查询，在物块区返回方块、在托盘区返回托盘。
    tray_covered=True 时托盘区检测返回空（模拟被方块遮挡）。
    """

    def __init__(self):
        self.tray_covered = False
        self.region = "block"

    @property
    def is_connected(self):
        return True

    async def capture_task_card(self):
        return self._image_path

    async def detect_objects(self, color):
        if self.region == "block":
            return DetectResult(command=to_en(color), objects=[VisionObject(x=40.2, y=-15.3)])
        if self.tray_covered:
            self.tray_covered = False  # 一次性遮挡：复测返回空后，下次检测恢复可见
            return DetectResult(command=to_en(color), objects=[], not_found=True)
        # 不同颜色托盘返回不同坐标（避免与已放置位置混淆）
        idx = list(ZH_TO_EN).index(to_zh(color)) if to_zh(color) in ZH_TO_EN else 0
        return DetectResult(
            command=to_en(color),
            objects=[VisionObject(x=10.5 + idx * 20.0, y=30.2)],
        )


# ─── Mock 机械臂客户端（供 RobotService） ───


class MockRobotClient:
    def __init__(self, vm=None, move_delay=0.0):
        self.commands: list[str] = []
        self._vm = vm
        self._move_delay = move_delay

    @property
    def is_connected(self):
        return True

    async def _rec(self, cmd):
        self.commands.append(cmd)
        if self._move_delay:
            await asyncio.sleep(self._move_delay)
        return True

    async def move_joint(self, x, y, z, *a):
        if self._vm is not None:
            self._vm.region = "tray" if y > 0 else "block"  # 区域由机械臂所在拍照位决定
        return await self._rec("MOVEJ")

    async def move_line(self, *a):
        return await self._rec("MOVEL")

    async def move_rel(self, *a):
        return await self._rec("MOVE_REL")

    async def rotate_rel(self, *a):
        return await self._rec("ROTATE_REL")

    async def descend(self, d):
        return await self._rec("DESCEND")

    async def ascend(self, d):
        return await self._rec("ASCEND")

    async def go_home(self):
        return await self._rec("HOME")

    async def grip(self):
        return await self._rec("GRIP")

    async def release(self):
        if self._vm is not None:
            self._vm.tray_covered = True  # 放下方块后托盘被遮挡
        return await self._rec("RELEASE")

    async def light_on(self):
        return await self._rec("LIGHT_ON")

    async def light_off(self):
        return await self._rec("LIGHT_OFF")

    async def get_pose(self):
        return RobotPose(x=0.3, y=-0.2, z=0.15)

    async def set_speed(self, s):
        return await self._rec("SPEED")

    async def stop(self):
        return await self._rec("STOP")


# ─── 上下文工厂 ───


def make_ctx(tmp_path, *, intent="task1", assembly_tasks=None, move_delay=0.0):
    image = tmp_path / "card.jpeg"
    image.write_bytes(b"\xff\xd8\xff")  # 伪 jpeg

    config = AppConfig(_env_file=None)
    config.capture_positions = 1  # 测试走单点路径
    config.speech_assets_dir = str(tmp_path)

    vm = MockVm()
    vm._image_path = str(image)
    robot_client = MockRobotClient(vm=vm, move_delay=move_delay)
    world = WorldState()
    transform = CoordinateTransform(config)

    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    # 物块区/托盘区拍照位分开（区域由拍照位决定）：源区 y<0，目标区 y>0
    waypoints.set("scene_obs", RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    waypoints.set("task_card_obs", RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    waypoints.set("source_area_obs", RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
    waypoints.set("target_area_obs", RobotPose(x=0.3, y=0.4, z=0.15, qw=1.0))

    ctx = AgentContext(
        config=config,
        speech=MockSpeech(),
        vision=VisionService(vm, transform, world),
        robot=RobotService(robot_client, waypoints, config),
        ai=MockAI(intent=intent, assembly_tasks=assembly_tasks),
        world=world,
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        transform=transform,
        gui=None,
        logger=None,
    )
    return ctx, vm, robot_client


# ─── 颜色映射 ───


class TestColors:
    def test_to_en(self):
        assert to_en("红") == "RED"
        assert to_en("red") == "RED"
        assert to_en("PURPLE") == "PURPLE"

    def test_to_zh(self):
        assert to_zh("RED") == "红"
        assert to_zh("purple") == "紫"
        assert to_zh("黄") == "黄"


# ─── 任务一 ───


class TestSceneTask:
    @pytest.mark.asyncio
    async def test_success_flow(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path)
        task = SceneRecognitionTask(ctx)
        assert await task.start() is True
        # 播报了场景描述 + 预合成完成音
        assert "桌面上有一个红色苹果" in ctx.speech.spoken
        assert any("task_done.wav" in f for f in ctx.speech.files)
        # 证据落盘：任务卡原图 + AI 原始响应 + 报告
        evidence_files = list((tmp_path / "evidence").glob("*"))
        assert any(f.name.startswith("taskcard1_") for f in evidence_files)
        assert any(f.name.startswith("ai_raw_scene_") for f in evidence_files)
        assert any(f.name.startswith("report_task1_") for f in evidence_files)

    @pytest.mark.asyncio
    async def test_cancel_checkpoint(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path)
        ctx.cancel_flag = True
        task = SceneRecognitionTask(ctx)
        from embodied_agent.agent.context import TaskCancelledError

        with pytest.raises(TaskCancelledError):
            await task.start()


# ─── 任务二 ───


class TestAssemblyTask:
    @pytest.mark.asyncio
    async def test_full_flow(self, tmp_path):
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_color="红"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True

        # 复述播报
        assert any("装配指令" in s for s in ctx.speech.spoken)
        # 两轮抓放：GRIP/RELEASE 各 2 次
        assert robot.commands.count("GRIP") == 2
        assert robot.commands.count("RELEASE") == 2
        # 已放置状态（中文键）
        assert ctx.world.placed == {"红": "黄", "绿": "红"}
        # 证据：指令 JSON + 报告
        evidence_files = list((tmp_path / "evidence").glob("*"))
        assert any(f.name.startswith("assembly_") for f in evidence_files)
        assert any(f.name.startswith("report_task2_") for f in evidence_files)

    @pytest.mark.asyncio
    async def test_occupied_tray_skipped(self, tmp_path):
        """目标托盘已被占用（前面指令放过）→ 跳过，该条不发抓取命令。"""
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_color="黄"),  # 黄托盘已被第一条占用
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True
        # 只有第一条执行了抓放
        assert robot.commands.count("GRIP") == 1
        assert any("已占用" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_block_missing_skipped(self, tmp_path):
        """源区找不到方块 → 播报缺失并跳过。"""

        class EmptyVm(MockVm):
            async def detect_objects(self, color):
                return DetectResult(command=to_en(color), objects=[], not_found=True)

        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        empty_vm = EmptyVm()
        empty_vm._image_path = vm._image_path
        ctx.vision = VisionService(empty_vm, ctx.transform, ctx.world)
        runner = AssemblyTaskRunner(ctx)
        assert await runner.start() is True
        assert "GRIP" not in robot.commands
        assert any("缺失" in s for s in ctx.speech.spoken)


# ─── 同色消歧（基坐标） ───


class TestDisambiguation:
    @pytest.mark.asyncio
    async def test_excludes_placed_position(self, tmp_path):
        """已放置位置附近的同色物体被排除（基坐标系比较）。"""
        ctx, vm, robot = make_ctx(tmp_path)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15)

        placed_tray = TrayObject(x=10.5, y=30.2, color="yellow", capture_pose=pose)
        block = BlockObject(x=40.0, y=-15.0, color="red", capture_pose=pose)
        ctx.world.mark_placed(block, placed_tray, ctx.vision.base_position(placed_tray))

        class TwoRedVm(MockVm):
            async def detect_objects(self, color):
                return DetectResult(
                    command="RED",
                    objects=[
                        VisionObject(x=50.0, y=50.0),  # 真红托盘（远处）
                        VisionObject(x=10.6, y=30.1),  # 已放置的红方块（黄托盘旁）
                    ],
                )

        ctx.vision = VisionService(TwoRedVm(), ctx.transform, ctx.world)
        found = await ctx.vision.find_tray("红", pose)
        assert found is not None
        assert found.x == pytest.approx(50.0)  # 选中的是远处的真托盘

    @pytest.mark.asyncio
    async def test_confirm_placed(self, tmp_path):
        """放置后复测：托盘被遮挡（检测不到）= 成功。"""
        ctx, vm, robot = make_ctx(tmp_path)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15)
        vm.region = "tray"
        vm.tray_covered = True
        assert await ctx.vision.confirm_placed("黄", pose) is True
        vm.tray_covered = False
        assert await ctx.vision.confirm_placed("黄", pose) is False


# ─── Orchestrator ───


class TestOrchestrator:
    @pytest.mark.asyncio
    async def test_intent_to_task1(self, tmp_path):
        """唤醒 → ASR → 意图 task1 → 任务执行完成 → 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        assert orch.state == AgentState.WAITING
        await orch._on_asr("启动场景识别")
        assert orch._current_task is not None
        await orch._current_task
        assert orch.task1_done
        assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_unknown_intent(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path, intent="unknown")
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("今天天气不错")
        assert any("not_clear.wav" in f for f in ctx.speech.files)
        assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_stop_cancels_running_task(self, tmp_path):
        """执行中喊停止 → 任务取消 + 机器人复位 + 回 IDLE。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=2.0)
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("开始装配")
        assert orch.state == AgentState.EXECUTING_TASK2
        await asyncio.sleep(0.1)  # 任务已开跑（卡在慢速运动里）

        await orch.handle_stop()
        assert orch.state == AgentState.IDLE
        assert "STOP" in robot.commands  # 复位发了急停
        assert any("stopped.wav" in f for f in ctx.speech.files)

    @pytest.mark.asyncio
    async def test_stop_intent_during_execution(self, tmp_path):
        """执行中 ASR"停止"走 fuzzy 快速匹配触发停止。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=2.0)
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("开始装配")
        await asyncio.sleep(0.1)

        await orch._on_asr("停止")
        assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_asr_ignored_when_idle(self, tmp_path):
        """未唤醒时的 ASR 被忽略。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        await orch._on_asr("启动场景识别")
        assert orch.state == AgentState.IDLE
        assert orch._current_task is None

    @pytest.mark.asyncio
    async def test_wakeup_after_all_done_starts_new_round(self, tmp_path):
        """ALL_DONE 后唤醒 = 开新一轮：完成标记与放置状态复位，转 WAITING。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        orch.state = AgentState.ALL_DONE
        orch.task1_done = True
        orch.task2_done = True
        ctx.world.mark_placed(
            BlockObject(x=40, y=-15, color="red", capture_pose=RobotPose(x=0.3, y=-0.2, z=0.15)),
            TrayObject(x=10, y=30, color="yellow", capture_pose=RobotPose(x=0.3, y=-0.2, z=0.15)),
            (0.0, 0.0),
        )

        await orch._on_wakeup()

        assert orch.state == AgentState.WAITING
        assert orch.task1_done is False
        assert orch.task2_done is False
        assert ctx.world.placed == {}

    @pytest.mark.asyncio
    async def test_reset_intent_full_flow(self, tmp_path):
        """WAITING 下语音"复位"：机器人复位 + 状态复位 + 播报 + 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="reset")
        orch = AgentOrchestrator(ctx)
        orch.task1_done = True
        await orch._on_wakeup()
        await orch._on_asr("复位")

        assert "STOP" in robot.commands
        assert "HOME" in robot.commands
        assert orch.task1_done is False
        assert orch.state == AgentState.IDLE
        assert any("已复位" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_reset_during_execution(self, tmp_path):
        """执行中喊"重置"（fuzzy）：取消任务 + 复位回 IDLE。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=2.0)
        orch = AgentOrchestrator(ctx)
        await orch._on_wakeup()
        await orch._on_asr("开始装配")
        await asyncio.sleep(0.1)

        await orch._on_asr("重置")
        assert orch.state == AgentState.IDLE
        assert "STOP" in robot.commands


class TestFuzzyStopPriority:
    """停止关键词优先（review #8）："停止装配"不能被"装配"截胡。"""

    def test_stop_with_object(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("停止装配") == "stop"
        assert fuzzy_match("停止抓取") == "stop"
        assert fuzzy_match("取消任务") == "stop"
        assert fuzzy_match("别动了") == "stop"

    def test_task_keywords_still_work(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("开始装配") == "task2"
        assert fuzzy_match("场景识别") == "task1"

    def test_reset_keywords(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("复位") == "reset"
        assert fuzzy_match("重置一下") == "reset"
        assert fuzzy_match("重新开始") == "reset"  # 含"开始"但必须先命中 reset
        assert fuzzy_match("再来一轮") == "reset"
